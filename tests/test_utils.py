"""Test the wemportal utility functions."""

import pytest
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
    is_fresh,
    uom_to_device_class,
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
        pytest.param({UPDATED_AT: 1000.0, STALE_AFTER: 900}, True, id="new"),
        pytest.param({UPDATED_AT: 101.0, STALE_AFTER: 900}, True, id="just_within"),
        pytest.param({UPDATED_AT: 100.0, STALE_AFTER: 900}, False, id="just_outside"),
        pytest.param({UPDATED_AT: float("-inf"), STALE_AFTER: 900}, False, id="never"),
    ],
)
def test_is_fresh(entry: dict, fresh: bool) -> None:
    """Test a value is fresh until it is older than its limit."""
    assert is_fresh(entry, now=1000.0) is fresh
