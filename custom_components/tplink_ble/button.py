"""Restart a TP-Link device over Bluetooth."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from bleak.exc import BleakError
from homeassistant.components.button import ButtonEntity
from homeassistant.components.button.const import ButtonDeviceClass
from homeassistant.const import EntityCategory
from homeassistant.exceptions import HomeAssistantError
from kasa.exceptions import KasaException

from .const import DOMAIN, REBOOT_DELAY
from .entity import TplinkBleEntity

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

    from .coordinator import TplinkBleConfigEntry
    from .kasa_ble import BleSetupSession

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,  # noqa: ARG001 - HA signature
    entry: TplinkBleConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the refresh, restart and factory reset buttons."""
    coordinator = entry.runtime_data
    async_add_entities(
        [
            TplinkBleRefreshButton(coordinator, "refresh"),
            TplinkBleRestartButton(coordinator, "restart"),
            TplinkBleFactoryResetButton(coordinator, "factory_reset"),
        ]
    )


async def _reboot(session: BleSetupSession) -> None:
    await session.reboot(REBOOT_DELAY)


async def _factory_reset(session: BleSetupSession) -> None:
    try:
        await session.query("device_reset")
    except (KasaException, BleakError, TimeoutError) as ex:
        # The device erases itself and drops the link, often before answering.
        _LOGGER.debug("No answer to device_reset, assuming it worked: %s", ex)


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


class TplinkBleRefreshButton(TplinkBleEntity, ButtonEntity):
    """Read the device now, e.g. with polling turned off."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def available(self) -> bool:
        """Stay usable when the last read failed; reading again may work."""
        return True

    async def async_press(self) -> None:
        """Read the device; a failure is reported on the button press."""
        await self.coordinator.async_refresh()
        if not self.coordinator.last_update_success:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="device_error",
                translation_placeholders={"error": str(self.coordinator.last_exception)},
            )


class TplinkBleFactoryResetButton(TplinkBleEntity, ButtonEntity):
    """Erase the device. Disabled by default.

    Afterwards the device waits for Wi-Fi setup and this entry no longer
    reaches it; set it up again with TP-Link Toolkit.
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    async def async_press(self) -> None:
        """Erase the device."""
        await self._async_command(self.coordinator.connection.run(_factory_reset))
