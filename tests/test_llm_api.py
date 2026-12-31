"""Exercise production tool/policy code with HA doubles; no HA install or devices required.

Related files: llm_api.py, conversation.py. AST loading removes imports only; the
tool classes and selected conversation methods execute their actual source.
This does not replace a Home Assistant integration/runtime compatibility test.
"""

import ast
import asyncio
from contextlib import contextmanager
from dataclasses import dataclass, replace
from enum import StrEnum
from functools import partial
from pathlib import Path
from runpy import run_path
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

import probatio as pr

ROOT = Path(__file__).resolve().parents[1] / "custom_components/korean_assist_agent"


class Code(StrEnum):
    ERROR = "error"
    UNKNOWN = "unknown"
    FAILED_TO_HANDLE = "failed_to_handle"
    NO_INTENT_MATCH = "no_intent_match"


@dataclass
class Request:
    text: str
    context: object = None
    conversation_id: str | None = None
    device_id: str | None = None
    satellite_id: str | None = None
    language: str = "ko"
    agent_id: str = "homeassistant"
    extra_system_prompt: str | None = None


@dataclass
class ToolResult:
    data: dict
    error: bool = False


class API:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)


class Response:
    def __init__(self, language="ko", *, failed=False, successes=(), failures=()):
        self.response_type = Code.ERROR if failed else "action_done"
        self.error_code = Code.NO_INTENT_MATCH if failed else None
        self.success_results = list(successes)
        self.failed_results = list(failures)
        self.speech = {"plain": {"speech": "처리 결과", "extra_data": {"private": "trace"}}}

    def as_dict(self):
        return {"response_type": self.response_type, "data": {}}

    def async_set_results(self, successes, failures):
        self.success_results, self.failed_results = successes, failures

    def async_set_speech(self, speech, *, extra_data=None):
        self.speech = {"plain": {"speech": speech}}
        if extra_data is not None:
            self.speech["plain"]["extra_data"] = extra_data

    def async_set_error(self, code, speech):
        self.response_type, self.error_code = Code.ERROR, code
        self.async_set_speech(speech)


def result(response=None, conversation_id="local", continue_conversation=False):
    return NS(response=response or Response(), conversation_id=conversation_id,
              continue_conversation=continue_conversation)


def load_tool():
    tree = ast.parse((ROOT / "llm_api.py").read_text(encoding="utf-8"))
    tree.body = [node for node in tree.body if not isinstance(node, (ast.Import, ast.ImportFrom))]
    namespace = {
        "pr": pr, "Context": object, "HomeAssistantError": RuntimeError,
        "conversation": NS(ConversationInput=Request),
        "intent": NS(IntentResponseType=Code),
        "llm": NS(API=API, Tool=object, APIInstance=lambda **kw: NS(**kw), ToolResult=ToolResult),
    }
    # Use production option keys while keeping HA imports out of isolated tests.
    # Related files: settings.py, llm_api.py.
    namespace.update({key: value for key, value in run_path(str(ROOT / "settings.py")).items() if key.isupper()})
    exec(compile(tree, str(ROOT / "llm_api.py"), "exec"), namespace)
    return NS(**namespace)


def load_agent():
    tree = ast.parse((ROOT / "conversation.py").read_text(encoding="utf-8"))
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "KoreanAssistAgent")
    methods = {"_async_handle_message", "async_process_local", "_async_process_message",
               "_async_power_commands", "_async_delegate", "_async_check_correction",
               "_async_preview_normalized_request", "_summary_debug", "_add_correction_debug",
               "_correction_targets", "_async_try_name_correction", "_async_preview_area"}
    cls.bases, cls.decorator_list = [], []
    cls.body = [node for node in cls.body if isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef)) and node.name in methods]
    module = ast.Module(body=[ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0), cls], type_ignores=[])
    namespace = {
        "replace": replace, "partial": partial, "monotonic": lambda: 0, "callback": lambda function: function,
        "AssistantContent": type("AssistantContent", (), {}), "DefaultAgent": type("DefaultAgent", (), {}),
        "intent": NS(IntentResponseType=Code, IntentResponse=Response, IntentResponseErrorCode=Code),
        "conversation": NS(ConversationResult=result, HOME_ASSISTANT_AGENT="homeassistant",
                           async_converse=AsyncMock(), async_get_agent=Mock(return_value=None)),
        "async_fallback_agents": Mock(return_value={"conversation.llm": "LLM"}),
        "async_conversation_trace_append": Mock(), "ConversationTraceEventType": NS(AGENT_DETAIL="detail"),
        "SWITCH_DEFAULTS": {"MASTER": False, "NAME": False}, "is_weather_query": lambda _: True,
        "weather_priority_selected": lambda _: True, "re": __import__("re"),
        "_power_commands": lambda *_: [],
    }
    # Execute real request timing and cache scopes in the isolated harness. Related file: performance.py.
    namespace.update({key: value for key, value in run_path(str(ROOT / "performance.py")).items()
                      if key in {"request_timing", "preview_scope", "timed", "clear_previews", "recognize_preview"}})
    for key in ("LOCAL_TOOL_PROVIDERS", "DEBUG", "LLM_FIRST", "MASTER", "NAME", "FALLBACK_AGENT",
                "ALARM_PROVIDER", "SCHEDULED_CONTROL_PROVIDER", "CLIMATE_PROVIDER", "HISTORY_PROVIDER",
                "GOOGLE_TV_PROVIDER", "_TARGET_RETRY_MARKER"):
        namespace[key] = key
    for key in ("async_weather_response", "async_alarm_response", "async_scheduled_control_response",
                "async_climate_response", "async_history_response", "async_google_tv_response", "async_radio_response"):
        namespace[key] = AsyncMock(return_value=None)
    for key in ("AlarmQuestion", "ScheduleQuestion", "RadioQuestion", "GoogleTVQuestion", "HistoryQuestion", "WeatherQuestion"):
        namespace[key] = type(key, (), {})
    exec(compile(ast.fix_missing_locations(module), str(ROOT / "conversation.py"), "exec"), namespace)
    agent = namespace["KoreanAssistAgent"]()
    agent.hass = object()
    agent.entry = NS(entry_id="entry", options={"MASTER": False, "NAME": False,
                       "FALLBACK_AGENT": "conversation.llm", "LLM_FIRST": True})
    agent._correction_targets = Mock(return_value=[])
    agent._add_correction_debug = Mock(wraps=agent._add_correction_debug)
    return agent, namespace


class ToolTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.module = load_tool()
        self.agent = NS(entity_id="conversation.korean", entry=NS(options={}),
                        async_process_local=AsyncMock(return_value=result()))
        self.tool = self.module.KoreanAssistCommand(self.agent)
        self.context = NS(context=object(), device_id="device", language="en")

    async def call(self, command="거실 등 켜 줘"):
        return await self.tool.async_call(object(), NS(tool_args={"command": command}), self.context)

    async def test_compact_api_and_instances(self):
        one = self.module.KoreanAssistAPI(object(), NS(entry_id="one", title="One"), self.agent)
        two = self.module.KoreanAssistAPI(object(), NS(entry_id="two", title="Two"), object())
        self.assertNotEqual(one.id, two.id)
        instance = await one.async_get_api_instance(self.context)
        self.assertEqual([tool.name for tool in instance.tools], ["korean_assist_command"])
        self.assertNotIn("light.", instance.api_prompt)
        self.assertNotIn("거실", instance.api_prompt)
        self.assertIs(instance.tools[0].agent, self.agent)

    # Advertise only opted-in families, without leaking provider or entity names.
    # Related files: llm_api.py, settings.py.
    async def test_selected_tool_summaries_are_compact_and_deduplicated(self):
        self.agent.entry.options[self.module.LOCAL_TOOL_PROVIDERS] = [
            self.module.ALARM_PROVIDER, self.module.ALARM_PROVIDER,
            "assist_weather_private_city_one", "assist_weather_private_city_two",
            "naver_weather_private_location", "korea_radio_hacs_private_one",
            "korea_radio_hacs_private_two", "unknown_private_provider", None, {},
        ]
        api = self.module.KoreanAssistAPI(object(), NS(entry_id="one", title="One"), self.agent)
        instance = await api.async_get_api_instance(self.context)
        summary = instance.api_prompt.removeprefix(self.module.API_PROMPT)
        for name in ("Assist Alarm:", "Assist Weather:", "Naver Weather:", "Korea Radio:"):
            self.assertEqual(summary.count(name), 1)
        for name in ("Assist Climate:", "Assist History:", "Assist Google TV:", "Assist Scheduled Control:"):
            self.assertNotIn(name, summary)
        self.assertNotIn("private", summary)
        self.assertLess(len(summary), 400)
        self.assertEqual(len(instance.tools), 1)

    async def test_all_supported_selections_and_settings_refresh(self):
        api = self.module.KoreanAssistAPI(object(), NS(entry_id="one", title="One"), self.agent)
        for provider, label in (
            (self.module.ALARM_PROVIDER, "Assist Alarm:"),
            (self.module.CLIMATE_PROVIDER, "Assist Climate:"),
            (self.module.SCHEDULED_CONTROL_PROVIDER, "Assist Scheduled Control:"),
            (self.module.HISTORY_PROVIDER, "Assist History:"),
            (self.module.GOOGLE_TV_PROVIDER, "Assist Google TV:"),
            ("assist_weather_one", "Assist Weather:"),
            ("naver_weather_one", "Naver Weather:"),
            ("korea_radio_hacs_one", "Korea Radio:"),
        ):
            with self.subTest(provider=provider):
                self.agent.entry.options = {self.module.LOCAL_TOOL_PROVIDERS: [provider]}
                instance = await api.async_get_api_instance(self.context)
                self.assertIn(label, instance.api_prompt)
                self.assertEqual(instance.api_prompt.count("Selected local tools"), 1)
        for selection in ([], (), None, "assist_alarms", {}, ["unknown", None]):
            self.agent.entry.options = {self.module.LOCAL_TOOL_PROVIDERS: selection}
            instance = await api.async_get_api_instance(self.context)
            self.assertEqual(instance.api_prompt, self.module.API_PROMPT)

    async def test_context_and_sanitized_result(self):
        outcome = await self.call("  거실 등 켜 줘  ")
        request = self.agent.async_process_local.await_args.args[0]
        self.assertEqual(request.text, "거실 등 켜 줘")
        self.assertIs(request.context, self.context.context)
        self.assertEqual(request.device_id, "device")
        self.assertEqual(request.language, "ko")
        self.assertIsNone(request.conversation_id)
        self.assertEqual(outcome.data["status"], "success")
        self.assertNotIn("extra_data", str(outcome.data))

    async def test_schema_and_empty_commands(self):
        for args in ({}, {"command": 123}, {"command": "x" * 2001}, {"command": "켜", "allow_llm": True}):
            with self.subTest(args=str(args)[:50]), self.assertRaises(Exception):
                self.tool.parameters(args)
        outcome = await self.call("  ")
        self.assertTrue(outcome.error)
        self.agent.async_process_local.assert_not_awaited()

    async def test_outcome_types(self):
        cases = [
            (Response(failed=True), False, "error", True),
            (Response(), True, "needs_clarification", False),
            (Response(successes=["light.private"], failures=["switch.private"]), False, "partial_success", False),
        ]
        for response, followup, status, error in cases:
            self.agent.async_process_local.return_value = result(response, continue_conversation=followup)
            outcome = await self.call()
            self.assertEqual(outcome.data["status"], status)
            self.assertEqual(outcome.error, error)
            self.assertNotIn("light.private", str(outcome.data))

    async def test_unknown_execution_does_not_retry_or_expose_exception(self):
        self.agent.async_process_local.side_effect = TimeoutError("private internal detail")
        outcome = await self.call()
        self.assertEqual(outcome.data["error_code"], "execution_unknown")
        self.assertNotIn("private", str(outcome.data))
        self.agent.async_process_local.assert_awaited_once()


class PolicyTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.agent, self.ns = load_agent()
        self.request = Request("처리 불가 명령")
        self.log = NS(conversation_id="local", content=[], turn_start=0)

    # Exercise both production correction passes with the same failed candidate.
    # Related files: conversation.py, performance.py.
    async def test_correction_passes_share_previews_only_until_execution(self):
        self.ns.update({"AREA": "AREA", "SPACING": "SPACING",
                        "timer_request_correction": lambda *args, **kwargs: None,
                        "request_ending_candidates": lambda text: [("후보 문장", None)],
                        "_slot_values": lambda recognition: {}})
        self.ns["SWITCH_DEFAULTS"].update({"AREA": True, "SPACING": True})
        self.agent.entry.options.update({"MASTER": True, "NAME": True, "AREA": True, "SPACING": True})
        local = self.ns["DefaultAgent"]()
        local.async_debug_recognize = AsyncMock(return_value={})
        self.ns["conversation"].async_get_agent.return_value = local
        self.ns["conversation"].async_converse.return_value = result()
        self.agent._exact_split_name_targets = Mock(return_value=set())
        self.agent._target_ending_candidates = lambda text: [("후보 문장", None)]
        self.agent._async_preview_named_state = AsyncMock(return_value=None)
        for count in (2, 4):
            await self.agent._async_delegate(self.request, self.log, allow_llm=False)
            self.assertEqual(local.async_debug_recognize.await_count, count)
        self.assertEqual(self.ns["conversation"].async_converse.await_count, 2)

    async def test_local_miss_never_calls_llm_even_when_weather_preferred(self):
        send = self.ns["conversation"].async_converse
        send.return_value = result(Response(failed=True))
        await self.agent._async_delegate(self.request, self.log, prefer_weather=True, allow_llm=False)
        self.assertEqual(send.await_count, 1)
        self.assertIsNone(send.await_args.kwargs["agent_id"])
        self.ns["async_fallback_agents"].assert_not_called()

    async def test_normal_fallback_still_works(self):
        send = self.ns["conversation"].async_converse
        send.side_effect = [result(Response(failed=True)), result()]
        await self.agent._async_delegate(self.request, self.log)
        self.assertEqual(send.await_count, 2)
        self.assertEqual(send.await_args.kwargs["agent_id"], "conversation.llm")

    async def test_weather_priority_disabled_for_tool_routing(self):
        self.ns["async_weather_response"].return_value = None
        self.agent._async_delegate = AsyncMock(return_value=result())
        await self.agent._async_process_message(self.request, self.log, allow_llm=False)
        self.ns["async_weather_response"].assert_awaited_once()
        self.assertFalse(self.agent._async_delegate.await_args.kwargs["allow_llm"])
        self.assertFalse(self.agent._async_delegate.await_args.args[3])

    async def test_compound_clauses_keep_local_policy(self):
        self.agent._async_delegate = AsyncMock(return_value=result())
        await self.agent._async_power_commands(self.request, self.log, ["거실 등 켜", "서재 등 꺼"], allow_llm=False)
        self.assertEqual(self.agent._async_delegate.await_count, 2)
        self.assertTrue(all(not call.kwargs["allow_llm"] for call in self.agent._async_delegate.await_args_list))

    async def test_concurrent_requests_have_independent_policy(self):
        seen = []

        async def send(*args, **kwargs):
            await asyncio.sleep(0)
            seen.append((kwargs["text"], kwargs["agent_id"]))
            return result(Response(failed=kwargs["agent_id"] is None))

        self.ns["conversation"].async_converse.side_effect = send
        await asyncio.gather(
            self.agent._async_delegate(replace(self.request, text="tool"), self.log, allow_llm=False),
            self.agent._async_delegate(replace(self.request, text="normal"), self.log),
        )
        self.assertNotIn(("tool", "conversation.llm"), seen)
        self.assertIn(("normal", "conversation.llm"), seen)

    async def test_tool_session_is_fresh_and_local_only(self):
        sessions = []

        @contextmanager
        def session(hass, conversation_id, *, context):
            sessions.append(conversation_id)
            yield NS(conversation_id="fresh")

        @contextmanager
        def chat_log(*args):
            yield self.log

        self.ns["async_get_chat_session"] = session
        self.ns["async_get_chat_log"] = chat_log
        self.agent._async_process_message = AsyncMock(return_value=result())
        await self.agent.async_process_local(self.request)
        self.assertEqual(sessions, [None])
        self.assertFalse(self.agent._async_process_message.await_args.kwargs["allow_llm"])

    async def test_registration_is_bound_to_entry_unload(self):
        tree = ast.parse((ROOT / "conversation.py").read_text(encoding="utf-8"))
        setup = next(node for node in tree.body if isinstance(node, ast.AsyncFunctionDef) and node.name == "async_setup_entry")
        apis = {}

        def register(hass, api):
            if api.id in apis:
                raise RuntimeError("duplicate API")
            apis[api.id] = api
            return lambda: apis.pop(api.id)

        tool = load_tool()
        namespace = {
            "KoreanAssistAgent": lambda entry: self.agent,
            "KoreanAssistAPI": tool.KoreanAssistAPI,
            "llm": NS(async_register_api=register),
        }
        module = ast.Module(body=[ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0), setup], type_ignores=[])
        exec(compile(ast.fix_missing_locations(module), "setup", "exec"), namespace)
        entry = NS(entry_id="entry", title="Agent", async_on_unload=Mock())
        add = Mock()
        await namespace["async_setup_entry"](self.agent.hass, entry, add)
        add.assert_called_once_with([self.agent])
        self.assertEqual(list(apis), ["korean_assist_agent_entry"])
        entry.async_on_unload.call_args.args[0]()
        self.assertEqual(apis, {})
        await namespace["async_setup_entry"](self.agent.hass, entry, add)
        self.assertEqual(len(apis), 1)


# Verify aggregate metadata through the real LLM adapter, including non-entity failures.
# Related files: conversation.py, llm_api.py.
class CompoundOutcomeTests(IsolatedAsyncioTestCase):
    async def execute(self, children, *, debug=False):
        agent, namespace = load_agent()
        agent.entry.options[namespace["DEBUG"]] = debug
        send = AsyncMock(side_effect=children)
        agent._async_delegate = send
        request = Request("private compound text")
        outcome = await agent._async_power_commands(
            request, NS(conversation_id="test"), ["private command"] * len(children), allow_llm=False)
        self.assertEqual(send.await_count, len(children))
        metadata = outcome.response.speech["plain"]["extra_data"]["korean_assist_agent"]
        self.assertEqual(sum(metadata["command_counts"].values()), len(children))
        self.assertEqual([entry["index"] for entry in metadata["command_results"]], list(range(1, len(children) + 1)))
        tool = load_tool().KoreanAssistCommand(NS(entity_id="test", async_process_local=AsyncMock(return_value=outcome)))
        tool_result = await tool.async_call(object(), NS(tool_args={"command": "test"}), NS(context=object(), device_id=None))
        self.assertNotIn("light.private", str(tool_result.data))
        self.assertNotIn("private exception", str(tool_result.data))
        return outcome, metadata, tool_result

    async def test_success_and_recognition_failure_are_partial(self):
        for debug in (False, True):
            with self.subTest(debug=debug):
                _, metadata, tool = await self.execute([
                    result(Response(successes=["light.private"])), result(Response(failed=True)),
                ], debug=debug)
                self.assertEqual(tool.data["status"], "partial_success")
                self.assertFalse(tool.error)
                self.assertEqual(tool.data["success_count"], 1)
                self.assertEqual(tool.data["failed_count"], 0)
                self.assertEqual(tool.data["command_counts"]["failed"], 1)
                self.assertEqual(metadata["command_results"][1]["status"], "failed")

    async def test_unknown_execution_prevents_automatic_retry(self):
        handled_error = Response(failed=True)
        handled_error.error_code = Code.UNKNOWN
        for children in (
            [result(Response(successes=["light.private"])), TimeoutError("private exception")],
            [RuntimeError("private exception"), result()],
            [RuntimeError("private exception"), TimeoutError("private exception")],
            [result(), result(handled_error)],
        ):
            with self.subTest(children=len(children)):
                outcome, _, tool = await self.execute(children)
                self.assertEqual(tool.data["status"], "execution_unknown")
                self.assertEqual(tool.data["error_code"], "execution_unknown")
                self.assertFalse(tool.data["retry_allowed"])
                self.assertTrue(tool.error)
                self.assertIn("자동으로 다시 실행하지 마세요", outcome.response.speech["plain"]["speech"])

    async def test_all_failed_commands_have_counts_without_entities(self):
        outcome, _, tool = await self.execute([result(Response(failed=True)), result(Response(failed=True))])
        self.assertEqual(outcome.response.response_type, Code.ERROR)
        self.assertEqual(tool.data["status"], "error")
        self.assertTrue(tool.error)
        self.assertEqual(tool.data["command_counts"]["failed"], 2)
        self.assertEqual(tool.data["failed_count"], 0)

    async def test_entity_partial_success_and_successful_queries(self):
        for partial in (Response(successes=["light.private"], failures=["switch.private"]),
                        Response(failed=True, successes=["light.private"])):
            with self.subTest(error_response=partial.response_type):
                _, _, tool = await self.execute([result(partial), result()])
                self.assertEqual(tool.data["status"], "partial_success")
                self.assertEqual(tool.data["command_counts"]["partial_success"], 1)
                self.assertEqual(tool.data["command_counts"]["success"], 1)
                self.assertFalse(tool.error)
        _, _, tool = await self.execute([result(), result()])
        self.assertEqual(tool.data["status"], "success")
        self.assertEqual(tool.data["success_count"], 0)
        self.assertEqual(tool.data["command_counts"]["success"], 2)

    async def test_clarification_is_not_counted_as_completion(self):
        question = result(continue_conversation=True)
        _, _, tool = await self.execute([question, question])
        self.assertEqual(tool.data["status"], "needs_clarification")
        self.assertEqual(tool.data["command_counts"]["success"], 0)
        self.assertEqual(tool.data["command_counts"]["needs_clarification"], 2)
        self.assertFalse(tool.error)
        self.assertNotIn("error_code", tool.data)
        _, _, tool = await self.execute([result(), question])
        self.assertEqual(tool.data["status"], "partial_success")
        self.assertEqual(tool.data["command_counts"]["needs_clarification"], 1)
        _, _, tool = await self.execute([result(Response(failed=True)), question])
        self.assertEqual(tool.data["status"], "error")
        self.assertTrue(tool.error)

    # Run real collection and candidate methods under the production request timer.
    # Related files: conversation.py, correction.py, performance.py.
    async def test_production_collection_and_candidate_stages(self):
        agent, namespace = load_agent()
        correction = run_path(str(ROOT / "correction.py"))
        namespace.update({key: correction[key] for key in ("Target", "name_slot_candidate", "area_candidate")})
        namespace.update({
            "entity_registry": NS(async_get=lambda hass: object()),
            "device_registry": NS(async_get=lambda hass: object()),
            "area_registry": NS(async_get=lambda hass: NS(async_list_areas=lambda: [])),
            "_slot_values": lambda preview: {},
        })
        agent.hass = NS(states=NS(async_all=lambda: []))
        agent._scoped_targets = Mock(return_value=[])

        @namespace["request_timing"]
        async def run():
            self.assertEqual(type(agent)._correction_targets(agent), [])
            result = await agent._async_try_name_correction(Request("private text"), None, {}, "private", [], 75)
            self.assertIsNone(result[0].candidate)
            result = await agent._async_preview_area(Request("private text"), None,
                {"unmatched_slots": {"area": "private"}, "intent": {"name": "HassTurnOn"}}, [], 75)
            self.assertFalse(result.get("verified_area", False))
        logger = namespace["request_timing"].__globals__["_LOGGER"]
        with patch.object(logger, "info") as log:
            await run()
        for stage in ("target_collection", "name_candidates", "area_candidates"):
            self.assertEqual(log.call_args.args[2][stage]["count"], 1)
        self.assertNotIn("private", str(log.call_args))


if __name__ == "__main__":
    import unittest
    unittest.main()
