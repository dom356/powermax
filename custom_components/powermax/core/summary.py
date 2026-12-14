"""Pure summaries for the dashboard: today's totals, plan windows, tariff, backup time.

Nothing here touches Home Assistant, so every function is unit-tested directly.
"""

from __future__ import annotations

from datetime import datetime, timedelta, tzinfo
from typing import Any

from .models import SLOT_HOURS, SLOT_MINUTES, BatteryAction, PlanSlot, SlotRecord
from .tariff import Tariff

ACTION_TEXT = {
    BatteryAction.CHARGE_GRID: "Charging from the grid",
    BatteryAction.DISCHARGE_EXPORT: "Discharging to the grid",
    BatteryAction.HOLD: "Holding (self consumption)",
    BatteryAction.SELF_CONSUMPTION: "Powering the home",
}
_WINDOW_ACTIONS = (BatteryAction.CHARGE_GRID, BatteryAction.DISCHARGE_EXPORT)


# --------------------------------------------------------------------- history totals
def period_totals(records: list[SlotRecord], start: datetime, end: datetime) -> dict[str, float]:
    """Energy and money over [start, end) from measured 5-minute records.

    ``without_battery_cost`` re-prices every slot as if the battery did not exist:
    the house and car draw straight from solar, the grid supplies or takes the
    difference. It is an estimate: it ignores grid import/export limits.
    """
    t = dict.fromkeys(
        (
            "solar_kwh", "home_kwh", "ev_kwh", "import_kwh", "export_kwh",
            "battery_charged_kwh", "battery_discharged_kwh",
            "import_cost", "export_earnings", "without_battery_cost",
        ),
        0.0,
    )
    for r in records:
        when = datetime.fromisoformat(r.start)
        if not (start <= when < end):
            continue
        t["solar_kwh"] += r.pv_kwh
        t["home_kwh"] += r.load_kwh
        t["ev_kwh"] += r.ev_kwh
        t["import_kwh"] += r.import_kwh
        t["export_kwh"] += r.export_kwh
        t["battery_charged_kwh"] += max(0.0, r.battery_kwh)
        t["battery_discharged_kwh"] += max(0.0, -r.battery_kwh)
        t["import_cost"] += r.import_kwh * r.import_price
        t["export_earnings"] += r.export_kwh * r.export_price
        net = r.load_kwh + r.ev_kwh - r.pv_kwh  # >0 needs the grid
        t["without_battery_cost"] += max(0.0, net) * r.import_price - max(0.0, -net) * r.export_price
    return t


def today_summary(
    records: list[SlotRecord],
    now: datetime,
    tz: tzinfo,
    supply_per_day: float,
    remaining_plan_cost: float | None,
) -> dict[str, Any]:
    """Everything the 'Today so far' card shows. ``now`` must be timezone-aware."""
    local = now.astimezone(tz)
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    month_start = midnight.replace(day=1)
    end = now + timedelta(seconds=1)
    today = period_totals(records, midnight, end)
    month = period_totals(records, month_start, end)

    grid_cost = today["import_cost"] - today["export_earnings"]
    out: dict[str, Any] = {
        "grid_cost": round(grid_cost, 2),
        "import_cost": round(today["import_cost"], 2),
        "export_earnings": round(today["export_earnings"], 2),
        "supply_charge": round(supply_per_day, 2),
        "home_used_kwh": round(today["home_kwh"] + today["ev_kwh"], 2),
        "house_only_kwh": round(today["home_kwh"], 2),
        "ev_kwh": round(today["ev_kwh"], 2),
        "solar_generated_kwh": round(today["solar_kwh"], 2),
        "grid_imported_kwh": round(today["import_kwh"], 2),
        "grid_exported_kwh": round(today["export_kwh"], 2),
        "battery_charged_kwh": round(today["battery_charged_kwh"], 2),
        "battery_discharged_kwh": round(today["battery_discharged_kwh"], 2),
        "avg_import_cost_c_per_kwh": _avg_c(today),
        "month_avg_import_cost_c_per_kwh": _avg_c(month),
        "saved_today": round(today["without_battery_cost"] - grid_cost, 2),
        "without_battery_cost": round(today["without_battery_cost"], 2),
        "remaining_planned_cost": None if remaining_plan_cost is None else round(remaining_plan_cost, 2),
        "projected_bill": None
        if remaining_plan_cost is None
        else round(grid_cost + remaining_plan_cost + supply_per_day, 2),
    }
    return out


def _avg_c(t: dict[str, float]) -> float | None:
    return round(t["import_cost"] / t["import_kwh"] * 100.0, 1) if t["import_kwh"] > 0.01 else None


def remaining_plan_cost(slots: list[PlanSlot], now: datetime, tz: tzinfo) -> float:
    """Planned energy cost (no supply charge) from now to local midnight."""
    local = now.astimezone(tz)
    midnight = (local + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return sum(
        (s.import_kw * s.import_price - s.export_kw * s.export_price) * SLOT_HOURS
        for s in slots
        if s.start < midnight
    )


# ------------------------------------------------------------------------ plan windows
def plan_windows(slots: list[PlanSlot]) -> list[dict[str, Any]]:
    """Contiguous runs of grid-charging or grid-discharging slots."""
    out: list[dict[str, Any]] = []
    run: list[PlanSlot] = []

    def flush() -> None:
        if not run:
            return
        action = run[0].action
        charging = action is BatteryAction.CHARGE_GRID
        kwh = sum((s.charge_kw if charging else s.discharge_kw) for s in run) * SLOT_HOURS
        grid_kwh = (
            sum(s.import_kw for s in run) if charging else sum(s.export_kw for s in run)
        ) * SLOT_HOURS
        price = (
            sum((s.import_price if charging else s.export_price) * (s.import_kw if charging else s.export_kw) for s in run)
            * SLOT_HOURS
        )
        out.append(
            {
                "kind": "charge" if charging else "export",
                "start": run[0].start.isoformat(),
                "end": (run[-1].start + timedelta(minutes=SLOT_MINUTES)).isoformat(),
                "minutes": len(run) * SLOT_MINUTES,
                "battery_kwh": round(kwh, 2),
                "grid_kwh": round(grid_kwh, 2),
                "avg_price_c": round(price / grid_kwh * 100.0, 1) if grid_kwh > 0.01 else None,
                "cost": round(price if charging else -price, 2),
                "soc_start_pct": round(run[0].soc_pct, 0),
                "soc_end_pct": round(run[-1].soc_pct, 0),
            }
        )
        run.clear()

    for s in slots:
        if s.action in _WINDOW_ACTIONS and (not run or run[0].action is s.action):
            run.append(s)
        else:
            flush()
            if s.action in _WINDOW_ACTIONS:
                run.append(s)
    flush()
    return out


def headline(slots: list[PlanSlot], tz: tzinfo, min_soc_pct: float) -> tuple[str, str]:
    """(headline, sub-text) describing the plan from this slot onwards."""
    if not slots:
        return "No plan yet.", ""
    first = slots[0]
    change = next((s for s in slots if s.action is not first.action), None)
    hhmm = lambda s: s.start.astimezone(tz).strftime("%H:%M")  # noqa: E731
    head = ACTION_TEXT[first.action] + (f" until {hhmm(change)}." if change else " for the next 24 hours.")
    parts = []
    if change:
        parts.append(f"Then {ACTION_TEXT[change.action].lower()} from {hhmm(change)}.")
    low = min(slots, key=lambda s: s.soc_pct)
    parts.append(
        f"Lowest planned charge {low.soc_pct:.0f}% at {hhmm(low)}"
        f" (planning to a minimum of {min_soc_pct:.0f}%)."
    )
    return head, " ".join(parts)


# ------------------------------------------------------------------------- backup time
def backup_hours(stored_kwh: float, load_kw: list[float]) -> float | None:
    """Hours the stored energy would run the house, consuming the forecast load.

    Returns None if it would last longer than the forecast horizon. Solar and
    conversion losses are ignored, so this is an estimate.
    """
    remaining = max(0.0, stored_kwh)
    for i, kw in enumerate(load_kw):
        use = max(0.0, kw) * SLOT_HOURS
        if use >= remaining:
            return (i + (remaining / use if use > 0 else 0.0)) * SLOT_HOURS
        remaining -= use
    return None


# ------------------------------------------------------------------------ tariff today
def tariff_today(tariff: Tariff, now: datetime, tz: tzinfo) -> dict[str, Any]:
    """Periods in force today (merged runs of 5-minute slots) and the current one."""
    local = now.astimezone(tz)
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    n = 24 * 60 // SLOT_MINUTES
    names: list[Any] = []
    for slot in range(n):
        at = midnight + timedelta(minutes=slot * SLOT_MINUTES)
        names.append(next((p for p in tariff.periods if p.covers(at.weekday(), at.month, slot)), None))
    runs: list[dict[str, Any]] = []
    for slot, p in enumerate(names):
        if p is None:
            continue
        if runs and runs[-1]["_p"] is p and runs[-1]["_end"] == slot:
            runs[-1]["_end"] = slot + 1
        else:
            runs.append({"_p": p, "_start": slot, "_end": slot + 1})
    # a period that wraps midnight appears as a run at each end of the day: join them
    if len(runs) > 1 and runs[0]["_p"] is runs[-1]["_p"] and runs[0]["_start"] == 0 and runs[-1]["_end"] == n:
        runs[0]["_start"] = runs[-1]["_start"] - n
        runs.pop()
    cur_slot = (local.hour * 60 + local.minute) // SLOT_MINUTES
    periods = []
    current = None
    for r in runs:
        start_m, end_m = r["_start"] * SLOT_MINUTES, r["_end"] * SLOT_MINUTES
        is_now = r["_start"] <= cur_slot < r["_end"] or (r["_start"] < 0 and cur_slot >= r["_start"] + n)
        entry = {
            "name": r["_p"].name,
            "start": f"{(start_m % 1440) // 60:02d}:{start_m % 60:02d}",
            "end": f"{(end_m % 1440) // 60:02d}:{end_m % 60:02d}",
            "import_c": round(r["_p"].import_rate * 100.0, 2),
            "export_c": round(r["_p"].export_rate * 100.0, 2),
            "now": is_now,
        }
        if is_now:
            current = entry
            end_slot = r["_end"] + n if r["_start"] < 0 and cur_slot >= r["_start"] + n else r["_end"]
            ends_in = (end_slot - cur_slot) * SLOT_MINUTES - local.minute % SLOT_MINUTES
            entry["ends_in_min"] = ends_in
        periods.append(entry)
    return {
        "plan_name": tariff.name,
        "supply_charge_c_per_day": round(tariff.supply_charge_per_day * 100.0, 2),
        "periods": periods,
        "current": current,
    }
