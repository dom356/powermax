from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from custom_components.powermax.core.tariff import (
    EXAMPLE_TARIFF_YAML,
    TariffError,
    TariffSchedule,
    parse_tariff,
    parse_tariff_yaml,
    tariff_to_yaml,
)

SYD = ZoneInfo("Australia/Sydney")


def test_example_parses_and_prices_in_dollars():
    t = parse_tariff_yaml(EXAMPLE_TARIFF_YAML)
    assert t.supply_charge_per_day == pytest.approx(1.00)
    assert t.rates_at(datetime(2026, 7, 6, 3, 0, tzinfo=SYD)) == pytest.approx((0.20, 0.05))
    assert t.rates_at(datetime(2026, 7, 6, 17, 30, tzinfo=SYD)) == pytest.approx((0.55, 0.05))
    assert t.rates_at(datetime(2026, 7, 6, 23, 30, tzinfo=SYD))[0] == pytest.approx(0.30)


def test_roundtrip_through_yaml():
    t = parse_tariff_yaml(EXAMPLE_TARIFF_YAML)
    t2 = parse_tariff_yaml(tariff_to_yaml(t))
    assert t2.periods == t.periods


def test_gap_is_rejected():
    bad = EXAMPLE_TARIFF_YAML.replace('end: "06:00"', 'end: "05:30"', 1)
    with pytest.raises(TariffError, match="No period covers"):
        parse_tariff_yaml(bad)


def test_overlap_is_rejected():
    bad = EXAMPLE_TARIFF_YAML.replace('end: "06:00"', 'end: "07:00"', 1)
    with pytest.raises(TariffError, match="overlap"):
        parse_tariff_yaml(bad)


def test_unquoted_time_gives_helpful_error():
    bad = EXAMPLE_TARIFF_YAML.replace('start: "16:00"', "start: 16:00", 1)
    with pytest.raises(TariffError, match="quote times"):
        parse_tariff_yaml(bad)


def test_weekday_weekend_split():
    doc = {
        "effective_from": "2026-01-01",
        "supply_c_per_day": 90,
        "periods": [
            {"name": "wd", "days": "weekdays", "start": "00:00", "end": "00:00",
             "import_c_per_kwh": 30, "export_c_per_kwh": 4},
            {"name": "we", "days": "weekends", "start": "00:00", "end": "00:00",
             "import_c_per_kwh": 20, "export_c_per_kwh": 4},
        ],
    }
    t = parse_tariff(doc)
    assert t.rates_at(datetime(2026, 7, 6, 12, 0, tzinfo=SYD))[0] == pytest.approx(0.30)  # Mon
    assert t.rates_at(datetime(2026, 7, 11, 12, 0, tzinfo=SYD))[0] == pytest.approx(0.20)  # Sat


def test_seasonal_periods():
    def period(name, months, rate):
        return {"name": name, "months": months, "start": "00:00", "end": "00:00",
                "import_c_per_kwh": rate, "export_c_per_kwh": 5}
    doc = {"effective_from": "2026-01-01", "periods": [
        period("summer", [11, 12, 1, 2, 3], 25), period("winter", [4, 5, 6, 7, 8, 9, 10], 35)]}
    t = parse_tariff(doc)
    assert t.rates_at(datetime(2026, 1, 10, 12, tzinfo=SYD))[0] == pytest.approx(0.25)
    assert t.rates_at(datetime(2026, 7, 10, 12, tzinfo=SYD))[0] == pytest.approx(0.35)


def test_versions_select_by_effective_date():
    old = parse_tariff_yaml(EXAMPLE_TARIFF_YAML)
    new_doc = EXAMPLE_TARIFF_YAML.replace("2026-07-01", "2027-01-01").replace("20.0", "22.0")
    new = parse_tariff_yaml(new_doc)
    sched = TariffSchedule([old])
    sched.add(new)
    assert sched.rates_at(datetime(2026, 12, 31, 3, tzinfo=SYD))[0] == pytest.approx(0.20)
    assert sched.rates_at(datetime(2027, 1, 1, 3, tzinfo=SYD))[0] == pytest.approx(0.22)
    # replacing same effective date overwrites
    sched.add(old)
    assert len(sched.versions) == 2
    assert TariffSchedule.from_list(sched.to_list()).versions == sched.versions


def test_empty_schedule_errors():
    with pytest.raises(TariffError):
        TariffSchedule().tariff_for(date(2026, 1, 1))
