"""
Weishaupt webscraping and API library
"""


import asyncio
import copy
import json
import math
import time

import aiohttp
from homeassistant.const import CONF_SCAN_INTERVAL

from .const import (
    _LOGGER,
    API_CIRCUIT_TIMES_READ_URL,
    API_CIRCUIT_TIMES_REFRESH_URL,
    API_DATA_ACCESS_READ_URL,
    API_DATA_ACCESS_WRITE_URL,
    API_DEVICE_READ_URL,
    API_DEVICE_STATUS_READ_URL,
    API_EVENT_TYPE_READ_URL,
    API_LOGIN_URL,
    API_REFRESH_URL,
    API_STATISTICS_READ_URL,
    API_STATISTICS_REFRESH_URL,
    CONF_LANGUAGE,
    CONF_MODE,
    CONF_SCAN_INTERVAL_API,
    DATA_GATHERING_ERROR,
    DEFAULT_CONF_LANGUAGE_VALUE,
    DEFAULT_CONF_MODE_VALUE,
    DEFAULT_CONF_SCAN_INTERVAL_API_VALUE,
    DEFAULT_CONF_SCAN_INTERVAL_VALUE,
    MIN_STALE_AFTER,
    SLOW_STALE_AFTER,
    SLOW_UPDATE_INTERVAL,
    STALE_AFTER_INTERVALS,
    STATISTICS_MODULE_PROBE_LIMIT,
    STATISTICS_MODULE_TYPE,
    WemDataType,
)
from .exceptions import (
    AuthError,
    ExpiredSessionError,
    ForbiddenError,
    MaintenanceError,
    ParameterChangeError,
    ServerError,
    UnknownAuthError,
    WemPortalError,
)
from .mapper import WemPortalDataMapper
from .scraper import WemPortalScraper
from .translations import friendly_name_mapper, translate
from .utils import STALE_AFTER, UPDATED_AT, freshness

# Like requests' timeout of 10 s to connect and 10 s between bytes read
REQUEST_TIMEOUT = aiohttp.ClientTimeout(sock_connect=10, sock_read=10)
# Seconds to wait after logging in again before retrying a request
RELOGIN_DELAY = 5

LOGIN_ERRORS = {400: AuthError, 403: ForbiddenError, 500: ServerError}
# Internal statuses of the portal that mean a temporary outage, not a rejected login
MAINTENANCE_STATUSES = {8000}

CONNECTION_STATUSES = {0: "online", 7: "wrong_secret", 8: "busy", 50: "offline"}

# Used when the portal doesn't return a description for a statistics group
STATISTICS_FALLBACK_NAMES = {
    1: "Heating Energy Yield",
    2: "Hot Water Energy Yield",
    3: "Cooling Energy Yield",
    4: "Total Energy Yield",
    5: "Power Consumption Heating",
    6: "Power Consumption Hot Water",
    7: "Power Consumption Cooling",
    8: "Total Power Consumption",
}


def _virtual_sensor(friendly_name, parameter_id, value, icon, unit=None, **extra):
    """Return the data of a sensor that isn't a WEM Portal parameter."""
    return {
        "friendlyName": friendly_name,
        "ParameterID": parameter_id,
        "unit": unit,
        "value": value,
        "IsWriteable": False,
        "DataType": -1,
        "ModuleIndex": -1,
        "ModuleType": -1,
        "platform": "sensor",
        "icon": icon,
        **extra,
    }


def _statistics_group_name(group, language):
    """Return the sensor name of a statistics group."""
    name = group.get("Description")
    if not name or not name.strip():
        group_id = group.get("GroupType")
        return STATISTICS_FALLBACK_NAMES.get(group_id, f"Energy {group_id}")
    name = translate(language, name)
    return name if "energy" in name.lower() else f"{name} Energy"


def _parse_statistics_response(response):
    """Return (unit, latest_value) if a statistics response holds a real series, else None."""
    if not isinstance(response, dict):
        return None
    unit = response.get("Unit")
    values = response.get("Values")
    if not isinstance(unit, str) or not unit.strip():
        return None
    if not isinstance(values, list) or not values:
        return None
    latest = values[-1]
    latest_value = latest.get("Value") if isinstance(latest, dict) else None
    if (
        isinstance(latest_value, bool)
        or not isinstance(latest_value, (int, float))
        or not math.isfinite(latest_value)
    ):
        return None
    return unit.strip(), latest_value


def _response_details(body):
    """Return the internal status and message of a mobile API response body."""
    try:
        response_data = json.loads(body)
    except (TypeError, ValueError):
        return "", ""
    if not isinstance(response_data, dict):
        return "", ""
    return response_data.get("Status", ""), response_data.get("Message", "")


def _raise_for_maintenance(response_status, response_message):
    """Raise MaintenanceError if the internal status says the portal is down for maintenance."""
    if isinstance(response_status, int) and response_status in MAINTENANCE_STATUSES:
        detail = str(response_message).strip() if response_message is not None else ""
        suffix = f": {detail}" if detail else ""
        raise MaintenanceError(f"WEM Portal is under maintenance{suffix}")


def _stale_after(update_interval):
    """Return after how many seconds without a refresh a value is too old to show."""
    return max(STALE_AFTER_INTERVALS * update_interval, MIN_STALE_AFTER)


def _module_signature(device_modules):
    """Return what identifies the modules of a device, including their firmware."""
    return sorted(
        f"{module['Index']}-{module['Type']}-{module.get('FWUVersion', '')}"
        for module in device_modules
    )


class WemPortalApi:
    """Wrapper class for Weishaupt WEM Portal"""

    def __init__(
        self, username, password, session, config=None, existing_data=None, parameter_cache=None
    ) -> None:
        if config is None:
            config = {}
        self.data = copy.deepcopy(existing_data) if existing_data else {}
        # Parameter definitions per device, saved to disk as fetching them takes about 6 s per module
        self.parameter_cache = copy.deepcopy(parameter_cache) if parameter_cache else {}
        # Set when the parameter cache needs saving
        self.parameter_cache_changed = False
        self.device_modules: dict[str, list[dict]] = {}
        self.username = username
        self.password = password
        self.mode = config.get(CONF_MODE, DEFAULT_CONF_MODE_VALUE)
        self.scan_interval = config.get(CONF_SCAN_INTERVAL, DEFAULT_CONF_SCAN_INTERVAL_VALUE)
        self.api_stale_after = _stale_after(
            config.get(CONF_SCAN_INTERVAL_API, DEFAULT_CONF_SCAN_INTERVAL_API_VALUE)
        )
        self.web_stale_after = _stale_after(self.scan_interval)
        self.valid_login = False
        self.language = config.get(CONF_LANGUAGE, DEFAULT_CONF_LANGUAGE_VALUE)
        self.session = session
        self.modules = None
        self.last_scraping_update = None
        # Headers used for all API calls
        self.headers = {
            "User-Agent": "WeishauptWEMApp",
            "X-Api-Version": "3.1.3.0",
            "Accept": "*/*",
            "Host": "www.wemportal.com"
        }
        self.scraping_mapper = {}
        self.last_statistics_fetch = 0.0
        # Indexes of the device modules (Type 9) per device, and the one that has the statistics
        self.statistics_module_candidates: dict[str, list[int]] = {}
        self.statistics_modules: dict[str, int] = {}
        # Statistics groups per device that returned data, as not every listed group is available
        self.statistics_groups: dict[str, set[int]] = {}
        self.last_circuit_times_fetch = 0.0
        # Requests that failed last time, so repeated failures are only logged once
        self.failing_requests: set[str] = set()
        # Last non-online status logged per device, so warnings fire on entry or status change
        self.offline_devices: dict[str, str] = {}
        self.api_version = None
        self._login_lock = asyncio.Lock()
        self._reauth_lock = asyncio.Lock()
        self._login_generation = 0
        self._last_failed_reauth: tuple[int, float, Exception] | None = None

    async def fetch_data(self, enabled_devices=None, include_slow=True):
        """Fetch the data, where include_slow also fetches schedules and statistics."""
        try:
            if self.mode == "web":
                await self._scrape()
                return self.data

            await self._load_metadata()
            # Scrape once per scan interval, with 10 s of slack for the poll timing
            if self.mode == "both" and (
                self.last_scraping_update is None
                or time.monotonic() - self.last_scraping_update + 10 > self.scan_interval
            ):
                try:
                    if await self._scrape():
                        self.last_scraping_update = time.monotonic()
                except Exception as exc:
                    # Don't raise, so the API can still fetch the bulk of the data
                    _LOGGER.warning("Web scraper failed this cycle. Falling back to API only. Error: %s", exc)

            await self.get_data(enabled_devices, include_slow)
            return self.data

        except WemPortalError:
            raise
        except Exception as exc:
            # Wrap unexpected errors so the coordinator treats them as a failed update
            raise WemPortalError("Unexpected error occurred while fetching data") from exc

    async def _load_metadata(self):
        """Log in, and fetch the devices and parameter definitions if they are missing."""
        if not self.valid_login:
            await self.api_login()
        if self.modules is None:
            await self.get_devices()
            self._restore_parameters()
            await self.get_parameters()
            self._update_parameter_cache()
        elif any(
            "parameters" not in module
            for modules in self.modules.values()
            for module in modules.values()
        ):
            _LOGGER.info("Attempting to recover missing parameter definitions...")
            await self.get_parameters()
            self._update_parameter_cache()

    async def _scrape(self):
        """Scrape the expert page into the first device."""
        scraped = await WemPortalScraper(self.username, self.password).scrape()
        device_id = next(iter(self.data), "0000")
        device_data = self.data.setdefault(device_id, {})
        # The expert page keeps showing the last values while the device is offline or busy,
        # so they only count as refreshed while the API says it's online (unknown in web mode)
        status = device_data.get(f"{device_id}-ConnectionStatus", {}).get("value")
        if status is None and "ConnectionStatus" in device_data:
            status = CONNECTION_STATUSES.get(device_data["ConnectionStatus"], "unknown")
        refreshed = status in (None, "online")
        for key, values in scraped.items():
            values["friendlyName"] = translate(self.language, values["friendlyName"])
            old_values = device_data.get(key, {})
            # Keep the unit while the value is missing ("--"), as HA warns when units change
            if values["unit"] is None and old_values:
                values["unit"] = old_values.get("unit")
            values.update(
                freshness(
                    self.web_stale_after
                    if refreshed
                    else old_values.get(STALE_AFTER, self.web_stale_after),
                    # A value never refreshed while online has never been fresh
                    None if refreshed else old_values.get(UPDATED_AT, float("-inf")),
                )
            )
            device_data[key] = values
        return refreshed

    async def api_login(self):
        async with self._login_lock:
            self._last_failed_reauth = None
            payload = {
                "Name": self.username,
                "PasswordUTF8": self.password,
                "AppID": "com.weishaupt.wemapp",
                "AppVersion": "2.0.2",
                "ClientOS": "Android",
            }
            self.valid_login = False
            self.session.cookie_jar.clear()
            try:
                async with self.session.post(
                    API_LOGIN_URL, data=payload, headers=self.headers, timeout=REQUEST_TIMEOUT
                ) as response:
                    status = response.status
                    body = await response.text()
            except (aiohttp.ClientError, TimeoutError) as exc:
                raise WemPortalError(f"API login failed: {exc}") from exc

            if status >= 400:
                response_status, response_message = _response_details(body)
                _raise_for_maintenance(response_status, response_message)
                _LOGGER.warning("API login failed for %s with HTTP status %s.", self.username, status)
                raise LOGIN_ERRORS.get(status, UnknownAuthError)(
                    f"API login failed with HTTP status {status}. Server returned internal status code: {response_status} and message: {response_message}"
                )

            try:
                response_data = json.loads(body)
            except ValueError as exc:
                _LOGGER.warning("API login failed for %s. Received HTML instead of JSON.", self.username)
                raise WemPortalError("API login failed: received HTML instead of JSON (Possible rate limit or WAF block)") from exc
            if not isinstance(response_data, dict):
                raise WemPortalError("API login failed: unexpected JSON response")
            _raise_for_maintenance(response_data.get("Status"), response_data.get("Message"))
            if response_data.get("Status") != 0:
                raise AuthError(f"Login failed: Server returned {response_data}")

            self.api_version = response_data.get("Version")
            _LOGGER.debug("API login successful for %s", self.username)
            self.valid_login = True
            self._login_generation += 1

    async def make_api_call(self, url: str, headers=None, data=None, do_retry=True):
        """Send a request to the mobile API and return its JSON body."""
        attempts = 2 if do_retry else 1
        method = "POST" if data else "GET"
        request_headers = {**self.headers, **(headers or {})}

        for attempt in range(attempts):
            await asyncio.sleep(1)  # Wait 1 sec between requests to be graceful to the API.
            status = None
            body = None
            login_gen = self._login_generation
            _LOGGER.debug(
                "Sending %s request to %s with headers: %s and data: %s",
                method, url, request_headers, data,
            )

            try:
                async with self.session.request(
                    method, url, headers=request_headers, json=data, timeout=REQUEST_TIMEOUT
                ) as response:
                    status = response.status
                    content_type = response.content_type
                    body = await response.text()
                    response.raise_for_status()

                    # Check for stealthy session expiration (HTML redirect)
                    if "Account/Login" in str(response.url):
                        raise ExpiredSessionError("Redirected to Account/Login")

            except (aiohttp.ClientError, TimeoutError, ExpiredSessionError) as exc:
                server_status, server_message = _response_details(body)
                _raise_for_maintenance(server_status, server_message)

                is_auth_error = isinstance(exc, ExpiredSessionError) or status in (401, 403)

                if is_auth_error and attempt < attempts - 1:
                    async with self._reauth_lock:
                        if not (self.valid_login and self._login_generation != login_gen):
                            if (
                                self._last_failed_reauth is not None
                                and self._last_failed_reauth[0] == login_gen
                                and (time.monotonic() - self._last_failed_reauth[1]) < RELOGIN_DELAY
                            ):
                                raise self._last_failed_reauth[2]
                            _LOGGER.info("Session expired for %s. Re-authenticating...", url)
                            try:
                                await self.api_login()
                            except Exception as exc:
                                self._last_failed_reauth = (login_gen, time.monotonic(), exc)
                                raise
                            await asyncio.sleep(RELOGIN_DELAY)
                    continue  # Loop back around and retry

                # Log in with a fresh session next cycle. A failing optional endpoint
                # (schedules, statistics) doesn't mean the session is broken.
                if is_auth_error:
                    self.valid_login = False

                raise WemPortalError(
                    f"{DATA_GATHERING_ERROR} Request failed: {exc}. Server returned internal status code: {server_status} and message: {server_message}"
                ) from exc

            _LOGGER.debug("Response %s from %s", status, url)
            parsed = None
            if body and body.strip():
                try:
                    parsed = json.loads(body)
                except ValueError as exc:
                    _LOGGER.debug(
                        "Non-JSON response from %s (content_type=%s, length=%d)",
                        url,
                        content_type,
                        len(body),
                    )
                    raise WemPortalError(
                        f"{DATA_GATHERING_ERROR} Received non-JSON response from {url}"
                    ) from exc
            if isinstance(parsed, dict):
                _raise_for_maintenance(parsed.get("Status"), parsed.get("Message"))
            return parsed

    async def get_devices(self):
        _LOGGER.debug("Fetching api device data")
        data = await self.make_api_call(API_DEVICE_READ_URL)
        if not isinstance(data, dict) or not isinstance(data.get("Devices"), list):
            raise WemPortalError("Unexpected device list response")

        new_data = {}
        new_modules = {}
        new_device_modules = {}
        new_statistics_candidates = {}

        try:
            for device in data["Devices"]:
                raw_id = device["ID"]
                if isinstance(raw_id, bool):
                    raise WemPortalError("Malformed device data: invalid device ID")
                if isinstance(raw_id, int):
                    device_id_str = str(raw_id)
                elif isinstance(raw_id, str) and raw_id.strip() and raw_id == raw_id.strip():
                    try:
                        device_id_str = str(int(raw_id))
                    except ValueError as exc:
                        raise WemPortalError("Malformed device data: invalid device ID") from exc
                else:
                    raise WemPortalError("Malformed device data: invalid device ID")
                conn_status = device["ConnectionStatus"]
                if not isinstance(conn_status, int) or isinstance(conn_status, bool):
                    raise WemPortalError("Malformed device data: invalid ConnectionStatus")
                modules_list = device["Modules"]
                if not isinstance(modules_list, list):
                    raise WemPortalError("Malformed device data: Modules must be a list")
                new_data[device_id_str] = dict(self.data.get(device_id_str, {}))
                new_modules[device_id_str] = {}
                for module in modules_list:
                    if not isinstance(module, dict):
                        raise WemPortalError("Malformed device data: module must be a dict")
                    module_index = module["Index"]
                    module_type = module["Type"]
                    module_name = module["Name"]
                    if not isinstance(module_index, int) or isinstance(module_index, bool):
                        raise WemPortalError("Malformed device data: invalid module Index")
                    if not isinstance(module_type, int) or isinstance(module_type, bool):
                        raise WemPortalError("Malformed device data: invalid module Type")
                    if not isinstance(module_name, str):
                        raise WemPortalError("Malformed device data: invalid module Name")
                    new_modules[device_id_str][(module_index, module_type)] = {
                        "Index": module_index,
                        "Type": module_type,
                        "Name": module_name,
                    }
                new_data[device_id_str]["ConnectionStatus"] = conn_status
                new_device_modules[device_id_str] = modules_list
                new_statistics_candidates[device_id_str] = [
                    module["Index"]
                    for module in modules_list
                    if module["Type"] == STATISTICS_MODULE_TYPE
                ]
        except (KeyError, TypeError) as exc:
            raise WemPortalError(f"Malformed device data: {exc}") from exc

        self.data = new_data
        self.modules = new_modules
        self.device_modules = new_device_modules
        self.statistics_module_candidates = new_statistics_candidates
        self.statistics_modules = {k: v for k, v in self.statistics_modules.items() if k in new_data}
        self.statistics_groups = {k: v for k, v in self.statistics_groups.items() if k in new_data}
        self.offline_devices = {k: v for k, v in self.offline_devices.items() if k in new_data}

    async def get_parameters(self):
        """Fetch the parameter definitions of the modules that don't have them yet."""
        for device_id, device_data in self.data.items():
            if device_data["ConnectionStatus"] != 0:
                continue
            _LOGGER.debug("Modules of device %s: %s", device_id, self.modules[device_id])
            delete_candidates = []
            forbidden_count = 0
            for key, module in self.modules[device_id].items():
                if module.get("parameters"):
                    continue
                await asyncio.sleep(5)
                try:
                    response = await self.make_api_call(
                        API_EVENT_TYPE_READ_URL,
                        data={
                            "DeviceID": int(device_id),
                            "ModuleIndex": module["Index"],
                            "ModuleType": module["Type"],
                        },
                        do_retry=False,
                    )
                except (MaintenanceError, AuthError):
                    raise
                except WemPortalError as exc:
                    status = getattr(exc.__cause__, "status", None)
                    if status == 400:
                        _LOGGER.warning(
                            "Module index %s type %s is unsupported by WEM Portal. Deleting from cache.",
                            module["Index"],
                            module["Type"],
                        )
                        delete_candidates.append(key)
                        continue
                    if status != 403:
                        raise
                    forbidden_count += 1
                    if forbidden_count >= 3:
                        _LOGGER.error(
                            "Rate limited (403) three times while fetching parameters for device %s. Aborting.",
                            device_id,
                        )
                        raise ForbiddenError("Rate limited during get_parameters") from exc
                    _LOGGER.warning(
                        "Rate limit warning (403) for device %s module %s. Strike %s of 3.",
                        device_id,
                        module["Index"],
                        forbidden_count,
                    )
                    continue

                try:
                    parameters = {
                        parameter["ParameterID"]: parameter for parameter in response["Parameters"]
                    }
                except (KeyError, TypeError):
                    _LOGGER.warning(
                        "An error occurred while gathering parameters data for module %s. Skipping this module. "
                        "If this problem persists, open an issue at "
                        "https://github.com/erikkastelec/hass-WEM-Portal/issues",
                        module,
                    )
                    continue
                if parameters:
                    module["parameters"] = parameters
                else:
                    delete_candidates.append(key)
            for key in delete_candidates:
                del self.modules[device_id][key]

    def _restore_parameters(self):
        """Use the cached parameter definitions of devices whose modules didn't change."""
        for device_id, device_modules in self.device_modules.items():
            cached = self.parameter_cache.get(device_id)
            if cached is None or cached["signature"] != _module_signature(device_modules):
                continue
            _LOGGER.debug("Using cached parameter definitions for device %s", device_id)
            for key, parameters in cached["parameters"].items():
                module_key = tuple(int(part) for part in key.split("-"))
                if module_key not in self.modules[device_id]:
                    continue
                if parameters:
                    self.modules[device_id][module_key]["parameters"] = parameters
                else:
                    # Modules without parameters are removed, as when they are fetched
                    del self.modules[device_id][module_key]

    def _update_parameter_cache(self):
        """Remember the parameter definitions of every module that was resolved."""
        for device_id, device_modules in self.device_modules.items():
            # Parameters aren't fetched for offline devices, so keep what was cached
            if self.data[device_id]["ConnectionStatus"] != 0:
                continue
            parameters = {}
            for module in device_modules:
                module_key = (module["Index"], module["Type"])
                current = self.modules[device_id].get(module_key)
                if current is None:
                    parameters[f"{module_key[0]}-{module_key[1]}"] = {}
                elif current.get("parameters"):
                    parameters[f"{module_key[0]}-{module_key[1]}"] = current["parameters"]
            cache = {"signature": _module_signature(device_modules), "parameters": parameters}
            if self.parameter_cache.get(device_id) != cache:
                self.parameter_cache[device_id] = cache
                self.parameter_cache_changed = True

    async def change_value(
        self,
        device_id,
        parameter_id,
        module_index,
        module_type,
        numeric_value,
    ):
        """POST request to API to change a specific value"""
        _LOGGER.debug("Changing value for %s", parameter_id)

        data = {
            "DeviceID": int(device_id),
            "Modules": [
                {
                    "ModuleIndex": int(module_index),
                    "ModuleType": int(module_type),
                    "Parameters": [
                        {
                            "ParameterID": parameter_id,
                            "NumericValue": float(numeric_value),
                        }
                    ],
                }
            ],
        }

        try:
            await self.make_api_call(API_DATA_ACCESS_WRITE_URL, data=data)
        except (MaintenanceError, AuthError):
            raise
        except Exception as exc:
            raise ParameterChangeError(
                f"Error changing parameter {parameter_id} value"
            ) from exc

    def _target_devices(self, enabled_devices):
        """Return the known devices to fetch, which are all of them if none are enabled."""
        return [device_id for device_id in enabled_devices or self.data if device_id in self.data]

    async def get_data(self, enabled_devices=None, include_slow=True):
        """Refresh and read the values of the devices."""
        target_devices = self._target_devices(enabled_devices)
        _LOGGER.debug("Fetching fresh api data for devices %s", target_devices)
        now = time.monotonic()
        fetch_circuit_times = include_slow and (
            self.last_circuit_times_fetch == 0.0
            or now - self.last_circuit_times_fetch + 10 >= SLOW_UPDATE_INTERVAL
        )
        prev_circuit_times_fetch = self.last_circuit_times_fetch
        fetched_any_circuit_times = False
        if fetch_circuit_times:
            self.last_circuit_times_fetch = now
        try:
            for device_id in target_devices:
                try:
                    status_response = await self.make_api_call(
                        API_DEVICE_STATUS_READ_URL,
                        data={"DeviceID": int(device_id)},
                    )
                    if not isinstance(status_response, dict):
                        raise WemPortalError("Unexpected device status response")
                    raw_conn_status = status_response.get("ConnectionStatus")
                    if isinstance(raw_conn_status, int) and not isinstance(raw_conn_status, bool):
                        self.data[device_id]["ConnectionStatus"] = raw_conn_status
                        conn_status = CONNECTION_STATUSES.get(raw_conn_status, "unknown")
                    else:
                        conn_status = "unknown"
                    errors = status_response.get("Errors", [])
                    error_msg = ", ".join(str(e) for e in errors) if errors else "None"

                    status_freshness = freshness(self.api_stale_after)
                    self.data[device_id][f"{device_id}-ConnectionStatus"] = _virtual_sensor(
                        "Connection Status", "ConnectionStatus", conn_status, "mdi:network",
                        **status_freshness,
                    )
                    self.data[device_id][f"{device_id}-HasErrors"] = _virtual_sensor(
                        "Has Errors", "HasErrors", "Yes" if errors else "No", "mdi:alert",
                        **status_freshness,
                    )
                    self.data[device_id][f"{device_id}-ErrorMessages"] = _virtual_sensor(
                        "Error Messages", "ErrorMessages", error_msg[:255], "mdi:message-alert",
                        **status_freshness,
                    )

                    self._log_request_success(f"device status (device {device_id})")

                    if conn_status != "online":
                        self._log_device_not_online(device_id, conn_status)
                        continue
                    self._log_device_online(device_id)

                except (MaintenanceError, AuthError):
                    raise
                except Exception as exc:
                    self._log_request_failure(f"device status (device {device_id})", exc)

                modules_payload = []
                for module in (self.modules or {}).get(device_id, {}).values():
                    params = [
                        {"ParameterID": param_id}
                        for param_id, param_data in (module.get("parameters") or {}).items()
                        if not (
                            isinstance(param_data, dict)
                            and param_data.get("DataType") == WemDataType.PROGRAM
                        )
                    ]
                    if params:
                        modules_payload.append(
                            {
                                "ModuleIndex": module["Index"],
                                "ModuleType": module["Type"],
                                "Parameters": params,
                            }
                        )
                data = {
                    "DeviceID": int(device_id),
                    "Modules": modules_payload,
                }

                try:
                    await self.make_api_call(
                        API_REFRESH_URL,
                        data=data,
                    )
                    await asyncio.sleep(5)
                    values = await self.make_api_call(
                        API_DATA_ACCESS_READ_URL,
                        data=data,
                    )
                    if not isinstance(values, dict):
                        raise WemPortalError("Unexpected parameter data response")
                    WemPortalDataMapper.process_api_values(
                        device_id=device_id,
                        values_json=values,
                        modules_dict=self.modules,
                        language=self.language,
                        scraping_mapper=self.scraping_mapper,
                        mode=self.mode,
                        api_data=self.data,
                        freshness=freshness(self.api_stale_after),
                    )
                    self._log_request_success(f"parameter data (device {device_id})")
                except (MaintenanceError, AuthError):
                    raise
                except Exception as exc:
                    self._log_request_failure(f"parameter data (device {device_id})", exc)
                    # Errors are swallowed here, so recover a possibly broken session by
                    # logging in again next cycle
                    self.valid_login = False

                if fetch_circuit_times:
                    fetched_any_circuit_times = True
                    await self.get_circuit_times(device_id)
        except (MaintenanceError, AuthError):
            self.last_circuit_times_fetch = prev_circuit_times_fetch
            raise

        if fetch_circuit_times and not fetched_any_circuit_times:
            self.last_circuit_times_fetch = prev_circuit_times_fetch

        if include_slow:
            await self.get_statistics(enabled_devices)

    async def get_circuit_times(self, device_id):
        """Fetch the heating schedules (WemDataType.PROGRAM) of a device."""
        programs = [
            (module, param_id)
            for module in (self.modules or {}).get(device_id, {}).values()
            for param_id, param_data in (module.get("parameters") or {}).items()
            if isinstance(param_data, dict) and param_data.get("DataType") == WemDataType.PROGRAM
        ]
        for module, param_id in programs:
            request = f"CircuitTimes for {param_id} (device {device_id})"
            payload = {
                "DeviceID": int(device_id),
                "ModuleIndex": module["Index"],
                "ModuleType": module["Type"],
                "ParameterID": param_id,
            }
            try:
                refresh_resp = await self.make_api_call(
                    API_CIRCUIT_TIMES_REFRESH_URL, data=payload
                )
                if not isinstance(refresh_resp, dict):
                    raise WemPortalError("Unexpected circuit times refresh response")
                job_id = refresh_resp.get("JobID")
                if job_id is None:
                    continue

                await asyncio.sleep(2)  # Give backend time to build the schedule payload
                schedule_resp = await self.make_api_call(
                    API_CIRCUIT_TIMES_READ_URL,
                    data={**payload, "JobID": job_id},
                )
                if not isinstance(schedule_resp, dict):
                    raise WemPortalError("Unexpected circuit times response")
            except (MaintenanceError, AuthError):
                raise
            except Exception as exc:
                self._log_request_failure(request, exc)
                continue

            self._log_request_success(request)
            sensor = self.data[device_id].setdefault(
                f"{module['Name']}-{param_id}",
                {
                    "friendlyName": translate(self.language, friendly_name_mapper(param_id)),
                    "ParameterID": param_id,
                    "unit": None,
                    "IsWriteable": False,
                    "DataType": WemDataType.PROGRAM,
                    "ModuleIndex": module["Index"],
                    "ModuleType": module["Type"],
                    "platform": "sensor",
                    "icon": "mdi:calendar-clock",
                },
            )
            sensor["CircuitTimesDay"] = schedule_resp.get("CircuitTimesDay", [])
            sensor["PossibleValues"] = schedule_resp.get("PossibleValues", [])
            sensor["value"] = "Active"
            sensor.update(freshness(SLOW_STALE_AFTER))

    async def get_statistics(self, enabled_devices=None):
        """Fetch historical statistics from the API, rate limited to once per hour."""
        now = time.monotonic()
        if (
            self.last_statistics_fetch != 0.0
            and now - self.last_statistics_fetch + 10 < SLOW_UPDATE_INTERVAL
        ):
            return
            
        prev_statistics_fetch = self.last_statistics_fetch
        self.last_statistics_fetch = now
        _LOGGER.debug("Fetching statistics data")
        
        for device_id in self._target_devices(enabled_devices):
            try:
                refresh_resp = await self.make_api_call(
                    API_STATISTICS_REFRESH_URL,
                    data={"DeviceID": int(device_id)},
                )
                if not isinstance(refresh_resp, dict):
                    raise WemPortalError("Unexpected statistics refresh response")
                _LOGGER.debug("Statistics refresh response for device %s: %s", device_id, refresh_resp)

                group_types = refresh_resp.get("GroupTypeDescriptions", [])
                if not group_types:
                    continue
                group_ids = [
                    g.get("GroupType")
                    for g in group_types
                    if g.get("GroupType") is not None
                ]
                if not group_ids:
                    continue
                module_index = await self._find_statistics_module(device_id, group_ids)
                if module_index is None:
                    self._log_request_failure(
                        f"Statistics (device {device_id})",
                        WemPortalError("No device module returned statistics"),
                    )
                    continue

                for group in group_types:
                    group_id = group.get("GroupType")
                    request = f"Statistics for group {group_id} (device {device_id})"

                    try:
                        stats_resp = await self._read_statistics(device_id, module_index, group_id)

                        parsed = _parse_statistics_response(stats_resp)
                        if parsed is None:
                            continue
                        unit, latest_value = parsed

                        self._log_request_success(request)
                        self.statistics_groups.setdefault(device_id, set()).add(group_id)

                        # The last entry is this year's running total
                        sensor_name = f"Energy_{group_id}"
                        self.data[device_id][f"{device_id}-{sensor_name}"] = _virtual_sensor(
                            _statistics_group_name(group, self.language),
                            sensor_name,
                            latest_value,
                            "mdi:lightning-bolt",
                            unit=unit,
                            device_class="energy",
                            state_class="total_increasing",
                            **freshness(SLOW_STALE_AFTER),
                        )

                    except (MaintenanceError, AuthError):
                        raise
                    except Exception as exc:
                        if group_id in self.statistics_groups.get(device_id, set()):
                            self._log_request_failure(request, exc)
                        else:
                            _LOGGER.debug("Failed to fetch %s: %s", request, exc)

            except (MaintenanceError, AuthError):
                self.last_statistics_fetch = prev_statistics_fetch
                raise
            except Exception as exc:
                self._log_request_failure(f"Statistics (device {device_id})", exc)

    async def _read_statistics(self, device_id, module_index, group_id, do_retry=True):
        """Read the yearly statistics of a group from a device module."""
        await asyncio.sleep(2)  # Avoid hammering the API
        return await self.make_api_call(
            API_STATISTICS_READ_URL,
            headers={"X-Api-Version": "2.0.0.0"},
            data={
                "DeviceID": int(device_id),
                "ModuleType": STATISTICS_MODULE_TYPE,
                "ModuleIndex": module_index,
                "GroupType": group_id,
                # Yearly range: day and month lists end in placeholders for periods that aren't over
                "Type": 3,
            },
            do_retry=do_retry,
        )

    async def _find_statistics_module(self, device_id, group_ids):
        """Return the index of the device module that has the statistics, if any."""
        # Which device module has them differs per installation, so try each once
        if device_id not in self.statistics_modules and group_ids:
            candidates = self.statistics_module_candidates.get(device_id, [])
            probe_indexes = list(dict.fromkeys([*candidates, *range(STATISTICS_MODULE_PROBE_LIMIT)]))
            for module_index in probe_indexes:
                try:
                    resp = await self._read_statistics(
                        device_id, module_index, group_ids[0], do_retry=False
                    )
                except (MaintenanceError, AuthError):
                    raise
                except WemPortalError as exc:
                    _LOGGER.debug("Device module %s has no statistics: %s", module_index, exc)
                    continue
                # Some indexes answer 200 with an empty, unit-less placeholder
                # instead of erroring; only accept a module with a real series.
                if _parse_statistics_response(resp) is not None:
                    self.statistics_modules[device_id] = module_index
                    break
                # The module exists, so check remaining groups in case the first is empty
                for other_group_id in group_ids[1:]:
                    try:
                        resp = await self._read_statistics(
                            device_id, module_index, other_group_id, do_retry=False
                        )
                    except (MaintenanceError, AuthError):
                        raise
                    except WemPortalError as exc:
                        _LOGGER.debug(
                            "Device module %s group %s has no statistics: %s",
                            module_index,
                            other_group_id,
                            exc,
                        )
                        continue
                    if _parse_statistics_response(resp) is not None:
                        self.statistics_modules[device_id] = module_index
                        break
                if device_id in self.statistics_modules:
                    break
                _LOGGER.debug("Device module %s returned placeholder statistics, skipping", module_index)
        return self.statistics_modules.get(device_id)

    def _log_device_not_online(self, device_id, conn_status) -> None:
        """Log a device that isn't online as a warning on entry or status change."""
        if self.offline_devices.get(device_id) == conn_status:
            _LOGGER.debug("Device %s is %s. Skipping data polling.", device_id, conn_status)
            return
        self.offline_devices[device_id] = conn_status
        _LOGGER.warning(
            "Device %s is %s. Skipping data polling until it is online again.",
            device_id,
            conn_status,
        )

    def _log_device_online(self, device_id) -> None:
        """Log once that a device that wasn't online is online again."""
        if self.offline_devices.pop(device_id, None) is not None:
            _LOGGER.info("Device %s is online again", device_id)

    def _log_request_failure(self, request: str, exc: Exception) -> None:
        """Log a failed request as a warning once, then as debug while it keeps failing."""
        if request in self.failing_requests:
            _LOGGER.debug("Failed to fetch %s: %s", request, exc)
            return
        self.failing_requests.add(request)
        _LOGGER.warning("Failed to fetch %s: %s", request, exc)

    def _log_request_success(self, request: str) -> None:
        """Log once that a previously failing request works again."""
        if request in self.failing_requests:
            self.failing_requests.discard(request)
            _LOGGER.info("Fetching %s works again", request)
