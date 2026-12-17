"""HTTP views: authenticated links that redirect to a visit's video clip or photo.

Useful where a plain URL is needed, e.g. a mobile notification attachment:
``/api/birdfy_connect/video/<serial>/<event_id>``. The presigned Birdfy link
is fetched on each request and never stored.
"""

from __future__ import annotations

from aiohttp import web

from homeassistant.components.http import HomeAssistantView
from homeassistant.components.media_source import Unresolvable
from homeassistant.helpers.http import KEY_HASS

from .const import DOMAIN
from .media_source import async_photo_url, async_video_url


class BirdfyVideoView(HomeAssistantView):
    """Redirect to a fresh link of a visit's video clip."""

    url = f"/api/{DOMAIN}/video/{{serial}}/{{alarm_id}}"
    name = f"api:{DOMAIN}:video"
    requires_auth = True

    async def get(self, request: web.Request, serial: str, alarm_id: str) -> web.StreamResponse:
        hass = request.app[KEY_HASS]
        try:
            url = await async_video_url(hass, serial, alarm_id)
        except Unresolvable as err:
            return web.Response(status=404, text=str(err))
        raise web.HTTPFound(url)


class BirdfyPhotoView(HomeAssistantView):
    """Redirect to a fresh link of a visit's photo (used by the visits card)."""

    url = f"/api/{DOMAIN}/photo/{{serial}}/{{alarm_id}}"
    name = f"api:{DOMAIN}:photo"
    requires_auth = True

    async def get(self, request: web.Request, serial: str, alarm_id: str) -> web.StreamResponse:
        hass = request.app[KEY_HASS]
        try:
            url = await async_photo_url(hass, serial, alarm_id)
        except Unresolvable as err:
            return web.Response(status=404, text=str(err))
        raise web.HTTPFound(url)


class BirdfyVisitPhotoView(HomeAssistantView):
    """Redirect to a fresh link of one photo of a visit (n counts from 0)."""

    url = f"/api/{DOMAIN}/photo/{{serial}}/{{alarm_id}}/{{index:[0-9]{{1,2}}}}"
    name = f"api:{DOMAIN}:visit_photo"
    requires_auth = True

    async def get(
        self, request: web.Request, serial: str, alarm_id: str, index: str
    ) -> web.StreamResponse:
        hass = request.app[KEY_HASS]
        try:
            url = await async_photo_url(hass, serial, alarm_id, int(index))
        except Unresolvable as err:
            return web.Response(status=404, text=str(err))
        raise web.HTTPFound(url)


class BirdfyVisitVideoView(HomeAssistantView):
    """Redirect to a fresh link of one clip of a visit (n from 0; dual-lens: 1 = second lens)."""

    url = f"/api/{DOMAIN}/video/{{serial}}/{{alarm_id}}/{{index:[0-9]{{1,2}}}}"
    name = f"api:{DOMAIN}:visit_video"
    requires_auth = True

    async def get(
        self, request: web.Request, serial: str, alarm_id: str, index: str
    ) -> web.StreamResponse:
        hass = request.app[KEY_HASS]
        try:
            url = await async_video_url(hass, serial, alarm_id, int(index))
        except Unresolvable as err:
            return web.Response(status=404, text=str(err))
        raise web.HTTPFound(url)
