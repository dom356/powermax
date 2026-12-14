"""PowerMax sensors."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from . import PowerMaxConfigEntry
from .coordinator import PlanState, PowerMaxCoordinator
from .core.models import BatteryAction
from .entity import PowerMaxEntity


@dataclass(frozen=True, kw_only=True)
class PowerMaxSensorDescription(SensorEntityDescription):
    value_fn: Callable[[PowerMaxCoordinator, PlanState], Any]
    attrs_fn: Callable[[PowerMaxCoordinator, PlanState], dict[str, Any]] | None = None


def _current_price(c: PowerMaxCoordinator, idx: int) -> float | None:
    try:
        return round(c.tariffs.rates_at(dt_util.now())[idx], 5)
    except Exception:  # no tariff yet
        return None


def _money(value: float | None) -> float | None:
    return None if value is None else round(value, 2)


def _part(d: PlanState, name: str) -> dict[str, Any]:
    return (d.summary or {}).get(name) or {}


def _decision_attrs(c: PowerMaxCoordinator, d: PlanState) -> dict[str, Any]:
    out: dict[str, Any] = {"error": d.error, "load_basis": d.load_basis}
    if d.decision:
        out.update(d.decision.as_dict())
    return out


SENSORS: tuple[PowerMaxSensorDescription, ...] = (
    PowerMaxSensorDescription(
        key="battery_action",
        device_class=SensorDeviceClass.ENUM,
        options=[a.value for a in BatteryAction],
        value_fn=lambda c, d: d.plan.slots[0].action.value if d.plan else None,
        attrs_fn=_decision_attrs,
    ),
    PowerMaxSensorDescription(
        key="planned_import_24h",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        suggested_display_precision=1,
        value_fn=lambda c, d: round(d.plan.import_kwh, 2) if d.plan else None,
    ),
    PowerMaxSensorDescription(
        key="planned_export_24h",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        suggested_display_precision=1,
        value_fn=lambda c, d: round(d.plan.export_kwh, 2) if d.plan else None,
    ),
    PowerMaxSensorDescription(
        key="planned_ev_energy_24h",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        suggested_display_precision=1,
        value_fn=lambda c, d: round(d.plan.ev_kwh, 2) if d.plan else None,
        attrs_fn=lambda c, d: {
            "unmet_kwh": round(d.plan.ev_unmet_kwh, 2) if d.plan else None,
            "remaining_kwh": round(c.settings.ev_remaining_kwh, 2),
        },
    ),
    PowerMaxSensorDescription(
        key="planned_cost_24h",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement="$",
        value_fn=lambda c, d: _money(d.plan.total_cost) if d.plan else None,
        attrs_fn=lambda c, d: {
            "energy_cost": _money(d.plan.cost) if d.plan else None,
            "supply_cost": _money(d.plan.supply_cost) if d.plan else None,
        },
    ),
    PowerMaxSensorDescription(
        key="planned_savings_24h",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement="$",
        value_fn=lambda c, d: _money(d.plan.baseline_cost - d.plan.total_cost) if d.plan else None,
        attrs_fn=lambda c, d: {
            "baseline_cost_no_battery": _money(d.plan.baseline_cost) if d.plan else None
        },
    ),
    PowerMaxSensorDescription(
        key="import_price",
        native_unit_of_measurement="$/kWh",
        value_fn=lambda c, d: _current_price(c, 0),
    ),
    PowerMaxSensorDescription(
        key="export_price",
        native_unit_of_measurement="$/kWh",
        value_fn=lambda c, d: _current_price(c, 1),
    ),
    PowerMaxSensorDescription(
        key="ev_target_power",
        native_unit_of_measurement="kW",
        device_class=SensorDeviceClass.POWER,
        suggested_display_precision=1,
        value_fn=lambda c, d: d.ev_live.get("target_kw") if d.ev_live else None,
        attrs_fn=lambda c, d: dict(d.ev_live),
    ),
    PowerMaxSensorDescription(
        key="ev_soc",
        native_unit_of_measurement="%",
        device_class=SensorDeviceClass.BATTERY,
        suggested_display_precision=0,
        value_fn=lambda c, d: c.settings.ev_soc_cached_pct,
        attrs_fn=lambda c, d: {
            "last_valid_reading": c.settings.ev_soc_cached_at,
            "target_pct": c.settings.ev_target_soc_pct,
            "remaining_kwh": round(c.settings.ev_remaining_kwh, 2),
            "driven_by_soc": c.settings.ev_soc_remaining_kwh is not None,
        },
    ),
    PowerMaxSensorDescription(
        key="right_now",
        native_unit_of_measurement="%",
        device_class=SensorDeviceClass.BATTERY,
        suggested_display_precision=0,
        value_fn=lambda c, d: _part(d, "right_now").get("soc_pct"),
        attrs_fn=lambda c, d: _part(d, "right_now"),
    ),
    PowerMaxSensorDescription(
        key="today_so_far",
        native_unit_of_measurement="$",
        device_class=SensorDeviceClass.MONETARY,
        value_fn=lambda c, d: _part(d, "today").get("grid_cost"),
        attrs_fn=lambda c, d: _part(d, "today"),
    ),
    PowerMaxSensorDescription(
        key="tariff_today",
        value_fn=lambda c, d: (_part(d, "tariff").get("current") or {}).get("name"),
        attrs_fn=lambda c, d: _part(d, "tariff"),
    ),
    PowerMaxSensorDescription(
        key="plan_summary",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda c, d: d.plan.generated_at if d.plan else None,
        attrs_fn=lambda c, d: _part(d, "plan"),
    ),
    PowerMaxSensorDescription(
        key="weather_today",
        value_fn=lambda c, d: _part(d, "weather").get("condition"),
        attrs_fn=lambda c, d: _part(d, "weather"),
    ),
    PowerMaxSensorDescription(
        key="history_days",
        native_unit_of_measurement="d",
        suggested_display_precision=1,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda c, d: round(d.history_days, 2),
        attrs_fn=lambda c, d: {"load_forecast_basis": d.load_basis},
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: PowerMaxConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    entities: list[SensorEntity] = [PowerMaxSensor(coordinator, d) for d in SENSORS]
    entities.append(PowerMaxPlanSensor(coordinator))
    async_add_entities(entities)


class PowerMaxSensor(PowerMaxEntity, SensorEntity):
    entity_description: PowerMaxSensorDescription

    def __init__(self, coordinator: PowerMaxCoordinator, description: PowerMaxSensorDescription):
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self):
        return self.entity_description.value_fn(self.coordinator, self.coordinator.data)

    @property
    def extra_state_attributes(self):
        fn = self.entity_description.attrs_fn
        return fn(self.coordinator, self.coordinator.data) if fn else None


class PowerMaxPlanSensor(PowerMaxEntity, SensorEntity):
    """Carries the full past-12h / next-24h series for the dashboard."""

    _unrecorded_attributes = frozenset({"slots"})  # large; keep out of the database

    def __init__(self, coordinator: PowerMaxCoordinator) -> None:
        super().__init__(coordinator, "plan")

    @property
    def native_value(self):
        d = self.coordinator.data
        if d.error and not d.plan:
            return "error"
        if d.error:
            return "stale"
        return "plan_only" if self.coordinator.settings.plan_only else "live"

    @property
    def extra_state_attributes(self):
        d = self.coordinator.data
        return {
            "error": d.error,
            "generated_at": d.plan.generated_at.isoformat() if d.plan else None,
            "pv_missing_slots": d.pv_missing_slots,
            "slots": d.view,
        }
