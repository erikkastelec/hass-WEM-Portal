"""Test the wemportal config flow."""
from unittest.mock import patch

import pytest
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.const import CONF_PASSWORD, CONF_SCAN_INTERVAL, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant.common import MockConfigEntry

from custom_components.wemportal.config_flow import (
    WemPortalConfigFlow,
    WemportalOptionsFlow,
)
from custom_components.wemportal.const import (
    CONF_LANGUAGE,
    CONF_MODE,
    CONF_SCAN_INTERVAL_API,
    DEFAULT_CONF_LANGUAGE_VALUE,
    DOMAIN,
)
from custom_components.wemportal.exceptions import AuthError, MaintenanceError


@pytest.fixture(autouse=True)
def bypass_setup_fixture():
    """Prevent setup."""
    with patch(
        "custom_components.wemportal.async_setup_entry",
        return_value=True,
    ):
        yield


async def test_form_successful_setup(hass):
    """Test we get the form and it processes a successful configuration."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] == "form"
    assert result["errors"] == {}

    with patch(
        "custom_components.wemportal.wemportalapi.WemPortalApi.api_login", return_value=True
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_USERNAME: "test-username",
                CONF_PASSWORD: "test-password",
                CONF_MODE: "api",
            },
        )

    assert result2["type"] == "create_entry"
    assert result2["title"] == "test-username"
    assert result2["data"] == {
        CONF_USERNAME: "test-username",
        CONF_PASSWORD: "test-password",
        CONF_LANGUAGE: DEFAULT_CONF_LANGUAGE_VALUE,
        CONF_MODE: "api",
    }


async def test_form_invalid_auth(hass):
    """Test we gracefully handle invalid authentication errors."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    with patch(
        "custom_components.wemportal.wemportalapi.WemPortalApi.api_login",
        side_effect=AuthError,
    ), patch(
        "custom_components.wemportal.config_flow.WemPortalScraper.login",
        side_effect=AuthError,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_USERNAME: "test-username",
                CONF_PASSWORD: "test-password",
                CONF_MODE: "api",
            },
        )

    assert result2["type"] == "form"
    assert result2["errors"] == {"base": "invalid_auth"}


async def test_form_cannot_connect(hass):
    """Test we gracefully handle connection errors."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    with patch(
        "custom_components.wemportal.wemportalapi.WemPortalApi.api_login",
        side_effect=Exception,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_USERNAME: "test-username",
                CONF_PASSWORD: "test-password",
                CONF_MODE: "api",
            },
        )

    assert result2["type"] == "form"
    assert result2["errors"] == {"base": "cannot_connect"}


async def test_form_maintenance(hass: HomeAssistant) -> None:
    """Test portal maintenance can't connect and doesn't fall back to the web login."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    with patch(
        "custom_components.wemportal.wemportalapi.WemPortalApi.api_login",
        side_effect=MaintenanceError,
    ), patch(
        "custom_components.wemportal.config_flow.WemPortalScraper.login"
    ) as mock_web_login:
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_USERNAME: "test-username",
                CONF_PASSWORD: "test-password",
                CONF_MODE: "api",
            },
        )

    mock_web_login.assert_not_called()
    assert result2["type"] == "form"
    assert result2["errors"] == {"base": "cannot_connect"}


async def test_form_already_configured(hass: HomeAssistant) -> None:
    """Test configuring a username that is already set up aborts."""
    MockConfigEntry(
        domain=DOMAIN,
        version=2,
        data={CONF_USERNAME: "test-username", CONF_PASSWORD: "existing-password"},
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    with patch(
        "custom_components.wemportal.wemportalapi.WemPortalApi.api_login",
        return_value=True,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_USERNAME: "test-username",
                CONF_PASSWORD: "test-password",
                CONF_MODE: "api",
            },
        )

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "already_configured"


async def test_form_api_auth_error_falls_back_to_web_login(hass: HomeAssistant) -> None:
    """Test api mode falls back to web login when API login raises AuthError."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    with patch(
        "custom_components.wemportal.wemportalapi.WemPortalApi.api_login",
        side_effect=AuthError,
    ) as mock_api_login, patch(
        "custom_components.wemportal.config_flow.WemPortalScraper.login"
    ) as mock_web_login:
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_USERNAME: "test-username",
                CONF_PASSWORD: "test-password",
                CONF_MODE: "api",
            },
        )

    mock_api_login.assert_awaited_once()
    mock_web_login.assert_awaited_once()
    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == "test-username"


async def test_form_web_mode_uses_only_scraper(hass: HomeAssistant) -> None:
    """Test web mode skips the mobile API login and only checks the web login."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    with patch(
        "custom_components.wemportal.wemportalapi.WemPortalApi.api_login"
    ) as mock_api_login, patch(
        "custom_components.wemportal.config_flow.WemPortalScraper.login"
    ) as mock_web_login:
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_USERNAME: "test-username",
                CONF_PASSWORD: "test-password",
                CONF_MODE: "web",
            },
        )

    mock_api_login.assert_not_called()
    mock_web_login.assert_awaited_once()
    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["data"][CONF_MODE] == "web"


async def test_reauth_api_mode(hass: HomeAssistant) -> None:
    """Test reauth in api mode verifies credentials via api_login and updates password."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        data={CONF_USERNAME: "test-username", CONF_PASSWORD: "old-password"},
        options={CONF_MODE: "api"},
    )
    entry.add_to_hass(hass)

    result = await entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"

    with patch(
        "custom_components.wemportal.wemportalapi.WemPortalApi.api_login",
        return_value=True,
    ) as mock_api_login:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_PASSWORD: "new-password"}
        )

    mock_api_login.assert_awaited_once()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_PASSWORD] == "new-password"


@pytest.mark.parametrize(
    ("side_effect", "error"),
    [
        pytest.param(AuthError, "invalid_auth", id="invalid_auth"),
        pytest.param(Exception, "cannot_connect", id="cannot_connect"),
    ],
)
async def test_reauth(
    hass: HomeAssistant, side_effect: type[Exception], error: str
) -> None:
    """Test a new password can be entered after the portal rejected the old one."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        data={CONF_USERNAME: "test-username", CONF_PASSWORD: "old-password"},
        options={CONF_MODE: "web"},
    )
    entry.add_to_hass(hass)

    result = await entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"

    with patch(
        "custom_components.wemportal.config_flow.WemPortalScraper.login",
        side_effect=side_effect,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_PASSWORD: "wrong-password"}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    # The mode comes from the options, so web mode only checks the web login
    with patch(
        "custom_components.wemportal.config_flow.WemPortalScraper.login"
    ) as mock_login:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_PASSWORD: "new-password"}
        )
    mock_login.assert_awaited_once()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_PASSWORD] == "new-password"


@pytest.mark.parametrize("language", ["en", "de"])
async def test_options_flow_valid_languages(
    hass: HomeAssistant, language: str
) -> None:
    """Test options flow accepts supported languages."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        data={CONF_USERNAME: "test-username", CONF_PASSWORD: "test-password"},
        options={CONF_LANGUAGE: "en", CONF_MODE: "api"},
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={CONF_LANGUAGE: language},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_LANGUAGE] == language


async def test_options_flow_rejects_invalid_language(hass: HomeAssistant) -> None:
    """Test options flow rejects an unsupported language."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        data={CONF_USERNAME: "test-username", CONF_PASSWORD: "test-password"},
        options={CONF_LANGUAGE: "en", CONF_MODE: "api"},
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM

    with pytest.raises(vol.Invalid):
        await hass.config_entries.options.async_configure(
            result["flow_id"],
            user_input={CONF_LANGUAGE: "fr"},
        )


async def test_options_flow_preserves_existing_options_on_empty_submit(
    hass: HomeAssistant,
) -> None:
    """Test options flow preserves 'de' and all sibling options on empty submit."""
    options = {
        CONF_LANGUAGE: "de",
        CONF_MODE: "web",
        CONF_SCAN_INTERVAL: 900,
        CONF_SCAN_INTERVAL_API: 120,
    }
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        data={CONF_USERNAME: "test-username", CONF_PASSWORD: "test-password"},
        options=options,
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == options


@pytest.mark.parametrize(
    ("stored_language", "expected_language"),
    [
        ("fr", DEFAULT_CONF_LANGUAGE_VALUE),
        ("", DEFAULT_CONF_LANGUAGE_VALUE),
        (None, DEFAULT_CONF_LANGUAGE_VALUE),
        ("DE", "de"),
        ("de ", "de"),
    ],
)
async def test_options_flow_legacy_language_normalization(
    hass: HomeAssistant,
    stored_language: str | None,
    expected_language: str,
) -> None:
    """Test options flow normalizes legacy language values and falls back to 'en'."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        data={CONF_USERNAME: "test-username", CONF_PASSWORD: "test-password"},
        options={CONF_LANGUAGE: stored_language, CONF_MODE: "api"},
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_LANGUAGE] == expected_language


def test_options_flow_uses_reload_mixin() -> None:
    """Test options flow uses OptionsFlowWithReload instead of an update listener."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        data={CONF_USERNAME: "test-username", CONF_PASSWORD: "test-password"},
    )
    assert issubclass(WemportalOptionsFlow, config_entries.OptionsFlowWithReload)
    assert isinstance(
        WemPortalConfigFlow.async_get_options_flow(entry),
        config_entries.OptionsFlowWithReload,
    )
