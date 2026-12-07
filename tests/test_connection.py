"""Tests for holding and dropping the Bluetooth session."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from bleak.exc import BleakError
from kasa.exceptions import KasaException

from custom_components.tplink_ble import connection as connection_module
from custom_components.tplink_ble.connection import (
    ConnectionClosedError,
    DeviceConnection,
    DeviceNotReachableError,
)

from .conftest import ADDRESS, FakeSession

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Generator

    from homeassistant.core import HomeAssistant

MODULE = "custom_components.tplink_ble.connection"


class Stack:
    """Patched Bluetooth stack: counts connections and sessions."""

    def __init__(self) -> None:
        """Start with a reachable device."""
        self.device: object | None = object()
        self.connects = 0
        self.sessions_open = 0
        self.client = MagicMock()
        self.client.disconnect = AsyncMock()
        self.session = FakeSession({"model": "L430C"})
        self.auth_hash: bytes | None = None
        self.disconnected_callback: Any = None

    async def establish(self, _cls: object, _device: object, _name: str, **kwargs: Any) -> Any:
        """Stand in for bleak_retry_connector.establish_connection."""
        self.connects += 1
        self.disconnected_callback = kwargs["disconnected_callback"]
        return self.client

    @asynccontextmanager
    async def open_session(self, client: object, *, auth_hash: bytes | None) -> AsyncIterator[Any]:
        """Stand in for kasa_ble.open_session."""
        assert client is self.client
        self.auth_hash = auth_hash
        self.sessions_open += 1
        try:
            yield self.session
        finally:
            self.sessions_open -= 1


@pytest.fixture
def stack() -> Generator[Stack]:
    """Patch device lookup, connection and login."""
    fake = Stack()
    with (
        patch(f"{MODULE}.async_ble_device_from_address", lambda *_a, **_k: fake.device),
        patch(f"{MODULE}.establish_connection", fake.establish),
        patch(f"{MODULE}.open_session", fake.open_session),
    ):
        yield fake


async def _info(session: Any) -> dict[str, Any]:
    result: dict[str, Any] = await session.get_device_info()
    return result


async def test_session_is_reused(hass: HomeAssistant, stack: Stack) -> None:
    """Requests close together share one connection and login."""
    conn = DeviceConnection(hass, ADDRESS, b"s" * 32, persistent=False)
    await conn.run(_info)
    await conn.run(_info)
    assert stack.connects == 1
    assert stack.auth_hash == b"s" * 32
    await conn.close()
    assert stack.sessions_open == 0
    stack.client.disconnect.assert_awaited_once()


async def test_on_demand_disconnects_when_idle(hass: HomeAssistant, stack: Stack) -> None:
    """An on-demand connection frees the proxy slot after the idle time."""
    with patch.object(connection_module, "IDLE_DISCONNECT", 0):
        conn = DeviceConnection(hass, ADDRESS, None, persistent=False)
        await conn.run(_info)
        await asyncio.sleep(0)
        await hass.async_block_till_done()
    assert not conn.connected
    assert stack.sessions_open == 0


@pytest.mark.usefixtures("stack")
async def test_persistent_stays_connected(hass: HomeAssistant) -> None:
    """A persistent connection is not closed when idle."""
    with patch.object(connection_module, "IDLE_DISCONNECT", 0):
        conn = DeviceConnection(hass, ADDRESS, None, persistent=True)
        await conn.run(_info)
        await asyncio.sleep(0)
        await hass.async_block_till_done()
    assert conn.connected
    await conn.close()


async def test_failure_closes_and_next_request_reconnects(
    hass: HomeAssistant, stack: Stack
) -> None:
    """After a failed request the session is not reused; reconnecting waits a moment."""
    conn = DeviceConnection(hass, ADDRESS, None, persistent=True)
    stack.session.error = KasaException("broken")
    with pytest.raises(KasaException):
        await conn.run(_info)
    assert not conn.connected
    stack.session.error = None
    sleeps: list[float] = []

    async def _sleep(delay: float) -> None:
        sleeps.append(delay)

    with patch(f"{MODULE}.asyncio.sleep", _sleep):
        await conn.run(_info)
    assert stack.connects == 2
    # The device rejects a login right after a session ended.
    assert len(sleeps) == 1
    assert 4 < sleeps[0] <= 5
    await conn.close()


async def test_dropped_link_reconnects(hass: HomeAssistant, stack: Stack) -> None:
    """A device dropping the link, e.g. when it restarts, forgets the session."""
    conn = DeviceConnection(hass, ADDRESS, None, persistent=True)
    await conn.run(_info)
    stack.disconnected_callback(stack.client)
    await hass.async_block_till_done()
    assert not conn.connected


async def test_unreachable(hass: HomeAssistant, stack: Stack) -> None:
    """No adapter or proxy in range."""
    stack.device = None
    conn = DeviceConnection(hass, ADDRESS, None, persistent=False)
    with pytest.raises(DeviceNotReachableError, match="No Bluetooth adapter"):
        await conn.run(_info)


@pytest.mark.usefixtures("stack")
async def test_connect_errors_are_wrapped(hass: HomeAssistant) -> None:
    """Bleak errors, e.g. no free proxy slot, mean the device is not reachable."""

    async def _fail(*_args: object, **_kwargs: object) -> None:
        msg = "no free slot"
        raise BleakError(msg)

    with patch(f"{MODULE}.establish_connection", _fail):
        conn = DeviceConnection(hass, ADDRESS, None, persistent=False)
        with pytest.raises(DeviceNotReachableError, match="no free slot"):
            await conn.run(_info)


async def test_stale_close_does_not_kill_a_new_session(hass: HomeAssistant, stack: Stack) -> None:
    """Regression: a close queued for a dropped link tore down the next session."""
    conn = DeviceConnection(hass, ADDRESS, None, persistent=True)
    await conn.run(_info)
    old_callback = stack.disconnected_callback
    stack.session.error = KasaException("dropped")
    with pytest.raises(KasaException):
        await conn.run(_info)
    stack.session.error = None
    with patch(f"{MODULE}.asyncio.sleep", AsyncMock()):
        await conn.run(_info)
    assert conn.connected
    # The old link's late disconnect callback must not close the new session.
    old_callback(stack.client)
    await hass.async_block_till_done()
    assert conn.connected
    await conn.close()


async def test_run_after_close_is_refused(hass: HomeAssistant, stack: Stack) -> None:
    """Regression: a late request after unload reconnected and held the device."""
    conn = DeviceConnection(hass, ADDRESS, None, persistent=True)
    await conn.run(_info)
    await conn.close()
    with pytest.raises(ConnectionClosedError):
        await conn.run(_info)
    assert stack.connects == 1


async def test_close_cancels_a_pending_connect(hass: HomeAssistant, stack: Stack) -> None:
    """Regression: unloading waited for a slow connect to finish."""
    started = asyncio.Event()

    async def _slow(*_args: object, **_kwargs: object) -> None:
        started.set()
        await asyncio.sleep(3600)

    with patch(f"{MODULE}.establish_connection", _slow):
        conn = DeviceConnection(hass, ADDRESS, None, persistent=False)
        request = asyncio.ensure_future(conn.run(_info))
        await started.wait()
        async with asyncio.timeout(1):
            await conn.close()
        with pytest.raises(asyncio.CancelledError):
            await request
    assert stack.sessions_open == 0


async def test_cancelled_request_closes_the_session(hass: HomeAssistant, stack: Stack) -> None:
    """A request cut off mid-way leaves the link unusable, so it is closed."""
    conn = DeviceConnection(hass, ADDRESS, None, persistent=True)
    await conn.run(_info)

    async def _hang(_session: Any) -> None:
        await asyncio.sleep(3600)

    request = asyncio.ensure_future(conn.run(_hang))
    await asyncio.sleep(0)
    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await request
    assert not conn.connected
    assert stack.sessions_open == 0


@pytest.mark.usefixtures("stack")
async def test_gap_is_kept_across_connections_and_failed_logins(hass: HomeAssistant) -> None:
    """The pause before a login applies per device, also after a failed attempt."""
    first = DeviceConnection(hass, ADDRESS, None, persistent=False)

    @asynccontextmanager
    async def _failing(_client: object, *, auth_hash: bytes | None) -> AsyncIterator[Any]:
        del auth_hash
        msg = "login failed"
        raise KasaException(msg)
        yield  # pragma: no cover - makes this a generator

    with patch(f"{MODULE}.open_session", _failing), pytest.raises(KasaException):
        await first.run(_info)
    sleeps: list[float] = []

    async def _sleep(delay: float) -> None:
        sleeps.append(delay)

    second = DeviceConnection(hass, ADDRESS, None, persistent=False)
    with patch(f"{MODULE}.asyncio.sleep", _sleep):
        await second.run(_info)
    assert len(sleeps) == 1
    assert 4 < sleeps[0] <= 5
    await second.close()
