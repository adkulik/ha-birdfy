"""Tests for the automation triggers."""
from datetime import timedelta
import json
import time
from unittest.mock import AsyncMock, patch

import pytest

from homeassistant.const import CONF_EMAIL
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.birdfy_connect import trigger
from custom_components.birdfy_connect.api import BirdfyEvent, BirdfyStatus
from custom_components.birdfy_connect.const import CONF_PASSWORD_HASH, CONF_UDID, DOMAIN
from custom_components.birdfy_connect.species import same_species

from .test_init import DEVICE, api_patch

pytestmark = pytest.mark.skipif(not trigger.SUPPORTED, reason="this Home Assistant has no such triggers")


def event(alarm_id, ago=5, group="bird", *names, candidates=None):
    objects = [{"desc": name, "confidence": 80, "track": str(i)} for i, name in enumerate(names)]
    return BirdfyEvent.from_api({
        "alarmId": alarm_id, "alertTime": int((time.time() - ago) * 1000), "aiRecognitionStatus": "auto_success",
        "labelMask": 32 if group == "bird" else 16, "candidates": {"1": candidates} if candidates else None,
        "description": json.dumps({"aiLabels": {"1": [{"name": group, "objects": objects}]}})})


@pytest.fixture
async def feeder(hass):
    """A feeder with one earlier visit; .poll(*events) makes the integration find new ones."""
    class Feeder:
        events = [event("first", 600, "bird", "Great Tit")]
        clock = dt_util.utcnow()
        calls: list = []

        async def poll(self, *new):
            for one in new:
                self.events.insert(0, one)
            self.clock += timedelta(seconds=61)
            async_fire_time_changed(hass, self.clock)
            await hass.async_block_till_done()

        async def automate(self, key, options=None, target=None):
            config = {"trigger": f"{DOMAIN}.{key}", "target": target or {"device_id": self.device_id}}
            if options is not None:
                config["options"] = options
            assert await async_setup_component(hass, "automation", {"automation": {
                "triggers": [config], "actions": [{"action": "test.run", "data": {
                    "species": "{{ trigger.species | default('-') }}", "list": "{{ trigger.species_list | default([]) }}",
                    "animal": "{{ trigger.animal | default('-') }}", "event": "{{ trigger.event_id | default('-') }}",
                    "offline": "{{ (trigger.offline_for | default(None)) is not none }}"}}],
                "mode": "queued"}})
            await hass.async_block_till_done()
            assert hass.states.get("automation.automation_0").state == "on"

        def names(self, field="species"):
            return [call.data[field] for call in self.calls]

    feeder = Feeder()
    feeder.calls = []
    feeder.events = list(Feeder.events)

    async def run(call):
        feeder.calls.append(call)

    hass.services.async_register("test", "run", run)
    entry = MockConfigEntry(domain=DOMAIN, unique_id="42", options={"species_language": "hu"}, data={
        CONF_EMAIL: "a@b.hu", CONF_PASSWORD_HASH: "h", CONF_UDID: "android-x"})
    entry.add_to_hass(hass)
    patches = api_patch(feeder.events)
    for one in patches:
        one.start()
    try:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        feeder.entry = entry
        feeder.device_id = er.async_get(hass).async_get("event.eteto_bird_visit").device_id
        yield feeder
    finally:
        for one in patches:
            one.stop()


async def test_every_bird(hass, feeder):
    await feeder.automate("bird_seen")
    await feeder.poll()
    assert feeder.calls == []
    # Three visits in one poll: each runs the automation, in order; an animal doesn't.
    await feeder.poll(event("a", 30, "bird", "Great Tit"), event("b", 20, "bird", "Eurasian Blue Tit"),
                      event("s", 15, "animal", "Squirrel"), event("c", 10, "bird", "Robin"))
    assert feeder.names("event") == ["a", "b", "c"]
    assert feeder.names() == ["Széncinege", "Kék cinege", "Vörösbegy"]
    await feeder.poll()
    assert len(feeder.calls) == 3


@pytest.mark.parametrize("wanted", [["kék cinege"], ["Blue Tit"], "Eurasian blue tit", ["Tengelic", "Kék cinege"]])
async def test_chosen_species(hass, feeder, wanted):
    await feeder.automate("bird_seen", {"species": wanted})
    await feeder.poll(event("a", 30, "bird", "Great Tit"), event("b", 20, "bird", "Great Tit", "Eurasian Blue Tit"))
    assert feeder.names("event") == ["b"]
    assert feeder.names() == ["Kék cinege"]  # not the other bird of that visit


async def test_new_species(hass, feeder):
    await feeder.automate("new_species_seen")
    # The visit from before the start isn't in the history, so the first great tit is new.
    await feeder.poll(event("a", 0, "bird", "Great Tit (male)"))
    await feeder.poll(event("b", 0, "bird", "Great Tit (female)"), event("c", 0, "bird", "Great Tit", "Robin"),
                      event("d", 0, "bird", "Robin"), event("e", 0, "bird", "Bird"))
    assert feeder.names("event") == ["a", "c"]
    assert feeder.names()[1] == "Vörösbegy"
    assert hass.states.get("event.eteto_bird_visit").attributes["new_species"] == []


async def test_no_new_species_during_import(hass, feeder):
    history = feeder.entry.runtime_data.history
    with patch.object(history, "importing", return_value=True):
        assert history.new_species("SN123", [event("x", 0, "bird", "Robin")]) == {}
    assert history.new_species("SN123", [event("x", 0, "bird", "Robin")]) == {"x": ["Robin"]}


async def test_animals(hass, feeder):
    await feeder.automate("animal_seen", {"animal": ["Squirrel"]})
    await feeder.poll(event("a", 40, "animal", "Dog"), event("b", 30, "animal", "Animal", "Squirrel"),
                      event("c", 20, "animal", "Animal", candidates=["Squirrel"]), event("d", 10, "bird", "Robin"))
    assert feeder.names("event") == ["b", "c"]
    assert feeder.names("animal") == ["Squirrel", "Squirrel"]


async def test_same_visit_again_does_not_run(hass, feeder):
    """A restart, reload or lost connection brings the last visit back."""
    await feeder.automate("bird_seen")
    await feeder.poll(event("a", 0, "bird", "Robin"))
    assert len(feeder.calls) == 1
    await hass.config_entries.async_reload(feeder.entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("event.eteto_bird_visit").attributes["event_id"] == "a"
    assert len(feeder.calls) == 1
    entity = "event.eteto_bird_visit"
    state = hass.states.get(entity)
    hass.states.async_set(entity, "unavailable")
    hass.states.async_set(entity, state.state, state.attributes)
    await hass.async_block_till_done()
    assert len(feeder.calls) == 1
    # A visit found right after the connection returns does run it.
    hass.states.async_set(entity, "unavailable")
    hass.states.async_set(entity, dt_util.utcnow().isoformat(), {**state.attributes, "event_id": "b"})
    await hass.async_block_till_done()
    assert feeder.names("event") == ["a", "b"]


@pytest.fixture
def connection(hass, feeder):
    """Register the connection entity of the feeder and set its state."""
    entity_id = er.async_get(hass).async_get_or_create(
        "binary_sensor", DOMAIN, "SN123_cloud_connection", suggested_object_id="link",
        device_id=feeder.device_id, config_entry=feeder.entry).entity_id

    async def change(state):
        hass.states.async_set(entity_id, state)
        await hass.async_block_till_done()

    return change


async def test_offline_and_online(hass, feeder, connection):
    await connection("on")
    await feeder.automate("went_offline")
    await connection("unavailable")
    await connection("on")
    assert feeder.calls == []
    await connection("off")
    assert len(feeder.calls) == 1
    await connection("unavailable")
    await connection("off")  # still the same outage
    assert len(feeder.calls) == 1


async def test_offline_for_a_while(hass, feeder, connection):
    await connection("on")
    await feeder.automate("went_offline", {"for": {"hours": 2}})
    await connection("off")
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(hours=1))
    await connection("on")
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(hours=3))
    await hass.async_block_till_done()
    assert feeder.calls == []  # back in time
    await connection("off")
    await connection("unavailable")
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(hours=2, seconds=5))
    await hass.async_block_till_done()
    assert len(feeder.calls) == 1


async def test_back_online(hass, feeder, connection):
    await connection("off")
    await feeder.automate("came_online")
    await connection("unavailable")
    await connection("on")
    assert feeder.names("offline") == [True]


@pytest.mark.parametrize(("key", "config"), [
    ("bird_seen", {}), ("went_offline", {"target": {"device_id": "x"}, "options": {"for": "soon"}}),
    ("bird_seen", {"target": {"device_id": "x"}, "options": {"species": [1]}}),
    ("came_online", {"target": {"device_id": "x"}, "options": {"nope": 1}})])
async def test_invalid(hass, key, config):
    from homeassistant.exceptions import HomeAssistantError
    with pytest.raises(HomeAssistantError):
        await trigger.TRIGGERS[key].async_validate_config(hass, config)


async def test_descriptions(hass, feeder):
    """The editor offers every trigger, with a name and an icon."""
    from pathlib import Path

    from homeassistant.helpers.trigger import async_get_all_descriptions

    assert await async_setup_component(hass, "automation", {})
    descriptions = await async_get_all_descriptions(hass)
    folder = Path(trigger.__file__).parent
    texts = [json.loads((folder / name).read_text())["triggers"]
             for name in ("strings.json", "translations/en.json", "translations/hu.json", "icons.json")]
    for key in trigger.TRIGGERS:
        assert descriptions[f"{DOMAIN}.{key}"]["target"]
        assert all(key in text for text in texts)
        for text in texts[:3]:
            assert set(text[key].get("fields", {})) == set(descriptions[f"{DOMAIN}.{key}"]["fields"])


def test_same_species():
    assert same_species("Eurasian Blue Tit", "blue tit") and same_species("Blue Tit", "Eurasian Blue Tit")
    assert same_species("Common Wood-Pigeon", "Common wood pigeon")
    assert same_species("House Sparrow (male)", "house sparrow") and same_species("Házi veréb (hím)", "Házi veréb")
    assert not same_species("House Sparrow (male)", "House Sparrow (female)")
    assert not same_species("European Robin", "American Robin")
    assert not same_species("Great Tit", "Blue Tit")
