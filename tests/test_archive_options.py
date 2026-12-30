"""The options menu: General, Photos, Videos, Delete saved media, and moving saved files."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.config_entries import ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.birdfy_connect import archive_options
from custom_components.birdfy_connect import archive_storage as storage
from custom_components.birdfy_connect.archive import MediaArchive, camera_folder
from custom_components.birdfy_connect.config_flow import BirdfyOptionsFlow
from custom_components.birdfy_connect.const import DOMAIN

GIB = 1024**3
CAM = camera_folder("CAM1")
OTHER = camera_folder("CAM-OF-ANOTHER-ACCOUNT")


@pytest.fixture(autouse=True)
def _own_test_camera():
    """The test camera's files are this account's (archive tests check how that's known)."""
    with patch.object(MediaArchive, "async_own_cameras", AsyncMock(return_value=frozenset({CAM}))):
        yield


@pytest.fixture
def media(tmp_path):
    (tmp_path / "nas").mkdir()
    with (
        patch.object(storage, "MEDIA", tmp_path),
        patch.object(storage, "set_media_folder"),  # the test folder stays the media folder
        patch.object(storage, "is_mounted", lambda base: base == tmp_path / "nas"),
        patch.object(archive_options, "free_space", return_value=100 * GIB),
        patch.object(archive_options, "network_storage", AsyncMock(return_value={"nas": "media", "backups": "backup"})),
    ):
        yield tmp_path


def save(root, day, index, size=1000, ext=".jpg"):
    folder = root / CAM / day / f"101500_Robin_{index:012x}"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{index:016x}{ext}"
    path.write_bytes(b"x" * size)
    return path


def entry(hass, **options):
    found = MockConfigEntry(domain=DOMAIN, data={}, options={"scan_interval": 60, **options})
    found.add_to_hass(hass)
    return found


async def open_page(hass, config, page):
    result = await hass.config_entries.options.async_init(config.entry_id)
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["general", "photos", "videos", "delete_media"]
    return await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": page})


def photos(**changes):
    return {"save_photos": True, "save_motion": False, "save_animals": False,
            "photo_location": archive_options.LOCAL, "photo_days": "30", "photo_limit_gb": "5", **changes}


async def test_photo_page_saves_its_options_and_keeps_the_rest(hass, media):
    config = entry(hass, species_language="en")
    result = await open_page(hass, config, "photos")
    assert result["step_id"] == "photos"
    assert "Home Assistant · " in str(result["data_schema"].schema["photo_location"].config["options"])
    result = await hass.config_entries.options.async_configure(result["flow_id"], photos(save_animals=True))
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert dict(config.options) == {"scan_interval": 60, "species_language": "en", "save_photos": True,
                                    "save_animals": True, "photo_days": 30, "photo_limit_gb": 5}


async def test_general_keeps_the_archive_options(hass, media):
    config = entry(hass, save_videos=True, video_days=90)
    result = await open_page(hass, config, "general")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"scan_interval": 120, "species_language": "auto"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config.options["save_videos"] is True and config.options["video_days"] == 90
    assert config.options["scan_interval"] == 120


async def test_general_keeps_what_another_window_saved(hass, media):
    config = entry(hass, species_language="auto")
    result = await open_page(hass, config, "general")
    hass.config_entries.async_update_entry(config, options={**config.options, "species_language": "en"})
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"scan_interval": 120, "species_language": "auto"})  # left as shown
    assert config.options["scan_interval"] == 120 and config.options["species_language"] == "en"


async def test_lower_limits_ask_first(hass, media):
    root = storage.archive_root("photo", None)
    save(root, "2020-01-01", 1)
    save(root, "2020-01-02", 2)
    config = entry(hass, save_photos=True, photo_days=0, photo_limit_gb=0)
    result = await open_page(hass, config, "photos")
    result = await hass.config_entries.options.async_configure(result["flow_id"], photos(photo_days="7"))
    assert result["step_id"] == "confirm_limits"
    assert result["description_placeholders"]["count"] == "2"
    back = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "cancel_limits"})
    assert back["step_id"] == "photos" and config.options["photo_days"] == 0
    assert back["data_schema"]({**photos(photo_days="7")})["photo_days"] == "7"
    result = await hass.config_entries.options.async_configure(back["flow_id"], photos(photo_days="7"))
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "apply_limits"})
    assert result["type"] is FlowResultType.CREATE_ENTRY and config.options["photo_days"] == 7


async def test_account_not_running_counts_every_file_there(hass, media):
    root = storage.archive_root("photo", None)
    save(root, "2020-01-01", 1)
    folder = root / OTHER / "2020-01-01" / "101500_Robin_000000000002"
    folder.mkdir(parents=True)
    (folder / "0000000000000002.jpg").write_bytes(b"x" * 1000)
    config = entry(hass, save_photos=True, photo_days=0, photo_limit_gb=0)
    result = await open_page(hass, config, "photos")
    result = await hass.config_entries.options.async_configure(result["flow_id"], photos(photo_days="7"))
    # its cameras aren't known while it isn't running: a camera that just came to it counts
    assert result["step_id"] == "confirm_limits" and result["description_placeholders"]["count"] == "2"


async def test_limits_counted_again_when_a_camera_arrives_before_confirming(hass, media):
    root = storage.archive_root("photo", None)
    save(root, "2020-01-01", 1)
    folder = root / OTHER / "2020-01-01" / "101500_Robin_000000000002"
    folder.mkdir(parents=True)
    (folder / "0000000000000002.jpg").write_bytes(b"x" * 1000)
    config = entry(hass, save_photos=True, photo_days=0, photo_limit_gb=0)
    archive = MediaArchive(hass, config.entry_id, config.options)
    owned = AsyncMock(return_value=frozenset({CAM}))
    with running(archive), patch.object(archive, "async_own_cameras", owned):
        result = await open_page(hass, config, "photos")
        result = await hass.config_entries.options.async_configure(result["flow_id"], photos(photo_days="7"))
        assert result["description_placeholders"]["count"] == "1"
        owned.return_value = frozenset({CAM, OTHER})  # another camera came to this account meanwhile
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "apply_limits"})
        assert result["step_id"] == "confirm_limits" and result["description_placeholders"]["count"] == "2"
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "apply_limits"})
    assert result["type"] is FlowResultType.CREATE_ENTRY and config.options["photo_days"] == 7


async def test_limits_counted_again_when_a_camera_arrives_at_the_companion_warning(hass, media):
    root = storage.archive_root("photo", None)
    save(root, "2020-01-01", 1)
    folder = root / OTHER / "2020-01-01" / "101500_Robin_000000000002"
    folder.mkdir(parents=True)
    (folder / "0000000000000002.jpg").write_bytes(b"x" * 1000)
    config = entry(hass, save_photos=False, photo_days=0, photo_limit_gb=0)
    archive = MediaArchive(hass, config.entry_id, config.options)
    owned = AsyncMock(return_value=frozenset({CAM}))
    with running(archive), patch.object(archive, "async_own_cameras", owned), \
            patch.object(archive_options, "companion_saving", return_value=True):
        result = await open_page(hass, config, "photos")
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], photos(save_photos=True, photo_days="7"))
        assert result["description_placeholders"]["count"] == "1"
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "apply_limits"})
        assert result["step_id"] == "companion_photos"
        owned.return_value = frozenset({CAM, OTHER})  # another camera came to this account meanwhile
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"next_step_id": "companion_continue"})
        assert result["step_id"] == "confirm_limits" and result["description_placeholders"]["count"] == "2"
    assert config.options["save_photos"] is False


async def test_nothing_to_delete_counted_again_if_a_camera_arrives_at_the_companion_warning(hass, media):
    root = storage.archive_root("photo", None)
    folder = root / OTHER / "2020-01-01" / "101500_Robin_000000000002"
    folder.mkdir(parents=True)
    (folder / "0000000000000002.jpg").write_bytes(b"x" * 1000)
    config = entry(hass, save_photos=False, photo_days=0, photo_limit_gb=0)
    archive = MediaArchive(hass, config.entry_id, config.options)
    owned = AsyncMock(return_value=frozenset({CAM}))
    with running(archive), patch.object(archive, "async_own_cameras", owned), \
            patch.object(archive_options, "companion_saving", return_value=True):
        result = await open_page(hass, config, "photos")
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], photos(save_photos=True, photo_days="7"))
        assert result["step_id"] == "companion_photos"  # nothing of this account's to delete
        owned.return_value = frozenset({CAM, OTHER})  # a camera with old files came to it meanwhile
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"next_step_id": "companion_continue"})
        assert result["step_id"] == "confirm_limits" and result["description_placeholders"]["count"] == "1"
    assert config.options["save_photos"] is False


async def test_move_offered_if_a_camera_with_files_arrives_before_saving(hass, media):
    save(storage.archive_root("photo", None), "2026-12-20", 1)
    config = entry(hass, save_photos=True)
    archive = MagicMock(_move_requested=False, **{"async_own_cameras": AsyncMock(return_value=frozenset())})
    archive.active_move.return_value = None
    real_preview = archive_options.move_preview

    def arrives(*args, **kwargs):
        found = real_preview(*args, **kwargs)
        archive.async_own_cameras.return_value = frozenset({CAM})  # came to this account just after
        return found

    with running(archive), patch.object(archive_options, "move_preview", side_effect=arrives):
        result = await open_page(hass, config, "photos")
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], photos(photo_location="nas", photo_days="0", photo_limit_gb="0"))
    # nothing of this account's was there when checked; checked again before saving, it is
    assert result["step_id"] == "move_files" and result["description_placeholders"]["count"] == "1"
    assert config.options.get("photo_location", "") != "nas"


async def test_higher_limits_need_no_check(hass, media):
    save(storage.archive_root("photo", None), "2020-01-01", 1)
    config = entry(hass, save_photos=True, photo_days=7, photo_limit_gb=1)
    result = await open_page(hass, config, "photos")
    result = await hass.config_entries.options.async_configure(result["flow_id"], photos(photo_days="0"))
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_storage_not_set_up_for_media(hass, media):
    config = entry(hass)
    result = await open_page(hass, config, "photos")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], photos(photo_location="backups"))
    assert result["errors"] == {"base": "storage_not_media"}
    assert result["description_placeholders"]["storage"] == "backups"  # the one picked


async def test_low_free_space_warns_once(hass, media):
    config = entry(hass)
    result = await open_page(hass, config, "photos")
    with patch.object(archive_options, "free_space", return_value=5 * GIB):
        result = await hass.config_entries.options.async_configure(result["flow_id"], photos())
        assert result["errors"] == {"base": "low_free_space"}
        result = await hass.config_entries.options.async_configure(result["flow_id"], photos())
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_share_at_the_smallest_limits_suggests_raising_them(hass, media):
    config = entry(hass)
    result = await open_page(hass, config, "videos")
    values = {"save_videos": True, "video_location": "nas", "video_days": "7", "video_limit_gb": "1"}
    result = await hass.config_entries.options.async_configure(result["flow_id"], values)
    assert result["errors"] == {"base": "share_limits"}
    result = await hass.config_entries.options.async_configure(result["flow_id"], values)
    assert result["type"] is FlowResultType.CREATE_ENTRY and config.options["video_location"] == "nas"


async def test_companion_saving_too(hass, media):
    companion = MockConfigEntry(domain="birdfy_archive", data={}, options={"save_photos": True})
    companion.add_to_hass(hass)
    companion.mock_state(hass, ConfigEntryState.LOADED)
    config = entry(hass)
    result = await open_page(hass, config, "photos")
    result = await hass.config_entries.options.async_configure(result["flow_id"], photos())
    assert result["step_id"] == "companion_photos"
    back = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "companion_back"})
    assert back["step_id"] == "photos" and not config.options.get("save_photos")
    result = await hass.config_entries.options.async_configure(back["flow_id"], photos())
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "companion_continue"})
    assert result["type"] is FlowResultType.CREATE_ENTRY and config.options["save_photos"] is True
    # Videos aren't saved by the companion: no question.
    result = await open_page(hass, config, "videos")
    result = await hass.config_entries.options.async_configure(result["flow_id"], {
        "save_videos": True, "video_location": archive_options.LOCAL, "video_days": "30", "video_limit_gb": "5"})
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_storage_named_birdfy_is_not_offered(hass):
    with patch.object(archive_options, "_mounted", return_value={}), patch(
        "homeassistant.helpers.hassio.is_hassio", return_value=True), patch(
        "homeassistant.components.hassio.get_supervisor_client") as client:
        client.return_value.mounts.info = AsyncMock(return_value=SimpleNamespace(mounts=[
            SimpleNamespace(name="birdfy", usage="media"), SimpleNamespace(name="my-nas", usage="media")]))
        assert await archive_options.network_storage(hass) == {"my-nas": "media"}


async def test_raising_limits_during_a_move_needs_no_check(hass, media):
    config = entry(hass, save_photos=True, photo_days=7, photo_limit_gb=1)
    archive = MagicMock(_move_requested=False, **{"async_own_cameras": AsyncMock(return_value=frozenset({CAM}))})
    archive.active_move.side_effect = lambda kind: (
        {"from": str(media / "offline" / "birdfy" / "photos"), "to": "/y", "moved": 0} if kind == "photo" else None)
    with running(archive):
        result = await hass.config_entries.options.async_init(config.entry_id)
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "photos"})
        result = await hass.config_entries.options.async_configure(result["flow_id"], photos(photo_days="90"))
    assert result["type"] is FlowResultType.CREATE_ENTRY and config.options["photo_days"] == 90


async def test_each_warning_once_per_location(hass, media):
    config = entry(hass)
    result = await open_page(hass, config, "videos")
    nas = {"save_videos": True, "video_location": "nas", "video_days": "7", "video_limit_gb": "1"}
    result = await hass.config_entries.options.async_configure(result["flow_id"], nas)
    assert result["errors"] == {"base": "share_limits"}
    local = {**nas, "video_location": archive_options.LOCAL}
    with patch.object(archive_options, "free_space", return_value=5 * GIB):
        result = await hass.config_entries.options.async_configure(result["flow_id"], local)
    assert result["errors"] == {"base": "low_free_space"}  # not hidden by the first warning


async def test_changed_elsewhere_saves_nothing(hass, media):
    config = entry(hass)
    result = await open_page(hass, config, "photos")
    hass.config_entries.async_update_entry(config, options={**config.options, "photo_days": 90})
    result = await hass.config_entries.options.async_configure(result["flow_id"], photos())
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "settings_changed"


async def test_general_waits_for_a_move_being_saved(hass, media):
    config = entry(hass)
    result = await open_page(hass, config, "general")
    archive = SimpleNamespace(_move_requested=True)
    with patch.object(BirdfyOptionsFlow, "_archive", return_value=archive):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"scan_interval": 120, "species_language": "auto"})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "settings_changed"
    assert config.options.get("scan_interval") != 120


async def test_delete_shows_only_this_accounts_cameras(hass, media):
    root = storage.archive_root("photo", None)
    save(root, "2026-12-20", 1)
    folder = root / OTHER / "2026-12-20" / "101500_Robin_000000000002"
    folder.mkdir(parents=True)
    (folder / "0000000000000002.jpg").write_bytes(b"x" * 1000)
    config = entry(hass, save_photos=True)
    archive = MediaArchive(hass, config.entry_id, config.options)
    with running(archive):
        result = await open_page(hass, config, "delete_media")
    assert result["description_placeholders"]["photos"].startswith("1 · ")  # not the other account's


def running(archive):
    return patch.object(BirdfyOptionsFlow, "_archive", return_value=archive)


async def test_new_location_offers_to_move(hass, media):
    save(storage.archive_root("photo", None), "2026-12-20", 1)
    config = entry(hass, save_photos=True)
    archive = MagicMock(_move_requested=False, **{"async_own_cameras": AsyncMock(return_value=frozenset({CAM}))})
    archive.active_move.return_value = None
    archive.async_request_move = AsyncMock(return_value=True)
    with running(archive):
        result = await open_page(hass, config, "photos")
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], photos(photo_location="nas", photo_days="0", photo_limit_gb="0"))
        assert result["step_id"] == "move_files"
        assert result["menu_options"] == ["move_now", "move_leave", "move_back"]
        assert result["description_placeholders"]["count"] == "1"
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "move_now"})
    assert result["type"] is FlowResultType.CREATE_ENTRY and config.options["photo_location"] == "nas"
    archive.async_request_move.assert_awaited_once_with(
        "photo", storage.archive_root("photo", None), storage.archive_root("photo", "nas"))


async def test_no_room_to_move_leaves_them(hass, media):
    save(storage.archive_root("photo", None), "2026-12-20", 1)
    config = entry(hass, save_photos=True)
    archive = MagicMock(_move_requested=False, **{"async_own_cameras": AsyncMock(return_value=frozenset({CAM}))})
    archive.active_move.return_value = None
    with running(archive), patch.object(archive_options, "free_space", return_value=GIB):
        result = await open_page(hass, config, "photos")
        values = photos(photo_location="nas", photo_days="0", photo_limit_gb="0")
        result = await hass.config_entries.options.async_configure(result["flow_id"], values)
        assert result["errors"] == {"base": "low_free_space"}
        result = await hass.config_entries.options.async_configure(result["flow_id"], values)
        assert result["step_id"] == "move_no_room" and result["menu_options"] == ["move_leave", "move_back"]
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "move_leave"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    archive.async_request_move.assert_not_called()


async def test_location_kept_while_moving(hass, media):
    config = entry(hass, save_photos=True)
    archive = MagicMock(_move_requested=False, **{"async_own_cameras": AsyncMock(return_value=frozenset({CAM}))})
    archive.active_move.side_effect = lambda kind: {"from": "/x", "to": "/y", "moved": 3} if kind == "photo" else None
    with running(archive):
        result = await hass.config_entries.options.async_init(config.entry_id)
        assert "stop_move" in result["menu_options"]
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "photos"})
        result = await hass.config_entries.options.async_configure(result["flow_id"], photos(photo_location="nas"))
    assert result["errors"] == {"base": "move_in_progress"}


async def test_delete_saved_media(hass, media):
    photo = save(storage.archive_root("photo", None), "2026-12-20", 1, size=2048)
    clip = save(storage.archive_root("video", None), "2026-12-20", 2, ext=".mp4")
    config = entry(hass)
    archive = MediaArchive(hass, config.entry_id, {})
    with running(archive):
        result = await open_page(hass, config, "delete_media")
        assert result["description_placeholders"]["photos"].startswith("1 · ")
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"delete_photos": False, "delete_videos": False})
        assert result["errors"] == {"base": "nothing_selected"}
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"delete_photos": True, "delete_videos": False})
        assert result["step_id"] == "confirm_delete" and result["description_placeholders"]["videos"] == "0"
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "delete_now"})
    assert result["reason"] == "media_deleted"
    assert not photo.exists() and clip.exists()


async def test_moving_saved_files_in_the_background(hass, media):
    old_root, new_root = storage.archive_root("photo", None), storage.archive_root("photo", "nas")
    first = save(old_root, "2026-12-20", 1)
    second = save(old_root, "2026-12-21", 2)
    before = MediaArchive(hass, "e1", {"save_photos": True})
    assert await before.async_request_move("photo", old_root, new_root)
    after = MediaArchive(hass, "e1", {"save_photos": True, "photo_location": "nas"})
    await after.async_load()
    assert after.active_move("photo")["from"] == str(old_root)
    with patch.object(storage, "same_storage", return_value=False):
        assert await after._continue_moves() == set()
    assert not first.exists() and not second.exists()
    assert (new_root / first.relative_to(old_root)).exists()
    assert after.active_move("photo") is None


async def test_move_leaves_a_camera_handed_over_meanwhile(hass, media):
    old_root, new_root = storage.archive_root("photo", None), storage.archive_root("photo", "nas")
    first = save(old_root, "2026-12-20", 1)
    after = MediaArchive(hass, "e1", {"save_photos": True, "photo_location": "nas"})
    after._data["moves"] = {"photo": {"from": str(old_root), "to": str(new_root), "moved": 0, "bytes": 0}}
    # listed while the camera was this account's; another account has it by the time it's moved
    owned = AsyncMock(side_effect=[frozenset({CAM})] + [frozenset()] * 5)
    notify = AsyncMock()
    with patch.object(storage, "same_storage", return_value=False), patch.object(after, "async_own_cameras", owned), \
            patch.object(after, "_notify", notify):
        assert await after._continue_moves() == set()
    assert first.exists() and not (new_root / first.relative_to(old_root)).exists()
    assert not (new_root / CAM).exists()  # nothing left behind there
    assert after._writing == set()
    assert notify.await_args.args[1] == "archive_move_done"  # not a name conflict


async def test_move_waits_for_a_file_another_account_is_writing(hass, media):
    old_root, new_root = storage.archive_root("photo", None), storage.archive_root("photo", "nas")
    first = save(old_root, "2026-12-20", 1)
    after = MediaArchive(hass, "e1", {"save_photos": True, "photo_location": "nas"})
    after._data["moves"] = {"photo": {"from": str(old_root), "to": str(new_root), "moved": 0, "bytes": 0}}
    busy = str(storage.temporary_name(new_root / first.relative_to(old_root)))
    after._writing.add(busy)
    try:
        with patch.object(storage, "same_storage", return_value=False):
            assert await after._continue_moves() == {"photo"}  # still moving
        assert first.exists() and after.active_move("photo")["moved"] == 0
    finally:
        after._writing.discard(busy)
    with patch.object(storage, "same_storage", return_value=False):
        assert await after._continue_moves() == set()
    assert not first.exists() and (new_root / first.relative_to(old_root)).exists()


async def test_stopping_a_move(hass, media):
    old_root, new_root = storage.archive_root("video", None), storage.archive_root("video", "nas")
    archive = MediaArchive(hass, "e2", {"save_videos": True, "video_location": "nas"})
    archive._data["moves"] = {"video": {"from": str(old_root), "to": str(new_root), "moved": 4, "bytes": 0}}
    archive._coordinator = SimpleNamespace(config_entry=None)
    assert (await archive.async_cancel_move("video"))["moved"] == 4
    assert archive.active_move("video") is None
    assert await archive.async_cancel_move("video") is None


async def test_diagnostics_hide_the_storage_name(hass, media):
    from custom_components.birdfy_connect.diagnostics import async_get_config_entry_diagnostics

    save(storage.archive_root("photo", "nas"), "2026-12-20", 1)
    config = entry(hass, save_photos=True, photo_location="nas", photo_days=30)
    archive = MediaArchive(hass, config.entry_id, config.options)
    archive._data["records"] = {"CAM1:a": {"t": 1.0, "kind": "bird", "label": "Robin", "photo_done": True}}
    await archive._prune(archive.settings["photo"], None)
    config.runtime_data = SimpleNamespace(states={}, archive=archive)
    diag = await async_get_config_entry_diagnostics(hass, config)
    text = str(diag)
    assert "nas" not in text and "CAM1" not in text and str(media) not in text
    assert diag["options"]["photo_location"] == "**REDACTED**"
    photo = diag["archive"]["media"]["photo"]
    assert photo["on_network_storage"] and photo["saved_files"] == 1 and photo["visits_done"] == 1
    assert diag["archive"]["noted"]["bird"] == 1


async def test_turning_saving_on_asks_before_deleting_old_files(hass, media):
    old = save(storage.archive_root("photo", None), "2020-01-01", 1)
    config = entry(hass)
    result = await open_page(hass, config, "photos")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], photos(photo_days="7", photo_limit_gb="1"))
    assert result["step_id"] == "confirm_limits" and result["description_placeholders"]["count"] == "1"
    assert old.exists()


async def test_unreadable_old_location_is_explained(hass, media):
    config = entry(hass, save_photos=True, photo_location="nas")
    archive = MagicMock(_move_requested=False, **{"async_own_cameras": AsyncMock(return_value=frozenset({CAM}))})
    archive.active_move.return_value = None
    with running(archive), patch.object(storage, "is_mounted", return_value=False):
        result = await open_page(hass, config, "photos")
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], photos(photo_days="0", photo_limit_gb="0"))
    assert result["step_id"] == "move_unreadable" and result["menu_options"] == ["move_leave", "move_back"]


async def test_delete_removes_only_the_files_previewed(hass, media):
    root = storage.archive_root("photo", None)
    shown = save(root, "2026-12-20", 1)
    config = entry(hass)
    archive = MediaArchive(hass, config.entry_id, {})
    with running(archive):
        result = await open_page(hass, config, "delete_media")
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"delete_photos": True, "delete_videos": False})
        later = save(root, "2026-12-21", 2)  # saved while the page was open
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "delete_now"})
    assert result["reason"] == "media_deleted"
    assert not shown.exists() and later.exists()


async def test_delete_refused_after_the_location_changed(hass, media):
    shown = save(storage.archive_root("photo", None), "2026-12-20", 1)
    config = entry(hass)
    archive = MediaArchive(hass, config.entry_id, {})
    with running(archive):
        result = await open_page(hass, config, "delete_media")
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"delete_photos": True, "delete_videos": False})
        archive.settings["photo"].location = "nas"  # changed in another window meanwhile
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "delete_now"})
    assert result["reason"] == "delete_changed" and shown.exists()


async def test_unlisted_storage_is_refused(hass, media):
    config = entry(hass)
    result = await open_page(hass, config, "photos")
    with patch.object(archive_options, "network_storage", AsyncMock(return_value={})):  # the list can't be read
        result = await hass.config_entries.options.async_configure(result["flow_id"], photos(photo_location="nas"))
    assert result["errors"] == {"base": "storage_not_found"}


async def test_leaving_files_while_birdfy_is_not_running(hass, media):
    save(storage.archive_root("photo", None), "2026-12-20", 1)
    config = entry(hass, save_photos=True)
    result = await open_page(hass, config, "photos")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], photos(photo_location="nas", photo_days="0", photo_limit_gb="0"))
    assert result["step_id"] == "move_not_running" and result["menu_options"] == ["move_leave", "move_back"]
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "move_leave"})
    assert result["type"] is FlowResultType.CREATE_ENTRY and config.options["photo_location"] == "nas"


async def test_delete_needs_birdfy_running(hass, media):
    config = entry(hass)
    result = await open_page(hass, config, "delete_media")
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "not_loaded"


async def test_options_use_home_assistants_media_folder(hass, media):
    config = entry(hass)
    hass.config.media_dirs = {"local": str(media)}
    await open_page(hass, config, "photos")
    storage.set_media_folder.assert_called_with(str(media))


async def test_saving_can_be_turned_off_where_storage_is_no_longer_media(hass, media):
    config = entry(hass, save_photos=True, photo_location="backups")
    result = await open_page(hass, config, "photos")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], photos(save_photos=False, photo_location="backups"))
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize("kind", ["photos", "videos"])
async def test_no_media_folder(hass, media, kind):
    """A container without /media: saying nothing would look as if saving works."""
    config = entry(hass)
    one = kind[:-1]
    page = {f"save_{kind}": True, f"{one}_location": archive_options.LOCAL, f"{one}_days": "7", f"{one}_limit_gb": "1"}
    if kind == "photos":
        page |= {"save_motion": False, "save_animals": False}
    def free_space(path):
        try:
            return storage.storage_free(path)
        except OSError:
            return None

    with patch.object(storage, "MEDIA", media / "missing"), patch.object(archive_options, "free_space", free_space):
        result = await open_page(hass, config, kind)
        result = await hass.config_entries.options.async_configure(result["flow_id"], page)
        assert result["errors"] == {"base": "no_media_folder"}
        # Leaving it off can still be saved.
        result = await hass.config_entries.options.async_configure(result["flow_id"], {**page, f"save_{kind}": False})
        assert result["type"] is FlowResultType.CREATE_ENTRY
