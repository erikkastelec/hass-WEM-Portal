"""Test the WEM Portal data mapper."""

import math

import pytest

from custom_components.wemportal.const import WemDataType
from custom_components.wemportal.mapper import (
    WemPortalDataMapper,
    _tokenize,
    sanitize_value,
)


def _make_inputs(
    module_name: str,
    parameters: list[dict],
    values: list[dict],
    *,
    device_id: str = "12345",
    module_index: int = 0,
    module_type: int = 1,
) -> tuple[str, dict, dict]:
    """Build minimal values_json and modules_dict fixtures for process_api_values."""
    modules_dict = {
        device_id: {
            (module_index, module_type): {
                "Name": module_name,
                "parameters": {param["ParameterID"]: param for param in parameters},
            }
        }
    }
    values_json = {
        "Modules": [
            {
                "ModuleIndex": module_index,
                "ModuleType": module_type,
                "Values": values,
            }
        ]
    }
    return device_id, values_json, modules_dict


def test_tokenize() -> None:
    """Test _tokenize casefolds, splits on non-word chars/underscores, and keeps Unicode letters."""
    assert _tokenize("Außentemperatur (HK-1)!") == {"aussentemperatur", "hk", "1"}
    assert _tokenize("Warmwasser_Push / 2") == {"warmwasser", "push", "2"}
    assert _tokenize("Straße") == {"strasse"}
    assert _tokenize("ÄÖÜ") == {"äöü"}
    assert _tokenize("Été") == {"été"}
    assert _tokenize("   ---   ") == set()


def test_api_mode_platforms_and_freshness() -> None:
    """Test api mode maps writeable platforms, JSON fallback, read-only sensor, and freshness."""
    parameters = [
        {
            "ParameterID": "Komfort",
            "IsWriteable": True,
            "DataType": WemDataType.NUMBER_STEP_HALF,
            "MinValue": "10",
            "MaxValue": "30",
        },
        {
            "ParameterID": "Normal",
            "IsWriteable": True,
            "DataType": WemDataType.NUMBER_STEP_ONE,
            "MinValue": 5,
            "MaxValue": 25,
        },
        {
            "ParameterID": "Betriebsart",
            "IsWriteable": True,
            "DataType": WemDataType.SELECT,
            "EnumValues": [
                {"Value": 0, "Name": "Standby"},
                {"Value": 1, "Name": "Auto"},
            ],
        },
        {
            "ParameterID": "WW-Push",
            "IsWriteable": True,
            "DataType": WemDataType.SWITCH,
            "MinValue": 0,
            "MaxValue": 1,
        },
        {
            "ParameterID": "BoostRange",
            "IsWriteable": True,
            "DataType": WemDataType.SWITCH,
            "MinValue": 0,
            "MaxValue": 5,
        },
        {
            "ParameterID": "Schedule",
            "IsWriteable": True,
            "DataType": WemDataType.SWITCH,
        },
        {
            "ParameterID": "ScheduleWhitespace",
            "IsWriteable": True,
            "DataType": WemDataType.SWITCH,
        },
        {
            "ParameterID": "Aussentemperatur",
            "IsWriteable": False,
            "DataType": WemDataType.NUMBER_STEP_HALF,
        },
    ]
    values = [
        {"ParameterID": "Komfort", "NumericValue": 21.5, "Unit": "°C"},
        {"ParameterID": "Normal", "NumericValue": 20, "Unit": "°C"},
        {"ParameterID": "Betriebsart", "StringValue": "1", "Unit": None},
        {"ParameterID": "WW-Push", "StringValue": "Ein", "Unit": None},
        {"ParameterID": "BoostRange", "NumericValue": 3, "Unit": None},
        {"ParameterID": "Schedule", "StringValue": '{"mon": []}', "Unit": None},
        {
            "ParameterID": "ScheduleWhitespace",
            "StringValue": '  {"mon": []}',
            "Unit": None,
        },
        {"ParameterID": "Aussentemperatur", "NumericValue": 8.4, "Unit": "°C"},
    ]

    device_id, values_json, modules_dict = _make_inputs(
        "Heizkreis", parameters, values
    )
    api_data: dict = {device_id: {}}
    freshness = {"updated_at": 1.0, "stale_after": 900}

    WemPortalDataMapper.process_api_values(
        device_id=device_id,
        values_json=values_json,
        modules_dict=modules_dict,
        language="en",
        scraping_mapper={},
        mode="api",
        api_data=api_data,
        freshness=freshness,
    )

    device_data = api_data[device_id]

    num_half = device_data["Heizkreis-Komfort"]
    assert num_half["platform"] == "number"
    assert num_half["step"] == 0.5
    assert num_half["min_value"] == 10.0
    assert num_half["max_value"] == 30.0
    assert num_half["value"] == 21.5
    assert num_half["icon"] == "mdi:thermometer"

    num_one = device_data["Heizkreis-Normal"]
    assert num_one["platform"] == "number"
    assert num_one["step"] == 1
    assert num_one["min_value"] == 5.0
    assert num_one["max_value"] == 25.0
    assert num_one["value"] == 20

    select = device_data["Heizkreis-Betriebsart"]
    assert select["platform"] == "select"
    assert select["options"] == [0, 1]
    assert select["optionsNames"] == ["Standby", "Auto"]
    assert select["value"] == 1.0

    switch = device_data["Heizkreis-WW-Push"]
    assert switch["platform"] == "switch"
    assert switch["value"] == 1.0

    switch_as_number = device_data["Heizkreis-BoostRange"]
    assert switch_as_number["platform"] == "number"
    assert switch_as_number["min_value"] == 0.0
    assert switch_as_number["max_value"] == 5.0
    assert switch_as_number["step"] == 1
    assert switch_as_number["value"] == 3

    schedule = device_data["Heizkreis-Schedule"]
    assert schedule["platform"] == "sensor"
    assert schedule["value"] == '{"mon": []}'

    schedule_ws = device_data["Heizkreis-ScheduleWhitespace"]
    assert schedule_ws["platform"] == "sensor"
    assert schedule_ws["value"] == '  {"mon": []}'

    readonly = device_data["Heizkreis-Aussentemperatur"]
    assert readonly["platform"] == "sensor"
    assert readonly["value"] == 8.4
    assert readonly["unit"] == "°C"
    assert readonly["icon"] == "mdi:thermometer"

    for entry in device_data.values():
        assert entry["updated_at"] == 1.0
        assert entry["stale_after"] == 900


def test_api_mode_preserves_old_unit_when_new_unit_is_none() -> None:
    """Test api mode keeps existing unit when the new reading reports unit=None."""
    parameters = [
        {
            "ParameterID": "Aussentemperatur",
            "IsWriteable": False,
            "DataType": WemDataType.NUMBER_STEP_HALF,
        }
    ]
    values = [{"ParameterID": "Aussentemperatur", "NumericValue": 12.0, "Unit": None}]
    device_id, values_json, modules_dict = _make_inputs(
        "Heizkreis", parameters, values
    )
    api_data: dict = {
        device_id: {
            "Heizkreis-Aussentemperatur": {
                "unit": "°C",
                "value": 11.0,
                "platform": "sensor",
            }
        }
    }

    WemPortalDataMapper.process_api_values(
        device_id=device_id,
        values_json=values_json,
        modules_dict=modules_dict,
        language="en",
        scraping_mapper={},
        mode="api",
        api_data=api_data,
    )

    sensor = api_data[device_id]["Heizkreis-Aussentemperatur"]
    assert sensor["value"] == 12.0
    assert sensor["unit"] == "°C"
    assert sensor["icon"] == "mdi:thermometer"


def test_both_mode_matches_normal_and_hyphenated_and_skips_invalid() -> None:
    """Test both mode matches normal and hyphenated params and skips malformed entries."""
    parameters = [
        {"ParameterID": "Vorlauftemperatur", "IsWriteable": False},
        {"ParameterID": "WW-Push", "IsWriteable": False},
    ]
    values = [
        {"ParameterID": "Vorlauftemperatur", "NumericValue": 45.0, "Unit": "°C"},
        {"ParameterID": "WW-Push", "StringValue": "Aus", "Unit": None},
    ]
    device_id, values_json, modules_dict = _make_inputs(
        "Warmwasser", parameters, values
    )
    api_data: dict = {
        device_id: {
            "ConnectionStatus": {"ParameterID": "ConnectionStatus", "value": "ok"},
            "NonStringId": {"ParameterID": 123, "value": "bad"},
            "TrailingDash": {"ParameterID": "header-", "value": "bad"},
            "NotADict": "ignore-me",
            "header-Vorlauftemperatur": {
                "ParameterID": "header-Vorlauftemperatur",
                "friendlyName": "Flow temp",
                "unit": "°C",
                "icon": "mdi:thermometer",
                "value": 40.0,
            },
            "header-WW-Push": {
                "ParameterID": "header-WW-Push",
                "friendlyName": "Hot water push",
                "unit": None,
                "icon": "mdi:flash",
                "value": 1.0,
            },
        }
    }
    scraping_mapper: dict = {}

    WemPortalDataMapper.process_api_values(
        device_id=device_id,
        values_json=values_json,
        modules_dict=modules_dict,
        language="en",
        scraping_mapper=scraping_mapper,
        mode="both",
        api_data=api_data,
        freshness={"updated_at": 2.0, "stale_after": 900},
    )

    assert scraping_mapper == {
        "Vorlauftemperatur": ["header-Vorlauftemperatur"],
        "WW-Push": ["header-WW-Push"],
    }
    assert api_data[device_id]["header-Vorlauftemperatur"]["value"] == 45.0
    assert api_data[device_id]["header-Vorlauftemperatur"]["platform"] == "sensor"
    assert api_data[device_id]["header-Vorlauftemperatur"]["updated_at"] == 2.0
    assert api_data[device_id]["header-WW-Push"]["value"] == 0.0
    assert api_data[device_id]["header-WW-Push"]["platform"] == "sensor"
    assert api_data[device_id]["header-WW-Push"]["updated_at"] == 2.0
    # Unmatched malformed entries remain untouched and did not raise.
    assert api_data[device_id]["ConnectionStatus"]["value"] == "ok"
    assert api_data[device_id]["NonStringId"]["value"] == "bad"
    assert api_data[device_id]["TrailingDash"]["value"] == "bad"


def test_both_mode_skips_scraping_match_for_multiple_devices() -> None:
    """Test both mode skips scraping matching when api_data has 2 or more devices."""
    parameters = [{"ParameterID": "Vorlauftemperatur", "IsWriteable": False}]
    values = [{"ParameterID": "Vorlauftemperatur", "NumericValue": 50.0, "Unit": "°C"}]
    device_id, values_json, modules_dict = _make_inputs(
        "Heizkreis", parameters, values, device_id="dev1"
    )
    api_data: dict = {
        "dev1": {
            "header-Vorlauftemperatur": {
                "ParameterID": "header-Vorlauftemperatur",
                "value": 40.0,
            }
        },
        "dev2": {},
    }
    scraping_mapper: dict = {}

    WemPortalDataMapper.process_api_values(
        device_id=device_id,
        values_json=values_json,
        modules_dict=modules_dict,
        language="en",
        scraping_mapper=scraping_mapper,
        mode="both",
        api_data=api_data,
    )

    assert scraping_mapper == {}
    assert api_data["dev1"]["header-Vorlauftemperatur"]["value"] == 40.0
    assert api_data["dev1"]["Heizkreis-Vorlauftemperatur"]["value"] == 50.0
    assert api_data["dev1"]["Heizkreis-Vorlauftemperatur"]["platform"] == "sensor"


def test_both_mode_second_poll_uses_scraping_mapper_cache() -> None:
    """Test both mode updates cached scraped entities on second poll without re-scanning."""
    parameters = [{"ParameterID": "Vorlauftemperatur", "IsWriteable": False}]
    device_id, values_json_poll1, modules_dict = _make_inputs(
        "Heizkreis",
        parameters,
        [{"ParameterID": "Vorlauftemperatur", "NumericValue": 42.0, "Unit": "°C"}],
    )
    api_data: dict = {
        device_id: {
            "heizkreis-vorlauftemperatur": {
                "ParameterID": "heizkreis-vorlauftemperatur",
                "friendlyName": "Heizkreis - Vorlauftemperatur",
                "unit": "°C",
                "icon": "mdi:thermometer",
                "value": 40.0,
            }
        }
    }
    scraping_mapper: dict = {}

    WemPortalDataMapper.process_api_values(
        device_id=device_id,
        values_json=values_json_poll1,
        modules_dict=modules_dict,
        language="de",
        scraping_mapper=scraping_mapper,
        mode="both",
        api_data=api_data,
        freshness={"updated_at": 1.0, "stale_after": 900},
    )
    assert scraping_mapper == {"Vorlauftemperatur": ["heizkreis-vorlauftemperatur"]}
    assert api_data[device_id]["heizkreis-vorlauftemperatur"]["value"] == 42.0

    # Add a second scraped entry that would match if process_api_values re-scanned.
    api_data[device_id]["extra-vorlauftemperatur"] = {
        "ParameterID": "extra-vorlauftemperatur",
        "friendlyName": "Extra - Vorlauftemperatur",
        "unit": "°C",
        "icon": "mdi:thermometer",
        "value": 10.0,
    }
    _, values_json_poll2, _ = _make_inputs(
        "Heizkreis",
        parameters,
        [{"ParameterID": "Vorlauftemperatur", "NumericValue": 47.5, "Unit": "°C"}],
    )

    WemPortalDataMapper.process_api_values(
        device_id=device_id,
        values_json=values_json_poll2,
        modules_dict=modules_dict,
        language="de",
        scraping_mapper=scraping_mapper,
        mode="both",
        api_data=api_data,
        freshness={"updated_at": 2.0, "stale_after": 900},
    )

    assert scraping_mapper == {"Vorlauftemperatur": ["heizkreis-vorlauftemperatur"]}
    assert api_data[device_id]["heizkreis-vorlauftemperatur"]["value"] == 47.5
    assert api_data[device_id]["heizkreis-vorlauftemperatur"]["updated_at"] == 2.0
    assert api_data[device_id]["extra-vorlauftemperatur"]["value"] == 10.0
    assert "updated_at" not in api_data[device_id]["extra-vorlauftemperatur"]


def test_both_mode_unmatched_sensor_fallback_and_punctuation_suffix() -> None:
    """Test both mode falls back to [key] when unmatched and ignores punctuation-only suffixes."""
    parameters = [{"ParameterID": "Vorlauftemperatur", "IsWriteable": False}]
    values = [{"ParameterID": "Vorlauftemperatur", "NumericValue": 38.0, "Unit": "°C"}]
    device_id, values_json, modules_dict = _make_inputs(
        "Heizkreis", parameters, values
    )
    api_data: dict = {
        device_id: {
            "PunctuationOnly": {"ParameterID": "header----", "value": "untouched"},
            "anlage-druck": {"ParameterID": "anlage-druck", "value": 1.8},
        }
    }
    scraping_mapper: dict = {}

    WemPortalDataMapper.process_api_values(
        device_id=device_id,
        values_json=values_json,
        modules_dict=modules_dict,
        language="de",
        scraping_mapper=scraping_mapper,
        mode="both",
        api_data=api_data,
        freshness={"updated_at": 3.0, "stale_after": 900},
    )

    assert scraping_mapper == {"Vorlauftemperatur": ["Heizkreis-Vorlauftemperatur"]}
    fallback = api_data[device_id]["Heizkreis-Vorlauftemperatur"]
    assert fallback["platform"] == "sensor"
    assert fallback["value"] == 38.0
    assert fallback["unit"] == "°C"
    assert fallback["icon"] == "mdi:thermometer"
    assert fallback["ParameterID"] == "Heizkreis-Vorlauftemperatur"
    assert fallback["updated_at"] == 3.0
    assert api_data[device_id]["PunctuationOnly"]["value"] == "untouched"


def test_both_mode_casefolded_scraped_ids_german_language() -> None:
    """Test both mode matches realistic casefolded scraped IDs with language='de'."""
    parameters = [
        {"ParameterID": "Außentemperatur", "IsWriteable": False},
        {"ParameterID": "WW-Push", "IsWriteable": False},
        {"ParameterID": "Leistung", "IsWriteable": False},
    ]
    values = [
        {"ParameterID": "Außentemperatur", "NumericValue": 6.5, "Unit": "°C"},
        {"ParameterID": "WW-Push", "StringValue": "Ein", "Unit": None},
        {"ParameterID": "Leistung", "NumericValue": 55.0, "Unit": "%"},
    ]
    device_id, values_json, modules_dict = _make_inputs(
        "Wärmeerzeuger", parameters, values
    )
    api_data: dict = {
        device_id: {
            "anlage-aussentemperatur": {
                "ParameterID": "anlage-aussentemperatur",
                "friendlyName": "Anlage - Außentemperatur",
                "unit": "°C",
                "icon": "mdi:thermometer",
                "value": 5.0,
            },
            "warmwasser-ww-push": {
                "ParameterID": "warmwasser-ww-push",
                "friendlyName": "Warmwasser - WW-Push",
                "unit": None,
                "icon": "mdi:flash",
                "value": 0.0,
            },
            "wärmeerzeuger-leistung": {
                "ParameterID": "wärmeerzeuger-leistung",
                "friendlyName": "Wärmeerzeuger - Leistung",
                "unit": "%",
                "icon": "mdi:flash",
                "value": 40.0,
            },
        }
    }
    scraping_mapper: dict = {}

    WemPortalDataMapper.process_api_values(
        device_id=device_id,
        values_json=values_json,
        modules_dict=modules_dict,
        language="de",
        scraping_mapper=scraping_mapper,
        mode="both",
        api_data=api_data,
        freshness={"updated_at": 4.0, "stale_after": 900},
    )

    assert scraping_mapper == {
        "Außentemperatur": ["anlage-aussentemperatur"],
        "WW-Push": ["warmwasser-ww-push"],
        "Leistung": ["wärmeerzeuger-leistung"],
    }
    assert api_data[device_id]["anlage-aussentemperatur"]["value"] == 6.5
    assert api_data[device_id]["warmwasser-ww-push"]["value"] == 1.0
    assert api_data[device_id]["wärmeerzeuger-leistung"]["value"] == 55.0


def test_sanitize_value_hardened() -> None:
    """Test sanitize_value handles None, bools, German decimals, sentinels, and non-finite floats."""
    assert sanitize_value(None) is None
    assert sanitize_value(True) is True
    assert sanitize_value(False) is False
    assert sanitize_value("21,5") == 21.5
    assert sanitize_value(" 19,25 ") == 19.25
    assert sanitize_value("NaN") == "NaN"
    assert sanitize_value("inf") == "inf"
    assert sanitize_value("-inf") == "-inf"
    assert sanitize_value("Label ist null ") == 0.0
    assert sanitize_value("off") == 0.0
    assert sanitize_value("Aus") == 0.0
    assert sanitize_value("--") == 0.0
    assert sanitize_value("Ein") == 1.0
    assert sanitize_value(42) == 42.0
    inf = float("inf")
    assert sanitize_value(inf) == inf
    nan = float("nan")
    assert math.isnan(sanitize_value(nan))
    huge = 10**400
    assert sanitize_value(huge) == huge


def test_process_api_values_null_safety_and_empty_enum_select() -> None:
    """Test process_api_values safely handles null/missing JSON fields and empty-enum SELECT."""
    device_id = "12345"

    # Modules: null and non-dict values_json
    api_data: dict = {}
    WemPortalDataMapper.process_api_values(
        device_id=device_id,
        values_json={"Modules": None},
        modules_dict=None,
        language="en",
        scraping_mapper={},
        mode="api",
        api_data=api_data,
    )
    assert api_data == {device_id: {}}

    WemPortalDataMapper.process_api_values(
        device_id=device_id,
        values_json=None,  # type: ignore[arg-type]
        modules_dict={},
        language="en",
        scraping_mapper={},
        mode="api",
        api_data=api_data,
    )
    assert api_data == {device_id: {}}

    # Module missing "parameters" key, Values: null, malformed entries
    modules_dict = {
        device_id: {
            (0, 1): {"Name": "NoParams"},
            (1, 1): {
                "Name": "Heizkreis",
                "parameters": {
                    "EmptySelect": {
                        "ParameterID": "EmptySelect",
                        "IsWriteable": True,
                        "DataType": WemDataType.SELECT,
                        "EnumValues": [],
                    },
                    "NullSelect": {
                        "ParameterID": "NullSelect",
                        "IsWriteable": True,
                        "DataType": WemDataType.SELECT,
                        "EnumValues": None,
                    },
                    "NullString": {
                        "ParameterID": "NullString",
                        "IsWriteable": True,
                        "DataType": WemDataType.SELECT,
                        "EnumValues": [
                            "bad-entry",
                            {"Value": 0},
                            {"Value": 1, "Name": "On"},
                        ],
                    },
                },
            },
        }
    }
    values_json = {
        "Modules": [
            "not-a-dict",
            {"ModuleIndex": 0},
            {"ModuleIndex": [], "ModuleType": 1, "Values": []},
            {"ModuleIndex": 1, "ModuleType": {}, "Values": []},
            {"ModuleIndex": True, "ModuleType": 1, "Values": []},
            {"ModuleIndex": 0, "ModuleType": 1, "Values": None},
            {
                "ModuleIndex": 0,
                "ModuleType": 1,
                "Values": [{"ParameterID": "Anything", "NumericValue": 1}],
            },
            {
                "ModuleIndex": 1,
                "ModuleType": 1,
                "Values": [
                    "bad-value",
                    {"NumericValue": 5},
                    {"ParameterID": {}, "NumericValue": 5},
                    {"ParameterID": True, "NumericValue": 5},
                    {"ParameterID": "EmptySelect", "StringValue": "1", "Unit": None},
                    {"ParameterID": "NullSelect", "StringValue": None, "Unit": None},
                    {"ParameterID": "NullString", "StringValue": None, "Unit": None},
                ],
            },
        ]
    }

    WemPortalDataMapper.process_api_values(
        device_id=device_id,
        values_json=values_json,
        modules_dict=modules_dict,
        language="en",
        scraping_mapper={},
        mode="api",
        api_data=api_data,
        freshness={"updated_at": 10.0, "stale_after": 900},
    )

    device_data = api_data[device_id]
    assert device_data["Heizkreis-EmptySelect"]["platform"] == "sensor"
    assert device_data["Heizkreis-EmptySelect"]["value"] == 1.0
    assert device_data["Heizkreis-NullSelect"]["platform"] == "sensor"
    assert device_data["Heizkreis-NullSelect"]["value"] == ""
    assert device_data["Heizkreis-NullString"]["platform"] == "select"
    assert device_data["Heizkreis-NullString"]["options"] == [1]
    assert device_data["Heizkreis-NullString"]["optionsNames"] == ["On"]
    assert device_data["Heizkreis-NullString"]["value"] == ""


@pytest.mark.parametrize("mode", ["api", "both"])
def test_writeable_fallback_sensors_refresh_on_poll_2(mode: str) -> None:
    """Test JSON schedule and unknown writeable DataType update value and updated_at on Poll 2."""
    parameters = [
        {
            "ParameterID": "Schedule",
            "IsWriteable": True,
            "DataType": WemDataType.SWITCH,
        },
        {
            "ParameterID": "UnknownWriteable",
            "IsWriteable": True,
            "DataType": 99,
        },
        {
            "ParameterID": "NonStrEnumSelect",
            "IsWriteable": True,
            "DataType": WemDataType.SELECT,
            "EnumValues": [
                {"Value": 0, "Name": None},
                {"Value": 1, "Name": 123},
            ],
        },
    ]
    device_id, values_poll1, modules_dict = _make_inputs(
        "Heizkreis",
        parameters,
        [
            {"ParameterID": "Schedule", "StringValue": '{"mon": []}', "Unit": None},
            {"ParameterID": "UnknownWriteable", "NumericValue": 1, "Unit": None},
            {"ParameterID": "NonStrEnumSelect", "StringValue": "0", "Unit": None},
        ],
    )
    _, values_poll2, _ = _make_inputs(
        "Heizkreis",
        parameters,
        [
            {
                "ParameterID": "Schedule",
                "StringValue": '{"mon": [{"start": 6}]}',
                "Unit": None,
            },
            {"ParameterID": "UnknownWriteable", "NumericValue": 2, "Unit": None},
            {"ParameterID": "NonStrEnumSelect", "StringValue": "1", "Unit": None},
        ],
    )
    api_data: dict = {device_id: {}}
    scraping_mapper: dict = {}

    WemPortalDataMapper.process_api_values(
        device_id=device_id,
        values_json=values_poll1,
        modules_dict=modules_dict,
        language="en",
        scraping_mapper=scraping_mapper,
        mode=mode,
        api_data=api_data,
        freshness={"updated_at": 1.0, "stale_after": 900},
    )
    assert api_data[device_id]["Heizkreis-Schedule"]["platform"] == "sensor"
    assert api_data[device_id]["Heizkreis-Schedule"]["value"] == '{"mon": []}'
    assert api_data[device_id]["Heizkreis-Schedule"]["updated_at"] == 1.0
    assert api_data[device_id]["Heizkreis-UnknownWriteable"]["platform"] == "sensor"
    assert api_data[device_id]["Heizkreis-UnknownWriteable"]["value"] == 1
    assert api_data[device_id]["Heizkreis-UnknownWriteable"]["updated_at"] == 1.0
    assert api_data[device_id]["Heizkreis-NonStrEnumSelect"]["platform"] == "sensor"
    assert api_data[device_id]["Heizkreis-NonStrEnumSelect"]["value"] == 0.0
    assert api_data[device_id]["Heizkreis-NonStrEnumSelect"]["updated_at"] == 1.0

    WemPortalDataMapper.process_api_values(
        device_id=device_id,
        values_json=values_poll2,
        modules_dict=modules_dict,
        language="en",
        scraping_mapper=scraping_mapper,
        mode=mode,
        api_data=api_data,
        freshness={"updated_at": 2.0, "stale_after": 900},
    )
    assert api_data[device_id]["Heizkreis-Schedule"]["value"] == '{"mon": [{"start": 6}]}'
    assert api_data[device_id]["Heizkreis-Schedule"]["updated_at"] == 2.0
    assert api_data[device_id]["Heizkreis-UnknownWriteable"]["value"] == 2
    assert api_data[device_id]["Heizkreis-UnknownWriteable"]["updated_at"] == 2.0
    assert api_data[device_id]["Heizkreis-NonStrEnumSelect"]["value"] == 1.0
    assert api_data[device_id]["Heizkreis-NonStrEnumSelect"]["updated_at"] == 2.0


def test_program_datatype_does_not_overwrite_circuit_times_schedule() -> None:
    """Test WemDataType.PROGRAM in values_json does not overwrite existing schedule data."""
    parameters = [
        {
            "ParameterID": "Heizprogramm1",
            "IsWriteable": True,
            "DataType": WemDataType.PROGRAM,
        },
        {
            "ParameterID": "Aussentemperatur",
            "IsWriteable": False,
            "DataType": WemDataType.NUMBER_STEP_HALF,
        },
    ]
    values = [
        {"ParameterID": "Heizprogramm1", "StringValue": "overwrite-me", "Unit": None},
        {"ParameterID": "Aussentemperatur", "NumericValue": 9.5, "Unit": "°C"},
    ]
    device_id, values_json, modules_dict = _make_inputs(
        "Heizkreis", parameters, values
    )
    existing_schedule = {
        "friendlyName": "Heizkreis Heating Program 1",
        "ParameterID": "Heizprogramm1",
        "platform": "sensor",
        "value": "Active",
        "CircuitTimesDay": [{"Day": "Mon", "Intervals": []}],
        "PossibleValues": ["Active", "Standby"],
        "updated_at": 100.0,
    }
    api_data: dict = {
        device_id: {
            "Heizkreis-Heizprogramm1": dict(existing_schedule),
        }
    }

    WemPortalDataMapper.process_api_values(
        device_id=device_id,
        values_json=values_json,
        modules_dict=modules_dict,
        language="en",
        scraping_mapper={},
        mode="api",
        api_data=api_data,
        freshness={"updated_at": 200.0, "stale_after": 900},
    )

    assert api_data[device_id]["Heizkreis-Heizprogramm1"] == existing_schedule
    assert api_data[device_id]["Heizkreis-Aussentemperatur"]["value"] == 9.5
