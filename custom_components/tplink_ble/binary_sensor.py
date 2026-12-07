"""Overheating and cloud connection of a TP-Link device."""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.components.binary_sensor.const import BinarySensorDeviceClass
from homeassistant.const import EntityCategory

from .coordinator import CLOUD
from .entity import TplinkBleEntity

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

    from .coordinator import TplinkBleConfigEntry

#: ``get_connect_cloud_state`` status of a device connected to the TP-Link cloud.
_CLOUD_CONNECTED = 0


async def async_setup_entry(
    hass: HomeAssistant,  # noqa: ARG001 - HA signature
    entry: TplinkBleConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the sensors the device reports values for."""
    coordinator = entry.runtime_data
    entities: list[BinarySensorEntity] = []
    if "overheated" in coordinator.data:
        entities.append(OverheatedSensor(coordinator, "overheated"))
    if CLOUD in coordinator.extras:
        entities.append(CloudSensor(coordinator, "cloud_connection"))
    async_add_entities(entities)


class OverheatedSensor(TplinkBleEntity, BinarySensorEntity):
    """On while the device reports overheating."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def is_on(self) -> bool:
        """Return whether the device is overheated."""
        return bool(self.info.get("overheated"))


class CloudSensor(TplinkBleEntity, BinarySensorEntity):
    """Whether the device is connected to the TP-Link cloud."""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def available(self) -> bool:
        """Return whether the last poll read the cloud state."""
        return super().available and CLOUD in self.coordinator.extras

    @property
    def is_on(self) -> bool:
        """Return whether the device is connected to the cloud."""
        return self.coordinator.extras.get(CLOUD, {}).get("status") == _CLOUD_CONNECTED
