"""The media archive: noting events, downloading photos and videos, limits and Repairs."""

from datetime import datetime, timedelta
import hashlib
from email.utils import format_datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import ClientResponseError
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
import pytest

from custom_components.birdfy_connect import archive as archive_module
from custom_components.birdfy_connect import archive_storage as storage
from custom_components.birdfy_connect.api import BirdfyEvent, BirdfyStoryMoment
from custom_components.birdfy_connect.archive import MediaArchive, camera_folder
from custom_components.birdfy_connect.const import DOMAIN
from custom_components.birdfy_connect.history import VisitHistory

SERIAL = "CAM1"
JPEG = b"\xff\xd8\xff" + b"j" * 100
PNG = b"\x89PNG\r\n\x1a\n" + b"p" * 100
CLIP = b"v" * 3000


def event(alarm_id, ago=60, species=("Robin",), mask=None, animals=(), story_files=None):
    raw = {} if mask is None else {"labelMask": mask}
    return BirdfyEvent(
        alarm_id=alarm_id, timestamp=dt_util.utcnow().timestamp() - ago, species=list(species),
        ai_status="auto_success" if species else "auto_nobirds", bird_count=len(species),
        confidence=None, candidates=[], animals=list(animals), raw=raw, story_files=story_files,
    )


class Response:
    def __init__(self, data=b"", status=200, length=True):
        self._data = data
        self.status = status
        self.content_length = len(data) if length else None
        self.headers = {"Date": format_datetime(dt_util.utcnow(), usegmt=True)}
        self.content = SimpleNamespace(iter_chunked=self._chunks)

    async def _chunks(self, size):
        for start in range(0, len(self._data), 1000):
            yield self._data[start:start + 1000]

    def raise_for_status(self):
        if self.status >= 400:
            raise ClientResponseError(None, (), status=self.status)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class Session:
    def __init__(self, files):
        self.files = files
        self.requests = []

    def get(self, url, timeout=None):
        self.requests.append(url)
        found = self.files.get(url)
        return found() if callable(found) else Response(found) if found is not None else Response(status=404)

    def head(self, url, timeout=None, allow_redirects=True):
        return Response()


@pytest.fixture
def media(tmp_path):
    with patch.object(storage, "MEDIA", tmp_path):
        yield tmp_path


_STARTED: list = []


@pytest.fixture(autouse=True)
def _stop_patches():
    yield
    while _STARTED:
        _STARTED.pop().stop()


def make(hass, options, api=None, visits=None, session=None, retry_wait=False):
    archive = MediaArchive(hass, "entry1", options)
    api = api or AsyncMock()
    api.api_base = "https://api.example.com"
    archive._coordinator = SimpleNamespace(
        states={SERIAL: SimpleNamespace()}, api=api, last_update_success=True, config_entry=None,
        history=SimpleNamespace(visit_ids=lambda serial: list((visits or {}).items())),
    )
    patchers = [patch.object(archive_module, "async_get_clientsession", return_value=session or Session({}))]
    if not retry_wait:
        patchers.append(patch.object(archive_module, "RETRY_DELAYS", (0, 0, 0, 0)))  # scans back to back
    for patcher in patchers:
        patcher.start()
        _STARTED.append(patcher)
    archive._stop_patch = lambda: None  # stopped after each test (_stop_patches)
    return archive


def saved_files(root):
    return sorted(path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file())


async def test_saving_off_notes_nothing(hass, media):
    archive = make(hass, {})
    archive.observe(SERIAL, [event("a")])
    assert archive._data["records"] == {}
    assert not archive.enabled
    archive._stop_patch()


async def test_photos_saved_in_camera_and_day_folders(hass, media):
    api = AsyncMock()
    api.async_get_event_picture_urls.return_value = ["https://cdn/one.jpg?sig=1", "https://cdn/two.png?sig=2"]
    session = Session({"https://cdn/one.jpg?sig=1": JPEG, "https://cdn/two.png?sig=2": PNG})
    archive = make(hass, {"save_photos": True}, api, session=session)
    visit = event("a", species=("House Sparrow (male)", "House Sparrow (female)"))
    visit.raw["pictureList"] = "p1,p2"
    archive.observe(SERIAL, [visit])
    await archive._scan()
    root = storage.archive_root("photo", None)
    files = saved_files(root)
    assert len(files) == 2
    assert all(storage.is_media_name(name, storage.PHOTO_EXTENSIONS) for name in files)
    assert files[0].startswith(camera_folder(SERIAL) + "/")
    assert "_House_Sparrow_" in files[0] and SERIAL not in files[0]
    record = archive._data["records"][f"{SERIAL}:a"]
    assert record["photo_done"] and len(record["photos"]) == 2
    assert "sig" not in str(archive._data)  # links are never stored
    await archive._scan()
    assert len(session.requests) == 2  # nothing asked again
    assert archive.status["photo"].count == 2
    archive._stop_patch()


async def test_motion_and_animals_need_their_switches(hass, media):
    archive = make(hass, {"save_photos": True})
    archive.observe(SERIAL, [event("m", species=()), event("s", species=(), mask=16, animals=["Squirrel"])])
    assert archive._data["records"] == {}
    archive = make(hass, {"save_photos": True, "save_motion": True, "save_animals": True})
    archive.observe(SERIAL, [event("m", species=()), event("s", species=(), mask=16, animals=["Squirrel"])])
    records = archive._data["records"]
    assert records[f"{SERIAL}:m"]["kind"] == "motion" and records[f"{SERIAL}:m"]["label"] == "motion"
    assert records[f"{SERIAL}:s"]["label"] == "animal_Squirrel"
    # Recognised later: motion becomes a bird visit, never the other way round.
    archive.observe(SERIAL, [event("m", species=("Wren",))])
    archive.observe(SERIAL, [event("m", species=())])
    assert records[f"{SERIAL}:m"]["kind"] == "bird" and records[f"{SERIAL}:m"]["label"] == "Wren"
    archive._stop_patch()


async def test_motion_switched_off_later_stops_downloads(hass, media):
    api = AsyncMock()
    archive = make(hass, {"save_photos": True, "save_motion": True}, api)
    archive.observe(SERIAL, [event("m", species=())])
    archive.save_motion = False
    await archive._scan()
    api.async_get_event_picture_urls.assert_not_called()
    archive._stop_patch()


async def test_videos_streamed_and_limits_respected(hass, media):
    api = AsyncMock()
    api.async_get_event_video_urls.return_value = ["https://cdn/main_0.mp4?x", "https://cdn/second_1.mp4?x"]
    session = Session({"https://cdn/main_0.mp4?x": CLIP, "https://cdn/second_1.mp4?x": CLIP})
    archive = make(hass, {"save_videos": True}, api, session=session)
    archive.observe(SERIAL, [event("a")])
    await archive._scan()
    root = storage.archive_root("video", None)
    files = saved_files(root)
    assert len(files) == 2 and all(name.endswith(".mp4") for name in files)
    assert all((root / name).stat().st_size == len(CLIP) for name in files)
    assert archive._data["records"][f"{SERIAL}:a"]["video_done"]
    archive._stop_patch()


async def test_clip_being_saved_for_another_account_waits(hass, media):
    class Busy(set):
        def __contains__(self, path):
            return str(path).endswith(".part")  # every clip: another account is writing it

    api = AsyncMock()
    api.async_get_event_video_urls.return_value = ["https://cdn/main_0.mp4?x"]
    session = Session({"https://cdn/main_0.mp4?x": CLIP})
    archive = make(hass, {"save_videos": True}, api, session=session)
    other = make(hass, {"save_videos": True})
    assert other._files_lock is archive._files_lock and other._writing is archive._writing  # one for all accounts
    archive._writing = Busy()
    archive.observe(SERIAL, [event("a")])
    await archive._scan()
    assert not session.requests and not archive._data["records"][f"{SERIAL}:a"].get("video_done")
    assert saved_files(storage.archive_root("video", None)) == []
    archive._stop_patch()
    other._stop_patch()


async def test_photo_being_moved_in_by_another_account_waits(hass, media):
    class Busy(set):
        def __contains__(self, path):
            return str(path).endswith(".tmp")  # another account's move is writing it

    api = AsyncMock()
    api.async_get_event_picture_urls.return_value = ["https://cdn/a.jpg"]
    archive = make(hass, {"save_photos": True}, api, session=Session({"https://cdn/a.jpg": JPEG}))
    archive._writing = Busy()
    archive.observe(SERIAL, [event("a")])
    await archive._scan()
    record = archive._data["records"][f"{SERIAL}:a"]
    assert saved_files(storage.archive_root("photo", None)) == [] and not record.get("photo_done")
    assert "photo_refused" not in record  # not counted as refused at Birdfy
    archive._stop_patch()


async def test_clip_larger_than_the_limit_is_skipped(hass, media):
    api = AsyncMock()
    api.async_get_event_video_urls.return_value = ["https://cdn/big.mp4"]
    archive = make(hass, {"save_videos": True}, api, session=Session({"https://cdn/big.mp4": CLIP}))
    archive.settings["video"].limit = 1000
    archive.observe(SERIAL, [event("a")])
    await archive._scan()
    record = archive._data["records"][f"{SERIAL}:a"]
    assert not record.get("video_done") and record["video_over_limit"] == 1000
    assert saved_files(storage.archive_root("video", None)) == []
    await archive._scan()
    assert archive._coordinator.api.async_get_event_video_urls.await_count == 1  # waits for a higher limit
    archive.settings["video"].limit = 0
    await archive._scan()
    assert record["video_done"] and "video_over_limit" not in record
    archive._stop_patch()


async def test_unfinished_clip_is_retried(hass, media):
    api = AsyncMock()
    api.async_get_event_video_urls.return_value = ["https://cdn/clip.mp4"]
    short = Response(CLIP)
    short.content_length = len(CLIP) + 10  # the connection dropped before the end
    archive = make(hass, {"save_videos": True}, api, session=Session({"https://cdn/clip.mp4": lambda: short}))
    archive.observe(SERIAL, [event("a")])
    await archive._scan()
    record = archive._data["records"][f"{SERIAL}:a"]
    assert not record.get("video_done") and not record.get("video_gone") and "video_refused" not in record
    assert saved_files(storage.archive_root("video", None)) == []
    archive._stop_patch()


async def test_refused_media_given_up_after_five_tries(hass, media):
    api = AsyncMock()
    api.async_get_event_picture_urls.return_value = ["https://cdn/gone.jpg"]
    archive = make(hass, {"save_photos": True}, api, session=Session({}))
    archive.observe(SERIAL, [event("a")])
    for _ in range(5):
        archive._data["records"][f"{SERIAL}:a"].pop("photo_attempt", None)
        await archive._scan()
    assert archive._data["records"][f"{SERIAL}:a"]["photo_gone"]
    archive._stop_patch()


async def test_no_links_given_up_after_three_tries(hass, media):
    api = AsyncMock()
    api.async_get_event_picture_urls.return_value = []
    archive = make(hass, {"save_photos": True}, api)
    archive.observe(SERIAL, [event("a")])
    for _ in range(3):
        await archive._scan()
    assert archive._data["records"][f"{SERIAL}:a"]["photo_gone"]
    archive._stop_patch()


async def test_earlier_visits_looked_up_at_birdfy(hass, media):
    old = event("old", ago=3 * 86400)
    api = AsyncMock()
    api.async_get_event_page.return_value = ([old], None)
    api.async_get_event_picture_urls.return_value = ["https://cdn/old.jpg"]
    visits = {"old": {"timestamp": old.timestamp, "species": ["Robin"]},
              "ancient": {"timestamp": old.timestamp - 90 * 86400, "species": ["Robin"]},
              "missing": {"timestamp": old.timestamp - 100, "species": []}}
    archive = make(hass, {"save_photos": True}, api, visits, Session({"https://cdn/old.jpg": JPEG}))
    await archive._scan()
    records = archive._data["records"]
    assert f"{SERIAL}:ancient" not in records  # older than Birdfy keeps media
    assert records[f"{SERIAL}:old"]["photo_done"]
    assert records[f"{SERIAL}:missing"]["label"] == "bird"
    api.async_get_event_page.return_value = ([], None)
    for _ in range(3):
        await archive._scan()
    assert records[f"{SERIAL}:missing"]["photo_gone"]
    archive._stop_patch()


async def test_earlier_visits_outside_the_time_limit_wait(hass, media):
    api = AsyncMock()
    visits = {"old": {"timestamp": dt_util.utcnow().timestamp() - 20 * 86400, "species": ["Robin"]}}
    archive = make(hass, {"save_photos": True, "photo_days": 7}, api, visits)
    await archive._scan()
    api.async_get_event_page.assert_not_called()
    archive._stop_patch()


async def test_nest_box_recordings_found_in_their_story(hass, media):
    api = AsyncMock()
    live = event("moment1", story_files=["https://cdn/old-link.jpg"])
    api.async_get_stories.return_value = [SimpleNamespace(story_id="s1", start=live.timestamp - 3600, end=None)]
    api.async_get_story_moments_page.return_value = ([
        BirdfyStoryMoment("moment1", live.timestamp, ["Blue Tit"], ["https://cdn/fresh.jpg"])], None)
    api.async_get_event_picture_urls.side_effect = lambda serial, found: list(found.story_files)
    archive = make(hass, {"save_photos": True}, api, session=Session({"https://cdn/fresh.jpg": JPEG}))
    archive.observe(SERIAL, [live])
    key = f"{SERIAL}:moment1"
    archive._events[key] = (live, archive_module.time.monotonic() - 3600)  # its links are old now
    await archive._scan()
    record = archive._data["records"][f"{SERIAL}:moment1"]
    assert record["nest"] and record["story"] == "s1" and record["photo_done"]
    assert "cdn" not in str(archive._data)
    archive._stop_patch()


async def test_deleting_by_age_waits_for_the_clock(hass, media):
    root = storage.archive_root("photo", None)
    folder = root / camera_folder(SERIAL) / "2020-01-01" / "101500_Robin_000000000001"
    folder.mkdir(parents=True)
    old = folder / "0000000000000001.jpg"
    old.write_bytes(JPEG)
    archive = make(hass, {"save_photos": True, "photo_days": 7})
    with patch.object(archive, "_check_server_time", AsyncMock()):
        await archive._scan()
    assert old.exists()  # the clock isn't confirmed yet
    await archive._scan()  # the server's time is read
    await archive._scan()
    assert not old.exists()
    archive._stop_patch()


async def test_size_limit_removes_the_oldest(hass, media):
    root = storage.archive_root("photo", None)
    for index, day in enumerate(("2026-01-01", "2026-01-02", "2026-01-03")):
        folder = root / camera_folder(SERIAL) / day / f"101500_Robin_{index:012x}"
        folder.mkdir(parents=True)
        (folder / f"{index:016x}.jpg").write_bytes(b"x" * 600_000)
    archive = make(hass, {"save_photos": True, "photo_days": 0})
    archive.settings["photo"].limit = 1_300_000
    await archive._scan()
    assert [name.split("/")[1] for name in saved_files(root)] == ["2026-01-02", "2026-01-03"]
    assert archive.status["photo"].oldest == "2026-01-02/101500"
    archive._stop_patch()


async def test_low_space_pauses_and_warns(hass, media):
    api = AsyncMock()
    archive = make(hass, {"save_photos": True}, api)
    archive.observe(SERIAL, [event("a")])
    usage = SimpleNamespace(total=10 * 1024**3, used=0, free=1024**3)
    with patch.object(storage.shutil, "disk_usage", return_value=usage):
        await archive._scan()
    api.async_get_event_picture_urls.assert_not_called()
    issue = ir.async_get(hass).async_get_issue(DOMAIN, "archive_space_photo_entry1")
    assert issue and issue.translation_key == "archive_paused_photo"
    await archive._scan()
    assert ir.async_get(hass).async_get_issue(DOMAIN, "archive_space_photo_entry1") is None
    archive._stop_patch()


async def test_share_unavailable_for_a_day(hass, media):
    archive = make(hass, {"save_videos": True, "video_location": "nas"})
    await archive._scan()
    issues = ir.async_get(hass)
    assert issues.async_get_issue(DOMAIN, "archive_share_video_entry1") is None
    archive._data["unavailable_since"]["video"]["since"] = (dt_util.utcnow() - timedelta(days=2)).isoformat()
    await archive._scan()
    assert issues.async_get_issue(DOMAIN, "archive_share_video_entry1").translation_key == "archive_share_unavailable_video"
    archive._stop_patch()


async def test_settings_from_options(hass, media):
    archive = MediaArchive(hass, "e", {"save_photos": True, "photo_limit_gb": 2.5, "photo_days": "x",
                                       "photo_location": "../etc", "video_location": "nas"})
    photo, video = archive.settings["photo"], archive.settings["video"]
    assert photo.enabled and photo.limit == int(2.5 * 1024**3) and photo.days == 7
    assert photo.root == media / "birdfy" / "photos"
    assert video.root == media / "nas" / "birdfy" / "videos" and not video.enabled
    assert not storage.valid_mount("birdfy") and storage.valid_mount("")


async def test_old_records_forgotten_and_bad_ones_dropped(hass, media):
    archive = make(hass, {"save_photos": True})
    archive._data["records"] = {f"{SERIAL}:old": {"t": 1.0, "kind": "bird", "label": "bird"}}
    assert archive._forget_old() and archive._data["records"] == {}
    await archive._store.async_save({"records": {"a:b": {"t": 5.0, "kind": "bird"}, "bad": {}, "c:d": {"t": "x"}}})
    await archive.async_load()
    assert list(archive._data["records"]) == ["a:b"]
    archive._stop_patch()


async def test_history_shows_live_events_and_pages(hass):
    history = VisitHistory(hass, "entry1", 7)
    await history.async_load()
    seen = []
    history.observer = lambda serial, events: seen.append([e.alarm_id for e in events])
    api = AsyncMock()
    api.async_get_event_page.side_effect = [([event("p1", ago=500, species=())], None), ([], None)] * 2
    await history.async_update(api, SERIAL, [event("live")])
    assert seen[0] == ["live"] and ["p1"] in seen


async def test_history_shows_nest_story_pages(hass):
    history = VisitHistory(hass, "entry1", 7)
    await history.async_load()
    seen = []
    history.observer = lambda serial, events: seen.append([e.alarm_id for e in events])
    api = AsyncMock()
    story = event("s1", ago=500, story_files=["https://cdn/s1.jpg"])
    api.async_get_story_page.side_effect = [([story], None), ([], None)] * 2
    await history.async_update(api, SERIAL, [event("live")], stories=True)
    assert seen[0] == ["live"] and ["s1"] in seen
    api.async_get_event_page.assert_not_called()


async def test_events_read_before_the_archive_connects_reach_it(hass):
    history = VisitHistory(hass, "entry1", 7)
    seen = []
    history.observe(SERIAL, [event("early")])  # the first update at setup
    history.observer = lambda serial, events: seen.append([e.alarm_id for e in events])
    history.observe(SERIAL, [event("later")])
    assert seen == [["early"], ["later"]]
    history.observer = None
    history.observe(SERIAL, [event("stopped")])
    history.observer = seen.append
    assert len(seen) == 2  # kept only until it first connects


async def test_events_kept_for_the_archive_are_bounded(hass):
    history = VisitHistory(hass, "entry1", 7)
    seen = []
    with patch("custom_components.birdfy_connect.history._EARLY_EVENTS", 3):
        history.observe(SERIAL, [event("a"), event("b")])
        history.observe(SERIAL, [event("c"), event("d")])
        history.observe(SERIAL, [event("e")])
    history.observer = lambda serial, events: seen.extend(e.alarm_id for e in events)
    assert seen == ["a", "b", "c"]


async def test_nest_recording_labelled_only_nest_is_an_unnamed_bird(hass, media):
    moment = BirdfyStoryMoment("m", dt_util.utcnow().timestamp() - 60, ["nest"], ["https://cdn/m.jpg"])
    archive = make(hass, {"save_photos": True})
    archive.observe(SERIAL, [BirdfyEvent.from_story(moment)])
    record = archive._data["records"][f"{SERIAL}:m"]
    assert (record["kind"], record["label"], record["nest"]) == ("bird", "bird", True)  # never a "nest" species
    archive._stop_patch()


async def test_a_failing_observer_never_stops_the_history(hass):
    history = VisitHistory(hass, "entry1", 7)
    await history.async_load()
    history.observer = lambda serial, events: 1 / 0
    api = AsyncMock()
    api.async_get_event_page.return_value = ([], None)
    await history.async_update(api, SERIAL, [event("live", ago=-1)])
    assert SERIAL not in history._retry_after  # carried on as if nothing happened
    assert [alarm_id for alarm_id, _ in history.visit_ids(SERIAL)] == ["live"]


async def test_fresh_nest_recording_from_the_poll_needs_no_story(hass, media):
    api = AsyncMock()
    live = event("moment1", story_files=["https://cdn/live.jpg"])
    api.async_get_event_picture_urls.side_effect = lambda serial, found: list(found.story_files)
    archive = make(hass, {"save_photos": True}, api, session=Session({"https://cdn/live.jpg": JPEG}))
    archive.observe(SERIAL, [live])
    await archive._scan()
    api.async_get_stories.assert_not_called()
    assert archive._data["records"][f"{SERIAL}:moment1"]["photo_done"]
    archive._stop_patch()


async def test_new_nest_recording_not_given_up_while_too_new(hass, media):
    api = AsyncMock()
    now = dt_util.utcnow().timestamp()
    api.async_get_stories.return_value = [SimpleNamespace(story_id="s1", start=now - 7200, end=None)]
    api.async_get_story_moments_page.return_value = ([], None)
    archive = make(hass, {"save_photos": True}, api)
    archive._data["records"][f"{SERIAL}:new"] = {"t": now - 30, "kind": "bird", "label": "bird", "nest": True}
    for _ in range(2):
        await archive._scan()
    record = archive._data["records"][f"{SERIAL}:new"]
    assert "missing" not in record and not record.get("photo_gone")  # not listed yet is not missing
    api.async_get_story_moments_page.return_value = ([BirdfyStoryMoment("new", now - 30, ["Wren"], ["https://cdn/n.jpg"])], None)
    api.async_get_event_picture_urls.return_value = []
    archive._stories.clear()
    archive._moments.clear()  # read minutes ago: gone from the caches by then
    with patch.object(archive_module.dt_util, "utcnow", return_value=dt_util.utcnow() + timedelta(minutes=3)):
        await archive._scan()
    assert "missing" not in record and record["story"] == "s1"
    archive._stop_patch()


async def test_nest_search_over_many_stories_carries_on_and_ends(hass, media):
    api = AsyncMock()
    now = dt_util.utcnow().timestamp()
    stories = [SimpleNamespace(story_id=f"s{index}", start=now - 86400 * (index + 2), end=None) for index in range(4)]
    stories.append(SimpleNamespace(story_id="ended", start=now - 86400 * 30, end=now - 86400 * 20))
    api.async_get_stories.return_value = stories
    api.async_get_story_moments_page.return_value = ([], None)
    archive = make(hass, {"save_photos": True}, api)
    archive._data["records"][f"{SERIAL}:gone"] = {"t": now - 86400, "kind": "bird", "label": "bird", "nest": True}
    for _ in range(8):
        await archive._scan()
    record = archive._data["records"][f"{SERIAL}:gone"]
    assert record["missing"] >= 1  # every story was read: not found
    read = [call.args[1] for call in api.async_get_story_moments_page.await_args_list]
    assert "ended" not in read  # ended before the recording
    assert set(read) == {"s0", "s1", "s2", "s3"}
    for _ in range(3):
        await archive._scan()
    assert record.get("photo_gone")  # given up: no endless reading
    archive._stop_patch()


async def test_expired_nest_links_read_again(hass, media):
    api = AsyncMock()
    now = dt_util.utcnow().timestamp()
    api.async_get_stories.return_value = [SimpleNamespace(story_id="s1", start=now - 7200, end=None)]
    api.async_get_story_moments_page.return_value = ([BirdfyStoryMoment("m", now - 3600, ["Wren"], ["https://cdn/old.jpg"])], None)
    api.async_get_event_picture_urls.side_effect = lambda serial, found: list(found.story_files)
    archive = make(hass, {"save_photos": True}, api)
    archive._data["records"][f"{SERIAL}:m"] = {"t": now - 3600, "kind": "bird", "label": "bird", "nest": True}
    await archive._scan()  # the link is refused
    await archive._scan()
    assert api.async_get_story_moments_page.await_count == 2  # fresh links asked for again
    archive._stop_patch()


async def test_earlier_visits_of_a_nest_box_use_its_stories(hass, media):
    api = AsyncMock()
    visit_time = dt_util.utcnow().timestamp() - 86400
    api.async_get_stories.return_value = [SimpleNamespace(story_id="s1", start=visit_time - 86400, end=None)]
    api.async_get_story_moments_page.return_value = (
        [BirdfyStoryMoment("old", visit_time, ["Wren"], ["https://cdn/old.jpg"])], None)
    api.async_get_event_picture_urls.return_value = []
    archive = make(hass, {"save_photos": True}, api, {"old": {"timestamp": visit_time, "species": ["Wren"]}})
    archive._coordinator.states[SERIAL] = SimpleNamespace(device=SimpleNamespace(is_nest=True))
    await archive._scan()
    assert archive._data["records"][f"{SERIAL}:old"]["nest"]  # found in its story
    api.async_get_event_page.assert_not_called()
    api.async_get_story_moments_page.assert_awaited()
    archive._stop_patch()


async def test_missing_visit_looked_up_once_per_scan(hass, media):
    api = AsyncMock()
    api.async_get_event_page.return_value = ([], None)
    visits = {"gone": {"timestamp": dt_util.utcnow().timestamp() - 86400, "species": []}}
    archive = make(hass, {"save_photos": True, "save_videos": True}, api, visits)
    await archive._scan()
    assert api.async_get_event_page.await_count == 1
    assert archive._data["records"][f"{SERIAL}:gone"]["missing"] == 1
    archive._stop_patch()


async def test_fewer_links_than_photos_finishes(hass, media):
    api = AsyncMock()
    api.async_get_event_picture_urls.return_value = ["https://cdn/one.jpg"]
    archive = make(hass, {"save_photos": True}, api, session=Session({"https://cdn/one.jpg": JPEG}))
    visit = event("a")
    visit.raw["pictureList"] = "p1,p2,p3"
    archive.observe(SERIAL, [visit])
    for _ in range(4):
        archive._data["records"][f"{SERIAL}:a"].pop("photo_attempt", None)
        await archive._scan()
    assert archive._data["records"][f"{SERIAL}:a"]["photo_done"]
    archive._stop_patch()


async def test_same_clip_twice_saved_once(hass, media):
    api = AsyncMock()
    api.async_get_event_video_urls.return_value = ["https://cdn/clip.mp4?sig=1", "https://cdn/clip.mp4?sig=2"]
    archive = make(hass, {"save_videos": True}, api, session=Session({"https://cdn/clip.mp4?sig=1": CLIP}))
    archive.observe(SERIAL, [event("a")])
    await archive._scan()
    assert archive._data["records"][f"{SERIAL}:a"]["video_done"]
    assert len(saved_files(storage.archive_root("video", None))) == 1
    archive._stop_patch()


async def test_motion_label_replaced_once_recognised(hass, media):
    archive = make(hass, {"save_photos": True, "save_motion": True})
    archive.observe(SERIAL, [event("m", species=())])
    archive.observe(SERIAL, [event("m", species=(), mask=32)])  # a bird, species unknown
    record = archive._data["records"][f"{SERIAL}:m"]
    assert record["kind"] == "bird" and record["label"] == "bird"
    archive._stop_patch()


async def test_offline_share_is_unavailable_not_an_error(hass, media):
    root = storage.archive_root("photo", "nas")
    with patch.object(storage.Path, "is_dir", side_effect=OSError(112, "Host is down")):
        assert storage.storage_available(root) is False


async def test_link_in_place_of_a_temporary_photo_is_refused(hass, media, tmp_path_factory):
    root = storage.archive_root("photo", None)
    folder = root / camera_folder(SERIAL) / "2026-12-20" / "101500_Robin_000000000001"
    folder.mkdir(parents=True)
    outside = tmp_path_factory.mktemp("outside") / "important.txt"
    outside.write_text("keep")
    (folder / "0000000000000001.jpg.tmp").symlink_to(outside)
    with pytest.raises(OSError):
        storage.save_photo(root, folder, "0000000000000001.jpg", JPEG, 0)
    assert outside.read_text() == "keep"


async def test_nothing_noted_or_written_after_a_move_was_requested(hass, media):
    archive = make(hass, {"save_photos": True})
    archive._move_requested = True
    archive.observe(SERIAL, [event("late")])
    assert archive._data["records"] == {}
    archive._stop_patch()


async def test_records_kept_while_the_clock_is_unconfirmed(hass, media):
    archive = make(hass, {"save_photos": True})
    archive._data["records"] = {f"{SERIAL}:old": {"t": 1.0, "kind": "bird", "label": "bird"}}
    with patch.object(archive, "_check_server_time", AsyncMock()):
        await archive._scan()
    assert f"{SERIAL}:old" in archive._data["records"]
    archive._stop_patch()


async def test_idle_scans_write_nothing(hass, media):
    archive = make(hass, {"save_photos": True})
    await archive._scan()
    with patch.object(archive._store, "async_delay_save") as delayed:
        await archive._scan()
    delayed.assert_not_called()
    archive._stop_patch()


async def test_failed_tries_wait_longer_each_time(hass, media):
    api = AsyncMock()
    api.async_get_event_picture_urls.return_value = []
    archive = make(hass, {"save_photos": True}, api, retry_wait=True)
    archive.observe(SERIAL, [event("a")])
    for _ in range(3):
        await archive._scan()
    assert api.async_get_event_picture_urls.await_count == 1  # waits 5 minutes after a failure
    record = archive._data["records"][f"{SERIAL}:a"]
    record["photo_attempt"] -= 301
    await archive._scan()
    assert api.async_get_event_picture_urls.await_count == 2 and record["photo_retries"] == 2
    archive._stop_patch()


async def test_media_dates_never_confirm_the_clock(hass, media):
    api = AsyncMock()
    api.async_get_event_picture_urls.return_value = ["https://cdn/a.jpg"]
    archive = make(hass, {"save_photos": True}, api, session=Session({"https://cdn/a.jpg": JPEG}))
    archive.observe(SERIAL, [event("a")])
    with patch.object(archive, "_check_server_time", AsyncMock()):
        await archive._scan()
    assert archive._data["records"][f"{SERIAL}:a"]["photo_done"]
    assert archive._server_skew is None and not archive._clock_ok()
    archive._stop_patch()


async def test_clock_checked_at_the_other_domain(hass, media):
    from custom_components.birdfy_connect.api import FALLBACK_DOMAIN, PRIMARY_DOMAIN
    session = Session({})
    asked = []

    def head(url, timeout=None, allow_redirects=True):
        asked.append(url)
        if PRIMARY_DOMAIN in url:
            raise archive_module.ClientError()
        return Response()

    session.head = head
    archive = make(hass, {"save_photos": True}, session=session)
    archive._coordinator.api.api_base = f"https://api{PRIMARY_DOMAIN}"
    await archive._scan()
    assert len(asked) == 2 and FALLBACK_DOMAIN in asked[1] and archive._clock_ok()
    archive._stop_patch()


async def test_visits_kept_while_the_clock_may_be_ahead(hass, media):
    archive = make(hass, {"save_photos": True})
    archive.observe(SERIAL, [event("old", ago=90 * 86400)])  # 90 days old by a wrong clock
    assert f"{SERIAL}:old" in archive._data["records"]
    archive._stop_patch()


async def test_visit_deleted_at_once_by_the_limit_is_wanted_again(hass, media):
    root = storage.archive_root("photo", None)
    for index, hour in enumerate(("100000", "110000")):
        folder = root / camera_folder(SERIAL) / dt_util.now().date().isoformat() / f"{hour}_Robin_{index:012x}"
        folder.mkdir(parents=True)
        (folder / f"{index:016x}.jpg").write_bytes(b"x" * 1000)
    api = AsyncMock()
    api.async_get_event_picture_urls.return_value = ["https://cdn/a.jpg"]
    archive = make(hass, {"save_photos": True}, api, session=Session({"https://cdn/a.jpg": JPEG + b"x" * 1500}))
    archive.settings["photo"].limit = 3000  # room by the average file, not for this one
    early = dt_util.start_of_local_day().timestamp() + 3600  # 01:00, before both kept files
    visit = event("early")
    visit.timestamp = early
    archive.observe(SERIAL, [visit])
    await archive._scan()
    record = archive._data["records"][f"{SERIAL}:early"]
    assert not record.get("photo_done") and record["photos"] == [] and record["photo_over_limit"] == 3000
    await archive._scan()
    assert api.async_get_event_picture_urls.await_count == 1  # waits for a higher limit: no loop
    archive._stop_patch()


async def test_scan_errors_log_no_details(hass, media, caplog):
    archive = make(hass, {"save_photos": True})
    with patch.object(archive, "_continue_moves", AsyncMock(side_effect=RuntimeError("/media/secret/path"))):
        await archive._scan()
    assert "RuntimeError" in caplog.text and "/media/secret" not in caplog.text
    archive._stop_patch()


async def test_removal_clears_the_move_notification(hass):
    from homeassistant.components import persistent_notification
    with patch.object(persistent_notification, "async_dismiss") as dismiss:
        await archive_module.async_remove_archive(hass, "entry1")
    assert dismiss.call_count == 2


async def test_unsafe_stored_folders_are_dropped(hass, media):
    archive = MediaArchive(hass, "entry1", {"save_photos": True})
    record = {"t": 1.0, "kind": "bird", "label": "bird", "folder": "../../outside/101500_x_0123456789ab"}
    with patch.object(archive._store, "async_load", AsyncMock(return_value={"records": {f"{SERIAL}:a": record}})):
        await archive.async_load()
    assert "folder" not in archive._data["records"][f"{SERIAL}:a"]


async def test_setup_failure_leaves_no_observer(hass, media):
    archive = make(hass, {"save_photos": True})
    archive._coordinator.history.observer = None
    assert archive._coordinator.history.observer is None  # only async_start connects it
    archive.async_start(archive._coordinator)
    assert archive._coordinator.history.observer == archive.observe
    await archive.async_stop()
    assert archive._coordinator.history.observer is None
    archive._stop_patch()


async def test_earlier_visits_wait_for_the_clock(hass, media):
    visits = {"old": {"timestamp": dt_util.utcnow().timestamp() - 86400, "species": []}}
    archive = make(hass, {"save_photos": True}, visits=visits)
    with patch.object(archive, "_check_server_time", AsyncMock()):
        await archive._scan()
    assert archive._data["records"] == {}  # the history is kept: nothing is lost by waiting
    await archive._scan()
    assert f"{SERIAL}:old" in archive._data["records"]
    archive._stop_patch()


async def test_old_history_not_noted_while_the_clock_is_unconfirmed(hass, media):
    archive = make(hass, {"save_photos": True})
    archive.observe(SERIAL, [event("new"), event("ancient", ago=400 * 86400)])
    assert set(archive._data["records"]) == {f"{SERIAL}:new"}
    archive._stop_patch()


async def test_unconfirmed_clock_never_keeps_visits_from_saving(hass, media):
    api = AsyncMock()
    api.async_get_event_picture_urls.return_value = ["https://cdn/a.jpg"]
    archive = make(hass, {"save_photos": True, "photo_days": 7}, api, session=Session({"https://cdn/a.jpg": JPEG}))
    archive.observe(SERIAL, [event("a", ago=20 * 86400)])  # older than 7 days by this clock
    with patch.object(archive, "_check_server_time", AsyncMock()):
        await archive._scan()
    assert archive._data["records"][f"{SERIAL}:a"]["photo_done"]
    archive._stop_patch()


async def test_missing_visits_wait_between_lookups(hass, media):
    api = AsyncMock()
    api.async_get_event_page.return_value = ([], None)
    visits = {"gone": {"timestamp": dt_util.utcnow().timestamp() - 86400, "species": []}}
    archive = make(hass, {"save_photos": True}, api, visits, retry_wait=True)
    for _ in range(3):
        await archive._scan()
    assert api.async_get_event_page.await_count == 1
    archive._stop_patch()


async def test_each_nest_miss_needs_a_fresh_read(hass, media):
    api = AsyncMock()
    now = dt_util.utcnow().timestamp()
    api.async_get_stories.return_value = [SimpleNamespace(story_id="s1", start=now - 7200, end=None)]
    api.async_get_story_moments_page.return_value = ([], None)
    archive = make(hass, {"save_photos": True}, api)
    archive._data["records"][f"{SERIAL}:m"] = {"t": now - 3600, "kind": "bird", "label": "bird", "nest": True}
    for _ in range(3):
        await archive._scan()
    record = archive._data["records"][f"{SERIAL}:m"]
    assert record.get("photo_gone") and api.async_get_story_moments_page.await_count == 3
    archive._stop_patch()


async def test_unsafe_stored_label_never_leaves_the_folder(hass, media):
    archive = MediaArchive(hass, "entry1", {"save_photos": True})
    record = {"t": dt_util.utcnow().timestamp(), "kind": "bird", "label": "../../../tmp/x"}
    with patch.object(archive._store, "async_load", AsyncMock(return_value={"records": {f"{SERIAL}:a": record}})):
        await archive.async_load()
    folder = archive._folder(SERIAL, "a", archive._data["records"][f"{SERIAL}:a"], archive.settings["photo"])
    name = archive._folder_name(SERIAL, "a", archive._data["records"][f"{SERIAL}:a"])
    assert ".." not in folder.parts and storage.valid_visit_folder(name)


async def test_clip_failing_now_is_not_done(hass, media):
    api = AsyncMock()
    api.async_get_event_video_urls.return_value = ["https://cdn/new.mp4"]
    archive = make(hass, {"save_videos": True}, api, session=Session({}))
    archive.observe(SERIAL, [event("a")])
    archive._data["records"][f"{SERIAL}:a"]["videos"] = ["0123456789abcdef"]  # an earlier, other clip
    await archive._scan()
    assert not archive._data["records"][f"{SERIAL}:a"].get("video_done")
    archive._stop_patch()


async def test_clips_given_up_without_a_current_one_are_gone(hass, media):
    api = AsyncMock()
    live = event("a")
    api.async_get_event_video_urls.return_value = ["https://cdn/new.mp4"]
    archive = make(hass, {"save_videos": True}, api, session=Session({}))  # refused every time
    archive.observe(SERIAL, [live])
    record = archive._data["records"][f"{SERIAL}:a"]
    record["videos"] = ["0123456789abcdef"]  # an earlier, other clip
    for _ in range(archive_module.MEDIA_GONE_ATTEMPTS):
        await archive._save_videos(SERIAL, live, record, archive.settings["video"])
    assert record.get("video_gone") and not record.get("video_done")
    archive._stop_patch()


async def test_newer_recording_needs_no_older_pages(hass, media):
    api = AsyncMock()
    now = dt_util.utcnow().timestamp()
    api.async_get_stories.return_value = [SimpleNamespace(story_id="s1", start=now - 86400 * 90, end=None)]
    archive = make(hass, {"save_photos": True}, api)
    read = archive._moments[(SERIAL, "s1")] = archive_module._StoryRead(archive_module.time.monotonic(), key="k10")
    read.add([BirdfyStoryMoment("a", now - 600, [], []), BirdfyStoryMoment("b", now - 86400, [], [])], "k11")
    assert read.covers(now - 30)  # newer than anything read: no older page can have it
    assert await archive._read_story(SERIAL, "s1", None, "new", now - 30) is read
    api.async_get_story_moments_page.assert_not_called()
    archive._stop_patch()


async def test_clock_tries_the_other_domain_without_a_date(hass, media):
    from custom_components.birdfy_connect.api import PRIMARY_DOMAIN
    asked = []

    def head(url, timeout=None, allow_redirects=True):
        asked.append(url)
        response = Response()
        if PRIMARY_DOMAIN in url:
            response.headers = {}
        return response

    session = Session({})
    session.head = head
    archive = make(hass, {"save_photos": True}, session=session)
    archive._coordinator.api.api_base = f"https://api{PRIMARY_DOMAIN}"
    await archive._scan()
    assert len(asked) == 2 and archive._clock_ok()
    archive._stop_patch()


async def test_quick_reload_writes_what_was_noted(hass, media):
    archive = make(hass, {})
    archive._data["unavailable_since"] = {"photo": {"location": "nas", "since": "2026-12-01T00:00:00+00:00"}}
    archive.async_start(archive._coordinator)  # saving off: the warning time is cleared
    with patch.object(archive._store, "async_save", AsyncMock()) as saved:
        await archive.async_stop()
    saved.assert_awaited_once()
    archive._stop_patch()


async def test_failed_lookup_waits_before_the_next(hass, media):
    api = AsyncMock()
    api.async_get_event_page.side_effect = archive_module.BirdfyError("server error")
    visits = {"v": {"timestamp": dt_util.utcnow().timestamp() - 86400, "species": []}}
    archive = make(hass, {"save_photos": True}, api, visits, retry_wait=True)
    for _ in range(3):
        await archive._scan()
    assert api.async_get_event_page.await_count == 1
    archive._stop_patch()


async def test_nest_box_not_given_up_with_a_wrong_clock(hass, media):
    api = AsyncMock()
    now = dt_util.utcnow().timestamp()
    api.async_get_stories.return_value = [SimpleNamespace(story_id="s1", start=now - 7200, end=None)]
    api.async_get_story_moments_page.return_value = ([], None)
    archive = make(hass, {"save_photos": True}, api)
    archive._data["records"][f"{SERIAL}:m"] = {"t": now - 3600, "kind": "bird", "label": "bird", "nest": True}
    with patch.object(archive, "_check_server_time", AsyncMock()):
        for _ in range(4):
            await archive._scan()
    record = archive._data["records"][f"{SERIAL}:m"]
    assert "missing" not in record and api.async_get_story_moments_page.await_count == 1  # no re-reading
    archive._stop_patch()


async def test_deleting_both_kinds_checks_both_first(hass, media):
    photo = storage.archive_root("photo", None) / camera_folder(SERIAL) / "2026-12-20" / "101500_Robin_000000000001"
    photo.mkdir(parents=True)
    (photo / "0000000000000001.jpg").write_bytes(JPEG)
    archive = make(hass, {"save_photos": True, "save_videos": True})
    previewed = {"photo": (str(storage.archive_root("photo", None)), [
        f"{camera_folder(SERIAL)}/2026-12-20/101500_Robin_000000000001/0000000000000001.jpg"]),
        "video": ("/somewhere/else", [])}
    results = await archive.async_delete_media(["photo", "video"], previewed)
    assert all(result["status"] == "changed" for result in results.values())
    assert (photo / "0000000000000001.jpg").exists()
    archive._stop_patch()


async def test_one_move_request_at_a_time(hass, media):
    archive = make(hass, {"save_photos": True})
    archive._move_requested = True  # another window's move is being stored
    assert not await archive.async_request_move("photo", storage.archive_root("photo", None),
                                                storage.archive_root("photo", "nas"))
    archive._stop_patch()


async def test_no_delete_while_a_move_is_being_stored(hass, media):
    archive = make(hass, {"save_photos": True})
    archive._move_requested = True
    previewed = {"photo": (str(storage.archive_root("photo", None)), [])}
    results = await archive.async_delete_media(["photo"], previewed)
    assert results["photo"]["status"] == "moving"
    archive._stop_patch()


async def test_a_cancelled_second_request_keeps_the_first(hass, media):
    archive = make(hass, {"save_photos": True})
    archive._move_requested = True  # the first window's request
    archive._data["moves"] = {"photo": {"from": "/a", "to": "/b", "moved": 0, "bytes": 0}}
    assert not await archive.async_request_move("video", "/c", "/d")
    assert archive._move_requested and "photo" in archive._data["moves"]
    archive._stop_patch()


async def test_never_tried_visits_go_before_failing_ones(hass, media):
    archive = make(hass, {"save_photos": True})
    now = dt_util.utcnow().timestamp()
    archive._data["records"] = {
        f"{SERIAL}:failing": {"t": now - 60, "kind": "bird", "label": "bird", "photo_retries": 2, "photo_attempt": 0},
        f"{SERIAL}:new": {"t": now - 3600, "kind": "bird", "label": "bird"},
    }
    order = [key for key, _ in archive._candidates(archive.settings["photo"], None)]
    assert order == [f"{SERIAL}:new", f"{SERIAL}:failing"]
    archive._stop_patch()


async def test_stored_move_counters_are_checked(hass, media):
    archive = MediaArchive(hass, "entry1", {})
    moves = {"photo": {"from": "/a", "to": str(archive.settings["photo"].root), "moved": True, "bytes": -5}}
    with patch.object(archive._store, "async_load", AsyncMock(return_value={"records": {}, "moves": moves})):
        await archive.async_load()
    assert archive._data["moves"]["photo"]["moved"] == 0 and archive._data["moves"]["photo"]["bytes"] == 0


async def test_newer_visit_deleted_by_the_scans_last_check_is_wanted_again(hass, media):
    root = storage.archive_root("photo", None)
    today = dt_util.now().date().isoformat()
    for index, hour in enumerate(("000100", "230000")):
        folder = root / camera_folder(SERIAL) / today / f"{hour}_Robin_{index:012x}"
        folder.mkdir(parents=True)
        (folder / f"{index:016x}.jpg").write_bytes(b"x" * (100 if index == 0 else 2000))
    api = AsyncMock()
    api.async_get_event_picture_urls.return_value = ["https://cdn/a.jpg"]
    archive = make(hass, {"save_photos": True}, api, session=Session({"https://cdn/a.jpg": JPEG + b"x" * 500}))
    archive.settings["photo"].limit = 2200
    visit = event("mid")
    visit.timestamp = dt_util.start_of_local_day().timestamp() + 12 * 3600  # newer than the oldest kept
    archive.observe(SERIAL, [visit])
    await archive._scan()
    record = archive._data["records"][f"{SERIAL}:mid"]
    assert not record.get("photo_done") and record["photo_over_limit"] == 2200
    archive._stop_patch()


async def test_too_little_room_waits_before_trying_again(hass, media):
    api = AsyncMock()
    api.async_get_event_picture_urls.return_value = ["https://cdn/a.jpg"]
    archive = make(hass, {"save_photos": True}, api, session=Session({"https://cdn/a.jpg": JPEG}), retry_wait=True)
    archive.observe(SERIAL, [event("a")])
    with patch.object(storage, "save_photo", side_effect=storage.NoRoom("full")):
        for _ in range(3):
            await archive._scan()
    assert api.async_get_event_picture_urls.await_count == 1
    archive._stop_patch()


async def test_move_is_stored_even_if_its_notification_fails(hass, media):
    archive = make(hass, {"save_photos": True})
    with patch.object(archive, "_notify", AsyncMock(side_effect=RuntimeError())):
        assert await archive.async_request_move(
            "photo", storage.archive_root("photo", None), storage.archive_root("photo", "nas"))
        await hass.async_block_till_done()
    assert "photo" in archive._data["moves"]
    archive._stop_patch()


async def test_first_poll_events_are_used(hass, media):
    archive = make(hass, {"save_photos": True})
    archive._coordinator.states[SERIAL] = SimpleNamespace(
        recent_events=[event("first")], older_visits=[event("older", ago=7200)])
    archive._coordinator.history.observer = None
    archive.async_start(archive._coordinator)
    assert f"{SERIAL}:first" in archive._data["records"] and f"{SERIAL}:first" in archive._events
    assert f"{SERIAL}:older" in archive._data["records"]  # pushed out of the recent list by motion
    await archive.async_stop()
    archive._stop_patch()


async def test_a_failed_claimed_request_gives_it_back(hass, media):
    archive = make(hass, {"save_photos": True})
    with patch.object(archive._store, "async_save", AsyncMock(side_effect=OSError())), pytest.raises(OSError):
        await archive.async_request_move("photo", "/a", "/b")
    assert not archive._move_requested and "photo" not in archive._data.get("moves", {})
    archive._stop_patch()


async def test_visits_saved_before_a_scan_stopped_are_checked_next(hass, media):
    archive = make(hass, {"save_photos": True})
    archive.settings["photo"].limit = 10_000
    record = {"t": dt_util.utcnow().timestamp() - 60, "kind": "bird", "label": "Robin", "photo_done": True,
              "photos": ["0000000000000001"], "photo_check": True, "folder": "2026-12-20/101500_Robin_000000000001"}
    archive._data["records"][f"{SERIAL}:a"] = record  # its file was deleted by the limits since
    storage.archive_root("photo", None).mkdir(parents=True)
    await archive._scan()
    assert not record.get("photo_done") and record["photo_over_limit"] == 10_000 and "photo_check" not in record
    archive._stop_patch()


async def test_a_share_gone_while_checking_marks_nothing(hass, media):
    root = storage.archive_root("photo", None)
    folder = root / camera_folder(SERIAL) / "2026-12-20" / "101500_Robin_000000000001"
    with patch.object(storage, "storage_available", return_value=False), pytest.raises(OSError):
        storage.saved_names(root, folder, ["0000000000000001"], storage.PHOTO_EXTENSIONS)


async def test_files_in_the_collection_count_as_kept(hass, media):
    root = storage.archive_root("photo", None)
    kept = root / storage.COLLECTION / camera_folder(SERIAL) / "2026-12-20" / "101500_Robin_000000000001"
    kept.mkdir(parents=True)
    (kept / "0000000000000001.jpg").write_bytes(JPEG)
    folder = root / camera_folder(SERIAL) / "2026-12-20" / "101500_Robin_000000000001"
    assert storage.saved_names(root, folder, ["0000000000000001"], storage.PHOTO_EXTENSIONS) == {"0000000000000001"}


async def test_refused_nest_links_handed_over_again_are_not_reused(hass, media):
    archive = make(hass, {"save_photos": True})
    live = event("m", story_files=["https://cdn/old.jpg"])
    archive.observe(SERIAL, [live])
    archive._refused[f"{SERIAL}:m"] = archive._events.pop(f"{SERIAL}:m")[0]
    archive.observe(SERIAL, [live])  # a poll that failed hands over the same events
    assert f"{SERIAL}:m" not in archive._events
    archive.observe(SERIAL, [event("m", story_files=["https://cdn/new.jpg"])])  # fresh ones are used
    assert f"{SERIAL}:m" in archive._events
    archive._stop_patch()


async def test_unchecked_share_keeps_its_warning_time(hass, media):
    archive = make(hass, {"save_videos": True, "video_location": "nas"})
    since = {"location": "nas", "since": "2026-12-01T00:00:00+00:00"}
    archive._data["unavailable_since"] = {"video": dict(since)}
    archive._update_issues()  # nothing was checked yet
    assert archive._data["unavailable_since"]["video"] == since
    archive._stop_patch()


async def test_folder_named_after_a_later_label_until_saved(hass, media):
    api = AsyncMock()
    api.async_get_event_picture_urls.return_value = []
    archive = make(hass, {"save_photos": True, "save_motion": True}, api)
    archive.observe(SERIAL, [event("m", species=())])
    await archive._scan()  # nothing saved yet
    archive.observe(SERIAL, [event("m", species=("Robin",), mask=32)])
    record = archive._data["records"][f"{SERIAL}:m"]
    assert "folder" not in record and "_Robin_" in archive._folder_name(SERIAL, "m", record)
    archive._stop_patch()


async def test_noting_bool_timestamps_is_refused(hass, media):
    archive = MediaArchive(hass, "entry1", {})
    records = {f"{SERIAL}:a": {"t": True, "kind": "bird"}}
    with patch.object(archive._store, "async_load", AsyncMock(return_value={"records": records})):
        await archive.async_load()
    assert archive._data["records"] == {}


async def test_label_changed_mid_download_keeps_one_folder(hass, media):
    api = AsyncMock()
    api.async_get_event_picture_urls.return_value = ["https://cdn/a.jpg"]
    archive = make(hass, {"save_photos": True, "save_motion": True}, api,
                   session=Session({"https://cdn/a.jpg": JPEG}))
    archive.observe(SERIAL, [event("m", species=())])
    original = storage.save_photo
    def relabelled(*args):
        archive._data["records"][f"{SERIAL}:m"]["label"] = "Robin"  # a poll during the download
        return original(*args)
    with patch.object(storage, "save_photo", relabelled):
        await archive._scan()
    record = archive._data["records"][f"{SERIAL}:m"]
    folder = archive._folder(SERIAL, "m", record, archive.settings["photo"])
    assert "_Robin_" not in record["folder"] and any(folder.iterdir())
    archive._stop_patch()


async def test_move_into_a_location_no_longer_chosen_is_dropped(hass, media):
    archive = MediaArchive(hass, "entry1", {"save_photos": True})
    moves = {"photo": {"from": str(storage.archive_root("photo", None)),
                       "to": str(storage.archive_root("photo", "nas")), "moved": 0, "bytes": 0}}
    with patch.object(archive._store, "async_load", AsyncMock(return_value={"records": {}, "moves": moves})):
        await archive.async_load()
    assert archive._data["moves"] == {} and archive._dirty


async def test_saved_visits_checked_even_when_offline(hass, media):
    archive = make(hass, {"save_photos": True})
    archive._coordinator.last_update_success = False
    archive.settings["photo"].limit = 10_000
    record = {"t": dt_util.utcnow().timestamp() - 60, "kind": "bird", "label": "Robin", "photo_done": True,
              "photos": ["0000000000000001"], "photo_check": True, "folder": "2026-12-20/101500_Robin_000000000001"}
    archive._data["records"][f"{SERIAL}:a"] = record
    storage.archive_root("photo", None).mkdir(parents=True)
    await archive._scan()
    assert record["photo_over_limit"] == 10_000 and "photo_check" not in record
    archive._stop_patch()


async def test_deleted_by_the_user_stays_done(hass, media):
    archive = make(hass, {"save_photos": True})
    archive.settings["photo"].limit = 10_000
    record = {"t": dt_util.utcnow().timestamp() - 60, "kind": "bird", "label": "Robin", "photo_done": True,
              "photos": ["0000000000000001"], "photo_check": True, "folder": "2026-12-20/101500_Robin_000000000001"}
    archive._data["records"][f"{SERIAL}:a"] = record
    root = storage.archive_root("photo", None)
    folder = root / camera_folder(SERIAL) / "2026-12-20" / "101500_Robin_000000000001"
    folder.mkdir(parents=True)
    (folder / "0000000000000001.jpg").write_bytes(JPEG)
    await archive.async_delete_media(["photo"], None)
    assert record["photo_done"] and "photo_check" not in record
    archive._stop_patch()


async def test_dropped_move_loses_its_notification(hass, media):
    archive = MediaArchive(hass, "entry1", {"save_photos": True})
    moves = {"photo": {"from": "/a", "to": "/elsewhere", "moved": 0, "bytes": 0}}
    with patch.object(archive._store, "async_load", AsyncMock(return_value={"records": {}, "moves": moves})):
        await archive.async_load()
    coordinator = MagicMock()
    coordinator.states = {}
    with patch.object(archive_module.persistent_notification, "async_dismiss") as dismiss, \
            patch.object(archive, "_save_later") as save_later:
        archive.async_start(coordinator)
    dismiss.assert_any_call(hass, "birdfy_connect_move_photo_entry1")
    save_later.assert_called()
    await archive.async_stop()


async def test_checks_cleared_before_a_deletion_that_stops_partway(hass, media):
    archive = make(hass, {"save_photos": True})
    record = {"t": dt_util.utcnow().timestamp() - 60, "kind": "bird", "label": "Robin", "photo_done": True,
              "photos": ["0000000000000001"], "photo_check": True, "folder": "2026-12-20/101500_Robin_000000000001"}
    other = {**record, "photo_check": True, "folder": "2026-12-21/101500_Robin_000000000002"}
    archive._data["records"] = {f"{SERIAL}:a": record, f"{SERIAL}:b": other}
    root = storage.archive_root("photo", None)
    root.mkdir(parents=True)
    only = [f"{camera_folder(SERIAL)}/2026-12-20/101500_Robin_000000000001/0000000000000001.jpg"]
    with patch.object(storage, "delete_saved", side_effect=storage.PartlyDeleted(1, 10)):
        await archive.async_delete_media(["photo"], {"photo": (str(root), only)})
    assert "photo_check" not in record and other["photo_check"]
    archive._stop_patch()


async def test_photos_already_on_disk_are_not_fetched(hass, media):
    api = AsyncMock()
    api.async_get_event_picture_urls.return_value = ["https://cdn/a.jpg"]
    session = Session({"https://cdn/a.jpg": JPEG})
    archive = make(hass, {"save_photos": True}, api, session=session)
    visit = event("a")
    archive.observe(SERIAL, [visit])
    record = archive._data["records"][f"{SERIAL}:a"]
    folder = archive._folder(SERIAL, "a", record, archive.settings["photo"])
    folder.mkdir(parents=True)
    name = hashlib.sha256(b"/a.jpg").hexdigest()[:16]
    (folder / f"{name}.jpg").write_bytes(JPEG)
    with patch.object(session, "get", wraps=session.get) as get:
        await archive._scan()
    get.assert_not_called()
    assert record["photos"] == [name]
    archive._stop_patch()


async def test_story_pages_read_one_at_a_time():
    from custom_components.birdfy_connect.api import BirdfyApi, BirdfyError
    api = BirdfyApi(AsyncMock(), "mock@example.com", "hash", "udid")
    item = {"eventTime": 1700000000000, "objects": [{"desc": "Wren"}], "eventFileList": ["https://cdn/a_0.jpg"]}
    page = {"moments": [item, {"bad": 1}], "startKey": {"id": "k1"}}
    with patch.object(api, "_async_story_get", AsyncMock(return_value=page)) as get:
        moments, following = await api.async_get_story_moments_page("s", "st", "k0")
    assert [(m.moment_id, m.labels) for m in moments] == [("1700000000000", ["Wren"])]
    assert following == '{"id":"k1"}' and get.await_args.args[1]["startKey"] == "k0"
    with patch.object(api, "_async_story_get", AsyncMock(return_value={"moments": []})):
        assert await api.async_get_story_moments_page("s", "st") == ([], None)
    with patch.object(api, "_async_story_get", AsyncMock(side_effect=BirdfyError("down"))), \
            pytest.raises(BirdfyError):
        await api.async_get_story_moments_page("s", "st")  # never skipped


def story_pages(api, pages):
    """Birdfy's pages of one story: {key: (moments, next key)}."""
    api.async_get_story_moments_page.side_effect = lambda serial, story_id, key=None: pages[key]


async def test_long_story_found_without_reading_it_all(hass, media):
    api = AsyncMock()
    now = dt_util.utcnow().timestamp()
    api.async_get_stories.return_value = [SimpleNamespace(story_id="s1", start=now - 86400 * 90, end=None)]
    newer = [BirdfyStoryMoment(f"n{i}", now - 60 * i, ["Wren"], []) for i in range(1, 4)]
    wanted = BirdfyStoryMoment("m", now - 3600, ["Wren"], ["https://cdn/m.jpg"])
    story_pages(api, {None: (newer, "k1"), "k1": ([wanted], "k2")})  # thousands more after k2
    api.async_get_event_picture_urls.side_effect = lambda serial, found: list(found.story_files)
    archive = make(hass, {"save_photos": True}, api, session=Session({"https://cdn/m.jpg": JPEG}))
    archive._data["records"][f"{SERIAL}:m"] = {"t": now - 3600, "kind": "bird", "label": "bird", "nest": True}
    await archive._scan()
    assert archive._data["records"][f"{SERIAL}:m"]["photo_done"]
    assert api.async_get_story_moments_page.await_count == 2  # one request per page, stopped when found
    archive._stop_patch()


async def test_story_pages_count_against_the_budget_and_carry_on(hass, media):
    api = AsyncMock()
    now = dt_util.utcnow().timestamp()
    api.async_get_stories.return_value = [SimpleNamespace(story_id="s1", start=now - 86400 * 90, end=None)]
    pages = {None if i == 0 else f"k{i}": ([BirdfyStoryMoment(f"x{i}", now - 60 - i, ["Wren"], [])], f"k{i + 1}")
             for i in range(30)}
    pages["k30"] = ([], None)
    story_pages(api, pages)
    archive = make(hass, {"save_photos": True}, api)
    archive._data["records"][f"{SERIAL}:m"] = {"t": now - 86400, "kind": "bird", "label": "bird", "nest": True}
    await archive._scan()
    first = api.async_get_story_moments_page.await_count
    assert first <= archive_module.LOOKUPS_PER_SCAN  # pages are requests: never more per scan
    await archive._scan()
    keys = [call.args[2] for call in api.async_get_story_moments_page.await_args_list]
    assert len(keys) == len(set(keys))  # the next scan carried on where the last one stopped
    archive._stop_patch()


async def test_story_newest_first_passed_means_not_there(hass, media):
    api = AsyncMock()
    now = dt_util.utcnow().timestamp()
    api.async_get_stories.return_value = [SimpleNamespace(story_id="s1", start=now - 86400 * 90, end=None)]
    story_pages(api, {None: ([BirdfyStoryMoment("a", now - 600, [], [])], "k1"),
                      "k1": ([BirdfyStoryMoment("b", now - 7200, [], [])], "k2")})  # more never needed
    archive = make(hass, {"save_photos": True}, api)
    record = archive._data["records"][f"{SERIAL}:m"] = {"t": now - 3600, "kind": "bird", "label": "bird", "nest": True}
    await archive._scan()
    assert record["missing"] == 1 and api.async_get_story_moments_page.await_count == 2
    archive._stop_patch()


async def test_story_out_of_order_or_repeated_is_never_a_miss(hass, media):
    api = AsyncMock()
    now = dt_util.utcnow().timestamp()
    api.async_get_stories.return_value = [SimpleNamespace(story_id="s1", start=now - 86400 * 90, end=None)]
    # Oldest first: an older page says nothing about the newer ones still to come.
    story_pages(api, {None: ([BirdfyStoryMoment("a", now - 7200, [], [])], "k1"),
                      "k1": ([BirdfyStoryMoment("b", now - 600, [], [])], "k1")})  # then the same page again
    archive = make(hass, {"save_photos": True}, api)
    record = archive._data["records"][f"{SERIAL}:m"] = {"t": now - 3600, "kind": "bird", "label": "bird", "nest": True}
    for _ in range(3):
        await archive._scan()
    assert "missing" not in record and not record.get("photo_gone")
    archive._stop_patch()


async def test_failed_story_page_not_asked_again_in_the_scan(hass, media):
    from custom_components.birdfy_connect.api import BirdfyError
    api = AsyncMock()
    now = dt_util.utcnow().timestamp()
    api.async_get_stories.return_value = [SimpleNamespace(story_id="s1", start=now - 86400 * 90, end=None)]
    api.async_get_story_moments_page.side_effect = BirdfyError("down")
    archive = make(hass, {"save_photos": True}, api)
    for name in ("a", "b", "c"):
        archive._data["records"][f"{SERIAL}:{name}"] = {"t": now - 3600, "kind": "bird", "label": "bird", "nest": True}
    await archive._scan()
    assert api.async_get_story_moments_page.await_count == 1
    assert not any(record.get("missing") for record in archive._data["records"].values())
    archive._stop_patch()


async def test_nest_box_without_a_story_uses_the_event_list(hass, media):
    api = AsyncMock()
    live = event("e1", ago=3600)  # from the event list: no story files
    api.async_get_stories.return_value = []
    api.async_get_event_page.return_value = ([live], None)
    api.async_get_event_picture_urls.return_value = ["https://cdn/e1.jpg"]
    archive = make(hass, {"save_photos": True}, api, session=Session({"https://cdn/e1.jpg": JPEG}))
    archive._coordinator.states[SERIAL] = SimpleNamespace(device=SimpleNamespace(is_nest=True))
    archive._data["records"][f"{SERIAL}:e1"] = {"t": live.timestamp, "kind": "bird", "label": "bird"}
    await archive._scan()
    record = archive._data["records"][f"{SERIAL}:e1"]
    assert record["photo_done"] and "nest" not in record and "missing" not in record
    archive._stop_patch()


async def test_photos_done_only_with_the_current_ones(hass, media):
    api = AsyncMock()
    nest = event("v1", story_files=["https://cdn/a_0.jpg", "https://cdn/a_1.jpg"])  # two photos
    api.async_get_event_picture_urls.return_value = ["https://cdn/a_0.jpg"]  # only one given
    archive = make(hass, {"save_photos": True}, api, session=Session({"https://cdn/a_0.jpg": JPEG}))
    archive.observe(SERIAL, [nest])
    record = archive._data["records"][f"{SERIAL}:v1"]
    record["photos"] = ["0123456789abcdef"]  # an earlier, different photo
    await archive._save_photos(SERIAL, nest, record, archive.settings["photo"])
    assert len(record["photos"]) == 2 and not record.get("photo_done")  # one of the two current ones
    archive._stop_patch()


async def test_photos_given_up_without_a_current_one_are_gone(hass, media):
    api = AsyncMock()
    live = event("v1")
    api.async_get_event_picture_urls.return_value = ["https://cdn/new.jpg"]
    archive = make(hass, {"save_photos": True}, api, session=Session({}))  # refused every time
    archive.observe(SERIAL, [live])
    record = archive._data["records"][f"{SERIAL}:v1"]
    record["photos"] = ["0123456789abcdef"]  # an earlier, different photo
    for _ in range(archive_module.MEDIA_GONE_ATTEMPTS):
        await archive._save_photos(SERIAL, live, record, archive.settings["photo"])
    assert record.get("photo_gone") and not record.get("photo_done")
    archive._stop_patch()


async def test_story_too_long_is_never_a_miss_and_waits(hass, media):
    api = AsyncMock()
    now = dt_util.utcnow().timestamp()
    api.async_get_stories.return_value = [SimpleNamespace(story_id="s1", start=now - 86400 * 90, end=None)]
    api.async_get_story_moments_page.side_effect = lambda serial, story_id, key=None: (
        [BirdfyStoryMoment(f"x{key}", now - 60 - int(key or 0), [], [])], str(int(key or 0) + 1))
    archive = make(hass, {"save_photos": True}, api)
    record = archive._data["records"][f"{SERIAL}:m"] = {"t": now - 86400, "kind": "bird", "label": "bird", "nest": True}
    with patch.object(archive_module, "STORY_READ_PAGES", 3):
        await archive._scan()
    assert "missing" not in record and record["photo_retries"] == 1  # waits before the next try
    archive._stop_patch()


async def test_story_page_keys_going_round_stop_at_once(hass, media):
    api = AsyncMock()
    now = dt_util.utcnow().timestamp()
    api.async_get_stories.return_value = [SimpleNamespace(story_id="s1", start=now - 86400 * 90, end=None)]
    story_pages(api, {None: ([BirdfyStoryMoment("a", now - 60, [], [])], "k1"),
                      "k1": ([BirdfyStoryMoment("b", now - 70, [], [])], "k2"),
                      "k2": ([BirdfyStoryMoment("c", now - 80, [], [])], "k1")})
    archive = make(hass, {"save_photos": True}, api)
    record = archive._data["records"][f"{SERIAL}:m"] = {"t": now - 86400, "kind": "bird", "label": "bird", "nest": True}
    await archive._scan()
    assert api.async_get_story_moments_page.await_count == 3 and "missing" not in record
    archive._stop_patch()


async def test_old_story_page_read_again_by_itself(hass, media):
    api = AsyncMock()
    now = dt_util.utcnow().timestamp()
    api.async_get_stories.return_value = [SimpleNamespace(story_id="s1", start=now - 86400 * 90, end=None)]
    wanted = BirdfyStoryMoment("m", now - 86400 * 2, ["Wren"], ["https://cdn/m.jpg"])
    story_pages(api, {"k40": ([wanted], "k41")})
    api.async_get_event_picture_urls.side_effect = lambda serial, found: list(found.story_files)
    archive = make(hass, {"save_photos": True}, api, session=Session({"https://cdn/m.jpg": JPEG}))
    read = archive_module._StoryRead(archive_module.time.monotonic() - 1800, key="k41")
    read.moments["m"] = (archive_module.BirdfyEvent.from_story(wanted), archive_module.time.monotonic() - 1800, "k40")
    archive._moments[(SERIAL, "s1")] = read  # found half an hour ago, 40 pages in
    archive._data["records"][f"{SERIAL}:m"] = {"t": wanted.timestamp, "kind": "bird", "label": "bird", "nest": True}
    await archive._scan()
    assert [call.args[2] for call in api.async_get_story_moments_page.await_args_list] == ["k40"]
    assert archive._data["records"][f"{SERIAL}:m"]["photo_done"]
    archive._stop_patch()


async def test_refused_deep_story_link_reads_only_its_page_again(hass, media):
    api = AsyncMock()
    now = dt_util.utcnow().timestamp()
    api.async_get_stories.return_value = [SimpleNamespace(story_id="s1", start=now - 86400 * 90, end=None)]
    wanted = BirdfyStoryMoment("m", now - 86400 * 2, ["Wren"], ["https://cdn/m.jpg"])
    story_pages(api, {"k40": ([wanted], "k41")})
    api.async_get_event_picture_urls.side_effect = lambda serial, found: list(found.story_files)
    answers = iter([Response(status=404), Response(JPEG)])
    archive = make(hass, {"save_photos": True}, api, session=Session({"https://cdn/m.jpg": lambda: next(answers)}))
    read = archive_module._StoryRead(archive_module.time.monotonic() - 1800, key="k41")
    read.moments["m"] = (archive_module.BirdfyEvent.from_story(wanted), archive_module.time.monotonic() - 1800, "k40")
    archive._moments[(SERIAL, "s1")] = read  # found 40 pages in
    record = archive._data["records"][f"{SERIAL}:m"] = {"t": wanted.timestamp, "kind": "bird", "label": "bird", "nest": True}
    await archive._scan()  # refused
    assert record.get("photo_refused") and archive._moments[(SERIAL, "s1")] is read
    with patch.object(archive_module.dt_util, "utcnow", return_value=dt_util.utcnow() + timedelta(minutes=30)):
        await archive._scan()
    assert [call.args[2] for call in api.async_get_story_moments_page.await_args_list] == ["k40", "k40"]
    assert record["photo_done"]
    archive._stop_patch()


@pytest.mark.parametrize("local", [(2026, 12, 20, 10, 0), (2026, 3, 29, 23, 30)])  # the second: summer time began
async def test_clock_ahead_never_deletes_by_age_early(hass, media, local):
    zone = dt_util.get_time_zone("Europe/Budapest")
    previous = dt_util.get_default_time_zone()
    dt_util.set_default_time_zone(zone)
    try:
        here = datetime(*local, tzinfo=zone)
        utc = dt_util.as_utc(here)
        with patch.object(archive_module.dt_util, "utcnow", return_value=utc):
            archive = make(hass, {"save_photos": True, "photo_days": 7})
            archive._server_skew, archive._server_checked = timedelta(hours=23), utc
            seen = []
            with patch.object(archive, "_scan_kind", AsyncMock(side_effect=lambda settings, cutoff: seen.append(cutoff))), \
                    patch.object(archive, "_check_server_time", AsyncMock()):
                await archive._scan()
            assert archive._clock_ok()  # within the tolerance
        birdfy_day = dt_util.as_local(utc - timedelta(hours=23)).date()  # Birdfy's date at that moment
        assert birdfy_day == here.date() - timedelta(days=1)
        assert seen == [(birdfy_day - timedelta(days=6)).isoformat()]
        archive._stop_patch()
    finally:
        dt_util.set_default_time_zone(previous)


async def test_limits_and_deleting_leave_another_accounts_files(hass, media):
    root = storage.archive_root("photo", None)
    other_folder = root / camera_folder("SOMEONE-ELSES") / "2020-01-01" / "101500_Robin_000000000002"
    other_folder.mkdir(parents=True)
    (other_folder / "0000000000000002.jpg").write_bytes(JPEG)
    mine_folder = root / camera_folder(SERIAL) / "2020-01-01" / "101500_Robin_000000000001"
    mine_folder.mkdir(parents=True)
    (mine_folder / "0000000000000001.jpg").write_bytes(JPEG)
    archive = make(hass, {"save_photos": True, "photo_days": 7})
    assert await archive.async_own_cameras() == {camera_folder(SERIAL)}  # its camera now
    await archive._scan()  # both are far past the 7 days
    assert not (mine_folder / "0000000000000001.jpg").exists()
    assert (other_folder / "0000000000000002.jpg").exists()
    results = await archive.async_delete_media(["photo"], None)
    assert results["photo"]["count"] == 0 and (other_folder / "0000000000000002.jpg").exists()
    archive._stop_patch()


async def test_cameras_saved_for_stay_its_own(hass, media):
    api = AsyncMock()
    api.async_get_event_picture_urls.return_value = ["https://cdn/a.jpg"]
    archive = make(hass, {"save_photos": True}, api, session=Session({"https://cdn/a.jpg": JPEG}))
    archive.observe(SERIAL, [event("a")])
    await archive._scan()
    assert list(archive._data["cameras"]) == [camera_folder(SERIAL)]
    archive._coordinator.states.clear()  # the camera left the account later
    assert await archive.async_own_cameras() == {camera_folder(SERIAL)}  # its files are still this account's
    await archive._store.async_save(
        {"records": {}, "cameras": {camera_folder(SERIAL): 5.0, "../etc": 1.0, "0123456789": "x"}})
    await archive.async_load()
    assert archive._data["cameras"] == {camera_folder(SERIAL): 5.0}
    assert await archive_module.async_camera_claims(hass, archive.entry_id) == {camera_folder(SERIAL): 5.0}
    archive._stop_patch()


async def test_camera_that_moved_to_another_account_goes_with_it(hass, media):
    from pytest_homeassistant_custom_component.common import MockConfigEntry
    folder = camera_folder(SERIAL)
    archive = make(hass, {"save_photos": True})
    archive._data["cameras"] = {folder: 100.0}
    archive._coordinator.states.clear()  # gone from this account...
    other = MockConfigEntry(domain=archive_module.DOMAIN, unique_id="other")
    other.add_to_hass(hass)
    other.runtime_data = SimpleNamespace(states={SERIAL: object()})  # ...and now in another one
    assert folder not in await archive.async_own_cameras()
    other_store = archive_module.Store(hass, 1, archive_module._store_key(other.entry_id))
    other.runtime_data = None  # that account not running, but it began saving for the camera later
    await other_store.async_save({"cameras": {folder: 200.0}})
    assert folder not in await archive.async_own_cameras()
    # ...and keeps it even when that camera leaves it too (newest claim wins), loaded or not
    other_archive = MediaArchive(hass, other.entry_id, {"save_photos": True})
    other_archive._data["cameras"] = {folder: 200.0}
    other.runtime_data = SimpleNamespace(states={}, archive=other_archive)
    assert folder not in await archive.async_own_cameras()
    assert await other_archive.async_own_cameras() == {folder}
    other.runtime_data = None
    with patch.object(archive_module, "async_camera_claims", AsyncMock(side_effect=OSError)):
        assert await archive.async_own_cameras() == frozenset()  # can't tell: left alone
    await other_store.async_save({"cameras": {folder: 50.0}})  # claimed before this one
    assert await archive.async_own_cameras() == {folder}
    archive._stop_patch()


async def test_download_of_a_camera_handed_over_meanwhile_is_not_kept(hass, media):
    api = AsyncMock()
    api.async_get_event_picture_urls.return_value = ["https://cdn/a.jpg"]
    api.async_get_event_video_urls.return_value = ["https://cdn/main_0.mp4?x"]
    session = Session({"https://cdn/a.jpg": JPEG, "https://cdn/main_0.mp4?x": CLIP})
    archive = make(hass, {"save_photos": True, "save_videos": True}, api, session=session)
    archive.observe(SERIAL, [event("a")])
    # this account's when the download began, another account's by the time it's written
    owned = AsyncMock(side_effect=lambda: frozenset() if session.requests else frozenset({camera_folder(SERIAL)}))
    with patch.object(archive, "async_own_cameras", owned):
        await archive._scan()
    assert session.requests
    assert saved_files(storage.archive_root("photo", None)) == []
    assert saved_files(storage.archive_root("video", None)) == []
    record = archive._data["records"][f"{SERIAL}:a"]
    assert not record.get("photo_done") and not record.get("video_done")
    archive._stop_patch()


async def test_second_clip_skipped_after_a_handover(hass, media):
    api = AsyncMock()
    api.async_get_event_video_urls.return_value = ["https://cdn/main_0.mp4?x", "https://cdn/second_1.mp4?x"]
    session = Session({"https://cdn/main_0.mp4?x": CLIP, "https://cdn/second_1.mp4?x": CLIP})
    archive = make(hass, {"save_videos": True}, api, session=session)
    archive.observe(SERIAL, [event("a")])
    owned = AsyncMock(side_effect=lambda: frozenset() if session.requests else frozenset({camera_folder(SERIAL)}))
    with patch.object(archive, "async_own_cameras", owned):
        await archive._scan()
    assert len(session.requests) == 1  # the second clip was never asked for
    assert saved_files(storage.archive_root("video", None)) == []
    archive._stop_patch()


async def test_camera_that_left_is_never_claimed(hass, media):
    api = AsyncMock()
    api.async_get_event_picture_urls.return_value = ["https://cdn/a.jpg"]
    session = Session({"https://cdn/a.jpg": JPEG})
    archive = make(hass, {"save_photos": True}, api, session=session)
    archive.observe(SERIAL, [event("a")])
    states = dict(archive._coordinator.states)

    async def leaves(serial, event):
        archive._coordinator.states.clear()  # handed over while asking Birdfy for the links
        return ["https://cdn/a.jpg"]

    api.async_get_event_picture_urls.side_effect = leaves
    with patch.object(archive, "_candidates", return_value=[(f"{SERIAL}:a", archive._data["records"][f"{SERIAL}:a"])]):
        await archive._scan()
    assert archive._data["cameras"] == {} and not session.requests
    archive._coordinator.states.update(states)
    archive._stop_patch()


async def test_camera_back_in_an_account_is_claimed_again(hass, media):
    from pytest_homeassistant_custom_component.common import MockConfigEntry
    folder = camera_folder(SERIAL)
    api = AsyncMock()
    api.async_get_event_picture_urls.return_value = ["https://cdn/a.jpg"]
    archive = make(hass, {"save_photos": True}, api, session=Session({"https://cdn/a.jpg": JPEG}))
    archive._data["cameras"] = {folder: 100.0}
    other = MockConfigEntry(domain=archive_module.DOMAIN, unique_id="other")
    other.add_to_hass(hass)
    await archive_module.Store(hass, 1, archive_module._store_key(other.entry_id)).async_save(
        {"cameras": {folder: 9e12}})  # the other account had it after this one
    archive.observe(SERIAL, [event("a")])
    await archive._scan()
    assert archive._data["cameras"][folder] > 9e12  # this account's again, so it keeps it once the camera leaves
    archive._stop_patch()


async def test_camera_stored_before_its_first_file(hass, media):
    api = AsyncMock()
    api.async_get_event_picture_urls.return_value = ["https://cdn/a.jpg"]
    session = Session({"https://cdn/a.jpg": JPEG})
    archive = make(hass, {"save_photos": True}, api, session=session)
    archive.observe(SERIAL, [event("a")])
    stored = []
    with patch.object(archive._store, "async_save",
                      AsyncMock(side_effect=lambda data: stored.append((list(data["cameras"]), len(session.requests))))):
        await archive._scan()
    assert stored and stored[0] == ([camera_folder(SERIAL)], 0)  # written before anything was downloaded
    archive._stop_patch()


async def test_camera_not_stored_means_no_download(hass, media):
    api = AsyncMock()
    api.async_get_event_picture_urls.return_value = ["https://cdn/a.jpg"]
    session = Session({"https://cdn/a.jpg": JPEG})
    archive = make(hass, {"save_photos": True}, api, session=session)
    archive.observe(SERIAL, [event("a")])
    with patch.object(archive._store, "async_save", AsyncMock(side_effect=OSError)):
        await archive._scan()
    assert not session.requests and archive._data["cameras"] == {}  # tried again next time
    await archive._scan()
    assert session.requests and list(archive._data["cameras"]) == [camera_folder(SERIAL)]
    archive._stop_patch()


async def test_story_reads_kept_while_used_and_bounded(hass, media):
    archive = make(hass, {"save_photos": True})
    now = archive_module.time.monotonic()
    archive._moments[(SERIAL, "busy")] = archive_module._StoryRead(now - 7200, used=now - 60)  # long, still read
    archive._moments[(SERIAL, "idle")] = archive_module._StoryRead(now - 7200, used=now - 3700)
    for index in range(archive_module.STORY_READS_KEPT + 5):
        archive._moments[(SERIAL, f"s{index}")] = archive_module._StoryRead(now - 100 + index)
    archive._drop_old_stories()
    assert (SERIAL, "busy") in archive._moments and (SERIAL, "idle") not in archive._moments
    assert len(archive._moments) == archive_module.STORY_READS_KEPT and (SERIAL, "s0") not in archive._moments
    archive._stop_patch()


async def test_nest_visit_between_seasons_uses_the_event_list(hass, media):
    api = AsyncMock()
    live = event("e1", ago=86400)
    now = dt_util.utcnow().timestamp()
    api.async_get_stories.return_value = [SimpleNamespace(story_id="old", start=now - 86400 * 200, end=now - 86400 * 100)]
    api.async_get_event_page.return_value = ([live], None)
    api.async_get_event_picture_urls.return_value = ["https://cdn/e1.jpg"]
    archive = make(hass, {"save_photos": True}, api, session=Session({"https://cdn/e1.jpg": JPEG}))
    archive._coordinator.states[SERIAL] = SimpleNamespace(device=SimpleNamespace(is_nest=True))
    archive._data["records"][f"{SERIAL}:e1"] = {"t": live.timestamp, "kind": "bird", "label": "bird"}
    await archive._scan()
    assert archive._data["records"][f"{SERIAL}:e1"]["photo_done"]
    api.async_get_story_moments_page.assert_not_called()
    archive._stop_patch()


async def test_nest_visit_not_in_its_story_tried_in_the_event_list(hass, media):
    api = AsyncMock()
    live = event("e1", ago=86400)
    now = dt_util.utcnow().timestamp()
    api.async_get_stories.return_value = [SimpleNamespace(story_id="s1", start=now - 86400 * 9, end=None)]
    api.async_get_story_moments_page.return_value = ([], None)  # the story doesn't have it
    api.async_get_event_page.return_value = ([live], None)
    api.async_get_event_picture_urls.return_value = ["https://cdn/e1.jpg"]
    archive = make(hass, {"save_photos": True}, api, session=Session({"https://cdn/e1.jpg": JPEG}))
    archive._coordinator.states[SERIAL] = SimpleNamespace(device=SimpleNamespace(is_nest=True))
    archive._data["records"][f"{SERIAL}:e1"] = {"t": live.timestamp, "kind": "bird", "label": "bird"}
    await archive._scan()
    record = archive._data["records"][f"{SERIAL}:e1"]
    assert record["photo_done"] and "missing" not in record
    archive._stop_patch()


async def test_busy_minute_read_page_by_page(hass, media):
    api = AsyncMock()
    wanted = event("w", ago=3600)
    crowd = [event(f"c{i}", ago=3600 + i / 1000, species=()) for i in range(100)]
    api.async_get_event_page.side_effect = (
        lambda serial, **kw: (crowd, "c1") if kw.get("cursor") is None else ([wanted], None))
    api.async_get_event_picture_urls.return_value = ["https://cdn/w.jpg"]
    archive = make(hass, {"save_photos": True}, api, session=Session({"https://cdn/w.jpg": JPEG}))
    archive._data["records"][f"{SERIAL}:w"] = {"t": wanted.timestamp, "kind": "bird", "label": "bird"}
    await archive._scan()
    assert archive._data["records"][f"{SERIAL}:w"]["photo_done"] and api.async_get_event_page.await_count == 2
    archive._stop_patch()


async def test_busy_minute_without_cursors_steps_back(hass, media):
    api = AsyncMock()
    wanted = event("w", ago=3600 + 30)
    crowd = [event(f"c{i}", ago=3600 - i / 10, species=()) for i in range(100)]
    oldest = int(min(e.timestamp for e in crowd) * 1000)
    api.async_get_event_page.side_effect = (
        lambda serial, **kw: (crowd, None) if kw["end_ms"] > oldest else ([wanted], None))
    api.async_get_event_picture_urls.return_value = ["https://cdn/w.jpg"]
    archive = make(hass, {"save_photos": True}, api, session=Session({"https://cdn/w.jpg": JPEG}))
    record = archive._data["records"][f"{SERIAL}:w"] = {"t": wanted.timestamp, "kind": "bird", "label": "bird"}
    await archive._scan()
    assert record["photo_done"] and "missing" not in record
    archive._stop_patch()


async def test_failed_story_list_not_asked_again_in_the_scan(hass, media):
    from custom_components.birdfy_connect.api import BirdfyError
    api = AsyncMock()
    api.async_get_stories.side_effect = BirdfyError("down")
    archive = make(hass, {"save_photos": True}, api)
    archive._coordinator.states[SERIAL] = SimpleNamespace(device=SimpleNamespace(is_nest=True))
    for name in ("a", "b", "c"):
        archive._data["records"][f"{SERIAL}:{name}"] = {"t": dt_util.utcnow().timestamp() - 3600, "kind": "bird"}
    await archive._scan()
    assert api.async_get_stories.await_count == 1
    archive._stop_patch()


async def test_story_read_kept_when_no_page_can_be_asked_for(hass, media):
    archive = make(hass, {"save_photos": True})
    read = archive._moments[(SERIAL, "s1")] = archive_module._StoryRead(archive_module.time.monotonic() - 900)
    archive._lookups = archive_module.LOOKUPS_PER_SCAN
    assert await archive._read_story(SERIAL, "s1", archive_module.time.monotonic(), "m", 0.0) is None
    assert archive._moments[(SERIAL, "s1")] is read
    archive._stop_patch()


def test_v019_nest_labels_are_not_species():
    assert archive_module._species(["nest"]) == [] and archive_module._species(["Great Tit", "nest", "none"]) == ["Great Tit"]


async def test_move_with_unsafe_places_loses_its_notification(hass, media):
    archive = make(hass, {"save_photos": True})
    archive._data["moves"] = {"photo": {"from": "/etc", "to": str(archive.settings["photo"].root), "moved": 0, "bytes": 0}}
    with patch.object(archive_module.persistent_notification, "async_dismiss") as dismiss:
        await archive._continue_moves()
    dismiss.assert_any_call(hass, f"birdfy_connect_move_photo_{archive.entry_id}")
    assert "photo" not in archive._data["moves"]
    archive._stop_patch()


async def test_new_nest_recording_too_new_by_birdfys_clock(hass, media):
    api = AsyncMock()
    skew = timedelta(minutes=5)  # this clock is five minutes ahead of Birdfy's
    birdfy_now = (dt_util.utcnow() - skew).timestamp()
    api.async_get_stories.return_value = [SimpleNamespace(story_id="s1", start=birdfy_now - 7200, end=None)]
    api.async_get_story_moments_page.return_value = ([], None)
    archive = make(hass, {"save_photos": True}, api)
    archive._data["records"][f"{SERIAL}:new"] = {"t": birdfy_now - 30, "kind": "bird", "label": "bird", "nest": True}

    async def confirmed():
        archive._server_skew, archive._server_checked = skew, dt_util.utcnow()

    with patch.object(archive, "_check_server_time", confirmed):
        for _ in range(2):
            await archive._scan()
    record = archive._data["records"][f"{SERIAL}:new"]
    assert "missing" not in record  # 30 s old by Birdfy's clock: not listed yet is not missing
    archive._stop_patch()


def test_finish_move_retries_when_the_copy_is_gone(media, tmp_path_factory):
    source, dest = storage.archive_root("photo", None), storage.archive_root("photo", "nas")
    relative = Path(camera_folder(SERIAL)) / "2026-12-20" / "101500_Robin_000000000001" / "0000000000000001.jpg"
    (source / relative).parent.mkdir(parents=True)
    (source / relative).write_bytes(JPEG)
    (dest / relative).parent.mkdir(parents=True)
    gone = dest / relative.parent / "0000000000000001.jpg.tmp"
    with patch.object(storage, "roots_ok", return_value=True), patch.object(storage, "storage_available", return_value=True):
        assert storage.finish_move(source, dest, relative, gone, len(JPEG), None) == ("retry", 0)
    assert (source / relative).exists()


def test_paths_are_paths():
    assert isinstance(storage.MEDIA, Path)


async def test_idle_scans_do_not_read_the_whole_archive(hass, media):
    api = AsyncMock()
    api.async_get_event_picture_urls.side_effect = lambda serial, visit: [f"https://cdn/{visit.alarm_id}.jpg"]
    archive = make(hass, {"save_photos": True}, api, session=Session({f"https://cdn/{one}.jpg": JPEG for one in "ab"}))
    with patch.object(storage, "prune_media", wraps=storage.prune_media) as walk:
        archive.observe(SERIAL, [event("a")])
        await archive._scan()
        assert walk.call_count == 2 and archive.status["photo"].count == 1  # before and after saving
        for _ in range(3):
            await archive._scan()
        assert walk.call_count == 2 and archive.status["photo"].free
        archive.observe(SERIAL, [event("b")])  # a new visit: once, after saving it
        await archive._scan()
        assert walk.call_count == 3 and archive.status["photo"].count == 2

        # A new day, and now and then without a reason (files deleted by hand, say).
        with patch.object(archive_module.ArchiveSettings, "cutoff", return_value="2020-01-01"):
            await archive._scan()
            await archive._scan()
        assert walk.call_count == 4
        await archive._scan()
        with patch.object(archive_module, "IDLE_PRUNE_SECONDS", 0):
            await archive._scan()
        assert walk.call_count == 6

        # And once the storage is back.
        with patch.object(storage, "storage_available", return_value=False):
            await archive._scan()
        assert walk.call_count == 6
        await archive._scan()
        assert walk.call_count == 7


async def test_expired_files_go_on_a_quiet_day(hass, media):
    api = AsyncMock()
    api.async_get_event_picture_urls.return_value = ["https://cdn/a.jpg"]
    archive = make(hass, {"save_photos": True}, api, session=Session({"https://cdn/a.jpg": JPEG}))
    archive.observe(SERIAL, [event("a")])
    await archive._scan()
    await archive._scan()
    root = storage.archive_root("photo", None)
    assert len(saved_files(root)) == 1
    tomorrow = (dt_util.now().date() + timedelta(days=1)).isoformat()
    with patch.object(archive_module.ArchiveSettings, "cutoff", return_value=tomorrow):
        await archive._scan()
    assert saved_files(root) == []
