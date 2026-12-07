"""Bluetooth signal strength of a TP-Link device."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final

from homeassistant.components.bluetooth import (
    BluetoothCallbackMatcher,
    BluetoothChange,
    BluetoothScanningMode,
    BluetoothServiceInfoBleak,
    async_last_service_info,
    async_register_callback,
    async_track_unavailable,
)
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import CONF_ADDRESS, SIGNAL_STRENGTH_DECIBELS_MILLIWATT, EntityCategory
from homeassistant.core import callback

from .coordinator import TIME
from .entity import TplinkBleEntity

if TYPE_CHECKING:
    from collections.abc import Callable

    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
    from homeassistant.helpers.typing import StateType

    from .coordinator import TplinkBleConfigEntry, TplinkBleCoordinator


async def async_setup_entry(
    hass: HomeAssistant,  # noqa: ARG001 - HA signature
    entry: TplinkBleConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the signal sensors and the values the device reports."""
    coordinator = entry.runtime_data
    entities: list[SensorEntity] = [TplinkBleRssiSensor(coordinator, "rssi")]
    entities.extend(
        InfoSensor(coordinator, description)
        for description in INFO_SENSORS
        if description.key in coordinator.data
    )
    if TIME in coordinator.extras:
        entities.append(DeviceTimeSensor(coordinator, "device_time"))
    async_add_entities(entities)


@dataclass(frozen=True, kw_only=True)
class InfoSensorDescription(SensorEntityDescription):
    """A value from the device info, with an optional conversion."""

    convert: Callable[[Any], StateType] = lambda value: value


INFO_SENSORS: Final = (
    InfoSensorDescription(
        key="signal_level",
        translation_key="signal_level",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    InfoSensorDescription(
        key="rssi",
        translation_key="wifi_rssi",
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    # The session already decodes the Base64 network name.
    InfoSensorDescription(
        key="ssid",
        translation_key="ssid",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
)


class InfoSensor(TplinkBleEntity, SensorEntity):
    """A value from the device info: about the device's Wi-Fi link."""

    entity_description: InfoSensorDescription

    def __init__(
        self, coordinator: TplinkBleCoordinator, description: InfoSensorDescription
    ) -> None:
        """Create the sensor for *description*."""
        super().__init__(coordinator, description.translation_key or description.key)
        self.entity_description = description

    @property
    def native_value(self) -> StateType:
        """Return the converted value."""
        return self.entity_description.convert(self.info.get(self.entity_description.key))


class DeviceTimeSensor(TplinkBleEntity, SensorEntity):
    """The device's clock, as of the last poll. Disabled by default."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    @property
    def native_value(self) -> datetime | None:
        """Return the device's time."""
        timestamp = self.coordinator.extras.get(TIME, {}).get("timestamp")
        if not isinstance(timestamp, int):
            return None
        return datetime.fromtimestamp(timestamp, UTC)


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
        # Home Assistant drops a device it has not heard from for a while.
        self.async_on_remove(
            async_track_unavailable(self.hass, self._async_gone, address, connectable=False)
        )

    @property
    def available(self) -> bool:
        """Return whether the device is currently heard."""
        return self._attr_native_value is not None

    def _read_last_advertisement(self) -> None:
        address: str = self.coordinator.config_entry.data[CONF_ADDRESS]
        info = async_last_service_info(self.hass, address, connectable=False)
        self._attr_native_value = info.rssi if info is not None else None

    @callback
    def _async_gone(self, _info: BluetoothServiceInfoBleak) -> None:
        self._attr_native_value = None
        self.async_write_ha_state()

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
