"""Test the wemportal utility functions."""

from unittest.mock import patch

import pytest
from homeassistant.components.number import NumberDeviceClass
from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.const import (
    UnitOfEnergy,
    UnitOfFrequency,
    UnitOfPower,
    UnitOfTemperature,
    UnitOfTime,
    UnitOfVolumeFlowRate,
)

from custom_components.wemportal.utils import (
    STALE_AFTER,
    UPDATED_AT,
    freshness,
    is_fresh,
    uom_to_device_class,
    uom_to_number_device_class,
    uom_to_state_class,
)


@pytest.mark.parametrize(
    ("uom", "expected"),
    [
        ("%", None),
        (UnitOfTemperature.CELSIUS, SensorDeviceClass.TEMPERATURE),
        (UnitOfEnergy.KILO_WATT_HOUR, SensorDeviceClass.ENERGY),
        (UnitOfPower.WATT, SensorDeviceClass.POWER),
        (UnitOfTime.HOURS, SensorDeviceClass.DURATION),
        (UnitOfFrequency.HERTZ, SensorDeviceClass.FREQUENCY),
        (UnitOfVolumeFlowRate.CUBIC_METERS_PER_HOUR, SensorDeviceClass.VOLUME_FLOW_RATE),
        (None, None),
        ("unknown", None),
    ],
)
def test_uom_to_device_class(
    uom: str | None, expected: SensorDeviceClass | None
) -> None:
    """Test mapping units of measurement to sensor device classes."""
    assert uom_to_device_class(uom) == expected


@pytest.mark.parametrize(
    ("uom", "expected"),
    [
        ("%", None),
        (UnitOfTemperature.CELSIUS, NumberDeviceClass.TEMPERATURE),
        (UnitOfTemperature.KELVIN, NumberDeviceClass.TEMPERATURE),
        (UnitOfEnergy.KILO_WATT_HOUR, NumberDeviceClass.ENERGY),
        (UnitOfEnergy.WATT_HOUR, NumberDeviceClass.ENERGY),
        (UnitOfPower.KILO_WATT, NumberDeviceClass.POWER),
        (UnitOfPower.WATT, NumberDeviceClass.POWER),
        (UnitOfTime.HOURS, NumberDeviceClass.DURATION),
        (UnitOfFrequency.HERTZ, NumberDeviceClass.FREQUENCY),
        (UnitOfVolumeFlowRate.CUBIC_METERS_PER_HOUR, NumberDeviceClass.VOLUME_FLOW_RATE),
        (None, None),
        ("unknown", None),
    ],
)
def test_uom_to_number_device_class(
    uom: str | None, expected: NumberDeviceClass | None
) -> None:
    """Test mapping units of measurement to number device classes."""
    result = uom_to_number_device_class(uom)
    assert result == expected
    if expected is not None:
        assert isinstance(result, NumberDeviceClass)


@pytest.mark.parametrize(
    ("uom", "expected"),
    [
        ("%", SensorStateClass.MEASUREMENT),
        ("", SensorStateClass.MEASUREMENT),
        (UnitOfTemperature.CELSIUS, SensorStateClass.MEASUREMENT),
        (UnitOfEnergy.KILO_WATT_HOUR, SensorStateClass.TOTAL_INCREASING),
        (UnitOfTime.HOURS, SensorStateClass.TOTAL_INCREASING),
        (None, None),
        ("unknown", None),
    ],
)
def test_uom_to_state_class(
    uom: str | None, expected: SensorStateClass | None
) -> None:
    """Test mapping units of measurement to sensor state classes."""
    assert uom_to_state_class(uom) == expected


@pytest.mark.parametrize(
    ("entry", "fresh"),
    [
        pytest.param({"value": 1}, True, id="no_stamp"),
        pytest.param({"value": 1, UPDATED_AT: 1000.0}, True, id="no_limit"),
        pytest.param({"value": 1, STALE_AFTER: 900}, True, id="no_updated_at"),
        pytest.param({UPDATED_AT: 1000.0, STALE_AFTER: 900}, True, id="new"),
        pytest.param({UPDATED_AT: 101.0, STALE_AFTER: 900}, True, id="just_within"),
        pytest.param({UPDATED_AT: 100.0, STALE_AFTER: 900}, False, id="just_outside"),
        pytest.param({UPDATED_AT: float("-inf"), STALE_AFTER: 900}, False, id="never"),
    ],
)
def test_is_fresh(entry: dict, fresh: bool) -> None:
    """Test a value is fresh until it is older than its limit."""
    assert is_fresh(entry, now=1000.0) is fresh


def test_freshness_and_is_fresh_default_now() -> None:
    """Test freshness() stamps explicit or monotonic time and is_fresh uses monotonic default."""
    assert freshness(900, updated_at=123.0) == {UPDATED_AT: 123.0, STALE_AFTER: 900}

    with patch("custom_components.wemportal.utils.time.monotonic", return_value=1000.0):
        stamped = freshness(900)
        assert stamped == {UPDATED_AT: 1000.0, STALE_AFTER: 900}
        assert is_fresh(stamped) is True
        assert is_fresh({UPDATED_AT: 100.0, STALE_AFTER: 900}) is False
