"""The gallery card: its list of saved files and filters, and the Collection."""

import os
from unittest.mock import AsyncMock, patch

import pytest

from homeassistant.const import CONF_EMAIL
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.birdfy_connect import archive_storage as storage
from custom_components.birdfy_connect.archive import ArchiveBusy, camera_folder
from custom_components.birdfy_connect.const import CONF_PASSWORD_HASH, CONF_UDID, DOMAIN
from custom_components.birdfy_connect.gallery import (
    MOTION, UNIDENTIFIED, Source, Visit, build_index, visit_from_folder,
)

from .test_archive import JPEG, SERIAL, make
from .test_init import api_patch

CAM = camera_folder(SERIAL)


@pytest.fixture
def media(tmp_path):
    with patch.object(storage, "MEDIA", tmp_path):
        yield tmp_path


def put(root, relative, data=JPEG, collected=False):
    """A saved file, at "<camera>/<day>/<visit>/<file>" (in the Collection if collected)."""
    path = (root / storage.COLLECTION if collected else root) / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def visit_path(day, time, label, number, name="0000000000000001.jpg", camera=CAM):
    return f"{camera}/{day}/{time}_{label}_{number:012x}/{name}"


# Storage ----------------------------------------------------------------------------------


def test_collect_moves_in_and_out(media):
    root = storage.archive_root("photo", None)
    relative = visit_path("2026-12-01", "101500", "Robin", 1)
    put(root, relative)
    assert storage.collected(root, relative) is False
    storage.collect(root, relative, True)
    assert storage.collected(root, relative) is True
    assert not (root / relative).exists() and not (root / CAM).exists()  # left empty: tidied
    with pytest.raises(FileNotFoundError):
        storage.collect(root, relative, True)  # already in
    put(root, relative)  # the same file downloaded again meanwhile
    with pytest.raises(FileExistsError):
        storage.collect(root, relative, False)
    (root / relative).unlink()
    storage.collect(root, relative, False)
    assert storage.collected(root, relative) is False
    assert not (root / storage.COLLECTION / CAM).exists()
    (root / relative).unlink()
    with pytest.raises(FileNotFoundError):
        storage.collected(root, relative)


def test_collection_through_a_link_is_refused(media, tmp_path_factory):
    root = storage.archive_root("photo", None)
    relative = visit_path("2026-12-01", "101500", "Robin", 1)
    put(root, relative)
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    root.joinpath(storage.COLLECTION).symlink_to(elsewhere, target_is_directory=True)
    with pytest.raises(ValueError):
        storage.collect(root, relative, True)
    assert not any(elsewhere.iterdir())
    with pytest.raises(ValueError):
        storage.collected(root, relative)


def test_past_limit_by_age_and_space(media):
    root = storage.archive_root("photo", None)
    old = visit_path("2026-11-01", "101500", "Robin", 1)
    newer = visit_path("2026-12-02", "101500", "Robin", 2)
    newest = visit_path("2026-12-03", "101500", "Robin", 3)
    put(root, old, b"x" * 1000, collected=True)
    put(root, newer, b"x" * 1000)
    put(root, newest, b"x" * 1000)
    assert storage.past_limit(root, storage.PHOTO_EXTENSIONS, old, "2026-11-20", 0) == "age"
    assert storage.past_limit(root, storage.PHOTO_EXTENSIONS, old, None, 0) is None
    assert storage.past_limit(root, storage.PHOTO_EXTENSIONS, old, None, 2500) == "space"  # the oldest goes
    assert storage.past_limit(root, storage.PHOTO_EXTENSIONS, old, None, 3000) is None
    with pytest.raises(FileNotFoundError):
        storage.past_limit(root, storage.PHOTO_EXTENSIONS, newer, None, 0)  # not in the Collection
    # Another account's camera in the same location doesn't count against this one's limit.
    put(root, visit_path("2026-12-04", "101500", "Robin", 4, camera="ffffffffff"), b"x" * 5000)
    assert storage.past_limit(root, storage.PHOTO_EXTENSIONS, old, None, 3000, cameras={CAM}) is None


def test_gallery_files_oldest_first_with_the_collection(media):
    root = storage.archive_root("photo", None)
    assert storage.gallery_files(root, storage.PHOTO_EXTENSIONS) == []  # nothing saved yet
    first = visit_path("2026-12-01", "080000", "Robin", 1)
    second = visit_path("2026-12-01", "090000", "Wren", 2)
    third = visit_path("2026-12-02", "070000", "Robin", 3)
    put(root, first)
    put(root, second, collected=True)
    put(root, third)
    put(root, f"{CAM}/2026-12-02/070000_Robin_{3:012x}/notours.jpg")  # not a name the archive writes
    assert storage.gallery_files(root, storage.PHOTO_EXTENSIONS) == [(first, False), (second, True), (third, False)]
    assert storage.gallery_files(root, storage.PHOTO_EXTENSIONS, collection_only=True) == [(second, True)]
    assert storage.gallery_files(root, storage.PHOTO_EXTENSIONS, cameras={"ffffffffff"}) == []


def test_poster_is_a_photo_of_the_visit(media):
    photos = storage.archive_root("photo", None)
    visit = f"{CAM}/2026-12-01/080000_Robin_{1:012x}"
    assert storage.poster(photos, visit, {"0000000000000002"}) is None
    put(photos, f"{visit}/0000000000000002.jpg", collected=True)
    put(photos, f"{visit}/0000000000000009.jpg")
    assert storage.poster(photos, visit, {"0000000000000002"}) == f"{storage.COLLECTION}/{visit}/0000000000000002.jpg"
    assert storage.poster(photos, visit, {"0000000000000009", "0000000000000002"}) == f"{visit}/0000000000000009.jpg"
    assert storage.media_path(photos) == "birdfy/photos"
    assert storage.media_path(storage.archive_root("video", "Nas")) == "Nas/birdfy/videos"


# The index --------------------------------------------------------------------------------


def test_visit_named_from_its_folder():
    assert visit_from_folder("101500_motion_000000000001") == Visit("motion", ())
    assert visit_from_folder("101500_animal_squirrel_000000000001") == Visit("animal", ("Squirrel",))
    assert visit_from_folder("101500_animal_000000000001") == Visit("animal", ())
    assert visit_from_folder("101500_bird_000000000001") == Visit("bird", ())
    assert visit_from_folder("101500_House_Sparrow_000000000001") == Visit("bird", ("House Sparrow",))


def _source(root, files, visits=None, cameras=None):
    return Source(root=root, photo_root=storage.archive_root("photo", None), files=files,
                  visits=visits or {}, cameras=cameras or {CAM: SERIAL})


def test_index_filters_pages_and_choices(media):
    root = storage.archive_root("photo", None)
    files = [
        (visit_path("2026-11-30", "080000", "Robin", 1), False),
        (visit_path("2026-12-01", "080000", "bird", 2), False),
        (visit_path("2026-12-01", "090000", "motion", 3), True),
        (visit_path("2026-12-02", "070000", "animal_squirrel", 4), False),
        (visit_path("2026-12-02", "071500", "Wren", 5), False),
        (visit_path("2026-12-02", "071500", "Robin", 6, camera="ffffffffff"), False),  # nobody's camera here
    ]
    # Species from the archive's records (translated) win over the folder's label.
    visits = {files[4][0].rsplit("/", 1)[0]: Visit("bird", ("Ökörszem",))}
    every = build_index([_source(root, files, visits)], video=False)
    assert every["total"] == 5
    assert [item["file"] for item in every["items"]] == [files[4][0], files[3][0], files[2][0], files[1][0], files[0][0]]
    first = every["items"][0]
    assert first["names"] == ["Ökörszem"] and first["time"] == "07:15" and first["serial"] == SERIAL
    assert first["media_content_id"] == "media-source://media_source/local/birdfy/photos/" + files[4][0]
    motion = every["items"][2]
    assert motion["kind"] == "motion" and motion["collected"]
    assert motion["media_content_id"].endswith(f"/birdfy/photos/{storage.COLLECTION}/{files[2][0]}")
    assert every["months"] == ["2026-12", "2026-11"]
    assert every["species"] == ["Ökörszem", "Robin"] and every["animals"] == ["Squirrel"]
    assert every["motion"] and every["unidentified"] and every["serials"] == [SERIAL]

    december = build_index([_source(root, files, visits)], video=False, month="2026-12")
    assert december["total"] == 4 and december["dates"] == ["2026-12-02", "2026-12-01"]
    assert december["species"] == ["Ökörszem"]  # choices follow the month
    assert build_index([_source(root, files, visits)], video=False, species=MOTION)["total"] == 1
    assert build_index([_source(root, files, visits)], video=False, species=UNIDENTIFIED)["total"] == 1
    assert build_index([_source(root, files, visits)], video=False, species="Squirrel")["total"] == 1
    hidden = build_index([_source(root, files, visits)], video=False, motion=False, animals=False)
    assert hidden["total"] == 3 and not hidden["motion"] and hidden["animals"] == []
    page = build_index([_source(root, files, visits)], video=False, offset=4, limit=2)
    assert page["total"] == 5 and [item["file"] for item in page["items"]] == [files[0][0]]
    assert build_index([_source(root, files, visits)], video=False, serial="OTHER")["total"] == 0


def test_index_joins_accounts_and_finds_posters(media):
    videos = storage.archive_root("video", None)
    photos = storage.archive_root("photo", None)
    other = camera_folder("CAM2")
    mine = visit_path("2026-12-01", "080000", "Robin", 1, "000000000000000a.mp4")
    theirs = visit_path("2026-12-01", "090000", "Wren", 2, "000000000000000b.mp4", camera=other)
    put(photos, mine.rsplit("/", 1)[0] + "/0000000000000001.jpg")
    visits = {mine.rsplit("/", 1)[0]: Visit("bird", ("Robin",), ("0000000000000001",))}
    result = build_index([
        _source(videos, [(mine, False)], visits),
        Source(root=storage.archive_root("video", "Nas"), photo_root=photos, files=[(theirs, False)],
               visits={}, cameras={other: "CAM2"}),
    ], video=True)
    assert [item["serial"] for item in result["items"]] == ["CAM2", SERIAL]
    assert result["items"][0]["media_content_id"].endswith(f"/Nas/birdfy/videos/{theirs}")
    assert "poster_media_content_id" not in result["items"][0]
    assert result["items"][1]["poster_media_content_id"] == (
        "media-source://media_source/local/birdfy/photos/" + mine.rsplit("/", 1)[0] + "/0000000000000001.jpg")


# The archive ------------------------------------------------------------------------------


async def test_collection_saves_and_takes_out(hass, media):
    archive = make(hass, {"save_photos": True, "photo_days": 0})
    root = storage.archive_root("photo", None)
    relative = visit_path("2026-12-01", "101500", "Robin", 1)
    put(root, relative)
    changes = archive._changes
    photos = "media-source://media_source/local/birdfy/photos/"
    assert await archive.async_collection("photo", relative, True) == {
        "collected": True, "deleted": False, "waiting_for_clock": False,
        "media_content_id": f"{photos}{storage.COLLECTION}/{relative}"}
    assert (root / storage.COLLECTION / relative).exists() and archive._changes > changes
    assert await archive.async_collection("photo", relative, True) == {  # already there: nothing to do
        "collected": True, "deleted": False, "media_content_id": f"{photos}{storage.COLLECTION}/{relative}"}
    assert await archive.async_collection("photo", relative, False) == {
        "collected": False, "deleted": False, "waiting_for_clock": False, "media_content_id": photos + relative}
    assert (root / relative).exists()
    with pytest.raises(ValueError):
        await archive.async_collection("photo", "../" + relative, True)
    with pytest.raises(ValueError):
        await archive.async_collection("photo", visit_path("2026-12-01", "101500", "Robin", 1, camera="ffffffffff"), True)
    with pytest.raises(FileNotFoundError):
        await archive.async_collection("photo", visit_path("2026-12-01", "101500", "Robin", 9), True)
    archive._stop_patch()


async def test_taking_out_past_the_limit_asks_first(hass, media):
    archive = make(hass, {"save_photos": True, "photo_days": 0})
    archive.settings["photo"].limit = 1500
    root = storage.archive_root("photo", None)
    old = visit_path("2026-12-01", "101500", "Robin", 1)
    put(root, old, b"x" * 1000, collected=True)
    put(root, visit_path("2026-12-02", "101500", "Robin", 2), b"x" * 1000)
    answer = await archive.async_collection("photo", old, False)
    assert answer["confirm"] == "space" and answer["collected"] and answer["limit_gb"] == 0.0
    assert (root / storage.COLLECTION / old).exists()  # nothing changed
    answer = await archive.async_collection("photo", old, False, confirm=True)
    assert answer == {"collected": False, "deleted": True, "waiting_for_clock": False}
    assert not (root / old).exists() and not (root / storage.COLLECTION / old).exists()
    archive._stop_patch()


async def test_failed_deletion_after_taking_out_is_reported(hass, media):
    archive = make(hass, {"save_photos": True, "photo_days": 7})
    archive._clock_ok = lambda: True
    root = storage.archive_root("photo", None)
    old = visit_path("2020-01-01", "101500", "Robin", 1)
    put(root, old, collected=True)
    with patch.object(storage, "remove_saved", side_effect=OSError):
        answer = await archive.async_collection("photo", old, False, confirm=True)
    assert answer["delete_failed"] and not answer["deleted"] and (root / old).exists()
    answer = await archive.async_collection("photo", old, True)
    assert answer["collected"]
    assert (await archive.async_collection("photo", old, False, confirm=True))["deleted"]
    assert not (root / old).exists()
    archive._stop_patch()


async def test_taking_out_with_saving_off_never_deletes(hass, media):
    archive = make(hass, {"save_photos": False, "photo_days": 7})
    root = storage.archive_root("photo", None)
    old = visit_path("2020-01-01", "101500", "Robin", 1)
    put(root, old, collected=True)
    answer = await archive.async_collection("photo", old, False)
    assert (answer["collected"], answer["deleted"], answer["waiting_for_clock"]) == (False, False, False)
    assert (root / old).exists()
    archive._stop_patch()


async def test_taking_out_an_old_file_waits_for_the_clock(hass, media):
    archive = make(hass, {"save_photos": True, "photo_days": 7})
    root = storage.archive_root("photo", None)
    old = visit_path("2020-01-01", "101500", "Robin", 1)
    put(root, old, collected=True)
    assert (await archive.async_collection("photo", old, False))["confirm"] == "age"
    answer = await archive.async_collection("photo", old, False, confirm=True)
    assert (answer["deleted"], answer["waiting_for_clock"]) == (False, True)  # the clock isn't checked yet
    assert (root / old).exists()
    archive._stop_patch()


async def test_collection_never_deletes_other_files(hass, media):
    # Already over a lowered limit before the next scan: a dashboard user's action
    # leaves the limits to the scan, and deletes nothing it wasn't confirmed for.
    archive = make(hass, {"save_photos": True, "photo_days": 0})
    archive.settings["photo"].limit = 1500
    root = storage.archive_root("photo", None)
    others = [visit_path("2026-12-01", "101500", "Robin", n) for n in (1, 2, 3)]
    for one in others:
        put(root, one, b"x" * 1000)
    kept = visit_path("2026-12-05", "101500", "Robin", 9)
    put(root, kept, b"x" * 10, collected=True)
    await archive.async_collection("photo", others[2], True)
    answer = await archive.async_collection("photo", kept, False)  # the newest: it fits
    assert not answer["deleted"] and "confirm" not in answer
    assert all((root / one).exists() for one in others[:2]) and (root / kept).exists()
    assert "photo" not in archive._pruned  # the next scan applies the limits
    archive._stop_patch()


async def test_space_check_matches_the_limits_while_the_clock_is_unchecked(hass, media):
    # An old file the age limit would remove still counts for space until the clock is
    # checked, as the limits will count it; being the oldest, it goes first for space.
    archive = make(hass, {"save_photos": True, "photo_days": 7})
    archive.settings["photo"].limit = 1500
    root = storage.archive_root("photo", None)
    put(root, visit_path("2020-01-01", "101500", "Robin", 1), b"x" * 1000)
    today = dt_util.now().date().isoformat()
    kept = visit_path(today, "000000", "Robin", 2)
    put(root, kept, b"x" * 1000, collected=True)
    put(root, visit_path(today, "235959", "Robin", 3), b"x" * 400)
    with patch.object(storage, "prune_plan", wraps=storage.prune_plan) as planned:
        answer = await archive.async_collection("photo", kept, False)
    assert planned.call_args.args[2] is None  # no age cutoff, as the limits use none yet
    assert "confirm" not in answer and not answer["deleted"] and (root / kept).exists()
    assert (root / visit_path("2020-01-01", "101500", "Robin", 1)).exists()  # nothing else deleted
    archive._stop_patch()


async def test_old_file_over_the_space_limit_is_deleted_for_space_before_the_clock(hass, media):
    # Past both limits while the clock is unchecked: the next scan would delete it for
    # space, so a confirmed removal deletes it now rather than saying it waits.
    archive = make(hass, {"save_photos": True, "photo_days": 7})
    archive.settings["photo"].limit = 1500
    root = storage.archive_root("photo", None)
    old = visit_path("2020-01-01", "101500", "Robin", 1)
    put(root, old, b"x" * 1000, collected=True)
    put(root, visit_path(dt_util.now().date().isoformat(), "101500", "Robin", 2), b"x" * 1000)
    assert (await archive.async_collection("photo", old, False))["confirm"] == "space"
    answer = await archive.async_collection("photo", old, False, confirm=True)
    assert answer["deleted"] and not answer["waiting_for_clock"] and not (root / old).exists()
    archive._stop_patch()


async def test_collection_counts_as_a_change_before_and_after(hass, media):
    archive = make(hass, {"save_photos": True})
    root = storage.archive_root("photo", None)
    relative = visit_path("2026-12-01", "101500", "Robin", 1)
    put(root, relative)
    seen = []
    real = storage.collect

    def collect(*args):
        seen.append(archive._changes)
        return real(*args)

    before = archive._changes
    with patch.object(storage, "collect", collect):
        await archive.async_collection("photo", relative, True)
    assert seen == [before + 1] and archive._changes == before + 2
    archive._stop_patch()


async def test_listings_kept_side_by_side(hass, media):
    archive = make(hass, {"save_photos": True, "save_videos": True})
    with patch.object(storage, "gallery_files", wraps=storage.gallery_files) as listed:
        for _ in range(2):
            await archive.async_gallery("photo", "en", False)
            await archive.async_gallery("video", "en", False)
            await archive.async_gallery("photo", "en", True)
    assert listed.call_count == 3
    archive._stop_patch()


async def test_a_move_counts_as_a_change_before_and_after(hass, media):
    archive = make(hass, {"save_photos": True})
    seen = []

    async def carry_on():
        seen.append(archive._changes)
        return set()

    before = archive._changes
    with patch.object(archive, "active_move", return_value={"from": "x"}), \
            patch.object(archive, "_carry_on_moves", carry_on):
        await archive._continue_moves()
    assert seen == [before + 1] and archive._changes == before + 2
    archive._stop_patch()


async def test_listing_caught_up_in_a_change_is_not_kept(hass, media):
    archive = make(hass, {"save_photos": True})
    real = storage.gallery_files

    def changing(*args, **kwargs):
        archive._changes += 1  # a download finished while the storage was read
        return real(*args, **kwargs)

    with patch.object(storage, "gallery_files", side_effect=changing) as listed:
        await archive.async_gallery("photo", "en", False)
        await archive.async_gallery("photo", "en", False)
    assert listed.call_count == 2
    archive._stop_patch()


def test_poster_storage_failing_keeps_the_videos(media):
    videos = storage.archive_root("video", None)
    clip = visit_path("2026-12-01", "080000", "Robin", 1, "000000000000000a.mp4")
    visits = {clip.rsplit("/", 1)[0]: Visit("bird", ("Robin",), ("0000000000000001",))}
    with patch.object(storage, "poster", side_effect=OSError):
        result = build_index([_source(videos, [(clip, False)], visits)], video=True)
    assert result["total"] == 1 and result["unavailable"] is True
    assert "poster_media_content_id" not in result["items"][0]


async def test_collection_waits_for_a_move(hass, media):
    archive = make(hass, {"save_photos": True})
    relative = visit_path("2026-12-01", "101500", "Robin", 1)
    put(storage.archive_root("photo", None), relative)
    archive._move_requested = True
    with pytest.raises(ArchiveBusy):
        await archive.async_collection("photo", relative, True)
    archive._stop_patch()


async def test_gallery_lists_once_until_something_changes(hass, media):
    stamp = dt_util.as_utc(dt_util.parse_datetime("2026-12-01T10:15:00")).timestamp()
    archive = make(hass, {"save_photos": True}, visits={"a": {"timestamp": stamp, "species": ["Great Tit (male)"]}})
    archive._data["records"] = {
        f"{SERIAL}:a": {"t": stamp, "kind": "bird", "label": "Great_Tit", "folder": "2026-12-01/101500_Great_Tit_00000000000a",
                        "photos": ["0000000000000001"]},
        f"{SERIAL}:b": {"t": stamp, "kind": "animal", "label": "animal_squirrel", "folder": "2026-12-01/111500_animal_squirrel_00000000000b"},
        f"{SERIAL}:c": {"t": stamp, "kind": "bird", "label": "Robin", "folder": "2026-12-01/121500_Robin_00000000000c"},
        f"{SERIAL}:d": {"t": stamp, "kind": "bird", "label": "Robin"},  # nothing saved yet
    }
    root = storage.archive_root("photo", None)
    put(root, f"{CAM}/2026-12-01/101500_Great_Tit_00000000000a/0000000000000001.jpg")
    with patch.object(storage, "gallery_files", wraps=storage.gallery_files) as listed:
        source = await archive.async_gallery("photo", "hu", False)
        await archive.async_gallery("photo", "hu", False)
        assert listed.call_count == 1  # paging and filtering use the same list
        archive._note_added("photo", 10)
        await archive.async_gallery("photo", "hu", False)
        assert listed.call_count == 2
    assert source.cameras == {CAM: SERIAL}
    assert source.visits[f"{CAM}/2026-12-01/101500_Great_Tit_00000000000a"] == Visit("bird", ("Széncinege",), ("0000000000000001",))
    assert source.visits[f"{CAM}/2026-12-01/111500_animal_squirrel_00000000000b"] == Visit("animal", ("Squirrel",))
    assert source.visits[f"{CAM}/2026-12-01/121500_Robin_00000000000c"].names == ("Vörösbegy",)  # from its label
    assert len(source.visits) == 3
    archive._stop_patch()


# The websocket commands and Delete saved media ----------------------------------------------


async def test_gallery_and_collection_ws(hass, hass_ws_client, hass_client, hass_read_only_access_token, tmp_path):
    hass.config.media_dirs = {"local": str(tmp_path)}
    patches = api_patch([])
    entry = MockConfigEntry(domain=DOMAIN, unique_id="gallery", options={"save_photos": True, "photo_days": 0}, data={
        CONF_EMAIL: "g@b.hu", CONF_PASSWORD_HASH: "h", CONF_UDID: "android-x"})
    entry.add_to_hass(hass)
    for x in patches:
        x.start()
    try:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        serial = next(iter(entry.runtime_data.states))
        camera = camera_folder(serial)
        root = tmp_path / "birdfy" / "photos"
        relative = f"{camera}/2026-12-01/101500_Robin_000000000001/0000000000000001.jpg"
        put(root, relative)
        ws = await hass_ws_client(hass)

        async def call(client, command, **kwargs):
            call.id += 1
            await client.send_json({"id": call.id, "type": f"{DOMAIN}/{command}", **kwargs})
            return await client.receive_json()
        call.id = 0

        listed = (await call(ws, "gallery", kind="photo"))["result"]
        assert listed["total"] == 1 and listed["unavailable"] is False
        assert listed["items"][0]["file"] == relative and listed["items"][0]["names"] == ["Robin"]
        assert listed["cameras"] == [{"serial": serial, "name": entry.runtime_data.states[serial].device.name}]
        assert (await call(ws, "gallery", kind="photo", month="2026-1"))["success"] is False  # not a month
        assert (await call(ws, "gallery", kind="photo", serial="NOPE"))["error"]["code"] == "not_found"
        assert (await call(ws, "gallery", kind="video"))["result"]["total"] == 0

        saved = await call(ws, "collection", kind="photo", file=relative, save=True)
        assert saved["result"]["collected"] is True
        assert (await call(ws, "gallery", kind="photo", collection=True))["result"]["total"] == 1
        assert (await call(ws, "collection", kind="photo", file="ffffffffff/" + relative.split("/", 1)[1],
                           save=True))["error"]["code"] == "not_found"
        assert (await call(ws, "collection", kind="photo", file=f"{camera}/x", save=True))["error"]["code"] == "invalid_format"

        # Taking out a file the limits then delete is for administrators only.
        user = await hass_ws_client(hass, hass_read_only_access_token)
        assert (await call(user, "collection", kind="photo", file=relative, save=False,
                           confirm=True))["error"]["code"] == "unauthorized"
        with patch.object(entry.runtime_data.archive, "async_collection", AsyncMock(side_effect=ArchiveBusy)):
            assert (await call(ws, "collection", kind="photo", file=relative, save=False))["error"]["code"] == "move_in_progress"
        with patch.object(entry.runtime_data.archive, "async_collection", AsyncMock(side_effect=OSError)):
            assert (await call(ws, "collection", kind="photo", file=relative, save=False))["error"]["code"] == "storage_unavailable"
        with patch.object(entry.runtime_data.archive, "async_gallery", AsyncMock(side_effect=OSError)):
            assert (await call(ws, "gallery", kind="photo"))["result"]["unavailable"] is True

        client = await hass_client()
        response = await client.get("/birdfy_connect/birdfy-gallery-card.js")
        assert response.status == 200
        text = await response.text()
        assert "birdfy-gallery-card" in text and "birdfy_connect/collection" in text
        assert await hass.config_entries.async_unload(entry.entry_id)
    finally:
        for x in patches:
            x.stop()


async def test_delete_saved_media_with_the_collection(hass, media):
    archive = make(hass, {"save_photos": True})
    root = storage.archive_root("photo", None)
    plain = visit_path("2026-12-01", "101500", "Robin", 1)
    kept = visit_path("2026-12-02", "101500", "Robin", 2)
    put(root, plain)
    put(root, kept, collected=True)
    results = await archive.async_delete_media(["photo"])
    assert results["photo"]["count"] == 1 and (root / storage.COLLECTION / kept).exists()
    put(root, plain)
    previewed = {"photo": (str(root), [plain, f"{storage.COLLECTION}/{kept}"])}
    results = await archive.async_delete_media(["photo"], previewed, collection=True)
    assert results["photo"]["count"] == 2 and not any(path.is_file() for path in root.rglob("*"))
    archive._stop_patch()


def test_saved_amount_of_the_collection(media):
    from custom_components.birdfy_connect import archive_options

    root = storage.archive_root("photo", None)
    put(root, visit_path("2026-12-01", "101500", "Robin", 1), b"x" * 10)
    put(root, visit_path("2026-12-02", "101500", "Robin", 2), b"x" * 20, collected=True)
    settings = {"photo_location": ""}
    assert archive_options.saved_amount("photo", settings, cameras=None)[:2] == (1, 10)
    count, size, where, files = archive_options.saved_amount("photo", settings, cameras=None, collection=True)
    assert (count, size, where) == (1, 20, str(root))
    assert files == [f"{storage.COLLECTION}/" + visit_path("2026-12-02", "101500", "Robin", 2)]


def test_media_folder_symlink_still_lists(media, tmp_path_factory):
    # Home Assistant's media folder may itself be a link: files below it are still listed.
    real = tmp_path_factory.mktemp("real")
    link = media / "linked"
    os.symlink(real, link, target_is_directory=True)
    with patch.object(storage, "MEDIA", link):
        root = storage.archive_root("photo", None)
        put(root, visit_path("2026-12-01", "101500", "Robin", 1))
        assert len(storage.gallery_files(root, storage.PHOTO_EXTENSIONS)) == 1
