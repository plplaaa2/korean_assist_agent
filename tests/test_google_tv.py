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
sys.modules[package.__name__] = package
for module_name in ("performance", "settings", "correction"):
    module_spec = importlib.util.spec_from_file_location(
        f"{package.__name__}.{module_name}",
        Path(__file__).parents[1] / f"custom_components/korean_assist_agent/{module_name}.py",
    )
    module = importlib.util.module_from_spec(module_spec)
    sys.modules[module_spec.name] = module
    module_spec.loader.exec_module(module)
correction = sys.modules[f"{package.__name__}.correction"]
settings = sys.modules[f"{package.__name__}.settings"]
stubs = {name: types.ModuleType(name) for name in (
    "homeassistant", "homeassistant.components", "homeassistant.components.conversation",
    "homeassistant.core", "homeassistant.exceptions", "homeassistant.helpers",
)}
stubs["homeassistant.components.conversation"].ConversationInput = object
stubs["homeassistant.core"].HomeAssistant = object
stubs["homeassistant.exceptions"].HomeAssistantError = Exception
stubs["homeassistant.helpers"].llm = types.SimpleNamespace(ToolResult=object)
local_spec = importlib.util.spec_from_file_location(
    f"{package.__name__}.local_tools",
    Path(__file__).parents[1] / "custom_components/korean_assist_agent/local_tools.py",
)
local_tools = importlib.util.module_from_spec(local_spec)
sys.modules[local_spec.name] = local_tools
with patch.dict(sys.modules, stubs):
    local_spec.loader.exec_module(local_tools)
response_spec = importlib.util.spec_from_file_location(
    "google_tv_test_package.responses",
    Path(__file__).parents[1] / "custom_components/korean_assist_agent/responses.py",
)
response_module = importlib.util.module_from_spec(response_spec)
sys.modules[response_spec.name] = response_module
response_spec.loader.exec_module(response_module)
spec = importlib.util.spec_from_file_location(
    "google_tv_test_package.google_tv",
    Path(__file__).parents[1] / "custom_components/korean_assist_agent/google_tv.py",
)
router = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = router
spec.loader.exec_module(router)


async def _executor(function, *args):
    return function(*args)


hass = types.SimpleNamespace(async_add_executor_job=_executor)


class GoogleTVTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.actual_app_resolver = router._configured_app_name
        self.actual_app_labels = router._configured_app_labels
        self.enterContext(patch.object(router, "_configured_app_name", side_effect=lambda _hass, name: name))
        self.enterContext(patch.object(router, "_configured_app_labels", return_value=("Plex", "Spotify", "스포티파이")))

    def test_target_correction_respects_settings_scope_and_ambiguity(self):
        area = correction.Target("area", "living", ("거실",))
        tv = correction.Target("name", "remote.tv", ("텔레비전",), frozenset({"remote"}), area_id="living")
        other = correction.Target("name", "remote.other", ("다른 TV",), frozenset({"remote"}), area_id="living")
        snapshot = [area, tv, other]
        enabled = {settings.MASTER: True, settings.NAME: True, settings.AREA: True,
                   settings.NAME_THRESHOLD: 70, settings.AREA_THRESHOLD: 70}
        resolve = lambda label, allowed, opts: router._matching_eligible(label, snapshot, frozenset({"remote"}), allowed, opts)
        self.assertEqual(resolve("텔레비젼", {"remote.tv"}, enabled), [tv])
        self.assertEqual(resolve("거살 텔레비전", {"remote.tv"}, enabled), [tv])
        self.assertEqual(resolve("거살", {"remote.tv"}, enabled), [tv])
        self.assertEqual(resolve("거살", {"remote.tv"}, {**enabled, settings.AREA: False}), [])
        self.assertEqual(len(resolve("거실", {"remote.tv", "remote.other"}, enabled)), 2)
        self.assertEqual(resolve("텔레비젼", {"remote.tv"}, {**enabled, settings.NAME: False}), [])
        self.assertEqual(resolve("거살 텔레비전", {"remote.tv"}, {**enabled, settings.AREA: False}), [])
        self.assertEqual(resolve("텔레비젼", {"remote.tv"}, {**enabled, settings.MASTER: False}), [])
        self.assertEqual(resolve("다른 TV", {"remote.tv"}, enabled), [])
        self.assertEqual(resolve("거실 아무것도", {"remote.tv"}, {**enabled, settings.AREA_THRESHOLD: 50}), [])
        duplicate = correction.Target("name", "remote.duplicate", ("텔레비전",), frozenset({"remote"}), area_id="living")
        self.assertEqual(len(router._matching_eligible("텔레비젼", [area, tv, duplicate], frozenset({"remote"}),
                                                     {"remote.tv", "remote.duplicate"}, enabled)), 0)

    async def test_action_correction_preserves_title_and_obeys_switch(self):
        original = router._playback_targets
        self.addCleanup(setattr, router, "_playback_targets", original)
        router._playback_targets = AsyncMock(return_value={"entity_id": "remote.tv"})
        call = AsyncMock(return_value={"status": "playback_requested"})
        router.async_call_local_tool = call
        request = types.SimpleNamespace(text="넷플릭스에서 장송의 프리렌 재생해줄래")
        recognize = router._recognize
        def miss_original(text, app_names=()):
            return None if text == request.text else recognize(text, app_names)
        with patch.object(router, "_recognize", side_effect=miss_original):
            self.assertIsNone(await router.async_google_tv_response(hass, request, list, options={settings.MASTER: False}))
            self.assertIsNone(await router.async_google_tv_response(hass, request, list, options={settings.MASTER: True, settings.SPACING: False}))
            call.assert_not_awaited()
            result = await router.async_google_tv_response(hass, request, list, options={settings.MASTER: True, settings.SPACING: True})
        self.assertIn("요청", result)
        self.assertEqual(call.await_args.args[3:], ("assist_google_tv__netflix_play", {"query": "장송의 프리렌", "entity_id": "remote.tv"}))

    def test_recognizes_only_explicit_commands(self):
        self.assertEqual(router.recognize_google_tv("구글 TV 홈으로 가줘")[0], "assist_google_tv__go_home")
        self.assertEqual(router.recognize_google_tv("구글 티비 켜 줘")[0], "assist_google_tv__turn_on_tv")
        self.assertEqual(router.recognize_google_tv("TV 꺼줘")[0], "assist_google_tv__turn_off_tv")
        self.assertEqual(router.recognize_google_tv("TV 완전히 꺼줘")[0], "assist_google_tv__shutdown_tv")
        for text in ("거실 TV 꺼줘", "TV 앱 꺼줘", "TV 완전히 켜줘", "라디오 꺼줘"):
            self.assertIsNone(router.recognize_google_tv(text))

    # Count real parser calls for misses and both command branches. Related file: google_tv.py.
    async def test_single_recognition_per_text(self):
        for text in ("거실 불 꺼줘", "구글 TV 홈으로 가줘", "거실 TV 꺼줘"):
            with self.subTest(text=text), patch.object(router, "_recognize", wraps=router._recognize) as recognize:
                router._recognize_request(text)
                recognize.assert_called_once_with(text, ())
        request = types.SimpleNamespace(text="거실 조명 켜줄래")
        with patch.object(router, "_recognize", return_value=None) as recognize:
            self.assertIsNone(await router.async_google_tv_response(
                hass, request, list, options={settings.MASTER: True, settings.SPACING: True}))
            texts = [call.args[0] for call in recognize.call_args_list]
            self.assertEqual(len(texts), len(set(texts)))
            self.assertEqual(len(texts), 2)

    async def test_dispatches_with_original_request_and_validates_status(self):
        call = AsyncMock(return_value=types.SimpleNamespace(data={"status": "home_navigation_requested"}))
        router.async_call_local_tool = call
        request = types.SimpleNamespace(text="구글 TV 홈으로 가줘")
        self.assertIn("요청", await router.async_google_tv_response(hass, request, list))
        self.assertEqual(call.await_args.args[1:], (request, "assist_google_tv_apps", "assist_google_tv__go_home", {}))
        call.return_value = {"status": "unexpected"}
        self.assertIn("처리하지 못했어요", await router.async_google_tv_response(hass, request, list))

    # Preserve the configured target for named wake requests and reject mismatches.
    # Related files: google_tv.py, sentences/ko/google_tv/.
    async def test_wake_dispatch_and_named_target_validation(self):
        call = AsyncMock(return_value={"status": "wake_requested"})
        request = types.SimpleNamespace(text="구글 티비 켜 줘")
        with patch.object(router, "async_call_local_tool", call):
            self.assertIn("켜기", await router.async_google_tv_response(hass, request, list))
            self.assertEqual(call.await_args.args[2:], ("assist_google_tv_apps", "assist_google_tv__turn_on_tv", {}))
            call.reset_mock()
            request.text = "거실 TV 켜줘"
            with patch.object(router, "_matches_configured_tv", return_value=False):
                self.assertIn("확인하지 못했어요", await router.async_google_tv_response(hass, request, list))
                call.assert_not_awaited()
            with patch.object(router, "_matches_configured_tv", return_value=True) as matches:
                self.assertIn("요청", await router.async_google_tv_response(hass, request, list))
                self.assertEqual(matches.call_args.args[1], "거실 TV")
                self.assertEqual(call.await_args.args[3], "assist_google_tv__turn_on_tv")
            call.return_value = {"status": "unexpected"}
            self.assertIn("처리하지 못했어요", await router.async_google_tv_response(hass, request, list))

    async def test_duplicate_shutdown_and_provider_failure(self):
        call = AsyncMock(return_value={"status": "shutdown_already_requested"})
        router.async_call_local_tool = call
        request = types.SimpleNamespace(text="TV 완전히 꺼줘")
        self.assertIn("이미", await router.async_google_tv_response(hass, request, list))
        call.side_effect = RuntimeError("private details")
        self.assertNotIn("private details", await router.async_google_tv_response(hass, request, list))

    def test_extended_commands_and_arguments(self):
        cases = (
            ("유튜브에서 음악 틀어줘", "assist_google_tv", "assist_google_tv__youtube_search_play", {"query": "음악"}),
            ("넷플릭스에서 작품 시즌 2 3화 틀어줘", "assist_google_tv_netflix", "assist_google_tv__netflix_play", {"query": "작품", "season": 2, "episode": 3}),
            ("넷플릭스에서 작품 최신화 틀어줘", "assist_google_tv_netflix", "assist_google_tv__netflix_play", {"query": "작품", "latest": True}),
            ("넷플릭스에서 장송의 프리렌의 최신화를 틀어줘", "assist_google_tv_netflix", "assist_google_tv__netflix_play", {"query": "장송의 프리렌", "latest": True}),
            ("넷플릭스에서 장송의 프리렌 최신편을 재생해줘", "assist_google_tv_netflix", "assist_google_tv__netflix_play", {"query": "장송의 프리렌", "latest": True}),
            ("넷플릭스에서 장송의 프리렌의 2화를 재생해줘", "assist_google_tv_netflix", "assist_google_tv__netflix_play", {"query": "장송의 프리렌", "episode": 2}),
            ("넷플릭스에서 장송의 프리렌 시즌 2의 3화를 틀어줘", "assist_google_tv_netflix", "assist_google_tv__netflix_play", {"query": "장송의 프리렌", "season": 2, "episode": 3}),
            ("넷플릭스에서 너의 이름은 최신화를 재생해줘", "assist_google_tv_netflix", "assist_google_tv__netflix_play", {"query": "너의 이름은", "latest": True}),
            ("TV 유튜브 앱 열어줘", "assist_google_tv_apps", "assist_google_tv__open_app", {"app_name": "YouTube"}),
            ("TV 넷플릭스 앱 종료해줘", "assist_google_tv_apps", "assist_google_tv__stop_app", {"app_name": "Netflix"}),
            ("TV 입력을 HDMI 2로 바꿔줘", "assist_google_tv_apps", "assist_google_tv__select_input", {"input": "HDMI 2"}),
            ("TV HDMI 12로 바꿔줘", "assist_google_tv_apps", "assist_google_tv__select_input", {"input": "HDMI 12"}),
            ("TV 생방송으로 전환해줘", "assist_google_tv_apps", "assist_google_tv__select_input", {"input": "live_tv"}),
        )
        for text, provider, tool, args in cases:
            with self.subTest(text=text):
                self.assertEqual(router.recognize_extended(text)[:3], (provider, tool, args))
        self.assertEqual(router.recognize_extended("거실 TV 넷플릭스 앱 종료해줘")[4], "거실 TV")
        self.assertIsNone(router.recognize_extended("TV 에어컨으로 바꿔줘"))
        self.assertEqual(router.recognize_extended("거실 TV에서 유튜브로 음악 틀어줘")[4], "거실 TV")
        latest_with_target = router.recognize_extended("거실 TV에서 넷플릭스로 장송의 프리렌의 최신화를 틀어줘")
        self.assertEqual(latest_with_target[2], {"query": "장송의 프리렌", "latest": True})
        self.assertEqual(latest_with_target[4], "거실 TV")
        self.assertEqual(router.recognize_extended("유튜브에서 음악 틀어줘")[4], None)

    # Override generic media search only for explicit TV app requests.
    # Related files: sentences/ko/google_tv/, conversation.py.
    def test_named_tv_app_launch_intents(self):
        for text, app in (("거실 티비에 넷플릭스 틀어 줘", "Netflix"),
                          ("거실 티비에서 유튜브를 켜줘", "YouTube"),
                          ("거실 티비로 넷플릭스 열어줘", "Netflix")):
            with self.subTest(text=text):
                recognized = router.recognize_extended(text)
                self.assertEqual(recognized, ("assist_google_tv_apps", "assist_google_tv__open_app",
                                              {"app_name": app}, "app_launch_requested", "거실 티비"))
        self.assertIsNone(router.recognize_extended("거실 티비에 음악 틀어줘"))
        self.assertEqual(router.recognize_extended("거실 티비에서 넷플릭스로 작품 틀어줘")[1],
                         "assist_google_tv__netflix_play")

    # Keep app names separate from search terms and support configured custom apps.
    # Related files: google_tv.py, sentences/ko/google_tv/.
    def test_configured_app_voice_forms(self):
        for text, app, action, target in (
            ("거실 티비에 스포티파이 틀어줘", "Spotify", "assist_google_tv__open_app", "거실 티비"),
            ("거실 TV에 코디 켜줘", "Kodi", "assist_google_tv__open_app", "거실 TV"),
            ("거실 TV에 스마트튜브 켜줘", "SmartTube", "assist_google_tv__open_app", "거실 TV"),
            ("거실 TV에 Plex 앱 켜줘", "Plex", "assist_google_tv__open_app", "거실 TV"),
            ("Plex 앱 열어줘", "Plex", "assist_google_tv__open_app", None),
            ("Plex 앱 꺼줘", "Plex", "assist_google_tv__stop_app", None),
            ("거실 TV에서 Plex 앱 닫아줘", "Plex", "assist_google_tv__stop_app", "거실 TV"),
        ):
            with self.subTest(text=text):
                result = router.recognize_extended(text)
                self.assertIsNotNone(result)
                self.assertEqual((result[1], result[2], result[4]), (action, {"app_name": app}, target))
        self.assertIsNone(router.recognize_extended("거실 티비에 음악 틀어줘"))
        result = router.recognize_extended("거실 티비에서 넷플릭스로 작품 틀어줘")
        self.assertEqual((result[1], result[2]), ("assist_google_tv__netflix_play", {"query": "작품"}))
        dynamic = router.recognize_extended("거실 TV에 Plex 틀어줘", ("Plex",))
        self.assertEqual((dynamic[1], dynamic[2], dynamic[4]), ("assist_google_tv__open_app", {"app_name": "Plex"}, "거실 TV"))
        self.assertIsNone(router.recognize_extended("거실 TV에 음악 틀어줘", ("Plex",)))

    def test_app_names_are_resolved_from_the_provider_allowlist(self):
        modules = {name: types.ModuleType(name) for name in (
            "custom_components.assist_google_tv", "custom_components.assist_google_tv.const",
            "custom_components.assist_google_tv.app_tools")}
        for module in modules.values():
            module.__path__ = []
        modules["custom_components.assist_google_tv.const"].DOMAIN = "assist_google_tv"
        apps = [{"name": name, "launch": "configured"} for name in ("YouTube", "Spotify", "Kodi", "SmartTube", "Plex")]
        modules["custom_components.assist_google_tv.app_tools"]._settings = lambda entry: ("adb", "media_player.tv", apps)
        test_hass = types.SimpleNamespace(config_entries=types.SimpleNamespace(async_entries=lambda domain: [object()]))
        with patch.dict(sys.modules, modules):
            for spoken, expected in (("유튜브", "YouTube"), ("스포티파이", "Spotify"), ("코디", "Kodi"),
                                     ("스마트튜브", "SmartTube"), ("플렉스", "Plex"), ("plex", "Plex")):
                with self.subTest(spoken=spoken):
                    self.assertEqual(self.actual_app_resolver(test_hass, spoken), expected)
            self.assertIsNone(self.actual_app_resolver(test_hass, "넷플릭스"))
            apps.append({"name": "SPOTIFY", "launch": "other"})
            self.assertIsNone(self.actual_app_resolver(test_hass, "spotify"))

    async def test_unconfigured_app_is_not_called(self):
        request = types.SimpleNamespace(text="거실 TV에 Plex 앱 켜줘")
        call = AsyncMock()
        with patch.object(router, "_configured_app_name", return_value=None), patch.object(router, "async_call_local_tool", call):
            speech = await router.async_google_tv_response(hass, request, list)
        self.assertIn("앱 설정", speech)
        call.assert_not_awaited()

    async def test_configured_custom_app_routes_through_provider_name(self):
        modules = {name: types.ModuleType(name) for name in (
            "custom_components.assist_google_tv", "custom_components.assist_google_tv.const",
            "custom_components.assist_google_tv.app_tools")}
        for module in modules.values():
            module.__path__ = []
        modules["custom_components.assist_google_tv.const"].DOMAIN = "assist_google_tv"
        apps = [{"name": "Spotify", "launch": "package.one"}, {"name": "Plex", "launch": "package.two"}]
        modules["custom_components.assist_google_tv.app_tools"]._settings = lambda entry: ("adb", "media_player.tv", apps)
        test_hass = types.SimpleNamespace(async_add_executor_job=_executor,
            config_entries=types.SimpleNamespace(async_entries=lambda domain: [object()]))
        call = AsyncMock(return_value={"status": "app_launch_requested"})
        request = types.SimpleNamespace(text="거실 티비에 스포티파이 틀어줘")
        with patch.dict(sys.modules, modules), \
             patch.object(router, "_configured_app_name", self.actual_app_resolver), \
             patch.object(router, "_configured_app_labels", self.actual_app_labels), \
             patch.object(router, "_matches_configured_tv", return_value=True), \
             patch.object(router, "async_call_local_tool", call):
            self.assertIn("요청", await router.async_google_tv_response(test_hass, request, list))
            self.assertEqual(call.await_args.args[2:], ("assist_google_tv_apps", "assist_google_tv__open_app", {"app_name": "Spotify"}))
            request.text = "거실 티비에 플렉스 틀어줘"
            self.assertIn("요청", await router.async_google_tv_response(test_hass, request, list))
            self.assertEqual(call.await_args.args[2:], ("assist_google_tv_apps", "assist_google_tv__open_app", {"app_name": "Plex"}))
            call.reset_mock()
            request.text = "거실 티비에 음악 틀어줘"
            self.assertIsNone(await router.async_google_tv_response(test_hass, request, list))
            call.assert_not_awaited()

    # Verify colloquial forms route to distinct playback, app, input and power tools.
    # Related file: sentences/ko/google_tv/KoreanAssistGoogleTV.yaml.
    def test_colloquial_commands_preserve_intent_and_target(self):
        cases = (
            ("유튜브에서 음악 재생해 줘요", "assist_google_tv__youtube_search_play", {"query": "음악"}, None),
            ("넷플릭스로 작품 보여줄래", "assist_google_tv__netflix_play", {"query": "작품"}, None),
            ("넷플릭스 앱 켜줘", "assist_google_tv__open_app", {"app_name": "Netflix"}, None),
            ("유튜브 앱 종료해 줘", "assist_google_tv__stop_app", {"app_name": "YouTube"}, None),
            ("거실 TV에서 넷플릭스 앱 닫아줘", "assist_google_tv__stop_app", {"app_name": "Netflix"}, "거실 TV"),
            ("거실 TV 홈으로 가줘", "assist_google_tv__go_home", {}, "거실 TV"),
            ("TV 입력 HDMI 2로 바꿔줘", "assist_google_tv__select_input", {"input": "HDMI 2"}, None),
            ("생방송 틀어줘", "assist_google_tv__select_input", {"input": "live_tv"}, None),
            ("거실 TV 꺼줘", "assist_google_tv__turn_off_tv", {}, "거실 TV"),
            ("거실 TV 완전히 종료해 줘", "assist_google_tv__shutdown_tv", {}, "거실 TV"),
        )
        for text, tool, arguments, target in cases:
            with self.subTest(text=text):
                result = router.recognize_extended(text)
                self.assertIsNotNone(result)
                self.assertEqual((result[1], result[2], result[4]), (tool, arguments, target))
        self.assertEqual(router.recognize_google_tv("TV 홈 화면으로 돌아가 줘")[0], "assist_google_tv__go_home")
        self.assertEqual(router.recognize_google_tv("TV 완전히 종료해 줘")[0], "assist_google_tv__shutdown_tv")
        self.assertIsNone(router.recognize_extended("거실 불 꺼줘"))
        self.assertIsNone(router.recognize_extended("거실 티비에 음악 틀어줘"))

    async def test_named_tv_app_dispatch_requires_matching_configured_tv(self):
        call = AsyncMock(return_value={"status": "app_launch_requested"})
        request = types.SimpleNamespace(text="거실 티비에 넷플릭스 틀어 줘")
        with patch.object(router, "async_call_local_tool", call), patch.object(router, "_matches_configured_tv", return_value=True) as match:
            self.assertIn("요청", await router.async_google_tv_response(hass, request, list))
            self.assertEqual(match.call_args.args[1], "거실 티비")
            self.assertEqual(call.await_args.args[2:], ("assist_google_tv_apps", "assist_google_tv__open_app", {"app_name": "Netflix"}))
        call.reset_mock()
        with patch.object(router, "async_call_local_tool", call), patch.object(router, "_matches_configured_tv", return_value=False):
            self.assertIn("확인하지 못했어요", await router.async_google_tv_response(hass, request, list))
            call.assert_not_awaited()

    async def test_reported_voice_uses_configured_tv_name(self):
        modules = {name: types.ModuleType(name) for name in (
            "homeassistant", "homeassistant.helpers", "homeassistant.helpers.entity_registry",
            "custom_components.assist_google_tv", "custom_components.assist_google_tv.const")}
        for module in modules.values():
            module.__path__ = []
        constants = modules["custom_components.assist_google_tv.const"]
        constants.DOMAIN, constants.CONF_TV_ENTITY_ID = "assist_google_tv", "tv_entity_id"
        entries = {"media_player.tv": types.SimpleNamespace(device_id="adb_device"),
                   "media_player.cast": types.SimpleNamespace(device_id="cast_device"),
                   "remote.other": types.SimpleNamespace(device_id="bedroom")}
        modules["homeassistant.helpers.entity_registry"].async_get = lambda _hass: types.SimpleNamespace(
            async_get=entries.get)
        test_hass = types.SimpleNamespace(async_add_executor_job=_executor,
                                          data={"assist_google_tv": {"tv_entity_id": "media_player.tv"}})
        snapshot = [correction.Target("area", "living", ("거실",)),
                    correction.Target("name", "media_player.tv", ("거실 TV", "TV"),
                                      frozenset({"media_player"}), area_id="living"),
                    correction.Target("name", "media_player.cast", ("거실 TV",),
                                      frozenset({"media_player"}), area_id="living"),
                    correction.Target("name", "remote.other", ("안방 TV",),
                                      frozenset({"remote"}), area_id="bedroom")]
        call = AsyncMock(return_value={"status": "app_launch_requested"})
        request = types.SimpleNamespace(text="거실 티비에 넷플릭스 앱 틀어 줘")
        options = {settings.MASTER: True, settings.NAME_THRESHOLD: 50, settings.AREA_THRESHOLD: 65}
        with patch.dict(sys.modules, modules), patch.object(router, "async_call_local_tool", call):
            self.assertIn("요청", await router.async_google_tv_response(test_hass, request, lambda: snapshot, options=options))
            self.assertEqual(call.await_args.args[2:], ("assist_google_tv_apps", "assist_google_tv__open_app", {"app_name": "Netflix"}))
            call.assert_awaited_once()
            call.reset_mock()
            request.text = "거실 티브비에 넷플릭스 켜 줘"
            self.assertIn("요청", await router.async_google_tv_response(test_hass, request, lambda: snapshot, options=options))
            self.assertEqual(call.await_args.args[2:], ("assist_google_tv_apps", "assist_google_tv__open_app", {"app_name": "Netflix"}))
            call.reset_mock()
            self.assertIn("확인하지 못했어요", await router.async_google_tv_response(
                test_hass, request, lambda: snapshot, options={**options, settings.NAME: False}))
            call.assert_not_awaited()
            self.assertIn("확인하지 못했어요", await router.async_google_tv_response(
                test_hass, request, lambda: snapshot, options={**options, settings.NAME_THRESHOLD: 70}))
            call.assert_not_awaited()
            self.assertIn("확인하지 못했어요", await router.async_google_tv_response(
                test_hass, request, lambda: snapshot, options={**options, settings.MASTER: False}))
            call.assert_not_awaited()
            request.text = "안방 티비에 넷플릭스 앱 켜 줘"
            self.assertIn("확인하지 못했어요", await router.async_google_tv_response(test_hass, request, lambda: snapshot, options=options))
            call.assert_not_awaited()

    def test_configured_tv_target_matching_and_collisions(self):
        modules = {name: types.ModuleType(name) for name in (
            "homeassistant", "homeassistant.helpers", "homeassistant.helpers.entity_registry",
            "custom_components.assist_google_tv", "custom_components.assist_google_tv.const")}
        for module in modules.values():
            module.__path__ = []
        constants = modules["custom_components.assist_google_tv.const"]
        constants.DOMAIN, constants.CONF_TV_ENTITY_ID = "assist_google_tv", "tv_entity_id"
        entries = {"remote.tv": types.SimpleNamespace(device_id="living"),
                   "media_player.tv": types.SimpleNamespace(device_id="living"),
                   "remote.other": types.SimpleNamespace(device_id="bedroom")}
        modules["homeassistant.helpers.entity_registry"].async_get = lambda _hass: types.SimpleNamespace(async_get=entries.get)
        test_hass = types.SimpleNamespace(data={"assist_google_tv": {"tv_entity_id": "remote.tv"}})
        snapshot = [correction.Target("name", "remote.tv", ("거실 리모컨",), frozenset({"remote"})),
                    correction.Target("name", "media_player.tv", ("거실 티비",), frozenset({"media_player"})),
                    correction.Target("name", "remote.other", ("안방 티비",), frozenset({"remote"}))]
        with patch.dict(sys.modules, modules):
            self.assertTrue(router._matches_configured_tv(test_hass, "거실 티비", lambda: snapshot, {}))
            self.assertFalse(router._matches_configured_tv(test_hass, "안방 티비", lambda: snapshot, {}))
            snapshot.append(correction.Target("name", "remote.other", ("거실 티비",), frozenset({"remote"})))
            self.assertTrue(router._matches_configured_tv(test_hass, "거실 티비", lambda: snapshot, {}))
            scoped = [correction.Target("area", "living", ("거실",)),
                      correction.Target("name", "remote.tv", ("티비",), frozenset({"remote"}), area_id="living")]
            options = {settings.MASTER: True, settings.AREA: True, settings.AREA_THRESHOLD: 70}
            self.assertTrue(router._matches_configured_tv(test_hass, "거살 티비", lambda: scoped, options))
            self.assertFalse(router._matches_configured_tv(test_hass, "거살 티비", lambda: scoped,
                                                           {**options, settings.AREA: False}))
            reported = [correction.Target("area", "living", ("거실",)),
                        correction.Target("name", "remote.tv", ("거실 TV", "TV"), frozenset({"remote"}), area_id="living")]
            self.assertTrue(router._matches_configured_tv(test_hass, "거실 티비", lambda: reported, options))
            self.assertTrue(router._matches_configured_tv(test_hass, "거실 티비", lambda: reported, {}))
            reported.append(correction.Target("name", "remote.other", ("거실 티비",), frozenset({"remote"}), area_id="living"))
            self.assertTrue(router._matches_configured_tv(test_hass, "거실 티비", lambda: reported, options))
            test_hass.data["assist_google_tv"].clear()
            self.assertFalse(router._matches_configured_tv(test_hass, "거실 티비", lambda: snapshot, {}))

    async def test_playback_dispatch_and_ambiguous_target(self):
        original = router._playback_targets
        self.addCleanup(setattr, router, "_playback_targets", original)
        router._playback_targets = AsyncMock(return_value={"entity_id": "remote.tv", "cast_entity_id": "media_player.tv"})
        call = AsyncMock(return_value={"status": "playback_requested"})
        router.async_call_local_tool = call
        request = types.SimpleNamespace(text="유튜브에서 음악 틀어줘")
        self.assertIn("요청", await router.async_google_tv_response(hass, request, list))
        self.assertEqual(call.await_args.args[2:], ("assist_google_tv", "assist_google_tv__youtube_search_play", {"query": "음악", "entity_id": "remote.tv", "cast_entity_id": "media_player.tv"}))
        request.text = "거실 TV에서 유튜브로 음악 틀어줘"
        await router.async_google_tv_response(hass, request, list)
        self.assertEqual(router._playback_targets.await_args.args[3], "거실 TV")
        call.reset_mock()
        router._playback_targets.return_value = ("unavailable", (), None)
        self.assertIn("확인하지 못했어요", await router.async_google_tv_response(hass, request, list))
        call.assert_not_awaited()

    async def test_app_and_input_dispatch(self):
        call = AsyncMock(return_value={"status": "app_stop_requested"})
        router.async_call_local_tool = call
        request = types.SimpleNamespace(text="TV 넷플릭스 앱 종료해줘")
        self.assertIn("요청", await router.async_google_tv_response(hass, request, list))
        self.assertEqual(call.await_args.args[2:], ("assist_google_tv_apps", "assist_google_tv__stop_app", {"app_name": "Netflix"}))
        call.return_value = {"status": "input_selected"}
        request.text = "TV HDMI 2로 바꿔줘"
        self.assertIn("요청", await router.async_google_tv_response(hass, request, list))
        self.assertEqual(call.await_args.args[3:], ("assist_google_tv__select_input", {"input": "HDMI 2"}))

    async def test_followup_keeps_request_and_requires_candidate_confirmation(self):
        original = router._playback_targets
        self.addCleanup(setattr, router, "_playback_targets", original)
        resolver = AsyncMock(side_effect=[
            ("target", ("remote.one", "remote.two"), None),
            ("cast", ("media_player.one",), "remote.one"),
            {"entity_id": "remote.one", "cast_entity_id": "media_player.one"},
        ])
        router._playback_targets = resolver
        call = AsyncMock(return_value={"status": "playback_requested"})
        router.async_call_local_tool = call
        request = types.SimpleNamespace(text="유튜브에서 음악 틀어줘")
        question = await router.async_google_tv_response(hass, request, list)
        self.assertIsInstance(question, router.GoogleTVQuestion)
        self.assertEqual(question.field, "target")
        call.assert_not_awaited()
        request.text = "거실 TV"
        question = await router.async_google_tv_response(hass, request, list, question)
        self.assertEqual(question.field, "cast")
        self.assertEqual(resolver.await_args.kwargs["candidates"], ("remote.one", "remote.two"))
        call.assert_not_awaited()
        request.text = "거실 Cast"
        speech = await router.async_google_tv_response(hass, request, list, question)
        self.assertIn("요청", speech)
        self.assertEqual(resolver.await_args.kwargs["selected_player"], "remote.one")
        self.assertEqual(resolver.await_args.kwargs["cast_label"], "거실 Cast")
        self.assertEqual(call.await_args.args[4], {"query": "음악", "entity_id": "remote.one", "cast_entity_id": "media_player.one"})

    async def test_followup_cancellation_and_new_command(self):
        question = router.GoogleTVQuestion("어느 TV", "assist_google_tv", "tool", {"query": "음악"},
                                          "playback_requested", "target", ("remote.one",))
        request = types.SimpleNamespace(text="취소")
        call = AsyncMock(return_value={"status": "home_navigation_requested"})
        router.async_call_local_tool = call
        self.assertIn("취소", await router.async_google_tv_response(hass, request, list, question))
        call.assert_not_awaited()
        request.text = "TV 홈으로 가줘"
        self.assertIn("요청", await router.async_google_tv_response(hass, request, list, question))
        self.assertEqual(call.await_args.args[3], "assist_google_tv__go_home")

    async def test_target_selection_checks_availability_exposure_and_permission(self):
        modules = {}
        for name in ("homeassistant", "homeassistant.auth", "homeassistant.auth.permissions",
                     "homeassistant.auth.permissions.const", "homeassistant.components",
                     "homeassistant.components.homeassistant", "homeassistant.helpers", "homeassistant.helpers.entity_registry", "custom_components.assist_google_tv",
                     "custom_components.assist_google_tv.const", "custom_components.assist_google_tv.services"):
            modules[name] = types.ModuleType(name)
            modules[name].__path__ = []
        modules["homeassistant.auth.permissions.const"].POLICY_CONTROL = "control"
        exposed = types.SimpleNamespace(async_should_expose=lambda hass, assistant, entity_id: entity_id in hass.exposed)
        modules["homeassistant.components.homeassistant"].exposed_entities = exposed
        constants = modules["custom_components.assist_google_tv.const"]
        constants.PLAYBACK_MODE_APP_LINKS = ("app",)
        constants.PLAYBACK_MODE_CAST_FALLBACK = "fallback"
        constants.CONF_TV_ENTITY_ID = "tv_entity_id"
        constants.DOMAIN = "assist_google_tv"
        services = modules["custom_components.assist_google_tv.services"]
        services.playback_mode = lambda hass: "fallback"
        services.is_app_link_player = lambda hass, entity_id: entity_id.startswith("remote.")
        services.is_cast_player = lambda hass, entity_id: entity_id.startswith("media_player.")
        registry_entries = {"remote.tv": types.SimpleNamespace(device_id="tv1"),
                            "media_player.tv": types.SimpleNamespace(device_id="tv1")}
        registry = types.SimpleNamespace(async_get=lambda entity_id: registry_entries.get(entity_id))
        modules["homeassistant.helpers.entity_registry"].async_get = lambda hass: registry
        states = [types.SimpleNamespace(entity_id="remote.tv", state="on"),
                  types.SimpleNamespace(entity_id="media_player.tv", state="on"),
                  types.SimpleNamespace(entity_id="remote.hidden", state="on")]
        user = types.SimpleNamespace(is_active=True, permissions=types.SimpleNamespace(check_entity=lambda entity_id, policy: entity_id != "remote.hidden"))
        hass = types.SimpleNamespace(states=types.SimpleNamespace(async_all=lambda: states),
                                     exposed={"remote.tv", "media_player.tv", "remote.hidden"},
                                     data={"assist_google_tv": {}},
                                     auth=types.SimpleNamespace(async_get_user=AsyncMock(return_value=user)))
        request = types.SimpleNamespace(context=types.SimpleNamespace(user_id="test"))
        with patch.dict(sys.modules, modules):
            self.assertEqual(await router._playback_targets(hass, request, "assist_google_tv", None, list),
                             {"entity_id": "remote.tv", "cast_entity_id": "media_player.tv"})
            targets = [correction.Target("name", "remote.tv", ("거실 TV",), frozenset({"remote"}))]
            self.assertEqual(await router._playback_targets(hass, request, "assist_google_tv", "거실 TV", lambda: targets),
                             {"entity_id": "remote.tv", "cast_entity_id": "media_player.tv"})
            scoped = [correction.Target("area", "living", ("거실",)),
                      correction.Target("name", "remote.tv", ("TV",), frozenset({"remote"}), area_id="living")]
            opts = {settings.MASTER: True, settings.AREA: True, settings.AREA_THRESHOLD: 70}
            self.assertEqual(await router._playback_targets(hass, request, "assist_google_tv", "거살 TV", lambda: scoped, options=opts),
                             {"entity_id": "remote.tv", "cast_entity_id": "media_player.tv"})
            self.assertEqual((await router._playback_targets(hass, request, "assist_google_tv", "거살 TV", lambda: scoped,
                                                            options={**opts, settings.AREA: False}))[0], "unavailable")
            self.assertEqual((await router._playback_targets(hass, request, "assist_google_tv", "안방 TV", lambda: targets))[0], "unavailable")
            states.append(types.SimpleNamespace(entity_id="remote.bedroom", state="on"))
            hass.exposed.add("remote.bedroom")
            registry_entries["remote.bedroom"] = types.SimpleNamespace(device_id="tv2")
            targets.append(correction.Target("name", "remote.bedroom", ("안방 TV",), frozenset({"remote"})))
            self.assertEqual((await router._playback_targets(hass, request, "assist_google_tv", None, lambda: targets))[0], "target")
            hass.data["assist_google_tv"]["tv_entity_id"] = "remote.tv"
            self.assertEqual(await router._playback_targets(hass, request, "assist_google_tv", None, lambda: targets),
                             {"entity_id": "remote.tv", "cast_entity_id": "media_player.tv"})
            registry_entries["media_player.configured"] = types.SimpleNamespace(device_id="tv1")
            hass.data["assist_google_tv"]["tv_entity_id"] = "media_player.configured"
            self.assertEqual(await router._playback_targets(hass, request, "assist_google_tv", None, lambda: targets),
                             {"entity_id": "remote.tv", "cast_entity_id": "media_player.tv"})
            hass.data["assist_google_tv"].clear()
            self.assertEqual(await router._playback_targets(hass, request, "assist_google_tv", "거실 TV", lambda: targets),
                             {"entity_id": "remote.tv", "cast_entity_id": "media_player.tv"})
            targets[1] = correction.Target("name", "remote.bedroom", ("거실 TV",), frozenset({"remote"}))
            self.assertEqual((await router._playback_targets(hass, request, "assist_google_tv", "거실 TV", lambda: targets))[0], "target")
            states.pop()
            registry_entries["media_player.tv"].device_id = "other"
            self.assertEqual((await router._playback_targets(hass, request, "assist_google_tv", "거실 TV", lambda: targets))[0], "cast")
            targets.append(correction.Target("name", "media_player.tv", ("거실 Cast",), frozenset({"media_player"})))
            self.assertEqual(await router._playback_targets(hass, request, "assist_google_tv", None, lambda: targets,
                                            cast_label="거실 Cast", selected_player="remote.tv", candidates=("media_player.tv",)),
                             {"entity_id": "remote.tv", "cast_entity_id": "media_player.tv"})
            registry_entries["media_player.tv"].device_id = "tv1"
            states[0].state = "unavailable"
            self.assertEqual((await router._playback_targets(hass, request, "assist_google_tv", None, list))[0], "unavailable")
            states[0].state = "on"
            hass.exposed.remove("media_player.tv")
            self.assertEqual((await router._playback_targets(hass, request, "assist_google_tv", None, list))[0], "unavailable")


if __name__ == "__main__":
    unittest.main()
