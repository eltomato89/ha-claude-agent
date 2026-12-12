"""Device registry: task and Assist devices hang off the main device."""

from __future__ import annotations

import pytest

from homeassistant.config_entries import ConfigSubentry, ConfigSubentryData
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from custom_components.claude_agent.const import DOMAIN

from .conftest import make_entry


async def test_child_devices_link_to_main_device(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    entry = make_entry(hass, evcc_url="")
    hass.config_entries.async_add_subentry(
        entry,
        ConfigSubentry(
            **ConfigSubentryData(
                subentry_type="conversation", title="Claude", unique_id=None,
                data={"prompt": "", "permissions": ["read"]},
            )
        ),
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    reg = dr.async_get(hass)
    main = reg.async_get_device_by_identifier((DOMAIN, entry.entry_id), entry.entry_id)
    assert main is not None
    children = [
        reg.async_get_device_by_identifier((DOMAIN, sid), entry.entry_id)
        for sid in entry.subentries
    ]
    assert len(children) == 2  # the task from make_entry and the Assist subentry
    for child in children:
        assert child is not None
        assert child.via_device_id == main.id

    # The deprecated DeviceInfo key `via_device` (removed in HA 2027.8) is not used.
    assert "deprecated `via_device`" not in caplog.text
