"""Pure helpers behind the dashboard sections (core.summary, core.weather, tariff name)."""

from datetime import date, datetime, timedelta, timezone

from custom_components.powermax.core import summary, weather
from custom_components.powermax.core.models import BatteryAction, PlanSlot, SlotRecord
from custom_components.powermax.core.tariff import (
    EXAMPLE_TARIFF_YAML,
    parse_tariff_yaml,
    tariff_to_dict,
)

TZ = timezone(timedelta(hours=10))
NOW = datetime(2026, 12, 15, 12, 2, tzinfo=TZ)


def _rec(at, **kw):
    base = dict(pv_kwh=0.0, load_kwh=0.0, import_kwh=0.0, export_kwh=0.0, battery_kwh=0.0, ev_kwh=0.0,
                soc_pct=50.0, import_price=0.30, export_price=0.05, coverage=1.0)
    base.update(kw)
    return SlotRecord(start=at.astimezone(timezone.utc).isoformat(), **base)


def _slot(i, action, **kw):
    base = dict(pv_kw=0.0, load_kw=1.0, import_kw=0.0, export_kw=0.0, battery_kw=0.0, ev_kw=0.0,
                soc_pct=50.0, import_price=0.2, export_price=0.05, action=action)
    base.update(kw)
    return PlanSlot(start=NOW.replace(hour=0, minute=0) + timedelta(minutes=5 * i), **base)


def test_today_summary_totals_and_counterfactual():
    mid = NOW.replace(hour=0, minute=0)
    recs = [
        # solar charges the battery: without a battery that energy would have been exported
        _rec(mid + timedelta(hours=10), pv_kwh=1.0, battery_kwh=1.0, load_kwh=0.0),
        # battery covers the load: without it the house would have imported 1 kWh at 30c
        _rec(mid + timedelta(hours=11), load_kwh=1.0, battery_kwh=-1.0),
        # yesterday must be ignored for today but counted in the month
        _rec(mid - timedelta(hours=5), import_kwh=2.0),
    ]
    t = summary.today_summary(recs, NOW, TZ, supply_per_day=1.0, remaining_plan_cost=0.5)
    assert t["grid_cost"] == 0.0
    assert t["battery_charged_kwh"] == 1.0 and t["battery_discharged_kwh"] == 1.0
    assert t["solar_generated_kwh"] == 1.0 and t["home_used_kwh"] == 1.0
    assert t["without_battery_cost"] == round(0.30 - 0.05, 2)
    assert t["saved_today"] == 0.25
    assert t["projected_bill"] == 1.5
    assert t["grid_imported_kwh"] == 0.0 and t["avg_import_cost_c_per_kwh"] is None
    assert t["month_avg_import_cost_c_per_kwh"] == 30.0


def test_today_summary_without_a_plan_has_no_projection():
    t = summary.today_summary([], NOW, TZ, 1.0, None)
    assert t["projected_bill"] is None and t["remaining_planned_cost"] is None


def test_plan_windows_merge_runs_and_price_them():
    slots = [_slot(0, BatteryAction.HOLD)]
    slots += [_slot(i, BatteryAction.CHARGE_GRID, import_kw=6.0, charge_kw=6.0, soc_pct=40 + i) for i in range(1, 13)]
    slots += [_slot(13, BatteryAction.HOLD)]
    slots += [_slot(i, BatteryAction.DISCHARGE_EXPORT, export_kw=4.0, discharge_kw=4.0, export_price=0.4) for i in range(14, 20)]
    w = summary.plan_windows(slots)
    assert [x["kind"] for x in w] == ["charge", "export"]
    assert w[0]["minutes"] == 60 and w[0]["grid_kwh"] == 6.0 and w[0]["avg_price_c"] == 20.0
    assert w[0]["cost"] == 1.2
    assert w[1]["minutes"] == 30 and w[1]["avg_price_c"] == 40.0 and w[1]["cost"] == -0.8
    assert summary.plan_windows([]) == []


def test_headline_and_remaining_cost():
    slots = [_slot(i, BatteryAction.HOLD, soc_pct=60 - i) for i in range(3)]
    slots += [_slot(i, BatteryAction.CHARGE_GRID, import_kw=1.0) for i in range(3, 6)]
    head, sub = summary.headline(slots, TZ, 20.0)
    assert head.endswith("until 00:15.")
    assert "minimum of 20%" in sub
    assert summary.headline([], TZ, 20.0)[0] == "No plan yet."
    # three slots import 1 kW at 20c; remaining to midnight includes them
    assert abs(summary.remaining_plan_cost(slots, NOW.replace(hour=0, minute=0), TZ) - 3 * 0.2 / 12) < 1e-9


def test_backup_hours_walks_forecast_load():
    # 3.8 kWh at 1.9 kW lasts two hours; matches the stored / load rule of thumb
    assert abs(summary.backup_hours(3.8, [1.9] * 288) - 2.0) < 1e-9
    assert summary.backup_hours(0.0, [1.0] * 10) == 0.0
    assert summary.backup_hours(100.0, [1.0] * 288) is None
    # load rises: the same energy lasts less than stored / first-slot load
    assert summary.backup_hours(2.0, [1.0] * 12 + [4.0] * 12) < 2.0 + 1e-9


def test_tariff_today_marks_current_period_and_wraps_midnight():
    tariff = parse_tariff_yaml(EXAMPLE_TARIFF_YAML)
    t = summary.tariff_today(tariff, NOW, TZ)
    cur = t["current"]
    assert cur["name"] == "Shoulder" and cur["now"] is True
    assert cur["ends_in_min"] == 238  # 12:02 to 16:00
    assert sum(p["now"] for p in t["periods"]) == 1
    assert t["supply_charge_c_per_day"] == 100.0
    assert t["plan_name"] == ""

    late = summary.tariff_today(tariff, NOW.replace(hour=23, minute=30), TZ)
    assert late["current"]["name"] == "Shoulder evening" and late["current"]["ends_in_min"] == 30


def test_tariff_name_round_trips():
    named = parse_tariff_yaml("name: Origin Go\n" + EXAMPLE_TARIFF_YAML)
    assert named.name == "Origin Go"
    assert tariff_to_dict(named)["name"] == "Origin Go"
    assert parse_tariff_yaml(EXAMPLE_TARIFF_YAML).name == ""


def test_weather_merge_and_summary():
    day = date(2026, 12, 15)
    seen = weather.merge_hourly({}, [
        {"datetime": "2026-12-15T09:00:00+10:00", "cloud_coverage": 20, "temperature": 22},
        {"datetime": "2026-12-15T10:00:00+10:00", "cloud_coverage": 80, "temperature": 25},
        {"datetime": "2026-12-16T10:00:00+10:00", "cloud_coverage": 99},   # tomorrow: ignored
        {"datetime": "2026-12-15T11:00:00+10:00", "cloud_coverage": 150},  # nonsense cloud and no temperature: row dropped
    ], day, TZ)
    # a later fetch only has the future; the earlier hour is kept, the newer value wins
    seen = weather.merge_hourly(seen, [{"datetime": "2026-12-15T10:00:00+10:00", "cloud_coverage": 60}], day, TZ)
    assert len(seen) == 2 and seen["2026-12-15T09:00:00+10:00"]["cloud"] == 20
    s = weather.summarize(
        day=day, tz=TZ,
        daily=[{"datetime": "2026-12-15T00:00:00+10:00", "temperature": 30, "templow": None}],
        hourly_seen=seen,
        sun={"dawn": NOW.replace(hour=5, minute=0), "sunrise": NOW.replace(hour=5, minute=30),
             "sunset": NOW.replace(hour=19, minute=0), "dusk": NOW.replace(hour=19, minute=30)},
        current={"condition": "cloudy", "temperature": 24},
    )
    assert s["high"] == 30 and s["low"] == 22  # missing low filled from hourly
    assert s["cloud_peak_pct"] == 60 and s["cloud_peak_time"] == "10:00"
    assert s["cloud_cover_avg_pct"] == 40
    assert s["sunrise"] == "05:30" and s["daylight_minutes"] == 14 * 60 + 30


def test_weather_summary_with_nothing():
    s = weather.summarize(day=date(2026, 12, 15), tz=TZ, daily=None, hourly_seen={}, sun={}, current={})
    assert s["cloud_cover_avg_pct"] is None and s["high"] is None and s["sunrise"] is None
