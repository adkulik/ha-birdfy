"""Camera entities: live view over WebRTC, as in the Birdfy web app.

The video goes directly from the Birdfy relay server to the browser or the
Home Assistant app; Home Assistant only relays the signaling (offer/answer),
so it does not decode or transcode anything.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import logging
from typing import Any
import uuid

from webrtc_models import RTCIceCandidateInit

from homeassistant.components.camera import (
    Camera,
    CameraEntityFeature,
    WebRTCAnswer,
    WebRTCError,
    WebRTCSendMessage,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import BirdfyError, BirdfyLiveUnsupported
from .coordinator import BirdfyConfigEntry, BirdfyCoordinator
from .entity import BirdfyEntity

_LOGGER = logging.getLogger(__name__)

# How long to collect the browser's ICE candidates before sending the offer.
# The relay expects a complete offer (no trickle ICE), like the Birdfy web app sends.
CANDIDATE_WAIT = 1.5
# Live sessions are closed after this long to save the camera battery.
MAX_SESSION_SECONDS = 10 * 60

SENSORS = (
    (0, "live_main"),
    (1, "live_secondary"),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BirdfyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    entities = []
    for serial, state in coordinator.states.items():
        dual = state.device.is_dual_lens
        for sensor, key in SENSORS:
            if sensor and dual is False:
                continue  # single-lens model: no second lens
            entity = BirdfyLiveCamera(coordinator, serial, sensor, key)
            if sensor and dual is None:
                # Unknown model: the second lens may not exist.
                entity._attr_entity_registry_enabled_default = False
            entities.append(entity)
    async_add_entities(entities)


@dataclass
class _Session:
    sensor: int
    external_id: str
    session_key: str | None = None
    candidates: list[RTCIceCandidateInit] = field(default_factory=list)
    gathering_done: asyncio.Event = field(default_factory=asyncio.Event)
    closed: bool = False
    offer_sent: bool = False
    timer: asyncio.TimerHandle | None = None


def add_candidates(offer: str, candidates: list[RTCIceCandidateInit]) -> str:
    """Put trickled ICE candidates into the offer SDP (non-trickle offer)."""
    if not candidates:
        return offer
    lines = offer.split("\r\n")
    trailing = lines and lines[-1] == ""
    if trailing:
        lines = lines[:-1]
    # Find the start of each m= section and its mid.
    sections: list[tuple[int, str | None]] = []
    for i, line in enumerate(lines):
        if line.startswith("m="):
            sections.append((i, None))
        elif line.startswith("a=mid:") and sections:
            start, _ = sections[-1]
            sections[-1] = (start, line[6:])
    if not sections:
        return offer
    per_section: dict[int, list[str]] = {i: [] for i in range(len(sections))}
    for cand in candidates:
        text = cand.candidate.strip()
        if not text:
            continue
        if not text.startswith("candidate:"):
            text = text.removeprefix("a=")
        index = None
        if cand.sdp_mid is not None:
            index = next((n for n, (_, mid) in enumerate(sections) if mid == cand.sdp_mid), None)
        if index is None and cand.sdp_m_line_index is not None and cand.sdp_m_line_index < len(sections):
            index = cand.sdp_m_line_index
        per_section[index or 0].append(f"a={text}")
    out: list[str] = []
    bounds = [start for start, _ in sections] + [len(lines)]
    out.extend(lines[: bounds[0]])
    for n in range(len(sections)):
        out.extend(lines[bounds[n] : bounds[n + 1]])
        out.extend(per_section[n])
        if per_section[n]:
            out.append("a=end-of-candidates")
    return "\r\n".join(out) + ("\r\n" if trailing else "")


class BirdfyLiveCamera(BirdfyEntity, Camera):
    """Live view of one lens of a Birdfy camera."""

    _attr_supported_features = CameraEntityFeature.STREAM

    def __init__(
        self, coordinator: BirdfyCoordinator, serial: str, sensor: int, key: str
    ) -> None:
        BirdfyEntity.__init__(self, coordinator, serial, key)
        Camera.__init__(self)
        self._sensor = sensor
        self._sessions: dict[str, _Session] = {}
        self.content_type = "image/jpeg"
        # How Birdfy streams this lens: "relay" (played by Home Assistant),
        # "agora" or "vicohome" (played by the Birdfy live card in the browser) or
        # None (unknown yet).
        self.live_mode: str | None = None
        if coordinator.states[serial].device.is_vicohome:
            # Home Assistant's own player can't play these; the card can.
            self._attr_supported_features = CameraEntityFeature(0)
            self.live_mode = "vicohome"
        elif coordinator.states[serial].device.is_agora:
            self._attr_supported_features = CameraEntityFeature(0)
            self.live_mode = "agora"

    @property
    def extra_state_attributes(self) -> dict[str, str] | None:
        return {"live_mode": self.live_mode} if self.live_mode else None

    async def async_live_session(self) -> dict[str, Any]:
        """Live session data for the Birdfy live card.

        Relay cameras are played by Home Assistant's own stream; for Agora
        cameras the card gets the Agora join data, for VicoHome cameras (Bamboo
        Mini) a WebRTC ticket.
        """
        device = self.state_data.device
        if device.is_vicohome:
            ticket = await self.coordinator.api.async_vicohome_ticket(device)
            self._set_live_mode("vicohome")
            return {"mode": "vicohome", "ticket": ticket}
        if self.live_mode == "relay":
            return {"mode": "relay"}
        agora = await self.coordinator.api.async_live_agora(self._serial, self._sensor)
        if agora is None:
            self._set_live_mode("relay")
            return {"mode": "relay"}
        self._set_live_mode("agora")
        return {"mode": "agora", **agora}

    @callback
    def _set_live_mode(self, mode: str) -> None:
        if self.live_mode != mode:
            self.live_mode = mode
            if mode == "relay":  # Home Assistant's own player can play it (after all)
                self._attr_supported_features = CameraEntityFeature.STREAM
            if self.hass and self.entity_id:
                self.async_write_ha_state()

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """Still image: the photo of the latest bird visit, of this camera if there is one."""
        if self._sensor == 1 and self.state_data.second_photo:
            return self.state_data.second_photo
        return self.state_data.photo

    async def async_handle_async_webrtc_offer(
        self, offer_sdp: str, session_id: str, send_message: WebRTCSendMessage
    ) -> None:
        api = self.coordinator.api
        serial = self._serial
        session = _Session(sensor=self._sensor, external_id=str(uuid.uuid4()))
        self._sessions[session_id] = session
        self.state_data.live_sessions.add(session_id)
        try:
            start = asyncio.create_task(api.async_live_start(serial, self._sensor))
            try:
                await asyncio.wait_for(session.gathering_done.wait(), CANDIDATE_WAIT)
            except TimeoutError:
                pass
            session.session_key = await start
            self._set_live_mode("relay")
            if session.closed:
                await self._async_close(session)
                return
            session.offer_sent = True
            offer = add_candidates(offer_sdp, session.candidates)
            answer = await api.async_live_open(
                serial, self._sensor, session.session_key, session.external_id, offer
            )
        except BirdfyLiveUnsupported as err:
            self._forget_session(session_id)
            self._disable_live(str(err))
            send_message(WebRTCError("birdfy_live_unsupported", str(err)))
            return
        except BirdfyError as err:
            _LOGGER.warning("Birdfy live view could not start: %s", err)
            self._forget_session(session_id)
            if session.session_key:
                self.hass.async_create_task(self._async_close(session))
            send_message(WebRTCError("birdfy_live_error", str(err)))
            return
        if session.closed:
            await self._async_close(session)
            return
        _LOGGER.debug("The relay answered the live view (lens %s)", self._sensor)
        send_message(WebRTCAnswer(answer))
        session.timer = self.hass.loop.call_later(
            MAX_SESSION_SECONDS, self.close_webrtc_session, session_id
        )

    @callback
    def _disable_live(self, reason: str) -> None:
        """Fall back to the last visit photo when live view can't be played."""
        if not self._attr_supported_features:
            return
        _LOGGER.warning(
            "%s: %s. Home Assistant's own player shows the last visit photo instead; "
            "use the Birdfy live card (custom:birdfy-live-card) to watch it live",
            self.entity_id,
            reason,
        )
        self._attr_supported_features = CameraEntityFeature(0)
        self.live_mode = "agora"
        self.async_write_ha_state()

    async def async_on_webrtc_candidate(
        self, session_id: str, candidate: RTCIceCandidateInit
    ) -> None:
        session = self._sessions.get(session_id)
        if session is None:
            return
        if not candidate.candidate:
            session.gathering_done.set()
            return
        if not session.offer_sent:
            session.candidates.append(candidate)

    @callback
    def _forget_session(self, session_id: str) -> _Session | None:
        self.state_data.live_sessions.discard(session_id)
        return self._sessions.pop(session_id, None)

    @callback
    def close_webrtc_session(self, session_id: str) -> None:
        session = self._forget_session(session_id)
        if session is None:
            return
        session.closed = True
        session.gathering_done.set()
        if session.timer:
            session.timer.cancel()
        if session.session_key:
            self.hass.async_create_task(self._async_close(session))

    async def _async_close(self, session: _Session) -> None:
        if not session.session_key:
            return
        try:
            await self.coordinator.api.async_live_close(
                self._serial, session.sensor, session.session_key, session.external_id
            )
        except BirdfyError as err:
            _LOGGER.debug("Closing the live session failed: %s", err)

    async def async_will_remove_from_hass(self) -> None:
        for session_id in list(self._sessions):
            self.close_webrtc_session(session_id)
        await super().async_will_remove_from_hass()
