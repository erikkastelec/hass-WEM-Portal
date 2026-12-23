"""Utility functions for WEM Portal."""

import math
import time

from homeassistant.components.number import NumberDeviceClass
from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.const import (
    UnitOfEnergy,
    UnitOfPower,
    UnitOfVolumeFlowRate,
    UnitOfTemperature,
    UnitOfTime,
    UnitOfFrequency,
)

UPDATED_AT = "updated_at"
STALE_AFTER = "stale_after"


def freshness(stale_after: float, updated_at: float | None = None) -> dict:
    """Return the keys that stamp a value as refreshed now, or at the given time."""
    return {
        UPDATED_AT: time.monotonic() if updated_at is None else updated_at,
        STALE_AFTER: stale_after,
    }


def is_fresh(entry: dict, now: float | None = None) -> bool:
    """Return whether a value was refreshed recently enough to show it.

    Values without a stamp are always fresh.
    """
    if not isinstance(entry, dict):
        return True
    if entry.get(UPDATED_AT) is None or entry.get(STALE_AFTER) is None:
        return True
    if now is None:
        now = time.monotonic()
    return now - entry[UPDATED_AT] < entry[STALE_AFTER]


def fix_value_and_uom(val, uom):
    """
    Translate WEM specific values and units of measurement to Home Assistant.

    This function returns:
      * a valid Home Assistant UoM if it can be mapped 
        (see: https://github.com/home-assistant/core/blob/dev/homeassistant/const.py)
      * an empty string as UoM if the value is a number without any indication 
        of its unit of measurement (e.g., a counter)
      * None as UoM if the value is a string without any indication 
        of its unit of measurement (e.g., a status text)
    """

    # special case: volume flow rate
    if isinstance(val, str):
        stripped = val.strip()
        lowered = stripped.lower()
        for suffix in ("m3/h", "m³/h"):
            if lowered.endswith(suffix):
                num_part = stripped[: -len(suffix)].strip()
                if num_part in ("", "-", "--", "---"):
                    return None, UnitOfVolumeFlowRate.CUBIC_METERS_PER_HOUR
                try:
                    num = float(num_part.replace(",", "."))
                except (ValueError, OverflowError):
                    return val, None
                if not math.isfinite(num):
                    return None, UnitOfVolumeFlowRate.CUBIC_METERS_PER_HOUR
                return num, UnitOfVolumeFlowRate.CUBIC_METERS_PER_HOUR

    # special case: no unit of measurement
    if uom is None or not isinstance(uom, str):
        return val, None

    uom = uom.strip()

    # special case: empty string for unit of measurement for a number
    if uom == "":
        if isinstance(val, bool):
            return val, None
        raw = val.strip().replace(",", ".") if isinstance(val, str) else val
        try:
            num = float(raw)
        except (ValueError, TypeError, OverflowError):
            return val, None
        if not math.isfinite(num):
            return val, None
        return num, ""

    uom = {
        "w":        UnitOfPower.WATT,
        "kw (w)":   UnitOfPower.WATT,
        "kw":       UnitOfPower.KILO_WATT,
        "kwh":      UnitOfEnergy.KILO_WATT_HOUR,
        "kw (w)h":  UnitOfEnergy.WATT_HOUR,
        "h":        UnitOfTime.HOURS,
        "hz":       UnitOfFrequency.HERTZ,
        "m3/h":     UnitOfVolumeFlowRate.CUBIC_METERS_PER_HOUR,
        "m³/h":     UnitOfVolumeFlowRate.CUBIC_METERS_PER_HOUR,
    }.get(uom.lower(), uom)
    return val, uom

def uom_to_device_class(uom):
    """Return the device_class of this unit of measurement, if any."""

    # see: <https://developers.home-assistant.io/docs/core/entity/sensor/#available-device-classes>
    return {
        # "%" represents generic percentages (valve position, pump speed, power
        # demand), not electrical power factor. Mapping it to POWER_FACTOR also
        # allows UnitlessRatioConverter to convert "%" to a unitless ratio (e.g. 5 % -> 0.05).
        UnitOfTemperature.CELSIUS:                  SensorDeviceClass.TEMPERATURE,
        UnitOfTemperature.KELVIN:                   SensorDeviceClass.TEMPERATURE,
        UnitOfEnergy.KILO_WATT_HOUR:                SensorDeviceClass.ENERGY,
        UnitOfEnergy.WATT_HOUR:                     SensorDeviceClass.ENERGY,
        UnitOfPower.KILO_WATT:                      SensorDeviceClass.POWER,
        UnitOfPower.WATT:                           SensorDeviceClass.POWER,
        UnitOfTime.HOURS:                           SensorDeviceClass.DURATION,
        UnitOfFrequency.HERTZ:                      SensorDeviceClass.FREQUENCY,
        UnitOfVolumeFlowRate.CUBIC_METERS_PER_HOUR: SensorDeviceClass.VOLUME_FLOW_RATE,
    }.get(uom, None) # return None if no device class is available

def uom_to_number_device_class(uom) -> NumberDeviceClass | None:
    """Return the NumberDeviceClass of this unit of measurement, if any."""

    # see: <https://developers.home-assistant.io/docs/core/entity/number/#available-device-classes>
    return {
        # "%" is intentionally omitted; see uom_to_device_class for details.
        UnitOfTemperature.CELSIUS:                  NumberDeviceClass.TEMPERATURE,
        UnitOfTemperature.KELVIN:                   NumberDeviceClass.TEMPERATURE,
        UnitOfEnergy.KILO_WATT_HOUR:                NumberDeviceClass.ENERGY,
        UnitOfEnergy.WATT_HOUR:                     NumberDeviceClass.ENERGY,
        UnitOfPower.KILO_WATT:                      NumberDeviceClass.POWER,
        UnitOfPower.WATT:                           NumberDeviceClass.POWER,
        UnitOfTime.HOURS:                           NumberDeviceClass.DURATION,
        UnitOfFrequency.HERTZ:                      NumberDeviceClass.FREQUENCY,
        UnitOfVolumeFlowRate.CUBIC_METERS_PER_HOUR: NumberDeviceClass.VOLUME_FLOW_RATE,
    }.get(uom, None) # return None if no device class is available

def uom_to_state_class(uom):
    """Return the state class of this unit of measurement, if any."""

    # see: <https://developers.home-assistant.io/docs/core/entity/sensor/#available-state-classes>
    return {
        "":                                         SensorStateClass.MEASUREMENT,
        "%":                                        SensorStateClass.MEASUREMENT,
        UnitOfTemperature.CELSIUS:                  SensorStateClass.MEASUREMENT,
        UnitOfTemperature.KELVIN:                   SensorStateClass.MEASUREMENT,
        UnitOfEnergy.KILO_WATT_HOUR:                SensorStateClass.TOTAL_INCREASING,
        UnitOfEnergy.WATT_HOUR:                     SensorStateClass.TOTAL_INCREASING,
        UnitOfPower.KILO_WATT:                      SensorStateClass.MEASUREMENT,
        UnitOfPower.WATT:                           SensorStateClass.MEASUREMENT,
        UnitOfTime.HOURS:                           SensorStateClass.TOTAL_INCREASING,
        UnitOfFrequency.HERTZ:                      SensorStateClass.MEASUREMENT,
        UnitOfVolumeFlowRate.CUBIC_METERS_PER_HOUR: SensorStateClass.MEASUREMENT,
    }.get(uom, None) # return None if no state class is available
