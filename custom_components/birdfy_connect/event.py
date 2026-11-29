"""Event entity: one event per bird visit."""

from __future__ import annotations

from typing import Any

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .api import BirdfyEvent
from .species import translate
from .const import DOMAIN, EVENT_TYPE_VISIT
from .coordinator import BirdfyConfigEntry
from .entity import BirdfyEntity


def video_media_id(serial: str, event: BirdfyEvent) -> str:
    """Media source ID that plays the visit's video clip."""
    return f"media-source://{DOMAIN}/{serial}/{event.alarm_id}"


def video_path(serial: str, event: BirdfyEvent) -> str:
    """Authenticated Home Assistant URL that redirects to the visit's video clip."""
    return f"/api/{DOMAIN}/video/{serial}/{event.alarm_id}"


def visit_attributes(
    event: BirdfyEvent, language: str = "en", serial: str | None = None
) -> dict[str, Any]:
    attrs: dict[str, Any] = {
        "species": translate(event.primary_species, language),
        "species_en": event.primary_species,
        "species_list": [translate(n, language) for n in event.species],
        "bird_count": event.bird_count,
        "confidence": event.confidence,
        "candidates": [translate(n, language) for n in event.candidates],
        "visit_time": dt_util.utc_from_timestamp(event.timestamp).isoformat(),
        "event_id": event.alarm_id,
    }
    if serial:
        attrs["video"] = video_media_id(serial, event)
        attrs["video_url"] = video_path(serial, event)
    return attrs


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BirdfyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(BirdfyVisitEvent(coordinator, serial) for serial in coordinator.states)


class BirdfyVisitEvent(BirdfyEntity, EventEntity):
    """Fires when Birdfy recognises a bird in a new event."""

    _attr_event_types = [EVENT_TYPE_VISIT]

    def __init__(self, coordinator, serial: str) -> None:
        super().__init__(coordinator, serial, "visit")

    @callback
    def _handle_coordinator_update(self) -> None:
        for event in self.state_data.new_visits:
            self._trigger_event(
                EVENT_TYPE_VISIT, visit_attributes(event, self.coordinator.language, self._serial)
            )
        super()._handle_coordinator_update()
