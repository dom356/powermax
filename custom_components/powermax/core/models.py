"""Shared data models for the PowerMax planner."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

SLOT_MINUTES = 5
SLOT_HOURS = SLOT_MINUTES / 60.0
SLOTS_PER_DAY = 24 * 60 // SLOT_MINUTES


class BatteryAction(StrEnum):
    """What the battery should be doing in a slot."""

    CHARGE_GRID = "charge_grid"  # force charge, drawing from the grid
    DISCHARGE_EXPORT = "discharge_export"  # force discharge, exporting to grid
    HOLD = "hold"  # planner wants no charge/discharge; run as self consumption (never Standby)
    SELF_CONSUMPTION = "self_consumption"  # natural behaviour


@dataclass(frozen=True)
class BatteryConfig:
    """Physical battery limits."""

    capacity_kwh: float
    max_charge_kw: float
    max_discharge_kw: float
    round_trip_efficiency: float  # 0..1
    min_soc_pct: float  # planner floor (0..100); backup reserve may raise it
    max_soc_pct: float = 100.0
    cycle_cost_per_kwh: float = 0.0  # $ wear cost per kWh moved through the battery


@dataclass(frozen=True)
class EvPlanConfig:
    """EV charger limits and the current charging request."""

    enabled: bool
    min_kw: float
    max_kw: float
    energy_needed_kwh: float  # remaining energy wanted
    deadline_index: int  # slots (from plan start) before which energy is wanted
    value_per_kwh: float  # $ value of delivering one kWh (cost cap / urgency)


@dataclass(frozen=True)
class PlanInputs:
    """Everything the optimiser needs; all per-slot lists are the same length."""

    starts: list[datetime]  # timezone-aware slot start times
    pv_kw: list[float]
    load_kw: list[float]  # house load excluding the EV charger
    import_price: list[float]  # $/kWh
    export_price: list[float]  # $/kWh
    soc_kwh: float  # battery energy now
    reserve_kwh: float  # do not discharge below this
    battery: BatteryConfig
    ev: EvPlanConfig
    supply_charge_per_day: float = 0.0
    terminal_value_per_kwh: float | None = None  # None -> mean import price * eff
    import_limit_kw: float | None = None
    export_limit_kw: float | None = None


@dataclass
class PlanSlot:
    """Optimised result for one slot."""

    start: datetime
    pv_kw: float
    load_kw: float
    import_kw: float
    export_kw: float
    battery_kw: float  # +charge / -discharge
    ev_kw: float
    soc_pct: float  # at end of slot
    import_price: float
    export_price: float
    action: BatteryAction
    grid_charge_kw: float = 0.0
    charge_kw: float = 0.0  # battery charge rate planned (>= 0)
    discharge_kw: float = 0.0  # battery discharge rate planned (>= 0)
    ev_grid_kw: float = 0.0  # EV power not covered by this slot's forecast solar surplus


@dataclass
class Plan:
    """A complete optimisation result."""

    slots: list[PlanSlot]
    status: str  # "optimal" or a solver status string
    generated_at: datetime
    cost: float  # energy cost over horizon, excluding supply charge
    supply_cost: float
    baseline_cost: float  # no battery, no EV steering
    ev_unmet_kwh: float = 0.0
    notes: list[str] = field(default_factory=list)

    @property
    def total_cost(self) -> float:
        return self.cost + self.supply_cost

    @property
    def import_kwh(self) -> float:
        return sum(s.import_kw for s in self.slots) * SLOT_HOURS

    @property
    def export_kwh(self) -> float:
        return sum(s.export_kw for s in self.slots) * SLOT_HOURS

    @property
    def ev_kwh(self) -> float:
        return sum(s.ev_kw for s in self.slots) * SLOT_HOURS


@dataclass
class SlotRecord:
    """Measured history for one completed 5-minute slot (kWh unless noted)."""

    start: str  # ISO-8601 UTC
    pv_kwh: float
    load_kwh: float  # house load excluding EV
    import_kwh: float
    export_kwh: float
    battery_kwh: float  # +charge / -discharge
    ev_kwh: float
    soc_pct: float | None
    import_price: float
    export_price: float
    coverage: float  # fraction of the slot actually sampled (0..1)

    def to_dict(self) -> dict:
        return {k: round(v, 5) if isinstance(v, float) else v for k, v in self.__dict__.items()}

    @classmethod
    def from_dict(cls, data: dict) -> SlotRecord:
        return cls(**{k: data[k] for k in cls.__dataclass_fields__})
