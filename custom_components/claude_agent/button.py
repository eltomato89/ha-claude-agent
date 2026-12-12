"""'Run now' button per task."""

from __future__ import annotations

import logging

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .runtime import ClaudeAgentRuntime

_LOGGER = logging.getLogger(__name__)


def task_device(entry: ConfigEntry, sub: ConfigSubentry) -> DeviceInfo:
    """Device per task, linked to the main device."""
    return DeviceInfo(
        identifiers={(DOMAIN, sub.subentry_id)},
        name=sub.title,
        manufacturer="Anthropic",
        model="Claude Agent Task",
        entry_type=DeviceEntryType.SERVICE,
        via_device_id=entry.runtime_data.main_device_id,
    )


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """One button per task subentry."""
    runtime: ClaudeAgentRuntime = entry.runtime_data
    for sid, sub in runtime.tasks.items():
        async_add_entities([RunTaskButton(entry, sub)], config_subentry_id=sid)


class RunTaskButton(ButtonEntity):
    """Run the task now."""

    _attr_has_entity_name = True
    _attr_translation_key = "run_now"
    _attr_icon = "mdi:play"

    def __init__(self, entry: ConfigEntry, sub: ConfigSubentry) -> None:
        self.runtime: ClaudeAgentRuntime = entry.runtime_data
        self._task_id = sub.subentry_id
        self._attr_unique_id = f"{sub.subentry_id}_run_now"
        self._attr_device_info = task_device(entry, sub)

    async def async_press(self) -> None:
        """Start the run in the background (runs can take minutes)."""

        async def _run() -> None:
            try:
                await self.runtime.async_run_task(self._task_id, trigger="button pressed")
            except (ValueError, RuntimeError) as err:
                _LOGGER.warning("%s", err)

        if self.runtime.find_task(self._task_id) is None:
            raise HomeAssistantError("Task no longer exists")
        self.hass.async_create_background_task(_run(), f"claude_agent run {self._task_id}")
