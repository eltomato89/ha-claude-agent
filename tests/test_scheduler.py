"""Scheduler + EVCC battery controller."""

from __future__ import annotations

from datetime import timedelta

from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant_custom_component.common import async_fire_time_changed
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from custom_components.claude_agent.scheduler import ScheduleError

from .conftest import EVCC, make_entry


def _calls(mock: AiohttpClientMocker, method: str, path: str) -> int:
    return sum(
        1 for c in mock.mock_calls if c[0].lower() == method and str(c[1]).endswith(path)
    )


async def _setup(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker):
    # EVCC's API names ("hold" is sent as "holddischarge" since EVCC 0.320)
    for mode in ("charge", "holddischarge", "normal"):
        aioclient_mock.post(f"{EVCC}/api/batterymode/{mode}", text=mode)
    aioclient_mock.delete(f"{EVCC}/api/batterymode", text="ok")
    entry = make_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_battery_window_heartbeat_and_release(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory
) -> None:
    entry = await _setup(hass, aioclient_mock)
    rt = entry.runtime_data
    now = dt_util.utcnow()
    item = await rt.scheduler.async_add(
        {"kind": "battery", "mode": "charge", "start": now + timedelta(minutes=10),
         "end": now + timedelta(minutes=20), "reason": "cheap", "task_id": "x"}
    )
    assert rt.scheduler.next_item()["id"] == item["id"]
    assert hass.states.get("sensor.claude_agent_next_action").state != "unknown"

    freezer.tick(timedelta(minutes=10, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert rt.battery.mode == "charge"
    assert hass.states.get("select.claude_agent_akkumodus").state == "charge"
    assert _calls(aioclient_mock, "post", "/api/batterymode/charge") == 1

    for _ in range(3):
        freezer.tick(timedelta(seconds=30))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    assert _calls(aioclient_mock, "post", "/api/batterymode/charge") == 4

    freezer.tick(timedelta(minutes=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert rt.battery.mode == "auto"
    assert _calls(aioclient_mock, "delete", "/api/batterymode") >= 1
    assert rt.scheduler.items[item["id"]]["status"] == "done"

    # no more heartbeats after release
    posts = _calls(aioclient_mock, "post", "/api/batterymode/charge")
    freezer.tick(timedelta(minutes=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert _calls(aioclient_mock, "post", "/api/batterymode/charge") == posts


async def test_manual_override_ends_window(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    entry = await _setup(hass, aioclient_mock)
    rt = entry.runtime_data
    now = dt_util.utcnow()
    item = await rt.scheduler.async_add(
        {"kind": "battery", "mode": "hold", "start": now, "end": now + timedelta(hours=1)}
    )
    await hass.async_block_till_done()
    assert rt.battery.mode == "hold"
    assert _calls(aioclient_mock, "post", "/api/batterymode/holddischarge") == 1
    assert _calls(aioclient_mock, "post", "/api/batterymode/hold") == 0
    assert rt.battery.last_error is None
    await hass.services.async_call(
        "select", "select_option",
        {"entity_id": "select.claude_agent_akkumodus", "option": "auto"}, blocking=True,
    )
    await hass.async_block_till_done()
    assert rt.battery.mode == "auto"
    assert rt.scheduler.items[item["id"]]["status"] == "overridden"


async def test_newer_window_truncates_older(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    entry = await _setup(hass, aioclient_mock)
    sch = entry.runtime_data.scheduler
    now = dt_util.utcnow()
    old = await sch.async_add({"kind": "battery", "mode": "charge",
        "start": now + timedelta(hours=1), "end": now + timedelta(hours=3)})
    new = await sch.async_add({"kind": "battery", "mode": "hold",
        "start": now + timedelta(hours=2), "end": now + timedelta(hours=4)})
    assert sch.items[old["id"]]["end"] == new["start"]
    covered = await sch.async_add({"kind": "battery", "mode": "normal",
        "start": now + timedelta(minutes=30), "end": now + timedelta(hours=5)})
    assert sch.items[old["id"]]["status"] == "cancelled"
    assert sch.items[new["id"]]["status"] == "cancelled"
    assert sch.items[covered["id"]]["status"] == "pending"


async def test_validation(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    entry = await _setup(hass, aioclient_mock)
    sch = entry.runtime_data.scheduler
    now = dt_util.utcnow()
    bad = [
        {"kind": "battery", "mode": "auto", "start": now, "end": now + timedelta(hours=1)},
        {"kind": "battery", "mode": "charge", "start": now + timedelta(hours=2), "end": now + timedelta(hours=1)},
        {"kind": "battery", "mode": "charge", "start": now + timedelta(hours=50), "end": now + timedelta(hours=51)},
        {"kind": "service", "start": now + timedelta(hours=1), "domain": "nope", "service": "x"},
        {"kind": "service", "start": now - timedelta(hours=1), "domain": "homeassistant", "service": "update_entity"},
        {"kind": "agent_run", "start": now + timedelta(minutes=5), "task_id": "x", "note": "loop"},
    ]
    for item in bad:
        try:
            sch.validate(item)
        except ScheduleError:
            continue
        raise AssertionError(f"accepted {item}")


async def test_kill_switch_releases_and_skips(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory
) -> None:
    entry = await _setup(hass, aioclient_mock)
    rt = entry.runtime_data
    now = dt_util.utcnow()
    await rt.scheduler.async_add({"kind": "battery", "mode": "hold", "start": now, "end": now + timedelta(hours=1)})
    later = await rt.scheduler.async_add({"kind": "battery", "mode": "charge",
        "start": now + timedelta(hours=2), "end": now + timedelta(hours=3)})
    await hass.async_block_till_done()
    assert rt.battery.mode == "hold"
    await hass.services.async_call("switch", "turn_off",
        {"entity_id": "switch.claude_agent_agent_may_act"}, blocking=True)
    assert rt.battery.mode == "auto"
    freezer.tick(timedelta(hours=2, minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert rt.scheduler.items[later["id"]]["status"] == "skipped"
    assert rt.battery.mode == "auto"


async def test_restore_after_restart(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    entry = await _setup(hass, aioclient_mock)
    rt = entry.runtime_data
    now = dt_util.utcnow()
    item = await rt.scheduler.async_add({"kind": "battery", "mode": "hold",
        "start": now - timedelta(minutes=1), "end": now + timedelta(hours=1)})
    await hass.async_block_till_done()
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    rt2 = entry.runtime_data
    assert rt2 is not rt
    assert rt2.battery.mode == "hold"
    assert rt2.scheduler.items[item["id"]]["status"] == "active"


async def test_follow_up_run_executes(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory
) -> None:
    from unittest.mock import AsyncMock, patch

    entry = await _setup(hass, aioclient_mock)
    rt = entry.runtime_data
    task_id = next(iter(rt.tasks))
    item = await rt.scheduler.async_add({"kind": "agent_run", "start": dt_util.utcnow() + timedelta(minutes=20),
        "task_id": task_id, "note": "Abend-Check"})
    with patch.object(type(rt), "async_run_task", AsyncMock(return_value={})) as run:
        freezer.tick(timedelta(minutes=21))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    run.assert_awaited_once()
    assert run.await_args.kwargs["extra_context"] == "Abend-Check"
    assert rt.scheduler.items[item["id"]]["status"] == "done"


async def test_executed_actions_go_to_logbook(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory
) -> None:
    from unittest.mock import patch

    entry = await _setup(hass, aioclient_mock)
    rt = entry.runtime_data
    hass.config.components.add("logbook")
    now = dt_util.utcnow()
    with patch("homeassistant.components.logbook.async_log_entry") as log_entry:
        await rt.scheduler.async_add({"kind": "battery", "mode": "charge", "start": now,
            "end": now + timedelta(minutes=30), "reason": "günstig"})
        await hass.async_block_till_done()
        freezer.tick(timedelta(minutes=31))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    messages = [c.args[2] for c in log_entry.call_args_list]
    assert any(m.startswith("Gestartet: Akku charge") and m.endswith("günstig") for m in messages)
    assert any(m.startswith("Beendet: Akku charge") for m in messages)
    assert all(c.kwargs["entity_id"] == "select.claude_agent_akkumodus" for c in log_entry.call_args_list)
