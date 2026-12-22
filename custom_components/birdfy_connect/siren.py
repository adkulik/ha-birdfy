"""Siren: sounds the camera's built-in siren (e.g. to scare off squirrels)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.siren import ATTR_DURATION, SirenEntity, SirenEntityFeature
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later

from .const import SIREN_DEFAULT_DURATION
from .coordinator import BirdfyConfigEntry
from .entity import BirdfyEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BirdfyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        BirdfySiren(coordinator, serial, "siren")
        for serial, state in coordinator.states.items()
        if state.device.has_siren
    )


class BirdfySiren(BirdfyEntity, SirenEntity):
    """The camera stops the siren by itself and does not report its state.

    The state shown is therefore the last command, back to off once the
    siren's time is up.
    """

    _attr_supported_features = (
        SirenEntityFeature.TURN_ON | SirenEntityFeature.TURN_OFF | SirenEntityFeature.DURATION
    )
    _attr_is_on = False
    _cancel_off: CALLBACK_TYPE | None = None

    async def async_turn_on(self, **kwargs: Any) -> None:
        duration: int | None = kwargs.get(ATTR_DURATION)
        await self._async_command(
            self.coordinator.api.async_set_siren(self.state_data.device, True, duration)
        )
        self._cancel_timer()
        self._attr_is_on = True
        self._cancel_off = async_call_later(
            self.hass, duration or SIREN_DEFAULT_DURATION, self._async_finished
        )
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_command(
            self.coordinator.api.async_set_siren(self.state_data.device, False)
        )
        self._cancel_timer()
        self._attr_is_on = False
        self.async_write_ha_state()

    async def async_will_remove_from_hass(self) -> None:
        self._cancel_timer()
        await super().async_will_remove_from_hass()

    @callback
    def _async_finished(self, _now: datetime) -> None:
        self._cancel_off = None
        self._attr_is_on = False
        self.async_write_ha_state()

    @callback
    def _cancel_timer(self) -> None:
        if self._cancel_off:
            self._cancel_off()
            self._cancel_off = None
