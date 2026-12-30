"""Archive folders: layout, limits, deleting, leftovers and moving."""

import os
from pathlib import Path
from unittest.mock import patch

import pytest

from custom_components.birdfy_connect import archive_storage as st

MB = 1024 * 1024
CAM_A, CAM_B = "0123456789", "abcdefabcd"


@pytest.fixture
def media(tmp_path):
    with patch.object(st, "MEDIA", tmp_path):
        yield tmp_path


@pytest.fixture
def share(media):
    (media / "nas").mkdir()
    with patch.object(st, "is_mounted", lambda base: base == media / "nas"):
        yield media / "nas"


def save(root, camera, day, time="101500", index=0, size=MB, ext=".jpg", label="robin"):
    folder = root / camera / day / f"{time}_{label}_{index:012x}"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{index:016x}{ext}"
    path.write_bytes(b"x" * size)
    return path


def test_roots(media):
    assert st.archive_root("photo", None) == media / "birdfy" / "photos"
    assert st.archive_root("video", "nas") == media / "nas" / "birdfy" / "videos"
    assert st.storage_base(st.archive_root("video", "nas")) == media / "nas"
    st.set_media_folder(None)  # nothing given: unchanged
    assert st.MEDIA == media


def test_share_needs_a_mount(media):
    (media / "nas").mkdir()
    root = st.archive_root("photo", "nas")
    with patch.object(st, "is_mounted", return_value=False):
        assert not st.storage_available(root)
    with patch.object(st, "is_mounted", return_value=True):
        assert st.storage_available(root)
    assert st.storage_available(st.archive_root("photo", None))
    assert not st.storage_available(st.archive_root("photo", "missing"))


def test_names(media):
    good = f"{CAM_A}/2026-12-20/101500_robin_000000000001/0000000000000001.jpg"
    assert st.is_media_name(good, st.PHOTO_EXTENSIONS)
    assert not st.is_media_name(good, st.VIDEO_EXTENSIONS)
    for bad in ("2026-12-20/101500_robin_000000000001/0000000000000001.jpg",
                f"{CAM_A}/2026-12-20/../0000000000000001.jpg",
                "SERIAL1234/2026-12-20/101500_robin_000000000001/0000000000000001.jpg", None):
        assert not st.is_media_name(bad, st.PHOTO_EXTENSIONS)


def test_only_its_own_files_are_listed_oldest_first_across_cameras(media):
    root = st.archive_root("photo", None)
    newer = save(root, CAM_A, "2026-12-21", index=1)
    older = save(root, CAM_B, "2026-12-20", index=2)
    same_day_earlier = save(root, CAM_B, "2026-12-21", time="080000", index=3)
    (root / CAM_A / "2026-12-21" / "notes.txt").write_text("keep")
    (root / CAM_A / "2026-12-21" / "101500_robin_000000000001" / "other.jpg").write_text("keep")
    save(root, "notacamera", "2026-12-20", index=4)
    save(root / st.COLLECTION, CAM_A, "2026-12-01", index=5)
    assert st.archive_files(root, st.PHOTO_EXTENSIONS) == [older, same_day_earlier, newer]
    assert len(st.collection_files(root, st.PHOTO_EXTENSIONS)) == 1


def test_links_are_never_followed(media, tmp_path_factory):
    root = st.archive_root("photo", None)
    outside = tmp_path_factory.mktemp("outside")
    save(outside, CAM_A, "2026-12-20")
    root.mkdir(parents=True)
    (root / CAM_A).symlink_to(outside / CAM_A, target_is_directory=True)
    assert st.archive_files(root, st.PHOTO_EXTENSIONS) == []


def test_limits_by_age_and_space(media):
    root = st.archive_root("photo", None)
    old = save(root, CAM_A, "2026-12-01", index=1)
    mid = save(root, CAM_B, "2026-12-10", index=2)
    new = save(root, CAM_A, "2026-12-20", index=3)
    kept_forever = save(root / st.COLLECTION, CAM_A, "2026-11-01", index=4)
    assert st.prune_preview(root, st.PHOTO_EXTENSIONS, "2026-12-05", 0) == (1, MB)
    assert st.prune_preview(root, st.PHOTO_EXTENSIONS, None, int(1.5 * MB)) == (2, 2 * MB)
    assert st.prune_preview(root, st.PHOTO_EXTENSIONS, None, 0) == (0, 0)
    size, count, oldest = st.prune_media(root, st.PHOTO_EXTENSIONS, "2026-12-05", 2 * MB)
    assert (size, count, oldest) == (2 * MB, 2, "2026-12-10/101500")
    assert not old.exists() and mid.exists() and new.exists() and kept_forever.exists()
    assert not (root / CAM_A / "2026-12-01").exists()  # emptied folders tidied


def test_usage_without_a_media_folder(tmp_path):
    with patch.object(st, "MEDIA", tmp_path / "none"):
        root = st.archive_root("photo", None)
        assert st.archive_usage(root, st.PHOTO_EXTENSIONS) == (0, 0, None)
        assert st.prune_preview(root, st.PHOTO_EXTENSIONS, None, 1) == (0, 0)
        assert st.delete_preview(root, st.PHOTO_EXTENSIONS, True) == (0, 0)


def test_offline_share_raises(share):
    root = st.archive_root("photo", "nas")
    with patch.object(st, "is_mounted", return_value=False), pytest.raises(OSError):
        st.prune_preview(root, st.PHOTO_EXTENSIONS, None, 1)


def test_delete_saved_keeps_the_collection_unless_asked(media):
    root = st.archive_root("video", None)
    save(root, CAM_A, "2026-12-20", ext=".mp4", index=1)
    kept = save(root / st.COLLECTION, CAM_A, "2026-12-01", ext=".mp4", index=2)
    other = root / "readme.txt"
    other.write_text("keep")
    assert st.delete_preview(root, st.VIDEO_EXTENSIONS, False) == (1, MB)
    assert st.delete_preview(root, st.VIDEO_EXTENSIONS, True) == (2, 2 * MB)
    assert st.delete_saved(root, st.VIDEO_EXTENSIONS, False) == (1, MB)
    assert kept.exists() and other.exists()
    assert st.delete_saved(root, st.VIDEO_EXTENSIONS, True) == (1, MB)
    assert not kept.exists() and other.exists()


def test_partly_deleted(media):
    root = st.archive_root("photo", None)
    save(root, CAM_A, "2026-12-20", index=1)
    save(root, CAM_A, "2026-12-21", index=2)
    calls = iter([True, True, True, True, False])

    def available(_root):
        return next(calls, False)

    with patch.object(st, "storage_available", side_effect=available), pytest.raises(st.PartlyDeleted) as err:
        st.delete_saved(root, st.PHOTO_EXTENSIONS, False)
    assert err.value.count == 1 and err.value.size == MB


def test_leftovers(media):
    photos, videos = st.archive_root("photo", None), st.archive_root("video", None)
    done = save(photos, CAM_A, "2026-12-20", index=1)
    half_photo = done.with_name(done.name + ".tmp")
    half_photo.write_bytes(b"x")
    clip = save(videos, CAM_A, "2026-12-20", ext=".mp4", index=2)
    half_clip = clip.with_name(clip.stem + ".part")
    half_clip.write_bytes(b"xx")
    stranger = clip.with_name("notes.part")
    stranger.write_bytes(b"x")
    assert st.leftovers(photos) == [half_photo] and st.leftovers(videos) == [half_clip]
    assert st.remove_leftovers(videos) == (1, 2, 0)
    assert stranger.exists() and clip.exists()
    assert st.temporary_name(clip) == half_clip and st.temporary_name(done) == half_photo


def test_leftovers_being_written_stay(media):
    videos = st.archive_root("video", None)
    clip = save(videos, CAM_A, "2026-12-20", ext=".mp4", index=2)
    half_clip = clip.with_name(clip.stem + ".part")
    half_clip.write_bytes(b"xx")
    assert st.remove_leftovers(videos, busy={str(half_clip)}) == (0, 0, 0)  # another account's download
    assert half_clip.exists()


def test_move_of_a_file_removed_while_copying(share):
    source, dest = st.archive_root("photo", None), st.archive_root("photo", "nas")
    first = save(source, CAM_A, "2026-12-20", index=1)
    real_copy = st._copy_synced

    def copy_then_remove(path, temporary):
        real_copy(path, temporary)
        path.unlink()  # removed meanwhile (by hand, say)

    with patch.object(st, "_copy_synced", copy_then_remove):
        temporary, _, conflict, stamp = st.stage_move(source, dest, first.relative_to(source), 0)
    assert temporary is None and not conflict and stamp is None
    assert not st.temporary_name(dest / first.relative_to(source)).exists()  # nothing left behind


def test_move_to_a_share(share):
    source, dest = st.archive_root("photo", None), st.archive_root("photo", "nas")
    first = save(source, CAM_A, "2026-12-20", index=1)
    collected = save(source / st.COLLECTION, CAM_A, "2026-12-01", index=2)
    assert st.move_size(source, st.PHOTO_EXTENSIONS) == (2, 2 * MB)
    with patch.object(st, "same_storage", return_value=False):
        relatives = st.move_list(source, dest, st.PHOTO_EXTENSIONS)
    assert {str(r) for r in relatives} == {
        str(first.relative_to(source)), str(collected.relative_to(source))}
    for relative in relatives:
        temporary, length, conflict, stamp = st.stage_move(source, dest, relative, 0)
        assert temporary is not None and not conflict
        assert st.finish_move(source, dest, relative, temporary, length, stamp) == ("moved", MB)
    assert not first.exists() and (dest / first.relative_to(source)).exists()
    assert (dest / collected.relative_to(source)).exists()


def test_move_rules(share, media):
    photos = st.archive_root("photo", None)
    assert not st.roots_ok(photos, photos)
    assert not st.roots_ok(photos, st.archive_root("video", "nas"))
    assert not st.roots_ok(photos, media / "elsewhere" / "photos")
    assert st.roots_ok(photos, st.archive_root("photo", "nas"))
    with pytest.raises(ValueError):
        st.move_list(photos, photos, st.PHOTO_EXTENSIONS)


def test_move_keeps_a_different_twin(share):
    source, dest = st.archive_root("photo", None), st.archive_root("photo", "nas")
    path = save(source, CAM_A, "2026-12-20", index=1)
    relative = path.relative_to(source)
    save(dest, CAM_A, "2026-12-20", index=1, size=10)
    temporary, length, conflict, stamp = st.stage_move(source, dest, relative, 0)
    assert temporary is None and not conflict
    assert st.finish_move(source, dest, relative, temporary, length, stamp) == ("conflict", 0)
    assert path.exists()


def test_move_keeps_an_original_changed_while_compared(share):
    source, dest = st.archive_root("photo", None), st.archive_root("photo", "nas")
    path = save(source, CAM_A, "2026-12-20", index=1)
    relative = path.relative_to(source)
    save(dest, CAM_A, "2026-12-20", index=1)  # the same contents: normally the original just goes
    temporary, length, conflict, stamp = st.stage_move(source, dest, relative, 0)

    def changed_meanwhile(first, second, shallow=True):
        path.write_bytes(b"y" * (length + 1))
        return True

    with patch.object(st.filecmp, "cmp", changed_meanwhile):
        assert st.finish_move(source, dest, relative, temporary, length, stamp) == ("retry", 0)
    assert path.exists()


def test_only_the_given_cameras(media):
    root = st.archive_root("photo", None)
    mine = save(root, CAM_A, "2026-12-20", index=1)
    other = save(root, CAM_B, "2026-12-20", index=2)
    assert st.archive_files(root, st.PHOTO_EXTENSIONS, cameras={CAM_A}) == [mine]
    size = mine.stat().st_size
    assert st.delete_saved(root, st.PHOTO_EXTENSIONS, True, cameras={CAM_A}) == (1, size)
    assert other.exists() and not mine.exists()
    assert st.prune_media(root, st.PHOTO_EXTENSIONS, "2030-01-01", 0, cameras={CAM_A})[1] == 0
    assert other.exists()  # another account's camera: never deleted by these limits
    assert st.move_size(root, st.PHOTO_EXTENSIONS, cameras={CAM_A}) == (0, 0)
    assert st.delete_preview(root, st.PHOTO_EXTENSIONS, True, cameras=()) == (0, 0)


def test_move_needs_room(share):
    source, dest = st.archive_root("photo", None), st.archive_root("photo", "nas")
    path = save(source, CAM_A, "2026-12-20", index=1)
    with pytest.raises(st.NoRoom):
        st.stage_move(source, dest, path.relative_to(source), 1 << 62)


def test_same_storage_by_probe(share, media):
    assert not st.same_storage(st.archive_root("photo", None), st.archive_root("photo", "nas"))
    assert st.same_storage(st.archive_root("photo", "nas"), st.archive_root("video", "nas"))


def test_combined_preview(share):
    local, nas = st.archive_root("photo", None), st.archive_root("photo", "nas")
    save(local, CAM_A, "2026-12-01", index=1)
    save(nas, CAM_B, "2026-12-10", index=2)
    save(nas, CAM_A, "2026-12-01", index=1)  # the same file in both: counted once
    assert st.combined_preview([local, nas], st.PHOTO_EXTENSIONS, "2026-12-05", 0) == (1, MB)
    assert st.combined_preview([local, nas], st.PHOTO_EXTENSIONS, None, MB) == (1, MB)


def test_paths_are_paths():
    assert isinstance(st.MEDIA, Path)


def test_move_keeps_a_different_file_of_the_same_size(media, share):
    source, dest = st.archive_root("photo", None), st.archive_root("photo", "nas")
    original = save(source, CAM_A, "2026-12-20")
    twin = dest / original.relative_to(source)
    twin.parent.mkdir(parents=True)
    twin.write_bytes(b"y" * MB)  # same name and size, other contents
    with patch.object(st, "same_storage", return_value=False):
        relative = original.relative_to(source)
        temporary, length, conflict, stamp = st.stage_move(source, dest, relative, 0)
        assert st.finish_move(source, dest, relative, temporary, length, stamp) == ("conflict", 0)
    assert original.exists() and twin.read_bytes() == b"y" * MB


def test_video_written_never_through_a_link(media, tmp_path_factory):
    root = st.archive_root("video", None)
    folder = root / CAM_A / "2026-12-20" / "101500_robin_000000000001"
    target, temporary = st.prepare_video(root, folder, "0000000000000001.mp4")
    outside = tmp_path_factory.mktemp("outside") / "keep.txt"
    outside.write_text("keep")
    temporary.unlink()
    temporary.symlink_to(outside)  # put in its place between two pieces
    with pytest.raises(OSError):
        st.write_chunk(root, temporary, b"data", 0)
    with pytest.raises(OSError):
        st.commit_video(root, temporary, target, 4)
    assert outside.read_text() == "keep"


def test_roots_need_a_usable_share_name(media):
    assert not st.roots_ok(media / "birdfy" / "birdfy" / "photos", media / "birdfy" / "photos")
    assert st.roots_ok(media / "nas" / "birdfy" / "photos", media / "birdfy" / "photos")


def test_visit_folder_names(media):
    assert st.valid_visit_folder("2026-12-20/101500_Robin_0123456789ab")
    assert not st.valid_visit_folder("../../etc/101500_Robin_0123456789ab")
    assert not st.valid_visit_folder("2026-12-20/x/101500_Robin_0123456789ab")


def test_size_text_of_nothing():
    assert st.size_text(0) == "0 MB" and st.size_text(1) == "0.1 MB"


def test_move_keeps_a_file_changed_after_copying(media, share):
    source, dest = st.archive_root("photo", None), st.archive_root("photo", "nas")
    original = save(source, CAM_A, "2026-12-20")
    relative = original.relative_to(source)
    with patch.object(st, "same_storage", return_value=False):
        temporary, length, conflict, stamp = st.stage_move(source, dest, relative, 0)
        original.write_bytes(b"z" * (MB + 10))  # changed meanwhile
        assert st.finish_move(source, dest, relative, temporary, length, stamp) == ("retry", 0)
    assert original.read_bytes() == b"z" * (MB + 10) and not (dest / relative).exists()


def test_photo_written_never_through_a_link(media, tmp_path_factory):
    root = st.archive_root("photo", None)
    folder = root / CAM_A / "2026-12-20" / "101500_robin_000000000001"
    folder.mkdir(parents=True)
    outside = tmp_path_factory.mktemp("outside") / "keep.txt"
    outside.write_text("keep")
    original = st._open_new
    def swapped(path):
        path.symlink_to(outside)  # put in place just before opening
        return original(path)
    with patch.object(st, "_open_new", swapped), pytest.raises(OSError):
        st.save_photo(root, folder, "0000000000000001.jpg", b"\xff\xd8\xffdata", 0)
    assert outside.read_text() == "keep"


def test_move_works_where_dates_cannot_be_set(media, share):
    source, dest = st.archive_root("photo", None), st.archive_root("photo", "nas")
    original = save(source, CAM_A, "2026-12-20")
    relative = original.relative_to(source)
    with patch.object(st, "same_storage", return_value=False), \
            patch.object(st.os, "utime", side_effect=PermissionError()):
        temporary, length, conflict, stamp = st.stage_move(source, dest, relative, 0)
        assert st.finish_move(source, dest, relative, temporary, length, stamp) == ("moved", MB)
    assert (dest / relative).exists() and not original.exists()


def test_mounts_with_spaces_are_found(media):
    from unittest.mock import mock_open
    line = f"36 25 0:32 / {media}/my\\040nas rw - cifs //x/y rw\n"
    with patch("builtins.open", mock_open(read_data=line)):
        assert st.is_mounted(media / "my nas")


def test_media_folder_may_be_a_link(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "media"
    link.symlink_to(real)
    with patch.object(st, "MEDIA", link):
        assert st.storage_available(st.archive_root("photo", None))


def test_saved_names_only_counts_media(media):
    root = st.archive_root("photo", None)
    photo = save(root, CAM_A, "2026-12-20")
    (photo.parent / f"{photo.stem}.tmp").write_bytes(b"x")
    assert st.saved_names(root, photo.parent, [photo.stem, "ffffffffffffffff"], st.PHOTO_EXTENSIONS) == {photo.stem}
    photo.unlink()
    assert st.saved_names(root, photo.parent, [photo.stem], st.PHOTO_EXTENSIONS) == set()


def test_share_mount_point_may_not_be_a_link(media, tmp_path_factory):
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    (media / "linked").symlink_to(elsewhere)
    with patch.object(st, "is_mounted", return_value=True):
        assert not st.storage_available(st.archive_root("photo", "linked"))


def test_a_photo_already_there_is_not_written_again(media):
    root = st.archive_root("photo", None)
    photo = save(root, CAM_A, "2026-12-20")
    assert st.save_photo(root, photo.parent, photo.name, b"other", 0) is False
    assert st.save_photo(root, photo.parent, "ffffffffffffffff.jpg", b"\xff\xd8\xffnew", 0) is True


def test_a_folder_that_cannot_be_read_is_not_empty(media):
    root = st.archive_root("photo", None)
    save(root, CAM_A, "2026-12-20")
    original = os.scandir
    def failing(path):
        if str(path).endswith("2026-12-20"):
            raise OSError(5, "I/O error")
        return original(path)
    with patch.object(st.os, "scandir", failing), pytest.raises(OSError):
        st.archive_files(root, st.PHOTO_EXTENSIONS)


def test_one_folder_removed_meanwhile_keeps_the_others(media):
    root = st.archive_root("photo", None)
    save(root, CAM_A, "2026-12-20", index=1)
    save(root, CAM_A, "2026-12-21", index=2)
    real_scandir = os.scandir

    class Entry:
        def __init__(self, entry):
            self._entry, self.name, self.path = entry, entry.name, entry.path
        def is_dir(self, follow_symlinks=True):
            if self.name == "2026-12-20":
                raise FileNotFoundError()
            return self._entry.is_dir(follow_symlinks=follow_symlinks)
        def __getattr__(self, name):
            return getattr(self._entry, name)

    class Listing:
        def __init__(self, path):
            self._it = real_scandir(path)
        def __enter__(self):
            return (Entry(entry) for entry in self._it)
        def __exit__(self, *args):
            self._it.close()

    with patch.object(st.os, "scandir", Listing):
        files = st.archive_files(root, st.PHOTO_EXTENSIONS)
    assert [path.parent.parent.name for path in files] == ["2026-12-21"]


def test_share_gone_before_listing_is_not_empty(media):
    root = st.archive_root("photo", None)
    with patch.object(st, "storage_available", side_effect=[True, False]), pytest.raises(OSError):
        st.archive_files(root, st.PHOTO_EXTENSIONS)
