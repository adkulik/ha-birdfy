"""The archive folders: where photos and videos are saved, and which files the limits remove.

Layout, below Home Assistant's media folder or a network share in it:

    birdfy/photos/<camera>/<day>/<HHMMSS>_<label>_<12 hex>/<16 hex>.<ext>
    birdfy/videos/<camera>/<day>/<HHMMSS>_<label>_<12 hex>/<16 hex>.mp4

Files saved to the Collection keep the same layout below birdfy/photos/collection (or
videos/collection); the limits never delete them.

<camera> is a short one-way ID, so serial numbers never appear in paths. Only files
whose folders and names match this exactly are ever counted, moved or deleted.
Everything here runs in the executor: it only touches the file system.
"""

from __future__ import annotations

from collections.abc import Collection
from contextlib import suppress
import filecmp
import os
from pathlib import Path
import re
import shutil
import time

# Home Assistant's own media folder ("/media" on Home Assistant OS, media_dirs'
# "local" folder elsewhere); set when the integration starts.
MEDIA = Path("/media")
FOLDER = "birdfy"
PHOTOS = "photos"
VIDEOS = "videos"
PHOTO_EXTENSIONS = frozenset({".jpg", ".png", ".webp"})
VIDEO_EXTENSIONS = frozenset({".mp4"})
# Saved favourites live in this folder inside each archive, on the same storage, so
# saving one is a rename. The limits never look inside it.
COLLECTION = "collection"

_CAMERA = re.compile(r"[a-f0-9]{10}")
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_VISIT = re.compile(r"\d{6}_[A-Za-z0-9_-]+_[a-f0-9]{12}")
_FILE = re.compile(r"[a-f0-9]{16}")


def set_media_folder(path: str | os.PathLike | None) -> None:
    """Use this folder as Home Assistant's media folder (where shares are mounted too)."""
    global MEDIA  # noqa: PLW0603
    if path:
        MEDIA = Path(path)


def valid_mount(name: str) -> bool:
    """A share's folder name in the media folder ("" is the media folder itself)."""
    return name == "" or (re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", name) is not None
                          and name != FOLDER and ".." not in name)


def archive_root(kind: str, mount: str | None) -> Path:
    """The photo ("photo") or video ("video") archive, locally or on a share."""
    base = MEDIA / mount if mount else MEDIA
    return base / FOLDER / (VIDEOS if kind == "video" else PHOTOS)


def storage_base(root: Path) -> Path:
    """The media folder or share an archive is on."""
    return root.parent.parent


def is_local(root: Path) -> bool:
    return storage_base(root) == MEDIA


def _sort_key(relative: Path) -> tuple[str, ...]:
    """Oldest first: by day and time of the visit, whatever the camera."""
    camera, day, visit, name = relative.parts[-4:]
    return day, visit[:6], camera, visit, name


def _moment(path: Path) -> str:
    """When a saved file's visit happened, as "YYYY-MM-DD/HHMMSS" in local time."""
    return f"{path.parent.parent.name}/{path.parent.name[:6]}"


def _day(path: Path) -> str:
    return path.parent.parent.name


def mount_points() -> list[str]:
    """Where things are mounted, as /proc/self/mountinfo lists them (spaces unescaped)."""
    with open("/proc/self/mountinfo", encoding="utf-8") as mountinfo:
        return [re.sub(r"\\([0-7]{3})", lambda found: chr(int(found.group(1), 8)), fields[4])
                for fields in (line.split() for line in mountinfo) if len(fields) > 4]


def is_mounted(base: Path) -> bool:
    """Whether a share is mounted at base (an empty mount point is not a share)."""
    try:
        points = mount_points()
    except OSError:
        return base.is_mount()
    # The media folder may be reached through a link: its mounts are listed by the real path.
    real = Path(os.path.realpath(base.parent)) / base.name
    return str(base) in points or str(real) in points


def valid_visit_folder(folder: object) -> bool:
    """A stored visit folder ("YYYY-MM-DD/HHMMSS_label_id") as the archive makes them."""
    if not isinstance(folder, str) or folder.count("/") != 1:
        return False
    day, visit = folder.split("/")
    return bool(_DAY.fullmatch(day) and _VISIT.fullmatch(visit))


def size_text(size: float) -> str:
    """"512.0 MB", "3.4 GB", "120 GB" or "1.2 TB"."""
    gib = 1024**3
    if size >= 1000 * gib:
        return f"{size / 1024**4:.1f} TB"
    if size >= 10 * gib:
        return f"{size / gib:.0f} GB"
    if size >= 0.1 * gib:
        return f"{size / gib:.1f} GB"
    if size <= 0:
        return "0 MB"
    return f"{max(size / 1024**2, 0.1):.1f} MB"


def saved_names(root: Path, folder: Path, names: list[str], extensions) -> set[str]:
    """Which of a visit's saved files (by name, without extension) are still there,
    in its folder or in the Collection. Raises OSError if the storage doesn't answer."""
    require_storage(root)
    found: set[str] = set()
    places = [folder]
    if not (root / COLLECTION).is_symlink():
        places.append(root / COLLECTION / folder.relative_to(root))
    for place in places:
        if not _linked(root, place) and place.is_dir():
            found |= {path.stem for path in place.iterdir()
                      if path.stem in names and path.suffix in extensions and plain_file(path)}
    require_storage(root)  # an empty folder from a share that just went away proves nothing
    return found


def _open_new(path: Path) -> int:
    """A new file to write, never through a link put in its place (where the system can tell)."""
    return os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
                   | getattr(os, "O_BINARY", 0), 0o644)


def storage_available(root: Path) -> bool:
    """Require an actual mount for a share; never create its mount point.

    A share that stopped answering can raise an error even here: it is unavailable.
    """
    base = storage_base(root)
    try:
        # The media folder itself may be a link (as Home Assistant is set up); a share's
        # mount point, and the archive's own folders, never.
        if not base.is_dir() or (base != MEDIA and base.is_symlink()) or root.is_symlink() or root.parent.is_symlink():
            return False
        if base != MEDIA and not is_mounted(base):
            return False
        return os.access(base, os.W_OK)
    except OSError:
        return False


def require_storage(root: Path) -> None:
    if not storage_available(root):
        raise OSError("Archive storage is unavailable")


def storage_free(root: Path) -> int:
    require_storage(root)
    return shutil.disk_usage(storage_base(root)).free


def is_media_name(relative: str, extensions) -> bool:
    """True for "<camera>/<day>/<visit>/<file>" exactly as the archive writes it."""
    parts = relative.split("/") if isinstance(relative, str) else []
    return (
        len(parts) == 4
        and _CAMERA.fullmatch(parts[0]) is not None
        and _DAY.fullmatch(parts[1]) is not None
        and _VISIT.fullmatch(parts[2]) is not None
        and _FILE.fullmatch(Path(parts[3]).stem) is not None
        and Path(parts[3]).suffix in extensions
    )


def plain_file(path: Path) -> bool:
    """A real file, with no link on the way to it inside the archive."""
    return (path.is_file() and not path.is_symlink() and not path.parent.is_symlink()
            and not path.parent.parent.is_symlink() and not path.parent.parent.parent.is_symlink())


def _folders(path: Path, pattern: re.Pattern[str]) -> list[Path]:
    """The folders in path whose names match (links never followed)."""
    found: list[Path] = []
    try:
        with os.scandir(path) as entries:
            for entry in entries:
                try:
                    if pattern.fullmatch(entry.name) and entry.is_dir(follow_symlinks=False):
                        found.append(Path(entry.path))
                except FileNotFoundError:
                    continue  # just this one removed meanwhile
    except FileNotFoundError:  # removed meanwhile (whether the storage went is checked after)
        return []
    return found


def _visit_files(base: Path, cameras: Collection[str] | None = None) -> list[Path]:
    """Everything in base's camera/day/visit folders (with cameras, only theirs). Unlike
    Path.glob, a folder that can't be read raises OSError, so a share that stops
    answering never looks empty."""
    found: list[Path] = []
    for camera in _folders(base, _CAMERA):
        if cameras is not None and camera.name not in cameras:
            continue  # another Birdfy account's camera
        for day in _folders(camera, _DAY):
            for visit in _folders(day, _VISIT):
                try:
                    with os.scandir(visit) as entries:
                        found.extend(Path(entry.path) for entry in entries)
                except FileNotFoundError:
                    continue
    return found


def archive_files(root: Path, extensions, base: Path | None = None, *,
                  cameras: Collection[str] | None = None) -> list[Path]:
    """The archive's own saved files, oldest first (with base, those below it; with
    cameras, only those of these camera folders)."""
    require_storage(root)
    base = base or root
    if not base.is_dir() or base.is_symlink():
        require_storage(root)  # not there because the share just went away?
        return []
    found = [
        path for path in _visit_files(base, cameras)
        if path.suffix in extensions and _FILE.fullmatch(path.stem) and plain_file(path)
    ]
    require_storage(root)  # an empty walk of a share that just went away proves nothing
    return sorted(found, key=lambda path: _sort_key(path.relative_to(base)))


def collection_files(root: Path, extensions, *, cameras: Collection[str] | None = None) -> list[Path]:
    return archive_files(root, extensions, root / COLLECTION, cameras=cameras)


def _sizes(root: Path, files: list[Path]) -> list[tuple[Path, int]]:
    """(file, size) for files still there: one removed meanwhile is just skipped."""
    found = []
    for path in files:
        try:
            found.append((path, path.stat().st_size))
        except FileNotFoundError:
            require_storage(root)  # gone because the storage went: that's an error
    return found


def prune_plan(root: Path, extensions, cutoff: str | None, limit: int, *, cameras: Collection[str] | None = None):
    """Which files the limits remove: expired ones, then the oldest until the budget fits.

    cutoff is the first day to keep ("YYYY-MM-DD") or None; limit is bytes, 0 for none.
    """
    expired: list[tuple[Path, int]] = []
    retained: list[tuple[Path, int]] = []
    for path, size in _sizes(root, archive_files(root, extensions, cameras=cameras)):
        (expired if cutoff and _day(path) < cutoff else retained).append((path, size))
    total = sum(size for _, size in retained)
    over = []
    for item in retained:
        if not limit or total <= limit:
            break
        over.append(item)
        total -= item[1]
    return expired + over, retained[len(over):]


def _nothing_saved(root: Path) -> bool:
    """No local media folder or no archive yet: nothing to count or delete."""
    if is_local(root) and not MEDIA.exists():
        return True
    require_storage(root)  # an unavailable share can't be checked: OSError
    if root.is_dir():
        return False
    require_storage(root)  # missing because the share just went away?
    return True


def prune_preview(root: Path, extensions, cutoff: str | None, limit: int, *,
                  cameras: Collection[str] | None = None) -> tuple[int, int]:
    """How many files, and how many bytes, new limits would permanently delete."""
    if _nothing_saved(root):
        return 0, 0
    removed, _ = prune_plan(root, extensions, cutoff, limit, cameras=cameras)
    return len(removed), sum(size for _, size in removed)


def prune_media(root: Path, extensions, cutoff: str | None, limit: int, *, cameras: Collection[str] | None = None):
    """Remove expired files, then the oldest until the limit fits.

    Returns the bytes and number of files kept, and when the oldest one kept was taken.
    """
    removed, retained = prune_plan(root, extensions, cutoff, limit, cameras=cameras)
    for path, _ in removed:
        require_storage(root)
        try:
            path.unlink()
        except FileNotFoundError:
            continue
        tidy(path.parent, root)
    return sum(size for _, size in retained), len(retained), _moment(retained[0][0]) if retained else None


def archive_usage(root: Path, extensions, *, cameras: Collection[str] | None = None):
    """Bytes and number of files under the limits, and when the oldest was taken."""
    if _nothing_saved(root):
        return 0, 0, None
    found = _sizes(root, archive_files(root, extensions, cameras=cameras))
    return sum(size for _, size in found), len(found), _moment(found[0][0]) if found else None


def collection_usage(root: Path, extensions, *, cameras: Collection[str] | None = None) -> tuple[int, int]:
    """How many files the Collection holds, and how many bytes."""
    if _nothing_saved(root):
        return 0, 0
    found = _sizes(root, collection_files(root, extensions, cameras=cameras))
    return len(found), sum(size for _, size in found)


def tidy(folder: Path, stop: Path) -> None:
    """Remove folders left empty, up to (not including) stop."""
    while folder != stop and stop in folder.parents:
        try:
            folder.rmdir()
        except OSError:
            return
        folder = folder.parent


def _tidy_stop(root: Path, path: Path) -> Path:
    return root / COLLECTION if path.relative_to(root).parts[0] == COLLECTION else root


def deletable(root: Path, extensions, collection: bool, *, cameras: Collection[str] | None = None) -> list[Path]:
    """The saved files Delete saved media would remove, with or without the Collection."""
    files = archive_files(root, extensions, cameras=cameras)
    if collection:
        files += collection_files(root, extensions, cameras=cameras)
    return files


def delete_preview(root: Path, extensions, collection: bool, *,
                   cameras: Collection[str] | None = None) -> tuple[int, int]:
    """How many files, and how many bytes, Delete saved media would remove."""
    if _nothing_saved(root):
        return 0, 0
    found = _sizes(root, deletable(root, extensions, collection, cameras=cameras))
    return len(found), sum(size for _, size in found)


class PartlyDeleted(OSError):
    """The storage stopped answering partway: some files were already deleted."""

    def __init__(self, count: int, size: int) -> None:
        super().__init__("Archive storage became unavailable while deleting")
        self.count = count
        self.size = size


def delete_saved(root: Path, extensions, collection: bool, only: list[str] | None = None, *,
                 cameras: Collection[str] | None = None) -> tuple[int, int]:
    """Permanently delete the archive's own saved files; returns (count, bytes).

    Only files whose folder and name match what the archive writes are removed, and
    the folders left empty. A file removed meanwhile is skipped; if the storage stops
    answering partway, PartlyDeleted says how much was already gone. With only (paths
    relative to root), just those are deleted: the files the user confirmed.
    """
    if _nothing_saved(root):
        return 0, 0
    count = size = 0
    try:
        wanted = None if only is None else set(only)
        for path in deletable(root, extensions, collection, cameras=cameras):
            if wanted is not None and path.relative_to(root).as_posix() not in wanted:
                continue
            require_storage(root)
            try:
                info = path.stat()
                length = info.st_size
                path.unlink()
            except FileNotFoundError:
                require_storage(root)
                continue
            count += 1
            size += length
            tidy(path.parent, _tidy_stop(root, path))
    except OSError as err:
        if count:
            raise PartlyDeleted(count, size) from err
        raise
    return count, size


def _unfinished(root: Path) -> re.Pattern[str]:
    if root.name == VIDEOS:
        return re.compile(r"[a-f0-9]{16}\.part")
    photos = "|".join(re.escape(extension[1:]) for extension in sorted(PHOTO_EXTENSIONS))
    return re.compile(rf"[a-f0-9]{{16}}\.(?:{photos})\.tmp")


def leftovers(root: Path, *, cameras: Collection[str] | None = None,
              busy: Collection[str] = ()) -> list[Path]:
    """Unfinished downloads or moves in the archive's own visit folders.

    Photos are written as "<16 hex>.<ext>.tmp" and videos as "<16 hex>.part" before
    being renamed; a restart can leave one behind.
    """
    if _nothing_saved(root):
        return []
    unfinished = _unfinished(root)
    found = []
    collection = root / COLLECTION
    bases = [root] + ([collection] if collection.is_dir() and not collection.is_symlink() else [])
    for base in bases:
        found += [path for path in _visit_files(base, cameras)
                  if unfinished.fullmatch(path.name) and str(path) not in busy and plain_file(path)]
    require_storage(root)
    return found


def remove_leftovers(root: Path, *, cameras: Collection[str] | None = None,
                     busy: Collection[str] = ()) -> tuple[int, int, int]:
    """Remove unfinished files left by a restart; returns (count, bytes, skipped).

    Raises OSError if the storage itself stops answering; a single file that can't be
    removed (no permission, say) is skipped and counted so the rest still go.
    """
    count = size = skipped = 0
    for path in leftovers(root, cameras=cameras, busy=busy):
        if str(path) in busy:
            continue  # being written right now (for another Birdfy account)
        require_storage(root)
        try:
            length = path.stat().st_size
            path.unlink()
        except OSError as err:
            require_storage(root)  # storage gone: let the caller try again later
            if not isinstance(err, FileNotFoundError):
                skipped += 1
            continue
        count += 1
        size += length
        tidy(path.parent, _tidy_stop(root, path))
    return count, size, skipped


# Moving saved files to a new location ------------------------------------------------


class NoRoom(OSError):
    """The new location is too full to take the next file."""


class SameStorage(ValueError):
    """Two archive locations that are really one storage (two mounts of one share, say)."""


def roots_ok(source: Path, dest: Path) -> bool:
    """Both are archives of one kind in the media folder or a share in it, distinct."""

    def placed(root: Path) -> bool:
        base = storage_base(root)
        return (root.is_absolute() and ".." not in root.parts and root.name in (PHOTOS, VIDEOS)
                and root.parent.name == FOLDER
                and (base == MEDIA or (base.parent == MEDIA and valid_mount(base.name))))

    return (placed(source) and placed(dest) and dest.name == source.name and source != dest
            and source not in dest.parents and dest not in source.parents)


def same_storage(source: Path, dest: Path) -> bool:
    """True when two archive locations are the same folder underneath.

    Two mounts of one share have different device numbers, so a probe file is written
    at one and looked for at the other.
    """
    one, other = storage_base(source), storage_base(dest)
    if one.exists() and other.exists() and os.path.samefile(one, other):
        return True
    # Raises OSError if the probe can't be written: then it can't be told, and nothing moves.
    probe = other / f".birdfy_probe_{os.getpid()}_{time.time_ns()}"
    os.close(os.open(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o644))
    try:
        return (one / probe.name).exists()
    finally:
        probe.unlink(missing_ok=True)


def move_size(source: Path, extensions, *, cameras: Collection[str] | None = None) -> tuple[int, int]:
    """Files and bytes a move would take from source: the archive and its Collection."""
    if _nothing_saved(source):
        return 0, 0
    found = _sizes(source, archive_files(source, extensions, cameras=cameras)
                   + collection_files(source, extensions, cameras=cameras))
    return len(found), sum(size for _, size in found)


def move_list(source: Path, dest: Path, extensions, *, cameras: Collection[str] | None = None) -> list[Path]:
    """The files to move, relative to source; raises SameStorage, ValueError or OSError."""
    if not roots_ok(source, dest):
        raise ValueError("Not two archive locations")
    require_storage(source)
    require_storage(dest)
    if same_storage(source, dest):
        raise SameStorage("Both locations are the same storage")
    files = archive_files(source, extensions, cameras=cameras) + collection_files(source, extensions, cameras=cameras)
    return [path.relative_to(source) for path in files]


def _move_places(source: Path, dest: Path, relative: Path):
    """The file, where it goes, and where its twin would be (in or out of the Collection)."""
    collected = relative.parts[0] == COLLECTION
    plain = Path(*relative.parts[1:]) if collected else relative
    other = dest / plain if collected else dest / COLLECTION / plain
    return source / relative, dest / relative, other, collected


def _linked(base: Path, target: Path) -> bool:
    """A link anywhere between the archive folder and target."""
    folder = target
    while folder != base and base in folder.parents:
        if folder.is_symlink():
            return True
        folder = folder.parent
    return base.is_symlink()


def _copy_synced(path: Path, temporary: Path) -> None:
    """Copy a file and make sure it's on disk; leaves nothing behind if it fails."""
    try:
        reading = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
        with os.fdopen(reading, "rb") as source, os.fdopen(_open_new(temporary), "wb") as target:
            shutil.copyfileobj(source, target, 1024 * 1024)
            target.flush()
            os.fsync(target.fileno())
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def temporary_name(target: Path) -> Path:
    """Where a file is written before it's complete (the names leftovers() looks for)."""
    if target.parent.parent.parent.parent.name == VIDEOS or target.suffix == ".mp4":
        return target.with_name(target.stem + ".part")
    return target.with_name(target.name + ".tmp")


def stage_move(source: Path, dest: Path, relative: Path, reserve: int):
    """Copy one file to a temporary name at the new location, without the file lock.

    Returns (temporary or None, size, conflict, stamp). None when there's nothing to
    copy: the file is gone, changed while copying, or something is already at its
    place (decided in finish_move). conflict is True when the file can't be moved at
    all (a link on the way, say). stamp (the original's size and modified time when
    copied) lets finish_move tell whether it changed since.
    """
    require_storage(source)
    require_storage(dest)
    path, target, other, _ = _move_places(source, dest, relative)
    if not plain_file(path) or _linked(source, path.parent):
        if path.exists() or path.is_symlink():
            return None, 0, True, None
        require_storage(source)
        return None, 0, False, None  # gone
    before = path.stat()
    length = before.st_size
    if target.exists() or target.is_symlink() or other.exists() or other.is_symlink():
        return None, length, False, None
    if shutil.disk_usage(storage_base(dest)).free < reserve + length:
        raise NoRoom("Not enough free space at the new location")
    temporary = temporary_name(target)
    for attempt in range(2):
        if _linked(dest, target.parent):
            return None, length, True, None
        target.parent.mkdir(parents=True, exist_ok=True)
        if _linked(dest, target.parent):
            return None, length, True, None
        if temporary.is_symlink() or (temporary.exists() and not plain_file(temporary)):
            return None, length, True, None
        try:
            _copy_synced(path, temporary)
            break
        except FileNotFoundError:
            if not path.exists():
                require_storage(source)
                return None, length, False, None  # removed meanwhile
            if attempt:
                raise
            # the new folder was tidied away meanwhile (another account's file there went)
    require_storage(dest)
    try:
        after = path.stat()
    except FileNotFoundError:
        temporary.unlink(missing_ok=True)
        require_storage(source)
        return None, length, False, None  # removed while copying
    stamp = (after.st_size, after.st_mtime_ns)
    if stamp != (before.st_size, before.st_mtime_ns) or temporary.stat().st_size != length:
        temporary.unlink(missing_ok=True)  # changed while copying: next time
        return None, length, False, None
    with suppress(OSError):
        # Keep the original's date where the storage allows it (not needed for the move).
        os.utime(temporary, ns=(after.st_atime_ns, after.st_mtime_ns))
    return temporary, length, False, stamp


def finish_move(source: Path, dest: Path, relative: Path, temporary: Path | None, length: int,
                stamp: tuple[int, int] | None = None):
    """Under the file lock: put a copied file in place, then delete the original.

    Returns ("moved", bytes copied), ("conflict", 0), ("skipped", 0) when the file is
    gone, or ("retry", 0) when it should be tried again later. A twin already at the
    new location with the same contents just lets the original go; a different one
    is left alone with the original (a conflict).
    """
    require_storage(source)
    require_storage(dest)
    path, target, other, collected = _move_places(source, dest, relative)

    def discard() -> None:
        if temporary is not None:
            temporary.unlink(missing_ok=True)

    def let_go() -> None:
        path.unlink()
        tidy(path.parent, source / COLLECTION if collected else source)

    if not plain_file(path) or _linked(source, path.parent):
        discard()
        if path.exists() or path.is_symlink():
            return ("conflict", 0)
        require_storage(source)  # gone, or the share went away?
        return ("skipped", 0)
    for twin in (target, other):
        if twin.exists() or twin.is_symlink():
            discard()
            if not _linked(dest, twin) and not (twin.exists() or twin.is_symlink()):
                require_storage(dest)  # gone meanwhile, or the share went away?
                return "retry", 0
            before = path.stat()
            if (_linked(dest, twin) or not plain_file(twin) or twin.stat().st_size != length
                    or not filecmp.cmp(path, twin, shallow=False)):
                return "conflict", 0  # a different file: both are kept
            after = path.stat()
            if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns) or (
                    stamp is not None and (after.st_size, after.st_mtime_ns) != stamp):
                return "retry", 0  # the original changed meanwhile: compared again next time
            if twin is other and collected:
                # Saved to the Collection at the old place: keep it in the Collection here.
                if _linked(dest, target.parent):
                    return "conflict", 0
                target.parent.mkdir(parents=True, exist_ok=True)
                if _linked(dest, target.parent):
                    return "conflict", 0
                os.replace(other, target)
                tidy(other.parent, dest)
            let_go()
            return "moved", 0
    if temporary is None:
        return "retry", 0  # its place was taken, or the file changed, while copying: next time
    if _linked(dest, target.parent) or _linked(dest, temporary):
        discard()
        return "conflict", 0
    if not plain_file(temporary):
        if temporary.exists() or temporary.is_symlink():
            discard()
            return "conflict", 0
        require_storage(dest)  # the copy is gone, or the share went away?
        return "retry", 0
    now = path.stat()
    if stamp is None or (now.st_size, now.st_mtime_ns) != stamp:
        discard()
        return "retry", 0  # the original changed since it was copied (both on its own storage)
    os.replace(temporary, target)
    _sync_folder(target.parent)
    let_go()
    return "moved", length


def _sync_folder(folder: Path) -> None:
    """Make a rename in folder last; some network storage can't, which is fine."""
    try:
        handle = os.open(folder, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(handle)
    except OSError:
        pass
    finally:
        os.close(handle)


def combined_preview(roots: list[Path], extensions, cutoff: str | None, limit: int, *,
                     cameras: Collection[str] | None = None) -> tuple[int, int]:
    """What new limits would delete once the files of several locations are together."""
    sized: dict[Path, tuple[Path, int]] = {}
    for root in roots:
        if _nothing_saved(root):
            continue
        for path, length in _sizes(root, archive_files(root, extensions, cameras=cameras)):
            sized.setdefault(path.relative_to(root), (path, length))
    expired, retained = [], []
    for relative in sorted(sized, key=_sort_key):
        path, length = sized[relative]
        (expired if cutoff and _day(path) < cutoff else retained).append(length)
    total = sum(retained)
    over = []
    for length in retained:
        if not limit or total <= limit:
            break
        over.append(length)
        total -= length
    return len(expired) + len(over), sum(expired) + sum(over)


# Writing downloads ---------------------------------------------------------------------


def _collected(root: Path, target: Path) -> Path | None:
    """The same file already saved to the Collection, if it is."""
    kept = root / COLLECTION / target.relative_to(root)
    if not (root / COLLECTION).is_symlink() and plain_file(kept):
        return kept
    return None


def save_photo(root: Path, folder: Path, filename: str, data: bytes, reserve: int) -> bool:
    """Write one photo (through a temporary name); False when it was already there
    (in its folder or the Collection)."""
    require_storage(root)
    target = folder / filename
    if _collected(root, target) is not None:
        return False
    if _linked(root, folder):
        raise OSError("A link in the archive folder")
    if plain_file(target):
        return False
    if shutil.disk_usage(storage_base(root)).free < reserve + len(data):
        raise NoRoom("Not enough free space for the archive")
    folder.mkdir(parents=True, exist_ok=True)
    if _linked(root, folder):
        raise OSError("A link in the archive folder")
    temporary = temporary_name(target)
    if temporary.is_symlink() or (temporary.exists() and not plain_file(temporary)):
        raise OSError("A link in the archive folder")
    try:
        with os.fdopen(_open_new(temporary), "wb") as output:
            output.write(data)
        require_storage(root)
        os.replace(temporary, target)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return True


def prepare_video(root: Path, folder: Path, filename: str) -> tuple[Path, Path | None]:
    """Where a clip goes and the temporary file it's written to first (emptied).

    No temporary file when the clip is already saved, here or in the Collection.
    """
    require_storage(root)
    target = folder / filename
    if (kept := _collected(root, target)) is not None:
        return kept, None
    if plain_file(target):
        return target, None
    if _linked(root, folder):
        raise OSError("A link in the archive folder")
    folder.mkdir(parents=True, exist_ok=True)
    temporary = temporary_name(target)
    if _linked(root, temporary) or (temporary.exists() and not plain_file(temporary)):
        raise OSError("A link in the archive folder")
    # Made empty at once, so the folder is never empty (tidied away) while waiting for Birdfy.
    os.close(_open_new(temporary))
    return target, temporary


def write_chunk(root: Path, temporary: Path, chunk: bytes, reserve: int) -> None:
    """Add a piece of a clip, unless the storage is about full."""
    require_storage(root)
    if shutil.disk_usage(storage_base(root)).free < reserve + len(chunk):
        raise NoRoom("Not enough free space for the archive")
    if _linked(root, temporary):
        raise OSError("A link in the archive folder")
    # Never through a link put in its place meanwhile (where the system can tell).
    handle = os.open(temporary, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_BINARY", 0), 0o644)
    with os.fdopen(handle, "ab") as output:
        output.write(chunk)


def commit_video(root: Path, temporary: Path, target: Path, size: int) -> str | None:
    """Put a finished clip in place; None (and nothing kept) if it came out the wrong size."""
    require_storage(root)
    if _linked(root, temporary) or not plain_file(temporary):
        raise OSError("A link in the archive folder")
    if temporary.stat().st_size != size:
        temporary.unlink(missing_ok=True)
        return None
    if (kept := _collected(root, target)) is not None:
        temporary.unlink(missing_ok=True)
        tidy(temporary.parent, root)
        return str(kept.relative_to(root).as_posix())
    os.replace(temporary, target)
    return str(target.relative_to(root).as_posix())


def discard(root: Path, temporary: Path) -> None:
    """Remove an unfinished clip, if the storage still answers."""
    if storage_available(root) and not _linked(root, temporary.parent):
        temporary.unlink(missing_ok=True)
        tidy(temporary.parent, root)


# The Collection and the gallery --------------------------------------------------------


def collected(root: Path, relative: str) -> bool:
    """Where a saved file is now: True in the Collection, False outside it.

    relative is its place outside the Collection, "<camera>/<day>/<visit>/<file>".
    Raises FileNotFoundError if it's in neither, ValueError for a link.
    """
    require_storage(root)
    inside, outside = root / COLLECTION / relative, root / relative
    if _linked(root, inside.parent) or _linked(root, outside.parent):
        raise ValueError("A link in the archive folder")
    if plain_file(inside):
        return True
    if plain_file(outside):
        return False
    require_storage(root)  # not there because the share just went away?
    raise FileNotFoundError(relative)


def collect(root: Path, relative: str, into: bool) -> None:
    """Move a saved file into the Collection (into=True) or back out of it.

    Both places are on the same storage, so the file is renamed: instant, and never
    half a file. Raises FileNotFoundError if it isn't where it should be, and
    FileExistsError if the other place is taken.
    """
    require_storage(root)
    inside, outside = root / COLLECTION / relative, root / relative
    source, target = (outside, inside) if into else (inside, outside)
    if _linked(root, source.parent) or _linked(root, target.parent):
        raise ValueError("A link in the archive folder")
    if not plain_file(source):
        raise FileNotFoundError(relative)
    if target.exists() or target.is_symlink():
        raise FileExistsError(relative)
    target.parent.mkdir(parents=True, exist_ok=True)
    if _linked(root, target.parent):  # a link put in place meanwhile
        raise ValueError("A link in the archive folder")
    require_storage(root)
    os.rename(source, target)
    tidy(source.parent, root if into else root / COLLECTION)


def past_limit(root: Path, extensions, relative: str, cutoff: str | None, limit: int, *,
               cameras: Collection[str] | None = None, plan_cutoff: str | None = None) -> str | None:
    """Whether the limits would delete this Collection file once taken out of it:
    "age", "space" or None.

    Age goes by cutoff; space by the files the limits would keep, which go by
    plan_cutoff (the limits leave age aside until the clock is checked). While they
    do, a file past both limits is "space": the next scan deletes it for that."""
    require_storage(root)
    kept = root / COLLECTION / relative
    if _linked(root, kept.parent) or not plain_file(kept):
        raise FileNotFoundError(relative)
    old = bool(cutoff and _day(kept) < cutoff)
    if old and plan_cutoff == cutoff:
        return "age"
    if not limit:
        return "age" if old else None
    # As the limits will see it: every file outside the Collection, plus this one.
    _, retained = prune_plan(root, extensions, plan_cutoff, 0, cameras=cameras)
    items = sorted([(path.relative_to(root), size) for path, size in retained]
                   + [(Path(relative), kept.stat().st_size)], key=lambda item: _sort_key(item[0]))
    total = sum(size for _, size in items)
    for path, size in items:
        if total <= limit:
            break
        if path == Path(relative):
            return "space"
        total -= size
    return "age" if old else None


def remove_saved(root: Path, relative: str) -> None:
    """Delete one saved file outside the Collection, and the folders it leaves empty."""
    require_storage(root)
    path = root / relative
    if _linked(root, path.parent) or not plain_file(path):
        raise FileNotFoundError(relative)
    path.unlink()
    tidy(path.parent, root)


def gallery_files(root: Path, extensions, *, cameras: Collection[str] | None = None,
                  collection_only: bool = False) -> list[tuple[str, bool]]:
    """The saved files the gallery shows, oldest first: each one's place outside the
    Collection ("<camera>/<day>/<visit>/<file>"), and whether it's in the Collection."""
    if _nothing_saved(root):
        return []
    kept = [(path.relative_to(root / COLLECTION).as_posix(), True)
            for path in collection_files(root, extensions, cameras=cameras)]
    if collection_only:
        return kept
    plain = [(path.relative_to(root).as_posix(), False) for path in archive_files(root, extensions, cameras=cameras)]
    return sorted(plain + kept, key=lambda item: _sort_key(Path(item[0])))


def poster(root: Path, visit: str, names: Collection[str]) -> str | None:
    """A saved photo of a visit ("<camera>/<day>/<visit>"), as its path below root
    (in the Collection or not), to show before its clip plays; None if there's none."""
    if not storage_available(root):
        return None
    for place in (root / visit, root / COLLECTION / visit):
        if _linked(root, place) or not place.is_dir():
            continue
        found = sorted(path for path in place.iterdir()
                       if path.stem in names and path.suffix in PHOTO_EXTENSIONS and plain_file(path))
        if found:
            return found[0].relative_to(root).as_posix()
    return None


def media_path(root: Path) -> str | None:
    """Where root is inside Home Assistant's media folder ("birdfy/photos" or
    "<storage>/birdfy/photos"), for media source links; None if it isn't in it."""
    try:
        return root.relative_to(MEDIA).as_posix()
    except ValueError:
        return None
