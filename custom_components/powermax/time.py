"""EV ready-by time."""

from __future__ import annotations

from datetime import time

from homeassistant.components.time import TimeEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import PowerMaxConfigEntry
from .entity import PowerMaxEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: PowerMaxConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    async_add_entities([EvReadyBy(entry.runtime_data)])


class EvReadyBy(PowerMaxEntity, TimeEntity):
    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "ev_ready_by")

    @property
    def native_value(self) -> time:
        hh, mm = (int(x) for x in self.coordinator.settings.ev_ready_by.split(":")[:2])
        return time(hh, mm)

    async def async_set_value(self, value: time) -> None:
        self.coordinator.update_settings(ev_ready_by=f"{value.hour:02d}:{value.minute:02d}")
