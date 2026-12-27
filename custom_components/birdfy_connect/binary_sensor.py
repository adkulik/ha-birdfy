"""Binary sensors: charging, low battery, cloud connection and an outdated camera status."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import BirdfyStatus
from .coordinator import BirdfyConfigEntry
from .entity import BirdfyEntity


@dataclass(frozen=True, kw_only=True)
class BirdfyBinarySensorDescription(BinarySensorEntityDescription):
    value_fn: Callable[[BirdfyStatus], bool | None]


BINARY_SENSORS: tuple[BirdfyBinarySensorDescription, ...] = (
    BirdfyBinarySensorDescription(
        key="charging",
        device_class=BinarySensorDeviceClass.BATTERY_CHARGING,
        value_fn=lambda s: s.charging,
    ),
    BirdfyBinarySensorDescription(
        key="low_battery",
        device_class=BinarySensorDeviceClass.BATTERY,
        value_fn=lambda s: s.low_power,
    ),
    BirdfyBinarySensorDescription(
        key="cloud_connection",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: s.connected,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BirdfyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        BirdfyStatusOutdatedSensor(coordinator, serial, "status_outdated")
        for serial, state in coordinator.states.items()
        if state.device.has_status
    )
    async_add_entities(
        BirdfyBinarySensor(coordinator, serial, description)
        for serial, state in coordinator.states.items()
        if state.device.has_status
        for description in BINARY_SENSORS
        # The VicoHome status route never reports a low-battery flag.
        if not (state.device.is_vicohome and description.key == "low_battery")
    )


class BirdfyBinarySensor(BirdfyEntity, BinarySensorEntity):
    entity_description: BirdfyBinarySensorDescription

    def __init__(self, coordinator, serial: str, description: BirdfyBinarySensorDescription) -> None:
        super().__init__(coordinator, serial, description.key)
        self.entity_description = description

    @property
    def available(self) -> bool:
        return super().available and self.state_data.status is not None

    @property
    def is_on(self) -> bool | None:
        status = self.state_data.status
        return self.entity_description.value_fn(status) if status else None


class BirdfyStatusOutdatedSensor(BirdfyEntity, BinarySensorEntity):
    """On when the other status entities show old values, because reading them keeps failing."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def is_on(self) -> bool:
        return self.state_data.status_outdated
