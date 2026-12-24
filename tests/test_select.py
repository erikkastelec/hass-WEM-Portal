"""Test the wemportal select platform."""
import logging
from unittest.mock import MagicMock, patch

import pytest
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_platform, entity_registry as er
from pytest_homeassistant.common import (
    MockConfigEntry,
    load_json_object_fixture,
)

from custom_components.wemportal.const import DOMAIN
from custom_components.wemportal.exceptions import ParameterChangeError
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


@pytest.mark.parametrize(
    ("options", "options_names"),
    [
        pytest.param([], [], id="empty_options"),
        pytest.param([0, 1], ["OnlyOne"], id="mismatched_lengths"),
        pytest.param("01", ["Standby", "Automatic"], id="options_not_list"),
        pytest.param([0, 1], "Standby", id="options_names_not_list"),
        pytest.param([0, 1], ["Standby", 2], id="options_names_non_str"),
    ],
)
async def test_select_invalid_options_skipped(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
    caplog: pytest.LogCaptureFixture,
    options,
    options_names,
) -> None:
    """Test selects with malformed options/optionsNames are skipped cleanly."""
    bad_key = "Heizkreis-BadSelect"
    data = load_json_object_fixture("api_data.json")
    bad_select = dict(data[DEVICE_ID][SELECT_KEY])
    bad_select["options"] = options
    bad_select["optionsNames"] = options_names
    data[DEVICE_ID][bad_key] = bad_select
    mock_wemportal_api.fetch_data.return_value = data
    mock_config_entry.add_to_hass(hass)

    with caplog.at_level(logging.WARNING):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    ent_reg = er.async_get(hass)
    good_uid = f"{mock_config_entry.entry_id}:{DEVICE_ID}:{SELECT_KEY}"
    bad_uid = f"{mock_config_entry.entry_id}:{DEVICE_ID}:{bad_key}"
    assert ent_reg.async_get_entity_id("select", DOMAIN, good_uid) is not None
    assert ent_reg.async_get_entity_id("select", DOMAIN, bad_uid) is None
    assert any(
        r.levelno == logging.WARNING and bad_key in r.getMessage()
        for r in caplog.records
    )


@pytest.mark.parametrize(
    ("value", "expected_state"),
    [
        pytest.param(3, STATE_UNKNOWN, id="unknown_int_no_fuzzy"),
        pytest.param("3", STATE_UNKNOWN, id="unknown_numeric_str_no_fuzzy"),
        pytest.param("1.0", "Stufe 1", id="numeric_float_string_matches_int"),
        pytest.param("1,0", "Stufe 1", id="numeric_comma_string_matches_int"),
        pytest.param(1.7, STATE_UNKNOWN, id="non_integer_float"),
        pytest.param(float("inf"), STATE_UNKNOWN, id="inf"),
        pytest.param("-inf", STATE_UNKNOWN, id="neg_inf_string"),
        pytest.param("NaN", STATE_UNKNOWN, id="nan_string"),
        pytest.param("1e309", STATE_UNKNOWN, id="overflow_numeric_string"),
        pytest.param(10**400, STATE_UNKNOWN, id="overflow_huge_int"),
        pytest.param(True, STATE_UNKNOWN, id="bool_true"),
        pytest.param("---", STATE_UNKNOWN, id="punctuation_only"),
        pytest.param(None, STATE_UNKNOWN, id="none"),
    ],
)
async def test_select_numeric_and_edge_values(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
    value,
    expected_state: str,
) -> None:
    """Test unknown numeric codes never fuzzy-match and edge values return unknown."""
    data = load_json_object_fixture("api_data.json")
    data[DEVICE_ID][SELECT_KEY]["options"] = [0, 1]
    data[DEVICE_ID][SELECT_KEY]["optionsNames"] = ["Stufe 0", "Stufe 1"]
    data[DEVICE_ID][SELECT_KEY]["value"] = value
    mock_wemportal_api.fetch_data.return_value = data
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = er.async_get(hass).async_get_entity_id(
        "select", DOMAIN, f"{mock_config_entry.entry_id}:{DEVICE_ID}:{SELECT_KEY}"
    )
    assert hass.states.get(entity_id).state == expected_state


async def test_select_malformed_coordinator_update(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test malformed coordinator data during update does not raise."""
    data = load_json_object_fixture("api_data.json")
    mock_wemportal_api.fetch_data.return_value = data
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = er.async_get(hass).async_get_entity_id(
        "select", DOMAIN, f"{mock_config_entry.entry_id}:{DEVICE_ID}:{SELECT_KEY}"
    )
    assert hass.states.get(entity_id).state == "Automatic"

    coordinator = mock_config_entry.runtime_data.coordinator
    coordinator.data = {DEVICE_ID: None}
    with caplog.at_level(logging.WARNING):
        coordinator.async_update_listeners()
        await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
    platforms = [
        p for p in entity_platform.async_get_platforms(hass, DOMAIN) if p.domain == "select"
    ]
    assert len(platforms) == 1
    assert platforms[0].entities[entity_id].current_option is None


async def test_select_option_service_call(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
) -> None:
    """Test select.select_option calls the API with the option code and updates state."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = er.async_get(hass).async_get_entity_id(
        "select", DOMAIN, f"{mock_config_entry.entry_id}:{DEVICE_ID}:{SELECT_KEY}"
    )
    assert entity_id is not None

    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": entity_id, "option": "Standby"},
        blocking=True,
    )

    mock_wemportal_api.change_value.assert_awaited_once_with(
        DEVICE_ID, "Betriebsart", 1, 2, 0
    )
    assert hass.states.get(entity_id).state == "Standby"


async def test_select_option_failure_preserves_state(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
) -> None:
    """Test select.select_option propagates API errors and keeps the previous state."""
    mock_wemportal_api.change_value.side_effect = ParameterChangeError("boom")
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = er.async_get(hass).async_get_entity_id(
        "select", DOMAIN, f"{mock_config_entry.entry_id}:{DEVICE_ID}:{SELECT_KEY}"
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == "Automatic"

    with pytest.raises(ParameterChangeError):
        await hass.services.async_call(
            "select",
            "select_option",
            {"entity_id": entity_id, "option": "Standby"},
            blocking=True,
        )

    assert hass.states.get(entity_id).state == "Automatic"
