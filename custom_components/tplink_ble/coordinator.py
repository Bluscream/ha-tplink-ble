"""Polls a device's state over Bluetooth."""

from __future__ import annotations

import logging
import random
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Final

from bleak.exc import BleakError
from homeassistant.components.bluetooth import async_last_service_info
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from kasa.exceptions import AuthenticationError, DeviceError, KasaException, SmartErrorCode

from .const import CONF_AUTH_HASH, CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL, DOMAIN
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
#: Doubling stops here (30 s x 2^10 is far beyond any update interval).
_MAX_DOUBLINGS = 10
#: Up to this share of a delay is added at random, so several devices on one
#: proxy do not all connect at the same moment.
_JITTER = 0.2
#: Logins rejected in a row before the user is asked for new credentials; the
#: login reports handshake trouble and wrong secrets alike.
_AUTH_FAILURES_FOR_REAUTH = 3

GRADUALLY: Final = "get_on_off_gradually_info"
PRESETS: Final = "get_preset_rules"
AUTO_UPDATE: Final = "get_auto_update_info"
CLOUD: Final = "get_connect_cloud_state"
TIME: Final = "get_device_time"
#: Read in the same session as the device info; each adds well under a second.
EXTRA_METHODS: Final = (GRADUALLY, PRESETS, AUTO_UPDATE, CLOUD, TIME)
#: Replies meaning the device does not know a method, as opposed to failing it once.
_UNSUPPORTED: Final = frozenset(
    {
        SmartErrorCode.UNKNOWN_METHOD_ERROR,
        SmartErrorCode.UNSUPPORTED_METHOD,
        SmartErrorCode.PROTOCOL_FORMAT_ERROR,
    }
)

CACHE_VERSION: Final = 1
#: Seconds to collect changes before writing the cache; it is also written on
#: shutdown and when the entry unloads.
_CACHE_SAVE_DELAY: Final = 60

type TplinkBleConfigEntry = ConfigEntry[TplinkBleCoordinator]
type Reading = tuple[dict[str, Any], dict[str, dict[str, Any]]]


def cache_key(entry_id: str) -> str:
    """Return the storage key of an entry's last poll."""
    return f"{DOMAIN}.{entry_id}"


def jittered(delay: float) -> float:
    """Return *delay* plus up to a fifth of it, at random."""
    return delay * (1 + random.random() * _JITTER)  # noqa: S311 - spreading load, not security


class _ReadBackError(Exception):
    """The change was sent, but reading the state back failed.

    Raised out of the connection's work, so the connection closes a session the
    failure may have left unusable.
    """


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
        #: Home Assistant's "Enable polling for changes" system option. Without
        #: polling, the state comes from commands reading it back.
        self.polling: bool = not entry.pref_disable_polling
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
        self._auth_failures = 0
        self._store: Store[dict[str, Any]] = Store(hass, CACHE_VERSION, cache_key(entry.entry_id))
        self._save_pending = False

    # Cache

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
        self._save_pending = False
        return {"info": self.data, "extras": self.extras}

    @callback
    def _schedule_save(self) -> None:
        # Re-arming the delay on every poll would postpone the write forever
        # at update intervals of a minute or less.
        if not self._save_pending:
            self._save_pending = True
            self._store.async_delay_save(self._snapshot, _CACHE_SAVE_DELAY)

    async def async_flush_cache(self) -> None:
        """Write the cache now; also drops the pending delayed write and its shutdown hook."""
        if self.data is not None:
            await self._store.async_save(self._snapshot())

    # Polling

    def _backoff(self) -> float:
        """Back off while the device stays unreachable.

        Each attempt keeps a Bluetooth proxy connecting for up to tens of
        seconds, and a connecting ESPHome proxy stops scanning: retrying a
        device out of range every 30 seconds starves the other devices of
        that proxy.
        """
        interval = self.update_interval.total_seconds() if self.update_interval else _RETRY_AFTER
        doublings = min(self._failures - 1, _MAX_DOUBLINGS)
        delay = min(_RETRY_AFTER * 2**doublings, max(interval, _RETRY_AFTER))
        return jittered(delay)

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            info, self.extras = await self.connection.run(self._read)
        except (KasaException, BleakError, TimeoutError) as ex:
            self._raise_for(ex)
        self._read_succeeded()
        return info

    def _raise_for(self, ex: Exception) -> None:
        """Raise the update error for a failed read: reauth, or retry with backoff."""
        if isinstance(ex, AuthenticationError):
            self._auth_failures += 1
        if self.needs_account():
            # Bound to an account since it was added: the device stops
            # answering the setup login instead of rejecting it.
            msg = "The device is now bound to a TP-Link account"
            raise ConfigEntryAuthFailed(msg) from ex
        if self._auth_failures >= _AUTH_FAILURES_FOR_REAUTH:
            raise ConfigEntryAuthFailed(str(ex)) from ex
        # Single failures are normal over Bluetooth, and a rejected login can
        # be handshake trouble: try again soon, then less often.
        self._failures += 1
        raise UpdateFailed(str(ex), retry_after=self._backoff()) from ex

    @callback
    def note_command_failure(self, ex: Exception) -> None:
        """Ask for a new login when a failed command shows the current one no longer works."""
        if isinstance(ex, AuthenticationError):
            self._auth_failures += 1
        if self.needs_account() or self._auth_failures >= _AUTH_FAILURES_FOR_REAUTH:
            self.config_entry.async_start_reauth(self.hass)

    @callback
    def _read_succeeded(self) -> None:
        self._failures = 0
        self._auth_failures = 0
        self._schedule_save()

    async def _read(self, session: BleSetupSession) -> Reading:
        return await _poll(session, self.extras)

    async def async_read_now(self) -> None:
        """Read the device on request (the Refresh button).

        While polling, this is a regular refresh. Without polling, a failed
        read is reported but does not make the entities unavailable: nothing
        else would read the device again, and commands to unavailable
        entities are dropped.
        """
        if self.polling:
            await self.async_refresh()
            if not self.last_update_success:
                raise _device_error(self.last_exception)
            return
        try:
            info, self.extras = await self.connection.run(self._read)
        except (KasaException, BleakError, TimeoutError) as ex:
            raise _device_error(ex) from ex
        self._read_succeeded()
        self.async_set_updated_data(info)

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

    # Changes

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

    async def async_update_device_info(
        self, build: Callable[[dict[str, Any]], dict[str, Any]]
    ) -> None:
        """Read the device info, then send ``set_device_info(build(info))`` in the same session.

        For changes derived from the device's current state, which the last
        poll may not reflect.
        """
        sent: dict[str, Any] = {}

        async def _send(session: BleSetupSession) -> None:
            sent.update(build(await session.get_device_info()))
            await session.query("set_device_info", sent)

        @callback
        def _merge() -> None:
            if self.data is not None:
                self.async_set_updated_data({**self.data, **sent})

        await self._async_change(_send, _merge)

    async def async_set_extra(
        self,
        getter: str,
        params: dict[str, Any] | Callable[[dict[str, Any]], dict[str, Any]],
    ) -> None:
        """Send the setter matching *getter*; *params* may be built from a fresh read of it."""
        setter = "set_" + getter.removeprefix("get_")
        sent: dict[str, Any] = {}

        async def _send(session: BleSetupSession) -> None:
            if callable(params):
                sent.update(params(await session.query(getter)))
            else:
                sent.update(params)
            await session.query(setter, sent)

        @callback
        def _merge() -> None:
            current = self.extras.get(getter, {})
            merged = {
                key: {**current[key], **value}
                if isinstance(value, dict) and isinstance(current.get(key), dict)
                else value
                for key, value in sent.items()
            }
            self.extras = {**self.extras, getter: {**current, **merged}}
            if self.data is not None:
                self.async_set_updated_data(self.data)

        await self._async_change(_send, _merge)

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

        async def _send_and_read(session: BleSetupSession) -> Reading:
            await send(session)
            try:
                return await self._read(session)
            except (KasaException, BleakError, TimeoutError) as ex:
                raise _ReadBackError(str(ex)) from ex

        try:
            info, self.extras = await self.connection.run(_send_and_read)
        except _ReadBackError as ex:
            # The change went through; the session is closed, show it merged.
            _LOGGER.debug("Reading back after a command failed: %s", ex)
            merge()
            return
        self._read_succeeded()
        self.async_set_updated_data(info)

    async def async_query(self, method: str, params: dict[str, Any] | None = None) -> None:
        """Send a request whose reply does not matter."""
        await self.connection.run(lambda session: session.query(method, params))


def _device_error(ex: BaseException | None) -> HomeAssistantError:
    return HomeAssistantError(
        translation_domain=DOMAIN,
        translation_key="device_error",
        translation_placeholders={"error": str(ex)},
    )


async def _poll(session: BleSetupSession, previous: dict[str, dict[str, Any]]) -> Reading:
    info = await session.get_device_info()
    extras: dict[str, dict[str, Any]] = {}
    for method in EXTRA_METHODS:
        try:
            extras[method] = await session.query(method)
        except AuthenticationError:
            raise
        except DeviceError as ex:
            # A method the device does not know is left out; one failing once
            # keeps its last reply, so its entity does not disappear.
            if ex.error_code not in _UNSUPPORTED and method in previous:
                extras[method] = previous[method]
            _LOGGER.debug("%s is not answered: %s", method, ex)
    return info, extras
