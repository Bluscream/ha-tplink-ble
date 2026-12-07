"""Bluetooth signal strength of a TP-Link device."""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.components.bluetooth import (
    BluetoothCallbackMatcher,
    BluetoothChange,
    BluetoothScanningMode,
    BluetoothServiceInfoBleak,
    async_last_service_info,
    async_register_callback,
)
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import CONF_ADDRESS, SIGNAL_STRENGTH_DECIBELS_MILLIWATT, EntityCategory
from homeassistant.core import callback

from .entity import TplinkBleEntity

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

    from .coordinator import TplinkBleConfigEntry


async def async_setup_entry(
    hass: HomeAssistant,  # noqa: ARG001 - HA signature
    entry: TplinkBleConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the signal strength sensor."""
    async_add_entities([TplinkBleRssiSensor(entry.runtime_data, "rssi")])


class TplinkBleRssiSensor(TplinkBleEntity, SensorEntity):
    """Signal strength of the device's advertisements, updated as they arrive.

    It does not depend on the polls succeeding. While connected, the device
    may stop advertising, so the value can lag then.
    """

    _attr_device_class = SensorDeviceClass.SIGNAL_STRENGTH
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = SIGNAL_STRENGTH_DECIBELS_MILLIWATT
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    async def async_added_to_hass(self) -> None:
        """Follow the device's advertisements."""
        await super().async_added_to_hass()
        self._read_last_advertisement()
        address: str = self.coordinator.config_entry.data[CONF_ADDRESS]
        self.async_on_remove(
            async_register_callback(
                self.hass,
                self._async_advertisement,
                BluetoothCallbackMatcher(address=address),
                BluetoothScanningMode.PASSIVE,
            )
        )

    @property
    def available(self) -> bool:
        """Return whether an advertisement was seen."""
        return self._attr_native_value is not None

    def _read_last_advertisement(self) -> None:
        address: str = self.coordinator.config_entry.data[CONF_ADDRESS]
        if (info := async_last_service_info(self.hass, address, connectable=False)) is not None:
            self._attr_native_value = info.rssi

    @callback
    def _handle_coordinator_update(self) -> None:
        # Home Assistant only passes on advertisements whose content changed,
        # not ones that differ only in signal strength; it still records them.
        self._read_last_advertisement()
        super()._handle_coordinator_update()

    @callback
    def _async_advertisement(
        self, info: BluetoothServiceInfoBleak, _change: BluetoothChange
    ) -> None:
        self._attr_native_value = info.rssi
        self.async_write_ha_state()
