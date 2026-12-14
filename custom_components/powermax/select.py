"""EV mode select."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import PowerMaxConfigEntry
from .const import EV_MODES
from .entity import PowerMaxEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: PowerMaxConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    async_add_entities([EvModeSelect(entry.runtime_data)])


class EvModeSelect(PowerMaxEntity, SelectEntity):
    _attr_options = EV_MODES

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "ev_mode")

    @property
    def current_option(self) -> str:
        return self.coordinator.settings.ev_mode

    async def async_select_option(self, option: str) -> None:
        self.coordinator.update_settings(ev_mode=option)
