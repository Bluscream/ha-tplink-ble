"""Restart a TP-Link device over Bluetooth."""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.components.button import ButtonEntity
from homeassistant.components.button.const import ButtonDeviceClass
from homeassistant.const import EntityCategory

from .const import REBOOT_DELAY
from .entity import TplinkBleEntity

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

    from .coordinator import TplinkBleConfigEntry
    from .kasa_ble import BleSetupSession


async def async_setup_entry(
    hass: HomeAssistant,  # noqa: ARG001 - HA signature
    entry: TplinkBleConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the restart button."""
    async_add_entities([TplinkBleRestartButton(entry.runtime_data, "restart")])


async def _reboot(session: BleSetupSession) -> None:
    await session.reboot(REBOOT_DELAY)


class TplinkBleRestartButton(TplinkBleEntity, ButtonEntity):
    """Restart the device, e.g. when its Wi-Fi hangs."""

    _attr_device_class = ButtonDeviceClass.RESTART
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def available(self) -> bool:
        """Stay usable when the last poll failed; restarting may be the fix."""
        return True

    async def async_press(self) -> None:
        """Restart the device; it drops the connection while it does."""
        await self._async_command(self.coordinator.connection.run(_reboot))
