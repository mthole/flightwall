"""Exercise the actual aiohttp handlers with a minimal Home Assistant auth boundary.

Hass is stubbed because the collector runs independently and the repo has no HA test
environment. In production, HomeAssistantView.requires_auth enforces the session POST.
"""
import importlib
from pathlib import Path
import sys
import time
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

from aiohttp import CookieJar, web
from aiohttp.test_utils import TestClient, TestServer

COMPONENT = Path(__file__).resolve().parents[1] / "custom_components" / "flightwall"


def load_view():
    package = ModuleType("flightwall_session_test")
    package.__path__ = [str(COMPONENT)]
    engine = ModuleType("flightwall_session_test.server")
    engine.respond = lambda *_: (200, b"flightwall", "text/plain")
    http = ModuleType("homeassistant.components.http")
    http.KEY_HASS_REFRESH_TOKEN_ID = web.RequestKey("refresh_token_id", str) if hasattr(web, "RequestKey") else "refresh_token_id"
    http.HomeAssistantView = object
    auth = ModuleType("homeassistant.components.http.auth")
    auth.async_user_not_allowed_do_auth = (
        lambda hass, user, request: "denied" if not user.is_active or user.local_only and request.headers.get("X-Remote") else None
    )
    helpers = ModuleType("homeassistant.helpers.http")
    helpers.KEY_HASS = web.AppKey("hass", object)
    with patch.dict(sys.modules, {
        package.__name__: package, engine.__name__: engine, http.__name__: http,
        auth.__name__: auth, helpers.__name__: helpers,
    }):
        return importlib.import_module(package.__name__ + ".view")


view = load_view()


class StoreTest(unittest.TestCase):
    def test_independently_expiring_tokens(self):
        sessions = view.PageSessions()
        with patch.object(view, "monotonic", return_value=100):
            first = sessions.issue("login-1")
        with patch.object(view, "monotonic", return_value=300):
            next_token = sessions.issue("login-2")
            self.assertNotEqual(first, next_token)
            self.assertEqual(sessions.login(first), "login-1")
        with patch.object(view, "monotonic", return_value=100 + view.SESSION_TTL):
            self.assertIsNone(sessions.login(first))
            self.assertEqual(sessions.login(next_token), "login-2")
        sessions.clear()
        self.assertIsNone(sessions.login(next_token))

    def test_bounded_storage_and_expiry_cleanup(self):
        sessions = view.PageSessions()
        with patch.object(view, "MAX_SESSIONS", 2), patch.object(view, "monotonic", return_value=0):
            first, second, third = [sessions.issue("login") for _ in range(3)]
            self.assertIsNone(sessions.login(first))
            self.assertEqual(sessions.login(second), "login")
            self.assertEqual(sessions.login(third), "login")
        with patch.object(view, "monotonic", return_value=view.SESSION_TTL):
            sessions.issue("new-login")
            self.assertEqual(len(sessions._sessions), 1)


class HTTPTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.sessions = view.PageSessions()
        self.user = SimpleNamespace(is_active=True, local_only=False)
        self.logins = {"login-1": SimpleNamespace(user=self.user, expire_at=None)}
        self.calls = []

        def respond(method, path, query):
            self.calls.append((method, path, query))
            return (200, b"flightwall", "text/plain")

        self.engine_patch = patch.object(view.engine, "respond", respond)
        self.engine_patch.start()
        self.addCleanup(self.engine_patch.stop)

        async def run(fn, *args):
            return fn(*args)

        self.hass = SimpleNamespace(data={view.DOMAIN: {view.DATA_SESSIONS: self.sessions}},
                                    auth=SimpleNamespace(async_get_refresh_token=self.logins.get),
                                    async_add_executor_job=run)
        app = web.Application()
        app[view.KEY_HASS] = self.hass
        session, page = view.FlightwallSessionView(), view.FlightwallView()

        async def authenticated_post(request):
            # Mirror the enforced HA requires_auth flag; only the synthetic bearer
            # credential obtains login metadata. Never accept a URL credential.
            if session.requires_auth and request.headers.get("Authorization") != "Bearer test-ha-access":
                return web.Response(status=401)
            request[view.KEY_HASS_REFRESH_TOKEN_ID] = "login-1"
            return await session.post(request)

        async def get(request):
            return await page.get(request, request.match_info["path"])

        async def post(request):
            return await page.post(request, request.match_info["path"])

        app.router.add_post(session.url, authenticated_post)
        app.router.add_get(page.url, get)
        app.router.add_post(page.url, post)
        self.client = TestClient(TestServer(app), cookie_jar=CookieJar(unsafe=True))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def issue(self, **headers):
        return await self.client.post("/api/flightwall/session",
                                      headers={"Authorization": "Bearer test-ha-access", **headers})

    async def test_requires_ha_auth_and_cookie_for_all_resources(self):
        self.assertTrue(view.FlightwallSessionView.requires_auth)
        self.assertFalse(view.FlightwallSessionView.cors_allowed)
        self.assertEqual((await self.client.post("/api/flightwall/session")).status, 401)
        for path in ("", "api/state", "history.html", "history-data.json", "history-data.bin", "basemap.json", "board.js", "BarlowCondensed-Medium.ttf",
                     "old-secret/", "old-secret/api/state"):
            self.assertEqual((await self.client.get("/flightwall/" + path)).status, 403)
        self.assertFalse(self.calls)
        response = await self.issue()
        self.assertEqual(response.status, 204)
        cookie = response.cookies[view.COOKIE]
        self.assertEqual(cookie["path"], "/flightwall/")
        self.assertTrue(cookie["httponly"])
        self.assertEqual(cookie["samesite"], "Strict")
        self.assertEqual(cookie["max-age"], str(view.SESSION_TTL))
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertFalse(cookie["secure"])  # support HTTP-only local HA
        for path in ("", "history.html", "history-data.bin", "api/state", "board.js"):
            result = await self.client.get("/flightwall/" + path)
            self.assertEqual(result.status, 200)
            self.assertEqual(result.headers["Cache-Control"], "no-store")
        self.assertEqual([c[1] for c in self.calls], ["/", "/history.html", "/history-data.bin", "/api/state", "/board.js"])

    async def test_dashboards_from_before_sessions_get_a_page_that_reloads_them(self):
        for path in ("update/", "update/history.html?kiosk=1"):      # the old card adds its own page and options
            response = await self.client.get("/flightwall/" + path)
            self.assertEqual(response.status, 200)
            self.assertEqual(response.content_type, "text/html")
            self.assertIn("parent.location.reload()", await response.text())
        self.assertEqual((await self.client.post("/flightwall/update/")).status, 403)
        self.assertFalse(self.calls)      # nothing from the collector without a session

    async def test_secure_cookie_when_https_terminates_at_proxy(self):
        response = await self.issue(Origin="https://example.invalid")
        self.assertEqual(response.status, 204)
        self.assertTrue(response.cookies[view.COOKIE]["secure"])

    async def test_revocation_disable_and_local_only_rechecked(self):
        await self.issue()
        self.assertEqual((await self.client.get("/flightwall/api/state")).status, 200)
        self.user.is_active = False
        self.assertEqual((await self.client.get("/flightwall/api/state")).status, 403)
        self.user.is_active = True
        self.user.local_only = True
        self.assertEqual((await self.client.get("/flightwall/api/state", headers={"X-Remote": "1"})).status, 403)
        self.logins["login-1"].expire_at = time.time() - 1
        self.assertEqual((await self.client.get("/flightwall/api/state")).status, 403)
        self.logins["login-1"].expire_at = None
        del self.logins["login-1"]
        self.assertEqual((await self.client.get("/flightwall/api/state")).status, 403)
        self.assertEqual((await self.issue()).status, 401)

    async def test_cookie_expiry_and_new_authenticated_session(self):
        with patch.object(view, "SESSION_TTL", 10):
            await self.issue()
            self.assertEqual((await self.client.get("/flightwall/api/state")).status, 200)
            with patch.object(view, "monotonic", return_value=time.monotonic() + 11):
                self.assertEqual((await self.client.get("/flightwall/api/state")).status, 403)
                self.assertEqual((await self.issue()).status, 204)
                self.assertEqual((await self.client.get("/flightwall/api/state")).status, 200)
        self.sessions.clear()
        self.assertEqual((await self.client.get("/flightwall/api/state")).status, 403)

    async def test_unload_revokes_sessions(self):
        await self.issue()
        self.hass.data[view.DOMAIN].pop(view.DATA_SESSIONS)
        self.assertEqual((await self.client.get("/flightwall/history-data.bin")).status, 403)
        self.assertEqual((await self.issue()).status, 404)

    async def test_dismiss_requires_cookie_and_non_simple_same_origin_post(self):
        path = "/flightwall/api/dismiss"
        header = {"X-Flightwall-Request": "dismiss"}
        self.assertEqual((await self.client.post(path, headers=header)).status, 403)
        await self.issue()
        self.calls.clear()
        self.assertEqual((await self.client.post(path)).status, 404)
        self.assertEqual((await self.client.post(path, headers={**header, "Sec-Fetch-Site": "cross-site"})).status, 404)
        self.assertEqual((await self.client.post(path, headers={**header, "Sec-Fetch-Site": "same-site"})).status, 404)
        self.assertEqual((await self.client.post("/flightwall/api/state", headers=header)).status, 404)
        self.assertEqual(self.calls, [])
        self.assertEqual((await self.client.post(path, headers={**header, "Sec-Fetch-Site": "same-origin"})).status, 200)
        self.assertEqual(self.calls, [("POST", "/api/dismiss", {})])


if __name__ == "__main__":
    unittest.main()
