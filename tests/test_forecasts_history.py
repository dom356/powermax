from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from custom_components.powermax.core.accumulator import SlotAccumulator, prune
from custom_components.powermax.core.load_forecast import forecast_load_kw, history_days
from custom_components.powermax.core.models import SlotRecord
from custom_components.powermax.core.solar_forecast import (
    merge_forecasts,
    parse_detailed_forecast,
    pv_for_slots,
)

SYD = ZoneInfo("Australia/Sydney")

SOLCAST = [
    {"period_start": "2026-07-06T08:00:00+10:00", "pv_estimate": 1.5, "pv_estimate10": 1.0, "pv_estimate90": 2.0},
    {"period_start": "2026-07-06T08:30:00+10:00", "pv_estimate": 2.5, "pv_estimate10": 2.0, "pv_estimate90": 3.0},
    {"period_start": "bad", "pv_estimate": 9},
    {"pv_estimate": 9},
]


def test_solcast_parse_and_lookup():
    f = parse_detailed_forecast(SOLCAST)
    assert len(f) == 2
    starts = [datetime(2026, 7, 6, 8, 0, tzinfo=SYD), datetime(2026, 7, 6, 8, 30, tzinfo=SYD),
              datetime(2026, 7, 6, 9, 0, tzinfo=SYD)]
    vals, missing = pv_for_slots(f, starts)
    assert vals == [1.5, 2.5, 0.0] and missing == 1
    assert pv_for_slots(parse_detailed_forecast(SOLCAST, "pv_estimate10"), starts)[0][0] == 1.0
    assert merge_forecasts(f, {datetime(2026, 7, 6, 0, tzinfo=timezone.utc): 1.0})


def test_accumulator_integrates_and_flushes():
    acc = SlotAccumulator()
    t0 = datetime(2026, 7, 6, 0, 0, tzinfo=timezone.utc)
    done = []
    for i in range(0, 7):  # 6 minutes of 1-min samples at constant power
        done += acc.add(t0 + timedelta(minutes=i), pv_kw=2.0, load_kw=1.0, grid_kw=-1.0,
                        battery_kw=0.0, ev_kw=0.0, soc_pct=50.0, import_price=0.3, export_price=0.05)
    assert len(done) == 1
    rec = done[0]
    assert rec.start.startswith("2026-07-06T00:00")
    # 4 minutes integrated inside the 5-minute slot (first sample has no predecessor)
    assert rec.pv_kwh == pytest.approx(2.0 * 4 / 60, rel=1e-6)
    assert rec.export_kwh == pytest.approx(1.0 * 4 / 60, rel=1e-6)
    assert rec.import_kwh == 0
    assert 0.75 < rec.coverage < 0.85


def test_accumulator_ignores_long_gaps():
    acc = SlotAccumulator()
    t0 = datetime(2026, 7, 6, 0, 0, tzinfo=timezone.utc)
    acc.add(t0, 1, 1, 0, 0, 0, None, 0.3, 0.05)
    acc.add(t0 + timedelta(minutes=4), 1, 1, 0, 0, 0, None, 0.3, 0.05)
    # 10 minute outage: nothing is invented for the missing 00:05-00:10 slot
    done = acc.add(t0 + timedelta(minutes=14), 1, 1, 0, 0, 0, None, 0.3, 0.05)
    assert len(done) == 1 and done[0].coverage == pytest.approx(0.8)
    assert done[0].pv_kwh == pytest.approx(4 / 60)


def _rec(start, load_kw, coverage=1.0):
    return SlotRecord(start.isoformat(), 0, load_kw * (5 / 60), 0, 0, 0, 0, None, 0.3, 0.05, coverage)


def test_load_forecast_uses_same_slot_and_day_type():
    now = datetime(2026, 7, 14, 0, 0, tzinfo=timezone.utc)
    recs = []
    for d in range(1, 14):
        day = now - timedelta(days=d)
        for slot in range(288):
            start = day.replace(hour=slot // 12, minute=5 * (slot % 12))
            local = start.astimezone(SYD)
            weekend = local.weekday() >= 5
            recs.append(_rec(start, 2.0 if weekend else 1.0))
    starts = [datetime(2026, 7, 14, 12, 0, tzinfo=SYD),  # Tuesday
              datetime(2026, 7, 18, 12, 0, tzinfo=SYD)]  # Saturday
    out, basis = forecast_load_kw(recs, starts, 0.4, now=now)
    assert out == [pytest.approx(1.0), pytest.approx(2.0)]
    assert "history" in basis
    assert history_days(recs) == pytest.approx(13.0)


def test_load_forecast_default_without_history_and_skips_low_coverage():
    starts = [datetime(2026, 7, 14, 12, 0, tzinfo=SYD)]
    now = datetime(2026, 7, 14, tzinfo=timezone.utc)
    out, basis = forecast_load_kw([], starts, 0.4, now=now)
    assert out == [0.4] and "default" in basis
    low = [_rec(now - timedelta(days=1), 9.0, coverage=0.3)]
    assert forecast_load_kw(low, starts, 0.4, now=now)[0] == [0.4]


def test_prune_drops_old():
    now = datetime(2026, 7, 14, tzinfo=timezone.utc)
    recs = [_rec(now - timedelta(days=100), 1), _rec(now - timedelta(days=1), 1)]
    assert len(prune(recs, now)) == 1


def test_completed_slot_carries_its_own_prices():
    acc = SlotAccumulator()
    t0 = datetime(2026, 7, 6, 0, 0, tzinfo=timezone.utc)
    done = []
    for i in range(0, 31):
        price = 0.10 if i < 30 else 0.99  # price changes in the next slot
        done += acc.add(t0 + timedelta(minutes=i), 1, 1, 0, 0, 0, None, price, price / 2)
    assert done[0].import_price == 0.10 and done[0].export_price == 0.05


def test_load_forecast_smooths_neighbouring_five_minute_slots():
    now = datetime(2026, 7, 14, 0, 0, tzinfo=timezone.utc)
    recs = []
    for d in range(1, 8):
        day = now - timedelta(days=d)
        recs.append(_rec(day.replace(hour=2, minute=0), 3.0))  # one noisy spike
        recs.append(_rec(day.replace(hour=2, minute=5), 1.0))
        recs.append(_rec(day.replace(hour=1, minute=55), 1.0))
    out, _ = forecast_load_kw(recs, [datetime(2026, 7, 14, 12, 5, tzinfo=SYD)], 0.4, now=now)
    # 12:05 Sydney == 02:05 UTC (winter): the 02:00 spike is averaged in, not ignored
    assert 1.0 < out[0] < 3.0


def test_solcast_half_hour_value_is_held_across_five_minute_slots():
    start = datetime(2026, 7, 6, 1, 0, tzinfo=timezone.utc)
    forecast = {start: 2.4, start + timedelta(minutes=30): 1.2}
    slots = [start + timedelta(minutes=5 * i) for i in range(12)]
    values, missing = pv_for_slots(forecast, slots)
    assert values == [2.4] * 6 + [1.2] * 6 and missing == 0


def test_statistics_fill_slots_with_no_own_history():
    now = datetime(2026, 7, 14, tzinfo=timezone.utc)
    starts = [datetime(2026, 7, 14, 12, 0, tzinfo=SYD),  # Tuesday 12:00
              datetime(2026, 7, 18, 3, 0, tzinfo=SYD)]   # Saturday 03:00
    stats = []
    for d in range(1, 14):
        for h in (12, 3):
            local = (now - timedelta(days=d)).astimezone(SYD).replace(hour=h, minute=0)
            stats.append((local, 2.5 if local.weekday() >= 5 else 1.5))
    out, basis = forecast_load_kw([], starts, 0.4, now=now, stats=stats)
    assert out == [pytest.approx(1.5), pytest.approx(2.5)]  # weekday / weekend
    assert "HA statistics" in basis and "default" not in basis


def test_own_history_wins_and_statistics_only_fill_gaps():
    now = datetime(2026, 7, 14, tzinfo=timezone.utc)
    recs = []
    for d in range(1, 14):
        start = (now - timedelta(days=d)).astimezone(SYD).replace(hour=12, minute=0).astimezone(timezone.utc)
        recs.append(_rec(start, 1.0))
    starts = [datetime(2026, 7, 14, 12, 0, tzinfo=SYD), datetime(2026, 7, 14, 3, 0, tzinfo=SYD)]
    stats = [((now - timedelta(days=d)).astimezone(SYD).replace(hour=h, minute=0), 9.0)
             for d in range(1, 14) for h in (12, 3)]
    out, _ = forecast_load_kw(recs, starts, 0.4, now=now, stats=stats)
    assert out == [pytest.approx(1.0), pytest.approx(9.0)]
