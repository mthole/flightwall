"""Set up Flightwall: nothing to ask but an optional FlightAware key and local receiver; the home position comes from
Home Assistant."""
from __future__ import annotations

from typing import Any

import aiohttp
import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType

from . import server as engine
from .const import CONF_AEROAPI_KEY, CONF_RECEIVER_URL, CONF_REVOKE_SESSIONS, DATA_SESSIONS, DOMAIN

_KEY = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))
# (Home Assistant allows no addresses in translated text: the examples come in as placeholders, as code, not links)
_EXAMPLES = {"tar1090_example": "`http://192.168.1.20/tar1090/`", "piaware_example": "`http://piaware.local:8080/`"}
_URL = TextSelector(TextSelectorConfig(type=TextSelectorType.URL))


def _schema(key: str = "", receiver: str = "", options: bool = False) -> vol.Schema:
    fields = {                         # positions first, then routes
        vol.Optional(CONF_RECEIVER_URL, description={"suggested_value": receiver}): _URL,
        vol.Optional(CONF_AEROAPI_KEY, description={"suggested_value": key}): _KEY,
    }
    if options:
        fields[vol.Optional(CONF_REVOKE_SESSIONS, default=False)] = bool
    return vol.Schema(fields)


def _clean(user_input: dict[str, Any]) -> dict[str, str]:
    return {k: (user_input.get(k) or "").strip() for k in (CONF_AEROAPI_KEY, CONF_RECEIVER_URL)}


async def _check_receiver(hass: HomeAssistant, url: str) -> str | None:
    """An error key if the receiver can't be read at that address, so a typo shows here rather than in the log."""
    if not url:
        return None
    try:
        async with async_get_clientsession(hass).get(
            engine.receiver_url({"receiver_url": url}), timeout=aiohttp.ClientTimeout(total=8)
        ) as r:
            if r.status != 200:
                return "receiver_unreachable"
            j = await r.json(content_type=None)
    except (aiohttp.ClientError, TimeoutError, ValueError):
        return "receiver_unreachable"
    if not isinstance(j, dict) or not isinstance(j.get("aircraft"), list):
        return "receiver_not_aircraft"
    return None


class FlightwallConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        lat, lon = self.hass.config.latitude, self.hass.config.longitude
        if lat is None or lon is None or (abs(lat) < 1e-6 and abs(lon) < 1e-6):
            return self.async_abort(reason="no_home")
        errors: dict[str, str] = {}
        if user_input is not None:
            v = _clean(user_input)
            if err := await _check_receiver(self.hass, v[CONF_RECEIVER_URL]):
                errors[CONF_RECEIVER_URL] = err
            else:
                return self.async_create_entry(
                    title="Flightwall", data={}, options=v
                )
            return self.async_show_form(
                step_id="user",
                data_schema=_schema(v[CONF_AEROAPI_KEY], v[CONF_RECEIVER_URL]),
                errors=errors,
                description_placeholders=_EXAMPLES,
            )
        return self.async_show_form(step_id="user", data_schema=_schema(), description_placeholders=_EXAMPLES)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return FlightwallOptionsFlow()


class FlightwallOptionsFlow(OptionsFlow):
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        o = self.config_entry.options
        errors: dict[str, str] = {}
        if user_input is not None:
            v = _clean(user_input)
            if err := await _check_receiver(self.hass, v[CONF_RECEIVER_URL]):
                errors[CONF_RECEIVER_URL] = err
                o = v
            else:
                if user_input.get(CONF_REVOKE_SESSIONS):
                    sessions = self.hass.data.get(DOMAIN, {}).get(DATA_SESSIONS)
                    if sessions is not None:
                        sessions.clear()
                return self.async_create_entry(data=v)
        return self.async_show_form(
            step_id="init",
            data_schema=_schema(o.get(CONF_AEROAPI_KEY, ""), o.get(CONF_RECEIVER_URL, ""), options=True),
            errors=errors,
            description_placeholders=_EXAMPLES,
        )
