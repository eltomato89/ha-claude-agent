"""Assist conversation entity."""

from __future__ import annotations

from homeassistant.components import conversation
from homeassistant.config_entries import ConfigSubentryData
from homeassistant.core import Context, HomeAssistant

from .conftest import fake_client, make_entry, response, text_block, tool_block


async def test_chat_keeps_history(hass: HomeAssistant) -> None:
    entry = make_entry(hass, evcc_url="")
    hass.config_entries.async_add_subentry(
        entry,
        __import__("homeassistant.config_entries", fromlist=["ConfigSubentry"]).ConfigSubentry(
            **ConfigSubentryData(
                subentry_type="conversation", title="Claude", unique_id=None,
                data={"prompt": "", "permissions": ["read", "schedule"]},
            )
        ),
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    rt = entry.runtime_data
    client, msgs = fake_client([
        response([tool_block("list_schedule", {})], "tool_use"),
        response([text_block("Nichts geplant.")], "end_turn"),
        response([text_block("Gern.")], "end_turn"),
    ])
    rt.client = client
    agent_id = next(
        s.entity_id for s in hass.states.async_all("conversation") if "claude" in s.entity_id
    )
    result = await conversation.async_converse(
        hass, "Was ist geplant?", None, Context(), agent_id=agent_id
    )
    assert result.response.speech["plain"]["speech"] == "Nichts geplant."
    result2 = await conversation.async_converse(
        hass, "Danke", result.conversation_id, Context(), agent_id=agent_id
    )
    assert result2.response.speech["plain"]["speech"] == "Gern."
    # second turn carries the first exchange (user, assistant, tool result, assistant, user)
    assert len(msgs.requests[2]["messages"]) == 5
