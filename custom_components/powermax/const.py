"""Constants for PowerMax."""

from __future__ import annotations

DOMAIN = "powermax"
PLATFORMS = ["sensor", "switch", "select", "number", "time"]

# --- config keys: telemetry entities
CONF_SOC_ENTITY = "soc_entity"
CONF_BATTERY_POWER_ENTITY = "battery_power_entity"
CONF_GRID_POWER_ENTITY = "grid_power_entity"
CONF_LOAD_ENTITY = "load_entity"
CONF_PV_ENTITY = "pv_entity"
CONF_EV_POWER_ENTITY = "ev_power_entity"
CONF_SOLCAST_FIELD = "solcast_field"
CONF_LOAD_INCLUDES_EV = "load_includes_ev"
CONF_DEFAULT_LOAD_KW = "default_load_kw"
CONF_EV_SOC_ENTITY = "ev_soc_entity"
CONF_WEATHER_ENTITY = "weather_entity"
CONF_EV_BATTERY_KWH = "ev_battery_kwh"
CONF_CAPACITY_ENTITY = "battery_capacity_entity"
CONF_MAX_CHARGE_ENTITY = "battery_max_charge_entity"
CONF_MAX_DISCHARGE_ENTITY = "battery_max_discharge_entity"
CONF_GRID_IMPORT_LIMIT_ENTITY = "grid_import_limit_entity"
CONF_GRID_EXPORT_LIMIT_ENTITY = "grid_export_limit_entity"

SOLCAST_DOMAIN = "solcast_solar"

# --- config keys: control entities
CONF_EMS_SELECT = "ems_select_entity"
CONF_REMOTE_EMS_SWITCH = "remote_ems_switch_entity"
CONF_BACKUP_SOC_ENTITY = "backup_soc_entity"
CONF_ESS_CHARGE_LIMIT = "ess_charge_limit_entity"
CONF_ESS_DISCHARGE_LIMIT = "ess_discharge_limit_entity"
CONF_EV_START = "ev_start_entity"
CONF_EV_STOP = "ev_stop_entity"
CONF_EV_CURRENT = "ev_current_entity"
CONF_MODE_CHARGE = "mode_charge"
CONF_MODE_DISCHARGE = "mode_discharge"
CONF_MODE_SELF = "mode_self_consumption"

# --- config keys: battery / EV
CONF_CAPACITY_KWH = "battery_capacity_kwh"
CONF_MAX_CHARGE_KW = "battery_max_charge_kw"
CONF_MAX_DISCHARGE_KW = "battery_max_discharge_kw"
CONF_EFFICIENCY_PCT = "battery_round_trip_efficiency_pct"
CONF_MIN_SOC_PCT = "battery_min_soc_pct"
CONF_CYCLE_COST = "battery_cycle_cost_per_kwh"
CONF_EV_VOLTAGE = "ev_voltage"
CONF_EV_PHASES = "ev_phases"
CONF_EV_MIN_AMPS = "ev_min_amps"

CONF_INITIAL_TARIFF = "initial_tariff"

DEFAULTS = {
    CONF_SOC_ENTITY: "sensor.sigen_plant_battery_state_of_charge",
    CONF_BATTERY_POWER_ENTITY: "sensor.sigen_inverter_battery_power",
    CONF_GRID_POWER_ENTITY: "sensor.sigen_plant_grid_active_power",
    CONF_LOAD_ENTITY: "sensor.sigen_plant_total_load_power",
    CONF_PV_ENTITY: "sensor.sigen_plant_pv_power",
    CONF_EV_POWER_ENTITY: "sensor.sigen_ac_charger_charging_power",
    CONF_CAPACITY_ENTITY: "sensor.sigen_plant_rated_energy_capacity",
    CONF_MAX_CHARGE_ENTITY: "sensor.sigen_plant_ess_rated_charging_power",
    CONF_MAX_DISCHARGE_ENTITY: "sensor.sigen_plant_ess_rated_discharging_power",
    CONF_GRID_IMPORT_LIMIT_ENTITY: "number.sigen_plant_grid_import_limitation",
    CONF_GRID_EXPORT_LIMIT_ENTITY: "number.sigen_plant_grid_export_limitation",
    CONF_SOLCAST_FIELD: "pv_estimate",
    CONF_LOAD_INCLUDES_EV: True,
    CONF_DEFAULT_LOAD_KW: 0.5,
    CONF_EMS_SELECT: "select.sigen_plant_remote_ems_control_mode",
    CONF_BACKUP_SOC_ENTITY: "number.sigen_plant_ess_backup_state_of_charge",
    CONF_ESS_CHARGE_LIMIT: "number.sigen_plant_ess_max_charging_limit",
    CONF_ESS_DISCHARGE_LIMIT: "number.sigen_plant_ess_max_discharging_limit",
    CONF_EV_START: "button.sigen_ac_charger_start_charging",
    CONF_EV_STOP: "button.sigen_ac_charger_stop_charging",
    CONF_EV_CURRENT: "number.sigen_ac_charger_charger_output_current",
    CONF_MODE_CHARGE: "Command Charging (PV First)",
    CONF_MODE_DISCHARGE: "Command Discharging (ESS First)",
    CONF_MODE_SELF: "Maximum Self Consumption",
    CONF_EFFICIENCY_PCT: 90.0,
    CONF_MIN_SOC_PCT: 10.0,
    CONF_CYCLE_COST: 0.0,
    CONF_EV_VOLTAGE: 230.0,
    CONF_EV_PHASES: 1,  # single phase (confirmed)
    CONF_EV_MIN_AMPS: 6.0,
}

# --- runtime settings (persisted, exposed as entities)
EV_MODE_OFF = "off"
EV_MODE_SOLAR_CHEAP = "solar_or_cheap"
EV_MODE_READY_BY = "ready_by"
EV_MODES = [EV_MODE_OFF, EV_MODE_SOLAR_CHEAP, EV_MODE_READY_BY]

# value placed on EV energy when it MUST be delivered by the deadline ($/kWh)
EV_MUST_HAVE_VALUE = 10.0

PLAN_SLOTS = 288  # 24 h of 5-minute slots
HISTORY_VIEW_SLOTS = 144  # 12 h shown on the dashboard
REPLAN_INTERVAL_MIN = 5
SAMPLE_INTERVAL_S = 60
EV_CONTROL_INTERVAL_S = 30  # live EV follow loop
MODE_CHANGE_MIN_INTERVAL_S = 240  # hysteresis between battery mode changes
PLAN_STALE_AFTER_S = 3600  # revert battery to self-consumption if no fresh plan

SERVICE_SET_TARIFF = "set_tariff"
SERVICE_REPLAN = "replan"
SERVICE_INSTALL_DASHBOARD = "install_dashboard"
