"""Persistent history of agent runs and of what the agent's plans actually did."""

from __future__ import annotations

import re
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.storage import Store

from .const import DOMAIN, STORAGE_VERSION

MAX_RUNS = 100
HEADLINE_MAX = 250


def extract_headline(text: str | None, status: str, error: str | None) -> str:
    """One-line decision from the agent's final text (first non-empty line)."""
    if status != "ok":
        prefix = {"refusal": "Abgelehnt", "max_turns": "Abgebrochen"}.get(status, "Fehler")
        return f"{prefix}: {error or status}"[:HEADLINE_MAX]
    for line in (text or "").splitlines():
        line = re.sub(r"^[#>*\-\s]+", "", line).replace("**", "").strip()
        line = re.sub(r"^(Entscheidung|Decision)\s*:\s*", "", line, flags=re.IGNORECASE)
        if line:
            if len(line) > HEADLINE_MAX:
                line = line[: HEADLINE_MAX - 1].rstrip() + "…"
            return line
    return "Run beendet (keine Zusammenfassung)"


class RunHistory:
    """Last runs of all tasks, persisted across restarts."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.history.{entry_id}"
        )
        self.runs: list[dict[str, Any]] = []

    async def async_load(self) -> None:
        data = await self._store.async_load() or {}
        self.runs = data.get("runs", [])

    @callback
    def add(self, run: dict[str, Any]) -> None:
        self.runs.append(run)
        del self.runs[:-MAX_RUNS]
        self._store.async_delay_save(lambda: {"runs": self.runs}, 1)

    async def async_flush(self) -> None:
        await self._store.async_save({"runs": self.runs})

    def latest_by_task(self) -> dict[str, dict[str, Any]]:
        latest: dict[str, dict[str, Any]] = {}
        for run in self.runs:
            if run.get("task_id"):
                latest[run["task_id"]] = run
        return latest

    def recent(self, limit: int = 15) -> list[dict[str, Any]]:
        """Newest first, compact (for sensor attributes / dashboard cards)."""
        out = []
        for run in reversed(self.runs[-limit:]):
            out.append(
                {
                    "time": run.get("finished"),
                    "task": run.get("task"),
                    "status": run.get("status"),
                    "decision": run.get("headline"),
                    "planned": [
                        p.get("description") or p.get("kind") for p in run.get("planned", [])
                    ],
                    "notified": bool(run.get("notifications")),
                    "dry_run": run.get("dry_run"),
                    "cost_usd": run.get("cost_usd"),
                }
            )
        return out
