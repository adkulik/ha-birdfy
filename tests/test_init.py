"""Tests for the Birdfy integration (cloud API mocked)."""
from datetime import timedelta
import asyncio
import json
import time

import pytest
from unittest.mock import AsyncMock, patch

from homeassistant import config_entries
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.birdfy_connect.api import BirdfyAuthError, BirdfyDevice, BirdfyEvent, hash_password
from custom_components.birdfy_connect.const import CONF_PASSWORD_HASH, CONF_UDID, DOMAIN
from custom_components.birdfy_connect.diagnostics import async_get_config_entry_diagnostics

DEVICE = BirdfyDevice(serial="SN123", name="Etető", model="Cam2 Pro", raw={
    "serialNumber": "SN123", "deviceName": "Etető", "ownerEmail": "own@x.hu", "ownerNickname": "Zsiga",
    "wifiMacAddress": "e8:f4:94:00:00:01", "deviceID": 99, "ownerID": 42, "region": "eu-central-1",
    "productCode": "N11"})


def ev(alarm_id, label, ago, extra=None):
    """An event in the real Birdfy format; label=None means motion without a bird."""
    desc = {"alarmID": alarm_id, "recordDir": "https://secret/rec"}
    status = "auto_nobirds"
    if label:
        status = "auto_success"
        desc["aiLabels"] = {
            "1": [{"name": "bird", "objects": [{"desc": label, "confidence": 80, "track": "1"}]}],
            "2": [{"name": "bird", "objects": [{"desc": label, "confidence": 70, "track": "2"}]}],
            "3": [{"name": "bird", "objects": [{"desc": extra or label, "confidence": 60, "track": "2"}]}],
        }
    return BirdfyEvent.from_api({
        "type": 50, "alarmId": alarm_id, "alertTime": int((time.time() - ago) * 1000),
        "pic": "nvs-pic:owner/abc.jpeg", "description": json.dumps(desc),
        "aiRecognitionStatus": status, "candidates": {"1": ["Eurasian Blue Tit"]} if label else None,
    })


def api_patch(events):
    p = "custom_components.birdfy_connect.api.BirdfyApi"
    return [
        patch(f"{p}.async_login", AsyncMock()),
        patch(f"{p}.user_id", "42"),
        patch(f"{p}.async_get_devices", AsyncMock(return_value=[DEVICE])),
        patch(f"{p}.async_get_events", AsyncMock(side_effect=lambda *a, **k: list(events))),
        patch(f"{p}.async_get_event_page", AsyncMock(return_value=([], None))),
        patch(f"{p}.async_get_event_picture", AsyncMock(side_effect=lambda sn, e: f"JPEG-{e.alarm_id}".encode())),
        patch(f"{p}.async_get_second_picture", AsyncMock(side_effect=lambda sn, e: f"OUT-{e.alarm_id}".encode())),
    ]


async def test_config_flow(hass):
    patches = api_patch([])
    for p in patches:
        p.start()
    try:
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
        assert result["type"] is FlowResultType.FORM
        with patch("custom_components.birdfy_connect.async_setup_entry", return_value=True):
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONF_EMAIL: "a@b.hu", CONF_PASSWORD: "titok"}
            )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert result["data"][CONF_PASSWORD_HASH] == hash_password("titok")
        assert "titok" not in str(result["data"])
        assert CONF_PASSWORD not in result["data"]
        assert result["options"] == {"history_days": 0}
        # The import range can also be chosen during setup.
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
        with (
            patch("custom_components.birdfy_connect.async_setup_entry", return_value=True),
            patch("custom_components.birdfy_connect.api.BirdfyApi.user_id", "43"),
        ):
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONF_EMAIL: "c@d.hu", CONF_PASSWORD: "titok", "history_days": "all"}
            )
        assert result["options"] == {"history_days": -1}
    finally:
        for p in patches:
            p.stop()


async def test_config_flow_bad_auth(hass):
    with patch("custom_components.birdfy_connect.api.BirdfyApi.async_login", AsyncMock(side_effect=BirdfyAuthError)):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_EMAIL: "a@b.hu", CONF_PASSWORD: "x"}
        )
    assert result["errors"] == {"base": "invalid_auth"}


async def test_setup_and_new_visit(hass):
    events = [ev("e3", None, 30), ev("e2", "Great Tit", 60), ev("e1", "Blue Tit", 600)]
    entry = MockConfigEntry(domain=DOMAIN, unique_id="42", data={
        CONF_EMAIL: "a@b.hu", CONF_PASSWORD_HASH: "h", CONF_UDID: "android-x"})
    entry.add_to_hass(hass)
    patches = api_patch(events)
    for p in patches:
        p.start()
    try:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        visitor = hass.states.get("sensor.eteto_last_visitor")
        assert visitor.state == "Great Tit"  # the newest event had no bird
        assert visitor.attributes["bird_count"] == 2
        assert visitor.attributes["confidence"] == 80
        assert visitor.attributes["candidates"] == ["Eurasian Blue Tit"]
        today = hass.states.get("sensor.eteto_visits_today")
        assert today.state == "2"
        assert today.attributes["species"] == {"Great Tit": 1, "Blue Tit": 1}
        total = hass.states.get("sensor.eteto_total_visits")
        assert total.state == "0"
        assert total.attributes["recording_since"]
        event_state = hass.states.get("event.eteto_bird_visit")
        assert event_state.state == "unknown"  # no event fired for old visits
        photo = hass.states.get("image.eteto_last_visit_photo")
        assert photo.state != "unknown" and photo.attributes["species"] == "Great Tit"

        # Motion without a bird: no event.
        events.insert(0, ev("e4", None, 10))
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
        await hass.async_block_till_done()
        assert hass.states.get("event.eteto_bird_visit").state == "unknown"

        # Two new birds, a Robin with a Wren in some frames.
        events.insert(0, ev("e5", "Robin", 5, extra="Wren"))
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=122))
        await hass.async_block_till_done()
        event_state = hass.states.get("event.eteto_bird_visit")
        assert event_state.state != "unknown"
        assert event_state.attributes["species"] == "Robin"
        assert event_state.attributes["species_list"] == ["Robin", "Wren"]
        assert event_state.attributes["event_type"] == "bird_visit"
        assert hass.states.get("sensor.eteto_last_visitor").state == "Robin"
        assert hass.states.get("sensor.eteto_visits_today").state == "3"
        # The Wren counts too, even though the Robin is the main species.
        assert hass.states.get("sensor.eteto_visits_today").attributes["species"] == {
            "Great Tit": 1, "Blue Tit": 1, "Robin": 1, "Wren": 1}
        assert hass.states.get("image.eteto_last_visit_photo").attributes["species"] == "Robin"
        assert entry.runtime_data.states["SN123"].photo == b"JPEG-e5"

        diag = await async_get_config_entry_diagnostics(hass, entry)
        text = str(diag)
        for leak in ("SN123", "secret", "a@b.hu", "own@x.hu", "Zsiga", "e8:f4", "abc.jpeg"):
            assert leak not in text, leak
        assert "auto_nobirds" in text and "eu-central-1" in text
        assert diag["devices"][0]["motion_events_today"] == 5
        assert diag["devices"][0]["last_visit_species"] == ["Robin", "Wren"]

        assert await hass.config_entries.async_unload(entry.entry_id)
    finally:
        for p in patches:
            p.stop()


async def test_auth_failure_starts_reauth(hass):
    entry = MockConfigEntry(domain=DOMAIN, unique_id="42", data={
        CONF_EMAIL: "a@b.hu", CONF_PASSWORD_HASH: "h", CONF_UDID: "android-x"})
    entry.add_to_hass(hass)
    with patch("custom_components.birdfy_connect.api.BirdfyApi.async_get_devices", AsyncMock(side_effect=BirdfyAuthError("x"))):
        assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert any(f["context"]["source"] == "reauth" for f in hass.config_entries.flow.async_progress())


def test_hungarian_names():
    from custom_components.birdfy_connect.species import translate
    assert translate("Great Tit", "hu") == "Széncinege"
    assert translate("Eurasian Blue Tit", "hu") == "Kék cinege"
    assert translate("European Robin", "hu") == "Vörösbegy"
    assert translate("great spotted woodpecker", "hu") == "Nagy fakopáncs"
    assert translate("Unknown Bird", "hu") == "Unknown Bird"
    assert translate("Great Tit", "en") == "Great Tit"


async def test_hungarian_entities(hass):
    from custom_components.birdfy_connect.const import CONF_SPECIES_LANGUAGE
    hass.config.language = "hu"
    events = [ev("e2", "Great Tit", 60, extra="Eurasian Blue Tit"), ev("e1", "Great Tit", 600)]
    entry = MockConfigEntry(domain=DOMAIN, unique_id="42", data={
        CONF_EMAIL: "a@b.hu", CONF_PASSWORD_HASH: "h", CONF_UDID: "android-x"})
    entry.add_to_hass(hass)
    patches = api_patch(events)
    for p in patches:
        p.start()
    try:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        visitor = next(s for s in hass.states.async_all("sensor") if s.entity_id.endswith("latogato") or s.entity_id.endswith("last_visitor"))
        assert visitor.state == "Széncinege"
        assert visitor.attributes["species_en"] == "Great Tit"
        assert visitor.attributes["species_list"] == ["Széncinege", "Kék cinege"]
        assert visitor.attributes["candidates"] == []  # already in species_list

        # Switch to English in the options.
        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "general"})
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"scan_interval": 60, CONF_SPECIES_LANGUAGE: "en"})
        assert result["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()
        visitor = hass.states.get(visitor.entity_id)
        assert visitor.state == "Great Tit"
        assert await hass.config_entries.async_unload(entry.entry_id)
    finally:
        for p in patches:
            p.stop()


def test_add_candidates():
    from webrtc_models import RTCIceCandidateInit
    from custom_components.birdfy_connect.camera import add_candidates
    offer = "v=0\r\no=- 1 2 IN IP4 127.0.0.1\r\na=group:BUNDLE 0 1\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\na=mid:0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=mid:1\r\n"
    out = add_candidates(offer, [
        RTCIceCandidateInit("candidate:1 1 udp 2122260223 192.168.1.5 50000 typ host", sdp_mid="0"),
        RTCIceCandidateInit("candidate:2 1 udp 1686052607 1.2.3.4 50000 typ srflx", sdp_m_line_index=1),
    ])
    lines = out.split("\r\n")
    assert lines.index("a=candidate:1 1 udp 2122260223 192.168.1.5 50000 typ host") < lines.index("m=video 9 UDP/TLS/RTP/SAVPF 96")
    assert lines[-3] == "a=candidate:2 1 udp 1686052607 1.2.3.4 50000 typ srflx"
    assert out.endswith("a=end-of-candidates\r\n")
    assert add_candidates(offer, []) == offer


async def test_live_view(hass):
    from webrtc_models import RTCIceCandidateInit
    from homeassistant.components.camera import WebRTCAnswer, WebRTCError
    from homeassistant.helpers import entity_component
    from custom_components.birdfy_connect.api import BirdfyLiveError
    events = [ev("e1", "Great Tit", 60)]
    entry = MockConfigEntry(domain=DOMAIN, unique_id="42", data={
        CONF_EMAIL: "a@b.hu", CONF_PASSWORD_HASH: "h", CONF_UDID: "android-x"})
    entry.add_to_hass(hass)
    p = "custom_components.birdfy_connect.api.BirdfyApi"
    start = AsyncMock(return_value="SN123_0_LIVING")
    open_ = AsyncMock(return_value="v=0\r\nanswer\r\n")
    close = AsyncMock()
    patches = api_patch(events) + [
        patch(f"{p}.async_live_start", start), patch(f"{p}.async_live_open", open_), patch(f"{p}.async_live_close", close)]
    for x in patches:
        x.start()
    try:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        cams = [s.entity_id for s in hass.states.async_all("camera")]
        assert sorted(cams) == ["camera.eteto_live_view", "camera.eteto_live_view_second_lens"]
        cam = hass.data["entity_components"]["camera"].get_entity("camera.eteto_live_view")
        assert cam.camera_capabilities.frontend_stream_types == {"web_rtc"}
        assert await cam.async_camera_image() == b"JPEG-e1"

        msgs = []
        offer = "v=0\r\na=group:BUNDLE 0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=mid:0\r\n"
        task = hass.async_create_task(cam.async_handle_async_webrtc_offer(offer, "s1", msgs.append))
        await asyncio.sleep(0)
        await cam.async_on_webrtc_candidate("s1", RTCIceCandidateInit("candidate:1 1 udp 1 10.0.0.2 5000 typ host", sdp_mid="0"))
        await cam.async_on_webrtc_candidate("s1", RTCIceCandidateInit(""))
        await task
        assert isinstance(msgs[0], WebRTCAnswer) and msgs[0].answer.startswith("v=0")
        sent_offer = open_.call_args.args[4]
        assert "a=candidate:1 1 udp 1 10.0.0.2 5000 typ host" in sent_offer
        assert start.call_args.args[1] == 0
        assert cam.state_data.live_sessions == {"s1"}
        cam.close_webrtc_session("s1")
        assert not cam.state_data.live_sessions
        await hass.async_block_till_done()
        assert close.await_count == 1

        # Error path
        start.side_effect = BirdfyLiveError("nope")
        msgs.clear()
        await cam.async_handle_async_webrtc_offer(offer, "s2", msgs.append)
        assert isinstance(msgs[0], WebRTCError)
        assert cam.supported_features  # a passing error keeps live view on

        # Agora-only account: fall back to the last visit photo
        from custom_components.birdfy_connect.api import BirdfyLiveUnsupported
        start.side_effect = BirdfyLiveUnsupported("only AGORA_WEBRTC")
        msgs.clear()
        await cam.async_handle_async_webrtc_offer(offer, "s3", msgs.append)
        assert isinstance(msgs[0], WebRTCError) and msgs[0].code == "birdfy_live_unsupported"
        assert not cam.supported_features
        assert await cam.async_camera_image() == b"JPEG-e1"
        other = hass.data["entity_components"]["camera"].get_entity("camera.eteto_live_view_second_lens")
        assert other.supported_features  # decided per entity
        assert await hass.config_entries.async_unload(entry.entry_id)
    finally:
        for x in patches:
            x.stop()


def test_resolve_language():
    from custom_components.birdfy_connect.species import resolve_language
    available = {"de": "Deutsch", "hu": "Magyar", "nb": "Norsk", "pt": "Português",
                 "pt-BR": "Português (Brasil)", "zh-Hans": "简体中文"}
    assert resolve_language("auto", "de", available) == "de"
    assert resolve_language("auto", "pt-BR", available) == "pt-BR"
    assert resolve_language("auto", "nn", available) == "nb"
    assert resolve_language("auto", "zh-Hant", available) == "zh-Hans"
    assert resolve_language("auto", "xx", available) == "en"
    assert resolve_language("de", "hu", available) == "de"
    assert resolve_language("xx", "hu", available) == "en"


def test_ioc_names():
    from custom_components.birdfy_connect.species import load_language, translate
    for lang in ("de", "fr", "hu"):
        load_language(lang)
    assert translate("Great Tit", "de") == "Kohlmeise"
    assert translate("Blue Tit", "de") == "Blaumeise"  # IOC: Eurasian Blue Tit
    assert translate("Robin", "de") == "Rotkehlchen"  # IOC: European Robin
    assert translate("Great Tit", "fr") == "Mésange charbonnière"
    assert translate("Great Tit", "hu") == "Széncinege"  # curated name wins
    assert translate("Some Unknown Bird", "de") == "Some Unknown Bird"


async def test_german_entities(hass):
    hass.config.language = "de"
    events = [ev("e2", "Great Tit", 60, extra="Eurasian Blue Tit")]
    entry = MockConfigEntry(domain=DOMAIN, unique_id="42", data={
        CONF_EMAIL: "a@b.hu", CONF_PASSWORD_HASH: "h", CONF_UDID: "android-x"})
    entry.add_to_hass(hass)
    patches = api_patch(events)
    for p in patches:
        p.start()
    try:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        photo = next(s for s in hass.states.async_all("image"))
        assert photo.attributes["species"] == "Kohlmeise"
        assert photo.attributes["species_list"] == ["Kohlmeise", "Blaumeise"]
        assert photo.attributes["species_en"] == "Great Tit"

        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "general"})
        values = [o["value"] for o in result["data_schema"].schema["species_language"].config["options"]]
        assert values[:2] == ["auto", "en"] and "de" in values and "hu" in values
        assert await hass.config_entries.async_unload(entry.entry_id)
    finally:
        for p in patches:
            p.stop()


async def test_live_start_asks_relay_again():
    from custom_components.birdfy_connect.api import BirdfyApi, BirdfyLiveUnsupported
    api = BirdfyApi.__new__(BirdfyApi)
    api._region = "eu"
    agora = {"data": {"provider": "AGORA_WEBRTC", "appId": "x"}}
    relay = {"data": {"provider": "NV_RELAY", "sessionKey": "SN_0"}}
    with patch.object(BirdfyApi, "_request", AsyncMock(side_effect=[agora, relay])) as req:
        assert await api.async_live_start("SN", 0) == "SN_0"
        assert [c.kwargs["json_body"]["provider"] for c in req.call_args_list] == ["AGORA_WEBRTC", "NV_RELAY"]
    with patch.object(BirdfyApi, "_request", AsyncMock(side_effect=[agora, agora])):
        try:
            await api.async_live_start("SN", 0)
        except BirdfyLiveUnsupported as err:
            assert "AGORA_WEBRTC" in str(err)
        else:
            raise AssertionError("expected BirdfyLiveUnsupported")


async def test_status_entities_media_and_video_view(hass, hass_client):
    from homeassistant.setup import async_setup_component
    from homeassistant.components import media_source
    assert await async_setup_component(hass, "media_source", {})
    cam = BirdfyDevice(serial="SN9", name="Etető", raw={
        "serialNumber": "SN9", "deviceName": "Etető", "groupId": "G1",
        "iotEndpoint": "x-ats.iot.eu-central-1.amazonaws.com", "onIot": True})
    status = api_mod_status(battery=91, charging=True, low_power=False, voltage=4.09,
                          battery_temperature=10, wifi_signal=-67, connected=True)
    events = [ev("v1", "Great Tit", 60)]
    p = "custom_components.birdfy_connect.api.BirdfyApi"
    patches = api_patch(events) + [
        patch(f"{p}.async_get_devices", AsyncMock(return_value=[cam])),
        patch(f"{p}.async_get_status", AsyncMock(return_value=status)),
        patch(f"{p}.async_get_event_video_url", AsyncMock(return_value="https://blob/v1.mp4?sig=1")),
        patch(f"{p}.async_get_event_picture_url", AsyncMock(return_value="https://blob/v1.jpg?sig=1")),
    ]
    entry = MockConfigEntry(domain=DOMAIN, unique_id="42", data={
        CONF_EMAIL: "a@b.hu", CONF_PASSWORD_HASH: "h", CONF_UDID: "android-x"})
    entry.add_to_hass(hass)
    for pt in patches:
        pt.start()
    try:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        states = {s.entity_id: s for s in hass.states.async_all()}
        battery = next(s for e, s in states.items() if e.startswith("sensor.") and e.endswith("_battery"))
        assert battery.state == "91" and battery.attributes["device_class"] == "battery"
        charging = next(s for e, s in states.items() if e.startswith("binary_sensor.") and e.endswith("_charging"))
        assert charging.state == "on"
        low = next(s for e, s in states.items() if e.endswith("_low_battery"))
        assert low.state == "off"
        temp = next(s for e, s in states.items() if e.endswith("_battery_temperature"))
        assert temp.state == "10"

        last = next(s for e, s in states.items() if e.endswith("_last_visitor"))
        assert last.attributes["video"] == f"media-source://{DOMAIN}/SN9/v1"
        assert last.attributes["video_url"] == f"/api/{DOMAIN}/video/SN9/v1"

        root = await media_source.async_browse_media(hass, f"media-source://{DOMAIN}")
        assert [c.title for c in root.children] == ["Etető"]
        cam_dir = await media_source.async_browse_media(hass, f"media-source://{DOMAIN}/SN9")
        assert [c.title for c in cam_dir.children] == ["Videos", "Photos"]
        videos = await media_source.async_browse_media(hass, f"media-source://{DOMAIN}/SN9/videos")
        assert len(videos.children) == 1 and videos.children[0].can_play
        photos = await media_source.async_browse_media(hass, f"media-source://{DOMAIN}/SN9/photos")
        assert photos.children[0].media_content_id == f"media-source://{DOMAIN}/SN9/photo/v1"
        play = await media_source.async_resolve_media(hass, f"media-source://{DOMAIN}/SN9/v1", None)
        assert play.url == "https://blob/v1.mp4?sig=1" and play.mime_type == "video/mp4"
        pic = await media_source.async_resolve_media(hass, f"media-source://{DOMAIN}/SN9/photo/v1", None)
        assert pic.url == "https://blob/v1.jpg?sig=1" and pic.mime_type == "image/jpeg"
        with pytest.raises(media_source.Unresolvable):
            await media_source.async_resolve_media(hass, f"media-source://{DOMAIN}/SN9/nope", None)

        client = await hass_client()
        resp = await client.get(f"/api/{DOMAIN}/video/SN9/v1", allow_redirects=False)
        assert resp.status == 302 and resp.headers["Location"] == "https://blob/v1.mp4?sig=1"
        resp = await client.get(f"/api/{DOMAIN}/video/SN9/nope", allow_redirects=False)
        assert resp.status == 404
        assert await hass.config_entries.async_unload(entry.entry_id)
    finally:
        for pt in patches:
            pt.stop()


async def test_second_lens_by_model(hass):
    from homeassistant.helpers import entity_registry as er
    from custom_components.birdfy_connect import api as api_mod
    p = "custom_components.birdfy_connect.api.BirdfyApi"
    for code, expect in (("N11", "enabled"), ("X99", "disabled"), ("S1", "absent")):
        cam = BirdfyDevice(serial=f"S{code}", name=f"Cam {code}",
                           raw={"serialNumber": f"S{code}", "deviceName": f"Cam {code}", "productCode": code})
        entry = MockConfigEntry(domain=DOMAIN, unique_id=code, data={
            CONF_EMAIL: f"{code}@b.hu", CONF_PASSWORD_HASH: "h", CONF_UDID: "android-x"})
        entry.add_to_hass(hass)
        patches = api_patch([]) + [patch(f"{p}.async_get_devices", AsyncMock(return_value=[cam]))]
        with patch.object(api_mod, "SINGLE_LENS_PRODUCTS", frozenset({"S1"})):
            for pt in patches:
                pt.start()
            try:
                assert await hass.config_entries.async_setup(entry.entry_id)
                await hass.async_block_till_done()
                reg = er.async_get(hass)
                second = [e for e in er.async_entries_for_config_entry(reg, entry.entry_id)
                          if e.unique_id.endswith("live_secondary")]
                if expect == "absent":
                    assert second == []
                else:
                    assert len(second) == 1
                    assert (second[0].disabled_by is None) == (expect == "enabled")
                assert await hass.config_entries.async_unload(entry.entry_id)
            finally:
                for pt in patches:
                    pt.stop()


def test_shape_hides_values():
    from custom_components.birdfy_connect.api import _shape
    out = _shape('{"appId": "abc", "channel": "c1", "uid": 5, "token": "secret", "ice": [{"url": "x"}]}')
    assert out == {"appId": "str[3]", "channel": "str[2]", "uid": "int", "token": "str[6]",
                   "ice": [{"url": "str[1]"}]}
    assert "secret" not in str(out)


async def test_live_session_ws(hass, hass_ws_client):
    from custom_components.birdfy_connect.api import BirdfyLiveUnsupported
    p = "custom_components.birdfy_connect.api.BirdfyApi"
    agora = AsyncMock(return_value={"app_id": "A", "channel": "c", "token": "t", "provider": "AGORA_WEBRTC"})
    patches = api_patch([ev("e1", "Great Tit", 60)]) + [
        patch(f"{p}.async_live_agora", agora),
        patch(f"{p}.async_live_start", AsyncMock(side_effect=BirdfyLiveUnsupported("only AGORA"))),
    ]
    entry = MockConfigEntry(domain=DOMAIN, unique_id="42", data={
        CONF_EMAIL: "a@b.hu", CONF_PASSWORD_HASH: "h", CONF_UDID: "android-x"})
    entry.add_to_hass(hass)
    for x in patches:
        x.start()
    try:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        ws = await hass_ws_client(hass)
        await ws.send_json({"id": 1, "type": f"{DOMAIN}/live_session", "entity_id": "camera.eteto_live_view"})
        msg = await ws.receive_json()
        assert msg["success"] and msg["result"] == {
            "mode": "agora", "app_id": "A", "channel": "c", "token": "t", "provider": "AGORA_WEBRTC"}
        assert hass.states.get("camera.eteto_live_view").attributes["live_mode"] == "agora"

        # A relay camera: the card plays Home Assistant's own stream.
        agora.return_value = None
        await ws.send_json({"id": 2, "type": f"{DOMAIN}/live_session", "entity_id": "camera.eteto_live_view_second_lens"})
        msg = await ws.receive_json()
        assert msg["success"] and msg["result"] == {"mode": "relay"}
        calls = agora.await_count
        await ws.send_json({"id": 3, "type": f"{DOMAIN}/live_session", "entity_id": "camera.eteto_live_view_second_lens"})
        assert (await ws.receive_json())["result"] == {"mode": "relay"}
        assert agora.await_count == calls  # known relay: no extra cloud request

        await ws.send_json({"id": 4, "type": f"{DOMAIN}/live_session", "entity_id": "sensor.nope"})
        assert (await ws.receive_json())["error"]["code"] == "not_found"
        assert await hass.config_entries.async_unload(entry.entry_id)
    finally:
        for x in patches:
            x.stop()


async def test_vicohome_camera(hass, hass_ws_client):
    p = "custom_components.birdfy_connect.api.BirdfyApi"
    cam = BirdfyDevice(serial="SB1", name="Bamboo", raw={
        "serialNumber": "SB1", "deviceName": "Bamboo", "productCode": "O01", "addxSn": "AX1"})
    ticket = {"signalServer": "wss://s.smartvideogo.com", "iceServer": [{"url": "turn:t"}]}
    status = AsyncMock(return_value=api_mod_status(battery=77, wifi_signal=-55, connected=True))
    patches = api_patch([]) + [
        patch(f"{p}.async_get_devices", AsyncMock(return_value=[cam])),
        patch(f"{p}.async_vicohome_ticket", AsyncMock(return_value=ticket)),
        patch(f"{p}.async_get_status", status),
    ]
    entry = MockConfigEntry(domain=DOMAIN, unique_id="vico", data={
        CONF_EMAIL: "v@b.hu", CONF_PASSWORD_HASH: "h", CONF_UDID: "android-x"})
    entry.add_to_hass(hass)
    for x in patches:
        x.start()
    try:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        state = hass.states.get("camera.bamboo_live_view")
        assert state.attributes["live_mode"] == "vicohome"
        assert not state.attributes.get("supported_features")  # no built-in player
        assert hass.states.get("camera.bamboo_live_view_second_lens") is None
        assert hass.states.get("sensor.bamboo_battery").state == "77"
        ws = await hass_ws_client(hass)
        await ws.send_json({"id": 1, "type": f"{DOMAIN}/live_session", "entity_id": "camera.bamboo_live_view"})
        msg = await ws.receive_json()
        assert msg["success"] and msg["result"] == {"mode": "vicohome", "ticket": ticket}
        assert await hass.config_entries.async_unload(entry.entry_id)
    finally:
        for x in patches:
            x.stop()


def api_mod_status(route="aws_iot", attempts=None, fields=None, **kw):
    from custom_components.birdfy_connect.api import BirdfyStatus, BirdfyStatusResult
    return BirdfyStatusResult(
        status=BirdfyStatus(**kw), route=route,
        attempts=list(attempts or []), fields=list(fields or []))


async def test_visits_ws_and_photo_view(hass, hass_ws_client, hass_client):
    from homeassistant.util import dt as dt_util
    p = "custom_components.birdfy_connect.api.BirdfyApi"
    now = dt_util.utcnow().timestamp()
    events = [ev("v1", "Great Tit", 60), ev("v0", "Blue Tit", 3 * 86400)]
    patches = api_patch(events) + [
        patch(f"{p}.async_get_event_picture_url", AsyncMock(return_value="https://blob/v1.jpg?sig=1")),
    ]
    entry = MockConfigEntry(domain=DOMAIN, unique_id="vis", data={
        CONF_EMAIL: "v@b.hu", CONF_PASSWORD_HASH: "h", CONF_UDID: "android-x"})
    entry.add_to_hass(hass)
    for x in patches:
        x.start()
    try:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        cam = next(s.entity_id for s in hass.states.async_all("camera") if not s.entity_id.endswith("second_lens"))
        ws = await hass_ws_client(hass)
        await ws.send_json({"id": 1, "type": f"{DOMAIN}/visits", "entity_id": cam})
        msg = await ws.receive_json()
        assert msg["success"], msg
        res = msg["result"]
        assert [v["id"] for v in res["visits"]] == ["v1"]  # only today's
        assert res["visits"][0]["species_en"] == "Great Tit"
        client = await hass_client()
        r = await client.get(res["photo_path"] + "v1", allow_redirects=False)
        assert r.status == 302 and r.headers["Location"] == "https://blob/v1.jpg?sig=1"
        assert await hass.config_entries.async_unload(entry.entry_id)
    finally:
        for x in patches:
            x.stop()


async def test_all_photos_of_a_visit(hass, hass_client):
    from homeassistant.components import media_source
    p = "custom_components.birdfy_connect.api.BirdfyApi"
    multi = ev("v1", "Great Tit", 60)
    multi.raw["pictureList"] = "k/0.jpeg,k/1.jpeg,k/2.jpeg"
    single = ev("v2", "Blue Tit", 120)
    urls = [f"https://blob/v1_{i}.jpg?sig=1" for i in range(4)]  # 2nd lens adds more
    patches = api_patch([multi, single]) + [
        patch(f"{p}.async_get_event_picture_urls", AsyncMock(return_value=urls)),
    ]
    entry = MockConfigEntry(domain=DOMAIN, unique_id="multi", data={
        CONF_EMAIL: "m@b.hu", CONF_PASSWORD_HASH: "h", CONF_UDID: "android-x"})
    entry.add_to_hass(hass)
    for x in patches:
        x.start()
    try:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        coordinator = entry.runtime_data
        serial = next(iter(coordinator.states))
        base = f"media-source://{DOMAIN}/{serial}"
        photos = await media_source.async_browse_media(hass, f"{base}/photos")
        first, second = photos.children
        assert first.can_play and first.can_expand and first.title.endswith("Great Tit")
        dual = coordinator.states[serial].device.is_dual_lens
        assert second.can_play and second.can_expand == (dual is not False)
        visit = await media_source.async_browse_media(hass, f"{base}/photo/v1")
        assert [c.media_content_id for c in visit.children] == [f"{base}/photo/v1/{i}" for i in range(4)]
        assert visit.children[3].title.endswith("(4/4)")
        main = await media_source.async_resolve_media(hass, f"{base}/photo/v1", None)
        assert main.url == urls[0]
        third = await media_source.async_resolve_media(hass, f"{base}/photo/v1/2", None)
        assert third.url == urls[2]
        with pytest.raises(media_source.Unresolvable):
            await media_source.async_resolve_media(hass, f"{base}/photo/v1/7", None)
        with pytest.raises(media_source.Unresolvable):
            await media_source.async_resolve_media(hass, f"{base}/photo/v1/x", None)
        client = await hass_client()
        r = await client.get(f"/api/{DOMAIN}/photo/{serial}/v1/1", allow_redirects=False)
        assert r.status == 302 and r.headers["Location"] == urls[1]
        r = await client.get(f"/api/{DOMAIN}/photo/{serial}/v1", allow_redirects=False)
        assert r.status == 302 and r.headers["Location"] == urls[0]
        assert await hass.config_entries.async_unload(entry.entry_id)
    finally:
        for x in patches:
            x.stop()


async def test_both_lenses_videos(hass, hass_client):
    from homeassistant.components import media_source
    p = "custom_components.birdfy_connect.api.BirdfyApi"
    clips = ["https://blob/v1_main.mp4?sig=1", "https://blob/v1_lens2.mp4?sig=1"]
    patches = api_patch([ev("v1", "Great Tit", 60)]) + [
        patch(f"{p}.async_get_event_video_urls", AsyncMock(return_value=clips)),
    ]
    entry = MockConfigEntry(domain=DOMAIN, unique_id="clips", data={
        CONF_EMAIL: "c@b.hu", CONF_PASSWORD_HASH: "h", CONF_UDID: "android-x"})
    entry.add_to_hass(hass)
    for x in patches:
        x.start()
    try:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        serial = next(iter(entry.runtime_data.states))
        base = f"media-source://{DOMAIN}/{serial}"
        folder = await media_source.async_browse_media(hass, f"{base}/v1")
        assert [c.media_content_id for c in folder.children] == [f"{base}/v1/0", f"{base}/v1/1"]
        assert folder.children[1].title.endswith("(2/2)")
        main = await media_source.async_resolve_media(hass, f"{base}/v1", None)
        assert main.url == clips[0] and main.mime_type == "video/mp4"
        second = await media_source.async_resolve_media(hass, f"{base}/v1/1", None)
        assert second.url == clips[1]
        with pytest.raises(media_source.Unresolvable):
            await media_source.async_resolve_media(hass, f"{base}/v1/5", None)
        client = await hass_client()
        r = await client.get(f"/api/{DOMAIN}/video/{serial}/v1/1", allow_redirects=False)
        assert r.status == 302 and r.headers["Location"] == clips[1]
        r = await client.get(f"/api/{DOMAIN}/video/{serial}/v1", allow_redirects=False)
        assert r.status == 302 and r.headers["Location"] == clips[0]
        assert await hass.config_entries.async_unload(entry.entry_id)
    finally:
        for x in patches:
            x.stop()


async def test_vicohome_unsupported_entities_removed_and_diagnostics(hass):
    from homeassistant.helpers import entity_registry as er
    from custom_components.birdfy_connect.api import StatusRouteAttempt

    cam = BirdfyDevice(serial="SM16", name="Feeder", raw={
        "serialNumber": "SM16", "deviceName": "Feeder", "productCode": "M16",
        "addxSn": "AXM16", "onAddx": True, "iotEndpoint": "x.iot",
        "iotRegion": "us-east-1", "groupId": 1})
    attempts = [
        StatusRouteAttempt(route="vicohome", region="eu-west-1", result="error",
                           category="rejected", code=-2132, http_status=200),
        StatusRouteAttempt(route="vicohome", region="us-east-1", result="ok", code=0),
    ]
    status = AsyncMock(return_value=api_mod_status(
        route="vicohome", attempts=attempts,
        fields=["batteryLevel", "isCharging", "signalStrength", "online"],
        battery=68, charging=True, wifi_signal=-55, connected=True))
    p = "custom_components.birdfy_connect.api.BirdfyApi"
    patches = api_patch([]) + [
        patch(f"{p}.async_get_devices", AsyncMock(return_value=[cam])),
        patch(f"{p}.async_get_status", status),
    ]
    entry = MockConfigEntry(domain=DOMAIN, unique_id="m16", data={
        CONF_EMAIL: "m16@b.hu", CONF_PASSWORD_HASH: "h", CONF_UDID: "android-x"})
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    # Entries created by an older version for fields VicoHome never reports.
    registry.async_get_or_create(
        "binary_sensor", DOMAIN, "SM16_low_battery", config_entry=entry)
    registry.async_get_or_create(
        "sensor", DOMAIN, "SM16_battery_temperature", config_entry=entry)
    for x in patches:
        x.start()
    try:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        entries = er.async_entries_for_config_entry(registry, entry.entry_id)
        unique_ids = {e.unique_id for e in entries}
        assert "SM16_low_battery" not in unique_ids
        assert "SM16_battery_temperature" not in unique_ids
        assert "SM16_battery" in unique_ids
        assert "SM16_charging" in unique_ids
        assert "SM16_cloud_connection" in unique_ids
        assert hass.states.get("sensor.feeder_battery").state == "68"

        diag = await async_get_config_entry_diagnostics(hass, entry)
        route = diag["devices"][0]["status_route"]
        assert route["route"] == "vicohome"
        assert route["attempts"] == [a.as_dict() for a in attempts]
        assert route["fields"] == [
            "batteryLevel", "isCharging", "signalStrength", "online"]
        assert route["attempted_at"] == diag["devices"][0]["status_attempted_at"]
        assert route["fetched_at"] == diag["devices"][0]["status_fetched_at"]
        assert route["attempted_at"] is not None and route["fetched_at"] is not None
        assert "SM16" not in str(route) and "AXM16" not in str(route)
        assert "x.iot" not in str(route)
        assert await hass.config_entries.async_unload(entry.entry_id)
    finally:
        for x in patches:
            x.stop()


async def test_status_attempt_and_success_timestamps(hass):
    from custom_components.birdfy_connect.api import BirdfyError, StatusRouteAttempt

    cam = BirdfyDevice(serial="SB2", name="Bamboo", raw={
        "serialNumber": "SB2", "deviceName": "Bamboo", "productCode": "O01",
        "addxSn": "AX2"})
    status = AsyncMock(return_value=api_mod_status(
        route="vicohome", fields=["batteryLevel"], battery=77, connected=True))
    p = "custom_components.birdfy_connect.api.BirdfyApi"
    patches = api_patch([]) + [
        patch(f"{p}.async_get_devices", AsyncMock(return_value=[cam])),
        patch(f"{p}.async_get_status", status),
    ]
    entry = MockConfigEntry(domain=DOMAIN, unique_id="times", data={
        CONF_EMAIL: "t@b.hu", CONF_PASSWORD_HASH: "h", CONF_UDID: "android-x"})
    entry.add_to_hass(hass)
    for x in patches:
        x.start()
    try:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        coordinator = entry.runtime_data
        state = coordinator.states["SB2"]
        assert state.status_attempted_at is not None
        assert state.status_fetched_at is not None
        assert status.await_count == 1

        # The refresh interval counts from the attempt, not the last success.
        fetched = dt_util.utcnow() - timedelta(hours=1)
        state.status_fetched_at = fetched
        state.status_attempted_at = dt_util.utcnow()
        await coordinator._async_update_status(state)
        assert status.await_count == 1

        # A failure updates the attempt (and route attempts), not the success.
        err = BirdfyError("rejected", category="rejected", code=-2132, http_status=200)
        err.status_route = "vicohome"
        err.status_attempts = [StatusRouteAttempt(
            route="vicohome", region="eu-west-1", result="error",
            category="rejected", code=-2132, http_status=200)]
        coordinator.api.async_get_status = AsyncMock(side_effect=err)
        state.status_attempted_at = dt_util.utcnow() - timedelta(minutes=16)
        before = dt_util.utcnow()
        await coordinator._async_update_status(state)
        assert state.status_attempted_at >= before
        assert state.status_fetched_at == fetched
        assert state.status_fields == ["batteryLevel"]  # last success retained
        assert state.status_route_attempts == err.status_attempts

        # A later success updates the fetched time and fields.
        coordinator.api.async_get_status = AsyncMock(return_value=api_mod_status(
            route="vicohome", fields=["batteryLevel", "online"],
            battery=76, connected=True))
        state.status_attempted_at = dt_util.utcnow() - timedelta(minutes=16)
        await coordinator._async_update_status(state)
        assert state.status_fetched_at > fetched
        assert state.status_fields == ["batteryLevel", "online"]
        assert await hass.config_entries.async_unload(entry.entry_id)
    finally:
        for x in patches:
            x.stop()


async def test_status_freshness_entities(hass):
    from datetime import UTC, datetime

    from custom_components.birdfy_connect.api import BirdfyError, StatusRouteAttempt

    aws = BirdfyDevice(serial="AW1", name="Feeder", raw={
        "serialNumber": "AW1", "deviceName": "Feeder", "groupId": "G1",
        "iotEndpoint": "x-ats.iot.eu-central-1.amazonaws.com", "onIot": True})
    vico = BirdfyDevice(serial="VI1", name="Bamboo", raw={
        "serialNumber": "VI1", "deviceName": "Bamboo", "productCode": "O01", "addxSn": "AX2"})
    failed = BirdfyError("rejected")
    failed.status_route = "vicohome"
    failed.status_attempts = [StatusRouteAttempt(
        route="vicohome", region="eu-west-1", result="error", category="rejected", code=-2132)]
    reported = datetime(2026, 12, 27, 9, 0, tzinfo=UTC)

    async def read(device):
        if device.serial == "VI1":
            raise failed
        return api_mod_status(battery=80, reported_at=reported)

    p = "custom_components.birdfy_connect.api.BirdfyApi"
    patches = api_patch([]) + [
        patch(f"{p}.async_get_devices", AsyncMock(return_value=[aws, vico])),
        patch(f"{p}.async_get_status", AsyncMock(side_effect=read)),
    ]
    entry = MockConfigEntry(domain=DOMAIN, unique_id="fresh", data={
        CONF_EMAIL: "f@b.hu", CONF_PASSWORD_HASH: "h", CONF_UDID: "android-x"})
    entry.add_to_hass(hass)
    for x in patches:
        x.start()
    try:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        coordinator = entry.runtime_data
        fetched = hass.states.get("sensor.feeder_status_last_fetched")
        assert dt_util.parse_datetime(fetched.state) is not None
        assert fetched.attributes["last_result"] == "ok" and fetched.attributes["error"] is None
        assert hass.states.get("sensor.feeder_camera_last_reported").state == reported.isoformat()
        assert hass.states.get("binary_sensor.feeder_status_outdated").state == "off"

        # Never read successfully: the reason is visible, and there is no made-up report time.
        never = hass.states.get("sensor.bamboo_status_last_fetched")
        assert never.state == "unknown"
        assert (never.attributes["last_result"], never.attributes["error"]) == ("error", "-2132")
        assert hass.states.get("sensor.bamboo_camera_last_reported") is None
        assert hass.states.get("binary_sensor.bamboo_status_outdated").state == "off"

        # After an hour without a successful read both count as outdated; old values stay.
        old = dt_util.utcnow() - timedelta(minutes=61)
        coordinator.states["AW1"].status_fetched_at = old
        coordinator.states["VI1"].status_wanted_since = old
        coordinator.async_update_listeners()
        assert hass.states.get("binary_sensor.feeder_status_outdated").state == "on"
        assert hass.states.get("binary_sensor.bamboo_status_outdated").state == "on"
        assert hass.states.get("sensor.feeder_battery").state == "80"
        assert await hass.config_entries.async_unload(entry.entry_id)
    finally:
        for x in patches:
            x.stop()


async def test_siren_and_light(hass):
    from homeassistant.exceptions import HomeAssistantError

    from custom_components.birdfy_connect.api import BirdfyError

    cam = BirdfyDevice(serial="SN123", name="Etető", raw={
        "productCode": "N11", "onIot": True, "iotEndpoint": "x", "groupId": "G1",
        "ability": '{"CN":1082148007,"CN2":1233259784,"VI":894976}'})
    plain = BirdfyDevice(serial="SN9", name="Plain", raw={
        "productCode": "Q95", "onIot": True, "iotEndpoint": "x", "groupId": "G1",
        "ability": '{"CN":7,"CN2":8,"VI":0}'})
    p = "custom_components.birdfy_connect.api.BirdfyApi"
    status = AsyncMock(return_value=api_mod_status(battery=90, light=False))
    siren, light = AsyncMock(), AsyncMock()
    patches = api_patch([]) + [
        patch(f"{p}.async_get_devices", AsyncMock(return_value=[cam, plain])),
        patch(f"{p}.async_get_status", status),
        patch(f"{p}.async_set_siren", siren),
        patch(f"{p}.async_set_light", light),
    ]
    for x in patches:
        x.start()
    try:
        entry = MockConfigEntry(domain=DOMAIN, unique_id="42", data={
            CONF_EMAIL: "a@b.hu", CONF_PASSWORD_HASH: "h", CONF_UDID: "u"})
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert hass.states.async_entity_ids("siren") == ["siren.eteto_siren"]
        assert hass.states.async_entity_ids("light") == ["light.eteto_light"]

        async def call(domain, service, **data):
            await hass.services.async_call(
                domain, service, {"entity_id": f"{domain}.eteto_{domain}", **data}, blocking=True)

        def value(domain):
            return hass.states.get(f"{domain}.eteto_{domain}").state

        async def later(seconds):
            async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
            await hass.async_block_till_done(wait_background_tasks=True)

        assert value("siren") == "off" and value("light") == "off"
        await call("siren", "turn_on", duration=5)
        siren.assert_awaited_with(cam, True, 5)
        assert value("siren") == "on"
        await later(6)
        assert value("siren") == "off"
        await call("siren", "turn_on")
        siren.assert_awaited_with(cam, True, None)
        await call("siren", "turn_off")
        siren.assert_awaited_with(cam, False)
        assert value("siren") == "off"

        # The commanded state shows at once, then what the camera reports.
        await call("light", "turn_on")
        light.assert_awaited_with(cam, True)
        assert value("light") == "on"
        reads = status.await_count
        await later(11)
        assert status.await_count == reads + 1 and value("light") == "off"

        # A camera that does not report its light: on until it falls asleep,
        # which a live view prevents.
        status.return_value = api_mod_status(battery=90)
        await entry.runtime_data.async_refresh_status("SN123")
        await hass.async_block_till_done()
        assert value("light") == "off"
        await call("light", "turn_on")
        assert value("light") == "on"
        await later(11)
        assert value("light") == "off"
        live = entry.runtime_data.states["SN123"].live_sessions
        live.add("x")
        await call("light", "turn_on")
        await later(11)
        assert value("light") == "on"
        live.clear()
        await later(22)
        assert value("light") == "off"

        siren.side_effect = BirdfyError("HTTP 403 from AWS IoT")
        with pytest.raises(HomeAssistantError, match="403"):
            await call("siren", "turn_on")
        assert value("siren") == "off"
        await call("light", "turn_off")
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
    finally:
        for x in patches:
            x.stop()


async def test_nest_stories(hass, caplog):
    from homeassistant.components import media_source
    from homeassistant.components.media_player import BrowseError
    from homeassistant.setup import async_setup_component

    from custom_components.birdfy_connect.api import BirdfyError

    caplog.set_level("DEBUG")
    assert await async_setup_component(hass, "media_source", {})
    nest = BirdfyDevice(serial="NEST1", name="Nest", raw={"productCode": "N01"})
    cdn = "https://cdn-nvs-eu-central-1-story.netvue.co/20261218"
    first = {"deviceStory": "x", "eventTime": 1797242600000, "objects": [{"desc": "Great Tit"}],
             "eventFileList": [f"{cdn}/b_1080_1920_1.mp4", "nvs-eu-central-1-story:20261218/a_1080_1920_0.mp4"]}
    second = {"deviceStory": "x", "eventTime": 1797242700000, "objects": [],
              "eventFileList": [f"{cdn}/c_1080_1920_0.jpg", "junk", None]}
    calls = []
    fail = False

    async def get(self, url, params=None):
        calls.append((url.split("/story/")[1], dict(params)))
        if fail:
            raise BirdfyError("HTTP 500 from Birdfy API")
        if url.endswith("/detail"):
            return {"enabled": True, "storyId": 7, "storyName": "Spring", "storyStartTime": 1797000000000}
        if url.endswith("/history/list"):
            return {"stories": [
                {"storyId": 7, "storyStatus": "x", "storyStartTime": 1797000000000, "storyEndTime": 0},
                {"storyId": 3, "storyStatus": "x", "storyStartTime": 1770000000000, "storyEndTime": 1775000000000}]}
        if params.get("startKey") == "K2":
            return {"moments": [second, {"bad": 1}]}
        return {"moments": [first], "startKey": "K2"}

    p = "custom_components.birdfy_connect.api.BirdfyApi"
    patches = api_patch([]) + [
        patch(f"{p}.async_get_devices", AsyncMock(return_value=[nest, DEVICE])), patch(f"{p}._get", get)]
    for x in patches:
        x.start()
    try:
        entry = MockConfigEntry(domain=DOMAIN, unique_id="42", data={
            CONF_EMAIL: "a@b.hu", CONF_PASSWORD_HASH: "h", CONF_UDID: "u"})
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        base = f"media-source://{DOMAIN}/NEST1"

        async def browse(path):
            return await media_source.async_browse_media(hass, path)

        assert [c.title for c in (await browse(base)).children] == ["Stories", "Videos", "Photos"]
        feeder = await browse(f"media-source://{DOMAIN}/SN123")
        assert [c.title for c in feeder.children] == ["Videos", "Photos"]

        stories = await browse(f"{base}/stories")
        assert [c.identifier for c in stories.children] == ["NEST1/story/7", "NEST1/story/3"]
        assert stories.children[0].title.endswith("– Spring")
        story = await browse(f"{base}/story/7")
        assert [c.identifier.rsplit("/", 1)[1] for c in story.children] == ["1797242700000", "1797242600000"]
        photo, clip = story.children
        assert photo.media_content_type == "image/jpeg" and not photo.can_expand
        assert clip.media_content_type == "video/mp4" and clip.can_expand
        assert clip.title.endswith("– Great Tit")
        files = await browse(f"{base}/story/7/1797242600000")
        assert [c.title.rsplit(" ", 1)[1] for c in files.children] == ["(inside)", "(outside)"]

        listed = len(calls)
        main = await media_source.async_resolve_media(hass, f"{base}/story/7/1797242600000", None)
        assert (main.url, main.mime_type) == (f"{cdn}/a_1080_1920_0.mp4", "video/mp4")
        outside = await media_source.async_resolve_media(hass, f"{base}/story/7/1797242600000/1", None)
        assert outside.url == f"{cdn}/b_1080_1920_1.mp4"
        assert len(calls) == listed  # opening a recording reuses the list
        for bad in ("7/1797242600000/2", "7/1", "7/1797242600000/x"):
            with pytest.raises(media_source.Unresolvable):
                await media_source.async_resolve_media(hass, f"{base}/story/{bad}", None)

        diag = await async_get_config_entry_diagnostics(hass, entry)
        layout = diag["devices"][0]["stories"]
        assert layout["stories"] == 2 and layout["files"] == {"total": 2, "links": 1, "usable": 2}
        assert diag["devices"][1]["stories"] is None
        assert "cdn-nvs" not in json.dumps(diag) and "1797242600000" not in json.dumps(diag)
        assert "Spring" not in json.dumps(layout)
        assert "cdn-nvs" not in caplog.text and "_1080_1920_" not in caplog.text

        fail = True
        for path in ("stories", "story/7"):
            with pytest.raises(BrowseError):
                await browse(f"{base}/{path}")
        diag = await async_get_config_entry_diagnostics(hass, entry)
        assert diag["devices"][0]["stories"] == {"error": "HTTP 500 from Birdfy API"}
    finally:
        for x in patches:
            x.stop()


async def test_nest_recordings_count_as_visits(hass, caplog):
    from homeassistant.components import media_source
    from homeassistant.setup import async_setup_component

    from custom_components.birdfy_connect.api import BirdfyError

    caplog.set_level("DEBUG")
    assert await async_setup_component(hass, "media_source", {})
    nest = BirdfyDevice(serial="NEST1", name="Nest", raw={"productCode": "N01"})
    empty = BirdfyDevice(serial="NEST2", name="Empty", raw={"productCode": "O05"})
    cdn = "https://cdn-nvs-eu-central-1-story.netvue.co/x"
    now = int(time.time() * 1000)

    def moment(ago, name, label=None, query=""):
        return {"eventTime": now - ago * 1000, "objects": [{"desc": label}] if label else [],
                "eventFileList": [f"{cdn}/{name}_1080_1920_1.mp4{query}", f"{cdn}/{name}_1080_1920_0.mp4{query}"]}

    moments = [moment(40 * 86400, "old"), moment(2, "a", "Great Tit")]
    calls = []
    fail = False

    async def get(self, url, params=None):
        path = url.split("/story/")[1]
        calls.append(path)
        if fail:
            raise BirdfyError("HTTP 500 from Birdfy API")
        if path == "detail":
            return {"enabled": True, "storyId": 7} if params["serialNumber"] == "NEST1" else {"enabled": False}
        return {"moments": list(moments), "startKey": "more"}

    p = "custom_components.birdfy_connect.api.BirdfyApi"
    normal = AsyncMock(return_value=[])
    patches = api_patch([]) + [
        patch(f"{p}.async_get_devices", AsyncMock(return_value=[nest, empty])),
        patch(f"{p}.async_get_events", normal), patch(f"{p}._get", get)]
    for x in patches:
        x.start()
    try:
        entry = MockConfigEntry(domain=DOMAIN, unique_id="42", data={
            CONF_EMAIL: "a@b.hu", CONF_PASSWORD_HASH: "h", CONF_UDID: "u"})
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        coordinator = entry.runtime_data
        assert hass.states.get("sensor.nest_last_visitor").state == "Great Tit"
        assert hass.states.get("sensor.empty_last_visitor").state == "unknown"
        assert {c.args[0] for c in normal.await_args_list} == {"NEST2"}
        assert calls.count("moments/list") == 1  # one page per check
        state = coordinator.states["NEST1"]
        assert state.photo is not None

        # Photo and clips come from the recording itself.
        event = state.last_visit
        assert await coordinator.api.async_get_event_picture_urls("NEST1", event) == [
            f"{cdn}/a_1080_1920_0.jpg", f"{cdn}/a_1080_1920_1.jpg"]
        video = hass.states.get("sensor.nest_last_visitor").attributes["video"]
        assert (await media_source.async_resolve_media(hass, video, None)).url == f"{cdn}/a_1080_1920_0.mp4"

        # A new recording fires the visit event once; a signed link has no cover.
        moments.append(moment(0, "b", query="?sig=1"))
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        assert len(state.new_visits) == 1
        assert hass.states.get("event.nest_bird_visit").state not in ("unknown", "unavailable")
        assert state.last_visit.picture_count == 0
        assert calls.count("detail") == 3  # NEST1 once, the one without a story each time
        await coordinator.async_refresh()
        assert state.new_visits == []

        # Trouble with the stories does not take down the account.
        fail = True
        await coordinator.async_refresh()
        assert coordinator.last_update_success and len(state.recent_events) == 3
        fail = False
        diag = json.dumps(await async_get_config_entry_diagnostics(hass, entry))
        assert "cdn-nvs" not in diag and "cdn-nvs" not in caplog.text
        everything = str([s.attributes for s in hass.states.async_all() if s.domain != "camera"])
        assert "cdn-nvs" not in everything
    finally:
        for x in patches:
            x.stop()


async def test_long_story_lists_everything_and_survives_a_failing_page():
    from custom_components.birdfy_connect.api import BirdfyApi, BirdfyError

    api = BirdfyApi(AsyncMock(), "a@b.hu", "h", "u")
    pages = 30

    async def get(url, params=None):
        page = int(params.get("startKey", 0))
        if page == fail_at:
            raise BirdfyError("HTTP 500")
        return {"moments": [{"eventTime": 1797242600000 - (page * 50 + i) * 60000, "eventFileList": []}
                            for i in range(50)], "startKey": str(page + 1) if page + 1 < pages else None}

    api._get = get
    fail_at = None
    assert len(await api.async_get_story_moments("S", "7")) == 1500
    fail_at = 4
    assert len(await api.async_get_story_moments("S", "7")) == 200
    fail_at = 0
    with pytest.raises(BirdfyError):
        await api.async_get_story_moments("S", "7")


async def test_animal_event(hass):
    """A squirrel fires the animal event, never a bird visit (#72)."""
    def animal(alarm_id, ago):
        return BirdfyEvent.from_api({
            "type": 50, "alarmId": alarm_id, "alertTime": int((time.time() - ago) * 1000), "labelMask": 16,
            "aiRecognitionStatus": "auto_success", "description": json.dumps({"aiLabels": {
                "1": [{"name": "animal", "objects": [{"desc": "Squirrel", "confidence": 77, "track": "1"}]}]}})})

    events = [animal("old", 60), ev("e1", "Great Tit", 600)]
    entry = MockConfigEntry(domain=DOMAIN, unique_id="42", data={
        CONF_EMAIL: "a@b.hu", CONF_PASSWORD_HASH: "h", CONF_UDID: "android-x"})
    entry.add_to_hass(hass)
    patches = api_patch(events)
    for p in patches:
        p.start()
    try:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert hass.states.get("event.eteto_animal_visit").state == "unknown"
        assert hass.states.get("sensor.eteto_last_visitor").state == "Great Tit"

        events.insert(0, animal("new", 5))
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
        await hass.async_block_till_done()
        state = hass.states.get("event.eteto_animal_visit")
        assert state.state != "unknown"
        attributes = state.attributes
        assert (attributes["event_type"], attributes["animal"], attributes["animals"]) == (
            "animal_visit", "Squirrel", ["Squirrel"])
        assert attributes["confidence"] == 77 and attributes["event_id"] == "new"
        assert attributes["video_url"] == "/api/birdfy_connect/video/SN123/new"
        # Not a bird: no visit, no species, not in the history.
        assert hass.states.get("event.eteto_bird_visit").state == "unknown"
        assert hass.states.get("sensor.eteto_visits_today").state == "1"
        assert hass.states.get("sensor.eteto_last_visitor").state == "Great Tit"
        assert hass.states.get("sensor.eteto_total_visits").attributes["unidentified_visits"] == 0
    finally:
        for p in patches:
            p.stop()


async def test_nest_photo_of_each_camera_and_names(hass):
    nest = BirdfyDevice(serial="NEST1", name="Nest", raw={"productCode": "O05"})
    now = int(time.time() * 1000)

    async def get(self, url, params=None):
        if url.endswith("/detail"):
            return {"enabled": True, "storyId": 7}
        if url.endswith("/history/list"):
            return {"stories": []}
        return {"moments": [
            {"eventTime": now - 1000, "objects": [{"desc": "nest"}], "eventFileList": []},
            {"eventTime": now - 2000, "objects": [{"desc": "nest"}, {"desc": "Great Tit"}], "eventFileList": []}]}

    p = "custom_components.birdfy_connect.api.BirdfyApi"
    patches = api_patch([]) + [
        patch(f"{p}.async_get_devices", AsyncMock(return_value=[nest, DEVICE])), patch(f"{p}._get", get)]
    for x in patches:
        x.start()
    try:
        entry = MockConfigEntry(domain=DOMAIN, unique_id="42", data={
            CONF_EMAIL: "a@b.hu", CONF_PASSWORD_HASH: "h", CONF_UDID: "u"})
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        state = entry.runtime_data.states["NEST1"]
        # "nest" is no species, but the recording still counts as a visit.
        assert [v.species for v in state.recent_visits] == [[], ["Great Tit"]]
        assert "nest" not in hass.states.get("sensor.nest_visits_today").attributes["species"]
        for entity, expected in (("image.nest_last_visit_photo", b"JPEG-"), ("image.nest_last_visit_photo_outside", b"OUT-")):
            image = hass.data["entity_components"]["image"].get_entity(entity)
            assert await image.async_image() == expected + str(now - 1000).encode()
        assert hass.states.get("image.eteto_last_visit_photo_outside") is None  # a feeder
        cameras = hass.data["entity_components"]["camera"]
        assert (await cameras.get_entity("camera.nest_live_view").async_camera_image()).startswith(b"JPEG-")
        assert (await cameras.get_entity("camera.nest_live_view_second_lens").async_camera_image()).startswith(b"OUT-")
        assert (await cameras.get_entity("camera.eteto_live_view_second_lens").async_camera_image()) is None
    finally:
        for x in patches:
            x.stop()


@pytest.mark.parametrize("cursors", [True, False])
async def test_visits_pushed_out_by_motion_events_are_kept(hass, cursors):
    """A windy night fills the list of 100 events; the day's visits stay (#76)."""
    all_events = [ev(f"m{i}", None, 100 + i) for i in range(350)]
    all_events += [ev(f"v{i}", "Great Tit", 1000 + i) for i in range(7)]
    all_events += [ev(f"n{i}", None, 2000 + i) for i in range(40)]
    pages = 0

    async def page(serial, *, limit=100, cursor=None, start_ms=None, end_ms=None):
        nonlocal pages
        pages += 1
        events = [e for e in all_events if int(e.timestamp * 1000) <= end_ms][cursor or 0:]
        return events[:100], (cursor or 0) + 100 if cursors and len(events) > 100 else None

    p = "custom_components.birdfy_connect.api.BirdfyApi"
    patches = api_patch([]) + [
        patch(f"{p}.async_get_events", AsyncMock(side_effect=lambda *a, **k: all_events[:100])),
        patch(f"{p}.async_get_event_page", AsyncMock(side_effect=page)),
        patch("custom_components.birdfy_connect.history.VisitHistory.observe", autospec=True,
              side_effect=lambda history, serial, events: shown.extend(e.alarm_id for e in events))]
    shown = []
    for x in patches:
        x.start()
    try:
        entry = MockConfigEntry(domain=DOMAIN, unique_id="42", data={
            CONF_EMAIL: "a@b.hu", CONF_PASSWORD_HASH: "h", CONF_UDID: "u"})
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        coordinator = entry.runtime_data
        state = coordinator.states["SN123"]
        assert [v.alarm_id for v in state.recent_visits] == [f"v{i}" for i in range(7)]
        assert hass.states.get("sensor.eteto_last_visitor").state == "Great Tit"
        assert state.find_event("v3") and state.photo == b"JPEG-v0"
        assert pages <= 5
        assert {f"v{i}" for i in range(7)} <= set(shown)  # shown to the media archive too

        # A new visit, then another flood: both old and new stay, without more searching.
        searched = pages
        all_events.insert(0, ev("new", "Robin", 50))
        await coordinator.async_refresh()
        assert [v.alarm_id for v in state.new_visits] == ["new"]
        all_events[:0] = [ev(f"x{i}", None, i / 10) for i in range(120)]
        await coordinator.async_refresh()
        assert state.new_visits == []
        assert [v.alarm_id for v in state.recent_visits] == ["new", *(f"v{i}" for i in range(7))]
        assert state.last_visit.alarm_id == "new" and pages == searched
    finally:
        for x in patches:
            x.stop()


async def test_close_up_photo_of_a_dual_lens_feeder(hass):
    from custom_components.birdfy_connect.api import BirdfyError

    dual = BirdfyDevice(serial="DUAL", name="Pro", raw={"productCode": "O22"})
    single = BirdfyDevice(serial="ONE", name="One", raw={"productCode": "O32"})
    events = [ev("a", "Great Tit", 100)]
    second = AsyncMock(side_effect=lambda sn, e: f"CLOSE-{sn}-{e.alarm_id}".encode())
    p = "custom_components.birdfy_connect.api.BirdfyApi"
    patches = api_patch(events) + [
        patch(f"{p}.async_get_devices", AsyncMock(return_value=[dual, single])),
        patch(f"{p}.async_get_second_picture", second)]
    for x in patches:
        x.start()
    try:
        entry = MockConfigEntry(domain=DOMAIN, unique_id="42", data={
            CONF_EMAIL: "a@b.hu", CONF_PASSWORD_HASH: "h", CONF_UDID: "u"})
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        images = hass.data["entity_components"]["image"]
        close = images.get_entity("image.pro_last_visit_photo_close_up")
        assert await close.async_image() == b"CLOSE-DUAL-a"
        assert await images.get_entity("image.pro_last_visit_photo").async_image() == b"JPEG-a"
        assert hass.states.get("image.one_last_visit_photo_close_up") is None
        assert hass.states.get("image.pro_last_visit_photo_outside") is None
        assert {call.args[0] for call in second.call_args_list} == {"DUAL"}

        # A failure leaves the main photo alone and keeps the previous close-up.
        second.side_effect = BirdfyError("no")
        events.insert(0, ev("b", "Great Tit", 10))
        await entry.runtime_data.async_refresh()
        state = entry.runtime_data.states["DUAL"]
        assert (state.photo_event.alarm_id, state.second_photo_event.alarm_id) == ("b", "a")
        assert entry.runtime_data.last_update_success
    finally:
        for x in patches:
            x.stop()


async def test_agora_models_offer_no_live_view_in_the_own_player(hass):
    """Known to stream over Agora only: no player that can only fail (#84)."""
    metal = BirdfyDevice(serial="METAL", name="Metal", raw={"productCode": "Q78"})
    p = "custom_components.birdfy_connect.api.BirdfyApi"
    joined = {"app_id": "a", "channel": "c", "token": "t", "provider": "AGORA_WEBRTC"}
    agora = AsyncMock(return_value=joined)
    patches = api_patch([]) + [
        patch(f"{p}.async_get_devices", AsyncMock(return_value=[metal, DEVICE])),
        patch(f"{p}.async_live_agora", agora)]
    for x in patches:
        x.start()
    try:
        entry = MockConfigEntry(domain=DOMAIN, unique_id="42", data={
            CONF_EMAIL: "a@b.hu", CONF_PASSWORD_HASH: "h", CONF_UDID: "u"})
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        state = hass.states.get("camera.metal_live_view")
        assert (state.attributes["supported_features"], state.attributes["live_mode"]) == (0, "agora")
        assert hass.states.get("camera.eteto_live_view").attributes["supported_features"] == 2
        camera = hass.data["entity_components"]["camera"].get_entity("camera.metal_live_view")
        assert (await camera.async_live_session())["mode"] == "agora"  # the card plays it
        # Should Birdfy offer its relay one day, the own player is back.
        agora.return_value = None
        assert await camera.async_live_session() == {"mode": "relay"}
        state = hass.states.get("camera.metal_live_view")
        assert (state.attributes["supported_features"], state.attributes["live_mode"]) == (2, "relay")
    finally:
        for x in patches:
            x.stop()
