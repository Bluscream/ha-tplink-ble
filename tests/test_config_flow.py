"""Tests for adding and configuring devices."""

from __future__ import annotations

import base64
from typing import TYPE_CHECKING

import pytest
from homeassistant.config_entries import SOURCE_BLUETOOTH, SOURCE_USER
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from kasa.exceptions import AuthenticationError
from kasa.exceptions import TimeoutError as KasaTimeoutError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.tplink_ble.connection import DeviceNotReachableError
from custom_components.tplink_ble.const import (
    CONF_AUTH_HASH,
    CONF_CONNECTION_MODE,
    CONF_SCAN_INTERVAL,
    DOMAIN,
)
from custom_components.tplink_ble.credentials import account_secret

from .conftest import (
    ADDRESS,
    BOUND,
    NEEDS_WIFI,
    TPAP,
    UNBOUND,
    WIFI_MAC,
    FakeConnection,
    FakeSession,
    inject,
    make_service_info,
)

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigFlowResult
    from homeassistant.core import HomeAssistant

SECRET = bytes(range(32))


async def _discover(hass: HomeAssistant, data: bytes) -> ConfigFlowResult:
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=make_service_info(data)
    )


async def _confirm(hass: HomeAssistant, result: ConfigFlowResult) -> ConfigFlowResult:
    return await hass.config_entries.flow.async_configure(result["flow_id"], {})


def _tplink_entry(hass: HomeAssistant, *, secret: bytes | None) -> None:
    """Add the bulb to the TP-Link integration, by its Wi-Fi MAC."""
    data = {"credentials_hash": base64.b64encode(secret).decode()} if secret else {}
    entry = MockConfigEntry(domain="tplink", data=data)
    entry.add_to_hass(hass)
    dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, WIFI_MAC)},
    )


@pytest.mark.usefixtures("device")
async def test_unbound_device(hass: HomeAssistant) -> None:
    """An unbound device is added with the setup login and named after itself."""
    result = await _discover(hass, UNBOUND)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "bluetooth_confirm"
    result = await _confirm(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Desk Lamp"
    assert result["data"] == {"address": ADDRESS, CONF_AUTH_HASH: None}
    # The flow's own connection, used to validate the login, is closed again.
    flow_connection = FakeConnection.instances[0]
    assert flow_connection.auth_hash is None
    assert flow_connection.closed


@pytest.mark.parametrize(
    ("data", "reason"),
    [(NEEDS_WIFI, "needs_wifi_setup"), (TPAP, "not_supported")],
    ids=["needs-wifi", "tpap"],
)
async def test_skipped_devices(hass: HomeAssistant, data: bytes, reason: str) -> None:
    """Devices waiting for Wi-Fi are left to the toolkit; TPAP is not supported."""
    result = await _discover(hass, data)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason


@pytest.mark.usefixtures("device")
async def test_bound_device_reuses_tplink_credentials(hass: HomeAssistant) -> None:
    """A bound device logs in with the hash the TP-Link integration stores."""
    _tplink_entry(hass, secret=SECRET)
    result = await _confirm(hass, await _discover(hass, BOUND))
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_AUTH_HASH] == base64.b64encode(SECRET).decode()
    assert FakeConnection.instances[-1].auth_hash == SECRET


async def test_bound_device_asks_for_the_account(hass: HomeAssistant, device: FakeSession) -> None:
    """Without TP-Link credentials, or with rejected ones, the account is asked for."""
    _tplink_entry(hass, secret=SECRET)
    device.error = AuthenticationError("rejected")
    result = await _confirm(hass, await _discover(hass, BOUND))
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "account"

    # A device bound to another account stops answering instead of rejecting.
    device.error = KasaTimeoutError("no answer")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"username": "a@example.com", "password": "wrong"}
    )
    assert result["errors"] == {"base": "invalid_auth"}

    device.error = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"username": "a@example.com", "password": "right"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert FakeConnection.instances[-1].auth_hash == account_secret("a@example.com", "right")


async def test_unreachable_device(hass: HomeAssistant, device: FakeSession) -> None:
    """An unbound device that does not answer aborts with a hint."""
    device.error = KasaTimeoutError("no answer")
    result = await _confirm(hass, await _discover(hass, UNBOUND))
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"


@pytest.mark.usefixtures("device")
async def test_user_picks_a_device(hass: HomeAssistant) -> None:
    """The user flow lists devices in range that can be added."""
    inject(hass, make_service_info(UNBOUND))
    inject(hass, make_service_info(NEEDS_WIFI, address="02:00:00:00:30:01", name="L430C_3001"))
    await hass.async_block_till_done()
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    assert list(result["data_schema"].schema["address"].container) == [ADDRESS]
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"address": ADDRESS})
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_without_devices(hass: HomeAssistant) -> None:
    """Nothing in range: the user flow says so."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices_found"


@pytest.mark.usefixtures("device")
async def test_already_configured(hass: HomeAssistant) -> None:
    """A device is added only once."""
    MockConfigEntry(domain=DOMAIN, unique_id=ADDRESS, data={"address": ADDRESS}).add_to_hass(hass)
    result = await _discover(hass, UNBOUND)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("device")
async def test_options(hass: HomeAssistant) -> None:
    """The connection mode, polling and the update interval are options."""
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=ADDRESS, data={"address": ADDRESS, CONF_AUTH_HASH: None}
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {CONF_CONNECTION_MODE: "persistent", "polling": False, CONF_SCAN_INTERVAL: 60},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options == {
        CONF_CONNECTION_MODE: "persistent",
        "polling": False,
        CONF_SCAN_INTERVAL: 60,
    }
    # The entry reloaded with a persistent connection and without polling.
    assert FakeConnection.instances[-1].persistent
    assert entry.runtime_data.update_interval is None


@pytest.mark.usefixtures("device")
async def test_bound_state_is_read_again_before_login(hass: HomeAssistant) -> None:
    """Regression: a card left waiting kept the bound state from its discovery."""
    _tplink_entry(hass, secret=SECRET)
    result = await _discover(hass, UNBOUND)
    # Meanwhile the device was set up with the Tapo app.
    inject(hass, make_service_info(BOUND))
    await hass.async_block_till_done()
    result = await _confirm(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert FakeConnection.instances[0].auth_hash == SECRET


@pytest.mark.parametrize("tplink_has_it", [True, False], ids=["from-tplink", "asked"])
async def test_reauth(
    hass: HomeAssistant,
    device: FakeSession,
    tplink_has_it: bool,  # noqa: FBT001 - parametrized
) -> None:
    """A device bound after it was added gets its login from TP-Link or the user."""
    del device
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ADDRESS,
        title="Desk Lamp",
        data={"address": ADDRESS, CONF_AUTH_HASH: None},
    )
    entry.add_to_hass(hass)
    if tplink_has_it:
        _tplink_entry(hass, secret=SECRET)
    result = await entry.start_reauth_flow(hass)
    if not tplink_has_it:
        assert result["step_id"] == "account"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"username": "a@example.com", "password": "pw"}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    expected = SECRET if tplink_has_it else account_secret("a@example.com", "pw")
    assert entry.data[CONF_AUTH_HASH] == base64.b64encode(expected).decode()
    assert entry.title == "Desk Lamp"


async def test_account_errors_are_translated(hass: HomeAssistant, device: FakeSession) -> None:
    """An unreachable device in the account step shows its own error."""
    result = await _confirm(hass, await _discover(hass, BOUND))
    assert result["step_id"] == "account"
    device.error = DeviceNotReachableError("no proxy")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"username": "a@example.com", "password": "pw"}
    )
    assert result["errors"] == {"base": "not_reachable"}
