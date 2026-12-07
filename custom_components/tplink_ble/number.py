"""How long a TP-Link light takes to fade on and off."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.const import EntityCategory, UnitOfTime

from .coordinator import GRADUALLY
from .entity import TplinkBleEntity

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

    from .coordinator import TplinkBleConfigEntry, TplinkBleCoordinator

#: Used when the device does not report a maximum.
_DEFAULT_MAX: Final = 60


async def async_setup_entry(
    hass: HomeAssistant,  # noqa: ARG001 - HA signature
    entry: TplinkBleConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a number for each fade the device reports."""
    coordinator = entry.runtime_data
    reply = coordinator.extras.get(GRADUALLY, {})
    async_add_entities(
        FadeNumber(coordinator, key, state)
        for key, state in (("smooth_on", "on_state"), ("smooth_off", "off_state"))
        if isinstance(reply.get(state), dict)
    )


class FadeNumber(TplinkBleEntity, NumberEntity):
    """Fade duration in seconds; 0 turns the fade off."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 0
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS

    def __init__(self, coordinator: TplinkBleCoordinator, key: str, state: str) -> None:
        """Create the number for the reply's *state* section."""
        super().__init__(coordinator, key)
        self._state = state

    @property
    def _section(self) -> dict[str, Any]:
        section = self.coordinator.extras.get(GRADUALLY, {}).get(self._state)
        return section if isinstance(section, dict) else {}

    @property
    def available(self) -> bool:
        """Return whether the last poll read the fade settings."""
        return super().available and bool(self._section)

    @property
    def native_max_value(self) -> float:
        """Return the device's maximum."""
        return float(self._section.get("max_duration", _DEFAULT_MAX))

    @property
    def native_value(self) -> float | None:
        """Return the duration, or 0 while the fade is off."""
        section = self._section
        if not section:
            return None
        return float(section.get("duration", 0)) if section.get("enable") else 0.0

    async def async_set_native_value(self, value: float) -> None:
        """Set the duration; 0 turns the fade off and keeps the stored duration."""
        seconds = round(value)
        if seconds <= 0:
            change = {"enable": False, "duration": self._section.get("duration", 1)}
        else:
            change = {"enable": True, "duration": seconds}
        await self._async_command(
            self.coordinator.async_set_extra(GRADUALLY, {self._state: change})
        )
