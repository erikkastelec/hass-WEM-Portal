"""
Sensor platform for wemportal component
"""

import math
from typing import override

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import _LOGGER
from .coordinator import WemPortalConfigEntry
from .entity import WemPortalEntity, async_setup_platform_entities
from .utils import fix_value_and_uom, uom_to_device_class, uom_to_state_class


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: WemPortalConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Sensor entry setup."""
    async_setup_platform_entities(
        config_entry, async_add_entities, "sensor", WemPortalSensor
    )


class WemPortalSensor(WemPortalEntity, SensorEntity):
    """Representation of a WEM Portal Sensor."""

    def _is_numeric_sensor(self, uom) -> bool:
        """Return whether the sensor represents a numeric value."""
        effective_uom = uom
        if effective_uom is None:
            effective_uom = getattr(self, "_attr_native_unit_of_measurement", None)
        non_numeric_device_classes = {
            None,
            SensorDeviceClass.ENUM,
            SensorDeviceClass.DATE,
            SensorDeviceClass.TIMESTAMP,
        }
        return (
            (effective_uom is not None)
            or (self.state_class not in (None, ""))
            or (self.device_class not in non_numeric_device_classes)
        )

    def _validated_native_value(self, val, uom):
        """Return a Home Assistant-safe native value."""
        is_numeric_sensor = self._is_numeric_sensor(uom)

        # None means the WEM Portal has no value right now, which isn't an error
        if val is None:
            return None

        if isinstance(val, bool):
            if is_numeric_sensor:
                _LOGGER.warning(
                    'Invalid numeric sensor value for "%s": %r -> set to None',
                    self._attr_name,
                    val,
                )
                return None
            return val

        if isinstance(val, str):
            val = val.strip()
            if val == "":
                _LOGGER.warning(
                    'Invalid sensor value for "%s": %r -> set to None',
                    self._attr_name,
                    val,
                )
                return None
            if not is_numeric_sensor and val.startswith("{"):
                return "Programmed"

        if is_numeric_sensor:
            raw = val.replace(",", ".") if isinstance(val, str) else val
            try:
                num = float(raw)
            except (TypeError, ValueError, OverflowError):
                _LOGGER.warning(
                    'Invalid numeric sensor value for "%s": %r -> set to None',
                    self._attr_name,
                    val,
                )
                return None
            if not math.isfinite(num):
                _LOGGER.warning(
                    'Non-finite numeric sensor value for "%s": %r -> set to None',
                    self._attr_name,
                    val,
                )
                return None
            return num

        if isinstance(val, float) and not math.isfinite(val):
            _LOGGER.warning(
                'Non-finite sensor value for "%s": %r -> set to None',
                self._attr_name,
                val,
            )
            return None

        return val

    def __init__(
        self, coordinator, config_entry: WemPortalConfigEntry, device_id, _unique_id, entity_data
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, config_entry, device_id, _unique_id, entity_data)

        val, uom = fix_value_and_uom(entity_data["value"], entity_data["unit"])

        if uom is None and entity_data.get("unit") == "":
            self._attr_native_unit_of_measurement = ""
        else:
            self._attr_native_unit_of_measurement = uom
        self._attr_device_class = entity_data.get("device_class")
        self._attr_state_class = entity_data.get("state_class")
        self._attr_native_value = self._validated_native_value(val, uom)

        _LOGGER.debug(
            'Init sensor: %s: "%s" [%s]',
            self._attr_name,
            self._attr_native_value,
            self._attr_native_unit_of_measurement
        )

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""

        try:

            entity_data = self.coordinator.data[self._device_id][self._data_key]
            val, uom = fix_value_and_uom(entity_data["value"], entity_data["unit"])

            # set uom if it references a valid non-trivial unit of measurement
            if uom is not None and uom != "":
                self._attr_native_unit_of_measurement = uom
            elif entity_data.get("unit") == "":
                self._attr_native_unit_of_measurement = ""

            self._attr_native_value = self._validated_native_value(val, uom)

            _LOGGER.debug(
                'Update sensor: %s: "%s" [%s]', 
                self._attr_name, 
                self._attr_native_value, 
                self._attr_native_unit_of_measurement
            )

        except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as exc:
            self._attr_native_value = None
            _LOGGER.warning("Can't find %s (%s)", self._attr_unique_id, exc)
            _LOGGER.debug("Sensor data %s", self.coordinator.data)

        self.async_write_ha_state()

    @property
    @override
    def entity_category(self):
        """Return the entity category."""
        if any(x in self._attr_unique_id for x in ["ConnectionStatus", "HasErrors", "ErrorMessages"]):
            return EntityCategory.DIAGNOSTIC
        return None

    @property
    @override
    def device_class(self):
        """Return the device class of the sensor."""
        if self._attr_device_class is not None:
            return self._attr_device_class
        return uom_to_device_class(self._attr_native_unit_of_measurement)

    @property
    @override
    def state_class(self):
        """Return the state class of the sensor."""
        if self._attr_state_class not in (None, ""):
            return self._attr_state_class
        return uom_to_state_class(self._attr_native_unit_of_measurement)

    @property
    @override
    def extra_state_attributes(self):
        """Return the state attributes of this device."""
        attr = {}
        try:
            entity_data = self.coordinator.data[self._device_id][self._data_key]
            if not isinstance(entity_data, dict):
                return attr
            if "CircuitTimesDay" in entity_data:
                attr["CircuitTimesDay"] = entity_data["CircuitTimesDay"]
            if "PossibleValues" in entity_data:
                attr["PossibleValues"] = entity_data["PossibleValues"]
            raw_val = entity_data.get("value")
            if (
                not self._is_numeric_sensor(self._attr_native_unit_of_measurement)
                and isinstance(raw_val, str)
                and raw_val.strip().startswith("{")
            ):
                attr["Raw_JSON"] = raw_val
        except (KeyError, TypeError, AttributeError):
            pass
            
        return attr
