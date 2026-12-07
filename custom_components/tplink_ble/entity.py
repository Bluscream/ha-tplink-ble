"""Base entity for a device reached over Bluetooth."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from bleak.exc import BleakError
from homeassistant.const import CONF_ADDRESS
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from kasa.exceptions import KasaException

from .const import DOMAIN
from .coordinator import TplinkBleCoordinator

if TYPE_CHECKING:
    from collections.abc import Awaitable


class TplinkBleEntity(CoordinatorEntity[TplinkBleCoordinator]):
    """An entity of one TP-Link device, separate from its TP-Link (Wi-Fi) device."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: TplinkBleCoordinator, key: str) -> None:
        """Attach the entity to the coordinator's device."""
        super().__init__(coordinator)
        entry = coordinator.config_entry
        address: str = entry.data[CONF_ADDRESS]
        info = coordinator.data or {}
        self._attr_unique_id = f"{address}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = dr.DeviceInfo(
            identifiers={(DOMAIN, address)},
            connections={(dr.CONNECTION_BLUETOOTH, address)},
            name=entry.title,
            manufacturer="TP-Link",
            model=info.get("model"),
            hw_version=info.get("hw_ver"),
            sw_version=str(info.get("fw_ver", "")).split(" ", 1)[0] or None,
        )

    @property
    def info(self) -> dict[str, Any]:
        """Return the device's last reported state."""
        return self.coordinator.data or {}

    async def _async_command(self, command: Awaitable[Any]) -> None:
        """Run a device command, translating its errors."""
        try:
            await command
        except (KasaException, BleakError, TimeoutError) as ex:
            # Without polling, commands are the only reads: let them notice a
            # login that stopped working, by the same rule as polls.
            self.coordinator.note_command_failure(ex)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="device_error",
                translation_placeholders={"error": str(ex)},
            ) from ex
