"""PowerMax: cost-minimising battery and EV planning for Sigenergy systems."""

from __future__ import annotations

import logging

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv

from .const import DOMAIN, PLATFORMS, SERVICE_REPLAN, SERVICE_SET_TARIFF
from .coordinator import PowerMaxCoordinator
from .core.tariff import TariffError, parse_tariff_yaml

_LOGGER = logging.getLogger(__name__)

type PowerMaxConfigEntry = ConfigEntry[PowerMaxCoordinator]

SET_TARIFF_SCHEMA = vol.Schema({vol.Required("tariff_yaml"): cv.string})


def _coordinator(hass: HomeAssistant) -> PowerMaxCoordinator:
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    if not entries:
        raise HomeAssistantError("PowerMax is not set up")
    return entries[0].runtime_data


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    async def set_tariff(call: ServiceCall) -> None:
        try:
            tariff = parse_tariff_yaml(call.data["tariff_yaml"])
        except TariffError as err:
            raise HomeAssistantError(f"Invalid tariff: {err}") from err
        await _coordinator(hass).async_set_tariff(tariff)

    async def replan(call: ServiceCall) -> None:
        await _coordinator(hass).async_request_refresh()

    hass.services.async_register(DOMAIN, SERVICE_SET_TARIFF, set_tariff, SET_TARIFF_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_REPLAN, replan)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: PowerMaxConfigEntry) -> bool:
    coordinator = PowerMaxCoordinator(hass, entry)
    await coordinator.async_setup()
    entry.runtime_data = coordinator
    await coordinator.async_refresh()  # first plan (never raises; error is reported)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_reload))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: PowerMaxConfigEntry) -> bool:
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if ok:
        await entry.runtime_data.async_shutdown()
    return ok


async def _reload(hass: HomeAssistant, entry: PowerMaxConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)
