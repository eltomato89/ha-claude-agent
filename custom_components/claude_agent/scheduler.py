"""Persistent scheduler for actions planned by the agent.

Items are executed deterministically (no LLM involved) at their planned time:

* ``battery``   – battery mode window [start, end) via the BatteryController
* ``service``   – a Home Assistant service call at ``start``
* ``agent_run`` – a follow-up run of a task at ``start``
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
import logging
from typing import Any
import uuid

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .battery import SOURCE_MANUAL, BatteryController
from .const import (
    BATTERY_AUTO,
    BATTERY_MODES,
    EVENT_ACTION_EXECUTED,
    EVENT_ACTION_FAILED,
    HISTORY_KEEP_DAYS,
    MAX_PENDING_ITEMS,
    MAX_PLAN_HORIZON_HOURS,
    MISSED_GRACE_SECONDS,
    SIGNAL_SCHEDULE_UPDATED,
    STORAGE_KEY,
    STORAGE_VERSION,
)

_LOGGER = logging.getLogger(__name__)

KIND_BATTERY = "battery"
KIND_SERVICE = "service"
KIND_AGENT_RUN = "agent_run"

STATUS_PENDING = "pending"
STATUS_ACTIVE = "active"
STATUS_DONE = "done"
STATUS_CANCELLED = "cancelled"
STATUS_FAILED = "failed"
STATUS_EXPIRED = "expired"
STATUS_SKIPPED = "skipped"
STATUS_OVERRIDDEN = "overridden"
OPEN_STATUSES = (STATUS_PENDING, STATUS_ACTIVE)
MIN_FOLLOW_UP_MINUTES = 15

AgentRunCallback = Callable[[str, str | None], Awaitable[Any]]
NotifyCallback = Callable[[str, str], Awaitable[None]]
LogCallback = Callable[[str, str | None], None]
BATTERY_ENTITY = "select.claude_agent_akkumodus"


class ScheduleError(HomeAssistantError):
    """Raised when a planned item is invalid."""


def _parse_dt(value: str | datetime, field: str) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    else:
        parsed = dt_util.parse_datetime(str(value))
        if parsed is None:
            raise ScheduleError(f"{field}: invalid datetime {value!r} (use ISO 8601)")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt_util.get_default_time_zone())
    return dt_util.as_utc(parsed)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


class Scheduler:
    """Stores planned items and executes them on time."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry_id: str,
        battery: BatteryController,
        run_agent: AgentRunCallback,
        notify: NotifyCallback,
        log: LogCallback | None = None,
    ) -> None:
        self.hass = hass
        self._entry_id = entry_id
        self._battery = battery
        self._run_agent = run_agent
        self._notify = notify
        self._log = log or (lambda message, entity_id=None: None)
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{STORAGE_KEY}.{entry_id}"
        )
        self.items: dict[str, dict[str, Any]] = {}
        self.actions_enabled = True
        self._timers: dict[str, list[CALLBACK_TYPE]] = {}
        self._unsub_battery: CALLBACK_TYPE | None = None

    # ------------------------------------------------------------------ setup

    async def async_load(self) -> None:
        """Load persisted items and re-arm timers (catching up missed ones)."""
        data = await self._store.async_load() or {}
        self.items = {item["id"]: item for item in data.get("items", [])}
        self.actions_enabled = data.get("actions_enabled", True)
        self._unsub_battery = self._battery.async_add_listener(self._on_battery_change)

        battery_state = data.get("battery") or {}
        if (
            battery_state.get("source") == SOURCE_MANUAL
            and battery_state.get("mode", BATTERY_AUTO) != BATTERY_AUTO
            and self.actions_enabled
        ):
            await self._battery.async_set_mode(battery_state["mode"], SOURCE_MANUAL)

        now = dt_util.utcnow()
        for item in list(self.items.values()):
            if item["status"] not in OPEN_STATUSES:
                continue
            start = _parse_dt(item["start"], "start")
            end = _parse_dt(item["end"], "end") if item.get("end") else None
            if item["kind"] == KIND_BATTERY and end is not None and end <= now:
                item["status"] = STATUS_EXPIRED if item["status"] == STATUS_PENDING else STATUS_DONE
                continue
            if item["kind"] != KIND_BATTERY and start < now - timedelta(seconds=MISSED_GRACE_SECONDS):
                item["status"] = STATUS_EXPIRED
                item["error"] = "missed while Home Assistant was not running"
                self.hass.async_create_task(
                    self._notify(
                        "Geplante Aktion verpasst",
                        f"{self.describe(item)} wurde verpasst (HA war nicht aktiv).",
                    )
                )
                continue
            if item["kind"] == KIND_BATTERY and item["status"] == STATUS_ACTIVE:
                item["status"] = STATUS_PENDING  # re-activate below
            self._arm(item)
        self._purge_history()
        self._save()

    async def async_unload(self) -> None:
        """Cancel all timers (state stays persisted)."""
        for unsubs in self._timers.values():
            for unsub in unsubs:
                unsub()
        self._timers.clear()
        if self._unsub_battery:
            self._unsub_battery()
        await self._store.async_save(self._data())

    # ------------------------------------------------------------------ public

    def validate(self, item: dict[str, Any]) -> dict[str, Any]:
        """Validate and normalise a new item. Raises ScheduleError."""
        now = dt_util.utcnow()
        horizon = now + timedelta(hours=MAX_PLAN_HORIZON_HOURS)
        kind = item.get("kind")
        if kind not in (KIND_BATTERY, KIND_SERVICE, KIND_AGENT_RUN):
            raise ScheduleError(f"unknown kind {kind!r}")
        start = _parse_dt(item["start"], "start")
        if start > horizon:
            raise ScheduleError(f"start must be within {MAX_PLAN_HORIZON_HOURS}h")
        norm = {
            "id": item.get("id") or uuid.uuid4().hex[:10],
            "kind": kind,
            "status": STATUS_PENDING,
            "created": now.isoformat(),
            "task_id": item.get("task_id"),
            "task_name": item.get("task_name"),
            "run_id": item.get("run_id"),
            "reason": item.get("reason") or "",
            "start": start.isoformat(),
            "end": None,
        }
        if kind == KIND_BATTERY:
            mode = item.get("mode")
            if mode not in BATTERY_MODES or mode == BATTERY_AUTO:
                raise ScheduleError("mode must be one of normal, hold, charge")
            end = _parse_dt(item["end"], "end")
            if end <= start:
                raise ScheduleError("end must be after start")
            if end <= now:
                raise ScheduleError("window is already over")
            if end > horizon:
                raise ScheduleError(f"end must be within {MAX_PLAN_HORIZON_HOURS}h")
            norm.update(mode=mode, end=end.isoformat())
        else:
            if start < now - timedelta(minutes=1):
                raise ScheduleError("start must be in the future")
            if kind == KIND_AGENT_RUN and start < now + timedelta(minutes=MIN_FOLLOW_UP_MINUTES):
                raise ScheduleError(
                    f"follow-up runs must be at least {MIN_FOLLOW_UP_MINUTES} minutes in the future"
                )
            if kind == KIND_SERVICE:
                domain, service = item.get("domain"), item.get("service")
                if not domain or not service:
                    raise ScheduleError("domain and service are required")
                if not self.hass.services.has_service(domain, service):
                    raise ScheduleError(f"service {domain}.{service} does not exist")
                norm.update(
                    domain=domain,
                    service=service,
                    data=item.get("data") or {},
                    target=item.get("target") or {},
                )
            else:
                norm.update(note=item.get("note"))
        return norm

    def check_batch_overlap(self, items: list[dict[str, Any]]) -> None:
        """Reject overlapping battery windows inside one batch."""
        windows = sorted(
            (i for i in items if i["kind"] == KIND_BATTERY), key=lambda i: i["start"]
        )
        for prev, cur in zip(windows, windows[1:], strict=False):
            if _parse_dt(cur["start"], "start") < _parse_dt(prev["end"], "end"):
                raise ScheduleError(
                    f"battery windows overlap: {self.describe(prev)} / {self.describe(cur)}"
                )

    async def async_add(self, item: dict[str, Any]) -> dict[str, Any]:
        """Validate, store and arm a new item. Newer battery windows win."""
        pending = [i for i in self.items.values() if i["status"] in OPEN_STATUSES]
        if len(pending) >= MAX_PENDING_ITEMS:
            raise ScheduleError(f"too many planned items (max {MAX_PENDING_ITEMS})")
        norm = self.validate(item)
        if norm["kind"] == KIND_BATTERY:
            await self._resolve_battery_overlaps(norm)
        self.items[norm["id"]] = norm
        self._arm(norm)
        self._save()
        return norm

    async def async_cancel(
        self,
        item_id: str | None = None,
        task_id: str | None = None,
        cancel_all: bool = False,
        reason: str = "cancelled",
    ) -> list[str]:
        """Cancel open items by id, by task, or all. Returns cancelled ids."""
        cancelled: list[str] = []
        for item in list(self.items.values()):
            if item["status"] not in OPEN_STATUSES:
                continue
            if not (
                cancel_all
                or (item_id and item["id"] == item_id)
                or (task_id and item.get("task_id") == task_id)
            ):
                continue
            was_active = item["status"] == STATUS_ACTIVE
            self._disarm(item["id"])
            item["status"] = STATUS_CANCELLED
            item["error"] = reason
            cancelled.append(item["id"])
            if (
                was_active
                and item["kind"] == KIND_BATTERY
                and self._battery.source == item["id"]
            ):
                await self._battery.async_set_mode(BATTERY_AUTO, None)
        if cancelled:
            self._save()
        return cancelled

    async def async_set_actions_enabled(self, enabled: bool) -> None:
        """Kill switch. Disabling releases the battery back to EVCC."""
        self.actions_enabled = enabled
        if not enabled and self._battery.mode != BATTERY_AUTO:
            for item in self.items.values():
                if item["status"] == STATUS_ACTIVE and item["kind"] == KIND_BATTERY:
                    self._disarm(item["id"])
                    item["status"] = STATUS_SKIPPED
                    item["error"] = "actions disabled"
            await self._battery.async_set_mode(BATTERY_AUTO, None)
        self._save()

    def open_items(self, task_id: str | None = None) -> list[dict[str, Any]]:
        """Pending/active items sorted by start."""
        return sorted(
            (
                i
                for i in self.items.values()
                if i["status"] in OPEN_STATUSES
                and (task_id is None or i.get("task_id") == task_id)
            ),
            key=lambda i: i["start"],
        )

    def all_items(self) -> list[dict[str, Any]]:
        """All items (incl. recent history) sorted by start."""
        return sorted(self.items.values(), key=lambda i: i["start"])

    def next_item(self) -> dict[str, Any] | None:
        """Next pending item."""
        pending = [i for i in self.open_items() if i["status"] == STATUS_PENDING]
        return pending[0] if pending else None

    @staticmethod
    def describe(item: dict[str, Any]) -> str:
        """Short human readable description."""
        start = dt_util.as_local(_parse_dt(item["start"], "start")).strftime("%d.%m. %H:%M")
        if item["kind"] == KIND_BATTERY:
            end = dt_util.as_local(_parse_dt(item["end"], "end")).strftime("%H:%M")
            return f"Akku {item['mode']} {start}–{end}"
        if item["kind"] == KIND_SERVICE:
            return f"{item['domain']}.{item['service']} um {start}"
        return f"Agent-Run '{item.get('task_name') or item.get('task_id')}' um {start}"

    # ------------------------------------------------------------------ internals

    @staticmethod
    def _entity_for(item: dict[str, Any]) -> str | None:
        if item["kind"] == KIND_BATTERY:
            return BATTERY_ENTITY
        target = item.get("target") or {}
        entity = target.get("entity_id")
        if isinstance(entity, list):
            entity = entity[0] if entity else None
        return entity

    async def _resolve_battery_overlaps(self, new: dict[str, Any]) -> None:
        new_start = _parse_dt(new["start"], "start")
        new_end = _parse_dt(new["end"], "end")
        for old in list(self.items.values()):
            if old["kind"] != KIND_BATTERY or old["status"] not in OPEN_STATUSES:
                continue
            if old.get("run_id") and old.get("run_id") == new.get("run_id"):
                continue  # same batch was already checked
            old_start = _parse_dt(old["start"], "start")
            old_end = _parse_dt(old["end"], "end")
            if old_end <= new_start or old_start >= new_end:
                continue
            if old_start < new_start:
                old["end"] = new_start.isoformat()  # truncate older window
                self._disarm(old["id"])
                self._arm(old)
            elif old_end > new_end and old["status"] == STATUS_PENDING:
                old["start"] = new_end.isoformat()
                self._disarm(old["id"])
                self._arm(old)
            else:
                await self.async_cancel(item_id=old["id"], reason=f"replaced by {new['id']}")

    @callback
    def _arm(self, item: dict[str, Any]) -> None:
        self._disarm(item["id"])
        item_id = item["id"]
        start = _parse_dt(item["start"], "start")
        now = dt_util.utcnow()

        @callback
        def _fire_start(_now: datetime) -> None:
            self.hass.async_create_task(self._async_start(item_id))

        unsubs = []
        if start <= now:
            self.hass.async_create_task(self._async_start(item_id))
        else:
            unsubs.append(async_track_point_in_utc_time(self.hass, _fire_start, start))

        if item["kind"] == KIND_BATTERY:

            @callback
            def _fire_end(_now: datetime) -> None:
                self.hass.async_create_task(self._async_end(item_id))

            unsubs.append(
                async_track_point_in_utc_time(
                    self.hass, _fire_end, _parse_dt(item["end"], "end")
                )
            )
        self._timers[item_id] = unsubs

    @callback
    def _disarm(self, item_id: str) -> None:
        for unsub in self._timers.pop(item_id, []):
            unsub()

    async def _async_start(self, item_id: str) -> None:
        item = self.items.get(item_id)
        if item is None or item["status"] != STATUS_PENDING:
            return
        if not self.actions_enabled:
            item["status"] = STATUS_SKIPPED
            item["error"] = "actions disabled"
            self._log(f"Übersprungen (Agent darf nicht handeln): {self.describe(item)}", self._entity_for(item))
            self._disarm(item_id)
            self._save()
            return
        try:
            if item["kind"] == KIND_BATTERY:
                item["status"] = STATUS_ACTIVE
                await self._battery.async_set_mode(item["mode"], item_id)
            elif item["kind"] == KIND_SERVICE:
                await self.hass.services.async_call(
                    item["domain"],
                    item["service"],
                    item.get("data") or {},
                    blocking=True,
                    target=item.get("target") or None,
                )
                item["status"] = STATUS_DONE
            else:
                item["status"] = STATUS_DONE
                self._save()
                await self._run_agent(item["task_id"], item.get("note"))
        except Exception as err:  # noqa: BLE001 - report every failure
            _LOGGER.exception("Planned action %s failed", item_id)
            item["status"] = STATUS_FAILED
            item["error"] = str(err)
            self._disarm(item_id)
            self.hass.bus.async_fire(EVENT_ACTION_FAILED, {"entry_id": self._entry_id, **item})
            self._log(f"Fehlgeschlagen: {self.describe(item)} – {err}", self._entity_for(item))
            await self._notify("Geplante Aktion fehlgeschlagen", f"{self.describe(item)}: {err}")
        else:
            self.hass.bus.async_fire(EVENT_ACTION_EXECUTED, {"entry_id": self._entry_id, **item})
            verb = "Gestartet" if item["kind"] == KIND_BATTERY else "Ausgeführt"
            reason = f" – {item['reason']}" if item.get("reason") else ""
            self._log(f"{verb}: {self.describe(item)}{reason}", self._entity_for(item))
        self._save()

    async def _async_end(self, item_id: str) -> None:
        item = self.items.get(item_id)
        if item is None:
            return
        self._disarm(item_id)
        if item["status"] == STATUS_ACTIVE:
            item["status"] = STATUS_DONE
            if self._battery.source == item_id:
                await self._battery.async_set_mode(BATTERY_AUTO, None)
            self._log(f"Beendet: {self.describe(item)} – Akku zurück an EVCC", BATTERY_ENTITY)
        elif item["status"] == STATUS_PENDING:
            item["status"] = STATUS_EXPIRED
        self._save()

    @callback
    def _on_battery_change(
        self, mode: str, source: str | None, old_source: str | None
    ) -> None:
        """A manual change during a window wins and ends that window."""
        if not old_source or old_source == source:
            self._save()
            return
        item = self.items.get(old_source)
        if item and item["status"] == STATUS_ACTIVE:
            self._disarm(old_source)
            item["status"] = STATUS_OVERRIDDEN
            item["error"] = f"overridden ({mode}, {source or 'auto'})"
            self._log(f"Übersteuert: {self.describe(item)} (jetzt {mode})", BATTERY_ENTITY)
            if source == SOURCE_MANUAL or source is None:
                self.hass.async_create_task(
                    self._notify(
                        "Akku-Planung übersteuert",
                        f"{self.describe(item)} wurde manuell beendet (jetzt: {mode}).",
                    )
                )
        self._save()

    def _purge_history(self) -> None:
        cutoff = dt_util.utcnow() - timedelta(days=HISTORY_KEEP_DAYS)
        for item_id, item in list(self.items.items()):
            if item["status"] in OPEN_STATUSES:
                continue
            ref = item.get("end") or item["start"]
            if _parse_dt(ref, "ref") < cutoff:
                del self.items[item_id]

    def _data(self) -> dict[str, Any]:
        return {
            "items": list(self.items.values()),
            "actions_enabled": self.actions_enabled,
            "battery": self._battery.as_dict(),
        }

    @callback
    def _save(self) -> None:
        self._purge_history()
        self._store.async_delay_save(self._data, 1)
        async_dispatcher_send(self.hass, f"{SIGNAL_SCHEDULE_UPDATED}_{self._entry_id}")
