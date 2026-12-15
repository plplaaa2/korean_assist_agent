"""Test local Google TV routing without a Home Assistant installation."""

import importlib.util
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import AsyncMock


# Load the router with a fake tool boundary. Related file: google_tv.py.
package = types.ModuleType("google_tv_test_package")
package.__path__ = []
local_tools = types.ModuleType("google_tv_test_package.local_tools")
local_tools.async_call_local_tool = AsyncMock()
sys.modules[package.__name__] = package
sys.modules[local_tools.__name__] = local_tools
spec = importlib.util.spec_from_file_location(
    "google_tv_test_package.google_tv",
    Path(__file__).parents[1] / "custom_components/korean_assist_agent/google_tv.py",
)
router = importlib.util.module_from_spec(spec)
spec.loader.exec_module(router)


class GoogleTVTests(unittest.IsolatedAsyncioTestCase):
    def test_recognizes_only_explicit_commands(self):
        self.assertEqual(router.recognize_google_tv("구글 TV 홈으로 가줘")[0], "assist_google_tv__go_home")
        self.assertEqual(router.recognize_google_tv("TV 꺼줘")[0], "assist_google_tv__turn_off_tv")
        self.assertEqual(router.recognize_google_tv("TV 완전히 꺼줘")[0], "assist_google_tv__shutdown_tv")
        for text in ("거실 TV 꺼줘", "TV 앱 꺼줘", "TV 완전히 켜줘", "라디오 꺼줘"):
            self.assertIsNone(router.recognize_google_tv(text))

    async def test_dispatches_with_original_request_and_validates_status(self):
        call = AsyncMock(return_value=types.SimpleNamespace(data={"status": "home_navigation_requested"}))
        router.async_call_local_tool = call
        request = types.SimpleNamespace(text="구글 TV 홈으로 가줘")
        self.assertIn("요청", await router.async_google_tv_response(object(), request))
        self.assertEqual(call.await_args.args[1:], (request, "assist_google_tv_apps", "assist_google_tv__go_home", {}))
        call.return_value = {"status": "unexpected"}
        self.assertIn("처리하지 못했어요", await router.async_google_tv_response(object(), request))

    async def test_duplicate_shutdown_and_provider_failure(self):
        call = AsyncMock(return_value={"status": "shutdown_already_requested"})
        router.async_call_local_tool = call
        request = types.SimpleNamespace(text="TV 완전히 꺼줘")
        self.assertIn("이미", await router.async_google_tv_response(object(), request))
        call.side_effect = RuntimeError("private details")
        self.assertNotIn("private details", await router.async_google_tv_response(object(), request))


if __name__ == "__main__":
    unittest.main()
