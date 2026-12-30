"""Persistent, per-camera bird visit history and statistics."""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
import logging
import math
import re
from typing import Any

from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .api import BirdfyApi, BirdfyAuthError, BirdfyError, BirdfyEvent
from .const import DOMAIN
from .species import translate

_LOGGER = logging.getLogger(__name__)
_PAGES_PER_POLL = 2
_PAGE_SIZE = 100
_MAX_STALLS = 3
_CATCH_UP_INTERVAL = timedelta(hours=6)
_EARLY_EVENTS = 2000  # at most, kept for the media archive until it's connected


_PLACEHOLDERS = {"", "bird", "unknown", "unknown bird", "none", "nest"}


def _species_labels(labels: list[str]) -> list[str]:
    """Labels that name a species, without "(male)" or "(female)"; no placeholders."""
    names = (re.sub(r"\s*\((male|female)\)$", "", label.strip(), flags=re.I)
             for label in labels if isinstance(label, str))
    return [name for name in names if name.lower() not in _PLACEHOLDERS]


def _names(labels: list[str], language: str) -> set[str]:
    return {translate(name, language) for name in _species_labels(labels)}


def _store_key(entry_id: str) -> str:
    return f"{DOMAIN}.history.{entry_id}"


def _backup_key(entry_id: str) -> str:
    return f"{_store_key(entry_id)}.unreadable"


async def async_remove_history(hass, entry_id: str) -> None:
    """Delete the stored history of a removed config entry (never the companion's)."""
    await Store(hass, 1, _store_key(entry_id)).async_remove()
    await Store(hass, 1, _backup_key(entry_id)).async_remove()


class VisitHistory:
    """Store raw species and timestamps, without media or account credentials."""

    def __init__(self, hass, entry_id: str, days: int) -> None:
        self._store = Store(hass, 1, _store_key(entry_id))
        self._backup_store = Store(hass, 1, _backup_key(entry_id))
        self._legacy_store = Store(hass, 1, "birdfy_archive.history")
        self.days = days
        self._data: dict[str, Any] = {"cameras": {}}
        self._legacy: dict[str, Any] = {}
        self._dirty = False
        self._checked: set[str] = set()
        self._retry_after: dict[str, datetime] = {}
        self._summaries: dict[tuple[str, str, str], dict[str, Any]] = {}
        self._catch_up_requested: set[str] = set()
        # Shown every event read (live and from history pages): the media archive.
        self._observer: Callable[[str, list[BirdfyEvent]], None] | None = None
        # Read before the archive was connected (the first update at setup): shown to it then.
        self._early: list[tuple[str, list[BirdfyEvent]]] | None = []

    async def async_load(self) -> None:
        """Load native records and the legacy companion snapshot read-only."""
        # Home Assistant moves a corrupt file aside; a readable one of the wrong shape
        # (edited by hand, for example) is ignored rather than stopping the setup.
        stored = await self._store.async_load()
        if isinstance(stored, dict) and isinstance(stored.get("cameras"), dict):
            self._data = stored
        elif stored is not None:
            # The next save replaces the file, so keep a copy: Birdfy only has recent visits.
            await self._backup_store.async_save(stored)
            _LOGGER.warning(
                "Ignoring the stored visit history: it has an unexpected format. A copy was kept in .storage/%s",
                self._backup_store.key,
            )
        legacy = await self._legacy_store.async_load()
        if isinstance(legacy, dict) and isinstance(legacy.get("events"), dict):
            self._legacy = legacy["events"]
        elif legacy is not None:
            _LOGGER.warning("Ignoring the Birdfy Local Archive history: it has an unexpected format")

    def _camera(self, serial: str, now: datetime) -> dict[str, Any]:
        cameras = self._data["cameras"]
        existing = serial in cameras
        if not existing:
            cameras[serial] = {"recording_since": now.isoformat(), "events": {}, "days": 0,
                               "last_sync": now.isoformat()}
            self._dirty = True
        camera = cameras[serial]
        if serial not in self._checked:
            self._checked.add(serial)
            # Import only cameras belonging to this config entry. Keep the companion
            # history and media untouched so the other two releases can migrate them.
            for key, record in self._legacy.items():
                prefix, _, alarm_id = str(key).partition(":")
                if prefix != serial or not alarm_id or not isinstance(record, dict) or record.get("motion"):
                    continue
                stamp = record.get("timestamp")
                timestamp = dt_util.parse_datetime(stamp) if isinstance(stamp, str) else None
                if timestamp is None:
                    continue
                media = record.get("media")
                labels = media.get("species") if isinstance(media, dict) else None
                if not isinstance(labels, list):
                    labels = record.get("species", [])
                if not isinstance(labels, list):
                    continue
                labels = [label for label in labels if isinstance(label, str)]
                if alarm_id not in camera["events"]:
                    camera["events"][alarm_id] = {"timestamp": timestamp.timestamp(), "species": labels}
                    self._dirty = True
                    self._summaries.clear()
            # A restarted installation catches up from its last successful window.
            if existing and not camera.get("pending"):
                self._start_catch_up(camera, now)
        if camera["days"] != self.days:
            camera["days"] = self.days
            previous = camera.get("pending") or {}
            if previous.get("import"):
                # A range changed mid-import continues the same import.
                base = {key: previous[key] for key in ("since", "until", "added", "correct") if key in previous}
            else:
                # Only visits from before recording started are earlier visits; later ones
                # are counted as they are found, like any catch-up. A camera seen for the
                # first time (an import chosen during setup) never showed a total, so
                # long-term statistics start at the imported total and need no correction.
                base = {"since": now.timestamp(),
                        "until": dt_util.parse_datetime(camera["recording_since"]).timestamp(),
                        "added": 0, "correct": existing}
            if self.days:
                start = None if self.days == -1 else now - timedelta(days=self.days)
                # "import" keeps the total unknown until the range has been read.
                camera["pending"] = {"start_ms": int(start.timestamp() * 1000) if start else None,
                                     "end_ms": int(now.timestamp() * 1000), "cursor": None,
                                     "import": True}
            else:
                self._start_catch_up(camera, now)
            if self.days or previous.get("import"):
                camera["pending"].update({**base, "import": True})
            self._dirty = True
        return camera

    def _start_catch_up(self, camera: dict[str, Any], now: datetime) -> None:
        previous = dt_util.parse_datetime(camera["last_sync"])
        start = previous - timedelta(minutes=5)
        if not self.days:
            start = max(start, dt_util.parse_datetime(camera["recording_since"]))
        camera["pending"] = {"start_ms": math.ceil(start.timestamp() * 1000),
                             "end_ms": int(now.timestamp() * 1000), "cursor": None}
        self._dirty = True

    def _record(self, camera: dict[str, Any], event: BirdfyEvent) -> bool:
        """Record a visit; True if it was not known before."""
        if not event.alarm_id or not event.timestamp or not event.is_bird:
            return False
        record = {"timestamp": event.timestamp, "species": list(event.species)}
        previous = camera["events"].get(event.alarm_id)
        if previous and _species_labels(previous["species"]) and not _species_labels(record["species"]):
            # A placeholder ("unknown", "bird") must not replace an identified species.
            record["species"] = previous["species"]
        # An incomplete later AI result must not erase an earlier identification.
        if previous and previous["species"] and not record["species"]:
            return False
        if previous != record:
            camera["events"][event.alarm_id] = record
            self._dirty = True
            self._summaries.clear()
        return previous is None

    @property
    def observer(self) -> Callable[[str, list[BirdfyEvent]], None] | None:
        return self._observer

    @observer.setter
    def observer(self, observer: Callable[[str, list[BirdfyEvent]], None] | None) -> None:
        self._observer = observer
        if observer is not None and self._early is not None:
            early, self._early = self._early, None
            for serial, events in early:
                self.observe(serial, events)

    def observe(self, serial: str, events: list[BirdfyEvent]) -> None:
        """Show events to the observer (the media archive)."""
        if self._observer is None:
            room = _EARLY_EVENTS - sum(len(one) for _, one in self._early or [])
            if self._early is not None and room > 0:
                self._early.append((serial, list(events)[:room]))
            return
        try:
            self._observer(serial, events)
        except Exception as err:  # noqa: BLE001
            # Only the kind of error: its text could hold event details.
            _LOGGER.error("The media archive could not note new events: %s", type(err).__name__)

    def request_catch_up(self) -> None:
        """Catch up every camera on its next update, e.g. after a lost connection."""
        self._catch_up_requested.update(self._data["cameras"])
        self._retry_after.clear()

    async def async_update(
        self, api: BirdfyApi, serial: str, events: list[BirdfyEvent], stories: bool = False
    ) -> None:
        """Record live events and process a bounded number of history pages.

        A nest box (stories) is read from its Stories instead of the event list.

        Only a sign-in failure propagates: history must never stop the normal poll.
        """
        try:
            await self._async_update(api, serial, events, stories)
        except BirdfyAuthError:
            raise
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Could not update the visit history of %s", serial)
            self._retry_after[serial] = dt_util.utcnow() + timedelta(minutes=5)

    async def _async_update(
        self, api: BirdfyApi, serial: str, events: list[BirdfyEvent], stories: bool
    ) -> None:
        now = dt_util.utcnow()
        self.observe(serial, events)
        get_page: Callable[..., Awaitable[tuple[list[BirdfyEvent], Any]]] = (
            api.async_get_story_page if stories else api.async_get_event_page
        )
        if stories and not (known := self._data["cameras"].get(serial, {})).get("stories"):
            # Up to 0.19.1 the import found nothing for a nest box: do it again, once.
            if known and self.days and known.get("days") == self.days:
                known["days"] = 0
                known.pop("pending", None)
        camera = self._camera(serial, now)
        if stories and not camera.get("stories"):
            camera["stories"] = True
            self._dirty = True
        start = dt_util.parse_datetime(camera["recording_since"]).timestamp()
        for event in events:
            if event.timestamp >= start or event.alarm_id in camera["events"]:
                self._record(camera, event)
        # A catch-up requested while an import or another catch-up is still running
        # waits for it, so the visits missed meanwhile are still found.
        if not camera.get("pending") and (
            serial in self._catch_up_requested
            or now - dt_util.parse_datetime(camera["last_sync"]) >= _CATCH_UP_INTERVAL
        ):
            self._catch_up_requested.discard(serial)
            self._start_catch_up(camera, now)
        pending = camera.get("pending")
        if pending and not self.days and (pending["start_ms"] is None or pending["start_ms"] < math.ceil(start * 1000)):
            # Also correct unfinished catch-up windows saved by older versions.
            camera["pending"] = {"start_ms": math.ceil(start * 1000),
                                 "end_ms": pending["end_ms"], "cursor": None}
            self._dirty = True
        if serial in self._retry_after and now < self._retry_after[serial]:
            return
        for _ in range(_PAGES_PER_POLL):
            pending = camera.get("pending")
            if not pending:
                break
            try:
                page, cursor = await get_page(
                    serial, limit=_PAGE_SIZE, cursor=pending.get("cursor"),
                    start_ms=pending.get("start_ms"), end_ms=pending.get("page_end_ms", pending["end_ms"]),
                )
            except BirdfyAuthError:
                raise
            except BirdfyError as err:
                _LOGGER.debug("Could not read visit history: %s", err)
                self._retry_after[serial] = now + timedelta(minutes=5)
                break
            self.observe(serial, page)
            for event in page:
                timestamp = int(event.timestamp * 1000)
                if (pending["start_ms"] is None or timestamp >= pending["start_ms"]) and timestamp <= pending["end_ms"]:
                    # Count the earlier visits only this import adds, never live ones.
                    if self._record(camera, event) and "added" in pending and event.timestamp < pending["until"]:
                        pending["added"] += 1
            oldest = min((int(event.timestamp * 1000) for event in page), default=None)
            previous_oldest = pending.get("oldest_ms")
            progressed = oldest is not None and (previous_oldest is None or oldest < previous_oldest)
            if oldest is not None:
                pending["oldest_ms"] = oldest if previous_oldest is None else min(oldest, previous_oldest)
            if not page or (pending["start_ms"] is not None and oldest is not None and oldest < pending["start_ms"]):
                done = True
            elif cursor and cursor != pending.get("cursor"):
                pending["cursor"], done = cursor, False
                pending.pop("stalls", None)
            elif not cursor and pending.get("cursor"):
                # A camera that pages with a cursor sends none on its last page: done.
                done = True
            elif not cursor and progressed:
                # Some cameras return no cursor: step the end of the window back instead.
                # The window keeps the oldest moment, so visits sharing it that did not
                # fit on this page are read next (the ones already read are known).
                pending.pop("cursor", None)
                pending["page_end_ms"], done = oldest + 1, False
                pending.pop("stalls", None)
            elif not cursor and "page_end_ms" in pending and all(
                pending["page_end_ms"] - 1 <= int(event.timestamp * 1000) <= pending["page_end_ms"]
                for event in page
            ):
                # Only visits at the very end of the window came back: move past that
                # moment, as before, to read anything older (an empty page ends it).
                if pending["start_ms"] is not None and oldest - 1 < pending["start_ms"]:
                    # That moment is the start of the range: nothing older is wanted.
                    done = True
                else:
                    pending["page_end_ms"], done = oldest - 1, False
                    pending.pop("stalls", None)
            else:
                # Preserve the unfinished window if the API stalls, but give up after a
                # few tries so a stuck import cannot block later catch-ups forever.
                pending["stalls"] = pending.get("stalls", 0) + 1
                self._dirty = True
                if pending["stalls"] < _MAX_STALLS:
                    _LOGGER.debug("Birdfy history paging stopped making progress for %s; retrying later", serial)
                    self._retry_after[serial] = now + timedelta(minutes=5)
                    break
                _LOGGER.warning("Birdfy history paging for %s made no progress; import finished early", serial)
                done = True
            if done:
                camera["last_sync"] = dt_util.utc_from_timestamp(pending["end_ms"] / 1000).isoformat()
                camera.pop("pending")
                self._queue_correction(camera, pending, now)
            self._dirty = True
            if done:
                break

    def _queue_correction(self, camera: dict[str, Any], pending: dict[str, Any], now: datetime) -> None:
        """Remember how many visits a finished import added, for the statistics correction."""
        # Not for catch-ups, imports chosen during setup, or imports started by 0.14.0.
        added = pending.get("added", 0)
        if pending.get("import") and pending.get("correct") and added > 0:
            camera.setdefault("corrections", []).append(
                {"amount": added, "since": pending["since"], "finished": now.timestamp()}
            )

    def corrections(self, serial: str) -> list[dict[str, Any]]:
        """Statistics corrections still to be settled for a camera, oldest first."""
        return self._data["cameras"].get(serial, {}).get("corrections", [])

    def mark_dirty(self) -> None:
        """Save on the next poll."""
        self._dirty = True

    async def async_drop_corrections(self, serial: str, settled: list[dict[str, Any]]) -> None:
        """Remove settled corrections and save right away."""
        camera = self._data["cameras"].get(serial, {})
        remaining = [c for c in camera.get("corrections", []) if not any(c is s for s in settled)]
        if remaining:
            camera["corrections"] = remaining
        else:
            camera.pop("corrections", None)
        self._dirty = True
        await self.async_save()

    async def async_save(self) -> None:
        if not self._dirty:
            return
        # Cleared first, so changes made while saving are saved next time.
        self._dirty = False
        try:
            await self._store.async_save(self._data)
        except asyncio.CancelledError:
            # Stopped mid-save (e.g. while Home Assistant shuts down): save next time.
            self._dirty = True
            raise
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Could not save the visit history")
            self._dirty = True

    def serials(self) -> list[str]:
        """Every camera with stored history, including cameras no longer on the account."""
        return list(self._data["cameras"])

    def visits(self, serial: str) -> list[dict[str, Any]]:
        """The stored visits of a camera: timestamp and species labels as reported."""
        return list(self._data["cameras"].get(serial, {}).get("events", {}).values())

    def visit_ids(self, serial: str) -> list[tuple[str, dict[str, Any]]]:
        """The stored visits of a camera with their Birdfy event IDs."""
        return list(self._data["cameras"].get(serial, {}).get("events", {}).items())

    def new_species(self, serial: str, visits: list[BirdfyEvent]) -> dict[str, list[str]]:
        """Species that first appear in these new visits (oldest first), by event ID.

        Empty while earlier visits are still being imported: they could have them.
        """
        if not visits or self.importing(serial):
            return {}
        ids = {visit.alarm_id for visit in visits}
        known = {
            name
            for event_id, record in self.visit_ids(serial)
            if event_id not in ids
            for name in _species_labels(record["species"])
        }
        found: dict[str, list[str]] = {}
        for visit in visits:
            names = [name for name in dict.fromkeys(_species_labels(visit.species)) if name not in known]
            if names:
                found[visit.alarm_id] = names
                known.update(names)
        return found

    def importing(self, serial: str) -> bool:
        """True while an import range is still being read (not a routine catch-up)."""
        return bool((self._data["cameras"].get(serial, {}).get("pending") or {}).get("import"))

    def total(self, serial: str) -> int | None:
        """Visit count, or None while an import range is still being read."""
        camera = self._data["cameras"].get(serial, {})
        if (camera.get("pending") or {}).get("import"):
            return None
        return len(camera.get("events", {}))

    def summary(self, serial: str, language: str) -> dict[str, Any]:
        """Derive counts and first/last seen from the original event labels."""
        # The daily window moves at the start of each month.
        key = (serial, language, dt_util.now().strftime("%Y-%m"))
        if key not in self._summaries:
            self._summaries = {k: v for k, v in self._summaries.items() if k[2] == key[2]}
            self._summaries[key] = self._summary(serial, language)
        summary = dict(self._summaries[key])
        camera = self._data["cameras"].get(serial, {})
        pending = camera.get("pending") or {}
        summary["history_import_pending"] = bool(pending)
        # While an import runs the total is unknown: show when it started and what it has so far.
        importing = pending.get("import") and pending.get("since")
        summary["import_started"] = dt_util.utc_from_timestamp(pending["since"]).isoformat() if importing else None
        summary["saved_visits"] = len(camera.get("events", {}))
        return summary

    def _summary(self, serial: str, language: str) -> dict[str, Any]:
        camera = self._data["cameras"].get(serial, {})
        events = camera.get("events", {})
        counts, days, months, hours = Counter(), Counter(), Counter(), Counter()
        # Daily totals cover this month and last month; monthly totals cover everything.
        this_month = dt_util.now().date().replace(day=1)
        daily_from = (this_month - timedelta(days=1)).replace(day=1).isoformat()
        first, last = {}, {}
        earliest = None
        unidentified = 0
        for visit in events.values():
            stamp = dt_util.utc_from_timestamp(visit["timestamp"])
            local = dt_util.as_local(stamp)
            earliest = stamp if earliest is None else min(earliest, stamp)
            day = local.date().isoformat()
            months[day[:7]] += 1
            if day >= daily_from:
                days[day] += 1
            hours[str(local.hour)] += 1
            names = _names(visit["species"], language)
            if not names:
                unidentified += 1
            for name in names:
                counts[name] += 1
                first[name] = min(first.get(name, stamp), stamp)
                last[name] = max(last.get(name, stamp), stamp)
        return {
            "recording_since": camera.get("recording_since"),
            "earliest_saved_visit": earliest.isoformat() if earliest else None,
            "history_import_pending": bool(camera.get("pending")),
            "unidentified_visits": unidentified,
            "species": dict(counts.most_common()),
            "first_seen": {name: stamp.isoformat() for name, stamp in first.items()},
            "last_seen": {name: stamp.isoformat() for name, stamp in last.items()},
            "visits_by_day": dict(sorted(days.items())),
            "visits_by_month": dict(sorted(months.items())),
            "visits_by_hour": dict(hours),
        }
