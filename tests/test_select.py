"""Test the wemportal select platform."""
import logging
from unittest.mock import MagicMock, patch

import pytest
from homeassistant.const import STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import (
    MockConfigEntry,
    load_json_object_fixture,
)

from custom_components.wemportal.const import DOMAIN
from custom_components.wemportal.select import WemPortalSelect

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
    caplog: pytest.LogCaptureFixture,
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
    with patch.object(
        WemPortalSelect, "__init__", autospec=True, side_effect=WemPortalSelect.__init__
    ) as mock_init:
        await coordinator.async_refresh()
        await hass.async_block_till_done()

        assert mock_init.call_count == 1
        entity_id = ent_reg.async_get_entity_id("select", DOMAIN, unique_id)
        assert entity_id is not None
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == "Automatic"

        mock_init.reset_mock()
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        mock_init.assert_not_called()

    select_entries = [
        entry
        for entry in er.async_entries_for_config_entry(ent_reg, mock_config_entry.entry_id)
        if entry.domain == "select"
    ]
    assert len(select_entries) == 1
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


async def test_select_dynamic_discovery_batch_isolation(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a malformed select does not block valid siblings or poison later updates."""
    bad_key = "Heizkreis-Bad"
    initial_data = load_json_object_fixture("api_data.json")
    del initial_data[DEVICE_ID][SELECT_KEY]
    mock_wemportal_api.fetch_data.return_value = initial_data
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    batch_data = load_json_object_fixture("api_data.json")
    batch_data[DEVICE_ID][bad_key] = {"platform": "select"}
    mock_wemportal_api.fetch_data.return_value = batch_data
    coordinator = mock_config_entry.runtime_data.coordinator
    with caplog.at_level(logging.WARNING):
        await coordinator.async_refresh()
        await hass.async_block_till_done()

    ent_reg = er.async_get(hass)
    good_uid = f"{mock_config_entry.entry_id}:{DEVICE_ID}:{SELECT_KEY}"
    bad_uid = f"{mock_config_entry.entry_id}:{DEVICE_ID}:{bad_key}"
    good_entity_id = ent_reg.async_get_entity_id("select", DOMAIN, good_uid)
    assert good_entity_id is not None
    assert hass.states.get(good_entity_id).state == "Automatic"
    assert ent_reg.async_get_entity_id("select", DOMAIN, bad_uid) is None
    assert any(
        r.levelno == logging.WARNING and bad_key in r.getMessage()
        for r in caplog.records
    )

    fixed_data = load_json_object_fixture("api_data.json")
    fixed_select = dict(fixed_data[DEVICE_ID][SELECT_KEY])
    fixed_select["friendlyName"] = "Fixed select"
    fixed_select["value"] = 0
    fixed_data[DEVICE_ID][bad_key] = fixed_select
    mock_wemportal_api.fetch_data.return_value = fixed_data
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    fixed_entity_id = ent_reg.async_get_entity_id("select", DOMAIN, bad_uid)
    assert fixed_entity_id is not None
    assert hass.states.get(fixed_entity_id).state == "Standby"


async def test_select_dynamic_discovery_multi_device(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
) -> None:
    """Test a second device appearing later with the same key creates a distinct entity."""
    second_device_id = "5678"
    initial_data = load_json_object_fixture("api_data.json")
    mock_wemportal_api.fetch_data.return_value = initial_data
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    ent_reg = er.async_get(hass)
    first_uid = f"{mock_config_entry.entry_id}:{DEVICE_ID}:{SELECT_KEY}"
    second_uid = f"{mock_config_entry.entry_id}:{second_device_id}:{SELECT_KEY}"
    first_entity_id = ent_reg.async_get_entity_id("select", DOMAIN, first_uid)
    assert first_entity_id is not None
    assert ent_reg.async_get_entity_id("select", DOMAIN, second_uid) is None

    updated_data = load_json_object_fixture("api_data.json")
    second_select = dict(updated_data[DEVICE_ID][SELECT_KEY])
    second_select["value"] = 0
    updated_data[second_device_id] = {SELECT_KEY: second_select}
    mock_wemportal_api.fetch_data.return_value = updated_data
    coordinator = mock_config_entry.runtime_data.coordinator
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    second_entity_id = ent_reg.async_get_entity_id("select", DOMAIN, second_uid)
    assert second_entity_id is not None
    assert second_entity_id != first_entity_id
    assert hass.states.get(first_entity_id).state == "Automatic"
    assert hass.states.get(second_entity_id).state == "Standby"
