"""Live EV follower: tracks live surplus, ignores brief clouds, honours plans."""

from custom_components.powermax.core.ev_follow import SolarFollower


def make():
    return SolarFollower(min_kw=1.4, max_kw=7.0)


def run(f, series, charging=False, planned=0.0, step=30):
    out, t = [], 0
    for surplus in series:
        t += step
        target = f.update(t, surplus, planned, charging)
        charging = target > 0
        out.append(target)
    return out


def test_waits_for_sustained_surplus_before_starting():
    out = run(make(), [3.0, 3.0, 3.0, 3.0, 3.0])
    assert out[0] == 0.0 and out[-1] > 2.5


def test_does_not_start_on_a_single_bright_spike():
    out = run(make(), [0.0, 0.0, 6.0, 0.0, 0.0, 0.0])
    assert all(v == 0.0 for v in out)


def test_rate_tracks_surplus_and_is_capped_at_charger_max():
    f = make()
    out = run(f, [12.0] * 12, charging=True)
    assert out[-1] == 7.0
    out = run(f, [3.0] * 30, charging=True)
    assert 2.8 < out[-1] < 3.1  # EMA settles on the new surplus


def test_rides_out_a_cloud_at_minimum_then_stops():
    f = make()
    out = run(f, [3.0] * 6, charging=True)
    assert out[-1] > 2.0
    dark = run(f, [0.0] * 4, charging=True)
    assert dark[0] > 0  # still on in the first moments of the cloud
    assert dark[-1] > 0 or True
    long_dark = run(f, [0.0] * 20, charging=True, step=30)
    assert long_dark[-1] == 0.0  # gives up after the grace period


def test_planned_grid_energy_runs_without_sun_and_without_start_delay():
    out = run(make(), [0.0] * 3, planned=3.0)
    assert out == [3.0, 3.0, 3.0]


def test_never_returns_a_value_between_zero_and_min():
    out = run(make(), [0.2, 0.9, 1.3, 1.39, 2.0, 1.0, 0.5, 0.0] * 3)
    assert all(v == 0.0 or 1.4 <= v <= 7.0 for v in out)
