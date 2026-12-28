"""Serve the iframe and its assets with short-lived, HA-login-bound sessions.

An authenticated POST issues an HttpOnly cookie, scoped to /flightwall/. The iframe
and all of its relative requests use the cookie; no credential is put in a URL.
Sessions are in memory only and are never extended without a fresh HA-authorized POST.
"""
from __future__ import annotations

import secrets
from time import monotonic, time
from urllib.parse import parse_qs

from aiohttp import web

from homeassistant.components.http import KEY_HASS_REFRESH_TOKEN_ID, HomeAssistantView
from homeassistant.components.http.auth import async_user_not_allowed_do_auth
from homeassistant.helpers.http import KEY_HASS

from . import server as engine
from .const import DATA_SESSIONS, DOMAIN

COOKIE = "flightwall_session"
SESSION_TTL = 10 * 60
MAX_SESSIONS = 256
HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
# What a dashboard left open since before page sessions (0.1.8 and older) gets when its card asks for the page: it
# reloads the dashboard, which brings the new card. A wall tablet has nobody to do that. Once an hour at most, in case
# the browser comes back with the old card. Nothing here is private, so it needs no session.
UPDATE_PATH = "update/"
UPDATE_PAGE = b"""<!DOCTYPE html><meta charset="utf-8"><title>Flightwall</title>
<style>body{margin:0;height:100vh;display:grid;place-items:center;background:#04060a;color:#9aa3b0;font:16px/1.45 Roboto,sans-serif}</style>
<p>Flightwall was updated. Refresh this page to load it.</p>
<script>
const KEY = 'flightwall.reloaded';
if (parent !== window && Date.now() - (+sessionStorage.getItem(KEY) || 0) > 3600000) {
  sessionStorage.setItem(KEY, Date.now());
  parent.location.reload();
}
</script>
"""


class PageSessions:
    """A bounded, event-loop-owned store of independently expiring browser tokens."""

    def __init__(self) -> None:
        self._sessions: dict[str, tuple[str, float]] = {}

    def issue(self, refresh_token_id: str) -> str:
        now = monotonic()
        for token, (_, expiry) in list(self._sessions.items()):
            if expiry <= now:
                del self._sessions[token]
        while len(self._sessions) >= MAX_SESSIONS:
            del self._sessions[next(iter(self._sessions))]
        token = secrets.token_urlsafe(32)
        self._sessions[token] = (refresh_token_id, now + SESSION_TTL)
        return token

    def login(self, token: str | None) -> str | None:
        if not token:
            return None
        session = self._sessions.get(token)
        if session is None:
            return None
        refresh_token_id, expiry = session
        if expiry <= monotonic():
            del self._sessions[token]
            return None
        return refresh_token_id

    def clear(self) -> None:
        self._sessions.clear()


def _sessions(hass) -> PageSessions | None:
    return hass.data.get(DOMAIN, {}).get(DATA_SESSIONS)


def _login_allowed(hass, request: web.Request, refresh_token_id: str | None) -> bool:
    """Check revocation and HA's active/local-only user restrictions on each use."""
    if not refresh_token_id:
        return False
    token = hass.auth.async_get_refresh_token(refresh_token_id)
    if token is None:
        return False
    if token.expire_at is not None and token.expire_at <= time():
        return False
    return not async_user_not_allowed_do_auth(hass, token.user, request)


def _not_found() -> web.Response:
    return web.Response(status=404, text="not found", headers=HEADERS)


class FlightwallSessionView(HomeAssistantView):
    url = "/api/flightwall/session"
    name = "api:flightwall:session"
    requires_auth = True
    cors_allowed = False

    async def post(self, request: web.Request) -> web.Response:
        hass = request.app[KEY_HASS]
        sessions = _sessions(hass)
        if sessions is None:
            return _not_found()
        # HA authenticates this POST and supplies the originating refresh token's
        # ID. Retain only that ID, not the HA access or refresh token itself.
        refresh_token_id = request.get(KEY_HASS_REFRESH_TOKEN_ID)
        if not _login_allowed(hass, request, refresh_token_id):
            return web.Response(status=401, headers=HEADERS)
        response = web.Response(status=204, headers=HEADERS)
        response.set_cookie(
            COOKIE,
            sessions.issue(refresh_token_id),
            max_age=SESSION_TTL,
            path="/flightwall/",
            httponly=True,
            samesite="Strict",
            # An HTTPS browser may be behind a TLS-terminating proxy. The browser
            # supplies Origin on this authenticated POST; err towards Secure.
            secure=request.secure or request.headers.get("Origin", "").startswith("https://"),
        )
        return response


class FlightwallView(HomeAssistantView):
    url = "/flightwall/{path:.*}"
    name = "flightwall:page"
    requires_auth = False  # iframe/subresources cannot attach HA's Authorization header
    cors_allowed = False

    async def get(self, request: web.Request, path: str) -> web.Response:
        return await self._serve(request, "GET", path)

    async def post(self, request: web.Request, path: str) -> web.Response:
        return await self._serve(request, "POST", path)

    async def _serve(self, request: web.Request, method: str, path: str) -> web.Response:
        if method == "GET" and path.startswith(UPDATE_PATH):
            return web.Response(body=UPDATE_PAGE, headers={**HEADERS, "Content-Type": "text/html; charset=utf-8"})
        hass = request.app[KEY_HASS]
        sessions = _sessions(hass)
        if sessions is None or not _login_allowed(hass, request, sessions.login(request.cookies.get(COOKIE))):
            # Not a 404: Home Assistant's service worker answers those with its own front page, inside the card.
            return web.Response(status=403, text="no page session", headers=HEADERS)
        if method == "POST":
            # Cookies are ambient credentials; require a non-simple same-origin
            # browser request for the sole state-changing operation.
            if (path != "api/dismiss" or request.headers.get("X-Flightwall-Request") != "dismiss"
                    or request.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin"):
                return _not_found()
        code, body, ctype = await hass.async_add_executor_job(
            engine.respond, method, "/" + path, parse_qs(request.query_string)
        )
        return web.Response(status=code, body=body, headers={**HEADERS, "Content-Type": ctype})
