"""Coordinator: gathers inputs, plans, records history, drives the executor."""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .const import (
    CONF_BACKUP_SOC_ENTITY,
    CONF_BATTERY_POWER_ENTITY,
    CONF_CAPACITY_KWH,
    CONF_CYCLE_COST,
    CONF_DEFAULT_LOAD_KW,
    CONF_EFFICIENCY_PCT,
    CONF_EV_CURRENT,
    CONF_EV_MIN_AMPS,
    CONF_EV_PHASES,
    CONF_EV_POWER_ENTITY,
    CONF_EV_VOLTAGE,
    CONF_GRID_POWER_ENTITY,
    CONF_INITIAL_TARIFF,
    CONF_LOAD_ENTITY,
    CONF_LOAD_INCLUDES_EV,
    CONF_MAX_CHARGE_KW,
    CONF_MAX_DISCHARGE_KW,
    CONF_MIN_SOC_PCT,
    CONF_PV_ENTITY,
    CONF_SOC_ENTITY,
    DEFAULTS,
    DOMAIN,
    EV_CONTROL_INTERVAL_S,
    EV_MODE_OFF,
    EV_MODE_READY_BY,
    EV_MODE_SOLAR_CHEAP,
    EV_MUST_HAVE_VALUE,
    HISTORY_VIEW_SLOTS,
    PLAN_SLOTS,
    PLAN_STALE_AFTER_S,
    REPLAN_INTERVAL_MIN,
    SAMPLE_INTERVAL_S,
)
from .core.accumulator import SlotAccumulator, prune, slot_floor
from .core.ev_follow import SolarFollower
from .core.load_forecast import forecast_load_kw, history_days
from .core.models import (
    SLOT_HOURS,
    SLOT_MINUTES,
    BatteryConfig,
    EvPlanConfig,
    Plan,
    PlanInputs,
    PlanSlot,
    SlotRecord,
)
from .core.optimizer import optimise
from .core.solar_forecast import parse_wh_period, pv_for_slots
from .core.tariff import Tariff, TariffError, TariffSchedule, parse_tariff
from .executor import EV_CHARGING_THRESHOLD_KW, Decision, Executor

_LOGGER = logging.getLogger(__name__)
_BAD = (STATE_UNAVAILABLE, STATE_UNKNOWN, None)
FORECAST_SOLAR_DOMAIN = "forecast_solar"
SAVE_DELAY_S = 30
EV_PLAN_MAX_AGE_S = 900  # ignore a plan older than this for live EV control


class PlanError(Exception):
    """The plan could not be produced from current inputs."""


@dataclass
class Settings:
    """User-adjustable runtime settings (exposed as entities, persisted)."""

    plan_only: bool = True  # SAFE DEFAULT: never write to hardware
    ev_mode: str = EV_MODE_OFF
    ev_energy_needed_kwh: float = 0.0
    ev_delivered_kwh: float = 0.0  # delivered since ev_energy_needed was set
    ev_ready_by: str = "07:00"
    ev_max_price: float = 0.15  # $/kWh the car is "worth" in solar/cheap mode

    @property
    def ev_remaining_kwh(self) -> float:
        return max(0.0, self.ev_energy_needed_kwh - self.ev_delivered_kwh)


@dataclass
class PlanState:
    """Latest result published to entities."""

    plan: Plan | None = None
    error: str | None = None
    decision: Decision | None = None
    load_basis: str = ""
    pv_missing_slots: int = 0
    history_days: float = 0.0
    updated: datetime | None = None
    view: list[dict[str, Any]] = field(default_factory=list)
    ev_live: dict[str, Any] = field(default_factory=dict)  # latest live EV follower output


def to_kw(state) -> float | None:
    """Read a power sensor and return kW, honouring its declared unit."""
    if state is None or state.state in _BAD:
        return None
    try:
        value = float(state.state)
    except ValueError:
        return None
    unit = (state.attributes.get("unit_of_measurement") or "kW").lower()
    if unit == "w":
        return value / 1000.0
    if unit == "mw":
        return value * 1000.0
    return value  # kW (or unitless: assumed kW)


class PowerMaxCoordinator(DataUpdateCoordinator[PlanState]):
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            config_entry=entry,
            update_interval=timedelta(minutes=REPLAN_INTERVAL_MIN),
        )
        self.config: dict[str, Any] = {**DEFAULTS, **entry.data, **entry.options}
        self.settings = Settings()
        self.tariffs = TariffSchedule()
        self.history: list[SlotRecord] = []
        self._acc = SlotAccumulator()
        self._follower = SolarFollower(0.0, 0.0)
        self._last_sample: datetime | None = None
        self._last_good_plan: datetime | None = None
        self.executor = Executor(hass, self)
        self._tariff_store = Store(hass, 1, f"{DOMAIN}.tariffs")
        self._history_store = Store(hass, 1, f"{DOMAIN}.history")
        self._settings_store = Store(hass, 1, f"{DOMAIN}.settings")
        self.data = PlanState()

    # ------------------------------------------------------------------ lifecycle
    async def async_setup(self) -> None:
        if (raw := await self._settings_store.async_load()) is not None:
            known = {k: v for k, v in raw.items() if k in Settings.__dataclass_fields__}
            self.settings = Settings(**known)
        if (raw := await self._history_store.async_load()) is not None:
            self.history = [SlotRecord.from_dict(r) for r in raw.get("records", [])]
        if (raw := await self._tariff_store.async_load()) is not None:
            self.tariffs = TariffSchedule.from_list(raw.get("versions", []))
        if not self.tariffs.versions and (initial := self.config.get(CONF_INITIAL_TARIFF)):
            self.tariffs.add(parse_tariff(initial))
            await self._save_tariffs()

        self.config_entry.async_on_unload(
            async_track_time_interval(
                self.hass, self._async_sample, timedelta(seconds=SAMPLE_INTERVAL_S)
            )
        )
        self.config_entry.async_on_unload(
            async_track_time_interval(
                self.hass, self._async_ev_control, timedelta(seconds=EV_CONTROL_INTERVAL_S)
            )
        )

    async def async_shutdown(self) -> None:
        await super().async_shutdown()
        await self._history_store.async_save(self._history_payload())
        await self._settings_store.async_save(asdict(self.settings))

    # ------------------------------------------------------------------ persistence
    def _history_payload(self) -> dict[str, Any]:
        return {"records": [r.to_dict() for r in self.history]}

    @callback
    def _schedule_history_save(self) -> None:
        self._history_store.async_delay_save(self._history_payload, SAVE_DELAY_S)

    @callback
    def schedule_settings_save(self) -> None:
        self._settings_store.async_delay_save(lambda: asdict(self.settings), 1)

    async def _save_tariffs(self) -> None:
        await self._tariff_store.async_save({"versions": self.tariffs.to_list()})

    async def async_set_tariff(self, tariff: Tariff) -> None:
        """Add (or replace by effective date) a tariff version and replan."""
        self.tariffs.add(tariff)
        await self._save_tariffs()
        await self.async_request_refresh()

    def update_settings(self, **changes: Any) -> None:
        for key, value in changes.items():
            setattr(self.settings, key, value)
        if "ev_energy_needed_kwh" in changes:
            self.settings.ev_delivered_kwh = 0.0
        self.schedule_settings_save()
        self.async_update_listeners()
        self.hass.async_create_task(self.async_request_refresh())

    # --------------------------------------------------------------------- readers
    def _state(self, key: str):
        return self.hass.states.get(self.config[key])

    def read_ev_kw(self) -> float | None:
        return to_kw(self._state(CONF_EV_POWER_ENTITY))

    # -------------------------------------------------------------------- sampling
    async def _async_sample(self, now: datetime) -> None:
        """Every minute: integrate readings into 5-minute history."""
        pv = to_kw(self._state(CONF_PV_ENTITY))
        load = to_kw(self._state(CONF_LOAD_ENTITY))
        grid = to_kw(self._state(CONF_GRID_POWER_ENTITY))
        battery = to_kw(self._state(CONF_BATTERY_POWER_ENTITY))
        ev = self.read_ev_kw() or 0.0
        soc_state = self._state(CONF_SOC_ENTITY)
        if None in (pv, load, grid, battery):
            return  # skip this sample; the accumulator caps gaps
        try:
            soc = float(soc_state.state) if soc_state and soc_state.state not in _BAD else None
        except ValueError:
            soc = None

        house = load - ev if self.config[CONF_LOAD_INCLUDES_EV] else load
        house = max(0.0, house)
        try:
            imp_price, exp_price = self.tariffs.rates_at(dt_util.as_local(now))
        except TariffError:
            imp_price = exp_price = 0.0

        if self._last_sample is not None:
            gap = min(max((now - self._last_sample).total_seconds(), 0.0), 300.0)
            self.settings.ev_delivered_kwh += ev * gap / 3600.0
        self._last_sample = now

        done = self._acc.add(now, max(0.0, pv), house, grid, battery, ev, soc, imp_price, exp_price)
        if done:
            self.history.extend(done)
            self.history = prune(self.history, now)
            self._schedule_history_save()
            self.schedule_settings_save()

    # ------------------------------------------------------------- live EV control
    def _plan_slot_at(self, now: datetime) -> PlanSlot | None:
        """The slot of the latest plan containing ``now`` (None if the plan is stale)."""
        plan = self.data.plan
        if plan is None or self._last_good_plan is None:
            return None
        if (now - self._last_good_plan).total_seconds() > EV_PLAN_MAX_AGE_S:
            return None
        for slot in plan.slots:
            start = slot.start.astimezone(timezone.utc)
            if start <= now < start + timedelta(minutes=SLOT_MINUTES):
                return slot
        return None

    async def _async_ev_control(self, now: datetime) -> None:
        """Every 30 s: steer the EV to the sun that is shining *now*.

        The plan (built on the forecast) only contributes (a) the battery charge
        it wants to keep from solar and (b) EV energy it deliberately schedules
        from the grid. Everything else follows live PV minus live house load.
        """
        s, cfg = self.settings, self.config
        if s.ev_mode == EV_MODE_OFF:
            self._follower.reset()
            self.data.ev_live = {}
            return
        try:
            min_kw, max_kw = self.ev_limits_kw()
        except PlanError:
            return
        self._follower.configure(min_kw, max_kw)
        pv = to_kw(self._state(CONF_PV_ENTITY))
        load = to_kw(self._state(CONF_LOAD_ENTITY))
        if pv is None or load is None:
            return  # no live data: leave the charger as it is
        ev_now = self.read_ev_kw() or 0.0
        house = max(0.0, load - ev_now) if cfg[CONF_LOAD_INCLUDES_EV] else max(0.0, load)

        slot = self._plan_slot_at(now)
        reserved = max(0.0, slot.charge_kw - slot.grid_charge_kw) if slot else 0.0
        try:
            export_price = self.tariffs.rates_at(dt_util.as_local(now))[1]
        except TariffError:
            export_price = 0.0
        ready_by = s.ev_mode == EV_MODE_READY_BY
        # Diverting solar to the car forgoes the export payment; do it only if the
        # car is worth more than that (a ready-by request always is).
        solar_ok = ready_by or export_price <= s.ev_max_price
        surplus = pv - house - reserved if solar_ok else 0.0
        planned = 0.0
        if slot:
            planned = slot.ev_kw if ready_by else slot.ev_grid_kw
        charging = ev_now > EV_CHARGING_THRESHOLD_KW

        if s.ev_remaining_kwh <= 0:
            target = 0.0
        else:
            target = self._follower.update(now.timestamp(), surplus, planned, charging)
        messages = await self.executor.async_apply_ev(target, now)
        self.data.ev_live = {
            "target_kw": round(target, 2),
            "live_solar_surplus_kw": round(surplus, 2),
            "planned_kw": round(planned, 2),
            "battery_solar_reserved_kw": round(reserved, 2),
            "updated": now.isoformat(),
            "messages": messages,
        }
        self.async_update_listeners()

    # -------------------------------------------------------------------- planning
    def ev_limits_kw(self) -> tuple[float, float]:
        """Charger (min, max) power in kW from its current-limit entity."""
        cfg = self.config
        current = self._state(CONF_EV_CURRENT)
        try:
            max_amps = float(current.attributes["max"])
        except (AttributeError, KeyError, TypeError, ValueError):
            raise PlanError(f"Cannot read max current from {cfg[CONF_EV_CURRENT]}") from None
        per_amp_kw = cfg[CONF_EV_VOLTAGE] * int(cfg[CONF_EV_PHASES]) / 1000.0
        return cfg[CONF_EV_MIN_AMPS] * per_amp_kw, max_amps * per_amp_kw

    def _ev_config(self, now: datetime, starts: list[datetime]) -> EvPlanConfig:
        s, cfg = self.settings, self.config
        if s.ev_mode == EV_MODE_OFF or s.ev_remaining_kwh <= 0:
            return EvPlanConfig(False, 0, 0, 0, 0, 0)
        min_kw, max_kw = self.ev_limits_kw()

        if s.ev_mode == EV_MODE_READY_BY:
            hh, mm = (int(x) for x in s.ev_ready_by.split(":")[:2])
            local_now = dt_util.as_local(now)
            deadline = local_now.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if deadline <= local_now:
                deadline += timedelta(days=1)
            idx = sum(1 for st in starts if st < deadline)
            return EvPlanConfig(True, min_kw, max_kw, s.ev_remaining_kwh, idx, EV_MUST_HAVE_VALUE)
        assert s.ev_mode == EV_MODE_SOLAR_CHEAP
        return EvPlanConfig(
            True, min_kw, max_kw, s.ev_remaining_kwh, len(starts), max(0.0, s.ev_max_price)
        )

    def solar_forecast_kw(self, starts: list[datetime]) -> tuple[list[float], int]:
        """Forecast.Solar PV power per slot, summed over all its loaded config entries.

        Reads the same ``wh_period`` data the Home Assistant Energy dashboard
        uses from the Forecast.Solar integration (energy per period, kWh/period
        ending at each timestamp). Several entries (one per roof plane) are summed.
        """
        entries = [
            e
            for e in self.hass.config_entries.async_entries(FORECAST_SOLAR_DOMAIN)
            if e.state is ConfigEntryState.LOADED
        ]
        if not entries:
            raise PlanError("Forecast.Solar integration is not set up or not loaded")
        totals = [0.0] * len(starts)
        missing = 0
        found = False
        for entry in entries:
            wh_period = getattr(getattr(entry.runtime_data, "data", None), "wh_period", None)
            periods = parse_wh_period(wh_period)
            if not periods:
                continue
            found = True
            values, miss = pv_for_slots(periods, starts, SLOT_MINUTES)
            totals = [a + b for a, b in zip(totals, values)]
            missing = max(missing, miss)
        if not found:
            raise PlanError("Forecast.Solar has no forecast data yet")
        return totals, missing

    def build_inputs(self, now: datetime) -> tuple[PlanInputs, str, int]:
        cfg = self.config
        first = slot_floor(now)
        utc_starts = [first + timedelta(minutes=SLOT_MINUTES * i) for i in range(PLAN_SLOTS)]
        starts = [dt_util.as_local(s) for s in utc_starts]

        pv, missing = self.solar_forecast_kw(starts)

        # battery state
        soc_state = self._state(CONF_SOC_ENTITY)
        if soc_state is None or soc_state.state in _BAD:
            raise PlanError(f"{cfg[CONF_SOC_ENTITY]} unavailable")
        try:
            soc_pct = float(soc_state.state)
        except ValueError:
            raise PlanError(f"{cfg[CONF_SOC_ENTITY]} is not numeric") from None
        capacity = float(cfg[CONF_CAPACITY_KWH])
        reserve_pct = 0.0
        backup = self._state(CONF_BACKUP_SOC_ENTITY)
        if backup is not None and backup.state not in _BAD:
            try:
                reserve_pct = float(backup.state)
            except ValueError:
                pass
        battery = BatteryConfig(
            capacity_kwh=capacity,
            max_charge_kw=float(cfg[CONF_MAX_CHARGE_KW]),
            max_discharge_kw=float(cfg[CONF_MAX_DISCHARGE_KW]),
            round_trip_efficiency=float(cfg[CONF_EFFICIENCY_PCT]) / 100.0,
            min_soc_pct=float(cfg[CONF_MIN_SOC_PCT]),
            cycle_cost_per_kwh=float(cfg[CONF_CYCLE_COST]),
        )

        # prices
        try:
            rates = [self.tariffs.rates_at(s) for s in starts]
            supply = self.tariffs.supply_charge_at(starts[0])
        except TariffError as err:
            raise PlanError(str(err)) from err

        load, basis = forecast_load_kw(
            self.history, starts, float(cfg[CONF_DEFAULT_LOAD_KW]), now=now
        )
        inputs = PlanInputs(
            starts=starts,
            pv_kw=pv,
            load_kw=load,
            import_price=[r[0] for r in rates],
            export_price=[r[1] for r in rates],
            soc_kwh=soc_pct / 100.0 * capacity,
            reserve_kwh=reserve_pct / 100.0 * capacity,
            battery=battery,
            ev=self._ev_config(now, starts),
            supply_charge_per_day=supply,
        )
        return inputs, basis, missing

    async def _async_update_data(self) -> PlanState:
        now = dt_util.utcnow()
        previous = self.data
        state = PlanState(
            plan=previous.plan,  # keep last plan visible if this attempt fails
            decision=previous.decision,
            load_basis=previous.load_basis,
            pv_missing_slots=previous.pv_missing_slots,
            history_days=history_days(self.history),
            updated=now,
        )
        try:
            inputs, basis, missing = self.build_inputs(now)
            plan: Plan = await self.hass.async_add_executor_job(optimise, inputs)
        except (PlanError, RuntimeError, ValueError) as err:
            state.error = str(err)
            _LOGGER.warning("Planning failed: %s", err)
            stale = (
                self._last_good_plan is None
                or (now - self._last_good_plan).total_seconds() > PLAN_STALE_AFTER_S
            )
            if stale:
                msgs = await self.executor.async_failsafe(str(err))
                if state.decision and msgs:
                    state.decision.messages.extend(msgs)
            state.view = self.build_view(state.plan, now)
            return state

        self._last_good_plan = now
        state.plan, state.error = plan, None
        state.load_basis, state.pv_missing_slots = basis, missing
        state.ev_live = previous.ev_live
        state.decision = await self.executor.async_apply(plan.slots[0], now)
        state.view = self.build_view(plan, now)
        return state

    # ------------------------------------------------------------------ dashboard
    def build_view(self, plan: Plan | None, now: datetime) -> list[dict[str, Any]]:
        """Past-12h actuals followed by the next-24h plan, for the dashboard."""
        rows: list[dict[str, Any]] = []
        first = slot_floor(now)
        cutoff = first - timedelta(minutes=SLOT_MINUTES * HISTORY_VIEW_SLOTS)
        for rec in self.history:
            start = datetime.fromisoformat(rec.start)
            if cutoff <= start < first:
                k = 1.0 / SLOT_HOURS  # kWh per slot -> average kW
                rows.append(
                    {
                        "t": dt_util.as_local(start).isoformat(),
                        "kind": "actual",
                        "pv": round(rec.pv_kwh * k, 3),
                        "load": round(rec.load_kwh * k, 3),
                        "imp": round(rec.import_kwh * k, 3),
                        "exp": round(rec.export_kwh * k, 3),
                        "bat": round(rec.battery_kwh * k, 3),
                        "ev": round(rec.ev_kwh * k, 3),
                        "soc": None if rec.soc_pct is None else round(rec.soc_pct, 1),
                        "pi": rec.import_price,
                        "pe": rec.export_price,
                        "act": None,
                    }
                )
        if plan:
            for s in plan.slots:
                rows.append(
                    {
                        "t": s.start.isoformat(),
                        "kind": "plan",
                        "pv": round(s.pv_kw, 3),
                        "load": round(s.load_kw, 3),
                        "imp": round(s.import_kw, 3),
                        "exp": round(s.export_kw, 3),
                        "bat": round(s.battery_kw, 3),
                        "ev": round(s.ev_kw, 3),
                        "soc": round(s.soc_pct, 1),
                        "pi": s.import_price,
                        "pe": s.export_price,
                        "act": s.action.value,
                    }
                )
        return rows
