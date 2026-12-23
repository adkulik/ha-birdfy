"""Sensors: visits (last visitor, last visit, visits today) and camera status (battery, Wi-Fi)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    EntityCategory,
    UnitOfElectricPotential,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import BirdfyConfigEntry, BirdfyDeviceState
from .entity import BirdfyEntity
from .event import visit_attributes
from .species import translate


@dataclass(frozen=True, kw_only=True)
class BirdfySensorDescription(SensorEntityDescription):
    value_fn: Callable[[BirdfyDeviceState, str], Any]
    attrs_fn: Callable[[BirdfyDeviceState, str], dict[str, Any] | None] = lambda s, lang: None
    daily: bool = False
    status: bool = False  # needs the camera status (AWS IoT shadow)
    history: bool = False


def _last_time(state: BirdfyDeviceState) -> datetime | None:
    if state.last_visit is None or not state.last_visit.timestamp:
        return None
    return dt_util.utc_from_timestamp(state.last_visit.timestamp)


SENSORS: tuple[BirdfySensorDescription, ...] = (
    BirdfySensorDescription(
        key="last_visitor",
        value_fn=lambda s, lang: (
            (translate(s.last_visit.primary_species, lang) or "unknown") if s.last_visit else None
        ),
        attrs_fn=lambda s, lang: (
            visit_attributes(s.last_visit, lang, s.device.serial) if s.last_visit else None
        ),
    ),
    BirdfySensorDescription(
        key="last_visit",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda s, lang: _last_time(s),
    ),
    BirdfySensorDescription(
        key="visits_today",
        state_class=SensorStateClass.TOTAL,
        value_fn=lambda s, lang: s.visits_today,
        attrs_fn=lambda s, lang: {"species": s.species_today(lang)},
        daily=True,
    ),
    BirdfySensorDescription(
        key="total_visits",
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda s, lang: None,
        history=True,
    ),
    BirdfySensorDescription(
        key="motion_events_today",
        state_class=SensorStateClass.TOTAL,
        value_fn=lambda s, lang: s.motion_events_today,
        entity_registry_enabled_default=False,
        daily=True,
    ),
    BirdfySensorDescription(
        key="battery",
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda s, lang: s.status.battery if s.status else None,
        status=True,
    ),
    BirdfySensorDescription(
        key="battery_voltage",
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda s, lang: s.status.voltage if s.status else None,
        status=True,
    ),
    BirdfySensorDescription(
        key="battery_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s, lang: s.status.battery_temperature if s.status else None,
        status=True,
    ),
    BirdfySensorDescription(
        key="wifi_signal",
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda s, lang: s.status.wifi_signal if s.status else None,
        status=True,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BirdfyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        (BirdfyHistorySensor if description.history else BirdfySensor)(coordinator, serial, description)
        for serial, state in coordinator.states.items()
        for description in SENSORS
        if not description.status or state.device.has_status
        # The VicoHome status route never reports a battery temperature.
        if not (state.device.is_vicohome and description.key == "battery_temperature")
    )


class BirdfySensor(BirdfyEntity, SensorEntity):
    entity_description: BirdfySensorDescription

    def __init__(self, coordinator, serial: str, description: BirdfySensorDescription) -> None:
        super().__init__(coordinator, serial, description.key)
        self.entity_description = description

    @property
    def available(self) -> bool:
        if self.entity_description.status and self.state_data.status is None:
            return False
        return super().available

    @property
    def native_value(self) -> Any:
        if self.entity_description.history:
            return self.coordinator.history.total(self._serial)
        return self.entity_description.value_fn(self.state_data, self.coordinator.language)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.entity_description.history:
            return self.coordinator.history.summary(self._serial, self.coordinator.language)
        return self.entity_description.attrs_fn(self.state_data, self.coordinator.language)

    @property
    def last_reset(self) -> datetime | None:
        if not self.entity_description.daily:
            return None
        return dt_util.start_of_local_day()


class BirdfyHistorySensor(BirdfySensor):
    """Long-term visit total; its large derived attributes stay out of the recorder."""

    _unrecorded_attributes = frozenset(
        {"species", "first_seen", "last_seen", "visits_by_day", "visits_by_month", "visits_by_hour"}
    )
