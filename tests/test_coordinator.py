"""Test the wemportal coordinator."""
import copy
import time
from datetime import timedelta
from unittest.mock import MagicMock, call, patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    load_json_object_fixture,
)

from custom_components.wemportal.const import (
    DEFAULT_CONF_SCAN_INTERVAL_API_VALUE,
    DOMAIN,
)
from custom_components.wemportal.exceptions import (
    AuthError,
    MaintenanceError,
    WemPortalError,
)
from custom_components.wemportal.utils import STALE_AFTER, UPDATED_AT

DEVICE_ID = "1234"
SENSOR_KEY = "Wärmeerzeuger-Temperatur"
STATUS_KEY = f"{DEVICE_ID}-ConnectionStatus"
UPDATE_INTERVAL = timedelta(seconds=DEFAULT_CONF_SCAN_INTERVAL_API_VALUE)


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> str:
    """Set up the integration and return the entity ID of the temperature sensor."""
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{entry.entry_id}:{DEVICE_ID}:{SENSOR_KEY}"
    )
    assert entity_id is not None
    return entity_id


async def _tick(hass: HomeAssistant, freezer: FrozenDateTimeFactory, delta: timedelta) -> None:
    """Move the time forward and run what is due."""
    freezer.tick(delta)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def test_slow_data_after_first_refresh(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
) -> None:
    """Test schedules and statistics are fetched right after the setup, then regularly."""
    await _setup(hass, mock_config_entry)
    assert mock_wemportal_api.fetch_data.call_args_list == [call([], False)]

    await _tick(hass, freezer, timedelta(seconds=1))
    assert mock_wemportal_api.fetch_data.call_args_list == [call([], False), call([], True)]

    # HA adds up to a second of jitter to the schedule, so check with some margin
    await _tick(hass, freezer, UPDATE_INTERVAL - timedelta(seconds=2))
    assert mock_wemportal_api.fetch_data.call_count == 2

    await _tick(hass, freezer, timedelta(seconds=4))
    assert mock_wemportal_api.fetch_data.call_args_list[-1] == call([], True)
    assert mock_wemportal_api.fetch_data.call_count == 3


async def test_update_refreshes_state(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
) -> None:
    """Test a refresh updates the entity states."""
    entity_id = await _setup(hass, mock_config_entry)
    assert hass.states.get(entity_id).state == "21.5"

    data = load_json_object_fixture("api_data.json")
    data[DEVICE_ID][SENSOR_KEY]["value"] = 22.0
    mock_wemportal_api.fetch_data.return_value = data
    await _tick(hass, freezer, timedelta(seconds=1))

    assert hass.states.get(entity_id).state == "22.0"


async def test_update_failed(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
) -> None:
    """Test the entities become unavailable while updates fail and recover after."""
    entity_id = await _setup(hass, mock_config_entry)
    data = mock_wemportal_api.fetch_data.return_value

    mock_wemportal_api.fetch_data.side_effect = WemPortalError("Server error")
    await _tick(hass, freezer, timedelta(seconds=1))
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    mock_wemportal_api.fetch_data.side_effect = None
    mock_wemportal_api.fetch_data.return_value = data
    await _tick(hass, freezer, UPDATE_INTERVAL)
    assert hass.states.get(entity_id).state == "21.5"


async def test_auth_failed(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
) -> None:
    """Test an authentication error makes the entities unavailable and stops polling."""
    entity_id = await _setup(hass, mock_config_entry)

    mock_wemportal_api.fetch_data.side_effect = AuthError("Invalid credentials")
    await _tick(hass, freezer, timedelta(seconds=1))
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    await _tick(hass, freezer, UPDATE_INTERVAL)
    assert mock_wemportal_api.fetch_data.call_count == 2


async def test_maintenance_keeps_polling(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
) -> None:
    """Test portal maintenance doesn't start a reauth or recreate the API and recovers."""
    entity_id = await _setup(hass, mock_config_entry)
    data = mock_wemportal_api.fetch_data.return_value
    coordinator = mock_config_entry.runtime_data.coordinator
    initial_api = coordinator.api

    mock_wemportal_api.fetch_data.side_effect = MaintenanceError("Under maintenance")
    with patch.object(
        coordinator, "_create_api", side_effect=lambda *args, **kwargs: MagicMock()
    ) as mock_create_api:
        await _tick(hass, freezer, timedelta(seconds=1))
        assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
        assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        assert coordinator.api is initial_api

        await _tick(hass, freezer, UPDATE_INTERVAL)
        assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
        assert coordinator.api is initial_api
        assert mock_wemportal_api.fetch_data.call_count == 3
        mock_create_api.assert_not_called()

        mock_wemportal_api.fetch_data.side_effect = None
        mock_wemportal_api.fetch_data.return_value = data
        await _tick(hass, freezer, UPDATE_INTERVAL)
        assert mock_wemportal_api.fetch_data.call_count == 4
        assert coordinator.api is initial_api
        assert hass.states.get(entity_id).state == "21.5"


async def test_maintenance_does_not_count_toward_recreate(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
) -> None:
    """Test a MaintenanceError followed by one WemPortalError does not recreate the API."""
    await _setup(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data.coordinator
    initial_api = coordinator.api

    with patch.object(
        coordinator, "_create_api", side_effect=lambda *args, **kwargs: MagicMock()
    ) as mock_create_api:
        mock_wemportal_api.fetch_data.side_effect = MaintenanceError("Under maintenance")
        await _tick(hass, freezer, timedelta(seconds=1))
        assert coordinator.num_failed == 0
        assert coordinator.api is initial_api

        mock_wemportal_api.fetch_data.side_effect = WemPortalError("Server error")
        await _tick(hass, freezer, UPDATE_INTERVAL)
        assert coordinator.num_failed == 1
        assert coordinator.api is initial_api
        mock_create_api.assert_not_called()


async def test_disabled_devices_not_fetched(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
) -> None:
    """Test data is only fetched for devices that aren't disabled."""
    mock_config_entry.add_to_hass(hass)
    device_registry = dr.async_get(hass)
    for device_id in (DEVICE_ID, "5678"):
        device_registry.async_get_or_create(
            config_entry_id=mock_config_entry.entry_id,
            identifiers={(DOMAIN, f"{mock_config_entry.entry_id}:{device_id}")},
        )
    disabled_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{mock_config_entry.entry_id}:5678"), mock_config_entry.entry_id
    )
    device_registry.async_update_device(
        disabled_device.id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    mock_wemportal_api.data = {DEVICE_ID: {}, "5678": {}}

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_wemportal_api.fetch_data.call_args_list == [call([DEVICE_ID], False)]


@pytest.mark.parametrize(
    ("options", "interval"),
    [
        pytest.param({}, 300, id="default"),
        pytest.param({"mode": "api", "api_scan_interval": 120}, 120, id="api"),
        pytest.param({"mode": "web", "scan_interval": 900}, 900, id="web"),
        pytest.param(
            {"mode": "both", "scan_interval": 900, "api_scan_interval": 120},
            120,
            id="both",
        ),
    ],
)
async def test_update_interval_per_mode(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_wemportal_api: MagicMock,
    options: dict[str, str | int],
    interval: int,
) -> None:
    """Test the update interval follows the mode and its scan interval."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        data={CONF_USERNAME: "user", CONF_PASSWORD: "pass"},
        options=options,
    )
    await _setup(hass, entry)
    await _tick(hass, freezer, timedelta(seconds=1))

    # HA adds up to a second of jitter to the schedule, so check with some margin
    await _tick(hass, freezer, timedelta(seconds=interval - 2))
    assert mock_wemportal_api.fetch_data.call_count == 2

    await _tick(hass, freezer, timedelta(seconds=4))
    assert mock_wemportal_api.fetch_data.call_count == 3


async def test_stale_values_unavailable(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
) -> None:
    """Test values that weren't refreshed in time are unavailable, unlike the device status."""
    data = load_json_object_fixture("api_data.json")
    stale = {UPDATED_AT: time.monotonic() - 1000, STALE_AFTER: 900}
    data[DEVICE_ID][SENSOR_KEY].update(stale)
    data[DEVICE_ID][STATUS_KEY] = {
        "friendlyName": "Connection Status",
        "ParameterID": "ConnectionStatus",
        "unit": None,
        "value": "busy",
        "icon": "mdi:network",
        "platform": "sensor",
        UPDATED_AT: time.monotonic(),
        STALE_AFTER: 900,
    }
    mock_wemportal_api.fetch_data.return_value = data

    entity_id = await _setup(hass, mock_config_entry)
    status_entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{mock_config_entry.entry_id}:{DEVICE_ID}:{STATUS_KEY}"
    )

    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
    assert hass.states.get(status_entity_id).state == "busy"

    data = copy.deepcopy(data)
    data[DEVICE_ID][SENSOR_KEY][UPDATED_AT] = time.monotonic()
    mock_wemportal_api.fetch_data.return_value = data
    await _tick(hass, freezer, timedelta(seconds=1))

    assert hass.states.get(entity_id).state == "21.5"


async def test_missing_entry_unavailable(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
) -> None:
    """Test an entity becomes unavailable when its entry is missing from coordinator data."""
    entity_id = await _setup(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data.coordinator
    assert hass.states.get(entity_id).state == "21.5"

    data = copy.deepcopy(mock_wemportal_api.fetch_data.return_value)
    del data[DEVICE_ID][SENSOR_KEY]
    mock_wemportal_api.fetch_data.return_value = data
    await _tick(hass, freezer, timedelta(seconds=3))

    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    mock_wemportal_api.fetch_data.return_value = {}
    await _tick(hass, freezer, UPDATE_INTERVAL + timedelta(seconds=2))

    assert mock_wemportal_api.fetch_data.call_count == 3
    assert coordinator.data == {}
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
