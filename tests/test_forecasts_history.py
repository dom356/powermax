from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from custom_components.powermax.core.accumulator import SlotAccumulator, prune
from custom_components.powermax.core.load_forecast import forecast_load_kw, history_days
from custom_components.powermax.core.models import SlotRecord
from custom_components.powermax.core.solar_forecast import parse_wh_period, pv_for_slots

SYD = ZoneInfo("Australia/Sydney")

def test_forecast_solar_period_energy_becomes_average_power():
    # value at a timestamp = Wh over the period ENDING at that timestamp
    wh = {
        datetime(2026, 7, 6, 7, 0, tzinfo=SYD): 0,
        datetime(2026, 7, 6, 8, 0, tzinfo=SYD): 1500,  # 07:00-08:00 -> 1.5 kW
        datetime(2026, 7, 6, 9, 0, tzinfo=SYD): 3000,  # 08:00-09:00 -> 3.0 kW
        "bad": 5,
    }
    periods = parse_wh_period(wh)
    assert len(periods) == 2
    starts = [datetime(2026, 7, 6, 7, 55, tzinfo=SYD), datetime(2026, 7, 6, 8, 0, tzinfo=SYD),
              datetime(2026, 7, 6, 8, 55, tzinfo=SYD), datetime(2026, 7, 6, 9, 0, tzinfo=SYD)]
    vals, missing = pv_for_slots(periods, starts, 5)
    assert vals == [pytest.approx(1.5), pytest.approx(3.0), pytest.approx(3.0), 0.0]
    assert missing == 1  # 09:00 is beyond the forecast


def test_forecast_solar_energy_is_conserved_across_irregular_periods():
    # sunrise point at 07:29 gives a short first period, as the real API does
    wh = {
        "2026-07-06T07:29:00+10:00": 0,
        "2026-07-06T08:00:00+10:00": 400,  # 31 min
        "2026-07-06T09:00:00+10:00": 1200,
    }
    periods = parse_wh_period(wh)
    starts = [datetime(2026, 7, 6, 7, 29, tzinfo=SYD) + timedelta(minutes=5 * i) for i in range(18)]
    vals, _ = pv_for_slots(periods, starts, 5)
    total_wh = sum(v * 5 / 60 * 1000 for v in vals)
    assert total_wh == pytest.approx(1600, rel=0.02)


def test_forecast_solar_naive_timestamps_use_given_zone_and_empty_input_is_safe():
    assert parse_wh_period(None) == [] and parse_wh_period({}) == []
    naive = {datetime(2026, 7, 6, 7, 0): 0, datetime(2026, 7, 6, 8, 0): 1000}
    (start, end, kw), = parse_wh_period(naive, default_tz=SYD)
    assert start == datetime(2026, 7, 6, 7, 0, tzinfo=SYD).astimezone(timezone.utc) and kw == 1.0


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
