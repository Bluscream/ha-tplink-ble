"""Turn a TP-Link device's automatic firmware updates on or off."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory

from .coordinator import AUTO_UPDATE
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
    """Add the switch if the device reports its auto-update settings."""
    if AUTO_UPDATE in entry.runtime_data.extras:
        async_add_entities([AutoUpdateSwitch(entry.runtime_data, "auto_update_enabled")])


class AutoUpdateSwitch(TplinkBleEntity, SwitchEntity):
    """Whether the device installs firmware updates on its own."""

    _attr_entity_category = EntityCategory.CONFIG

    @property
    def available(self) -> bool:
        """Return whether the last poll read the settings."""
        return super().available and AUTO_UPDATE in self.coordinator.extras

    @property
    def is_on(self) -> bool:
        """Return whether automatic updates are on."""
        return bool(self.coordinator.extras.get(AUTO_UPDATE, {}).get("enable"))

    async def async_turn_on(self, **kwargs: Any) -> None:  # noqa: ANN401, ARG002 - HA signature
        """Turn automatic updates on."""
        await self._async_set(enable=True)

    async def async_turn_off(self, **kwargs: Any) -> None:  # noqa: ANN401, ARG002 - HA signature
        """Turn automatic updates off."""
        await self._async_set(enable=False)

    async def _async_set(self, *, enable: bool) -> None:
        # The device rejects the flag alone (-1001); it wants the whole settings,
        # read fresh so changes made in the Tapo app are kept.
        await self._async_command(
            self.coordinator.async_set_extra(
                AUTO_UPDATE, lambda current: {**current, "enable": enable}
            )
        )
