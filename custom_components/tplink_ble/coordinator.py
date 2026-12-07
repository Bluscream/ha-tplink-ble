"""Polls a device's state over Bluetooth."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Final

from bleak.exc import BleakError
from homeassistant.components.bluetooth import async_last_service_info
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from kasa.exceptions import AuthenticationError, DeviceError, KasaException

from .const import (
    CONF_AUTH_HASH,
    CONF_POLLING,
    CONF_SCAN_INTERVAL,
    DEFAULT_POLLING,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)
from .kasa_ble import SERVICE_UUID, BleAdvertisement

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant

    from .connection import DeviceConnection
    from .kasa_ble import BleSetupSession

_LOGGER = logging.getLogger(__name__)

#: Seconds until the next attempt after the first failed poll; doubles with
#: each further failure, up to the update interval.
_RETRY_AFTER = 30.0

GRADUALLY: Final = "get_on_off_gradually_info"
PRESETS: Final = "get_preset_rules"
AUTO_UPDATE: Final = "get_auto_update_info"
CLOUD: Final = "get_connect_cloud_state"
TIME: Final = "get_device_time"
#: Read in the same session as the device info; each adds well under a second.
EXTRA_METHODS: Final = (GRADUALLY, PRESETS, AUTO_UPDATE, CLOUD, TIME)

CACHE_VERSION: Final = 1
#: Seconds to collect changes before writing the cache; it is also written on shutdown.
_CACHE_SAVE_DELAY: Final = 60

type TplinkBleConfigEntry = ConfigEntry[TplinkBleCoordinator]


def cache_key(entry_id: str) -> str:
    """Return the storage key of an entry's last poll."""
    return f"{DOMAIN}.{entry_id}"


class TplinkBleCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Holds the device's last ``get_device_info`` reply.

    The replies to :data:`EXTRA_METHODS` are kept in :attr:`extras`, keyed by
    method; a method the device does not support is left out.
    """

    config_entry: TplinkBleConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: TplinkBleConfigEntry, connection: DeviceConnection
    ) -> None:
        """Poll at the interval chosen in the options, or not at all."""
        seconds = entry.options.get(CONF_SCAN_INTERVAL)
        #: Without polling, the state comes from commands reading it back.
        self.polling: bool = entry.options.get(CONF_POLLING, DEFAULT_POLLING)
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {entry.title}",
            update_interval=(
                (timedelta(seconds=seconds) if seconds else DEFAULT_SCAN_INTERVAL)
                if self.polling
                else None
            ),
        )
        self.connection = connection
        self.extras: dict[str, dict[str, Any]] = {}
        self._failures = 0
        self._store: Store[dict[str, Any]] = Store(hass, CACHE_VERSION, cache_key(entry.entry_id))

    async def async_load_cache(self) -> bool:
        """Start from the last poll of a previous run, if there is one.

        Setup then does not wait for a Bluetooth connection, which takes
        seconds. While polling, the entities stay unavailable until the first
        poll succeeds; without polling, the last known state is all there is,
        so it is shown until a command reads the device again.
        """
        cached = await self._store.async_load()
        if (
            not isinstance(cached, dict)
            or not isinstance(info := cached.get("info"), dict)
            or not isinstance(extras := cached.get("extras"), dict)
        ):
            return False
        self.data = info
        self.extras = extras
        self.last_update_success = not self.polling
        return True

    def _snapshot(self) -> dict[str, Any]:
        return {"info": self.data, "extras": self.extras}

    def _backoff(self) -> float:
        """Back off while the device stays unreachable.

        Each attempt keeps a Bluetooth proxy connecting for up to tens of
        seconds, and a connecting ESPHome proxy stops scanning: retrying a
        device out of range every 30 seconds starves the other devices of
        that proxy.
        """
        interval = self.update_interval.total_seconds() if self.update_interval else _RETRY_AFTER
        delay: float = _RETRY_AFTER * 2 ** (self._failures - 1)
        return min(delay, max(interval, _RETRY_AFTER))

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            info, self.extras = await self.connection.run(_poll)
        except AuthenticationError as ex:
            raise ConfigEntryAuthFailed(str(ex)) from ex
        except (KasaException, BleakError, TimeoutError) as ex:
            if self.needs_account():
                # Bound to an account since it was added: the device stops
                # answering the setup login instead of rejecting it.
                msg = "The device is now bound to a TP-Link account"
                raise ConfigEntryAuthFailed(msg) from ex
            # Single failures are normal over Bluetooth; try again soon rather
            # than leaving the device unavailable for a whole interval.
            self._failures += 1
            raise UpdateFailed(str(ex), retry_after=self._backoff()) from ex
        self._failures = 0
        self._store.async_delay_save(self._snapshot, _CACHE_SAVE_DELAY)
        return info

    def needs_account(self) -> bool:
        """Return whether the device advertises an account it has no login for."""
        if self.config_entry.data.get(CONF_AUTH_HASH):
            return False
        info = async_last_service_info(
            self.hass, self.config_entry.data[CONF_ADDRESS], connectable=True
        )
        if info is None or SERVICE_UUID not in info.service_data:
            return False
        return BleAdvertisement.from_service_data(info.service_data[SERVICE_UUID]).is_bound

    async def async_set_device_info(self, params: dict[str, Any]) -> None:
        """Change the device and show the change right away.

        While polling, the new values are merged into the last reply; the next
        poll reads the device again. Without polling, the device is read back
        in the same session, which costs well under a second.
        """

        @callback
        def _merge() -> None:
            if self.data is not None:
                self.async_set_updated_data({**self.data, **params})

        await self._async_change(lambda session: session.query("set_device_info", params), _merge)

    async def async_set_extra(self, getter: str, params: dict[str, Any]) -> None:
        """Send the setter matching *getter* and merge *params* into its last reply."""
        setter = "set_" + getter.removeprefix("get_")

        @callback
        def _merge() -> None:
            current = self.extras.get(getter, {})
            merged = {
                key: {**current[key], **value}
                if isinstance(value, dict) and isinstance(current.get(key), dict)
                else value
                for key, value in params.items()
            }
            self.extras = {**self.extras, getter: {**current, **merged}}
            if self.data is not None:
                self.async_set_updated_data(self.data)

        await self._async_change(lambda session: session.query(setter, params), _merge)

    async def _async_change(
        self,
        send: Callable[[BleSetupSession], Awaitable[Any]],
        merge: Callable[[], None],
    ) -> None:
        """Send a change; show it from a read-back without polling, else by merging."""
        if self.polling:
            await self.connection.run(send)
            merge()
            return

        async def _send_and_read(
            session: BleSetupSession,
        ) -> tuple[dict[str, Any], dict[str, dict[str, Any]]] | None:
            await send(session)
            try:
                return await _poll(session)
            except (KasaException, BleakError, TimeoutError) as ex:
                # The change went through; only the read-back failed.
                _LOGGER.debug("Reading back after a command failed: %s", ex)
                return None

        result = await self.connection.run(_send_and_read)
        if result is None:
            merge()
            return
        info, self.extras = result
        self._failures = 0
        self._store.async_delay_save(self._snapshot, _CACHE_SAVE_DELAY)
        self.async_set_updated_data(info)

    async def async_query(self, method: str, params: dict[str, Any] | None = None) -> None:
        """Send a request whose reply does not matter."""
        await self.connection.run(lambda session: session.query(method, params))


async def _poll(session: BleSetupSession) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    info = await session.get_device_info()
    extras: dict[str, dict[str, Any]] = {}
    for method in EXTRA_METHODS:
        try:
            extras[method] = await session.query(method)
        except AuthenticationError:
            raise
        except DeviceError as ex:
            # Not every device has every feature; connection errors still fail the poll.
            _LOGGER.debug("%s is not answered: %s", method, ex)
    return info, extras
