"""TP-Link Bluetooth: control TP-Link Tapo devices over Bluetooth.

Each config entry is one device, reached through any Bluetooth adapter or
proxy in range. It is a separate device from the one in the TP-Link
integration, so automations can choose between Wi-Fi and Bluetooth.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, Final

from homeassistant.const import CONF_ADDRESS, EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.helpers.storage import Store

from .connection import DeviceConnection
from .const import CONF_AUTH_HASH, CONF_CONNECTION_MODE, DOMAIN, ConnectionMode
from .coordinator import (
    CACHE_VERSION,
    TplinkBleConfigEntry,
    TplinkBleCoordinator,
    cache_key,
    jittered,
)
from .credentials import decode_secret

if TYPE_CHECKING:
    from homeassistant.core import Event, HomeAssistant

#: The first background poll starts up to a fifth of this many seconds late.
_FIRST_POLL_SPREAD: Final = 60.0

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
        # With the last poll cached, the entities are known without connecting;
        # the first poll then runs in the background instead of delaying startup.
        # Without polling there is no first poll: the next command reads the device.
        # A device read for the first time is read once either way, as its
        # entities depend on what it reports.
        cached = await coordinator.async_load_cache()
        if not cached:
            await coordinator.async_config_entry_first_refresh()
        entry.runtime_data = coordinator
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
        if cached and coordinator.polling:
            entry.async_create_background_task(
                hass, _async_first_poll(coordinator), f"{DOMAIN} first poll {entry.entry_id}"
            )
    except BaseException:
        await connection.close()
        raise

    async def _async_stop(_event: Event) -> None:
        # Entries are not unloaded on shutdown; free the device's connection.
        await connection.close()

    entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_stop))
    loaded = (dict(entry.options), entry.pref_disable_polling)

    async def _async_options_changed(hass: HomeAssistant, entry: TplinkBleConfigEntry) -> None:
        # Reconnecting takes seconds; a rename alone does not need it.
        if (dict(entry.options), entry.pref_disable_polling) != loaded:
            await hass.config_entries.async_reload(entry.entry_id)

    entry.async_on_unload(entry.add_update_listener(_async_options_changed))
    return True


async def _async_first_poll(coordinator: TplinkBleCoordinator) -> None:
    """Poll after a short random delay, so devices sharing a proxy do not all connect at once."""
    await asyncio.sleep(jittered(_FIRST_POLL_SPREAD) - _FIRST_POLL_SPREAD)
    await coordinator.async_refresh()


async def async_unload_entry(hass: HomeAssistant, entry: TplinkBleConfigEntry) -> bool:
    """Unload the entities, close the connection and write the cache."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.connection.close()
        # Writing now drops the pending delayed write, which would otherwise
        # recreate the file after the entry is removed.
        await entry.runtime_data.async_flush_cache()
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: TplinkBleConfigEntry) -> None:
    """Delete the cached last poll."""
    await Store[dict[str, Any]](hass, CACHE_VERSION, cache_key(entry.entry_id)).async_remove()
