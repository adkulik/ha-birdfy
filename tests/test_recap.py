"""History cards: recap periods and counts, the life list, and their websocket commands."""

from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from homeassistant.const import CONF_EMAIL
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.birdfy_connect.api import BirdfyDevice
from custom_components.birdfy_connect.const import CONF_PASSWORD_HASH, CONF_UDID, DOMAIN
from custom_components.birdfy_connect.recap import build_collage, build_life_list, build_recap, period_range
from custom_components.birdfy_connect.species import art_name, load_art

from .test_init import DEVICE, api_patch

NOW = (2026, 12, 23, 12, 0)  # a Wednesday


def local(*parts):
    """A timestamp from a local date and time."""
    return dt_util.as_utc(datetime(*parts, tzinfo=dt_util.get_default_time_zone())).timestamp()


def visit(stamp, *species):
    return {"timestamp": stamp, "species": list(species)}


def sample():
    """Sample visits, built inside a test so the test time zone applies."""
    return [
        visit(local(2026, 10, 5, 9), "Great Tit"),
        visit(local(2026, 11, 10, 9), "Great Tit", "Blue Tit (male)", "Blue Tit (female)"),
        visit(local(2026, 12, 1, 9), "Robin"),
        visit(local(2026, 12, 22, 9), "Great Tit"),
        visit(local(2026, 12, 23, 8), "Robin", "Wren"),
        visit(local(2026, 12, 23, 9), "bird"),
    ]


def recap(period, **kwargs):
    return build_recap(sample(), "en", period, now=dt_util.as_utc(datetime(*NOW, tzinfo=dt_util.get_default_time_zone())), **kwargs)


@pytest.mark.parametrize(
    ("period", "today", "first_weekday", "expected"),
    [
        ("today", date(2026, 12, 23), 0, (date(2026, 12, 23), date(2026, 12, 24))),
        ("yesterday", date(2027, 1, 1), 0, (date(2026, 12, 31), date(2027, 1, 1))),
        ("this_week", date(2026, 12, 23), 0, (date(2026, 12, 21), date(2026, 12, 28))),
        ("this_week", date(2026, 12, 23), 6, (date(2026, 12, 20), date(2026, 12, 27))),
        ("this_week", date(2026, 12, 23), 2, (date(2026, 12, 23), date(2026, 12, 30))),
        ("this_month", date(2026, 12, 23), 0, (date(2026, 12, 1), date(2027, 1, 1))),
        ("last_month", date(2026, 1, 15), 0, (date(2025, 12, 1), date(2026, 1, 1))),
        ("this_year", date(2026, 12, 23), 0, (date(2026, 1, 1), date(2027, 1, 1))),
        ("all", date(2026, 12, 23), 0, (None, None)),
        ("2026-02", date(2026, 12, 23), 0, (date(2026, 2, 1), date(2026, 3, 1))),
        ("2025", date(2026, 12, 23), 0, (date(2025, 1, 1), date(2026, 1, 1))),
    ],
)
def test_period_range(period, today, first_weekday, expected):
    assert period_range(period, today, first_weekday) == expected


@pytest.mark.parametrize(
    "period",
    ["2026-13", "2026-1", "next_week", "", "1900", "12026", "1969-12", "9999", "9999-12", "\uff12\uff10\uff12\uff16"],
)
def test_unknown_period(period):
    with pytest.raises(ValueError):
        period_range(period, date(2026, 12, 23))


async def test_recap_counts_and_new_species(hass):
    month = recap("this_month")
    assert month["visits"] == 4  # an unidentified visit still counts
    assert month["species"] == {"Robin": 2, "Great Tit": 1, "Wren": 1}
    assert month["species_count"] == 3
    assert month["unidentified_visits"] == 1
    assert month["active_days"] == 3
    assert month["hours"] == [0] * 8 + [1, 3] + [0] * 14  # local hours of December's visits
    assert month["new_species"] == ["Robin", "Wren"]  # in order of first sighting
    assert (month["start"], month["end"]) == ("2026-12-01", "2026-12-31")
    assert month["today"] == {"visits": 2, "species_count": 2, "new_species": ["Wren"]}
    assert month["earliest_visit"] == "2026-10-05"
    assert month["months"] == ["2026-12", "2026-11", "2026-10"]
    assert month["years"] == ["2026"]

    last = recap("last_month")
    # Each species counts once per visit, whatever its sex label.
    assert last["species"] == {"Blue Tit": 1, "Great Tit": 1}
    assert last["new_species"] == ["Blue Tit"]

    assert recap("yesterday")["species"] == {"Great Tit": 1}
    assert recap("this_week")["visits"] == 3
    # Nothing is new in the period the history starts in.
    assert recap("2026-10")["new_species"] == []
    assert recap("this_year")["new_species"] == []
    everything = recap("all")
    assert everything["visits"] == 6
    assert everything["new_species"] == []
    assert (everything["start"], everything["end"]) == (None, None)
    empty = recap("2025")
    assert (empty["visits"], empty["species"], empty["new_species"]) == (0, {}, [])
    assert empty["hours"] == [0] * 24


async def test_recap_ignores_visit_order(hass):
    forward = recap("this_month")
    backward = build_recap(
        list(reversed(sample())), "en", "this_month",
        now=dt_util.as_utc(datetime(*NOW, tzinfo=dt_util.get_default_time_zone())))
    assert backward == forward
    assert build_life_list(list(reversed(sample())), "en") == build_life_list(sample(), "en")


async def test_recap_local_days_across_daylight_saving(hass):
    """Visits near midnight count on their local day, in a zone with daylight saving."""
    original = dt_util.get_default_time_zone()
    dt_util.set_default_time_zone(dt_util.get_time_zone("Europe/Budapest"))
    try:
        utc = lambda *parts: datetime(*parts, tzinfo=dt_util.UTC).timestamp()  # noqa: E731
        visits = [
            visit(utc(2026, 9, 30, 22, 30), "Great Tit"),  # 1 Oct 00:30 summer time
            visit(utc(2026, 10, 24, 22, 30), "Robin"),  # 25 Oct 00:30, the night the clocks go back
            visit(utc(2026, 10, 25, 23, 30), "Robin"),  # 26 Oct 00:30 winter time
            visit(utc(2026, 10, 31, 23, 30), "Wren"),  # 1 Nov 00:30: November, not October
        ]
        now = utc(2026, 12, 1, 12)
        october = build_recap(visits, "en", "2026-10", now=dt_util.utc_from_timestamp(now))
        assert october["visits"] == 3
        assert october["active_days"] == 3
        assert october["hours"][0] == 3
        assert october["species"] == {"Robin": 2, "Great Tit": 1}
        november = build_recap(visits, "en", "2026-11", now=dt_util.utc_from_timestamp(now))
        assert (november["visits"], november["new_species"]) == (1, ["Wren"])
        assert october["months"] == ["2026-11", "2026-10"]
    finally:
        dt_util.set_default_time_zone(original)


async def test_life_list(hass):
    life = build_life_list(sample(), "en")
    # In order of first sighting; each species once per visit.
    assert [(e["species"], e["visits"]) for e in life] == [
        ("Great Tit", 3), ("Blue Tit", 1), ("Robin", 2), ("Wren", 1)]
    assert dt_util.parse_datetime(life[0]["first_seen"]).timestamp() == local(2026, 10, 5, 9)
    assert dt_util.parse_datetime(life[0]["last_seen"]).timestamp() == local(2026, 12, 22, 9)
    assert dt_util.parse_datetime(life[2]["last_seen"]).timestamp() == local(2026, 12, 23, 8)
    assert build_life_list([visit(local(2026, 12, 23, 8), "Great Tit")], "hu")[0]["species"] == "Széncinege"
    assert build_life_list([visit(local(2026, 12, 23, 8), "bird")], "en") == []


async def test_recap_translates_and_handles_no_history(hass):
    hungarian = build_recap([visit(local(2026, 12, 23, 8), "Great Tit")], "hu", "all")
    assert hungarian["species"] == {"Széncinege": 1}
    nothing = build_recap([], "en", "this_month")
    assert nothing["visits"] == 0
    assert nothing["earliest_visit"] is None
    assert nothing["new_species"] == [] and nothing["today"]["new_species"] == []
    assert nothing["months"] == [] and nothing["years"] == []


async def test_recap_ws_and_card_file(hass, hass_ws_client, hass_client):
    second = BirdfyDevice(serial="SN2", name="Ablak", model="Cam2 Pro", raw={"serialNumber": "SN2", "deviceName": "Ablak"})
    patches = api_patch([]) + [
        patch("custom_components.birdfy_connect.api.BirdfyApi.async_get_devices", AsyncMock(return_value=[DEVICE, second])),
    ]
    entry = MockConfigEntry(domain=DOMAIN, unique_id="recap", data={
        CONF_EMAIL: "r@b.hu", CONF_PASSWORD_HASH: "h", CONF_UDID: "android-x"})
    entry.add_to_hass(hass)
    for x in patches:
        x.start()
    try:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        cameras = entry.runtime_data.history._data["cameras"]
        # Just after local midnight, so "today" and "this month" hold whenever the test runs.
        now = dt_util.start_of_local_day().timestamp() + 180
        cameras.setdefault("SN123", {})["events"] = {
            "a": visit(now - 60, "Great Tit"),
            "b": visit(now - 120, "Great Tit", "Wren"),
        }
        cameras.setdefault("SN2", {})["events"] = {"a": visit(now - 60, "Robin")}
        cameras["SN2"]["pending"] = {"import": True}
        cameras["SN123"]["pending"] = {"since": now}  # a routine catch-up is not an import
        ws = await hass_ws_client(hass)

        async def call(**kwargs):
            call.id += 1
            await ws.send_json({"id": call.id, "type": f"{DOMAIN}/recap", **kwargs})
            return await ws.receive_json()
        call.id = 0

        both = (await call(period="all"))["result"]
        assert both["visits"] == 3  # each camera's visits count separately
        assert both["species"] == {"Great Tit": 2, "Robin": 1, "Wren": 1}
        assert both["serial"] is None and both["importing"] is True
        assert both["cameras"] == [{"serial": "SN2", "name": "Ablak"}, {"serial": "SN123", "name": "Etető"}]

        one = (await call(serial="SN123", period="today"))["result"]
        assert (one["visits"], one["serial"], one["importing"]) == (2, "SN123", False)
        assert one["species"] == {"Great Tit": 2, "Wren": 1}

        sensor = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, "SN2_total_visits")
        by_entity = (await call(entity_id=sensor))["result"]
        assert (by_entity["serial"], by_entity["period"], by_entity["visits"]) == ("SN2", "this_month", 1)
        assert by_entity["importing"] is True

        assert (await call(serial="nope"))["error"]["code"] == "not_found"
        assert (await call(entity_id="sun.sun"))["error"]["code"] == "not_found"
        assert (await call(period="next_week"))["error"]["code"] == "invalid_period"
        assert (await call(period=2026))["result"]["period"] == "2026"  # an unquoted YAML year
        assert not (await call(first_weekday=7))["success"]

        collage = (await call(type=f"{DOMAIN}/collage", period="all"))["result"]
        assert [(e["species"], e["art"], e["visits"]) for e in collage["species"]] == [
            ("Great Tit", "parus-major", 2),
            ("Robin", "erithacus-rubecula", 1),
            ("Wren", "troglodytes-troglodytes", 1),
        ]
        assert collage["species"][0]["last_visit"] == {"serial": "SN123", "id": "a"}
        assert collage["visits"] == 3 and collage["importing"] is True and len(collage["cameras"]) == 2
        assert (await call(type=f"{DOMAIN}/collage", period="nope"))["error"]["code"] == "invalid_period"
        assert (await call(type=f"{DOMAIN}/collage", serial="nope"))["error"]["code"] == "not_found"

        async def life(**kwargs):
            return await call(type=f"{DOMAIN}/life_list", **kwargs)

        everyone = (await life())["result"]
        assert [(e["species"], e["visits"]) for e in everyone["species"]] == [
            ("Great Tit", 2), ("Wren", 1), ("Robin", 1)]
        assert everyone["serial"] is None and everyone["importing"] is True
        assert len(everyone["cameras"]) == 2
        window = (await life(entity_id=sensor))["result"]
        assert ([e["species"] for e in window["species"]], window["serial"]) == (["Robin"], "SN2")
        assert (await life(serial="nope"))["error"]["code"] == "not_found"

        # A camera no longer on the account keeps its history, named from the device registry.
        devices = dr.async_get(hass)
        devices.async_get_or_create(config_entry_id=entry.entry_id, identifiers={(DOMAIN, "SN_OLD")}, name="Régi")
        cameras["SN_OLD"] = {"events": {"a": visit(now - 60, "Robin")}}
        cameras["SN_GONE"] = {"events": {"a": visit(now - 60, "Wren")}}
        kept = (await call(period="all"))["result"]
        assert kept["visits"] == 5
        assert {"serial": "SN_OLD", "name": "Régi"} in kept["cameras"]
        assert {"serial": "SN_GONE", "name": "SN_GONE"} in kept["cameras"]
        assert (await life(serial="SN_OLD"))["result"]["species"][0]["species"] == "Robin"

        # An entity of another integration, even one with a device, is not a Birdfy camera.
        other = MockConfigEntry(domain="other")
        other.add_to_hass(hass)
        device = devices.async_get_or_create(config_entry_id=other.entry_id, identifiers={("other", "x")})
        foreign = er.async_get(hass).async_get_or_create("sensor", "other", "x", device_id=device.id)
        assert (await call(entity_id=foreign.entity_id))["error"]["code"] == "not_found"

        # A second account with its own species language: its camera's names use it.
        history = SimpleNamespace(
            serials=lambda: ["SN9"], importing=lambda serial: False,
            visits=lambda serial: [visit(now - 60, "Great Tit")])
        account = SimpleNamespace(
            states={"SN9": SimpleNamespace(device=SimpleNamespace(name="Kert"))}, history=history, language="hu")
        loaded = hass.config_entries.async_loaded_entries(DOMAIN)
        with patch.object(
            hass.config_entries, "async_loaded_entries",
            return_value=[*loaded, SimpleNamespace(runtime_data=account, entry_id="second")],
        ):
            assert (await call(serial="SN9", period="all"))["result"]["species"] == {"Széncinege": 1}
            assert (await life(serial="SN9"))["result"]["species"][0]["species"] == "Széncinege"
            together = (await call(period="all"))["result"]
            assert together["species"]["Great Tit"] == 3  # all cameras: the first account's language

        client = await hass_client()
        response = await client.get("/birdfy_connect/birdfy-history-cards.js")
        assert response.status == 200
        text = await response.text()
        assert "birdfy-recap-card" in text and "birdfy-life-list-card" in text and "birdfy-collage-card" in text
        assert await hass.config_entries.async_unload(entry.entry_id)
    finally:
        for x in patches:
            x.stop()


def test_rolling_periods():
    today = date(2026, 12, 28)
    assert period_range("last_7_days", today) == (date(2026, 12, 22), date(2026, 12, 29))
    assert period_range("last_30_days", today) == (date(2026, 11, 29), date(2026, 12, 29))


async def test_collage_period_and_unknown_species(hass):
    visits = [
        ("SN1", "old", visit(local(2026, 12, 1, 9), "Great Tit")),
        ("SN1", "new", visit(local(2026, 12, 23, 9), "Great Tit (male)", "Great Tit (female)")),
        ("SN1", "odd", visit(local(2026, 12, 23, 8), "Squirrel")),
        ("SN1", "none", visit(local(2026, 12, 23, 7), "bird")),
    ]
    now = dt_util.as_utc(datetime(*NOW, tzinfo=dt_util.get_default_time_zone()))
    week = build_collage(visits, "hu", "last_7_days", now=now)
    assert [(e["species"], e["art"], e["visits"], e["last_visit"]["id"]) for e in week["species"]] == [
        ("Squirrel", None, 1, "odd"), ("Széncinege", "parus-major", 1, "new")]
    assert week["visits"] == 3
    assert build_collage(visits, "en", "all", now=now)["species"][0]["visits"] == 2


def test_illustration_names():
    load_art()
    assert art_name("Eurasian Blue Tit") == art_name("Blue Tit") == "cyanistes-caeruleus"
    assert art_name("Common Wood-Pigeon") == "columba-palumbus"
    assert art_name("Squirrel") is None


async def test_media_of_an_earlier_visit(hass):
    """A visit of the saved history that left the recent list is looked up at Birdfy."""
    from homeassistant.components.media_source import Unresolvable

    from custom_components.birdfy_connect.media_source import _async_find_event

    found = SimpleNamespace(alarm_id="a")
    page = AsyncMock(return_value=([SimpleNamespace(alarm_id="b"), found], None))
    coordinator = SimpleNamespace(
        api=SimpleNamespace(async_get_event_page=page),
        history=SimpleNamespace(visit_ids=lambda serial: [("a", visit(1000, "Wren")), ("c", visit(1000, "Wren"))]))
    state = SimpleNamespace(find_event=lambda one: None, device=SimpleNamespace(serial="SN1", is_nest=False))
    assert await _async_find_event(coordinator, state, "a") is found
    page.assert_awaited_once_with("SN1", start_ms=940_000, end_ms=1_060_000)
    for unknown in ("c", "x"):  # no longer at Birdfy; never in the history
        with pytest.raises(Unresolvable):
            await _async_find_event(coordinator, state, unknown)
    assert page.await_count == 2
