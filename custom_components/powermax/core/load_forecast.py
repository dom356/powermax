"""Predict household load from recorded history.

Load is the house consumption *excluding* the EV charger, because the EV is a
decision variable for the optimiser rather than something to be predicted.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .models import SLOT_HOURS, SLOT_MINUTES, SLOTS_PER_DAY, SlotRecord

MIN_COVERAGE = 0.8  # ignore slots where we sampled less than this fraction
LOOKBACK_DAYS = 28
SMOOTH_SLOTS = 2  # average each slot with this many neighbours either side (+-10 min)


def _key(local_dt: datetime) -> tuple[bool, int]:
    slot = (local_dt.hour * 60 + local_dt.minute) // SLOT_MINUTES
    return local_dt.weekday() >= 5, slot


def history_days(records: list[SlotRecord]) -> float:
    """Approximate number of days of usable history."""
    good = sum(1 for r in records if r.coverage >= MIN_COVERAGE)
    return good * SLOT_HOURS / 24.0


def forecast_load_kw(
    records: list[SlotRecord],
    starts: list[datetime],
    default_kw: float,
    now: datetime | None = None,
    stats: list[tuple[datetime, float]] | None = None,
) -> tuple[list[float], str]:
    """Return (kW per slot, basis description).

    For each slot: mean of the same time of day (+-10 min) on the same day type
    (weekday/weekend) over the last 28 days; falling back to the same time
    of day on any day, then the overall mean, then ``default_kw``.

    ``stats`` is optional hourly mean house load (hour start, kW) from Home
    Assistant's long-term statistics. It is used before each fallback that would
    otherwise ignore the day type or fall to the overall mean/default, so a
    slot with no recorded history of its own still gets a real figure.
    """
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=LOOKBACK_DAYS)
    tz = starts[0].tzinfo if starts else timezone.utc

    by_type: dict[tuple[bool, int], list[float]] = {}
    by_slot: dict[int, list[float]] = {}
    all_kw: list[float] = []
    for rec in records:
        if rec.coverage < MIN_COVERAGE:
            continue
        start = datetime.fromisoformat(rec.start)
        if start < cutoff:
            continue
        kw = max(0.0, rec.load_kwh / SLOT_HOURS)
        local = start.astimezone(tz)
        weekend, slot = _key(local)
        by_type.setdefault((weekend, slot), []).append(kw)
        by_slot.setdefault(slot, []).append(kw)
        all_kw.append(kw)

    overall = sum(all_kw) / len(all_kw) if all_kw else None

    st_type: dict[tuple[bool, int], list[float]] = {}
    st_hour: dict[int, list[float]] = {}
    st_all: list[float] = []
    for hour_start, kw in stats or []:
        if hour_start < cutoff:
            continue
        local = hour_start.astimezone(tz)
        kw = max(0.0, kw)
        st_type.setdefault((local.weekday() >= 5, local.hour), []).append(kw)
        st_hour.setdefault(local.hour, []).append(kw)
        st_all.append(kw)
    st_overall = sum(st_all) / len(st_all) if st_all else None

    def mean(vals: list[float]) -> float:
        return sum(vals) / len(vals)

    def window(slot: int) -> list[int]:
        return [(slot + d) % SLOTS_PER_DAY for d in range(-SMOOTH_SLOTS, SMOOTH_SLOTS + 1)]

    def gather(table: dict, weekend: bool | None, slot: int) -> list[float]:
        vals: list[float] = []
        for s in window(slot):
            vals.extend(table.get(s if weekend is None else (weekend, s), []))
        return vals

    out: list[float] = []
    from_stats = from_default = 0
    for start in starts:
        weekend, slot = _key(start)
        hour = start.hour
        if vals := gather(by_type, weekend, slot):
            out.append(mean(vals))
        elif vals := st_type.get((weekend, hour), []):
            out.append(mean(vals))
            from_stats += 1
        elif vals := gather(by_slot, None, slot):
            out.append(mean(vals))
        elif vals := st_hour.get(hour, []):
            out.append(mean(vals))
            from_stats += 1
        elif overall is not None:
            out.append(overall)
        elif st_overall is not None:
            out.append(st_overall)
            from_stats += 1
        else:
            out.append(default_kw)
            from_default += 1

    if not all_kw and not st_all:
        basis = f"default {default_kw:.2f} kW (no history yet)"
    else:
        parts = []
        if all_kw:
            parts.append(f"history ({len(all_kw)} 5-min slots, {history_days(records):.1f} days)")
        if st_all:
            parts.append(f"HA statistics ({len(st_all)} hourly means; used for {from_stats} slots)")
        if from_default:
            parts.append(f"default {default_kw:.2f} kW for {from_default} slots")
        basis = " + ".join(parts)
    return out, basis
