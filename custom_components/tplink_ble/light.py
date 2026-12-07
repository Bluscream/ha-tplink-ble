"""The light of a TP-Link bulb, over Bluetooth."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final

from homeassistant.components.light import LightEntity
from homeassistant.components.light.const import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_HS_COLOR,
    ColorMode,
)
from homeassistant.core import callback

from .entity import TplinkBleEntity

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

    from .coordinator import TplinkBleConfigEntry, TplinkBleCoordinator

#: The L430C's color temperature range; the device does not report it.
MIN_KELVIN: Final = 2500
MAX_KELVIN: Final = 6500
_PERCENT = 100
_HA_BRIGHTNESS = 255


async def async_setup_entry(
    hass: HomeAssistant,  # noqa: ARG001 - HA signature
    entry: TplinkBleConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a light for devices that report a brightness."""
    if "brightness" in entry.runtime_data.data:
        async_add_entities([TplinkBleLight(entry.runtime_data)])


def to_percent(brightness: int) -> int:
    """Convert Home Assistant's 1-255 brightness to the device's 1-100."""
    return max(1, round(brightness * _PERCENT / _HA_BRIGHTNESS))


class TplinkBleLight(TplinkBleEntity, LightEntity):
    """Switch, dim and color the bulb."""

    _attr_name = None
    _attr_min_color_temp_kelvin = MIN_KELVIN
    _attr_max_color_temp_kelvin = MAX_KELVIN

    def __init__(self, coordinator: TplinkBleCoordinator) -> None:
        """Pick the color modes the device reports values for."""
        super().__init__(coordinator, "light")
        info = coordinator.data
        modes: set[ColorMode] = set()
        if "hue" in info:
            modes.add(ColorMode.HS)
        if "color_temp" in info:
            modes.add(ColorMode.COLOR_TEMP)
        self._attr_supported_color_modes = modes or {ColorMode.BRIGHTNESS}
        self._update_attrs()

    @callback
    def _handle_coordinator_update(self) -> None:
        self._update_attrs()
        super()._handle_coordinator_update()

    def _update_attrs(self) -> None:
        info = self.info
        self._attr_is_on = bool(info.get("device_on"))
        if isinstance(brightness := info.get("brightness"), int):
            self._attr_brightness = round(brightness * _HA_BRIGHTNESS / _PERCENT)
        color_temp = info.get("color_temp")
        modes = self._attr_supported_color_modes or set()
        if ColorMode.HS in modes and not color_temp:
            # A color state has color temperature 0.
            self._attr_color_mode = ColorMode.HS
            self._attr_hs_color = (float(info.get("hue", 0)), float(info.get("saturation", 0)))
        elif ColorMode.COLOR_TEMP in modes:
            self._attr_color_mode = ColorMode.COLOR_TEMP
            if isinstance(color_temp, int) and color_temp:
                self._attr_color_temp_kelvin = color_temp
        else:
            self._attr_color_mode = ColorMode.BRIGHTNESS

    async def async_turn_on(self, **kwargs: Any) -> None:  # noqa: ANN401 - HA signature
        """Turn on, optionally with a brightness and color."""
        params: dict[str, Any] = {"device_on": True}
        if ATTR_BRIGHTNESS in kwargs:
            params["brightness"] = to_percent(kwargs[ATTR_BRIGHTNESS])
        if ATTR_COLOR_TEMP_KELVIN in kwargs:
            kelvin = int(kwargs[ATTR_COLOR_TEMP_KELVIN])
            params["color_temp"] = min(MAX_KELVIN, max(MIN_KELVIN, kelvin))
        elif ATTR_HS_COLOR in kwargs:
            hue, saturation = kwargs[ATTR_HS_COLOR]
            params |= {"hue": round(hue), "saturation": round(saturation), "color_temp": 0}
        await self._async_command(self.coordinator.async_set_device_info(params))

    async def async_turn_off(self, **kwargs: Any) -> None:  # noqa: ANN401, ARG002 - HA signature
        """Turn off."""
        await self._async_command(self.coordinator.async_set_device_info({"device_on": False}))
