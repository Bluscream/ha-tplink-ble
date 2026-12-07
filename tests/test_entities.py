"""Tests for the light, restart button and signal sensor."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
from homeassistant.components.light import ColorMode
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_ENTITY_ID, STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from kasa.exceptions import AuthenticationError, KasaException
from kasa.exceptions import TimeoutError as KasaTimeoutError
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.tplink_ble.const import CONF_AUTH_HASH, DOMAIN
from custom_components.tplink_ble.light import to_percent

from .conftest import (
    ADDRESS,
    BOUND,
    BULB_INFO,
    UNBOUND,
    FakeConnection,
    FakeSession,
    inject,
    make_service_info,
)

if TYPE_CHECKING:
    from freezegun.api import FrozenDateTimeFactory
    from homeassistant.core import HomeAssistant

LIGHT = "light.desk_lamp"


async def _setup(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ADDRESS,
        title="Desk Lamp",
        data={"address": ADDRESS, CONF_AUTH_HASH: None},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _light(hass: HomeAssistant, service: str, **data: object) -> None:
    await hass.services.async_call("light", service, {ATTR_ENTITY_ID: LIGHT, **data}, blocking=True)


@pytest.mark.usefixtures("device")
async def test_device_and_light_state(hass: HomeAssistant) -> None:
    """The bulb is its own device, with its Bluetooth address and firmware."""
    entry = await _setup(hass)
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, ADDRESS), entry.entry_id)
    assert device is not None
    assert (dr.CONNECTION_BLUETOOTH, ADDRESS) in device.connections
    assert (device.model, device.sw_version) == ("L430C", "1.0.9")
    state = hass.states.get(LIGHT)
    assert state.state == STATE_ON
    assert state.attributes["brightness"] == 102
    assert state.attributes["color_mode"] == ColorMode.COLOR_TEMP
    assert state.attributes["color_temp_kelvin"] == 2700
    assert set(state.attributes["supported_color_modes"]) == {ColorMode.HS, ColorMode.COLOR_TEMP}


async def test_light_commands(hass: HomeAssistant, device: FakeSession) -> None:
    """Commands send the full change and show it without another poll."""
    await _setup(hass)
    await _light(hass, "turn_on", brightness=3)
    assert device.queries[-1] == ("set_device_info", {"device_on": True, "brightness": 1})
    assert hass.states.get(LIGHT).attributes["brightness"] == 3

    await _light(hass, "turn_on", hs_color=(120, 50))
    assert device.queries[-1][1] == {
        "device_on": True,
        "hue": 120,
        "saturation": 50,
        "color_temp": 0,
    }
    assert hass.states.get(LIGHT).attributes["color_mode"] == ColorMode.HS

    await _light(hass, "turn_on", color_temp_kelvin=9000)
    assert device.queries[-1][1] == {"device_on": True, "color_temp": 6500}

    await _light(hass, "turn_off")
    assert device.queries[-1][1] == {"device_on": False}
    assert hass.states.get(LIGHT).state == STATE_OFF


async def test_command_errors_are_translated(hass: HomeAssistant, device: FakeSession) -> None:
    """A failed command is reported with a translated error."""
    await _setup(hass)
    device.error = KasaException("link lost")
    with pytest.raises(HomeAssistantError, match="link lost"):
        await _light(hass, "turn_off")


async def test_restart_button(hass: HomeAssistant, device: FakeSession) -> None:
    """The restart button stays usable while the device does not answer polls."""
    await _setup(hass)
    entity_id = "button.desk_lamp_restart"
    entry = er.async_get(hass).async_get(entity_id)
    assert entry is not None
    assert entry.entity_category == "diagnostic"
    await hass.services.async_call("button", "press", {ATTR_ENTITY_ID: entity_id}, blocking=True)
    assert device.rebooted == [1]


async def test_unavailable_when_polls_fail(hass: HomeAssistant, device: FakeSession) -> None:
    """A device that stops answering is unavailable, except its restart button."""
    entry = await _setup(hass)
    device.error = KasaException("gone")
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(LIGHT).state == STATE_UNAVAILABLE
    assert hass.states.get("button.desk_lamp_restart").state != STATE_UNAVAILABLE


async def test_setup_retries_and_unload_closes(hass: HomeAssistant, device: FakeSession) -> None:
    """A device out of range retries setup; unloading closes the connection."""
    device.error = KasaException("out of range")
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=ADDRESS, data={"address": ADDRESS, CONF_AUTH_HASH: None}
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert FakeConnection.instances[-1].closed

    device.error = None
    await hass.config_entries.async_reload(entry.entry_id)
    assert entry.state is ConfigEntryState.LOADED
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert FakeConnection.instances[-1].closed


def test_to_percent() -> None:
    """Brightness converts to at least 1 percent."""
    assert [to_percent(v) for v in (1, 3, 128, 255)] == [1, 1, 50, 100]


async def test_rejected_login_starts_reauth(hass: HomeAssistant, device: FakeSession) -> None:
    """Rejected logins in a row ask the user to log in again instead of retrying forever.

    Regression: a single rejection, which can be handshake trouble, already
    stopped polling for good.
    """
    entry = await _setup(hass)
    device.error = AuthenticationError("rejected")
    for _ in range(2):
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()
        assert hass.config_entries.flow.async_progress_by_handler(DOMAIN) == []
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["context"]["source"] for flow in flows] == ["reauth"]


async def test_newly_bound_device_starts_reauth(hass: HomeAssistant, device: FakeSession) -> None:
    """A device bound since it was added stops answering the setup login."""
    entry = await _setup(hass)
    inject(hass, make_service_info(BOUND))
    await hass.async_block_till_done()
    device.error = KasaTimeoutError("no answer")
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["context"]["source"] for flow in flows] == ["reauth"]


async def test_failed_poll_is_retried_soon(hass: HomeAssistant, device: FakeSession) -> None:
    """Regression: one failed poll left the light unusable for a whole interval."""
    entry = await _setup(hass)
    coordinator = entry.runtime_data
    device.error = KasaException("busy")
    await coordinator.async_refresh()
    assert coordinator._retry_after is None  # consumed when the next poll was scheduled
    assert coordinator._unsub_refresh is not None
    # The next attempt is due in 30 s, not after the 5 min interval.
    due = coordinator._unsub_refresh  # a TimerHandle-like cancel callback
    assert due is not None
    assert coordinator.last_exception is not None
    assert getattr(coordinator.last_exception, "retry_after", None) == 30


async def test_startup_does_not_wait_for_bluetooth(
    hass: HomeAssistant, device: FakeSession, hass_storage: dict[str, Any]
) -> None:
    """With the last poll cached, setup finishes without connecting first."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ADDRESS,
        title="Desk Lamp",
        data={"address": ADDRESS, CONF_AUTH_HASH: None},
    )
    hass_storage[f"{DOMAIN}.{entry.entry_id}"] = {
        "version": 1,
        "key": f"{DOMAIN}.{entry.entry_id}",
        "data": {"info": dict(BULB_INFO), "extras": {}},
    }
    device.error = KasaException("still connecting")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    # Known from the cache, but not shown as current until a poll succeeds.
    assert hass.states.get(LIGHT).state == STATE_UNAVAILABLE

    device.error = None
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(LIGHT).state == STATE_ON


@pytest.mark.usefixtures("device")
async def test_poll_is_cached_and_removed_with_the_entry(
    hass: HomeAssistant, hass_storage: dict[str, Any], freezer: FrozenDateTimeFactory
) -> None:
    """A successful poll is stored for the next start and deleted on removal."""
    entry = await _setup(hass)
    key = f"{DOMAIN}.{entry.entry_id}"
    freezer.tick(timedelta(seconds=61))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass_storage[key]["data"]["info"]["model"] == "L430C"
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert key not in hass_storage


async def test_refresh_button(hass: HomeAssistant, device: FakeSession) -> None:
    """The refresh button reads the device now and reports a failed read."""
    await _setup(hass)
    entity_id = "button.desk_lamp_refresh"
    reads = device.reads
    device.info["device_on"] = False
    await hass.services.async_call("button", "press", {ATTR_ENTITY_ID: entity_id}, blocking=True)
    assert device.reads == reads + 1
    assert hass.states.get(LIGHT).state == STATE_OFF
    device.error = KasaException("out of range")
    with pytest.raises(HomeAssistantError, match="out of range"):
        await hass.services.async_call(
            "button", "press", {ATTR_ENTITY_ID: entity_id}, blocking=True
        )
    # Still usable, so it can be pressed again.
    assert hass.states.get(entity_id).state != STATE_UNAVAILABLE


def _no_polling_entry(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ADDRESS,
        title="Desk Lamp",
        data={"address": ADDRESS, CONF_AUTH_HASH: None},
        # Home Assistant's "Enable polling for changes" system option, off.
        pref_disable_polling=True,
    )
    entry.add_to_hass(hass)
    return entry


async def test_without_polling_commands_read_back(hass: HomeAssistant, device: FakeSession) -> None:
    """Without polling, nothing is read on a schedule; a command reads the device back."""
    entry = _no_polling_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = entry.runtime_data
    assert coordinator.update_interval is None
    # Changed outside Home Assistant, e.g. in the Tapo app.
    device.info["hue"] = 200
    device.info["color_temp"] = 0
    reads = device.reads
    await _light(hass, "turn_on", brightness=3)
    # Read back in the same session: the outside change shows up too.
    assert device.reads == reads + 1
    state = hass.states.get(LIGHT)
    assert state.attributes["color_mode"] == ColorMode.HS
    assert state.attributes["hs_color"][0] == 200


async def test_without_polling_restart_shows_the_saved_state(
    hass: HomeAssistant, device: FakeSession, hass_storage: dict[str, Any]
) -> None:
    """Without polling, a restart neither waits for nor starts a connection."""
    entry = _no_polling_entry(hass)
    hass_storage[f"{DOMAIN}.{entry.entry_id}"] = {
        "version": 1,
        "key": f"{DOMAIN}.{entry.entry_id}",
        "data": {"info": dict(BULB_INFO), "extras": {}},
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert device.reads == 0
    assert hass.states.get(LIGHT).state == STATE_ON


async def test_unreachable_device_backs_off(hass: HomeAssistant, device: FakeSession) -> None:
    """Regression: retrying every 30 s kept a proxy connecting and not scanning."""
    entry = await _setup(hass)
    coordinator = entry.runtime_data
    device.error = KasaException("connection failed")
    delays = []
    for _ in range(6):
        await coordinator.async_refresh()
        delays.append(getattr(coordinator.last_exception, "retry_after", None))
    # Doubling from 30 s, capped at the 5 minute update interval.
    assert delays == [30, 60, 120, 240, 300, 300]

    device.error = None
    await coordinator.async_refresh()
    device.error = KasaException("once more")
    await coordinator.async_refresh()
    assert getattr(coordinator.last_exception, "retry_after", None) == 30


async def test_signal_sensor_follows_advertisements(
    hass: HomeAssistant, device: FakeSession
) -> None:
    """The signal sensor updates from advertisements, also when polls fail."""
    inject(hass, make_service_info(UNBOUND, rssi=-70))
    await hass.async_block_till_done()
    entry = await _setup(hass)
    entity_id = "sensor.desk_lamp_bluetooth_signal"
    er.async_get(hass).async_update_entity(entity_id, disabled_by=None)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "-70"
    coordinator = hass.config_entries.async_entries(DOMAIN)[0].runtime_data
    # Only the signal changed: HA records it but calls no callback, so the
    # next poll picks it up, also a failed one.
    inject(hass, make_service_info(UNBOUND, rssi=-55))
    device.error = KasaException("gone")
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "-55"
    # A changed advertisement arrives directly.
    inject(hass, make_service_info(BOUND, rssi=-50))
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "-50"
