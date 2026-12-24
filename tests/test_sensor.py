"""Test the wemportal sensor platform."""
import logging
from unittest.mock import MagicMock

import pytest
from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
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


@pytest.mark.parametrize(
    ("raw_value", "expected_state", "expect_raw_json"),
    [
        pytest.param(
            '{"MO-1":"12:30-17:30","zone":"WW"}',
            "Programmed",
            True,
            id="json_schedule_empty_unit",
        ),
        pytest.param(
            "Automatik",
            "Automatik",
            False,
            id="status_text_empty_unit",
        ),
    ],
)
async def test_sensor_empty_unit_non_numeric_values(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
    caplog: pytest.LogCaptureFixture,
    raw_value: str,
    expected_state: str,
    expect_raw_json: bool,
) -> None:
    """Test real WEM Portal unit='' non-numeric/JSON sensors are not treated as numeric."""
    data = load_json_object_fixture("api_data.json")
    data[DEVICE_ID][SENSOR_KEY]["unit"] = ""
    data[DEVICE_ID][SENSOR_KEY]["value"] = raw_value
    mock_wemportal_api.fetch_data.return_value = data
    mock_config_entry.add_to_hass(hass)

    with caplog.at_level(logging.WARNING, logger="custom_components.wemportal"):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        entity_id = er.async_get(hass).async_get_entity_id(
            "sensor", DOMAIN, f"{mock_config_entry.entry_id}:{DEVICE_ID}:{SENSOR_KEY}"
        )
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == expected_state
        entity = _get_sensor_entity(hass, entity_id)
        assert entity.native_unit_of_measurement is None
        if expect_raw_json:
            assert state.attributes["Raw_JSON"] == raw_value
        else:
            assert "Raw_JSON" not in state.attributes

        # Repeat via coordinator update to verify Poll 2+ stays clean and non-numeric
        updated_data = load_json_object_fixture("api_data.json")
        updated_data[DEVICE_ID][SENSOR_KEY]["unit"] = ""
        updated_data[DEVICE_ID][SENSOR_KEY]["value"] = raw_value
        coordinator = mock_config_entry.runtime_data.coordinator
        coordinator.data = updated_data
        coordinator.async_update_listeners()
        await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state.state == expected_state
    assert entity.native_unit_of_measurement is None
    assert not [
        r
        for r in caplog.records
        if r.levelno >= logging.WARNING
        and "Invalid" in r.getMessage()
    ]


@pytest.mark.parametrize(
    "initial_value",
    [
        pytest.param(None, id="none"),
        pytest.param(float("nan"), id="nan"),
        pytest.param(float("inf"), id="inf"),
    ],
)
async def test_sensor_unitless_counter_initial_invalid_recovers(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
    initial_value,
) -> None:
    """Test unitless counter starting missing/non-finite recovers unit='' and MEASUREMENT."""
    data = load_json_object_fixture("api_data.json")
    data[DEVICE_ID][SENSOR_KEY]["unit"] = ""
    data[DEVICE_ID][SENSOR_KEY]["value"] = initial_value
    mock_wemportal_api.fetch_data.return_value = data
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{mock_config_entry.entry_id}:{DEVICE_ID}:{SENSOR_KEY}"
    )
    assert entity_id is not None
    entity = _get_sensor_entity(hass, entity_id)
    assert entity.native_value is None
    assert hass.states.get(entity_id).state == STATE_UNKNOWN

    updated_data = load_json_object_fixture("api_data.json")
    updated_data[DEVICE_ID][SENSOR_KEY]["unit"] = ""
    updated_data[DEVICE_ID][SENSOR_KEY]["value"] = 10
    coordinator = mock_config_entry.runtime_data.coordinator
    coordinator.data = updated_data
    coordinator.async_update_listeners()
    await hass.async_block_till_done()

    assert entity.native_unit_of_measurement == ""
    assert entity.state_class == SensorStateClass.MEASUREMENT
    assert entity.native_value == 10.0
    assert hass.states.get(entity_id).state == "10.0"

    for invalid_update in ("abc", True, float("nan"), float("inf")):
        bad_data = load_json_object_fixture("api_data.json")
        bad_data[DEVICE_ID][SENSOR_KEY]["unit"] = ""
        bad_data[DEVICE_ID][SENSOR_KEY]["value"] = invalid_update
        coordinator.data = bad_data
        coordinator.async_update_listeners()
        await hass.async_block_till_done()
        assert entity.native_unit_of_measurement == ""
        assert entity.state_class == SensorStateClass.MEASUREMENT
        assert entity.native_value is None
        assert hass.states.get(entity_id).state == STATE_UNKNOWN


@pytest.mark.parametrize(
    "value",
    [
        pytest.param(float("nan"), id="nan"),
        pytest.param(float("inf"), id="inf"),
    ],
)
async def test_sensor_non_numeric_rejects_non_finite(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
    value: float,
) -> None:
    """Test non-numeric sensor rejects nan and inf to None/STATE_UNKNOWN."""
    data = load_json_object_fixture("api_data.json")
    data[DEVICE_ID][SENSOR_KEY]["unit"] = None
    data[DEVICE_ID][SENSOR_KEY]["value"] = value
    mock_wemportal_api.fetch_data.return_value = data
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{mock_config_entry.entry_id}:{DEVICE_ID}:{SENSOR_KEY}"
    )
    assert entity_id is not None
    entity = _get_sensor_entity(hass, entity_id)
    assert entity.native_value is None
    assert hass.states.get(entity_id).state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("device_class", "expected_numeric"),
    [
        pytest.param(SensorDeviceClass.ENUM, False, id="enum"),
        pytest.param(SensorDeviceClass.DATE, False, id="date"),
        pytest.param(SensorDeviceClass.TIMESTAMP, False, id="timestamp"),
        pytest.param(SensorDeviceClass.TEMPERATURE, True, id="temperature"),
    ],
)
async def test_sensor_is_numeric_by_device_class(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
    device_class: SensorDeviceClass,
    expected_numeric: bool,
) -> None:
    """Test _is_numeric_sensor classifies ENUM/DATE/TIMESTAMP non-numeric and TEMPERATURE numeric."""
    data = load_json_object_fixture("api_data.json")
    data[DEVICE_ID][SENSOR_KEY]["unit"] = None
    data[DEVICE_ID][SENSOR_KEY]["device_class"] = device_class
    data[DEVICE_ID][SENSOR_KEY]["value"] = None
    mock_wemportal_api.fetch_data.return_value = data
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{mock_config_entry.entry_id}:{DEVICE_ID}:{SENSOR_KEY}"
    )
    assert entity_id is not None
    entity = _get_sensor_entity(hass, entity_id)
    assert entity._is_numeric_sensor(None) is expected_numeric


async def test_sensor_empty_state_class_not_numeric(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
) -> None:
    """Test malformed state_class='' with unit=None is not forced into numeric mode."""
    data = load_json_object_fixture("api_data.json")
    data[DEVICE_ID][SENSOR_KEY]["unit"] = None
    data[DEVICE_ID][SENSOR_KEY]["state_class"] = ""
    data[DEVICE_ID][SENSOR_KEY]["value"] = "status_ok"
    mock_wemportal_api.fetch_data.return_value = data
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{mock_config_entry.entry_id}:{DEVICE_ID}:{SENSOR_KEY}"
    )
    assert entity_id is not None
    entity = _get_sensor_entity(hass, entity_id)
    assert entity._is_numeric_sensor(None) is False
    assert entity.native_value == "status_ok"


async def test_sensor_numeric_hides_raw_json_attribute(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
) -> None:
    """Test numeric sensor receiving a JSON string does not expose Raw_JSON."""
    data = load_json_object_fixture("api_data.json")
    data[DEVICE_ID][SENSOR_KEY]["unit"] = "°C"
    data[DEVICE_ID][SENSOR_KEY]["value"] = '{"a": 1}'
    mock_wemportal_api.fetch_data.return_value = data
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{mock_config_entry.entry_id}:{DEVICE_ID}:{SENSOR_KEY}"
    )
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNKNOWN
    assert "Raw_JSON" not in state.attributes
    entity = _get_sensor_entity(hass, entity_id)
    assert "Raw_JSON" not in entity.extra_state_attributes


async def test_sensor_huge_int_coordinator_update(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test huge integer (10**400) in coordinator update does not raise."""
    data = load_json_object_fixture("api_data.json")
    mock_wemportal_api.fetch_data.return_value = data
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{mock_config_entry.entry_id}:{DEVICE_ID}:{SENSOR_KEY}"
    )
    assert hass.states.get(entity_id).state == "21.5"

    updated_data = load_json_object_fixture("api_data.json")
    updated_data[DEVICE_ID][SENSOR_KEY]["value"] = 10**400
    coordinator = mock_config_entry.runtime_data.coordinator
    coordinator.data = updated_data
    with caplog.at_level(logging.WARNING):
        coordinator.async_update_listeners()
        await hass.async_block_till_done()

    entity = _get_sensor_entity(hass, entity_id)
    assert entity.native_value is None
    assert hass.states.get(entity_id).state == STATE_UNKNOWN
