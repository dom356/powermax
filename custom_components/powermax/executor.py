"""Applies the plan to the Sigenergy battery and AC charger.

In plan-only mode nothing is written: the decision is computed and reported so
it can be reviewed, but no service call is made against any control entity.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import (
    CONF_EMS_SELECT,
    CONF_ESS_CHARGE_LIMIT,
    CONF_ESS_DISCHARGE_LIMIT,
    CONF_EV_CURRENT,
    CONF_EV_PHASES,
    CONF_EV_START,
    CONF_EV_STOP,
    CONF_EV_VOLTAGE,
    CONF_MODE_CHARGE,
    CONF_MODE_DISCHARGE,
    CONF_MODE_SELF,
    CONF_REMOTE_EMS_SWITCH,
    MODE_CHANGE_MIN_INTERVAL_S,
)
from .core.models import BatteryAction, PlanSlot

if TYPE_CHECKING:
    from .coordinator import PowerMaxCoordinator

_LOGGER = logging.getLogger(__name__)
_BAD = (STATE_UNAVAILABLE, STATE_UNKNOWN, None)
EV_CHARGING_THRESHOLD_KW = 0.1
EV_SWITCH_MIN_INTERVAL_S = 60


@dataclass
class Decision:
    """What the planner wants right now, and what (if anything) was done."""

    time: datetime
    plan_only: bool
    battery_action: str
    battery_option: str | None
    battery_current: str | None
    ev_kw: float
    ev_amps: float | None
    battery_rate_kw: float | None = None
    executed: bool = False
    messages: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "time": self.time.isoformat(),
            "plan_only": self.plan_only,
            "battery_action": self.battery_action,
            "battery_option": self.battery_option,
            "battery_current_option": self.battery_current,
            "ev_kw": round(self.ev_kw, 2),
            "ev_amps": self.ev_amps,
            "battery_rate_kw": self.battery_rate_kw,
            "executed": self.executed,
            "messages": self.messages,
        }


class Executor:
    def __init__(self, hass: HomeAssistant, coordinator: PowerMaxCoordinator) -> None:
        self.hass = hass
        self.coordinator = coordinator
        self._last_mode_change: datetime | None = None
        self._last_ev_switch: datetime | None = None
        self._wrote_mode = False  # True once PowerMax has changed the battery mode
        self._orig_limits: dict[str, float | None] = {}  # value before we first wrote a limit
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------ helpers
    @property
    def _cfg(self) -> dict[str, Any]:
        return self.coordinator.config

    def _option_for(self, action: BatteryAction) -> str:
        return {
            BatteryAction.CHARGE_GRID: self._cfg[CONF_MODE_CHARGE],
            BatteryAction.DISCHARGE_EXPORT: self._cfg[CONF_MODE_DISCHARGE],
            # Standby is never used: a battery that is not actively charging or
            # discharging is simply powering the house (self consumption).
            BatteryAction.HOLD: self._cfg[CONF_MODE_SELF],
            BatteryAction.SELF_CONSUMPTION: self._cfg[CONF_MODE_SELF],
        }[action]

    def amps_for_kw(self, kw: float) -> float:
        volts, phases = self._cfg[CONF_EV_VOLTAGE], int(self._cfg[CONF_EV_PHASES])
        return kw * 1000.0 / (volts * phases)

    def _state(self, entity_id: str | None):
        return self.hass.states.get(entity_id) if entity_id else None

    # ------------------------------------------------------------------- decide
    def _rate_target(self, slot: PlanSlot) -> tuple[str | None, float | None]:
        """(limit entity, kW) the plan wants for an actively charging/discharging slot."""
        if slot.action is BatteryAction.CHARGE_GRID:
            return self._cfg.get(CONF_ESS_CHARGE_LIMIT), max(slot.charge_kw, slot.battery_kw)
        if slot.action is BatteryAction.DISCHARGE_EXPORT:
            return self._cfg.get(CONF_ESS_DISCHARGE_LIMIT), max(slot.discharge_kw, -slot.battery_kw)
        return None, None

    def decide(self, slot: PlanSlot, now: datetime) -> Decision:
        option = self._option_for(slot.action)
        select = self._state(self._cfg[CONF_EMS_SELECT])
        _, rate = self._rate_target(slot)
        amps = None
        if slot.ev_kw > 0:
            amps = round(self.amps_for_kw(slot.ev_kw), 1)
        return Decision(
            time=now,
            plan_only=self.coordinator.settings.plan_only,
            battery_action=slot.action.value,
            battery_option=option,
            battery_current=select.state if select else None,
            ev_kw=slot.ev_kw,
            ev_amps=amps,
            battery_rate_kw=None if rate is None else round(rate, 1),
        )

    # -------------------------------------------------------------------- apply
    async def async_apply(self, slot: PlanSlot, now: datetime) -> Decision:
        """Decide and, unless in plan-only mode, drive the battery.

        The EV is driven separately by the live follower (``async_apply_ev``).
        """
        decision = self.decide(slot, now)
        if decision.plan_only:
            decision.messages.append("Plan-only mode: no commands sent")
            return decision
        async with self._lock:
            await self._apply_battery(decision, slot, now)
            decision.executed = True
        return decision

    async def _apply_battery(self, decision: Decision, slot: PlanSlot, now: datetime) -> None:
        entity = self._cfg[CONF_EMS_SELECT]
        state = self._state(entity)
        if state is None or state.state in _BAD:
            decision.messages.append(f"{entity} unavailable; battery not changed")
            return
        limit_entity, rate = self._rate_target(slot)
        command_mode = limit_entity is not None or rate is not None
        mode_change = state.state != decision.battery_option
        if mode_change:
            if (
                self._last_mode_change
                and (now - self._last_mode_change).total_seconds() < MODE_CHANGE_MIN_INTERVAL_S
            ):
                decision.messages.append("Battery mode change held back (hysteresis)")
                return
            if options := state.attributes.get("options"):
                if decision.battery_option not in options:
                    decision.messages.append(
                        f"'{decision.battery_option}' is not one of {options}; battery not changed"
                    )
                    return

        # Entering a command mode: cap the rate first so the battery never runs
        # uncapped, even briefly. Leaving one: change mode first, then lift the cap.
        if command_mode:
            await self._set_limit(limit_entity, rate, decision)
        if mode_change:
            await self._ensure_remote_ems(decision)
            _LOGGER.info("Setting %s to '%s'", entity, decision.battery_option)
            await self.hass.services.async_call(
                "select",
                "select_option",
                {"entity_id": entity, "option": decision.battery_option},
                blocking=True,
            )
            self._last_mode_change = now
            self._wrote_mode = True
            decision.messages.append(f"Battery mode -> {decision.battery_option}")
        if not command_mode:
            await self._restore_limits(decision.messages)

    async def _set_limit(self, entity: str | None, kw: float | None, decision: Decision) -> None:
        if not entity or kw is None:
            decision.messages.append("No power-limit entity configured; battery rate not controlled")
            return
        state = self._state(entity)
        if state is None or state.state == STATE_UNAVAILABLE:
            decision.messages.append(
                f"{entity} unavailable (is it enabled?); battery runs at the inverter's own rate"
            )
            return
        lo = float(state.attributes.get("min", 0.0))
        hi = float(state.attributes.get("max", self._max_kw_for(entity)))
        target = round(max(lo, min(hi, kw)), 1)
        try:
            current: float | None = float(state.state)
        except ValueError:
            current = None  # "unknown": the inverter reports no limit
        if entity not in self._orig_limits:
            self._orig_limits[entity] = current
        if current is not None and abs(current - target) < 0.2:
            return
        await self.hass.services.async_call(
            "number", "set_value", {"entity_id": entity, "value": target}, blocking=True
        )
        self._wrote_mode = True
        decision.messages.append(f"{entity} -> {target:g} kW")

    def _max_kw_for(self, entity: str) -> float:
        # the rates the latest plan resolved (from the Sigenergy rated-power sensors,
        # or the typed-in fallback numbers)
        if entity == self._cfg.get(CONF_ESS_CHARGE_LIMIT):
            return float(self.coordinator.max_charge_kw or self._cfg.get("battery_max_charge_kw") or 0.0)
        return float(
            self.coordinator.max_discharge_kw or self._cfg.get("battery_max_discharge_kw") or 0.0
        )

    async def _restore_limits(self, messages: list[str]) -> None:
        """Put any power limit we lowered back to what it was (or the battery maximum)."""
        for entity, original in list(self._orig_limits.items()):
            state = self._state(entity)
            if state is None or state.state == STATE_UNAVAILABLE:
                continue
            value = original if original is not None else self._max_kw_for(entity)
            hi = float(state.attributes.get("max", value))
            value = min(value, hi)
            try:
                current = float(state.state)
            except ValueError:
                current = None
            if current is None or abs(current - value) >= 0.2:
                await self.hass.services.async_call(
                    "number", "set_value", {"entity_id": entity, "value": value}, blocking=True
                )
                messages.append(f"{entity} restored to {value:g} kW")
            del self._orig_limits[entity]

    async def _ensure_remote_ems(self, decision: Decision) -> None:
        """Remote EMS must be on before the mode select is usable (per integration docs)."""
        switch = self._cfg.get(CONF_REMOTE_EMS_SWITCH)
        state = self._state(switch)
        if not switch or state is None or state.state != "off":
            return
        await self.hass.services.async_call(
            "switch", "turn_on", {"entity_id": switch}, blocking=True
        )
        for _ in range(60):  # the integration confirms within 60 s
            current = self._state(switch)
            if current and current.state == "on":
                decision.messages.append("Remote EMS enabled")
                return
            await asyncio.sleep(1)
        decision.messages.append("Remote EMS did not confirm within 60 s")

    # ----------------------------------------------------------------------- EV
    async def async_apply_ev(self, target_kw: float, now: datetime) -> list[str]:
        """Drive the charger toward ``target_kw`` (0 = stop). No-op in plan-only mode."""
        messages: list[str] = []
        if self.coordinator.settings.plan_only:
            return messages
        async with self._lock:
            await self._apply_ev(target_kw, now, messages)
        return messages

    async def _apply_ev(self, target_kw: float, now: datetime, messages: list[str]) -> None:
        power = self.coordinator.read_ev_kw()
        charging = power is not None and power > EV_CHARGING_THRESHOLD_KW
        if target_kw <= 0:
            if charging and self._ev_switch_allowed(now):
                await self._press(self._cfg[CONF_EV_STOP])
                self._last_ev_switch = now
                messages.append("EV charging stopped")
            return

        current_entity = self._cfg[CONF_EV_CURRENT]
        state = self._state(current_entity)
        if state is None or state.state in _BAD:
            messages.append(f"{current_entity} unavailable; EV not changed")
            return
        amps = round(self.amps_for_kw(target_kw))  # whole amps
        lo = float(state.attributes.get("min", 6))
        hi = float(state.attributes.get("max", amps))
        amps = max(lo, min(hi, amps))
        try:
            current = float(state.state)
        except ValueError:
            current = None
        if current is None or abs(current - amps) >= 1.0:
            await self.hass.services.async_call(
                "number",
                "set_value",
                {"entity_id": current_entity, "value": amps},
                blocking=True,
            )
            messages.append(f"EV current -> {amps:g} A")
        if not charging and self._ev_switch_allowed(now):
            await self._press(self._cfg[CONF_EV_START])
            self._last_ev_switch = now
            messages.append("EV charging started")

    def _ev_switch_allowed(self, now: datetime) -> bool:
        return (
            self._last_ev_switch is None
            or (now - self._last_ev_switch).total_seconds() >= EV_SWITCH_MIN_INTERVAL_S
        )

    async def _press(self, entity_id: str) -> None:
        await self.hass.services.async_call(
            "button", "press", {"entity_id": entity_id}, blocking=True
        )

    # ------------------------------------------------------------------ failsafe
    async def async_failsafe(self, reason: str) -> list[str]:
        """Planning has failed for too long: return the battery to its natural mode."""
        if self.coordinator.settings.plan_only:
            return []
        return await self._restore_natural_mode(f"Failsafe ({reason})")

    async def async_restore_on_plan_only(self) -> list[str]:
        """Leaving live control: undo our own battery override, if we made one."""
        return await self._restore_natural_mode("Switched to plan-only")

    async def _restore_natural_mode(self, why: str) -> list[str]:
        if not self._wrote_mode:
            return []  # we never changed anything, so leave the hardware alone
        entity = self._cfg[CONF_EMS_SELECT]
        state = self._state(entity)
        target = self._cfg[CONF_MODE_SELF]
        messages: list[str] = []
        async with self._lock:
            if state is not None and state.state not in _BAD and state.state != target:
                _LOGGER.warning("%s: setting %s to '%s'", why, entity, target)
                await self.hass.services.async_call(
                    "select",
                    "select_option",
                    {"entity_id": entity, "option": target},
                    blocking=True,
                )
                self._last_mode_change = dt_util.utcnow()
                messages.append(f"{why}: battery -> {target}")
            await self._restore_limits(messages)
            self._wrote_mode = False
        return messages
