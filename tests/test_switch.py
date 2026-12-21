"""Test the wemportal switch platform."""
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.components.switch import SwitchDeviceClass
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import (
    MockConfigEntry,
    load_json_object_fixture,
)

from custom_components.wemportal.const import DOMAIN
from custom_components.wemportal.switch import WemPortalSwitch

DEVICE_ID = "1234"
SWITCH_KEY = "Warmwasser-Push"


def _make_switch(value: Any) -> WemPortalSwitch:
    """Create a WemPortalSwitch instance with mocked coordinator and config entry."""
    entity_data = load_json_object_fixture("api_data.json")[DEVICE_ID][SWITCH_KEY]
    entity_data["value"] = value

    coordinator = MagicMock()
    coordinator.data = {DEVICE_ID: {SWITCH_KEY: dict(entity_data)}}
    coordinator.api.api_version = "1.2.3"

    config_entry = MagicMock()
    config_entry.entry_id = "test_entry"
    config_entry.runtime_data.hub_device_id = "hub_1"

    return WemPortalSwitch(coordinator, config_entry, DEVICE_ID, SWITCH_KEY, entity_data)


def test_switch_device_class_and_no_unit_attr() -> None:
    """Test WemPortalSwitch uses SwitchDeviceClass.SWITCH and omits _attr_unit."""
    switch = _make_switch(0.0)

    assert switch.device_class is SwitchDeviceClass.SWITCH
    assert not hasattr(switch, "_attr_unit")


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param(1, True, id="int_1"),
        pytest.param(1.0, True, id="float_1"),
        pytest.param(True, True, id="bool_true"),
        pytest.param("on", True, id="str_on"),
        pytest.param("ON", True, id="str_ON"),
        pytest.param("ein", True, id="str_ein"),
        pytest.param("1.0", True, id="str_1_0"),
        pytest.param(0, False, id="int_0"),
        pytest.param(0.0, False, id="float_0"),
        pytest.param(False, False, id="bool_false"),
        pytest.param("off", False, id="str_off"),
        pytest.param(None, None, id="none"),
        pytest.param(object(), False, id="unexpected_object"),
    ],
)
def test_switch_is_on_consistent_init_and_update(
    value: Any,
    expected: bool | None,
) -> None:
    """Test is_on matches between __init__ and _handle_coordinator_update."""
    switch = _make_switch(value)
    assert switch.is_on is expected

    # Toggle to a different value first, then update back to the target value.
    switch.coordinator.data[DEVICE_ID][SWITCH_KEY]["value"] = None if expected is not None else 1
    with patch.object(switch, "async_write_ha_state"):
        switch._handle_coordinator_update()
        assert switch.is_on is (None if expected is not None else True)

        switch.coordinator.data[DEVICE_ID][SWITCH_KEY]["value"] = value
        switch._handle_coordinator_update()
    assert switch.is_on is expected


async def test_switch_turn_on_and_off() -> None:
    """Test async_turn_on and async_turn_off call _async_change_value and update is_on."""
    switch = _make_switch(0.0)
    assert switch.is_on is False

    with (
        patch.object(switch, "_async_change_value", new_callable=AsyncMock) as mock_change,
        patch.object(switch, "async_write_ha_state") as mock_write,
    ):
        await switch.async_turn_on()
        mock_change.assert_awaited_once_with(1.0)
        assert switch.is_on is True
        mock_write.assert_called_once()

        mock_change.reset_mock()
        mock_write.reset_mock()

        await switch.async_turn_off()
        mock_change.assert_awaited_once_with(0.0)
        assert switch.is_on is False
        mock_write.assert_called_once()


async def test_switch_platform_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
) -> None:
    """Test switch platform setup registers entity with SwitchDeviceClass.SWITCH."""
    data = load_json_object_fixture("api_data.json")
    data[DEVICE_ID][SWITCH_KEY]["value"] = "ein"
    mock_wemportal_api.fetch_data.return_value = data
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = er.async_get(hass).async_get_entity_id(
        "switch", DOMAIN, f"{mock_config_entry.entry_id}:{DEVICE_ID}:{SWITCH_KEY}"
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "on"
    assert state.attributes.get("device_class") == SwitchDeviceClass.SWITCH


async def test_switch_dynamic_discovery(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
) -> None:
    """Test switches discovered in later coordinator updates are added once."""
    initial_data = load_json_object_fixture("api_data.json")
    del initial_data[DEVICE_ID][SWITCH_KEY]
    mock_wemportal_api.fetch_data.return_value = initial_data
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    ent_reg = er.async_get(hass)
    unique_id = f"{mock_config_entry.entry_id}:{DEVICE_ID}:{SWITCH_KEY}"
    assert ent_reg.async_get_entity_id("switch", DOMAIN, unique_id) is None

    mock_wemportal_api.fetch_data.return_value = load_json_object_fixture("api_data.json")
    coordinator = mock_config_entry.runtime_data.coordinator
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    entity_id = ent_reg.async_get_entity_id("switch", DOMAIN, unique_id)
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "off"

    await coordinator.async_refresh()
    await hass.async_block_till_done()

    switch_entries = [
        entry
        for entry in er.async_entries_for_config_entry(ent_reg, mock_config_entry.entry_id)
        if entry.domain == "switch"
    ]
    assert len(switch_entries) == 1
