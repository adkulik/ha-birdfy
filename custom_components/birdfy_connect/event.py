"""Event entities: one event per bird visit, and per visit of another animal."""

from __future__ import annotations

from typing import Any

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .api import BirdfyEvent
from .species import translate
from .const import DOMAIN, EVENT_TYPE_ANIMAL, EVENT_TYPE_VISIT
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
        "species_list_en": list(event.species),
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


def animal_attributes(event: BirdfyEvent, serial: str) -> dict[str, Any]:
    """Names as Birdfy sends them, in English."""
    return {
        "animal": event.animals[0] if event.animals else None,
        "animals": list(event.animals),
        "confidence": event.confidence,
        "candidates": list(event.candidates),
        "visit_time": dt_util.utc_from_timestamp(event.timestamp).isoformat(),
        "event_id": event.alarm_id,
        "video": video_media_id(serial, event),
        "video_url": video_path(serial, event),
    }


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BirdfyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    entities: list[BirdfyEntity] = []
    for serial, state in coordinator.states.items():
        entities.append(BirdfyVisitEvent(coordinator, serial))
        if not state.device.is_nest:  # nest boxes record stories, without this label
            entities.append(BirdfyAnimalEvent(coordinator, serial))
    async_add_entities(entities)


class BirdfyVisitEvent(BirdfyEntity, EventEntity):
    """Fires when Birdfy recognises a bird in a new event."""

    _attr_event_types = [EVENT_TYPE_VISIT]

    def __init__(self, coordinator, serial: str) -> None:
        super().__init__(coordinator, serial, "visit")

    @callback
    def _handle_coordinator_update(self) -> None:
        for event in self.state_data.new_visits:
            language = self.coordinator.language
            attributes = visit_attributes(event, language, self._serial)
            new = self.state_data.new_species.get(event.alarm_id, [])
            attributes["new_species"] = [translate(name, language) for name in new]
            self._trigger_event(EVENT_TYPE_VISIT, attributes)
            # One state per visit: with several in one poll, only the last would show.
            self.async_write_ha_state()
        super()._handle_coordinator_update()


class BirdfyAnimalEvent(BirdfyEntity, EventEntity):
    """Fires when Birdfy recognises an animal other than a bird, such as a squirrel.

    Its own entity, so automations on the bird visit event don't run for animals.
    """

    _attr_event_types = [EVENT_TYPE_ANIMAL]
    _attr_icon = "mdi:paw"

    def __init__(self, coordinator, serial: str) -> None:
        super().__init__(coordinator, serial, "animal")

    @callback
    def _handle_coordinator_update(self) -> None:
        for event in self.state_data.new_animals:
            self._trigger_event(EVENT_TYPE_ANIMAL, animal_attributes(event, self._serial))
            self.async_write_ha_state()
        super()._handle_coordinator_update()
