"""API client tests against a fake Birdfy server."""
from aiohttp import web
import json
import aiohttp
import pytest

from custom_components.birdfy_connect import api as api_mod
from custom_components.birdfy_connect.api import BirdfyApi, BirdfyAuthError, hash_password


async def test_event_history_page():
    from unittest.mock import AsyncMock

    api = BirdfyApi(AsyncMock(), "mock@example.com", "hash", "udid")
    api._get = AsyncMock(return_value={"data": {"events": [
        {"alarmId": "older", "alertTime": 1700000000000, "aiRecognitionStatus": "auto_success"},
    ], "startKey": {"page": 3}}})
    events, cursor = await api.async_get_event_page(
        "S1", cursor={"page": 2}, start_ms=1690000000000, end_ms=1701000000000
    )
    assert [event.alarm_id for event in events] == ["older"]
    assert cursor == {"page": 3}
    params = api._get.call_args.kwargs["params"]
    assert params["startKey"] == '{"page":2}'
    assert params["startTime"] == 1690000000000
    assert params["endTime"] == 1701000000000


@pytest.fixture
async def fake(socket_enabled, aiohttp_server, monkeypatch):
    state = {"logins": 0, "expire_once": True}

    async def login(request):
        body = await request.json()
        state["logins"] += 1
        if body["password"] != hash_password("ok"):
            return web.json_response({"ret": 1001, "msg": "bad"})
        return web.json_response({"ret": 0, "token": "TOK", "userID": 7, "region": "eu-central-1"})

    async def devices(request):
        assert request.headers["x-nvs-signature"]
        return web.json_response({"devices": [{"serialNumber": "S1", "deviceName": "Feeder"}]})

    async def events(request):
        if state["expire_once"]:
            state["expire_once"] = False
            return web.json_response({}, status=401)
        return web.json_response({"events": [
            {"alarmId": "a1", "alertTime": 1700000000000, "aiRecognitionStatus": "auto_success",
             "pic": "b:k/1.jpeg", "pictureList": "b:k/1.jpeg,b:k/2.jpeg", "type": 50,
             "description": '{"recordDir": "b:rec/", "aiLabels": {"1": [{"name": "bird", "objects": [{"desc": "Blue Tit", "track": "1"}]}]}}'},
            {"alarmId": "a2", "alertTime": 1700000100000, "aiRecognitionStatus": "auto_nobirds", "description": "bad json"},
        ]})

    async def download_link(request):
        body = await request.json()
        item = body["eventList"][0]
        assert item["serialnumber"] == "S1"
        if item["dataGroup"] == ["video"]:
            return web.json_response({"eventList": [{"alarmId": item["alarmId"],
                "videoFileList": ["https://blob/c_1536_1536_1.mp4?sig=y", "https://blob/c_2304_1296_0.mp4?sig=x"]}]})
        assert item["dataGroup"] == ["video", "pic"]
        assert item["pictureList"] == ["b:k/1.jpeg", "b:k/2.jpeg"]
        assert item["recordDir"] == "b:rec/"
        # Second lens first, then the main photo twice, then the event's 2nd photo.
        lens2 = str(request.url.with_path("/x/9.jpeg"))
        main = str(request.url.with_path("/k/1.jpeg"))
        return web.json_response({"eventList": [{"alarmId": item["alarmId"],
            "picList": [lens2, main + "?a=1", main + "?a=2", str(request.url.with_path("/k/2.jpeg"))]}]})

    async def img(request):
        return web.Response(body=b"JPEG")

    async def sts(request):
        assert request.query["groupId"] == "G1" and request.headers["x-nvs-signature"]
        state["sts"] = state.get("sts", 0) + 1
        state["key_type"] = request.query["type"]
        if state["key_type"] in state.get("no_keys", ()):
            return web.json_response({"ret": 1, "msg": "No Device Exist"}, status=400)
        return web.json_response({"accessKeyId": "AKID", "secretAccessKey": "SECRET",
                                  "sessionToken": "STOK", "expireTime": 3600})

    async def shadow(request):
        assert request.match_info["thing"] == "S1"
        if state.get("only_type", state["key_type"]) != state["key_type"]:
            return web.json_response({"message": "Forbidden"}, status=403)
        assert request.headers["Authorization"].startswith("AWS4-HMAC-SHA256 Credential=AKID/")
        assert "/eu-central-1/iotdata/aws4_request" in request.headers["Authorization"]
        assert request.headers["x-amz-security-token"] == "STOK"
        return web.json_response({"state": {"reported": {
            "connected": True,
            "battery": {"voltage": 40933, "capCur": 6410, "capMax": 7039, "charging": True,
                        "lowpower": False, "temperature": 10},
            "netStatus": {"wifiSsid": "x", "wifiSignalStrength": -67},
            "localKey": "must-not-leak",
        }}})

    async def publish(request):
        assert request.match_info["topic"] == "dc/S1/control"
        assert "%2F" in request.raw_path and request.query["qos"] == "0"
        assert request.headers["Authorization"].startswith("AWS4-HMAC-SHA256 Credential=AKID/")
        state.setdefault("published", []).append(await request.json())
        codes = state.get("publish_codes") or [200]
        return web.json_response({}, status=codes.pop(0))

    app = web.Application()
    app.router.add_post("/topics/{topic:.+}", publish)
    app.router.add_get("/v1/sts/client", sts)
    app.router.add_get("/things/{thing}/shadow", shadow)
    app.router.add_post("/login", login)
    app.router.add_get("/v1/devices/v3", devices)
    app.router.add_get("/devices/{sn}/events", events)
    app.router.add_post("/event/downloadLink", download_link)
    app.router.add_get("/k/1.jpeg", img)
    server = await aiohttp_server(app)
    base = str(server.make_url(""))
    monkeypatch.setattr(api_mod, "LOGIN_URL", base + "/login")
    monkeypatch.setattr(api_mod, "DEFAULT_LOCAL_ENDPOINT", base)
    monkeypatch.setattr(api_mod, "CENTRAL_API", base)
    monkeypatch.setattr(BirdfyApi, "api_base", property(lambda self: base))
    monkeypatch.setattr(api_mod, "IOT_SCHEME", "http")
    state["host"] = f"{server.host}:{server.port}"
    return state


async def test_flow(fake, aiohttp_client_session=None):
    import aiohttp
    async with aiohttp.ClientSession() as s:
        api = BirdfyApi(s, "A@B.hu", hash_password("ok"), "android-1")
        devs = await api.async_get_devices()
        assert devs[0].serial == "S1" and devs[0].name == "Feeder"
        evs = await api.async_get_events("S1", 10)
        assert [e.alarm_id for e in evs] == ["a2", "a1"]  # newest first
        assert not evs[0].is_bird and evs[0].species == []
        assert evs[1].is_bird and evs[1].primary_species == "Blue Tit" and evs[1].bird_count == 1
        assert evs[1].timestamp == 1700000000
        assert fake["logins"] == 2  # re-login after 401
        assert await api.async_get_event_picture("S1", evs[1]) == b"JPEG"
        links = await api.async_get_event_picture_urls("S1", evs[1])
        # main photo first and not repeated, then the event's own list, then lens 2
        assert [link.split("?")[0].rsplit("/", 1)[-1] for link in links] == ["1.jpeg", "2.jpeg", "9.jpeg"]
        assert evs[1].picture_count == 2
        assert (await api.async_get_event_picture_url("S1", evs[1], 2)).endswith("/x/9.jpeg")
        assert await api.async_get_event_picture_url("S1", evs[1], 5) is None
        # Birdfy lists lens 1 first; the main lens (_0) must come first.
        assert await api.async_get_event_video_url("S1", evs[1]) == "https://blob/c_2304_1296_0.mp4?sig=x"
        assert await api.async_get_event_video_urls("S1", evs[1]) == [
            "https://blob/c_2304_1296_0.mp4?sig=x", "https://blob/c_1536_1536_1.mp4?sig=y"]
        assert await api.async_get_event_video_url("S1", evs[1], 1) == "https://blob/c_1536_1536_1.mp4?sig=y"
        assert await api.async_get_event_video_url("S1", evs[1], 2) is None

        from custom_components.birdfy_connect.api import BirdfyDevice
        cam = BirdfyDevice.from_api({"serialNumber": "S1", "deviceName": "Feeder", "groupId": "G1",
                                     "iotEndpoint": fake["host"], "iotRegion": "eu-central-1",
                                     "onIot": True, "currentFirmware": "4937112357"})
        assert cam.has_status and cam.firmware == "4937112357"
        result = await api.async_get_status(cam)
        status = result.status
        assert status.battery == 91 and status.voltage == 4.09 and status.charging is True
        assert status.low_power is False and status.battery_temperature == 10
        assert status.wifi_signal == -67 and status.connected is True
        assert result.route == "aws_iot"
        assert [a.as_dict() for a in result.attempts] == [{
            "route": "aws_iot", "region": "eu-central-1", "result": "ok",
            "http_status": 200, "thing_name": "serialNumber"}]
        assert result.fields == [
            "connected", "battery.capCur", "battery.capMax", "battery.charging",
            "battery.lowpower", "battery.temperature", "battery.voltage",
            "netStatus.wifiSignalStrength"]
        assert "must-not-leak" not in str(result.fields)
        await api.async_get_status(cam)
        assert fake["sts"] == 1  # keys are reused until they near expiry

        bad = BirdfyApi(s, "a@b.hu", hash_password("nope"), "android-1")
        with pytest.raises(BirdfyAuthError):
            await bad.async_login()


def test_generic_bird_label_dropped_next_to_species():
    import json, time
    from custom_components.birdfy_connect.api import BirdfyEvent

    def make(*labels):
        frames = {str(i): [{"name": "bird", "objects": [{"desc": n, "confidence": 80, "track": str(i)}]}]
                  for i, n in enumerate(labels)}
        return BirdfyEvent.from_api({"type": 50, "alarmId": "x", "alertTime": int(time.time() * 1000),
                                     "description": json.dumps({"aiLabels": frames}),
                                     "aiRecognitionStatus": "auto_success"})

    assert make("Great Tit", "Bird", "Great Tit").species == ["Great Tit"]
    assert make("Bird", "Bird").species == ["Bird"]  # nothing better to show


def test_sigv4_matches_botocore():
    botocore = pytest.importorskip("botocore")
    from datetime import datetime, timezone
    from unittest.mock import patch as _patch
    from botocore.auth import SigV4Auth
    from botocore.awsrequest import AWSRequest
    from botocore.credentials import Credentials
    from custom_components.birdfy_connect.api import _sigv4_headers

    url = "https://abc-ats.iot.eu-central-1.amazonaws.com/things/9371/shadow"
    req = AWSRequest(method="GET", url=url)
    SigV4Auth(Credentials("AKID", "SECRET", "STOK"), "iotdata", "eu-central-1").add_auth(req)
    when = datetime.strptime(req.headers["X-Amz-Date"], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    mine = _sigv4_headers("GET", url, "eu-central-1", "AKID", "SECRET", "STOK", now=when)
    assert mine["Authorization"] == req.headers["Authorization"]


def test_swap_domain():
    from custom_components.birdfy_connect.api import _swap_domain
    assert _swap_domain("https://eu-central-1-api2.nvts.co/x?y=1") == "https://eu-central-1-api2.netvue.co/x?y=1"
    assert _swap_domain("https://api2.netvue.co/x") == "https://api2.netvue.co/x"
    assert _swap_domain("https://blob.core.windows.net/a") == "https://blob.core.windows.net/a"


async def test_domain_fallback():
    import aiohttp
    from contextlib import asynccontextmanager

    calls = []

    class Resp:
        status = 200
        async def json(self, content_type=None):
            return {"ret": 0, "token": "T", "userID": 1, "devices": []}

    class Session:
        def _do(self, url):
            calls.append(url)
            if ".nvts.co" in url:
                raise aiohttp.ServerDisconnectedError()
            return Resp()

        @asynccontextmanager
        async def post(self, url, **kw):
            yield self._do(url)

        @asynccontextmanager
        async def request(self, method, url, **kw):
            yield self._do(url)

    api = BirdfyApi(Session(), "a@b.hu", "h", "android-1")
    assert await api.async_get_devices() == []
    assert calls == [
        "https://localweb.nvts.co/v1/users/login/v2",
        "https://localweb.netvue.co/v1/users/login/v2",
        "https://localweb.nvts.co/v1/devices/v3",
        "https://localweb.netvue.co/v1/devices/v3",
    ]


class _Connecting:
    """A session that can't connect to some domains because of their certificate."""

    def __init__(self, blocked):
        self.blocked, self.calls = blocked, []

    def request(self, method, url, **kw):
        import ssl
        from contextlib import asynccontextmanager
        from types import SimpleNamespace

        import aiohttp

        @asynccontextmanager
        async def respond():
            self.calls.append(url)
            if any(domain in url for domain in self.blocked):
                reason = ssl.SSLCertVerificationError(1, "failed")
                reason.verify_message = "unable to get local issuer certificate"
                raise aiohttp.ClientConnectorCertificateError(
                    SimpleNamespace(host="x", port=443, ssl=True, is_ssl=True), reason)
            yield _Resp(200, {"provider": "NV_RELAY", "sessionKey": "k"})
        return respond()


def _signed_in(session):
    api = BirdfyApi(session, "a@b.hu", "h", "android-1")
    api._token, api._userid, api._region = "T", "1", "us-east-1"
    return api


async def test_live_view_uses_the_other_domain_when_netvue_is_blocked():
    session = _Connecting([".netvue.co"])
    api = _signed_in(session)
    assert await api.async_live_start("SECRET1", 0) == "k"
    assert session.calls == [
        "https://us-east-1-api2.netvue.co/devices/SECRET1/play",
        "https://us-east-1-api2.nvts.co/devices/SECRET1/play",
    ]


async def test_one_unreachable_host_does_not_move_the_other_requests():
    """centralapi has no netvue.co twin; a failure there must not affect live view (#65)."""
    from custom_components.birdfy_connect.api import CENTRAL_API, BirdfyError
    session = _Connecting(["centralapi.", ".netvue.co"])
    api = _signed_in(session)
    with pytest.raises(BirdfyError) as err:
        await api._get(f"{CENTRAL_API}/story/x")
    assert "centralapi.nvts.co" in str(err.value)
    assert session.calls == [f"{CENTRAL_API}/story/x"]
    session.calls.clear()
    assert await api.async_live_start("SECRET1", 0) == "k"
    assert session.calls[-1] == "https://us-east-1-api2.nvts.co/devices/SECRET1/play"


async def test_returns_to_the_usual_domain_once_it_works_again(caplog):
    session = _Connecting([".nvts.co"])
    api = _signed_in(session)
    url = "https://localweb.nvts.co/v1/devices/v3"
    await api._get(url)
    await api._get(url)
    assert session.calls[-1] == "https://localweb.netvue.co/v1/devices/v3"
    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1  # not one per request
    session.blocked = []
    session.calls.clear()
    await api._get(url)
    assert session.calls == [url]


async def test_connection_errors_name_the_host_and_reason_only():
    from custom_components.birdfy_connect.api import BirdfyError
    session = _Connecting([".netvue.co", ".nvts.co"])
    api = _signed_in(session)
    with pytest.raises(BirdfyError) as err:
        await api.async_live_start("SECRET1", 0)
    assert str(err.value) == (
        "Request failed: ClientConnectorCertificateError at us-east-1-api2.nvts.co "
        "(unable to get local issuer certificate)")
    assert len(session.calls) == 2


async def test_live_agora():
    from unittest.mock import AsyncMock, patch as _patch
    from custom_components.birdfy_connect.api import AGORA_APP_ID
    api = BirdfyApi.__new__(BirdfyApi)
    api._region = "us-east-1"
    agora = {"provider": "AGORA_WEBRTC", "callType": 0, "sensorId": 0,
             "param": [{"channel": "ch-1", "token": "tok-1", "type": 1}]}
    with _patch.object(BirdfyApi, "_request", AsyncMock(return_value=agora)) as req:
        assert await api.async_live_agora("AG1", 0) == {
            "app_id": AGORA_APP_ID, "channel": "ch-1", "token": "tok-1", "provider": "AGORA_WEBRTC"}
        body = req.call_args.kwargs["json_body"]
        assert body["provider"] == "AGORA_WEBRTC" and body["mediaBackendVersion"] == "fused-v1"
        assert req.call_args.args[1] == "https://us-east-1-api2.nvts.co/devices/AG1/play"
    with _patch.object(BirdfyApi, "_request", AsyncMock(return_value={"provider": "NV_RELAY", "sessionKey": "k"})):
        assert await api.async_live_agora("S1", 0) is None


class _Resp:
    def __init__(self, status, data):
        self.status, self._data = status, data

    async def json(self, content_type=None):
        return self._data

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


async def test_vicohome_status_and_ticket():
    from unittest.mock import AsyncMock, MagicMock, patch as _patch
    from custom_components.birdfy_connect.api import BirdfyDevice, BirdfyError

    dev = BirdfyDevice.from_api({"serialNumber": "S9", "productCode": "O01", "addxSn": "AX9",
                                 "iotEndpoint": "x.iot", "groupId": 1})
    assert dev.is_vicohome and dev.has_status and dev.is_dual_lens is False
    assert not BirdfyDevice.from_api({"serialNumber": "S1", "productCode": "N11"}).is_vicohome

    api = BirdfyApi.__new__(BirdfyApi)
    api._region, api._vico = "eu-central-1", None
    calls = []
    replies = [
        _Resp(200, {"result": -1}),  # first token rejected -> new token, retry
        _Resp(200, {"result": 0, "data": {"batteryLevel": 87, "signalStrength": -61, "online": 1}}),
        _Resp(200, {"result": 0, "data": {}}),  # wakeupDevice
        _Resp(200, {"result": 0, "data": {
            "signalServer": "wss://sig.smartvideogo.com", "iceServer": [{"url": "turn:t"}],
            "groupId": "g", "id": "v", "traceId": "tr", "time": 1, "sign": "sign=a&accessToken=b",
            "role": "viewer", "kissTarget": "v1", "secretStuff": "x"}}),
    ]

    def post(url, json, headers, **kw):
        calls.append((url, json, headers))
        return replies.pop(0)

    api._session = MagicMock(post=post)
    token = AsyncMock(return_value={"token": "T", "endpoint": "https://api-us.vicohome.io"})
    with _patch.object(BirdfyApi, "_get", token):
        result = await api.async_get_status(dev)
        status = result.status
        assert (status.battery, status.wifi_signal, status.connected) == (87, -61, True)
        assert result.route == "vicohome"
        assert result.fields == ["batteryLevel", "signalStrength", "online"]
        assert token.await_count == 2  # re-exchanged after the rejection
        url, body, headers = calls[-1]
        assert url == "https://api-us.vicohome.io/device/selectsingledevice"
        assert body["serialNumber"] == "AX9" and headers["Authorization"] == "Bearer T"
        with _patch("custom_components.birdfy_connect.api.asyncio.sleep", AsyncMock()):
            ticket = await api.async_vicohome_ticket(dev)
        assert calls[-2][0].endswith("/device/wakeupDevice")
        assert "supportUnlimitedWebsocket" not in calls[-1][1]
        assert "secretStuff" not in ticket and ticket["groupId"] == "g"
        assert token.await_count == 2  # cached token reused
        assert calls[-1][1]["verifyDormancyStatus"] is True

    api._vico = None
    with _patch.object(BirdfyApi, "_get", AsyncMock(return_value={"token": "T", "endpoint": "https://evil.example"})):
        with pytest.raises(BirdfyError):
            await api.async_get_status(BirdfyDevice.from_api(
                {"serialNumber": "S9", "productCode": "O01", "addxSn": "AX9"}))


def test_vicohome_detected_by_onaddx():
    from custom_components.birdfy_connect.api import BirdfyDevice

    l14 = BirdfyDevice.from_api({"serialNumber": "S2", "productCode": "L14", "addxSn": "AX2",
                                 "onAddx": True, "iotEndpoint": "x.iot", "groupId": 1})
    assert l14.is_vicohome and l14.has_status
    n11 = BirdfyDevice.from_api({"serialNumber": "S3", "productCode": "N11", "addxSn": "AX3",
                                 "onAddx": False, "iotEndpoint": "x.iot", "groupId": 1})
    assert not n11.is_vicohome
    no_sn = BirdfyDevice.from_api({"serialNumber": "S4", "productCode": "L14", "onAddx": True})
    assert not no_sn.is_vicohome


async def test_vicohome_status_falls_back_to_iot():
    from unittest.mock import AsyncMock, patch as _patch
    from custom_components.birdfy_connect.api import BirdfyDevice, BirdfyError, StatusRouteAttempt

    dev = BirdfyDevice.from_api({"serialNumber": "S2", "productCode": "L14", "addxSn": "AX2",
                                 "onAddx": True, "iotEndpoint": "x.iot", "groupId": 1})
    api = BirdfyApi.__new__(BirdfyApi)
    api._sts_types, api._userid = {}, None
    vico_err = BirdfyError("x", category="rejected", code=-2132, http_status=200)
    vico_err.status_route = "vicohome"
    vico_err.status_attempts = [StatusRouteAttempt(
        route="vicohome", region="eu-west-1", result="error",
        category="rejected", code=-2132, http_status=200)]
    with _patch.object(BirdfyApi, "_async_vicohome_status", AsyncMock(side_effect=vico_err)), \
         _patch.object(BirdfyApi, "_async_iot_credentials", AsyncMock(side_effect=BirdfyError("iot"))) as iot:
        with pytest.raises(BirdfyError, match="iot") as raised:
            await api.async_get_status(dev)
        assert iot.await_count == 1  # tried AWS IoT after VicoHome failed
        # Both routes are preserved, in order, without identifiers/endpoints.
        assert [(a.route, a.result) for a in raised.value.status_attempts] == [
            ("vicohome", "error"), ("aws_iot", "error")]
        assert "AX2" not in str([a.as_dict() for a in raised.value.status_attempts])
        assert "x.iot" not in str([a.as_dict() for a in raised.value.status_attempts])


async def test_vicohome_status_region_fallback():
    """Device registered in another region: login region rejects (-2132),
    device region answers; working region is remembered for the next poll."""
    from unittest.mock import AsyncMock, MagicMock, patch as _patch
    from custom_components.birdfy_connect.api import BirdfyDevice

    dev = BirdfyDevice.from_api({"serialNumber": "S16", "productCode": "M16",
                                 "addxSn": "AX16", "onAddx": True,
                                 "iotEndpoint": "x.iot", "iotRegion": "us-east-1",
                                 "groupId": 1})
    api = BirdfyApi.__new__(BirdfyApi)
    api._region, api._vico, api._vico_region_by_serial = "eu-west-1", {}, {}
    replies = [
        _Resp(200, {"result": -2132}),  # login region: device unknown there
        _Resp(200, {"result": -2132}),  # existing retry-on-rejection
        _Resp(200, {"result": 0, "data": {"batteryLevel": 68, "signalStrength": -55,
                                           "online": 1, "isCharging": 1}}),
        _Resp(200, {"result": 0, "data": {"batteryLevel": 67, "signalStrength": -55,
                                           "online": 1, "isCharging": 0}}),
    ]
    regions = []

    def post(url, json, headers, **kw):
        regions.append(headers["X-Nvs-A4x-Region"])
        return replies.pop(0)

    api._session = MagicMock(post=post)
    token = AsyncMock(return_value={"token": "T", "endpoint": "https://api-us.vicohome.io"})
    with _patch.object(BirdfyApi, "_get", token):
        result = await api.async_get_status(dev)
        status = result.status
        assert (status.battery, status.charging, status.connected) == (68, True, True)
        assert [a.as_dict() for a in result.attempts] == [
            {"route": "vicohome", "region": "eu-west-1", "result": "error",
             "category": "rejected", "code": -2132, "http_status": 200},
            {"route": "vicohome", "region": "us-east-1", "result": "ok", "code": 0},
        ]
        assert result.fields == ["batteryLevel", "isCharging", "signalStrength", "online"]
        assert regions[:2] == ["eu-west-1", "eu-west-1"]  # login region first
        assert regions[2] == "us-east-1"  # then the device's own region
        status = (await api.async_get_status(dev)).status
        assert status.charging is False  # integer isCharging mapped
        assert regions[3] == "us-east-1"  # remembered: straight to device region


ABILITY = '{"CN":1082148007,"CN2":1233259784,"VI":894976}'  # a real N11


def _camera(host="iot.example", **extra):
    return api_mod.BirdfyDevice.from_api({
        "serialNumber": "S1", "groupId": "G1", "iotEndpoint": host,
        "iotRegion": "eu-central-1", "onIot": True, "ability": ABILITY, **extra})


def test_siren_and_light_capabilities():
    cam = _camera()
    assert cam.has_siren and cam.has_light
    assert _camera(ability=ABILITY.replace('"', '\\"')).has_siren
    assert _camera(ability={"CN": 0, "CN2": 1 << 30}).has_siren
    assert not _camera(ability={"CN": 0, "CN2": 1 << 30}).has_light
    for bad in (None, "", "null", "junk", "[1]", '{"CN2":"x"}'):
        cam = _camera(ability=bad)
        assert not cam.has_siren and not cam.has_light
    # VicoHome cameras take their commands elsewhere.
    assert not _camera(addxSn="A1", onAddx=True).has_siren


async def test_commands(fake, caplog):
    caplog.set_level("DEBUG")
    async with aiohttp.ClientSession() as s:
        api = BirdfyApi(s, "a@b.hu", hash_password("ok"), "android-1")
        await api.async_login()
        cam = _camera(fake["host"])
        await api.async_set_siren(cam, True)
        await api.async_set_siren(cam, True, 5)
        await api.async_set_siren(cam, False)
        await api.async_set_light(cam, True)
        key = {"token": "must-not-leak"}
        assert [m["payload"] for m in fake["published"]] == [
            {**key, "buzzer_ring": {"on": True}},
            {**key, "buzzer_ring": {"on": True, "duration": 5000}},
            {**key, "buzzer_ring": {"on": False}},
            {**key, "light": True},
        ]
        assert {"clientId", "messageId", "replyTo", "version", "payload"} == set(fake["published"][0])

        # Revoked AWS keys are renewed once; a lasting refusal is an error.
        before = fake["sts"]
        fake["publish_codes"] = [403, 200]
        await api.async_set_light(cam, False)
        assert fake["sts"] == before + 1
        fake["publish_codes"] = [403, 403, 403]
        with pytest.raises(api_mod.BirdfyError, match="403"):
            await api.async_set_light(cam, False)
        with pytest.raises(api_mod.BirdfyError):
            await api.async_set_siren(_camera(fake["host"], addxSn="A1", onAddx=True), True)
        assert "must-not-leak" not in caplog.text


def test_sigv4_post_with_encoded_topic_matches_botocore():
    botocore = pytest.importorskip("botocore")
    from datetime import UTC, datetime
    from unittest.mock import patch
    from botocore.auth import SigV4Auth
    from botocore.awsrequest import AWSRequest
    from botocore.credentials import Credentials

    now = datetime(2026, 12, 22, 17, 0, 0, tzinfo=UTC)
    url = "https://abc-ats.iot.eu-central-1.amazonaws.com/topics/dc%2F9371%2Fcontrol?qos=0"
    req = AWSRequest("POST", url, data=b'{"a":1}')
    with patch("botocore.auth.get_current_datetime", return_value=now.replace(tzinfo=None), create=True), \
         patch("botocore.auth.datetime", create=True) as dt:
        dt.datetime.utcnow.return_value = now.replace(tzinfo=None)
        dt.datetime.now.return_value = now
        SigV4Auth(Credentials("AKID", "SECRET", "STOK"), "iotdata", "eu-central-1").add_auth(req)
    ours = api_mod._sigv4_headers("POST", url, "eu-central-1", "AKID", "SECRET", "STOK", now, b'{"a":1}')
    assert ours["Authorization"].split("Signature=")[1] == req.headers["Authorization"].split("Signature=")[1]


async def test_shared_account_uses_the_other_kind_of_keys(fake):
    async with aiohttp.ClientSession() as s:
        # Refused with the owner's keys: the shared ones are tried and remembered.
        api = BirdfyApi(s, "a@b.hu", hash_password("ok"), "android-1")
        await api.async_login()
        fake["only_type"] = "2"
        cam = _camera(fake["host"])
        result = await api.async_get_status(cam)
        assert result.status.battery is not None
        assert [(a.http_status, a.key_type) for a in result.attempts] == [(403, None), (200, "shared")]
        assert [a.key_type for a in (await api.async_get_status(cam)).attempts] == ["shared"]
        fake["publish_codes"] = [200]
        await api.async_set_light(cam, True)
        assert fake["key_type"] == "2"

        # Known to belong to someone else: no need to try the owner's keys first.
        api = BirdfyApi(s, "a@b.hu", hash_password("ok"), "android-1")
        await api.async_login()
        result = await api.async_get_status(_camera(fake["host"], ownerID="someone-else"))
        assert len(result.attempts) == 1

        # Refused both ways: the first refusal is reported, with both attempts.
        fake["only_type"] = "none"
        with pytest.raises(api_mod.BirdfyError, match="403") as err:
            await api.async_get_status(cam)
        assert [a.key_type for a in err.value.status_attempts] == ["shared", None]


def test_error_reason_hides_ids():
    msg = ('Post "https://afnmeajrvu9n4.iot.us-west-2.amazonaws.com/topics/ds%2F9371234567890%2Fplay?qos=0": '
           "tls: failed to verify certificate: x509: certificate signed by unknown authority")
    reason = api_mod._reason({"ret": 9, "msg": msg})
    assert "certificate signed by unknown authority" in reason and "9371234567890" not in reason
    hidden = api_mod._reason({"message": "user own@x.hu token " + "aB3" * 20 + " device 12345678"})
    assert "own@" not in hidden and "aB3aB3" not in hidden and "12345678" not in hidden
    for empty in (None, [], {}, {"msg": ""}, {"msg": 5}):
        assert api_mod._reason(empty) == ""


async def test_owner_refused_and_no_shared_keys(fake):
    """As in #51: AWS refuses the owner, and there are no keys of the other kind."""
    async with aiohttp.ClientSession() as s:
        api = BirdfyApi(s, "a@b.hu", hash_password("ok"), "android-1")
        await api.async_login()
        fake["only_type"], fake["no_keys"] = "none", ("2",)
        with pytest.raises(api_mod.BirdfyError, match="HTTP 403 from AWS IoT") as err:
            await api.async_get_status(_camera(fake["host"]))
        owner, shared = [a.as_dict() for a in err.value.status_attempts]
        assert owner["category"] == "http_error" and owner["http_status"] == 403
        assert shared["category"] == "credentials" and shared["http_status"] == 400
        assert shared["detail"] == "HTTP 400 from Birdfy API: No Device Exist"


def test_iot_address_follows_the_camera_region():
    host = "abc-ats.iot.{}.amazonaws.com"
    # As in #51: the address and iotRegion disagree; iotRegion is right.
    cam = _camera(host.format("us-west-1"), iotRegion="us-west-2", region="us-west-1")
    assert (cam.iot_endpoint, cam.iot_region) == (host.format("us-west-2"), "us-west-2")
    cam = _camera(host.format("eu-central-1"))
    assert (cam.iot_endpoint, cam.iot_region) == (host.format("eu-central-1"), "eu-central-1")
    # Without iotRegion, the address tells the region to sign for.
    cam = _camera(host.format("us-west-2"), iotRegion=None, region="us-west-1")
    assert (cam.iot_endpoint, cam.iot_region) == (host.format("us-west-2"), "us-west-2")
    assert _camera("127.0.0.1:8080", iotRegion="us-west-2").iot_endpoint == "127.0.0.1:8080"
    assert _camera(None).iot_endpoint is None


def test_shadow_report_time():
    from datetime import UTC, datetime

    from custom_components.birdfy_connect.api import BirdfyStatus

    shadow = {
        "state": {"reported": {"battery": {"capCur": 80, "capMax": 100}}},
        "metadata": {"reported": {
            "battery": {"capCur": {"timestamp": 1798300000}, "capMax": {"timestamp": 1798200000}},
            "netStatus": {"wifiSignalStrength": {"timestamp": 1798300060}},
            "connected": {"timestamp": 1798399999},  # can be written by the cloud
        }},
    }
    assert BirdfyStatus.from_shadow(shadow).reported_at == datetime.fromtimestamp(1798300060, UTC)
    for metadata in (None, [], {}, {"reported": []}, {"reported": {"battery": {"capCur": {"timestamp": "x"}}}},
                     {"reported": {"battery": {"timestamp": 1e30}}}):
        assert BirdfyStatus.from_shadow({**shadow, "metadata": metadata}).reported_at is None


def _seen(status="auto_success", mask=None, candidates=None, **groups):
    """An event with objects per label group, as Birdfy sends them (#72)."""
    import json

    from custom_components.birdfy_connect.api import BirdfyEvent

    frame = [{"name": name, "objects": [{"desc": d, "confidence": 70, "track": str(i)} for i, d in enumerate(labels)]}
             for name, labels in groups.items()]
    data = {"alarmId": "a", "alertTime": 1700000000000, "aiRecognitionStatus": status,
            "description": json.dumps({"aiLabels": {"1": frame}} if frame else {})}
    if mask is not None:
        data["labelMask"] = mask
    if candidates:
        data["candidates"] = {"1": candidates}
    return BirdfyEvent.from_api(data)


def test_animals_are_not_birds():
    squirrel = _seen(mask=16, animal=["Animal", "Squirrel"])
    assert (squirrel.is_bird, squirrel.is_animal, squirrel.animals) == (False, True, ["Squirrel"])
    assert (squirrel.species, squirrel.bird_count, squirrel.confidence) == ([], 0, 70)
    # Not told apart: Birdfy's own "Animal" stays, a guess is a candidate.
    unsure = _seen(mask=16, candidates=["Squirrel"], animal=["Animal"])
    assert (unsure.is_bird, unsure.animals, unsure.candidates) == (False, ["Animal"], ["Squirrel"])
    # The mask or the labels alone are enough.
    for event in (_seen(mask=16), _seen(animal=["Dog"])):
        assert (event.is_bird, event.is_animal) == (False, True)
    # Both at once: a visit and an animal.
    both = _seen(mask=48, bird=["Great Tit"], animal=["Squirrel"])
    assert (both.is_bird, both.is_animal, both.species, both.animals) == (True, True, ["Great Tit"], ["Squirrel"])
    assert both.bird_count == 1
    # Birds as before: unidentified ones, and models without a mask.
    for event in (_seen(mask=32), _seen(status="auto_failed", mask=32), _seen(), _seen(bird=["Bird"])):
        assert (event.is_bird, event.is_animal) == (True, False)
    nothing = _seen(status="auto_nobirds")
    assert (nothing.is_bird, nothing.is_animal) == (False, False)


class _Expiring:
    """A session whose first token expires; `accepts` says which tokens still work."""

    def __init__(self, accepts, status=403, message="ERR_USER_TOKEN_EXPIRE"):
        self.accepts, self.status, self.message = accepts, status, message
        self.logins = 0
        self.requests = 0

    def _answer(self, status, body):
        from unittest.mock import AsyncMock, MagicMock

        response = MagicMock(status=status, json=AsyncMock(return_value=body))
        return MagicMock(__aenter__=AsyncMock(return_value=response), __aexit__=AsyncMock(return_value=False))

    def post(self, url, **kwargs):
        self.logins += 1
        return self._answer(200, {"ret": 0, "token": f"t{self.logins}", "userID": 1})

    def request(self, method, url, **kwargs):
        self.requests += 1
        if self.logins in self.accepts:
            return self._answer(200, {"fine": True})
        return self._answer(self.status, {"msg": self.message})


def _api_with(session):
    from custom_components.birdfy_connect.api import BirdfyApi

    return BirdfyApi(session, "a@b.hu", "h", "u")


async def test_expired_session_with_403_logs_in_again():
    session = _Expiring(accepts={2})
    assert await _api_with(session)._get("https://localweb.nvts.co/v1/x") == {"fine": True}
    assert (session.logins, session.requests) == (2, 2)


async def test_session_that_stays_expired_does_not_log_in_every_time(monkeypatch):
    from custom_components.birdfy_connect import api as module
    from custom_components.birdfy_connect.api import BirdfyAuthError, BirdfyError

    clock = [1000.0]
    monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])
    session = _Expiring(accepts=set())
    api = _api_with(session)
    for _ in range(5):
        with pytest.raises(BirdfyError) as err:
            await api._get("https://localweb.nvts.co/v1/x")
        assert not isinstance(err.value, BirdfyAuthError)  # the password is not asked again
        clock[0] += 60
    assert session.logins == 2
    clock[0] += 600
    session.accepts = {3}
    assert await api._get("https://localweb.nvts.co/v1/x") == {"fine": True}


async def test_other_403_does_not_log_in():
    from custom_components.birdfy_connect.api import BirdfyError

    session = _Expiring(accepts=set(), message="ERR_NO_PERMISSION")
    with pytest.raises(BirdfyError):
        await _api_with(session)._get("https://localweb.nvts.co/v1/x")
    assert session.logins == 1


def test_nest_models():
    from custom_components.birdfy_connect.api import BirdfyDevice

    for code in ("N01", "O05"):
        nest = BirdfyDevice(serial="S", name="Nest", raw={"productCode": code})
        assert nest.is_nest and nest.is_dual_lens
    assert not BirdfyDevice(serial="S", name="Feeder", raw={"productCode": "N11"}).is_nest


class _Stories:
    """Two stories of a nest box: 120 recordings now, 3 from last year."""

    def __init__(self):
        from custom_components.birdfy_connect.api import BirdfyApi

        self.calls = []
        self.api = BirdfyApi(None, "a@b.hu", "h", "u")
        self.api._get = self._get
        moments = {"2": [1_700_000_000_000 - i * 1000 for i in range(120)], "1": [1_600_000_000_000 - i * 1000 for i in range(3)]}
        self.moments = {k: [{"eventTime": t, "objects": [{"desc": "Great Tit"}], "eventFileList": []} for t in v]
                        for k, v in moments.items()}

    async def _get(self, url, params=None):
        path = url.split("/story/")[1]
        self.calls.append(path)
        if path == "detail":
            return {"storyId": 2, "storyStartTime": 1_690_000_000_000}
        if path == "history/list":
            return {"stories": [{"storyId": 1, "storyStartTime": 1_590_000_000_000}]}
        rows, start = self.moments[params["storyId"]], int(params.get("startKey", 0))
        following = start + params["limit"]
        return {"moments": rows[start:following], "startKey": following if following < len(rows) else None}


async def test_story_pages_go_through_every_story():
    nest = _Stories()
    seen, cursor, rounds = [], None, 0
    while True:
        events, cursor = await nest.api.async_get_story_page("N", cursor=cursor)
        json.dumps(cursor)  # stored with the history
        seen += [event.alarm_id for event in events]
        rounds += 1
        if not cursor:
            break
    assert len(seen) == len(set(seen)) == 123 and rounds == 4
    assert nest.calls.count("detail") == 1
    # An earlier moment is found by its time, also in the older story.
    events, _ = await nest.api.async_get_story_page("N", start_ms=1_599_999_999_000, end_ms=1_599_999_999_500)
    assert events[0].alarm_id == "1599999999000"
    assert await nest.api.async_get_story_page("N", end_ms=1) == ([], None)


async def test_nest_import_reads_the_stories(hass):
    from custom_components.birdfy_connect.history import VisitHistory

    nest = _Stories()
    latest = (await nest.api.async_get_story_page("N"))[0]
    # As 0.19.1 left it: "import everything" done, but only the latest recordings.
    history = VisitHistory(hass, "x", -1)
    now = 1_700_000_000
    history._data["cameras"]["N"] = {
        "recording_since": "2023-11-14T22:12:00+00:00", "last_sync": "2023-11-14T22:13:00+00:00", "days": -1,
        "events": {e.alarm_id: {"timestamp": e.timestamp, "species": e.species} for e in latest}}
    assert history.total("N") == 50 and now
    for _ in range(4):
        await history.async_update(nest.api, "N", latest, True)
    assert history.total("N") == 123
    assert history.corrections("N")[0]["amount"] > 0  # long-term statistics are put right too
    calls = len(nest.calls)
    await history.async_update(nest.api, "N", latest, True)
    assert len(nest.calls) == calls  # once


def test_two_names_for_one_bird():
    from custom_components.birdfy_connect import species

    species.load_language("de")
    species.load_art()
    for name, german in (("Eurasian Blackbird/Common Blackbird", "Amsel"), ("Western Jackdaw/Eurasian Jackdaw", "Dohle"),
                         ("Eurasian Blackbird/Common Blackbird (male)", "Amsel (Männchen)")):
        assert species.translate(name, "de") == german
        assert species.art_name(name.split(" (")[0])
    assert species.translate("Eurasian Blackbird/Common Blackbird", "hu") == "Fekete rigó"
    assert species.same_species("Eurasian Blackbird/Common Blackbird", "Common Blackbird")


async def test_photo_of_the_second_lens():
    from custom_components.birdfy_connect.api import BirdfyApi, BirdfyEvent, stream_number

    api = BirdfyApi(None, "a@b.hu", "h", "u")
    wide, close = "https://x/nvc_1_2_2304_1296_0.jpeg?s=1", "https://x/nvc_1_2_1536_1536_1.jpeg?s=1"
    assert (stream_number(wide), stream_number(close), stream_number("https://x/a.jpeg")) == (0, 1, 99)
    links = [wide, close]

    async def request(method, url, **kwargs):
        return {"eventList": [{"alarmId": "a", "picList": links}]}

    async def download(url):
        return url.encode()

    api._request, api._async_download_photo = request, download
    event = BirdfyEvent.from_api({"alarmId": "a", "alertTime": 1700000000000, "pic": "b:nvc_1_2_2304_1296_0.jpeg"})
    assert await api.async_get_event_picture("S", event) == wide.encode()
    assert await api.async_get_second_picture("S", event) == close.encode()
    links.remove(close)
    assert await api.async_get_second_picture("S", event) is None
