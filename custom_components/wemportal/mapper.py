"""Data mapper for mapping API values to Home Assistant platforms."""

from collections import defaultdict
import math
import re

from .translations import friendly_name_mapper, translate
from .const import WemDataType

_NON_WORD_RE = re.compile(r"[\W_]+")


def _tokenize(text: str) -> set[str]:
    """Split text into casefolded alphanumeric tokens."""
    return set(_NON_WORD_RE.sub(" ", text.casefold()).split())


def sanitize_value(value_str):
    """Sanitize typical German strings or off states to numeric values."""
    if value_str is None or isinstance(value_str, bool):
        return value_str
    if isinstance(value_str, str):
        stripped = value_str.strip()
        if stripped in ("off", "Aus", "Label ist null", "--"):
            return 0.0
        if stripped == "Ein":
            return 1.0
        try:
            num = float(stripped.replace(",", "."))
            return num if math.isfinite(num) else value_str
        except (ValueError, OverflowError):
            return value_str
    if isinstance(value_str, (int, float)):
        try:
            return float(value_str) if math.isfinite(value_str) else value_str
        except OverflowError:
            return value_str
    return value_str


def get_min_max(param_id: str, data_type: int, min_val, max_val) -> tuple[float, float]:
    try:
        if min_val is not None and max_val is not None:
            return float(min_val), float(max_val)
    except (ValueError, TypeError):
        pass

    if data_type == WemDataType.SWITCH:
        return 0.0, 1.0

    param_lower = param_id.lower()
    if "ww" in param_lower or "warmwasser" in param_lower:
        return 30.0, 65.0
    if any(k in param_lower for k in ["raum", "komfort", "absenk", "normal"]):
        return 5.0, 35.0

    return 0.0, 100.0


class WemPortalDataMapper:
    """Handles mapping of raw API and Scraped data into Home Assistant platforms."""

    @staticmethod
    def process_api_values(
        device_id: str,
        values_json: dict,
        modules_dict: dict,
        language: str,
        scraping_mapper: dict,
        mode: str,
        api_data: dict,
        freshness: dict | None = None,
    ):
        """Processes the read values JSON and maps it to api_data.

        The keys in freshness are added to every value that is written.
        """
        if freshness is None:
            freshness = {}
        if not isinstance(values_json, dict):
            return

        icon_mapper = defaultdict(lambda: "mdi:flash")
        icon_mapper["°C"] = "mdi:thermometer"

        device_modules = (modules_dict or {}).get(device_id) or {}
        api_data.setdefault(device_id, {})

        parsed_sensors = {}
        mapped_writeable_keys: set[str] = set()

        for module in values_json.get("Modules") or []:
            if (
                not isinstance(module, dict)
                or "ModuleIndex" not in module
                or "ModuleType" not in module
            ):
                continue
            module_index = module["ModuleIndex"]
            module_type = module["ModuleType"]
            if (
                isinstance(module_index, bool)
                or isinstance(module_type, bool)
                or not isinstance(module_index, (int, str))
                or not isinstance(module_type, (int, str))
            ):
                continue
            module_tuple = (module_index, module_type)
            if module_tuple not in device_modules:
                continue

            device_module = device_modules[module_tuple]
            device_params = device_module.get("parameters") or {}

            for value in module.get("Values") or []:
                if not isinstance(value, dict) or "ParameterID" not in value:
                    continue
                param_id = value["ParameterID"]
                if isinstance(param_id, bool) or not isinstance(param_id, (int, str)):
                    continue
                if param_id not in device_params:
                    continue

                parameter = device_params[param_id]
                data_type = parameter.get("DataType")
                if data_type == WemDataType.PROGRAM:
                    continue

                name = f"{device_module['Name']}-{parameter['ParameterID']}"

                numeric_val = value.get("NumericValue")
                string_val = value.get("StringValue")
                if string_val is None:
                    string_val = ""

                final_value = numeric_val if numeric_val is not None else string_val

                enum_values = [
                    x
                    for x in (parameter.get("EnumValues") or [])
                    if isinstance(x, dict)
                    and "Value" in x
                    and "Name" in x
                    and isinstance(x["Name"], str)
                ]
                if enum_values:
                    final_value = sanitize_value(string_val)
                elif isinstance(final_value, str):
                    final_value = sanitize_value(final_value)

                is_writeable = parameter.get("IsWriteable", False)

                translated_name = translate(
                    language,
                    friendly_name_mapper(param_id),
                )
                translated_module_name = translate(language, device_module['Name'].strip())
                
                module_words = set(translated_module_name.lower().split())
                entity_words = set(translated_name.lower().split())
                
                if module_words.issubset(entity_words):
                    friendly_name = translated_name
                else:
                    friendly_name = f"{translated_module_name} {translated_name}"

                parsed_sensors[name] = {
                    "friendlyName": friendly_name,
                    "ParameterID": param_id,
                    "unit": value.get("Unit"),
                    "value": final_value,
                    "IsWriteable": is_writeable,
                    "DataType": data_type,
                    "ModuleIndex": module["ModuleIndex"],
                    "ModuleType": module["ModuleType"],
                }

                if is_writeable:
                    common_attrs = {
                        "friendlyName": parsed_sensors[name]["friendlyName"],
                        "ParameterID": param_id,
                        "unit": value.get("Unit"),
                        "icon": icon_mapper[value.get("Unit")],
                        "value": final_value,
                        "DataType": data_type,
                        "ModuleIndex": module["ModuleIndex"],
                        "ModuleType": module["ModuleType"],
                        **freshness,
                    }

                    min_val, max_val = get_min_max(
                        param_id, 
                        data_type, 
                        parameter.get("MinValue"), 
                        parameter.get("MaxValue")
                    )

                    if data_type in (WemDataType.NUMBER_STEP_HALF, WemDataType.NUMBER_STEP_ONE):
                        api_data[device_id][name] = {
                            **common_attrs,
                            "platform": "number",
                            "min_value": min_val,
                            "max_value": max_val,
                            "step": 0.5 if data_type == WemDataType.NUMBER_STEP_HALF else 1,
                        }
                        mapped_writeable_keys.add(name)
                    elif data_type == WemDataType.SELECT:
                        if enum_values:
                            api_data[device_id][name] = {
                                **common_attrs,
                                "platform": "select",
                                "options": [x["Value"] for x in enum_values],
                                "optionsNames": [x["Name"] for x in enum_values],
                            }
                            mapped_writeable_keys.add(name)
                    elif data_type == WemDataType.SWITCH:
                        if (
                            isinstance(final_value, str)
                            and final_value.strip().startswith("{")
                        ):
                            pass  # It's a JSON schedule, fallback to sensor
                        elif int(min_val) == 0 and int(max_val) == 1:
                            api_data[device_id][name] = {
                                **common_attrs,
                                "platform": "switch",
                            }
                            mapped_writeable_keys.add(name)
                        else:
                            api_data[device_id][name] = {
                                **common_attrs,
                                "platform": "number",
                                "min_value": min_val,
                                "max_value": max_val,
                                "step": 1,
                            }
                            mapped_writeable_keys.add(name)

        # Process read-only sensors and fallback for unknown writeable datatypes
        for key, sensor in parsed_sensors.items():
            if key not in mapped_writeable_keys:
                if mode == "both" and len(api_data) < 2:
                    param_id = sensor["ParameterID"]
                    if param_id not in scraping_mapper:
                        for scraped_entity, scraped_data in api_data[device_id].items():
                            if not isinstance(scraped_data, dict):
                                continue
                            scraped_entity_id = scraped_data.get("ParameterID", "")
                            if not isinstance(scraped_entity_id, str):
                                continue
                            _, sep, scraped_part = scraped_entity_id.partition("-")
                            if not sep or not scraped_part:
                                continue

                            translated_scraped = translate(
                                language, friendly_name_mapper(scraped_part)
                            )
                            sensor_words = _tokenize(sensor["friendlyName"])
                            scraped_words = _tokenize(translated_scraped)

                            if scraped_words and scraped_words.issubset(sensor_words):
                                scraping_mapper.setdefault(param_id, []).append(
                                    scraped_entity_id
                                )

                        if param_id not in scraping_mapper:
                            scraping_mapper[param_id] = [key]

                    for scraped_entity in scraping_mapper[param_id]:
                        sensor_dict = {
                            "value": sensor.get("value"),
                            "name": api_data[device_id].get(scraped_entity, {}).get("name"),
                            "unit": api_data[device_id].get(scraped_entity, {}).get("unit", sensor.get("unit")),
                            "icon": api_data[device_id].get(scraped_entity, {}).get("icon", icon_mapper[sensor.get("unit")]),
                            "friendlyName": api_data[device_id].get(scraped_entity, {}).get("friendlyName", sensor.get("friendlyName")),
                            "ParameterID": scraped_entity,
                            "platform": "sensor",
                            **freshness,
                        }
                        if scraped_entity in api_data[device_id]:
                            api_data[device_id][scraped_entity].update(sensor_dict)
                        else:
                            api_data[device_id][scraped_entity] = sensor_dict
                else:
                    new_unit = sensor.get("unit")
                    old_unit = api_data[device_id].get(key, {}).get("unit")
                    final_unit = new_unit if new_unit is not None else old_unit
                    
                    api_data[device_id][key] = {
                        "value": sensor["value"],
                        "ParameterID": sensor["ParameterID"],
                        "unit": final_unit,
                        "icon": icon_mapper.get(final_unit, "mdi:flash"),
                        "friendlyName": sensor["friendlyName"],
                        "platform": "sensor",
                        **freshness,
                    }
