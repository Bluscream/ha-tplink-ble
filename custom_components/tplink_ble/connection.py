"""A Bluetooth session with one device, opened on demand or held open."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from contextlib import AsyncExitStack
from typing import TYPE_CHECKING, TypeVar

from bleak.exc import BleakError
from bleak_retry_connector import BleakClientWithServiceCache, establish_connection
from homeassistant.components.bluetooth import async_ble_device_from_address
from kasa.exceptions import AuthenticationError, DeviceError, KasaException

from .const import DOMAIN, IDLE_DISCONNECT, SESSION_GAP
from .kasa_ble import BleSetupSession, open_session

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from bleak import BleakClient
    from bleak.backends.device import BLEDevice
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

_T = TypeVar("_T")

#: Connection attempts per request; each can take up to 20 s.
_CONNECT_ATTEMPTS = 2


class DeviceNotReachableError(KasaException):
    """No connectable Bluetooth adapter or proxy can reach the device."""


class ConnectionClosedError(KasaException):
    """The connection was closed for good, e.g. because the entry unloaded."""


def _last_closed(hass: HomeAssistant) -> dict[str, float]:
    """Return when each device's last session ended, shared by all users of it.

    The config flow, the entry and its reloads each have their own connection
    object, but the device's need for a pause between sessions is the same.
    """
    closed: dict[str, float] = hass.data.setdefault(f"{DOMAIN}_last_closed", {})
    return closed


class DeviceConnection:
    """Serialised access to one device's Bluetooth session.

    The device serves one connection at a time and takes seconds to connect
    to, so the session is reused while requests keep coming. In on-demand mode
    it is closed after ``IDLE_DISCONNECT`` seconds without requests, freeing
    the proxy slot and letting the Tapo app connect; in persistent mode it is
    kept open. A failed or cancelled request closes the session, so the next
    one starts afresh.

    Every opened session gets a new generation number. Closing because of an
    idle timeout or a dropped link only applies to the generation it was meant
    for, so it cannot tear down a session opened in the meantime.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        address: str,
        auth_hash: bytes | None,
        *,
        persistent: bool,
    ) -> None:
        """Prepare a connection to *address*; nothing is opened yet."""
        self._hass = hass
        self._address = address
        self._auth_hash = auth_hash
        self._persistent = persistent
        self._lock = asyncio.Lock()
        self._stack: AsyncExitStack | None = None
        self._session: BleSetupSession | None = None
        self._generation = 0
        self._idle: asyncio.TimerHandle | None = None
        self._closed = False
        self._work: asyncio.Task[object] | None = None

    @property
    def connected(self) -> bool:
        """Return whether a session is open."""
        return self._session is not None

    @property
    def closed(self) -> bool:
        """Return whether the connection was closed for good."""
        return self._closed

    async def run(self, work: Callable[[BleSetupSession], Awaitable[_T]]) -> _T:
        """Run *work* with a logged-in session, connecting if needed.

        The work runs in a task of its own, so closing the connection cancels
        only it: the caller (an automation, say) gets ``ConnectionClosedError``
        instead of being cancelled itself.
        """
        async with self._lock:
            if self._closed:
                msg = f"The connection to {self._address} is closed"
                raise ConnectionClosedError(msg)
            self._cancel_idle()
            task: asyncio.Task[_T] = asyncio.create_task(self._run(work))
            self._work = task
            try:
                return await task
            except asyncio.CancelledError:
                if task.cancelled():
                    # Cancelled before it started, the work never closed the
                    # session itself; a cut-off request leaves it unusable.
                    await asyncio.shield(self._close())
                current = asyncio.current_task()
                if self.closed and task.cancelled() and not (current and current.cancelling()):
                    msg = f"The connection to {self._address} was closed"
                    raise ConnectionClosedError(msg) from None
                raise
            finally:
                self._work = None
                self._schedule_idle()

    async def _run(self, work: Callable[[BleSetupSession], Awaitable[_T]]) -> _T:
        try:
            session = await self._ensure_session()
            return await work(session)
        except DeviceError as ex:
            # The device answered and refused (a bad parameter, say): the link
            # is fine. A rejected login is different, the session is not set up.
            if isinstance(ex, AuthenticationError):
                await asyncio.shield(self._close())
            raise
        except BaseException:
            # Includes cancellation: a request cut off mid-write leaves the
            # link unusable.
            await asyncio.shield(self._close())
            raise

    async def close(self) -> None:
        """Close the session for good, e.g. when the entry unloads.

        A request in progress, which may be waiting for a connection, is
        cancelled rather than waited for.
        """
        self._closed = True
        self._cancel_idle()
        if self._work is not None:
            self._work.cancel()
        async with self._lock:
            await self._close()

    async def _close_generation(self, generation: int) -> None:
        """Close the session if it is still the one this was scheduled for."""
        async with self._lock:
            if self._generation == generation:
                await self._close()

    async def _ensure_session(self) -> BleSetupSession:
        if self._session is not None:
            return self._session
        closed_at = _last_closed(self._hass).get(self._address)
        if closed_at is not None:
            wait = closed_at + SESSION_GAP - self._hass.loop.time()
            if wait > 0:
                await asyncio.sleep(wait)
        device = self._ble_device()
        if device is None:
            msg = f"No Bluetooth adapter or proxy can reach {self._address}"
            raise DeviceNotReachableError(msg)
        started = self._hass.loop.time()
        # Taken before connecting: a failed attempt's late disconnect callback
        # must not match the next attempt's session.
        self._generation += 1
        generation = self._generation
        stack = AsyncExitStack()
        try:
            client = await establish_connection(
                BleakClientWithServiceCache,
                device,
                self._address,
                disconnected_callback=lambda _client: self._on_disconnected(generation),
                max_attempts=_CONNECT_ATTEMPTS,
                ble_device_callback=lambda: self._ble_device() or device,
            )
            stack.push_async_callback(_disconnect, client)
            session = await stack.enter_async_context(
                open_session(client, auth_hash=self._auth_hash)
            )
        except BleakError as ex:
            await self._abandon(stack)
            msg = f"Could not connect to {self._address}: {ex}"
            raise DeviceNotReachableError(msg) from ex
        except BaseException:
            await self._abandon(stack)
            raise
        _LOGGER.debug("Connected to %s in %.1f s", self._address, self._hass.loop.time() - started)
        self._stack, self._session = stack, session
        return session

    def _ble_device(self) -> BLEDevice | None:
        return async_ble_device_from_address(self._hass, self._address, connectable=True)

    async def _abandon(self, stack: AsyncExitStack) -> None:
        """Clean up a connection attempt that failed; it counts as a session."""
        try:
            with contextlib.suppress(KasaException, BleakError, TimeoutError):
                await asyncio.shield(stack.aclose())
        finally:
            # The pause between sessions counts from the end of the disconnect.
            _last_closed(self._hass)[self._address] = self._hass.loop.time()

    async def _close(self) -> None:
        stack, self._stack, self._session = self._stack, None, None
        if stack is None:
            return
        try:
            with contextlib.suppress(KasaException, BleakError, TimeoutError):
                await stack.aclose()
        finally:
            _last_closed(self._hass)[self._address] = self._hass.loop.time()
        _LOGGER.debug("Disconnected from %s", self._address)

    def _on_disconnected(self, generation: int) -> None:
        # The device or proxy dropped the link, e.g. because it restarts:
        # forget that session so the next request reconnects.
        self._hass.async_create_task(self._close_generation(generation), eager_start=False)

    def _schedule_idle(self) -> None:
        if self._persistent or self._session is None or self._closed:
            return
        generation = self._generation
        self._idle = self._hass.loop.call_later(
            IDLE_DISCONNECT,
            lambda: self._hass.async_create_task(
                self._close_generation(generation), eager_start=False
            ),
        )

    def _cancel_idle(self) -> None:
        if self._idle is not None:
            self._idle.cancel()
            self._idle = None


async def _disconnect(client: BleakClient) -> None:
    with contextlib.suppress(BleakError, TimeoutError):
        await client.disconnect()
