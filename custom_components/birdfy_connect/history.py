"""Persistent, per-camera bird visit history and statistics."""

from __future__ import annotations

from collections import Counter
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


def _names(labels: list[str], language: str) -> set[str]:
    return {
        translate(re.sub(r"\s*\((male|female)\)$", "", label.strip(), flags=re.I), language)
        for label in labels
        if isinstance(label, str) and label.strip().lower() not in {"", "bird", "unknown", "none"}
    }


def _store_key(entry_id: str) -> str:
    return f"{DOMAIN}.history.{entry_id}"


async def async_remove_history(hass, entry_id: str) -> None:
    """Delete the stored history of a removed config entry (never the companion's)."""
    await Store(hass, 1, _store_key(entry_id)).async_remove()


class VisitHistory:
    """Store raw species and timestamps, without media or account credentials."""

    def __init__(self, hass, entry_id: str, days: int) -> None:
        self._store = Store(hass, 1, _store_key(entry_id))
        self._legacy_store = Store(hass, 1, "birdfy_archive.history")
        self.days = days
        self._data: dict[str, Any] = {"cameras": {}}
        self._legacy: dict[str, Any] = {}
        self._dirty = False
        self._checked: set[str] = set()
        self._retry_after: dict[str, datetime] = {}
        self._summaries: dict[tuple[str, str, str], dict[str, Any]] = {}
        self._catch_up_requested: set[str] = set()

    async def async_load(self) -> None:
        """Load native records and the legacy companion snapshot read-only."""
        if stored := await self._store.async_load():
            self._data = stored
        if legacy := await self._legacy_store.async_load():
            self._legacy = legacy.get("events", {})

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
            if self.days:
                start = None if self.days == -1 else now - timedelta(days=self.days)
                # "import" keeps the total unknown until the range has been read, so
                # long-term statistics do not see the imported visits as one jump.
                camera["pending"] = {"start_ms": int(start.timestamp() * 1000) if start else None,
                                     "end_ms": int(now.timestamp() * 1000), "cursor": None,
                                     "import": True}
            else:
                self._start_catch_up(camera, now)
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

    def _record(self, camera: dict[str, Any], event: BirdfyEvent) -> None:
        if not event.alarm_id or not event.timestamp or not event.is_bird:
            return
        record = {"timestamp": event.timestamp, "species": list(event.species)}
        previous = camera["events"].get(event.alarm_id)
        # An incomplete later AI result must not erase an earlier identification.
        if previous and previous["species"] and not record["species"]:
            return
        if previous != record:
            camera["events"][event.alarm_id] = record
            self._dirty = True
            self._summaries.clear()

    def request_catch_up(self) -> None:
        """Catch up every camera on its next update, e.g. after a lost connection."""
        self._catch_up_requested.update(self._data["cameras"])
        self._retry_after.clear()

    async def async_update(self, api: BirdfyApi, serial: str, events: list[BirdfyEvent]) -> None:
        """Record live events and process a bounded number of history pages.

        Only a sign-in failure propagates: history must never stop the normal poll.
        """
        try:
            await self._async_update(api, serial, events)
        except BirdfyAuthError:
            raise
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Could not update the visit history of %s", serial)
            self._retry_after[serial] = dt_util.utcnow() + timedelta(minutes=5)

    async def _async_update(self, api: BirdfyApi, serial: str, events: list[BirdfyEvent]) -> None:
        now = dt_util.utcnow()
        camera = self._camera(serial, now)
        start = dt_util.parse_datetime(camera["recording_since"]).timestamp()
        for event in events:
            if event.timestamp >= start or event.alarm_id in camera["events"]:
                self._record(camera, event)
        requested = serial in self._catch_up_requested
        self._catch_up_requested.discard(serial)
        if not camera.get("pending") and (
            requested or now - dt_util.parse_datetime(camera["last_sync"]) >= _CATCH_UP_INTERVAL
        ):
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
                page, cursor = await api.async_get_event_page(
                    serial, limit=_PAGE_SIZE, cursor=pending.get("cursor"),
                    start_ms=pending.get("start_ms"), end_ms=pending.get("page_end_ms", pending["end_ms"]),
                )
            except BirdfyAuthError:
                raise
            except BirdfyError as err:
                _LOGGER.debug("Could not read visit history: %s", err)
                self._retry_after[serial] = now + timedelta(minutes=5)
                break
            for event in page:
                timestamp = int(event.timestamp * 1000)
                if (pending["start_ms"] is None or timestamp >= pending["start_ms"]) and timestamp <= pending["end_ms"]:
                    self._record(camera, event)
            oldest = min((int(event.timestamp * 1000) for event in page), default=None)
            previous_oldest = pending.get("oldest_ms")
            progressed = oldest is not None and (previous_oldest is None or oldest < previous_oldest)
            if oldest is not None:
                pending["oldest_ms"] = oldest if previous_oldest is None else min(oldest, previous_oldest)
            if not page or (pending["start_ms"] is not None and oldest is not None and oldest < pending["start_ms"]):
                done = True
            elif cursor and cursor != pending.get("cursor"):
                pending["cursor"], done = cursor, False
            elif not cursor and progressed:
                # Some cameras return no cursor: step the end of the window back instead.
                pending.pop("cursor", None)
                pending["page_end_ms"], done = oldest - 1, False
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
            self._dirty = True
            if done:
                break

    async def async_save(self) -> None:
        if not self._dirty:
            return
        try:
            await self._store.async_save(self._data)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Could not save the visit history")
            return
        self._dirty = False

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
        summary["history_import_pending"] = bool(camera.get("pending"))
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
        for visit in events.values():
            stamp = dt_util.utc_from_timestamp(visit["timestamp"])
            local = dt_util.as_local(stamp)
            earliest = stamp if earliest is None else min(earliest, stamp)
            day = local.date().isoformat()
            months[day[:7]] += 1
            if day >= daily_from:
                days[day] += 1
            hours[str(local.hour)] += 1
            for name in _names(visit["species"], language):
                counts[name] += 1
                first[name] = min(first.get(name, stamp), stamp)
                last[name] = max(last.get(name, stamp), stamp)
        return {
            "recording_since": camera.get("recording_since"),
            "earliest_saved_visit": earliest.isoformat() if earliest else None,
            "history_import_pending": bool(camera.get("pending")),
            "species": dict(counts.most_common()),
            "first_seen": {name: stamp.isoformat() for name, stamp in first.items()},
            "last_seen": {name: stamp.isoformat() for name, stamp in last.items()},
            "visits_by_day": dict(sorted(days.items())),
            "visits_by_month": dict(sorted(months.items())),
            "visits_by_hour": dict(hours),
        }
