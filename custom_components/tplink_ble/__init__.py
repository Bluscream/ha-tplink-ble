"""TP-Link Bluetooth: control TP-Link Tapo devices over Bluetooth.

Each config entry is one device, reached through any Bluetooth adapter or
proxy in range. It is a separate device from the one in the TP-Link
integration, so automations can choose between Wi-Fi and Bluetooth.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from homeassistant.const import CONF_ADDRESS, EVENT_HOMEASSISTANT_STOP, Platform

from .connection import DeviceConnection
from .const import CONF_AUTH_HASH, CONF_CONNECTION_MODE, ConnectionMode
from .coordinator import TplinkBleConfigEntry, TplinkBleCoordinator
from .credentials import decode_secret

if TYPE_CHECKING:
    from homeassistant.core import Event, HomeAssistant

PLATFORMS: Final = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.LIGHT,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]


async def async_setup_entry(hass: HomeAssistant, entry: TplinkBleConfigEntry) -> bool:
    """Connect to the device and set up its entities."""
    connection = DeviceConnection(
        hass,
        entry.data[CONF_ADDRESS],
        decode_secret(entry.data.get(CONF_AUTH_HASH)),
        persistent=entry.options.get(CONF_CONNECTION_MODE) == ConnectionMode.PERSISTENT,
    )
    coordinator = TplinkBleCoordinator(hass, entry, connection)
    try:
        await coordinator.async_config_entry_first_refresh()
        entry.runtime_data = coordinator
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except BaseException:
        await connection.close()
        raise

    async def _async_stop(_event: Event) -> None:
        # Entries are not unloaded on shutdown; free the device's connection.
        await connection.close()

    entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_stop))
    options = dict(entry.options)

    async def _async_options_changed(hass: HomeAssistant, entry: TplinkBleConfigEntry) -> None:
        # Reconnecting takes seconds; a rename alone does not need it.
        if dict(entry.options) != options:
            await hass.config_entries.async_reload(entry.entry_id)

    entry.async_on_unload(entry.add_update_listener(_async_options_changed))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: TplinkBleConfigEntry) -> bool:
    """Unload the entities and close the connection."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.connection.close()
    return unloaded
