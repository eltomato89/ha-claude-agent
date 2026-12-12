"""Battery mode controller that drives EVCC's external battery mode.

EVCC stays the only component that writes to the inverter. We only set EVCC's
*external* battery mode, which EVCC drops after 60 s unless it is refreshed.
While a mode other than ``auto`` is active we re-send it every 30 s; ``auto``
releases control back to EVCC (DELETE /api/batterymode).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime, timedelta
import logging
from typing import Any

import aiohttp

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util

from .const import (
    BATTERY_AUTO,
    BATTERY_HEARTBEAT_SECONDS,
    BATTERY_MODES,
    SIGNAL_BATTERY_UPDATED,
)

_LOGGER = logging.getLogger(__name__)

SOURCE_MANUAL = "manual"
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=10)

# Our mode names mapped to EVCC's API names where they differ. EVCC 0.320
# renamed the external battery mode "hold" to "holddischarge" and rejects the
# old name with HTTP 400.
EVCC_MODE_NAMES: dict[str, str] = {"hold": "holddischarge"}


class EvccError(Exception):
    """Raised when EVCC cannot be reached or rejects a request."""


class BatteryController:
    """Owns the desired battery mode and mirrors it to EVCC."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry_id: str,
        evcc_url: str | None,
        on_error: Callable[[str], None] | None = None,
    ) -> None:
        self.hass = hass
        self._entry_id = entry_id
        self._evcc_url = evcc_url.rstrip("/") if evcc_url else None
        self._on_error = on_error
        self.mode: str = BATTERY_AUTO
        # Who set the current mode: "manual", "service" or a schedule item id.
        self.source: str | None = None
        self.last_sync: datetime | None = None
        self.last_error: str | None = None
        self._error_reported = False
        self._unsub_heartbeat: CALLBACK_TYPE | None = None
        self._listeners: list[Callable[[str, str | None, str | None], None]] = []
        self._lock = asyncio.Lock()

    @property
    def simulated(self) -> bool:
        """True if no EVCC URL is configured (mode is only tracked locally)."""
        return self._evcc_url is None

    @callback
    def async_add_listener(
        self, listener: Callable[[str, str | None, str | None], None]
    ) -> CALLBACK_TYPE:
        """Listen for mode changes: listener(new_mode, new_source, old_source)."""
        self._listeners.append(listener)

        @callback
        def _remove() -> None:
            self._listeners.remove(listener)

        return _remove

    def as_dict(self) -> dict[str, Any]:
        """Persistable state."""
        return {"mode": self.mode, "source": self.source}

    async def async_set_mode(self, mode: str, source: str | None) -> None:
        """Set the desired mode and push it to EVCC."""
        if mode not in BATTERY_MODES:
            raise ValueError(f"Unknown battery mode {mode!r}")
        async with self._lock:
            old_source = self.source
            self.mode = mode
            self.source = None if mode == BATTERY_AUTO else source
            self._stop_heartbeat()
            if mode == BATTERY_AUTO:
                await self._async_release()
            else:
                await self._async_push()
                self._unsub_heartbeat = async_track_time_interval(
                    self.hass,
                    self._async_heartbeat,
                    timedelta(seconds=BATTERY_HEARTBEAT_SECONDS),
                    name=f"{self._entry_id} evcc battery heartbeat",
                )
        for listener in list(self._listeners):
            listener(self.mode, self.source, old_source)
        async_dispatcher_send(self.hass, f"{SIGNAL_BATTERY_UPDATED}_{self._entry_id}")

    async def async_shutdown(self) -> None:
        """Release EVCC on unload/stop."""
        self._stop_heartbeat()
        if self.mode != BATTERY_AUTO:
            try:
                await self._async_release()
            except Exception:  # noqa: BLE001 - best effort on shutdown
                _LOGGER.debug("Could not release EVCC battery mode on shutdown")

    @callback
    def _stop_heartbeat(self) -> None:
        if self._unsub_heartbeat:
            self._unsub_heartbeat()
            self._unsub_heartbeat = None

    async def _async_heartbeat(self, _now: datetime) -> None:
        if self.mode != BATTERY_AUTO:
            await self._async_push()
            async_dispatcher_send(
                self.hass, f"{SIGNAL_BATTERY_UPDATED}_{self._entry_id}"
            )

    async def _async_push(self) -> None:
        evcc_mode = EVCC_MODE_NAMES.get(self.mode, self.mode)
        await self._async_request("post", f"/api/batterymode/{evcc_mode}")

    async def _async_release(self) -> None:
        await self._async_request("delete", "/api/batterymode")

    async def _async_request(self, method: str, path: str) -> None:
        if self._evcc_url is None:
            _LOGGER.info("EVCC not configured, simulated %s %s", method.upper(), path)
            self.last_sync = dt_util.utcnow()
            return
        session = async_get_clientsession(self.hass)
        url = f"{self._evcc_url}{path}"
        try:
            async with session.request(method, url, timeout=REQUEST_TIMEOUT) as resp:
                if resp.status >= 400:
                    body = await resp.text()
                    raise EvccError(f"EVCC {method.upper()} {path} -> {resp.status}: {body[:200]}")
        except (aiohttp.ClientError, TimeoutError, EvccError) as err:
            self.last_error = str(err) or type(err).__name__
            _LOGGER.warning("EVCC request failed: %s", self.last_error)
            if not self._error_reported and self._on_error:
                self._error_reported = True
                self._on_error(self.last_error)
            return
        self.last_sync = dt_util.utcnow()
        if self.last_error:
            _LOGGER.info("EVCC reachable again")
        self.last_error = None
        self._error_reported = False
