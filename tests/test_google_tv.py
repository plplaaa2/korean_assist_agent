"""Test local Google TV routing without a Home Assistant installation."""

import importlib.util
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import AsyncMock, patch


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

    def test_extended_commands_and_arguments(self):
        cases = (
            ("유튜브에서 음악 틀어줘", "assist_google_tv", "assist_google_tv__youtube_search_play", {"query": "음악"}),
            ("유튜브에서 https://youtu.be/abcdefghijk 재생해줘", "assist_google_tv", "assist_google_tv__youtube_search_play", {"video": "https://youtu.be/abcdefghijk"}),
            ("넷플릭스에서 작품 시즌 2 3화 틀어줘", "assist_google_tv_netflix", "assist_google_tv__netflix_play", {"query": "작품", "season": 2, "episode": 3}),
            ("넷플릭스에서 작품 최신화 틀어줘", "assist_google_tv_netflix", "assist_google_tv__netflix_play", {"query": "작품", "latest": True}),
            ("TV 유튜브 앱 열어줘", "assist_google_tv_apps", "assist_google_tv__open_app", {"app_name": "YouTube"}),
            ("TV 넷플릭스 앱 종료해줘", "assist_google_tv_apps", "assist_google_tv__stop_app", {"app_name": "Netflix"}),
            ("TV 입력을 HDMI 2로 바꿔줘", "assist_google_tv_apps", "assist_google_tv__select_input", {"input": "HDMI 2"}),
            ("TV 생방송으로 전환해줘", "assist_google_tv_apps", "assist_google_tv__select_input", {"input": "live_tv"}),
        )
        for text, provider, tool, args in cases:
            with self.subTest(text=text):
                self.assertEqual(router.recognize_extended(text)[:3], (provider, tool, args))
        self.assertIsNone(router.recognize_extended("거실 TV 넷플릭스 앱 종료해줘"))

    async def test_playback_dispatch_and_ambiguous_target(self):
        original = router._playback_targets
        self.addCleanup(setattr, router, "_playback_targets", original)
        router._playback_targets = AsyncMock(return_value={"entity_id": "remote.tv", "cast_entity_id": "media_player.tv"})
        call = AsyncMock(return_value={"status": "playback_requested"})
        router.async_call_local_tool = call
        request = types.SimpleNamespace(text="유튜브에서 음악 틀어줘")
        self.assertIn("요청", await router.async_google_tv_response(object(), request))
        self.assertEqual(call.await_args.args[2:], ("assist_google_tv", "assist_google_tv__youtube_search_play", {"query": "음악", "entity_id": "remote.tv", "cast_entity_id": "media_player.tv"}))
        call.reset_mock()
        router._playback_targets.return_value = None
        self.assertIn("하나로 확인하지 못했어요", await router.async_google_tv_response(object(), request))
        call.assert_not_awaited()

    async def test_app_and_input_dispatch(self):
        call = AsyncMock(return_value={"status": "app_stop_requested"})
        router.async_call_local_tool = call
        request = types.SimpleNamespace(text="TV 넷플릭스 앱 종료해줘")
        self.assertIn("요청", await router.async_google_tv_response(object(), request))
        self.assertEqual(call.await_args.args[2:], ("assist_google_tv_apps", "assist_google_tv__stop_app", {"app_name": "Netflix"}))
        call.return_value = {"status": "input_selected"}
        request.text = "TV HDMI 2로 바꿔줘"
        self.assertIn("요청", await router.async_google_tv_response(object(), request))
        self.assertEqual(call.await_args.args[3:], ("assist_google_tv__select_input", {"input": "HDMI 2"}))

    async def test_target_selection_checks_availability_exposure_and_permission(self):
        modules = {}
        for name in ("homeassistant", "homeassistant.auth", "homeassistant.auth.permissions",
                     "homeassistant.auth.permissions.const", "homeassistant.components",
                     "homeassistant.components.homeassistant", "custom_components.assist_google_tv",
                     "custom_components.assist_google_tv.const", "custom_components.assist_google_tv.services"):
            modules[name] = types.ModuleType(name)
            modules[name].__path__ = []
        modules["homeassistant.auth.permissions.const"].POLICY_CONTROL = "control"
        exposed = types.SimpleNamespace(async_should_expose=lambda hass, assistant, entity_id: entity_id in hass.exposed)
        modules["homeassistant.components.homeassistant"].exposed_entities = exposed
        constants = modules["custom_components.assist_google_tv.const"]
        constants.PLAYBACK_MODE_APP_LINKS = ("app",)
        constants.PLAYBACK_MODE_CAST_FALLBACK = "fallback"
        services = modules["custom_components.assist_google_tv.services"]
        services.playback_mode = lambda hass: "fallback"
        services.is_app_link_player = lambda hass, entity_id: entity_id.startswith("remote.")
        services.is_cast_player = lambda hass, entity_id: entity_id.startswith("media_player.")
        states = [types.SimpleNamespace(entity_id="remote.tv", state="on"),
                  types.SimpleNamespace(entity_id="media_player.tv", state="on"),
                  types.SimpleNamespace(entity_id="remote.hidden", state="on")]
        user = types.SimpleNamespace(is_active=True, permissions=types.SimpleNamespace(check_entity=lambda entity_id, policy: entity_id != "remote.hidden"))
        hass = types.SimpleNamespace(states=types.SimpleNamespace(async_all=lambda: states),
                                     exposed={"remote.tv", "media_player.tv", "remote.hidden"},
                                     auth=types.SimpleNamespace(async_get_user=AsyncMock(return_value=user)))
        request = types.SimpleNamespace(context=types.SimpleNamespace(user_id="test"))
        with patch.dict(sys.modules, modules):
            self.assertEqual(await router._playback_targets(hass, request, "assist_google_tv"),
                             {"entity_id": "remote.tv", "cast_entity_id": "media_player.tv"})
            states[0].state = "unavailable"
            self.assertIsNone(await router._playback_targets(hass, request, "assist_google_tv"))
            states[0].state = "on"
            hass.exposed.remove("media_player.tv")
            self.assertIsNone(await router._playback_targets(hass, request, "assist_google_tv"))


if __name__ == "__main__":
    unittest.main()
