"""Test the WemPortal API."""
import asyncio
import copy
import logging
import time
from collections.abc import AsyncGenerator, Generator
from unittest.mock import patch

import pytest
from aiohttp import ClientSession
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from yarl import URL as YarlURL

from custom_components.wemportal.const import (
    API_DATA_ACCESS_READ_URL,
    API_DATA_ACCESS_WRITE_URL,
    API_EVENT_TYPE_READ_URL,
    API_LOGIN_URL,
    API_REFRESH_URL,
    SLOW_STALE_AFTER,
    SLOW_UPDATE_INTERVAL,
    STATISTICS_MODULE_PROBE_LIMIT,
    WemDataType,
)
from custom_components.wemportal.exceptions import (
    AuthError,
    ForbiddenError,
    MaintenanceError,
    ParameterChangeError,
    WemPortalError,
)
from custom_components.wemportal.scraper import WemPortalScraper
from custom_components.wemportal.utils import STALE_AFTER, UPDATED_AT, is_fresh
from custom_components.wemportal.wemportalapi import WemPortalApi

URL = "https://www.wemportal.com/app/CircuitTimes/Read"


@pytest.fixture(autouse=True)
def no_sleep() -> Generator[None]:
    """Skip the pauses between requests."""
    with patch("custom_components.wemportal.wemportalapi.asyncio.sleep"):
        yield


@pytest.fixture
async def session(aioclient_mock: AiohttpClientMocker) -> AsyncGenerator[ClientSession]:
    """Return a session whose requests are answered by the mocker."""
    session = aioclient_mock.create_session(asyncio.get_running_loop())
    yield session
    await session.close()


@pytest.fixture
def api(session: ClientSession) -> WemPortalApi:
    """Return a logged in API."""
    api = WemPortalApi("test", "test", session)
    api.valid_login = True
    return api


async def test_api_login_success(
    session: ClientSession, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test successful API login."""
    aioclient_mock.post(API_LOGIN_URL, json={"Status": 0, "Message": "OK", "Version": "1.2"})
    api = WemPortalApi("test", "test", session)

    await api.api_login()

    assert api.valid_login is True
    assert api.api_version == "1.2"
    assert aioclient_mock.call_count == 1


async def test_api_login_failure(
    session: ClientSession, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test API login failure resulting in ForbiddenError."""
    aioclient_mock.post(API_LOGIN_URL, status=403, json={"Status": 403, "Message": "Forbidden"})
    api = WemPortalApi("test", "test", session)

    with pytest.raises(ForbiddenError):
        await api.api_login()

    assert api.valid_login is False


MAINTENANCE_RESPONSE = {
    "Status": 8000,
    "Message": "WEM-Portal is under maintenance, please try again later.",
}


@pytest.mark.parametrize("status", [200, 400])
async def test_api_login_maintenance(
    session: ClientSession,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
    status: int,
) -> None:
    """Test a login during portal maintenance is a temporary error, not an auth error."""
    aioclient_mock.post(API_LOGIN_URL, status=status, json=MAINTENANCE_RESPONSE)
    api = WemPortalApi("test", "test", session)

    with caplog.at_level(logging.WARNING):
        with pytest.raises(MaintenanceError, match="under maintenance") as exc_info:
            await api.api_login()

    assert not isinstance(exc_info.value, AuthError)
    assert api.valid_login is False
    # The coordinator reports the failed update, so don't warn (with the username) every poll
    assert "API login failed" not in caplog.text


@pytest.mark.parametrize(
    "payload",
    [
        {"Status": 8000},
        {"Status": 8000, "Message": ""},
        {"Status": 8000, "Message": None},
    ],
)
async def test_api_login_maintenance_empty_message(
    session: ClientSession, aioclient_mock: AiohttpClientMocker, payload: dict
) -> None:
    """Test maintenance message omits trailing separator when detail is empty."""
    aioclient_mock.post(API_LOGIN_URL, status=400, json=payload)
    api = WemPortalApi("test", "test", session)

    with pytest.raises(MaintenanceError) as exc_info:
        await api.api_login()

    assert str(exc_info.value) == "WEM Portal is under maintenance"


async def test_api_login_non_dict_json(
    session: ClientSession, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test HTTP 200 returning non-object JSON raises WemPortalError."""
    aioclient_mock.post(API_LOGIN_URL, status=200, json=[])
    api = WemPortalApi("test", "test", session)

    with pytest.raises(WemPortalError, match="unexpected JSON response"):
        await api.api_login()

    assert api.valid_login is False


@pytest.mark.parametrize("status", [200, 400])
async def test_api_login_rejected(
    session: ClientSession, aioclient_mock: AiohttpClientMocker, status: int
) -> None:
    """Test a login the portal rejects for another reason is still an auth error."""
    aioclient_mock.post(API_LOGIN_URL, status=status, json={"Status": 1, "Message": "Login failed"})
    api = WemPortalApi("test", "test", session)

    with pytest.raises(AuthError):
        await api.api_login()

    assert api.valid_login is False


async def test_make_api_call_error_details(
    api: WemPortalApi, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test the HTTP error and server message end up in the raised error."""
    aioclient_mock.post(URL, status=500, json={"Status": 5, "Message": "Job not finished"})

    with pytest.raises(WemPortalError) as exc_info:
        await api.make_api_call(URL, data={"DeviceID": 1})

    assert "Request failed: 500" in str(exc_info.value)
    assert "internal status code: 5 and message: Job not finished" in str(
        exc_info.value
    )
    assert api.valid_login is True


async def test_make_api_call_auth_error_invalidates_login(
    api: WemPortalApi, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a session that stays expired after a retry forces a new login."""
    aioclient_mock.post(URL, status=401)

    with patch.object(api, "api_login"), pytest.raises(WemPortalError):
        await api.make_api_call(URL, data={"DeviceID": 1})

    assert api.valid_login is False


@pytest.mark.parametrize("status_code", [401, 403])
async def test_make_api_call_reauth_on_expired_session(
    api: WemPortalApi, aioclient_mock: AiohttpClientMocker, status_code: int
) -> None:
    """Test an expired session triggers a login and a retry."""
    aioclient_mock.post(URL, status=status_code)

    async def login() -> None:
        aioclient_mock.clear_requests()
        aioclient_mock.post(URL, json={"JobID": 42})

    with patch.object(api, "api_login", side_effect=login) as mock_login:
        assert await api.make_api_call(URL, data={"DeviceID": 1}) == {"JobID": 42}

    mock_login.assert_called_once()


@pytest.mark.parametrize("status_code", [200, 400, 401, 403, 500])
async def test_make_api_call_maintenance(
    api: WemPortalApi, aioclient_mock: AiohttpClientMocker, status_code: int
) -> None:
    """Test maintenance status raises MaintenanceError without re-login or invalidation."""
    aioclient_mock.post(URL, status=status_code, json=MAINTENANCE_RESPONSE)

    with (
        patch.object(api, "api_login") as mock_login,
        pytest.raises(MaintenanceError, match="under maintenance"),
    ):
        await api.make_api_call(URL, data={"DeviceID": 1})

    assert aioclient_mock.call_count == 1
    assert api.valid_login is True
    mock_login.assert_not_called()


async def test_make_api_call_non_json_response(
    api: WemPortalApi,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test HTTP 200 non-JSON HTML raises WemPortalError without re-login or leaking HTML."""
    raw_html = "<html><body>Error</body></html>"
    aioclient_mock.post(URL, status=200, text=raw_html)

    with (
        caplog.at_level(logging.DEBUG, logger="custom_components.wemportal"),
        patch.object(api, "api_login") as mock_login,
        pytest.raises(WemPortalError, match="non-JSON response") as exc_info,
    ):
        await api.make_api_call(URL, data={"DeviceID": 1})

    assert type(exc_info.value) is WemPortalError
    assert isinstance(exc_info.value.__cause__, ValueError)
    assert raw_html not in str(exc_info.value)
    assert "<html>" not in str(exc_info.value)
    assert raw_html not in caplog.text
    assert "content_type=" in caplog.text
    assert f"length={len(raw_html)}" in caplog.text
    assert aioclient_mock.call_count == 1
    assert api.valid_login is True
    mock_login.assert_not_called()


@pytest.mark.parametrize("body", ["", "   "])
async def test_make_api_call_empty_body(
    api: WemPortalApi, aioclient_mock: AiohttpClientMocker, body: str
) -> None:
    """Test HTTP 200 empty or whitespace-only body returns None."""
    aioclient_mock.post(URL, status=200, text=body)

    assert await api.make_api_call(URL, data={"DeviceID": 1}) is None
    assert api.valid_login is True


async def test_get_parameters_unsupported_module(
    api: WemPortalApi, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a module the portal rejects with 400 is dropped."""
    aioclient_mock.post(API_EVENT_TYPE_READ_URL, status=400)
    api.data = {"1234": {"ConnectionStatus": 0}}
    api.modules = {"1234": {(0, 9): {"Index": 0, "Type": 9, "Name": "Gerät 0"}}}

    await api.get_parameters()

    assert api.modules == {"1234": {}}


async def test_get_parameters_maintenance_preserves_modules(
    api: WemPortalApi, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test HTTP 400 with maintenance status does not delete modules from cache."""
    aioclient_mock.post(API_EVENT_TYPE_READ_URL, status=400, json=MAINTENANCE_RESPONSE)
    modules = {"1234": {(0, 9): {"Index": 0, "Type": 9, "Name": "Gerät 0"}}}
    api.data = {"1234": {"ConnectionStatus": 0}}
    api.modules = {"1234": dict(modules["1234"])}

    with pytest.raises(MaintenanceError):
        await api.get_parameters()

    assert api.modules == modules


async def test_get_parameters_empty_body_skips_module(
    api: WemPortalApi, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a whitespace-only HTTP 200 body skips the module without raising TypeError."""
    aioclient_mock.post(API_EVENT_TYPE_READ_URL, status=200, text="   ")
    modules = {"1234": {(0, 9): {"Index": 0, "Type": 9, "Name": "Gerät 0"}}}
    api.data = {"1234": {"ConnectionStatus": 0}}
    api.modules = copy.deepcopy(modules)

    await api.get_parameters()

    assert api.modules == modules
    assert "parameters" not in api.modules["1234"][(0, 9)]


async def test_get_parameters_non_json_preserves_modules(
    api: WemPortalApi, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test non-JSON HTTP 200 HTML propagates WemPortalError and preserves modules."""
    aioclient_mock.post(
        API_EVENT_TYPE_READ_URL, status=200, text="<html><body>Error</body></html>"
    )
    modules = {"1234": {(0, 9): {"Index": 0, "Type": 9, "Name": "Gerät 0"}}}
    api.data = {"1234": {"ConnectionStatus": 0}}
    api.modules = copy.deepcopy(modules)

    with pytest.raises(WemPortalError, match="non-JSON response"):
        await api.get_parameters()

    assert api.modules == modules


async def test_circuit_times_fetched_hourly(api: WemPortalApi) -> None:
    """Test schedules are only fetched once per slow update interval."""
    api.data = {"1234": {}}
    api.modules = {"1234": {}}

    with (
        patch.object(
            api, "make_api_call", return_value={"ConnectionStatus": 0, "Modules": []}
        ),
        patch.object(api, "get_circuit_times") as mock_circuit_times,
        patch.object(api, "get_statistics"),
    ):
        await api.get_data()
        await api.get_data()
        assert mock_circuit_times.call_count == 1

        api.last_circuit_times_fetch -= SLOW_UPDATE_INTERVAL
        await api.get_data()

    assert mock_circuit_times.call_count == 2


async def test_parameter_data_failure_invalidates_login(api: WemPortalApi) -> None:
    """Test failing to fetch the values forces a new login next cycle."""
    api.data = {"1234": {}}
    api.modules = {"1234": {}}

    with (
        patch.object(
            api,
            "make_api_call",
            side_effect=[{"ConnectionStatus": 0}, WemPortalError("Server error")],
        ),
        patch.object(api, "get_circuit_times"),
        patch.object(api, "get_statistics"),
    ):
        await api.get_data()

    assert api.valid_login is False


async def test_get_data_device_status_maintenance(api: WemPortalApi) -> None:
    """Test maintenance on device status aborts immediately and restores timestamp."""
    api.data = {"1234": {}}
    api.modules = {"1234": {}}
    api.last_circuit_times_fetch = 0.0

    with (
        patch.object(
            api, "make_api_call", side_effect=MaintenanceError("WEM Portal is under maintenance")
        ) as mock_call,
        patch.object(api, "get_circuit_times") as mock_circuit_times,
        patch.object(api, "get_statistics") as mock_statistics,
        pytest.raises(MaintenanceError),
    ):
        await api.get_data()

    assert mock_call.call_count == 1
    mock_circuit_times.assert_not_called()
    mock_statistics.assert_not_called()
    assert api.valid_login is True
    assert api.last_circuit_times_fetch == 0.0


async def test_get_data_refresh_maintenance(api: WemPortalApi) -> None:
    """Test maintenance on refresh propagates immediately and keeps valid_login."""
    api.data = {"1234": {}}
    api.modules = {"1234": {}}
    api.last_circuit_times_fetch = 0.0

    with (
        patch.object(
            api,
            "make_api_call",
            side_effect=[
                {"ConnectionStatus": 0},
                MaintenanceError("WEM Portal is under maintenance"),
            ],
        ) as mock_call,
        patch.object(api, "get_circuit_times") as mock_circuit_times,
        patch.object(api, "get_statistics") as mock_statistics,
        pytest.raises(MaintenanceError),
    ):
        await api.get_data()

    assert mock_call.call_count == 2
    mock_circuit_times.assert_not_called()
    mock_statistics.assert_not_called()
    assert api.valid_login is True
    assert api.last_circuit_times_fetch == 0.0


async def test_get_data_circuit_times_maintenance(api: WemPortalApi) -> None:
    """Test maintenance in get_circuit_times propagates and restores timestamp."""
    api.data = {"1234": {}}
    api.modules = {"1234": {}}
    api.last_circuit_times_fetch = 0.0

    with (
        patch.object(
            api, "make_api_call", return_value={"ConnectionStatus": 0, "Modules": []}
        ),
        patch.object(
            api,
            "get_circuit_times",
            side_effect=MaintenanceError("WEM Portal is under maintenance"),
        ),
        patch.object(api, "get_statistics") as mock_statistics,
        pytest.raises(MaintenanceError),
    ):
        await api.get_data()

    mock_statistics.assert_not_called()
    assert api.valid_login is True
    assert api.last_circuit_times_fetch == 0.0


async def test_maintenance_propagates_from_helpers(api: WemPortalApi) -> None:
    """Test maintenance propagates directly from schedules, statistics, and write helpers."""
    maintenance = MaintenanceError("WEM Portal is under maintenance")
    api.data = {"1234": {}}
    api.modules = {
        "1234": {
            (1, 2): {
                "Index": 1,
                "Type": 2,
                "Name": "HK1",
                "parameters": {"Heizprogramm1": {"DataType": 6}},
            }
        }
    }
    api.statistics_module_candidates = {"1234": [0]}

    with (
        patch.object(api, "make_api_call", side_effect=maintenance),
        pytest.raises(MaintenanceError),
    ):
        await api.get_circuit_times("1234")

    api.last_statistics_fetch = 0.0
    with (
        patch.object(api, "make_api_call", side_effect=maintenance),
        pytest.raises(MaintenanceError),
    ):
        await api.get_statistics()
    assert api.last_statistics_fetch == 0.0

    # Inner group loop in get_statistics also restores last_statistics_fetch
    api.statistics_modules = {"1234": 0}
    refresh = {"GroupTypeDescriptions": [{"GroupType": 1, "Description": ""}]}
    with (
        patch.object(api, "make_api_call", side_effect=[refresh, maintenance]),
        pytest.raises(MaintenanceError),
    ):
        await api.get_statistics()
    assert api.last_statistics_fetch == 0.0

    api.statistics_modules = {}
    with (
        patch.object(api, "_read_statistics", side_effect=maintenance),
        pytest.raises(MaintenanceError),
    ):
        await api._find_statistics_module("1234", [1])

    with (
        patch.object(api, "make_api_call", side_effect=maintenance),
        pytest.raises(MaintenanceError) as exc_info,
    ):
        await api.change_value("1234", "Komfort", 1, 2, 21.0)
    assert not isinstance(exc_info.value, ParameterChangeError)


def test_failing_request_logged_once(
    api: WemPortalApi, caplog: pytest.LogCaptureFixture
) -> None:
    """Test a failing request is logged as a warning once and when it recovers."""
    request = "CircuitTimes for Heizprogramm1 (device 1234)"
    error = WemPortalError("Server error")

    with caplog.at_level(logging.DEBUG, logger="custom_components.wemportal"):
        api._log_request_failure(request, error)
        api._log_request_failure(request, error)
        api._log_request_success(request)
        api._log_request_failure(request, error)

    assert [(record.levelname, record.getMessage()) for record in caplog.records] == [
        ("WARNING", f"Failed to fetch {request}: Server error"),
        ("DEBUG", f"Failed to fetch {request}: Server error"),
        ("INFO", f"Fetching {request} works again"),
        ("WARNING", f"Failed to fetch {request}: Server error"),
    ]


async def test_get_devices_records_statistics_modules(api: WemPortalApi) -> None:
    """Test the device modules are remembered as statistics candidates."""
    devices = {
        "Devices": [
            {
                "ID": 1234,
                "ConnectionStatus": 0,
                "Modules": [
                    {"Index": 0, "Type": 9, "Name": "Gerät 0"},
                    {"Index": 0, "Type": 7, "Name": "WE0"},
                    {"Index": 1, "Type": 9, "Name": "Gerät 1"},
                ],
            }
        ]
    }

    with patch.object(api, "make_api_call", return_value=devices):
        await api.get_devices()

    assert api.statistics_module_candidates == {"1234": [0, 1]}


async def test_get_statistics_finds_module(api: WemPortalApi) -> None:
    """Test statistics are read from the first device module that answers."""
    api.data = {"1234": {}}
    api.statistics_module_candidates = {"1234": [0, 1]}
    refresh = {"GroupTypeDescriptions": [{"GroupType": 1, "Description": ""}]}
    stats = {"Unit": "kWh", "Values": [{"Value": 2981.72}, {"Value": 1751.31}]}

    with patch.object(
        api,
        "make_api_call",
        side_effect=[refresh, WemPortalError("invalid"), stats, stats, refresh, stats],
    ) as mock_call:
        await api.get_statistics()
        # The next hourly fetch reuses the module instead of probing again
        api.last_statistics_fetch -= SLOW_UPDATE_INTERVAL
        await api.get_statistics()

    reads = [
        (call.kwargs["data"]["ModuleType"], call.kwargs["data"]["ModuleIndex"], call.kwargs["data"]["Type"])
        for call in mock_call.call_args_list
        if "GroupType" in call.kwargs["data"]
    ]
    assert reads == [(9, 0, 3), (9, 1, 3), (9, 1, 3), (9, 1, 3)]
    assert api.statistics_modules == {"1234": 1}
    # The last entry of the yearly range is this year's running total
    assert api.data["1234"]["1234-Energy_1"]["value"] == 1751.31


async def test_get_statistics_without_module(
    api: WemPortalApi, caplog: pytest.LogCaptureFixture
) -> None:
    """Test a device without a module that has statistics is logged once."""
    api.data = {"1234": {}}
    api.statistics_module_candidates = {"1234": [0]}
    refresh = {"GroupTypeDescriptions": [{"GroupType": 1, "Description": ""}]}

    with patch.object(
        api,
        "make_api_call",
        side_effect=[refresh, *([WemPortalError("invalid")] * STATISTICS_MODULE_PROBE_LIMIT)],
    ) as mock_call:
        await api.get_statistics()

    probed_indexes = [
        call.kwargs["data"]["ModuleIndex"]
        for call in mock_call.call_args_list
        if "GroupType" in call.kwargs["data"]
    ]
    assert probed_indexes == list(range(STATISTICS_MODULE_PROBE_LIMIT))
    assert api.statistics_modules == {}
    assert "1234-Energy_1" not in api.data["1234"]
    assert "No device module returned statistics" in caplog.text


async def test_get_statistics_fallback_probe_without_type9_candidates(
    api: WemPortalApi,
) -> None:
    """Test probing falls back to indexes 0..N when there are no Type 9 candidates."""
    api.data = {"1234": {}}
    api.statistics_module_candidates = {"1234": []}
    refresh = {"GroupTypeDescriptions": [{"GroupType": 1, "Description": ""}]}
    placeholder = {"Unit": None, "Values": [{"Value": 0.0}]}
    stats = {"Unit": "kWh", "Values": [{"Value": 123.4}]}

    with patch.object(
        api, "make_api_call", side_effect=[refresh, placeholder, stats, stats]
    ):
        await api.get_statistics()

    assert api.statistics_modules == {"1234": 1}
    assert api.statistics_groups == {"1234": {1}}
    sensor = api.data["1234"]["1234-Energy_1"]
    assert sensor["value"] == 123.4
    assert sensor["unit"] == "kWh"
    assert sensor[STALE_AFTER] == SLOW_STALE_AFTER


@pytest.mark.parametrize(
    "invalid_response",
    [
        None,
        [],
        {"Unit": None, "Values": [{"Value": 0.0}]},
        {"Unit": "   ", "Values": [{"Value": 0.0}]},
        {"Unit": "kWh", "Values": []},
        {"Unit": "kWh", "Values": [{"Other": 1.0}]},
        {"Unit": "kWh", "Values": [None]},
    ],
)
async def test_find_statistics_module_skips_placeholders_and_empty_body(
    api: WemPortalApi, invalid_response: object
) -> None:
    """Test module probing skips empty/placeholder bodies and disables auth retries."""
    api.statistics_module_candidates = {"1234": [0, 1]}
    valid_response = {"Unit": "kWh", "Values": [{"Value": 42.0}]}

    with patch.object(
        api, "_read_statistics", side_effect=[invalid_response, valid_response]
    ) as mock_read:
        module_index = await api._find_statistics_module("1234", [1])

    assert module_index == 1
    assert api.statistics_modules == {"1234": 1}
    assert [call.kwargs.get("do_retry") for call in mock_read.call_args_list] == [
        False,
        False,
    ]


@pytest.mark.parametrize(
    "invalid_response",
    [
        None,
        [],
        {"Unit": None, "Values": [{"Value": 0.0}]},
        {"Unit": "  ", "Values": [{"Value": 0.0}]},
        {"Unit": "kWh", "Values": []},
        {"Unit": "kWh", "Values": [{"Other": 1.0}]},
        {"Unit": "kWh", "Values": [None]},
        {"Unit": "kWh", "Values": [{"Value": ""}]},
        {"Unit": "kWh", "Values": [{"Value": "--"}]},
        {"Unit": "kWh", "Values": [{"Value": "NaN"}]},
        {"Unit": "kWh", "Values": [{"Value": float("nan")}]},
        {"Unit": "kWh", "Values": [{"Value": float("inf")}]},
        {"Unit": "kWh", "Values": [{"Value": True}]},
    ],
)
async def test_get_statistics_skips_placeholder_without_recording_group_or_refreshing(
    api: WemPortalApi,
    caplog: pytest.LogCaptureFixture,
    invalid_response: object,
) -> None:
    """Test invalid statistics payloads leave existing values untouched and unrecorded."""
    old_updated_at = time.monotonic() - 60
    existing_sensor = {
        "friendlyName": "Heating Energy Yield",
        "ParameterID": "Energy_1",
        "unit": "kWh",
        "value": 99.5,
        UPDATED_AT: old_updated_at,
        STALE_AFTER: SLOW_STALE_AFTER,
    }
    api.data = {"1234": {"1234-Energy_1": dict(existing_sensor)}}
    api.statistics_modules = {"1234": 1}
    refresh = {"GroupTypeDescriptions": [{"GroupType": 1, "Description": ""}]}

    with (
        caplog.at_level(logging.DEBUG),
        patch.object(
            api,
            "make_api_call",
            side_effect=[refresh, invalid_response, refresh, WemPortalError("boom")],
        ),
    ):
        await api.get_statistics()
        assert api.data["1234"]["1234-Energy_1"] == existing_sensor
        assert 1 not in api.statistics_groups.get("1234", set())

        api.last_statistics_fetch -= SLOW_UPDATE_INTERVAL
        await api.get_statistics()

    group_warnings = [
        record
        for record in caplog.records
        if "Statistics for group 1 (device 1234)" in record.getMessage()
        and record.levelno >= logging.WARNING
    ]
    group_debugs = [
        record
        for record in caplog.records
        if "Failed to fetch Statistics for group 1 (device 1234): boom" in record.getMessage()
        and record.levelno == logging.DEBUG
    ]
    assert group_warnings == []
    assert len(group_debugs) == 1


async def test_find_statistics_module_falls_back_to_later_group(api: WemPortalApi) -> None:
    """Test probing falls back to later groups only when the first returns a placeholder."""
    api.statistics_module_candidates = {"1234": [0, 1]}
    placeholder = {"Unit": None, "Values": [{"Value": 0.0}]}
    valid = {"Unit": "kWh", "Values": [{"Value": 42.0}]}

    with patch.object(
        api,
        "_read_statistics",
        side_effect=[WemPortalError("400"), placeholder, valid],
    ) as mock_read:
        module_index = await api._find_statistics_module("1234", [3, 1])

    assert module_index == 1
    assert api.statistics_modules == {"1234": 1}
    assert [
        (call.args[1], call.args[2], call.kwargs.get("do_retry"))
        for call in mock_read.call_args_list
    ] == [(0, 3, False), (1, 3, False), (1, 1, False)]


async def test_find_statistics_module_stops_on_maintenance(api: WemPortalApi) -> None:
    """Test MaintenanceError immediately stops module probing."""
    api.statistics_module_candidates = {"1234": [0, 1]}

    with (
        patch.object(api, "_read_statistics", side_effect=MaintenanceError("down")) as mock_read,
        pytest.raises(MaintenanceError),
    ):
        await api._find_statistics_module("1234", [1])

    assert mock_read.call_count == 1


async def test_get_statistics_unavailable_group(
    api: WemPortalApi, caplog: pytest.LogCaptureFixture
) -> None:
    """Test groups that never returned data are not warned about, unlike failing ones."""
    api.data = {"1234": {}}
    api.statistics_modules = {"1234": 1}
    refresh = {
        "GroupTypeDescriptions": [
            {"GroupType": 1, "Description": ""},
            {"GroupType": 11, "Description": ""},
        ]
    }
    stats = {"Unit": "kWh", "Values": [{"Value": 1751.31}]}
    invalid = WemPortalError("invalid")

    with (
        caplog.at_level(logging.WARNING),
        patch.object(
            api,
            "make_api_call",
            side_effect=[refresh, stats, invalid, refresh, invalid, invalid],
        ),
    ):
        await api.get_statistics()
        assert caplog.records == []

        api.last_statistics_fetch -= SLOW_UPDATE_INTERVAL
        await api.get_statistics()

    assert [record.getMessage() for record in caplog.records] == [
        "Failed to fetch Statistics for group 1 (device 1234): invalid"
    ]


async def test_get_circuit_times(api: WemPortalApi) -> None:
    """Test a schedule is read with the job of its refresh request."""
    api.data = {"1234": {}}
    api.modules = {
        "1234": {
            (1, 2): {
                "Index": 1,
                "Type": 2,
                "Name": "HK1",
                "parameters": {
                    "Heizprogramm1": {"DataType": 6},
                    "Komfort": {"DataType": 3},
                },
            }
        }
    }
    refresh = {"JobID": 42}
    schedule = {"CircuitTimesDay": ["Mo"], "PossibleValues": [1]}

    with patch.object(
        api, "make_api_call", side_effect=[refresh, schedule]
    ) as mock_call:
        await api.get_circuit_times("1234")

    payload = {"DeviceID": 1234, "ModuleIndex": 1, "ModuleType": 2, "ParameterID": "Heizprogramm1"}
    assert mock_call.call_args_list[0].kwargs["data"] == payload
    assert mock_call.call_args_list[1].kwargs["data"] == {**payload, "JobID": 42}
    sensor = api.data["1234"]["HK1-Heizprogramm1"]
    assert sensor["value"] == "Active"
    assert sensor["CircuitTimesDay"] == ["Mo"]
    assert sensor["PossibleValues"] == [1]
    assert sensor["DataType"] == 6
    assert sensor["platform"] == "sensor"
    assert sensor[STALE_AFTER] == SLOW_STALE_AFTER
    assert is_fresh(sensor)


@pytest.mark.parametrize(
    "side_effect",
    [
        pytest.param([None], id="refresh-returns-none"),
        pytest.param([{"JobID": 42}, None], id="read-returns-none"),
    ],
)
async def test_get_circuit_times_none_response(
    api: WemPortalApi,
    caplog: pytest.LogCaptureFixture,
    side_effect: list[object],
) -> None:
    """Test None responses in get_circuit_times log cleanly without inserting a partial sensor."""
    api.data = {"1234": {}}
    api.modules = {
        "1234": {
            (1, 2): {
                "Index": 1,
                "Type": 2,
                "Name": "HK1",
                "parameters": {"Heizprogramm1": {"DataType": 6}},
            }
        }
    }

    with (
        caplog.at_level(logging.WARNING, logger="custom_components.wemportal"),
        patch.object(api, "make_api_call", side_effect=side_effect),
    ):
        await api.get_circuit_times("1234")

    assert api.data["1234"] == {}
    assert "HK1-Heizprogramm1" not in api.data["1234"]
    assert len(caplog.records) == 1
    assert caplog.records[0].levelname == "WARNING"
    assert "Unexpected circuit times" in caplog.records[0].getMessage()


async def test_get_statistics(api: WemPortalApi) -> None:
    """Test a statistics group becomes an energy sensor."""
    api.data = {"1234": {}}
    api.statistics_modules = {"1234": 1}
    refresh = {"GroupTypeDescriptions": [{"GroupType": 1, "Description": " "}]}
    stats = {"Values": [{"Value": 1.0}, {"Value": 2.5}], "Unit": "kWh"}

    before = time.monotonic()
    with patch.object(api, "make_api_call", side_effect=[refresh, stats]):
        await api.get_statistics()

    sensor = api.data["1234"]["1234-Energy_1"]
    assert sensor.pop(STALE_AFTER) == SLOW_STALE_AFTER
    assert before <= sensor.pop(UPDATED_AT) <= time.monotonic()
    assert sensor == {
        "friendlyName": "Heating Energy Yield",
        "ParameterID": "Energy_1",
        "unit": "kWh",
        "value": 2.5,
        "IsWriteable": False,
        "DataType": -1,
        "ModuleIndex": -1,
        "ModuleType": -1,
        "platform": "sensor",
        "icon": "mdi:lightning-bolt",
        "device_class": "energy",
        "state_class": "total_increasing",
    }


async def test_fetch_data_web_mode(session: ClientSession) -> None:
    """Test web mode stores the scraped values."""
    api = WemPortalApi("test", "test", session, config={"mode": "web"})
    scraped = {
        "friendlyName": "System - Außentemperatur",
        "value": 12.5,
        "unit": "°C",
        "platform": "sensor",
    }

    with patch.object(WemPortalScraper, "scrape", return_value={"system-temp": scraped}):
        data = await api.fetch_data()

    assert list(data) == ["0000"]
    assert list(data["0000"]) == ["system-temp"]
    assert data["0000"]["system-temp"]["value"] == 12.5
    assert data["0000"]["system-temp"][STALE_AFTER] == api.web_stale_after
    assert is_fresh(data["0000"]["system-temp"])


DEVICES = {
    "Devices": [
        {
            "ID": 1234,
            "ConnectionStatus": 0,
            "Modules": [
                {"Index": 0, "Type": 9, "Name": "Gerät 0", "FWUVersion": "A.FWU"},
                {"Index": 0, "Type": 2, "Name": "HZK0", "FWUVersion": ""},
            ],
        }
    ]
}
PARAMETERS = {"Komfort": {"ParameterID": "Komfort", "DataType": 3}}
CACHE = {
    "1234": {
        "signature": ["0-2-", "0-9-A.FWU"],
        "parameters": {"0-9": {}, "0-2": PARAMETERS},
    }
}


async def test_fetch_data_uses_parameter_cache(session: ClientSession) -> None:
    """Test cached parameter definitions are used instead of fetching them."""
    api = WemPortalApi("test", "test", session, parameter_cache=CACHE)

    with (
        patch.object(api, "api_login"),
        patch.object(api, "make_api_call", return_value=DEVICES) as mock_call,
        patch.object(api, "get_data"),
    ):
        await api.fetch_data()

    assert mock_call.call_count == 1
    assert api.modules["1234"] == {
        (0, 2): {"Index": 0, "Type": 2, "Name": "HZK0", "parameters": PARAMETERS}
    }
    assert api.parameter_cache == CACHE
    assert not api.parameter_cache_changed


async def test_fetch_data_refreshes_outdated_parameter_cache(
    session: ClientSession,
) -> None:
    """Test the parameter definitions are fetched again after a firmware update."""
    api = WemPortalApi(
        "test",
        "test",
        session,
        parameter_cache={"1234": {**CACHE["1234"], "signature": ["0-2-", "0-9-OLD.FWU"]}},
    )

    with (
        patch.object(api, "api_login"),
        patch.object(
            api,
            "make_api_call",
            side_effect=[
                DEVICES,
                {"Parameters": []},
                {"Parameters": list(PARAMETERS.values())},
            ],
        ) as mock_call,
        patch.object(api, "get_data"),
    ):
        await api.fetch_data()

    assert mock_call.call_count == 3
    assert api.parameter_cache == CACHE
    assert api.parameter_cache_changed


async def test_get_data_without_slow_data(api: WemPortalApi) -> None:
    """Test schedules and statistics can be left out."""
    api.data = {"1234": {}}
    api.modules = {"1234": {}}

    with (
        patch.object(
            api, "make_api_call", return_value={"ConnectionStatus": 0, "Modules": []}
        ),
        patch.object(api, "get_circuit_times") as mock_circuit_times,
        patch.object(api, "get_statistics") as mock_statistics,
    ):
        await api.get_data(include_slow=False)

    mock_circuit_times.assert_not_called()
    mock_statistics.assert_not_called()
    # Not fetching them now must not postpone the next fetch
    assert api.last_circuit_times_fetch == 0.0


MODULES = {
    "1234": {
        (1, 2): {
            "Index": 1,
            "Type": 2,
            "Name": "HZK",
            "parameters": {"Vorlauf": {"ParameterID": "Vorlauf", "DataType": 0}},
        }
    }
}
STATUS_ONLINE = {"ConnectionStatus": 0}
STATUS_BUSY = {"ConnectionStatus": 8}
VALUES = {
    "Modules": [
        {
            "ModuleIndex": 1,
            "ModuleType": 2,
            "Values": [{"ParameterID": "Vorlauf", "NumericValue": 23.0, "Unit": "°C"}],
        }
    ]
}
VALUE_KEY = "HZK-Vorlauf"


def _stamped(updated_at: float, stale_after: int = 900, **values) -> dict:
    """Return the data of a value that was refreshed at the given time."""
    return {"value": 20.0, **values, UPDATED_AT: updated_at, STALE_AFTER: stale_after}


@pytest.mark.parametrize(
    ("config", "api_stale_after", "web_stale_after"),
    [
        pytest.param({}, 900, 5400, id="default"),
        pytest.param({"api_scan_interval": 240, "scan_interval": 900}, 900, 2700, id="short"),
        pytest.param({"api_scan_interval": 600, "scan_interval": 3600}, 1800, 10800, id="long"),
    ],
)
def test_stale_after_follows_scan_intervals(
    session: ClientSession, config: dict, api_stale_after: int, web_stale_after: int
) -> None:
    """Test values go stale after three of their configured scan intervals, at least 15 min."""
    api = WemPortalApi("test", "test", session, config=config)

    assert api.api_stale_after == api_stale_after
    assert api.web_stale_after == web_stale_after


async def test_get_data_stamps_fresh_values(api: WemPortalApi) -> None:
    """Test values that were read, and the device status, are stamped as fresh."""
    api.data = {"1234": {}}
    api.modules = copy.deepcopy(MODULES)
    before = time.monotonic()

    with patch.object(
        api, "make_api_call", side_effect=[STATUS_ONLINE, None, VALUES]
    ):
        await api.get_data(include_slow=False)

    for key in (VALUE_KEY, "1234-ConnectionStatus", "1234-HasErrors"):
        entry = api.data["1234"][key]
        assert entry[UPDATED_AT] >= before
        assert entry[STALE_AFTER] == api.api_stale_after
    assert api.data["1234"][VALUE_KEY]["value"] == 23.0


async def test_get_data_busy_device_values_age(api: WemPortalApi) -> None:
    """Test the values of a busy device aren't refreshed, while its status is."""
    old = _stamped(time.monotonic() - 60)
    api.data = {"1234": {VALUE_KEY: dict(old)}}
    api.modules = copy.deepcopy(MODULES)

    with patch.object(api, "make_api_call", side_effect=[STATUS_BUSY]):
        await api.get_data(include_slow=False)

    assert api.data["1234"][VALUE_KEY] == old
    assert not is_fresh(api.data["1234"][VALUE_KEY], now=old[UPDATED_AT] + old[STALE_AFTER] + 1)
    status = api.data["1234"]["1234-ConnectionStatus"]
    assert status["value"] == "busy"
    assert is_fresh(status)


async def test_get_data_busy_device_logged_once(
    api: WemPortalApi, caplog: pytest.LogCaptureFixture
) -> None:
    """Test a busy device is warned about once, and its recovery is logged."""
    api.data = {"1234": {}}
    api.modules = copy.deepcopy(MODULES)

    with (
        caplog.at_level(logging.INFO, logger="custom_components.wemportal"),
        patch.object(
            api,
            "make_api_call",
            side_effect=[STATUS_BUSY, STATUS_BUSY, STATUS_BUSY, STATUS_ONLINE, None, VALUES],
        ),
    ):
        for _ in range(4):
            await api.get_data(include_slow=False)

    assert [(record.levelname, record.getMessage()) for record in caplog.records] == [
        ("WARNING", "Device 1234 is busy. Skipping data polling until it is online again."),
        ("INFO", "Device 1234 is online again"),
    ]


async def test_get_data_read_failure_keeps_stamp(api: WemPortalApi) -> None:
    """Test values whose read failed keep the time they were last refreshed."""
    old = _stamped(time.monotonic() - 60)
    api.data = {"1234": {VALUE_KEY: dict(old)}}
    api.modules = copy.deepcopy(MODULES)

    with patch.object(
        api,
        "make_api_call",
        side_effect=[STATUS_ONLINE, None, WemPortalError("Timeout")],
    ):
        await api.get_data(include_slow=False)

    assert api.data["1234"][VALUE_KEY] == old


async def test_get_data_device_status_none_response(
    api: WemPortalApi, caplog: pytest.LogCaptureFixture
) -> None:
    """Test DeviceStatus/Read returning None logs a clean WemPortalError warning."""
    api.data = {"1234": {}}
    api.modules = copy.deepcopy(MODULES)

    with (
        caplog.at_level(logging.WARNING, logger="custom_components.wemportal"),
        patch.object(api, "make_api_call", side_effect=[None, None, VALUES]),
    ):
        await api.get_data(include_slow=False)

    assert any(
        record.levelname == "WARNING"
        and "Unexpected device status response" in record.getMessage()
        for record in caplog.records
    )


async def test_get_data_values_none_response(
    api: WemPortalApi, caplog: pytest.LogCaptureFixture
) -> None:
    """Test DataAccess/Read returning None logs a clean WemPortalError warning."""
    old = _stamped(time.monotonic() - 60)
    api.data = {"1234": {VALUE_KEY: dict(old)}}
    api.modules = copy.deepcopy(MODULES)

    with (
        caplog.at_level(logging.WARNING, logger="custom_components.wemportal"),
        patch.object(api, "make_api_call", side_effect=[STATUS_ONLINE, None, None]),
    ):
        await api.get_data(include_slow=False)

    assert api.data["1234"][VALUE_KEY] == old
    assert api.valid_login is False
    assert any(
        record.levelname == "WARNING"
        and "Unexpected parameter data response" in record.getMessage()
        for record in caplog.records
    )


async def test_get_statistics_refresh_none_response(
    api: WemPortalApi, caplog: pytest.LogCaptureFixture
) -> None:
    """Test Statistics/Refresh returning None logs a clean WemPortalError warning."""
    api.data = {"1234": {}}

    with (
        caplog.at_level(logging.WARNING, logger="custom_components.wemportal"),
        patch.object(api, "make_api_call", return_value=None),
    ):
        await api.get_statistics()

    assert api.data["1234"] == {}
    assert len(caplog.records) == 1
    assert caplog.records[0].levelname == "WARNING"
    assert "Unexpected statistics refresh response" in caplog.records[0].getMessage()


async def test_get_data_one_device_busy(api: WemPortalApi) -> None:
    """Test a busy device doesn't keep the values of another device from refreshing."""
    old = _stamped(time.monotonic() - 60)
    api.data = {"1234": {VALUE_KEY: dict(old)}, "5678": {VALUE_KEY: dict(old)}}
    api.modules = {**copy.deepcopy(MODULES), "5678": copy.deepcopy(MODULES["1234"])}

    with patch.object(
        api,
        "make_api_call",
        side_effect=[STATUS_BUSY, STATUS_ONLINE, None, VALUES],
    ):
        await api.get_data(include_slow=False)

    assert api.data["1234"][VALUE_KEY] == old
    assert api.data["5678"][VALUE_KEY][UPDATED_AT] > old[UPDATED_AT]


SCRAPED = {"friendlyName": "Vorlauftemperatur", "value": 25.0, "unit": "°C", "platform": "sensor"}


@pytest.mark.parametrize(
    ("status", "refreshed"),
    [
        pytest.param(None, True, id="unknown"),
        pytest.param("online", True, id="online"),
        pytest.param("offline", False, id="offline"),
        pytest.param("busy", False, id="busy"),
    ],
)
async def test_scrape_refreshes_only_online_device(
    session: ClientSession, status: str | None, refreshed: bool
) -> None:
    """Test in both mode scraped values only count as fresh while the device is online."""
    api = WemPortalApi("test", "test", session, config={"mode": "both", "scan_interval": 900})
    old = _stamped(time.monotonic() - 60, stale_after=api.web_stale_after)
    api.data = {"1234": {"scraped": dict(old)}}
    if status is not None:
        api.data["1234"]["1234-ConnectionStatus"] = {"value": status}

    with patch.object(WemPortalScraper, "scrape", return_value={"scraped": dict(SCRAPED)}):
        await api._scrape()

    entry = api.data["1234"]["scraped"]
    assert entry["value"] == 25.0
    assert entry[STALE_AFTER] == api.web_stale_after
    assert (entry[UPDATED_AT] > old[UPDATED_AT]) is refreshed


async def test_scrape_new_value_of_offline_device(session: ClientSession) -> None:
    """Test a value first scraped while the device is offline isn't shown as fresh."""
    api = WemPortalApi("test", "test", session, config={"mode": "both"})
    api.data = {"1234": {"1234-ConnectionStatus": {"value": "offline"}}}

    with patch.object(WemPortalScraper, "scrape", return_value={"scraped": dict(SCRAPED)}):
        await api._scrape()

    assert not is_fresh(api.data["1234"]["scraped"])


async def test_get_data_all_busy_restores_circuit_times_fetch(api: WemPortalApi) -> None:
    """Test last_circuit_times_fetch is restored when all devices are busy."""
    api.data = {"1234": {}}
    api.modules = copy.deepcopy(MODULES)
    api.last_circuit_times_fetch = 0.0

    with (
        patch.object(api, "make_api_call", side_effect=[STATUS_BUSY]),
        patch.object(api, "get_circuit_times") as mock_circuit_times,
        patch.object(api, "get_statistics"),
    ):
        await api.get_data(include_slow=True)

    mock_circuit_times.assert_not_called()
    assert api.last_circuit_times_fetch == 0.0


async def test_fetch_data_both_mode_not_refreshed_does_not_bump_scrape_time(
    session: ClientSession,
) -> None:
    """Test both mode does not bump last_scraping_update when _scrape() returns False."""
    api = WemPortalApi("test", "test", session, config={"mode": "both"})
    api.data = {"1234": {"1234-ConnectionStatus": {"value": "offline"}}}
    api.modules = copy.deepcopy(MODULES)
    api.valid_login = True

    with (
        patch.object(WemPortalScraper, "scrape", return_value={"scraped": dict(SCRAPED)}),
        patch.object(api, "get_data"),
    ):
        await api.fetch_data(include_slow=False)

    assert api.last_scraping_update is None


async def test_fetch_data_both_mode_scraper_failure(session: ClientSession) -> None:
    """Test scraped values age while the scraper fails, as the API values stay fresh."""
    api = WemPortalApi("test", "test", session, config={"mode": "both"})
    old = _stamped(time.monotonic() - 60, stale_after=api.web_stale_after)
    api.data = {"1234": {"scraped": dict(old)}}
    api.modules = copy.deepcopy(MODULES)
    api.valid_login = True

    with (
        patch.object(WemPortalScraper, "scrape", side_effect=TimeoutError),
        patch.object(api, "make_api_call", side_effect=[STATUS_ONLINE, None, VALUES]),
    ):
        await api.fetch_data(include_slow=False)

    assert api.data["1234"]["scraped"] == old
    assert api.data["1234"][VALUE_KEY][UPDATED_AT] > old[UPDATED_AT]


@pytest.mark.parametrize(
    ("raw_status", "refreshed"),
    [
        pytest.param(0, True, id="online"),
        pytest.param(8, False, id="busy"),
        pytest.param(50, False, id="offline"),
    ],
)
async def test_scrape_falls_back_to_raw_connection_status(
    session: ClientSession, raw_status: int, refreshed: bool
) -> None:
    """Test both mode uses raw ConnectionStatus from get_devices before status polling."""
    api = WemPortalApi("test", "test", session, config={"mode": "both", "scan_interval": 900})
    old = _stamped(time.monotonic() - 60, stale_after=api.web_stale_after)
    api.data = {"1234": {"ConnectionStatus": raw_status, "scraped": dict(old)}}

    with patch.object(WemPortalScraper, "scrape", return_value={"scraped": dict(SCRAPED)}):
        await api._scrape()

    entry = api.data["1234"]["scraped"]
    assert (entry[UPDATED_AT] > old[UPDATED_AT]) is refreshed


async def test_scrape_not_refreshed_preserves_shorter_stale_after(
    session: ClientSession,
) -> None:
    """Test a non-refreshed scrape does not lengthen an existing api_stale_after."""
    api = WemPortalApi("test", "test", session, config={"mode": "both"})
    old = _stamped(time.monotonic() - 60, stale_after=api.api_stale_after)
    api.data = {
        "1234": {
            "1234-ConnectionStatus": {"value": "offline"},
            "scraped": dict(old),
        }
    }

    with patch.object(WemPortalScraper, "scrape", return_value={"scraped": dict(SCRAPED)}):
        await api._scrape()

    entry = api.data["1234"]["scraped"]
    assert entry[STALE_AFTER] == api.api_stale_after
    assert entry[UPDATED_AT] == old[UPDATED_AT]


async def test_get_devices_preserves_existing_data_and_drops_removed(
    api: WemPortalApi,
) -> None:
    """Test get_devices retains existing entries/stamps for present devices only."""
    old = _stamped(time.monotonic() - 60)
    api.data = {
        "1234": {VALUE_KEY: dict(old), "1234-ConnectionStatus": {"value": "offline"}},
        "9999": {VALUE_KEY: dict(old)},
    }
    devices = {
        "Devices": [
            {"ID": 1234, "ConnectionStatus": 0, "Modules": []},
        ]
    }

    with patch.object(api, "make_api_call", return_value=devices):
        await api.get_devices()

    assert list(api.data) == ["1234"]
    assert api.data["1234"][VALUE_KEY] == old
    assert api.data["1234"]["1234-ConnectionStatus"] == {"value": "offline"}
    assert api.data["1234"]["ConnectionStatus"] == 0


async def test_get_devices_failure_preserves_state(api: WemPortalApi) -> None:
    """Test failing get_devices leaves modules as None and data unchanged."""
    old = _stamped(time.monotonic() - 60)
    existing = {"1234": {VALUE_KEY: dict(old)}}
    api.data = copy.deepcopy(existing)
    assert api.modules is None

    with (
        patch.object(
            api, "make_api_call", side_effect=MaintenanceError("WEM Portal is under maintenance")
        ),
        pytest.raises(MaintenanceError),
    ):
        await api.get_devices()

    assert api.modules is None
    assert api.data == existing


@pytest.mark.parametrize(
    ("payload", "match"),
    [
        pytest.param(None, "Unexpected device list response", id="none"),
        pytest.param({}, "Unexpected device list response", id="empty-dict"),
        pytest.param({"Devices": "bad"}, "Unexpected device list response", id="non-list"),
        pytest.param(
            {
                "Devices": [
                    {
                        "ID": 1234,
                        "ConnectionStatus": 0,
                        "Modules": [{"Index": 0, "Type": 9, "Name": "New"}],
                    },
                    {"ID": 5678, "ConnectionStatus": 0},
                ]
            },
            "Malformed device data",
            id="second-device-missing-modules",
        ),
        pytest.param(
            {
                "Devices": [
                    {
                        "ID": 1234,
                        "ConnectionStatus": 0,
                        "Modules": [{"Index": 0, "Type": 9, "Name": "New"}],
                    },
                    {"ID": 5678, "Modules": []},
                ]
            },
            "Malformed device data",
            id="second-device-missing-connection-status",
        ),
        pytest.param(
            {
                "Devices": [
                    {
                        "ID": 1234,
                        "ConnectionStatus": 0,
                        "Modules": [{"Index": 0, "Type": 9, "Name": "New"}],
                    },
                    "not-a-dict",
                ]
            },
            "Malformed device data",
            id="second-device-not-dict",
        ),
        pytest.param(
            {"Devices": [{"ID": None, "ConnectionStatus": 0, "Modules": []}]},
            "Malformed device data",
            id="device-id-none",
        ),
        pytest.param(
            {"Devices": [{"ID": True, "ConnectionStatus": 0, "Modules": []}]},
            "Malformed device data",
            id="device-id-bool",
        ),
        pytest.param(
            {"Devices": [{"ID": 1234, "ConnectionStatus": 0, "Modules": None}]},
            "Malformed device data",
            id="device-modules-none",
        ),
        pytest.param(
            {"Devices": [{"ID": "", "ConnectionStatus": 0, "Modules": []}]},
            "Malformed device data",
            id="device-id-empty-str",
        ),
        pytest.param(
            {"Devices": [{"ID": "abc", "ConnectionStatus": 0, "Modules": []}]},
            "Malformed device data",
            id="device-id-non-numeric-str",
        ),
        pytest.param(
            {"Devices": [{"ID": 12.5, "ConnectionStatus": 0, "Modules": []}]},
            "Malformed device data",
            id="device-id-float",
        ),
        pytest.param(
            {"Devices": [{"ID": {}, "ConnectionStatus": 0, "Modules": []}]},
            "Malformed device data",
            id="device-id-dict",
        ),
        pytest.param(
            {"Devices": [{"ConnectionStatus": 0, "Modules": []}]},
            "Malformed device data",
            id="device-id-missing",
        ),
        pytest.param(
            {"Devices": [{"ID": 1234, "ConnectionStatus": 0, "Modules": {}}]},
            "Malformed device data",
            id="device-modules-dict",
        ),
        pytest.param(
            {"Devices": [{"ID": 1234, "ConnectionStatus": 0, "Modules": ""}]},
            "Malformed device data",
            id="device-modules-str",
        ),
        pytest.param(
            {"Devices": [{"ID": 1234, "ConnectionStatus": 0, "Modules": [None]}]},
            "Malformed device data",
            id="device-module-none",
        ),
        pytest.param(
            {
                "Devices": [
                    {
                        "ID": 1234,
                        "ConnectionStatus": 0,
                        "Modules": [{"Index": "0", "Type": 9, "Name": "X"}],
                    }
                ]
            },
            "Malformed device data",
            id="module-index-str",
        ),
        pytest.param(
            {
                "Devices": [
                    {
                        "ID": 1234,
                        "ConnectionStatus": 0,
                        "Modules": [{"Index": 0, "Type": False, "Name": "X"}],
                    }
                ]
            },
            "Malformed device data",
            id="module-type-bool",
        ),
        pytest.param(
            {
                "Devices": [
                    {
                        "ID": 1234,
                        "ConnectionStatus": 0,
                        "Modules": [{"Index": 0, "Type": 9, "Name": 123}],
                    }
                ]
            },
            "Malformed device data",
            id="module-name-int",
        ),
        pytest.param(
            {"Devices": [{"ID": 1234, "ConnectionStatus": None, "Modules": []}]},
            "Malformed device data",
            id="connection-status-none",
        ),
        pytest.param(
            {"Devices": [{"ID": 1234, "ConnectionStatus": "0", "Modules": []}]},
            "Malformed device data",
            id="connection-status-str",
        ),
        pytest.param(
            {"Devices": [{"ID": 1234, "ConnectionStatus": True, "Modules": []}]},
            "Malformed device data",
            id="connection-status-bool",
        ),
        pytest.param(
            {"Devices": [{"ID": 1234, "ConnectionStatus": {}, "Modules": []}]},
            "Malformed device data",
            id="connection-status-dict",
        ),
    ],
)
async def test_get_devices_malformed_payload_preserves_state(
    api: WemPortalApi, payload: object, match: str
) -> None:
    """Test malformed get_devices payloads raise WemPortalError without mutating state."""
    old = _stamped(time.monotonic() - 60)
    existing_data = {
        "1234": {
            VALUE_KEY: dict(old),
            "ConnectionStatus": 50,
            "1234-ConnectionStatus": {"value": "offline"},
        },
        "9999": {VALUE_KEY: dict(old), "ConnectionStatus": 8},
    }
    existing_modules = {
        "1234": {(1, 2): {"Index": 1, "Type": 2, "Name": "Old"}},
    }
    existing_device_modules = {
        "1234": [{"Index": 1, "Type": 2, "Name": "Old"}],
    }
    existing_candidates = {"1234": [3]}
    existing_stats_modules = {"1234": 0}
    existing_stats_groups = {"1234": {1}}
    existing_offline = {"1234": "offline"}

    api.data = copy.deepcopy(existing_data)
    api.modules = copy.deepcopy(existing_modules)
    api.device_modules = copy.deepcopy(existing_device_modules)
    api.statistics_module_candidates = copy.deepcopy(existing_candidates)
    api.statistics_modules = copy.deepcopy(existing_stats_modules)
    api.statistics_groups = copy.deepcopy(existing_stats_groups)
    api.offline_devices = copy.deepcopy(existing_offline)

    with (
        patch.object(api, "make_api_call", return_value=payload),
        pytest.raises(WemPortalError, match=match),
    ):
        await api.get_devices()

    assert api.data == existing_data
    assert api.modules == existing_modules
    assert api.device_modules == existing_device_modules
    assert api.statistics_module_candidates == existing_candidates
    assert api.statistics_modules == existing_stats_modules
    assert api.statistics_groups == existing_stats_groups
    assert api.offline_devices == existing_offline


async def test_get_devices_malformed_payload_keeps_modules_none(
    api: WemPortalApi,
) -> None:
    """Test malformed get_devices payload keeps api.modules as None."""
    api.data = {"1234": {"ConnectionStatus": 0}}
    assert api.modules is None

    payload = {
        "Devices": [
            {
                "ID": 1234,
                "ConnectionStatus": 0,
                "Modules": [{"Index": 0, "Type": 9, "Name": "Valid"}],
            },
            {"ID": None, "ConnectionStatus": 0, "Modules": []},
        ]
    }
    with (
        patch.object(api, "make_api_call", return_value=payload),
        pytest.raises(WemPortalError, match="Malformed device data"),
    ):
        await api.get_devices()

    assert api.modules is None
    assert api.data == {"1234": {"ConnectionStatus": 0}}


async def test_get_devices_valid_zero_and_numeric_str_ids(api: WemPortalApi) -> None:
    """Test integer 0 and numeric string device IDs parse and store cleanly."""
    devices = {
        "Devices": [
            {
                "ID": 0,
                "ConnectionStatus": 0,
                "Modules": [{"Index": 0, "Type": 9, "Name": "Zero"}],
            },
            {
                "ID": "1234",
                "ConnectionStatus": 8,
                "Modules": [{"Index": 1, "Type": 2, "Name": "OneTwoThreeFour"}],
            },
        ]
    }

    with patch.object(api, "make_api_call", return_value=devices):
        await api.get_devices()

    assert list(api.data) == ["0", "1234"]
    assert api.data["0"]["ConnectionStatus"] == 0
    assert api.data["1234"]["ConnectionStatus"] == 8
    assert api.modules["0"] == {(0, 9): {"Index": 0, "Type": 9, "Name": "Zero"}}
    assert api.modules["1234"] == {
        (1, 2): {"Index": 1, "Type": 2, "Name": "OneTwoThreeFour"}
    }
    assert api.statistics_module_candidates == {"0": [0], "1234": []}


async def test_get_devices_empty_list_prunes_removed_caches(api: WemPortalApi) -> None:
    """Test an empty Devices list prunes removed devices from auxiliary caches."""
    api.data = {"1234": {"ConnectionStatus": 0}}
    api.modules = {"1234": {(0, 9): {"Index": 0, "Type": 9, "Name": "Old"}}}
    api.device_modules = {"1234": [{"Index": 0, "Type": 9, "Name": "Old"}]}
    api.statistics_module_candidates = {"1234": [0]}
    api.statistics_modules = {"1234": 0}
    api.statistics_groups = {"1234": {1}}
    api.offline_devices = {"1234": "offline"}

    with patch.object(api, "make_api_call", return_value={"Devices": []}):
        await api.get_devices()

    assert api.data == {}
    assert api.modules == {}
    assert api.device_modules == {}
    assert api.statistics_module_candidates == {}
    assert api.statistics_modules == {}
    assert api.statistics_groups == {}
    assert api.offline_devices == {}


async def test_get_data_both_mode_empty_modules_no_key_error(
    session: ClientSession,
) -> None:
    """Test get_data in both mode with empty modules and device 0000 does not raise KeyError."""
    api = WemPortalApi("test", "test", session, config={"mode": "both"})
    api.valid_login = True
    api.data = {"0000": {}}
    api.modules = {}

    with patch.object(
        api,
        "make_api_call",
        side_effect=[
            STATUS_ONLINE,
            None,
            {"Modules": []},
            {"GroupTypeDescriptions": []},
        ],
    ):
        await api.get_data(include_slow=True)

    assert api.data["0000"]["0000-ConnectionStatus"]["value"] == "online"


def test_log_device_not_online_warns_on_transition(
    api: WemPortalApi, caplog: pytest.LogCaptureFixture
) -> None:
    """Test offline logging warns on status transition, suppresses repeats, and logs recovery."""
    with caplog.at_level(logging.DEBUG, logger="custom_components.wemportal"):
        api._log_device_not_online("1234", "busy")
        api._log_device_not_online("1234", "busy")
        api._log_device_not_online("1234", "offline")
        api._log_device_not_online("1234", "offline")
        api._log_device_online("1234")
        api._log_device_online("1234")

    assert [(record.levelname, record.getMessage()) for record in caplog.records] == [
        ("WARNING", "Device 1234 is busy. Skipping data polling until it is online again."),
        ("DEBUG", "Device 1234 is busy. Skipping data polling."),
        ("WARNING", "Device 1234 is offline. Skipping data polling until it is online again."),
        ("DEBUG", "Device 1234 is offline. Skipping data polling."),
        ("INFO", "Device 1234 is online again"),
    ]


async def test_slow_fetch_monotonic_and_slack(api: WemPortalApi) -> None:
    """Test slow fetches use monotonic time with 10 s slack and run initially below 1 h."""
    api.data = {"1234": {}}
    api.modules = {"1234": {}}
    api.statistics_modules = {"1234": 1}
    refresh = {"GroupTypeDescriptions": [{"GroupType": 1, "Description": " "}]}
    stats = {"Values": [{"Value": 2.5}], "Unit": "kWh"}

    # Even with monotonic uptime < SLOW_UPDATE_INTERVAL, first poll runs (0.0 sentinel)
    with (
        patch("custom_components.wemportal.wemportalapi.time.monotonic", return_value=100.0),
        patch.object(
            api, "make_api_call", return_value={"ConnectionStatus": 0, "Modules": []}
        ),
        patch.object(api, "get_circuit_times") as mock_circuit_times,
        patch.object(api, "get_statistics"),
    ):
        await api.get_data()
        assert mock_circuit_times.call_count == 1
        assert api.last_circuit_times_fetch == 100.0

    # 11 s early: skipped
    with (
        patch(
            "custom_components.wemportal.wemportalapi.time.monotonic",
            return_value=100.0 + SLOW_UPDATE_INTERVAL - 11,
        ),
        patch.object(
            api, "make_api_call", return_value={"ConnectionStatus": 0, "Modules": []}
        ),
        patch.object(api, "get_circuit_times") as mock_circuit_times,
        patch.object(api, "get_statistics"),
    ):
        await api.get_data()
        assert mock_circuit_times.call_count == 0

    # 10 s early (within slack): fetched
    with (
        patch(
            "custom_components.wemportal.wemportalapi.time.monotonic",
            return_value=100.0 + SLOW_UPDATE_INTERVAL - 10,
        ),
        patch.object(
            api, "make_api_call", return_value={"ConnectionStatus": 0, "Modules": []}
        ),
        patch.object(api, "get_circuit_times") as mock_circuit_times,
        patch.object(api, "get_statistics"),
    ):
        await api.get_data()
        assert mock_circuit_times.call_count == 1

    # Same contract for get_statistics()
    with (
        patch("custom_components.wemportal.wemportalapi.time.monotonic", return_value=100.0),
        patch.object(api, "make_api_call", side_effect=[refresh, stats]) as mock_call,
    ):
        await api.get_statistics()
        assert mock_call.call_count == 2
        assert api.last_statistics_fetch == 100.0

    with (
        patch(
            "custom_components.wemportal.wemportalapi.time.monotonic",
            return_value=100.0 + SLOW_UPDATE_INTERVAL - 11,
        ),
        patch.object(api, "make_api_call", side_effect=[refresh, stats]) as mock_call,
    ):
        await api.get_statistics()
        assert mock_call.call_count == 0

    with (
        patch(
            "custom_components.wemportal.wemportalapi.time.monotonic",
            return_value=100.0 + SLOW_UPDATE_INTERVAL - 10,
        ),
        patch.object(api, "make_api_call", side_effect=[refresh, stats]) as mock_call,
    ):
        await api.get_statistics()
        assert mock_call.call_count == 2


async def test_get_data_updates_connection_status_enables_metadata_recovery(
    api: WemPortalApi,
) -> None:
    """Test get_data updates raw ConnectionStatus so _load_metadata recovers parameters."""
    api.data = {"1234": {"ConnectionStatus": 50}}
    api.modules = {"1234": {(1, 2): {"Index": 1, "Type": 2, "Name": "HZK"}}}
    params_response = {"Parameters": [{"ParameterID": "Vorlauf", "DataType": 0}]}

    with patch.object(
        api,
        "make_api_call",
        side_effect=[STATUS_ONLINE, None, {"Modules": []}],
    ):
        await api.get_data(include_slow=False)

    assert api.data["1234"]["ConnectionStatus"] == 0

    with patch.object(
        api, "make_api_call", return_value=params_response
    ) as mock_call:
        await api._load_metadata()

    mock_call.assert_called_once()
    assert mock_call.call_args.args[0] == API_EVENT_TYPE_READ_URL
    assert api.modules["1234"][(1, 2)]["parameters"] == {
        "Vorlauf": {"ParameterID": "Vorlauf", "DataType": 0}
    }


@pytest.mark.parametrize("invalid_status", [True, "0", None])
async def test_get_data_invalid_connection_status_preserves_raw_status(
    api: WemPortalApi, invalid_status: object
) -> None:
    """Test non-int or bool ConnectionStatus does not overwrite stored raw status."""
    api.data = {"1234": {"ConnectionStatus": 50}}
    api.modules = copy.deepcopy(MODULES)

    with patch.object(
        api, "make_api_call", return_value={"ConnectionStatus": invalid_status}
    ):
        await api.get_data(include_slow=False)

    assert api.data["1234"]["ConnectionStatus"] == 50
    assert api.data["1234"]["1234-ConnectionStatus"]["value"] == "unknown"


async def test_get_data_excludes_program_parameters_from_refresh_and_read(
    api: WemPortalApi,
) -> None:
    """Test PROGRAM parameters are excluded from DataAccess refresh/read payloads."""
    api.data = {"1234": {}}
    api.modules = {
        "1234": {
            (1, 2): {
                "Index": 1,
                "Type": 2,
                "Name": "HZK",
                "parameters": {
                    "Vorlauf": {"ParameterID": "Vorlauf", "DataType": 0},
                    "Heizprogramm1": {
                        "ParameterID": "Heizprogramm1",
                        "DataType": WemDataType.PROGRAM,
                    },
                },
            },
            (2, 2): {
                "Index": 2,
                "Type": 2,
                "Name": "WW",
                "parameters": {
                    "Warmwasserprogramm": {
                        "ParameterID": "Warmwasserprogramm",
                        "DataType": WemDataType.PROGRAM,
                    },
                },
            },
        }
    }
    schedule = {"CircuitTimesDay": ["Mo"], "PossibleValues": [1]}

    with (
        patch.object(
            api,
            "make_api_call",
            side_effect=[
                STATUS_ONLINE,
                None,
                VALUES,
                {"JobID": 42},
                schedule,
                {"JobID": 43},
                schedule,
            ],
        ) as mock_call,
        patch.object(api, "get_statistics"),
    ):
        await api.get_data(include_slow=True)

    expected_payload = {
        "DeviceID": 1234,
        "Modules": [
            {
                "ModuleIndex": 1,
                "ModuleType": 2,
                "Parameters": [{"ParameterID": "Vorlauf"}],
            }
        ],
    }
    refresh_calls = [
        call for call in mock_call.call_args_list if call.args[0] == API_REFRESH_URL
    ]
    read_calls = [
        call
        for call in mock_call.call_args_list
        if call.args[0] == API_DATA_ACCESS_READ_URL
    ]
    assert len(refresh_calls) == 1
    assert len(read_calls) == 1
    assert refresh_calls[0].kwargs["data"] == expected_payload
    assert read_calls[0].kwargs["data"] == expected_payload
    assert api.data["1234"]["HZK-Vorlauf"]["value"] == 23.0
    for key in ("HZK-Heizprogramm1", "WW-Warmwasserprogramm"):
        assert api.data["1234"][key]["value"] == "Active"
        assert api.data["1234"][key]["DataType"] == WemDataType.PROGRAM


async def test_get_data_device_status_auth_error(api: WemPortalApi) -> None:
    """Test AuthError on device status aborts immediately and restores timestamp."""
    api.data = {"1234": {}}
    api.modules = {"1234": {}}
    api.last_circuit_times_fetch = 0.0

    with (
        patch.object(
            api, "make_api_call", side_effect=AuthError("Invalid credentials")
        ) as mock_call,
        patch.object(api, "get_circuit_times") as mock_circuit_times,
        patch.object(api, "get_statistics") as mock_statistics,
        pytest.raises(AuthError),
    ):
        await api.get_data()

    assert mock_call.call_count == 1
    mock_circuit_times.assert_not_called()
    mock_statistics.assert_not_called()
    assert api.last_circuit_times_fetch == 0.0


async def test_get_data_refresh_auth_error(api: WemPortalApi) -> None:
    """Test AuthError on refresh propagates immediately and restores timestamp."""
    api.data = {"1234": {}}
    api.modules = {"1234": {}}
    api.last_circuit_times_fetch = 0.0

    with (
        patch.object(
            api,
            "make_api_call",
            side_effect=[{"ConnectionStatus": 0}, AuthError("Invalid credentials")],
        ) as mock_call,
        patch.object(api, "get_circuit_times") as mock_circuit_times,
        patch.object(api, "get_statistics") as mock_statistics,
        pytest.raises(AuthError),
    ):
        await api.get_data()

    assert mock_call.call_count == 2
    mock_circuit_times.assert_not_called()
    mock_statistics.assert_not_called()
    assert api.last_circuit_times_fetch == 0.0


async def test_get_data_circuit_times_auth_error(api: WemPortalApi) -> None:
    """Test AuthError in get_circuit_times propagates and restores timestamp."""
    api.data = {"1234": {}}
    api.modules = {"1234": {}}
    api.last_circuit_times_fetch = 0.0

    with (
        patch.object(
            api, "make_api_call", return_value={"ConnectionStatus": 0, "Modules": []}
        ),
        patch.object(
            api, "get_circuit_times", side_effect=AuthError("Invalid credentials")
        ),
        patch.object(api, "get_statistics") as mock_statistics,
        pytest.raises(AuthError),
    ):
        await api.get_data()

    mock_statistics.assert_not_called()
    assert api.last_circuit_times_fetch == 0.0


async def test_auth_error_propagates_from_helpers(api: WemPortalApi) -> None:
    """Test AuthError propagates directly from schedules, statistics, parameters, and writes."""
    auth_error = AuthError("Invalid credentials")
    api.data = {"1234": {"ConnectionStatus": 0}}
    api.modules = {
        "1234": {
            (1, 2): {
                "Index": 1,
                "Type": 2,
                "Name": "HK1",
                "parameters": {"Heizprogramm1": {"DataType": WemDataType.PROGRAM}},
            }
        }
    }
    api.statistics_module_candidates = {"1234": [0]}

    with (
        patch.object(api, "make_api_call", side_effect=auth_error),
        pytest.raises(AuthError),
    ):
        await api.get_circuit_times("1234")

    api.last_statistics_fetch = 0.0
    with (
        patch.object(api, "make_api_call", side_effect=auth_error),
        pytest.raises(AuthError),
    ):
        await api.get_statistics()
    assert api.last_statistics_fetch == 0.0

    # Inner group loop in get_statistics also restores last_statistics_fetch
    api.statistics_modules = {"1234": 0}
    refresh = {"GroupTypeDescriptions": [{"GroupType": 1, "Description": ""}]}
    with (
        patch.object(api, "make_api_call", side_effect=[refresh, auth_error]),
        pytest.raises(AuthError),
    ):
        await api.get_statistics()
    assert api.last_statistics_fetch == 0.0

    api.statistics_modules = {}
    with (
        patch.object(api, "_read_statistics", side_effect=auth_error) as mock_read,
        pytest.raises(AuthError),
    ):
        await api._find_statistics_module("1234", [1])
    assert mock_read.call_count == 1

    with (
        patch.object(api, "make_api_call", side_effect=auth_error),
        pytest.raises(AuthError) as exc_info,
    ):
        await api.change_value("1234", "Komfort", 1, 2, 21.0)
    assert not isinstance(exc_info.value, ParameterChangeError)

    api.modules = {"1234": {(1, 2): {"Index": 1, "Type": 2, "Name": "HK1"}}}
    with (
        patch.object(api, "make_api_call", side_effect=auth_error),
        pytest.raises(AuthError),
    ):
        await api.get_parameters()


async def test_concurrent_make_api_call_coalesces_reauth(
    api: WemPortalApi, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test concurrent 401 responses trigger only one login and both retries succeed."""
    authenticated = False
    initial_calls = 0
    login_calls = 0
    both_in_flight = asyncio.Event()

    async def handle_url(method, url, data):
        nonlocal initial_calls
        if not authenticated:
            initial_calls += 1
            if initial_calls == 2:
                both_in_flight.set()
            await both_in_flight.wait()
            return AiohttpClientMockResponse(method, url, status=401)
        return AiohttpClientMockResponse(method, url, status=200, json={"JobID": 42})

    async def handle_login(method, url, data):
        nonlocal authenticated, login_calls
        login_calls += 1
        authenticated = True
        return AiohttpClientMockResponse(
            method, url, status=200, json={"Status": 0, "Message": "OK", "Version": "1.0"}
        )

    aioclient_mock.post(URL, side_effect=handle_url)
    aioclient_mock.post(API_LOGIN_URL, side_effect=handle_login)

    results = await asyncio.wait_for(
        asyncio.gather(
            api.make_api_call(URL, data={"DeviceID": 1}),
            api.make_api_call(URL, data={"DeviceID": 2}),
        ),
        timeout=5,
    )

    assert results == [{"JobID": 42}, {"JobID": 42}]
    assert login_calls == 1
    assert api.valid_login is True
    assert api._login_generation == 1


@pytest.mark.parametrize(
    ("login_status", "login_json", "expected_error"),
    [
        pytest.param(400, {"Status": 1, "Message": "Bad credentials"}, AuthError, id="auth-error"),
        pytest.param(200, "<html>error</html>", WemPortalError, id="wem-portal-error"),
    ],
)
async def test_concurrent_make_api_call_coalesces_failed_reauth(
    api: WemPortalApi,
    aioclient_mock: AiohttpClientMocker,
    login_status: int,
    login_json: object,
    expected_error: type[Exception],
) -> None:
    """Test concurrent 401 responses coalesce a failed re-auth and release the lock."""
    initial_calls = 0
    login_calls = 0
    both_in_flight = asyncio.Event()

    async def handle_url(method, url, data):
        nonlocal initial_calls
        initial_calls += 1
        if initial_calls == 2:
            both_in_flight.set()
        await both_in_flight.wait()
        return AiohttpClientMockResponse(method, url, status=401)

    async def handle_login(method, url, data):
        nonlocal login_calls
        login_calls += 1
        if isinstance(login_json, str):
            return AiohttpClientMockResponse(method, url, status=login_status, text=login_json)
        return AiohttpClientMockResponse(method, url, status=login_status, json=login_json)

    aioclient_mock.post(URL, side_effect=handle_url)
    aioclient_mock.post(API_LOGIN_URL, side_effect=handle_login)

    results = await asyncio.wait_for(
        asyncio.gather(
            api.make_api_call(URL, data={"DeviceID": 1}),
            api.make_api_call(URL, data={"DeviceID": 2}),
            return_exceptions=True,
        ),
        timeout=5,
    )

    assert len(results) == 2
    assert all(isinstance(result, expected_error) for result in results)
    assert login_calls == 1
    assert api.valid_login is False
    assert not api._reauth_lock.locked()
    assert not api._login_lock.locked()


async def test_get_circuit_times_skips_malformed_parameters(api: WemPortalApi) -> None:
    """Test get_circuit_times skips None parameters and non-dict parameter entries."""
    api.data = {"1234": {}}
    api.modules = {
        "1234": {
            (0, 2): {
                "Index": 0,
                "Type": 2,
                "Name": "HK0",
                "parameters": None,
            },
            (1, 2): {
                "Index": 1,
                "Type": 2,
                "Name": "HK1",
                "parameters": {
                    "Broken": None,
                    "AlsoBroken": "not-a-dict",
                    "Heizprogramm1": {"DataType": WemDataType.PROGRAM},
                },
            },
        }
    }
    refresh = {"JobID": 42}
    schedule = {"CircuitTimesDay": ["Mo"], "PossibleValues": [1]}

    with patch.object(
        api, "make_api_call", side_effect=[refresh, schedule]
    ) as mock_call:
        await api.get_circuit_times("1234")

    assert mock_call.call_count == 2
    assert list(api.data["1234"]) == ["HK1-Heizprogramm1"]
    assert api.data["1234"]["HK1-Heizprogramm1"]["value"] == "Active"


async def test_change_value_payload_and_error_wrapping(
    api: WemPortalApi, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test change_value posts the expected payload and wraps HTTP errors."""
    aioclient_mock.post(API_DATA_ACCESS_WRITE_URL, json={"Status": 0})

    await api.change_value("1234", "Komfort", "1", "2", 21.5)

    assert aioclient_mock.call_count == 1
    assert aioclient_mock.mock_calls[0][2] == {
        "DeviceID": 1234,
        "Modules": [
            {
                "ModuleIndex": 1,
                "ModuleType": 2,
                "Parameters": [{"ParameterID": "Komfort", "NumericValue": 21.5}],
            }
        ],
    }

    aioclient_mock.clear_requests()
    aioclient_mock.post(API_DATA_ACCESS_WRITE_URL, status=500)

    with pytest.raises(ParameterChangeError):
        await api.change_value("1234", "Komfort", "1", "2", 21.5)


async def test_make_api_call_stealthy_login_redirect_reauths(
    api: WemPortalApi, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test HTTP 200 redirected to Account/Login triggers re-login and retry."""

    async def redirect_to_login(method, url, data):
        return AiohttpClientMockResponse(
            method,
            YarlURL("https://www.wemportal.com/Account/Login"),
            status=200,
            text="<html><body>Login</body></html>",
        )

    async def login() -> None:
        aioclient_mock.clear_requests()
        aioclient_mock.post(URL, json={"JobID": 9})

    aioclient_mock.post(URL, side_effect=redirect_to_login)

    with patch.object(api, "api_login", side_effect=login) as mock_login:
        assert await api.make_api_call(URL, data={"DeviceID": 1}) == {"JobID": 9}

    mock_login.assert_called_once()


async def test_get_parameters_403_rate_limit_and_empty_module_removal(
    api: WemPortalApi, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test 403 rate-limit strike handling and empty module removal in get_parameters."""
    responses = iter(
        [
            (403, None),
            (403, None),
            (200, {"Parameters": [{"ParameterID": "Komfort", "DataType": 3}]}),
            (200, {"Parameters": []}),
        ]
    )

    async def handle_params(method, url, data):
        status, payload = next(responses)
        return AiohttpClientMockResponse(method, url, status=status, json=payload)

    aioclient_mock.post(API_EVENT_TYPE_READ_URL, side_effect=handle_params)
    api.data = {"1234": {"ConnectionStatus": 0}}
    api.modules = {
        "1234": {
            (0, 9): {"Index": 0, "Type": 9, "Name": "Gerät 0"},
            (1, 2): {"Index": 1, "Type": 2, "Name": "HK1"},
            (2, 2): {"Index": 2, "Type": 2, "Name": "HK2"},
            (3, 2): {"Index": 3, "Type": 2, "Name": "HK3"},
        }
    }

    await api.get_parameters()

    assert (0, 9) in api.modules["1234"]
    assert (1, 2) in api.modules["1234"]
    assert api.modules["1234"][(2, 2)]["parameters"] == {
        "Komfort": {"ParameterID": "Komfort", "DataType": 3}
    }
    assert (3, 2) not in api.modules["1234"]

    aioclient_mock.clear_requests()
    aioclient_mock.post(API_EVENT_TYPE_READ_URL, status=403)
    api.modules = {
        "1234": {
            (0, 9): {"Index": 0, "Type": 9, "Name": "Gerät 0"},
            (1, 2): {"Index": 1, "Type": 2, "Name": "HK1"},
            (2, 2): {"Index": 2, "Type": 2, "Name": "HK2"},
        }
    }

    with pytest.raises(ForbiddenError):
        await api.get_parameters()


def test_restore_and_update_parameter_cache_edge_cases(api: WemPortalApi) -> None:
    """Test cache update skips offline devices and restore drops empty/stale entries."""
    existing_cache = {
        "1234": {
            "signature": ["0-9-A.FWU"],
            "parameters": {"0-9": {"Vorlauf": {"ParameterID": "Vorlauf", "DataType": 0}}},
        }
    }
    api.parameter_cache = copy.deepcopy(existing_cache)
    api.data = {"1234": {"ConnectionStatus": 50}}
    api.device_modules = {"1234": [{"Index": 0, "Type": 9, "FWUVersion": "A.FWU"}]}
    api.modules = {"1234": {(0, 9): {"Index": 0, "Type": 9, "Name": "Gerät 0"}}}

    api._update_parameter_cache()

    assert api.parameter_cache == existing_cache
    assert api.parameter_cache_changed is False

    api.device_modules = {
        "1234": [
            {"Index": 0, "Type": 9, "FWUVersion": "A.FWU"},
            {"Index": 0, "Type": 2, "FWUVersion": ""},
        ]
    }
    api.modules = {
        "1234": {
            (0, 9): {"Index": 0, "Type": 9, "Name": "Gerät 0"},
            (0, 2): {"Index": 0, "Type": 2, "Name": "HZK0"},
        }
    }
    api.parameter_cache = {
        "1234": {
            "signature": ["0-2-", "0-9-A.FWU"],
            "parameters": {
                "0-9": {},
                "0-2": PARAMETERS,
                "9-9": {"Old": {"ParameterID": "Old", "DataType": 0}},
            },
        }
    }

    api._restore_parameters()

    assert api.modules["1234"] == {
        (0, 2): {"Index": 0, "Type": 2, "Name": "HZK0", "parameters": PARAMETERS}
    }
