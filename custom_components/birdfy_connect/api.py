"""Minimal client for the Birdfy (Netvue) cloud API.

Implemented: login, the device list, the event list, the event photo and
video links, the camera status (battery, Wi-Fi) from its AWS IoT shadow, and
live view through the Birdfy relay.

Security notes:
- The plain password is never stored. The Birdfy login only needs the MD5 hash
  of the password, so that hash is what the config entry keeps.
- Tokens, signatures and presigned URLs are never written to the log.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import asyncio
import hashlib
import hmac
import json
import re
import logging
import time
import uuid
from typing import Any

from datetime import UTC, datetime
from urllib.parse import quote, urlsplit, urlunsplit

import aiohttp
from yarl import URL

_LOGGER = logging.getLogger(__name__)
BIRD_LABEL_MASK = 32  # labelMask bit for a bird detection
LOGIN_RETRY_SECONDS = 600  # between logins for a session Birdfy keeps calling expired
ANIMAL_LABEL_MASK = 16  # labelMask bit for another animal

UCID = "b3cf543b57"
USER_AGENT = "Birdfy/1.19.2 (build 123960) NetvueSDK/1.6.1 Android/12"
LOGIN_URL = "https://localweb.nvts.co/v1/users/login/v2"
DEFAULT_LOCAL_ENDPOINT = "https://localweb.nvts.co"
DEFAULT_REGION = "eu-central-1"
CENTRAL_API = "https://centralapi.nvts.co"
PLAY_API = "https://api2.netvue.co"
MEDIA_BACKEND = "fused-v1"

# Recordings of a nest box story are listed in pages, up to this many.
STORY_PAGE_SIZE = 50
STORY_MAX_PAGES = 60
# The current story of a nest box rarely changes; look it up this often.
STORY_REFRESH_SECONDS = 3600

REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=30)

# Agora App ID of the Birdfy web app (my.birdfy.com), published in its public
# config. Cameras that the cloud doesn't route through the Birdfy relay (e.g.
# the original Feeder) stream over Agora; the browser joins with this App ID
# and the channel/token from the /play response, like the Birdfy web app.
AGORA_APP_ID = "aa47eb1d445748b8b3cea9f0b2f54b30"
AGORA_PROVIDERS = frozenset({"AGORA_WEBRTC", "AGORA_RTSA", "AGORA_RTC"})

# Product codes (device list "productCode") by number of lenses. Unknown codes
# get the second-lens live view too, but disabled by default.
DUAL_LENS_PRODUCTS = frozenset({"N11", "O22", "N01", "O05"})  # Birdfy Feeder 2 Pro (both), Nest, Nest Duo
SINGLE_LENS_PRODUCTS = frozenset({"O32", "O01"})  # Birdfy Feeder (original), Bamboo Mini
# Birdfy streams these over Agora only, also when asked for its relay: the live card
# plays them, Home Assistant's own player can't (#3, #84).
AGORA_PRODUCTS = frozenset({"O32", "Q78"})  # Birdfy Feeder (original), Feeder Metal 2 4K
# Nest boxes record "Stories" (a nesting season) instead of bird visits.
NEST_PRODUCTS = frozenset({"N01", "O05"})  # Birdfy Nest, Nest Duo
# Product codes whose status and live view run on the VicoHome (Addx) cloud
# instead of AWS IoT and the Birdfy relay/Agora. Other models are detected by
# the device's "onAddx" flag (e.g. the Birdfy Feeder L14).
VICOHOME_PRODUCTS = frozenset({"O01"})  # Birdfy Feeder Bamboo Mini

# Birdfy serves the same API under two domains. The integration uses nvts.co
# (like the Birdfy apps); a request that can't reach its host goes to the same
# host on the other domain, that one request only.
PRIMARY_DOMAIN = ".nvts.co"
FALLBACK_DOMAIN = ".netvue.co"
# Hosts that exist on nvts.co only.
HOSTS_WITHOUT_TWIN = frozenset({"centralapi.nvts.co"})

# The AWS IoT shadow (camera status) is read with short-lived STS keys.
IOT_SERVICE = "iotdata"
IOT_SCHEME = "https"
STS_REFRESH_MARGIN = 300  # seconds before expiry

# VicoHome (Addx) cloud, used by some Birdfy cameras (Bamboo Mini). The Birdfy
# session is exchanged for a VicoHome token, like the Birdfy web app does.
VICOHOME_HOST_SUFFIX = ".vicohome.io"
VICOHOME_TOKEN_LIFETIME = 1800  # seconds to reuse an exchanged token
VICOHOME_WAKE_DELAY = 1.2  # seconds to let a camera wake up before the ticket
VICOHOME_APP = {
    "bundle": "com.netviewtech.mynetvue",
    "channelId": 1000,
    "appBuild": "online-build",
    "appName": "Netvue",
    "appType": "iOS",
    "countryId": "",
    "tenantId": "netvue",
    "version": 99999,
}
# Fields of a VicoHome WebRTC ticket the live card needs.
VICOHOME_TICKET_FIELDS = (
    "signalServer",
    "iceServer",
    "groupId",
    "id",
    "traceId",
    "time",
    "sign",
    "role",
    "kissTarget",
    "signalPingInterval",
)


# The region in an AWS IoT address: <prefix>-ats.iot.<region>.amazonaws.com
_IOT_HOST_RE = re.compile(r"(\.iot\.)([a-z0-9-]+)(\.amazonaws\.com)")

# Kinds of AWS keys: for the camera's owner and for an account it is shared with.
STS_OWNER = 1
STS_SHARED = 2

# Capability bits the Birdfy app reads from the device's "ability" masks.
ABILITY_CN_LIGHT = 1 << 10
ABILITY_CN2_SIREN = 1 << 30


def _reason(data: Any) -> str:
    """Birdfy's own explanation of an error, without IDs, links' keys or emails."""
    text = (data.get("msg") or data.get("message")) if isinstance(data, dict) else None
    if not isinstance(text, str) or not text.strip():
        return ""
    text = re.sub(r"[^\s@\"]+@[^\s@\"]+", "<email>", text)
    text = re.sub(r"[A-Za-z0-9_+=-]{24,}", "<id>", text)
    text = re.sub(r"(?<=%2F)\w+(?=%2F)", "<id>", text)
    text = re.sub(r"\d{6,}", "<id>", text)
    return f": {' '.join(text.split())[:240]}"


def _session_expired(data: Any) -> bool:
    """Whether an error response says that the login token has expired."""
    text = (data.get("msg") or data.get("message")) if isinstance(data, dict) else None
    return isinstance(text, str) and "TOKEN_EXPIRE" in text.upper()


def _swap_domain(url: str, source: str = PRIMARY_DOMAIN, target: str = FALLBACK_DOMAIN) -> str:
    """Return the twin of a URL on the other domain (URLs elsewhere unchanged)."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    if not host.endswith(source):
        return url
    new_host = host[: -len(source)] + target
    netloc = parts.netloc.replace(host, new_host, 1)
    return urlunsplit(parts._replace(netloc=netloc))


def _failure(err: Exception, url: str) -> str:
    """What went wrong and at which host; never the path, which can hold a serial number."""
    text = f"{type(err).__name__} at {urlsplit(url).hostname}"
    if isinstance(err, aiohttp.ClientConnectorCertificateError):
        cause = err.certificate_error
        text += f" ({getattr(cause, 'verify_message', '') or type(cause).__name__})"
    return text


def _is_unreachable(err: Exception) -> bool:
    """DNS or connection failure (not an HTTP error from a reachable host)."""
    return isinstance(err, (aiohttp.ClientConnectorError, aiohttp.ServerDisconnectedError))


def _sigv4_headers(
    method: str,
    url: str,
    region: str,
    access_key: str,
    secret_key: str,
    session_token: str,
    now: datetime | None = None,
    body: bytes = b"",
) -> dict[str, str]:
    """AWS Signature V4 headers for a request to AWS IoT data."""
    parts = urlsplit(url)
    host = parts.netloc
    now = now or datetime.now(UTC)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    day = now.strftime("%Y%m%d")
    canonical_headers = (
        f"host:{host}\nx-amz-date:{amz_date}\nx-amz-security-token:{session_token}\n"
    )
    signed_headers = "host;x-amz-date;x-amz-security-token"
    canonical = "\n".join(
        [
            method,
            # Every AWS service except S3 signs the path encoded once more.
            quote(parts.path or "/", safe="/-_.~"),
            parts.query,
            canonical_headers,
            signed_headers,
            hashlib.sha256(body).hexdigest(),
        ]
    )
    scope = f"{day}/{region}/{IOT_SERVICE}/aws4_request"
    to_sign = "\n".join(
        ["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode()).hexdigest()]
    )
    key = ("AWS4" + secret_key).encode()
    for msg in (day, region, IOT_SERVICE, "aws4_request"):
        key = hmac.new(key, msg.encode(), hashlib.sha256).digest()
    signature = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
    return {
        "x-amz-date": amz_date,
        "x-amz-security-token": session_token,
        "Authorization": (
            f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        ),
    }


class BirdfyError(Exception):
    """Generic Birdfy API error.

    The optional metadata is deliberately limited to categories and codes so
    it can be shown in diagnostics without exposing identifiers or endpoints.
    """

    def __init__(
        self,
        message: str = "",
        *,
        category: str | None = None,
        code: int | str | None = None,
        http_status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.category = category
        self.code = code
        self.http_status = http_status
        self.status_route: str | None = None
        self.status_attempts: list[StatusRouteAttempt] = []


class BirdfyAuthError(BirdfyError):
    """Login failed or the session was rejected."""

class BirdfyLiveError(BirdfyError):
    """Live view could not be started."""


class BirdfyLiveUnsupported(BirdfyLiveError):
    """The cloud offers live view only over a provider we can't play (Agora)."""


def hash_password(password: str) -> str:
    """Return the password hash the Birdfy login expects (MD5 hex)."""
    return hashlib.md5(password.encode()).hexdigest()  # noqa: S324 - required by the Birdfy API


def _hmac_hex(key: bytes, msg: str) -> str:
    return hmac.new(key, msg.encode(), hashlib.sha256).hexdigest()


def _signature(token: str, udid: str, userid: str, ts: str) -> str:
    """Chained HMAC-SHA256 signature used in the x-nvs-* headers."""
    key = "nvs1" + token
    for msg in (UCID, udid, userid, ts):
        key = _hmac_hex(key.encode(), msg)
    return _hmac_hex(key.encode(), "nvs1_request")


def _file_name(value: str) -> str:
    """The file name of a photo key or link ("nvs-pic:o/abc_0.jpeg" -> "abc_0.jpeg")."""
    return value.split("?", 1)[0].rsplit("/", 1)[-1].rsplit(":", 1)[-1]


def _own_photos_first(urls: list[str], event: BirdfyEvent) -> tuple[list[str], int]:
    """Order links: the event's main photo, its own photo list, then the rest.

    Asked for like the web app, Birdfy also returns the second lens's photos
    and not always in the same order, so the main photo is found by name.
    """
    order = [event.raw.get("pic") or "", *event.pictures]
    names = [_file_name(k) for k in order if isinstance(k, str) and k]
    rank = {name: index for index, name in reversed(list(enumerate(names)))}
    keyed = [(rank.get(_file_name(url), len(names)), position, url) for position, url in enumerate(urls)]
    matched = sum(1 for r, _, _ in keyed if r < len(names))
    return [url for _, _, url in sorted(keyed)], matched


_STREAM_RE = re.compile(r"_(\d{1,2})\.(?:mp4|jpe?g)$", re.IGNORECASE)


def stream_number(url: str) -> int:
    """The lens number at the end of a clip's or photo's file name (unknown sorts last)."""
    match = _STREAM_RE.search(url.split("?", 1)[0])
    return int(match.group(1)) if match else 99


def _layout(value: Any) -> Any:
    """The layout of a response part (keys, list lengths, types), never its values."""
    if isinstance(value, dict):
        return {k: _layout(v) for k, v in value.items()}
    if isinstance(value, list):
        return f"list[{len(value)}]"
    return type(value).__name__


def _unwrap(data: Any) -> Any:
    """Some endpoints wrap the payload in a ``data`` object."""
    if isinstance(data, dict) and isinstance(data.get("data"), dict):
        inner = dict(data["data"])
        inner.setdefault("ret", data.get("ret"))
        return inner
    return data


@dataclass
class BirdfyDevice:
    """A Birdfy camera on the account."""

    serial: str
    name: str
    model: str | None = None
    firmware: str | None = None
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def group_id(self) -> str | None:
        value = self.raw.get("groupId")
        return str(value) if value not in (None, "") else None

    @property
    def iot_endpoint(self) -> str | None:
        """The camera's AWS IoT host, in the region the camera is really in.

        Birdfy sometimes lists an address in another region than iotRegion
        (#51); AWS refuses such requests, and iotRegion is the right one.
        """
        value = self.raw.get("iotEndpoint")
        if not value:
            return None
        host = str(value)
        region = self.raw.get("iotRegion")
        if isinstance(region, str) and re.fullmatch(r"[a-z0-9-]+", region):
            host = _IOT_HOST_RE.sub(rf"\g<1>{region}\g<3>", host)
        return host

    @property
    def iot_region(self) -> str:
        region = self.raw.get("iotRegion")
        if region:
            return str(region)
        match = _IOT_HOST_RE.search(str(self.raw.get("iotEndpoint") or ""))
        return match[2] if match else str(self.raw.get("region") or DEFAULT_REGION)

    @property
    def device_region(self) -> str | None:
        """Region the device itself is registered in, if the API reports one."""
        value = self.raw.get("iotRegion") or self.raw.get("region")
        return str(value) if value else None

    @property
    def product_code(self) -> str | None:
        value = self.raw.get("productCode")
        return str(value) if value else None

    @property
    def is_dual_lens(self) -> bool | None:
        """True for known dual-lens models, False for known single-lens, None if unknown."""
        code = self.product_code
        if code in DUAL_LENS_PRODUCTS:
            return True
        if code in SINGLE_LENS_PRODUCTS:
            return False
        return None

    @property
    def is_nest(self) -> bool:
        """True for nest boxes, whose recordings are Stories instead of visits."""
        return self.product_code in NEST_PRODUCTS

    @property
    def vicohome_serial(self) -> str | None:
        """The camera's VicoHome (Addx) serial number, if it has one."""
        value = self.raw.get("addxSn")
        return str(value) if isinstance(value, (str, int)) and str(value) else None

    @property
    def is_agora(self) -> bool:
        """True for models known to stream over Agora only."""
        return not self.is_vicohome and self.product_code in AGORA_PRODUCTS

    @property
    def is_vicohome(self) -> bool:
        """True for cameras on the VicoHome (Addx) cloud, like the Bamboo Mini."""
        if self.vicohome_serial is None:
            return False
        return (
            self.raw.get("onAddx") is True
            or self.product_code in VICOHOME_PRODUCTS
            or not self.iot_endpoint
        )

    def _ability(self, group: str) -> int:
        """One of the camera's capability bit masks (CN, CN2 or VI), 0 if unknown."""
        ability = self.raw.get("ability")
        if isinstance(ability, str):
            try:
                ability = json.loads(ability.replace('\\"', '"'))
            except ValueError:
                return 0
        value = ability.get(group) if isinstance(ability, dict) else None
        return value if isinstance(value, int) and not isinstance(value, bool) else 0

    @property
    def can_control(self) -> bool:
        """True when the camera takes commands through AWS IoT."""
        return not self.is_vicohome and self.has_status

    @property
    def has_siren(self) -> bool:
        return self.can_control and bool(self._ability("CN2") & ABILITY_CN2_SIREN)

    @property
    def has_light(self) -> bool:
        return self.can_control and bool(self._ability("CN") & ABILITY_CN_LIGHT)

    @property
    def has_status(self) -> bool:
        """True when the camera reports its status (battery, Wi-Fi)."""
        if self.is_vicohome:
            return True
        return bool(self.raw.get("onIot", True) and self.iot_endpoint and self.group_id)

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> BirdfyDevice | None:
        serial = (
            data.get("serialNumber")
            or data.get("deviceSn")
            or data.get("sn")
            or data.get("addxSn")
        )
        if not serial:
            return None
        return cls(
            serial=str(serial),
            name=str(data.get("deviceName") or data.get("name") or "Birdfy"),
            model=data.get("model") or data.get("modelNo") or data.get("deviceModel"),
            firmware=(
                data.get("firmwareVersion") or data.get("fwVersion") or data.get("currentFirmware")
            ),
            raw=data,
        )


def _seconds(value: Any) -> float | None:
    """A Birdfy time (milliseconds or seconds) in seconds, None if missing."""
    number = _num(value)
    if number is None or number <= 0:
        return None
    return number / 1000 if number > 10**11 else float(number)


@dataclass
class BirdfyStory:
    """One nesting season recorded by a nest box."""

    story_id: str
    name: str | None
    start: float | None  # seconds since epoch
    end: float | None

    @classmethod
    def from_api(cls, data: Any) -> BirdfyStory | None:
        if not isinstance(data, dict) or data.get("storyId") in (None, "", 0):
            return None
        name = data.get("storyName") or data.get("detectObjectName")
        return cls(
            story_id=str(data["storyId"]),
            name=name if isinstance(name, str) else None,
            start=_seconds(data.get("storyStartTime")),
            end=_seconds(data.get("storyEndTime")),
        )


@dataclass
class BirdfyStoryMoment:
    """One recording of a story, with a file per camera of the nest box."""

    moment_id: str
    timestamp: float  # seconds since epoch
    labels: list[str]
    # Playable without a login, so never logged, stored or put in diagnostics.
    files: list[str] = field(default_factory=list, repr=False)

    @classmethod
    def from_api(cls, data: Any) -> BirdfyStoryMoment | None:
        timestamp = _seconds(data.get("eventTime")) if isinstance(data, dict) else None
        if timestamp is None:
            return None
        files: list[str] = []
        for value in data.get("eventFileList") or []:
            url = _story_url(value)
            if url and url not in files:
                files.append(url)
        labels: list[str] = []
        for item in data.get("objects") or []:
            label = item.get("desc") if isinstance(item, dict) else None
            if isinstance(label, str) and label and label not in labels:
                labels.append(label)
        return cls(str(data["eventTime"]), timestamp, labels, sorted(files, key=stream_number))


def _story_url(value: Any) -> str | None:
    """The link of a story file, given as a link or as a "bucket:key" pair."""
    if not isinstance(value, str) or not value:
        return None
    if value.startswith("https://"):
        return value
    bucket, separator, key = value.partition(":")
    if separator and key and re.fullmatch(r"nvs-[a-z0-9-]+", bucket):
        return f"https://cdn-{bucket}{FALLBACK_DOMAIN}/{quote(key.lstrip('/'))}"
    return None


def is_image(url: str) -> bool:
    return urlsplit(url).path.lower().endswith((".jpg", ".jpeg", ".png", ".webp"))


def _story_photos(files: list[str]) -> list[str]:
    """The photos of a nest box recording: a clip's cover has the clip's name.

    That does not work for a signed link, which is only valid for the clip.
    """
    photos: list[str] = []
    for url in files:
        if not is_image(url):
            if "?" in url or not url.lower().endswith(".mp4"):
                continue
            url = f"{url[:-4]}.jpg"
        if url not in photos:
            photos.append(url)
    return photos


# Labels Birdfy uses for a bird whose species it could not identify.
GENERIC_LABELS: frozenset[str] = frozenset({"bird", "unknown bird", "unknown"})
NEST_LABEL = "nest"  # a nest box recording without a recognised bird; not a species


def _shape(value: Any, depth: int = 0) -> Any:
    """Field names and value types of a response part, never the values.

    Used for debug logs of responses that hold tokens (e.g. Agora live sessions).
    """
    if isinstance(value, str) and value[:1] in "{[":
        try:
            value = json.loads(value)
        except ValueError:
            return f"str[{len(value)}]"
    if isinstance(value, dict):
        if depth >= 3:
            return "dict"
        return {str(k): _shape(v, depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        return [_shape(value[0], depth + 1)] if value else []
    if isinstance(value, str):
        return f"str[{len(value)}]"
    return type(value).__name__


def _num(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _shadow_reported_at(shadow: dict[str, Any]) -> datetime | None:
    """When the camera last sent its battery or Wi-Fi values.

    AWS IoT keeps the time of the last update for every value in the shadow. Only
    the camera's own measurements count: other parts can be written by the cloud.
    """
    metadata = shadow.get("metadata")
    reported = metadata.get("reported") if isinstance(metadata, dict) else None
    if not isinstance(reported, dict):
        return None
    stamps: list[float] = []

    def collect(node: Any) -> None:
        if isinstance(node, dict):
            if (stamp := _num(node.get("timestamp"))) is not None:
                stamps.append(stamp)
            for value in node.values():
                collect(value)

    collect(reported.get("battery"))
    collect(reported.get("netStatus"))
    try:
        return datetime.fromtimestamp(max(stamps), UTC) if stamps else None
    except (OverflowError, OSError, ValueError):
        return None


@dataclass
class BirdfyStatus:
    """Camera status from its AWS IoT shadow (state.reported)."""

    battery: int | None = None  # percent
    charging: bool | None = None
    low_power: bool | None = None
    voltage: float | None = None  # volts
    battery_temperature: float | None = None  # degrees Celsius
    wifi_signal: int | None = None  # dBm
    connected: bool | None = None
    light: bool | None = None
    reported_at: datetime | None = None  # when the camera last sent battery or Wi-Fi data

    @classmethod
    def from_shadow(cls, shadow: dict[str, Any]) -> BirdfyStatus:
        state = shadow.get("state") if isinstance(shadow, dict) else None
        reported = state.get("reported") if isinstance(state, dict) else None
        if not isinstance(reported, dict):
            return cls()
        battery = reported.get("battery") if isinstance(reported.get("battery"), dict) else {}
        net = reported.get("netStatus") if isinstance(reported.get("netStatus"), dict) else {}

        percent = None
        cap_cur, cap_max = _num(battery.get("capCur")), _num(battery.get("capMax"))
        if cap_cur is not None and cap_max:
            percent = max(0, min(100, round(cap_cur / cap_max * 100)))
        elif _num(battery.get("level")) is not None:
            percent = int(battery["level"])

        voltage = _num(battery.get("voltage"))
        if voltage is not None:
            # Reported in tenths of a millivolt (40933 -> 4.09 V).
            voltage = round(voltage / 10000, 2) if voltage > 100 else voltage

        rssi = _num(net.get("wifiSignalStrength"))
        connected = reported.get("connected")
        return cls(
            battery=percent,
            charging=battery.get("charging") if isinstance(battery.get("charging"), bool) else None,
            low_power=battery.get("lowpower") if isinstance(battery.get("lowpower"), bool) else None,
            voltage=voltage,
            battery_temperature=_num(battery.get("temperature")),
            wifi_signal=int(rssi) if rssi is not None else None,
            connected=connected if isinstance(connected, bool) else None,
            light=reported.get("light") if isinstance(reported.get("light"), bool) else None,
            reported_at=_shadow_reported_at(shadow),
        )


@dataclass
class StatusRouteAttempt:
    """One redacted status-route attempt, safe for diagnostics."""

    route: str  # "vicohome" or "aws_iot"
    region: str | None
    result: str  # "ok" or "error"
    category: str | None = None
    code: int | str | None = None
    http_status: int | None = None
    thing_name: str | None = None  # AWS only: "serialNumber" or "addxSn", never the value
    key_type: str | None = None  # AWS only: "shared" for the keys of a shared account
    detail: str | None = None  # Birdfy's explanation, without IDs, tokens and emails

    def as_dict(self) -> dict[str, Any]:
        return {
            key: value
            for key, value in {
                "route": self.route,
                "region": self.region,
                "result": self.result,
                "category": self.category,
                "code": self.code,
                "http_status": self.http_status,
                "thing_name": self.thing_name,
                "key_type": self.key_type,
                "detail": self.detail,
            }.items()
            if value is not None
        }


@dataclass
class BirdfyStatusResult:
    """A successful status fetch plus its redacted route metadata."""

    status: BirdfyStatus
    route: str
    attempts: list[StatusRouteAttempt]
    fields: list[str]  # names only, from the last successful response


def _shadow_status_fields(shadow: dict[str, Any]) -> list[str]:
    """Known status field names present in an AWS IoT shadow (never values)."""
    state = shadow.get("state") if isinstance(shadow, dict) else None
    reported = state.get("reported") if isinstance(state, dict) else None
    if not isinstance(reported, dict):
        return []
    fields = []
    if "connected" in reported:
        fields.append("connected")
    battery = reported.get("battery") if isinstance(reported.get("battery"), dict) else {}
    fields.extend(
        f"battery.{key}"
        for key in ("capCur", "capMax", "level", "charging", "lowpower", "temperature", "voltage")
        if key in battery
    )
    net = reported.get("netStatus") if isinstance(reported.get("netStatus"), dict) else {}
    if "wifiSignalStrength" in net:
        fields.append("netStatus.wifiSignalStrength")
    if "light" in reported:
        fields.append("light")
    return fields


@dataclass
class BirdfyEvent:
    """One motion event from the camera, with Birdfy's AI result."""

    alarm_id: str
    timestamp: float  # seconds since epoch
    ai_status: str | None
    species: list[str]  # most frequent first
    bird_count: int
    confidence: int | None
    candidates: list[str]
    animals: list[str] = field(default_factory=list)  # other animals, most frequent first
    raw: dict[str, Any] = field(default_factory=dict, repr=False)
    details: dict[str, Any] = field(default_factory=dict, repr=False)
    # Files of a nest box recording. Playable without a login, so never logged,
    # stored or put in attributes and diagnostics.
    story_files: list[str] | None = field(default=None, repr=False)

    @property
    def pictures(self) -> list[str]:
        """Birdfy's own keys of the visit's photos (not links), in order."""
        pictures = self.raw.get("pictureList") or ""
        if isinstance(pictures, str):
            pictures = [p for p in pictures.split(",") if p]
        return [p for p in pictures if isinstance(p, str) and p]

    @property
    def picture_count(self) -> int:
        """How many photos the visit has (at least 1 when it has a main photo)."""
        if self.story_files is not None:
            return len(_story_photos(self.story_files))
        return len(self.pictures) or (1 if self.raw.get("pic") else 0)

    def download_request(self, serial: str, groups: tuple[str, ...] = ("pic",)) -> dict[str, Any]:
        """The eventList item the Birdfy web app sends to /event/downloadLink."""
        pictures = self.pictures
        item: dict[str, Any] = {
            "serialnumber": serial,
            "alarmId": self.alarm_id,
            "dataGroup": list(groups),
            "pic": self.raw.get("pic") or "",
            "pictureList": pictures,
            "type": self.raw.get("type", 50),
        }
        if self.raw.get("labelMask") is not None:
            item["labelMask"] = self.raw["labelMask"]
        for key in ("recordDir", "recordUrl", "aiRecordDir"):
            if self.details.get(key):
                item[key] = self.details[key]
        return item

    @property
    def is_bird(self) -> bool:
        """True when Birdfy's AI found at least one bird.

        Label mask bit 32 marks a bird detection, which also counts when the
        species recognition itself failed (an unidentified visit). A successful
        recognition can also be of another animal, such as a squirrel.
        """
        if self.species or self._label_mask & BIRD_LABEL_MASK:
            return True
        return self.ai_status == "auto_success" and not self.is_animal

    @property
    def is_animal(self) -> bool:
        """True when Birdfy's AI found an animal other than a bird."""
        return bool(self.animals or self._label_mask & ANIMAL_LABEL_MASK)

    @property
    def _label_mask(self) -> int:
        try:
            return int(self.raw.get("labelMask") or 0)
        except (TypeError, ValueError):
            return 0

    @property
    def primary_species(self) -> str | None:
        return self.species[0] if self.species else None

    @classmethod
    def from_story(cls, moment: BirdfyStoryMoment) -> BirdfyEvent:
        """A nest box recording as a visit, so that it works like a feeder's."""
        labels = [n for n in moment.labels if n.strip().casefold() != NEST_LABEL]
        named = [n for n in labels if n.casefold() not in GENERIC_LABELS]
        return cls(
            alarm_id=moment.moment_id,
            timestamp=moment.timestamp,
            ai_status="auto_success",
            species=named or labels,
            bird_count=1,
            confidence=None,
            candidates=[],
            raw={"type": "story", "aiRecognitionStatus": "auto_success"},
            story_files=list(moment.files),
        )

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> BirdfyEvent | None:
        alarm_id = data.get("alarmId") or data.get("id")
        if not alarm_id:
            return None
        ts = float(data.get("alertTime") or data.get("time") or 0)
        if ts > 1e12:  # milliseconds
            ts /= 1000
        desc = data.get("description")
        if isinstance(desc, str) and desc:
            try:
                desc = json.loads(desc)
            except ValueError:
                desc = None
        if not isinstance(desc, dict):
            desc = {}

        counts: dict[str, int] = {}
        animal_counts: dict[str, int] = {}
        tracks: set[str] = set()
        confidence: int | None = None
        labels = desc.get("aiLabels")
        if isinstance(labels, dict):
            for frame in labels.values():
                for group in frame if isinstance(frame, list) else []:
                    if not isinstance(group, dict):
                        continue
                    kind = group.get("name", "bird")
                    if kind not in ("bird", "animal"):
                        continue
                    for obj in group.get("objects") or []:
                        if not isinstance(obj, dict):
                            continue
                        name = str(obj.get("desc") or "").strip()
                        found = counts if kind == "bird" else animal_counts
                        if name:
                            found[name] = found.get(name, 0) + 1
                        if kind == "bird" and obj.get("track") is not None:
                            tracks.add(str(obj["track"]))
                        conf = obj.get("confidence")
                        if isinstance(conf, (int, float)):
                            confidence = max(confidence or 0, int(conf))
        species = sorted(counts, key=lambda n: -counts[n])
        # A bare "Bird" label means Birdfy saw a bird but couldn't tell the
        # species; drop it when the visit already has a real species.
        named = [n for n in species if n.casefold() not in GENERIC_LABELS]
        if named:
            species = named

        animals = sorted(animal_counts, key=lambda n: -animal_counts[n])
        # Likewise for a bare "Animal" next to a "Squirrel".
        animals = [n for n in animals if n.casefold() != "animal"] or animals

        candidates: list[str] = []
        cand = data.get("candidates")
        if isinstance(cand, dict):
            for names in cand.values():
                for name in names if isinstance(names, list) else []:
                    if isinstance(name, str) and name not in (*candidates, *species, *animals):
                        candidates.append(name)

        return cls(
            alarm_id=str(alarm_id),
            timestamp=ts,
            ai_status=data.get("aiRecognitionStatus"),
            species=species,
            bird_count=len(tracks) or (1 if species else 0),
            confidence=confidence,
            candidates=candidates,
            animals=animals,
            raw=data,
            details=desc,
        )


class BirdfyApi:
    """Async Birdfy cloud client."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        email: str,
        password_hash: str,
        udid: str,
    ) -> None:
        self._session = session
        self._email = email.strip().lower()
        self._password_hash = password_hash
        self._udid = udid
        self._token: str | None = None
        self._userid: str | None = None
        self._region = DEFAULT_REGION
        self._local_endpoint = DEFAULT_LOCAL_ENDPOINT
        self._unreachable_hosts: set[str] = set()  # already warned about
        self._login_retry_at = 0.0  # monotonic; no new login for an expired session before this
        self._sts: dict[tuple[str, int], tuple[dict[str, str], float]] = {}
        self._sts_types: dict[str, int] = {}  # the kind of keys that works, per camera
        self._local_keys: dict[str, str] = {}
        self._current_story: dict[str, tuple[str, float]] = {}
        self._vico: dict[str, tuple[dict[str, str], float]] = {}
        self._vico_region_by_serial: dict[str, str] = {}

    @property
    def api_base(self) -> str:
        return f"https://{self._region}-api2.nvts.co"

    def _twin(self, err: Exception, url: str) -> str | None:
        """The same URL on the other domain, if this failure is worth a retry there."""
        host = urlsplit(url).hostname or ""
        if not _is_unreachable(err) or host in HOSTS_WITHOUT_TWIN:
            return None
        twin = _swap_domain(url)
        if twin == url:
            # From netvue.co only when no connection was made, so nothing is started twice.
            if not isinstance(err, aiohttp.ClientConnectorError):
                return None
            twin = _swap_domain(url, FALLBACK_DOMAIN, PRIMARY_DOMAIN)
            if twin == url:
                return None
        level = logging.DEBUG if host in self._unreachable_hosts else logging.WARNING
        self._unreachable_hosts.add(host)
        _LOGGER.log(level, "Birdfy host unreachable: %s; trying %s", _failure(err, url), urlsplit(twin).hostname)
        return twin

    @property
    def user_id(self) -> str | None:
        return self._userid

    async def async_login(self) -> None:
        """Log in and keep the session token in memory only."""
        payload = {
            "username": self._email,
            "password": self._password_hash,
            "locale": "en-US",
            "platform": 0,
        }
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
            "x-nvs-ucid": UCID,
            "x-nvs-udid": self._udid,
        }
        url = LOGIN_URL
        for attempt in (1, 2):
            try:
                async with self._session.post(
                    url, json=payload, headers=headers, timeout=REQUEST_TIMEOUT
                ) as resp:
                    status = resp.status
                    data = _unwrap(await resp.json(content_type=None))
                self._unreachable_hosts.discard(urlsplit(url).hostname or "")
                break
            except (aiohttp.ClientError, TimeoutError, ValueError) as err:
                if attempt == 1 and (twin := self._twin(err, url)):
                    url = twin
                    continue
                raise BirdfyError(f"Login request failed: {_failure(err, url)}") from err

        if not isinstance(data, dict):
            raise BirdfyError(f"Unexpected login response (HTTP {status})")
        ret = data.get("ret")
        token = data.get("token") or data.get("accessToken")
        userid = data.get("userID") or data.get("userId") or data.get("userid")
        if status in (401, 403) or ret not in (0, None) or not token or userid is None:
            _LOGGER.debug(
                "Birdfy login rejected: HTTP %s, ret=%s, msg=%s, keys=%s",
                status,
                ret,
                data.get("msg"),
                sorted(data.keys()),
            )
            raise BirdfyAuthError("Invalid Birdfy credentials")

        self._token = str(token)
        self._userid = str(userid)
        self._region = str(data.get("region") or DEFAULT_REGION)
        self._local_endpoint = str(data.get("localEndpoint") or DEFAULT_LOCAL_ENDPOINT)
        self._sts.clear()
        self._vico = {}
        _LOGGER.debug("Birdfy login ok (region %s)", self._region)

    def _auth_headers(self) -> dict[str, str]:
        assert self._token and self._userid
        ts = str(int(time.time() * 1000))
        return {
            "Accept": "application/json",
            "Accept-Charset": "UTF-8",
            "User-Agent": USER_AGENT,
            "x-nvs-signature": _signature(self._token, self._udid, self._userid, ts),
            "x-nvs-time": ts,
            "x-nvs-ucid": UCID,
            "x-nvs-udid": self._udid,
            "x-nvs-userid": self._userid,
            "x-nvs-version": '{"signature":2}',
        }

    async def _get(self, url: str, params: dict[str, Any] | None = None) -> Any:
        return await self._request("GET", url, params=params)

    async def _request(
        self,
        method: str,
        url: str,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
    ) -> Any:
        """Signed request; logs in first and retries once on an expired session.

        Also retries once on the other domain when a host can't be reached.
        """
        relogged = False
        target = url
        for _attempt in range(3):
            if self._token is None:
                await self.async_login()
            try:
                headers = self._auth_headers()
                if json_body is not None:
                    headers["Content-Type"] = "application/json"
                async with self._session.request(
                    method,
                    target,
                    headers=headers,
                    params=params,
                    json=json_body,
                    timeout=REQUEST_TIMEOUT,
                ) as resp:
                    status = resp.status
                    data = await resp.json(content_type=None) if status < 500 else None
                self._unreachable_hosts.discard(urlsplit(target).hostname or "")
            except (aiohttp.ClientError, TimeoutError, ValueError) as err:
                if target == url and (twin := self._twin(err, target)):
                    target = twin
                    continue
                raise BirdfyError(f"Request failed: {_failure(err, target)}") from err

            if status == 401 and not relogged:
                _LOGGER.debug("Birdfy session expired, logging in again")
                relogged = True
                self._token = None
                continue
            if status == 401:
                raise BirdfyAuthError(f"Request rejected (HTTP {status})")
            if status == 403 and _session_expired(data):
                # Birdfy sometimes answers this instead of a 401. If a new login
                # doesn't help, the trouble is Birdfy's: not a wrong password, and
                # no reason to log in again with every update.
                now = time.monotonic()
                if not relogged and now >= self._login_retry_at:
                    _LOGGER.debug("Birdfy session expired (HTTP 403), logging in again")
                    relogged = True
                    self._token = None
                    self._login_retry_at = now + LOGIN_RETRY_SECONDS
                    continue
            if status >= 400:
                raise BirdfyError(
                    f"HTTP {status} from Birdfy API{_reason(data)}",
                    category="http_error",
                    code=status,
                    http_status=status,
                )
            return data
        raise BirdfyError("Request failed")  # pragma: no cover

    async def async_get_devices(self) -> list[BirdfyDevice]:
        data = await self._get(f"{self._local_endpoint}/v1/devices/v3")
        data = _unwrap(data) if isinstance(data, dict) else data
        items: list[Any] = []
        if isinstance(data, dict):
            items = data.get("devices") or data.get("deviceList") or []
        elif isinstance(data, list):
            items = data
        devices = [d for d in (BirdfyDevice.from_api(i) for i in items if isinstance(i, dict)) if d]
        if not devices and isinstance(data, dict):
            _LOGGER.debug("No devices found; response keys: %s", sorted(data.keys()))
        return devices

    async def async_get_events(self, serial: str, limit: int) -> list[BirdfyEvent]:
        data = await self._get(
            f"{self.api_base}/devices/{serial}/events",
            params={"limit": limit, "ignoreAiLabels": "false", "reverse": 1},
        )
        data = _unwrap(data) if isinstance(data, dict) else data
        items = data.get("events", []) if isinstance(data, dict) else data or []
        events = [e for e in (BirdfyEvent.from_api(i) for i in items if isinstance(i, dict)) if e]
        events.sort(key=lambda e: e.timestamp, reverse=True)
        return events

    async def async_get_event_page(
        self, serial: str, *, limit: int = 100, cursor: Any = None,
        start_ms: int | None = None, end_ms: int | None = None,
    ) -> tuple[list[BirdfyEvent], Any]:
        """Fetch a page of historical events, using Birdfy's opaque cursor."""
        params: dict[str, Any] = {"limit": limit, "ignoreAiLabels": "false", "reverse": 1}
        if cursor is not None:
            params["startKey"] = json.dumps(cursor, separators=(",", ":")) if isinstance(cursor, dict) else cursor
        if start_ms is not None:
            params["startTime"] = start_ms
        if end_ms is not None:
            params["endTime"] = end_ms
        data = _unwrap(await self._get(f"{self.api_base}/devices/{serial}/events", params=params))
        rows = data.get("events") if isinstance(data, dict) else data
        if not isinstance(rows, list):
            raise BirdfyError("Unexpected Birdfy history response")
        events = [event for row in rows if isinstance(row, dict)
                  if (event := BirdfyEvent.from_api(row)) is not None and event.timestamp]
        events.sort(key=lambda event: event.timestamp, reverse=True)
        return events, data.get("startKey") if isinstance(data, dict) else None

    async def async_get_event_picture_urls(self, serial: str, event: BirdfyEvent) -> list[str]:
        """Fresh, short-lived links to all photos of one event, in order (never stored)."""
        if event.story_files is not None:
            return _story_photos(event.story_files)
        data = await self._request(
            "POST",
            f"{CENTRAL_API}/event/downloadLink",
            # Like the Birdfy web app: photos and videos in one request.
            json_body={"eventList": [event.download_request(serial, ("video", "pic"))]},
        )
        data = _unwrap(data) if isinstance(data, dict) else data
        items = data.get("eventList") if isinstance(data, dict) else None
        for item in items or []:
            if isinstance(item, dict) and str(item.get("alarmId")) == event.alarm_id:
                _LOGGER.debug("Event %s media: %s", event.alarm_id, _layout(item))
                urls: list[str] = []
                seen: set[str] = set()
                for url in item.get("picList") or []:
                    if not isinstance(url, str) or not url:
                        continue
                    # The main photo can come twice (as "pic" and in the list).
                    key = url.split("?", 1)[0]
                    if key not in seen:
                        seen.add(key)
                        urls.append(url)
                if urls:
                    urls, matched = _own_photos_first(urls, event)
                    _LOGGER.debug(
                        "Event %s: %d photo link(s), %d photo key(s), %d matched",
                        event.alarm_id, len(urls), event.picture_count, matched,
                    )
                    return urls
        _LOGGER.debug(
            "No photo link for event %s; response keys: %s",
            event.alarm_id,
            sorted(data.keys()) if isinstance(data, dict) else type(data).__name__,
        )
        return []

    async def async_get_event_picture_url(
        self, serial: str, event: BirdfyEvent, index: int = 0
    ) -> str | None:
        """A fresh, short-lived link to one photo of an event (default: the main one)."""
        urls = await self.async_get_event_picture_urls(serial, event)
        if 0 <= index < len(urls):
            return urls[index]
        return None

    async def async_get_event_picture(self, serial: str, event: BirdfyEvent) -> bytes | None:
        """Download the main photo of one event.

        The temporary download link is used once and never stored or logged.
        """
        url = await self.async_get_event_picture_url(serial, event)
        return await self._async_download_photo(url) if url else None

    async def async_get_second_picture(self, serial: str, event: BirdfyEvent) -> bytes | None:
        """Download a visit's photo from the second lens, if it has one.

        That is the outside camera of a nest box and the close-up lens of a feeder.
        """
        for url in await self.async_get_event_picture_urls(serial, event):
            if stream_number(url) == 1:
                return await self._async_download_photo(url)
        return None

    async def _async_download_photo(self, url: str) -> bytes | None:
        try:
            async with self._session.get(url, timeout=REQUEST_TIMEOUT) as resp:
                if resp.status != 200:
                    _LOGGER.debug("Photo download failed: HTTP %s", resp.status)
                    return None
                return await resp.read()
        except (aiohttp.ClientError, TimeoutError) as err:
            _LOGGER.debug("Photo download failed: %s", type(err).__name__)
            return None

    async def async_get_event_video_urls(self, serial: str, event: BirdfyEvent) -> list[str]:
        """Fresh, short-lived links to the event's video clips, one per lens.

        The links are presigned and expire; they are handed straight to the
        player and never stored or logged. Dual-lens cameras return the
        second lens's clip after the main one.
        """
        if event.story_files is not None:
            return [url for url in event.story_files if not is_image(url)]
        data = await self._request(
            "POST",
            f"{CENTRAL_API}/event/downloadLink",
            json_body={"eventList": [event.download_request(serial, ("video",))]},
        )
        data = _unwrap(data) if isinstance(data, dict) else data
        for item in (data.get("eventList") if isinstance(data, dict) else None) or []:
            if isinstance(item, dict) and str(item.get("alarmId")) == event.alarm_id:
                _LOGGER.debug("Event %s video: %s", event.alarm_id, _layout(item))
                urls: list[str] = []
                for url in item.get("videoFileList") or []:
                    if isinstance(url, str) and url.startswith("http") and url not in urls:
                        urls.append(url)
                # Birdfy lists the clips in no fixed order; the file name ends
                # in the lens number ("…_2304_1296_0.mp4" = main lens), which
                # the Birdfy web app sorts by too.
                return sorted(urls, key=stream_number)
        return []

    async def async_get_event_video_url(
        self, serial: str, event: BirdfyEvent, index: int = 0
    ) -> str | None:
        """A fresh link to one of the event's clips (default: the main lens)."""
        urls = await self.async_get_event_video_urls(serial, event)
        return urls[index] if 0 <= index < len(urls) else None

    # --- Stories of nest boxes ---

    async def _async_story_get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        data = _unwrap(await self._get(f"{CENTRAL_API}/story/{path}", params=params))
        _LOGGER.debug("Story %s: %s", path, _shape(data))
        if not isinstance(data, dict):
            raise BirdfyError("Unexpected Stories response")
        return data

    async def async_get_stories(self, serial: str) -> list[BirdfyStory]:
        """The current and earlier stories of a nest box, newest first."""
        current = await self._async_story_get("detail", {"serialNumber": serial})
        history = await self._async_story_get("history/list", {"serialNumber": serial})
        stories: dict[str, BirdfyStory] = {}
        for item in (current, *(history.get("stories") or [])):
            story = BirdfyStory.from_api(item)
            if story:
                stories.setdefault(story.story_id, story)
        return sorted(stories.values(), key=lambda story: story.start or 0, reverse=True)

    async def async_get_story_moments(
        self, serial: str, story_id: str
    ) -> list[BirdfyStoryMoment]:
        """The recordings of a story, newest first."""
        moments: dict[str, BirdfyStoryMoment] = {}
        params: dict[str, Any] = {
            "serialNumber": serial, "storyId": story_id, "limit": STORY_PAGE_SIZE,
        }
        for _ in range(STORY_MAX_PAGES):
            try:
                data = await self._async_story_get("moments/list", params)
            except BirdfyAuthError:
                raise
            except BirdfyError as err:
                if not moments:
                    raise
                _LOGGER.debug("Story list is incomplete: %s", err)
                break
            for item in data.get("moments") or []:
                moment = BirdfyStoryMoment.from_api(item)
                if moment:
                    moments.setdefault(moment.moment_id, moment)
            key = data.get("startKey")
            if isinstance(key, dict) and key:
                key = json.dumps(key, separators=(",", ":"))
            if not key or str(key) == params.get("startKey"):
                break
            params["startKey"] = str(key)
        return sorted(moments.values(), key=lambda moment: moment.timestamp, reverse=True)

    async def async_get_story_moments_page(
        self, serial: str, story_id: str, key: str | None = None
    ) -> tuple[list[BirdfyStoryMoment], str | None]:
        """One page of a story's recordings, and the key of the next page (None at the end).

        For reading a long story a page at a time; errors are raised, never skipped.
        """
        params: dict[str, Any] = {"serialNumber": serial, "storyId": story_id, "limit": STORY_PAGE_SIZE}
        if key:
            params["startKey"] = key
        data = await self._async_story_get("moments/list", params)
        moments = [m for m in map(BirdfyStoryMoment.from_api, data.get("moments") or []) if m]
        following = data.get("startKey")
        if isinstance(following, dict) and following:
            following = json.dumps(following, separators=(",", ":"))
        return moments, (str(following) if following else None)

    async def async_get_story_events(self, serial: str) -> list[BirdfyEvent] | None:
        """The latest recordings of a nest box as visits, newest first.

        None when the nest box has no story.
        """
        cached = self._current_story.get(serial)
        if cached and time.monotonic() - cached[1] < STORY_REFRESH_SECONDS:
            story_id = cached[0]
        else:
            story = BirdfyStory.from_api(
                await self._async_story_get("detail", {"serialNumber": serial})
            )
            if story is None:
                return None
            story_id = story.story_id
            self._current_story[serial] = (story_id, time.monotonic())
        data = await self._async_story_get(
            "moments/list",
            {"serialNumber": serial, "storyId": story_id, "limit": STORY_PAGE_SIZE},
        )
        moments = [m for m in map(BirdfyStoryMoment.from_api, data.get("moments") or []) if m]
        moments.sort(key=lambda moment: moment.timestamp, reverse=True)
        return [BirdfyEvent.from_story(moment) for moment in moments]

    async def async_get_story_page(
        self, serial: str, *, limit: int = 100, cursor: Any = None,
        start_ms: int | None = None, end_ms: int | None = None,
    ) -> tuple[list[BirdfyEvent], Any]:
        """Like async_get_event_page, for a nest box: through all its stories, newest first.

        The cursor holds the stories still to be read. A nest box without a
        story uses the normal event list, as in the regular update.
        """
        if cursor is not None and not (isinstance(cursor, dict) and "stories" in cursor):
            return await self.async_get_event_page(
                serial, limit=limit, cursor=cursor, start_ms=start_ms, end_ms=end_ms)
        if cursor is None:
            stories = [story.story_id for story in await self.async_get_stories(serial)]
            if not stories:
                return await self.async_get_event_page(serial, limit=limit, start_ms=start_ms, end_ms=end_ms)
            key = None
        else:
            stories, key = list(cursor["stories"]), cursor.get("key")
        for _ in range(STORY_MAX_PAGES):
            if not stories:
                break
            params: dict[str, Any] = {"serialNumber": serial, "storyId": stories[0], "limit": STORY_PAGE_SIZE}
            if key:
                params["startKey"] = key
            data = await self._async_story_get("moments/list", params)
            following = data.get("startKey")
            if isinstance(following, dict) and following:
                following = json.dumps(following, separators=(",", ":"))
            following = str(following) if following else None
            if following and following != key:
                key = following
            else:
                stories, key = stories[1:], None
            moments = [m for m in map(BirdfyStoryMoment.from_api, data.get("moments") or []) if m]
            events = [
                BirdfyEvent.from_story(moment)
                for moment in sorted(moments, key=lambda moment: moment.timestamp, reverse=True)
                if end_ms is None or int(moment.timestamp * 1000) <= end_ms
            ]
            if events:
                return events, {"stories": stories, "key": key} if stories else None
        # Nothing (more) in this range, or too much newer than it: go on from there.
        return [], None

    async def async_story_layout(self, serial: str) -> dict[str, Any]:
        """The layout of the Stories responses for diagnostics (never their values)."""
        layout: dict[str, Any] = {}
        try:
            detail = await self._async_story_get("detail", {"serialNumber": serial})
            layout["detail"] = _shape(detail)
            history = await self._async_story_get("history/list", {"serialNumber": serial})
            layout["history"] = _shape(history)
            stories = [
                story
                for item in (detail, *(history.get("stories") or []))
                if (story := BirdfyStory.from_api(item))
            ]
            layout["stories"] = len({story.story_id for story in stories})
            if stories:
                data = await self._async_story_get(
                    "moments/list",
                    {"serialNumber": serial, "storyId": stories[0].story_id, "limit": 5},
                )
                layout["moments"] = _shape(data)
                files = [
                    value
                    for item in data.get("moments") or []
                    if isinstance(item, dict)
                    for value in item.get("eventFileList") or []
                ]
                layout["files"] = {
                    "total": len(files),
                    "links": sum(str(value).startswith("https://") for value in files),
                    "usable": sum(_story_url(value) is not None for value in files),
                }
        except BirdfyError as err:
            layout["error"] = str(err)
        return layout

    # --- Camera status (battery, Wi-Fi) from the AWS IoT device shadow ---

    def _iot_key_types(self, device: BirdfyDevice) -> tuple[int, ...]:
        """The kinds of AWS keys to try, the most likely one first.

        AWS refuses the owner's kind of keys to an account the camera is only
        shared with, and the other way round.
        """
        known = self._sts_types.get(device.serial)
        if known is None:
            owner = device.raw.get("ownerID")
            shared = owner is not None and self._userid and str(owner) != str(self._userid)
            known = STS_SHARED if shared else STS_OWNER
        return (known, STS_OWNER if known == STS_SHARED else STS_SHARED)

    async def _async_iot_credentials(
        self, group_id: str, key_type: int = STS_OWNER
    ) -> dict[str, str]:
        """Short-lived AWS keys the Birdfy cloud hands out for the camera's IoT thing."""
        cached = self._sts.get((group_id, key_type))
        if cached and cached[1] - STS_REFRESH_MARGIN > time.time():
            return cached[0]
        data = await self._get(
            f"{self._local_endpoint}/v1/sts/client",
            params={"type": key_type, "area": "global", "groupId": group_id},
        )
        data = _unwrap(data) if isinstance(data, dict) else {}
        keys = {k: data.get(k) for k in ("accessKeyId", "secretAccessKey", "sessionToken")}
        if not all(isinstance(v, str) and v for v in keys.values()):
            raise BirdfyError("No IoT credentials in the Birdfy response")
        lifetime = data.get("expireTime")
        lifetime = float(lifetime) if isinstance(lifetime, (int, float)) and lifetime > 0 else 3600
        if lifetime > 10**9:  # an absolute time rather than a lifetime
            lifetime = (lifetime / 1000 if lifetime > 10**12 else lifetime) - time.time()
        self._sts[(group_id, key_type)] = (keys, time.time() + lifetime)
        return keys

    async def async_get_status(self, device: BirdfyDevice) -> BirdfyStatusResult:
        """Read the camera status (battery, Wi-Fi) and its route metadata.

        The AWS IoT shadow lives in the cloud, so this does not wake the
        camera. VicoHome cameras report status through the VicoHome cloud
        instead, with AWS IoT as a fallback where the device supports it.
        Failures carry the redacted attempts made, for diagnostics.
        """
        attempts: list[StatusRouteAttempt] = []
        if device.is_vicohome:
            try:
                return await self._async_vicohome_status(device)
            except BirdfyError as err:
                attempts = list(err.status_attempts)
                if not (device.raw.get("onIot", True) and device.iot_endpoint and device.group_id):
                    raise
                _LOGGER.debug("VicoHome status failed (%s), trying AWS IoT", err)
        if not device.has_status:
            err = BirdfyError(
                "This camera does not report its status", category="unsupported"
            )
            attempts.append(
                StatusRouteAttempt(
                    route="aws_iot",
                    region=device.iot_region,
                    result="error",
                    category="unsupported",
                )
            )
            err.status_route = "aws_iot"
            err.status_attempts = attempts
            raise err
        try:
            return await self._async_iot_status(device, attempts)
        except BirdfyError as err:
            if not err.status_attempts:
                err.status_attempts = attempts
            err.status_route = err.status_route or "aws_iot"
            raise

    async def _async_iot_status(
        self, device: BirdfyDevice, attempts: list[StatusRouteAttempt]
    ) -> BirdfyStatusResult:
        """Read status from the AWS IoT shadow, recording redacted attempts."""
        first, second = self._iot_key_types(device)
        try:
            return await self._async_iot_shadow(device, attempts, first)
        except BirdfyError as err:
            if err.http_status not in (401, 403) or err.category != "http_error":
                raise
            try:
                return await self._async_iot_shadow(device, attempts, second)
            except BirdfyError as second_err:
                _LOGGER.debug("AWS IoT refused both kinds of keys (%s)", second_err)
            raise

    async def _async_iot_shadow(
        self, device: BirdfyDevice, attempts: list[StatusRouteAttempt], key_type: int
    ) -> BirdfyStatusResult:
        shared = "shared" if key_type == STS_SHARED else None
        try:
            keys = await self._async_iot_credentials(str(device.group_id), key_type)
        except BirdfyError as err:
            attempts.append(
                StatusRouteAttempt(
                    route="aws_iot",
                    key_type=shared,
                    region=device.iot_region,
                    result="error",
                    category="credentials",
                    code=err.code,
                    http_status=err.http_status,
                    detail=str(err),
                )
            )
            err.status_route = "aws_iot"
            err.status_attempts = attempts
            raise
        # Some models (e.g. productCode M16) may register their IoT thing
        # under the Addx serial instead of the Birdfy serialNumber: a 404
        # for the first name is worth one retry with the second. Diagnostics
        # record only which kind of name was tried, never the name itself.
        things = [(device.serial, "serialNumber")]
        if device.vicohome_serial and device.vicohome_serial != device.serial:
            things.append((device.vicohome_serial, "addxSn"))
        status = None
        for thing, kind in things:
            url = f"{IOT_SCHEME}://{device.iot_endpoint}/things/{quote(thing, safe='')}/shadow"
            headers = _sigv4_headers(
                "GET",
                url,
                device.iot_region,
                keys["accessKeyId"],
                keys["secretAccessKey"],
                keys["sessionToken"],
            )
            try:
                async with self._session.get(url, headers=headers, timeout=REQUEST_TIMEOUT) as resp:
                    status = resp.status
                    data = await resp.json(content_type=None) if status == 200 else None
            except (aiohttp.ClientError, TimeoutError, ValueError) as err:
                attempts.append(
                    StatusRouteAttempt(
                        route="aws_iot",
                        key_type=shared,
                        region=device.iot_region,
                        result="error",
                        category="request_failed",
                        code=type(err).__name__,
                        thing_name=kind,
                    )
                )
                error = BirdfyError(
                    f"Status request failed: {type(err).__name__}",
                    category="request_failed",
                    code=type(err).__name__,
                )
                error.status_route = "aws_iot"
                error.status_attempts = attempts
                raise error from err
            _LOGGER.debug(
                "AWS IoT shadow via %s thing name: HTTP %s (product %s, region %s)",
                kind,
                status,
                device.product_code,
                device.iot_region,
            )
            if status == 200 and isinstance(data, dict):
                self._remember_local_key(device, data)
                self._sts_types[device.serial] = key_type
                attempts.append(
                    StatusRouteAttempt(
                        route="aws_iot",
                        key_type=shared,
                        region=device.iot_region,
                        result="ok",
                        http_status=status,
                        thing_name=kind,
                    )
                )
                return BirdfyStatusResult(
                    status=BirdfyStatus.from_shadow(data),
                    route="aws_iot",
                    attempts=attempts,
                    fields=_shadow_status_fields(data),
                )
            attempts.append(
                StatusRouteAttempt(
                    route="aws_iot",
                    key_type=shared,
                    region=device.iot_region,
                    result="error",
                    category="http_error" if status != 200 else "invalid_response",
                    code=status,
                    http_status=status,
                    thing_name=kind,
                )
            )
            if status != 404:
                break
        if status in (401, 403):
            # The keys may have been revoked early; fetch new ones next time.
            self._sts.pop((str(device.group_id), key_type), None)
        err = BirdfyError(
            f"HTTP {status} from AWS IoT", category="http_error", code=status,
            http_status=status,
        )
        err.status_route = "aws_iot"
        err.status_attempts = attempts
        raise err

    # --- Camera commands (siren, light) through AWS IoT ---

    def _remember_local_key(self, device: BirdfyDevice, shadow: dict[str, Any]) -> None:
        """Keep the key that authorizes commands, in memory only (never logged)."""
        state = shadow.get("state")
        reported = state.get("reported") if isinstance(state, dict) else None
        key = reported.get("localKey") if isinstance(reported, dict) else None
        if isinstance(key, str) and key:
            self._local_keys[device.serial] = key

    async def async_set_siren(
        self, device: BirdfyDevice, on: bool, duration: int | None = None
    ) -> None:
        """Start or stop the siren; duration is in seconds (default: the camera's own)."""
        ring: dict[str, Any] = {"on": on}
        if on and duration is not None:
            ring["duration"] = duration * 1000  # the camera expects milliseconds
        await self._async_send_control(device, {"buzzer_ring": ring})

    async def async_set_light(self, device: BirdfyDevice, on: bool) -> None:
        """Turn the camera's light on or off."""
        await self._async_send_control(device, {"light": on})

    async def _async_send_control(self, device: BirdfyDevice, command: dict[str, Any]) -> None:
        """Publish a command to the camera, the way the Birdfy apps do.

        A successful call means AWS accepted the command; the camera itself
        does not answer.
        """
        if not device.can_control:
            raise BirdfyError("This camera does not take commands", category="unsupported")
        if device.serial not in self._local_keys:
            await self._async_iot_status(device, [])
        token = self._local_keys.get(device.serial)
        if token is None:
            raise BirdfyError("The camera did not report its control key", category="no_key")

        body = json.dumps(
            {
                "clientId": str(uuid.uuid4()),
                "messageId": str(uuid.uuid4()),
                "replyTo": "",
                "version": "1",
                "payload": {"token": token, **command},
            }
        ).encode()
        topic = quote(f"dc/{device.serial}/control", safe="")
        url = f"{IOT_SCHEME}://{device.iot_endpoint}/topics/{topic}?qos=0"
        status = None
        first, second = self._iot_key_types(device)
        for key_type in (first, first, second):
            try:
                keys = await self._async_iot_credentials(str(device.group_id), key_type)
            except BirdfyError:
                if status is None:
                    raise
                break  # report the refusal, not the missing second kind of keys
            headers = _sigv4_headers(
                "POST",
                url,
                device.iot_region,
                keys["accessKeyId"],
                keys["secretAccessKey"],
                keys["sessionToken"],
                body=body,
            )
            try:
                async with self._session.post(
                    URL(url, encoded=True),
                    data=body,
                    headers={**headers, "Content-Type": "application/json"},
                    timeout=REQUEST_TIMEOUT,
                ) as resp:
                    status = resp.status
            except (aiohttp.ClientError, TimeoutError) as err:
                raise BirdfyError(
                    f"Command failed: {type(err).__name__}",
                    category="request_failed",
                    code=type(err).__name__,
                ) from err
            if status == 200:
                self._sts_types[device.serial] = key_type
                return
            if status not in (401, 403):
                break
            # The keys may have been revoked early: try once with new ones,
            # then with the other kind of keys.
            self._sts.pop((str(device.group_id), key_type), None)
        raise BirdfyError(
            f"HTTP {status} from AWS IoT",
            category="http_error",
            code=status,
            http_status=status,
        )

    # --- VicoHome (Addx) cloud: status and live view of e.g. the Bamboo Mini ---

    async def _async_vicohome_auth(self, region: str | None = None) -> dict[str, str]:
        """Exchange the Birdfy session for a VicoHome token (cached per region)."""
        region = region or self._region
        if not isinstance(self._vico, dict):  # tolerate older state in tests
            self._vico = {}
        cached = self._vico.get(region)
        if cached and cached[1] > time.time():
            return cached[0]
        data = await self._get(f"{PLAY_API}/addx/token/v2", params={"region": region})
        data = _unwrap(data) if isinstance(data, dict) else {}
        token, endpoint = data.get("token"), data.get("endpoint")
        if not isinstance(token, str) or not token:
            raise BirdfyError("No VicoHome token in the Birdfy response", category="auth")
        parts = urlsplit(str(endpoint or ""))
        host = parts.hostname or ""
        if (
            parts.scheme != "https"
            or not host.endswith(VICOHOME_HOST_SUFFIX)
            or parts.username
            or parts.password
            or parts.query
        ):
            raise BirdfyError(
                "Unexpected VicoHome endpoint in the Birdfy response", category="auth"
            )
        auth = {
            "token": token if token.startswith("Bearer ") else f"Bearer {token}",
            "endpoint": f"https://{parts.netloc}",
            "language": str(data.get("language") or "en"),
            "country": str(data.get("countryNo") or "US").upper(),
        }
        auth["region"] = region
        self._vico[region] = (auth, time.time() + VICOHOME_TOKEN_LIFETIME)
        _LOGGER.debug(
            "VicoHome token for region %s, endpoint host %s", region, host
        )
        return auth

    async def _async_vicohome_request(
        self,
        device: BirdfyDevice,
        path: str,
        extra: dict[str, Any] | None = None,
        region: str | None = None,
    ) -> dict[str, Any]:
        """POST to the VicoHome API for one camera; retries once with a fresh token."""
        serial = device.vicohome_serial
        if not serial:
            raise BirdfyError(
                "This camera has no VicoHome serial number",
                category="missing_vicohome_serial",
            )
        for attempt in (1, 2):
            auth = await self._async_vicohome_auth(region)
            payload: dict[str, Any] = {
                "requestId": str(uuid.uuid4()),
                "language": auth["language"],
                "countryNo": auth["country"],
                "serialNumber": serial,
                "app": VICOHOME_APP,
                **(extra or {}),
            }
            headers = {
                "Authorization": auth["token"],
                "Accept": "application/json",
                "Content-Type": "application/json",
                "X-Nvs-A4x-Region": auth.get("region") or self._region,
            }
            try:
                async with self._session.post(
                    f"{auth['endpoint']}{path}",
                    json=payload,
                    headers=headers,
                    timeout=REQUEST_TIMEOUT,
                    allow_redirects=False,
                ) as resp:
                    status = resp.status
                    data = await resp.json(content_type=None) if status == 200 else None
            except (aiohttp.ClientError, TimeoutError, ValueError) as err:
                raise BirdfyError(
                    f"VicoHome request failed: {type(err).__name__}",
                    category="request_failed",
                    code=type(err).__name__,
                ) from err
            ok = status == 200 and isinstance(data, dict) and data.get("result") == 0
            if ok:
                # Some calls (e.g. wakeupDevice) answer without a data object.
                return data["data"] if isinstance(data.get("data"), dict) else {}
            _LOGGER.debug(
                "VicoHome %s not usable: HTTP %s, result=%s, region=%s, "
                "endpoint host=%s, product=%s",
                path,
                status,
                data.get("result") if isinstance(data, dict) else None,
                auth.get("region"),
                urlsplit(auth["endpoint"]).hostname,
                device.product_code,
            )
            # The token may have expired; get a new one for this region.
            if isinstance(self._vico, dict):
                self._vico.pop(auth.get("region") or self._region, None)
            if attempt == 1 and (status == 401 or (status == 200 and not ok)):
                continue
            break
        result = data.get("result") if isinstance(data, dict) else None
        raise BirdfyError(
            f"VicoHome rejected {path} (HTTP {status})",
            category="rejected",
            code=(
                result
                if isinstance(result, (int, float)) and not isinstance(result, bool)
                else None
            ),
            http_status=status,
        )

    async def _async_vicohome_status(self, device: BirdfyDevice) -> BirdfyStatusResult:
        # A device registered in a different region than the account login
        # (e.g. productCode M16: login eu-west-1, device us-east-1) is not
        # known to the login region's VicoHome shard and is rejected there
        # (result -2132). Keep the current route first, then try the
        # device's own region.
        preferred = getattr(self, "_vico_region_by_serial", {}).get(device.serial)
        regions = [preferred or self._region]
        for candidate in (self._region, device.device_region):
            if candidate and candidate not in regions:
                regions.append(candidate)
        attempts: list[StatusRouteAttempt] = []
        data = None
        last_err: BirdfyError | None = None
        for region in regions:
            try:
                data = await self._async_vicohome_request(
                    device, "/device/selectsingledevice", region=region
                )
            except BirdfyError as err:
                last_err = err
                attempts.append(
                    StatusRouteAttempt(
                        route="vicohome",
                        region=region,
                        result="error",
                        category=err.category or "error",
                        code=err.code,
                        http_status=err.http_status,
                    )
                )
                _LOGGER.debug(
                    "VicoHome status via region %s failed: %s", region, err
                )
            else:
                attempts.append(
                    StatusRouteAttempt(
                        route="vicohome", region=region, result="ok", code=0
                    )
                )
                _LOGGER.debug(
                    "VicoHome status ok via region %s (product %s)",
                    region,
                    device.product_code,
                )
                if not hasattr(self, "_vico_region_by_serial"):
                    self._vico_region_by_serial = {}
                self._vico_region_by_serial[device.serial] = region
                break
        if data is None:
            assert last_err is not None
            last_err.status_route = "vicohome"
            last_err.status_attempts = attempts
            raise last_err
        battery, rssi, online = (
            data.get("batteryLevel"),
            data.get("signalStrength"),
            data.get("online"),
        )
        _LOGGER.debug(
            "VicoHome status fields: %s", _shape({k: data.get(k) for k in ("isCharging",)})
        )
        charging = data.get("isCharging")
        if type(charging) is int and charging in (0, 1):
            charging = bool(charging)
        return BirdfyStatusResult(
            status=BirdfyStatus(
                battery=battery if type(battery) is int and 0 <= battery <= 100 else None,
                charging=charging if isinstance(charging, bool) else None,
                wifi_signal=rssi if type(rssi) is int and -127 <= rssi < 0 else None,
                connected=bool(online) if online in (0, 1) and type(online) is int else None,
            ),
            route="vicohome",
            attempts=attempts,
            fields=[
                key
                for key in ("batteryLevel", "isCharging", "signalStrength", "online")
                if key in data
            ]
            # Names only: shows whether this route says when the camera last reported.
            + sorted(key for key in map(str, data) if re.search(r"time|date|last", key, re.I))[:20],
        )

    async def async_vicohome_ticket(self, device: BirdfyDevice) -> dict[str, Any]:
        """Short-lived WebRTC ticket for the live card (never stored or logged)."""
        # Same region fallback as status: a device registered in another
        # region than the account login is only known to that region's
        # VicoHome shard.
        preferred = getattr(self, "_vico_region_by_serial", {}).get(device.serial)
        regions = [preferred or self._region]
        for candidate in (self._region, device.device_region):
            if candidate and candidate not in regions:
                regions.append(candidate)
        data = None
        last_err: BirdfyError | None = None
        for region in regions:
            # Battery cameras fall asleep between sessions; wake the camera
            # first, like the VicoHome apps do, or the signaling server
            # hangs up.
            try:
                await self._async_vicohome_request(
                    device, "/device/wakeupDevice", region=region
                )
            except BirdfyError as err:
                _LOGGER.debug("VicoHome wake-up failed: %s", err)
            else:
                _LOGGER.debug("VicoHome wake-up sent to %s", device.name)
                await asyncio.sleep(VICOHOME_WAKE_DELAY)
            # The ticket must be the classic one: with
            # "supportUnlimitedWebsocket" VicoHome answers with a ticket
            # for a different signaling protocol.
            try:
                data = await self._async_vicohome_request(
                    device,
                    "/device/getWebrtcTicket",
                    {"verifyDormancyStatus": True},
                    region=region,
                )
            except BirdfyError as err:
                last_err = err
                _LOGGER.debug(
                    "VicoHome ticket via region %s failed: %s", region, err
                )
                continue
            if not hasattr(self, "_vico_region_by_serial"):
                self._vico_region_by_serial = {}
            self._vico_region_by_serial[device.serial] = region
            break
        if data is None:
            assert last_err is not None
            raise last_err
        # Field names and types only, never values.
        _LOGGER.debug("VicoHome ticket fields: %s", _shape(data))
        # Timing and limit settings only (plain numbers, no ids or tokens).
        _LOGGER.debug(
            "VicoHome ticket settings: %s",
            {
                k: data.get(k)
                for k in (
                    "signalPingInterval",
                    "maxAllocationLimit",
                    "appStopLiveTimeout",
                    "deviceSleepTimeout",
                )
                if type(data.get(k)) is int
            },
        )
        ticket = {k: data[k] for k in VICOHOME_TICKET_FIELDS if k in data}
        if not ticket.get("signalServer") or not ticket.get("iceServer"):
            raise BirdfyLiveError("No WebRTC ticket in the VicoHome response")
        return ticket

    # --- Live view (WebRTC through the Birdfy relay, as the Birdfy web app does) ---

    async def async_live_agora(self, serial: str, sensor: int) -> dict[str, str] | None:
        """Start a live session the Birdfy web app way and return Agora join data.

        Returns None if the cloud hands out its relay instead (play that through
        the camera entity). The token is short-lived and goes straight to the
        requesting browser; it is never stored or logged.
        """
        data = await self._request(
            "POST",
            f"https://{self._region}-api2.nvts.co/devices/{serial}/play",
            json_body={
                "serialNumber": serial,
                "callType": 0,
                "sensorId": sensor,
                "provider": "AGORA_WEBRTC",
                "mediaBackendVersion": MEDIA_BACKEND,
            },
        )
        data = _unwrap(data) if isinstance(data, dict) else {}
        provider = data.get("provider")
        _LOGGER.debug("Live card session (lens %s): provider=%s param=%s", sensor, provider, _shape(data.get("param")))
        if provider not in AGORA_PROVIDERS:
            return None
        param = data.get("param")
        if isinstance(param, str):
            try:
                param = json.loads(param)
            except ValueError:
                param = None
        first = param[0] if isinstance(param, list) and param else param
        if not isinstance(first, dict) or not first.get("channel"):
            raise BirdfyLiveError(f"No Agora channel in the {provider} response")
        return {
            "app_id": AGORA_APP_ID,
            "channel": str(first["channel"]),
            "token": str(first.get("token") or ""),
            "provider": str(provider),
        }

    async def async_live_start(self, serial: str, sensor: int) -> str:
        """Ask the camera for a live session; returns the relay session key.

        The Birdfy web app asks for AGORA_WEBRTC and the cloud normally answers
        with its own relay (NV_RELAY), which Home Assistant can play. Some
        accounts get an Agora session instead; then ask for the relay
        explicitly once before giving up.
        """
        provider = None
        for requested in ("AGORA_WEBRTC", "NV_RELAY"):
            data = await self._request(
                "POST",
                f"https://{self._region}-api2.netvue.co/devices/{serial}/play",
                json_body={
                    "serialNumber": serial,
                    "callType": 0,
                    "sensorId": sensor,
                    "provider": requested,
                    "mediaBackendVersion": MEDIA_BACKEND,
                },
            )
            data = _unwrap(data) if isinstance(data, dict) else {}
            provider = data.get("provider")
            session_key = data.get("sessionKey")
            if provider == "NV_RELAY" and session_key:
                _LOGGER.debug("Live view over the relay (lens %s, asked for %s)", sensor, requested)
                return str(session_key)
            _LOGGER.debug(
                "Live start not usable (asked for %s): provider=%s keys=%s param=%s",
                requested,
                provider,
                sorted(data.keys()),
                _shape(data.get("param")),
            )
        raise BirdfyLiveUnsupported(
            f"Birdfy offers this camera's live view only over {provider or 'an unknown provider'}, "
            "which Home Assistant can't play"
        )

    async def async_live_open(
        self, serial: str, sensor: int, session_key: str, external_id: str, offer: str
    ) -> str:
        """Send the WebRTC offer to the relay; returns the SDP answer."""
        data = await self._request(
            "POST",
            f"{PLAY_API}/devices/{serial}/play",
            json_body={
                "serialNumber": serial,
                "provider": "NV_RELAY",
                "mediaBackendVersion": MEDIA_BACKEND,
                "callType": 0,
                "sensorId": sensor,
                "sessionKey": session_key,
                "rtcAction": "open",
                "rtcClient": "web-client",
                "externalSessionId": external_id,
                "offer": offer,
            },
        )
        data = _unwrap(data) if isinstance(data, dict) else {}
        answer = data.get("rtcAnswer")
        if not isinstance(answer, str) or not answer.startswith("v=0"):
            _LOGGER.debug("No SDP answer; response keys: %s", sorted(data.keys()))
            raise BirdfyLiveError("The relay did not return an answer")
        return answer

    async def async_live_close(
        self, serial: str, sensor: int, session_key: str, external_id: str
    ) -> None:
        """Close a live session."""
        await self._request(
            "POST",
            f"{PLAY_API}/devices/{serial}/play",
            json_body={
                "serialNumber": serial,
                "provider": "NV_RELAY",
                "mediaBackendVersion": MEDIA_BACKEND,
                "callType": 0,
                "sensorId": sensor,
                "sessionKey": session_key,
                "rtcAction": "close",
                "rtcClient": "web-client",
                "externalSessionId": external_id,
            },
        )
