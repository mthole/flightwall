"""Flightwall: the aircraft around home, on a page made for a wall tablet, and a sensor for when one is overhead.

The collector itself (server.py) is the same code that runs on its own in Docker. Here Home Assistant gives it the
home position and elevation, the page is served through Home Assistant using short-lived login-bound sessions
(so it works over https and remote access), and flyovers become a binary sensor and events
instead of webhooks.
"""
from __future__ import annotations

import logging
import os

import voluptuous as vol

from homeassistant.components import frontend, websocket_api
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.dispatcher import dispatcher_send
from homeassistant.helpers.typing import ConfigType
from homeassistant.util.unit_system import METRIC_SYSTEM

from . import area, server as engine
from .const import (
    CARD_URL,
    CONF_AEROAPI_KEY,
    CONF_RECEIVER_URL,
    DATA_SESSIONS,
    DOMAIN,
    EVENT_DISMISS,
    EVENT_FLYOVER_END,
    EVENT_FLYOVER_START,
    SIGNAL_UPDATE,
)
from .view import UPDATE_PATH, FlightwallSessionView, FlightwallView, PageSessions

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [Platform.BINARY_SENSOR, Platform.SENSOR]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Things that exist once, whether or not the integration is configured: the page view, the card, the API."""
    hass.data.setdefault(DOMAIN, {})
    hass.http.register_view(FlightwallSessionView())
    hass.http.register_view(FlightwallView())
    await hass.http.async_register_static_paths(
        [StaticPathConfig(CARD_URL, os.path.join(os.path.dirname(__file__), "frontend", "flightwall-card.js"), False)]
    )
    # Force a fresh card even when updating from the same version during development.
    frontend.add_extra_js_url(hass, f"{CARD_URL}?v={engine.VERSION}&auth=2")
    websocket_api.async_register_command(hass, ws_page)
    return True


@websocket_api.websocket_command({vol.Required("type"): "flightwall/page"})
@callback
def ws_page(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    """For cards from 0.1.8 and before, still running in a dashboard nobody has reloaded: a page that reloads it."""
    connection.send_result(msg["id"], {"url": f"/flightwall/{UPDATE_PATH}", "version": engine.VERSION})


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    lat, lon = hass.config.latitude, hass.config.longitude
    if lat is None or lon is None or (abs(lat) < 1e-6 and abs(lon) < 1e-6):
        raise ConfigEntryNotReady("Home location is not set in Home Assistant (under Settings > System)")
    data_dir = hass.config.path(DOMAIN)
    overrides = {}
    if hass.config.elevation:
        overrides["home_elev_ft"] = round(hass.config.elevation * 3.28084)     # Home Assistant keeps metres
    overrides["units"] = "metric" if hass.config.units is METRIC_SYSTEM else "imperial"    # how the page shows distances
    if entry.options.get(CONF_RECEIVER_URL):
        overrides["receiver_url"] = entry.options[CONF_RECEIVER_URL]       # a local ADS-B receiver, read first

    def notify(p: dict) -> None:
        """Called from the collector's threads. bus.fire and dispatcher_send are both thread-safe."""
        ev = p.get("event")
        body = {k: v for k, v in p.items() if k != "event"}
        if ev == "start":
            hass.bus.fire(EVENT_FLYOVER_START, body)
        elif ev == "end":
            hass.bus.fire(EVENT_FLYOVER_END, body)
        elif ev == "home":
            hass.bus.fire(EVENT_DISMISS, {})
        dispatcher_send(hass, SIGNAL_UPDATE)

    engine.log = lambda *a: _LOGGER.info(" ".join(str(x) for x in a))
    engine.configure(
        (lat, lon),
        data_dir,
        aero_key=entry.options.get(CONF_AEROAPI_KEY, ""),
        config=os.path.join(data_dir, "config.json"),
        notify=notify,
        overrides=overrides,
    )
    def build_area() -> None:      # runs in the collector's own thread, after start() made engine.STOP
        if area.build(engine.HOME, data_dir, log=engine.log, stop=engine.STOP):
            dispatcher_send(hass, SIGNAL_UPDATE)

    await hass.async_add_executor_job(engine.start, build_area)
    # Older config entries may still contain the old URL token. It is deliberately
    # ignored (no migration required, so an existing installation can roll back).
    hass.data[DOMAIN][DATA_SESSIONS] = PageSessions()
    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception:
        hass.data[DOMAIN].pop(DATA_SESSIONS, None)
        await hass.async_add_executor_job(engine.stop)
        raise
    entry.async_on_unload(entry.add_update_listener(_options_changed))

    async def _on_stop(event: Event) -> None:      # Home Assistant does not unload entries when it shuts down
        await hass.async_add_executor_job(engine.stop, 8.0)

    entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _on_stop))
    return True


async def _options_changed(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if ok:
        hass.data[DOMAIN].pop(DATA_SESSIONS, None)
        await hass.async_add_executor_job(engine.stop)
    return ok
