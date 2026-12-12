"""Base entity."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import DOMAIN
from .runtime import ClaudeAgentRuntime


def main_device_info(entry: ConfigEntry) -> DeviceInfo:
    """The main 'Claude Agent' device; task and Assist devices hang off it."""
    return DeviceInfo(
        identifiers={(DOMAIN, entry.entry_id)},
        name="Claude Agent",
        manufacturer="Anthropic",
        model="Claude Agent",
        entry_type=DeviceEntryType.SERVICE,
    )


class ClaudeAgentEntity(Entity):
    """Entity attached to the main Claude Agent device."""

    _attr_has_entity_name = True

    def __init__(self, entry: ConfigEntry, key: str) -> None:
        self.runtime: ClaudeAgentRuntime = entry.runtime_data
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = main_device_info(entry)
