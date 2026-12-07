"""Regression tests for the findings of the second audit."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.const import ATTR_ENTITY_ID, STATE_OFF, STATE_UNAVAILABLE
from homeassistant.exceptions import HomeAssistantError
from kasa.exceptions import AuthenticationError, KasaException, SmartErrorCode
from kasa.exceptions import TimeoutError as KasaTimeoutError
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.tplink_ble.connection import ConnectionClosedError, DeviceConnection
from custom_components.tplink_ble.const import DOMAIN
from custom_components.tplink_ble.coordinator import GRADUALLY

from .conftest import ADDRESS, BULB_INFO, MODULE, FakeSession, Stack
from .test_connection import _info
from .test_entities import LIGHT, _no_polling_entry, _setup

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from freezegun.api import FrozenDateTimeFactory
    from homeassistant.core import HomeAssistant


async def test_failed_refresh_without_polling_keeps_entities(
    hass: HomeAssistant, device: FakeSession
) -> None:
    """Finding 1: one failed Refresh made every entity unavailable for good."""
    entry = _no_polling_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    device.error = KasaException("one flaky read")
    with pytest.raises(HomeAssistantError, match="one flaky read"):
        await hass.services.async_call(
            "button", "press", {ATTR_ENTITY_ID: "button.desk_lamp_refresh"}, blocking=True
        )
    device.error = None
    assert hass.states.get(LIGHT).state != STATE_UNAVAILABLE
    await hass.services.async_call("light", "turn_off", {ATTR_ENTITY_ID: LIGHT}, blocking=True)
    assert hass.states.get(LIGHT).state == STATE_OFF


class _ReadBackTimesOut(FakeSession):
    fail_reads = False

    async def get_device_info(self) -> dict[str, Any]:
        if self.fail_reads:
            msg = "Timed out waiting for get_device_info"
            raise KasaTimeoutError(msg)
        return await super().get_device_info()


async def test_failed_read_back_closes_the_session(hass: HomeAssistant, stack: Stack) -> None:
    """Finding 2: a timed-out read-back left an unusable session for the next command."""
    stack.session = _ReadBackTimesOut(BULB_INFO)
    entry = _no_polling_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    stack.session.fail_reads = True
    await hass.services.async_call("light", "turn_off", {ATTR_ENTITY_ID: LIGHT}, blocking=True)
    # The change went through and is shown; the broken session is gone.
    assert hass.states.get(LIGHT).state == STATE_OFF
    assert not entry.runtime_data.connection.connected
    await hass.config_entries.async_unload(entry.entry_id)


async def test_single_rejected_login_retries(hass: HomeAssistant, device: FakeSession) -> None:
    """Finding 3: one handshake hiccup stopped polling and asked an unbound device for an account."""
    entry = await _setup(hass)
    coordinator = entry.runtime_data
    device.error = AuthenticationError("Login failed with error MAX_TRIES (5)")
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.config_entries.flow.async_progress_by_handler(DOMAIN) == []
    # Still polling: the next attempt is scheduled.
    assert coordinator._unsub_refresh is not None


async def test_backoff_does_not_overflow(hass: HomeAssistant, device: FakeSession) -> None:
    """Finding 6: after 1025 failures in a row the backoff raised OverflowError."""
    entry = await _setup(hass)
    coordinator = entry.runtime_data
    device.error = KasaException("gone")
    coordinator._failures = 5000
    await coordinator.async_refresh()
    assert getattr(coordinator.last_exception, "retry_after", None) == 300


async def test_failed_attempt_cannot_close_the_next_session(
    hass: HomeAssistant, stack: Stack
) -> None:
    """Finding 7: a failed attempt's late disconnect closed the next, healthy session."""
    conn = DeviceConnection(hass, ADDRESS, None, persistent=True)

    @asynccontextmanager
    async def _failing(_client: object, *, auth_hash: bytes | None) -> AsyncIterator[Any]:
        del auth_hash
        msg = "login failed"
        raise KasaException(msg)
        yield  # pragma: no cover - makes this a generator

    with patch(f"{MODULE}.open_session", _failing), pytest.raises(KasaException):
        await conn.run(_info)
    late_callback = stack.disconnected_callback
    with patch(f"{MODULE}.asyncio.sleep", AsyncMock()):
        await conn.run(_info)
    assert conn.connected
    late_callback(stack.client)
    await hass.async_block_till_done()
    assert conn.connected
    await conn.close()


@pytest.mark.usefixtures("device")
async def test_removed_entry_leaves_no_cache(
    hass: HomeAssistant, hass_storage: dict[str, Any], freezer: FrozenDateTimeFactory
) -> None:
    """Finding 8: the delayed cache write recreated the file after the entry was removed."""
    entry = await _setup(hass)
    key = f"{DOMAIN}.{entry.entry_id}"
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    freezer.tick(timedelta(seconds=61))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert key not in hass_storage


async def test_cache_is_written_with_short_intervals(
    hass: HomeAssistant,
    device: FakeSession,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Finding 8: polls every minute or faster kept postponing the cache write."""
    entry = await _setup(hass)
    key = f"{DOMAIN}.{entry.entry_id}"
    hass_storage.pop(key, None)
    for _ in range(3):
        device.info["brightness"] += 1
        await entry.runtime_data.async_refresh()
        freezer.tick(timedelta(seconds=30))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    assert key in hass_storage


async def test_cancelled_caller_is_not_the_one_cancelled(hass: HomeAssistant, stack: Stack) -> None:
    """Finding 5: closing the connection cancelled the automation that sent the command."""
    del stack
    conn = DeviceConnection(hass, ADDRESS, None, persistent=False)
    started = asyncio.Event()

    async def _slow(_session: Any) -> None:
        started.set()
        await asyncio.sleep(3600)

    steps: list[str] = []

    async def automation() -> None:
        steps.append("before")
        with pytest.raises(ConnectionClosedError):
            await conn.run(_slow)
        steps.append("after")

    task = asyncio.ensure_future(automation())
    await started.wait()
    await conn.close()
    await task
    assert steps == ["before", "after"]


async def test_extra_read_failing_once_keeps_its_entity(
    hass: HomeAssistant, device: FakeSession
) -> None:
    """Finding 14: one failed extra read dropped it, and its entity after a restart."""
    entry = await _setup(hass)
    coordinator = entry.runtime_data
    assert GRADUALLY in coordinator.extras
    original = device.query

    async def _flaky(method: str, params: Any = None) -> dict[str, Any]:
        if method == GRADUALLY:
            from kasa.exceptions import DeviceError  # noqa: PLC0415 - test-local

            msg = "busy"
            raise DeviceError(msg, error_code=SmartErrorCode.INTERNAL_UNKNOWN_ERROR)
        return await original(method, params)

    device.query = _flaky  # type: ignore[method-assign]
    await coordinator.async_refresh()
    assert GRADUALLY in coordinator.extras
