"""
Select platform for wemportal component
"""

import math
from typing import override

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from rapidfuzz import process, utils

from .const import _LOGGER
from .coordinator import WemPortalConfigEntry
from .entity import WemPortalWritableEntity, async_setup_platform_entities


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: WemPortalConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Select entry setup."""
    async_setup_platform_entities(
        config_entry, async_add_entities, "select", WemPortalSelect
    )


class WemPortalSelect(WemPortalWritableEntity, SelectEntity):
    """Representation of a WEM Portal select."""

    def __init__(
        self, coordinator, config_entry: WemPortalConfigEntry, device_id, _unique_id, entity_data
    ) -> None:
        """Initialize the select."""
        super().__init__(coordinator, config_entry, device_id, _unique_id, entity_data)
        options = entity_data["options"]
        options_names = entity_data["optionsNames"]
        if (
            not isinstance(options, list)
            or not isinstance(options_names, list)
            or not options
            or len(options) != len(options_names)
            or not all(isinstance(name, str) for name in options_names)
        ):
            raise ValueError(
                f"Invalid options/optionsNames for select {self._attr_name}: "
                f"options={options!r}, optionsNames={options_names!r}"
            )
        self._options = options
        self._options_names = options_names
        self._attr_current_option = self._resolve_option(entity_data["value"])
        _LOGGER.debug('Init select: %s: "%s"', self._attr_name, self._attr_current_option)

    def _resolve_option(self, val) -> str | None:
        """Match a raw portal value to one of the select option names."""
        if val is None:
            return None

        if isinstance(val, bool):
            _LOGGER.warning(
                "Value %s not found in options %s (names: %s) for select %s",
                val,
                self._options,
                self._options_names,
                self._attr_name,
            )
            return None

        if isinstance(val, str) and val in self._options_names:
            return val

        for opt, name in zip(self._options, self._options_names):
            if not isinstance(opt, bool) and opt == val:
                return name

        is_numeric = False
        int_val = None
        if isinstance(val, (int, float)):
            is_numeric = True
            try:
                if math.isfinite(val) and float(val).is_integer():
                    int_val = int(val)
            except OverflowError:
                pass
        elif isinstance(val, str):
            try:
                parsed = float(val.strip().replace(",", "."))
            except (ValueError, OverflowError):
                pass
            else:
                is_numeric = True
                if math.isfinite(parsed) and parsed.is_integer():
                    int_val = int(parsed)

        if int_val is not None:
            for opt, name in zip(self._options, self._options_names):
                if not isinstance(opt, bool) and opt == int_val:
                    return name

        if is_numeric:
            _LOGGER.warning(
                "Value %s not found in options %s (names: %s) for select %s",
                val,
                self._options,
                self._options_names,
                self._attr_name,
            )
            return None

        if self._options_names:
            processed = utils.default_process(str(val))
            if processed:
                match = process.extractOne(
                    processed,
                    self._options_names,
                    processor=utils.default_process,
                    score_cutoff=75,
                )
                if match is not None:
                    return match[0]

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
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as exc:
            self._attr_current_option = None
            _LOGGER.warning("Can't find %s (%s)", self._attr_unique_id, exc)
            _LOGGER.debug("Sensor data %s", self.coordinator.data)
        else:
            self._attr_current_option = self._resolve_option(val)

        self.async_write_ha_state()
