"""
Number platform for wemportal component
"""

import math
from typing import override

from homeassistant.components.number import NumberEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import _LOGGER
from .coordinator import WemPortalConfigEntry
from .entity import WemPortalWritableEntity, async_setup_platform_entities
from .utils import fix_value_and_uom, uom_to_number_device_class


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: WemPortalConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Number entry setup."""
    async_setup_platform_entities(
        config_entry, async_add_entities, "number", WemPortalNumber
    )


class WemPortalNumber(WemPortalWritableEntity, NumberEntity):
    """Representation of a WEM Portal number."""

    def _validated_native_value(self, val, uom=None) -> float | None:
        """Return a Home Assistant-safe finite float native value."""
        if val is None:
            return None

        if isinstance(val, bool):
            _LOGGER.warning(
                'Invalid number value for "%s": %r -> set to None',
                self._attr_name,
                val,
            )
            return None

        if isinstance(val, str):
            val = val.strip().replace(",", ".")
            if val == "":
                _LOGGER.warning(
                    'Invalid number value for "%s": %r -> set to None',
                    self._attr_name,
                    val,
                )
                return None

        try:
            num = float(val)
        except (TypeError, ValueError, OverflowError):
            _LOGGER.warning(
                'Invalid numeric number value for "%s": %r -> set to None',
                self._attr_name,
                val,
            )
            return None

        if not math.isfinite(num):
            _LOGGER.warning(
                'Non-finite number value for "%s": %r -> set to None',
                self._attr_name,
                val,
            )
            return None

        return num

    def __init__(
        self, coordinator, config_entry: WemPortalConfigEntry, device_id, _unique_id, entity_data
    ) -> None:
        """Initialize the number."""
        super().__init__(coordinator, config_entry, device_id, _unique_id, entity_data)

        val, uom = fix_value_and_uom(entity_data["value"], entity_data["unit"])

        self._attr_native_unit_of_measurement = uom
        self._attr_native_value = self._validated_native_value(val, uom)
        self._attr_native_min_value = entity_data["min_value"]
        self._attr_native_max_value = entity_data["max_value"]
        self._attr_native_step = entity_data["step"]

        _LOGGER.debug(
            'Init number: %s: "%s" [%s]', 
            self._attr_name, 
            self._attr_native_value, 
            self._attr_native_unit_of_measurement
        )

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Update the current value."""
        await self._async_change_value(value)
        self._attr_native_value = value  # type: ignore
        self.async_write_ha_state()

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""

        try:
            entity_data = self.coordinator.data[self._device_id][self._data_key]
            val, uom = fix_value_and_uom(entity_data["value"], entity_data["unit"])

            self._attr_native_value = self._validated_native_value(val, uom)

            # set uom if it references a valid non-trivial unit of measurement
            if uom not in (None, ""):
                self._attr_native_unit_of_measurement = uom

            _LOGGER.debug(
                'Update number: %s: "%s" [%s]', 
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
    def device_class(self):
        """Return the device class of the number."""
        return uom_to_number_device_class(self._attr_native_unit_of_measurement)
