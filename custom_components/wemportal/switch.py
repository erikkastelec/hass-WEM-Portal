"""
Switch platform for wemportal component
"""

from typing import Any, override

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import _LOGGER
from .coordinator import WemPortalConfigEntry
from .entity import WemPortalWritableEntity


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

    coordinator = config_entry.runtime_data.coordinator
    known_switches: set[tuple[str, str]] = set()

    @callback
    def _async_add_new_switches() -> None:
        entities: list[WemPortalSwitch] = []
        for device_id, entity_data in (coordinator.data or {}).items():
            if not isinstance(entity_data, dict):
                continue
            for unique_id, values in entity_data.items():
                if not isinstance(values, dict) or (device_id, unique_id) in known_switches:
                    continue
                if values.get("platform") == "switch":
                    entities.append(
                        WemPortalSwitch(
                            coordinator, config_entry, device_id, unique_id, values
                        )
                    )
                    known_switches.add((device_id, unique_id))
        if entities:
            async_add_entities(entities)

    _async_add_new_switches()
    config_entry.async_on_unload(coordinator.async_add_listener(_async_add_new_switches))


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
