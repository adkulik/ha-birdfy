"""Persistent, per-camera bird visit history and statistics."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta
import logging
import re
from typing import Any

from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .api import BirdfyApi, BirdfyAuthError, BirdfyError, BirdfyEvent
from .const import DOMAIN
from .species import translate

_LOGGER = logging.getLogger(__name__)
_PAGES_PER_POLL = 2
_CATCH_UP_INTERVAL = timedelta(hours=6)


def _bird(event: BirdfyEvent) -> bool:
    """Include Birdfy's generic bird detections as unidentified visits."""
    try:
        return event.is_bird or bool(int(event.raw.get("labelMask", 0)) & 32)
    except (ValueError, TypeError):
        return event.is_bird


def _names(labels: list[str], language: str) -> set[str]:
    return {
        translate(re.sub(r"\s*\((male|female)\)$", "", label.strip(), flags=re.I), language)
        for label in labels
        if isinstance(label, str) and label.strip().lower() not in {"", "bird", "unknown", "none"}
    }


class VisitHistory:
    """Store raw species and timestamps, without media or account credentials."""

    def __init__(self, hass, entry_id: str, days: int) -> None:
        self._store = Store(hass, 1, f"{DOMAIN}.history.{entry_id}")
        self._legacy_store = Store(hass, 1, "birdfy_archive.history")
        self.days = days
        self._data: dict[str, Any] = {"cameras": {}}
        self._legacy: dict[str, Any] = {}
        self._dirty = False
        self._checked: set[str] = set()
        self._retry_after: dict[str, datetime] = {}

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
                prefix, _, alarm_id = key.partition(":")
                if prefix != serial or not alarm_id or record.get("motion"):
                    continue
                timestamp = dt_util.parse_datetime(record.get("timestamp", ""))
                if timestamp is None:
                    continue
                labels = record.get("media", {}).get("species", record.get("species", []))
                if not isinstance(labels, list):
                    continue
                if alarm_id not in camera["events"]:
                    camera["events"][alarm_id] = {"timestamp": timestamp.timestamp(), "species": labels}
                    self._dirty = True
            # A restarted installation catches up from its last successful window.
            if existing and not camera.get("pending"):
                self._start_catch_up(camera, now)
        if camera["days"] != self.days:
            camera["days"] = self.days
            if self.days:
                start = None if self.days == -1 else now - timedelta(days=self.days)
                camera["pending"] = {"start_ms": int(start.timestamp() * 1000) if start else None,
                                     "end_ms": int(now.timestamp() * 1000), "cursor": None}
            else:
                self._start_catch_up(camera, now)
            self._dirty = True
        return camera

    def _start_catch_up(self, camera: dict[str, Any], now: datetime) -> None:
        previous = dt_util.parse_datetime(camera["last_sync"])
        camera["pending"] = {"start_ms": int((previous - timedelta(minutes=5)).timestamp() * 1000),
                             "end_ms": int(now.timestamp() * 1000), "cursor": None}
        self._dirty = True

    def _record(self, camera: dict[str, Any], event: BirdfyEvent) -> None:
        if not event.alarm_id or not event.timestamp or not _bird(event):
            return
        record = {"timestamp": event.timestamp, "species": list(event.species)}
        previous = camera["events"].get(event.alarm_id)
        # An incomplete later AI result must not erase an earlier identification.
        if previous and previous["species"] and not record["species"]:
            return
        if previous != record:
            camera["events"][event.alarm_id] = record
            self._dirty = True

    async def async_update(self, api: BirdfyApi, serial: str, events: list[BirdfyEvent]) -> None:
        """Record live events and process a bounded number of history pages."""
        now = dt_util.utcnow()
        camera = self._camera(serial, now)
        start = dt_util.parse_datetime(camera["recording_since"]).timestamp()
        for event in events:
            if event.timestamp >= start or event.alarm_id in camera["events"]:
                self._record(camera, event)
        if not camera.get("pending") and now - dt_util.parse_datetime(camera["last_sync"]) >= _CATCH_UP_INTERVAL:
            self._start_catch_up(camera, now)
        if serial in self._retry_after and now < self._retry_after[serial]:
            return
        for _ in range(_PAGES_PER_POLL):
            pending = camera.get("pending")
            if not pending:
                break
            try:
                page, cursor = await api.async_get_event_page(serial, **pending)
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
            if not cursor or (pending["start_ms"] is not None and page and
                              min(event.timestamp * 1000 for event in page) < pending["start_ms"]):
                camera["last_sync"] = dt_util.utc_from_timestamp(pending["end_ms"] / 1000).isoformat()
                camera.pop("pending")
            elif cursor == pending["cursor"]:
                _LOGGER.debug("Birdfy returned a repeated history cursor; retrying later")
                self._retry_after[serial] = now + timedelta(minutes=5)
                break
            else:
                pending["cursor"] = cursor
            self._dirty = True

    async def async_save(self) -> None:
        if self._dirty:
            await self._store.async_save(self._data)
            self._dirty = False

    def total(self, serial: str) -> int:
        return len(self._data["cameras"].get(serial, {}).get("events", {}))

    def summary(self, serial: str, language: str) -> dict[str, Any]:
        """Derive counts and first/last seen from the original event labels."""
        camera = self._data["cameras"].get(serial, {})
        events = camera.get("events", {})
        counts, days, hours = Counter(), Counter(), Counter()
        first, last = {}, {}
        earliest = None
        for visit in events.values():
            stamp = dt_util.utc_from_timestamp(visit["timestamp"])
            local = dt_util.as_local(stamp)
            earliest = stamp if earliest is None else min(earliest, stamp)
            days[local.date().isoformat()] += 1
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
            "visits_by_hour": dict(hours),
        }
