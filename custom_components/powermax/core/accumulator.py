"""Integrate instantaneous power samples into completed 5-minute slot records."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .models import SLOT_MINUTES, SlotRecord

MAX_SAMPLE_GAP_S = 300.0  # do not integrate across gaps longer than this


def slot_floor(moment: datetime) -> datetime:
    """Floor a datetime to its 5-minute slot start (UTC)."""
    utc = moment.astimezone(timezone.utc)
    return utc.replace(minute=(utc.minute // SLOT_MINUTES) * SLOT_MINUTES, second=0, microsecond=0)


class SlotAccumulator:
    """Accumulates kWh over the current slot; emits a SlotRecord at each boundary.

    All powers are in kW. ``add`` is called with the time since the previous
    sample; the previous reading is assumed to hold until the next one
    (left-Riemann), which is appropriate for polled sensors.
    """

    def __init__(self) -> None:
        self._slot: datetime | None = None
        self._last_time: datetime | None = None
        self._prices: tuple[float, float] = (0.0, 0.0)  # prices seen in the open slot
        self._reset_sums()

    def _reset_sums(self) -> None:
        self._pv = self._load = self._imp = self._exp = self._bat = self._ev = 0.0
        self._seconds = 0.0
        self._soc: float | None = None

    def add(
        self,
        now: datetime,
        pv_kw: float,
        load_kw: float,
        grid_kw: float,  # +import / -export
        battery_kw: float,  # +charge / -discharge
        ev_kw: float,
        soc_pct: float | None,
        import_price: float,
        export_price: float,
    ) -> list[SlotRecord]:
        """Add a sample taken at ``now``; return any slots completed by it."""
        completed: list[SlotRecord] = []
        slot = slot_floor(now)
        if self._slot is None:
            self._slot = slot
        if slot != self._slot:
            completed.append(self._finish(*self._prices))
            self._slot = slot
            self._reset_sums()

        if self._last_time is not None:
            gap = (now - self._last_time).total_seconds()
            dt = min(max(gap, 0.0), MAX_SAMPLE_GAP_S)
            # never credit time from before this slot started
            dt = min(dt, (now - slot).total_seconds()) if dt else 0.0
            hours = dt / 3600.0
            self._pv += pv_kw * hours
            self._load += load_kw * hours
            self._imp += max(grid_kw, 0.0) * hours
            self._exp += max(-grid_kw, 0.0) * hours
            self._bat += battery_kw * hours
            self._ev += ev_kw * hours
            self._seconds += dt
        self._last_time = now
        self._prices = (import_price, export_price)
        if soc_pct is not None:
            self._soc = soc_pct
        return completed

    def _finish(self, import_price: float, export_price: float) -> SlotRecord:
        assert self._slot is not None
        return SlotRecord(
            start=self._slot.isoformat(),
            pv_kwh=self._pv,
            load_kwh=self._load,
            import_kwh=self._imp,
            export_kwh=self._exp,
            battery_kwh=self._bat,
            ev_kwh=self._ev,
            soc_pct=self._soc,
            import_price=import_price,
            export_price=export_price,
            coverage=min(1.0, self._seconds / (SLOT_MINUTES * 60.0)),
        )


def prune(records: list[SlotRecord], now: datetime, keep_days: int = 35) -> list[SlotRecord]:
    cutoff = now - timedelta(days=keep_days)
    return [r for r in records if datetime.fromisoformat(r.start) >= cutoff]
