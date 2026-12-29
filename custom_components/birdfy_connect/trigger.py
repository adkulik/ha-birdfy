"""Automation triggers: a bird, a new species or an animal at a feeder, and its connection.

Chosen by feeder in the automation editor. Low battery and charging need no
trigger here: Home Assistant's own battery triggers work with our entities.

Home Assistant calls this API unstable, so only its basic parts are used.
Versions without them simply don't offer the triggers.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
import inspect
from typing import Any

import voluptuous as vol

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .species import same_species

try:
    from homeassistant.helpers.target import async_track_target_selector_state_change_event
    from homeassistant.helpers.trigger import Trigger, TriggerConfig

    SUPPORTED = hasattr(Trigger, "async_attach_runner")
except ImportError:
    SUPPORTED = False
    Trigger = object  # type: ignore[assignment,misc]
    TriggerConfig = Any  # type: ignore[assignment,misc]

CONF_ANIMAL = "animal"
CONF_FOR = "for"
CONF_SPECIES = "species"

STATE_OFF = "off"
STATE_ON = "on"


def _names(value: Any) -> list[str]:
    """One name or a list of names; empty ones are left out."""
    values = value if isinstance(value, list) else [value]
    if not all(isinstance(one, str) for one in values if one is not None):
        raise vol.Invalid("expected a name or a list of names")
    return [one.strip() for one in values if one and one.strip()]


def _duration(value: Any) -> timedelta:
    """A duration as the editor saves it, "HH:MM:SS" or seconds."""
    if isinstance(value, timedelta):
        seconds = value.total_seconds()
    elif isinstance(value, dict):
        try:
            seconds = timedelta(**{key: float(part) for key, part in value.items()}).total_seconds()
        except (TypeError, ValueError) as err:
            raise vol.Invalid(f"invalid duration: {value}") from err
    elif isinstance(value, str) and ":" in value:
        parsed = dt_util.parse_duration(value)
        if parsed is None:
            raise vol.Invalid(f"invalid duration: {value}")
        seconds = parsed.total_seconds()
    else:
        try:
            seconds = float(value or 0)
        except (TypeError, ValueError) as err:
            raise vol.Invalid(f"invalid duration: {value}") from err
    if seconds < 0:
        raise vol.Invalid("the duration can't be negative")
    return timedelta(seconds=seconds)


class BirdfyTrigger(Trigger):
    """Follows one entity of every targeted feeder."""

    entity_key: str  # the end of its unique ID
    options_schema = vol.Schema({})

    @classmethod
    async def async_validate_config(cls, hass: HomeAssistant, config: dict[str, Any]) -> dict[str, Any]:
        if not config.get("target"):
            raise HomeAssistantError("Choose a feeder for this trigger")
        try:
            options = cls.options_schema(config.get("options") or {})
        except vol.Invalid as err:
            raise HomeAssistantError(f"Invalid trigger options: {err}") from err
        return {**config, "options": options}

    def __init__(self, hass: HomeAssistant, config: TriggerConfig) -> None:
        super().__init__(hass, config)
        self._target = config.target or {}
        self._options = config.options or {}

    @callback
    def _entities(self, targeted: set[str]) -> set[str]:
        """The followed entity of each feeder that has a targeted entity."""
        registry = er.async_get(self._hass)
        devices = {
            entry.device_id
            for entity_id in targeted
            if (entry := registry.async_get(entity_id)) and entry.platform == DOMAIN and entry.device_id
        }
        return {
            entry.entity_id
            for device_id in devices
            for entry in er.async_entries_for_device(registry, device_id)
            if entry.platform == DOMAIN and entry.unique_id.endswith(f"_{self.entity_key}")
        }

    async def async_attach_runner(self, run_action: Callable[..., Any], *_: Any) -> CALLBACK_TYPE:
        self._run_action = run_action
        handle = self._handler()

        @callback
        def changed(data: Any) -> None:
            event = data.state_change_event
            handle(event.data["entity_id"], event.data["old_state"], event.data["new_state"], event.context)

        unsubscribe = async_track_target_selector_state_change_event(
            self._hass, self._target, changed, self._entities
        )
        if inspect.isawaitable(unsubscribe):  # in newer versions of Home Assistant
            unsubscribe = await unsubscribe

        @callback
        def detach() -> None:
            unsubscribe()
            self._detached()

        return detach

    def _handler(self) -> Callable[..., None]:
        raise NotImplementedError

    @callback
    def _detached(self) -> None:
        """Stop anything still waiting."""


class VisitTrigger(BirdfyTrigger):
    """Runs once per new event of the feeder's event entity."""

    def _match(self, attributes: dict[str, Any]) -> dict[str, Any] | None:
        """What the automation gets as `trigger`, or None if this visit is not wanted."""
        raise NotImplementedError

    def _handler(self) -> Callable[..., None]:
        # The last visit of each entity, so one that comes back after a restart
        # or a lost connection with the same visit doesn't run the automation.
        last: dict[str, str | None] = {}

        @callback
        def handle(entity_id: str, old: Any, new: Any, context: Any) -> None:
            if entity_id not in last and old is not None and old.state != "unavailable":
                last[entity_id] = old.attributes.get("event_id")
            if new is None or new.state == "unavailable":
                return
            event_id = new.attributes.get("event_id")
            known = entity_id in last
            previous = last.get(entity_id)
            last[entity_id] = event_id
            if not known or not event_id or event_id == previous:
                return
            if (payload := self._match(new.attributes)) is None:
                return
            for key in ("confidence", "visit_time", "event_id", "video", "video_url"):
                payload[key] = new.attributes.get(key)
            self._run_action(
                {"entity_id": entity_id, "from_state": old, "to_state": new, **payload},
                f"visit at {entity_id}",
                context,
            )

        return handle


class BirdSeenTrigger(VisitTrigger):
    entity_key = "visit"
    options_schema = vol.Schema({vol.Optional(CONF_SPECIES, default=[]): _names})

    def _match(self, attributes: dict[str, Any]) -> dict[str, Any] | None:
        species = list(attributes.get("species_list") or [])
        english = list(attributes.get("species_list_en") or [])
        if wanted := self._options[CONF_SPECIES]:
            seen = [
                index
                for index, names in enumerate(zip(species, english, strict=False))
                if any(same_species(name, one) for name in names for one in wanted)
            ]
            if not seen:
                return None
            # The wanted ones only, so a message names the right bird.
            species = [species[index] for index in seen]
            english = [english[index] for index in seen]
        return {
            "species": species[0] if species else None,
            "species_en": english[0] if english else None,
            "species_list": species,
            "bird_count": attributes.get("bird_count"),
        }


class NewSpeciesTrigger(VisitTrigger):
    entity_key = "visit"

    def _match(self, attributes: dict[str, Any]) -> dict[str, Any] | None:
        if not (species := list(attributes.get("new_species") or [])):
            return None
        return {"species": species[0], "species_list": species}


class AnimalSeenTrigger(VisitTrigger):
    entity_key = "animal"
    options_schema = vol.Schema({vol.Optional(CONF_ANIMAL, default=[]): _names})

    def _match(self, attributes: dict[str, Any]) -> dict[str, Any] | None:
        animals = list(attributes.get("animals") or [])
        candidates = list(attributes.get("candidates") or [])
        if wanted := {name.casefold() for name in self._options[CONF_ANIMAL]}:
            # Birdfy often only guesses: "Animal", with "Squirrel" as a candidate.
            animals = [name for name in (*animals, *candidates) if name.casefold() in wanted]
            if not animals:
                return None
        return {"animal": animals[0] if animals else None, "animals": animals}


class ConnectionTrigger(BirdfyTrigger):
    """Follows the cloud connection, ignoring moments when it is unknown."""

    entity_key = "cloud_connection"

    def _changed(self, entity_id: str, online: bool, since: datetime | None, payload: dict[str, Any]) -> None:
        raise NotImplementedError

    def _handler(self) -> Callable[..., None]:
        # The last known connection of each entity, and since when.
        last: dict[str, tuple[bool, datetime | None]] = {}

        @callback
        def handle(entity_id: str, old: Any, new: Any, context: Any) -> None:
            if entity_id not in last and old is not None and old.state in (STATE_ON, STATE_OFF):
                last[entity_id] = (old.state == STATE_ON, old.last_changed)
            if new is None or new.state not in (STATE_ON, STATE_OFF):
                return
            online = new.state == STATE_ON
            previous = last.get(entity_id)
            if previous is not None and previous[0] == online:
                return
            last[entity_id] = (online, new.last_changed)
            if previous is None:  # first known state, not a change
                return
            self._changed(
                entity_id,
                online,
                previous[1],
                {"entity_id": entity_id, "from_state": old, "to_state": new, "context": context},
            )

        return handle

    def _run(self, payload: dict[str, Any], description: str) -> None:
        context = payload.pop("context")
        self._run_action(payload, description, context)


class WentOfflineTrigger(ConnectionTrigger):
    options_schema = vol.Schema({vol.Optional(CONF_FOR, default=timedelta()): _duration})

    def __init__(self, hass: HomeAssistant, config: TriggerConfig) -> None:
        super().__init__(hass, config)
        self._waiting: dict[str, CALLBACK_TYPE] = {}

    def _changed(self, entity_id: str, online: bool, since: datetime | None, payload: dict[str, Any]) -> None:
        if cancel := self._waiting.pop(entity_id, None):
            cancel()
        if online:
            return
        wait: timedelta = self._options[CONF_FOR]
        payload["offline_since"] = payload["to_state"].last_changed
        payload["for"] = wait

        @callback
        def run(_now: datetime | None = None) -> None:
            self._waiting.pop(entity_id, None)
            self._run(payload, f"{entity_id} offline")

        if wait:
            self._waiting[entity_id] = async_call_later(self._hass, wait, run)
        else:
            run()

    @callback
    def _detached(self) -> None:
        for cancel in self._waiting.values():
            cancel()
        self._waiting.clear()


class CameOnlineTrigger(ConnectionTrigger):
    def _changed(self, entity_id: str, online: bool, since: datetime | None, payload: dict[str, Any]) -> None:
        if not online:
            return
        payload["offline_since"] = since
        payload["offline_for"] = payload["to_state"].last_changed - since if since else None
        self._run(payload, f"{entity_id} online")


TRIGGERS: dict[str, type[BirdfyTrigger]] = {
    "bird_seen": BirdSeenTrigger,
    "new_species_seen": NewSpeciesTrigger,
    "animal_seen": AnimalSeenTrigger,
    "went_offline": WentOfflineTrigger,
    "came_online": CameOnlineTrigger,
}


async def async_get_triggers(hass: HomeAssistant) -> dict[str, type[BirdfyTrigger]]:
    """The triggers this integration offers."""
    return TRIGGERS if SUPPORTED else {}
