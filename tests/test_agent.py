"""Agent loop with a scripted Claude client."""

from __future__ import annotations

from datetime import timedelta

from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .conftest import EVCC, fake_client, make_entry, response, text_block, tool_block


async def _setup(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker):
    aioclient_mock.post(f"{EVCC}/api/batterymode/charge", text="3")
    aioclient_mock.delete(f"{EVCC}/api/batterymode", text="ok")
    hass.states.async_set("sensor.price", "0.21", {"today": [0.2, 0.3]})
    entry = make_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _iso(delta: timedelta) -> str:
    return dt_util.as_local(dt_util.utcnow() + delta).isoformat()


async def test_run_plans_battery_and_replaces_old_plan(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    entry = await _setup(hass, aioclient_mock)
    rt = entry.runtime_data
    task_id = next(iter(rt.tasks))
    old = await rt.scheduler.async_add({"kind": "battery", "mode": "charge",
        "start": dt_util.utcnow() + timedelta(hours=5), "end": dt_util.utcnow() + timedelta(hours=6),
        "task_id": task_id, "run_id": "old"})

    client, msgs = fake_client([
        response([text_block("Plane..."), tool_block("schedule_battery_mode", {
            "mode": "charge", "start": _iso(timedelta(hours=1)),
            "end": _iso(timedelta(hours=2)), "reason": "günstig"})], "tool_use"),
        response([text_block("Akku lädt morgen 1h aus dem Netz.")], "end_turn"),
    ])
    rt.client = client
    result = await hass.services.async_call(
        "claude_agent", "run_task", {"task": "akku-planung"}, blocking=True, return_response=True
    )
    assert result["status"] == "ok"
    assert result["summary"] == "Akku lädt morgen 1h aus dem Netz."
    assert len(result["planned"]) == 1
    assert result["replaced"] == [old["id"]]
    assert rt.scheduler.items[old["id"]]["status"] == "cancelled"
    assert result["cost_usd"] > 0

    first = msgs.requests[0]
    assert first["model"] == "claude-opus-5-5"
    assert first["output_config"] == {"effort": "medium"}
    assert first["fallbacks"] == "default"
    assert {t["name"] for t in first["tools"]} >= {"schedule_battery_mode", "notify_user", "list_schedule"}
    assert "schedule_action" in {t["name"] for t in first["tools"]}
    assert "sensor.price" in first["messages"][0]["content"]
    # second request carries the tool result
    tool_result = msgs.requests[1]["messages"][-1]["content"][0]
    assert tool_result["type"] == "tool_result" and not tool_result["is_error"]
    state = hass.states.get("sensor.akku_planung_last_run")
    assert state.state == "ok"


async def test_dry_run_plans_nothing(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    entry = await _setup(hass, aioclient_mock)
    rt = entry.runtime_data
    client, _ = fake_client([
        response([tool_block("schedule_battery_mode", {
            "mode": "charge", "start": _iso(timedelta(hours=1)),
            "end": _iso(timedelta(hours=2)), "reason": "x"}),
            tool_block("notify_user", {"title": "t", "message": "m"}, "t2")], "tool_use"),
        response([text_block("ok")], "end_turn"),
    ])
    rt.client = client
    result = await rt.async_run_task("Akku-Planung", dry_run=True)
    assert result["planned"][0]["status"] == "dry_run"
    assert rt.scheduler.open_items() == []
    assert result["notifications"] == [{"title": "t", "message": "m"}]


async def test_invalid_tool_input_is_reported_to_model(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    entry = await _setup(hass, aioclient_mock)
    rt = entry.runtime_data
    client, msgs = fake_client([
        response([tool_block("schedule_battery_mode", {
            "mode": "charge", "start": _iso(timedelta(hours=2)),
            "end": _iso(timedelta(hours=1)), "reason": "x"}),
            tool_block("schedule_action", {"at": _iso(timedelta(hours=1)), "domain": "number",
                "service": "set_value", "target": {"entity_id": "number.inverter_charge_power"},
                "data": {"value": 5000}, "reason": "x"}, "t2")], "tool_use"),
        response([text_block("done")], "end_turn"),
    ])
    rt.client = client
    hass.services.async_register("number", "set_value", lambda call: None)
    await rt.async_run_task("Akku-Planung")
    results = msgs.requests[1]["messages"][-1]["content"]
    assert all(r["is_error"] for r in results)
    assert "end must be after start" in results[0]["content"]
    assert "Not allowed" in results[1]["content"]
    assert rt.scheduler.open_items() == []


async def test_max_turns(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    entry = await _setup(hass, aioclient_mock)
    rt = entry.runtime_data
    client, _ = fake_client(
        [response([tool_block("list_schedule", {}, f"t{i}")], "tool_use") for i in range(5)]
    )
    rt.client = client
    result = await rt.async_run_task("Akku-Planung")
    assert result["status"] == "max_turns"


async def test_query_data_only_read_services(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    from homeassistant.core import SupportsResponse

    entry = await _setup(hass, aioclient_mock)
    rt = entry.runtime_data
    hass.services.async_register(
        "tibber", "get_prices",
        lambda call: {"prices": {"Home": [{"start_time": "2026-11-23T00:00:00+01:00", "price": 0.25}]}},
        supports_response=SupportsResponse.ONLY,
    )
    client, msgs = fake_client([
        response([tool_block("query_data", {"service": "tibber.get_prices"}),
                  tool_block("query_data", {"service": "switch.turn_on"}, "t2")], "tool_use"),
        response([text_block("ok")], "end_turn"),
    ])
    rt.client = client
    await rt.async_run_task("Akku-Planung")
    results = msgs.requests[1]["messages"][-1]["content"]
    assert not results[0]["is_error"] and "0.25" in results[0]["content"]
    assert results[1]["is_error"]


async def test_crash_sets_error_status(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    entry = await _setup(hass, aioclient_mock)
    rt = entry.runtime_data

    class Boom:
        async def create(self, **kwargs):
            raise RuntimeError("kaputt")

    from types import SimpleNamespace

    rt.client = SimpleNamespace(beta=SimpleNamespace(messages=Boom()))
    result = await rt.async_run_task("Akku-Planung")
    assert result["status"] == "error"
    assert "kaputt" in result["error"]
    assert hass.states.get("sensor.akku_planung_last_run").state == "error"
    # lock released: a second run is possible
    result = await rt.async_run_task("Akku-Planung")
    assert result["status"] == "error"


async def test_mcp_tools_snake_case_fields(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Newer mcp releases expose input_schema / is_error instead of camelCase."""
    from types import SimpleNamespace
    from unittest.mock import patch

    class SnakeTool(SimpleNamespace):
        def __getattr__(self, item):  # behave like pydantic: unknown attr -> AttributeError
            raise AttributeError(item)

    class FakeSession:
        def __init__(self, *_):
            self.tools = [
                SnakeTool(name="ha_get_state", description="get", input_schema={"type": "object", "properties": {"entity_id": {"type": "string"}}}),
                SnakeTool(name="ha_call_service", description="call", input_schema={"type": "object"}),
            ]

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        def anthropic_tools(self, allowed):
            from custom_components.claude_agent.mcp_client import McpSession

            return McpSession.anthropic_tools(self, allowed)

        async def call(self, name, args):
            return '{"state": "42"}', False

    entry = await _setup(hass, aioclient_mock)
    rt = entry.runtime_data
    rt.mcp_url = "http://mcp.test/mcp"
    client, msgs = fake_client([
        response([tool_block("ha_get_state", {"entity_id": "sensor.x"})], "tool_use"),
        response([text_block("ok")], "end_turn"),
    ])
    rt.client = client
    with patch("custom_components.claude_agent.agent.McpSession", FakeSession):
        result = await rt.async_run_task("Akku-Planung")
    assert result["status"] == "ok"
    names = {t["name"] for t in msgs.requests[0]["tools"]}
    assert "ha_get_state" in names and "ha_call_service" not in names  # no write permission
    schema = next(t for t in msgs.requests[0]["tools"] if t["name"] == "ha_get_state")["input_schema"]
    assert schema["properties"]["entity_id"]["type"] == "string"
