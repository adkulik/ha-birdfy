"""Remove the one-time jump an import of earlier visits leaves in long-term statistics.

Home Assistant counts every increase of a total as new visits. When an import adds
visits to a total it has already recorded, the imported visits appear as one jump at
the moment the sensor first shows the new total. The correction subtracts them from the
recorded sum, the same adjustment as "Adjust sum" in Developer tools > Statistics.

Everything is read from the recorder rather than remembered:
- The jump is the first number the sensor recorded after the import started. It is
  counted in the first compiled 5-minute period at or after that moment.
- That period's sum without any correction is recomputed from the recorded states and
  the statistics before it, the way Home Assistant compiles it. The recorded sum then
  shows whether the correction is still to do (equal), done (lower by the imported
  visits) or changed in some other way (left alone). Nothing has to be saved before
  adjusting, so a restart or a failed save can never lead to a second adjustment.
- In one run of Home Assistant an adjustment is queued once. It is queued again only
  after a restart, when the recorder shows it was lost.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import math
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import DOMAIN

_PERIOD = timedelta(minutes=5)
# A period has been compiled this long after it began.
_SETTLE = _PERIOD + timedelta(minutes=1)
# Statistics or a queued adjustment late by more than this are not waited for.
_WAIT = timedelta(hours=1)
# A total never recorded by then (a disabled or excluded sensor) has no statistics.
_NEVER_SHOWN = timedelta(days=1)
# Kept this long while the recorder is not running, in case it failed to start.
_NO_RECORDER = timedelta(days=7)
# Sums are floats; visits are whole numbers.
_TOLERANCE = 0.5
_EPOCH = datetime(2000, 1, 1, tzinfo=UTC)


def _period_start(moment: datetime) -> datetime:
    return moment.replace(minute=moment.minute - moment.minute % 5, second=0, microsecond=0)


def _number(state: Any) -> float | None:
    try:
        value = float(state.state)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _queued(hass: HomeAssistant) -> dict[tuple[str, float], datetime]:
    """Adjustments queued in this run of Home Assistant (kept across reloads)."""
    return hass.data.setdefault(f"{DOMAIN}_queued_corrections", {})


async def async_correct_imports(
    hass: HomeAssistant, statistic_id: str, corrections: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Check the oldest correction (with any whose jump is in the same period).

    Returns the corrections that are settled and can be dropped.
    """
    now = dt_util.utcnow()
    first = corrections[0]
    finished = dt_util.utc_from_timestamp(first["finished"])
    if "recorder" not in hass.config.components:
        return [c for c in corrections if now >= dt_util.utc_from_timestamp(c["finished"]) + _NO_RECORDER]
    if now < finished + _SETTLE:
        return []
    # Imported only with the recorder in use.
    from homeassistant.components.recorder import get_instance  # noqa: PLC0415
    from homeassistant.components.recorder.history import (  # noqa: PLC0415
        state_changes_during_period,
    )
    from homeassistant.components.recorder.statistics import (  # noqa: PLC0415
        get_metadata,
        statistics_during_period,
    )

    instance = get_instance(hass)

    async def rows(begin: datetime, end: datetime | None, period: str = "5minute") -> list[dict[str, Any]]:
        result = await instance.async_add_executor_job(
            statistics_during_period, hass, begin, end, {statistic_id}, period, None, {"sum", "state"}
        )
        return result.get(statistic_id, [])

    # States from just before the earliest import, including the one in effect then.
    start = dt_util.utc_from_timestamp(min(c["since"] for c in corrections)) - _PERIOD
    states = (
        await instance.async_add_executor_job(
            state_changes_during_period, hass, start, None, statistic_id, True, False, None, True
        )
    ).get(statistic_id, [])
    changes = [(state.last_updated, _number(state)) for state in states]
    numbers = [(moment, value) for moment, value in changes if value is not None]

    def jump(correction: dict[str, Any]) -> tuple[datetime, float] | None:
        since = dt_util.utc_from_timestamp(correction["since"])
        return next(((moment, value) for moment, value in numbers if moment >= since), None)

    if (found := jump(first)) is None:
        return [first] if now >= finished + _NEVER_SHOWN else []
    # The first compiled period at or after the jump (a later one if Home Assistant was
    # off when the jump's own period should have been compiled).
    later = await rows(_period_start(found[0]), None)
    if not later:
        return [first] if now >= found[0] + _NEVER_SHOWN else []
    row = later[0]
    target = dt_util.utc_from_timestamp(row["start"])

    # The statistics row Home Assistant started this period from: the latest before it.
    if not (earlier := await rows(target - timedelta(days=1), target)):
        # Further back: from the latest hourly row before this hour on (later hours may
        # not have one). This hour's own row may already include the jump.
        hourly = await rows(_EPOCH, target.replace(minute=0), "hour")
        earlier = await rows(dt_util.utc_from_timestamp(hourly[-1]["start"]) if hourly else _EPOCH, target)
        if hourly and not earlier:
            # Its 5-minute rows were purged: what this period started from is unknown.
            return [first]
    # The period's values: the state in effect when it began, then its changes.
    at_start = next((value for moment, value in reversed(changes) if moment < target), None)
    starting = [at_start] if at_start is not None else []
    values = starting + [value for moment, value in numbers if target <= moment < target + _PERIOD]
    if earlier:
        base_sum, base = earlier[-1].get("sum") or 0.0, earlier[-1].get("state")
        if base is None:
            return [first]
    elif values:
        # Statistics that began in this period start from its first number.
        base_sum, base = 0.0, values[0]
    else:
        return [first]
    values = [base, *values]
    if any(new < old for old, new in zip(values, values[1:], strict=False)):
        return [first]  # the total went down: not something to correct
    unadjusted = base_sum + values[-1] - base

    # Every correction whose jump is counted in this period is settled together.
    group, settled = [], []
    for correction in corrections:
        if (other := jump(correction)) is None or other[0] >= target + _PERIOD:
            continue
        if earlier:
            before = [value for moment, value in numbers if moment < other[0]]
            previous = max(before[-1], base) if before else base
        elif other[0] >= target:
            # Without earlier statistics, only a number before the jump among this
            # period's own values was a starting point; otherwise the imported total was.
            inputs = starting + [value for moment, value in numbers if target <= moment < other[0]]
            previous = inputs[-1] if inputs else None
        else:
            # The jump came before the period the statistics began in: never counted.
            previous = None
        # Only a jump Home Assistant counted, of at least this size, is corrected.
        if previous is None or other[1] - previous < correction["amount"] - _TOLERANCE:
            settled.append(correction)
        else:
            group.append(correction)
    if not group:
        return settled or [first]
    amount = sum(c["amount"] for c in group)

    key = (statistic_id, target.timestamp())
    queued = _queued(hass)
    if abs(row["sum"] - unadjusted + amount) < _TOLERANCE:
        queued.pop(key, None)
        return settled + group
    if abs(row["sum"] - unadjusted) >= _TOLERANCE:
        # Changed in some other way, for example by hand: leave it.
        return settled + group
    if key in queued:
        # Queued in this run and not written yet: never queue it twice.
        return settled + group if now >= queued[key] + _WAIT else settled
    metadata = await instance.async_add_executor_job(
        lambda: get_metadata(hass, statistic_ids={statistic_id})
    )
    if statistic_id not in metadata:
        return settled + group
    instance.async_adjust_statistics(
        statistic_id, target, -amount, metadata[statistic_id][1]["unit_of_measurement"]
    )
    queued[key] = now
    return settled
