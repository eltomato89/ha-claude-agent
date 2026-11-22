"""Battery mode select – the single place where the battery mode is set in HA."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .battery import SOURCE_MANUAL
from .const import BATTERY_MODES, SIGNAL_BATTERY_UPDATED
from .entity import ClaudeAgentEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Set up the select."""
    async_add_entities([BatteryModeSelect(entry)])


class BatteryModeSelect(ClaudeAgentEntity, SelectEntity):
    """auto = EVCC decides; normal/hold/charge = external mode pushed to EVCC."""

    _attr_options = BATTERY_MODES
    _attr_icon = "mdi:home-battery"

    def __init__(self, entry: ConfigEntry) -> None:
        super().__init__(entry, "akkumodus")
        # keep the documented entity id select.claude_agent_akkumodus
        self.entity_id = "select.claude_agent_akkumodus"

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                f"{SIGNAL_BATTERY_UPDATED}_{self._entry.entry_id}",
                self.async_write_ha_state,
            )
        )

    @property
    def current_option(self) -> str:
        return self.runtime.battery.mode

    @property
    def extra_state_attributes(self) -> dict:
        b = self.runtime.battery
        return {
            "source": b.source,
            "evcc_simulated": b.simulated,
            "last_sync": b.last_sync,
            "last_error": b.last_error,
        }

    async def async_select_option(self, option: str) -> None:
        await self.runtime.battery.async_set_mode(option, SOURCE_MANUAL)
