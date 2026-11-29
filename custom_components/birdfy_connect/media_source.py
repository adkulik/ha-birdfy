"""Media source: play the video clips of recent bird visits.

Birdfy keeps each clip behind a presigned link that expires, so the link is
only fetched when a clip is played, and never stored.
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


async def async_video_url(hass: HomeAssistant, serial: str, alarm_id: str) -> str:
    """A fresh link to a visit's video clip, or Unresolvable."""
    found = find_camera(hass, serial)
    if not found:
        raise Unresolvable("Unknown Birdfy camera")
    coordinator, state = found
    event = state.find_event(alarm_id)
    if event is None:
        raise Unresolvable("This visit is no longer in the recent list")
    try:
        url = await coordinator.api.async_get_event_video_url(serial, event)
    except BirdfyError as err:
        raise Unresolvable(f"Birdfy did not return the video: {err}") from err
    if not url:
        raise Unresolvable("Birdfy has no video for this visit")
    return url


class BirdfyMediaSource(MediaSource):
    """Video clips of recent bird visits, per camera."""

    name = "Birdfy"

    def __init__(self, hass: HomeAssistant) -> None:
        super().__init__(DOMAIN)
        self.hass = hass

    async def async_resolve_media(self, item: MediaSourceItem) -> PlayMedia:
        serial, _, alarm_id = (item.identifier or "").partition("/")
        if not serial or not alarm_id:
            raise Unresolvable("Not a Birdfy visit")
        url = await async_video_url(self.hass, serial, alarm_id)
        return PlayMedia(url, "video/mp4")

    async def async_browse_media(self, item: MediaSourceItem) -> BrowseMediaSource:
        identifier = item.identifier or ""
        if not identifier:
            return self._root()
        found = find_camera(self.hass, identifier.partition("/")[0])
        if not found:
            raise Unresolvable("Unknown Birdfy camera")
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
        visits = [e for e in state.recent_events if e.is_bird][:BROWSE_LIMIT]
        children = []
        for event in visits:
            when = dt_util.as_local(dt_util.utc_from_timestamp(event.timestamp))
            species = coordinator.translate(event.primary_species) or "Bird"
            children.append(
                BrowseMediaSource(
                    domain=DOMAIN,
                    identifier=f"{serial}/{event.alarm_id}",
                    media_class=MediaClass.VIDEO,
                    media_content_type="video/mp4",
                    title=f"{when:%Y-%m-%d %H:%M} – {species}",
                    can_play=True,
                    can_expand=False,
                )
            )
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=serial,
            media_class=MediaClass.DIRECTORY,
            media_content_type=MediaType.VIDEO,
            title=state.device.name,
            can_play=False,
            can_expand=True,
            children_media_class=MediaClass.VIDEO,
            children=children,
        )
