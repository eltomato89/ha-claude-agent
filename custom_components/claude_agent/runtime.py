"""Central runtime object of a Claude Agent config entry."""

from __future__ import annotations

import asyncio
from functools import partial
import json
import logging
from typing import Any
import uuid

import anthropic
import httpx

from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.httpx_client import create_async_httpx_client, get_async_client
from homeassistant.util import dt as dt_util

from .agent import AgentSettings, RunResult, async_run_agent
from .battery import BatteryController
from .const import (
    CONF_API_KEY,
    CONF_BLOCKED_ENTITIES,
    CONF_CONTEXT_ENTITIES,
    CONF_DRY_RUN,
    CONF_EFFORT,
    CONF_EVCC_URL,
    CONF_MAX_TOKENS,
    CONF_MAX_TURNS,
    CONF_MCP_URL,
    CONF_MODEL,
    CONF_NOTIFY_TARGETS,
    CONF_PERMISSIONS,
    CONF_PROMPT,
    CONF_REFUSAL_FALLBACK,
    CONF_REPLACE_PLANS,
    CONF_TOOL_ALLOW,
    CONF_TOOL_DENY,
    DEFAULT_EFFORT,
    DEFAULT_MAX_TOKENS,
    DEFAULT_MAX_TURNS,
    DEFAULT_MODEL,
    DEFAULT_TOOL_DENY,
    DOMAIN,
    EVENT_RUN_FINISHED,
    PERM_BATTERY,
    PERM_NOTIFY,
    PERM_READ,
    PERM_SCHEDULE,
    SIGNAL_RUN_UPDATED,
    SUBENTRY_CONVERSATION,
    SUBENTRY_TASK,
)
from .history import RunHistory, extract_headline
from .scheduler import Scheduler
from .tools import RunContext

_LOGGER = logging.getLogger(__name__)

MAX_CONTEXT_CHARS_PER_ENTITY = 30_000
CHAT_HISTORY_MAX_MESSAGES = 60
RUN_TIMEOUT_SECONDS = 900

BASE_PROMPT = """You are an autonomous home automation agent running inside Home Assistant.
You act on behalf of the household. You are triggered by automations, on a schedule
or by chat. Work carefully: read the current state before acting, prefer the least
invasive action, and never guess entity ids – look them up.

Rules:
- Planned actions are executed later by the integration without you. Plan them with
  the schedule_* tools; describe in `reason` why. Times must include the timezone offset.
- Each task run replaces the still-open plans of the same task, so always plan the
  complete schedule for the planning horizon, not only the changes.
- The home battery is controlled exclusively through schedule_battery_mode (it drives
  EVCC's external battery mode). Never write inverter or battery entities directly.
  Outside of planned windows EVCC controls the battery itself (e.g. it blocks
  discharging while an EV charges fast) – do not plan windows just to restate that.
- Only notify the user when it is useful; one concise message instead of many.
- Write all user-facing text (notifications, reasons, final summary) in the language
  of the task description.
- Finish with a short summary of what you found, decided and planned. The FIRST LINE of
  the summary must be one plain sentence (max. 200 characters, no markdown) stating your
  decision and its main reason, e.g. "Kein Netzladen: Ersparnis nur ca. 0,12 € (< 0,30 €)"
  or "Netzladen 03:00–04:00 geplant, Ersparnis ca. 0,45 €". It is shown to the user as the
  headline of this run."""


def _short_state(hass: HomeAssistant, entity_id: str) -> dict[str, Any]:
    state = hass.states.get(entity_id)
    if state is None:
        return {"entity_id": entity_id, "error": "not found"}
    data = {
        "entity_id": entity_id,
        "state": state.state,
        "attributes": dict(state.attributes),
        "last_changed": state.last_changed.isoformat(),
    }
    text = json.dumps(data, default=str, ensure_ascii=False)
    if len(text) > MAX_CONTEXT_CHARS_PER_ENTITY:
        data["attributes"] = {
            k: v
            for k, v in state.attributes.items()
            if len(json.dumps(v, default=str)) < 2000
        }
        data["note"] = "large attributes omitted; query them via tools if needed"
    return data


class ClaudeAgentRuntime:
    """Holds the API client, scheduler and battery controller of one entry."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        opts = {**entry.data, **entry.options}
        self.options = opts
        self.model: str = opts.get(CONF_MODEL, DEFAULT_MODEL)
        self.effort: str = opts.get(CONF_EFFORT, DEFAULT_EFFORT)
        self.mcp_url: str | None = opts.get(CONF_MCP_URL) or None
        self.refusal_fallback: bool = opts.get(CONF_REFUSAL_FALLBACK, True)
        self.notify_targets: list[str] = opts.get(CONF_NOTIFY_TARGETS, [])
        self.blocked_entities: list[str] = opts.get(CONF_BLOCKED_ENTITIES, [])
        self.client: anthropic.AsyncAnthropic
        self.battery = BatteryController(
            hass, entry.entry_id, opts.get(CONF_EVCC_URL) or None, self._on_evcc_error
        )
        self.scheduler = Scheduler(
            hass,
            entry.entry_id,
            self.battery,
            self._run_from_schedule,
            self.async_notify,
            self.log_event,
        )
        self.history = RunHistory(hass, entry.entry_id)
        # Device id of the main "Claude Agent" device, set during entry setup.
        self.main_device_id: str | None = None
        self.last_runs: dict[str, dict[str, Any]] = {}
        self._task_locks: dict[str, asyncio.Lock] = {}
        self._chats: dict[str, list[Any]] = {}
        self._mcp_http_client: httpx.AsyncClient | None = None

    @property
    def mcp_http_client(self) -> httpx.AsyncClient:
        """Shared httpx client for ha-mcp (HA-managed SSL context, closed on stop)."""
        if self._mcp_http_client is None:
            self._mcp_http_client = create_async_httpx_client(
                self.hass, timeout=httpx.Timeout(30.0, read=300.0)
            )
        return self._mcp_http_client

    async def async_setup(self) -> None:
        """Create the API client and load the schedule."""
        self.client = await self.hass.async_add_executor_job(
            partial(
                anthropic.AsyncAnthropic,
                api_key=self.entry.data[CONF_API_KEY],
                http_client=get_async_client(self.hass),
            )
        )
        await self.history.async_load()
        self.last_runs = self.history.latest_by_task()
        await self.scheduler.async_load()

    async def async_unload(self) -> None:
        """Stop timers and give the battery back to EVCC."""
        await self.scheduler.async_unload()
        await self.battery.async_shutdown()
        await self.history.async_flush()

    # ---------------------------------------------------------------- tasks

    @property
    def tasks(self) -> dict[str, ConfigSubentry]:
        """Task subentries by id."""
        return {
            sid: sub
            for sid, sub in self.entry.subentries.items()
            if sub.subentry_type == SUBENTRY_TASK
        }

    def find_task(self, name_or_id: str) -> tuple[str, str] | None:
        """Resolve a task by id or (case-insensitive) title."""
        for sid, sub in self.tasks.items():
            if name_or_id in (sid, sub.title) or sub.title.lower() == name_or_id.lower():
                return sid, sub.title
        return None

    def _settings(self, sub: ConfigSubentry, dry_run: bool) -> AgentSettings:
        data = sub.data
        return AgentSettings(
            model=data.get(CONF_MODEL) or self.model,
            effort=data.get(CONF_EFFORT) or self.effort,
            max_turns=int(data.get(CONF_MAX_TURNS, DEFAULT_MAX_TURNS)),
            max_tokens=int(data.get(CONF_MAX_TOKENS, DEFAULT_MAX_TOKENS)),
            permissions=set(data.get(CONF_PERMISSIONS, [PERM_READ, PERM_NOTIFY])),
            tool_allow=list(data.get(CONF_TOOL_ALLOW, [])),
            tool_deny=list(data.get(CONF_TOOL_DENY, DEFAULT_TOOL_DENY)),
        )

    def _system_prompt(self, sub: ConfigSubentry, permissions: set[str]) -> str:
        parts = [BASE_PROMPT]
        if self.blocked_entities:
            parts.append(
                "Entities you must never change directly: " + ", ".join(self.blocked_entities)
            )
        if PERM_BATTERY not in permissions:
            parts.append("You may not plan battery modes in this task.")
        parts.append(f"## Task: {sub.title}\n{sub.data.get(CONF_PROMPT, '')}")
        return "\n\n".join(parts)

    def _run_context_message(
        self,
        sub: ConfigSubentry,
        task_id: str,
        trigger: str,
        extra_context: str | None,
        dry_run: bool,
    ) -> str:
        now = dt_util.now()
        lines = [
            f"Current time: {now.isoformat(timespec='seconds')} ({now.strftime('%A')}, "
            f"timezone {self.hass.config.time_zone})",
            f"Trigger: {trigger}",
        ]
        if dry_run:
            lines.append("DRY RUN: nothing will be executed or sent; plan as usual.")
        lines.append(
            f"Battery mode now: {self.battery.mode}"
            + (f" (set by {self.battery.source})" if self.battery.source else " (EVCC decides)")
        )
        open_items = self.scheduler.open_items(task_id)
        if open_items:
            lines.append(
                "Open plans of this task (will be replaced by this run's plan):\n"
                + json.dumps(
                    [
                        {k: i.get(k) for k in ("id", "kind", "mode", "start", "end", "domain", "service", "reason")}
                        for i in open_items
                    ],
                    ensure_ascii=False,
                )
            )
        entities = sub.data.get(CONF_CONTEXT_ENTITIES) or []
        if entities:
            lines.append("Context entities (current state):")
            for entity_id in entities:
                lines.append(
                    json.dumps(_short_state(self.hass, entity_id), default=str, ensure_ascii=False)
                )
        if extra_context:
            lines.append(f"Additional context from the trigger:\n{extra_context}")
        lines.append("Carry out the task now.")
        return "\n\n".join(lines)

    async def async_run_task(
        self,
        task: str,
        extra_context: str | None = None,
        dry_run: bool | None = None,
        trigger: str = "service call",
    ) -> dict[str, Any]:
        """Run a task subentry. Returns a result summary."""
        found = self.find_task(task)
        if found is None:
            raise ValueError(f"Unknown task {task!r}")
        task_id, _title = found
        sub = self.tasks[task_id]
        if dry_run is None:
            dry_run = bool(sub.data.get(CONF_DRY_RUN, False))
        lock = self._task_locks.setdefault(task_id, asyncio.Lock())
        if lock.locked():
            raise RuntimeError(f"Task {sub.title} is already running")

        async with lock:
            run_id = uuid.uuid4().hex[:8]
            settings = self._settings(sub, dry_run)
            if not self.scheduler.actions_enabled:
                settings.permissions -= {PERM_SCHEDULE, PERM_BATTERY}
            ctx = RunContext(
                run_id=run_id,
                task_id=task_id,
                task_name=sub.title,
                permissions=settings.permissions,
                dry_run=dry_run,
            )
            started = dt_util.now().isoformat()
            self.last_runs[task_id] = {
                "status": "running",
                "headline": "Läuft …",
                "started": started,
                "trigger": trigger,
                "task": sub.title,
                "task_id": task_id,
            }
            async_dispatcher_send(self.hass, f"{SIGNAL_RUN_UPDATED}_{self.entry.entry_id}")

            try:
                async with asyncio.timeout(RUN_TIMEOUT_SECONDS):
                    result = await async_run_agent(
                        self,
                        settings,
                        self._system_prompt(sub, settings.permissions),
                        [
                            {
                                "role": "user",
                                "content": self._run_context_message(
                                    sub, task_id, trigger, extra_context, dry_run
                                ),
                            }
                        ],
                        ctx,
                    )
            except TimeoutError:
                _LOGGER.error("Run %s of %s timed out", run_id, sub.title)
                result = RunResult(
                    "error", "", [], {}, 0.0, [], RUN_TIMEOUT_SECONDS,
                    error=f"timeout after {RUN_TIMEOUT_SECONDS // 60} min",
                )
            except Exception as err:
                _LOGGER.exception("Run %s of %s crashed", run_id, sub.title)
                result = RunResult(
                    "error", "", [], {}, 0.0, [], 0.0, error=f"{type(err).__name__}: {err}"
                )

            replaced: list[str] = []
            if (
                result.status == "ok"
                and not dry_run
                and sub.data.get(CONF_REPLACE_PLANS, True)
            ):
                for item in self.scheduler.open_items(task_id):
                    if item.get("run_id") != run_id:
                        replaced += await self.scheduler.async_cancel(
                            item_id=item["id"], reason=f"replaced by run {run_id}"
                        )

            summary = self._summarize(result, ctx, replaced, settings.model)
            summary.update(started=started, trigger=trigger, task_id=task_id)
            self.last_runs[task_id] = summary
            self.history.add(summary)
            self.log_event(
                f"{sub.title}: {summary['headline']}"
                + (" (Testmodus)" if dry_run else ""),
                self._last_run_entity_id(task_id),
            )
            async_dispatcher_send(self.hass, f"{SIGNAL_RUN_UPDATED}_{self.entry.entry_id}")
            self.hass.bus.async_fire(
                EVENT_RUN_FINISHED,
                {"entry_id": self.entry.entry_id, "task": sub.title, "task_id": task_id, **{
                    k: summary[k] for k in ("run_id", "status", "summary", "error", "cost_usd", "dry_run")
                }},
            )
            if result.status != "ok":
                await self.async_notify(
                    f"Claude: {sub.title} fehlgeschlagen",
                    result.error or result.status,
                )
            return summary

    @staticmethod
    def _summarize(
        result: RunResult, ctx: RunContext, replaced: list[str], model: str
    ) -> dict[str, Any]:
        return {
            "run_id": ctx.run_id,
            "task": ctx.task_name,
            "headline": extract_headline(result.text, result.status, result.error),
            "status": result.status,
            "error": result.error,
            "dry_run": ctx.dry_run,
            "summary": result.text,
            "planned": [
                {
                    **{k: v for k, v in i.items() if k in ("id", "kind", "mode", "start", "end", "domain", "service", "target", "data", "reason", "status")},
                    "description": Scheduler.describe(i),
                }
                for i in ctx.planned
            ],
            "replaced": replaced,
            "notifications": ctx.notifications,
            "tool_calls": result.tool_calls,
            "model": model,
            "usage": result.usage,
            "cost_usd": result.cost_usd,
            "duration_s": round(result.duration_s, 1),
            "finished": dt_util.now().isoformat(),
        }

    async def _run_from_schedule(self, task_id: str, note: str | None) -> None:
        try:
            await self.async_run_task(task_id, extra_context=note, trigger="scheduled follow-up run")
        except (ValueError, RuntimeError) as err:
            _LOGGER.warning("Scheduled run skipped: %s", err)

    # ---------------------------------------------------------------- chat

    async def async_chat(
        self, sub: ConfigSubentry, conversation_id: str, text: str
    ) -> str:
        """One chat turn (keeps raw history incl. thinking blocks per conversation)."""
        settings = self._settings(sub, dry_run=False)
        if not self.scheduler.actions_enabled:
            settings.permissions -= {PERM_SCHEDULE, PERM_BATTERY}
        history = self._chats.get(conversation_id, [])
        now = dt_util.now()
        user_text = (
            f"[{now.isoformat(timespec='minutes')}, battery mode: {self.battery.mode}]\n{text}"
        )
        ctx = RunContext(
            run_id=uuid.uuid4().hex[:8],
            task_id=None,
            task_name=sub.title,
            permissions=settings.permissions,
            dry_run=False,
        )
        system = (
            BASE_PROMPT
            + "\n\nYou are talking to the user via Home Assistant Assist. Answer briefly "
            "(it may be read aloud), in the user's language.\n\n"
            + sub.data.get(CONF_PROMPT, "")
        )
        try:
            async with asyncio.timeout(RUN_TIMEOUT_SECONDS):
                result = await async_run_agent(
                    self, settings, system, [*history, {"role": "user", "content": user_text}], ctx
                )
        except Exception as err:
            _LOGGER.exception("Chat turn failed")
            return f"Fehler: {type(err).__name__}: {err}"
        if result.status in ("ok", "max_turns"):
            self._chats[conversation_id] = result.messages[-CHAT_HISTORY_MAX_MESSAGES:]
            while self._chats[conversation_id] and not (
                self._chats[conversation_id][0]["role"] == "user"
                and isinstance(self._chats[conversation_id][0]["content"], str)
            ):
                self._chats[conversation_id].pop(0)
        if result.status != "ok" and not result.text:
            return f"Fehler: {result.error or result.status}"
        return result.text

    # ---------------------------------------------------------------- helpers

    def service_allowed(
        self,
        domain: str,
        service: str,
        target: dict[str, Any] | None,
        data: dict[str, Any] | None,
    ) -> bool:
        """Block services that would bypass the battery/EVCC coordination."""
        if domain in (DOMAIN, "homeassistant") and service in ("stop", "restart"):
            return False
        if domain == "select" and f"select.{DOMAIN}_akkumodus" in json.dumps(target or data or {}):
            return False
        payload = json.dumps([target or {}, data or {}], default=str)
        return not any(entity in payload for entity in self.blocked_entities)

    def mcp_call_allowed(self, arguments: dict[str, Any]) -> bool:
        """Reject MCP tool calls that touch blocked entities."""
        if not self.blocked_entities:
            return True
        payload = json.dumps(arguments, default=str)
        return not any(entity in payload for entity in self.blocked_entities)

    def _last_run_entity_id(self, task_id: str) -> str | None:
        return er.async_get(self.hass).async_get_entity_id(
            "sensor", DOMAIN, f"{task_id}_last_run"
        )

    @callback
    def log_event(self, message: str, entity_id: str | None = None) -> None:
        """Write an entry to the Home Assistant logbook (Aktivität)."""
        if "logbook" not in self.hass.config.components:
            _LOGGER.info("%s", message)
            return
        from homeassistant.components.logbook import async_log_entry  # noqa: PLC0415

        async_log_entry(
            self.hass, "Claude Agent", message, domain=DOMAIN, entity_id=entity_id
        )

    async def async_notify(self, title: str, message: str, priority: str = "normal") -> None:
        """Push to the configured companion apps (fallback: persistent notification)."""
        data: dict[str, Any] = {"title": title, "message": message}
        if priority == "high":
            data["data"] = {
                "push": {"interruption-level": "time-sensitive"},
                "priority": "high",
                "ttl": 0,
            }
        targets = [t.removeprefix("notify.") for t in self.notify_targets]
        sent = False
        for target in targets:
            if not self.hass.services.has_service("notify", target):
                _LOGGER.warning("notify.%s does not exist", target)
                continue
            try:
                await self.hass.services.async_call("notify", target, data, blocking=True)
                sent = True
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Sending notification via notify.%s failed", target)
        if not sent:
            await self.hass.services.async_call(
                "persistent_notification",
                "create",
                {"title": title, "message": message},
                blocking=True,
            )

    @callback
    def _on_evcc_error(self, error: str) -> None:
        self.hass.async_create_task(
            self.async_notify(
                "EVCC nicht erreichbar",
                f"Der Akkumodus {self.battery.mode} konnte nicht an EVCC übertragen werden: {error}",
                "high",
            )
        )

    @property
    def subentries_conversation(self) -> list[ConfigSubentry]:
        """Conversation subentries."""
        return [
            s for s in self.entry.subentries.values() if s.subentry_type == SUBENTRY_CONVERSATION
        ]
