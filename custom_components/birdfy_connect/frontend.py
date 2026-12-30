"""Frontend: the Birdfy cards and the websocket commands they use.

The live card (custom:birdfy-live-card) plays a Birdfy camera live. Cameras
that Birdfy routes through its relay are played by Home Assistant's own camera
stream; cameras that stream over Agora (e.g. the original Feeder) are played
in the browser with the Agora Web SDK, like the Birdfy web app does.

The recap card (custom:birdfy-recap-card) shows the visit history of one or
all cameras for a chosen period, the collage card (custom:birdfy-collage-card)
an illustration of every species of a period, and the life list card
(custom:birdfy-life-list-card) every species the history has seen.

The gallery card (custom:birdfy-gallery-card) shows the saved photos and videos,
and saves them to the Collection or takes them back out.
"""

from __future__ import annotations

from functools import partial
from pathlib import Path
from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.components.frontend import DATA_EXTRA_MODULE_URL, add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util

from .api import BirdfyError
from .archive import ArchiveBusy
from .const import DOMAIN
from .gallery import build_index
from .recap import build_collage, build_life_list, build_recap

CARD_URL = f"/{DOMAIN}/birdfy-live-card.js"
CARD_FILE = Path(__file__).parent / "frontend" / "birdfy-live-card.js"
HISTORY_CARDS_URL = f"/{DOMAIN}/birdfy-history-cards.js"
HISTORY_CARDS_FILE = Path(__file__).parent / "frontend" / "birdfy-history-cards.js"
GALLERY_CARD_URL = f"/{DOMAIN}/birdfy-gallery-card.js"
GALLERY_CARD_FILE = Path(__file__).parent / "frontend" / "birdfy-gallery-card.js"
_SETUP_KEY = f"{DOMAIN}_frontend"


async def async_setup_frontend(hass: HomeAssistant, version: str) -> None:
    """Serve the card, load it on every dashboard and register the websocket command."""
    if hass.data.get(_SETUP_KEY):
        return
    hass.data[_SETUP_KEY] = True
    await hass.http.async_register_static_paths(
        [
            StaticPathConfig(CARD_URL, str(CARD_FILE), cache_headers=False),
            StaticPathConfig(HISTORY_CARDS_URL, str(HISTORY_CARDS_FILE), cache_headers=False),
            StaticPathConfig(GALLERY_CARD_URL, str(GALLERY_CARD_FILE), cache_headers=False),
        ]
    )
    if DATA_EXTRA_MODULE_URL in hass.data:  # the frontend is loaded (not in some test setups)
        add_extra_js_url(hass, f"{CARD_URL}?v={version}")
        add_extra_js_url(hass, f"{HISTORY_CARDS_URL}?v={version}")
        add_extra_js_url(hass, f"{GALLERY_CARD_URL}?v={version}")
    websocket_api.async_register_command(hass, ws_live_session)
    websocket_api.async_register_command(hass, ws_visits)
    websocket_api.async_register_command(hass, ws_recap)
    websocket_api.async_register_command(hass, ws_life_list)
    websocket_api.async_register_command(hass, ws_collage)
    websocket_api.async_register_command(hass, ws_gallery)
    websocket_api.async_register_command(hass, ws_collection)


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
    for event in state.recent_visits:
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


def _serial_of(hass: HomeAssistant, entity_id: str) -> str | None:
    """The camera serial behind any Birdfy entity, through its device."""
    entity = er.async_get(hass).async_get(entity_id)
    device = dr.async_get(hass).async_get(entity.device_id) if entity and entity.device_id else None
    if entity is None or entity.platform != DOMAIN or device is None:
        return None
    return next((value for domain, value in device.identifiers if domain == DOMAIN), None)


def _history_cameras(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> tuple[dict[str, tuple[Any, str]], str | None, list[str], str] | None:
    """The cameras a history card asks for: one (by entity or serial) or all.

    Cameras that are no longer on the account keep their history, named from
    the device registry. Sends the error and returns None when the camera is
    unknown.
    """
    devices = dr.async_get(hass)
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    coordinators = [entry.runtime_data for entry in entries]
    cameras: dict[str, tuple[Any, str]] = {}

    registered = {
        value: device
        for entry in entries
        for device in dr.async_entries_for_config_entry(devices, entry.entry_id)
        for domain, value in device.identifiers
        if domain == DOMAIN
    }

    def name(one: str, fallback: str | None) -> str:
        # A name given in Home Assistant wins, as on the dashboard.
        device = registered.get(one)
        return (device and (device.name_by_user or device.name)) or fallback or one

    for coordinator in coordinators:
        for one, state in coordinator.states.items():
            cameras[one] = (coordinator, name(one, state.device.name))
    for coordinator in coordinators:
        for one in coordinator.history.serials():
            if one not in cameras:
                cameras[one] = (coordinator, name(one, None))
    serial = msg.get("serial")
    if "entity_id" in msg and serial is None:
        serial = _serial_of(hass, msg["entity_id"])
        if serial is None:
            connection.send_error(msg["id"], "not_found", "Not a Birdfy entity")
            return None
    if serial is not None and serial not in cameras:
        connection.send_error(msg["id"], "not_found", "Unknown Birdfy camera")
        return None
    chosen = [serial] if serial is not None else list(cameras)
    # Species names follow the chosen camera's account; all cameras together
    # use the first account's language, so every name is in one language.
    if serial is not None:
        language = cameras[serial][0].language
    else:
        language = coordinators[0].language if coordinators else "en"
    return cameras, serial, chosen, language


def _camera_list(cameras: dict[str, tuple[Any, str]]) -> list[dict[str, str]]:
    return sorted(
        ({"serial": one, "name": name} for one, (_, name) in cameras.items()),
        key=lambda camera: str(camera["name"]).casefold(),
    )


def _history_visits(cameras: dict[str, tuple[Any, str]], chosen: list[str]) -> list[dict[str, Any]]:
    """A snapshot of the chosen cameras' visits, safe to read off the event loop.

    Stored visits are replaced, never changed in place, so a shallow copy is enough.
    """
    return [visit for one in chosen for visit in cameras[one][0].history.visits(one)]


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/recap",
        vol.Optional("entity_id"): str,
        vol.Optional("serial"): str,
        vol.Optional("period", default="this_month"): vol.Coerce(str),
        vol.Optional("first_weekday", default=0): vol.All(int, vol.Range(min=0, max=6)),
    }
)
@websocket_api.async_response
async def ws_recap(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Visit totals and species of a period, for one camera or all cameras together."""
    if (found := _history_cameras(hass, connection, msg)) is None:
        return
    cameras, serial, chosen, language = found
    visits = _history_visits(cameras, chosen)
    importing = any(cameras[one][0].history.importing(one) for one in chosen)
    try:
        # A long history takes a moment to count: keep it off the event loop.
        recap = await hass.async_add_executor_job(
            build_recap, visits, language, msg["period"], msg["first_weekday"]
        )
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_period", str(err))
        return
    recap["serial"] = serial
    recap["importing"] = importing
    recap["cameras"] = _camera_list(cameras)
    connection.send_result(msg["id"], recap)


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/life_list",
        vol.Optional("entity_id"): str,
        vol.Optional("serial"): str,
    }
)
@websocket_api.async_response
async def ws_life_list(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Every species seen, with visits and first and last sighting, for one camera or all."""
    if (found := _history_cameras(hass, connection, msg)) is None:
        return
    cameras, serial, chosen, language = found
    visits = _history_visits(cameras, chosen)
    importing = any(cameras[one][0].history.importing(one) for one in chosen)
    species = await hass.async_add_executor_job(build_life_list, visits, language)
    connection.send_result(
        msg["id"],
        {"serial": serial, "species": species, "importing": importing, "cameras": _camera_list(cameras)},
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/collage",
        vol.Optional("entity_id"): str,
        vol.Optional("serial"): str,
        vol.Optional("period", default="last_7_days"): vol.Coerce(str),
        vol.Optional("first_weekday", default=0): vol.All(int, vol.Range(min=0, max=6)),
    }
)
@websocket_api.async_response
async def ws_collage(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """The species of a period with their illustration and latest visit, for one camera or all."""
    if (found := _history_cameras(hass, connection, msg)) is None:
        return
    cameras, serial, chosen, language = found
    visits = [
        (one, event_id, visit)
        for one in chosen
        for event_id, visit in cameras[one][0].history.visit_ids(one)
    ]
    importing = any(cameras[one][0].history.importing(one) for one in chosen)
    try:
        collage = await hass.async_add_executor_job(
            build_collage, visits, language, msg["period"], msg["first_weekday"]
        )
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_period", str(err))
        return
    collage["serial"] = serial
    collage["importing"] = importing
    collage["cameras"] = _camera_list(cameras)
    connection.send_result(msg["id"], collage)


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/gallery",
        vol.Required("kind"): vol.In(("photo", "video")),
        vol.Optional("entity_id"): str,
        vol.Optional("serial"): str,
        vol.Optional("month", default=""): vol.Any("", vol.Match(r"^\d{4}-\d{2}$")),
        vol.Optional("date", default=""): vol.Any("", vol.Match(r"^\d{4}-\d{2}-\d{2}$")),
        vol.Optional("species", default=""): str,
        vol.Optional("motion", default=True): bool,
        vol.Optional("animals", default=True): bool,
        vol.Optional("collection", default=False): bool,
        vol.Optional("offset", default=0): vol.All(int, vol.Range(min=0)),
        vol.Optional("limit", default=24): vol.All(int, vol.Range(min=1, max=200)),
    }
)
@websocket_api.async_response
async def ws_gallery(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """A page of the saved photos or videos, newest first, for one camera or all.

    Every Birdfy account lists its own cameras' files. One whose storage doesn't
    answer is left out, and "unavailable" says so.
    """
    if (found := _history_cameras(hass, connection, msg)) is None:
        return
    cameras, serial, _, language = found
    sources = []
    unavailable = False
    for entry in hass.config_entries.async_loaded_entries(DOMAIN):
        try:
            sources.append(await entry.runtime_data.archive.async_gallery(msg["kind"], language, msg["collection"]))
        except OSError:
            unavailable = True
    result = await hass.async_add_executor_job(partial(
        build_index, sources, video=msg["kind"] == "video", month=msg["month"], date=msg["date"],
        species=msg["species"], serial=serial or "", motion=msg["motion"], animals=msg["animals"],
        offset=msg["offset"], limit=msg["limit"],
    ))
    shown = set(result.pop("serials"))
    result["cameras"] = [camera for camera in _camera_list(cameras) if camera["serial"] in shown]
    result["serial"] = serial
    result["unavailable"] = unavailable or result["unavailable"]
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/collection",
        vol.Required("kind"): vol.In(("photo", "video")),
        vol.Required("file"): str,
        vol.Required("save"): bool,
        vol.Optional("confirm", default=False): bool,
    }
)
@websocket_api.async_response
async def ws_collection(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Save a gallery photo or video to the Collection, or take it back out.

    Anyone who can see the dashboard can save and take out; only an administrator can
    confirm taking out a file the limits then delete.
    """
    if msg["confirm"] and not connection.user.is_admin:
        connection.send_error(msg["id"], "unauthorized", "Only an administrator can delete saved media")
        return
    camera = msg["file"].split("/", 1)[0]
    archive = None
    for entry in hass.config_entries.async_loaded_entries(DOMAIN):
        if camera in await entry.runtime_data.archive.async_own_cameras():
            archive = entry.runtime_data.archive
            break
    if archive is None:
        connection.send_error(msg["id"], "not_found", "Not a saved Birdfy file")
        return
    try:
        result = await archive.async_collection(msg["kind"], msg["file"], msg["save"], msg["confirm"])
    except ArchiveBusy:
        connection.send_error(msg["id"], "move_in_progress", "Saved files are being moved")
    except ValueError:
        connection.send_error(msg["id"], "invalid_format", "Not a saved Birdfy file")
    except FileNotFoundError:
        connection.send_error(msg["id"], "not_found", "The file is no longer there")
    except FileExistsError:
        connection.send_error(msg["id"], "already_exists", "A file with that name is already there")
    except OSError:
        connection.send_error(msg["id"], "storage_unavailable", "The storage isn't answering")
    else:
        connection.send_result(msg["id"], result)
