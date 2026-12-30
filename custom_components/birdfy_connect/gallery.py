"""The gallery card's list of saved photos and videos, with its filters.

Built from the files actually saved, so nothing the limits deleted is ever shown, and
named from the archive's records of the visits (bird species from the visit history).
Files are shown through Home Assistant's media source, like the media browser.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
import unicodedata
from urllib.parse import quote

from . import archive_storage as storage

MEDIA_SOURCE = "media-source://media_source/local/"
# Filter values besides a species or an animal's name.
MOTION = "@motion"
UNIDENTIFIED = "@bird"


@dataclass(frozen=True)
class Visit:
    """What the gallery shows of a saved visit."""

    kind: str  # "bird", "animal" or "motion"
    names: tuple[str, ...]  # its species (translated), or the animal's name; none if unknown
    photos: tuple[str, ...] = ()  # names of its saved photos (without extension), for a clip's poster


@dataclass
class Source:
    """One Birdfy account's saved files of one kind."""

    root: Path
    photo_root: Path
    files: list[tuple[str, bool]]  # storage.gallery_files: place and whether it's in the Collection
    visits: Mapping[str, Visit]  # by "<camera>/<day>/<visit>"
    cameras: Mapping[str, str]  # camera folder -> serial


def visit_from_folder(folder: str) -> Visit:
    """A visit the archive has no record of, named from its folder ("HHMMSS_<label>_<id>")."""
    label = folder[7:-13]
    if label == "motion":
        return Visit("motion", ())
    if label == "animal" or label.startswith("animal_"):
        name = label[7:].replace("_", " ").strip()
        return Visit("animal", (name[:1].upper() + name[1:],) if name else ())
    if label == "bird":
        return Visit("bird", ())
    return Visit("bird", (label.replace("_", " "),))


def _tags(visit: Visit) -> list[str]:
    """The species filter values a visit matches."""
    if visit.kind == "motion":
        return [MOTION]
    if not visit.names:
        return [UNIDENTIFIED] if visit.kind == "bird" else []
    return list(visit.names)


def _order(name: str) -> str:
    """Alphabetical, accents aside ("Ökörszem" before "Robin")."""
    return unicodedata.normalize("NFKD", name).casefold()


def media_link(path: str | None, relative: str) -> str | None:
    """The media source ID of a file below an archive folder (storage.media_path)."""
    return None if path is None else MEDIA_SOURCE + quote(f"{path}/{relative}", safe="/")


def build_index(
    sources: Iterable[Source], *, video: bool, month: str = "", date: str = "", species: str = "",
    serial: str = "", motion: bool = True, animals: bool = True, offset: int = 0, limit: int = 24,
) -> dict[str, Any]:
    """One page of the gallery, newest first, and the choices its filters offer.

    Each filter's choices follow the filters before it (camera, month, date, then
    species), so a choice never leads to an empty page.
    """
    months: set[str] = set()
    dates: set[str] = set()
    birds: set[str] = set()
    animal_names: set[str] = set()
    cameras: set[str] = set()
    found_motion = found_unidentified = False
    matched: list[tuple[tuple[str, ...], str, bool, Source, Visit, str, str]] = []
    for source in sources:
        path = storage.media_path(source.root)
        if path is None:
            continue
        for relative, collected in source.files:
            camera, day, folder, name = relative.split("/")
            owner = source.cameras.get(camera)
            if owner is None:
                continue
            visit = source.visits.get(f"{camera}/{day}/{folder}") or visit_from_folder(folder)
            if (visit.kind == "motion" and not motion) or (visit.kind == "animal" and not animals):
                continue
            cameras.add(owner)
            if serial and owner != serial:
                continue
            months.add(day[:7])
            if month and not day.startswith(month):
                continue
            dates.add(day)
            if date and day != date:
                continue
            tags = _tags(visit)
            for tag in tags:
                if tag == MOTION:
                    found_motion = True
                elif tag == UNIDENTIFIED:
                    found_unidentified = True
                elif visit.kind == "animal":
                    animal_names.add(tag)
                else:
                    birds.add(tag)
            if species and species not in tags:
                continue
            matched.append(((day, folder[:6], camera, folder, name), relative, collected, source, visit, owner, path))
    matched.sort(key=lambda item: item[0], reverse=True)
    items = []
    unavailable = False
    for (day, time, *_), relative, collected, source, visit, owner, path in matched[offset:offset + limit]:
        item: dict[str, Any] = {
            "file": relative,
            "media_content_id": media_link(path, f"{storage.COLLECTION}/{relative}" if collected else relative),
            "collected": collected,
            "kind": visit.kind,
            "names": list(visit.names),
            "date": day,
            "time": f"{time[:2]}:{time[2:4]}",
            "serial": owner,
        }
        if video and visit.photos:
            try:
                picture = storage.poster(source.photo_root, relative.rsplit("/", 1)[0], visit.photos)
            except OSError:  # the photos' storage stopped answering: the clip is shown without one
                picture = None
                unavailable = True
            if picture is not None:
                item["poster_media_content_id"] = media_link(storage.media_path(source.photo_root), picture)
        items.append(item)
    return {
        "total": len(matched),
        "items": items,
        "months": sorted(months, reverse=True),
        "dates": sorted(dates, reverse=True),
        "species": sorted(birds, key=_order),
        "animals": sorted(animal_names, key=_order),
        "motion": found_motion,
        "unidentified": found_unidentified,
        "serials": sorted(cameras),
        "unavailable": unavailable,
    }
