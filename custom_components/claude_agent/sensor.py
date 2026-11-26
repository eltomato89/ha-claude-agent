"""Sensors: last run per task, next planned action, open plan."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .button import task_device
from .const import SIGNAL_RUN_UPDATED, SIGNAL_SCHEDULE_UPDATED
from .entity import ClaudeAgentEntity
from .runtime import ClaudeAgentRuntime
from .scheduler import Scheduler


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Set up sensors."""
    runtime: ClaudeAgentRuntime = entry.runtime_data
    async_add_entities([NextActionSensor(entry), OpenPlanSensor(entry), ActivitySensor(entry)])
    for sid, sub in runtime.tasks.items():
        async_add_entities([LastRunSensor(entry, sub)], config_subentry_id=sid)


class _ScheduleSensor(ClaudeAgentEntity, SensorEntity):
    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                f"{SIGNAL_SCHEDULE_UPDATED}_{self._entry.entry_id}",
                self.async_write_ha_state,
            )
        )


class NextActionSensor(_ScheduleSensor):
    """Time of the next planned action."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_icon = "mdi:clock-outline"

    def __init__(self, entry: ConfigEntry) -> None:
        super().__init__(entry, "next_action")

    @property
    def native_value(self) -> datetime | None:
        item = self.runtime.scheduler.next_item()
        return dt_util.parse_datetime(item["start"]) if item else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        item = self.runtime.scheduler.next_item()
        if not item:
            return {}
        return {"description": Scheduler.describe(item), "reason": item.get("reason"), "id": item["id"], "task": item.get("task_name")}


class OpenPlanSensor(_ScheduleSensor):
    """Number of open plan items; the items are in the attributes."""

    _attr_icon = "mdi:format-list-checks"

    def __init__(self, entry: ConfigEntry) -> None:
        super().__init__(entry, "open_plan")

    @property
    def native_value(self) -> int:
        return len(self.runtime.scheduler.open_items())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "items": [
                {
                    "id": i["id"],
                    "description": Scheduler.describe(i),
                    "status": i["status"],
                    "task": i.get("task_name"),
                    "reason": i.get("reason"),
                }
                for i in self.runtime.scheduler.open_items()
            ]
        }


class LastRunSensor(SensorEntity):
    """Status of the last run of a task; details in attributes."""

    _attr_has_entity_name = True
    _attr_translation_key = "last_run"
    _attr_icon = "mdi:robot-outline"

    def __init__(self, entry: ConfigEntry, sub: ConfigSubentry) -> None:
        self.runtime: ClaudeAgentRuntime = entry.runtime_data
        self._entry = entry
        self._task_id = sub.subentry_id
        self._attr_unique_id = f"{sub.subentry_id}_last_run"
        self._attr_device_info = task_device(entry, sub)

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                f"{SIGNAL_RUN_UPDATED}_{self._entry.entry_id}",
                self.async_write_ha_state,
            )
        )

    @property
    def native_value(self) -> str | None:
        """The decision of the last run (one line), not just ok/error."""
        run = self.runtime.last_runs.get(self._task_id)
        if not run:
            return None
        return (run.get("headline") or run.get("status") or "")[:255]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        run = self.runtime.last_runs.get(self._task_id) or {}
        attrs = {k: v for k, v in run.items() if k not in ("tool_calls", "headline")}
        if "summary" in attrs and attrs["summary"]:
            attrs["summary"] = attrs["summary"][:3000]
        attrs["tool_call_count"] = len(run.get("tool_calls", []))
        return attrs


class ActivitySensor(ClaudeAgentEntity, SensorEntity):
    """Time of the latest run; the last runs with their decisions are in `runs`."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_icon = "mdi:history"

    def __init__(self, entry: ConfigEntry) -> None:
        super().__init__(entry, "activity")

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                f"{SIGNAL_RUN_UPDATED}_{self._entry.entry_id}",
                self.async_write_ha_state,
            )
        )

    @property
    def native_value(self) -> datetime | None:
        runs = self.runtime.history.runs
        return dt_util.parse_datetime(runs[-1]["finished"]) if runs else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        runs = self.runtime.history.runs
        last = runs[-1] if runs else {}
        return {
            "last_task": last.get("task"),
            "last_decision": last.get("headline"),
            "runs": self.runtime.history.recent(15),
        }
