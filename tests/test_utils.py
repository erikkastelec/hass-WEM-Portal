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

from custom_components.wemportal.utils import uom_to_device_class, uom_to_state_class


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
