"""Test the WEM Portal scraper."""
from collections.abc import Generator
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from curl_cffi.requests import RequestsError
from pytest_homeassistant.common import load_fixture

from custom_components.wemportal.const import WEB_LOGIN_URL, WEB_MAIN_URL
from custom_components.wemportal.exceptions import AuthError, WemPortalError
from custom_components.wemportal.scraper import WemPortalScraper, _parse_value

LOGIN_PAGE = (
    "<html><body><form>"
    '<input type="hidden" id="__VIEWSTATE" value="state"/>'
    '<input type="hidden" id="__EVENTVALIDATION" value="validation"/>'
    '<input name="ctl00$content$tbxUserName"/>'
    "</form></body></html>"
)


def _response(
    status_code: int = 200, text: str = "<html></html>", url: str = WEB_MAIN_URL
) -> SimpleNamespace:
    """Return a response like the ones of curl_cffi."""
    return SimpleNamespace(status_code=status_code, text=text, url=url)


LOGIN_FORM = _response(text=LOGIN_PAGE, url=WEB_LOGIN_URL)
ACCEPTED = _response()


@pytest.fixture
def mock_session() -> Generator[MagicMock]:
    """Return a session that serves the login page and accepts the login."""
    with patch(
        "custom_components.wemportal.scraper.requests.AsyncSession"
    ) as mock_session_class:
        session = mock_session_class.return_value.__aenter__.return_value
        session.get = AsyncMock(return_value=LOGIN_FORM)
        session.post = AsyncMock(return_value=ACCEPTED)
        yield session


async def test_login(mock_session: MagicMock) -> None:
    """Test a login that leaves the login page succeeds."""
    await WemPortalScraper("user", "pass").login()

    login_data = mock_session.post.call_args.kwargs["data"]
    assert login_data["__VIEWSTATE"] == "state"
    assert login_data["__EVENTVALIDATION"] == "validation"
    assert login_data["ctl00$content$tbxUserName"] == "user"


async def test_login_rejected(mock_session: MagicMock) -> None:
    """Test the login form shown again means the credentials are wrong."""
    mock_session.post.return_value = LOGIN_FORM

    with pytest.raises(AuthError):
        await WemPortalScraper("user", "pass").login()


@pytest.mark.parametrize(
    ("get_result", "post_result"),
    [
        pytest.param(RequestsError("timeout"), ACCEPTED, id="login_page_unreachable"),
        pytest.param(_response(503), ACCEPTED, id="login_page_error"),
        pytest.param(_response(text="<html></html>"), ACCEPTED, id="login_page_without_form"),
        pytest.param(LOGIN_FORM, RequestsError("timeout"), id="login_post_unreachable"),
        pytest.param(LOGIN_FORM, _response(403), id="login_post_forbidden"),
        pytest.param(
            LOGIN_FORM,
            _response(url=f"{WEB_LOGIN_URL}?AspxAutoDetectCookieSupport=1"),
            id="cookies_not_detected",
        ),
        pytest.param(LOGIN_FORM, _response(url=WEB_LOGIN_URL), id="unexpected_login_page"),
    ],
)
async def test_login_failure_is_not_auth_error(
    mock_session: MagicMock,
    get_result: SimpleNamespace | Exception,
    post_result: SimpleNamespace | Exception,
) -> None:
    """Test failures that aren't a rejected login raise an error that is retried."""
    mock_session.get.side_effect = [get_result]
    mock_session.post.side_effect = [post_result]

    with pytest.raises(WemPortalError) as exc_info:
        await WemPortalScraper("user", "pass").login()

    # AuthError is a WemPortalError too, but it would stop the polling
    assert exc_info.type is WemPortalError


async def test_scrape_expert_page_flow(mock_session: MagicMock) -> None:
    """Test scraping logs in, posts extracted tokens for the Expert tab, and parses values."""
    main_page = _response(
        text=(
            "<html><body><form>"
            '<input type="hidden" id="__VIEWSTATE" value="main-state"/>'
            '<input type="hidden" id="__EVENTVALIDATION" value="main-validation"/>'
            '<input type="hidden" id="__ECNPAGEVIEWSTATE" value="main-pageview"/>'
            "</form></body></html>"
        )
    )
    expert_page = _response(text=load_fixture("expert_page.html"))
    mock_session.get.side_effect = [LOGIN_FORM, main_page]
    mock_session.post.side_effect = [ACCEPTED, expert_page]

    with patch("custom_components.wemportal.scraper.asyncio.sleep"):
        result = await WemPortalScraper("user", "pass").scrape()

    expert_call = mock_session.post.call_args_list[1]
    assert expert_call.args[0] == WEB_MAIN_URL
    expert_data = expert_call.kwargs["data"]
    assert expert_data["__VIEWSTATE"] == "main-state"
    assert expert_data["__EVENTVALIDATION"] == "main-validation"
    assert expert_data["__ECNPAGEVIEWSTATE"] == "main-pageview"
    assert expert_data["__EVENTTARGET"] == "ctl00$SubMenuControl1$subMenu"
    assert expert_data["__EVENTARGUMENT"] == "3"

    parsed = {
        entry["friendlyName"]: (entry["value"], entry["unit"])
        for entry in result.values()
    }
    assert parsed["System - Außentemperatur"] == (12.5, "°C")
    assert parsed["System - Betriebsart"] == ("Automatik", None)


async def test_scrape_expert_page_missing_viewstate(mock_session: MagicMock) -> None:
    """Test a main page missing __VIEWSTATE raises WemPortalError, not AuthError."""
    main_page = _response(
        text=(
            "<html><body><form>"
            '<input type="hidden" id="__EVENTVALIDATION" value="main-validation"/>'
            "</form></body></html>"
        )
    )
    mock_session.get.side_effect = [LOGIN_FORM, main_page]
    mock_session.post.side_effect = [ACCEPTED]

    with patch("custom_components.wemportal.scraper.asyncio.sleep"):
        with pytest.raises(WemPortalError) as exc_info:
            await WemPortalScraper("user", "pass").scrape()

    assert exc_info.type is WemPortalError


@pytest.fixture(scope="module")
def parsed_values() -> dict[str, tuple[float | str | None, str | None]]:
    """Return the parsed expert page as (value, unit) by friendly name."""
    output = WemPortalScraper("test", "test").parse_expert_page(
        load_fixture("expert_page.html")
    )
    return {
        entity["friendlyName"]: (entity["value"], entity["unit"])
        for entity in output.values()
    }


@pytest.mark.parametrize(
    ("friendly_name", "value", "unit"),
    [
        pytest.param("System - Außentemperatur", 12.5, "°C", id="number_with_unit"),
        pytest.param(
            "System - Außentemperatur Rücksetzen", "Nein", None, id="text_no_unit"
        ),
        pytest.param("System - Kollektortemperatur", None, "°C", id="placeholder"),
        pytest.param("System - Raumtemperatur", 0.0, "°C", id="off_is_numeric"),
        pytest.param("System - Betriebsart", "Automatik", None, id="text"),
        pytest.param(
            "Heizkreis - Heizkreis E - Vorlauftemperatur Aktuell Hzk0",
            None,
            "°C",
            id="placeholder_with_unit_nested_header",
        ),
        pytest.param(
            "Heizkreis - Heizkreis E - Solltemperatur",
            0.0,
            "°C",
            id="setpoint_placeholder_is_zero",
        ),
        pytest.param(
            "Heizkreis - Heizkreis E - Anforderung",
            0.0,
            "°C",
            id="demand_placeholder_is_zero",
        ),
        pytest.param(
            "Heizkreis - Heizkreis E - Leistungsanforderung",
            None,
            "%",
            id="power_demand_placeholder_is_none",
        ),
    ],
)
def test_parse_expert_page(
    parsed_values: dict[str, tuple[float | str | None, str | None]],
    friendly_name: str,
    value: float | str | None,
    unit: str | None,
) -> None:
    """Test values and units are parsed from the expert page."""
    assert parsed_values[friendly_name] == (value, unit)


@pytest.mark.parametrize(
    "name",
    [
        pytest.param("heizkreis-mischventil", id="de"),
        pytest.param("heating_circuit-mixing_valve", id="en"),
    ],
)
@pytest.mark.parametrize(
    ("raw_value", "expected"),
    [
        pytest.param("0 %", (0.0, "%"), id="zero_with_space"),
        pytest.param("9 %", (9.0, "%"), id="single_digit_with_space"),
        pytest.param("11%", (11.0, "%"), id="compact_int"),
        pytest.param("12,5%", (12.5, "%"), id="compact_decimal"),
        pytest.param("0", (0.0, "%"), id="zero_no_unit"),
        pytest.param("-", (None, "%"), id="single_dash"),
        pytest.param("--", (None, "%"), id="double_dash"),
        pytest.param("---", (None, "%"), id="triple_dash"),
        pytest.param("---%", (None, "%"), id="compact_dash_percent"),
        pytest.param("", (None, "%"), id="empty"),
        pytest.param("STOP", ("STOP", None), id="stop"),
        pytest.param("OFFEN", ("OFFEN", None), id="offen"),
        pytest.param("ZU", ("ZU", None), id="zu"),
        pytest.param("aus", (0.0, None), id="aus"),
        pytest.param("ein", (1.0, None), id="ein"),
        pytest.param("foo%", ("foo%", None), id="text_with_percent"),
    ],
)
def test_parse_value_mixing_valve(
    name: str, raw_value: str, expected: tuple[float | str | None, str | None]
) -> None:
    """Test mixing valve values, placeholders, and compact percentages."""
    assert _parse_value(raw_value, name) == expected


@pytest.mark.parametrize(
    ("raw_value", "expected"),
    [
        pytest.param("100%", (100.0, "%"), id="compact_percent"),
        pytest.param("%", ("%", None), id="percent_only"),
    ],
)
def test_parse_value_compact_percentage(
    raw_value: str, expected: tuple[float | str | None, str | None]
) -> None:
    """Test compact percentage parsing on non-mixing-valve names."""
    assert _parse_value(raw_value, "system-leistung") == expected


def test_parse_value_temperature_precedence() -> None:
    """Test temperature keyword takes precedence over percentage keyword."""
    assert _parse_value("--", "heizkreis-mischventil_temperatur") == (None, "°C")
