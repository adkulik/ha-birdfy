"""Visit recap, species collage and life list for the dashboard cards.

Built on demand from the stored visit history, for one camera or several
cameras together, so nothing large has to live in entity attributes.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from datetime import date, datetime, timedelta
import re
from typing import Any

from homeassistant.util import dt as dt_util

from .history import _names, _species_labels
from .species import art_name, load_art, translate

PERIODS = (
    "today", "yesterday", "this_week", "last_7_days", "this_month", "last_30_days",
    "last_month", "this_year", "all",
)
_MONTH = re.compile(r"([0-9]{4})-(0[1-9]|1[0-2])")
_YEAR = re.compile(r"[0-9]{4}")
# Years a month or year period may name (the end of 9999 is not a date).
_FIRST_YEAR, _LAST_YEAR = 1970, 9998


class _Names:
    """Species names of a visit's labels, worked out once per set of labels."""

    def __init__(self, language: str) -> None:
        self._language = language
        self._known: dict[tuple[str, ...], frozenset[str]] = {}

    def __call__(self, labels: list[str]) -> frozenset[str]:
        key = tuple(labels)
        if (names := self._known.get(key)) is None:
            names = self._known[key] = frozenset(_names(labels, self._language))
        return names


def _month_start(day: date, months_back: int = 0) -> date:
    index = day.year * 12 + day.month - 1 - months_back
    return date(index // 12, index % 12 + 1, 1)


def period_range(period: str, today: date, first_weekday: int = 0) -> tuple[date | None, date | None]:
    """First day and the day after the last day of a period (None: unbounded).

    A period is one of PERIODS, a month ("2026-11") or a year ("2026").
    ``first_weekday`` is 0 for Monday to 6 for Sunday.
    """
    if period == "today":
        return today, today + timedelta(days=1)
    if period == "yesterday":
        return today - timedelta(days=1), today
    if period == "this_week":
        start = today - timedelta(days=(today.weekday() - first_weekday) % 7)
        return start, start + timedelta(days=7)
    if period in ("last_7_days", "last_30_days"):  # today included
        return today - timedelta(days=6 if period == "last_7_days" else 29), today + timedelta(days=1)
    if period == "this_month":
        return _month_start(today), _month_start(today, -1)
    if period == "last_month":
        return _month_start(today, 1), _month_start(today)
    if period == "this_year":
        return date(today.year, 1, 1), date(today.year + 1, 1, 1)
    if period == "all":
        return None, None
    if (month := _MONTH.fullmatch(period)) and _FIRST_YEAR <= int(month[1]) <= _LAST_YEAR:
        start = date(int(month[1]), int(month[2]), 1)
        return start, _month_start(start, -1)
    if _YEAR.fullmatch(period) and _FIRST_YEAR <= int(period) <= _LAST_YEAR:
        return date(int(period), 1, 1), date(int(period) + 1, 1, 1)
    raise ValueError(f"Unknown period: {period}")


def build_recap(
    visits: Iterable[dict[str, Any]],
    language: str,
    period: str,
    first_weekday: int = 0,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Count the visits, species and active days of a period.

    Each visit counts once, and each species once per visit, as in the
    statistics. A species is new in a period when the history saw it first
    there; nothing is new in the period the history starts in, because what
    came before it is unknown. Visits may come in any order.
    """
    names_of = _Names(language)
    today = dt_util.as_local(now or dt_util.now()).date()
    start, end = period_range(period, today, first_weekday)
    count = 0
    species: Counter[str] = Counter()
    days: set[date] = set()
    first_seen: dict[str, date] = {}
    hours = [0] * 24
    unidentified = 0
    today_visits = 0
    today_species: set[str] = set()
    months: set[str] = set()
    earliest: date | None = None
    for visit in visits:
        moment = dt_util.as_local(dt_util.utc_from_timestamp(visit["timestamp"]))
        day = moment.date()
        names = names_of(visit["species"])
        earliest = day if earliest is None else min(earliest, day)
        months.add(day.isoformat()[:7])
        for name in names:
            if name not in first_seen or day < first_seen[name]:
                first_seen[name] = day
        if day == today:
            today_visits += 1
            today_species |= names
        if (start is None or day >= start) and (end is None or day < end):
            count += 1
            days.add(day)
            hours[moment.hour] += 1
            species.update(names)
            unidentified += not names

    def new_between(first: date | None, after: date | None) -> list[str]:
        if first is None or earliest is None or earliest >= first:
            return []
        found = [
            name for name, seen in first_seen.items()
            if seen >= first and (after is None or seen < after)
        ]
        return sorted(found, key=lambda name: (first_seen[name], name))

    return {
        "period": period,
        "start": start.isoformat() if start else None,
        # The last day of the period, for display.
        "end": (end - timedelta(days=1)).isoformat() if end else None,
        "visits": count,
        "species_count": len(species),
        "unidentified_visits": unidentified,
        "active_days": len(days),
        "species": dict(sorted(species.items(), key=lambda item: (-item[1], item[0]))),
        # Visits per local hour of the day, 0 to 23.
        "hours": hours,
        "new_species": new_between(start, end),
        "today": {
            "visits": today_visits,
            "species_count": len(today_species),
            "new_species": new_between(today, today + timedelta(days=1)),
        },
        "earliest_visit": earliest.isoformat() if earliest else None,
        "months": sorted(months, reverse=True),
        "years": sorted({month[:4] for month in months}, reverse=True),
    }


def build_collage(
    visits: Iterable[tuple[str, str, dict[str, Any]]],
    language: str,
    period: str,
    first_weekday: int = 0,
    now: datetime | None = None,
) -> dict[str, Any]:
    """The species of a period with their illustration, visits and latest visit.

    Visits come as (camera serial, event ID, visit). Reads the illustration
    list from disk the first time: run in an executor.
    """
    load_art()
    today = dt_util.as_local(now or dt_util.now()).date()
    start, end = period_range(period, today, first_weekday)
    found: dict[str, dict[str, Any]] = {}
    months: set[str] = set()
    count = 0
    for serial, event_id, visit in visits:
        day = dt_util.as_local(dt_util.utc_from_timestamp(visit["timestamp"])).date()
        months.add(day.isoformat()[:7])
        if (start is not None and day < start) or (end is not None and day >= end):
            continue
        count += 1
        # Each species once per visit, as in the statistics.
        for name, english in {translate(label, language): label for label in _species_labels(visit["species"])}.items():
            entry = found.setdefault(name, {"species": name, "art": None, "visits": 0, "last": 0.0})
            entry["visits"] += 1
            entry["art"] = entry["art"] or art_name(english)
            if visit["timestamp"] >= entry["last"]:
                entry.update(last=visit["timestamp"], serial=serial, event_id=event_id)
    return {
        "period": period,
        "start": start.isoformat() if start else None,
        "end": (end - timedelta(days=1)).isoformat() if end else None,
        "visits": count,
        "species": [
            {
                "species": entry["species"],
                "art": entry["art"],
                "visits": entry["visits"],
                "last_seen": dt_util.utc_from_timestamp(entry["last"]).isoformat(),
                "last_visit": {"serial": entry["serial"], "id": entry["event_id"]},
            }
            for entry in sorted(found.values(), key=lambda entry: (-entry["visits"], entry["species"]))
        ],
        "months": sorted(months, reverse=True),
        "years": sorted({month[:4] for month in months}, reverse=True),
    }


def build_life_list(visits: Iterable[dict[str, Any]], language: str) -> list[dict[str, Any]]:
    """Every species in the history, with its visits and first and last sighting.

    Ordered by first sighting, so the list reads like a birder's life list.
    """
    names_of = _Names(language)
    found: dict[str, dict[str, Any]] = {}
    for visit in visits:
        stamp = visit["timestamp"]
        for name in names_of(visit["species"]):
            entry = found.setdefault(name, {"species": name, "visits": 0, "first": stamp, "last": stamp})
            entry["visits"] += 1
            entry["first"] = min(entry["first"], stamp)
            entry["last"] = max(entry["last"], stamp)
    return [
        {
            "species": entry["species"],
            "visits": entry["visits"],
            "first_seen": dt_util.utc_from_timestamp(entry["first"]).isoformat(),
            "last_seen": dt_util.utc_from_timestamp(entry["last"]).isoformat(),
        }
        for entry in sorted(found.values(), key=lambda entry: (entry["first"], entry["species"]))
    ]
