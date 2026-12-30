"""Saving Birdfy photos and videos in Home Assistant's media folder or on a share.

The archive notes every visit, motion event and animal visit it is shown (by the poll,
and by the visit history's imports and catch-ups), and downloads the media of the
ones that are wanted in the background, a few at each scan, newest first. Links are
always fetched fresh and never stored or logged. What it keeps in its own store is
only enough to know what is still to be saved: no links and no media.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from functools import partial
import hashlib
import logging
import math
import re
import time
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from aiohttp import ClientError, ClientResponseError, ClientTimeout
from homeassistant.components import persistent_notification
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.helpers.translation import async_get_translations
from homeassistant.util import dt as dt_util

from . import archive_storage as storage
from .api import (
    FALLBACK_DOMAIN,
    GENERIC_LABELS,
    NEST_LABEL,
    PRIMARY_DOMAIN,
    BirdfyAuthError,
    BirdfyError,
    BirdfyEvent,
    _swap_domain,
)
from .const import (
    ARCHIVE_DEFAULTS,
    CONF_PHOTO_DAYS,
    CONF_PHOTO_LIMIT,
    CONF_PHOTO_LOCATION,
    CONF_SAVE_ANIMALS,
    CONF_SAVE_MOTION,
    CONF_SAVE_PHOTOS,
    CONF_SAVE_VIDEOS,
    CONF_VIDEO_DAYS,
    CONF_VIDEO_LIMIT,
    CONF_VIDEO_LOCATION,
    DOMAIN,
    LOW_FREE_SPACE,
    STOP_FREE_SPACE,
)
from .gallery import Source, Visit, media_link
from .history import _species_labels
from .species import translate

if TYPE_CHECKING:
    from .coordinator import BirdfyCoordinator

_LOGGER = logging.getLogger(__name__)

GIB = 1024**3
SCAN_INTERVAL = timedelta(minutes=2)
FIRST_SCAN_DELAY = 30  # seconds after start, so the start itself stays quick
PHOTOS_PER_SCAN = 12
VIDEOS_PER_SCAN = 3
# Birdfy requests for finding earlier visits, per scan: an event page counts 1, a
# nest box's story list 2, and a story's recordings 4 (they can span several pages).
LOOKUPS_PER_SCAN = 12
STORY_LIST_COST = 2  # each page of a story's recordings costs one
STORY_READ_PAGES = 200  # a story longer than this can't tell that a recording is missing
STORY_READS_KEPT = 20  # story reads kept at most (the least recently used go first)
EVENT_PAGE_SIZE = 100
EVENT_LOOKUP_PAGES = 5  # a busier minute than this can't tell that a visit is missing
LOOKUP_WINDOW_MS = 60_000
# Birdfy keeps media for a limited time (about 30 days on most plans); older visits
# are never looked up, and the archive forgets what it noted about them.
EARLIER_DAYS = 60
FORGET_AFTER = timedelta(days=EARLIER_DAYS + 7)
MAX_PHOTO_SIZE = 30 * 1024 * 1024
PHOTO_TIMEOUT = ClientTimeout(total=30)
VIDEO_TIMEOUT = ClientTimeout(total=None, connect=30, sock_read=60)
# Links refused this many times (each time fresh) mean the media is gone at Birdfy.
MEDIA_GONE_ATTEMPTS = 5
EMPTY_ATTEMPTS = 3  # no links at all this many times: nothing to save
NOT_FOUND_ATTEMPTS = 3  # an earlier visit Birdfy no longer lists
EVENT_CACHE = 3000
STORY_LIST_SECONDS = 3600
STORY_MOMENTS_SECONDS = 600  # a recording's file links are fresh for a while only
STORY_LISTED_AFTER = 120  # seconds: by then a recording is listed in its story
# After a try that saved nothing, a visit waits this long (more each time) before the next.
RETRY_DELAYS = (300, 900, 3600, 21600)
SHARE_WARNING_AFTER = timedelta(days=1)
MOVE_SECONDS_PER_SCAN = 90
# Applying the limits reads the whole archive. With nothing saved since and the same
# limits, only this often (seconds): a share's disks aren't kept busy by every scan.
IDLE_PRUNE_SECONDS = 6 * 3600
GALLERY_SECONDS = 60  # the gallery's list of saved files is read again after this, at most
# Deleting by age needs a clock that is right: it is checked against Birdfy's servers.
CLOCK_TOLERANCE = timedelta(days=1)
CLOCK_JUMP = timedelta(hours=1)
SERVER_TIME_CHECK = timedelta(hours=12)
SERVER_TIME_MAX_AGE = timedelta(days=1)
SERVER_TIME_RETRY = timedelta(minutes=10)

KINDS = ("photo", "video")
_RANK = {"motion": 0, "animal": 1, "bird": 2}


def _store_key(entry_id: str) -> str:
    return f"{DOMAIN}.archive.{entry_id}"


async def async_remove_archive(hass: HomeAssistant, entry_id: str) -> None:
    """Forget what the archive noted when the integration is removed (files stay)."""
    await Store(hass, 1, _store_key(entry_id)).async_remove()
    for kind in KINDS:
        for issue in (f"archive_space_{kind}", f"archive_share_{kind}"):
            ir.async_delete_issue(hass, DOMAIN, f"{issue}_{entry_id}")
        persistent_notification.async_dismiss(hass, f"{DOMAIN}_move_{kind}_{entry_id}")


def camera_folder(serial: str) -> str:
    """A short one-way camera ID, so serial numbers never appear in paths."""
    return hashlib.sha256(f"camera:{serial}".encode()).hexdigest()[:10]


def _camera_of(relative: Any) -> str:
    """The camera folder of a saved file's path (relative to its location)."""
    parts = relative.parts
    return parts[1] if parts[0] == storage.COLLECTION and len(parts) > 1 else parts[0]


class ArchiveBusy(Exception):
    """Saved files are being moved, or the archive is stopping: try again later."""


def _camera_claims(values: Any) -> dict[str, float]:
    """Camera folder -> when this account began saving for it (stored, so checked)."""
    if not isinstance(values, dict):
        return {}
    return {
        folder: float(when) for folder, when in values.items()
        if isinstance(folder, str) and re.fullmatch(r"[a-f0-9]{10}", folder)
        and isinstance(when, (int, float)) and not isinstance(when, bool) and math.isfinite(when)
    }


def _shared_files(hass: HomeAssistant) -> tuple[asyncio.Lock, set[str]]:
    """The file lock of all Birdfy accounts, and the temporary files being written now."""
    return hass.data.setdefault(f"{DOMAIN}_archive_files", (asyncio.Lock(), set()))


async def async_camera_claims(hass: HomeAssistant, entry_id: str) -> dict[str, float]:
    """The cameras an account saved for, and since when, from its store."""
    data = await Store(hass, 1, _store_key(entry_id)).async_load()
    return _camera_claims(data.get("cameras") if isinstance(data, dict) else None)


async def _other_accounts(hass: HomeAssistant, entry_id: str) -> list[tuple[str, set[str], dict[str, float]]]:
    """Every other Birdfy account: (entry id, its camera folders now, its claims).

    A store that can't be read raises: then who saved what isn't known.
    """
    found = []
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.entry_id == entry_id:
            continue
        runtime = getattr(entry, "runtime_data", None)
        states = getattr(runtime, "states", None)
        now = {camera_folder(serial) for serial in states} if isinstance(states, dict) else set()
        archive = getattr(runtime, "archive", None)
        if isinstance(archive, MediaArchive):
            claims = dict(archive._data.get("cameras", {}))
        else:
            claims = await async_camera_claims(hass, entry.entry_id)
        found.append((entry.entry_id, now, claims))
    return found


def _later(other_id: str, other: float, entry_id: str, when: float) -> bool:
    """Whether another account's claim on a camera came after this one's."""
    return other > when or (other == when and other_id > entry_id)


async def async_owned(hass: HomeAssistant, entry_id: str, now: set[str], claims: dict[str, float]) -> frozenset[str]:
    """A running account's camera folders: its cameras now, and those it saved for.

    Limits, deleting and moving touch only these, so another Birdfy account's files at
    the same location are never counted, moved or deleted. A camera no longer in this
    account goes with it when another account has it now, or began saving for it later
    (loaded or not): that account manages its files from then on. A camera in two
    accounts at once is both's. If another account's store can't be read, cameras no
    longer here are left alone.
    """
    earlier = {folder: when for folder, when in claims.items() if folder not in now}
    if not earlier:
        return frozenset(now)
    try:
        others = await _other_accounts(hass, entry_id)
    except Exception:  # noqa: BLE001 - unknown ownership: never delete or move them
        return frozenset(now)
    kept = {
        folder for folder, when in earlier.items()
        if not any(folder in other_now or (folder in other_claims and _later(other_id, other_claims[folder], entry_id, when))
                   for other_id, other_now, other_claims in others)
    }
    return frozenset(now | kept)




def _slug(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "_", value).strip("_")[:70]


# Not species: Birdfy's labels for an unnamed bird, and those of nest box recordings
# that histories saved before 0.20 still hold.
_PLACEHOLDERS = GENERIC_LABELS | {NEST_LABEL, "none"}


def _species(names: list[str]) -> list[str]:
    """Species without "(male)" / "(female)" and without placeholders, sorted."""
    cleaned = (re.sub(r"\s*\((male|female)\)$", "", name.strip(), flags=re.I)
               for name in names if isinstance(name, str))
    return sorted({name for name in cleaned if name and name.casefold() not in _PLACEHOLDERS})


@dataclass
class _StoryRead:
    """What was read of a nest box story, a page at a time."""

    started: float  # steady clock: when its first page was read
    used: float = float("-inf")  # and when the last one was
    # By ID: the recording, when it was read, and where its page starts (to read it again).
    moments: dict[str, tuple[BirdfyEvent, float, str | None]] = field(default_factory=dict)
    key: str | None = None  # where the next page starts
    keys: set[str] = field(default_factory=set)  # where the pages read so far start
    done: bool = False  # every page was read
    broken: bool = False  # Birdfy repeated a page, or it's too long: what's missing can't be told
    pages: int = 0
    oldest: float | None = None  # the oldest recording read
    newest: float | None = None  # and the newest
    ordered: bool = True  # the pages so far came newest first

    def add(self, moments: list[Any], following: str | None) -> None:
        seen = self.used = time.monotonic()
        times = [moment.timestamp for moment in moments]
        if times:
            if times != sorted(times, reverse=True) or (self.oldest is not None and max(times) > self.oldest):
                self.ordered = False
            self.oldest = min(times) if self.oldest is None else min(self.oldest, *times)
            self.newest = max(times) if self.newest is None else max(self.newest, *times)
        for moment in moments:
            self.moments[moment.moment_id] = (BirdfyEvent.from_story(moment), seen, self.key)
        self.pages += 1
        if self.key:
            self.keys.add(self.key)
        if not following:
            self.done = True
        elif following == self.key or following in self.keys or self.pages >= STORY_READ_PAGES:
            self.broken = True
        else:
            self.key = following

    def covers(self, timestamp: float) -> bool:
        """Whether a recording at timestamp would have been read by now."""
        if self.broken:
            return False
        # Pages newest first (shown by recordings of different times, or by recordings
        # from both sides of it), and read past it: no later page can have it.
        return self.done or (self.ordered and self.oldest is not None and self.newest is not None
                             and self.oldest < timestamp - 60
                             and (self.newest >= timestamp or self.newest > self.oldest))


def _story_may_hold(story: Any, timestamp: float, own: str | None) -> bool:
    """Whether a recording at timestamp can be in the story (by its start and end)."""
    if story.story_id == own:
        return True
    if story.start and story.start > timestamp + 60:
        return False  # began after the recording
    return not (story.end and story.end < timestamp - 60)  # or ended before it


_ELSEWHERE: Any = object()  # not in a story: in the event list, if anywhere


def _kind(event: BirdfyEvent) -> str:
    if event.is_bird:
        return "bird"
    return "animal" if event.is_animal else "motion"


def _label(kind: str, names: list[str]) -> str:
    """The middle part of a visit's folder name: its species, "animal_…" or "motion"."""
    if kind == "motion":
        return "motion"
    if kind == "animal":
        named = _slug("_".join(name for name in names if name.casefold() != "animal"))
        return f"animal_{named}" if named else "animal"
    return _slug("_".join(_species(names))) or "bird"


def _media_gone(err: BaseException) -> bool:
    """True when Birdfy refused a fresh link: the media has expired or been removed.

    Rate limiting and request timeouts are temporary and are retried.
    """
    return isinstance(err, ClientResponseError) and 400 <= err.status < 500 and err.status not in (408, 429)


def _image_extension(data: bytes) -> str | None:
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return ".webp"
    return None


def _room_for(moment: str, limit: int, used: int, count: int, oldest: str | None) -> bool:
    """False once the space limit is about full and this visit is older than all kept.

    Such a visit would be deleted again straight away. It isn't marked as done, so
    raising the limit makes it wanted again.
    """
    if not limit or not count or not oldest or used + used / count <= limit:
        return True
    return moment > oldest


def _count_of(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _number(options: Mapping[str, Any], key: str, minimum: float) -> float:
    try:
        return max(minimum, float(options.get(key, ARCHIVE_DEFAULTS[key])))
    except (TypeError, ValueError):
        return float(ARCHIVE_DEFAULTS[key])


@dataclass
class ArchiveSettings:
    """One kind of media (photos or videos): whether and where it is saved, and its limits."""

    kind: str
    enabled: bool
    location: str
    days: int  # 0: keep forever
    limit: int  # bytes, 0: no limit

    @classmethod
    def from_options(cls, kind: str, options: Mapping[str, Any]) -> ArchiveSettings:
        save, days, limit, location = (
            (CONF_SAVE_PHOTOS, CONF_PHOTO_DAYS, CONF_PHOTO_LIMIT, CONF_PHOTO_LOCATION) if kind == "photo"
            else (CONF_SAVE_VIDEOS, CONF_VIDEO_DAYS, CONF_VIDEO_LIMIT, CONF_VIDEO_LOCATION)
        )
        mount = options.get(location, ARCHIVE_DEFAULTS[location])
        if not isinstance(mount, str) or not storage.valid_mount(mount):
            mount = ""
        return cls(
            kind=kind,
            enabled=options.get(save, ARCHIVE_DEFAULTS[save]) is True,
            location=mount,
            days=int(_number(options, days, 0)),
            limit=int(_number(options, limit, 0) * GIB),
        )

    @property
    def root(self):
        return storage.archive_root(self.kind, self.location or None)

    @property
    def extensions(self):
        return storage.VIDEO_EXTENSIONS if self.kind == "video" else storage.PHOTO_EXTENSIONS

    def cutoff(self, today) -> str | None:
        """The first day kept by the time limit ("YYYY-MM-DD"), or None to keep all."""
        return (today - timedelta(days=self.days - 1)).isoformat() if self.days else None


@dataclass
class ArchiveStatus:
    """What the last scan found for one kind of media."""

    available: bool | None = None
    free: int | None = None
    size: int = 0
    count: int = 0
    oldest: str | None = None  # "YYYY-MM-DD/HHMMSS" of the oldest file kept
    measured: bool = False


class MediaArchive:
    """The photo and video archive of one Birdfy account."""

    def __init__(self, hass: HomeAssistant, entry_id: str, options: Mapping[str, Any]) -> None:
        self.hass = hass
        self.entry_id = entry_id
        self._store: Store[dict[str, Any]] = Store(hass, 1, _store_key(entry_id))
        self._data: dict[str, Any] = {"records": {}, "unavailable_since": {}, "cameras": {}}
        self.settings = {kind: ArchiveSettings.from_options(kind, options) for kind in KINDS}
        self.save_motion = options.get(CONF_SAVE_MOTION, ARCHIVE_DEFAULTS[CONF_SAVE_MOTION]) is True
        self.save_animals = options.get(CONF_SAVE_ANIMALS, ARCHIVE_DEFAULTS[CONF_SAVE_ANIMALS]) is True
        self.status = {kind: ArchiveStatus() for kind in KINDS}
        self._coordinator: BirdfyCoordinator | None = None
        # Events seen lately (with when), so their media can be asked for without a lookup.
        self._events: OrderedDict[str, tuple[BirdfyEvent, float]] = OrderedDict()
        # Shared by every Birdfy account here: they may save to the same location, so
        # their file work and changes of camera ownership never overlap.
        self._files_lock, self._writing = _shared_files(hass)
        self._task: asyncio.Task | None = None
        self._unsubscribe: list[CALLBACK_TYPE] = []
        self._stopping = False
        self._local_label = "Home Assistant"  # the media folder's name, translated at each scan
        self._move_requested = False  # the settings are about to reload the archive
        self._busy = 0  # deleting or stopping a move: no scan meanwhile
        self._leftovers_cleared: set[str] = set()
        self._pruned: dict[str, tuple[tuple[Any, ...], float]] = {}  # what the limits last ran with, and when
        self._lookups = 0
        self._missed: set[str] = set()  # looked up and not found in this scan
        self._failed_stories: set[tuple[str, str]] = set()  # a page failed in this scan
        self._failed_story_lists: set[str] = set()  # cameras whose story list failed in this scan
        self._undecided: set[str] = set()  # looked up in this scan, but Birdfy's lists can't tell
        self._latest_event = 0.0  # the newest event time seen: "now" while the clock is unconfirmed
        self._dirty = False  # noted changes not yet written to the store
        self._move_saved = False  # a move was stored for the next archive: it owns the store now
        self._move_conflicts: dict[str, set[Any]] = {}  # files a move already found in conflict
        self._refused: dict[str, BirdfyEvent] = {}  # events whose links were refused: never cached again
        self._dropped_moves: list[str] = []  # stored moves into a location no longer chosen
        self._added: dict[str, list[int]] = {}  # files and bytes the last download saved
        # The gallery's last list of saved files, by what it listed; and a count of the
        # changes made here since (downloads, the limits, moves, the Collection, deleting).
        self._gallery: dict[tuple[Any, ...], tuple[int, float, list[tuple[str, bool]]]] = {}
        self._changes = 0
        # Nest box stories (when read, by the steady clock; the list) and what was read of each.
        self._stories: dict[str, tuple[float, list[Any]]] = {}
        self._moments: dict[tuple[str, str], _StoryRead] = {}
        self._connected = False
        self._clock_reference: tuple[datetime, float] | None = None
        self._clock_jumped = False
        self._server_skew: timedelta | None = None
        self._server_checked: datetime | None = None
        self._server_time_failed: datetime | None = None

    # Setup -----------------------------------------------------------------------------

    @property
    def enabled(self) -> bool:
        return any(settings.enabled for settings in self.settings.values())

    async def async_load(self) -> None:
        data = await self._store.async_load()
        if isinstance(data, dict) and isinstance(data.get("records"), dict):
            records = {
                key: record for key, record in data["records"].items()
                if isinstance(key, str) and ":" in key and isinstance(record, dict)
                and isinstance(record.get("t"), (int, float)) and not isinstance(record.get("t"), bool)
                and record.get("kind") in _RANK
            }
            for record in records.values():
                if "folder" in record and not storage.valid_visit_folder(record["folder"]):
                    del record["folder"]  # never trusted as a path: made again from the visit
                record["label"] = _slug(str(record.get("label") or "")) or "bird"
            since = data.get("unavailable_since")
            moves = data.get("moves") if isinstance(data.get("moves"), dict) else {}
            self._data = {
                "records": records,
                "unavailable_since": since if isinstance(since, dict) else {},
                "cameras": _camera_claims(data.get("cameras")),
                "moves": {
                    kind: {**move, "moved": _count_of(move.get("moved")), "bytes": _count_of(move.get("bytes"))}
                    for kind, move in moves.items()
                    if kind in KINDS and isinstance(move, dict) and isinstance(move.get("from"), str)
                    and isinstance(move.get("to"), str)
                    # one into a location no longer chosen (changed while Birdfy wasn't running)
                    # is dropped, so it never starts if that location is chosen again later
                    and move["to"] == str(self.settings[kind].root)
                },
            }
            self._dropped_moves = [kind for kind in moves if kind in KINDS and kind not in self._data["moves"]]
            if self._dropped_moves:
                self._dirty = True

    @callback
    def async_start(self, coordinator: BirdfyCoordinator) -> None:
        """Begin the background scans (only while saving photos or videos is on)."""
        self._coordinator = coordinator
        coordinator.history.observer = self.observe
        for kind in self._dropped_moves:
            # A move into a location no longer chosen: its notification goes too.
            persistent_notification.async_dismiss(self.hass, f"{DOMAIN}_move_{kind}_{self.entry_id}")
        self._dropped_moves = []
        if self._dirty:
            self._save_later()
        if not self.enabled:
            if self._clear_issues():
                self._save_later()
        if not self.enabled and not any(self.active_move(kind) for kind in KINDS):
            return
        for serial, state in coordinator.states.items():
            # What the first poll read before this archive was connected: no lookups needed.
            self.observe(serial, [*(getattr(state, "recent_events", None) or []),
                                  *(getattr(state, "older_visits", None) or [])])
        self._unsubscribe.append(async_track_time_interval(self.hass, self._schedule, SCAN_INTERVAL))
        self._unsubscribe.append(async_call_later(self.hass, FIRST_SCAN_DELAY, self._schedule))

    async def async_stop(self) -> None:
        """Stop the scans, wait for file work to end, and save what was noted."""
        self._stopping = True
        if self._coordinator is not None and self._coordinator.history.observer == self.observe:
            self._coordinator.history.observer = None
        self._stop_timers()
        await self._stop_scan()
        async with self._files_lock:
            pass  # a delete or a stopped move from the options finishes first
        # Always written when anything changed (this also replaces a delayed save, which
        # would otherwise run after the next archive loaded); never once a move was
        # stored for the next archive.
        if not self._move_saved and (self._dirty or self.enabled or self._data["records"] or self._data.get("moves")):
            await self._store.async_save(self._data)
            self._dirty = False

    @callback
    def _stop_timers(self) -> None:
        while self._unsubscribe:
            self._unsubscribe.pop()()

    async def _stop_scan(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task

    @callback
    def _schedule(self, _now: Any = None) -> None:
        if self._stopping or self._move_requested or self._busy or (self._task and not self._task.done()):
            return
        entry = self._coordinator.config_entry if self._coordinator else None
        if entry is None:
            return
        self._task = entry.async_create_background_task(self.hass, self._scan(), f"{DOMAIN} media archive")

    @callback
    def _save_later(self) -> None:
        # Once stopping, or about to be reloaded for a move, the next archive owns the store.
        self._dirty = True
        if not self._stopping and not self._move_requested:
            self._store.async_delay_save(self._written, 15)

    def _written(self) -> dict[str, Any]:
        self._dirty = False
        return self._data

    # Noting events ---------------------------------------------------------------------

    @callback
    def observe(self, serial: str, events: list[BirdfyEvent]) -> None:
        """Note events the poll or the visit history read (they hand them all over)."""
        if not self.enabled or self._stopping or self._move_requested:
            return
        changed = False
        times = [event.timestamp for event in events if isinstance(event.timestamp, (int, float))]
        self._latest_event = max([self._latest_event, *times])
        for event in events:
            changed = self._note(serial, event) or changed
        if changed:
            self._save_later()

    def _wanted_kind(self, kind: str) -> bool:
        return kind == "bird" or (self.save_animals if kind == "animal" else self.save_motion)

    def _note(self, serial: str, event: BirdfyEvent) -> bool:
        if not event.alarm_id or not event.timestamp:
            return False
        kind = _kind(event)
        names = event.species if kind == "bird" else list(event.animals) if kind == "animal" else []
        key = f"{serial}:{event.alarm_id}"
        records = self._data["records"]
        record = records.get(key)
        if record is None:
            # Too old for Birdfy to still have its media. Until the clock is confirmed,
            # "now" is the newest event seen, never later than the clock says.
            now = dt_util.utcnow().timestamp()
            if not self._clock_ok():
                now = min(now, self._latest_event)
            if not self._wanted_kind(kind) or now - event.timestamp > EARLIER_DAYS * 86400:
                return False
            record = records[key] = {"t": event.timestamp, "kind": kind, "label": _label(kind, names)}
            changed = True
        else:
            changed = False
            upgraded = _RANK[kind] > _RANK.get(record.get("kind"), 0)
            if upgraded:
                # Recognised later: a bird after motion or an animal, an animal after motion.
                record["kind"] = kind
                changed = True
            if record["kind"] == kind and "folder" not in record:
                label = _label(kind, names)
                # A later, incomplete result never replaces a name (but always "motion").
                if label != record.get("label") and (upgraded or label not in ("bird", "animal")):
                    record["label"] = label
                    changed = True
        if event.story_files is not None:
            record["nest"] = True
        previous = self._events.get(key)
        if self._refused.get(key) is event:
            return changed  # the same, already refused links handed over again (a poll that failed)
        self._refused.pop(key, None)
        if previous is None or previous[0] is not event:
            self._events[key] = (event, time.monotonic())  # when its links were read
        self._events.move_to_end(key)
        while len(self._events) > EVENT_CACHE:
            self._events.popitem(last=False)
        return changed

    def _note_earlier(self, serial: str) -> bool:
        """Bird visits of the saved history not noted yet (from before saving was on)."""
        coordinator = self._coordinator
        if coordinator is None or not self._clock_ok():
            return False  # the history is kept: nothing is lost by waiting for the clock
        since = dt_util.utcnow().timestamp() - EARLIER_DAYS * 86400
        records = self._data["records"]
        changed = False
        for alarm_id, visit in coordinator.history.visit_ids(serial):
            key = f"{serial}:{alarm_id}"
            timestamp = visit.get("timestamp") if isinstance(visit, dict) else None
            if (key in records or not isinstance(timestamp, (int, float)) or isinstance(timestamp, bool)
                    or timestamp < since):
                continue
            species = visit.get("species") if isinstance(visit.get("species"), list) else []
            records[key] = {"t": float(timestamp), "kind": "bird", "label": _label("bird", species)}
            changed = True
        return changed

    async def async_own_cameras(self) -> frozenset[str]:
        """This account's camera folders (see async_owned)."""
        states = getattr(self._coordinator, "states", None) or {}
        now = {camera_folder(serial) for serial in states}
        return await async_owned(self.hass, self.entry_id, now, dict(self._data.get("cameras", {})))

    async def _own(self, serial: str) -> bool:
        """Note that this account saves for the camera (or does again, after another
        account did meanwhile): stored before the file is written, so a crash never
        leaves files that no account manages. False (nothing to save) once the camera
        has left this account."""
        cameras: dict[str, float] = self._data.setdefault("cameras", {})
        folder = camera_folder(serial)
        alone = all(entry.entry_id == self.entry_id for entry in self.hass.config_entries.async_entries(DOMAIN))
        if folder in cameras and alone:
            return serial in (getattr(self._coordinator, "states", None) or {})  # the only account
        async with self._files_lock:  # never while another account moves, deletes or claims
            if self._stopping or self._move_requested:
                raise asyncio.CancelledError  # stopping: no new camera's files now
            if serial not in (getattr(self._coordinator, "states", None) or {}):
                return False  # left this account meanwhile: never claimed from elsewhere
            previous = cameras.get(folder)
            try:
                others = await _other_accounts(self.hass, self.entry_id)
            except Exception:  # noqa: BLE001 - unknown: claim it if it's new, else keep the claim
                if previous is not None:
                    return True
                others = []
            if previous is not None and (
                any(folder in other_now for _, other_now, _ in others)  # in both accounts: shared
                or not any(folder in claims and _later(other_id, claims[folder], self.entry_id, previous)
                           for other_id, _, claims in others)
            ):
                return True
            latest = max((claims[folder] for _, _, claims in others if folder in claims), default=0.0)
            cameras[folder] = max(dt_util.utcnow().timestamp(), latest + 0.001)  # later than any other
            try:
                await self._store.async_save(self._data)
            except BaseException:
                # not stored: no file for it yet, and stored again next time
                if previous is None:
                    cameras.pop(folder, None)
                else:
                    cameras[folder] = previous
                raise
            self._dirty = False
            return True

    def _is_nest(self, serial: str) -> bool:
        state = self._coordinator.states.get(serial) if self._coordinator else None
        return getattr(getattr(state, "device", None), "is_nest", False) is True

    def _forget_old(self) -> bool:
        """Forget visits Birdfy no longer has media for (saved files stay)."""
        before = dt_util.utcnow().timestamp() - FORGET_AFTER.total_seconds()
        records = self._data["records"]
        old = [key for key, record in records.items() if record.get("t", 0) < before]
        for key in old:
            del records[key]
            self._events.pop(key, None)
        return bool(old)

    # Scanning --------------------------------------------------------------------------

    async def _scan(self) -> None:
        coordinator = self._coordinator
        if coordinator is None:
            return
        self._connected = bool(coordinator.last_update_success)
        self._local_label = await self._text("archive_local")
        self._lookups = 0
        self._missed.clear()
        self._failed_stories.clear()
        self._failed_story_lists.clear()
        self._undecided.clear()
        self._drop_old_stories()
        self._check_clock_jump()
        if self._connected and self._server_time_due():
            await self._check_server_time()
        # Forgetting goes by the clock too: a clock far ahead would forget everything.
        changed = self._clock_ok() and self._forget_old()
        if self.enabled:
            for serial in list(coordinator.states):
                changed = self._note_earlier(serial) or changed
        if changed:
            self._save_later()
        today = self._today()
        try:
            moving = await self._continue_moves()
            for kind, settings in self.settings.items():
                # Downloads and limits wait while saved files are still being moved here.
                if settings.enabled and kind not in moving:
                    await self._scan_kind(settings, settings.cutoff(today))
        except asyncio.CancelledError:
            raise
        except BirdfyAuthError:
            _LOGGER.debug("Birdfy media archive: sign-in failed, waiting for the poll to recover")
        except Exception as err:  # noqa: BLE001
            # Only the kind of error: its text could hold a path or a link.
            _LOGGER.error("Birdfy media archive scan failed: %s", type(err).__name__)
        finally:
            if not self._stopping:
                if self._update_issues():
                    self._save_later()
                if not self.enabled and not any(self.active_move(kind) for kind in KINDS):
                    self._stop_timers()  # the move it ran for is done, and saving is off

    def _today(self) -> Any:
        now = dt_util.utcnow()
        if self._server_skew and self._server_skew > timedelta():
            # This clock is ahead of Birdfy's: the days count by Birdfy's, never deleting early.
            now -= self._server_skew
        return dt_util.as_local(now).date()

    async def _scan_kind(self, settings: ArchiveSettings, cutoff: str | None) -> None:
        kind = settings.kind
        status = self.status[kind]
        root = settings.root
        status.available = await self.hass.async_add_executor_job(storage.storage_available, root)
        if not status.available:
            self._leftovers_cleared.discard(kind)  # a download it lost may have left a file
            self._pruned.pop(kind, None)
            return
        try:
            await self._clear_leftovers(settings)
            if await self._prune_due(settings, cutoff):
                await self._prune(settings, cutoff)
            else:
                status.free = await self.hass.async_add_executor_job(storage.storage_free, root)
            await self._check_saved(settings)  # visits a scan cut short saved, before the limits ran
            if status.free is None or status.free < STOP_FREE_SPACE or not self._connected:
                return
            try:
                saved = await self._download(settings, cutoff)
            except (storage.NoRoom, BirdfyAuthError):
                with suppress(OSError):  # the storage still answers: make room, then check
                    await self._prune(settings, cutoff)
                    await self._check_saved(settings)
                raise
            if saved:
                await self._prune(settings, cutoff)
                await self._check_saved(settings)
        except asyncio.CancelledError:
            self._leftovers_cleared.discard(kind)  # a download cut short may have left a file
            self._pruned.pop(kind, None)
            raise
        except OSError as err:
            # The storage stopped answering, or is about full: wait for the next scan.
            _LOGGER.debug("Birdfy %s archive is waiting: %s", kind, type(err).__name__)
            self._pruned.pop(kind, None)
            self._leftovers_cleared.discard(kind)
            if isinstance(err, storage.NoRoom):
                status.available = await self.hass.async_add_executor_job(storage.storage_available, root)
            else:
                status.available = False  # a share can answer some checks while reads fail

    async def _locked_job(self, func: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """Run file work in the executor; if cancelled, still wait for the disk work to end.

        Cancelling stops only the wait, not the worker thread: without this the file lock
        would be released while the thread is still writing or deleting.
        """
        job = self.hass.async_add_executor_job(partial(func, *args, **kwargs))
        try:
            return await asyncio.shield(job)
        except asyncio.CancelledError:
            while not job.done():
                with suppress(asyncio.CancelledError, Exception):
                    await asyncio.shield(job)
            raise

    async def _clear_leftovers(self, settings: ArchiveSettings) -> None:
        """Once per start, before the first download: remove unfinished files."""
        if settings.kind in self._leftovers_cleared:
            return
        async with self._files_lock:
            count, size, skipped = await self._locked_job(
                storage.remove_leftovers, settings.root, cameras=await self.async_own_cameras(),
                busy=frozenset(self._writing))
        self._leftovers_cleared.add(settings.kind)
        if count:
            _LOGGER.info("Removed %s unfinished Birdfy %s download(s), %s bytes", count, settings.kind, size)
        if skipped:
            _LOGGER.warning("Could not remove %s unfinished Birdfy %s download(s)", skipped, settings.kind)

    async def _prune_due(self, settings: ArchiveSettings, cutoff: str | None) -> bool:
        """Whether the limits may have something to do since they last ran."""
        mark = f"{settings.kind}_check"
        ran, when = self._pruned.get(settings.kind, (None, 0.0))
        return (ran != (self._age_cutoff(cutoff), await self.async_own_cameras())
                or time.monotonic() - when >= IDLE_PRUNE_SECONDS
                or any(record.get(mark) for record in self._data["records"].values()))

    async def _prune(self, settings: ArchiveSettings, cutoff: str | None) -> None:
        """Apply the limits, and note the space used and free."""
        status = self.status[settings.kind]
        cutoff = self._age_cutoff(cutoff)
        async with self._files_lock:
            cameras = await self.async_own_cameras()
            status.size, status.count, status.oldest = await self._locked_job(
                storage.prune_media, settings.root, settings.extensions, cutoff, settings.limit, cameras=cameras,
            )
        self._pruned[settings.kind] = ((cutoff, cameras), time.monotonic())
        self._changes += 1
        status.free = await self.hass.async_add_executor_job(storage.storage_free, settings.root)
        status.measured = True

    def _candidates(self, settings: ArchiveSettings, cutoff: str | None) -> list[tuple[str, dict[str, Any]]]:
        coordinator = self._coordinator
        done, gone = f"{settings.kind}_done", f"{settings.kind}_gone"
        now = dt_util.utcnow().timestamp()
        cutoff = self._age_cutoff(cutoff)  # a wrong clock never keeps visits from saving
        found = []
        for key, record in self._data["records"].items():
            serial = key.split(":", 1)[0]
            if (record.get(done) or record.get(gone) or not self._wanted_kind(record.get("kind", "bird"))
                    or coordinator is None or serial not in coordinator.states):
                continue
            if cutoff and self._day(record) < cutoff:
                continue
            if self._waiting(settings, record, now):
                continue
            found.append((key, record))
        # Fewest tries first, then newest first: once the space limit is full, older
        # visits would only be deleted again, so they wait until the limit is raised.
        found.sort(key=lambda item: (item[1].get(f"{settings.kind}_retries", 0), -item[1]["t"]))
        return found

    @staticmethod
    def _waiting(settings: ArchiveSettings, record: dict[str, Any], now: float) -> bool:
        """A visit that recently failed or wasn't found, or whose media is over the space limit."""
        kind = settings.kind
        over = record.get(f"{kind}_over_limit")
        if over is not None and settings.limit and settings.limit <= over:
            return True  # only a higher limit (or none) lets them be saved
        for count, since in ((record.get(f"{kind}_retries", 0), record.get(f"{kind}_attempt", 0)),
                             (record.get("missing", 0), record.get("missing_at", 0))):
            if count and 0 <= now - since < RETRY_DELAYS[min(count, len(RETRY_DELAYS)) - 1]:
                return True
        return False

    @staticmethod
    def _day(record: dict[str, Any]) -> str:
        return dt_util.as_local(dt_util.utc_from_timestamp(record["t"])).date().isoformat()

    @staticmethod
    def _moment(record: dict[str, Any]) -> str:
        return f"{dt_util.as_local(dt_util.utc_from_timestamp(record['t'])):%Y-%m-%d/%H%M%S}"

    async def _download(self, settings: ArchiveSettings, cutoff: str | None) -> list[tuple[str, str, dict[str, Any]]]:
        """Download a few visits' media; returns the visits something was saved for."""
        kind = settings.kind
        status = self.status[kind]
        batch = PHOTOS_PER_SCAN if kind == "photo" else VIDEOS_PER_SCAN
        saved: list[tuple[str, str, dict[str, Any]]] = []
        for key, record in self._candidates(settings, cutoff):
            if batch <= 0 or self._stopping:
                break
            if not _room_for(self._moment(record), settings.limit, status.size, status.count, status.oldest):
                continue
            serial, alarm_id = key.split(":", 1)
            self._added[kind] = [0, 0]  # nothing left over from a scan cut short
            tried = False
            try:
                event = await self._event(serial, alarm_id, record)
                if event is None:
                    if key in self._undecided:
                        # Birdfy's lists can't tell where it is: try again later, not at once.
                        record[f"{kind}_retries"] = record.get(f"{kind}_retries", 0) + 1
                        record[f"{kind}_attempt"] = dt_util.utcnow().timestamp()
                        self._save_later()
                    if self._lookups >= LOOKUPS_PER_SCAN:
                        break
                    continue
                batch -= 1
                tried = True
                record[f"{kind}_attempt"] = dt_util.utcnow().timestamp()
                if kind == "photo":
                    await self._save_photos(serial, event, record, settings)
                else:
                    await self._save_videos(serial, event, record, settings)
            except (OSError, BirdfyAuthError) as err:
                if isinstance(err, storage.NoRoom) and tried:
                    # Too little room for this one: it waits before it's tried again.
                    record[f"{kind}_retries"] = record.get(f"{kind}_retries", 0) + 1
                    record[f"{kind}_attempt"] = dt_util.utcnow().timestamp()
                    self._save_later()
                raise  # storage trouble or sign-in failure: the scan of this kind stops
            except (BirdfyError, ClientError, TimeoutError, ValueError) as err:
                _LOGGER.debug("Birdfy %s download failed: %s", kind, type(err).__name__)
                record[f"{kind}_attempt"] = dt_util.utcnow().timestamp()  # the backoff counts from now
                if not tried:
                    batch -= 1  # a failed lookup counts as a try, once
            self._save_later()
            files, size = self._added.pop(kind, (0, 0))
            if record.get(f"{kind}_done") or record.get(f"{kind}_gone") or files:
                record.pop(f"{kind}_retries", None)
            else:
                record[f"{kind}_retries"] = record.get(f"{kind}_retries", 0) + 1
            if record.get("nest") and record.get(f"{kind}_refused"):
                # Its links were refused (expired): read the recording again next time.
                if (dropped := self._events.pop(key, None)) is not None:
                    self._refused[key] = dropped[0]
                    while len(self._refused) > EVENT_CACHE:
                        self._refused.pop(next(iter(self._refused)))
                read = self._moments.get((serial, record.get("story")))
                if read is not None and alarm_id in read.moments:
                    # Its page is read again, by itself, for fresh links.
                    found, _, page_key = read.moments[alarm_id]
                    read.moments[alarm_id] = (found, float("-inf"), page_key)
            if files:
                # Keep the space figures current without walking the whole archive again.
                saved.append((serial, alarm_id, record))
                record[f"{kind}_check"] = True  # checked against the limits once they've run
                oldest = status.oldest
                status.count += files
                status.size += size
                if status.oldest is None or self._moment(record) < status.oldest:
                    status.oldest = self._moment(record)
                status.free = await self.hass.async_add_executor_job(storage.storage_free, settings.root)
                # Over the limit, a newer visit just makes room at the end of the scan (one
                # walk of the archive); only a visit that may itself be deleted is checked now.
                if settings.limit and status.size > settings.limit and (
                        oldest is None or self._moment(record) <= oldest or size > settings.limit):
                    await self._prune(settings, cutoff)
                    await self._check_saved(settings)
                if status.free < STOP_FREE_SPACE:
                    break
        return saved

    async def _check_saved(self, settings: ArchiveSettings) -> None:
        """Check the visits saved since the limits last ran (marked, so a scan cut short
        is checked by the next one)."""
        mark = f"{settings.kind}_check"
        for key, record in list(self._data["records"].items()):
            if record.get(mark):
                if settings.limit:
                    serial, alarm_id = key.split(":", 1)
                    await self._reconcile(settings, serial, alarm_id, record)
                record.pop(mark, None)
                self._save_later()

    def _forget_checks(self, settings: ArchiveSettings, only: list[str] | None) -> None:
        """Before Delete saved media: visits it deletes from stay done (they aren't
        downloaded again), so they no longer wait for a check against the limits. Done
        first, so a deletion that stops partway can't leave them waiting."""
        mark = f"{settings.kind}_check"
        for key, record in self._data["records"].items():
            if not record.get(mark):
                continue
            serial, alarm_id = key.split(":", 1)
            if only is not None:
                try:
                    prefix = f"{camera_folder(serial)}/{self._folder_name(serial, alarm_id, record)}/"
                except ValueError:
                    continue
                if not any(path.startswith(prefix) for path in only):
                    continue
            record.pop(mark, None)
            self._save_later()

    async def _reconcile(self, settings: ArchiveSettings, serial: str, alarm_id: str, record: dict[str, Any]) -> None:
        """After the limits deleted files: a visit that lost some of what was just saved
        waits until the limit is raised (or removed), then what's missing is saved."""
        kind = settings.kind
        field = "photos" if kind == "photo" else "videos"
        names = record.get(field, [])
        kept = await self.hass.async_add_executor_job(
            storage.saved_names, settings.root, self._folder(serial, alarm_id, record, settings), names,
            settings.extensions)
        if len(kept) < len(names):
            record[field] = [name for name in names if name in kept]
            record.pop(f"{kind}_done", None)
            record[f"{kind}_over_limit"] = settings.limit
        elif record.get(f"{kind}_done"):
            record.pop(f"{kind}_over_limit", None)
        self._save_later()

    # Finding an event's media ------------------------------------------------------------

    async def _event(self, serial: str, alarm_id: str, record: dict[str, Any]) -> BirdfyEvent | None:
        """The event of a noted visit, as recent as needed for fresh links; None for now."""
        key = f"{serial}:{alarm_id}"
        if record.get("nest"):
            return await self._story_event(serial, alarm_id, record)
        if (cached := self._events.get(key)) is not None:
            return cached[0]
        if key in self._missed or self._coordinator is None:
            return None
        if self._is_nest(serial):
            # A nest box lists its recordings in its stories; a visit from when it had
            # none (between seasons, say) is in the event list, like a feeder's.
            stories = await self._story_list(serial, None)
            if stories is None:
                return None
            if any(_story_may_hold(story, record["t"], record.get("story")) for story in stories[1]):
                found = await self._story_event(serial, alarm_id, record)
                if found is not _ELSEWHERE:
                    return found
        return await self._listed_event(serial, alarm_id, record)

    async def _listed_event(self, serial: str, alarm_id: str, record: dict[str, Any]) -> BirdfyEvent | None:
        """Look a visit up in the event list around its time (more pages if the minute is busy)."""
        key = f"{serial}:{alarm_id}"
        moment = int(record["t"] * 1000)
        start, end = moment - LOOKUP_WINDOW_MS, moment + LOOKUP_WINDOW_MS
        cursor: Any = None
        for _ in range(EVENT_LOOKUP_PAGES):
            if not self._spend(1):
                return None
            page, following = await self._coordinator.api.async_get_event_page(
                serial, limit=EVENT_PAGE_SIZE, cursor=cursor, start_ms=start, end_ms=end,
            )
            seen = time.monotonic()
            for event in page:
                if f"{serial}:{event.alarm_id}" in self._data["records"]:
                    self._events[f"{serial}:{event.alarm_id}"] = (event, seen)
            if (cached := self._events.get(key)) is not None:
                record.pop("missing", None)
                record.pop("missing_at", None)
                return cached[0]
            if following and following != cursor:
                cursor = following
                continue
            if not following and (len(page) < EVENT_PAGE_SIZE or cursor is not None):
                break  # every event of the minute was read: it isn't there
            oldest = min((int(event.timestamp * 1000) for event in page), default=end)
            if following or oldest >= end:
                self._undecided.add(key)
                return None  # a repeated page, or no way on: can't tell
            end = oldest  # a camera without cursors: step the window back
        else:
            self._undecided.add(key)
            return None  # more of the minute than is read: can't tell
        self._missed.add(key)
        self._not_found(record)
        return None

    def _spend(self, cost: int) -> bool:
        """Take requests from this scan's budget for finding earlier visits."""
        if self._lookups + cost > LOOKUPS_PER_SCAN:
            return False
        self._lookups += cost
        return True

    def _not_found(self, record: dict[str, Any]) -> None:
        """Counted at most once per scan, and only after fresh data from Birdfy."""
        record["missing"] = record.get("missing", 0) + 1
        record["missing_at"] = dt_util.utcnow().timestamp()  # the next miss needs reads after this
        if record["missing"] >= NOT_FOUND_ATTEMPTS:
            for kind in KINDS:
                if not record.get(f"{kind}_done"):
                    record[f"{kind}_gone"] = True
        self._save_later()

    def _drop_old_stories(self) -> None:
        """Forget story lists too old to use (their recordings' file links expire)."""
        now = time.monotonic()
        for serial in [serial for serial, entry in self._stories.items() if now - entry[0] > STORY_LIST_SECONDS]:
            del self._stories[serial]
        # Kept while a search still reads them, so a long one carries on; a recording's
        # links are only used from a page read in the last few minutes.
        for key in [key for key, read in self._moments.items()
                    if now - max(read.started, read.used) > STORY_LIST_SECONDS]:
            del self._moments[key]
        for key in sorted(self._moments, key=lambda key: max(self._moments[key].started, self._moments[key].used))[
                :max(0, len(self._moments) - STORY_READS_KEPT)]:
            del self._moments[key]

    async def _story_list(self, serial: str, after: float | None) -> tuple[float, list[Any]] | None:
        """The camera's stories; read again unless read after after (steady clock)."""
        entry = self._stories.get(serial)
        if entry is None or (after is not None and entry[0] <= after):
            if serial in self._failed_story_lists or not self._spend(STORY_LIST_COST):
                return None
            try:
                stories = await self._coordinator.api.async_get_stories(serial)
            except BirdfyAuthError:
                raise
            except BirdfyError:
                self._failed_story_lists.add(serial)
                raise
            entry = self._stories[serial] = (time.monotonic(), stories)
        return entry

    async def _read_story(
        self, serial: str, story_id: str, after: float | None, alarm_id: str, timestamp: float,
    ) -> _StoryRead | None:
        """Read a story's pages until the recording is found, or would have been.

        Each page is one request of the scan's budget; a read started before after
        (steady clock) starts again. None when the budget is used up: what was read
        is kept, and the next scan carries on from there. A failed page is raised,
        and not asked for again in this scan.
        """
        read = self._moments.get((serial, story_id))
        if read is None or (after is not None and read.started <= after):
            if (serial, story_id) in self._failed_stories or self._lookups >= LOOKUPS_PER_SCAN:
                return None  # what was read stays usable meanwhile
            read = self._moments[(serial, story_id)] = _StoryRead(time.monotonic())
        while alarm_id not in read.moments and not read.covers(timestamp) and not read.broken:
            if (serial, story_id) in self._failed_stories or not self._spend(1):
                return None
            try:
                moments, following = await self._coordinator.api.async_get_story_moments_page(
                    serial, story_id, read.key)
            except BirdfyAuthError:
                raise
            except BirdfyError:
                self._failed_stories.add((serial, story_id))
                raise
            read.add(moments, following)
        return read

    async def _read_again(self, serial: str, story_id: str, read: _StoryRead, alarm_id: str) -> BirdfyEvent | None:
        """Read the page a recording was on again, for fresh links (one request)."""
        page_key = read.moments[alarm_id][2]
        if (serial, story_id) in self._failed_stories or not self._spend(1):
            return None
        try:
            moments, _ = await self._coordinator.api.async_get_story_moments_page(serial, story_id, page_key)
        except BirdfyAuthError:
            raise
        except BirdfyError:
            self._failed_stories.add((serial, story_id))
            raise
        seen = time.monotonic()
        for moment in moments:
            read.moments[moment.moment_id] = (BirdfyEvent.from_story(moment), seen, page_key)
        read.used = seen
        found = read.moments[alarm_id]
        if found[1] != seen:
            # No longer on that page: the story is read again from the start next time.
            self._moments.pop((serial, story_id), None)
            return None
        return found[0]

    async def _story_event(self, serial: str, alarm_id: str, record: dict[str, Any]) -> BirdfyEvent | None:
        """A nest box recording with fresh file links, from the poll or from its story.

        First the lists already read are searched (reading only those missing). Only
        with a confirmed clock, and once the recording is surely listed, are lists read
        before then (or before its last miss) read again, and it can be not found.
        Lists read stay for an hour, so a long search carries on where it stopped.
        """
        key = f"{serial}:{alarm_id}"
        cached = self._events.get(key)
        if cached and cached[0].story_files is not None and time.monotonic() - cached[1] < STORY_MOMENTS_SECONDS:
            return cached[0]  # the poll read it moments ago, with fresh file links
        if key in self._missed or self._coordinator is None:
            return None
        timestamp = record["t"]
        own = record.get("story")

        def possible(story: Any) -> bool:
            return _story_may_hold(story, timestamp, own)

        passes: list[float | None] = [None]
        if self._clock_ok():
            # Lists read before the recording was surely listed, or before its last miss,
            # can't tell that it's missing: when that was, by the steady clock.
            # The recording's time is by Birdfy's clock, the last miss by this one.
            now = dt_util.utcnow()
            since = (now - (self._server_skew or timedelta())).timestamp() - (timestamp + STORY_LISTED_AFTER)
            if record.get("missing_at"):
                since = min(since, now.timestamp() - record["missing_at"])
            if since <= 0:
                passes = [None]  # too new to tell yet
            else:
                passes.append(time.monotonic() - since)
        for after in passes:
            stories = await self._story_list(serial, after)
            if stories is None:
                return None  # out of requests for this scan: carry on next time
            searched = True  # every possible story read far enough to have the recording
            broken = False
            for story in sorted(filter(possible, stories[1]), key=lambda one: (one.story_id != own, -(one.start or 0))):
                read = await self._read_story(serial, story.story_id, after, alarm_id, timestamp)
                if read is None:
                    return None
                if (found := read.moments.get(alarm_id)) is None:
                    searched = searched and read.covers(timestamp)
                    broken = broken or read.broken
                    continue
                event = found[0]
                if time.monotonic() - found[1] > STORY_MOMENTS_SECONDS:
                    # Found on a page read a while ago: that page again, for fresh links.
                    event = await self._read_again(serial, story.story_id, read, alarm_id)
                    if event is None:
                        return None
                record["story"] = story.story_id
                record["nest"] = True
                record.pop("missing", None)
                record.pop("missing_at", None)
                return event
        if broken and len(passes) == 2:
            self._undecided.add(key)  # a story Birdfy can't list whole: try again later
        if len(passes) < 2 or not searched:
            return None  # not yet able to tell that it's missing
        if not record.get("nest"):
            return _ELSEWHERE  # never seen in a story: the event list may have it
        self._missed.add(key)
        self._not_found(record)
        return None

    # Downloading -----------------------------------------------------------------------

    @staticmethod
    def _folder_name(serial: str, alarm_id: str, record: dict[str, Any]) -> str:
        """The visit's folder ("day/time_label_id"); fixed once its first file is saved
        (until then a later, better label still renames it)."""
        name = record.get("folder")
        if name is None:
            stamp = dt_util.as_local(dt_util.utc_from_timestamp(record["t"]))
            identity = hashlib.sha256(f"{serial}:{alarm_id}".encode()).hexdigest()[:12]
            label = _slug(str(record.get("label") or "")) or "bird"
            name = f"{stamp:%Y-%m-%d}/{stamp:%H%M%S}_{label}_{identity}"
        if not storage.valid_visit_folder(name):
            raise ValueError("Not a visit folder")
        return name

    def _folder(self, serial: str, alarm_id: str, record: dict[str, Any], settings: ArchiveSettings):
        return settings.root / camera_folder(serial) / self._folder_name(serial, alarm_id, record)

    async def _save_photos(
        self, serial: str, event: BirdfyEvent, record: dict[str, Any], settings: ArchiveSettings,
    ) -> bool:
        """Download the visit's photos; True when something new was saved."""
        urls = await self._coordinator.api.async_get_event_picture_urls(serial, event)
        if not urls:
            self._count(record, "photo_empty", EMPTY_ATTEMPTS, "photo")
            return False
        record.pop("photo_empty", None)
        saved: list[str] = record.setdefault("photos", [])
        session = async_get_clientsession(self.hass)
        folder_name = self._folder_name(serial, event.alarm_id, record)  # fixed for this download
        if not await self._own(serial):
            return False
        folder = settings.root / camera_folder(serial) / folder_name
        changed = failures = gone = False
        wanted = [hashlib.sha256(urlsplit(url).path.encode()).hexdigest()[:16] for url in urls]
        on_disk = await self.hass.async_add_executor_job(
            storage.saved_names, settings.root, folder, wanted, settings.extensions)
        for url in urls:
            parsed = urlsplit(url)
            if parsed.scheme != "https" or not parsed.netloc:
                failures = gone = True
                continue
            name = hashlib.sha256(parsed.path.encode()).hexdigest()[:16]
            if name in saved:
                continue
            if name in on_disk:  # saved before (its record was lost): not fetched again
                saved.append(name)
                record.setdefault("folder", folder_name)
                self._save_later()
                changed = True
                continue
            try:
                async with session.get(url, timeout=PHOTO_TIMEOUT) as response:
                    response.raise_for_status()
                    data = bytearray()
                    async for chunk in response.content.iter_chunked(65536):
                        data.extend(chunk)
                        if len(data) > MAX_PHOTO_SIZE:
                            break
            except (ClientError, TimeoutError) as err:
                failures = True
                gone = gone or _media_gone(err)
                continue
            extension = _image_extension(bytes(data[:16]))
            if len(data) > MAX_PHOTO_SIZE or not extension:
                failures = gone = True
                continue
            async with self._files_lock:
                if camera_folder(serial) not in await self.async_own_cameras():
                    return False  # handed to another account meanwhile: its files from now on
                if str(storage.temporary_name(folder / (name + extension))) in self._writing:
                    failures = True  # being written by another account's move: next time
                    continue
                written = await self._locked_job(
                    storage.save_photo, settings.root, folder, name + extension, bytes(data), STOP_FREE_SPACE,
                )
            saved.append(name)
            record.setdefault("folder", folder_name)
            if written:  # not one already there (in the Collection, say)
                self._note_added("photo", len(data))
                record["photo_check"] = True  # checked against the limits once they've run
            self._save_later()
            changed = True
        if not failures and sum(name in saved for name in set(wanted)) >= max(1, event.picture_count):
            record["photo_done"] = True
            for mark in ("photo_refused", "photo_incomplete", "photo_over_limit"):
                record.pop(mark, None)
            return changed
        if not failures and not changed:
            # Every link Birdfy gives is saved, but it gives fewer than the visit has:
            # after a few tries, what was saved is all there is.
            self._count(record, "photo_incomplete", EMPTY_ATTEMPTS, "photo")
            return changed
        if changed or not gone:
            record.pop("photo_refused", None)  # progress, or only passing errors
            return changed
        self._count(record, "photo_refused", MEDIA_GONE_ATTEMPTS, "photo",
                    kept=any(name in saved for name in wanted))
        return changed

    def _note_added(self, kind: str, size: int) -> None:
        self._changes += 1
        added = self._added.setdefault(kind, [0, 0])
        added[0] += 1
        added[1] += size

    def _count(self, record: dict[str, Any], counter: str, attempts: int, kind: str,
               kept: bool | None = None) -> None:
        """Count one more refusal; at the last, stop asking (keeping what was saved).

        Done if something of the visit was saved (kept, if given, says whether it was);
        otherwise gone.
        """
        record[counter] = record.get(counter, 0) + 1
        if record[counter] >= attempts:
            record.pop(counter)
            saved = bool(record.get("photos" if kind == "photo" else "videos")) if kept is None else kept
            record[f"{kind}_done" if saved else f"{kind}_gone"] = True

    async def _save_videos(
        self, serial: str, event: BirdfyEvent, record: dict[str, Any], settings: ArchiveSettings,
    ) -> bool:
        """Download the visit's clips (one per lens), each streamed to a temporary file."""
        urls = await self._coordinator.api.async_get_event_video_urls(serial, event)
        if not urls:
            self._count(record, "video_empty", EMPTY_ATTEMPTS, "video")
            return False
        record.pop("video_empty", None)
        # One clip per file: links differing only in their signature are the same clip.
        unique: dict[str, str] = {}
        for url in urls:
            unique.setdefault(urlsplit(url).path, url)
        urls = list(unique.values())
        saved: list[str] = record.setdefault("videos", [])
        session = async_get_clientsession(self.hass)
        folder_name = self._folder_name(serial, event.alarm_id, record)  # fixed for this download
        if not await self._own(serial):
            return False
        folder = settings.root / camera_folder(serial) / folder_name
        root = settings.root
        limit = settings.limit
        too_large = gone = 0
        changed = waiting = False
        current: list[str] = []  # this visit's clips, as Birdfy lists them now
        for url in urls:
            parsed = urlsplit(url)
            if parsed.scheme != "https" or not parsed.netloc:
                gone += 1
                continue
            name = hashlib.sha256(parsed.path.encode()).hexdigest()[:16]
            current.append(name)
            if name in saved:
                continue
            pending = str(storage.temporary_name(folder / f"{name}.mp4"))
            async with self._files_lock:
                if camera_folder(serial) not in await self.async_own_cameras():
                    return changed  # handed to another account meanwhile: its clips from now on
                if pending in self._writing:
                    waiting = True  # another Birdfy account is saving this clip right now
                    continue
                target, temporary = await self._locked_job(storage.prepare_video, root, folder, name + ".mp4")
                if temporary is not None:
                    self._writing.add(pending)
            if temporary is None:
                saved.append(name)  # already there (in the Collection, say)
                record.setdefault("folder", folder_name)
                self._save_later()
                changed = True
                continue
            try:
                outcome = await self._stream(session, url, root, temporary, limit)
                if isinstance(outcome, int):
                    async with self._files_lock:
                        if camera_folder(serial) not in await self.async_own_cameras():
                            # handed to another account meanwhile: not kept, nor its other clips
                            await self._locked_job(storage.discard, root, temporary)
                            return changed
                        committed = await self._locked_job(storage.commit_video, root, temporary, target, outcome)
                    if committed:
                        saved.append(name)
                        record.setdefault("folder", folder_name)
                        if not committed.startswith(f"{storage.COLLECTION}/"):
                            self._note_added("video", outcome)
                            record["video_check"] = True  # checked against the limits once they've run
                        self._save_later()
                        changed = True
                        continue
                    outcome = "waiting"  # came out the wrong size: try again later
                async with self._files_lock:
                    await self._locked_job(storage.discard, root, temporary)
            finally:
                self._writing.discard(pending)
            if outcome == "too_large":
                too_large += 1
            elif outcome == "gone":
                gone += 1
            else:
                waiting = True
        if too_large:
            record["video_over_limit"] = limit  # waits until the limit is raised
        elif not waiting:
            record.pop("video_over_limit", None)
        if len(current) == len(urls) and all(name in saved for name in current):
            record["video_done"] = True
            record.pop("video_refused", None)
        elif too_large and not waiting and not gone:
            record.pop("video_refused", None)
        elif gone and not changed and not waiting and (
                sum(name in saved for name in current) + too_large + gone >= len(urls)):
            self._count(record, "video_refused", MEDIA_GONE_ATTEMPTS, "video",
                        kept=any(name in saved for name in current))
        else:
            record.pop("video_refused", None)
        return changed

    async def _stream(self, session: Any, url: str, root: Any, temporary: Any, limit: int) -> Any:
        """Write one clip to its temporary file.

        Returns its size when complete, or "too_large" (over the whole space limit, so
        never kept), "gone" (refused: expired at Birdfy) or "waiting" (try again later).
        Storage errors, including too little free space, propagate.
        """
        size = 0
        try:
            async with session.get(url, timeout=VIDEO_TIMEOUT) as response:
                response.raise_for_status()
                length = response.content_length
                if limit and length and length > limit:
                    return "too_large"
                async for chunk in response.content.iter_chunked(1024 * 1024):
                    size += len(chunk)
                    if limit and size > limit:
                        return "too_large"
                    await self._locked_job(storage.write_chunk, root, temporary, chunk, STOP_FREE_SPACE)
        except (ClientError, TimeoutError) as err:
            return "gone" if _media_gone(err) else "waiting"
        except asyncio.CancelledError:
            self._leftovers_cleared.discard("video")  # tidied at the next scan, under the lock
            raise
        except BaseException:
            async with self._files_lock:
                with suppress(OSError):
                    await self._locked_job(storage.discard, root, temporary)
            raise
        return size if size and (not length or size == length) else "waiting"

    # The clock ---------------------------------------------------------------------------

    def _age_cutoff(self, cutoff: str | None) -> str | None:
        """The time limit's cutoff, or None while the clock may be wrong."""
        if cutoff and not self._clock_ok():
            _LOGGER.debug("Birdfy media archive: not deleting by age until the clock is confirmed")
            return None
        return cutoff

    def _clock_ok(self) -> bool:
        """True only when the clock was recently confirmed against Birdfy's servers."""
        if not self._connected or self._clock_jumped or self._server_skew is None or self._server_checked is None:
            return False
        if not timedelta(0) <= dt_util.utcnow() - self._server_checked <= SERVER_TIME_MAX_AGE:
            return False
        return abs(self._server_skew) <= CLOCK_TOLERANCE

    def _check_clock_jump(self) -> None:
        """Notice when the clock moves differently from the time that really passed."""
        now = dt_util.utcnow()
        steady = time.monotonic()
        if self._clock_reference is not None:
            wall, before = self._clock_reference
            if abs((now - wall) - timedelta(seconds=steady - before)) > CLOCK_JUMP:
                self._clock_jumped = True
                self._server_skew = None
                self._server_time_failed = None
        self._clock_reference = (now, steady)

    def _server_time_due(self) -> bool:
        now = dt_util.utcnow()
        if self._server_time_failed and timedelta(0) <= now - self._server_time_failed < SERVER_TIME_RETRY:
            return False
        return (self._server_skew is None or self._server_checked is None
                or not timedelta(0) <= now - self._server_checked <= SERVER_TIME_CHECK)

    async def _check_server_time(self) -> None:
        """Ask Birdfy's server for its time: one small request that sends nothing else."""
        base = getattr(self._coordinator.api, "api_base", None) if self._coordinator else None
        if not isinstance(base, str) or not base.startswith("https://"):
            return
        urls = [base]
        for source, target in ((PRIMARY_DOMAIN, FALLBACK_DOMAIN), (FALLBACK_DOMAIN, PRIMARY_DOMAIN)):
            if (twin := _swap_domain(base, source, target)) != base:
                urls.append(twin)  # the same servers under their other name
                break
        checked = self._server_checked
        session = async_get_clientsession(self.hass)
        for url in urls:
            try:
                async with session.head(url, timeout=ClientTimeout(total=15), allow_redirects=False) as response:
                    if response.status < 500 and self._note_server_time(response):
                        break
            except (ClientError, TimeoutError) as err:
                _LOGGER.debug("Birdfy server time check failed: %s", type(err).__name__)
        if self._server_checked == checked:
            self._server_time_failed = dt_util.utcnow()

    def _note_server_time(self, response: Any) -> bool:
        """Only from Birdfy's own API servers: media can come from elsewhere."""
        with suppress(KeyError, TypeError, ValueError, IndexError):
            server = parsedate_to_datetime(response.headers["Date"])
            if server.tzinfo is not None:
                self._server_skew = dt_util.utcnow() - server
                self._server_checked = dt_util.utcnow()
                self._clock_jumped = False
                return True
        return False

    # Notifications -------------------------------------------------------------------------

    async def _text(self, key: str, **placeholders: Any) -> str:
        """A message in Home Assistant's language (from the translations' exceptions)."""
        translations = await async_get_translations(self.hass, self.hass.config.language, "exceptions", {DOMAIN})
        text = translations.get(f"component.{DOMAIN}.exceptions.{key}.message", key)
        with suppress(KeyError, IndexError, ValueError):
            text = text.format(**placeholders)
        return text

    async def location_label(self, root: Any) -> str:
        """The media folder, or the name of the share an archive is on."""
        return root.parent.parent.name if not storage.is_local(root) else await self._text("archive_local")

    async def _notify(self, kind: str, key: str, **placeholders: Any) -> None:
        persistent_notification.async_create(
            self.hass,
            await self._text(key, **placeholders),
            title=await self._text("archive_title"),
            notification_id=f"{DOMAIN}_move_{kind}_{self.entry_id}",
        )

    # Moving saved files ------------------------------------------------------------------

    def active_move(self, kind: str) -> dict[str, Any] | None:
        """The move of saved files into this kind's location, if one is under way."""
        move = self._data.get("moves", {}).get(kind)
        if isinstance(move, dict) and move.get("to") == str(self.settings[kind].root) and isinstance(move.get("from"), str):
            return move
        return None

    async def async_request_move(self, kind: str, source: Any, dest: Any) -> bool:
        """Remember to move the saved files at source to dest, the new location.

        Called by the settings just before they reload the integration with the new
        location; the move itself runs in the background, a little at each scan.
        """
        if self._stopping or self._move_requested:
            return False  # stopping, or another window's move goes first
        # Claimed at once (before any wait), so no other window saves or deletes meanwhile.
        self._move_requested = True  # about to reload: nothing more is noted or scanned
        moves = self._data.setdefault("moves", {})
        self._busy += 1  # no new scan meanwhile
        try:
            await self._stop_scan()
            async with self._files_lock:
                if self._stopping:
                    self._move_requested = False
                    return False
                moves[kind] = {"from": str(source), "to": str(dest), "moved": 0, "bytes": 0}
                await self._store.async_save(self._data)
                self._move_saved = True
                self._dirty = False
        except BaseException:
            if not self._move_saved:  # this call claimed the request: give it back
                moves.pop(kind, None)
                self._move_requested = False
            raise
        finally:
            self._busy -= 1
        # The move is stored: the notification can't hold up (or fail) the reload.
        self.hass.async_create_task(self._notify_started(kind, source, dest))
        return True

    async def _notify_started(self, kind: str, source: Any, dest: Any) -> None:
        try:
            await self._notify(kind, "archive_move_started", media=await self._text(f"archive_{kind}s"),
                               old=await self.location_label(storage.Path(source)),
                               new=await self.location_label(storage.Path(dest)))
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Birdfy move notification failed: %s", type(err).__name__)

    async def async_cancel_move(self, kind: str) -> dict[str, Any] | None:
        """Stop a move: files moved stay at the new location, the rest where they were."""
        if self.active_move(kind) is None:
            return None
        self._busy += 1
        try:
            await self._stop_scan()
            async with self._files_lock:
                move = self.active_move(kind)  # it may have finished meanwhile
                if move is None or self._stopping:
                    return None
                self._data["moves"].pop(kind, None)
                self._move_conflicts.pop(kind, None)
                self._leftovers_cleared.discard(kind)  # an unfinished copy may be left
                self._dirty = True
                await self._store.async_save(self._data)
                self._dirty = False
                # Saving may be off, so no scan would tidy a copy cut short: do it now.
                with suppress(OSError):
                    await self._locked_job(storage.remove_leftovers, self.settings[kind].root,
                                           cameras=await self.async_own_cameras(), busy=frozenset(self._writing))
        finally:
            self._busy -= 1
        if not self.enabled and not any(self.active_move(other) for other in KINDS):
            self._stop_timers()  # nothing left for the scans to do
        await self._notify(kind, "archive_move_stopped", media=await self._text(f"archive_{kind}s"),
                           moved=f"{move['moved']:,}", old=await self.location_label(storage.Path(move["from"])),
                           new=await self.location_label(self.settings[kind].root))
        return move

    async def _move_waiting(self, kind: str, move: dict[str, Any], problem: str) -> None:
        """Say once why a move is waiting."""
        if move.get("problem") == problem:
            return
        move["problem"] = problem
        _LOGGER.warning("Moving saved Birdfy %ss is waiting: %s", kind, problem)
        await self._notify(kind, f"archive_move_{problem}", media=await self._text(f"archive_{kind}s"),
                           moved=f"{move['moved']:,}", old=await self.location_label(storage.Path(move["from"])),
                           new=await self.location_label(self.settings[kind].root))

    async def _continue_moves(self) -> set[str]:
        """Carry on with any move of saved files; returns the kinds still moving."""
        moving = any(self.active_move(kind) for kind in self.settings)
        if moving:
            self._changes += 1  # the gallery's list is read again, during the move and after it
        try:
            return await self._carry_on_moves()
        finally:
            if moving:
                self._changes += 1

    async def _carry_on_moves(self) -> set[str]:
        still: set[str] = set()
        for kind, settings in self.settings.items():
            move = self.active_move(kind)
            if move is None:
                continue
            root = settings.root
            source = storage.Path(move["from"])
            if not storage.roots_ok(source, root):
                self._data["moves"].pop(kind, None)
                persistent_notification.async_dismiss(self.hass, f"{DOMAIN}_move_{kind}_{self.entry_id}")
                self._save_later()
                continue
            try:
                files = await self._locked_job(
                    storage.move_list, source, root, settings.extensions, cameras=await self.async_own_cameras())
            except storage.SameStorage:
                self._data["moves"].pop(kind, None)
                self._save_later()
                await self._notify(kind, "archive_move_same", media=await self._text(f"archive_{kind}s"),
                                   old=await self.location_label(source), new=await self.location_label(root))
                continue
            except OSError:
                await self._move_waiting(kind, move, "unavailable")
                self._save_later()
                still.add(kind)
                continue
            deadline = time.monotonic() + MOVE_SECONDS_PER_SCAN
            # Conflicts stay at the old location: compared once, then skipped by later scans.
            known = self._move_conflicts.setdefault(kind, set())
            handed_over: set[str] = set()  # cameras another account has had since the list was made
            done, retry, stopped = True, False, False
            for index, relative in enumerate(file for file in files if file not in known):
                if index and time.monotonic() > deadline:
                    done = False
                    break
                if _camera_of(relative) in handed_over:
                    continue  # another account's camera now: its files stay put
                pending = str(storage.temporary_name(root / relative))
                async with self._files_lock:
                    busy = pending in self._writing
                    if not busy:
                        self._writing.add(pending)
                if busy:
                    done = False  # being written for another Birdfy account: next time
                    continue
                try:
                    # The copy is made without the file lock; only putting it in place
                    # and deleting the original take it.
                    temporary, length, conflict, stamp = await self._locked_job(
                        storage.stage_move, source, root, relative, STOP_FREE_SPACE)
                    if conflict:
                        outcome, copied = "conflict", 0
                    else:
                        async with self._files_lock:
                            if self.active_move(kind) is not move:
                                if temporary is not None:
                                    with suppress(OSError):
                                        await self._locked_job(temporary.unlink, True)
                                stopped = True
                                break
                            if _camera_of(relative) not in await self.async_own_cameras():
                                # handed to another account meanwhile: its files stay put
                                handed_over.add(_camera_of(relative))
                                if temporary is not None:
                                    with suppress(OSError):
                                        await self._locked_job(storage.discard, root, temporary)
                                outcome, copied = "handed_over", 0
                            else:
                                outcome, copied = await self._locked_job(
                                    storage.finish_move, source, root, relative, temporary, length, stamp)
                except asyncio.CancelledError:
                    self._leftovers_cleared.discard(kind)  # a copy cut short is tidied next time
                    raise
                except storage.NoRoom:
                    await self._move_waiting(kind, move, "no_room")
                    done = False
                    break
                except OSError:
                    await self._move_waiting(kind, move, "unavailable")
                    self._leftovers_cleared.discard(kind)
                    done = False
                    break
                finally:
                    self._writing.discard(pending)
                if outcome == "moved":
                    move["moved"] += 1
                    move["bytes"] += copied
                    if move.pop("problem", None):
                        persistent_notification.async_dismiss(self.hass, f"{DOMAIN}_move_{kind}_{self.entry_id}")
                elif outcome == "conflict":
                    known.add(relative)
                elif outcome == "retry":
                    retry = True
                if index % 50 == 49:
                    self._save_later()
            if stopped:
                continue
            if not done or retry:
                self._save_later()
                still.add(kind)
                continue
            self._data["moves"].pop(kind, None)
            self._pruned.pop(kind, None)  # the files moved here count from now on
            conflicts = len(self._move_conflicts.pop(kind, set()) & set(files))  # still at the old place
            self._dirty = True
            await self._store.async_save(self._data)
            self._dirty = False
            await self._notify(
                kind, "archive_move_done_conflicts" if conflicts else "archive_move_done",
                media=await self._text(f"archive_{kind}s"), moved=f"{move['moved']:,}",
                size=storage.size_text(move["bytes"]), conflicts=f"{conflicts:,}",
                old=await self.location_label(source), new=await self.location_label(root),
            )
        return still

    # Deleting saved media -----------------------------------------------------------------

    async def async_delete_media(
        self, kinds: list[str], previewed: Mapping[str, tuple[str, list[str]]] | None = None,
        collection: bool = False,
    ) -> dict[str, dict[str, Any]]:
        """Permanently delete the saved photos and/or videos at their current locations.

        By kind: count and bytes deleted, and a status: "done", "partly" (the storage
        stopped answering partway), "unreachable", "moving" or "changed" (nothing
        deleted). What was noted about the visits is kept, so they aren't downloaded
        again. With previewed (by kind: the location and the files the preview counted),
        only those files are deleted, and nothing if the location has changed since.
        The Collection is deleted too only with collection=True.
        """
        results: dict[str, dict[str, Any]] = {}
        self._busy += 1
        try:
            await self._stop_scan()
            async with self._files_lock:
                # Everything is checked before anything is deleted.
                for kind in kinds:
                    problem = None
                    if self._stopping:
                        problem = "unreachable"
                    elif self._move_requested or self.active_move(kind):
                        problem = "moving"
                    elif previewed is not None and previewed.get(kind, ("", []))[0] != str(self.settings[kind].root):
                        problem = "changed"
                    if problem:
                        return {one: {"count": 0, "bytes": 0, "status": problem} for one in kinds}
                for kind in kinds:
                    settings = self.settings[kind]
                    only = previewed[kind][1] if previewed is not None else None
                    self._forget_checks(settings, only)
                    try:
                        count, size = await self._locked_job(
                            storage.delete_saved, settings.root, settings.extensions, collection, only,
                            cameras=await self.async_own_cameras())
                        results[kind] = {"count": count, "bytes": size, "status": "done"}
                    except storage.PartlyDeleted as err:
                        results[kind] = {"count": err.count, "bytes": err.size, "status": "partly"}
                    except OSError:
                        results[kind] = {"count": 0, "bytes": 0, "status": "unreachable"}
                    with suppress(OSError):
                        status = self.status[kind]
                        status.size, status.count, status.oldest = await self._locked_job(
                            storage.archive_usage, settings.root, settings.extensions,
                            cameras=await self.async_own_cameras())
        finally:
            self._changes += 1
            self._busy -= 1
        return results

    # The gallery and the Collection --------------------------------------------------------

    async def async_gallery(self, kind: str, language: str, collection_only: bool) -> Source:
        """This account's saved files of one kind for the gallery, with its visits.

        The list of files is kept for a minute, or until something changes here, so
        paging and filtering don't read the whole storage each time.
        """
        settings = self.settings[kind]
        cameras = await self.async_own_cameras()
        key = (kind, str(settings.root), cameras, collection_only)
        kept = self._gallery.get(key)
        if kept is not None and kept[0] == self._changes and time.monotonic() - kept[1] < GALLERY_SECONDS:
            files = kept[2]
        else:
            changes = self._changes
            files = await self.hass.async_add_executor_job(partial(
                storage.gallery_files, settings.root, settings.extensions, cameras=cameras,
                collection_only=collection_only))
            # Kept by the count from before the walk: a change during it makes the next
            # request walk again.
            self._gallery = {one: kept for one, kept in self._gallery.items() if kept[0] == self._changes}
            self._gallery[key] = (changes, time.monotonic(), files)
        return Source(
            root=settings.root, photo_root=self.settings["photo"].root, files=files,
            visits=self._gallery_visits(language), cameras={camera_folder(serial): serial for serial in self._serials()},
        )

    def _serials(self) -> set[str]:
        serials = {key.split(":", 1)[0] for key in self._data["records"]}
        if self._coordinator is not None:
            serials |= set(self._coordinator.states)
        return serials

    def _gallery_visits(self, language: str) -> dict[str, Visit]:
        """The saved visits by folder ("<camera>/<day>/<visit>"), named as the gallery shows them."""
        history = self._coordinator.history if self._coordinator is not None else None
        species: dict[str, dict[str, Any]] = {}
        visits: dict[str, Visit] = {}
        for key, record in self._data["records"].items():
            folder = record.get("folder")
            if not storage.valid_visit_folder(folder):
                continue
            serial, alarm_id = key.split(":", 1)
            kind = record.get("kind")
            label = str(record.get("label") or "")
            if kind == "motion":
                names: tuple[str, ...] = ()
            elif kind == "animal":
                names = tuple(n for n in [label[7:].replace("_", " ").strip()] if n)
                names = tuple(name[:1].upper() + name[1:] for name in names)
            else:
                kind = "bird"
                if serial not in species:
                    species[serial] = dict(history.visit_ids(serial)) if history is not None else {}
                labels = (species[serial].get(alarm_id) or {}).get("species") or []
                names = tuple(dict.fromkeys(translate(name, language) for name in _species_labels(labels)))
                if not names and label not in ("", "bird"):
                    names = (translate(label.replace("_", " "), language),)
            photos = tuple(name for name in record.get("photos", []) if isinstance(name, str))
            visits[f"{camera_folder(serial)}/{folder}"] = Visit(kind, names, photos)
        return visits

    async def async_collection(self, kind: str, relative: str, save: bool, confirm: bool = False) -> dict[str, Any]:
        """Save a saved file to the Collection, or take it back out.

        Taking out a file the limits would then delete needs confirm; without it the
        answer says why ("age" or "space") and nothing changes. Raises ValueError for a
        file that isn't this account's, FileNotFoundError if it's gone, FileExistsError
        if its other place is taken, ArchiveBusy while files are being moved, and
        OSError if the storage doesn't answer.
        """
        settings = self.settings[kind]
        if not storage.is_media_name(relative, settings.extensions):
            raise ValueError("Not a saved file")
        root = settings.root
        # With saving off the limits don't run, so nothing taken out is deleted.
        cutoff = settings.cutoff(self._today()) if settings.enabled else None
        limit = settings.limit if settings.enabled else 0
        async with self._files_lock:
            if self._stopping or self._move_requested or self.active_move(kind):
                raise ArchiveBusy
            cameras = await self.async_own_cameras()
            if relative.split("/", 1)[0] not in cameras:
                raise ValueError("Another account's file")
            if await self._locked_job(storage.collected, root, relative) == save:
                place = f"{storage.COLLECTION}/{relative}" if save else relative
                return {"collected": save, "deleted": False,
                        "media_content_id": media_link(storage.media_path(root), place)}
            reason = None
            effective = self._age_cutoff(cutoff)  # what the limits use: no age while the clock is unchecked
            if not save and (cutoff or limit):
                reason = await self._locked_job(
                    storage.past_limit, root, settings.extensions, relative, cutoff, limit, cameras=cameras,
                    plan_cutoff=effective)
                if reason and not confirm:
                    return {"collected": True, "deleted": False, "confirm": reason,
                            "days": settings.days, "limit_gb": round(limit / GIB, 1)}
            # Counted before and after, as a move is: the gallery's list is read again
            # whatever happens, and a listing taken meanwhile isn't kept.
            self._changes += 1
            try:
                await self._locked_job(storage.collect, root, relative, save)
                # The limits themselves run at the next scan (this file isn't counted as
                # they last measured). Here only a confirmed file the limits would delete
                # straight away is deleted: nothing else is, whoever asked.
                self._pruned.pop(kind, None)
                waiting = reason == "age" and effective is None
                deleted = failed = False
                if reason and not waiting:
                    try:
                        await self._locked_job(storage.remove_saved, root, relative)
                        deleted = True
                    except OSError:
                        failed = True  # out of the Collection, but still there: the limits delete it later
            finally:
                self._changes += 1
        answer: dict[str, Any] = {"collected": save, "deleted": deleted, "waiting_for_clock": waiting}
        if failed:
            answer["delete_failed"] = True
        if not deleted:
            place = f"{storage.COLLECTION}/{relative}" if save else relative
            answer["media_content_id"] = media_link(storage.media_path(root), place)
        return answer

    # Diagnostics -------------------------------------------------------------------------

    def diagnostics(self) -> dict[str, Any]:
        """The archive's state for a diagnostics download: no paths, names or links."""
        records = list(self._data["records"].values())
        kinds: dict[str, Any] = {}
        for kind, settings in self.settings.items():
            status = self.status[kind]
            move = self.active_move(kind)
            kinds[kind] = {
                "enabled": settings.enabled,
                "on_network_storage": bool(settings.location),
                "days": settings.days,
                "limit_gb": round(settings.limit / GIB, 1),
                "available": status.available,
                "free_gb": round(status.free / GIB, 1) if status.free is not None else None,
                "saved_files": status.count,
                "saved_gb": round(status.size / GIB, 2),
                "oldest_day": status.oldest[:10] if status.oldest else None,
                "visits_done": sum(1 for record in records if record.get(f"{kind}_done")),
                "visits_gone": sum(1 for record in records if record.get(f"{kind}_gone")),
                "move": {"moved": move.get("moved"), "problem": move.get("problem")} if move else None,
            }
        return {
            "save_motion": self.save_motion,
            "save_animals": self.save_animals,
            "noted": {kind: sum(1 for record in records if record.get("kind") == kind) for kind in _RANK},
            "nest_recordings": sum(1 for record in records if record.get("nest")),
            "clock_confirmed": self._clock_ok(),
            "media": kinds,
        }

    # Repairs -----------------------------------------------------------------------------

    def location_name(self, settings: ArchiveSettings) -> str:
        """For the Repairs text: the share's name, or the media folder."""
        return settings.location or self._local_label

    @callback
    def _update_issues(self) -> bool:
        """Repairs warnings: low free space, and a share unavailable for a day.

        Returns True when what is stored about an unavailable share changed.
        """
        unavailable = self._data.setdefault("unavailable_since", {})
        before = {kind: dict(value) for kind, value in unavailable.items() if isinstance(value, dict)}
        now = dt_util.utcnow()
        for kind, settings in self.settings.items():
            status = self.status[kind]
            if settings.enabled and status.available is None and not self.active_move(kind):
                continue  # not checked yet (a scan cut short): its warnings and times stay
            space = f"archive_space_{kind}_{self.entry_id}"
            share = f"archive_share_{kind}_{self.entry_id}"
            placeholders = {"location": self.location_name(settings)}
            if settings.enabled and status.available and status.free is not None and status.free < LOW_FREE_SPACE:
                ir.async_create_issue(
                    self.hass, DOMAIN, space, is_fixable=False, severity=ir.IssueSeverity.WARNING,
                    translation_key=f"archive_paused_{kind}" if status.free < STOP_FREE_SPACE else f"archive_low_space_{kind}",
                    translation_placeholders={**placeholders, "free": storage.size_text(status.free)},
                )
            else:
                # Not measured now (moving here, or unavailable): an old warning no longer applies.
                ir.async_delete_issue(self.hass, DOMAIN, space)
            if settings.enabled and settings.location and status.available is False:
                since = unavailable.get(kind)
                if not isinstance(since, dict) or since.get("location") != settings.location:
                    since = unavailable[kind] = {"location": settings.location, "since": now.isoformat()}
                started = dt_util.parse_datetime(str(since.get("since"))) or now
                if now - started >= SHARE_WARNING_AFTER:
                    ir.async_create_issue(
                        self.hass, DOMAIN, share, is_fixable=False, severity=ir.IssueSeverity.WARNING,
                        translation_key=f"archive_share_unavailable_{kind}", translation_placeholders=placeholders,
                    )
                else:
                    ir.async_delete_issue(self.hass, DOMAIN, share)
            else:
                unavailable.pop(kind, None)
                ir.async_delete_issue(self.hass, DOMAIN, share)
        return unavailable != before

    @callback
    def _clear_issues(self) -> bool:
        """Remove the Repairs warnings; True when a stored unavailable time was cleared."""
        for kind in KINDS:
            for issue in (f"archive_space_{kind}", f"archive_share_{kind}"):
                ir.async_delete_issue(self.hass, DOMAIN, f"{issue}_{self.entry_id}")
        cleared = bool(self._data.get("unavailable_since"))
        self._data["unavailable_since"] = {}
        return cleared
