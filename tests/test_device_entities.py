"""Tests for the entities beyond the light: settings, diagnostics and factory reset."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from homeassistant.const import ATTR_ENTITY_ID, STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from kasa.exceptions import KasaException, _ConnectionError
from kasa.exceptions import TimeoutError as KasaTimeoutError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.tplink_ble.const import CONF_AUTH_HASH, DOMAIN

from .conftest import ADDRESS, FakeSession

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

#: Entities disabled by default, enabled here to test them.
_DISABLED = (
    "button.desk_lamp_factory_reset",
    "sensor.desk_lamp_signal_strength",
    "sensor.desk_lamp_ssid",
    "sensor.desk_lamp_device_time",
)


async def _setup(hass: HomeAssistant, *, enable_all: bool = True) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ADDRESS,
        title="Desk Lamp",
        data={"address": ADDRESS, CONF_AUTH_HASH: None},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    if enable_all:
        registry = er.async_get(hass)
        for entity_id in _DISABLED:
            registry.async_update_entity(entity_id, disabled_by=None)
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def _call(
    hass: HomeAssistant, domain: str, service: str, entity_id: str, **data: object
) -> None:
    await hass.services.async_call(
        domain, service, {ATTR_ENTITY_ID: entity_id, **data}, blocking=True
    )


@pytest.mark.usefixtures("device")
async def test_diagnostic_entities(hass: HomeAssistant) -> None:
    """The device's diagnostics match what the TP-Link integration shows."""
    await _setup(hass)
    assert hass.states.get("binary_sensor.desk_lamp_overheated").state == STATE_OFF
    assert hass.states.get("binary_sensor.desk_lamp_cloud_connection").state == STATE_ON
    assert hass.states.get("sensor.desk_lamp_signal_level").state == "2"
    assert hass.states.get("sensor.desk_lamp_signal_strength").state == "-61"
    assert hass.states.get("sensor.desk_lamp_ssid").state == "Home"
    assert hass.states.get("sensor.desk_lamp_device_time").state == "2026-12-07T11:31:51+00:00"


@pytest.mark.usefixtures("device")
async def test_risky_and_noisy_entities_start_disabled(hass: HomeAssistant) -> None:
    """Factory reset and the extra diagnostics are disabled until enabled by hand."""
    await _setup(hass, enable_all=False)
    registry = er.async_get(hass)
    for entity_id in _DISABLED:
        entry = registry.async_get(entity_id)
        assert entry is not None, entity_id
        assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION, entity_id


async def test_factory_reset(hass: HomeAssistant, device: FakeSession) -> None:
    """The reset is sent; the device dropping the link before answering is fine.

    Regression: a request that never reached the device was reported as done.
    """
    await _setup(hass)
    await _call(hass, "button", "press", "button.desk_lamp_factory_reset")
    assert device.queries[-1] == ("device_reset", None)

    original = device.query
    raised: list[Exception] = []

    async def _fail(method: str, params: object = None) -> dict[str, object]:
        if method == "device_reset":
            raise raised[-1]
        return await original(method, params)

    device.query = _fail  # type: ignore[method-assign]
    raised.append(_ConnectionError("BLE link stopped receiving data"))
    await _call(hass, "button", "press", "button.desk_lamp_factory_reset")
    raised.append(KasaTimeoutError("no answer"))
    await _call(hass, "button", "press", "button.desk_lamp_factory_reset")
    raised.append(KasaException("write failed"))
    with pytest.raises(HomeAssistantError, match="write failed"):
        await _call(hass, "button", "press", "button.desk_lamp_factory_reset")


async def test_auto_update_switch_sends_all_settings(
    hass: HomeAssistant, device: FakeSession
) -> None:
    """Regression: the device rejects the flag alone, so the whole settings go."""
    await _setup(hass)
    entity_id = "switch.desk_lamp_auto_update_enabled"
    assert hass.states.get(entity_id).state == STATE_ON
    await _call(hass, "switch", "turn_off", entity_id)
    assert device.queries[-1] == (
        "set_auto_update_info",
        {"enable": False, "time": 180, "random_range": 120},
    )
    assert hass.states.get(entity_id).state == STATE_OFF


async def test_fade_numbers(hass: HomeAssistant, device: FakeSession) -> None:
    """Fades show 0 while off; 0 turns a fade off and keeps its duration."""
    await _setup(hass)
    smooth_on = "number.desk_lamp_smooth_on"
    smooth_off = "number.desk_lamp_smooth_off"
    assert float(hass.states.get(smooth_on).state) == 1
    assert float(hass.states.get(smooth_off).state) == 0
    assert hass.states.get(smooth_on).attributes["max"] == 60

    await _call(hass, "number", "set_value", smooth_off, value=5)
    assert device.queries[-1] == (
        "set_on_off_gradually_info",
        {"off_state": {"enable": True, "duration": 5}},
    )
    assert float(hass.states.get(smooth_off).state) == 5
    # The other values of the section are kept.
    assert hass.states.get(smooth_off).attributes["max"] == 60

    await _call(hass, "number", "set_value", smooth_on, value=0)
    assert device.queries[-1] == (
        "set_on_off_gradually_info",
        {"on_state": {"enable": False, "duration": 1}},
    )


async def test_light_preset(hass: HomeAssistant, device: FakeSession) -> None:
    """The preset the light shows is selected; selecting one shows it."""
    await _setup(hass)
    entity_id = "select.desk_lamp_light_preset"
    state = hass.states.get(entity_id)
    assert state.attributes["options"] == ["Not set", "Light preset 1", "Light preset 2"]
    assert state.state == "Not set"  # brightness 40 matches no preset

    await _call(hass, "select", "select_option", entity_id, option="Light preset 2")
    assert device.queries[-1] == (
        "set_device_info",
        {"device_on": True, "brightness": 100, "hue": 240, "saturation": 100, "color_temp": 0},
    )
    assert hass.states.get(entity_id).state == "Light preset 2"

    await _call(hass, "select", "select_option", entity_id, option="Light preset 1")
    assert device.queries[-1][1] == {"device_on": True, "brightness": 50, "color_temp": 2700}
    assert hass.states.get(entity_id).state == "Light preset 1"


async def test_power_on_state(hass: HomeAssistant, device: FakeSession) -> None:
    """The current state is stored with all four values the device wants."""
    await _setup(hass)
    entity_id = "select.desk_lamp_power_on_state"
    assert hass.states.get(entity_id).state == "last_states"
    await _call(hass, "select", "select_option", entity_id, option="custom")
    assert device.queries[-1] == (
        "set_device_info",
        {
            "default_states": {
                "type": "custom",
                "state": {"brightness": 40, "color_temp": 2700, "hue": 0, "saturation": 100},
            }
        },
    )
    assert hass.states.get(entity_id).state == "custom"


async def test_unsupported_reads_are_skipped(hass: HomeAssistant, device: FakeSession) -> None:
    """A device that does not answer a read lacks that entity; the rest still loads."""
    del device.extras["get_preset_rules"]
    del device.extras["get_auto_update_info"]
    await _setup(hass, enable_all=False)
    assert hass.states.get("select.desk_lamp_light_preset") is None
    assert hass.states.get("switch.desk_lamp_auto_update_enabled") is None
    assert hass.states.get("light.desk_lamp") is not None


async def test_settings_unavailable_when_polls_fail(
    hass: HomeAssistant, device: FakeSession
) -> None:
    """Settings follow the poll like the light does."""
    entry = await _setup(hass)
    device.error = KasaException("gone")
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    for entity_id in (
        "switch.desk_lamp_auto_update_enabled",
        "number.desk_lamp_smooth_on",
        "select.desk_lamp_light_preset",
        "binary_sensor.desk_lamp_cloud_connection",
    ):
        assert hass.states.get(entity_id).state == STATE_UNAVAILABLE, entity_id
