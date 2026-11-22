"""Built-in tools offered to the agent in addition to the ha-mcp tools."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from typing import TYPE_CHECKING, Any

from homeassistant.util import dt as dt_util

from .const import PERM_BATTERY, PERM_NOTIFY, PERM_READ, PERM_SCHEDULE
from .scheduler import KIND_AGENT_RUN, KIND_BATTERY, KIND_SERVICE, ScheduleError

if TYPE_CHECKING:
    from .runtime import ClaudeAgentRuntime


@dataclass
class RunContext:
    """State of one agent run that the built-in tools need."""

    run_id: str
    task_id: str | None
    task_name: str
    permissions: set[str]
    dry_run: bool
    planned: list[dict[str, Any]] = field(default_factory=list)
    notifications: list[dict[str, Any]] = field(default_factory=list)


# Services that only return data and are therefore safe for read permission.
READ_SERVICES = (
    "tibber.get_prices",
    "weather.get_forecasts",
    "solcast_solar.query_forecast_data",
    "calendar.get_events",
    "todo.get_items",
    "energy.get_fossil_energy_consumption",
)
MAX_QUERY_CHARS = 60_000

_DT = "ISO 8601 with timezone offset, e.g. 2026-11-23T12:15:00+01:00"

BUILTIN_TOOLS: dict[str, tuple[str, dict[str, Any]]] = {
    "schedule_battery_mode": (
        PERM_BATTERY,
        {
            "description": (
                "Plan a home battery mode window. The integration sets EVCC's external "
                "battery mode for [start, end) and hands control back to EVCC afterwards. "
                "Modes: 'charge' = charge from grid, 'hold' = block discharging, "
                "'normal' = force normal operation (overrides EVCC's own logic). "
                "Several windows of one run must not overlap. A window that overlaps a "
                "window planned earlier replaces it for the overlapping time."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "mode": {"type": "string", "enum": ["charge", "hold", "normal"]},
                    "start": {"type": "string", "description": _DT},
                    "end": {"type": "string", "description": _DT},
                    "reason": {"type": "string", "description": "Short justification (shown to the user)"},
                },
                "required": ["mode", "start", "end", "reason"],
                "additionalProperties": False,
            },
        },
    ),
    "schedule_action": (
        PERM_SCHEDULE,
        {
            "description": (
                "Plan a Home Assistant service call at a specific time (executed without "
                "you). Do not use this for the home battery; use schedule_battery_mode."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "at": {"type": "string", "description": _DT},
                    "domain": {"type": "string", "description": "e.g. 'switch'"},
                    "service": {"type": "string", "description": "e.g. 'turn_on'"},
                    "target": {
                        "type": "object",
                        "description": "e.g. {\"entity_id\": \"switch.pool_pump\"}",
                    },
                    "data": {"type": "object", "description": "Service data"},
                    "reason": {"type": "string"},
                },
                "required": ["at", "domain", "service", "reason"],
                "additionalProperties": False,
            },
        },
    ),
    "schedule_agent_run": (
        PERM_SCHEDULE,
        {
            "description": (
                "Plan a follow-up run of this task (or another task by name) at a later "
                "time, e.g. to re-plan when a forecast update is expected. The note is "
                "passed to that run as extra context."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "at": {"type": "string", "description": _DT},
                    "task": {"type": "string", "description": "Task name; default: this task"},
                    "note": {"type": "string"},
                },
                "required": ["at", "note"],
                "additionalProperties": False,
            },
        },
    ),
    "query_data": (
        PERM_READ,
        {
            "description": (
                "Call a read-only Home Assistant service that returns data, e.g. "
                "tibber.get_prices (electricity prices, optional data {start, end}), "
                "weather.get_forecasts (target entity_id, data {type: hourly|daily}), "
                "solcast_solar.query_forecast_data (data {start_date_time, end_date_time}), "
                "calendar.get_events. Allowed services: " + ", ".join(READ_SERVICES) + "."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "service": {"type": "string", "description": "domain.service"},
                    "target": {"type": "object"},
                    "data": {"type": "object"},
                },
                "required": ["service"],
                "additionalProperties": False,
            },
        },
    ),
    "list_schedule": (
        "",
        {
            "description": "List planned (pending/active) actions of all tasks.",
            "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    ),
    "cancel_scheduled": (
        PERM_SCHEDULE,
        {
            "description": "Cancel a planned action by its id (see list_schedule).",
            "input_schema": {
                "type": "object",
                "properties": {"id": {"type": "string"}},
                "required": ["id"],
                "additionalProperties": False,
            },
        },
    ),
    "notify_user": (
        PERM_NOTIFY,
        {
            "description": (
                "Send a push notification to the user's phone(s). Only use it when there "
                "is something the user should know or do; keep it short."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "message": {"type": "string"},
                    "priority": {"type": "string", "enum": ["normal", "high"]},
                },
                "required": ["title", "message"],
                "additionalProperties": False,
            },
        },
    ),
}


def builtin_tool_definitions(permissions: set[str]) -> list[dict[str, Any]]:
    """Anthropic tool definitions for the granted permissions (stable order)."""
    tools = []
    for name, (perm, spec) in BUILTIN_TOOLS.items():
        if perm and perm not in permissions:
            continue
        if name == "cancel_scheduled" and not permissions & {PERM_SCHEDULE, PERM_BATTERY}:
            continue
        tools.append({"name": name, **spec})
    return tools


def _item_view(item: dict[str, Any]) -> dict[str, Any]:
    view = {k: v for k, v in item.items() if v not in (None, "", {}) and k != "created"}
    for key in ("start", "end"):
        if view.get(key):
            parsed = dt_util.parse_datetime(view[key])
            if parsed:
                view[key] = dt_util.as_local(parsed).isoformat(timespec="minutes")
    return view


async def _query_data(runtime: ClaudeAgentRuntime, args: dict[str, Any]) -> tuple[str, bool]:
    service_id = args.get("service", "")
    if service_id not in READ_SERVICES:
        return f"Not allowed. Allowed services: {', '.join(READ_SERVICES)}", True
    domain, service = service_id.split(".", 1)
    hass = runtime.hass
    if not hass.services.has_service(domain, service):
        return f"Service {service_id} is not available in this Home Assistant", True
    try:
        response = await hass.services.async_call(
            domain,
            service,
            args.get("data") or {},
            blocking=True,
            target=args.get("target") or None,
            return_response=True,
        )
    except Exception as err:  # noqa: BLE001 - surface to the model
        return f"{service_id} failed: {err}", True
    text = json.dumps(response, default=str, ensure_ascii=False)
    if len(text) > MAX_QUERY_CHARS:
        text = (
            text[:MAX_QUERY_CHARS]
            + f"... [cut at {MAX_QUERY_CHARS} of {len(text)} characters; narrow the time range]"
        )
    return text, False


async def async_call_builtin(
    runtime: ClaudeAgentRuntime, ctx: RunContext, name: str, args: dict[str, Any]
) -> tuple[str, bool]:
    """Execute a built-in tool. Returns (result text, is_error)."""
    scheduler = runtime.scheduler
    try:
        if name == "list_schedule":
            items = [_item_view(i) for i in scheduler.open_items()]
            items += [_item_view(i) for i in ctx.planned if i.get("status") == "dry_run"]
            return json.dumps(items, ensure_ascii=False) if items else "Nothing planned.", False

        if name == "query_data":
            return await _query_data(runtime, args)

        if name == "cancel_scheduled":
            if ctx.dry_run:
                return f"[dry run] would cancel {args['id']}", False
            ids = await scheduler.async_cancel(item_id=args["id"], reason=f"cancelled by {ctx.task_name}")
            return (f"Cancelled {args['id']}", False) if ids else (f"No open item {args['id']}", True)

        if name == "notify_user":
            ctx.notifications.append(args)
            if ctx.dry_run:
                return "[dry run] notification not sent", False
            await runtime.async_notify(args["title"], args["message"], args.get("priority", "normal"))
            return "Notification sent.", False

        if name == "schedule_battery_mode":
            item = {
                "kind": KIND_BATTERY,
                "mode": args["mode"],
                "start": args["start"],
                "end": args["end"],
                "reason": args.get("reason"),
            }
        elif name == "schedule_action":
            item = {
                "kind": KIND_SERVICE,
                "start": args["at"],
                "domain": args["domain"],
                "service": args["service"],
                "target": args.get("target"),
                "data": args.get("data"),
                "reason": args.get("reason"),
            }
            if not runtime.service_allowed(args["domain"], args["service"], args.get("target"), args.get("data")):
                return (
                    "Not allowed: battery/inverter control must go through "
                    "schedule_battery_mode, and this service is blocked.",
                    True,
                )
        elif name == "schedule_agent_run":
            task_id = ctx.task_id
            task_name = ctx.task_name
            if args.get("task"):
                found = runtime.find_task(args["task"])
                if found is None:
                    return f"Unknown task {args['task']!r}", True
                task_id, task_name = found
            if task_id is None:
                return "Follow-up runs are only possible for tasks.", True
            item = {
                "kind": KIND_AGENT_RUN,
                "start": args["at"],
                "note": args.get("note"),
                "reason": args.get("note"),
                "task_id": task_id,
                "task_name": task_name,
            }
        else:
            return f"Unknown tool {name}", True

        item.setdefault("task_id", ctx.task_id)
        item.setdefault("task_name", ctx.task_name)
        item["run_id"] = ctx.run_id
        norm = scheduler.validate(item)
        scheduler.check_batch_overlap([*ctx.planned, norm])
        if ctx.dry_run:
            norm["status"] = "dry_run"
            ctx.planned.append(norm)
            return f"[dry run] planned (not executed): {scheduler.describe(norm)} id={norm['id']}", False
        stored = await scheduler.async_add(norm)
        ctx.planned.append(stored)
        return f"Planned: {scheduler.describe(stored)} id={stored['id']}", False
    except ScheduleError as err:
        return f"Rejected: {err}", True
    except KeyError as err:
        return f"Missing argument {err}", True
