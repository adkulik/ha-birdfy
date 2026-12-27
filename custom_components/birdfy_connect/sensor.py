"""Sensors: visits (last visitor, last visit, visits today) and camera status (battery, Wi-Fi)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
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
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import BirdfyConfigEntry, BirdfyDeviceState
from .entity import BirdfyEntity
from .event import visit_attributes
from .species import translate
from .stats_correction import async_correct_imports

_LOGGER = logging.getLogger(__name__)
# A correction that keeps failing is given up, and the statistics stay as they are.
_MAX_CORRECTION_FAILURES = 3
_CORRECTION_RETRY = timedelta(minutes=5)


@dataclass(frozen=True, kw_only=True)
class BirdfySensorDescription(SensorEntityDescription):
    value_fn: Callable[[BirdfyDeviceState, str], Any]
    attrs_fn: Callable[[BirdfyDeviceState, str], dict[str, Any] | None] = lambda s, lang: None
    daily: bool = False
    status: bool = False  # needs the camera status (AWS IoT shadow)
    always_available: bool = False  # also before the first successful status read
    history: bool = False


def _last_time(state: BirdfyDeviceState) -> datetime | None:
    if state.last_visit is None or not state.last_visit.timestamp:
        return None
    return dt_util.utc_from_timestamp(state.last_visit.timestamp)


def _status_fetch_attributes(state: BirdfyDeviceState) -> dict[str, Any]:
    """How the last status read went, without IDs or addresses."""
    last = state.status_route_attempts[-1] if state.status_route_attempts else None
    ok = state.status_fetched_at is not None and state.status_fetched_at >= state.status_attempted_at
    return {
        "last_attempt": state.status_attempted_at,
        "last_result": None if state.status_attempted_at is None else "ok" if ok else "error",
        "route": state.status_route,
        "error": None if ok or last is None else str(last.detail or last.code or last.category or "error"),
    }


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
    BirdfySensorDescription(
        key="status_fetched",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s, lang: s.status_fetched_at,
        attrs_fn=lambda s, lang: _status_fetch_attributes(s),
        status=True,
        always_available=True,
    ),
    BirdfySensorDescription(
        key="camera_reported",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s, lang: s.status.reported_at if s.status else None,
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
        # The VicoHome status route never reports a battery temperature or the time of the report.
        if not (state.device.is_vicohome and description.key in ("battery_temperature", "camera_reported"))
    )


class BirdfySensor(BirdfyEntity, SensorEntity):
    entity_description: BirdfySensorDescription

    def __init__(self, coordinator, serial: str, description: BirdfySensorDescription) -> None:
        super().__init__(coordinator, serial, description.key)
        self.entity_description = description

    @property
    def available(self) -> bool:
        if (
            self.entity_description.status
            and not self.entity_description.always_available
            and self.state_data.status is None
        ):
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

    def __init__(self, coordinator, serial: str, description: BirdfySensorDescription) -> None:
        super().__init__(coordinator, serial, description)
        self._correcting = False
        self._retry_correction_at = dt_util.utc_from_timestamp(0)

    @callback
    def _handle_coordinator_update(self) -> None:
        super()._handle_coordinator_update()
        if (
            not self._correcting
            and self.coordinator.history.corrections(self._serial)
            and dt_util.utcnow() >= self._retry_correction_at
        ):
            self._correcting = True
            # Tied to the config entry, so an unload or reload cancels it.
            self.coordinator.config_entry.async_create_background_task(
                self.hass, self._async_correct_statistics(),
                f"birdfy_connect statistics correction {self._serial}",
            )

    async def _async_correct_statistics(self) -> None:
        """Remove an import's jump from long-term statistics, without touching the count."""
        history = self.coordinator.history
        try:
            if not (corrections := list(history.corrections(self._serial))):
                return
            try:
                settled = await async_correct_imports(self.hass, self.entity_id, corrections)
            except Exception:  # noqa: BLE001
                first = corrections[0]
                first["failures"] = first.get("failures", 0) + 1
                given_up = first["failures"] >= _MAX_CORRECTION_FAILURES
                _LOGGER.warning(
                    "Could not correct the long-term statistics of %s after an import%s",
                    self.entity_id, "; giving up" if given_up else "; retrying later", exc_info=True,
                )
                settled = [first] if given_up else []
                if not given_up:
                    history.mark_dirty()
                    # A locked database is often busy for a while: retry later.
                    self._retry_correction_at = dt_util.utcnow() + _CORRECTION_RETRY
            if settled:
                await history.async_drop_corrections(self._serial, settled)
        finally:
            self._correcting = False
