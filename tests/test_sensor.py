"""Test the wemportal sensor platform."""
import logging
from unittest.mock import MagicMock

import pytest
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_platform, entity_registry as er
from pytest_homeassistant.common import (
    MockConfigEntry,
    load_json_object_fixture,
)

from custom_components.wemportal.const import DOMAIN

DEVICE_ID = "1234"
SENSOR_KEY = "Wärmeerzeuger-Temperatur"


def _get_sensor_entity(hass: HomeAssistant, entity_id: str):
    platforms = [
        p for p in entity_platform.async_get_platforms(hass, DOMAIN) if p.domain == "sensor"
    ]
    assert len(platforms) == 1
    return platforms[0].entities[entity_id]


@pytest.mark.parametrize(
    ("unit", "state_class", "value", "expected_state", "expected_native"),
    [
        pytest.param("°C", None, "21.5", "21.5", 21.5, id="celsius_string_dot"),
        pytest.param("°C", None, "21,5", "21.5", 21.5, id="celsius_string_comma"),
        pytest.param("", None, "42", "42.0", 42.0, id="unitless_counter_string"),
        pytest.param(None, "total_increasing", "100,25", "100.25", 100.25, id="state_class_only_string"),
        pytest.param("°C", None, '{"a": 1}', STATE_UNKNOWN, None, id="celsius_rejects_json"),
        pytest.param("°C", None, "abc", STATE_UNKNOWN, None, id="celsius_rejects_text"),
        pytest.param("°C", None, float("nan"), STATE_UNKNOWN, None, id="celsius_rejects_nan"),
        pytest.param("°C", None, float("inf"), STATE_UNKNOWN, None, id="celsius_rejects_inf"),
        pytest.param("°C", None, True, STATE_UNKNOWN, None, id="celsius_rejects_bool"),
        pytest.param(None, "total_increasing", '{"a": 1}', STATE_UNKNOWN, None, id="state_class_rejects_json"),
        pytest.param(None, "total_increasing", "abc", STATE_UNKNOWN, None, id="state_class_rejects_text"),
        pytest.param(None, "total_increasing", float("nan"), STATE_UNKNOWN, None, id="state_class_rejects_nan"),
        pytest.param(None, "total_increasing", float("inf"), STATE_UNKNOWN, None, id="state_class_rejects_inf"),
        pytest.param(None, "total_increasing", True, STATE_UNKNOWN, None, id="state_class_rejects_bool"),
    ],
)
async def test_sensor_numeric_validation(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
    unit: str | None,
    state_class: str | None,
    value,
    expected_state: str,
    expected_native: float | None,
) -> None:
    """Test numeric sensors convert strings to float and reject invalid values."""
    data = load_json_object_fixture("api_data.json")
    sensor_data = data[DEVICE_ID][SENSOR_KEY]
    sensor_data["unit"] = unit
    sensor_data["value"] = value
    if state_class is not None:
        sensor_data["state_class"] = state_class
    mock_wemportal_api.fetch_data.return_value = data
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{mock_config_entry.entry_id}:{DEVICE_ID}:{SENSOR_KEY}"
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == expected_state

    entity = _get_sensor_entity(hass, entity_id)
    assert entity.native_value == expected_native
    if expected_native is not None:
        assert isinstance(entity.native_value, float)


async def test_sensor_unitless_counter_rejects_invalid_update(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
) -> None:
    """Test a unitless counter sensor (unit='') rejects non-numeric updates."""
    data = load_json_object_fixture("api_data.json")
    data[DEVICE_ID][SENSOR_KEY]["unit"] = ""
    data[DEVICE_ID][SENSOR_KEY]["value"] = "10"
    mock_wemportal_api.fetch_data.return_value = data
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{mock_config_entry.entry_id}:{DEVICE_ID}:{SENSOR_KEY}"
    )
    assert hass.states.get(entity_id).state == "10.0"

    entity = _get_sensor_entity(hass, entity_id)
    assert entity._validated_native_value('{"a": 1}', "") is None
    assert entity._validated_native_value("abc", "") is None
    assert entity._validated_native_value(float("nan"), "") is None
    assert entity._validated_native_value(float("inf"), "") is None
    assert entity._validated_native_value(True, "") is None


async def test_sensor_non_numeric_json(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
) -> None:
    """Test non-numeric JSON sensor becomes Programmed with Raw_JSON even with whitespace."""
    raw_json = '  {"schedule": [1, 2]}'
    data = load_json_object_fixture("api_data.json")
    data[DEVICE_ID][SENSOR_KEY]["unit"] = None
    data[DEVICE_ID][SENSOR_KEY]["value"] = raw_json
    mock_wemportal_api.fetch_data.return_value = data
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{mock_config_entry.entry_id}:{DEVICE_ID}:{SENSOR_KEY}"
    )
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "Programmed"
    assert state.attributes["Raw_JSON"] == raw_json


@pytest.mark.parametrize(
    "bad_data",
    [
        pytest.param({DEVICE_ID: None}, id="device_data_none"),
        pytest.param({DEVICE_ID: {SENSOR_KEY: None}}, id="entity_data_none"),
        pytest.param({DEVICE_ID: {SENSOR_KEY: "bad"}}, id="entity_data_str"),
    ],
)
async def test_sensor_malformed_coordinator_data(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
    caplog: pytest.LogCaptureFixture,
    bad_data: dict,
) -> None:
    """Test malformed coordinator data in update and extra_state_attributes does not crash."""
    data = load_json_object_fixture("api_data.json")
    mock_wemportal_api.fetch_data.return_value = data
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{mock_config_entry.entry_id}:{DEVICE_ID}:{SENSOR_KEY}"
    )
    assert hass.states.get(entity_id).state == "21.5"

    coordinator = mock_config_entry.runtime_data.coordinator
    coordinator.data = bad_data
    with caplog.at_level(logging.WARNING):
        coordinator.async_update_listeners()
        await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
    entity = _get_sensor_entity(hass, entity_id)
    assert entity.native_value is None
    assert entity.extra_state_attributes == {}
