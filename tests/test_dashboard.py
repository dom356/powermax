"""Dashboard auto-install."""

from types import SimpleNamespace
from unittest.mock import patch

from custom_components.powermax import dashboard as dash


async def test_dashboard_is_created_then_respects_user_edits(hass):
    store = {}
    lovelace = SimpleNamespace(dashboards={})
    hass.data["lovelace"] = lovelace
    with patch("homeassistant.components.frontend.async_register_built_in_panel") as panel:
        assert await dash.async_install_dashboard(hass) == "created"
        assert panel.call_args.kwargs["frontend_url_path"] == "powermax"
        storage = lovelace.dashboards["powermax"]
        saved = await storage.async_load(False)
        assert saved["title"] == "PowerMax" and saved["views"]

        # nothing changed: nothing to do
        assert await dash.async_install_dashboard(hass) == "unchanged"

        # user edits the dashboard: left alone, unless forced
        edited = {**saved, "title": "My edit"}
        await storage.async_save(edited)
        assert (await dash.async_install_dashboard(hass)).startswith("skipped: the dashboard has been edited")
        assert (await storage.async_load(False))["title"] == "My edit"
        assert await dash.async_install_dashboard(hass, force=True) == "updated"
        assert (await storage.async_load(False))["title"] == "PowerMax"


async def test_deleted_dashboard_is_not_recreated_unless_forced(hass):
    lovelace = SimpleNamespace(dashboards={})
    hass.data["lovelace"] = lovelace
    with patch("homeassistant.components.frontend.async_register_built_in_panel"):
        assert await dash.async_install_dashboard(hass) == "created"
        lovelace.dashboards.clear()  # the user deletes it
        assert (await dash.async_install_dashboard(hass)).startswith("skipped: the dashboard was installed")
        assert await dash.async_install_dashboard(hass, force=True) == "created"


async def test_no_lovelace_is_skipped(hass):
    hass.data.pop("lovelace", None)
    assert (await dash.async_install_dashboard(hass)).startswith("skipped")


async def test_dashboard_follows_entity_ids_home_assistant_assigned(hass):
    """An area-prefixed or renamed entity must not leave the dashboard pointing at nothing."""
    from homeassistant.helpers import entity_registry as er
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    entry = MockConfigEntry(domain="powermax")
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    registry.async_get_or_create(
        "sensor", "powermax", "k_plan", config_entry=entry,
        suggested_object_id="utilities_room_powermax_plan", original_name="Plan",
    )
    registry.async_get_or_create(
        "sensor", "powermax", "k_ev_soc", config_entry=entry,
        suggested_object_id="utilities_room_powermax_ev_state_of_charge_last_known",
        original_name="EV state of charge (last known)",
    )
    # an unrelated integration's entity must be left alone
    registry.async_get_or_create(
        "sensor", "other", "x", suggested_object_id="powermax_battery_action", original_name="Battery action"
    )

    lovelace = SimpleNamespace(dashboards={})
    hass.data["lovelace"] = lovelace
    with patch("homeassistant.components.frontend.async_register_built_in_panel"):
        assert await dash.async_install_dashboard(hass) == "created"
        text = str(await lovelace.dashboards["powermax"].async_load(False))
    assert "sensor.utilities_room_powermax_plan" in text
    assert "sensor.utilities_room_powermax_ev_state_of_charge_last_known" in text
    assert "sensor.powermax_plan'" not in text
    assert "sensor.powermax_battery_action" in text  # not ours, not rewritten
