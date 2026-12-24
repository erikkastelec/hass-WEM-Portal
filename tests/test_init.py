"""Test the wemportal setup."""
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    load_json_object_fixture,
)

from custom_components.wemportal import async_migrate_entry, coordinator, migrate_unique_ids
from custom_components.wemportal.const import CONF_LANGUAGE, CONF_MODE, DOMAIN
from custom_components.wemportal.exceptions import AuthError, MaintenanceError

DEVICE_ID = "1234"


@pytest.mark.usefixtures("mock_wemportal_api")
async def test_child_device_via_hub(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test entities share a child device linked to the hub device."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entry_id = mock_config_entry.entry_id
    device_registry = dr.async_get(hass)
    hub = device_registry.async_get_device_by_identifier((DOMAIN, entry_id), entry_id)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{entry_id}:{DEVICE_ID}"), entry_id
    )
    assert hub is not None
    assert device is not None
    assert device.via_device_id == hub.id
    assert device.manufacturer == "Weishaupt"
    assert device.model == "WEM Portal"
    assert device.sw_version == "1.2.3"

    entities = er.async_entries_for_config_entry(er.async_get(hass), entry_id)
    assert {entity.domain for entity in entities} == {
        "sensor",
        "number",
        "select",
        "switch",
    }
    assert all(entity.device_id == device.id for entity in entities)


@pytest.mark.parametrize(
    ("side_effect", "state", "reauth"),
    [
        pytest.param(MaintenanceError("Under maintenance"), ConfigEntryState.SETUP_RETRY, False, id="maintenance"),
        pytest.param(AuthError("Invalid credentials"), ConfigEntryState.SETUP_ERROR, True, id="auth_error"),
    ],
)
async def test_setup_login_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
    side_effect: Exception,
    state: ConfigEntryState,
    reauth: bool,
) -> None:
    """Test the setup retries during portal maintenance, but asks for a new password when rejected."""
    mock_wemportal_api.fetch_data.side_effect = side_effect
    mock_config_entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is state
    assert bool(hass.config_entries.flow.async_progress_by_handler(DOMAIN)) is reauth


async def test_parameter_cache_stored(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
) -> None:
    """Test the parameter definitions are loaded, saved and removed with the entry."""
    mock_config_entry.add_to_hass(hass)
    storage_key = f"{DOMAIN}.{mock_config_entry.entry_id}"
    hass_storage[storage_key] = {"version": 1, "key": storage_key, "data": {"1234": "old"}}
    mock_wemportal_api.parameter_cache = {"1234": "new"}
    mock_wemportal_api.parameter_cache_changed = True

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert coordinator.WemPortalApi.call_args.kwargs["parameter_cache"] == {"1234": "old"}
    assert hass_storage[storage_key]["data"] == {"1234": "new"}

    await hass.config_entries.async_remove(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert storage_key not in hass_storage


async def test_sensors_added_after_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
) -> None:
    """Test sensors from schedules and statistics are added when they show up."""
    data = load_json_object_fixture("api_data.json")
    schedule = {
        "friendlyName": "Heating Program 1",
        "ParameterID": "Heizprogramm1",
        "unit": None,
        "value": "Active",
        "icon": "mdi:calendar-clock",
        "platform": "sensor",
    }
    mock_wemportal_api.fetch_data.side_effect = [
        data,
        {DEVICE_ID: {**data[DEVICE_ID], "HZK0-Heizprogramm1": schedule}},
    ]
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_wemportal_api.fetch_data.call_args_list == [call([], False)]

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=2))
    await hass.async_block_till_done()

    assert mock_wemportal_api.fetch_data.call_args_list == [
        call([], False),
        call([], True),
    ]
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor",
        DOMAIN,
        f"{mock_config_entry.entry_id}:{DEVICE_ID}:HZK0-Heizprogramm1",
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == "Active"


async def test_setup_zero_devices(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_wemportal_api: MagicMock,
) -> None:
    """Test setup succeeds cleanly when the account has no devices."""
    mock_wemportal_api.fetch_data.return_value = {}
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert er.async_entries_for_config_entry(er.async_get(hass), mock_config_entry.entry_id) == []


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(None, id="none"),
        pytest.param({}, id="empty"),
        pytest.param("invalid", id="top_level_str"),
        pytest.param(["1234"], id="top_level_list"),
        pytest.param(123, id="top_level_int"),
        pytest.param({DEVICE_ID: None}, id="device_none"),
        pytest.param({DEVICE_ID: "invalid"}, id="device_non_dict"),
    ],
)
async def test_migrate_unique_ids_empty_or_invalid_data(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    data: Any,
) -> None:
    """Test migrate_unique_ids returns cleanly for empty or non-dict coordinator data."""
    mock_coordinator = MagicMock(data=data)
    mock_coordinator.async_refresh = AsyncMock()
    await migrate_unique_ids(hass, mock_config_entry, mock_coordinator)
    mock_coordinator.async_refresh.assert_not_called()


@pytest.mark.parametrize(
    "first_device_data",
    [
        pytest.param(None, id="first_device_none"),
        pytest.param({}, id="first_device_empty"),
    ],
)
async def test_migrate_unique_ids_skips_invalid_entries_and_migrates_all_devices(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    first_device_data: Any,
) -> None:
    """Test migrate_unique_ids skips invalid siblings, migrates device #2, and does not refresh."""
    mock_config_entry.add_to_hass(hass)
    entity_reg = er.async_get(hass)
    second_device_id = "5678"
    old_id = f"{second_device_id}-FlowTemp"
    expected_new_id = f"{mock_config_entry.entry_id}:{second_device_id}:FlowTemp"
    entry = entity_reg.async_get_or_create(
        "sensor",
        DOMAIN,
        old_id,
        config_entry=mock_config_entry,
    )

    mock_coordinator = MagicMock(
        data={
            DEVICE_ID: first_device_data,
            second_device_id: {
                "ConnectionStatus": 0,
                "bad_none": None,
                "bad_str": "oops",
                "FlowTemp": {
                    "friendlyName": "Flow Temperature",
                    "ParameterID": "Vorlauftemperatur",
                    "platform": None,
                },
            },
        }
    )
    mock_coordinator.async_refresh = AsyncMock()

    await migrate_unique_ids(hass, mock_config_entry, mock_coordinator)

    assert entity_reg.async_get(entry.entity_id).unique_id == expected_new_id
    assert entity_reg.async_get_entity_id("sensor", DOMAIN, old_id) is None
    mock_coordinator.async_refresh.assert_not_called()


async def test_migrate_unique_ids_skips_invalid_siblings_on_first_device(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test migrate_unique_ids skips non-dict siblings while migrating a valid entity on device #1."""
    mock_config_entry.add_to_hass(hass)
    entity_reg = er.async_get(hass)
    old_id = "OutsideTemp"
    expected_new_id = f"{mock_config_entry.entry_id}:{DEVICE_ID}:OutsideTemp"
    entry = entity_reg.async_get_or_create(
        "sensor",
        DOMAIN,
        old_id,
        config_entry=mock_config_entry,
    )

    mock_coordinator = MagicMock(
        data={
            DEVICE_ID: {
                "ConnectionStatus": 0,
                "bad_none": None,
                "bad_str": "oops",
                "OutsideTemp": {
                    "friendlyName": "Outside Temperature",
                    "ParameterID": "Aussentemperatur",
                    "platform": "sensor",
                },
            }
        }
    )
    mock_coordinator.async_refresh = AsyncMock()

    await migrate_unique_ids(hass, mock_config_entry, mock_coordinator)

    assert entity_reg.async_get(entry.entity_id).unique_id == expected_new_id
    assert entity_reg.async_get_entity_id("sensor", DOMAIN, old_id) is None
    mock_coordinator.async_refresh.assert_not_called()


async def test_migrate_unique_ids_resolves_old_and_new_conflict(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test migrate_unique_ids drops the duplicate new entity and migrates the old entity."""
    mock_config_entry.add_to_hass(hass)
    entity_reg = er.async_get(hass)
    old_id = f"{DEVICE_ID}-OutsideTemp"
    new_id = f"{mock_config_entry.entry_id}:{DEVICE_ID}:OutsideTemp"
    old_entity = entity_reg.async_get_or_create(
        "sensor",
        DOMAIN,
        old_id,
        config_entry=mock_config_entry,
    )
    new_entity = entity_reg.async_get_or_create(
        "sensor",
        DOMAIN,
        new_id,
        config_entry=mock_config_entry,
    )

    mock_coordinator = MagicMock(
        data={
            DEVICE_ID: {
                "OutsideTemp": {
                    "friendlyName": "Outside Temperature",
                    "ParameterID": "Aussentemperatur",
                    "platform": "sensor",
                }
            }
        }
    )

    await migrate_unique_ids(hass, mock_config_entry, mock_coordinator)

    assert entity_reg.async_get(new_entity.entity_id) is None
    assert entity_reg.async_get(old_entity.entity_id).unique_id == new_id


@pytest.mark.parametrize(
    "legacy_template",
    [
        pytest.param("Outside Temperature", id="friendly_name"),
        pytest.param("{device_id}-Outside Temperature", id="device_friendly_name"),
        pytest.param("{entry_id}:{device_id}:Outside Temperature", id="scoped_friendly_name"),
        pytest.param("Aussentemperatur", id="parameter_id"),
        pytest.param("{device_id}-Aussentemperatur", id="device_parameter_id"),
        pytest.param("{entry_id}:{device_id}:Aussentemperatur", id="scoped_parameter_id"),
    ],
)
async def test_migrate_unique_ids_friendly_name_and_parameter_id_fallback(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    legacy_template: str,
) -> None:
    """Test legacy friendlyName and ParameterID unique IDs migrate to the current unique ID."""
    mock_config_entry.add_to_hass(hass)
    entity_reg = er.async_get(hass)
    old_id = legacy_template.format(
        entry_id=mock_config_entry.entry_id, device_id=DEVICE_ID
    )
    new_id = f"{mock_config_entry.entry_id}:{DEVICE_ID}:OutsideTemp"
    entity = entity_reg.async_get_or_create(
        "sensor",
        DOMAIN,
        old_id,
        config_entry=mock_config_entry,
    )

    mock_coordinator = MagicMock(
        data={
            DEVICE_ID: {
                "OutsideTemp": {
                    "friendlyName": "Outside Temperature",
                    "ParameterID": "Aussentemperatur",
                    "platform": "sensor",
                }
            }
        }
    )

    await migrate_unique_ids(hass, mock_config_entry, mock_coordinator)

    assert entity_reg.async_get(entity.entity_id).unique_id == new_id
    assert entity_reg.async_get_entity_id("sensor", DOMAIN, old_id) is None


@pytest.mark.usefixtures("mock_wemportal_api")
async def test_migrate_entry_v1_to_v2(hass: HomeAssistant) -> None:
    """Test a V1 config entry migrates to V2 and loads cleanly."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=1,
        data={CONF_USERNAME: "user", CONF_PASSWORD: "pass"},
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.version == 2
    assert entry.state is ConfigEntryState.LOADED


async def test_migrate_entry_v3_rejected(hass: HomeAssistant) -> None:
    """Test a future V3 config entry fails migration instead of downgrading."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        data={CONF_USERNAME: "user", CONF_PASSWORD: "pass"},
    )
    entry.add_to_hass(hass)

    assert not await async_migrate_entry(hass, entry)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.version == 3
    assert entry.state is ConfigEntryState.MIGRATION_ERROR


@pytest.mark.usefixtures("mock_wemportal_api")
async def test_options_flow_reloads_once(hass: HomeAssistant) -> None:
    """Test saving changed options reloads a loaded config entry exactly once."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        data={CONF_USERNAME: "user", CONF_PASSWORD: "pass"},
        options={CONF_LANGUAGE: "en", CONF_MODE: "api"},
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    with patch.object(
        hass.config_entries,
        "async_reload",
        wraps=hass.config_entries.async_reload,
    ) as mock_reload:
        result = await hass.config_entries.options.async_init(entry.entry_id)
        assert result["type"] is FlowResultType.FORM

        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            user_input={CONF_LANGUAGE: "de"},
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_LANGUAGE] == "de"
    assert entry.state is ConfigEntryState.LOADED
    mock_reload.assert_awaited_once_with(entry.entry_id)


@pytest.mark.usefixtures("mock_wemportal_api")
async def test_reauth_reloads_once(hass: HomeAssistant) -> None:
    """Test completing reauth reloads a loaded config entry exactly once."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        data={CONF_USERNAME: "user", CONF_PASSWORD: "old-password"},
        options={CONF_MODE: "web"},
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    with patch.object(
        hass.config_entries,
        "async_reload",
        wraps=hass.config_entries.async_reload,
    ) as mock_reload, patch(
        "custom_components.wemportal.config_flow.WemPortalScraper.login",
    ):
        result = await entry.start_reauth_flow(hass)
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "reauth_confirm"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_PASSWORD: "new-password"}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_PASSWORD] == "new-password"
    assert entry.state is ConfigEntryState.LOADED
    mock_reload.assert_awaited_once_with(entry.entry_id)
