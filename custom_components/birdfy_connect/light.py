"""Light: the camera's built-in light."""

from __future__ import annotations

from typing import Any

from homeassistant.components.light import ColorMode, LightEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import BirdfyConfigEntry
from .entity import BirdfyEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BirdfyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        BirdfyLight(coordinator, serial, "light")
        for serial, state in coordinator.states.items()
        if state.device.has_light
    )


class BirdfyLight(BirdfyEntity, LightEntity):
    """Shows what the camera last reported, or the last command until then."""

    _attr_color_mode = ColorMode.ONOFF
    _attr_supported_color_modes = {ColorMode.ONOFF}

    @property
    def is_on(self) -> bool | None:
        status = self.state_data.status
        return status.light if status else None

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_set(False)

    async def _async_set(self, on: bool) -> None:
        await self._async_command(
            self.coordinator.api.async_set_light(self.state_data.device, on)
        )
        self.coordinator.async_light_commanded(self._serial, on)
