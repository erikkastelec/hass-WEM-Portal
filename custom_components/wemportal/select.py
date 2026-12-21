"""
Select platform for wemportal component
"""

from typing import override

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from rapidfuzz import process, utils

from .const import _LOGGER
from .coordinator import WemPortalConfigEntry
from .entity import WemPortalWritableEntity


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: WemPortalConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Select entry setup."""

    coordinator = config_entry.runtime_data.coordinator
    known_selects: set[tuple[str, str]] = set()

    @callback
    def _async_add_new_selects() -> None:
        entities: list[WemPortalSelect] = []
        for device_id, entity_data in (coordinator.data or {}).items():
            if not isinstance(entity_data, dict):
                continue
            for unique_id, values in entity_data.items():
                if not isinstance(values, dict) or (device_id, unique_id) in known_selects:
                    continue
                if values.get("platform") == "select":
                    known_selects.add((device_id, unique_id))
                    entities.append(
                        WemPortalSelect(
                            coordinator, config_entry, device_id, unique_id, values
                        )
                    )
        if entities:
            async_add_entities(entities)

    _async_add_new_selects()
    config_entry.async_on_unload(coordinator.async_add_listener(_async_add_new_selects))


class WemPortalSelect(WemPortalWritableEntity, SelectEntity):
    """Representation of a WEM Portal Sensor."""

    def __init__(
        self, coordinator, config_entry: WemPortalConfigEntry, device_id, _unique_id, entity_data
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, config_entry, device_id, _unique_id, entity_data)
        self._options = entity_data["options"]
        self._options_names = entity_data["optionsNames"]
        self._attr_current_option = self._resolve_option(entity_data["value"])
        _LOGGER.debug('Init select: %s: "%s"', self._attr_name, self._attr_current_option)

    def _resolve_option(self, val) -> str | None:
        """Match a raw portal value to one of the select option names."""
        if val in self._options_names:
            return val
        if val in self._options:
            return self._options_names[self._options.index(val)]
        try:
            return self._options_names[self._options.index(int(val))]
        except (ValueError, TypeError):
            if val is not None and self._options_names:
                best_match, score, _ = process.extractOne(
                    str(val), self._options_names, processor=utils.default_process
                )
                if score >= 75:
                    return best_match

        _LOGGER.warning(
            "Value %s not found in options %s (names: %s) for select %s",
            val,
            self._options,
            self._options_names,
            self._attr_name,
        )
        return None

    @override
    async def async_select_option(self, option: str) -> None:
        """Call the API to change the parameter value"""
        await self._async_change_value(
            self._options[self._options_names.index(option)]
        )

        self._attr_current_option = option

        self.async_write_ha_state()

    @property
    @override
    def options(self) -> list[str]:
        """Return list of available options."""
        return self._options_names

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        try:
            val = self.coordinator.data[self._device_id][self._data_key]["value"]
        except KeyError:
            self._attr_current_option = None
            _LOGGER.warning("Can't find %s", self._attr_unique_id)
            _LOGGER.debug("Sensor data %s", self.coordinator.data)
        else:
            self._attr_current_option = self._resolve_option(val)

        self.async_write_ha_state()
