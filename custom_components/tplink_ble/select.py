"""Light presets and the power-on state of a TP-Link light."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final

from homeassistant.components.select import SelectEntity
from homeassistant.const import EntityCategory

from .coordinator import PRESETS
from .entity import TplinkBleEntity

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

    from .coordinator import TplinkBleConfigEntry, TplinkBleCoordinator

#: Shown while the light matches no preset, as in the TP-Link integration.
PRESET_NOT_SET: Final = "Not set"
OPTION_LAST_STATE: Final = "last_states"
#: Store the light's current brightness and color as its power-on state.
OPTION_CURRENT: Final = "custom"
_STATE_KEYS: Final = ("brightness", "color_temp", "hue", "saturation")


async def async_setup_entry(
    hass: HomeAssistant,  # noqa: ARG001 - HA signature
    entry: TplinkBleConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the selects the device reports values for."""
    coordinator = entry.runtime_data
    entities: list[SelectEntity] = []
    if _presets(coordinator):
        entities.append(PresetSelect(coordinator, "light_preset"))
    if isinstance(coordinator.data.get("default_states"), dict):
        entities.append(PowerOnSelect(coordinator, "power_on_state"))
    async_add_entities(entities)


def _presets(coordinator: TplinkBleCoordinator) -> list[dict[str, Any]]:
    states = coordinator.extras.get(PRESETS, {}).get("states")
    if not isinstance(states, list):
        return []
    # Some devices store effects as presets; those have no brightness.
    return [state for state in states if isinstance(state, dict) and "brightness" in state]


def _preset_name(index: int) -> str:
    return f"Light preset {index + 1}"


def _matches(preset: dict[str, Any], info: dict[str, Any]) -> bool:
    if preset.get("brightness") != info.get("brightness"):
        return False
    if preset.get("color_temp"):
        return bool(preset.get("color_temp") == info.get("color_temp"))
    # A color preset has color temperature 0, like the light in color mode.
    return not info.get("color_temp") and all(
        preset.get(key) == info.get(key) for key in ("hue", "saturation")
    )


def _light_params(preset: dict[str, Any]) -> dict[str, Any]:
    params: dict[str, Any] = {"device_on": True, "brightness": preset["brightness"]}
    if preset.get("color_temp"):
        params["color_temp"] = preset["color_temp"]
    else:
        params |= {
            "hue": preset.get("hue", 0),
            "saturation": preset.get("saturation", 0),
            "color_temp": 0,
        }
    return params


class PresetSelect(TplinkBleEntity, SelectEntity):
    """Switch the light to one of the presets stored on the device."""

    _attr_entity_category = EntityCategory.CONFIG

    @property
    def options(self) -> list[str]:
        """Return the presets the device stores."""
        return [PRESET_NOT_SET, *(_preset_name(i) for i in range(len(_presets(self.coordinator))))]

    @property
    def current_option(self) -> str:
        """Return the preset the light currently shows."""
        for index, preset in enumerate(_presets(self.coordinator)):
            if _matches(preset, self.info):
                return _preset_name(index)
        return PRESET_NOT_SET

    async def async_select_option(self, option: str) -> None:
        """Show the preset; *Not set* shows full white, as in the TP-Link integration."""
        presets = _presets(self.coordinator)
        if option == PRESET_NOT_SET:
            preset: dict[str, Any] = {"brightness": 100, "hue": 0, "saturation": 0}
        else:
            preset = presets[self.options.index(option) - 1]
        await self._async_command(self.coordinator.async_set_device_info(_light_params(preset)))


class PowerOnSelect(TplinkBleEntity, SelectEntity):
    """Restore the last state, or always start with the state chosen now."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_options = [OPTION_LAST_STATE, OPTION_CURRENT]  # noqa: RUF012 - HA attribute

    @property
    def current_option(self) -> str | None:
        """Return the stored mode."""
        states = self.info.get("default_states")
        mode = states.get("type") if isinstance(states, dict) else None
        return mode if mode in self._attr_options else None

    async def async_select_option(self, option: str) -> None:
        """Store the mode; the custom state is the light's current state."""
        if option != OPTION_CURRENT:
            await self._async_command(
                self.coordinator.async_set_device_info({"default_states": {"type": option}})
            )
            return

        def _current(info: dict[str, Any]) -> dict[str, Any]:
            # Taken from a fresh read: the last poll may be minutes old. The
            # device rejects a custom state without all four values (-1001).
            state = {key: info.get(key, 0) for key in _STATE_KEYS}
            return {"default_states": {"type": option, "state": state}}

        await self._async_command(self.coordinator.async_update_device_info(_current))
