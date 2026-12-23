"""Config flow for wemportal integration."""
from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any, override

import homeassistant.helpers.config_validation as config_validation
import voluptuous as vol
from homeassistant import exceptions
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_PASSWORD, CONF_SCAN_INTERVAL, CONF_USERNAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_create_clientsession

from .const import (
    AVAILABLE_LANGUAGES,
    AVAILABLE_MODES,
    CONF_LANGUAGE,
    CONF_MODE,
    CONF_SCAN_INTERVAL_API,
    DEFAULT_CONF_LANGUAGE_VALUE,
    DEFAULT_MODE,
    DOMAIN,
)
from .exceptions import AuthError
from .scraper import WemPortalScraper
from .wemportalapi import WemPortalApi

_LOGGER = logging.getLogger(__name__)

DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): str,
        vol.Required(CONF_PASSWORD): str,
        vol.Required(CONF_LANGUAGE, default=DEFAULT_CONF_LANGUAGE_VALUE): vol.In(AVAILABLE_LANGUAGES),
        vol.Optional(CONF_MODE, default=DEFAULT_MODE): vol.In(AVAILABLE_MODES),
    }
)


async def validate_input(hass: HomeAssistant, data):
    """Validate the user input allows us to connect."""
    # Create API object for authentication check
    session = async_create_clientsession(hass, auto_cleanup=False)
    api = WemPortalApi(data[CONF_USERNAME], data[CONF_PASSWORD], session)
    scraper = WemPortalScraper(data[CONF_USERNAME], data[CONF_PASSWORD])

    try:
        if data[CONF_MODE] in ("api", "both"):
            try:
                await api.api_login()
            except AuthError:
                _LOGGER.warning("Mobile API login failed, trying web login...")
                await scraper.login()
        elif data[CONF_MODE] == "web":
            await scraper.login()
    except AuthError as exc:
        raise InvalidAuth from exc
    except Exception as exc:
        raise CannotConnect from exc
    finally:
        session.detach()

    return data

class CannotConnect(exceptions.HomeAssistantError):
    """Error to indicate we cannot connect."""


class InvalidAuth(exceptions.HomeAssistantError):
    """Error to indicate there is invalid auth."""


class WemPortalConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for wemportal."""

    VERSION = 2

    @staticmethod
    @callback
    @override
    def async_get_options_flow(
        config_entry: ConfigEntry,
    ):
        """Get the options flow for this handler."""
        return WemportalOptionsFlow()

    @override
    async def async_step_user(self, user_input=None):
        """Handle the initial step."""
        errors = {}
        if user_input is not None:
            try:
                info = await validate_input(self.hass, user_input)
                for existing_entry in self._async_current_entries(include_ignore=False):
                    if existing_entry.data[CONF_USERNAME] == user_input[CONF_USERNAME]:
                        return self.async_abort(reason="already_configured")

                return self.async_create_entry(
                    title=info[CONF_USERNAME], data=user_input, options={
                        CONF_SCAN_INTERVAL: 1800,
                        CONF_SCAN_INTERVAL_API: 300,
                        CONF_LANGUAGE: user_input.get(CONF_LANGUAGE, DEFAULT_CONF_LANGUAGE_VALUE),
                        CONF_MODE: user_input.get(CONF_MODE, DEFAULT_MODE)
                        }
                )

            except CannotConnect:
                errors["base"] = "cannot_connect"
            except InvalidAuth:
                errors["base"] = "invalid_auth"
            except Exception:  # pylint: disable=broad-except
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"

        return self.async_show_form(
            step_id="user", data_schema=DATA_SCHEMA, errors=errors
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Handle a login the WEM Portal rejected."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the new password."""
        errors = {}
        entry = self._get_reauth_entry()
        if user_input is not None:
            try:
                await validate_input(
                    self.hass,
                    {
                        **entry.data,
                        CONF_MODE: entry.options.get(CONF_MODE, DEFAULT_MODE),
                        CONF_PASSWORD: user_input[CONF_PASSWORD],
                    },
                )
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except InvalidAuth:
                errors["base"] = "invalid_auth"
            except Exception:  # pylint: disable=broad-except
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            else:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_PASSWORD: user_input[CONF_PASSWORD]}
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): str}),
            description_placeholders={CONF_USERNAME: entry.data[CONF_USERNAME]},
            errors=errors,
        )


class WemportalOptionsFlow(OptionsFlowWithReload):
    """Handle options."""

    @override
    async def async_step_init(self, user_input=None):
        """Manage the options."""
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)
        raw_language = self.config_entry.options.get(
            CONF_LANGUAGE, DEFAULT_CONF_LANGUAGE_VALUE
        )
        current_language = (
            raw_language.strip().lower()
            if isinstance(raw_language, str)
            else DEFAULT_CONF_LANGUAGE_VALUE
        )
        if current_language not in AVAILABLE_LANGUAGES:
            current_language = DEFAULT_CONF_LANGUAGE_VALUE
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        CONF_SCAN_INTERVAL,
                        default=self.config_entry.options.get(CONF_SCAN_INTERVAL, 1800),
                    ): config_validation.positive_int,
                    vol.Optional(
                        CONF_SCAN_INTERVAL_API,
                        default=self.config_entry.options.get(
                            CONF_SCAN_INTERVAL_API, 300
                        ),
                    ): config_validation.positive_int,
                    vol.Required(
                        CONF_LANGUAGE,
                        default=current_language,
                    ): vol.In(AVAILABLE_LANGUAGES),
                    vol.Optional(
                        CONF_MODE, default=self.config_entry.options.get(CONF_MODE, DEFAULT_MODE)
                        ): vol.In(AVAILABLE_MODES),
                }
            ),
        )

