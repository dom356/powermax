"""PowerMax: cost-minimising battery and EV planning for Sigenergy systems."""

from __future__ import annotations

import logging

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CoreState, HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv

from .const import (
    DOMAIN,
    PLATFORMS,
    SERVICE_INSTALL_DASHBOARD,
    SERVICE_REPLAN,
    SERVICE_SET_TARIFF,
)
from .dashboard import async_install_dashboard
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

    async def install_dashboard(call: ServiceCall) -> None:
        outcome = await async_install_dashboard(hass, force=True)
        _LOGGER.info("PowerMax dashboard: %s", outcome)
        if outcome.startswith("skipped"):
            raise HomeAssistantError(f"Dashboard not installed ({outcome})")

    hass.services.async_register(DOMAIN, SERVICE_INSTALL_DASHBOARD, install_dashboard)
    hass.services.async_register(DOMAIN, SERVICE_SET_TARIFF, set_tariff, SET_TARIFF_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_REPLAN, replan)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: PowerMaxConfigEntry) -> bool:
    coordinator = PowerMaxCoordinator(hass, entry)
    await coordinator.async_setup()
    entry.runtime_data = coordinator
    await coordinator.async_refresh()  # first plan (never raises; error is reported)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    _schedule_dashboard_install(hass)
    entry.async_on_unload(entry.add_update_listener(_reload))
    return True


def _schedule_dashboard_install(hass: HomeAssistant) -> None:
    """Install the dashboard once Home Assistant (and so Lovelace) has fully started."""

    async def _install(_event=None) -> None:
        try:
            outcome = await async_install_dashboard(hass)
        except Exception:
            _LOGGER.warning(
                "Could not install the PowerMax dashboard automatically; add "
                "custom_components/powermax/dashboard.yaml by hand (see the README)",
                exc_info=True,
            )
            return
        _LOGGER.info("PowerMax dashboard: %s", outcome)

    if hass.state is CoreState.running:
        hass.async_create_task(_install())
    else:
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, _install)


async def async_unload_entry(hass: HomeAssistant, entry: PowerMaxConfigEntry) -> bool:
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if ok:
        await entry.runtime_data.async_shutdown()
    return ok


async def _reload(hass: HomeAssistant, entry: PowerMaxConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)
