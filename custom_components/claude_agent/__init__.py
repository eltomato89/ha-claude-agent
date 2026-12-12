"""Claude Agent: an autonomous Claude agent for Home Assistant."""

from __future__ import annotations

import logging

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.exceptions import ConfigEntryNotReady, ServiceValidationError
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.typing import ConfigType

from .const import (
    BATTERY_AUTO,
    DOMAIN,
    SERVICE_CANCEL_SCHEDULED,
    SERVICE_CLEAR_BATTERY,
    SERVICE_RUN_TASK,
)
from .entity import main_device_info
from .runtime import ClaudeAgentRuntime

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [
    Platform.BUTTON,
    Platform.CALENDAR,
    Platform.CONVERSATION,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type ClaudeAgentConfigEntry = ConfigEntry[ClaudeAgentRuntime]

ATTR_ENTRY = "config_entry_id"

RUN_TASK_SCHEMA = vol.Schema(
    {
        vol.Required("task"): cv.string,
        vol.Optional("extra_context"): cv.string,
        vol.Optional("dry_run"): cv.boolean,
        vol.Optional(ATTR_ENTRY): cv.string,
    }
)
CANCEL_SCHEMA = vol.Schema(
    {
        vol.Optional("id"): cv.string,
        vol.Optional("task"): cv.string,
        vol.Optional("all", default=False): cv.boolean,
        vol.Optional(ATTR_ENTRY): cv.string,
    }
)
CLEAR_SCHEMA = vol.Schema({vol.Optional(ATTR_ENTRY): cv.string})


def _runtime(hass: HomeAssistant, call: ServiceCall) -> ClaudeAgentRuntime:
    entries = [
        e
        for e in hass.config_entries.async_entries(DOMAIN)
        if e.state is ConfigEntryState.LOADED
    ]
    if entry_id := call.data.get(ATTR_ENTRY):
        entries = [e for e in entries if e.entry_id == entry_id]
    if not entries:
        raise ServiceValidationError("No loaded Claude Agent entry found")
    return entries[0].runtime_data


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register services."""

    async def _run_task(call: ServiceCall) -> ServiceResponse:
        runtime = _runtime(hass, call)
        try:
            result = await runtime.async_run_task(
                call.data["task"],
                extra_context=call.data.get("extra_context"),
                dry_run=call.data.get("dry_run"),
                trigger="service call (automation/script)",
            )
        except (ValueError, RuntimeError) as err:
            raise ServiceValidationError(str(err)) from err
        return result if call.return_response else None

    async def _cancel(call: ServiceCall) -> ServiceResponse:
        runtime = _runtime(hass, call)
        task_id = None
        if task := call.data.get("task"):
            found = runtime.find_task(task)
            if found is None:
                raise ServiceValidationError(f"Unknown task {task!r}")
            task_id = found[0]
        if not (call.data.get("id") or task_id or call.data["all"]):
            raise ServiceValidationError("Give id, task or all: true")
        ids = await runtime.scheduler.async_cancel(
            item_id=call.data.get("id"),
            task_id=task_id,
            cancel_all=call.data["all"],
            reason="cancelled via service",
        )
        return {"cancelled": ids}

    async def _clear_battery(call: ServiceCall) -> None:
        runtime = _runtime(hass, call)
        await runtime.battery.async_set_mode(BATTERY_AUTO, None)

    hass.services.async_register(
        DOMAIN,
        SERVICE_RUN_TASK,
        _run_task,
        schema=RUN_TASK_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_CANCEL_SCHEDULED,
        _cancel,
        schema=CANCEL_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN, SERVICE_CLEAR_BATTERY, _clear_battery, schema=CLEAR_SCHEMA
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ClaudeAgentConfigEntry) -> bool:
    """Set up from a config entry."""
    runtime = ClaudeAgentRuntime(hass, entry)
    try:
        await runtime.async_setup()
    except Exception as err:
        raise ConfigEntryNotReady(str(err)) from err
    entry.runtime_data = runtime
    # Register the main device first: task and Assist devices link to it by its
    # device id (via_device_id), which only exists once the device is registered.
    runtime.main_device_id = (
        dr.async_get(hass)
        .async_get_or_create(config_entry_id=entry.entry_id, **main_device_info(entry))
        .id
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ClaudeAgentConfigEntry) -> bool:
    """Unload."""
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if ok:
        await entry.runtime_data.async_unload()
    return ok


async def _async_reload(hass: HomeAssistant, entry: ClaudeAgentConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)
