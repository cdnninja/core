"""Config flow utilities."""

from collections.abc import Mapping
import logging
from typing import Any, override

import probatio
from pyvesync import VeSync
from pyvesync.const import TwoFactorAuthMethod
from pyvesync.utils.errors import (
    TwoFactorErrorReason,
    VeSyncError,
    VeSyncLoginError,
    VeSyncTwoFactorError,
    VeSyncTwoFactorRequiredError,
)

from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigFlow,
    ConfigFlowResult,
)
from homeassistant.const import CONF_CODE, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .common import credentials_data
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_USERNAME): cv.string,
        probatio.Required(probatio.Secret(CONF_PASSWORD)): cv.string,
    }
)
MFA_SCHEMA = probatio.Schema({probatio.Required(CONF_CODE): cv.string})

MFA_STEPS = {
    TwoFactorAuthMethod.OTP: "mfa_otp",
    TwoFactorAuthMethod.EMAIL: "mfa_email",
    TwoFactorAuthMethod.BACKUP_CODE: "mfa_backup_code",
}


class VeSyncFlowHandler(ConfigFlow, domain=DOMAIN):
    """Handle a config flow."""

    VERSION = 1
    MINOR_VERSION = 3

    _manager: VeSync
    _username: str
    _password: str
    _mfa_methods: tuple[TwoFactorAuthMethod, ...] = ()
    _email_code_sent = False

    @callback
    def _show_form(self, errors: dict[str, str] | None = None) -> ConfigFlowResult:
        """Show form to the user."""
        return self.async_show_form(
            step_id="user",
            data_schema=DATA_SCHEMA,
            errors=errors or {},
        )

    async def _async_try_login(self, username: str, password: str) -> bool:
        """Log in to VeSync, return False if the credentials are rejected.

        When VeSync asks for a second factor, the methods it offers are kept
        in _mfa_methods.
        """
        self._username = username
        self._password = password
        self._mfa_methods = ()
        self._email_code_sent = False
        self._manager = VeSync(
            username,
            password,
            time_zone=str(self.hass.config.time_zone),
            session=async_get_clientsession(self.hass),
        )
        try:
            await self._manager.login()
        except VeSyncTwoFactorRequiredError as err:
            self._mfa_methods = err.methods
        except VeSyncError as e:
            _LOGGER.error("VeSync login failed: %s", str(e))
            return False
        return True

    async def _async_finish_login(self) -> ConfigFlowResult:
        """Create or update the entry for the logged in account."""
        if self._mfa_methods:
            return await self.async_step_mfa()

        account_id = self._manager.account_id
        await self.async_set_unique_id(account_id)
        data = {
            CONF_USERNAME: self._username,
            CONF_PASSWORD: self._password,
            **credentials_data(self._manager),
        }

        if self.source == SOURCE_REAUTH:
            self._abort_if_unique_id_mismatch(reason="wrong_account")
            return self.async_update_reload_and_abort(
                self._get_reauth_entry(), unique_id=account_id, data_updates=data
            )

        if self.source == SOURCE_RECONFIGURE:
            reconfigure_entry = self._get_reconfigure_entry()
            if reconfigure_entry.unique_id:
                self._abort_if_unique_id_mismatch()
            else:
                self._abort_if_unique_id_configured()
            return self.async_update_reload_and_abort(
                reconfigure_entry, unique_id=account_id, data_updates=data
            )

        self._abort_if_unique_id_configured()
        return self.async_create_entry(title=self._username, data=data)

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle a flow start."""

        if not user_input:
            return self._show_form()

        if not await self._async_try_login(
            user_input[CONF_USERNAME], user_input[CONF_PASSWORD]
        ):
            return self._show_form(errors={"base": "invalid_auth"})

        return await self._async_finish_login()

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle re-authentication with vesync."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm re-authentication with vesync."""

        if user_input and await self._async_try_login(
            user_input[CONF_USERNAME], user_input[CONF_PASSWORD]
        ):
            return await self._async_finish_login()

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=DATA_SCHEMA,
            description_placeholders={"name": "VeSync"},
            errors={"base": "invalid_auth"},
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reconfiguration of the VeSync account credentials."""
        errors: dict[str, str] = {}
        reconfigure_entry = self._get_reconfigure_entry()

        if user_input is not None:
            # Without an account ID, the stored username identifies the account
            if (
                not reconfigure_entry.unique_id
                and user_input[CONF_USERNAME] != reconfigure_entry.data[CONF_USERNAME]
            ):
                return self.async_abort(reason="unique_id_mismatch")
            if await self._async_try_login(
                user_input[CONF_USERNAME], user_input[CONF_PASSWORD]
            ):
                return await self._async_finish_login()
            errors["base"] = "invalid_auth"

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                DATA_SCHEMA,
                {CONF_USERNAME: reconfigure_entry.data[CONF_USERNAME]},
            ),
            errors=errors,
        )

    async def async_step_mfa(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Let the user pick how to verify the login."""
        if len(self._mfa_methods) > 1:
            return self.async_show_menu(
                step_id="mfa",
                menu_options=[MFA_STEPS[method] for method in self._mfa_methods],
            )
        if (method := self._mfa_methods[0]) is TwoFactorAuthMethod.EMAIL:
            return await self.async_step_mfa_email()
        return await self._async_step_mfa_code(method, None)

    async def async_step_mfa_otp(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Verify the login with a code from an authenticator app."""
        return await self._async_step_mfa_code(TwoFactorAuthMethod.OTP, user_input)

    async def async_step_mfa_email(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Verify the login with a code sent to the account email."""
        if not self._email_code_sent:
            try:
                await self._manager.send_2fa_email_code()
            except VeSyncError as err:
                _LOGGER.error("Sending the VeSync verification email failed: %s", err)
                return self.async_abort(reason="send_code_failed")
            self._email_code_sent = True
        return await self._async_step_mfa_code(TwoFactorAuthMethod.EMAIL, user_input)

    async def async_step_mfa_backup_code(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Verify the login with a backup code."""
        return await self._async_step_mfa_code(
            TwoFactorAuthMethod.BACKUP_CODE, user_input
        )

    async def _async_trust_device(self) -> None:
        """Trust Home Assistant, so a later login can skip the second factor."""
        try:
            await self._manager.set_device_trust()
        except VeSyncError as err:
            _LOGGER.warning(
                "Could not mark Home Assistant as a trusted VeSync device, "
                "logging in again may ask for a verification code: %s",
                err,
            )

    async def _async_step_mfa_code(
        self, method: TwoFactorAuthMethod, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        """Ask for a verification code and complete the login with it."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                await self._manager.complete_2fa_login(user_input[CONF_CODE], method)
            except VeSyncTwoFactorError as err:
                if err.reason is TwoFactorErrorReason.CHALLENGE_EXPIRED:
                    return self.async_abort(reason="mfa_expired")
                errors["base"] = (
                    "code_expired"
                    if err.reason is TwoFactorErrorReason.CODE_EXPIRED
                    else "invalid_code"
                )
            except VeSyncLoginError as err:
                _LOGGER.error("VeSync verification failed: %s", err)
                errors["base"] = "invalid_auth"
            except VeSyncError as err:
                _LOGGER.error("VeSync verification failed: %s", err)
                errors["base"] = "server_error"
            else:
                self._mfa_methods = ()
                await self._async_trust_device()
                return await self._async_finish_login()

        return self.async_show_form(
            step_id=MFA_STEPS[method], data_schema=MFA_SCHEMA, errors=errors
        )
