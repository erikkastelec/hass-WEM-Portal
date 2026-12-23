"""
Switch platform for wemportal component
"""

from typing import Any, override

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import _LOGGER
from .coordinator import WemPortalConfigEntry
from .entity import WemPortalWritableEntity, async_setup_platform_entities


def _is_on_value(val: Any) -> bool | None:
    """Return the switch state represented by a portal value."""
    if val is None:
        return None
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        if val == 1:
            return True
        if val == 0:
            return False
        return None
    if isinstance(val, str):
        normalized = val.strip().lower()
        if normalized in ("1", "1.0", "on", "ein", "true"):
            return True
        if normalized in ("0", "0.0", "off", "aus", "false"):
            return False
        return None
    return None


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: WemPortalConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Switch entry setup."""
    async_setup_platform_entities(
        config_entry, async_add_entities, "switch", WemPortalSwitch
    )


class WemPortalSwitch(WemPortalWritableEntity, SwitchEntity):
    """Representation of a WEM Portal switch."""

    _attr_device_class = SwitchDeviceClass.SWITCH

    def __init__(
        self,
        coordinator,
        config_entry: WemPortalConfigEntry,
        device_id,
        _unique_id,
        entity_data,
    ) -> None:
        """Initialize the switch."""
        super().__init__(coordinator, config_entry, device_id, _unique_id, entity_data)

        self._attr_is_on = _is_on_value(entity_data["value"])

        _LOGGER.debug('Init switch: %s: "%s"', self._attr_name, self._attr_is_on)

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_change_value(1.0)
        self._attr_is_on = True
        self.async_write_ha_state()

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_change_value(0.0)
        self._attr_is_on = False
        self.async_write_ha_state()

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        try:
            temp_val = self.coordinator.data[self._device_id][self._data_key]["value"]
            self._attr_is_on = _is_on_value(temp_val)

            _LOGGER.debug('Update switch: %s: "%s"', self._attr_name, self._attr_is_on)

        except (KeyError, TypeError):
            self._attr_is_on = None
            _LOGGER.warning("Can't find %s", self._attr_unique_id)
            _LOGGER.debug("Switch data %s", self.coordinator.data)

        self.async_write_ha_state()
