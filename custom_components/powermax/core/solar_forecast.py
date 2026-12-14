"""Turn Forecast.Solar energy-per-period data into per-slot average power.

Forecast.Solar's ``watt_hours_period`` maps a timestamp to the energy (Wh)
produced over the period *from the previous timestamp to that timestamp*
(https://doc.forecast.solar/api:estimate). Timestamps are not evenly spaced:
the free tier is hourly, with extra points at sunrise and sunset. Each period's
energy is spread evenly over the period (a constant average power), and each
plan slot takes the time-weighted average of the periods it overlaps.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta, timezone

# (period start, period end, average kW), UTC, sorted by start
Period = tuple[datetime, datetime, float]


def parse_wh_period(
    wh_period: Mapping[datetime | str, float] | None,
    default_tz: timezone | None = None,
) -> list[Period]:
    """Convert {period-end timestamp: Wh} to periods. Malformed entries are skipped.

    The first timestamp has no known period start, so it only serves as the
    start of the second period. Timestamps without an offset are read in
    ``default_tz``, UTC if not given: the Home Assistant integration's client
    requests ``time=utc`` from the API.
    """
    points: list[tuple[datetime, float]] = []
    for key, value in (wh_period or {}).items():
        try:
            ts = datetime.fromisoformat(key) if isinstance(key, str) else key
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=default_tz or timezone.utc)
            points.append((ts.astimezone(timezone.utc), max(0.0, float(value))))
        except (TypeError, ValueError, AttributeError):
            continue
    points.sort(key=lambda p: p[0])

    periods: list[Period] = []
    for (prev_ts, _), (ts, wh) in zip(points, points[1:]):
        hours = (ts - prev_ts).total_seconds() / 3600.0
        if hours <= 0:
            continue
        periods.append((prev_ts, ts, wh / 1000.0 / hours))
    return periods


def pv_for_slots(
    periods: list[Period], starts: list[datetime], slot_minutes: int
) -> tuple[list[float], int]:
    """Average kW for each slot. Returns (values, number of slots with no data).

    A slot not fully covered by forecast periods counts as missing, and the
    uncovered part is treated as 0 kW (conservative: no solar assumed).
    """
    values: list[float] = []
    missing = 0
    span = timedelta(minutes=slot_minutes)
    idx = 0
    for start in starts:
        s = start.astimezone(timezone.utc)
        e = s + span
        while idx < len(periods) and periods[idx][1] <= s:
            idx += 1  # periods are sorted; skip those entirely before this slot
        covered = 0.0
        energy = 0.0
        j = idx
        while j < len(periods) and periods[j][0] < e:
            p_start, p_end, kw = periods[j]
            overlap = (min(e, p_end) - max(s, p_start)).total_seconds()
            if overlap > 0:
                covered += overlap
                energy += kw * overlap
            j += 1
        values.append(energy / span.total_seconds())
        if covered < span.total_seconds() - 1e-6:
            missing += 1
    return values, missing
