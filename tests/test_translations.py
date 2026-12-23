"""Tests for wemportal translation files."""
from __future__ import annotations

import json
import string
from pathlib import Path
from typing import Any

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers.translation import async_get_translations
from pytest_homeassistant.common import MockConfigEntry

from custom_components.wemportal.config_flow import DATA_SCHEMA
from custom_components.wemportal.const import DOMAIN
from custom_components.wemportal.translations import friendly_name_mapper, translate

INTEGRATION_DIR = Path(__file__).resolve().parent.parent / "custom_components" / DOMAIN
STRINGS_PATH = INTEGRATION_DIR / "strings.json"
TRANSLATIONS_DIR = INTEGRATION_DIR / "translations"


def _translation_files() -> list[Path]:
    return sorted(TRANSLATIONS_DIR.glob("*.json"))


def _all_json_files() -> list[Path]:
    return [STRINGS_PATH, *_translation_files()]


def _load_json(path: Path) -> tuple[str, dict[str, Any]]:
    text = path.read_text(encoding="utf-8")
    data = json.loads(text)
    assert isinstance(data, dict), f"{path} must have a JSON object root"
    return text, data


def _flatten(data: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    items: dict[str, Any] = {}
    for key, value in data.items():
        full_key = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            items.update(_flatten(value, full_key))
        else:
            items[full_key] = value
    return items


def _placeholders(value: str) -> set[str]:
    return {
        field_name
        for _, field_name, _, _ in string.Formatter().parse(value)
        if field_name is not None
    }


def _schema_keys(schema) -> set[str]:
    return {key.schema for key in schema.schema}


@pytest.mark.parametrize("path", _all_json_files(), ids=lambda p: p.name)
def test_translation_json_formatting(path: Path) -> None:
    """Each JSON file is valid UTF-8 with 2-space indent and trailing newline."""
    text, data = _load_json(path)
    assert text.endswith("\n"), f"{path.name} must end with a trailing newline"
    assert json.dumps(data, indent=2, ensure_ascii=False) + "\n" == text


def test_en_matches_strings() -> None:
    """translations/en.json must be identical to strings.json."""
    assert (TRANSLATIONS_DIR / "en.json").read_text(encoding="utf-8") == (
        STRINGS_PATH.read_text(encoding="utf-8")
    )


@pytest.mark.parametrize("path", _translation_files(), ids=lambda p: p.name)
def test_translation_keys_values_and_placeholders(path: Path) -> None:
    """Each translation matches strings.json keys, values, and placeholders."""
    _, strings_data = _load_json(STRINGS_PATH)
    _, translation_data = _load_json(path)

    expected = _flatten(strings_data)
    actual = _flatten(translation_data)

    assert set(actual.keys()) == set(expected.keys())
    for key, expected_value in expected.items():
        actual_value = actual[key]
        assert isinstance(actual_value, str) and actual_value.strip() != "", (
            f"{path.name} key {key!r} must be a non-empty string"
        )
        assert _placeholders(actual_value) == _placeholders(expected_value), (
            f"{path.name} key {key!r} placeholder mismatch"
        )


async def test_config_and_options_flow_fields_translated(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Every field in user, reauth_confirm, and options init forms exists in strings.json."""
    _, strings_data = _load_json(STRINGS_PATH)

    user_data_keys = set(strings_data["config"]["step"]["user"]["data"].keys())
    assert _schema_keys(DATA_SCHEMA) <= user_data_keys

    mock_config_entry.add_to_hass(hass)

    reauth_result = await mock_config_entry.start_reauth_flow(hass)
    reauth_keys = _schema_keys(reauth_result["data_schema"])
    reauth_data_keys = set(
        strings_data["config"]["step"]["reauth_confirm"]["data"].keys()
    )
    assert reauth_keys <= reauth_data_keys

    options_result = await hass.config_entries.options.async_init(
        mock_config_entry.entry_id
    )
    options_keys = _schema_keys(options_result["data_schema"])
    options_data_keys = set(strings_data["options"]["step"]["init"]["data"].keys())
    assert options_keys <= options_data_keys


@pytest.mark.parametrize("lang", ["en", "de"])
async def test_hass_async_get_translations(hass: HomeAssistant, lang: str) -> None:
    """Home Assistant loads config and options translations for en and de."""
    _, translation_data = _load_json(TRANSLATIONS_DIR / f"{lang}.json")

    config_expected = {
        f"component.{DOMAIN}.config.{key}": value
        for key, value in _flatten(translation_data["config"]).items()
    }
    config_translations = await async_get_translations(
        hass, lang, "config", {DOMAIN}
    )
    assert config_translations
    for key, expected_value in config_expected.items():
        assert config_translations.get(key) == expected_value

    options_expected = {
        f"component.{DOMAIN}.options.{key}": value
        for key, value in _flatten(translation_data["options"]).items()
    }
    options_translations = await async_get_translations(
        hass, lang, "options", {DOMAIN}
    )
    assert options_translations
    for key, expected_value in options_expected.items():
        assert options_translations.get(key) == expected_value


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("Modulation", "Modulation"),
        ("Compressor", "Compressor"),
        ("compresso", "Compressor"),
        ("Heizung", "Heating"),
        ("Kühlung", "Cooling"),
        ("Heizprogramm1", "Heating Program 1"),
        ("Anlagenstatus", "System Status"),
        ("Montag", "Montag"),
        ("Month", "Month"),
        ("Months", "Month"),
        ("Kalender", "Kalender"),
        ("Stromtarif", "Stromtarif"),
        ("party_ende", "Party End"),
        ("odu_temp", "Outdoor Unit Temp"),
        ("1_wez", "1st Heat Generator"),
        ("1.wez", "1st Heat Generator"),
        ("2_wez", "2nd Heat Generator"),
        ("2.wez", "2nd Heat Generator"),
        ("Heizkreis", "Heating Circuit"),
        ("Vorlauftemperatur", "Flow Temperature"),
        ("el. leistung", "Electrical Output"),
        ("el.energie", "Electrical Energy"),
        ("normaltemperatur", "Normal Temperature"),
        ("normalbetrieb", "Normalbetrieb"),
        ("partymodus", "Partymodus"),
        ("wärmepumpe_el.energie", "Heat Pumpe Electrical Energy"),
        ("äende", "Äende"),
        ("normalü", "Normalü"),
        ("öparty", "Öparty"),
        ("äel.energie", "Äel. Energy"),
        ("über_ende", "Über End"),
    ],
)
def test_translate_en_boundaries_and_compounds(source: str, expected: str) -> None:
    """Test translate('en', ...) respects word boundaries and longest compound matches."""
    assert translate("en", source) == expected


def test_translate_diesel_and_de_passthrough() -> None:
    """Test 'el.' does not match inside 'diesel.x' and language='de' passes through."""
    assert "Electrical" not in translate("en", "diesel.x")
    assert translate("de", "Heizkreis_Vorlauftemperatur") == "Heizkreis Vorlauftemperatur"
    assert translate("de", "Modulation") == "Modulation"
    assert translate("en", friendly_name_mapper("WW-Push")) == "Hot Water Push"
