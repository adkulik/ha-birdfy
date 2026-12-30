"""Polling coordinator for Birdfy bird visits."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .species import available_languages, load_language, resolve_language, translate
from .api import (
    BirdfyApi,
    BirdfyAuthError,
    BirdfyDevice,
    BirdfyError,
    BirdfyEvent,
    BirdfyStatus,
    StatusRouteAttempt,
)
from .const import (
    CONF_HISTORY_DAYS,
    CONF_SCAN_INTERVAL,
    CONF_SPECIES_LANGUAGE,
    DEFAULT_SCAN_INTERVAL,
    DEVICE_REFRESH_INTERVAL,
    DOMAIN,
    EVENT_FETCH_LIMIT,
    OLDER_VISITS_ENOUGH,
    OLDER_VISITS_KEPT,
    OLDER_VISITS_PAGES,
    OLDER_VISITS_WANTED,
    STATUS_OUTDATED_AFTER,
    STATUS_REFRESH_INTERVAL,
)
from .archive import MediaArchive
from .history import VisitHistory

_LOGGER = logging.getLogger(__name__)

type BirdfyConfigEntry = ConfigEntry[BirdfyCoordinator]


@dataclass
class BirdfyDeviceState:
    """What the integration knows about one camera."""

    device: BirdfyDevice
    last_visit: BirdfyEvent | None = None
    new_visits: list[BirdfyEvent] = field(default_factory=list)
    new_animals: list[BirdfyEvent] = field(default_factory=list)
    # Species (in English) of the new visits that the saved history didn't have, by event ID.
    new_species: dict[str, list[str]] = field(default_factory=dict)
    recent_events: list[BirdfyEvent] = field(default_factory=list)
    # Visits that many later motion events pushed out of the recent ones, newest first.
    older_visits: list[BirdfyEvent] = field(default_factory=list)
    today: date | None = None
    today_visits: dict[str, BirdfyEvent] = field(default_factory=dict)
    today_motion_ids: set[str] = field(default_factory=set)
    seen_ids: set[str] = field(default_factory=set)
    initialized: bool = False
    photo: bytes | None = None
    photo_event: BirdfyEvent | None = None
    second_photo: bytes | None = None  # dual-lens cameras: the second lens
    second_photo_event: BirdfyEvent | None = None
    photo_attempts: dict[str, int] = field(default_factory=dict)
    live_sessions: set[str] = field(default_factory=set)  # open live views in HA
    status: BirdfyStatus | None = None
    status_attempted_at: datetime | None = None
    status_fetched_at: datetime | None = None  # last successful fetch
    status_wanted_since: datetime | None = None  # first attempt
    status_route: str | None = None
    status_route_attempts: list[StatusRouteAttempt] = field(default_factory=list)
    status_fields: list[str] = field(default_factory=list)  # last success, names only

    @property
    def status_outdated(self) -> bool:
        """True if the camera status could not be read for a while."""
        since = self.status_fetched_at or self.status_wanted_since
        return since is not None and dt_util.utcnow() - since > STATUS_OUTDATED_AFTER

    @property
    def visits_today(self) -> int:
        return len(self.today_visits)

    @property
    def motion_events_today(self) -> int:
        return len(self.today_motion_ids)

    @property
    def recent_visits(self) -> list[BirdfyEvent]:
        """The latest visits, newest first."""
        return [event for event in self.recent_events if event.is_bird] + self.older_visits

    def find_event(self, alarm_id: str) -> BirdfyEvent | None:
        """A recent event (from the last poll or today's visits) by its ID."""
        for event in (*self.recent_events, *self.older_visits):
            if event.alarm_id == alarm_id:
                return event
        return self.today_visits.get(alarm_id)

    def species_today(self, language: str = "en") -> dict[str, int]:
        """Visits per species today.

        Every species seen in a visit counts, not only the main one, so a
        blue tit that shows up next to two great tits is still listed.
        """
        counts: dict[str, int] = {}
        for visit in self.today_visits.values():
            names = {translate(n, language) or "unknown" for n in visit.species}
            for name in names or {"unknown"}:
                counts[name] = counts.get(name, 0) + 1
        return dict(sorted(counts.items(), key=lambda kv: -kv[1]))


def _local_date(ts: float) -> date:
    return dt_util.as_local(dt_util.utc_from_timestamp(ts)).date()


class BirdfyCoordinator(DataUpdateCoordinator[dict[str, BirdfyDeviceState]]):
    """Fetches recent events for every camera on the account."""

    config_entry: BirdfyConfigEntry

    def __init__(self, hass: HomeAssistant, entry: BirdfyConfigEntry, api: BirdfyApi) -> None:
        interval = entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=interval),
        )
        self.api = api
        self.states: dict[str, BirdfyDeviceState] = {}
        self._devices_fetched_at = None
        self.available_languages: dict[str, str] = {}
        self.history = VisitHistory(hass, entry.entry_id, int(entry.options.get(CONF_HISTORY_DAYS, 0)))
        # Noting events for the archive begins once setup has worked (archive.async_start).
        self.archive = MediaArchive(hass, entry.entry_id, entry.options)

    @property
    def language(self) -> str:
        """Language code for species names ('en' keeps Birdfy's names)."""
        choice = self.config_entry.options.get(CONF_SPECIES_LANGUAGE, "auto")
        return resolve_language(choice, self.hass.config.language, self.available_languages)

    async def async_load_species_names(self) -> None:
        """Load the species names for the chosen language off the event loop."""
        self.available_languages = await self.hass.async_add_executor_job(available_languages)
        await self.hass.async_add_executor_job(load_language, self.language)

    def translate(self, name: str | None) -> str | None:
        return translate(name, self.language)

    async def _async_refresh_devices(self) -> None:
        now = dt_util.utcnow()
        if self._devices_fetched_at and now - self._devices_fetched_at < DEVICE_REFRESH_INTERVAL:
            return
        devices = await self.api.async_get_devices()
        self._devices_fetched_at = now
        for device in devices:
            if device.serial in self.states:
                self.states[device.serial].device = device
            else:
                self.states[device.serial] = BirdfyDeviceState(device=device)
        if not devices:
            _LOGGER.warning("No Birdfy camera found on this account")

    async def _async_update_data(self) -> dict[str, BirdfyDeviceState]:
        if not self.last_update_success:
            # The last poll failed: find visits that fell outside the recent window.
            self.history.request_catch_up()
        try:
            await self._async_refresh_devices()
            for state in self.states.values():
                await self._async_update_device(state)
        except BirdfyAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except BirdfyError as err:
            raise UpdateFailed(str(err)) from err
        finally:
            # Keep what the cameras before a failing one recorded.
            await self.history.async_save()
        return self.states

    async def _async_get_events(self, state: BirdfyDeviceState) -> list[BirdfyEvent]:
        serial = state.device.serial
        if state.device.is_nest:
            # Nest boxes record Stories; their normal event list stays empty.
            try:
                events = await self.api.async_get_story_events(serial)
            except BirdfyAuthError:
                raise
            except BirdfyError as err:
                # Keep the other cameras of the account working.
                _LOGGER.debug("%s: could not read the stories: %s", state.device.name, err)
                return state.recent_events
            if events is not None:
                return events
        return await self.api.async_get_events(serial, EVENT_FETCH_LIMIT)

    async def _async_update_device(self, state: BirdfyDeviceState) -> None:
        events = await self._async_get_events(state)
        await self.history.async_update(self.api, state.device.serial, events, state.device.is_nest)
        await self._async_keep_older_visits(state, events)
        if not state.initialized and state.older_visits:
            self.history.observe(state.device.serial, state.older_visits)  # for the media archive
        state.recent_events = events
        visits = state.recent_visits

        today = dt_util.now().date()
        if state.today != today:
            state.today = today
            state.today_visits = {}
            state.today_motion_ids = set()
        for event in events:
            if _local_date(event.timestamp) == today:
                state.today_motion_ids.add(event.alarm_id)
                if event.is_bird:
                    state.today_visits[event.alarm_id] = event
        for visit in state.older_visits:
            if _local_date(visit.timestamp) == today:
                state.today_visits.setdefault(visit.alarm_id, visit)

        if state.initialized:
            # Oldest first, so automations see visits in the order they happened.
            new = [e for e in reversed(events) if e.alarm_id not in state.seen_ids]
            state.new_visits = [e for e in new if e.is_bird]
            state.new_animals = [e for e in new if e.is_animal]
        else:
            state.new_visits = []
            state.new_animals = []
        state.new_species = self.history.new_species(state.device.serial, state.new_visits)
        state.seen_ids.update(e.alarm_id for e in events)
        if len(state.seen_ids) > 5000:
            state.seen_ids = {e.alarm_id for e in events}
        state.initialized = True

        if visits:
            state.last_visit = visits[0]
            await self._async_update_photo(state, visits[0])

        await self._async_update_status(state)

        if state.new_visits:
            _LOGGER.debug(
                "%s: %d new visit(s), latest %s",
                state.device.name,
                len(state.new_visits),
                state.new_visits[-1].species,
            )

    async def _async_keep_older_visits(self, state: BirdfyDeviceState, events: list[BirdfyEvent]) -> None:
        """Keep visits that motion events pushed out of the recent list (wind at night, for example)."""
        if state.device.is_nest or len(events) < EVENT_FETCH_LIMIT:
            state.older_visits = []  # the list has everything
            return
        if not state.initialized:
            state.older_visits = await self._async_find_older_visits(state, events)
            return
        recent = {event.alarm_id for event in events}
        oldest = min(event.timestamp for event in events)
        expired = dt_util.utcnow().timestamp() - OLDER_VISITS_KEPT.total_seconds()
        room = max(0, OLDER_VISITS_WANTED - sum(event.is_bird for event in events))
        state.older_visits = [
            visit
            for visit in state.recent_visits
            if visit.alarm_id not in recent and expired < visit.timestamp <= oldest
        ][:room]

    async def _async_find_older_visits(
        self, state: BirdfyDeviceState, events: list[BirdfyEvent]
    ) -> list[BirdfyEvent]:
        """After a start: look a few pages further back if there are hardly any visits."""
        found: dict[str, BirdfyEvent] = {}
        known = {event.alarm_id for event in events}
        have = sum(event.is_bird for event in events)
        if have >= OLDER_VISITS_ENOUGH:
            return []
        end = int(min(event.timestamp for event in events) * 1000)
        cursor = None
        for _ in range(OLDER_VISITS_PAGES):
            try:
                page, following = await self.api.async_get_event_page(
                    state.device.serial, cursor=cursor, end_ms=end)
            except BirdfyAuthError:
                raise
            except BirdfyError as err:
                _LOGGER.debug("%s: could not look for older visits: %s", state.device.name, err)
                break
            found.update((e.alarm_id, e) for e in page if e.is_bird and e.alarm_id not in known)
            if not page or have + len(found) >= OLDER_VISITS_ENOUGH:
                break
            oldest = int(min(event.timestamp for event in page) * 1000)
            if following and following != cursor:
                cursor = following
            elif cursor is None and oldest < end:
                end = oldest  # a camera without cursors: step the window back
            else:
                break
        return sorted(found.values(), key=lambda visit: visit.timestamp, reverse=True)

    async def _async_update_photo(self, state: BirdfyDeviceState, visit: BirdfyEvent) -> None:
        """Download the photo of the latest visit once (a few tries at most)."""
        if state.photo_event and state.photo_event.alarm_id == visit.alarm_id:
            return
        tries = state.photo_attempts.get(visit.alarm_id, 0)
        if tries >= 3:
            return
        state.photo_attempts = {visit.alarm_id: tries + 1}
        try:
            photo = await self.api.async_get_event_picture(state.device.serial, visit)
        except BirdfyAuthError:
            raise
        except BirdfyError as err:
            _LOGGER.debug("Could not fetch the visit photo: %s", err)
            return
        if photo:
            state.photo = photo
            state.photo_event = visit
        if not state.device.is_dual_lens:
            return
        try:
            second = await self.api.async_get_second_picture(state.device.serial, visit)
        except BirdfyAuthError:
            raise
        except BirdfyError as err:
            _LOGGER.debug("Could not fetch the second lens's photo: %s", err)
            return
        if second:
            state.second_photo = second
            state.second_photo_event = visit

    async def _async_update_status(self, state: BirdfyDeviceState) -> None:
        """Refresh the battery/Wi-Fi status now and then; failures keep the last value."""
        if not state.device.has_status:
            return
        now = dt_util.utcnow()
        if (
            state.status_attempted_at
            and now - state.status_attempted_at < STATUS_REFRESH_INTERVAL
        ):
            return
        state.status_attempted_at = now
        state.status_wanted_since = state.status_wanted_since or now
        try:
            result = await self.api.async_get_status(state.device)
        except BirdfyError as err:
            if err.status_attempts:
                state.status_route = err.status_route
                state.status_route_attempts = list(err.status_attempts)
            if isinstance(err, BirdfyAuthError):
                raise
            _LOGGER.debug("%s: could not read the camera status: %s", state.device.name, err)
            return
        state.status = result.status
        state.status_fetched_at = dt_util.utcnow()
        state.status_route = result.route
        state.status_route_attempts = list(result.attempts)
        state.status_fields = list(result.fields)

    async def async_refresh_status(self, serial: str) -> None:
        """Read the camera status now instead of at the next regular read."""
        state = self.states[serial]
        state.status_attempted_at = None
        try:
            await self._async_update_status(state)
        except BirdfyError as err:
            _LOGGER.debug("Could not refresh the camera status: %s", err)
        self.async_update_listeners()
