"""Synthetic Dashboard identities. No live host or login required."""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from astrbot.api.web import PluginRequest, bind_request_context
from starlette.requests import Request

from astrbot_plugin_fiyu_core.main import FiyuCore, PLUGIN_NAME


class DashboardAccess(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.routes = {}
        self.settings = {"dashboard": {"username": "fixture-owner"}}

        def register(path, fn, methods, description):
            self.routes[path] = fn, methods[0]

        context = SimpleNamespace(register_web_api=register, get_config=lambda: self.settings)
        self.plugin = FiyuCore(context)
        self.save = self.plugin.api_save_config = AsyncMock(return_value="saved")
        self.plugin._register_routes()

    async def call(self, path, user, plugin=PLUGIN_NAME):
        fn, method = self.routes[path]
        request = Request({"type": "http", "method": method, "scheme": "http", "path": path,
                           "headers": [], "query_string": b"username=fixture-owner"})
        with bind_request_context(PluginRequest(request, plugin_name=plugin, username=user)):
            return await fn()

    async def test_all_routes_require_the_dashboard_owner(self):
        self.assertIn(f"/{PLUGIN_NAME}/media/dependencies/install", self.routes)
        for path in self.routes:
            for identity in (None, "", "fixture-viewer"):
                with self.subTest(path=path, identity=identity):
                    response = await self.call(path, identity)
                    self.assertEqual(response.status_code, 403)
                    self.assertNotIn(b"fixture", response.body)
        self.save.assert_not_awaited()

    async def test_rechecks_owner_and_plugin_before_each_write(self):
        path = f"/{PLUGIN_NAME}/config/save"
        self.assertEqual(await self.call(path, "fixture-owner"), "saved")
        self.assertEqual((await self.call(path, "fixture-owner", "other")).status_code, 403)
        self.settings["dashboard"]["username"] = "replacement"
        self.assertEqual((await self.call(path, "fixture-owner")).status_code, 403)
        self.settings.clear()
        self.assertEqual((await self.call(path, "replacement")).status_code, 403)
        self.assertEqual((await self.routes[path][0]()).status_code, 403)
        self.save.assert_awaited_once_with()
