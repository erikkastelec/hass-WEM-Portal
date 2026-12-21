"""Test the wemportal number platform."""
from unittest.mock import MagicMock

import pytest
from homeassistant.components.number import NumberDeviceClass
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import (
    MockConfigEntry,
    load_json_object_fixture,
)

from custom_components.wemportal.const import DOMAIN

DEVICE_ID = "1234"
NUMBER_KEY = "Heizkreis-Komfort"


@pytest.mark.parametrize(
    ("unit", "expected_device_class"),
    [
        pytest.param("%", None, id="percent"),
        pytest.param("°C", NumberDeviceClass.TEMPERATURE, id="celsius"),
    ],
)
async def test_number_device_class(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
    unit: str,
    expected_device_class: NumberDeviceClass | None,
) -> None:
    """Test WemPortalNumber.device_class maps units to NumberDeviceClass or None."""
    data = load_json_object_fixture("api_data.json")
    data[DEVICE_ID][NUMBER_KEY]["unit"] = unit
    mock_wemportal_api.fetch_data.return_value = data
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = er.async_get(hass).async_get_entity_id(
        "number", DOMAIN, f"{mock_config_entry.entry_id}:{DEVICE_ID}:{NUMBER_KEY}"
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).attributes.get("device_class") == expected_device_class


async def test_number_dynamic_discovery(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
) -> None:
    """Test numbers discovered in later coordinator updates are added once."""
    initial_data = load_json_object_fixture("api_data.json")
    del initial_data[DEVICE_ID][NUMBER_KEY]
    mock_wemportal_api.fetch_data.return_value = initial_data
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    ent_reg = er.async_get(hass)
    unique_id = f"{mock_config_entry.entry_id}:{DEVICE_ID}:{NUMBER_KEY}"
    assert ent_reg.async_get_entity_id("number", DOMAIN, unique_id) is None

    mock_wemportal_api.fetch_data.return_value = load_json_object_fixture("api_data.json")
    coordinator = mock_config_entry.runtime_data.coordinator
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    entity_id = ent_reg.async_get_entity_id("number", DOMAIN, unique_id)
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "20.0"

    await coordinator.async_refresh()
    await hass.async_block_till_done()

    number_entries = [
        entry
        for entry in er.async_entries_for_config_entry(ent_reg, mock_config_entry.entry_id)
        if entry.domain == "number"
    ]
    assert len(number_entries) == 1
