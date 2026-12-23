"""Test the wemportal number platform."""
import logging
from unittest.mock import MagicMock, patch

import pytest
from homeassistant.components.number import NumberDeviceClass
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import (
    MockConfigEntry,
    load_json_object_fixture,
)

from custom_components.wemportal.const import DOMAIN
from custom_components.wemportal.number import WemPortalNumber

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
    caplog: pytest.LogCaptureFixture,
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
    with patch.object(
        WemPortalNumber, "__init__", autospec=True, side_effect=WemPortalNumber.__init__
    ) as mock_init:
        await coordinator.async_refresh()
        await hass.async_block_till_done()

        assert mock_init.call_count == 1
        entity_id = ent_reg.async_get_entity_id("number", DOMAIN, unique_id)
        assert entity_id is not None
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == "20.0"

        mock_init.reset_mock()
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        mock_init.assert_not_called()

    number_entries = [
        entry
        for entry in er.async_entries_for_config_entry(ent_reg, mock_config_entry.entry_id)
        if entry.domain == "number"
    ]
    assert len(number_entries) == 1
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


async def test_number_dynamic_discovery_batch_isolation(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a malformed number does not block valid siblings or poison later updates."""
    bad_key = "Heizkreis-Bad"
    initial_data = load_json_object_fixture("api_data.json")
    del initial_data[DEVICE_ID][NUMBER_KEY]
    mock_wemportal_api.fetch_data.return_value = initial_data
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    batch_data = load_json_object_fixture("api_data.json")
    batch_data[DEVICE_ID][bad_key] = {"platform": "number"}
    mock_wemportal_api.fetch_data.return_value = batch_data
    coordinator = mock_config_entry.runtime_data.coordinator
    with caplog.at_level(logging.WARNING):
        await coordinator.async_refresh()
        await hass.async_block_till_done()

    ent_reg = er.async_get(hass)
    good_uid = f"{mock_config_entry.entry_id}:{DEVICE_ID}:{NUMBER_KEY}"
    bad_uid = f"{mock_config_entry.entry_id}:{DEVICE_ID}:{bad_key}"
    good_entity_id = ent_reg.async_get_entity_id("number", DOMAIN, good_uid)
    assert good_entity_id is not None
    assert hass.states.get(good_entity_id).state == "20.0"
    assert ent_reg.async_get_entity_id("number", DOMAIN, bad_uid) is None
    assert any(
        r.levelno == logging.WARNING and bad_key in r.getMessage()
        for r in caplog.records
    )

    fixed_data = load_json_object_fixture("api_data.json")
    fixed_number = dict(fixed_data[DEVICE_ID][NUMBER_KEY])
    fixed_number["friendlyName"] = "Fixed number"
    fixed_number["value"] = 22.0
    fixed_data[DEVICE_ID][bad_key] = fixed_number
    mock_wemportal_api.fetch_data.return_value = fixed_data
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    fixed_entity_id = ent_reg.async_get_entity_id("number", DOMAIN, bad_uid)
    assert fixed_entity_id is not None
    assert hass.states.get(fixed_entity_id).state == "22.0"


async def test_number_dynamic_discovery_skips_failed_update(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
) -> None:
    """Test new numbers are not added when coordinator.last_update_success is False."""
    initial_data = load_json_object_fixture("api_data.json")
    del initial_data[DEVICE_ID][NUMBER_KEY]
    mock_wemportal_api.fetch_data.return_value = initial_data
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    ent_reg = er.async_get(hass)
    unique_id = f"{mock_config_entry.entry_id}:{DEVICE_ID}:{NUMBER_KEY}"
    assert ent_reg.async_get_entity_id("number", DOMAIN, unique_id) is None

    coordinator = mock_config_entry.runtime_data.coordinator
    coordinator.data = load_json_object_fixture("api_data.json")
    coordinator.last_update_success = False
    coordinator.async_update_listeners()
    await hass.async_block_till_done()

    assert ent_reg.async_get_entity_id("number", DOMAIN, unique_id) is None

    mock_wemportal_api.fetch_data.return_value = load_json_object_fixture("api_data.json")
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert coordinator.last_update_success is True
    entity_id = ent_reg.async_get_entity_id("number", DOMAIN, unique_id)
    assert entity_id is not None
    assert hass.states.get(entity_id).state == "20.0"
