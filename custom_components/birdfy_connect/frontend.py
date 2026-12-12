"""Frontend: the Birdfy live card and the websocket command it uses.

The card (custom:birdfy-live-card) plays a Birdfy camera live. Cameras that
Birdfy routes through its relay are played by Home Assistant's own camera
stream; cameras that stream over Agora (e.g. the original Feeder) are played
in the browser with the Agora Web SDK, like the Birdfy web app does.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.components.frontend import DATA_EXTRA_MODULE_URL, add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from .api import BirdfyError
from .const import DOMAIN

CARD_URL = f"/{DOMAIN}/birdfy-live-card.js"
CARD_FILE = Path(__file__).parent / "frontend" / "birdfy-live-card.js"
_SETUP_KEY = f"{DOMAIN}_frontend"


async def async_setup_frontend(hass: HomeAssistant, version: str) -> None:
    """Serve the card, load it on every dashboard and register the websocket command."""
    if hass.data.get(_SETUP_KEY):
        return
    hass.data[_SETUP_KEY] = True
    await hass.http.async_register_static_paths(
        [StaticPathConfig(CARD_URL, str(CARD_FILE), cache_headers=False)]
    )
    if DATA_EXTRA_MODULE_URL in hass.data:  # the frontend is loaded (not in some test setups)
        add_extra_js_url(hass, f"{CARD_URL}?v={version}")
    websocket_api.async_register_command(hass, ws_live_session)
    websocket_api.async_register_command(hass, ws_visits)


def _camera_entity(hass: HomeAssistant, entity_id: str) -> Any:
    from .camera import BirdfyLiveCamera  # noqa: PLC0415

    component = hass.data.get("entity_components", {}).get("camera")
    entity = component.get_entity(entity_id) if component else None
    return entity if isinstance(entity, BirdfyLiveCamera) else None


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/live_session",
        vol.Required("entity_id"): str,
    }
)
@websocket_api.async_response
async def ws_live_session(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Start a live session for a Birdfy camera entity and say how to play it."""
    entity = _camera_entity(hass, msg["entity_id"])
    if entity is None:
        connection.send_error(msg["id"], "not_found", "Not a Birdfy live view camera")
        return
    try:
        result = await entity.async_live_session()
    except (BirdfyError, HomeAssistantError) as err:
        connection.send_error(msg["id"], "birdfy_live_error", str(err))
        return
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/visits",
        vol.Required("entity_id"): str,
    }
)
@websocket_api.async_response
async def ws_visits(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Today's bird visits of a camera, newest first, for the visits card.

    Photos are fetched through ``/api/birdfy_connect/photo/<serial>/<id>``,
    which redirects to a fresh Birdfy link, so no link is stored here.
    """
    entity = _camera_entity(hass, msg["entity_id"])
    if entity is None:
        connection.send_error(msg["id"], "not_found", "Not a Birdfy live view camera")
        return
    coordinator = entity.coordinator
    state = entity.state_data
    today = dt_util.now().date()
    visits = []
    for event in state.recent_events:
        if not event.is_bird:
            continue
        when = dt_util.as_local(dt_util.utc_from_timestamp(event.timestamp))
        if when.date() != today:
            continue
        visits.append(
            {
                "id": event.alarm_id,
                "species": coordinator.translate(event.primary_species) or None,
                "species_en": event.primary_species or None,
                "time": when.isoformat(),
            }
        )
    visits.sort(key=lambda v: v["time"], reverse=True)
    connection.send_result(
        msg["id"],
        {"serial": state.device.serial, "photo_path": f"/api/{DOMAIN}/photo/{state.device.serial}/", "visits": visits},
    )
