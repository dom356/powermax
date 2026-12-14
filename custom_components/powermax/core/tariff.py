"""Time-of-use tariff storage, validation and lookup.

Rates are entered the way retailers publish them (cents per kWh, cents per day)
and converted to dollars internally.

Example document::

    name: Retailer plan name      # optional; shown on the dashboard
    effective_from: 2026-07-01
    supply_c_per_day: 105.0
    periods:
      - name: Off-peak
        days: all                # all | weekdays | weekends | [mon, tue, ...]
        months: all              # optional; all | [1, 2, ...]
        start: "00:00"
        end: "06:00"             # "00:00" as an end means midnight
        import_c_per_kwh: 18.5
        export_c_per_kwh: 5.0
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Any

import yaml

from .models import SLOT_MINUTES, SLOTS_PER_DAY

_DAY_NAMES = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
_DAY_ALIASES = {
    "all": tuple(range(7)),
    "weekdays": (0, 1, 2, 3, 4),
    "weekends": (5, 6),
}


class TariffError(ValueError):
    """Raised when a tariff document is invalid."""


@dataclass(frozen=True)
class TariffPeriod:
    name: str
    days: tuple[int, ...]  # 0=Monday
    months: tuple[int, ...]  # 1..12
    start_slot: int  # inclusive, 0..47
    end_slot: int  # exclusive, 1..48 (wraps past midnight if <= start_slot)
    import_rate: float  # $/kWh
    export_rate: float  # $/kWh
    start_text: str = "00:00"
    end_text: str = "00:00"

    def covers(self, weekday: int, month: int, slot: int) -> bool:
        if weekday not in self.days or month not in self.months:
            return False
        if self.start_slot < self.end_slot:
            return self.start_slot <= slot < self.end_slot
        # wraps midnight (or full day when start == end)
        return slot >= self.start_slot or slot < self.end_slot


@dataclass(frozen=True)
class Tariff:
    effective_from: date
    supply_charge_per_day: float  # $/day
    periods: tuple[TariffPeriod, ...]
    name: str = ""  # optional plan name, display only

    def rates_at(self, local_dt: datetime) -> tuple[float, float]:
        """Return (import $/kWh, export $/kWh) for the slot containing local_dt."""
        slot = (local_dt.hour * 60 + local_dt.minute) // SLOT_MINUTES
        for period in self.periods:
            if period.covers(local_dt.weekday(), local_dt.month, slot):
                return period.import_rate, period.export_rate
        raise TariffError(f"No tariff period covers {local_dt.isoformat()}")


# --------------------------------------------------------------------------- parse


def _parse_time(value: Any, field: str) -> tuple[int, str]:
    """Parse "HH:MM" (5-minute aligned) into a slot index 0..SLOTS_PER_DAY."""
    if isinstance(value, int):  # YAML 1.1 parses bare 06:00 as sexagesimal int
        raise TariffError(f"{field}: quote times, e.g. \"06:00\"")
    text = str(value).strip()
    try:
        parts = text.split(":")
        hour, minute = int(parts[0]), int(parts[1])
    except (ValueError, IndexError) as err:
        raise TariffError(f"{field}: '{text}' is not HH:MM") from err
    if not (0 <= hour <= 24 and minute % SLOT_MINUTES == 0 and 0 <= minute < 60):
        raise TariffError(f"{field}: '{text}' must be on a 5-minute boundary")
    if hour == 24 and minute != 0:
        raise TariffError(f"{field}: '{text}' is out of range")
    return (hour * 60 + minute) // SLOT_MINUTES, text


def _parse_days(value: Any, name: str) -> tuple[int, ...]:
    if value is None:
        value = "all"
    if isinstance(value, str):
        key = value.strip().lower()
        if key in _DAY_ALIASES:
            return _DAY_ALIASES[key]
        value = [key]
    days: set[int] = set()
    for item in value:
        key = str(item).strip().lower()[:3]
        if key not in _DAY_NAMES:
            raise TariffError(f"{name}: unknown day '{item}'")
        days.add(_DAY_NAMES.index(key))
    if not days:
        raise TariffError(f"{name}: days is empty")
    return tuple(sorted(days))


def _parse_months(value: Any, name: str) -> tuple[int, ...]:
    if value is None or (isinstance(value, str) and value.strip().lower() == "all"):
        return tuple(range(1, 13))
    try:
        months = sorted({int(m) for m in value})
    except (TypeError, ValueError) as err:
        raise TariffError(f"{name}: months must be 'all' or a list of 1-12") from err
    if not months or any(m < 1 or m > 12 for m in months):
        raise TariffError(f"{name}: months must be between 1 and 12")
    return tuple(months)


def _rate(period: dict, key: str, name: str) -> float:
    if key not in period:
        raise TariffError(f"{name}: missing '{key}'")
    try:
        value = float(period[key])
    except (TypeError, ValueError) as err:
        raise TariffError(f"{name}: '{key}' must be a number") from err
    return value / 100.0


def parse_tariff(data: dict[str, Any]) -> Tariff:
    """Validate a tariff document and return a Tariff.

    Every 5-minute slot of every day of every month must be covered by exactly one
    period; gaps and overlaps are rejected so a typo can never silently price
    energy at the wrong rate.
    """
    if not isinstance(data, dict):
        raise TariffError("Tariff must be a mapping")

    eff = data.get("effective_from")
    if isinstance(eff, datetime):
        eff = eff.date()
    if isinstance(eff, str):
        try:
            eff = date.fromisoformat(eff)
        except ValueError as err:
            raise TariffError("effective_from must be YYYY-MM-DD") from err
    if not isinstance(eff, date):
        raise TariffError("effective_from (YYYY-MM-DD) is required")

    try:
        supply = float(data.get("supply_c_per_day", 0.0)) / 100.0
    except (TypeError, ValueError) as err:
        raise TariffError("supply_c_per_day must be a number") from err
    if supply < 0:
        raise TariffError("supply_c_per_day cannot be negative")

    raw_periods = data.get("periods")
    if not isinstance(raw_periods, list) or not raw_periods:
        raise TariffError("periods must be a non-empty list")

    periods: list[TariffPeriod] = []
    for idx, raw in enumerate(raw_periods, start=1):
        if not isinstance(raw, dict):
            raise TariffError(f"period #{idx} must be a mapping")
        name = str(raw.get("name") or f"period {idx}")
        start_slot, start_text = _parse_time(raw.get("start"), f"{name}: start")
        end_slot, end_text = _parse_time(raw.get("end"), f"{name}: end")
        if start_slot == SLOTS_PER_DAY:
            raise TariffError(f"{name}: start cannot be 24:00")
        if end_slot == SLOTS_PER_DAY:  # "24:00" == midnight
            end_slot = 0
        periods.append(
            TariffPeriod(
                name=name,
                days=_parse_days(raw.get("days"), name),
                months=_parse_months(raw.get("months"), name),
                start_slot=start_slot,
                end_slot=end_slot,
                import_rate=_rate(raw, "import_c_per_kwh", name),
                export_rate=_rate(raw, "export_c_per_kwh", name),
                start_text=start_text,
                end_text=end_text,
            )
        )

    for month in range(1, 13):
        for weekday in range(7):
            for slot in range(SLOTS_PER_DAY):
                hits = [p.name for p in periods if p.covers(weekday, month, slot)]
                if len(hits) != 1:
                    when = (
                        f"{_DAY_NAMES[weekday]} {slot * SLOT_MINUTES // 60:02d}:{slot * SLOT_MINUTES % 60:02d}"
                        f" in month {month}"
                    )
                    if not hits:
                        raise TariffError(f"No period covers {when}")
                    raise TariffError(f"Periods overlap at {when}: {', '.join(hits)}")

    plan_name = data.get("name")
    return Tariff(eff, supply, tuple(periods), str(plan_name).strip() if plan_name else "")


def parse_tariff_yaml(text: str) -> Tariff:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as err:
        raise TariffError(f"Invalid YAML: {err}") from err
    return parse_tariff(data)


# ----------------------------------------------------------------- serialisation


def tariff_to_dict(tariff: Tariff) -> dict[str, Any]:
    """Serialise back into the user-facing document format."""
    return {
        **({"name": tariff.name} if tariff.name else {}),
        "effective_from": tariff.effective_from.isoformat(),
        "supply_c_per_day": round(tariff.supply_charge_per_day * 100, 6),
        "periods": [
            {
                "name": p.name,
                "days": [_DAY_NAMES[d] for d in p.days],
                "months": list(p.months),
                "start": p.start_text,
                "end": p.end_text,
                "import_c_per_kwh": round(p.import_rate * 100, 6),
                "export_c_per_kwh": round(p.export_rate * 100, 6),
            }
            for p in tariff.periods
        ],
    }


def tariff_to_yaml(tariff: Tariff) -> str:
    return yaml.safe_dump(tariff_to_dict(tariff), sort_keys=False, default_flow_style=False)


# ------------------------------------------------------------------- versioning


class TariffSchedule:
    """All known tariff versions; the one in force at a given date applies."""

    def __init__(self, versions: list[Tariff] | None = None) -> None:
        self._versions: list[Tariff] = sorted(versions or [], key=lambda t: t.effective_from)

    @property
    def versions(self) -> list[Tariff]:
        return list(self._versions)

    def add(self, tariff: Tariff) -> None:
        """Add a version, replacing any with the same effective date."""
        self._versions = [v for v in self._versions if v.effective_from != tariff.effective_from]
        self._versions.append(tariff)
        self._versions.sort(key=lambda t: t.effective_from)

    def tariff_for(self, day: date) -> Tariff:
        if not self._versions:
            raise TariffError("No tariff has been configured")
        chosen = self._versions[0]
        for version in self._versions:
            if version.effective_from <= day:
                chosen = version
        return chosen

    def rates_at(self, local_dt: datetime) -> tuple[float, float]:
        return self.tariff_for(local_dt.date()).rates_at(local_dt)

    def supply_charge_at(self, local_dt: datetime) -> float:
        return self.tariff_for(local_dt.date()).supply_charge_per_day

    def to_list(self) -> list[dict[str, Any]]:
        return [tariff_to_dict(v) for v in self._versions]

    @classmethod
    def from_list(cls, items: list[dict[str, Any]]) -> TariffSchedule:
        return cls([parse_tariff(item) for item in items])


EXAMPLE_TARIFF_YAML = """\
# Replace these example values with the rates from your retailer's current
# plan. Rates are in CENTS per kWh; the supply charge is in CENTS per day.
# Every 5-minute slot of every day must be covered by exactly one period.
# name: Your retailer plan name   (optional; shown on the dashboard)
effective_from: 2026-07-01
supply_c_per_day: 100.0
periods:
  - name: Off-peak
    days: all
    start: "00:00"
    end: "06:00"
    import_c_per_kwh: 20.0
    export_c_per_kwh: 5.0
  - name: Shoulder
    days: all
    start: "06:00"
    end: "16:00"
    import_c_per_kwh: 30.0
    export_c_per_kwh: 5.0
  - name: Peak
    days: all
    start: "16:00"
    end: "21:00"
    import_c_per_kwh: 55.0
    export_c_per_kwh: 5.0
  - name: Shoulder evening
    days: all
    start: "21:00"
    end: "00:00"
    import_c_per_kwh: 30.0
    export_c_per_kwh: 5.0
"""
