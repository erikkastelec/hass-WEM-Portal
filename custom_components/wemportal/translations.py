"""Translations for WEM Portal."""

import re

_FRIENDLY_NAME_DICT: dict[str, str] = {
    "pp_beginn": "party_beginn",
    "pp_ende": "party_ende",
    "pp_funktion": "party_funktion",
    "pp_raumsoll": "party_raumsoll",
    "aktraumsoll": "raumsolltemperatur",
    "u_beginn": "urlaub_beginn",
    "u_ende": "urlaub_ende",
    "u_funktion": "urlaub_funktion",
    "u_raumsoll": "urlaub_raumsoll",
    "ww-push": "warmwasser_push",
    "ww-program": "warmwasser_programm",
    "ww-programm": "warmwasser_programm",
    "aktwwsoll": "warmwassersolltemperatur",
    "leistung": "wärmeleistung",
    "absenk": "absenktemperatur",
    "absenkww": "absenk_warmwasser_temperatur",
    "normalww": "normal_warmwasser_temperatur",
    "komfort": "komforttemperatur",
    "normal": "normaltemperatur",
}

_VOCAB: dict[str, dict[str, str]] = {
    "en": {
        "betriebsart": "operating mode",
        "wärmeerzeuger": "heat generator",
        "heizkreis": "heating circuit",
        "warmwasser": "hot water",
        "außentemperatur": "outside temperature",
        "aussentemperatur": "outside temperature",
        "raumtemperatur": "room temperature",
        "vorlauftemperatur": "flow temperature",
        "warmwassertemperatur": "hot water temperature",
        "kollektortemperatur": "collector temperature",
        "anlagendruck": "system pressure",
        "wärmeleistung": "heat output",
        "raumsolltemperatur": "room setpoint temperature",
        "warmwassersolltemperatur": "hot water setpoint temperature",
        "temperatur": "temperature",
        "vorlauf": "flow",
        "rücklauf": "return",
        "raum": "room",
        "außen": "outside",
        "aussen": "outside",
        "anlagen": "system",
        "anlage": "system",
        "kollektor": "collector",
        "betriebs": "operating",
        "wärme": "heat",
        "1_wez": "1st heat generator",
        "1.wez": "1st heat generator",
        "2_wez": "2nd heat generator",
        "2.wez": "2nd heat generator",
        "wez": "heat generator",
        "erzeuger": "generator",
        "druck": "pressure",
        "leistung": "output",
        "soll": "setpoint",
        "absenk": "reduced",
        "normal": "normal",
        "komfort": "comfort",
        "party": "party",
        "urlaub": "holiday",
        "funktion": "function",
        "beginn": "begin",
        "ende": "end",
        "push": "push",
        "programm": "program",
        "program": "program",
        "gesamt": "total",
        "energie": "energy",
        "el.": "electrical",
        "kühlung": "cooling",
        "heizung": "heating",
        "kühlen": "cooling",
        "heizen": "heating",
        "kühl": "cooling",
        "heiz": "heating",
        "wasser": "water",
        "consuption": "consumption",
        "compresso": "compressor",
        "mont": "month",
        "months": "month",
        "switching_e2": "switchings e2",
        "oat": "outside air temperature",
        "ctt": "compressor discharge temperature",
        "ict": "indoor coil temperature",
        "irt": "indoor return temperature",
        "omt": "outdoor middle temperature",
        "lwt": "leaving water temperature",
        "odu": "outdoor unit",
        "wwp sg": "wwp sg",
        "wwp em hk": "wwp em hk",
        "r130": "r130",
    }
}

_WORD_BOUNDARY_KEYS: frozenset[str] = frozenset(
    {
        # Acronyms & codes
        "odu",
        "oat",
        "ctt",
        "ict",
        "irt",
        "omt",
        "lwt",
        "wez",
        "wwp sg",
        "wwp em hk",
        "r130",
        # Typo fixes
        "compresso",
        "consuption",
        "mont",
        "months",
        # Short standalone words prone to substring corruption
        "ende",
        "push",
        "program",
        "normal",
        "party",
    }
)
_LEFT_BOUNDARY_KEYS: frozenset[str] = frozenset({"el."})


def _compile_vocab_pattern(vocab: dict[str, str]) -> re.Pattern[str]:
    parts: list[str] = []
    for key in sorted(vocab, key=len, reverse=True):
        escaped = re.escape(key)
        if key in _WORD_BOUNDARY_KEYS:
            parts.append(rf"(?<![^\W_]){escaped}(?![^\W_])")
        elif key in _LEFT_BOUNDARY_KEYS:
            parts.append(rf"(?<![^\W_]){escaped}")
        else:
            parts.append(escaped)
    return re.compile("|".join(parts))


_COMPILED_PATTERNS: dict[str, re.Pattern[str]] = {
    lang: _compile_vocab_pattern(entries) for lang, entries in _VOCAB.items()
}


def friendly_name_mapper(value: str) -> str:
    key = value.casefold()
    return _FRIENDLY_NAME_DICT.get(key, key)


def translate(language: str, value: str) -> str:
    out = value.lower()

    pattern = _COMPILED_PATTERNS.get(language)
    if pattern is not None:
        vocab = _VOCAB[language]
        out = pattern.sub(lambda match: f" {vocab[match.group(0)]} ", out)

    out = out.replace("_", " ")
    # Clean up extra spaces caused by multiple replacements
    out = " ".join(out.split()).title()
    out = out.replace("1St ", "1st ").replace("2Nd ", "2nd ")

    return out
