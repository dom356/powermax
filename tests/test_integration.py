"""End-to-end tests inside a Home Assistant test instance."""

from datetime import timedelta

import pytest
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_mock_service

from custom_components.powermax.const import DEFAULTS, DOMAIN
from custom_components.powermax.core.models import BatteryAction, PlanSlot
from custom_components.powermax.core.tariff import EXAMPLE_TARIFF_YAML, parse_tariff_yaml, tariff_to_dict

OPTIONS = [
    "Maximum Self Consumption",
    "Command Charging (PV First)",
    "Command Discharging (ESS First)",
]


def _solcast_sensor(hass: HomeAssistant, name: str, attrs: dict, state: str = "10") -> None:
    """A sensor owned by the Solcast integration (registered, so it can be discovered)."""
    registry = er.async_get(hass)
    entry = registry.async_get_or_create(
        "sensor", "solcast_solar", f"solcast_{name}", suggested_object_id=f"solcast_pv_forecast_{name}"
    )
    hass.states.async_set(entry.entity_id, state, attrs)


def _forecast(hass: HomeAssistant, kw: float = 3.0) -> None:
    """Flat midday solar for today and tomorrow in Solcast's attribute format."""
    midnight = dt_util.now().replace(hour=0, minute=0, second=0, microsecond=0)
    for name, day in (("today", 0), ("tomorrow", 1)):
        entries = []
        for i in range(48):
            start = midnight + timedelta(days=day, minutes=30 * i)
            midday = 20 <= i < 32
            entries.append({"period_start": start.isoformat(),
                            "pv_estimate": kw if midday else 0.0,
                            "pv_estimate10": 0.0, "pv_estimate90": kw})
        _solcast_sensor(hass, name, {"detailedForecast": entries, "unit_of_measurement": "kWh"})


def _entities(hass: HomeAssistant, soc: str = "40", ems: str = "Maximum Self Consumption") -> None:
    kw = {"unit_of_measurement": "kW"}
    hass.states.async_set("sensor.sigen_plant_battery_state_of_charge", soc, {"unit_of_measurement": "%"})
    hass.states.async_set("sensor.sigen_inverter_battery_power", "0.0", kw)
    hass.states.async_set("sensor.sigen_plant_grid_active_power", "0.5", kw)
    hass.states.async_set("sensor.sigen_plant_total_load_power", "0.5", kw)
    hass.states.async_set("sensor.sigen_plant_pv_power", "0.0", kw)
    hass.states.async_set("sensor.sigen_ac_charger_charging_power", "0.0", kw)
    hass.states.async_set("select.sigen_plant_remote_ems_control_mode", ems, {"options": OPTIONS})
    hass.states.async_set("number.sigen_plant_ess_backup_state_of_charge", "10", {})
    for name in ("charging", "discharging"):
        hass.states.async_set(f"number.sigen_plant_ess_max_{name}_limit", "25.0",
                              {"min": 0, "max": 25, "unit_of_measurement": "kW"})
    hass.states.async_set("number.sigen_ac_charger_charger_output_current", "6",
                          {"min": 6, "max": 32})
    _forecast(hass)


def _entry() -> MockConfigEntry:
    data = {
        **DEFAULTS,
        "battery_capacity_kwh": 10.0,
        "battery_max_charge_kw": 5.0,
        "battery_max_discharge_kw": 5.0,
        "ev_phases": 1,
        "initial_tariff": tariff_to_dict(parse_tariff_yaml(EXAMPLE_TARIFF_YAML)),
    }
    return MockConfigEntry(domain=DOMAIN, data=data, title="PowerMax")


@pytest.fixture
def calls():
    """Filled by _setup AFTER the platforms load.

    Registering mocks earlier would be silently replaced by Home Assistant's
    real select/number services when those platforms are set up, which would
    make "nothing was written" assertions pass vacuously.
    """
    return {}


async def _setup(hass, calls):
    _entities(hass)
    entry = _entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    calls["select"] = async_mock_service(hass, "select", "select_option")
    calls["number"] = async_mock_service(hass, "number", "set_value")
    calls["button"] = async_mock_service(hass, "button", "press")
    return entry


async def test_plan_only_is_default_and_never_writes(hass, calls):
    entry = await _setup(hass, calls)
    coordinator = entry.runtime_data
    assert coordinator.settings.plan_only is True
    assert hass.states.get("switch.powermax_plan_only").state == "on"

    plan_state = hass.states.get("sensor.powermax_plan")
    assert plan_state.state == "plan_only"
    slots = plan_state.attributes["slots"]
    assert len(slots) == 288 and slots[0]["kind"] == "plan"
    assert hass.states.get("sensor.powermax_battery_action").state in {a.value for a in BatteryAction}
    assert float(hass.states.get("sensor.powermax_planned_grid_import_24h").state) >= 0
    decision = hass.states.get("sensor.powermax_battery_action").attributes
    assert decision["plan_only"] is True and decision["executed"] is False

    # even a forced decision for a different mode must not write anything
    slot = coordinator.data.plan.slots[0]
    slot.action = BatteryAction.CHARGE_GRID
    await coordinator.executor.async_apply(slot, dt_util.utcnow())
    await coordinator.executor.async_apply_ev(5.0, dt_util.utcnow())
    assert all(v == [] for v in calls.values())  # nothing written, anywhere


async def test_live_charge_sets_rate_limit_then_mode(hass, calls):
    entry = await _setup(hass, calls)
    c = entry.runtime_data
    c.settings.plan_only = False
    slot: PlanSlot = c.data.plan.slots[0]
    slot.action = BatteryAction.CHARGE_GRID
    slot.charge_kw, slot.battery_kw = 3.4, 3.4
    d = await c.executor.async_apply(slot, dt_util.utcnow())
    assert [x.data["option"] for x in calls["select"]] == ["Command Charging (PV First)"]
    assert calls["select"][0].data["entity_id"] == "select.sigen_plant_remote_ems_control_mode"
    limit = calls["number"][0].data
    assert limit["entity_id"] == "number.sigen_plant_ess_max_charging_limit"
    assert limit["value"] == pytest.approx(3.4)
    assert d.battery_rate_kw == pytest.approx(3.4)


async def test_live_discharge_sets_discharge_limit_to_planned_rate(hass, calls):
    entry = await _setup(hass, calls)
    c = entry.runtime_data
    c.settings.plan_only = False
    slot = c.data.plan.slots[0]
    slot.action = BatteryAction.DISCHARGE_EXPORT
    slot.discharge_kw, slot.battery_kw = 2.5, -2.5
    await c.executor.async_apply(slot, dt_util.utcnow())
    assert [x.data["option"] for x in calls["select"]] == ["Command Discharging (ESS First)"]
    assert calls["number"][0].data["entity_id"].endswith("discharging_limit")
    assert calls["number"][0].data["value"] == pytest.approx(2.5)


async def test_hold_runs_self_consumption_never_standby(hass, calls):
    entry = await _setup(hass, calls)
    c = entry.runtime_data
    c.settings.plan_only = False
    hass.states.async_set("select.sigen_plant_remote_ems_control_mode",
                          "Command Charging (PV First)", {"options": OPTIONS})
    slot = c.data.plan.slots[0]
    slot.action = BatteryAction.HOLD
    await c.executor.async_apply(slot, dt_util.utcnow())
    assert [x.data["option"] for x in calls["select"]] == ["Maximum Self Consumption"]
    assert "Standby" not in c.config.values()


async def test_limits_are_lifted_when_returning_to_self_consumption(hass, calls):
    entry = await _setup(hass, calls)
    c = entry.runtime_data
    c.settings.plan_only = False
    now = dt_util.utcnow()
    slot = c.data.plan.slots[0]
    slot.action = BatteryAction.DISCHARGE_EXPORT
    slot.discharge_kw, slot.battery_kw = 2.0, -2.0
    await c.executor.async_apply(slot, now)
    hass.states.async_set("select.sigen_plant_remote_ems_control_mode",
                          "Command Discharging (ESS First)", {"options": OPTIONS})
    hass.states.async_set("number.sigen_plant_ess_max_discharging_limit", "2.0",
                          {"min": 0, "max": 25})
    calls["number"].clear()
    slot.action = BatteryAction.SELF_CONSUMPTION
    await c.executor.async_apply(slot, now + timedelta(minutes=6))
    assert calls["select"][-1].data["option"] == "Maximum Self Consumption"
    assert calls["number"][-1].data["value"] == pytest.approx(25.0)  # original value restored


async def test_unavailable_limit_entity_is_reported_not_fatal(hass, calls):
    entry = await _setup(hass, calls)
    c = entry.runtime_data
    c.settings.plan_only = False
    hass.states.async_set("number.sigen_plant_ess_max_charging_limit", "unavailable", {})
    slot = c.data.plan.slots[0]
    slot.action, slot.charge_kw, slot.battery_kw = BatteryAction.CHARGE_GRID, 3.0, 3.0
    d = await c.executor.async_apply(slot, dt_util.utcnow())
    assert calls["number"] == [] and any("unavailable" in m for m in d.messages)
    assert [x.data["option"] for x in calls["select"]] == ["Command Charging (PV First)"]


async def test_live_mode_skips_write_when_already_in_mode_and_respects_hysteresis(hass, calls):
    entry = await _setup(hass, calls)
    c = entry.runtime_data
    c.settings.plan_only = False
    slot = c.data.plan.slots[0]
    slot.action = BatteryAction.SELF_CONSUMPTION
    await c.executor.async_apply(slot, dt_util.utcnow())
    assert calls["select"] == []  # already Maximum Self Consumption

    slot.action, slot.charge_kw, slot.battery_kw = BatteryAction.CHARGE_GRID, 3.0, 3.0
    now = dt_util.utcnow()
    await c.executor.async_apply(slot, now)
    assert len(calls["select"]) == 1
    hass.states.async_set("select.sigen_plant_remote_ems_control_mode",
                          "Command Charging (PV First)", {"options": OPTIONS})
    slot.action, slot.discharge_kw, slot.battery_kw = BatteryAction.DISCHARGE_EXPORT, 3.0, -3.0
    d = await c.executor.async_apply(slot, now + timedelta(minutes=1))
    assert len(calls["select"]) == 1 and any("hysteresis" in m for m in d.messages)
    await c.executor.async_apply(slot, now + timedelta(minutes=6))
    assert len(calls["select"]) == 2


async def test_unknown_option_is_refused(hass, calls):
    entry = await _setup(hass, calls)
    c = entry.runtime_data
    c.settings.plan_only = False
    c.config["mode_discharge"] = "Nonexistent"
    slot = c.data.plan.slots[0]
    slot.action, slot.discharge_kw, slot.battery_kw = BatteryAction.DISCHARGE_EXPORT, 2.0, -2.0
    d = await c.executor.async_apply(slot, dt_util.utcnow())
    assert calls["select"] == [] and any("not one of" in m for m in d.messages)


async def test_ev_commands_start_and_set_current(hass, calls):
    entry = await _setup(hass, calls)
    c = entry.runtime_data
    c.settings.plan_only = False
    await c.executor.async_apply_ev(2.3, dt_util.utcnow())  # 230 V single phase -> 10 A
    assert calls["number"][0].data["value"] == pytest.approx(10.0)
    assert calls["button"][0].data["entity_id"] == "button.sigen_ac_charger_start_charging"

    hass.states.async_set("sensor.sigen_ac_charger_charging_power", "2.3", {"unit_of_measurement": "kW"})
    await c.executor.async_apply_ev(0.0, dt_util.utcnow() + timedelta(minutes=2))
    assert calls["button"][-1].data["entity_id"] == "button.sigen_ac_charger_stop_charging"


async def test_ev_amps_clamped_to_charger_limits(hass, calls):
    entry = await _setup(hass, calls)
    c = entry.runtime_data
    c.settings.plan_only = False
    await c.executor.async_apply_ev(50.0, dt_util.utcnow())  # way above the charger's 32 A
    assert calls["number"][0].data["value"] == 32.0


async def test_ev_untouched_when_ev_mode_off(hass, calls):
    entry = await _setup(hass, calls)
    c = entry.runtime_data
    c.settings.plan_only = False
    assert c.settings.ev_mode == "off"
    hass.states.async_set("sensor.sigen_plant_pv_power", "8.0", {"unit_of_measurement": "kW"})
    await c._async_ev_control(dt_util.utcnow())
    assert calls["number"] == [] and calls["button"] == []


def _live(hass, pv, load, ev=0.0):
    kw = {"unit_of_measurement": "kW"}
    hass.states.async_set("sensor.sigen_plant_pv_power", str(pv), kw)
    hass.states.async_set("sensor.sigen_plant_total_load_power", str(load + ev), kw)  # includes EV
    hass.states.async_set("sensor.sigen_ac_charger_charging_power", str(ev), kw)


async def test_ev_follows_live_solar_not_forecast(hass, calls):
    entry = await _setup(hass, calls)
    c = entry.runtime_data
    c.update_settings(ev_mode="solar_or_cheap", ev_energy_needed_kwh=20.0, plan_only=False,
                      ev_max_price=0.50)
    await hass.async_block_till_done()
    # force a plan with no EV and no battery solar reservation: only live PV matters
    for slot in c.data.plan.slots:
        slot.ev_kw = slot.ev_grid_kw = 0.0
        slot.charge_kw = slot.grid_charge_kw = 0.0
    calls["number"].clear(); calls["button"].clear()
    now = dt_util.utcnow()

    _live(hass, pv=0.0, load=0.5)  # forecast may say sunny; the sky says dark
    await c._async_ev_control(now)
    assert calls["button"] == [] and c.data.ev_live["target_kw"] == 0.0

    _live(hass, pv=4.0, load=0.5)  # 3.5 kW surplus appears
    await c._async_ev_control(now + timedelta(seconds=30))
    assert calls["button"] == []  # not yet: surplus must persist (cloud protection)
    for i in range(1, 8):
        await c._async_ev_control(now + timedelta(seconds=30 + 30 * i))
    assert c.data.ev_live["target_kw"] > 2.0
    assert calls["button"][0].data["entity_id"].endswith("start_charging")
    amps = calls["number"][-1].data["value"]
    assert 10 <= amps <= 16  # ~3.5 kW at 230 V single phase


async def test_ev_live_surplus_leaves_room_for_battery_and_respects_price(hass, calls):
    entry = await _setup(hass, calls)
    c = entry.runtime_data
    c.update_settings(ev_mode="solar_or_cheap", ev_energy_needed_kwh=20.0, ev_max_price=0.0)
    await hass.async_block_till_done()
    now = dt_util.utcnow()
    _live(hass, pv=6.0, load=0.5)
    await c._async_ev_control(now)
    # export price (5c in the example tariff) is above the 0c the car is worth: no diversion
    assert c.data.ev_live["live_solar_surplus_kw"] == 0.0

    c.update_settings(ev_max_price=0.50)
    await hass.async_block_till_done()
    for slot in c.data.plan.slots:  # all slots: the test clock may cross a 5-minute boundary
        slot.charge_kw, slot.grid_charge_kw = 3.0, 0.0  # plan keeps 3 kW of the sun for the battery
    await c._async_ev_control(now + timedelta(seconds=30))
    assert c.data.ev_live["battery_solar_reserved_kw"] == 3.0
    assert c.data.ev_live["live_solar_surplus_kw"] == pytest.approx(2.5)  # 6 - 0.5 - 3


async def test_switching_back_to_plan_only_restores_self_consumption(hass, calls):
    entry = await _setup(hass, calls)
    c = entry.runtime_data
    await hass.services.async_call("switch", "turn_off", {"entity_id": "switch.powermax_plan_only"}, blocking=True)
    assert c.settings.plan_only is False
    slot = c.data.plan.slots[0]
    slot.action = BatteryAction.CHARGE_GRID
    await c.executor.async_apply(slot, dt_util.utcnow())
    hass.states.async_set("select.sigen_plant_remote_ems_control_mode",
                          "Command Charging (PV First)", {"options": OPTIONS})
    calls["select"].clear()
    await hass.services.async_call("switch", "turn_on", {"entity_id": "switch.powermax_plan_only"}, blocking=True)
    assert [x.data["option"] for x in calls["select"]] == ["Maximum Self Consumption"]


async def test_turning_plan_only_on_never_touches_hardware_if_nothing_written(hass, calls):
    entry = await _setup(hass, calls)
    await hass.services.async_call("switch", "turn_off", {"entity_id": "switch.powermax_plan_only"}, blocking=True)
    await hass.services.async_call("switch", "turn_on", {"entity_id": "switch.powermax_plan_only"}, blocking=True)
    assert calls["select"] == []


async def test_missing_forecast_reports_error_and_keeps_going(hass, calls):
    entry = await _setup(hass, calls)
    for entry_ in list(er.async_get(hass).entities.values()):
        if entry_.platform == "solcast_solar":
            hass.states.async_set(entry_.entity_id, "unavailable", {})
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("sensor.powermax_plan").state in ("stale", "error")
    assert "Solcast" in hass.states.get("sensor.powermax_plan").attributes["error"]


async def test_set_tariff_service_adds_version(hass, calls):
    entry = await _setup(hass, calls)
    new = EXAMPLE_TARIFF_YAML.replace("2026-07-01", "2027-07-01").replace("55.0", "60.0")
    await hass.services.async_call(DOMAIN, "set_tariff", {"tariff_yaml": new}, blocking=True)
    assert len(entry.runtime_data.tariffs.versions) == 2
    with pytest.raises(Exception, match="Invalid tariff"):
        await hass.services.async_call(DOMAIN, "set_tariff", {"tariff_yaml": "periods: []"}, blocking=True)


async def test_ev_settings_drive_plan(hass, calls):
    entry = await _setup(hass, calls)
    c = entry.runtime_data
    c.update_settings(ev_mode="ready_by", ev_energy_needed_kwh=8.0, ev_ready_by="07:00")
    await hass.async_block_till_done()
    assert c.data.plan.ev_kwh == pytest.approx(8.0, abs=0.2)
    assert hass.states.get("number.powermax_ev_energy_needed").state == "8.0"


async def test_min_soc_number_defaults_to_config_and_drives_plan(hass, calls):
    entry = await _setup(hass, calls)
    c = entry.runtime_data
    state = hass.states.get("number.powermax_battery_minimum_state_of_charge")
    assert float(state.state) == c.config["battery_min_soc_pct"]
    c.update_settings(battery_min_soc_pct=35.0)
    await hass.async_block_till_done()
    assert c.min_soc_pct == 35.0
    assert hass.states.get(state.entity_id).state == "35.0"


async def test_config_flow_end_to_end(hass):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["step_id"] == "telemetry"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {
        k: DEFAULTS[k] for k in (
            "soc_entity", "battery_power_entity", "grid_power_entity", "load_entity", "pv_entity",
            "ev_power_entity", "load_includes_ev", "solcast_field", "default_load_kw")})
    assert result["step_id"] == "controls"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {
        k: DEFAULTS[k] for k in (
            "ems_select_entity", "backup_soc_entity", "ess_charge_limit_entity", "ess_discharge_limit_entity", "mode_charge", "mode_discharge",
            "mode_self_consumption", "ev_start_entity", "ev_stop_entity", "ev_current_entity")})
    assert result["step_id"] == "battery"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {
        "battery_capacity_entity": "sensor.sigen_plant_rated_energy_capacity",
        "battery_max_charge_entity": "sensor.sigen_plant_ess_rated_charging_power",
        "battery_max_discharge_entity": "sensor.sigen_plant_ess_rated_discharging_power",
        "battery_capacity_kwh": 13.5, "battery_max_charge_kw": 5.0, "battery_max_discharge_kw": 5.0,
        "battery_round_trip_efficiency_pct": 90, "battery_min_soc_pct": 10, "battery_cycle_cost_per_kwh": 0})
    assert result["step_id"] == "ev"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {
        "ev_voltage": 230, "ev_phases": "1", "ev_min_amps": 6})
    assert result["step_id"] == "tariff"
    bad = await hass.config_entries.flow.async_configure(result["flow_id"], {"tariff_yaml": "effective_from: 2026-01-01\nperiods: []"})
    assert bad["errors"] == {"tariff_yaml": "invalid_tariff"}
    _entities(hass)
    done = await hass.config_entries.flow.async_configure(result["flow_id"], {"tariff_yaml": EXAMPLE_TARIFF_YAML})
    assert done["type"] == "create_entry"
    assert done["data"]["ev_phases"] == 1 and done["data"]["battery_capacity_kwh"] == 13.5
    await hass.async_block_till_done()
    assert hass.states.get("sensor.powermax_plan") is not None


async def test_all_solcast_sensors_are_found_and_merged(hass, calls):
    """Day 3 etc. come from sensors the user never picked; hourly is a fallback."""
    entry = await _setup(hass, calls)
    c = entry.runtime_data
    start = dt_util.now().replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=2)
    hourly = [{"period_start": (start + timedelta(hours=h)).isoformat(), "pv_estimate": 4.0,
               "pv_estimate10": 1.0, "pv_estimate90": 6.0} for h in range(24)]
    _solcast_sensor(hass, "forecast_day_3", {"detailedHourly": hourly})
    hass.states.async_set("sensor.unrelated", "1", {"detailedForecast": [{"period_start": "x"}]})
    found = c.solcast_sensors()
    assert "sensor.solcast_pv_forecast_forecast_day_3" in found
    assert "sensor.unrelated" not in found
    forecast = c.solcast_forecast()
    assert forecast[start.astimezone(dt_util.UTC)] == 4.0
    assert forecast[(start + timedelta(minutes=30)).astimezone(dt_util.UTC)] == 4.0  # hour split in two


async def test_battery_details_come_from_sigenergy_sensors(hass, calls):
    entry = await _setup(hass, calls)
    c = entry.runtime_data
    hass.states.async_set("sensor.sigen_plant_rated_energy_capacity", "13500", {"unit_of_measurement": "Wh"})
    hass.states.async_set("sensor.sigen_plant_ess_rated_charging_power", "6.0", {"unit_of_measurement": "kW"})
    hass.states.async_set("sensor.sigen_plant_ess_rated_discharging_power", "5500", {"unit_of_measurement": "W"})
    inputs, _, _ = c.build_inputs(dt_util.utcnow())
    assert inputs.battery.capacity_kwh == pytest.approx(13.5)
    assert inputs.battery.max_charge_kw == pytest.approx(6.0)
    assert inputs.battery.max_discharge_kw == pytest.approx(5.5)
    # an unavailable sensor falls back to the typed-in value
    hass.states.async_set("sensor.sigen_plant_rated_energy_capacity", "unavailable", {})
    inputs, _, _ = c.build_inputs(dt_util.utcnow())
    assert inputs.battery.capacity_kwh == pytest.approx(10.0)


async def test_car_soc_drives_energy_request_and_is_cached(hass, calls):
    entry = await _setup(hass, calls)
    c = entry.runtime_data
    now = dt_util.utcnow()
    # not configured: the manual kWh request is used
    c.settings.ev_energy_needed_kwh = 7.0
    c.update_ev_soc(now)
    assert c.settings.ev_remaining_kwh == 7.0

    c.config["ev_soc_entity"] = "sensor.car_battery_level"
    c.config["ev_battery_kwh"] = 60.0
    c.settings.ev_target_soc_pct = 80.0
    hass.states.async_set("sensor.car_battery_level", "50", {})
    c.update_ev_soc(now)
    assert c.settings.ev_remaining_kwh == pytest.approx(18.0)  # 30 % of 60 kWh

    for bad in ("unavailable", "unknown", "abc", "150"):
        hass.states.async_set("sensor.car_battery_level", bad, {})
        c.update_ev_soc(now + timedelta(minutes=5))
        assert c.settings.ev_soc_cached_pct == 50.0  # last valid reading kept
        assert c.settings.ev_remaining_kwh == pytest.approx(18.0)

    hass.states.async_set("sensor.car_battery_level", "85", {})
    c.update_ev_soc(now)
    assert c.settings.ev_remaining_kwh == 0.0

    # car size unknown: cannot convert, so the manual request applies again
    c.config["ev_battery_kwh"] = None
    c.update_ev_soc(now)
    assert c.settings.ev_remaining_kwh == 7.0


def _markdown_cards(card):
    if isinstance(card, dict):
        if card.get("type") == "markdown":
            yield card
        for child in card.get("cards", []):
            yield from _markdown_cards(child)


async def test_dashboard_sections_populate_and_render(hass, calls):
    """The Right now / Plan / Tariff / Today sensors fill in and every markdown card renders."""
    import yaml
    from pathlib import Path

    from homeassistant.helpers.template import Template

    from custom_components.powermax import dashboard as dash

    entry = await _setup(hass, calls)
    c = entry.runtime_data
    await c.async_refresh()
    await hass.async_block_till_done()

    right = hass.states.get("sensor.powermax_right_now")
    assert right is not None and float(right.state) == pytest.approx(40.0)
    for key in ("headline", "mode", "stored_kwh", "capacity_kwh", "min_soc_pct", "backup_text"):
        assert key in right.attributes
    assert right.attributes["capacity_kwh"] == pytest.approx(10.0)
    tariff = hass.states.get("sensor.powermax_tariff_today")
    assert tariff.state in {p["name"] for p in tariff.attributes["periods"]}
    assert hass.states.get("sensor.powermax_plan_summary").state not in ("unknown", "unavailable")
    assert hass.states.get("sensor.powermax_today_so_far") is not None
    assert hass.states.get("sensor.powermax_weather_today") is not None

    config = yaml.safe_load(Path(dash.__file__).with_name("dashboard.yaml").read_text())
    cards = [m for v in config["views"] for card in v["cards"] for m in _markdown_cards(card)]
    assert len(cards) >= 5
    for card in cards:
        text = Template(card["content"], hass).async_render(parse_result=False)
        assert "Error" not in text and "UndefinedError" not in text, (card.get("title"), text)
    rendered = "\n".join(Template(m["content"], hass).async_render(parse_result=False) for m in cards)
    assert "Export floor" in rendered or "export floor" in rendered
    assert "Shoulder" in rendered  # tariff table
    assert "Conditions unknown" in rendered  # no weather entity in the test instance
