"""EV request numbers."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import PowerMaxConfigEntry
from .entity import PowerMaxEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: PowerMaxConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    c = entry.runtime_data
    async_add_entities([EvEnergyNeeded(c), EvTargetSoc(c), EvMaxPrice(c), BatteryMinSoc(c)])


class EvEnergyNeeded(PowerMaxEntity, NumberEntity):
    """kWh to add to the car. Setting it restarts the delivered-energy count."""

    _attr_native_min_value = 0
    _attr_native_max_value = 120
    _attr_native_step = 0.5
    _attr_mode = NumberMode.BOX
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "ev_energy_needed")

    @property
    def native_value(self) -> float:
        return round(self.coordinator.settings.ev_energy_needed_kwh, 2)

    async def async_set_native_value(self, value: float) -> None:
        self.coordinator.update_settings(ev_energy_needed_kwh=value)

    @property
    def extra_state_attributes(self):
        return {"remaining_kwh": round(self.coordinator.settings.ev_remaining_kwh, 2)}


class EvTargetSoc(PowerMaxEntity, NumberEntity):
    """Charge the car to this % when a car SOC sensor and battery size are configured."""

    _attr_native_min_value = 0
    _attr_native_max_value = 100
    _attr_native_step = 1
    _attr_mode = NumberMode.BOX
    _attr_native_unit_of_measurement = "%"

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "ev_target_soc")

    @property
    def native_value(self) -> float:
        return self.coordinator.settings.ev_target_soc_pct

    async def async_set_native_value(self, value: float) -> None:
        self.coordinator.update_settings(ev_target_soc_pct=value)


class EvMaxPrice(PowerMaxEntity, NumberEntity):
    """What a kWh in the car is worth in 'solar or cheap' mode."""

    _attr_native_min_value = 0
    _attr_native_max_value = 2
    _attr_native_step = 0.005
    _attr_mode = NumberMode.BOX
    _attr_native_unit_of_measurement = "$/kWh"

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "ev_max_price")

    @property
    def native_value(self) -> float:
        return self.coordinator.settings.ev_max_price

    async def async_set_native_value(self, value: float) -> None:
        self.coordinator.update_settings(ev_max_price=value)


class BatteryMinSoc(PowerMaxEntity, NumberEntity):
    """Lowest battery state of charge the plan may discharge to."""

    _attr_native_min_value = 0
    _attr_native_max_value = 90
    _attr_native_step = 1
    _attr_mode = NumberMode.BOX
    _attr_native_unit_of_measurement = "%"

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "battery_min_soc")

    @property
    def native_value(self) -> float:
        return self.coordinator.min_soc_pct

    async def async_set_native_value(self, value: float) -> None:
        self.coordinator.update_settings(battery_min_soc_pct=value)
