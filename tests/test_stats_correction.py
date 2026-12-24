"""The one-time statistics correction after an import of earlier visits."""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.components.recorder.core import Recorder
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.recorder.common import (
    async_wait_recording_done,
    do_adhoc_statistics,
    statistics_during_period,
)

from custom_components.birdfy_connect.history import VisitHistory
from custom_components.birdfy_connect.sensor import SENSORS, BirdfyHistorySensor
from custom_components.birdfy_connect.stats_correction import async_correct_imports

from .test_history import event

EID = "sensor.feeder_total_visits"
ATTRS = {"state_class": "total_increasing", "unit_of_measurement": "visits"}
FIVE = timedelta(minutes=5)
MINUTE = timedelta(minutes=1)


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations():
    """These tests do not set up the integration, and the recorder must start before hass."""


class Pages:
    """Birdfy's event pages: newest first, with a cursor while more remain."""

    def __init__(self, events):
        self.events = sorted(events, key=lambda e: -e.timestamp)

    async def __call__(self, serial, limit, cursor=None, start_ms=None, end_ms=None):
        matching = [e for e in self.events
                    if (start_ms is None or e.timestamp * 1000 >= start_ms) and e.timestamp * 1000 <= end_ms]
        offset = cursor["offset"] if cursor else 0
        more = offset + limit < len(matching)
        return matching[offset:offset + limit], {"offset": offset + limit} if more else None


def api(events=()):
    return SimpleNamespace(async_get_event_page=Pages(events))


def at(moment, alarm_id):
    return event(alarm_id, moment.timestamp(), ["Wren"])


async def _existing_camera(hass, freezer, t0, days=0):
    """A camera recording since t0, as after an update from 0.14.0 or a setup without import."""
    freezer.move_to(t0)
    history = VisitHistory(hass, "entry", days)
    await history.async_load()
    await history.async_update(api(), "camera", [])
    return history


# History: what an import adds


async def test_import_counts_only_the_earlier_visits_it_adds(hass, freezer):
    t0 = dt_util.utcnow().replace(microsecond=0)
    history = await _existing_camera(hass, freezer, t0)
    freezer.move_to(t0 + 10 * MINUTE)
    await history.async_update(api(), "camera", [at(t0 + 5 * MINUTE, "live1")])
    # A catch-up that missed a visit (its recognition was not finished yet).
    history.request_catch_up()
    freezer.move_to(t0 + 12 * MINUTE)
    await history.async_update(api(), "camera", [])

    freezer.move_to(t0 + 20 * MINUTE)
    history.days = 30
    earlier = [at(t0 - timedelta(hours=1, minutes=i), f"old{i}") for i in range(3)]
    # Birdfy also returns the known live visit and two that were missed: all are visits
    # since recording started, counted as they are found, like any catch-up.
    pages = api(earlier + [at(t0 + 5 * MINUTE, "live1"), at(t0 + 8 * MINUTE, "missed"),
                           at(t0 + 15 * MINUTE, "late")])
    # A live visit in the same poll the import starts is a real new visit too.
    await history.async_update(pages, "camera", [at(t0 + 19 * MINUTE, "live2")])
    # Without a cursor, reading the oldest moment again to finish takes one more poll.
    await history.async_update(pages, "camera", [])
    assert history.total("camera") == 7
    [correction] = history.corrections("camera")
    assert correction["amount"] == 3

    # The correction survives a restart between the import and the correction.
    await history.async_save()
    restarted = VisitHistory(hass, "entry", 30)
    await restarted.async_load()
    assert restarted.corrections("camera") == [correction]
    await restarted.async_drop_corrections("camera", restarted.corrections("camera"))
    restarted = VisitHistory(hass, "entry", 30)
    await restarted.async_load()
    assert restarted.corrections("camera") == []


async def test_import_chosen_during_setup_queues_no_correction(hass, freezer):
    t0 = dt_util.utcnow().replace(microsecond=0)
    freezer.move_to(t0)
    history = VisitHistory(hass, "entry", 30)
    await history.async_load()
    pages = api([at(t0 - timedelta(days=i + 1), f"old{i}") for i in range(5)])
    await history.async_update(pages, "camera", [])
    # Without a cursor, reading the oldest moment again to finish takes one more poll.
    await history.async_update(pages, "camera", [])
    assert history.total("camera") == 5
    assert history.corrections("camera") == []


async def test_catch_ups_and_imports_from_0_14_0_need_no_correction(hass, freezer):
    t0 = dt_util.utcnow().replace(microsecond=0)
    history = await _existing_camera(hass, freezer, t0)
    freezer.move_to(t0 + 10 * MINUTE)
    history.request_catch_up()
    caught = api([at(t0 + 5 * MINUTE, "missed")])
    await history.async_update(caught, "camera", [])
    await history.async_update(caught, "camera", [])
    assert "pending" not in history._data["cameras"]["camera"]
    assert history.total("camera") == 1
    assert history.corrections("camera") == []
    # An import started by 0.14.0 never counted what it added, so it is left alone.
    history.days = -1
    history._data["cameras"]["camera"]["days"] = -1
    history._data["cameras"]["camera"]["pending"] = {
        "start_ms": None, "end_ms": int((t0 + 10 * MINUTE).timestamp() * 1000), "cursor": None, "import": True}
    pages = api([at(t0 - timedelta(days=1), "old")])
    await history.async_update(pages, "camera", [])
    # Without a cursor, reading the oldest moment again to finish takes one more poll.
    await history.async_update(pages, "camera", [])
    assert history.total("camera") == 2
    assert history.corrections("camera") == []


@pytest.mark.parametrize("new_days", [30, 0])
async def test_range_changed_mid_import_continues_the_same_import(hass, freezer, new_days):
    t0 = dt_util.utcnow().replace(microsecond=0)
    history = await _existing_camera(hass, freezer, t0)
    earlier = [at(t0 - timedelta(days=1, minutes=i), f"old{i}") for i in range(250)]
    freezer.move_to(t0 + 10 * MINUTE)
    history.days = 7
    pages = api(earlier)
    await history.async_update(pages, "camera", [])  # 200 of 250 read
    assert history.total("camera") is None

    freezer.move_to(t0 + 20 * MINUTE)
    history.days = new_days
    await history.async_update(pages, "camera", [at(t0 + 15 * MINUTE, "live")])
    for _ in range(5):
        if history.total("camera") is not None:
            break
        await history.async_update(pages, "camera", [])
    [correction] = history.corrections("camera")
    # The live visit between the two choices is never counted as imported. Switching
    # to "start recording now" stops reading earlier visits; the 200 already read stay.
    assert correction["amount"] == (250 if new_days else 200)
    assert history.total("camera") == correction["amount"] + 1


async def test_large_import_over_many_polls_and_a_restart(hass, freezer):
    t0 = dt_util.utcnow().replace(microsecond=0)
    history = await _existing_camera(hass, freezer, t0)
    freezer.move_to(t0 + MINUTE)
    await history.async_update(api(), "camera", [at(t0 + timedelta(seconds=30), "before")])
    earlier = [event(f"old{i}", (t0 - timedelta(days=20)).timestamp() + i * 60, ["Wren"]) for i in range(20000)]
    pages = api(earlier)
    history.days = -1
    polls = 0
    while True:
        polls += 1
        freezer.move_to(t0 + (polls + 1) * MINUTE)
        live = [at(t0 + (polls + 1) * MINUTE - timedelta(seconds=5), f"live{polls}")] if polls % 10 == 0 else []
        await history.async_update(pages, "camera", live)
        if history.total("camera") is not None:
            break
        if polls == 50:
            # Home Assistant restarts halfway through the import.
            await history.async_save()
            history = VisitHistory(hass, "entry", -1)
            await history.async_load()
        assert polls < 200
    assert polls >= 100  # 200 visits per poll
    [correction] = history.corrections("camera")
    assert correction["amount"] == 20000
    assert history.total("camera") == 20000 + 1 + polls // 10


# Long-term statistics, with Home Assistant's recorder


async def _record(hass, freezer, t0, states, periods=None, attrs=ATTRS, skip=()):
    """Record one state per 5-minute period (or (offset, state) pairs), then compile."""
    await async_setup_component(hass, "sensor", {})
    if periods is not None or not isinstance(states[0], tuple):
        periods = periods or list(range(len(states)))
        states = [(i * FIVE + MINUTE, state) for i, state in zip(periods, states, strict=True)]
    for offset, state in states:
        freezer.move_to(t0 + offset)
        hass.states.async_set(EID, state, attrs, force_update=True)
        await async_wait_recording_done(hass)
    last = int(states[-1][0] / FIVE)
    freezer.move_to(t0 + (last + 2) * FIVE + MINUTE)
    used = {int(offset / FIVE) for offset, _ in states}
    for i in range(min(used), last + 2):
        if (periods is None or i in periods or i == last + 1) and i not in skip:
            do_adhoc_statistics(hass, start=t0 + i * FIVE)
            await async_wait_recording_done(hass)


async def _sums(hass, t0, period="5minute"):
    stats = await hass.async_add_executor_job(
        statistics_during_period, hass, t0, None, {EID}, period, None, {"sum"})
    return [row["sum"] for row in stats.get(EID, [])]


def _t0():
    return (dt_util.utcnow() + timedelta(hours=2)).replace(minute=0, second=0, microsecond=0)


def _correction(t0, amount, since, finished=None):
    return {"amount": amount, "since": (t0 + since).timestamp(),
            "finished": (t0 + (finished or since)).timestamp()}


def _restart(hass):
    """What Home Assistant forgets in a restart."""
    hass.data.pop("birdfy_connect_queued_corrections", None)


async def _correct(hass, freezer, moment, corrections):
    freezer.move_to(moment)
    settled = await async_correct_imports(hass, EID, corrections)
    await async_wait_recording_done(hass)
    return settled


# One state per period at minute 1: the import started in period 1 (after "0" was
# shown) and its total was shown in period 2, which is ready 6 minutes after it began.
SINCE = FIVE
READY = 2 * FIVE + 6 * MINUTE


@pytest.mark.parametrize("attrs", [ATTRS, {"state_class": "total_increasing"}], ids=["unit", "no_unit"])
async def test_jump_is_removed_exactly_once(recorder_mock, hass, freezer, attrs):
    t0 = _t0()
    # An existing total of 0, an import that finds 1,367 visits, then 5 new visits.
    await _record(hass, freezer, t0, ["0", "unknown", "1367", "1372"], attrs=attrs)
    assert await _sums(hass, t0) == [0, 0, 1367, 1372, 1372]
    correction = _correction(t0, 1367, SINCE)
    # Too early: nothing is read until the period with the jump can have been compiled.
    assert await _correct(hass, freezer, t0 + SINCE + 5 * MINUTE, [correction]) == []
    assert await _sums(hass, t0) == [0, 0, 1367, 1372, 1372]

    assert await _correct(hass, freezer, t0 + READY, [correction]) == []
    assert await _sums(hass, t0) == [0, 0, 0, 5, 5]
    # Checked again, the recorder shows it done, so the correction is settled.
    assert await _correct(hass, freezer, t0 + READY + MINUTE, [correction]) == [correction]
    # A restart before "settled" was saved: the recorder still shows it done.
    _restart(hass)
    assert await _correct(hass, freezer, t0 + READY + 2 * MINUTE, [correction]) == [correction]
    assert await _sums(hass, t0) == [0, 0, 0, 5, 5]


async def test_adjustment_lost_in_a_restart_is_queued_once_more(recorder_mock, hass, freezer):
    t0 = _t0()
    await _record(hass, freezer, t0, ["0", "unknown", "1367", "1372"])
    correction = _correction(t0, 1367, SINCE)
    with patch.object(Recorder, "async_adjust_statistics") as lost:
        assert await _correct(hass, freezer, t0 + READY, [correction]) == []
        # Still unwritten later in the same run: never queued a second time.
        assert await _correct(hass, freezer, t0 + READY + 30 * MINUTE, [correction]) == []
    assert lost.call_count == 1
    _restart(hass)
    assert await _correct(hass, freezer, t0 + READY + 31 * MINUTE, [correction]) == []
    assert await _sums(hass, t0) == [0, 0, 0, 5, 5]
    assert await _correct(hass, freezer, t0 + READY + 32 * MINUTE, [correction]) == [correction]


async def test_adjustment_never_written_is_given_up(recorder_mock, hass, freezer):
    t0 = _t0()
    await _record(hass, freezer, t0, ["0", "unknown", "1367", "1367"])
    correction = _correction(t0, 1367, SINCE)
    with patch.object(Recorder, "async_adjust_statistics") as adjust:
        assert await _correct(hass, freezer, t0 + READY, [correction]) == []
        assert await _correct(hass, freezer, t0 + READY + 61 * MINUTE, [correction]) == [correction]
    assert adjust.call_count == 1
    assert await _sums(hass, t0) == [0, 0, 1367, 1367, 1367]


async def test_small_import_never_removes_real_visits(recorder_mock, hass, freezer):
    t0 = _t0()
    # 2 imported visits and 2 real ones in the same period, then 4 real ones.
    await _record(hass, freezer, t0, ["10", "unknown", "14", "18"])
    correction = _correction(t0, 2, SINCE)
    assert await _correct(hass, freezer, t0 + READY, [correction]) == []
    assert await _sums(hass, t0) == [0, 0, 2, 6, 6]
    for minutes in (1, 2, 60):
        _restart(hass)
        await _correct(hass, freezer, t0 + READY + minutes * MINUTE, [correction])
    assert await _sums(hass, t0) == [0, 0, 2, 6, 6]


async def test_total_shown_just_after_a_period_ended(recorder_mock, hass, freezer):
    t0 = _t0()
    # A real visit at 0:05:30, the import starts at 0:06 and finishes at 0:09:55, and
    # the new total is written at 0:10:02, in the next period.
    await _record(hass, freezer, t0, [
        (MINUTE, "10"), (FIVE + timedelta(seconds=30), "11"), (FIVE + MINUTE, "unknown"),
        (2 * FIVE + timedelta(seconds=2), "511"), (3 * FIVE + MINUTE, "512")])
    assert await _sums(hass, t0) == [0, 1, 501, 502, 502]
    correction = _correction(t0, 500, FIVE + timedelta(seconds=45), 2 * FIVE - timedelta(seconds=5))
    assert await _correct(hass, freezer, t0 + READY, [correction]) == []
    assert await _sums(hass, t0) == [0, 1, 1, 2, 2]


async def test_widened_range_removes_only_the_new_visits(recorder_mock, hass, freezer):
    t0 = _t0()
    await _record(hass, freezer, t0, ["328", "unknown", "1367", "1368"])
    assert await _correct(hass, freezer, t0 + READY, [_correction(t0, 1039, SINCE)]) == []
    assert await _sums(hass, t0) == [0, 0, 0, 1, 1]


async def test_two_imports_finishing_in_the_same_period(recorder_mock, hass, freezer):
    t0 = _t0()
    await _record(hass, freezer, t0, [
        (MINUTE, "100"), (FIVE + MINUTE, "unknown"), (2 * FIVE + MINUTE, "150"),
        (2 * FIVE + 2 * MINUTE, "unknown"), (2 * FIVE + 3 * MINUTE, "350"), (3 * FIVE + MINUTE, "350")])
    assert await _sums(hass, t0) == [0, 0, 250, 250, 250]
    first = _correction(t0, 50, SINCE)
    second = _correction(t0, 200, 2 * FIVE + timedelta(seconds=90))
    assert await _correct(hass, freezer, t0 + READY, [first, second]) == []
    assert await _sums(hass, t0) == [0, 0, 0, 0, 0]
    assert await _correct(hass, freezer, t0 + READY + MINUTE, [first, second]) == [first, second]


async def test_import_switched_on_right_after_setup(recorder_mock, hass, freezer):
    t0 = _t0() + 50 * MINUTE  # also crosses the hourly statistics at the top of the hour
    # Set up at 0:51 without an import, switched to one at 0:52, finished at 0:53: the
    # statistics began in the same period as the jump.
    await _record(hass, freezer, t0, [(MINUTE, "0"), (2 * MINUTE, "unknown"), (3 * MINUTE, "150"),
                                      (FIVE + MINUTE, "151"), (2 * FIVE + MINUTE, "151")])
    assert await _sums(hass, t0) == [150, 151, 151, 151]
    correction = _correction(t0, 150, timedelta(seconds=90), 3 * MINUTE)
    assert await _correct(hass, freezer, t0 + 2 * FIVE + 2 * MINUTE, [correction]) == []
    assert await _sums(hass, t0) == [0, 1, 1, 1]
    # The hourly statistics, already compiled for that hour, are corrected too.
    assert await _sums(hass, t0.replace(minute=0), "hour") == [1]


@pytest.mark.parametrize("amount", [1367, 3])
async def test_no_statistics_before_the_import_means_no_correction(recorder_mock, hass, freezer, amount):
    t0 = _t0()
    # The total was unknown from the start (or the sensor was disabled), so the imported
    # total became the baseline, even with as many real visits right after it.
    await _record(hass, freezer, t0, ["unknown", "unknown", str(amount), str(amount + 5)])
    correction = _correction(t0, amount, SINCE)
    assert await _correct(hass, freezer, t0 + READY, [correction]) == [correction]
    assert await _sums(hass, t0) == [0, 5, 5]


async def test_hours_without_statistics_before_the_import(recorder_mock, hass, freezer):
    t0 = _t0()
    # Home Assistant was off for two hours before the import.
    await _record(hass, freezer, t0, ["100", "120", "140", "141"], periods=[0, 1, 27, 28])
    assert await _correct(hass, freezer, t0 + 27 * FIVE + 6 * MINUTE, [_correction(t0, 15, 26 * FIVE)]) == []
    assert await _sums(hass, t0) == [0, 20, 25, 26, 26]


async def test_more_than_a_day_without_statistics_before_the_import(recorder_mock, hass, freezer):
    t0 = _t0()
    # Off for more than a day (or an import that ran that long): the last sum before
    # it is still found, within the recorder's keep period.
    await _record(hass, freezer, t0, ["100"] * 12 + ["140", "141"], periods=[*range(12), 312, 313])
    assert (await _sums(hass, t0))[-3:] == [40, 41, 41]
    assert await _correct(hass, freezer, t0 + 312 * FIVE + 6 * MINUTE, [_correction(t0, 15, 311 * FIVE)]) == []
    assert (await _sums(hass, t0))[-3:] == [25, 26, 26]


async def test_restart_while_the_jumps_period_was_due(recorder_mock, hass, freezer):
    t0 = _t0()
    # The total was shown at 0:06:06 and Home Assistant was off from 0:09:30 to 0:10:30,
    # so the period 0:05 was never compiled and the jump is counted in 0:10.
    await _record(hass, freezer, t0, [
        (MINUTE, "10"), (FIVE + MINUTE, "unknown"), (FIVE + timedelta(minutes=1, seconds=6), "1010"),
        (2 * FIVE + timedelta(seconds=35), "1010"), (3 * FIVE + MINUTE, "1011")], skip={1})
    assert await _sums(hass, t0) == [0, 1000, 1001, 1001]
    correction = _correction(t0, 1000, FIVE + timedelta(seconds=50), FIVE + timedelta(minutes=1, seconds=5))
    assert await _correct(hass, freezer, t0 + 2 * FIVE + 6 * MINUTE, [correction]) == []
    assert await _sums(hass, t0) == [0, 0, 1, 1]


async def test_restart_right_after_setup_and_a_switched_on_import(recorder_mock, hass, freezer):
    t0 = _t0()
    # Set up at 0:01, an import shown at 0:03, a real visit at 0:03:30, and Home
    # Assistant off across 0:05: the statistics began at 0:05 from 101, so the import
    # was never counted and nothing may be subtracted.
    await _record(hass, freezer, t0, [
        (MINUTE, "0"), (2 * MINUTE, "unknown"), (3 * MINUTE, "100"), (timedelta(minutes=3, seconds=30), "101"),
        (FIVE + 2 * MINUTE, "105")], skip={0})
    assert await _sums(hass, t0) == [4, 4]
    correction = _correction(t0, 100, 2 * MINUTE, 3 * MINUTE)
    assert await _correct(hass, freezer, t0 + FIVE + 6 * MINUTE, [correction]) == [correction]
    assert await _sums(hass, t0) == [4, 4]


async def test_day_long_gap_that_began_partway_through_an_hour(recorder_mock, hass, freezer):
    t0 = _t0()
    # Statistics for 0:05 to 0:15 only (Home Assistant stopped before the hourly ones),
    # then an import more than a day later.
    await _record(hass, freezer, t0, ["100", "100", "100", "600", "601"], periods=[1, 2, 3, 312, 313])
    assert (await _sums(hass, t0))[-3:] == [500, 501, 501]
    assert await _correct(hass, freezer, t0 + 312 * FIVE + 6 * MINUTE, [_correction(t0, 500, 311 * FIVE)]) == []
    assert (await _sums(hass, t0))[-3:] == [0, 1, 1]


async def test_day_long_gap_and_a_jump_in_a_compiled_hour(recorder_mock, hass, freezer):
    t0 = _t0()
    # A jump at 25:55 after more than a day without statistics, as large as the sum before: the hourly row for
    # 25:00 is compiled with it, and must not hide the statistics from before the gap.
    await _record(hass, freezer, t0, ["0", "500", "500", "1000", "1001"], periods=[1, 2, 3, 311, 312])
    assert (await _sums(hass, t0))[-3:] == [1000, 1001, 1001]
    correction = _correction(t0, 500, 310 * FIVE + 2 * MINUTE)
    assert await _correct(hass, freezer, t0 + 311 * FIVE + 7 * MINUTE, [correction]) == []
    assert (await _sums(hass, t0))[-3:] == [500, 501, 501]
    # After a restart, the applied correction is recognised and not applied again.
    _restart(hass)
    assert await _correct(hass, freezer, t0 + 311 * FIVE + 8 * MINUTE, [correction]) == [correction]
    assert (await _sums(hass, t0))[-3:] == [500, 501, 501]
    assert (await _sums(hass, t0 + 25 * timedelta(hours=1), "hour"))[0] == 500


async def test_correction_is_not_repeated_after_a_purge(recorder_mock, hass, freezer):
    from homeassistant.components.recorder.db_schema import StatisticsShortTerm  # noqa: PLC0415
    from homeassistant.components.recorder.util import session_scope  # noqa: PLC0415

    t0 = _t0()
    # A full hour of statistics, then nothing until the import more than a day later,
    # which adds as many visits as the sum before it.
    await _record(hass, freezer, t0, ["0"] + ["500"] * 11 + ["1000", "1001"],
                  periods=[*range(12), 312, 313])
    assert (await _sums(hass, t0))[-3:] == [1000, 1001, 1001]
    correction = _correction(t0, 500, 311 * FIVE + 2 * MINUTE, 312 * FIVE + MINUTE)
    assert await _correct(hass, freezer, t0 + 312 * FIVE + 7 * MINUTE, [correction]) == []
    assert (await _sums(hass, t0))[-3:] == [500, 501, 501]

    # The 5-minute statistics from before the gap are purged, and Home Assistant
    # restarts before the correction is dropped: it must not be applied again.
    def purge():
        with session_scope(hass=hass) as session:
            session.query(StatisticsShortTerm).filter(
                StatisticsShortTerm.start_ts < (t0 + timedelta(hours=1)).timestamp()).delete()

    await recorder_mock.async_add_executor_job(purge)
    _restart(hass)
    assert await _correct(hass, freezer, t0 + 312 * FIVE + 8 * MINUTE, [correction]) == [correction]
    assert (await _sums(hass, t0))[-3:] == [500, 501, 501]


async def test_sum_changed_by_hand_is_left_alone(recorder_mock, hass, freezer):
    t0 = _t0()
    await _record(hass, freezer, t0, ["0", "unknown", "1367", "1372"])
    recorder_mock.async_adjust_statistics(EID, t0 + 2 * FIVE, -1000, "visits")
    await async_wait_recording_done(hass)
    correction = _correction(t0, 1367, SINCE)
    assert await _correct(hass, freezer, t0 + READY, [correction]) == [correction]
    assert await _sums(hass, t0) == [0, 0, 367, 372, 372]


async def test_total_that_went_down_is_left_alone(recorder_mock, hass, freezer):
    t0 = _t0()
    await _record(hass, freezer, t0, [(MINUTE, "100"), (FIVE + MINUTE, "unknown"),
                                      (2 * FIVE + MINUTE, "300"), (2 * FIVE + 2 * MINUTE, "290")])
    before = await _sums(hass, t0)
    correction = _correction(t0, 200, SINCE)
    assert await _correct(hass, freezer, t0 + READY + 5 * MINUTE, [correction]) == [correction]
    assert await _sums(hass, t0) == before


async def test_without_the_recorder_the_count_works_and_the_correction_waits(hass, freezer):
    assert "recorder" not in hass.config.components
    now = dt_util.utcnow()
    correction = {"amount": 5, "since": now.timestamp(), "finished": now.timestamp()}
    # Kept for a while in case the recorder only failed to start, then dropped.
    assert await async_correct_imports(hass, EID, [correction]) == []
    later = {"amount": 7, "since": (now + timedelta(days=6)).timestamp(),
             "finished": (now + timedelta(days=6)).timestamp()}
    freezer.move_to(now + timedelta(days=8))
    # Each by its own age.
    assert await async_correct_imports(hass, EID, [correction, later]) == [correction]


# The sensor that runs the correction


async def _sensor(hass, freezer, imported):
    t0 = dt_util.utcnow().replace(microsecond=0)
    history = await _existing_camera(hass, freezer, t0)
    freezer.move_to(t0 + MINUTE)
    history.days = 30
    pages = api([at(t0 - timedelta(days=1, minutes=i), f"old{i}") for i in range(imported)])
    await history.async_update(pages, "camera", [])
    # Without a cursor, reading the oldest moment again to finish takes one more poll.
    await history.async_update(pages, "camera", [])
    entry = MockConfigEntry(domain="birdfy_connect")
    entry.add_to_hass(hass)
    sensor = BirdfyHistorySensor.__new__(BirdfyHistorySensor)
    sensor.hass = hass
    sensor.entity_id = EID
    sensor.coordinator = SimpleNamespace(history=history, config_entry=entry)
    sensor._serial = "camera"
    sensor.entity_description = next(d for d in SENSORS if d.key == "total_visits")
    sensor._correcting = False
    sensor._retry_correction_at = dt_util.utc_from_timestamp(0)
    sensor.async_write_ha_state = lambda: None
    return sensor, history


async def test_coordinator_update_runs_the_correction_as_an_entry_task(hass, freezer):
    sensor, history = await _sensor(hass, freezer, imported=2)
    assert len(history.corrections("camera")) == 1
    # Without the recorder the count is untouched, and the correction is dropped
    # once it is clear the recorder is not coming back.
    sensor._handle_coordinator_update()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(history.corrections("camera")) == 1
    freezer.tick(timedelta(days=8))
    sensor._handle_coordinator_update()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert history.corrections("camera") == []
    assert history.total("camera") == 2
    restarted = VisitHistory(hass, "entry", 30)
    await restarted.async_load()
    assert restarted.corrections("camera") == []


async def test_failed_correction_keeps_the_count_and_gives_up(hass, freezer):
    sensor, history = await _sensor(hass, freezer, imported=2)
    failing = AsyncMock(side_effect=RuntimeError("database locked"))
    with patch("custom_components.birdfy_connect.sensor.async_correct_imports", failing):
        for attempt in range(1, 4):
            # Retries are spaced out, so a database busy for a while is not given up on.
            sensor._handle_coordinator_update()
            await hass.async_block_till_done()
            assert failing.await_count == attempt
            sensor._handle_coordinator_update()
            await hass.async_block_till_done()
            assert failing.await_count == attempt
            freezer.tick(timedelta(minutes=5))
            assert history.total("camera") == 2
            assert len(history.corrections("camera")) == (0 if attempt == 3 else 1)
    assert failing.await_count == 3
    # Visits keep counting.
    await history.async_update(api(), "camera", [at(dt_util.utcnow(), "after")])
    assert history.total("camera") == 3
    await history.async_save()  # as the coordinator does after each poll
    # The given-up correction stays gone after a restart.
    restarted = VisitHistory(hass, "entry", 30)
    await restarted.async_load()
    assert restarted.corrections("camera") == []
    assert restarted.total("camera") == 3


async def test_waiting_correction_does_not_rewrite_the_history(hass, freezer):
    sensor, history = await _sensor(hass, freezer, imported=2)
    await history.async_save()
    with (
        patch("custom_components.birdfy_connect.sensor.async_correct_imports", AsyncMock(return_value=[])),
        patch.object(history._store, "async_save") as save,
    ):
        await sensor._async_correct_statistics()
    save.assert_not_called()


async def test_sensor_corrects_through_the_recorder(recorder_mock, hass, freezer):
    t0 = _t0()
    await _record(hass, freezer, t0, ["0", "unknown", "1367", "1372"])
    sensor, history = await _sensor(hass, freezer, imported=0)
    history._data["cameras"]["camera"]["corrections"] = [_correction(t0, 1367, SINCE)]
    freezer.move_to(t0 + READY)
    sensor._handle_coordinator_update()
    await hass.async_block_till_done(wait_background_tasks=True)
    await async_wait_recording_done(hass)
    assert await _sums(hass, t0) == [0, 0, 0, 5, 5]
    freezer.move_to(t0 + READY + MINUTE)
    sensor._handle_coordinator_update()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert history.corrections("camera") == []
