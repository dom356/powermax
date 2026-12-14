"""Config and options flow for PowerMax."""

from __future__ import annotations

from datetime import date
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    TextSelector,
    TextSelectorConfig,
)

from .const import (
    CONF_BACKUP_SOC_ENTITY,
    CONF_BATTERY_POWER_ENTITY,
    CONF_CAPACITY_KWH,
    CONF_CYCLE_COST,
    CONF_DEFAULT_LOAD_KW,
    CONF_EFFICIENCY_PCT,
    CONF_EMS_SELECT,
    CONF_ESS_CHARGE_LIMIT,
    CONF_ESS_DISCHARGE_LIMIT,
    CONF_EV_CURRENT,
    CONF_EV_MIN_AMPS,
    CONF_EV_PHASES,
    CONF_EV_POWER_ENTITY,
    CONF_EV_START,
    CONF_EV_STOP,
    CONF_EV_VOLTAGE,
    CONF_GRID_POWER_ENTITY,
    CONF_INITIAL_TARIFF,
    CONF_LOAD_ENTITY,
    CONF_LOAD_INCLUDES_EV,
    CONF_MAX_CHARGE_KW,
    CONF_MAX_DISCHARGE_KW,
    CONF_MIN_SOC_PCT,
    CONF_MODE_CHARGE,
    CONF_MODE_DISCHARGE,
    CONF_MODE_SELF,
    CONF_PV_ENTITY,
    CONF_REMOTE_EMS_SWITCH,
    CONF_SOC_ENTITY,
    CONF_CAPACITY_ENTITY,
    CONF_EV_BATTERY_KWH,
    CONF_WEATHER_ENTITY,
    CONF_GRID_EXPORT_LIMIT_ENTITY,
    CONF_GRID_IMPORT_LIMIT_ENTITY,
    CONF_EV_SOC_ENTITY,
    CONF_MAX_CHARGE_ENTITY,
    CONF_MAX_DISCHARGE_ENTITY,
    CONF_SOLCAST_FIELD,
    DEFAULTS,
    DOMAIN,
)
from .core.tariff import (
    EXAMPLE_TARIFF_YAML,
    TariffError,
    parse_tariff_yaml,
    tariff_to_dict,
    tariff_to_yaml,
)


def _ent(domain: str, multiple: bool = False) -> EntitySelector:
    return EntitySelector(EntitySelectorConfig(domain=domain, multiple=multiple))


def _num(min_: float, max_: float, step: float, unit: str | None = None) -> NumberSelector:
    return NumberSelector(
        NumberSelectorConfig(
            min=min_, max=max_, step=step, unit_of_measurement=unit, mode=NumberSelectorMode.BOX
        )
    )


def _field(key: str, defaults: dict[str, Any], optional: bool = False) -> vol.Marker:
    """Required/Optional marker; fields with no known default start empty."""
    default = defaults.get(key)
    marker = vol.Optional if optional else vol.Required
    if default is None:
        return marker(key)
    return marker(key, default=default)


def _schema(step: str, d: dict[str, Any]) -> vol.Schema:
    if step == "telemetry":
        return vol.Schema(
            {
                _field(CONF_SOC_ENTITY, d): _ent("sensor"),
                _field(CONF_BATTERY_POWER_ENTITY, d): _ent("sensor"),
                _field(CONF_GRID_POWER_ENTITY, d): _ent("sensor"),
                _field(CONF_LOAD_ENTITY, d): _ent("sensor"),
                _field(CONF_PV_ENTITY, d): _ent("sensor"),
                _field(CONF_EV_POWER_ENTITY, d): _ent("sensor"),
                _field(CONF_LOAD_INCLUDES_EV, d): bool,
                _field(CONF_EV_SOC_ENTITY, d, optional=True): _ent("sensor"),
                _field(CONF_WEATHER_ENTITY, d, optional=True): _ent("weather"),
                _field(CONF_SOLCAST_FIELD, d): SelectSelector(
                    SelectSelectorConfig(options=["pv_estimate", "pv_estimate10", "pv_estimate90"])
                ),
                _field(CONF_DEFAULT_LOAD_KW, d): _num(0, 20, 0.05, "kW"),
            }
        )
    if step == "controls":
        text = TextSelector(TextSelectorConfig())
        return vol.Schema(
            {
                _field(CONF_EMS_SELECT, d): _ent("select"),
                _field(CONF_REMOTE_EMS_SWITCH, d, optional=True): _ent("switch"),
                _field(CONF_BACKUP_SOC_ENTITY, d): _ent("number"),
                _field(CONF_ESS_CHARGE_LIMIT, d, optional=True): _ent("number"),
                _field(CONF_ESS_DISCHARGE_LIMIT, d, optional=True): _ent("number"),
                _field(CONF_MODE_CHARGE, d): text,
                _field(CONF_MODE_DISCHARGE, d): text,
                _field(CONF_MODE_SELF, d): text,
                _field(CONF_EV_START, d): _ent("button"),
                _field(CONF_EV_STOP, d): _ent("button"),
                _field(CONF_EV_CURRENT, d): _ent("number"),
            }
        )
    if step == "battery":
        return vol.Schema(
            {
                _field(CONF_CAPACITY_ENTITY, d, optional=True): _ent("sensor"),
                _field(CONF_MAX_CHARGE_ENTITY, d, optional=True): _ent("sensor"),
                _field(CONF_MAX_DISCHARGE_ENTITY, d, optional=True): _ent("sensor"),
                _field(CONF_GRID_IMPORT_LIMIT_ENTITY, d, optional=True): _ent("number"),
                _field(CONF_GRID_EXPORT_LIMIT_ENTITY, d, optional=True): _ent("number"),
                _field(CONF_CAPACITY_KWH, d, optional=True): _num(0.5, 200, 0.1, "kWh"),
                _field(CONF_MAX_CHARGE_KW, d, optional=True): _num(0.1, 100, 0.1, "kW"),
                _field(CONF_MAX_DISCHARGE_KW, d, optional=True): _num(0.1, 100, 0.1, "kW"),
                _field(CONF_EFFICIENCY_PCT, d): _num(50, 100, 0.5, "%"),
                _field(CONF_MIN_SOC_PCT, d): _num(0, 90, 1, "%"),
                _field(CONF_CYCLE_COST, d): _num(0, 1, 0.001, "$/kWh"),
            }
        )
    if step == "ev":
        return vol.Schema(
            {
                _field(CONF_EV_VOLTAGE, d): _num(100, 480, 1, "V"),
                _field(CONF_EV_PHASES, d): SelectSelector(
                    SelectSelectorConfig(options=["1", "3"])
                ),
                _field(CONF_EV_MIN_AMPS, d): _num(1, 32, 1, "A"),
                _field(CONF_EV_BATTERY_KWH, d, optional=True): _num(5, 250, 0.5, "kWh"),
            }
        )
    raise ValueError(step)


STEP_ORDER = ["telemetry", "controls", "battery", "ev", "tariff"]


def _tariff_schema(default_text: str) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required("tariff_yaml", default=default_text): TextSelector(
                TextSelectorConfig(multiline=True)
            )
        }
    )


def _normalise(step: str, user_input: dict[str, Any]) -> dict[str, Any]:
    data = dict(user_input)
    if step == "ev":
        data[CONF_EV_PHASES] = int(data[CONF_EV_PHASES])
    return data


class _StepsMixin:
    """Shared step handlers for the initial flow and the options flow."""

    _data: dict[str, Any]

    def _defaults(self) -> dict[str, Any]:
        return {**DEFAULTS, **self._data}

    async def _show(self, step: str, errors: dict[str, str] | None = None, placeholders=None):
        d = self._defaults()
        if step == "ev" and CONF_EV_PHASES in d:
            d[CONF_EV_PHASES] = str(d[CONF_EV_PHASES])
        return self.async_show_form(  # type: ignore[attr-defined]
            step_id=step,
            data_schema=_schema(step, d),
            errors=errors or {},
            description_placeholders=placeholders,
        )


class PowerMaxConfigFlow(_StepsMixin, ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry) -> OptionsFlow:
        return PowerMaxOptionsFlow()

    async def _step(self, step: str, user_input: dict[str, Any] | None, nxt: str):
        if user_input is not None:
            self._data.update(_normalise(step, user_input))
            return await getattr(self, f"async_step_{nxt}")()
        return await self._show(step)

    async def async_step_user(self, user_input=None) -> ConfigFlowResult:
        return await self._step("telemetry", user_input, "controls")

    async_step_telemetry = async_step_user  # the form is labelled "telemetry"

    async def async_step_controls(self, user_input=None) -> ConfigFlowResult:
        return await self._step("controls", user_input, "battery")

    async def async_step_battery(self, user_input=None) -> ConfigFlowResult:
        return await self._step("battery", user_input, "ev")

    async def async_step_ev(self, user_input=None) -> ConfigFlowResult:
        return await self._step("ev", user_input, "tariff")

    async def async_step_tariff(self, user_input=None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        text = EXAMPLE_TARIFF_YAML
        placeholders = {"error": ""}
        if user_input is not None:
            text = user_input["tariff_yaml"]
            try:
                tariff = parse_tariff_yaml(text)
            except TariffError as err:
                errors["tariff_yaml"] = "invalid_tariff"
                placeholders["error"] = str(err)
            else:
                self._data[CONF_INITIAL_TARIFF] = tariff_to_dict(tariff)
                return self.async_create_entry(title="PowerMax", data=self._data)
        return self.async_show_form(
            step_id="tariff",
            data_schema=_tariff_schema(text),
            errors=errors,
            description_placeholders=placeholders,
        )


class PowerMaxOptionsFlow(_StepsMixin, OptionsFlow):
    """Edit settings after setup. Each section saves independently."""

    @property
    def _data(self) -> dict[str, Any]:  # type: ignore[override]
        return {**self.config_entry.data, **self.config_entry.options}

    async def async_step_init(self, user_input=None) -> ConfigFlowResult:
        return self.async_show_menu(step_id="init", menu_options=STEP_ORDER)

    async def _options_step(self, step: str, user_input):
        if user_input is None:
            return await self._show(step)
        options = {**self.config_entry.options, **_normalise(step, user_input)}
        return self.async_create_entry(title="", data=options)

    async def async_step_telemetry(self, user_input=None) -> ConfigFlowResult:
        return await self._options_step("telemetry", user_input)

    async def async_step_controls(self, user_input=None) -> ConfigFlowResult:
        return await self._options_step("controls", user_input)

    async def async_step_battery(self, user_input=None) -> ConfigFlowResult:
        return await self._options_step("battery", user_input)

    async def async_step_ev(self, user_input=None) -> ConfigFlowResult:
        return await self._options_step("ev", user_input)

    async def async_step_tariff(self, user_input=None) -> ConfigFlowResult:
        """Edit/add a tariff version. A new effective_from adds a version."""
        coordinator = self.config_entry.runtime_data
        errors: dict[str, str] = {}
        placeholders = {"error": ""}
        versions = coordinator.tariffs.versions
        current = coordinator.tariffs.tariff_for(date.today()) if versions else None
        text = tariff_to_yaml(current) if current else EXAMPLE_TARIFF_YAML
        if user_input is not None:
            text = user_input["tariff_yaml"]
            try:
                tariff = parse_tariff_yaml(text)
            except TariffError as err:
                errors["tariff_yaml"] = "invalid_tariff"
                placeholders["error"] = str(err)
            else:
                await coordinator.async_set_tariff(tariff)
                return self.async_create_entry(title="", data=dict(self.config_entry.options))
        return self.async_show_form(
            step_id="tariff",
            data_schema=_tariff_schema(text),
            errors=errors,
            description_placeholders=placeholders,
        )
