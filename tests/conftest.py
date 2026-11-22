"""Fixtures."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.config_entries import ConfigSubentryData
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from custom_components.claude_agent.const import DOMAIN

EVCC = "http://evcc.test:7070"


@pytest.fixture(autouse=True)
async def auto_enable_custom_integrations(
    hass: HomeAssistant, enable_custom_integrations: None
) -> None:
    """Enable custom integrations and the core 'homeassistant' component."""
    assert await async_setup_component(hass, "homeassistant", {})


def make_entry(hass: HomeAssistant, **options: Any) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Claude Agent",
        data={"api_key": "sk-test"},
        options={
            "model": "claude-opus-5-5",
            "effort": "medium",
            "mcp_url": "",
            "evcc_url": EVCC,
            "notify_targets": [],
            "blocked_entities": ["number.inverter_charge_power"],
            "refusal_fallback": True,
            **options,
        },
        subentries_data=[
            ConfigSubentryData(
                subentry_type="task",
                title="Akku-Planung",
                unique_id=None,
                data={
                    "prompt": "Plane den Akku.",
                    "permissions": ["read", "schedule", "battery", "notify"],
                    "context_entities": ["sensor.price"],
                    "max_turns": 5,
                    "max_tokens": 4096,
                    "dry_run": False,
                    "replace_plans": True,
                },
            )
        ],
    )
    entry.add_to_hass(hass)
    return entry


class FakeMessages:
    """Replays scripted responses and records requests."""

    def __init__(self, responses: list[Any]) -> None:
        self.responses = list(responses)
        self.requests: list[dict[str, Any]] = []

    async def create(self, **kwargs: Any) -> Any:
        self.requests.append({**kwargs, "messages": list(kwargs["messages"])})
        return self.responses.pop(0)


def text_block(text: str) -> Any:
    return SimpleNamespace(type="text", text=text)


def tool_block(name: str, args: dict[str, Any], tid: str = "t1") -> Any:
    return SimpleNamespace(type="tool_use", name=name, input=args, id=tid)


def response(blocks: list[Any], stop: str) -> Any:
    return SimpleNamespace(
        content=blocks,
        stop_reason=stop,
        usage=SimpleNamespace(
            input_tokens=1000,
            output_tokens=200,
            cache_read_input_tokens=0,
            cache_creation_input_tokens=0,
        ),
    )


def fake_client(responses: list[Any]) -> tuple[Any, FakeMessages]:
    messages = FakeMessages(responses)
    return SimpleNamespace(beta=SimpleNamespace(messages=messages)), messages
