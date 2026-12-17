"""Media source: the video clips and photos of recent bird visits.

Birdfy keeps each clip and photo behind a presigned link that expires, so the
link is only fetched when one is opened, and never stored.

Identifiers: ``<serial>`` (camera), ``<serial>/videos`` and ``<serial>/photos``
(folders), ``<serial>/<alarm_id>`` (a visit's main clip, used by the ``video``
attribute, and the folder of its clips), ``<serial>/<alarm_id>/<n>`` (clip n,
from 0; on dual-lens cameras 1 is the second lens), ``<serial>/photo/<alarm_id>`` (a visit's main photo, and the
folder of all its photos) and ``<serial>/photo/<alarm_id>/<n>`` (photo n, from 0).
"""

from __future__ import annotations

from homeassistant.components.media_player import MediaClass, MediaType
from homeassistant.components.media_source import (
    BrowseMediaSource,
    MediaSource,
    MediaSourceItem,
    PlayMedia,
    Unresolvable,
)
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .api import BirdfyError
from .const import DOMAIN
from .coordinator import BirdfyCoordinator, BirdfyDeviceState

# How many recent visits the media browser lists per camera.
BROWSE_LIMIT = 50


async def async_get_media_source(hass: HomeAssistant) -> BirdfyMediaSource:
    return BirdfyMediaSource(hass)


def find_camera(hass: HomeAssistant, serial: str) -> tuple[BirdfyCoordinator, BirdfyDeviceState] | None:
    """The coordinator and state of a camera, across all Birdfy accounts."""
    for entry in hass.config_entries.async_loaded_entries(DOMAIN):
        coordinator: BirdfyCoordinator = entry.runtime_data
        if serial in coordinator.states:
            return coordinator, coordinator.states[serial]
    return None


async def async_video_url(hass: HomeAssistant, serial: str, alarm_id: str, index: int = 0) -> str:
    """A fresh link to one of a visit's clips (default: the main lens), or Unresolvable."""
    found = find_camera(hass, serial)
    if not found:
        raise Unresolvable("Unknown Birdfy camera")
    coordinator, state = found
    event = state.find_event(alarm_id)
    if event is None:
        raise Unresolvable("This visit is no longer in the recent list")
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
    event = state.find_event(alarm_id)
    if event is None:
        raise Unresolvable("This visit is no longer in the recent list")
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

    async def async_resolve_media(self, item: MediaSourceItem) -> PlayMedia:
        parts = (item.identifier or "").split("/")
        if len(parts) in (3, 4) and parts[1] == "photo" and parts[0] and parts[2]:
            index = _photo_index(parts[3]) if len(parts) == 4 else 0
            return PlayMedia(await async_photo_url(self.hass, parts[0], parts[2], index), "image/jpeg")
        if len(parts) in (2, 3) and all(parts) and parts[1] not in ("videos", "photos", "photo"):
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
        visits = [e for e in state.recent_events if e.is_bird][:BROWSE_LIMIT]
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


def _photo_index(value: str) -> int:
    """The photo number in an identifier, or Unresolvable."""
    if not value.isdigit() or int(value) > 99:
        raise Unresolvable("Not a Birdfy photo")
    return int(value)
