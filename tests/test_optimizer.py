"""Planner behaviour tests: each asserts an economically meaningful outcome."""

from datetime import datetime, timedelta, timezone

import pytest

from custom_components.powermax.core.models import (
    BatteryAction,
    BatteryConfig,
    EvPlanConfig,
    PlanInputs,
)
from custom_components.powermax.core.optimizer import optimise

N = 288  # 24 h of 5-minute slots
DT = 5 / 60
START = datetime(2026, 1, 5, 0, 0, tzinfo=timezone.utc)
STARTS = [START + timedelta(minutes=5 * i) for i in range(N)]

BAT = BatteryConfig(
    capacity_kwh=10.0,
    max_charge_kw=5.0,
    max_discharge_kw=5.0,
    round_trip_efficiency=0.9,
    min_soc_pct=10.0,
)
NO_EV = EvPlanConfig(False, 0, 0, 0, 0, 0)


def tou_prices(cheap=0.10, mid=0.30, peak=0.60):
    """Cheap 00:00-06:00, mid daytime, peak 16:00-21:00."""
    prices = []
    for i in range(N):
        if i < 72:
            prices.append(cheap)
        elif 192 <= i < 252:
            prices.append(peak)
        else:
            prices.append(mid)
    return prices


def make(pv=None, load=0.5, soc=2.0, export=0.05, ev=NO_EV, prices=None, **kw):
    prices = prices or tou_prices()
    return PlanInputs(
        starts=STARTS,
        pv_kw=pv or [0.0] * N,
        load_kw=[load] * N if isinstance(load, (int, float)) else load,
        import_price=prices,
        export_price=[export] * N if isinstance(export, (int, float)) else export,
        soc_kwh=soc,
        reserve_kwh=0.0,
        battery=BAT,
        ev=ev,
        supply_charge_per_day=1.0,
        **kw,
    )


def test_charges_when_cheap_and_discharges_at_peak():
    plan = optimise(make())
    assert plan.status == "optimal"
    cheap = plan.slots[:72]
    peak = plan.slots[192:252]
    assert any(s.action == BatteryAction.CHARGE_GRID for s in cheap)
    assert sum(s.battery_kw for s in peak) < 0  # discharging into peak
    assert sum(s.import_kw for s in peak) < sum(0.5 for _ in peak)  # avoids imports
    assert plan.total_cost < plan.baseline_cost


def test_soc_stays_within_bounds():
    plan = optimise(make())
    for s in plan.slots:
        assert 10.0 - 1e-6 <= s.soc_pct <= 100.0 + 1e-6


def test_no_arbitrage_when_prices_flat():
    flat = [0.30] * N
    plan = optimise(make(prices=flat, soc=5.0))
    assert not any(s.action == BatteryAction.CHARGE_GRID for s in plan.slots)


def test_exports_when_feed_in_beats_import_cost():
    export = [0.05] * N
    for i in range(204, 228):
        export[i] = 1.50  # spike
    plan = optimise(make(soc=9.0, export=export))
    assert any(s.action == BatteryAction.DISCHARGE_EXPORT for s in plan.slots[204:228])


def test_solar_surplus_charges_battery_not_grid():
    pv = [0.0] * N
    for i in range(96, 192):
        pv[i] = 4.0
    plan = optimise(make(pv=pv, soc=1.0))
    midday = plan.slots[96:192]
    assert sum(s.battery_kw for s in midday) > 0
    assert not any(s.action == BatteryAction.CHARGE_GRID for s in midday)


def test_ev_prefers_solar_surplus_over_expensive_grid():
    pv = [0.0] * N
    for i in range(120, 168):
        pv[i] = 6.0
    ev = EvPlanConfig(True, 1.4, 7.0, 10.0, N, 0.20)  # worth 20c/kWh
    plan = optimise(make(pv=pv, soc=5.0, ev=ev))
    solar_kwh = sum(s.ev_kw for s in plan.slots[120:168]) * DT
    peak_kwh = sum(s.ev_kw for s in plan.slots[192:252]) * DT
    assert solar_kwh > 5.0  # charges mostly from surplus solar
    assert peak_kwh == 0.0  # never in the 60c peak (worth only 20c)


def test_ev_respects_min_current_and_max_power():
    ev = EvPlanConfig(True, 1.4, 7.0, 10.0, N, 0.50)
    plan = optimise(make(ev=ev))
    for s in plan.slots:
        assert s.ev_kw == 0.0 or 1.4 - 1e-6 <= s.ev_kw <= 7.0 + 1e-6


def test_ev_uses_cheap_grid_when_no_solar():
    ev = EvPlanConfig(True, 1.4, 7.0, 10.0, N, 0.20)  # only cheap (10c) is below 20c
    plan = optimise(make(ev=ev))
    assert sum(s.ev_kw for s in plan.slots[:72]) * DT == pytest.approx(10.0, abs=0.1)
    assert sum(s.ev_kw for s in plan.slots[72:]) == 0.0


def test_ev_ready_by_deadline_forces_charge_even_if_expensive():
    ev = EvPlanConfig(True, 1.4, 7.0, 10.0, 48, 10.0)  # by slot 48 (04:00), must-have
    plan = optimise(make(ev=ev, prices=[0.50] * N))
    assert sum(s.ev_kw for s in plan.slots[:48]) * DT == pytest.approx(10.0, abs=0.1)
    assert sum(s.ev_kw for s in plan.slots[48:]) == 0.0
    assert plan.ev_unmet_kwh == pytest.approx(0.0, abs=0.01)


def test_ev_reports_unmet_when_deadline_too_tight():
    ev = EvPlanConfig(True, 1.4, 7.0, 40.0, 24, 10.0)  # 40 kWh in 2 h at 7 kW
    plan = optimise(make(ev=ev))
    assert plan.ev_unmet_kwh == pytest.approx(40.0 - 7.0 * 2.0, abs=0.1)


def test_reserve_is_respected():
    inputs = make(soc=3.0)
    inputs = PlanInputs(**{**inputs.__dict__, "reserve_kwh": 3.0})
    plan = optimise(inputs)
    assert all(s.soc_pct >= 30.0 - 1e-6 for s in plan.slots)


def test_below_floor_does_not_force_discharge_or_infeasible():
    plan = optimise(make(soc=0.2))  # below the 10% floor
    assert plan.status == "optimal"


def test_battery_saves_charge_for_the_peak_and_discharges_hard_then():
    """Cheap night, mid day, 60c peak: charge at night, then give the stored energy
    to the peak (not the mid-price period) at a planned rate within the limit."""
    plan = optimise(make(soc=1.0, load=1.0))
    peak = plan.slots[192:252]
    mid = plan.slots[96:192]
    night_charge = sum(s.charge_kw for s in plan.slots[:72]) * DT
    assert night_charge > 5.0  # filled from the cheap grid
    assert sum(s.discharge_kw for s in peak) * DT > 4.9  # covers the 5 kWh peak load
    assert sum(s.discharge_kw for s in peak) * DT > 3 * sum(s.discharge_kw for s in mid) * DT
    assert all(s.discharge_kw <= 5.0 + 1e-6 and s.charge_kw <= 5.0 + 1e-6 for s in plan.slots)
    # rates are consistent with the net battery flow
    assert all(abs((s.charge_kw - s.discharge_kw) - s.battery_kw) < 1e-6 for s in plan.slots)


def test_solve_time_at_five_minute_resolution_is_acceptable():
    import time

    ev = EvPlanConfig(True, 1.4, 7.0, 20.0, N, 0.25)
    pv = [4.0 if 96 <= i < 192 else 0.0 for i in range(N)]
    t0 = time.perf_counter()
    plan = optimise(make(pv=pv, ev=ev, soc=3.0))
    elapsed = time.perf_counter() - t0
    assert plan.status == "optimal"
    assert elapsed < 15.0, f"solve took {elapsed:.1f}s"


def test_never_exports_battery_energy_at_zero_price():
    # Full battery, no solar, free export and flat import: discharging to the grid
    # would be pure waste, so nothing may be exported.
    plan = optimise(make(soc=9.5, export=0.0, prices=[0.30] * N))
    assert max(s.export_kw for s in plan.slots) < 1e-6


def test_zero_price_export_only_from_solar_surplus_when_battery_full():
    pv = [4.0] * N
    plan = optimise(make(pv=pv, soc=10.0, load=0.5, export=0.0, prices=[0.30] * N))
    for s in plan.slots:
        assert s.export_kw <= 3.5 + 1e-6  # never more than the solar surplus
    assert plan.slots[0].export_kw == pytest.approx(3.5, abs=1e-3)  # battery full


def test_zero_price_surplus_charges_battery_before_exporting():
    pv = [4.0] * 12 + [0.0] * (N - 12)
    plan = optimise(make(pv=pv, soc=2.0, load=0.5, export=0.0, prices=[0.30] * N))
    assert plan.slots[0].export_kw < 1e-6
    assert plan.slots[0].charge_kw == pytest.approx(3.5, abs=1e-3)


def test_grid_import_and_export_limits_are_respected():
    pv = [8.0] * 144 + [0.0] * (N - 144)
    plan = optimise(
        make(pv=pv, soc=10.0, load=0.5, export=0.10, import_limit_kw=2.0, export_limit_kw=3.0)
    )
    assert plan.status == "optimal"
    assert max(s.export_kw for s in plan.slots) <= 3.0 + 1e-6
    assert max(s.import_kw for s in plan.slots) <= 2.0 + 1e-6
