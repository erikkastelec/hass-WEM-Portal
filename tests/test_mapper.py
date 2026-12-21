"""Test the WEM Portal data mapper."""

from custom_components.wemportal.const import WemDataType
from custom_components.wemportal.mapper import WemPortalDataMapper, _tokenize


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
    """Test _tokenize lowercases, splits on non-word chars, and keeps German letters."""
    assert _tokenize("Außentemperatur (HK-1)!") == {"außentemperatur", "hk", "1"}
    assert _tokenize("Warmwasser_Push / 2") == {"warmwasser", "push", "2"}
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
