"""Base entities for the wemportal component."""

from typing import override

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import get_wemportal_unique_id
from .const import DOMAIN, _LOGGER
from .coordinator import WemPortalConfigEntry, WemPortalDataUpdateCoordinator
from .utils import is_fresh


def async_setup_platform_entities(
    config_entry: WemPortalConfigEntry,
    async_add_entities: AddEntitiesCallback,
    platform: str,
    entity_cls: type["WemPortalEntity"],
) -> None:
    """Register initial and dynamically discovered entities for a platform."""
    coordinator = config_entry.runtime_data.coordinator
    known_entities: set[tuple[str, str]] = set()

    @callback
    def _async_add_new_entities() -> None:
        if not coordinator.last_update_success or not isinstance(coordinator.data, dict):
            return

        entities: list[WemPortalEntity] = []
        new_keys: list[tuple[str, str]] = []
        for device_id, entity_data in coordinator.data.items():
            if not isinstance(entity_data, dict):
                continue
            for unique_id, values in entity_data.items():
                key = (str(device_id), str(unique_id))
                if (
                    not isinstance(values, dict)
                    or key in known_entities
                    or values.get("platform") != platform
                ):
                    continue
                try:
                    entity = entity_cls(
                        coordinator, config_entry, device_id, unique_id, values
                    )
                except (
                    KeyError,
                    TypeError,
                    ValueError,
                    IndexError,
                    AttributeError,
                    OverflowError,
                ) as exc:
                    _LOGGER.warning(
                        "Skipping malformed %s entity %s/%s: %s",
                        platform,
                        device_id,
                        unique_id,
                        exc,
                    )
                    continue
                entities.append(entity)
                new_keys.append(key)

        if entities:
            known_entities.update(new_keys)
            async_add_entities(entities)

    _async_add_new_entities()
    config_entry.async_on_unload(
        coordinator.async_add_listener(_async_add_new_entities)
    )


class WemPortalEntity(CoordinatorEntity[WemPortalDataUpdateCoordinator]):
    """Base entity for a WEM Portal parameter."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: WemPortalDataUpdateCoordinator,
        config_entry: WemPortalConfigEntry,
        device_id,
        data_key,
        entity_data,
    ) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        self._config_entry = config_entry
        self._device_id = device_id
        self._data_key = data_key
        self._parameter_id = entity_data["ParameterID"]
        self._attr_name = entity_data.get("friendlyName", data_key)
        self._attr_unique_id = get_wemportal_unique_id(
            config_entry.entry_id, str(device_id), str(data_key)
        )
        self._attr_icon = entity_data["icon"]
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{config_entry.entry_id}:{device_id}")},
            via_device_id=config_entry.runtime_data.hub_device_id,
            name=str(device_id),
            manufacturer="Weishaupt",
            model="WEM Portal",
            sw_version=coordinator.api.api_version,
        )

    @property
    @override
    def available(self) -> bool:
        """Return whether the value was refreshed recently enough to show it."""
        if not super().available:
            return False
        device_data = (self.coordinator.data or {}).get(self._device_id)
        entry = device_data.get(self._data_key) if isinstance(device_data, dict) else None
        return isinstance(entry, dict) and is_fresh(entry)


class WemPortalWritableEntity(WemPortalEntity):
    """Base entity for a WEM Portal parameter that can be changed."""

    def __init__(
        self,
        coordinator: WemPortalDataUpdateCoordinator,
        config_entry: WemPortalConfigEntry,
        device_id,
        data_key,
        entity_data,
    ) -> None:
        """Initialize the entity."""
        super().__init__(coordinator, config_entry, device_id, data_key, entity_data)
        self._module_index = entity_data["ModuleIndex"]
        self._module_type = entity_data["ModuleType"]

    async def _async_change_value(self, value) -> None:
        """Write a new value for this parameter to the WEM Portal."""
        await self.coordinator.api.change_value(
            self._device_id,
            self._parameter_id,
            self._module_index,
            self._module_type,
            value,
        )
