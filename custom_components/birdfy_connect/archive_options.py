"""What the photo and video settings pages show and check before saving.

Kept apart from the options flow: free space, the network storage that can be
chosen, what new limits or Delete saved media would remove, and whether Birdfy
Local Archive (the companion integration) is saving the same media.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from datetime import timedelta
import logging
import os
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers.selector import (
    BooleanSelector,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)
from homeassistant.util import dt as dt_util

from . import archive_storage as storage
from .const import (
    ARCHIVE_DEFAULTS,
    CONF_SAVE_ANIMALS,
    CONF_SAVE_MOTION,
    STOP_FREE_SPACE,
)

_LOGGER = logging.getLogger(__name__)

GIB = 1024**3
COMPANION_DOMAIN = "birdfy_archive"
# The media folder itself in the location list (never a share's name).
LOCAL = "/media"
DAY_CHOICES = ["7", "14", "30", "60", "90", "180", "365", "730", "0"]
LIMIT_CHOICES = ["1", "2", "5", "10", "20", "50", "100", "200", "500", "0"]


def keys(kind: str) -> dict[str, str]:
    """The option names of one kind of media."""
    return {
        "save": f"save_{kind}s",
        "location": f"{kind}_location",
        "days": f"{kind}_days",
        "limit": f"{kind}_limit_gb",
    }


def belongs(key: str, kind: str) -> bool:
    """An option shown on the photo or video page."""
    return key in keys(kind).values() or (kind == "photo" and key in (CONF_SAVE_MOTION, CONF_SAVE_ANIMALS))


def current(options: Mapping[str, Any]) -> dict[str, Any]:
    """The options with the archive's defaults filled in."""
    return {**ARCHIVE_DEFAULTS, **options}


def root(kind: str, location: str) -> Any:
    return storage.archive_root(kind, location or None)


def extensions(kind: str) -> frozenset[str]:
    return storage.VIDEO_EXTENSIONS if kind == "video" else storage.PHOTO_EXTENSIONS


def cutoff(days: int) -> str | None:
    return (dt_util.now().date() - timedelta(days=days - 1)).isoformat() if days else None


def _choice(value: Any, choices: list[str]) -> str:
    try:
        text = f"{float(value):g}"
    except (TypeError, ValueError):
        return choices[0]
    return text if text in choices else choices[0]


def parse(kind: str, settings: Mapping[str, Any], submitted: Mapping[str, Any]) -> dict[str, Any]:
    """The submitted page as options; raises ValueError for anything not offered."""
    names = keys(kind)
    result = dict(settings)
    for key in (names["save"], CONF_SAVE_MOTION, CONF_SAVE_ANIMALS):
        if key in submitted:
            result[key] = bool(submitted[key])
    location = submitted.get(names["location"], LOCAL)
    location = "" if location == LOCAL else location
    if not isinstance(location, str) or not storage.valid_mount(location):
        raise ValueError("invalid location")
    days, limit = str(submitted.get(names["days"])), str(submitted.get(names["limit"]))
    if days not in DAY_CHOICES or limit not in LIMIT_CHOICES:
        raise ValueError("invalid limit")
    result.update({names["location"]: location, names["days"]: int(days), names["limit"]: int(limit)})
    return result


# Locations ---------------------------------------------------------------------------


def _mounted() -> dict[str, str]:
    """Network storage mounted in the media folder or /share, without probing it."""
    found: dict[str, str] = {}
    media = [str(storage.MEDIA).rstrip("/") + "/", os.path.realpath(storage.MEDIA).rstrip("/") + "/"]
    try:
        points = storage.mount_points()
    except OSError:
        return {}
    for point in points:
        for folder, usage in ((media[0], "media"), (media[1], "media"), ("/share/", "share")):
            name = point.removeprefix(folder)
            if point.startswith(folder) and _usable_name(name):
                if found.get(name) != "media":  # usable media storage wins
                    found[name] = usage
    return found


async def network_storage(hass: HomeAssistant) -> dict[str, str]:
    """Network storage set up in Home Assistant, by name, with its usage.

    The usage is "media", "share" or "backup"; only media storage is in the media
    folder, so only it can be chosen. Without a Supervisor, the mounts will do.
    """
    mounted = await hass.async_add_executor_job(_mounted)
    try:
        from homeassistant.components.hassio import get_supervisor_client  # noqa: PLC0415
        from homeassistant.helpers.hassio import is_hassio  # noqa: PLC0415

        if is_hassio(hass):
            info = await get_supervisor_client(hass).mounts.info()
            supervisor = {
                str(mount.name): str(getattr(mount.usage, "value", mount.usage))
                for mount in info.mounts if _usable_name(str(mount.name))
            }
            # Storage mounted in the media folder some other way (a USB drive, say) too.
            return {**{name: usage for name, usage in mounted.items() if usage == "media"}, **supervisor}
    except Exception as err:  # noqa: BLE001
        _LOGGER.debug("Network storage list unavailable: %s", type(err).__name__)
    return mounted


def _usable_name(name: str) -> bool:
    """A storage name that can hold the archive ("birdfy" is the archive's own folder)."""
    return name != "" and storage.valid_mount(name)


def free_space(path: Any) -> int | None:
    """Free bytes where an archive is saved, or None when that can't be read."""
    try:
        return storage.storage_free(path)
    except OSError:
        return None  # a share can stay listed as mounted while it no longer answers


def free_by_location(kind: str, mounts: Mapping[str, str]) -> dict[str, int | None]:
    names = [""] + [name for name, usage in mounts.items() if usage == "media"]
    return {name: free_space(root(kind, name)) for name in names}


size_text = storage.size_text


def schema(kind: str, settings: Mapping[str, Any], mounts: Mapping[str, str],
           free: Mapping[str, int | None], not_media: str = "not Media",
           local: str = "Home Assistant") -> vol.Schema:
    """The photo or video page."""
    names = keys(kind)
    location = settings[names["location"]]

    def label(name: str, title: str) -> str:
        space = free.get(name)
        return title if space is None else f"{title} · {size_text(space)}"

    options = [SelectOptionDict(value=LOCAL, label=label("", local))]
    for name, usage in sorted(mounts.items(), key=lambda item: (item[1] != "media", item[0].casefold())):
        options.append(SelectOptionDict(value=name, label=label(name, name) if usage == "media" else f"{name} ({not_media})"))
    if location and location not in mounts:
        options.append(SelectOptionDict(value=location, label=f"{location} (–)"))
    fields: dict[Any, Any] = {vol.Required(names["save"], default=bool(settings[names["save"]])): BooleanSelector()}
    if kind == "photo":
        fields[vol.Required(CONF_SAVE_MOTION, default=bool(settings[CONF_SAVE_MOTION]))] = BooleanSelector()
        fields[vol.Required(CONF_SAVE_ANIMALS, default=bool(settings[CONF_SAVE_ANIMALS]))] = BooleanSelector()
    fields.update({
        vol.Required(names["location"], default=location or LOCAL): SelectSelector(
            SelectSelectorConfig(options=options, mode=SelectSelectorMode.DROPDOWN)),
        vol.Required(names["days"], default=_choice(settings[names["days"]], DAY_CHOICES)): SelectSelector(
            SelectSelectorConfig(options=DAY_CHOICES, translation_key="archive_days",
                                 mode=SelectSelectorMode.DROPDOWN)),
        vol.Required(names["limit"], default=_choice(settings[names["limit"]], LIMIT_CHOICES)): SelectSelector(
            SelectSelectorConfig(options=LIMIT_CHOICES, translation_key="archive_limit",
                                 mode=SelectSelectorMode.DROPDOWN)),
    })
    return vol.Schema(fields)


def at_minimum(kind: str, settings: Mapping[str, Any]) -> bool:
    """Both limits still at, or below, the smallest starting values."""
    names = keys(kind)
    return (0 < settings[names["days"]] <= ARCHIVE_DEFAULTS[names["days"]]
            and 0 < settings[names["limit"]] <= ARCHIVE_DEFAULTS[names["limit"]])


# Checks before saving ----------------------------------------------------------------


def stricter(kind: str, settings: Mapping[str, Any], previous: Mapping[str, Any]) -> bool:
    """True when the limits are tighter than before, apply to another location, or
    start applying again (saving turned on: files may be there from before)."""
    names = keys(kind)
    if not settings[names["save"]]:
        return False  # the limits only apply while saving is on
    if not previous[names["save"]] or settings[names["location"]] != previous[names["location"]]:
        return True
    for key in (names["days"], names["limit"]):
        new, old = settings[key], previous[key]
        if new and (not old or new < old):
            return True
    return False


def deletion_preview(kind: str, settings: Mapping[str, Any], moving_from: Any = None, *,
                     cameras: Collection[str] | None = ()) -> tuple[int, int] | None:
    """Files and bytes the chosen limits would permanently delete; None if unreadable.

    With moving_from, the files being moved from there count too.
    """
    names = keys(kind)
    days, limit = settings[names["days"]], int(settings[names["limit"]] * GIB)
    if not days and not limit:
        return 0, 0
    path = root(kind, settings[names["location"]])
    try:
        if moving_from is not None:
            return storage.combined_preview([path, moving_from], extensions(kind), cutoff(days), limit, cameras=cameras)
        return storage.prune_preview(path, extensions(kind), cutoff(days), limit, cameras=cameras)
    except OSError:
        return None


def move_preview(kind: str, source: Any, location: str, *, cameras: Collection[str] | None = ()) -> dict[str, Any] | None:
    """What a move to the new location would take; None when there's nothing to move.

    {"unreadable": True} when the old location can't be read now.
    """
    try:
        count, size = storage.move_size(source, extensions(kind), cameras=cameras)
    except OSError:
        return {"unreadable": True}
    if not count:
        return None
    free = free_space(root(kind, location))
    return {"count": count, "size": size, "free": free,
            "room": free is not None and free >= size + STOP_FREE_SPACE}


def saved_amount(kind: str, settings: Mapping[str, Any], *, cameras: Collection[str] | None = (),
                 collection: bool = False) -> tuple[int, int, str, list[str]] | None:
    """What Delete saved media would remove for one kind: files, bytes, where and
    which (relative paths), so exactly those are deleted; None if unreadable. Only
    the Collection with collection=True."""
    path = root(kind, settings[keys(kind)["location"]])
    try:
        if storage._nothing_saved(path):
            return 0, 0, str(path), []
        files = (storage.collection_files(path, extensions(kind), cameras=cameras) if collection
                 else storage.archive_files(path, extensions(kind), cameras=cameras))
        found = storage._sizes(path, files)
    except OSError:
        return None
    return (len(found), sum(size for _, size in found), str(path),
            [file.relative_to(path).as_posix() for file, _ in found])


def companion_saving(hass: HomeAssistant, kind: str) -> bool:
    """Whether Birdfy Local Archive is set to save this kind of media too."""
    option = keys(kind)["save"]
    for entry in hass.config_entries.async_entries(COMPANION_DOMAIN):
        if entry.state is ConfigEntryState.LOADED and {**entry.data, **entry.options}.get(option) is True:
            return True
    return False
