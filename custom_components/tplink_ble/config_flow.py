"""Add TP-Link devices to control them over Bluetooth."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import probatio
from bleak.exc import BleakError
from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_discovered_service_info,
    async_last_service_info,
)
from homeassistant.config_entries import SOURCE_REAUTH, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_ADDRESS, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from kasa.exceptions import AuthenticationError, KasaException

from .connection import DeviceConnection, DeviceNotReachableError
from .const import (
    CONF_AUTH_HASH,
    CONF_CONNECTION_MODE,
    CONF_SCAN_INTERVAL,
    DEFAULT_CONNECTION_MODE,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
    ConnectionMode,
)
from .credentials import account_secret, decode_secret, encode_secret, tplink_secret
from .kasa_ble import SERVICE_UUID, BleAdvertisement

if TYPE_CHECKING:
    from collections.abc import Mapping

    from homeassistant.config_entries import ConfigEntry

    from .kasa_ble import BleSetupSession

_LOGGER = logging.getLogger(__name__)


def _advertisement(info: BluetoothServiceInfoBleak) -> BleAdvertisement:
    return BleAdvertisement.from_service_data(info.service_data.get(SERVICE_UUID, b""))


def _skip_reason(info: BluetoothServiceInfoBleak) -> str | None:
    """Return why the device cannot be added, or None if it can.

    Devices still waiting for Wi-Fi setup are left to TP-Link Toolkit, which
    puts them on Wi-Fi; offering them here too would show two cards.
    """
    adv = _advertisement(info)
    if not adv.uses_srp_login:
        return "not_supported"
    if adv.needs_wifi:
        return "needs_wifi_setup"
    return None


async def _device_info(session: BleSetupSession) -> dict[str, Any]:
    return await session.get_device_info()


class TplinkBleConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add a TP-Link device found over Bluetooth."""

    VERSION = 1

    def __init__(self) -> None:
        """Start with no device selected."""
        self._address = ""
        self._name = ""
        self._bound = False

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:  # noqa: ARG004 - HA signature
        """Return the options flow."""
        return TplinkBleOptionsFlow()

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Handle a device found by the Bluetooth integration."""
        if reason := _skip_reason(discovery_info):
            return self.async_abort(reason=reason)
        await self.async_set_unique_id(discovery_info.address)
        self._abort_if_unique_id_configured()
        self._select(discovery_info)
        self.context["title_placeholders"] = {"name": self._name}
        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm adding a discovered device."""
        if user_input is not None:
            return await self.async_step_login()
        self._set_confirm_only()
        return self.async_show_form(
            step_id="bluetooth_confirm", description_placeholders={"name": self._name}
        )

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Let the user pick a device in range."""
        current = self._async_current_ids(include_ignore=False)
        candidates = {
            info.address: info
            for info in async_discovered_service_info(self.hass, connectable=True)
            if info.address not in current and _skip_reason(info) is None
        }
        if user_input is not None:
            info = candidates.get(user_input[CONF_ADDRESS])
            if info is None:
                return self.async_abort(reason="no_devices_found")
            await self.async_set_unique_id(info.address, raise_on_progress=False)
            self._abort_if_unique_id_configured()
            self._select(info)
            return await self.async_step_login()
        if not candidates:
            return self.async_abort(reason="no_devices_found")
        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_ADDRESS): probatio.In(
                        {addr: f"{info.name} ({addr})" for addr, info in candidates.items()}
                    )
                }
            ),
        )

    async def async_step_login(
        self,
        user_input: dict[str, Any] | None = None,  # noqa: ARG002 - HA step signature
    ) -> ConfigFlowResult:
        """Log in with the setup credentials, or TP-Link's stored account."""
        # The confirm card may have waited a while; the device may have been
        # bound to an account in the Tapo app since it was discovered.
        if (
            latest := async_last_service_info(self.hass, self._address, connectable=True)
        ) is not None:
            self._bound = _advertisement(latest).is_bound
        if not self._bound:
            return await self._async_try_create(None)
        if (secret := tplink_secret(self.hass, self._address)) is not None:
            return await self._async_try_create(secret, ask_on_failure=True)
        return await self.async_step_account()

    async def async_step_account(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the TP-Link account the device is bound to."""
        errors: dict[str, str] = {}
        if user_input is not None:
            secret = account_secret(user_input[CONF_USERNAME], user_input[CONF_PASSWORD])
            error = await self._async_validate(secret)
            if error is None:
                if self.source == SOURCE_REAUTH:
                    return self.async_update_reload_and_abort(
                        self._get_reauth_entry(),
                        data_updates={CONF_AUTH_HASH: encode_secret(secret)},
                    )
                return self._create(secret)
            errors["base"] = error
        return self.async_show_form(
            step_id="account",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_USERNAME): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.EMAIL)
                    ),
                    probatio.Required(CONF_PASSWORD): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.PASSWORD)
                    ),
                }
            ),
            errors=errors,
            description_placeholders={"name": self._name},
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Log in again after the device rejected its login, e.g. once bound to an account."""
        self._address = entry_data[CONF_ADDRESS]
        self._name = self._get_reauth_entry().title
        self.context["title_placeholders"] = {"name": self._name}
        # The login may have failed for a passing reason, or the device may
        # have been unbound again: try what is known before asking.
        info = async_last_service_info(self.hass, self._address, connectable=True)
        bound = (
            info is None or SERVICE_UUID not in info.service_data or _advertisement(info).is_bound
        )
        candidates: list[bytes | None] = []
        if not bound:
            candidates.append(None)
        for secret in (
            decode_secret(entry_data.get(CONF_AUTH_HASH)),
            tplink_secret(self.hass, self._address),
        ):
            if secret is not None and secret not in candidates:
                candidates.append(secret)
        for secret in candidates:
            if await self._async_validate(secret) is None:
                return self.async_update_reload_and_abort(
                    self._get_reauth_entry(),
                    data_updates={CONF_AUTH_HASH: encode_secret(secret)},
                )
        return await self.async_step_account()

    def _select(self, info: BluetoothServiceInfoBleak) -> None:
        self._address = info.address
        self._name = info.name
        self._bound = _advertisement(info).is_bound

    async def _async_try_create(
        self, secret: bytes | None, *, ask_on_failure: bool = False
    ) -> ConfigFlowResult:
        error = await self._async_validate(secret)
        if error is None:
            return self._create(secret)
        if ask_on_failure and error in ("invalid_auth", "no_answer"):
            return await self.async_step_account()
        return self.async_abort(reason=error)

    async def _async_validate(self, secret: bytes | None) -> str | None:
        """Log in once and read the device info; return an error key on failure."""
        connection = DeviceConnection(self.hass, self._address, secret, persistent=False)
        try:
            info = await connection.run(_device_info)
        except AuthenticationError as ex:
            _LOGGER.info("Login to %s was rejected: %s", self._name, ex)
            return "invalid_auth"
        except DeviceNotReachableError as ex:
            _LOGGER.info("Cannot reach %s: %s", self._name, ex)
            return "not_reachable"
        except (KasaException, BleakError, TimeoutError) as ex:
            # A device bound to another account stops answering instead of
            # rejecting the login, which looks the same as a weak signal.
            _LOGGER.info("Login to %s failed: %s", self._name, ex)
            return "no_answer" if secret is not None else "cannot_connect"
        finally:
            await connection.close()
        if self.source != SOURCE_REAUTH:
            self._name = str(info.get("nickname") or info.get("model") or self._name)
        return None

    def _create(self, secret: bytes | None) -> ConfigFlowResult:
        return self.async_create_entry(
            title=self._name,
            data={CONF_ADDRESS: self._address, CONF_AUTH_HASH: encode_secret(secret)},
        )


class TplinkBleOptionsFlow(OptionsFlow):
    """Choose how the device is connected and polled."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Show the options."""
        if user_input is not None:
            return self.async_create_entry(
                data={
                    CONF_CONNECTION_MODE: user_input[CONF_CONNECTION_MODE],
                    CONF_SCAN_INTERVAL: int(user_input[CONF_SCAN_INTERVAL]),
                }
            )
        options = self.config_entry.options
        schema = probatio.Schema(
            {
                probatio.Required(
                    CONF_CONNECTION_MODE,
                    default=options.get(CONF_CONNECTION_MODE, DEFAULT_CONNECTION_MODE),
                ): SelectSelector(
                    SelectSelectorConfig(
                        options=[mode.value for mode in ConnectionMode],
                        translation_key=CONF_CONNECTION_MODE,
                    )
                ),
                probatio.Required(
                    CONF_SCAN_INTERVAL,
                    default=options.get(
                        CONF_SCAN_INTERVAL, int(DEFAULT_SCAN_INTERVAL.total_seconds())
                    ),
                ): NumberSelector(
                    NumberSelectorConfig(
                        min=MIN_SCAN_INTERVAL.total_seconds(),
                        max=MAX_SCAN_INTERVAL.total_seconds(),
                        step=1,
                        unit_of_measurement="s",
                        mode=NumberSelectorMode.BOX,
                    )
                ),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
