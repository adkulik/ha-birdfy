"""Light: the camera's built-in light."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.light import ColorMode, LightEntity
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later

from .const import LIGHT_SLEEP_DELAY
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
    """The camera's light, which goes out by itself when the camera sleeps.

    Cameras that report their light show that. Others (like the N11) show the
    last command, back to off once the camera has had time to fall asleep.
    """

    _attr_color_mode = ColorMode.ONOFF
    _attr_supported_color_modes = {ColorMode.ONOFF}
    _commanded = False
    _cancel_check: CALLBACK_TYPE | None = None  # set while a command settles

    @property
    def is_on(self) -> bool:
        status = self.state_data.status
        if self._cancel_check is None and status and status.light is not None:
            return status.light
        return self._commanded

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_set(False)

    async def _async_set(self, on: bool) -> None:
        await self._async_command(
            self.coordinator.api.async_set_light(self.state_data.device, on)
        )
        self._commanded = on
        self._schedule_check()
        self.async_write_ha_state()

    async def _async_check(self, _now: datetime) -> None:
        self._cancel_check = None
        status = self.state_data.status
        if status and status.light is not None:
            self._commanded = False  # from here on, what the camera reports counts
            await self.coordinator.async_refresh_status(self._serial)
            return
        if self._commanded and self.state_data.live_sessions:
            # A live view keeps the camera awake, and with it the light.
            self._schedule_check()
            return
        self._commanded = False
        self.async_write_ha_state()

    @callback
    def _schedule_check(self) -> None:
        if self._cancel_check:
            self._cancel_check()
        self._cancel_check = async_call_later(self.hass, LIGHT_SLEEP_DELAY, self._async_check)

    async def async_will_remove_from_hass(self) -> None:
        if self._cancel_check:
            self._cancel_check()
            self._cancel_check = None
        await super().async_will_remove_from_hass()
