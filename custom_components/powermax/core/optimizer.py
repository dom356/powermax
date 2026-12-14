"""Cost-minimising battery + EV planner (linear / mixed-integer program).

For each 5-minute slot ``t`` the model chooses grid import, grid export,
battery charge, battery discharge, EV charging power and (implicitly) the
battery state of charge, subject to::

    pv + import + discharge = load + charge + ev + export          (balance)
    soc[t+1] = soc[t] + eta_c * charge * dt - discharge * dt / eta_d  (battery)

and minimises::

    sum( import*price_in*dt - export*price_out*dt
         + cycle_cost*(charge+discharge)*dt )
    + value_per_kwh * (EV energy wanted but not delivered)
    - terminal_value * soc[end]

The EV is a semi-continuous load: it is either off or within
``[min_kw, max_kw]`` (the charger cannot run below 6 A), which needs one binary
per slot. Because the EV is only "worth" ``value_per_kwh`` per kWh, it charges
exactly when the marginal energy cost (forgone export price for solar surplus,
or import price) is below that value.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import numpy as np

from .models import (
    SLOT_HOURS,
    BatteryAction,
    Plan,
    PlanInputs,
    PlanSlot,
)

_LOGGER = logging.getLogger(__name__)

EPS_KW = 0.05  # below this, treat a flow as zero for classification
BIG = 1e30
ZERO_PRICE = 1e-9  # export at or below this ($/kWh) earns nothing
# Tie-breakers ($/kWh): battery and car take surplus solar first, then export at 0c,
# and only then is solar curtailed.
ZERO_PRICE_EXPORT_PENALTY = 1e-3
CURTAIL_COST_PER_KWH = 2e-3


def classify(
    pv_kw: float,
    load_kw: float,
    ev_kw: float,
    import_kw: float,
    export_kw: float,
    charge_kw: float,
    discharge_kw: float,
) -> tuple[BatteryAction, float]:
    """Map flows to the battery mode needed, plus kW of charging taken from grid."""
    surplus = max(0.0, pv_kw - load_kw - ev_kw)
    grid_charge = max(0.0, charge_kw - surplus)
    if charge_kw > EPS_KW and grid_charge > EPS_KW and import_kw > EPS_KW:
        return BatteryAction.CHARGE_GRID, grid_charge
    if discharge_kw > EPS_KW and export_kw > max(0.0, surplus) + EPS_KW:
        return BatteryAction.DISCHARGE_EXPORT, 0.0
    if charge_kw <= EPS_KW and discharge_kw <= EPS_KW:
        return BatteryAction.HOLD, 0.0
    return BatteryAction.SELF_CONSUMPTION, 0.0


def baseline_cost(inputs: PlanInputs, ev_kw: list[float] | None = None) -> float:
    """Energy cost with no battery: the 'do nothing' comparison.

    The planned EV load is included so the comparison isolates the value of the
    battery strategy rather than penalising the plan for charging the car.
    """
    total = 0.0
    for i in range(len(inputs.starts)):
        net = inputs.load_kw[i] + (ev_kw[i] if ev_kw else 0.0) - inputs.pv_kw[i]
        if net >= 0:
            total += net * SLOT_HOURS * inputs.import_price[i]
        else:
            total += net * SLOT_HOURS * inputs.export_price[i]  # net<0 => credit
    return total


def optimise(inputs: PlanInputs) -> Plan:
    """Solve the plan. Raises RuntimeError if the solver is unavailable or fails."""
    try:
        import highspy
    except ImportError as err:  # pragma: no cover - depends on environment
        raise RuntimeError("highspy is not installed") from err

    n = len(inputs.starts)
    if n == 0:
        raise ValueError("No slots to plan")
    for name in ("pv_kw", "load_kw", "import_price", "export_price"):
        if len(getattr(inputs, name)) != n:
            raise ValueError(f"{name} must have {n} entries")

    bat, ev = inputs.battery, inputs.ev
    dt = SLOT_HOURS
    eta = max(1e-6, min(1.0, bat.round_trip_efficiency)) ** 0.5  # one-way
    cap = bat.capacity_kwh
    floor = max(bat.min_soc_pct / 100.0 * cap, inputs.reserve_kwh)
    ceil = bat.max_soc_pct / 100.0 * cap
    soc0 = min(max(inputs.soc_kwh, 0.0), cap)
    floor = min(floor, ceil)
    soc_lo = min(floor, soc0)  # never force a discharge if already below floor
    soc_hi = max(ceil, soc0)

    ev_active = ev.enabled and ev.energy_needed_kwh > 1e-6 and ev.max_kw > 0
    use_binaries = ev_active and ev.min_kw > 0
    deadline = max(0, min(ev.deadline_index, n))

    mean_import = sum(inputs.import_price) / n
    terminal = (
        inputs.terminal_value_per_kwh
        if inputs.terminal_value_per_kwh is not None
        else mean_import * eta
    )

    # ---- column layout -------------------------------------------------------
    c_imp, c_exp, c_ch, c_dis, c_ev, c_soc = (k * n for k in range(6))
    c_unmet = 6 * n
    c_curt = 6 * n + 1  # solar curtailed (not produced) when it cannot be used or sold
    c_on = 7 * n + 1
    n_cols = c_on + (n if use_binaries else 0)

    cost = np.zeros(n_cols)
    lower = np.zeros(n_cols)
    upper = np.full(n_cols, BIG)
    integrality = np.zeros(n_cols, dtype=np.int32)

    for t in range(n):
        cost[c_imp + t] = inputs.import_price[t] * dt
        cost[c_exp + t] = -inputs.export_price[t] * dt
        # Curtailing costs slightly more than a worthless export, so surplus solar
        # is exported at 0c (or less is never forced) only after the battery and car
        # have taken what they can.
        cost[c_curt + t] = CURTAIL_COST_PER_KWH * dt
        upper[c_curt + t] = max(0.0, inputs.pv_kw[t])
        cost[c_ch + t] = bat.cycle_cost_per_kwh * dt
        cost[c_dis + t] = bat.cycle_cost_per_kwh * dt
        # Physical caps keep the model bounded even if a tariff has export > import.
        max_import = inputs.load_kw[t] + ev.max_kw + bat.max_charge_kw
        max_export = inputs.pv_kw[t] + bat.max_discharge_kw
        upper[c_imp + t] = (
            min(max_import, inputs.import_limit_kw) if inputs.import_limit_kw else max_import
        )
        upper[c_exp + t] = (
            min(max_export, inputs.export_limit_kw)
            if inputs.export_limit_kw is not None
            else max_export
        )
        if inputs.export_price[t] <= ZERO_PRICE:
            # Never sell stored energy for nothing: at 0c (or below) the only thing
            # allowed to reach the grid is the solar surplus over the house load.
            upper[c_exp + t] = min(upper[c_exp + t], max(0.0, inputs.pv_kw[t] - inputs.load_kw[t]))
            cost[c_exp + t] += ZERO_PRICE_EXPORT_PENALTY * dt
        upper[c_ch + t] = bat.max_charge_kw
        upper[c_dis + t] = bat.max_discharge_kw
        upper[c_ev + t] = ev.max_kw if (ev_active and t < deadline) else 0.0
        lower[c_soc + t] = soc_lo
        upper[c_soc + t] = soc_hi
        if use_binaries:
            upper[c_on + t] = 1.0 if t < deadline else 0.0
            integrality[c_on + t] = 1
    cost[c_soc + n - 1] = -terminal
    cost[c_unmet] = ev.value_per_kwh if ev_active else 0.0
    upper[c_unmet] = ev.energy_needed_kwh if ev_active else 0.0

    # ---- rows (built row-wise) -----------------------------------------------
    starts_idx: list[int] = [0]
    indices: list[int] = []
    values: list[float] = []
    row_lo: list[float] = []
    row_hi: list[float] = []

    def add_row(entries: list[tuple[int, float]], lo: float, hi: float) -> None:
        for col, val in entries:
            indices.append(col)
            values.append(val)
        starts_idx.append(len(indices))
        row_lo.append(lo)
        row_hi.append(hi)

    for t in range(n):  # energy balance
        add_row(
            [
                (c_imp + t, 1.0),
                (c_exp + t, -1.0),
                (c_dis + t, 1.0),
                (c_ch + t, -1.0),
                (c_ev + t, -1.0),
                (c_curt + t, -1.0),
            ],
            inputs.load_kw[t] - inputs.pv_kw[t],
            inputs.load_kw[t] - inputs.pv_kw[t],
        )
    for t in range(n):  # battery state of charge
        entries = [
            (c_soc + t, 1.0),
            (c_ch + t, -eta * dt),
            (c_dis + t, dt / eta),
        ]
        if t == 0:
            add_row(entries, soc0, soc0)
        else:
            entries.append((c_soc + t - 1, -1.0))
            add_row(entries, 0.0, 0.0)
    if ev_active:  # delivered + unmet >= needed
        add_row(
            [(c_ev + t, dt) for t in range(n)] + [(c_unmet, 1.0)],
            ev.energy_needed_kwh,
            BIG,
        )
    if use_binaries:
        for t in range(n):
            add_row([(c_ev + t, 1.0), (c_on + t, -ev.max_kw)], -BIG, 0.0)
            add_row([(c_ev + t, 1.0), (c_on + t, -ev.min_kw)], 0.0, BIG)

    lp = highspy.HighsLp()
    lp.num_col_ = n_cols
    lp.num_row_ = len(row_lo)
    lp.col_cost_ = cost
    lp.col_lower_ = lower
    lp.col_upper_ = upper
    lp.row_lower_ = np.array(row_lo)
    lp.row_upper_ = np.array(row_hi)
    lp.a_matrix_.format_ = highspy.MatrixFormat.kRowwise
    lp.a_matrix_.start_ = np.array(starts_idx, dtype=np.int32)
    lp.a_matrix_.index_ = np.array(indices, dtype=np.int32)
    lp.a_matrix_.value_ = np.array(values)
    if use_binaries:
        lp.integrality_ = [
            highspy.HighsVarType.kInteger if i else highspy.HighsVarType.kContinuous
            for i in integrality
        ]

    h = highspy.Highs()
    h.setOptionValue("output_flag", False)
    h.setOptionValue("time_limit", 20.0)
    h.setOptionValue("mip_rel_gap", 0.005)
    h.passModel(lp)
    h.run()
    status = h.modelStatusToString(h.getModelStatus())
    if status.lower() != "optimal":
        raise RuntimeError(f"Optimiser did not find an optimal plan: {status}")
    x = np.array(h.getSolution().col_value)

    slots: list[PlanSlot] = []
    for t in range(n):
        imp, exp = float(x[c_imp + t]), float(x[c_exp + t])
        ch, dis, evp = float(x[c_ch + t]), float(x[c_dis + t]), float(x[c_ev + t])
        if evp < 1e-6:
            evp = 0.0
        action, grid_charge = classify(
            inputs.pv_kw[t], inputs.load_kw[t], evp, imp, exp, ch, dis
        )
        slots.append(
            PlanSlot(
                start=inputs.starts[t],
                pv_kw=inputs.pv_kw[t],
                load_kw=inputs.load_kw[t],
                import_kw=max(0.0, imp),
                export_kw=max(0.0, exp),
                battery_kw=ch - dis,
                ev_kw=evp,
                soc_pct=float(x[c_soc + t]) / cap * 100.0 if cap > 0 else 0.0,
                import_price=inputs.import_price[t],
                export_price=inputs.export_price[t],
                action=action,
                grid_charge_kw=grid_charge,
                charge_kw=max(0.0, ch),
                discharge_kw=max(0.0, dis),
                ev_grid_kw=max(0.0, evp - max(0.0, inputs.pv_kw[t] - inputs.load_kw[t] - ch)),
            )
        )

    energy_cost = sum(
        (s.import_kw * s.import_price - s.export_kw * s.export_price) * dt for s in slots
    )
    supply = inputs.supply_charge_per_day * (n * dt / 24.0)
    unmet = float(x[c_unmet]) if ev_active else 0.0
    return Plan(
        slots=slots,
        status="optimal",
        generated_at=datetime.now(timezone.utc),
        cost=energy_cost,
        supply_cost=supply,
        baseline_cost=baseline_cost(inputs, [sl.ev_kw for sl in slots]) + supply,
        ev_unmet_kwh=max(0.0, unmet),
    )
