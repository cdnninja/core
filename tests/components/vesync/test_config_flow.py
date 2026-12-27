"""Test for vesync config flow."""

from collections.abc import Iterator
from unittest.mock import AsyncMock, PropertyMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pyvesync.const import TwoFactorAuthMethod
from pyvesync.utils.errors import (
    ResponseInfo,
    TwoFactorChallenge,
    VeSyncError,
    VeSyncLoginError,
    VeSyncServerError,
    VeSyncTwoFactorError,
    VeSyncTwoFactorRequiredError,
)

from homeassistant.components.vesync import DOMAIN
from homeassistant.components.vesync.const import CONF_ACCOUNT_ID, CONF_REGION
from homeassistant.config_entries import SOURCE_DHCP, SOURCE_USER, ConfigEntryState
from homeassistant.const import (
    CONF_CODE,
    CONF_COUNTRY_CODE,
    CONF_PASSWORD,
    CONF_TOKEN,
    CONF_USERNAME,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo

CREDENTIALS = {
    CONF_TOKEN: "TESTTOKEN",
    CONF_ACCOUNT_ID: "TESTACCOUNTID",
    CONF_COUNTRY_CODE: "US",
    CONF_REGION: "US",
}


async def test_abort_duplicate_unique_id(hass: HomeAssistant, config_entry) -> None:
    """Test if we abort because component is already setup under that Account ID."""
    config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM

    with (
        patch("pyvesync.vesync.VeSync.login"),
        patch(
            "pyvesync.vesync.VeSync.account_id", new_callable=PropertyMock
        ) as mock_account_id,
    ):
        mock_account_id.return_value = "TESTACCOUNTID"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: "user@user.com", CONF_PASSWORD: "pass"},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_invalid_login_error(hass: HomeAssistant) -> None:
    """Test if we return error for invalid username and password."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    assert result["type"] is FlowResultType.FORM

    with patch(
        "pyvesync.vesync.VeSync.login",
        side_effect=VeSyncLoginError("Mock login failed"),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: "user", CONF_PASSWORD: "pass"},
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}

    with (
        patch("pyvesync.vesync.VeSync.login"),
        patch("homeassistant.components.vesync.async_setup_entry", return_value=None),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: "user", CONF_PASSWORD: "pass"},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_config_flow_user_input(hass: HomeAssistant) -> None:
    """Test config flow with user input."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    assert result["type"] is FlowResultType.FORM

    with patch("pyvesync.vesync.VeSync.login"):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: "user", CONF_PASSWORD: "pass"},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        CONF_USERNAME: "user",
        CONF_PASSWORD: "pass",
        **CREDENTIALS,
    }
    assert result["result"].unique_id == "TESTACCOUNTID"


async def test_reauth_flow(hass: HomeAssistant) -> None:
    """Test a successful reauth flow."""
    mock_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="account_id",
        version=1,
        minor_version=3,
    )
    mock_entry.add_to_hass(hass)

    result = await mock_entry.start_reauth_flow(hass)

    assert result["step_id"] == "reauth_confirm"
    assert result["type"] is FlowResultType.FORM
    with (
        patch("pyvesync.vesync.VeSync") as mock_vesync,
        patch(
            "pyvesync.auth.VeSyncAuth._account_id", new_callable=PropertyMock
        ) as mock_account_id,
    ):
        instance = mock_vesync.return_value
        instance.login.return_value = None
        mock_account_id.return_value = "account_id"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: "new-username", CONF_PASSWORD: "new-password"},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_entry.data == {
        CONF_USERNAME: "new-username",
        CONF_PASSWORD: "new-password",
        **CREDENTIALS,
        CONF_ACCOUNT_ID: "account_id",
    }


async def test_reauth_flow_invalid_auth(hass: HomeAssistant) -> None:
    """Test an authorization error reauth flow."""

    mock_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="account_id",
        version=1,
        minor_version=3,
    )
    mock_entry.add_to_hass(hass)

    result = await mock_entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    assert result["type"] is FlowResultType.FORM

    with patch(
        "pyvesync.vesync.VeSync.login",
        side_effect=VeSyncLoginError("Mock login failed"),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: "new-username", CONF_PASSWORD: "new-password"},
        )

    assert result["type"] is FlowResultType.FORM
    with (
        patch("pyvesync.vesync.VeSync") as mock_vesync,
        patch(
            "pyvesync.auth.VeSyncAuth._account_id", new_callable=PropertyMock
        ) as mock_account_id,
    ):
        instance = mock_vesync.return_value
        instance.login.return_value = None
        mock_account_id.return_value = "account_id"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: "new-username", CONF_PASSWORD: "new-password"},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"


@pytest.mark.parametrize(
    "hostname",
    [
        pytest.param("Levoit-Purifier", id="levoit"),
        pytest.param("Cosori-AirFryer", id="cosori"),
    ],
)
async def test_dhcp_discovery(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry, hostname: str
) -> None:
    """Test DHCP discovery flow."""

    service_info = DhcpServiceInfo(
        hostname=hostname,
        ip="1.2.3.4",
        macaddress="aabbccddeeff",
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_DHCP},
        data=service_info,
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    # Configure the flow to create the config entry
    with patch("pyvesync.vesync.VeSync.login"):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: "user", CONF_PASSWORD: "pass"},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "TESTACCOUNTID"


async def test_dhcp_discovery_duplicate(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test DHCP discovery flow with already setup integration."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_DHCP},
        data=DhcpServiceInfo(
            hostname="Levoit-Purifier",
            ip="1.2.3.4",
            macaddress="aabbccddeeff",
        ),
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_flow(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test a successful reconfigure flow."""
    result = await config_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_USERNAME: "new-username", CONF_PASSWORD: "new-password"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data == {
        CONF_USERNAME: "new-username",
        CONF_PASSWORD: "new-password",
        **CREDENTIALS,
    }


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_flow_invalid_auth(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test the reconfigure flow recovers from an authentication error."""
    result = await config_entry.start_reconfigure_flow(hass)

    with patch(
        "pyvesync.vesync.VeSync.login",
        side_effect=VeSyncLoginError("Mock login failed"),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: "new-username", CONF_PASSWORD: "new-password"},
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_USERNAME: "new-username", CONF_PASSWORD: "new-password"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data == {
        CONF_USERNAME: "new-username",
        CONF_PASSWORD: "new-password",
        **CREDENTIALS,
    }


async def test_reconfigure_flow_wrong_account(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test the reconfigure flow aborts when logging in to another account."""
    result = await config_entry.start_reconfigure_flow(hass)

    with patch(
        "pyvesync.auth.VeSyncAuth._account_id",
        new_callable=PropertyMock,
        return_value="OTHERACCOUNTID",
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: "other-username", CONF_PASSWORD: "other-password"},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"
    assert config_entry.data == {CONF_USERNAME: "user", CONF_PASSWORD: "pass"}


async def test_reconfigure_flow_unmigrated_entry(hass: HomeAssistant) -> None:
    """Test reconfiguring an entry still waiting for its account ID."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_USERNAME: "user", CONF_PASSWORD: "pass"},
        minor_version=2,
    )
    entry.add_to_hass(hass)
    # Setup fails to log in, so the entry keeps waiting for its account ID
    with patch(
        "pyvesync.vesync.VeSync.login", side_effect=VeSyncServerError("Mock error")
    ):
        await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    result = await entry.start_reconfigure_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_USERNAME: "user", CONF_PASSWORD: "new-password"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.unique_id == "TESTACCOUNTID"
    assert entry.data == {
        CONF_USERNAME: "user",
        CONF_PASSWORD: "new-password",
        **CREDENTIALS,
    }


async def test_reconfigure_flow_unmigrated_entry_already_configured(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test reconfiguring an entry without account ID to a configured account."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_USERNAME: "user", CONF_PASSWORD: "old-pass"},
        minor_version=2,
    )
    entry.add_to_hass(hass)
    # Setup fails to log in, so the entry keeps waiting for its account ID
    with patch(
        "pyvesync.vesync.VeSync.login", side_effect=VeSyncServerError("Mock error")
    ):
        await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    result = await entry.start_reconfigure_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_USERNAME: "user", CONF_PASSWORD: "pass"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.unique_id is None
    assert entry.data == {CONF_USERNAME: "user", CONF_PASSWORD: "old-pass"}


async def test_reconfigure_flow_unmigrated_entry_wrong_account(
    hass: HomeAssistant,
) -> None:
    """Test reconfiguring an entry without account ID to a different username."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_USERNAME: "user", CONF_PASSWORD: "pass"},
        minor_version=2,
    )
    entry.add_to_hass(hass)
    # Setup fails to log in, so the entry keeps waiting for its account ID
    with patch(
        "pyvesync.vesync.VeSync.login", side_effect=VeSyncServerError("Mock error")
    ):
        await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    result = await entry.start_reconfigure_flow(hass)

    with patch("pyvesync.vesync.VeSync.login") as mock_login:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: "other-username", CONF_PASSWORD: "other-password"},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"
    mock_login.assert_not_called()
    assert entry.unique_id is None
    assert entry.data == {CONF_USERNAME: "user", CONF_PASSWORD: "pass"}


def _two_factor_required(
    *methods: TwoFactorAuthMethod,
) -> VeSyncTwoFactorRequiredError:
    """Return the error login raises when VeSync asks for a second factor."""
    return VeSyncTwoFactorRequiredError(
        TwoFactorChallenge(biz_token="BIZTOKEN", methods=methods, email="user")
    )


def _two_factor_error(name: str) -> VeSyncTwoFactorError:
    """Return the error VeSync raises when it rejects a verification code."""
    return VeSyncTwoFactorError(
        ResponseInfo(name=name, error_type="two_factor_error", message=name)
    )


@pytest.fixture
def mock_complete_2fa_login() -> Iterator[AsyncMock]:
    """Mock completing a two-factor login."""
    with patch(
        "pyvesync.vesync.VeSync.complete_2fa_login", return_value=True
    ) as mock_complete:
        yield mock_complete


@pytest.fixture(autouse=True)
def mock_set_device_trust() -> Iterator[AsyncMock]:
    """Mock trusting Home Assistant as a login device."""
    with patch(
        "pyvesync.vesync.VeSync.set_device_trust", return_value=True
    ) as mock_trust:
        yield mock_trust


@pytest.fixture
def mock_send_2fa_email_code() -> Iterator[AsyncMock]:
    """Mock sending a two-factor code by email."""
    with patch(
        "pyvesync.vesync.VeSync.send_2fa_email_code", return_value="user"
    ) as mock_send:
        yield mock_send


@pytest.mark.parametrize(
    ("method", "step_id", "email_sent"),
    [
        pytest.param(TwoFactorAuthMethod.OTP, "mfa_otp", False, id="otp"),
        pytest.param(TwoFactorAuthMethod.EMAIL, "mfa_email", True, id="email"),
        pytest.param(
            TwoFactorAuthMethod.BACKUP_CODE, "mfa_backup_code", False, id="backup"
        ),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_mfa_single_method(
    hass: HomeAssistant,
    mock_complete_2fa_login: AsyncMock,
    mock_set_device_trust: AsyncMock,
    mock_send_2fa_email_code: AsyncMock,
    method: TwoFactorAuthMethod,
    step_id: str,
    email_sent: bool,
) -> None:
    """Test the flow asks for the code of the only method VeSync offers."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    with patch(
        "pyvesync.vesync.VeSync.login", side_effect=_two_factor_required(method)
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: "user", CONF_PASSWORD: "pass"},
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == step_id
    assert mock_send_2fa_email_code.called is email_sent

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CODE: "123456"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        CONF_USERNAME: "user",
        CONF_PASSWORD: "pass",
        **CREDENTIALS,
    }
    assert result["result"].unique_id == "TESTACCOUNTID"
    mock_complete_2fa_login.assert_awaited_once_with("123456", method)
    mock_set_device_trust.assert_awaited_once_with()


@pytest.mark.usefixtures("mock_setup_entry")
async def test_mfa_menu(
    hass: HomeAssistant,
    mock_complete_2fa_login: AsyncMock,
    mock_send_2fa_email_code: AsyncMock,
) -> None:
    """Test the user picks a method when VeSync offers more than one."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    with patch(
        "pyvesync.vesync.VeSync.login",
        side_effect=_two_factor_required(
            TwoFactorAuthMethod.OTP,
            TwoFactorAuthMethod.EMAIL,
            TwoFactorAuthMethod.BACKUP_CODE,
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: "user", CONF_PASSWORD: "pass"},
        )

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "mfa"
    assert result["menu_options"] == ["mfa_otp", "mfa_email", "mfa_backup_code"]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "mfa_email"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "mfa_email"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CODE: "123456"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "TESTACCOUNTID"
    # The code is sent once, not again when the form is submitted
    mock_send_2fa_email_code.assert_awaited_once()
    mock_complete_2fa_login.assert_awaited_once_with(
        "123456", TwoFactorAuthMethod.EMAIL
    )


@pytest.mark.parametrize(
    ("side_effect", "error"),
    [
        pytest.param(
            _two_factor_error("TFA_VERIFICATION_CODE_NOT_MATCH"),
            "invalid_code",
            id="invalid_code",
        ),
        pytest.param(
            _two_factor_error("ACCOUNT_VERIFICATION_CODE_EXPIRED"),
            "code_expired",
            id="code_expired",
        ),
        pytest.param(VeSyncLoginError("Mock error"), "invalid_auth", id="login"),
        pytest.param(VeSyncServerError("Mock error"), "server_error", id="server"),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_mfa_code_errors(
    hass: HomeAssistant,
    mock_complete_2fa_login: AsyncMock,
    side_effect: VeSyncError,
    error: str,
) -> None:
    """Test the flow recovers from a rejected verification code."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    with patch(
        "pyvesync.vesync.VeSync.login",
        side_effect=_two_factor_required(TwoFactorAuthMethod.OTP),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: "user", CONF_PASSWORD: "pass"},
        )

    mock_complete_2fa_login.side_effect = side_effect
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CODE: "000000"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "mfa_otp"
    assert result["errors"] == {"base": error}

    mock_complete_2fa_login.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CODE: "123456"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "TESTACCOUNTID"


@pytest.mark.usefixtures("mock_setup_entry", "mock_complete_2fa_login")
async def test_mfa_trust_device_failed(
    hass: HomeAssistant, mock_set_device_trust: AsyncMock
) -> None:
    """Test the login completes when Home Assistant can't be trusted."""
    mock_set_device_trust.side_effect = VeSyncServerError("Mock error")
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    with patch(
        "pyvesync.vesync.VeSync.login",
        side_effect=_two_factor_required(TwoFactorAuthMethod.OTP),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: "user", CONF_PASSWORD: "pass"},
        )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CODE: "123456"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "TESTACCOUNTID"
    assert result["data"] == {
        CONF_USERNAME: "user",
        CONF_PASSWORD: "pass",
        **CREDENTIALS,
    }


async def test_mfa_challenge_expired(
    hass: HomeAssistant, mock_complete_2fa_login: AsyncMock
) -> None:
    """Test the flow aborts when the verification request expired."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    with patch(
        "pyvesync.vesync.VeSync.login",
        side_effect=_two_factor_required(TwoFactorAuthMethod.OTP),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: "user", CONF_PASSWORD: "pass"},
        )

    mock_complete_2fa_login.side_effect = _two_factor_error("BIZ_TOKEN_EXPIRED")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CODE: "123456"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "mfa_expired"


async def test_mfa_send_email_code_failed(
    hass: HomeAssistant, mock_send_2fa_email_code: AsyncMock
) -> None:
    """Test the flow aborts when the code can't be sent by email."""
    mock_send_2fa_email_code.side_effect = VeSyncServerError("Mock error")
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    with patch(
        "pyvesync.vesync.VeSync.login",
        side_effect=_two_factor_required(TwoFactorAuthMethod.EMAIL),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: "user", CONF_PASSWORD: "pass"},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "send_code_failed"


@pytest.mark.usefixtures("mock_setup_entry", "mock_complete_2fa_login")
async def test_reauth_flow_mfa(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test re-authenticating an account that uses two-factor authentication."""
    result = await config_entry.start_reauth_flow(hass)
    with patch(
        "pyvesync.vesync.VeSync.login",
        side_effect=_two_factor_required(TwoFactorAuthMethod.OTP),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: "user", CONF_PASSWORD: "new-password"},
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "mfa_otp"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CODE: "123456"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert config_entry.data == {
        CONF_USERNAME: "user",
        CONF_PASSWORD: "new-password",
        **CREDENTIALS,
    }
