"""Config flow."""

from __future__ import annotations

from unittest.mock import patch

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.claude_agent.const import DOMAIN


async def test_user_flow(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    with patch("custom_components.claude_agent.config_flow._validate_api_key"):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"api_key": "sk-test"}
        )
    assert result["step_id"] == "settings"
    with patch("custom_components.claude_agent.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "mcp_url": "http://ha:9583/private_x",
                "evcc_url": "http://evcc:7070",
                "model": "claude-opus-5-5",
                "effort": "medium",
                "notify_targets": [],
                "blocked_entities": [],
                "refusal_fallback": True,
            },
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {"api_key": "sk-test"}
    assert result["options"]["evcc_url"] == "http://evcc:7070"


async def test_task_subentry(hass: HomeAssistant) -> None:
    from .conftest import make_entry

    entry = make_entry(hass, evcc_url="")
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, "task"), context={"source": "user"}
    )
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            "name": "Hinweise",
            "prompt": "Sag Bescheid wenn Fenster offen und Regen.",
            "permissions": ["read", "notify"],
            "context_entities": [],
            "model": "default",
            "effort": "low",
            "max_turns": 10,
            "max_tokens": 8192,
            "dry_run": False,
            "replace_plans": True,
            "tool_allow": [],
            "tool_deny": [],
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    sub = next(s for s in entry.subentries.values() if s.title == "Hinweise")
    assert "model" not in sub.data and sub.data["effort"] == "low"
    assert entry.runtime_data.find_task("hinweise") is not None
