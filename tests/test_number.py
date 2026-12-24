"""Test the wemportal number platform."""
import logging
from unittest.mock import MagicMock, patch

import pytest
from homeassistant.components.number import NumberDeviceClass
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_platform, entity_registry as er
from pytest_homeassistant.common import (
    MockConfigEntry,
    load_json_object_fixture,
)

from custom_components.wemportal.const import DOMAIN
from custom_components.wemportal.exceptions import ParameterChangeError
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


@pytest.mark.parametrize(
    ("value", "unit", "expected_state", "expected_native"),
    [
        pytest.param("20.5", "°C", "20.5", 20.5, id="string_dot"),
        pytest.param("20,5", "°C", "20.5", 20.5, id="string_comma"),
        pytest.param("15", None, "15.0", 15.0, id="unitless_numeric_string"),
        pytest.param("abc", None, STATE_UNKNOWN, None, id="unitless_non_numeric"),
        pytest.param(float("nan"), "°C", STATE_UNKNOWN, None, id="nan"),
        pytest.param("NaN", "°C", STATE_UNKNOWN, None, id="nan_string"),
        pytest.param(float("inf"), "°C", STATE_UNKNOWN, None, id="inf"),
        pytest.param("inf", "°C", STATE_UNKNOWN, None, id="inf_string"),
        pytest.param(True, "°C", STATE_UNKNOWN, None, id="bool_true"),
        pytest.param("", "°C", STATE_UNKNOWN, None, id="empty_string"),
        pytest.param(None, "°C", STATE_UNKNOWN, None, id="none"),
    ],
)
async def test_number_value_validation(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
    value,
    unit: str | None,
    expected_state: str,
    expected_native: float | None,
) -> None:
    """Test WemPortalNumber validates and coerces values to finite float or None."""
    data = load_json_object_fixture("api_data.json")
    data[DEVICE_ID][NUMBER_KEY]["value"] = value
    data[DEVICE_ID][NUMBER_KEY]["unit"] = unit
    mock_wemportal_api.fetch_data.return_value = data
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = er.async_get(hass).async_get_entity_id(
        "number", DOMAIN, f"{mock_config_entry.entry_id}:{DEVICE_ID}:{NUMBER_KEY}"
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == expected_state

    platforms = [
        p for p in entity_platform.async_get_platforms(hass, DOMAIN) if p.domain == "number"
    ]
    assert len(platforms) == 1
    entity = platforms[0].entities[entity_id]
    assert entity.native_value == expected_native
    if expected_native is not None:
        assert isinstance(entity.native_value, float)


async def test_number_malformed_coordinator_update(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test malformed coordinator data during update does not raise and clears state."""
    data = load_json_object_fixture("api_data.json")
    mock_wemportal_api.fetch_data.return_value = data
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = er.async_get(hass).async_get_entity_id(
        "number", DOMAIN, f"{mock_config_entry.entry_id}:{DEVICE_ID}:{NUMBER_KEY}"
    )
    assert hass.states.get(entity_id).state == "20.0"

    coordinator = mock_config_entry.runtime_data.coordinator
    coordinator.data = {DEVICE_ID: None}
    with caplog.at_level(logging.WARNING):
        coordinator.async_update_listeners()
        await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
    platforms = [
        p for p in entity_platform.async_get_platforms(hass, DOMAIN) if p.domain == "number"
    ]
    assert len(platforms) == 1
    assert platforms[0].entities[entity_id].native_value is None


async def test_number_huge_int_coordinator_update(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test huge integer (10**400) during update does not raise and clears native_value."""
    data = load_json_object_fixture("api_data.json")
    mock_wemportal_api.fetch_data.return_value = data
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = er.async_get(hass).async_get_entity_id(
        "number", DOMAIN, f"{mock_config_entry.entry_id}:{DEVICE_ID}:{NUMBER_KEY}"
    )
    assert hass.states.get(entity_id).state == "20.0"

    updated_data = load_json_object_fixture("api_data.json")
    updated_data[DEVICE_ID][NUMBER_KEY]["value"] = 10**400
    coordinator = mock_config_entry.runtime_data.coordinator
    coordinator.data = updated_data
    with caplog.at_level(logging.WARNING):
        coordinator.async_update_listeners()
        await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == STATE_UNKNOWN
    platforms = [
        p for p in entity_platform.async_get_platforms(hass, DOMAIN) if p.domain == "number"
    ]
    assert len(platforms) == 1
    assert platforms[0].entities[entity_id].native_value is None


async def test_number_set_value_service_call(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
) -> None:
    """Test number.set_value calls the API with parameter metadata and updates state."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = er.async_get(hass).async_get_entity_id(
        "number", DOMAIN, f"{mock_config_entry.entry_id}:{DEVICE_ID}:{NUMBER_KEY}"
    )
    assert entity_id is not None

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": entity_id, "value": 22.5},
        blocking=True,
    )

    mock_wemportal_api.change_value.assert_awaited_once_with(
        DEVICE_ID, "Komfort", 1, 2, 22.5
    )
    assert hass.states.get(entity_id).state == "22.5"


async def test_number_set_value_failure_preserves_state(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
) -> None:
    """Test number.set_value propagates API errors and keeps the previous state."""
    mock_wemportal_api.change_value.side_effect = ParameterChangeError("boom")
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = er.async_get(hass).async_get_entity_id(
        "number", DOMAIN, f"{mock_config_entry.entry_id}:{DEVICE_ID}:{NUMBER_KEY}"
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == "20.0"

    with pytest.raises(ParameterChangeError):
        await hass.services.async_call(
            "number",
            "set_value",
            {"entity_id": entity_id, "value": 22.5},
            blocking=True,
        )

    assert hass.states.get(entity_id).state == "20.0"
