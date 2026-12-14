"""Plan-only switch."""

from __future__ import annotations

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import PowerMaxConfigEntry
from .entity import PowerMaxEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: PowerMaxConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    async_add_entities([PlanOnlySwitch(entry.runtime_data)])


class PlanOnlySwitch(PowerMaxEntity, SwitchEntity):
    """ON  = plan only: optimise and display, but never write to the hardware.
    OFF = live: PowerMax controls the battery (and EV charger if enabled)."""

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "plan_only")

    @property
    def is_on(self) -> bool:
        return self.coordinator.settings.plan_only

    async def async_turn_on(self, **kwargs) -> None:
        self.coordinator.update_settings(plan_only=True)
        # leaving live control: hand the battery back to its natural mode
        await self.coordinator.executor.async_restore_on_plan_only()

    async def async_turn_off(self, **kwargs) -> None:
        self.coordinator.update_settings(plan_only=False)
