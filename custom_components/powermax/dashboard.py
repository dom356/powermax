"""Install the PowerMax dashboard into Home Assistant (storage-mode dashboards only).

Home Assistant has no public API for an integration to add a dashboard, so this
uses the same objects the Lovelace component itself uses: the ``lovelace_dashboards``
store (so the dashboard survives a restart), a ``LovelaceStorage`` for its content,
and a frontend panel (so it appears without a restart). If a Home Assistant release
changes these, installation fails with a log message and nothing else is affected.

A dashboard the user has edited is never overwritten.
"""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util.yaml import parse_yaml

_LOGGER = logging.getLogger(__name__)

URL_PATH = "powermax"
TITLE = "PowerMax"
ICON = "mdi:battery-charging"
DASHBOARD_FILE = Path(__file__).parent / "dashboard.yaml"
STATE_KEY = "powermax.dashboard"
LOVELACE_DASHBOARDS_KEY = "lovelace_dashboards"


def _load_config() -> dict[str, Any]:
    return parse_yaml(DASHBOARD_FILE.read_text(encoding="utf-8"))


def _digest(config: Any) -> str:
    return hashlib.sha256(json.dumps(config, sort_keys=True, default=str).encode()).hexdigest()


def _is_empty(config: Any) -> bool:
    if not isinstance(config, dict) or "strategy" in config:
        return not isinstance(config, dict)
    views = config.get("views")
    return not views or all(
        isinstance(v, dict) and not v.get("cards") and not v.get("sections") for v in views
    )


async def async_install_dashboard(hass: HomeAssistant, force: bool = False) -> str:
    """Create or update the PowerMax dashboard. Returns a short outcome string.

    Outcomes: ``created``, ``updated``, ``unchanged``, ``skipped: <reason>``.
    Without ``force`` a dashboard the user deleted is not recreated, and one
    they have edited is left alone.
    """
    # imported here: these modules only exist when Home Assistant's frontend is loaded
    from homeassistant.components import frontend
    from homeassistant.components.lovelace.dashboard import LovelaceStorage

    lovelace = hass.data.get("lovelace")
    dashboards = getattr(lovelace, "dashboards", None)
    if dashboards is None:
        return "skipped: Lovelace is not available"

    config = await hass.async_add_executor_job(_load_config)
    digest = _digest(config)
    state_store: Store[dict[str, Any]] = Store(hass, 1, STATE_KEY)
    state = await state_store.async_load() or {}

    existing = dashboards.get(URL_PATH)
    if existing is not None:
        if getattr(existing, "mode", "storage") != "storage":
            return "skipped: a YAML-mode dashboard already uses this URL"
        try:
            current = await existing.async_load(False)
        except Exception:  # ConfigNotFound: nothing saved yet
            current = None
        if not force and not _is_empty(current) and _digest(current) != state.get("saved_digest"):
            return "skipped: the dashboard has been edited; leaving it unchanged"
        if current is not None and _digest(current) == digest:
            return "unchanged"
        await existing.async_save(config)
        await state_store.async_save({"installed": True, "saved_digest": digest})
        return "updated"

    if state.get("installed") and not force:
        return "skipped: the dashboard was installed before and has been removed"

    item = {
        "id": URL_PATH,
        "url_path": URL_PATH,
        "title": TITLE,
        "icon": ICON,
        "show_in_sidebar": True,
        "require_admin": False,
        "mode": "storage",
    }
    # persist so Home Assistant loads it again after a restart
    items_store: Store[dict[str, Any]] = Store(hass, 1, LOVELACE_DASHBOARDS_KEY)
    data = await items_store.async_load() or {}
    items = data.get("items", [])
    if not any(i.get("url_path") == URL_PATH for i in items):
        items.append(item)
        await items_store.async_save({"items": items})

    # and make it appear now, without a restart
    storage = LovelaceStorage(hass, item)
    dashboards[URL_PATH] = storage
    frontend.async_register_built_in_panel(
        hass,
        "lovelace",
        frontend_url_path=URL_PATH,
        sidebar_title=TITLE,
        sidebar_icon=ICON,
        require_admin=False,
        config={"mode": "storage"},
    )
    await storage.async_save(config)
    await state_store.async_save({"installed": True, "saved_digest": digest})
    return "created"
