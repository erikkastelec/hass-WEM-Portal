"""Test the wemportal select platform."""
from unittest.mock import MagicMock

import pytest
from homeassistant.const import STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import (
    MockConfigEntry,
    load_json_object_fixture,
)

from custom_components.wemportal.const import DOMAIN

DEVICE_ID = "1234"
SELECT_KEY = "Heizkreis-Betriebsart"


@pytest.mark.parametrize(
    ("value", "state"),
    [
        pytest.param(1, "Automatic", id="option_value"),
        pytest.param("Standby", "Standby", id="option_name"),
        pytest.param("AUTOMATIC ", "Automatic", id="close_match"),
        pytest.param("Party", STATE_UNKNOWN, id="no_match"),
    ],
)
async def test_select_current_option(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
    value: int | str,
    state: str,
) -> None:
    """Test the current option is matched from the value of the WEM Portal."""
    data = load_json_object_fixture("api_data.json")
    data[DEVICE_ID][SELECT_KEY]["value"] = value
    mock_wemportal_api.fetch_data.return_value = data
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = er.async_get(hass).async_get_entity_id(
        "select", DOMAIN, f"{mock_config_entry.entry_id}:{DEVICE_ID}:{SELECT_KEY}"
    )
    assert hass.states.get(entity_id).state == state


async def test_select_dynamic_discovery(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
) -> None:
    """Test selects discovered in later coordinator updates are added once."""
    initial_data = load_json_object_fixture("api_data.json")
    del initial_data[DEVICE_ID][SELECT_KEY]
    mock_wemportal_api.fetch_data.return_value = initial_data
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    ent_reg = er.async_get(hass)
    unique_id = f"{mock_config_entry.entry_id}:{DEVICE_ID}:{SELECT_KEY}"
    assert ent_reg.async_get_entity_id("select", DOMAIN, unique_id) is None

    mock_wemportal_api.fetch_data.return_value = load_json_object_fixture("api_data.json")
    coordinator = mock_config_entry.runtime_data.coordinator
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    entity_id = ent_reg.async_get_entity_id("select", DOMAIN, unique_id)
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "Automatic"

    await coordinator.async_refresh()
    await hass.async_block_till_done()

    select_entries = [
        entry
        for entry in er.async_entries_for_config_entry(ent_reg, mock_config_entry.entry_id)
        if entry.domain == "select"
    ]
    assert len(select_entries) == 1
