"""Parse Solcast (BJReplay ha-solcast-solar) forecast attributes.

The daily forecast sensors expose a ``detailedForecast`` attribute: a list of
30-minute entries ``{"period_start": ISO-8601 with offset, "pv_estimate": kW,
"pv_estimate10": kW, "pv_estimate90": kW}`` where the values are average power
(kW) over the period.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta, timezone
from typing import Any

VALID_FIELDS = ("pv_estimate", "pv_estimate10", "pv_estimate90")


def parse_detailed_forecast(
    entries: Iterable[Mapping[str, Any]] | None,
    field: str = "pv_estimate",
) -> dict[datetime, float]:
    """Return {slot start (UTC): average kW}. Malformed entries are skipped."""
    if field not in VALID_FIELDS:
        raise ValueError(f"field must be one of {VALID_FIELDS}")
    result: dict[datetime, float] = {}
    for entry in entries or []:
        try:
            start = entry["period_start"]
            if isinstance(start, str):
                start = datetime.fromisoformat(start)
            if start.tzinfo is None:
                continue  # cannot place an offset-less timestamp reliably
            value = float(entry[field])
        except (KeyError, TypeError, ValueError):
            continue
        result[start.astimezone(timezone.utc)] = max(0.0, value)
    return result


def merge_forecasts(*series: dict[datetime, float]) -> dict[datetime, float]:
    merged: dict[datetime, float] = {}
    for item in series:
        merged.update(item)
    return merged


def expand_hourly(hourly: dict[datetime, float]) -> dict[datetime, float]:
    """Turn hourly average-kW entries into half-hourly ones (each hour covers two)."""
    out: dict[datetime, float] = {}
    for start, kw in hourly.items():
        out[start] = kw
        out[start + timedelta(minutes=30)] = kw
    return out


def pv_for_slots(
    forecast: dict[datetime, float], starts: list[datetime]
) -> tuple[list[float], int]:
    """Look up kW for each slot start. Returns (values, number of missing slots).

    Solcast periods are 30 minutes long, so each plan slot takes the value of the
    forecast period that contains it (a 30-minute average held across the six
    5-minute slots). Missing slots are treated as 0 kW (conservative: no solar
    assumed).
    """
    values: list[float] = []
    missing = 0
    for start in starts:
        utc = start.astimezone(timezone.utc)
        key = utc.replace(minute=(utc.minute // 30) * 30, second=0, microsecond=0)
        if key in forecast:
            values.append(forecast[key])
        else:
            values.append(0.0)
            missing += 1
    return values, missing
