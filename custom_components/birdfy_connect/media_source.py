"""Media source: the video clips and photos of recent bird visits.

Birdfy keeps each clip and photo behind a presigned link that expires, so the
link is only fetched when one is opened, and never stored.

Identifiers: ``<serial>`` (camera), ``<serial>/videos`` and ``<serial>/photos``
(folders), ``<serial>/<alarm_id>`` (a visit's main clip, used by the ``video``
attribute, and the folder of its clips), ``<serial>/<alarm_id>/<n>`` (clip n,
from 0; on dual-lens cameras 1 is the second lens), ``<serial>/photo/<alarm_id>`` (a visit's main photo, and the
folder of all its photos) and ``<serial>/photo/<alarm_id>/<n>`` (photo n, from 0).

Nest boxes: ``<serial>/stories``, ``<serial>/story/<story_id>`` (its recordings)
and ``<serial>/story/<story_id>/<moment_id>[/<n>]`` (a recording, and its file n).
"""

from __future__ import annotations

from datetime import datetime
import time

from homeassistant.components.media_player import BrowseError, MediaClass, MediaType
from homeassistant.components.media_source import (
    BrowseMediaSource,
    MediaSource,
    MediaSourceItem,
    PlayMedia,
    Unresolvable,
)
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .api import BirdfyError, BirdfyEvent, BirdfyStoryMoment, is_image, stream_number
from .const import DOMAIN
from .coordinator import BirdfyCoordinator, BirdfyDeviceState

# How many recent visits the media browser lists per camera.
BROWSE_LIMIT = 50

# A story's list is kept this long, so that opening a recording needs no new list.
STORY_CACHE_SECONDS = 600


async def async_get_media_source(hass: HomeAssistant) -> BirdfyMediaSource:
    return BirdfyMediaSource(hass)


def find_camera(hass: HomeAssistant, serial: str) -> tuple[BirdfyCoordinator, BirdfyDeviceState] | None:
    """The coordinator and state of a camera, across all Birdfy accounts."""
    for entry in hass.config_entries.async_loaded_entries(DOMAIN):
        coordinator: BirdfyCoordinator = entry.runtime_data
        if serial in coordinator.states:
            return coordinator, coordinator.states[serial]
    return None


async def _async_find_event(
    coordinator: BirdfyCoordinator, state: BirdfyDeviceState, alarm_id: str
) -> BirdfyEvent:
    """A recent visit, or an earlier one of the saved history looked up at Birdfy."""
    if (event := state.find_event(alarm_id)) is not None:
        return event
    serial = state.device.serial
    visit = dict(coordinator.history.visit_ids(serial)).get(alarm_id)
    if visit is None:
        raise Unresolvable("This visit is no longer in the recent list")
    moment = int(visit["timestamp"] * 1000)
    api = coordinator.api
    get_page = api.async_get_story_page if state.device.is_nest else api.async_get_event_page
    try:
        events, _ = await get_page(
            serial, start_ms=moment - 60_000, end_ms=moment + 60_000
        )
    except BirdfyError as err:
        raise Unresolvable(f"Birdfy did not return the visit: {err}") from err
    event = next((one for one in events if one.alarm_id == alarm_id), None)
    if event is None:
        raise Unresolvable("Birdfy no longer has this visit")
    return event


async def async_video_url(hass: HomeAssistant, serial: str, alarm_id: str, index: int = 0) -> str:
    """A fresh link to one of a visit's clips (default: the main lens), or Unresolvable."""
    found = find_camera(hass, serial)
    if not found:
        raise Unresolvable("Unknown Birdfy camera")
    coordinator, state = found
    event = await _async_find_event(coordinator, state, alarm_id)
    try:
        url = await coordinator.api.async_get_event_video_url(serial, event, index)
    except BirdfyError as err:
        raise Unresolvable(f"Birdfy did not return the video: {err}") from err
    if not url:
        raise Unresolvable("Birdfy has no video for this visit")
    return url


async def async_photo_url(hass: HomeAssistant, serial: str, alarm_id: str, index: int = 0) -> str:
    """A fresh link to one photo of a visit (default: the main one), or Unresolvable."""
    found = find_camera(hass, serial)
    if not found:
        raise Unresolvable("Unknown Birdfy camera")
    coordinator, state = found
    event = await _async_find_event(coordinator, state, alarm_id)
    try:
        url = await coordinator.api.async_get_event_picture_url(serial, event, index)
    except BirdfyError as err:
        raise Unresolvable(f"Birdfy did not return the photo: {err}") from err
    if not url:
        raise Unresolvable("Birdfy has no photo for this visit")
    return url


class BirdfyMediaSource(MediaSource):
    """Video clips and photos of recent bird visits, per camera."""

    name = "Birdfy"

    def __init__(self, hass: HomeAssistant) -> None:
        super().__init__(DOMAIN)
        self.hass = hass
        self._stories: dict[tuple[str, str], tuple[float, list[BirdfyStoryMoment]]] = {}

    async def async_resolve_media(self, item: MediaSourceItem) -> PlayMedia:
        parts = (item.identifier or "").split("/")
        if len(parts) in (4, 5) and parts[1] == "story" and all(parts):
            found = find_camera(self.hass, parts[0])
            if not found:
                raise Unresolvable("Unknown Birdfy camera")
            moment = await self._story_moment(*found, parts[2], parts[3])
            index = _photo_index(parts[4]) if len(parts) == 5 else 0
            if index >= len(moment.files):
                raise Unresolvable("Birdfy has no such file for this recording")
            url = moment.files[index]
            return PlayMedia(url, "image/jpeg" if is_image(url) else "video/mp4")
        if len(parts) in (3, 4) and parts[1] == "photo" and parts[0] and parts[2]:
            index = _photo_index(parts[3]) if len(parts) == 4 else 0
            return PlayMedia(await async_photo_url(self.hass, parts[0], parts[2], index), "image/jpeg")
        if len(parts) in (2, 3) and all(parts) and parts[1] not in ("videos", "photos", "photo", "stories", "story"):
            index = _photo_index(parts[2]) if len(parts) == 3 else 0
            return PlayMedia(await async_video_url(self.hass, parts[0], parts[1], index), "video/mp4")
        raise Unresolvable("Not a Birdfy visit")

    async def async_browse_media(self, item: MediaSourceItem) -> BrowseMediaSource:
        identifier = item.identifier or ""
        if not identifier:
            return self._root()
        serial, _, folder = identifier.partition("/")
        found = find_camera(self.hass, serial)
        if not found:
            raise Unresolvable("Unknown Birdfy camera")
        if folder == "stories":
            return await self._story_list(*found)
        if folder.startswith("story/"):
            parts = folder.split("/")
            if len(parts) == 2 and parts[1]:
                return await self._story(*found, parts[1])
            if len(parts) == 3 and all(parts):
                return await self._story_files(*found, parts[1], parts[2])
            raise Unresolvable("Not a Birdfy story")
        if folder.startswith("photo/"):
            return await self._visit_photos(*found, folder.split("/", 1)[1])
        if folder and "/" not in folder and folder not in ("videos", "photos"):
            return await self._visit_videos(*found, folder)
        if folder == "videos":
            return self._visits(*found, photos=False)
        if folder == "photos":
            return self._visits(*found, photos=True)
        return self._camera(*found)

    def _root(self) -> BrowseMediaSource:
        cameras = []
        for entry in self.hass.config_entries.async_loaded_entries(DOMAIN):
            coordinator: BirdfyCoordinator = entry.runtime_data
            for serial, state in coordinator.states.items():
                cameras.append(
                    BrowseMediaSource(
                        domain=DOMAIN,
                        identifier=serial,
                        media_class=MediaClass.DIRECTORY,
                        media_content_type=MediaType.VIDEO,
                        title=state.device.name,
                        can_play=False,
                        can_expand=True,
                        children_media_class=MediaClass.VIDEO,
                    )
                )
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=None,
            media_class=MediaClass.DIRECTORY,
            media_content_type=MediaType.VIDEO,
            title="Birdfy",
            can_play=False,
            can_expand=True,
            children_media_class=MediaClass.DIRECTORY,
            children=cameras,
        )

    def _camera(self, coordinator: BirdfyCoordinator, state: BirdfyDeviceState) -> BrowseMediaSource:
        serial = state.device.serial
        folders = [
            BrowseMediaSource(
                domain=DOMAIN,
                identifier=f"{serial}/{folder}",
                media_class=MediaClass.DIRECTORY,
                media_content_type=MediaType.VIDEO if folder == "videos" else MediaType.IMAGE,
                title=title,
                can_play=False,
                can_expand=True,
                children_media_class=MediaClass.VIDEO if folder == "videos" else MediaClass.IMAGE,
            )
            for folder, title in (("videos", "Videos"), ("photos", "Photos"))
        ]
        if state.device.is_nest:
            folders.insert(0, _folder(f"{serial}/stories", "Stories"))
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=serial,
            media_class=MediaClass.DIRECTORY,
            media_content_type=MediaType.VIDEO,
            title=state.device.name,
            can_play=False,
            can_expand=True,
            children_media_class=MediaClass.DIRECTORY,
            children=folders,
        )

    def _visits(
        self, coordinator: BirdfyCoordinator, state: BirdfyDeviceState, photos: bool
    ) -> BrowseMediaSource:
        serial = state.device.serial
        visits = state.recent_visits[:BROWSE_LIMIT]
        children = []
        for event in visits:
            when = dt_util.as_local(dt_util.utc_from_timestamp(event.timestamp))
            species = coordinator.translate(event.primary_species) or "Bird"
            # Dual-lens cameras keep the second lens's photos outside the
            # event's own list, so their visits always open as a folder.
            count = event.picture_count if photos else 0
            dual = state.device.is_dual_lens is not False
            # Videos: a dual-lens visit has a clip per lens.
            expand = (count > 1 or dual and count >= 1) if photos else dual
            children.append(
                BrowseMediaSource(
                    domain=DOMAIN,
                    identifier=f"{serial}/photo/{event.alarm_id}" if photos else f"{serial}/{event.alarm_id}",
                    media_class=MediaClass.IMAGE if photos else MediaClass.VIDEO,
                    media_content_type="image/jpeg" if photos else "video/mp4",
                    title=f"{when:%Y-%m-%d %H:%M} – {species}",
                    can_play=True,
                    # A visit with several photos opens to show all of them;
                    # playing it shows the main photo.
                    can_expand=expand,
                    children_media_class=(MediaClass.IMAGE if photos else MediaClass.VIDEO) if expand else None,
                )
            )
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=f"{serial}/{'photos' if photos else 'videos'}",
            media_class=MediaClass.DIRECTORY,
            media_content_type=MediaType.IMAGE if photos else MediaType.VIDEO,
            title=f"{state.device.name} – {'Photos' if photos else 'Videos'}",
            can_play=False,
            can_expand=True,
            children_media_class=MediaClass.IMAGE if photos else MediaClass.VIDEO,
            children=children,
        )

    async def _visit_photos(
        self, coordinator: BirdfyCoordinator, state: BirdfyDeviceState, alarm_id: str
    ) -> BrowseMediaSource:
        serial = state.device.serial
        event = state.find_event(alarm_id)
        if event is None:
            raise Unresolvable("This visit is no longer in the recent list")
        when = dt_util.as_local(dt_util.utc_from_timestamp(event.timestamp))
        species = coordinator.translate(event.primary_species) or "Bird"
        # Only Birdfy's answer tells how many photos there are (the second
        # lens's photos are not in the event list); the links are not kept.
        try:
            count = len(await coordinator.api.async_get_event_picture_urls(serial, event))
        except BirdfyError:
            count = 0
        count = max(count or event.picture_count, 1)
        children = [
            BrowseMediaSource(
                domain=DOMAIN,
                identifier=f"{serial}/photo/{alarm_id}/{index}",
                media_class=MediaClass.IMAGE,
                media_content_type="image/jpeg",
                title=f"{when:%Y-%m-%d %H:%M} – {species} ({index + 1}/{count})",
                can_play=True,
                can_expand=False,
            )
            for index in range(count)
        ]
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=f"{serial}/photo/{alarm_id}",
            media_class=MediaClass.DIRECTORY,
            media_content_type=MediaType.IMAGE,
            title=f"{when:%Y-%m-%d %H:%M} – {species}",
            can_play=True,
            can_expand=True,
            children_media_class=MediaClass.IMAGE,
            children=children,
        )

    async def _visit_videos(
        self, coordinator: BirdfyCoordinator, state: BirdfyDeviceState, alarm_id: str
    ) -> BrowseMediaSource:
        serial = state.device.serial
        event = state.find_event(alarm_id)
        if event is None:
            raise Unresolvable("This visit is no longer in the recent list")
        when = dt_util.as_local(dt_util.utc_from_timestamp(event.timestamp))
        species = coordinator.translate(event.primary_species) or "Bird"
        # Only Birdfy's answer tells how many clips there are; links are not kept.
        try:
            count = len(await coordinator.api.async_get_event_video_urls(serial, event))
        except BirdfyError:
            count = 0
        count = max(count, 1)
        children = [
            BrowseMediaSource(
                domain=DOMAIN,
                identifier=f"{serial}/{alarm_id}/{index}",
                media_class=MediaClass.VIDEO,
                media_content_type="video/mp4",
                title=f"{when:%Y-%m-%d %H:%M} – {species} ({index + 1}/{count})",
                can_play=True,
                can_expand=False,
            )
            for index in range(count)
        ]
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=f"{serial}/{alarm_id}",
            media_class=MediaClass.DIRECTORY,
            media_content_type=MediaType.VIDEO,
            title=f"{when:%Y-%m-%d %H:%M} – {species}",
            can_play=True,
            can_expand=True,
            children_media_class=MediaClass.VIDEO,
            children=children,
        )


    # --- Stories of nest boxes ---

    async def _story_list(
        self, coordinator: BirdfyCoordinator, state: BirdfyDeviceState
    ) -> BrowseMediaSource:
        serial = state.device.serial
        try:
            stories = await coordinator.api.async_get_stories(serial)
        except BirdfyError as err:
            raise BrowseError(f"Birdfy did not return the stories: {err}") from err
        children = []
        for story in stories:
            title = coordinator.translate(story.name) or "Story"
            if story.start:
                title = f"{_local(story.start):%Y-%m-%d} – {title}"
            children.append(_folder(f"{serial}/story/{story.story_id}", title))
        return _folder(f"{serial}/stories", f"{state.device.name} – Stories", children)

    async def _story(
        self, coordinator: BirdfyCoordinator, state: BirdfyDeviceState, story_id: str
    ) -> BrowseMediaSource:
        serial = state.device.serial
        try:
            moments = await self._story_moments(coordinator, serial, story_id, refresh=True)
        except BirdfyError as err:
            raise BrowseError(f"Birdfy did not return the recordings: {err}") from err
        children = [
            _file(
                f"{serial}/story/{story_id}/{moment.moment_id}",
                _moment_title(coordinator, moment),
                moment.files[0],
                can_expand=len(moment.files) > 1,
            )
            for moment in moments
            if moment.files
        ]
        return _folder(f"{serial}/story/{story_id}", f"{state.device.name} – Stories", children)

    async def _story_files(
        self,
        coordinator: BirdfyCoordinator,
        state: BirdfyDeviceState,
        story_id: str,
        moment_id: str,
    ) -> BrowseMediaSource:
        serial = state.device.serial
        moment = await self._story_moment(coordinator, state, story_id, moment_id)
        title = _moment_title(coordinator, moment)
        base = f"{serial}/story/{story_id}/{moment_id}"
        children = []
        for index, url in enumerate(moment.files):
            lens = {0: "inside", 1: "outside"}.get(stream_number(url))
            label = lens or f"{index + 1}/{len(moment.files)}"
            children.append(_file(f"{base}/{index}", f"{title} ({label})", url))
        return _folder(base, title, children)

    async def _story_moments(
        self, coordinator: BirdfyCoordinator, serial: str, story_id: str, refresh: bool = False
    ) -> list[BirdfyStoryMoment]:
        cached = self._stories.get((serial, story_id))
        if cached and not refresh and time.monotonic() - cached[0] < STORY_CACHE_SECONDS:
            return cached[1]
        moments = await coordinator.api.async_get_story_moments(serial, story_id)
        self._stories = {(serial, story_id): (time.monotonic(), moments)}  # the last one only
        return moments

    async def _story_moment(
        self,
        coordinator: BirdfyCoordinator,
        state: BirdfyDeviceState,
        story_id: str,
        moment_id: str,
    ) -> BirdfyStoryMoment:
        try:
            moments = await self._story_moments(coordinator, state.device.serial, story_id)
        except BirdfyError as err:
            raise Unresolvable(f"Birdfy did not return the recording: {err}") from err
        for moment in moments:
            if moment.moment_id == moment_id:
                return moment
        raise Unresolvable("This recording is no longer in the story")


def _local(timestamp: float) -> datetime:
    return dt_util.as_local(dt_util.utc_from_timestamp(timestamp))


def _moment_title(coordinator: BirdfyCoordinator, moment: BirdfyStoryMoment) -> str:
    title = f"{_local(moment.timestamp):%Y-%m-%d %H:%M}"
    labels = [coordinator.translate(label) or label for label in moment.labels]
    return f"{title} – {', '.join(labels)}" if labels else title


def _folder(
    identifier: str, title: str, children: list[BrowseMediaSource] | None = None
) -> BrowseMediaSource:
    return BrowseMediaSource(
        domain=DOMAIN,
        identifier=identifier,
        media_class=MediaClass.DIRECTORY,
        media_content_type=MediaType.VIDEO,
        title=title,
        can_play=False,
        can_expand=True,
        children_media_class=MediaClass.VIDEO,
        children=children,
    )


def _file(identifier: str, title: str, url: str, can_expand: bool = False) -> BrowseMediaSource:
    video = not is_image(url)
    return BrowseMediaSource(
        domain=DOMAIN,
        identifier=identifier,
        media_class=MediaClass.VIDEO if video else MediaClass.IMAGE,
        media_content_type="video/mp4" if video else "image/jpeg",
        title=title,
        can_play=True,
        can_expand=can_expand,
        children_media_class=MediaClass.VIDEO if can_expand else None,
    )


def _photo_index(value: str) -> int:
    """The photo number in an identifier, or Unresolvable."""
    if not value.isdigit() or int(value) > 99:
        raise Unresolvable("Not a Birdfy photo")
    return int(value)
