"""Live EV charge-rate follower.

The optimiser plans against the *forecast*, but the car should chase the sun
that is actually shining. This controller turns live readings into an EV power
target every few seconds-to-minutes:

    solar_kw = live PV - house load (excluding EV) - battery charge reserved from solar
    target   = max(solar_kw, planned non-solar EV power)

``planned non-solar EV power`` is the part of the plan's EV charging that the
optimiser could not cover from forecast solar (cheap grid energy, or a
ready-by deadline). The result is 0 or within ``[min_kw, max_kw]``.

Cloud flicker is handled by smoothing the surplus (EMA), requiring the surplus
to persist before starting, and tolerating a short shortfall before stopping.
"""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass
class FollowerState:
    ema_kw: float | None = None
    last_s: float | None = None
    above_since: float | None = None
    below_since: float | None = None


class SolarFollower:
    def __init__(
        self,
        min_kw: float,
        max_kw: float,
        ema_tau_s: float = 90.0,
        start_confirm_s: float = 90.0,
        grace_s: float = 180.0,
    ) -> None:
        self.min_kw = min_kw
        self.max_kw = max_kw
        self.ema_tau_s = ema_tau_s
        self.start_confirm_s = start_confirm_s
        self.grace_s = grace_s
        self.state = FollowerState()

    def reset(self) -> None:
        self.state = FollowerState()

    def configure(self, min_kw: float, max_kw: float) -> None:
        self.min_kw, self.max_kw = min_kw, max_kw

    def update(
        self,
        now_s: float,
        solar_surplus_kw: float,
        planned_kw: float,
        charging: bool,
    ) -> float:
        """Return the EV power target in kW (0 = off). ``now_s`` is monotonic seconds."""
        st = self.state
        surplus = max(0.0, solar_surplus_kw)
        if st.ema_kw is None or st.last_s is None:
            st.ema_kw = surplus
        else:
            alpha = 1.0 - math.exp(-max(0.0, now_s - st.last_s) / self.ema_tau_s)
            st.ema_kw += alpha * (surplus - st.ema_kw)
        st.last_s = now_s

        wanted = max(st.ema_kw, planned_kw)
        wanted = min(wanted, self.max_kw)

        if wanted >= self.min_kw:
            st.below_since = None
            if planned_kw >= self.min_kw or charging:
                return wanted  # planned energy, or already running: no start delay
            if st.above_since is None:
                st.above_since = now_s
            return wanted if now_s - st.above_since >= self.start_confirm_s else 0.0

        st.above_since = None
        if charging:
            if st.below_since is None:
                st.below_since = now_s
            if now_s - st.below_since < self.grace_s:
                return self.min_kw  # ride out a passing cloud at the minimum rate
        else:
            st.below_since = None
        return 0.0
