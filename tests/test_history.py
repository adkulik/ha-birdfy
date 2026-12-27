"""Visit history, migration and catch-up tests."""

import asyncio
from datetime import timedelta
import logging
from unittest.mock import AsyncMock, patch

from homeassistant.helpers.storage import Store
import pytest
from homeassistant.util import dt as dt_util

from custom_components.birdfy_connect.api import BirdfyError, BirdfyEvent
from custom_components.birdfy_connect.history import VisitHistory


def event(alarm_id, timestamp, species=(), bird=True):
    return BirdfyEvent(
        alarm_id=alarm_id, timestamp=timestamp, species=list(species),
        ai_status="auto_success" if bird else "auto_nobirds",
        bird_count=len(species), confidence=None, candidates=[],
    )


async def test_history_counts_and_resume(hass):
    now = dt_util.utcnow().timestamp()
    first = event("a", now - 30, ["House Sparrow (male)", "House Sparrow (female)", "Wren"])
    second = event("b", now - 20, ["unknown"])
    motion = event("motion", now - 10, bird=False)
    api = AsyncMock()
    api.async_get_event_page.side_effect = [([first, second, first, motion], {"page": 2}), ([], None)]
    history = VisitHistory(hass, "entry", 7)
    await history.async_load()
    await history.async_update(api, "camera1", [first, second, motion])
    await history.async_save()
    assert history.total("camera1") == 2
    assert history.summary("camera1", "en")["species"] == {"House Sparrow": 1, "Wren": 1}
    assert not history.summary("camera1", "en")["history_import_pending"]
    assert api.async_get_event_page.call_args_list[1].kwargs["cursor"] == {"page": 2}
    assert history._data["cameras"]["camera1"]["events"]["a"]["species"] == first.species

    restarted = VisitHistory(hass, "entry", 7)
    await restarted.async_load()
    api.async_get_event_page.side_effect = [([first, event("c", dt_util.utcnow().timestamp(), ["Wren"])], None), ([], None)]
    await restarted.async_update(api, "camera1", [first])
    assert restarted.total("camera1") == 3
    assert restarted.summary("camera1", "en")["species"] == {"Wren": 2, "House Sparrow": 1}
    api.async_get_event_page.side_effect = None
    api.async_get_event_page.return_value = ([], None)
    await restarted.async_update(api, "camera2", [])
    assert restarted.total("camera2") == 0


async def test_history_starts_now_and_retries_failed_page(hass):
    now = dt_util.utcnow()
    old = event("old", (now - timedelta(days=1)).timestamp(), ["Wren"])
    api = AsyncMock()
    history = VisitHistory(hass, "entry", 0)
    await history.async_load()
    await history.async_update(api, "camera", [old])
    assert history.total("camera") == 0
    api.async_get_event_page.assert_not_called()
    await history.async_save()
    history = VisitHistory(hass, "entry", 30)
    await history.async_load()
    api.async_get_event_page.side_effect = BirdfyError("temporary error")
    await history.async_update(api, "camera", [])
    assert history.summary("camera", "en")["history_import_pending"]
    await history.async_save()
    history = VisitHistory(hass, "entry", 30)
    await history.async_load()
    api.async_get_event_page.side_effect = [([old], None), ([], None)]
    await history.async_update(api, "camera", [])
    assert history.total("camera") == 1


async def test_companion_migration_keeps_data_and_is_idempotent(hass):
    stamp = dt_util.utcnow().isoformat()
    legacy = {"events": {
        "camera:a": {"timestamp": stamp, "species": ["House Sparrow"],
                     "media": {"species": ["House Sparrow (female)"]}, "photos": {"a": "file.jpg"}},
        "camera:motion": {"timestamp": stamp, "species": [], "motion": True},
        "other:a": {"timestamp": stamp, "species": ["Wren"]},
    }}
    legacy_store = Store(hass, 1, "birdfy_archive.history")
    await legacy_store.async_save(legacy)
    api = AsyncMock()
    api.async_get_event_page.return_value = ([], None)
    for _ in range(2):
        history = VisitHistory(hass, "entry", 0)
        await history.async_load()
        await history.async_update(api, "camera", [])
        await history.async_save()
        assert history.total("camera") == 1
        assert history.total("other") == 0
        assert history._data["cameras"]["camera"]["events"]["a"]["species"] == ["House Sparrow (female)"]
    assert await legacy_store.async_load() == legacy


async def test_history_pages_without_cursor_step_back_the_window(hass):
    now = dt_util.utcnow().timestamp()
    newer = [event(f"n{i}", now - 60 - i, ["Wren"]) for i in range(3)]
    older = [event(f"o{i}", now - 3600 - i, ["Wren"]) for i in range(2)]
    api = AsyncMock()
    api.async_get_event_page.side_effect = [(newer, None), (older, None), ([], None)]
    history = VisitHistory(hass, "entry", -1)
    await history.async_load()
    await history.async_update(api, "camera", [])
    second = api.async_get_event_page.call_args_list[1].kwargs
    assert second["end_ms"] == int(newer[-1].timestamp * 1000) + 1
    assert second["cursor"] is None
    assert history.summary("camera", "en")["history_import_pending"]
    await history.async_update(api, "camera", [])
    assert history.total("camera") == 5
    assert not history.summary("camera", "en")["history_import_pending"]


async def test_history_repeated_cursor_preserves_pending_import(hass):
    now = dt_util.utcnow().timestamp()
    page = [event("a", now - 60, ["Wren"])]
    api = AsyncMock()
    api.async_get_event_page.return_value = (page, {"page": 1})
    history = VisitHistory(hass, "entry", -1)
    await history.async_load()
    await history.async_update(api, "camera", [])
    assert api.async_get_event_page.call_count == 2
    assert history.summary("camera", "en")["history_import_pending"]
    camera = history._data["cameras"]["camera"]
    assert camera["last_sync"] == camera["recording_since"]
    assert camera["pending"]["cursor"] == {"page": 1}
    await history.async_update(api, "camera", [])
    assert api.async_get_event_page.call_count == 2  # backed off
    await history.async_save()

    restarted = VisitHistory(hass, "entry", -1)
    await restarted.async_load()
    older = event("b", now - 120, ["Wren"])
    api.async_get_event_page.side_effect = [([older], {"page": 2}), ([], None)]
    await restarted.async_update(api, "camera", [])
    assert api.async_get_event_page.call_args_list[2].kwargs["cursor"] == {"page": 1}
    assert restarted.total("camera") == 2
    assert not restarted.summary("camera", "en")["history_import_pending"]


async def test_no_history_catch_up_respects_recording_start(hass):
    api = AsyncMock()
    history = VisitHistory(hass, "entry", 0)
    await history.async_load()
    await history.async_update(api, "camera", [])
    camera = history._data["cameras"]["camera"]
    start = dt_util.parse_datetime(camera["recording_since"])
    before = event("before", (start - timedelta(minutes=2)).timestamp(), ["Wren"])
    after = event("after", (start + timedelta(seconds=1)).timestamp(), ["Wren"])
    api.async_get_event_page.return_value = ([after, before], None)
    history.request_catch_up()
    with patch("custom_components.birdfy_connect.history.dt_util.utcnow", return_value=start + timedelta(seconds=2)):
        await history.async_update(api, "camera", [])
    assert api.async_get_event_page.call_args.kwargs["start_ms"] >= start.timestamp() * 1000
    assert set(camera["events"]) == {"after"}
    assert not history.summary("camera", "en")["history_import_pending"]


async def test_no_history_repairs_saved_catch_up_window(hass):
    api = AsyncMock()
    history = VisitHistory(hass, "entry", 0)
    await history.async_load()
    await history.async_update(api, "camera", [])
    camera = history._data["cameras"]["camera"]
    start = dt_util.parse_datetime(camera["recording_since"])
    before = event("before", (start - timedelta(minutes=2)).timestamp(), ["Wren"])
    after = event("after", (start + timedelta(seconds=1)).timestamp(), ["Wren"])
    camera["pending"] = {"start_ms": int(before.timestamp * 1000),
                         "end_ms": int((start + timedelta(seconds=2)).timestamp() * 1000),
                         "cursor": {"stale": True}}
    await history.async_save()

    restarted = VisitHistory(hass, "entry", 0)
    await restarted.async_load()
    api.async_get_event_page.return_value = ([after, before], None)
    await restarted.async_update(api, "camera", [])
    assert api.async_get_event_page.call_args.kwargs["cursor"] is None
    assert api.async_get_event_page.call_args.kwargs["start_ms"] >= start.timestamp() * 1000
    assert restarted.total("camera") == 1
    assert not restarted.summary("camera", "en")["history_import_pending"]


async def test_history_failure_never_stops_the_poll(hass):
    api = AsyncMock()
    api.async_get_event_page.side_effect = RuntimeError("unexpected")
    history = VisitHistory(hass, "entry", 30)
    await history.async_load()
    now = dt_util.utcnow().timestamp()
    await history.async_update(api, "camera", [event("live", now + 5, ["Wren"])])
    assert list(history._data["cameras"]["camera"]["events"]) == ["live"]
    assert history.total("camera") is None  # the import range is still pending
    assert history.summary("camera", "en")["history_import_pending"]


async def test_companion_migration_skips_malformed_records(hass):
    stamp = dt_util.utcnow().isoformat()
    await Store(hass, 1, "birdfy_archive.history").async_save({"events": {
        "camera:ok": {"timestamp": stamp, "species": ["Wren"], "media": None},
        "camera:no-time": {"species": ["Wren"]},
        "camera:bad-time": {"timestamp": 12345, "species": ["Wren"]},
        "camera:bad-labels": {"timestamp": stamp, "species": "Wren"},
        "camera:not-a-record": "text",
    }})
    api = AsyncMock()
    api.async_get_event_page.return_value = ([], None)
    history = VisitHistory(hass, "entry", 0)
    await history.async_load()
    await history.async_update(api, "camera", [])
    assert history.total("camera") == 1
    assert history.summary("camera", "en")["species"] == {"Wren": 1}


def test_large_history_attributes_are_not_recorded():
    from custom_components.birdfy_connect.sensor import BirdfyHistorySensor, BirdfySensor

    recorded_out = BirdfyHistorySensor._Entity__combined_unrecorded_attributes
    assert {"visits_by_day", "first_seen", "species"} <= recorded_out
    assert "species" not in BirdfySensor._Entity__combined_unrecorded_attributes


async def test_daily_totals_cover_two_months_and_monthly_totals_everything(hass):
    now = dt_util.now()
    this_month = now - timedelta(seconds=5)  # always in the past, normally this month
    last_month = (now.replace(day=1) - timedelta(days=1)).replace(day=1, hour=12)
    older = (last_month - timedelta(days=1)).replace(day=1)
    stamps = [this_month, last_month, older, older + timedelta(days=1)]
    api = AsyncMock()
    api.async_get_event_page.side_effect = [
        ([event(f"v{i}", stamp.timestamp(), ["Wren"]) for i, stamp in enumerate(stamps)], None),
        ([], None),
    ]
    history = VisitHistory(hass, "entry", -1)
    await history.async_load()
    await history.async_update(api, "camera", [])
    summary = history.summary("camera", "en")
    assert summary["visits_by_day"] == {
        last_month.date().isoformat(): 1, this_month.date().isoformat(): 1,
    }
    assert summary["visits_by_month"] == {
        older.strftime("%Y-%m"): 2, last_month.strftime("%Y-%m"): 1, this_month.strftime("%Y-%m"): 1,
    }
    assert history.total("camera") == 4


async def test_lost_connection_requests_catch_up(hass):
    api = AsyncMock()
    api.async_get_event_page.return_value = ([], None)
    history = VisitHistory(hass, "entry", 0)
    await history.async_load()
    await history.async_update(api, "camera", [])
    api.async_get_event_page.assert_not_called()
    history.request_catch_up()
    await history.async_update(api, "camera", [])
    assert api.async_get_event_page.call_count == 1
    await history.async_update(api, "camera", [])
    assert api.async_get_event_page.call_count == 1  # only once per request


async def test_stalled_import_finishes_after_a_few_tries(hass):
    now = dt_util.utcnow().timestamp()
    api = AsyncMock()
    api.async_get_event_page.return_value = ([event("a", now - 60, ["Wren"])], {"page": 1})
    history = VisitHistory(hass, "entry", -1)
    await history.async_load()
    for _ in range(3):
        history._retry_after.clear()
        await history.async_update(api, "camera", [])
    assert history.total("camera") == 1
    assert not history.summary("camera", "en")["history_import_pending"]


def test_history_range_option_values():
    import json
    import re
    from pathlib import Path

    from custom_components.birdfy_connect.config_flow import _history_choice, _history_days

    assert _history_choice(-1) == "all" and _history_days("all") == -1
    assert _history_choice(30) == "30" and _history_days("30") == 30
    assert _history_days(None) == 0
    assert _history_choice(365) == "all" and _history_choice(0) == "0"
    assert _history_choice(14) == "14" and _history_days("14") == 14
    root = Path(__file__).parent.parent / "custom_components" / "birdfy_connect"
    for path in [root / "strings.json", *sorted((root / "translations").glob("*.json"))]:
        options = json.loads(path.read_text(encoding="utf-8"))["selector"]["history_days"]["options"]
        # hassfest: keys are [a-z0-9-_]+ and cannot start or end with - or _.
        assert all(re.fullmatch(r"[a-z0-9]([a-z0-9-_]*[a-z0-9])?", key) for key in options), path


def test_bird_detection_without_recognition_counts_everywhere():
    failed = BirdfyEvent(alarm_id="x", timestamp=1.0, species=[], ai_status="auto_error",
                         bird_count=0, confidence=None, candidates=[], raw={"labelMask": 32})
    motion = BirdfyEvent(alarm_id="y", timestamp=1.0, species=[], ai_status="auto_error",
                         bird_count=0, confidence=None, candidates=[], raw={"labelMask": 4})
    broken = BirdfyEvent(alarm_id="z", timestamp=1.0, species=[], ai_status="auto_error",
                         bird_count=0, confidence=None, candidates=[], raw={"labelMask": "x"})
    assert failed.is_bird and not motion.is_bird and not broken.is_bird


async def test_total_is_unknown_until_the_import_has_finished(hass):
    now = dt_util.utcnow().timestamp()
    api = AsyncMock()
    api.async_get_event_page.side_effect = [
        ([event("a", now - 60, ["Wren"])], {"page": 1}),
        ([event("b", now - 120, ["Wren"])], {"page": 2}),
        ([], None),
    ]
    history = VisitHistory(hass, "entry", 30)
    await history.async_load()
    await history.async_update(api, "camera", [])
    assert history.total("camera") is None
    await history.async_update(api, "camera", [])
    assert history.total("camera") == 2
    # Later catch-ups count normally and never hide the total.
    history.request_catch_up()
    api.async_get_event_page.side_effect = None
    api.async_get_event_page.return_value = ([event("c", now - 30, ["Wren"])], {"page": 9})
    await history.async_update(api, "camera", [])
    assert history.summary("camera", "en")["history_import_pending"]
    assert history.total("camera") == 3


async def test_removing_the_entry_deletes_only_its_history(hass):
    from unittest.mock import patch

    from custom_components.birdfy_connect.history import async_remove_history

    removed = []

    async def remove(store):
        removed.append(store.key)

    with patch.object(Store, "async_remove", remove):
        await async_remove_history(hass, "entry")
    assert removed == ["birdfy_connect.history.entry", "birdfy_connect.history.entry.unreadable"]


class Pages:
    """Birdfy without cursors: newest first, up to end_ms, `limit` per page."""

    def __init__(self, events, inclusive=True):
        self.events = sorted(events, key=lambda e: e.timestamp, reverse=True)
        self.inclusive = inclusive
        self.calls = 0

    async def async_get_event_page(self, serial, *, limit, cursor=None, start_ms=None, end_ms=None):
        self.calls += 1
        rows = [e for e in self.events if end_ms is None or (
            int(e.timestamp * 1000) <= end_ms if self.inclusive else int(e.timestamp * 1000) < end_ms)]
        return rows[:limit], None


@pytest.mark.parametrize("inclusive", [True, False])
async def test_visits_sharing_a_moment_at_a_page_edge_are_all_read(hass, caplog, inclusive):
    now = int(dt_util.utcnow().timestamp())
    edge = now - 3600
    # The page ends between two visits recorded in the same second (whole seconds, as
    # Birdfy may report them), whether the end of the window is inclusive or not.
    events = [event("a", now - 60, ["Wren"]), event("x", now - 120, ["Wren"]),
              event("b", edge, ["Wren"]), event("c", edge, ["Robin"]), event("d", edge - 60, ["Wren"])]
    api = Pages(events, inclusive)
    caplog.set_level(logging.DEBUG, "custom_components.birdfy_connect")
    history = VisitHistory(hass, "entry", -1)
    await history.async_load()
    with patch("custom_components.birdfy_connect.history._PAGE_SIZE", 3):
        await history.async_update(api, "camera", [])
        await history.async_update(api, "camera", [])
    assert history.total("camera") == 5
    # The end of the history is recognised, not taken for a stalled import.
    assert not history.summary("camera", "en")["history_import_pending"]
    assert api.calls == 4  # the last one, past the oldest moment, comes back empty
    assert "stopped making progress" not in caplog.text


async def test_a_full_page_at_one_moment_still_reads_the_older_history(hass):
    # Milliseconds and an inclusive end: a full page within the last two milliseconds.
    base = int(dt_util.utcnow().timestamp() * 1000) - 3_600_000
    events = [event("e1", (base + 1) / 1000, ["Wren"]), event("e2", (base + 1) / 1000, ["Wren"]),
              event("e3", base / 1000, ["Wren"]), event("e4", base / 1000, ["Wren"]),
              event("e5", (base - 500) / 1000, ["Wren"])]
    api = Pages(events, inclusive=True)
    history = VisitHistory(hass, "entry", -1)
    await history.async_load()
    with patch("custom_components.birdfy_connect.history._PAGE_SIZE", 3):
        for _ in range(3):
            await history.async_update(api, "camera", [])
    # As in 0.14.0, a visit squeezed out at that moment may be missed, never the rest.
    assert not history.summary("camera", "en")["history_import_pending"]
    assert "e5" in history._data["cameras"]["camera"]["events"]


async def test_a_page_shortened_by_dropped_rows_still_reads_the_older_history(hass):
    now = dt_util.utcnow().timestamp()
    edge = now - 3600
    # Birdfy returns a full page at one moment, but rows without a time are dropped,
    # so fewer visits arrive than a full page.
    boundary = [event("e1", edge, ["Wren"]), event("e2", edge, ["Wren"])]
    api = AsyncMock()
    api.async_get_event_page.side_effect = [
        (boundary, None), (boundary, None), ([event("old", edge - 60, ["Wren"])], None), ([], None),
    ]
    history = VisitHistory(hass, "entry", -1)
    await history.async_load()
    with patch("custom_components.birdfy_connect.history._PAGE_SIZE", 3):
        await history.async_update(api, "camera", [])
        await history.async_update(api, "camera", [])
    assert history.total("camera") == 3


async def test_a_repeated_short_page_is_a_stall_not_the_end(hass):
    now = dt_util.utcnow().timestamp()
    # A page shortened by a dropped row, then the same page again (a hiccup): older
    # visits may still follow, so it is retried later rather than finished.
    page = [event("a", now - 60, ["Wren"]), event("b", now - 120, ["Wren"])]
    api = AsyncMock()
    api.async_get_event_page.return_value = (page, None)
    history = VisitHistory(hass, "entry", -1)
    await history.async_load()
    with patch("custom_components.birdfy_connect.history._PAGE_SIZE", 3):
        await history.async_update(api, "camera", [])
    pending = history._data["cameras"]["camera"]["pending"]
    assert pending["stalls"] == 1


async def test_a_moment_at_the_start_of_the_range_ends_the_reading(hass):
    """Stepping past the oldest moment never asks for a window that ends before it starts."""
    history = VisitHistory(hass, "entry", -1)
    await history.async_load()
    await history.async_update(AsyncMock(async_get_event_page=AsyncMock(return_value=([], None))), "camera", [])
    start = int(dt_util.utcnow().timestamp() * 1000) - 3_600_000
    end = start + 600_000
    history._data["cameras"]["camera"]["pending"] = {"start_ms": start, "end_ms": end, "cursor": None}
    events = [event("first", start / 1000, ["Wren"]), event("later", (start + 5000) / 1000, ["Wren"])]
    asked = []

    async def page(serial, *, limit, cursor=None, start_ms=None, end_ms=None):
        asked.append((start_ms, end_ms))
        rows = [e for e in events if start_ms <= int(e.timestamp * 1000) <= end_ms]
        return sorted(rows, key=lambda e: -e.timestamp)[:limit], None

    with patch("custom_components.birdfy_connect.history._PAGE_SIZE", 3):
        await history.async_update(AsyncMock(async_get_event_page=page), "camera", [])
    assert "pending" not in history._data["cameras"]["camera"]
    assert all(low <= high for low, high in asked)
    assert len(asked) == 2  # the page, then the oldest moment read again
    assert set(history._data["cameras"]["camera"]["events"]) == {"first", "later"}


async def test_a_cursor_camera_ends_on_its_last_page(hass, caplog):
    """A camera that pages with a cursor sends none on its last page: that is the end."""
    now = dt_util.utcnow().timestamp()
    caplog.set_level(logging.DEBUG, "custom_components.birdfy_connect")
    for name, last in (
        ("older", [event("c", now - 300, ["Wren"])]),
        # The last page holds the same moment as the end of the page before it.
        ("same moment", [event("c", now - 120, ["Wren"])]),
    ):
        api = AsyncMock()
        api.async_get_event_page.side_effect = [
            ([event("a", now - 60, ["Wren"]), event("b", now - 120, ["Wren"])], {"page": 1}),
            (last, None),
        ]
        history = VisitHistory(hass, "entry", -1)
        await history.async_load()
        await history.async_update(api, "camera", [])
        assert history.total("camera") == 3, name
        assert api.async_get_event_page.await_count == 2, name
        assert "pending" not in history._data["cameras"]["camera"], name
    assert "made no progress" not in caplog.text
    assert "stopped making progress" not in caplog.text


async def test_a_cancelled_save_is_saved_next_time(hass):
    history = VisitHistory(hass, "entry", -1)
    await history.async_load()
    history.mark_dirty()
    with patch.object(history._store, "async_save", AsyncMock(side_effect=asyncio.CancelledError)):
        with pytest.raises(asyncio.CancelledError):
            await history.async_save()
    saved = AsyncMock()
    with patch.object(history._store, "async_save", saved):
        await history.async_save()
    saved.assert_awaited_once()


async def test_stalls_are_forgotten_once_paging_moves_on(hass, freezer):
    now = dt_util.utcnow().timestamp()
    first, second = [event("a", now - 60, ["Wren"])], [event("b", now - 120, ["Wren"])]
    api = AsyncMock()
    api.async_get_event_page.side_effect = [
        (first, {"page": 1}), (first, {"page": 1}),   # a hiccup: the same page again
        (second, {"page": 2}), (second, {"page": 2}),  # moves on, then another hiccup
    ]
    history = VisitHistory(hass, "entry", -1)
    await history.async_load()
    await history.async_update(api, "camera", [])
    pending = history._data["cameras"]["camera"]["pending"]
    assert pending["stalls"] == 1
    freezer.tick(timedelta(minutes=6))
    await history.async_update(api, "camera", [])
    # One hiccup after progress counts as the first again.
    assert history._data["cameras"]["camera"]["pending"]["stalls"] == 1


async def test_stalls_are_forgotten_when_only_the_cursor_moves_on(hass, freezer):
    now = dt_util.utcnow().timestamp()
    page = [event("a", now - 60, ["Wren"])]
    api = AsyncMock()
    api.async_get_event_page.side_effect = [
        (page, {"page": 1}), (page, {"page": 1}),                     # a hiccup
        ([event("b", now - 60, ["Wren"])], {"page": 2}),              # same moment, next page
        ([event("b", now - 60, ["Wren"])], {"page": 2}),              # another hiccup
    ]
    history = VisitHistory(hass, "entry", -1)
    await history.async_load()
    await history.async_update(api, "camera", [])
    assert history._data["cameras"]["camera"]["pending"]["stalls"] == 1
    freezer.tick(timedelta(minutes=6))
    await history.async_update(api, "camera", [])
    assert history._data["cameras"]["camera"]["pending"]["stalls"] == 1


async def test_stalls_are_forgotten_when_the_window_steps_back(hass, freezer):
    now = dt_util.utcnow().timestamp()
    newer = [event("a", now - 60, ["Wren"]), event("b", now - 120, ["Wren"])]
    older = [event("c", now - 300, ["Wren"]), event("d", now - 400, ["Wren"])]
    api = AsyncMock()
    # No cursor: progress, a hiccup, then progress again and another hiccup.
    api.async_get_event_page.side_effect = [(newer, None), (newer, None), (older, None), (older, None)]
    history = VisitHistory(hass, "entry", -1)
    await history.async_load()
    with patch("custom_components.birdfy_connect.history._PAGE_SIZE", 3):
        await history.async_update(api, "camera", [])
        assert history._data["cameras"]["camera"]["pending"]["stalls"] == 1
        freezer.tick(timedelta(minutes=6))
        await history.async_update(api, "camera", [])
    assert history._data["cameras"]["camera"]["pending"]["stalls"] == 1


async def test_catch_up_requested_during_an_import_runs_after_it(hass):
    now = dt_util.utcnow().timestamp()
    api = AsyncMock()
    api.async_get_event_page.side_effect = [
        ([event("a", now - 3600, ["Wren"])], {"page": 1}), ([event("b", now - 7200, ["Wren"])], {"page": 2}),
        ([], None),
        ([], None),
    ]
    history = VisitHistory(hass, "entry", -1)
    await history.async_load()
    await history.async_update(api, "camera", [])
    assert history.total("camera") is None  # still importing
    history.request_catch_up()
    await history.async_update(api, "camera", [])  # the import finishes
    assert history.total("camera") == 2
    assert api.async_get_event_page.call_count == 3
    await history.async_update(api, "camera", [])  # then the requested catch-up
    assert api.async_get_event_page.call_count == 4


async def test_placeholder_labels_never_replace_a_species(hass):
    now = dt_util.utcnow().timestamp() + 10
    history = VisitHistory(hass, "entry", 0)
    await history.async_load()
    api = AsyncMock()
    await history.async_update(api, "camera", [event("a", now, ["Northern Cardinal"])])
    for placeholder in (["unknown"], ["Unknown bird"], ["bird"], ["none"], ["Bird (male)"], []):
        await history.async_update(api, "camera", [event("a", now, placeholder)])
    assert history.summary("camera", "en")["species"] == {"Northern Cardinal": 1}
    await history.async_update(api, "camera", [event("b", now + 1, ["Bird (female)"])])
    assert history.summary("camera", "en")["species"] == {"Northern Cardinal": 1}
    assert history.total("camera") == 2
    # A species found later still replaces a placeholder.
    await history.async_update(api, "camera", [event("b", now + 1, ["Wren"])])
    assert history.summary("camera", "en")["species"] == {"Northern Cardinal": 1, "Wren": 1}


@pytest.mark.parametrize("stored", [{"version": 1}, {}, []])
async def test_stored_files_of_an_unexpected_shape_do_not_stop_the_setup(hass, hass_storage, caplog, stored):
    hass_storage["birdfy_connect.history.entry"] = {"version": 1, "key": "birdfy_connect.history.entry",
                                                    "data": stored}
    hass_storage["birdfy_archive.history"] = {"version": 1, "key": "birdfy_archive.history",
                                              "data": {"events": None}}
    history = VisitHistory(hass, "entry", 0)
    await history.async_load()
    assert "Ignoring the stored visit history" in caplog.text
    assert "Ignoring the Birdfy Local Archive history" in caplog.text
    history.request_catch_up()
    await history.async_update(AsyncMock(), "camera", [event("a", dt_util.utcnow().timestamp() + 1, ["Wren"])])
    assert history.total("camera") == 1
    await history.async_save()
    # The new history replaced the file, but what was in it is kept.
    assert hass_storage["birdfy_connect.history.entry"]["data"]["cameras"]["camera"]["events"]
    assert hass_storage["birdfy_connect.history.entry.unreadable"]["data"] == stored


async def test_a_failing_camera_does_not_lose_the_others_visits(hass):
    from types import SimpleNamespace  # noqa: PLC0415

    from homeassistant.helpers.update_coordinator import UpdateFailed  # noqa: PLC0415

    from custom_components.birdfy_connect.coordinator import BirdfyCoordinator  # noqa: PLC0415

    coordinator = BirdfyCoordinator.__new__(BirdfyCoordinator)
    coordinator.last_update_success = True
    coordinator.history = SimpleNamespace(async_save=AsyncMock(), request_catch_up=lambda: None)
    coordinator.states = {"one": object(), "two": object()}
    coordinator._async_refresh_devices = AsyncMock()
    coordinator._async_update_device = AsyncMock(side_effect=[None, BirdfyError("down")])
    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()
    coordinator.history.async_save.assert_awaited_once()


async def test_unidentified_visits_and_import_progress(hass):
    now = dt_util.utcnow().timestamp()
    api = AsyncMock()
    api.async_get_event_page.side_effect = [
        ([event("a", now - 3600, ["Wren"]), event("b", now - 7200, ["unknown"])], {"page": 2}),
        BirdfyError("down"),
    ]
    history = VisitHistory(hass, "entry", 7)
    await history.async_load()
    await history.async_update(api, "camera", [])
    running = history.summary("camera", "en")
    assert history.total("camera") is None
    assert running["saved_visits"] == 2
    assert dt_util.parse_datetime(running["import_started"]).timestamp() == pytest.approx(now, abs=60)
    assert running["unidentified_visits"] == 1
    assert running["species"] == {"Wren": 1}
    history._retry_after.clear()
    api.async_get_event_page.side_effect = [([], None)]
    await history.async_update(api, "camera", [])
    assert history.total("camera") == 2
    assert history.summary("camera", "en")["import_started"] is None
