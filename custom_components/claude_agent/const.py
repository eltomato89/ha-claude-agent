"""Constants for the Claude Agent integration."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "claude_agent"

# Main config entry
CONF_API_KEY: Final = "api_key"
CONF_MODEL: Final = "model"
CONF_EFFORT: Final = "effort"
CONF_MCP_URL: Final = "mcp_url"
CONF_EVCC_URL: Final = "evcc_url"
CONF_NOTIFY_TARGETS: Final = "notify_targets"
CONF_REFUSAL_FALLBACK: Final = "refusal_fallback"
CONF_BLOCKED_ENTITIES: Final = "blocked_entities"

# Task / conversation subentries
SUBENTRY_TASK: Final = "task"
SUBENTRY_CONVERSATION: Final = "conversation"

CONF_NAME: Final = "name"
CONF_PROMPT: Final = "prompt"
CONF_MAX_TURNS: Final = "max_turns"
CONF_MAX_TOKENS: Final = "max_tokens"
CONF_PERMISSIONS: Final = "permissions"
CONF_CONTEXT_ENTITIES: Final = "context_entities"
CONF_TOOL_ALLOW: Final = "tool_allow"
CONF_TOOL_DENY: Final = "tool_deny"
CONF_DRY_RUN: Final = "dry_run"
CONF_REPLACE_PLANS: Final = "replace_plans"

# Permission categories a task/conversation can be granted
PERM_READ: Final = "read"  # read-only ha-mcp tools
PERM_WRITE: Final = "write"  # ha-mcp tools that change state (call services ...)
PERM_SCHEDULE: Final = "schedule"  # schedule service calls / follow-up runs
PERM_BATTERY: Final = "battery"  # plan battery mode windows (via EVCC)
PERM_NOTIFY: Final = "notify"  # push notifications to the user
ALL_PERMISSIONS: Final = [PERM_READ, PERM_WRITE, PERM_SCHEDULE, PERM_BATTERY, PERM_NOTIFY]

MODELS: Final = ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"]
DEFAULT_MODEL: Final = "claude-opus-5-5"
EFFORTS: Final = ["low", "medium", "high", "xhigh", "max"]
DEFAULT_EFFORT: Final = "medium"
DEFAULT_MAX_TURNS: Final = 25
DEFAULT_MAX_TOKENS: Final = 16000

# USD per 1M tokens: input, output, cache read, cache write (5 min)
MODEL_PRICING: Final[dict[str, tuple[float, float, float, float]]] = {
    "claude-opus-5-5": (4.0, 20.0, 0.20, 5.0),
    "claude-sonnet-5-5": (2.0, 10.0, 0.10, 2.5),
    "claude-haiku-5-5": (0.10, 0.50, 0.01, 0.125),
}

# ha-mcp tools that are never offered unless explicitly allowed per task.
DEFAULT_TOOL_DENY: Final = [
    "ha_config_set_*",
    "ha_config_remove_*",
    "ha_config_delete_*",
    "*delete*",
    "*restart*",
    "*backup*",
]

# Tool-name fragments that mark an ha-mcp tool as "write" (changes state).
WRITE_TOOL_MARKERS: Final = (
    "call_service",
    "bulk_control",
    "set_",
    "_set",
    "create",
    "update",
    "remove",
    "delete",
    "enable",
    "disable",
    "reload",
    "restart",
    "trigger",
    "toggle",
    "turn_",
    "fire_event",
    "write",
)

# Battery
BATTERY_MODES: Final = ["auto", "normal", "hold", "charge"]
BATTERY_AUTO: Final = "auto"
BATTERY_HEARTBEAT_SECONDS: Final = 30

# Scheduler
STORAGE_VERSION: Final = 1
STORAGE_KEY: Final = f"{DOMAIN}.schedule"
MISSED_GRACE_SECONDS: Final = 600
MAX_PLAN_HORIZON_HOURS: Final = 48
MAX_PENDING_ITEMS: Final = 50
HISTORY_KEEP_DAYS: Final = 7

# Services
SERVICE_RUN_TASK: Final = "run_task"
SERVICE_CANCEL_SCHEDULED: Final = "cancel_scheduled"
SERVICE_CLEAR_BATTERY: Final = "clear_battery_override"

# Events
EVENT_RUN_FINISHED: Final = f"{DOMAIN}_run_finished"
EVENT_ACTION_EXECUTED: Final = f"{DOMAIN}_action_executed"
EVENT_ACTION_FAILED: Final = f"{DOMAIN}_action_failed"

# Dispatcher signals
SIGNAL_SCHEDULE_UPDATED: Final = f"{DOMAIN}_schedule_updated"
SIGNAL_BATTERY_UPDATED: Final = f"{DOMAIN}_battery_updated"
SIGNAL_RUN_UPDATED: Final = f"{DOMAIN}_run_updated"
SIGNAL_ACTIONS_ENABLED: Final = f"{DOMAIN}_actions_enabled"
