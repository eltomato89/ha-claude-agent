"""Calendar showing the agent's plan (and recent history)."""

from __future__ import annotations

from datetime import datetime, timedelta

from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import SIGNAL_SCHEDULE_UPDATED
from .entity import ClaudeAgentEntity
from .scheduler import STATUS_CANCELLED

POINT_DURATION = timedelta(minutes=5)


def _summary(item: dict) -> str:
    if item["kind"] == "battery":
        return f"Akku {item['mode']}"
    if item["kind"] == "service":
        return f"{item['domain']}.{item['service']}"
    return f"Agent-Run {item.get('task_name') or ''}".strip()


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Set up the calendar."""
    async_add_entities([PlanCalendar(entry)])


class PlanCalendar(ClaudeAgentEntity, CalendarEntity):
    """All planned items as calendar events."""

    _attr_icon = "mdi:calendar-clock"

    def __init__(self, entry: ConfigEntry) -> None:
        super().__init__(entry, "plan")

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                f"{SIGNAL_SCHEDULE_UPDATED}_{self._entry.entry_id}",
                self.async_write_ha_state,
            )
        )

    def _events(self, include_cancelled: bool = False) -> list[CalendarEvent]:
        events = []
        for item in self.runtime.scheduler.all_items():
            if item["status"] == STATUS_CANCELLED and not include_cancelled:
                continue
            start = dt_util.as_local(dt_util.parse_datetime(item["start"]))
            end = (
                dt_util.as_local(dt_util.parse_datetime(item["end"]))
                if item.get("end")
                else start + POINT_DURATION
            )
            desc = [item.get("reason") or "", f"Status: {item['status']}", f"Task: {item.get('task_name')}", f"ID: {item['id']}"]
            if item.get("error"):
                desc.append(f"Info: {item['error']}")
            events.append(
                CalendarEvent(
                    start=start,
                    end=end,
                    summary=_summary(item),
                    description="\n".join(d for d in desc if d),
                    uid=item["id"],
                )
            )
        return events

    @property
    def event(self) -> CalendarEvent | None:
        now = dt_util.now()
        upcoming = [e for e in self._events() if e.end > now]
        return min(upcoming, key=lambda e: e.start) if upcoming else None

    async def async_get_events(
        self, hass: HomeAssistant, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        return [
            e for e in self._events(include_cancelled=True) if e.end > start_date and e.start < end_date
        ]
