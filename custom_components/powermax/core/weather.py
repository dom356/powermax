"""Today's weather summary for the dashboard (display only; nothing feeds the planner).

Inputs are a Home Assistant weather entity's daily and hourly forecasts plus today's
civil dawn / sunrise / sunset / dusk. Pure functions, so they are unit-tested.
"""

from __future__ import annotations

from datetime import date, datetime, timezone, tzinfo
from typing import Any


def _time(value: Any, tz: tzinfo) -> datetime | None:
    if isinstance(value, str) and value:
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(tz)


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out else None


def merge_hourly(
    seen: dict[str, dict[str, float | None]],
    hourly: list[dict[str, Any]],
    day: date,
    tz: tzinfo,
) -> dict[str, dict[str, float | None]]:
    """Fold today's hourly rows into ``seen`` (keyed by ISO hour).

    Hourly forecasts only start at the current hour, so hours already seen today are
    kept; newer rows replace older ones for the same hour.
    """
    out = dict(seen)
    for row in hourly or []:
        if not isinstance(row, dict):
            continue
        at = _time(row.get("datetime"), tz)
        if at is None or at.date() != day:
            continue
        cloud, temp = _num(row.get("cloud_coverage")), _num(row.get("temperature"))
        if cloud is not None and not 0 <= cloud <= 100:
            cloud = None
        if cloud is None and temp is None:
            continue
        key = at.replace(minute=0, second=0, microsecond=0).isoformat()
        prev = out.get(key, {})
        out[key] = {
            "cloud": cloud if cloud is not None else prev.get("cloud"),
            "temp": temp if temp is not None else prev.get("temp"),
        }
    return out


def summarize(
    *,
    day: date,
    tz: tzinfo,
    daily: list[dict[str, Any]] | None,
    hourly_seen: dict[str, dict[str, float | None]],
    sun: dict[str, datetime | None],
    current: dict[str, Any],
) -> dict[str, Any]:
    hours = sorted(
        ((_time(k, tz), v) for k, v in hourly_seen.items()), key=lambda item: item[0]
    )
    temps = [v["temp"] for _, v in hours if v.get("temp") is not None]

    high = low = None
    for row in daily or []:
        at = _time(row.get("datetime"), tz) if isinstance(row, dict) else None
        if at is not None and at.date() == day:
            high, low = _num(row.get("temperature")), _num(row.get("templow"))
            break
    if temps:  # fill what the daily forecast lacks (providers often drop today's low)
        high = high if high is not None else max(temps)
        low = low if low is not None else min(temps)

    dawn, dusk = sun.get("dawn"), sun.get("dusk")
    cloud_hours = []
    if dawn and dusk:
        first = dawn.astimezone(tz).replace(minute=0, second=0, microsecond=0)
        cloud_hours = [
            {"time": t.isoformat(), "cloud": round(v["cloud"])}
            for t, v in hours
            if first <= t <= dusk and v.get("cloud") is not None
        ]
    cloud_avg = round(sum(h["cloud"] for h in cloud_hours) / len(cloud_hours)) if cloud_hours else None
    peak = max(cloud_hours, key=lambda h: h["cloud"]) if cloud_hours else None

    def iso(v: datetime | None) -> str | None:
        return v.astimezone(tz).isoformat() if v else None

    def hm(v: datetime | None) -> str | None:
        return v.astimezone(tz).strftime("%H:%M") if v else None

    return {
        "date": day.isoformat(),
        "source": current.get("source"),
        "condition": current.get("condition"),
        "temperature": _num(current.get("temperature")),
        "temperature_unit": current.get("temperature_unit") or "°C",
        "high": high,
        "low": low,
        "cloud_cover_avg_pct": cloud_avg,
        "cloud_cover_first_hour": cloud_hours[0]["time"] if cloud_hours else None,
        "cloud_peak_pct": peak["cloud"] if peak else None,
        "cloud_peak_time": hm(_time(peak["time"], tz)) if peak else None,
        "cloud_by_hour": cloud_hours,
        "dawn": hm(dawn),
        "sunrise": hm(sun.get("sunrise")),
        "sunset": hm(sun.get("sunset")),
        "dusk": hm(dusk),
        "daylight_minutes": round((dusk - dawn).total_seconds() / 60) if dawn and dusk and dusk > dawn else None,
        "sunrise_iso": iso(sun.get("sunrise")),
        "sunset_iso": iso(sun.get("sunset")),
    }
