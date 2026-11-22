"""Kill switch: may the agent's plans be executed?"""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import ClaudeAgentEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Set up the switch."""
    async_add_entities([ActionsEnabledSwitch(entry)])


class ActionsEnabledSwitch(ClaudeAgentEntity, SwitchEntity):
    """Off = planned actions are skipped, battery goes back to EVCC, no new plans."""

    _attr_icon = "mdi:robot"

    def __init__(self, entry: ConfigEntry) -> None:
        super().__init__(entry, "actions_enabled")

    @property
    def is_on(self) -> bool:
        return self.runtime.scheduler.actions_enabled

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.runtime.scheduler.async_set_actions_enabled(True)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.runtime.scheduler.async_set_actions_enabled(False)
        self.async_write_ha_state()
