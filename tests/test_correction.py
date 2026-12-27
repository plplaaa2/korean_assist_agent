"""Regressions for local correction without running Home Assistant actions."""

from dataclasses import dataclass
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, Mock, patch

from homeassistant.components.conversation.default_agent import DefaultAgent
from homeassistant.helpers import intent

from custom_components.korean_assist_agent import conversation as agent_module
from custom_components.korean_assist_agent.conversation import KoreanAssistAgent
from custom_components.korean_assist_agent.correction import (
    Target,
    compound_area_name_input,
    named_state_query,
    normalize_query_ending,
    normalize_timer_duration,
    parse_korean_integer,
    request_ending_candidates,
    timer_request_correction,
)
from custom_components.korean_assist_agent.settings import AREA, DEBUG, FALLBACK_AGENT, MASTER, NAME, NAME_THRESHOLD, SPACING


def recognition(name, slots, *, unmatched=None, targets=None):
    return {
        "match": not unmatched,
        "intent": {"name": name},
        "slots": slots,
        "details": {key: {"value": value, "text": value} for key, value in slots.items()},
        "targets": {key: {"matched": value} for key, value in (targets or {}).items()},
        "unmatched_slots": unmatched or {},
    }


@dataclass
class _ConversationInput:
    text: str
    language: str = "ko"
    context: object = None
    device_id: str | None = None
    satellite_id: str | None = None
    extra_system_prompt: str | None = None
    agent_id: str = "homeassistant"
    conversation_id: str | None = None


# Verify the local-only policy against HA response types when HA is installed.
# Related files: conversation.py, llm_api.py, test_llm_api.py.
class LocalOnlyPolicyTests(IsolatedAsyncioTestCase):
    async def test_tool_failure_cannot_fallback_even_with_weather_priority(self):
        entry = SimpleNamespace(entry_id="test", options={
            MASTER: False, NAME: False, FALLBACK_AGENT: "conversation.llm",
        })
        agent = KoreanAssistAgent(entry)
        agent.hass = Mock()
        response = intent.IntentResponse(language="ko")
        response.async_set_error(intent.IntentResponseErrorCode.NO_INTENT_MATCH, "처리할 수 없어요.")
        outcome = agent_module.conversation.ConversationResult(response, "tool-test")
        with (
            patch.object(agent_module.conversation, "async_converse", AsyncMock(return_value=outcome)) as send,
            patch.object(agent_module, "async_fallback_agents") as fallback,
        ):
            result = await agent._async_delegate(
                _ConversationInput("미지원 명령"), SimpleNamespace(conversation_id="tool-test"),
                prefer_weather=True, allow_llm=False,
            )
        self.assertIs(result, outcome)
        send.assert_awaited_once()
        self.assertIsNone(send.await_args.kwargs["agent_id"])
        fallback.assert_not_called()


class SpacingTests(TestCase):
    # Keep all-target recovery constrained to failed position guesses and unchanged scope.
    # Related file: conversation.py.
    def test_failed_all_action_preserves_intent_and_scope(self):
        slots = {"area": "거실", "device_class": "blind", "domain": "cover"}
        original = recognition("HassSetPosition", slots, unmatched={"position": "다 "})
        candidate = recognition("HassTurnOff", slots, targets={"cover.left": True, "cover.right": True})
        candidate["sentence_template"] = "{area} {device_class} (다|모두|전부) 닫아"
        check = agent_module._preserves_failed_all_action
        self.assertTrue(check(original, candidate, ("HassTurnOff",)))

        for changed_original, changed_candidate, expected in (
            ({**original, "match": True}, candidate, ("HassTurnOff",)),
            ({**original, "unmatched_slots": {"position": "30%"}}, candidate, ("HassTurnOff",)),
            ({**original, "unmatched_slots": {"name": "다"}}, candidate, ("HassTurnOff",)),
            (original, {**candidate, "intent": {"name": "HassTurnOn"}}, ("HassTurnOff",)),
            (original, {**candidate, "details": {**candidate["details"], "area": {"value": "주방"}}}, ("HassTurnOff",)),
            (original, {**candidate, "targets": {}}, ("HassTurnOff",)),
            (original, {**candidate, "targets": {"cover.left": {"matched": False}}}, ("HassTurnOff",)),
            (original, {**candidate, "sentence_template": "{area} {device_class} 닫아"}, ("HassTurnOff",)),
            (original, candidate, None),
        ):
            with self.subTest(original=changed_original, candidate=changed_candidate, expected=expected):
                self.assertFalse(check(changed_original, changed_candidate, expected))

        light_slots = {"area": "거실", "domain": "light"}
        light_original = recognition("HassSetPosition", light_slots, unmatched={"position": "다"})
        light_candidate = recognition("HassTurnOff", light_slots, targets={"light.one": True})
        light_candidate["sentence_template"] = "{area} 조명 (다|모두|전부) 꺼"
        self.assertTrue(check(light_original, light_candidate, ("HassTurnOff",)))

    def test_request_candidates_follow_official_form_for_each_action(self):
        for original, expected in (
            ("커튼 내려줘", ["커튼 내려"]),
            ("TV 멈춰 줘", ["TV 멈춰", "TV 멈춰줘"]),
            ("거실 온도 22도로 올려 주세요", ["거실 온도 22도로 올려", "거실 온도 22도로 올려줘"]),
            ("리스트에 사과 추가해 주세요", ["리스트에 사과 추가해줘"]),
            ("무드등 켜 줘", ["무드등 켜줘"]),
            ("TV 멈춰 있는 상태", []),
        ):
            with self.subTest(original=original):
                self.assertEqual([text for text, _ in request_ending_candidates(original)], expected)

    def test_composes_korean_integer_units(self):
        for text, expected in (
            ("다섯", 5), ("스무", 20), ("스물 다섯", 25), ("아흔아홉", 99),
            ("십오", 15), ("백이십삼", 123), ("이천육", 2006), ("이만삼천사백오십육", 23456),
            ("일억이만삼", 100020003), ("십십", None), ("오 점 오", None), ("스무하나", None), ("1 2", None),
        ):
            with self.subTest(text=text):
                self.assertEqual(parse_korean_integer(text), expected)

    def test_normalizes_only_duration_groups_beside_timer(self):
        for text, expected in (
            ("타이머 오 분 설정", ("타이머 5분 설정", {}, {"minutes": 5})),
            ("한 시간 이십 분 타이머 설정", ("1시간 20분 타이머 설정", {"hours": 1, "minutes": 20}, {})),
            ("다섯 분 타이머에서 십오 초 늘려줘", ("5분 타이머에서 15초 늘려줘", {"minutes": 5}, {"seconds": 15})),
            ("오번 주방 타이머 스물 다섯 분 줄여줘", ("오번 주방 타이머 25분 줄여줘", {}, {"minutes": 25})),
            ("오후 다섯 시", None),
            ("타이머 5분 설정", None),
            ("타이머 오 분 십 분 설정", None),
            ("오 분 뒤에 조명 켜줘", None),
            ("타이머 마이너스 오 분 설정", None),
            ("마이너스 오 분 타이머 설정", None),
            ("영 점 오 분 타이머 설정", None),
            ("이름이 오 분 타이머 설정", None),
        ):
            with self.subTest(text=text):
                self.assertEqual(normalize_timer_duration(text), expected)

    def test_query_endings_preserve_scope_and_question_type(self):
        for original, expected in (
            ("어떤 커튼이 닫혀있니?", "어떤 커튼이 닫혀있어?"),
            ("커튼이 몇 개 열려 있나요?", "커튼이 몇 개 열려 있어?"),
            ("커튼 상태 아니?", "커튼 상태 알아?"),
            ("커튼 상태 알어?", "커튼 상태 알아?"),
            ("거실 조명 상태 어떤가요?", "거실 조명 상태 어때?"),
            ("센서 값 몇이니?", "센서 값 몇이야?"),
            ("거실 온도 몇도니?", "거실 온도 몇 도야?"),
            ("지금 몇시야?", "지금 몇 시야?"),
            ("오늘 며칠인가요?", "오늘 며칠이야?"),
            ("거실 온도 얼마니?", "거실 온도 얼마야?"),
            ("5분 타이머 얼마나 남았나요?", "5분 타이머 얼마 남았어?"),
            ("아니?", "아니?"),
            ("얼마나 많은 커튼이 열려 있어?", "얼마나 많은 커튼이 열려 있어?"),
        ):
            with self.subTest(original=original):
                self.assertEqual(normalize_query_ending(original), expected)

    def test_timer_end_alias_requires_an_explicit_timer_cancel_request(self):
        for text in ("타이머 종료?", "타이머 오 분 뒤 조명 종료", "오디오 종료", "타이머 종료 타이머 종료"):
            with self.subTest(text=text):
                self.assertIsNone(timer_request_correction(text, correct_action=True))

    def test_named_state_query_parses_predicates_and_excludes_explicit_scope(self):
        for text, expected in (
            ("터재 창문 열려 있어?", ("터재 창문", {"open", "on", "unlocked"})),
            ("터재 창문 닫혀있니", ("터재 창문", {"closed", "off"})),
            ("서지 등 상태가 켜져 있어", ("서지 등", {"on"})),
            ("서지 등 상태 어때", ("서지 등", set())),
            ("현간문 잠겨 있어", ("현간문", {"locked", "off"})),
            ("거실 동작 센서 감지됐어", ("거실 동작 센서", {"on"})),
            ("서지에 있는 조명 켜져 있어", None),
            ("모든 서재 조명 꺼져 있어", None),
            ("2층 창문 열려 있어", None),
            ("서지 등 켜줘", None),
        ):
            with self.subTest(text=text):
                self.assertEqual(named_state_query(text), expected)



class CorrectionTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.agent = KoreanAssistAgent(SimpleNamespace(entry_id="test", options={MASTER: True, DEBUG: True}))
        # Run local sentence recognition in the test process. Related file: weather.py.
        self.agent.hass = SimpleNamespace(async_add_executor_job=AsyncMock(side_effect=lambda fn, *args: fn(*args)))
        self.local = Mock(spec=DefaultAgent)
        self.areas = [
            SimpleNamespace(id="living_room", name="거실", aliases=["거실방"], floor_id="first"),
            SimpleNamespace(id="upstairs", name="다락", aliases=[], floor_id="second"),
        ]
        self.targets = [
            Target("area", area.id, (area.name, *area.aliases), frozenset({"light", "media_player"}),
                   area_id=area.id, floor_id=area.floor_id)
            for area in self.areas
        ] + [
            Target("name", "light.lamp", ("장스탠드",), frozenset({"light"}), area_id="living_room", floor_id="first"),
            Target("name", "light.same_name", ("장스탠드",), frozenset({"light"}), area_id="upstairs", floor_id="second"),
            Target("name", "light.ceiling", ("천장등",), frozenset({"light"}), area_id="living_room", floor_id="first"),
            Target("name", "media_player.speaker", ("스피커",), frozenset({"media_player"}), area_id="living_room", floor_id="first"),
            Target("name", "vacuum.robot", ("청소로봇",), frozenset({"vacuum"}), area_id="upstairs", floor_id="second"),
        ]
        floors = [
            SimpleNamespace(floor_id="first", name="1층", aliases=["일층"]),
            SimpleNamespace(floor_id="second", name="2층", aliases=[]),
        ]
        self.enterContext(patch.object(agent_module.area_registry, "async_get",
                                       return_value=SimpleNamespace(async_list_areas=lambda: self.areas)))
        self.enterContext(patch.object(agent_module.floor_registry, "async_get",
                                       return_value=SimpleNamespace(async_list_floors=lambda: floors)))
        self.enterContext(patch.object(self.agent, "_correction_targets", return_value=self.targets))
        self.enterContext(patch.object(agent_module, "async_conversation_trace_append"))

    # Verify independent area corrections and ordered dispatch. Related files: conversation.py, correction.py.
    async def test_power_commands_correct_each_area(self):
        self.agent.entry.options[agent_module.AREA_THRESHOLD] = 65
        self.areas.append(SimpleNamespace(id="study", name="서재", aliases=[], floor_id=None))
        self.targets.extend([
            Target("area", "study", ("서재",), frozenset({"light"}), area_id="study"),
            Target("name", "light.study", ("책상등",), frozenset({"light"}), area_id="study"),
        ])
        previews = {}
        results = []
        for typo, area, action, name, entity in (
            ("거실ㄹ", "거실", "꺼", "HassTurnOff", "light.lamp"),
            ("소재", "서재", "켜", "HassTurnOn", "light.study"),
        ):
            slots = {"domain": "light"}
            previews[f"{typo} 등 {action} 줘"] = recognition(name, slots, unmatched={"floor": typo + " "})
            previews[f"{typo} 등 {action}줘"] = recognition(name, slots, unmatched={"area": typo})
            previews[f"{area} 등 {action}줘"] = recognition(name, {**slots, "area": area}, targets={entity: True})
            response = intent.IntentResponse(language="ko")
            response.async_set_speech(area)
            results.append(SimpleNamespace(response=response, continue_conversation=False))
        self.local.async_debug_recognize = AsyncMock(side_effect=lambda msg: previews.get(msg.text))
        with (
            patch.object(agent_module.floor_registry, "async_get") as registry,
            patch.object(agent_module.conversation, "async_get_agent", return_value=self.local),
            patch.object(agent_module.conversation, "async_converse", AsyncMock(side_effect=results)) as send,
        ):
            registry.return_value.async_list_floors.return_value = []
            outcome = await self.agent._async_handle_message(
                _ConversationInput("거실ㄹ 등 끄고 소재 등 켜 줘"), SimpleNamespace(conversation_id="test"),
            )
        self.assertEqual([call.kwargs["text"] for call in send.await_args_list], ["거실 등 꺼줘", "서재 등 켜줘"])
        self.assertEqual(outcome.response.speech["plain"]["speech"], "1번, 거실 2번, 서재")

    # Shared-action clauses must reach the same independent correction path.
    # Related files: conversation.py, correction.py.
    async def test_shared_power_commands_correct_each_area(self):
        self.agent.entry.options[agent_module.AREA_THRESHOLD] = 65
        previews = {
            "거실ㄹ 등 켜 줘": recognition("HassTurnOn", {"domain": "light"}, unmatched={"area": "거실ㄹ"}),
            "거실ㄹ 등 켜줘": recognition("HassTurnOn", {"domain": "light"}, unmatched={"area": "거실ㄹ"}),
            "거실 등 켜줘": recognition("HassTurnOn", {"domain": "light", "area": "거실"}, targets={"light.lamp": True}),
            "다락ㄱ 등 켜 줘": recognition("HassTurnOn", {"domain": "light"}, unmatched={"area": "다락ㄱ"}),
            "다락ㄱ 등 켜줘": recognition("HassTurnOn", {"domain": "light"}, unmatched={"area": "다락ㄱ"}),
            "다락 등 켜줘": recognition("HassTurnOn", {"domain": "light", "area": "다락"}, targets={"light.same_name": True}),
        }
        self.local.async_debug_recognize = AsyncMock(side_effect=lambda msg: previews.get(msg.text))
        response = intent.IntentResponse(language="ko")
        response.async_set_speech("완료")
        with (
            patch.object(agent_module.conversation, "async_get_agent", return_value=self.local),
            patch.object(agent_module.conversation, "async_converse", AsyncMock(
                return_value=SimpleNamespace(response=response, continue_conversation=False),
            )) as send,
        ):
            result = await self.agent._async_handle_message(
                _ConversationInput("거실ㄹ 등과 다락ㄱ 등 켜 줘"), SimpleNamespace(conversation_id="test"),
            )
        self.assertEqual([call.kwargs["text"] for call in send.await_args_list], ["거실 등 켜줘", "다락 등 켜줘"])
        self.assertEqual(result.response.speech["plain"]["speech"], "1번, 완료 2번, 완료")

    def test_shared_power_names_and_particles(self):
        split = agent_module._power_commands
        for connector in ("과", "와", "이랑", "랑", "하고"):
            self.assertEqual(split(f"서재 등{connector} 컴퓨터 켜 줘"), ["서재 등 켜 줘", "컴퓨터 켜 줘"])
        self.assertEqual(split("컴퓨터와 TV 끄고 서재 등 켜줘"), ["컴퓨터 꺼 줘", "TV 꺼 줘", "서재 등 켜줘"])
        self.assertFalse(split("나와 너 켜 줘", ("나와 너",)))
        self.assertEqual(split("나와 너하고 컴퓨터 꺼 줘", ("나와 너",)), ["나와 너 꺼 줘", "컴퓨터 꺼 줘"])
        self.assertFalse(split("내일 서재 등과 컴퓨터 켜 줘"))
        self.assertFalse(split("컴퓨터와 TV 켜고 싶어"))

    async def test_power_commands_partial_failure_no_replay(self):
        self.agent.entry.options[MASTER] = False
        failed = intent.IntentResponse(language="ko")
        failed.async_set_error(intent.IntentResponseErrorCode.NO_VALID_TARGETS, "실패")
        done = intent.IntentResponse(language="ko")
        done.async_set_speech("완료")
        results = [SimpleNamespace(response=item, continue_conversation=False) for item in (failed, done)]
        with patch.object(agent_module.conversation, "async_converse", AsyncMock(side_effect=results)) as send:
            outcome = await self.agent._async_handle_message(
                _ConversationInput("컴퓨터 켜고 소재 등 켜 줘"), SimpleNamespace(conversation_id="test"),
            )
        self.assertEqual([call.kwargs["text"] for call in send.await_args_list], ["컴퓨터 켜 줘", "소재 등 켜 줘"])
        self.assertEqual(outcome.response.speech["plain"]["speech"], "1번, 실패 2번, 완료")

    def test_power_command_boundaries(self):
        split = agent_module._power_commands
        self.assertEqual(split("컴퓨터 켜고, TV 끄고 거실 등 켜줘"), ["컴퓨터 켜 줘", "TV 꺼 줘", "거실 등 켜줘"])
        for text in ("거실 등 켜 줘", "컴퓨터 켜고 싶어", "5분 후 컴퓨터 켜고 거실 등 꺼", "컴퓨터 켜고 꺼"):
            self.assertFalse(split(text))

    # Verify mixed actions preserve order and each cover request uses existing correction.
    # Related files: conversation.py, correction.py.
    async def test_open_close_commands_correct_each_area(self):
        self.agent.entry.options[agent_module.AREA_THRESHOLD] = 65
        self.targets.extend([
            Target("area", "living_room", ("거실",), frozenset({"cover"}), area_id="living_room"),
            Target("area", "upstairs", ("다락",), frozenset({"cover"}), area_id="upstairs"),
            Target("name", "cover.living", ("커튼",), frozenset({"cover"}), area_id="living_room"),
            Target("name", "cover.upstairs", ("커튼",), frozenset({"cover"}), area_id="upstairs"),
        ])
        previews = {}
        for typo, area, action, name, entity in (
            ("거실ㄹ", "거실", "열어", "HassTurnOn", "cover.living"),
            ("다락ㄱ", "다락", "닫아", "HassTurnOff", "cover.upstairs"),
        ):
            for ending in (f"{action} 줘", f"{action}줘"):
                previews[f"{typo} 커튼 {ending}"] = recognition(name, {"domain": "cover"}, unmatched={"area": typo})
                previews[f"{area} 커튼 {ending}"] = recognition(name, {"domain": "cover", "area": area}, targets={entity: True})
        self.local.async_debug_recognize = AsyncMock(side_effect=lambda msg: previews.get(msg.text))
        response = intent.IntentResponse(language="ko")
        response.async_set_speech("완료")
        with (
            patch.object(agent_module.conversation, "async_get_agent", return_value=self.local),
            patch.object(agent_module.conversation, "async_converse", AsyncMock(
                return_value=SimpleNamespace(response=response, continue_conversation=False),
            )) as send,
        ):
            for text in (
                "거실ㄹ 커튼 열고 다락ㄱ 커튼 닫아 줘",
                "거실ㄹ 커튼 열어 주고 다락ㄱ 커튼 닫아 줘",
                "거실ㄹ 커튼 열어 줘 그리고 다락ㄱ 커튼 닫아 줘",
            ):
                with self.subTest(text=text):
                    send.reset_mock()
                    result = await self.agent._async_handle_message(
                        _ConversationInput(text), SimpleNamespace(conversation_id="test"),
                    )
                    self.assertEqual(len(send.await_args_list), 2)
                    self.assertTrue(send.await_args_list[0].kwargs["text"].startswith("거실 커튼 열어"))
                    self.assertTrue(send.await_args_list[1].kwargs["text"].startswith("다락 커튼 닫아"))
                    self.assertEqual(result.response.speech["plain"]["speech"], "1번, 완료 2번, 완료")

    def test_open_close_command_boundaries(self):
        split = agent_module._power_commands
        for text, expected in (
            ("커튼 열고 블라인드 닫아 줘", ["커튼 열어 줘", "블라인드 닫아 줘"]),
            ("거실 커튼과 서재 커튼 열어 줘", ["거실 커튼 열어 줘", "서재 커튼 열어 줘"]),
            ("컴퓨터 켜고 커튼 닫아 줘", ["컴퓨터 켜 줘", "커튼 닫아 줘"]),
            ("커튼 열고 컴퓨터 꺼 줘", ["커튼 열어 줘", "컴퓨터 꺼 줘"]),
        ):
            self.assertEqual(split(text), expected)
        self.assertFalse(split("커튼 열고 싶어"))
        self.assertFalse(split("내일 커튼 열고 블라인드 닫아 줘"))
        self.assertFalse(split("커튼 열고 닫아 줘"))
        self.assertFalse(split("열고 닫아 커튼 열어 줘", ("열고 닫아 커튼",)))

    # Cover punctuation, polite requests, and incomplete or negative instructions.
    # Related file: conversation.py.
    def test_compound_variations(self):
        split = agent_module._power_commands
        for text, expected in (
            ("컴퓨터 켜고 그리고 커튼 닫아 줘", ["컴퓨터 켜 줘", "커튼 닫아 줘"]),
            ("컴퓨터 켜 주고 TV 꺼 주세요", ["컴퓨터 켜 줘", "TV 꺼 주세요"]),
            ("커튼 닫아주고 조명 켜 줘요", ["커튼 닫아 줘", "조명 켜 줘요"]),
            ("컴퓨터, TV, 서재 등 켜 주세요", ["컴퓨터 켜 주세요", "TV 켜 주세요", "서재 등 켜 주세요"]),
            ("커튼과 블라인드 열어 줄래", ["커튼 열어 줄래", "블라인드 열어 줄래"]),
            ("컴퓨터 켜 줘 그리고 커튼 닫아 줘", ["컴퓨터 켜 줘", "커튼 닫아 줘"]),
        ):
            self.assertEqual(split(text), expected)
        self.assertFalse(split("컴퓨터, TV 켜 줘", ("컴퓨터, TV",)))
        self.assertEqual(split("컴퓨터, TV, 조명 켜 줘", ("컴퓨터, TV",)), ["컴퓨터, TV 켜 줘", "조명 켜 줘"])
        for text in (
            "컴퓨터 켜지 말고 TV 꺼 줘", "컴퓨터 켜지 않고 TV 꺼 줘",
            "컴퓨터 켜 줘 그리고", "컴퓨터,, TV 켜 줘", "컴퓨터, 켜 줘",
            "5분 후 컴퓨터, TV 켜 줘",
        ):
            self.assertFalse(split(text), text)

    async def corrected(self, original, fixed, before, after):
        previews = {original: before, fixed: after}
        self.local.async_debug_recognize = AsyncMock(side_effect=lambda message: previews.get(message.text))
        return await self.agent._async_check_correction(_ConversationInput(original), self.local)

    # Keep selected Google TV requests ahead of the default media intent.
    # Related files: conversation.py, google_tv.py, sentences/ko/google_tv/.
    async def test_selected_google_tv_response_precedes_default_agent(self):
        self.agent.entry.options = {"local_tool_providers": ["assist_google_tv"]}
        tv = AsyncMock(return_value="Google TV에 요청했어요.")
        default = AsyncMock()
        chat_log = SimpleNamespace(conversation_id="test", content=[], turn_start=0)
        with patch.object(agent_module, "async_weather_response", AsyncMock(return_value=None)), \
             patch.object(agent_module, "async_google_tv_response", tv), \
             patch.object(agent_module.conversation, "async_converse", default):
            result = await self.agent._async_handle_message(_ConversationInput("거실 티비에 넷플릭스 틀어 줘"), chat_log)
        self.assertEqual(result.response.speech["plain"]["speech"], "Google TV에 요청했어요.")
        tv.assert_awaited_once()
        default.assert_not_awaited()

    # Exercise weather fallback and follow-up through the conversation agent.
    # Related files: conversation.py, weather.py.
    async def test_llm_weather_failure_preserves_question_and_followup(self):
        self.agent.entry.options = {"llm_first": True, "llm_first_queries": ["weather"], "fallback_agent": "conversation.llm"}
        for candidates in ((), ("assist_weather_a", "assist_weather_b")):
            for failure in (TimeoutError(), RuntimeError()):
                with self.subTest(candidates=candidates, failure=type(failure).__name__):
                    question = agent_module.WeatherQuestion("지역을 알려 주세요", False, candidates)
                    weather_call = AsyncMock(side_effect=[question, "내일 부산 날씨입니다"])
                    converse = AsyncMock(side_effect=failure)
                    log = SimpleNamespace(conversation_id="test", content=[], turn_start=0)
                    log.async_add_assistant_content_without_tools = log.content.append
                    with patch.object(agent_module, "async_weather_response", weather_call), patch.object(agent_module, "async_fallback_agents", return_value={"conversation.llm"}), patch.object(agent_module.conversation, "async_converse", converse):
                        result = await self.agent._async_handle_message(_ConversationInput("내일 부산 날씨 어때"), log)
                        self.assertTrue(result.continue_conversation)
                        self.assertEqual(result.response.speech["plain"]["speech"], question.speech)
                        self.assertIs(log.content[-1].native[3], question)
                        log.turn_start = len(log.content)
                        followup = await self.agent._async_handle_message(_ConversationInput("부산"), log)
                        self.assertFalse(followup.continue_conversation)
                        self.assertEqual(followup.response.speech["plain"]["speech"], "내일 부산 날씨입니다")
                        self.assertIs(weather_call.await_args.args[-1], question)

    # Keep all supported question types and logs without assistant storage compatible.
    # Related files: conversation.py, alarm.py, scheduled_control.py, radio.py, history.py, weather.py.
    def test_local_question_response_types(self):
        questions = (
            agent_module.AlarmQuestion("질문", "alarm", {}, "time"),
            agent_module.ScheduleQuestion("질문", None, "target"),
            agent_module.RadioQuestion("질문"),
            agent_module.GoogleTVQuestion("질문", "provider", "tool", {}, "status", "target", ("remote.tv",)),
            agent_module.HistoryQuestion("질문", "history", {}, "text"),
            agent_module.WeatherQuestion("질문", True),
        )
        for question in questions:
            with self.subTest(question=type(question).__name__):
                log = SimpleNamespace(conversation_id="test", async_add_assistant_content_without_tools=Mock())
                result = agent_module._local_response(question, _ConversationInput("test"), log)
                self.assertTrue(result.continue_conversation)
                self.assertEqual(result.response.speech["plain"]["speech"], "질문")
                self.assertIs(log.async_add_assistant_content_without_tools.call_args.args[0].native[3], question)
                result = agent_module._local_response(question, _ConversationInput("test"), SimpleNamespace(conversation_id="test"))
                self.assertFalse(result.continue_conversation)
                self.assertEqual(result.response.speech["plain"]["speech"], "질문")

    # Verify successful LLM replies and local fallback values take their original routes.
    # Related files: conversation.py, weather.py.
    async def test_llm_weather_success_and_fallback_values(self):
        self.agent.entry.options = {"llm_first": True, "llm_first_queries": ["weather"], "fallback_agent": "conversation.llm"}
        for llm_success, local_value in ((True, None), (False, "로컬 날씨"), (False, None)):
            with self.subTest(llm_success=llm_success, local_value=local_value):
                response = intent.IntentResponse(language="ko")
                response.async_set_speech("에이전트 응답")
                agent_result = agent_module.conversation.ConversationResult(response, "test")
                converse = AsyncMock(return_value=agent_result) if llm_success else AsyncMock(side_effect=[TimeoutError(), agent_result])
                weather_call = AsyncMock(return_value=local_value)
                with patch.object(agent_module, "async_weather_response", weather_call), patch.object(agent_module, "async_fallback_agents", return_value={"conversation.llm"}), patch.object(agent_module.conversation, "async_converse", converse):
                    result = await self.agent._async_handle_message(_ConversationInput("내일 날씨 어때"), SimpleNamespace(conversation_id="test"))
                self.assertEqual(result.response.speech["plain"]["speech"], "로컬 날씨" if local_value else "에이전트 응답")
                self.assertEqual(weather_call.await_count, 0 if llm_success else 1)
                self.assertEqual(converse.await_count, 2 if not llm_success and local_value is None else 1)

    async def test_timer_corrections_dispatch_verified_intent_first(self):
        hit = Mock(response_type=intent.IntentResponseType.ACTION_DONE, error_code=None, success_results=[], speech={})
        hit.as_dict.return_value = {"response_type": "action_done", "data": {}}
        for original, fixed, operation, slots, raw_slots in (
            ("타이머 오 분 설정", "타이머 5분 설정", "HassStartTimer", {"minutes": 5}, {"minutes": 5}),
            ("타이머 5분 설정해 줘", "타이머 5분 설정해", "HassStartTimer", {"minutes": 5}, None),
            ("타이머 취소해 줘", "타이머 취소해", "HassCancelTimer", {}, None),
            ("타이머종료", "타이머 취소", "HassCancelTimer", {}, None),
            ("타이머 종료해 줘", "타이머 취소", "HassCancelTimer", {}, None),
            ("타이머를 종료", "타이머 취소", "HassCancelTimer", {}, None),
            ("오 분 타이머 취소해 줘", "5분 타이머 취소해", "HassCancelTimer", {"start_minutes": 5}, None),
            ("모든 타이머 취소해 줘", "모든 타이머 취소해", "HassCancelAllTimers", {}, None),
            ("모든 타이머 종료", "모든 타이머 취소", "HassCancelAllTimers", {}, None),
            ("타이머 모두 종료", "타이머 모두 취소", "HassCancelAllTimers", {}, None),
            ("타이머 멈춰 줘", "타이머 멈춰", "HassPauseTimer", {}, None),
            ("오 분 타이머 일시정지해 줘", "5분 타이머 일시정지해줘", "HassPauseTimer", {"start_minutes": 5}, None),
            ("타이머 재개해 줘", "타이머 재개해", "HassUnpauseTimer", {}, None),
            ("차 우림 타이머 재개해 줘", "차 우림 타이머 재개해줘", "HassUnpauseTimer", {"name": "차 우림"}, None),
            ("오 분 타이머 다시 시작해 줘", "5분 타이머 다시 시작해줘", "HassUnpauseTimer", {"start_minutes": 5}, None),
            ("타이머를 오 분 늘려 줘", "타이머를 5분 늘려줘", "HassIncreaseTimer", {"minutes": 5}, None),
            ("타이머를 5분 늘려 줘", "타이머를 5분 늘려줘", "HassIncreaseTimer", {"minutes": 5}, None),
            ("다섯 분 타이머에서 십오 초 줄여 줘", "5분 타이머에서 15초 줄여줘", "HassDecreaseTimer",
             {"start_minutes": 5, "seconds": 15}, None),
            ("타이머를 15초 줄여 줘", "타이머를 15초 줄여줘", "HassDecreaseTimer", {"seconds": 15}, None),
            ("타이머 얼마 남았나요", "타이머 얼마 남았어", "HassTimerStatus", {}, None),
            ("다섯 분 타이머 얼마나 남았어", "5분 타이머 얼마나 남았어", "HassTimerStatus",
             {"start_minutes": 5}, {"name": "다섯 분"}),
        ):
            with self.subTest(original=original):
                previews = {fixed: recognition(operation, slots)}
                if raw_slots is not None:
                    previews[original] = recognition(operation, raw_slots)
                self.local.async_debug_recognize = AsyncMock(side_effect=lambda message: previews.get(message.text))
                converse = AsyncMock(return_value=SimpleNamespace(response=hit))
                with (
                    patch.object(agent_module.conversation, "async_converse", converse),
                    patch.object(agent_module.conversation, "async_get_agent", return_value=self.local),
                ):
                    outcome = await self.agent._async_handle_message(
                        _ConversationInput(original), SimpleNamespace(conversation_id="test")
                    )
                self.assertIs(outcome.response, hit)
                converse.assert_awaited_once()
                self.assertEqual(converse.await_args.kwargs["text"], fixed)

    async def test_timer_preview_rejects_wrong_slots_or_delayed_commands(self):
        original = "타이머 오 분 설정"
        for intent_name, selected, expected in (
            ("HassStartTimer", {"minutes": 5}, "타이머 5분 설정"),
            ("HassStartTimer", {"minutes": 15}, None),
            ("HassStartTimer", {"minutes": 5, "conversation_command": "조명 켜줘"}, None),
            ("HassTurnOn", {"minutes": 5}, None),
        ):
            with self.subTest(intent_name=intent_name, selected=selected):
                preview = recognition(intent_name, selected)
                self.local.async_debug_recognize = AsyncMock(
                    side_effect=lambda message: preview if message.text == "타이머 5분 설정" else None
                )
                timer = timer_request_correction(original, correct_action=True)
                corrected = await self.agent._async_preview_timer_request(_ConversationInput(original), self.local, timer)
                self.assertEqual(corrected, expected)

    async def test_timer_preview_keeps_operation_and_scope(self):
        for original, fixed, raw, preview in (
            ("타이머 종료", "타이머 취소", None, recognition("HassCancelAllTimers", {})),
            ("타이머 모두 종료", "타이머 모두 취소", None, recognition("HassCancelTimer", {})),
            ("오 분 타이머 취소해 줘", "5분 타이머 취소해", recognition("HassCancelTimer", {"name": "오 분"}),
             recognition("HassCancelTimer", {"start_minutes": 5})),
            ("다섯 분 타이머에서 십오 초 줄여 줘", "5분 타이머에서 15초 줄여줘", None,
             recognition("HassDecreaseTimer", {"start_minutes": 15, "seconds": 5})),
            ("차 우림 타이머 재개해 줘", "차 우림 타이머 재개해줘", recognition("HassUnpauseTimer", {"name": "차 우림"}),
             recognition("HassUnpauseTimer", {"name": "운동"})),
            ("거실 타이머 재개해 줘", "거실 타이머 재개해줘", recognition("HassUnpauseTimer", {"area": "거실"}),
             recognition("HassUnpauseTimer", {"area": "주방"})),
            ("타이머 종료", "타이머 취소", {"match": True, "source": "trigger"}, recognition("HassCancelTimer", {})),
        ):
            with self.subTest(original=original, preview=preview):
                previews = {original: raw, fixed: preview}
                self.local.async_debug_recognize = AsyncMock(side_effect=lambda message: previews.get(message.text))
                timer = timer_request_correction(original, correct_action=True)
                corrected = await self.agent._async_preview_timer_request(_ConversationInput(original), self.local, timer)
                self.assertIsNone(corrected)

    async def test_timer_correction_respects_settings(self):
        hit = Mock(response_type=intent.IntentResponseType.ACTION_DONE, error_code=None, success_results=[], speech={})
        hit.as_dict.return_value = {"response_type": "action_done", "data": {}}
        for options, original, expected in (
            ({MASTER: True, SPACING: False}, "타이머종료", "타이머종료"),
            ({MASTER: True, SPACING: False}, "타이머 오 분 설정", "타이머 5분 설정"),
            ({MASTER: False}, "타이머 오 분 설정", "타이머 오 분 설정"),
        ):
            with self.subTest(options=options, original=original):
                self.agent.entry.options = options
                previews = {"타이머 취소": recognition("HassCancelTimer", {}),
                            "타이머 5분 설정": recognition("HassStartTimer", {"minutes": 5})}
                self.local.async_debug_recognize = AsyncMock(side_effect=lambda message: previews.get(message.text))
                converse = AsyncMock(return_value=SimpleNamespace(response=hit))
                with (
                    patch.object(agent_module.conversation, "async_converse", converse),
                    patch.object(agent_module.conversation, "async_get_agent", return_value=self.local),
                ):
                    await self.agent._async_handle_message(_ConversationInput(original), SimpleNamespace(conversation_id="test"))
                converse.assert_awaited_once()
                self.assertEqual(converse.await_args.kwargs["text"], expected)

    async def test_joined_request_is_previewed_and_dispatched_before_original(self):
        self.agent.entry.options[NAME] = False
        verified = recognition("HassSetPosition", {"name": "커튼", "position": 50},
                               targets={"cover.curtain": True})
        unverified = recognition("HassSetPosition", {"position": 50}, unmatched={"name": "커튼"})
        wrong_scope = recognition("HassSetPosition", {"name": "커튼", "position": 50},
                                  targets={"cover.other": True})
        hit = Mock(response_type=intent.IntentResponseType.ACTION_DONE, error_code=None, success_results=[])
        hit.as_dict.return_value = {"response_type": "action_done", "data": {}}
        hit.speech = {}
        for original, corrected, preview, before, use_corrected in (
            ("커튼 50퍼센트 열어 줘", "커튼 50퍼센트 열어줘", verified, None, True),
            ("커튼 50퍼센트 열어 주세요", "커튼 50퍼센트 열어줘", verified, None, True),
            ("커튼 50퍼센트 열어 줄래", "커튼 50퍼센트 열어줘", unverified, None, False),
            ("커튼 50퍼센트 열어 줄래", "커튼 50퍼센트 열어줘", verified, wrong_scope, False),
        ):
            with self.subTest(original=original, use_corrected=use_corrected, before=before):
                self.local.async_debug_recognize = AsyncMock(
                    side_effect=lambda message: {corrected: preview, original: before}.get(message.text)
                )
                converse = AsyncMock(return_value=SimpleNamespace(response=hit))
                with (
                    patch.object(agent_module.conversation, "async_converse", converse),
                    patch.object(agent_module.conversation, "async_get_agent", return_value=self.local),
                ):
                    await self.agent._async_handle_message(
                        _ConversationInput(original), SimpleNamespace(conversation_id="test")
                    )
                seen = [call.args[0].text for call in self.local.async_debug_recognize.await_args_list]
                self.assertEqual(seen[0], original)
                self.assertIn(corrected, seen[1:])
                converse.assert_awaited_once()
                self.assertEqual(converse.await_args.kwargs["text"], corrected if use_corrected else original)

    async def test_request_ending_keeps_the_verb_and_terminal_punctuation(self):
        for original, expected in (
            ("로봇 청소 시작해주세요.", "로봇 청소 시작해줘."),
            ("로봇 청소 시작해줄래?", "로봇 청소 시작해줘?"),
            ("로봇 청소 시작해 주세요", "로봇 청소 시작해줘"),
            ("로봇 청소 시작해 줄래", "로봇 청소 시작해줘"),
            ("줄래가 들어간 기기 켜줘", None),
        ):
            with self.subTest(original=original):
                preview = recognition("HassVacuumStart", {"name": "로봇"}, targets={"vacuum.robot": True})
                self.local.async_debug_recognize = AsyncMock(
                    side_effect=lambda message: preview if message.text == expected else None
                )
                with patch.object(agent_module.conversation, "async_get_agent", return_value=self.local):
                    corrected = await self.agent._async_preview_normalized_request(_ConversationInput(original))
                self.assertEqual(corrected, expected)

    async def test_basic_form_runs_first_and_requires_expected_intent(self):
        original = "스피커 멈춰 줘"
        basic = "스피커 멈춰"
        joined = "스피커 멈춰줘"
        pause = recognition("HassMediaPause", {"name": "스피커"}, targets={"media_player.speaker": True})
        other = recognition("HassTurnOff", {"name": "스피커"}, targets={"media_player.speaker": True})
        for preview, expected, seen in (
            (pause, basic, [basic, original]),
            (other, joined, [basic, joined, original]),
        ):
            with self.subTest(expected=expected):
                self.local.async_debug_recognize = AsyncMock(
                    side_effect=lambda message: {basic: preview, joined: pause}.get(message.text)
                )
                with patch.object(agent_module.conversation, "async_get_agent", return_value=self.local):
                    outcome = await self.agent._async_preview_normalized_request(_ConversationInput(original))
                self.assertEqual(outcome, expected)
                self.assertEqual([call.args[0].text for call in self.local.async_debug_recognize.await_args_list], seen)

    async def test_official_joined_form_preserves_the_shopping_item(self):
        original = "리스트에 사과 추가해 주세요"
        corrected = "리스트에 사과 추가해줘"
        for item, expected in (("사과", corrected), ("배", None)):
            with self.subTest(item=item):
                preview = recognition("HassShoppingListAddItem", {"item": item})
                self.local.async_debug_recognize = AsyncMock(
                    side_effect=lambda message: preview if message.text == corrected else None
                )
                with patch.object(agent_module.conversation, "async_get_agent", return_value=self.local):
                    outcome = await self.agent._async_preview_normalized_request(_ConversationInput(original))
                self.assertEqual(outcome, expected)

    async def test_query_ending_allows_negative_answers_and_requires_read_only_intent(self):
        original = "커튼 닫혀 있니?"
        corrected = "커튼 닫혀 있어?"
        for intent_name, targets, expected in (
            ("HassGetState", {"cover.curtain": False}, corrected),
            ("HassGetState", {}, None),
            ("HassTurnOff", {"cover.curtain": True}, None),
        ):
            with self.subTest(intent_name=intent_name, targets=targets):
                preview = recognition(intent_name, {"name": "커튼", "state": "closed"}, targets=targets)
                self.local.async_debug_recognize = AsyncMock(
                    side_effect=lambda message: preview if message.text == corrected else None
                )
                with patch.object(agent_module.conversation, "async_get_agent", return_value=self.local):
                    outcome = await self.agent._async_preview_normalized_request(_ConversationInput(original))
                self.assertEqual(outcome, expected)

    # Retry only an equivalent area preview in a home without floors.
    # Related files: conversation.py, correction.py.
    async def test_unresolved_floor_retry(self):
        text = "자용도실 불 꺼 줘"
        fixed = "다용도실 불 꺼줘"
        self.areas.append(SimpleNamespace(id="utility", name="다용도실", aliases=[], floor_id=None))
        self.targets.extend([
            Target("area", "utility", ("다용도실",), frozenset({"light"}), area_id="utility"),
            Target("name", "light.utility", ("세탁등",), frozenset({"light"}), area_id="utility"),
        ])
        slots = {"domain": "light"}
        before = recognition("HassTurnOff", slots, unmatched={"floor": "자용도실 "})
        after = recognition("HassTurnOff", {**slots, "area": "다용도실"}, targets={"light.utility": True})
        for floors, domain, area, enabled, accept in (
            ([], "light", "자용도실", True, True),
            (["first"], "light", "자용도실", True, False),
            ([], "switch", "자용도실", True, False),
            ([], "light", "거실", True, False),
            ([], "light", "자용도실", False, False),
        ):
            with self.subTest(floors=floors, domain=domain, area=area, enabled=enabled):
                self.agent.entry.options[AREA] = enabled
                middle = recognition("HassTurnOff", {"domain": domain}, unmatched={"area": area})
                previews = {text: before, "자용도실 불 꺼줘": middle, fixed: after}
                self.local.async_debug_recognize = AsyncMock(side_effect=lambda msg: previews.get(msg.text))
                with patch.object(agent_module.floor_registry, "async_get") as registry:
                    registry.return_value.async_list_floors.return_value = floors
                    result = await self.agent._async_check_correction(_ConversationInput(text), self.local)
                if accept:
                    self.assertTrue(result["verified_area"])
                    self.assertEqual(result["corrected_text"], fixed)
                else:
                    self.assertIsNone(result)

    async def test_area_accepts_entity_ids_only_and_rejects_out_of_area_targets(self):
        self.agent.entry.options.update({NAME: False, SPACING: False})
        before = recognition("HassTurnOn", {"domain": "light"}, unmatched={"area": "거실ㄹ"})
        slots = {"domain": "light", "area": "거실"}
        for targets, expected in (
            ({"light.lamp": True, "light.ceiling": True}, True),
            ({"light.lamp": True, "light.same_name": True}, False),
            ({"light.unexposed": True}, False),
            ({}, False),
        ):
            with self.subTest(targets=targets):
                after = recognition("HassTurnOn", slots, targets=targets)
                result = await self.corrected("거실ㄹ 조명 켜줘", "거실 조명 켜줘", before, after)
                self.assertEqual(result["area_correction"]["verified_area"], expected)

    async def test_area_and_name_resolve_only_the_single_entity_in_area(self):
        before = recognition("HassTurnOn", {}, unmatched={"area": "거실ㄹ", "name": "장스탠드으"})
        after = recognition("HassTurnOn", {"name": "장스탠드", "area": "거실"}, targets={"light.lamp": True})
        result = await self.corrected("거실ㄹ 장스탠드으 켜줘", "거실 장스탠드 켜줘", before, after)
        self.assertTrue(result["verified_area"])

    async def test_name_correction_preserves_brightness_area_alias_and_floor(self):
        slots = {"area": "거실방", "floor": "1층", "brightness": 50}
        before = recognition("HassLightSet", slots, unmatched={"name": "장스탠드으"})
        for changes, targets, expected in (
            ({}, {"light.lamp": True}, True),
            ({"brightness": 60}, {"light.lamp": True}, False),
            ({"floor": "2층"}, {"light.lamp": True}, False),
            ({}, {"light.same_name": True}, False),
        ):
            with self.subTest(changes=changes, targets=targets):
                after = recognition("HassLightSet", {**slots, "name": "장스탠드", **changes}, targets=targets)
                result = await self.corrected("일층 거실방 장스탠드으 밝기 50퍼센트",
                                              "일층 거실방 장스탠드 밝기 50퍼센트", before, after)
                self.assertEqual(result["verified_entity"], expected)

    async def test_name_correction_applies_to_media_pause(self):
        before = recognition("HassMediaPause", {}, unmatched={"name": "스피커어"})
        after = recognition("HassMediaPause", {"name": "스피커"}, targets={"media_player.speaker": True})
        result = await self.corrected("스피커어 잠깐 멈춰 줘", "스피커 잠깐 멈춰 줘", before, after)
        self.assertTrue(result["verified_entity"])

    async def test_state_query_can_resolve_to_a_negative_answer(self):
        before = recognition("HassGetState", {"state": "on"}, unmatched={"name": "천장드응"})
        after = recognition("HassGetState", {"state": "on", "name": "천장등"}, targets={"light.ceiling": False})
        result = await self.corrected("천장드응 켜져 있어", "천장등 켜져 있어", before, after)
        self.assertTrue(result["verified_entity"])

    async def test_state_query_corrects_a_name_before_the_first_request(self):
        self.targets.extend([
            Target("name", "binary_sensor.study_window", ("서재 창문",), frozenset({"binary_sensor"})),
            Target("name", "cover.kitchen_window", ("주방 창문",), frozenset({"cover"})),
            Target("name", "light.study", ("서재 등",), frozenset({"light"})),
            Target("name", "light.lobby", ("로비 등",), frozenset({"light"})),
        ])
        hit = Mock(response_type=intent.IntentResponseType.ACTION_DONE, error_code=None, success_results=[], speech={})
        hit.as_dict.return_value = {"response_type": "action_done", "data": {}}
        for original, fixed, name, raw_slots, state, target, matched, options in (
            ("터재 창문 열려 있어", "서재 창문 열려 있어", "서재 창문", None, "on", "binary_sensor.study_window", False, {}),
            ("터재 창문 닫혀 있니", "서재 창문 닫혀 있니", "서재 창문", None, "off", "binary_sensor.study_window", True,
             {SPACING: False}),
            ("주방 장문 열려 있어", "주방 창문 열려 있어", "주방 창문", None, "open", "cover.kitchen_window", False, {}),
            ("주방 장문 닫혀 있어", "주방 창문 닫혀 있어", "주방 창문", None, "closed", "cover.kitchen_window", True, {}),
            ("서지 등 켜져 있어", "서재 등 켜져 있어", "서재 등", {"domain": "light", "state": "on"},
             "on", "light.study", False, {AREA: False}),
            ("노비 등 꺼져 있어", "로비 등 꺼져 있어", "로비 등", {"domain": "light", "state": "off"},
             "off", "light.lobby", False, {}),
            ("서지 등 상태 어때", "서재 등 상태 어때", "서재 등", {"domain": "light"}, None, "light.study", True, {}),
        ):
            with self.subTest(original=original):
                self.agent.entry.options = {MASTER: True, **options}
                slots = {"name": name}
                if state is not None:
                    slots["state"] = state
                previews = {fixed: recognition("HassGetState", slots, targets={target: matched})}
                if raw_slots is not None:
                    previews[original] = recognition("HassGetState", raw_slots, unmatched={"area": original.split()[0]})
                self.local.async_debug_recognize = AsyncMock(side_effect=lambda message: previews.get(message.text))
                converse = AsyncMock(return_value=SimpleNamespace(response=hit))
                with (
                    patch.object(agent_module.conversation, "async_converse", converse),
                    patch.object(agent_module.conversation, "async_get_agent", return_value=self.local),
                ):
                    await self.agent._async_handle_message(
                        _ConversationInput(original), SimpleNamespace(conversation_id="test")
                    )
                converse.assert_awaited_once()
                self.assertEqual(converse.await_args.kwargs["text"], fixed)

    async def test_state_query_rejects_wrong_conditions_and_ambiguous_targets(self):
        original = "터재 창문 열려 있어"
        fixed = "서재 창문 열려 있어"
        self.targets.append(Target("name", "binary_sensor.study_window", ("서재 창문",), frozenset({"binary_sensor"})))
        for preview in (
            recognition("HassTurnOn", {"name": "서재 창문", "state": "on"}, targets={"binary_sensor.study_window": True}),
            recognition("HassGetState", {"name": "서재 창문", "state": "off"}, targets={"binary_sensor.study_window": True}),
            recognition("HassGetState", {"name": "서재 창문"}, targets={"binary_sensor.study_window": True}),
            recognition("HassGetState", {"name": "서재 창문", "state": "on"}, targets={"binary_sensor.other_window": True}),
            recognition("HassGetState", {"name": "서재 창문", "state": "on"}, targets={}),
            recognition("HassGetState", {"name": "서재 창문", "state": "on"},
                        targets={"binary_sensor.study_window": False, "binary_sensor.other_window": True}),
        ):
            with self.subTest(preview=preview):
                result = await self.corrected(original, fixed, None, preview)
                self.assertFalse(result["verified_entity"])

        verified = recognition("HassGetState", {"name": "서재 창문", "state": "on"}, targets={"binary_sensor.study_window": False})
        self.agent.entry.options[NAME] = False
        self.assertIsNone(await self.corrected(original, fixed, None, verified))
        self.agent.entry.options[NAME] = True
        self.targets.append(Target("name", "binary_sensor.other_window", ("서재 창문",), frozenset({"binary_sensor"})))
        result = await self.corrected(original, fixed, None, verified)
        self.assertEqual(result["reason"], "ambiguous_target")
        self.local.async_debug_recognize.assert_awaited_once()

    async def test_explicit_area_state_query_keeps_the_area_scope(self):
        original = "거실ㄹ에 있는 조명 꺼져 있어"
        fixed = "거실에 있는 조명 꺼져 있어"
        before = recognition("HassGetState", {"domain": "light", "state": "off"}, unmatched={"area": "거실ㄹ"})
        after = recognition("HassGetState", {"domain": "light", "state": "off", "area": "거실"},
                            targets={"light.lamp": False, "light.ceiling": True})
        result = await self.corrected(original, fixed, before, after)
        self.assertTrue(result["verified_area"])
        self.assertEqual(result["corrected_text"], fixed)

    async def test_floor_limits_name_correction_without_an_area(self):
        before = recognition("HassLightSet", {"floor": "1층", "brightness": 50}, unmatched={"name": "장스탠드으"})
        after = recognition("HassLightSet", {"floor": "1층", "brightness": 50, "name": "장스탠드"},
                            targets={"light.lamp": True})
        result = await self.corrected("일층 장스탠드으 밝기 50퍼센트", "일층 장스탠드 밝기 50퍼센트", before, after)
        self.assertTrue(result["verified_entity"])

    async def test_vacuum_uses_cleaning_area_as_destination(self):
        before = recognition("HassVacuumCleanArea", {}, unmatched={"area": "거실ㄹ", "name": "청소로봇으"})
        after = recognition("HassVacuumCleanArea", {"name": "청소로봇", "area": "거실"})
        matches = SimpleNamespace(is_match=True, states=[SimpleNamespace(entity_id="vacuum.robot")])
        with patch.object(intent, "async_match_targets", return_value=matches) as match:
            result = await self.corrected("청소로봇으 거실ㄹ 청소해줘", "청소로봇 거실 청소해줘", before, after)
        self.assertTrue(result["verified_area"])
        self.assertEqual(match.call_args.args[1].domains, {"vacuum"})
        self.assertEqual(match.call_args.args[2].area_id, "living_room")

    async def test_unmatched_action_skips_template_expansion(self):
        original = "현재 몇 시야"
        miss = Mock(
            response_type=intent.IntentResponseType.ERROR,
            error_code=intent.IntentResponseErrorCode.NO_INTENT_MATCH,
            success_results=[],
            speech={},
        )
        miss.as_dict.return_value = {"response_type": "error", "data": {}}
        result = SimpleNamespace(response=miss)
        self.local.async_debug_recognize = AsyncMock(return_value=None)
        self.local.async_get_or_load_intents = AsyncMock()
        converse = AsyncMock(return_value=result)
        with (
            patch.object(agent_module.conversation, "async_converse", converse),
            patch.object(agent_module.conversation, "async_get_agent", return_value=self.local),
        ):
            outcome = await self.agent._async_handle_message(
                _ConversationInput(original), SimpleNamespace(conversation_id="test")
            )
        self.assertIs(outcome, result)
        converse.assert_awaited_once()
        self.local.async_get_or_load_intents.assert_not_awaited()

    async def test_name_spacing_is_in_the_first_request(self):
        self.agent.entry.options[SPACING] = False
        original = "현관등 켜줘"
        corrected = "현관 등 켜줘"
        self.targets.append(Target("name", "light.hall", ("현관 등",), frozenset({"light"})))
        previews = {
            original: recognition("HassTurnOn", {}, unmatched={"name": "현관등"}),
            corrected: recognition("HassTurnOn", {"name": "현관 등"}, targets={"light.hall": True}),
        }
        self.local.async_debug_recognize = AsyncMock(side_effect=lambda message: previews.get(message.text))
        hit = Mock(response_type=intent.IntentResponseType.ACTION_DONE, error_code=None, success_results=[], speech={})
        hit.as_dict.return_value = {"response_type": "action_done", "data": {}}
        converse = AsyncMock(return_value=SimpleNamespace(response=hit))
        with (
            patch.object(agent_module.conversation, "async_converse", converse),
            patch.object(agent_module.conversation, "async_get_agent", return_value=self.local),
        ):
            outcome = await self.agent._async_handle_message(
                _ConversationInput(original), SimpleNamespace(conversation_id="test")
            )
        self.assertIs(outcome.response, hit)
        converse.assert_awaited_once()
        self.assertEqual(converse.await_args.kwargs["text"], corrected)

    async def test_combines_area_name_and_action_in_the_first_request(self):
        original = "거실ㄹ 장스탠드으 켜 줘"
        action_only = "거실ㄹ 장스탠드으 켜줘"
        corrected = "거실 장스탠드 켜줘"
        partial = recognition("HassTurnOn", {}, unmatched={"area": "거실ㄹ", "name": "장스탠드으"})
        verified = recognition("HassTurnOn", {"area": "거실", "name": "장스탠드"}, targets={"light.lamp": True})
        hit = Mock(response_type=intent.IntentResponseType.ACTION_DONE, error_code=None, success_results=[], speech={})
        hit.as_dict.return_value = {"response_type": "action_done", "data": {}}
        for initial, options, expected in (
            (partial, {}, corrected),
            (None, {}, corrected),
            (partial, {AREA: False}, original),
        ):
            with self.subTest(raw_recognition=initial, options=options):
                self.agent.entry.options = {MASTER: True, **options}
                previews = {original: initial, action_only: partial, corrected: verified}
                self.local.async_debug_recognize = AsyncMock(side_effect=lambda message: previews.get(message.text))
                converse = AsyncMock(return_value=SimpleNamespace(response=hit))
                with (
                    patch.object(agent_module.conversation, "async_converse", converse),
                    patch.object(agent_module.conversation, "async_get_agent", return_value=self.local),
                ):
                    await self.agent._async_handle_message(
                        _ConversationInput(original), SimpleNamespace(conversation_id="test")
                    )
                converse.assert_awaited_once()
                self.assertEqual(converse.await_args.kwargs["text"], expected)

    async def test_combined_correction_respects_each_setting_and_keeps_scope(self):
        area_preview = self.enterContext(patch.object(self.agent, "_async_preview_area", AsyncMock()))
        original = "서지등 켜 줘"
        action_only = "서지등 켜줘"
        name_only = "서재 등 켜 줘"
        corrected = "서재 등 켜줘"
        self.targets.extend([
            Target("name", "light.study", ("서재 등",), frozenset({"light"})),
            Target("name", "light.desk", ("책상 조명",), frozenset({"light"})),
        ])
        partial = recognition("HassTurnOn", {}, unmatched={"name": "서지등"})
        split = recognition("HassTurnOn", {"area": "서재"}, unmatched={"name": "등 "})
        verified = recognition("HassTurnOn", {"name": "서재 등"}, targets={"light.study": True})
        area_wide = recognition("HassTurnOn", {"area": "서재", "domain": "light"},
                                targets={"light.study": True, "light.desk": True})
        wrong_intent = recognition("HassTurnOff", {"name": "서재 등"}, targets={"light.study": True})
        hit = Mock(response_type=intent.IntentResponseType.ACTION_DONE, error_code=None, success_results=[], speech={})
        hit.as_dict.return_value = {"response_type": "action_done", "data": {}}
        for options, candidate, expected in (
            ({}, verified, corrected),
            ({AREA: False}, verified, corrected),
            ({SPACING: False}, verified, None),
            ({NAME: False}, verified, original),
            ({MASTER: False}, verified, original),
            ({}, area_wide, None),
            ({}, wrong_intent, None),
        ):
            with self.subTest(options=options, candidate=candidate):
                self.agent.entry.options = {MASTER: True, **options}
                previews = {original: partial, action_only: partial, name_only: split, corrected: candidate}
                self.local.async_debug_recognize = AsyncMock(side_effect=lambda message: previews.get(message.text))
                converse = AsyncMock(return_value=SimpleNamespace(response=hit))
                with (
                    patch.object(agent_module.conversation, "async_converse", converse),
                    patch.object(agent_module.conversation, "async_get_agent", return_value=self.local),
                ):
                    result = await self.agent._async_handle_message(
                        _ConversationInput(original), SimpleNamespace(conversation_id="test")
                    )
                if expected is None:
                    self.assertTrue(result.continue_conversation)
                    converse.assert_not_awaited()
                    continue
                converse.assert_awaited_once()
                self.assertEqual(converse.await_args.kwargs["text"], expected)
        area_preview.assert_not_awaited()

    async def test_action_only_preview_cannot_widen_a_rejected_name_candidate(self):
        original = "거실 장스탠드으 켜 줘"
        action_only = "거실 장스탠드으 켜줘"
        combined = "거실 장스탠드 켜줘"
        partial = recognition("HassTurnOn", {"area": "거실"}, unmatched={"name": "장스탠드으"})
        area_wide = recognition("HassTurnOn", {"area": "거실", "domain": "light"},
                                targets={"light.lamp": True, "light.ceiling": True})
        previews = {original: partial, action_only: area_wide, combined: area_wide}
        self.local.async_debug_recognize = AsyncMock(side_effect=lambda message: previews.get(message.text))
        miss = Mock(response_type=intent.IntentResponseType.ERROR,
                    error_code=intent.IntentResponseErrorCode.NO_VALID_TARGETS, success_results=[], speech={})
        miss.as_dict.return_value = {"response_type": "error", "data": {}}
        converse = AsyncMock(return_value=SimpleNamespace(response=miss))
        log = SimpleNamespace(conversation_id="test", async_add_assistant_content_without_tools=Mock())
        with (
            patch.object(agent_module.conversation, "async_converse", converse),
            patch.object(agent_module.conversation, "async_get_agent", return_value=self.local),
        ):
            result = await self.agent._async_handle_message(_ConversationInput(original), log)
        self.assertTrue(result.continue_conversation)
        converse.assert_not_awaited()

    async def test_action_correction_verifies_exact_split_name_in_the_same_area(self):
        original = "서재 등 켜 줘"
        fixed = "서재 등 켜줘"
        self.areas.append(SimpleNamespace(id="study", name="서재", aliases=[], floor_id="first"))
        ceiling = Target("name", "light.study", ("천장등", "서재 등"), frozenset({"light"}), area_id="study")
        desk = Target("name", "light.desk", ("책상 조명",), frozenset({"light"}), area_id="study")
        duplicate = Target("name", "light.duplicate", ("서재 등",), frozenset({"light"}), area_id="study")
        out_of_area = Target("name", "light.study", ("서재 등",), frozenset({"light"}), area_id="living_room")
        partial = recognition("HassTurnOn", {"area": "서재"}, unmatched={"name": "등 "})
        verified = recognition("HassTurnOn", {"name": "서재 등"}, targets={"light.study": True})
        area_wide = recognition("HassTurnOn", {"area": "서재", "domain": "light"},
                                targets={"light.study": True, "light.desk": True})
        area_with_one = recognition("HassTurnOn", {"area": "서재", "domain": "light"}, targets={"light.study": True})
        wrong_target = recognition("HassTurnOn", {"name": "서재 등"}, targets={"light.desk": True})
        wrong_intent = recognition("HassTurnOff", {"name": "서재 등"}, targets={"light.study": True})
        hit = Mock(response_type=intent.IntentResponseType.ACTION_DONE, error_code=None, success_results=[], speech={})
        hit.as_dict.return_value = {"response_type": "action_done", "data": {}}
        for scoped, preview, options, expected in (
            ([ceiling], verified, {}, fixed),
            ([ceiling, desk], verified, {}, fixed),
            ([ceiling, desk], verified, {NAME: False, AREA: False}, fixed),
            ([ceiling, desk], verified, {SPACING: False}, original),
            ([ceiling, desk], area_wide, {}, original),
            ([ceiling], area_with_one, {}, original),
            ([ceiling, desk], wrong_target, {}, original),
            ([ceiling], wrong_intent, {}, original),
            ([ceiling, duplicate], verified, {}, original),
            ([out_of_area], verified, {}, original),
        ):
            with self.subTest(targets=scoped, preview=preview, options=options):
                self.targets[:] = scoped
                self.agent.entry.options = {MASTER: True, **options}
                previews = {original: partial, fixed: preview}
                self.local.async_debug_recognize = AsyncMock(side_effect=lambda message: previews.get(message.text))
                converse = AsyncMock(return_value=SimpleNamespace(response=hit))
                with (
                    patch.object(agent_module.conversation, "async_converse", converse),
                    patch.object(agent_module.conversation, "async_get_agent", return_value=self.local),
                ):
                    await self.agent._async_handle_message(
                        _ConversationInput(original), SimpleNamespace(conversation_id="test")
                    )
                converse.assert_awaited_once()
                self.assertEqual(converse.await_args.kwargs["text"], expected)

    async def test_exact_split_name_precedes_fuzzy_fragment_and_keeps_explicit_area_commands(self):
        self.targets.append(Target("name", "light.named", ("거실 장스탠드으",), frozenset({"light"}), area_id="living_room"))
        original = "거실 장스탠드으 켜 줘"
        exact = "거실 장스탠드으 켜줘"
        area_original = "거실에 있는 조명 켜 줘"
        area_fixed = "거실에 있는 조명 켜줘"
        previews = {
            original: recognition("HassTurnOn", {"area": "거실"}, unmatched={"name": "장스탠드으"}),
            exact: recognition("HassTurnOn", {"name": "거실 장스탠드으"}, targets={"light.named": True}),
            "거실 장스탠드 켜줘": recognition(
                "HassTurnOn", {"area": "거실", "name": "장스탠드"}, targets={"light.lamp": True},
            ),
            area_original: recognition("HassTurnOn", {"area": "거실"}, unmatched={"name": "조명"}),
            area_fixed: recognition("HassTurnOn", {"area": "거실", "domain": "light"},
                                    targets={"light.lamp": True, "light.ceiling": True}),
        }
        self.targets.append(Target("name", "light.named_room", ("거실 조명",), frozenset({"light"}), area_id="living_room"))
        self.local.async_debug_recognize = AsyncMock(side_effect=lambda message: previews.get(message.text))
        hit = Mock(response_type=intent.IntentResponseType.ACTION_DONE, error_code=None, success_results=[], speech={})
        hit.as_dict.return_value = {"response_type": "action_done", "data": {}}
        for text, expected in ((original, exact), (area_original, area_fixed)):
            with self.subTest(original=text):
                converse = AsyncMock(return_value=SimpleNamespace(response=hit))
                with (
                    patch.object(agent_module.conversation, "async_converse", converse),
                    patch.object(agent_module.conversation, "async_get_agent", return_value=self.local),
                ):
                    await self.agent._async_handle_message(_ConversationInput(text), SimpleNamespace(conversation_id="test"))
                converse.assert_awaited_once()
                self.assertEqual(converse.await_args.kwargs["text"], expected)

    async def test_partial_success_never_retries(self):
        response = Mock(
            response_type=intent.IntentResponseType.ERROR,
            error_code=intent.IntentResponseErrorCode.NO_VALID_TARGETS,
            success_results=[object()],
        )
        response.as_dict.return_value = {"response_type": "error", "data": {"success": [{"id": "light.lamp"}]}}
        response.speech = {}
        original_result = SimpleNamespace(response=response)
        with patch.object(agent_module.conversation, "async_converse", AsyncMock(return_value=original_result)) as converse:
            with patch.object(agent_module.conversation, "async_get_agent", return_value=self.local):
                self.local.async_debug_recognize = AsyncMock(return_value=None)
                result = await self.agent._async_handle_message(
                    _ConversationInput("거실ㄹ 조명 켜줘"), SimpleNamespace(conversation_id="test")
                )
        self.assertIs(result, original_result)
        converse.assert_awaited_once()

    # Retry a rejected high-score device correction only once. Related file: conversation.py.
    def test_retry_at_threshold_requires_a_rejected_preview(self):
        details = {"top": 50, "threshold": 50}
        self.assertFalse(agent_module._needs_similarity_retry(details))
        details["intent_preview"] = "unverified"
        self.assertTrue(agent_module._needs_similarity_retry(details))
        self.assertFalse(agent_module._needs_similarity_retry({**details, "top": 40}))
        self.assertFalse(agent_module._needs_similarity_retry({**details, "verified_area": True}))

    async def test_rejected_vacuum_to_switch_preview_prompts_once(self):
        self.agent.entry.options = {MASTER: True, NAME: True, NAME_THRESHOLD: 50}
        self.targets.append(Target("name", "switch.pc", ("컴퓨터",), frozenset({"switch"})))
        original = "컴터 켜 줘"
        partial = recognition("HassVacuumStart", {}, unmatched={"name": "컴터 "})
        corrected = recognition("HassTurnOn", {"name": "컴퓨터"}, targets={"switch.pc": True})
        self.local.async_debug_recognize = AsyncMock(
            side_effect=lambda message: corrected if message.text == "컴퓨터 켜줘" else partial
        )
        log = SimpleNamespace(conversation_id="test", content=[], turn_start=0)
        log.async_add_assistant_content_without_tools = log.content.append
        failed = intent.IntentResponse(language="ko")
        failed.async_set_error(intent.IntentResponseErrorCode.NO_VALID_TARGETS, "실패")
        converse = AsyncMock(return_value=agent_module.conversation.ConversationResult(failed, "test"))
        with (
            patch.object(agent_module.conversation, "async_converse", converse),
            patch.object(agent_module.conversation, "async_get_agent", return_value=self.local),
        ):
            result = await self.agent._async_handle_message(_ConversationInput(original), log)
            self.assertIn("컴퓨터 켜줘", [call.args[0].text for call in self.local.async_debug_recognize.await_args_list])
            self.assertTrue(result.continue_conversation)
            converse.assert_not_awaited()
            log.turn_start = len(log.content)
            result = await self.agent._async_handle_message(
                _ConversationInput(original, conversation_id="test"), log
            )
        self.assertFalse(result.continue_conversation)
        converse.assert_awaited_once()
        self.assertEqual(converse.await_args.kwargs["text"], original)

    # Exercise similarity-gated retry without calling the local agent. Related file: conversation.py.
    async def test_similarity_between_40_and_threshold_prompts_retry_without_local_call(self):
        self.agent.entry.options = {MASTER: True, NAME: True, FALLBACK_AGENT: "conversation.llm"}
        self.targets.append(Target("name", "light.study", ("서재",), frozenset({"light"})))
        first = "서적 켜줘"
        second = "서재 켜줘"
        follow_up = intent.IntentResponse(language="ko")
        follow_up.async_set_speech("켰어요.")
        log = SimpleNamespace(conversation_id="test", content=[], turn_start=0)
        log.async_add_assistant_content_without_tools = log.content.append
        self.local.async_debug_recognize = AsyncMock(
            side_effect=[
                recognition("HassTurnOn", {}, unmatched={"name": "서적"}),
                recognition("HassTurnOn", {"name": "서재"}, targets={"light.study": True}),
            ]
        )
        converse = AsyncMock(
            return_value=agent_module.conversation.ConversationResult(follow_up, "test")
        )
        with (
            patch.object(agent_module.conversation, "async_converse", converse),
            patch.object(agent_module.conversation, "async_get_agent", return_value=self.local),
            patch.object(agent_module, "async_fallback_agents") as fallback_agents,
        ):
            result = await self.agent._async_handle_message(_ConversationInput(first), log)
            serialized = result.as_dict()
            self.assertTrue(serialized["continue_conversation"])
            self.assertEqual(serialized["conversation_id"], "test")
            self.assertEqual(
                serialized["response"]["speech"]["plain"]["speech"],
                "대상을 찾지 못했어요. 명령을 다시 말해 주세요.",
            )
            converse.assert_not_awaited()
            log.turn_start = len(log.content)
            result = await self.agent._async_handle_message(
                _ConversationInput(second, conversation_id="test"), log
            )
            fallback_agents.assert_not_called()
        self.assertFalse(result.continue_conversation)
        self.assertIs(result.response, follow_up)
        self.assertEqual(len(log.content), 1)
        converse.assert_awaited_once()
        self.assertEqual(converse.await_args.kwargs["text"], second)
        self.assertIsNone(converse.await_args.kwargs["agent_id"])

    async def test_similarity_at_or_below_40_falls_back_to_local_then_llm(self):
        self.agent.entry.options = {MASTER: True, NAME: True, FALLBACK_AGENT: "conversation.llm"}
        self.targets.append(Target("name", "light.study", ("서재",), frozenset({"light"})))
        failed = intent.IntentResponse(language="ko")
        failed.async_set_error(intent.IntentResponseErrorCode.NO_VALID_TARGETS, "실패")
        fallback = intent.IntentResponse(language="ko")
        fallback.async_set_speech("LLM 응답")
        self.local.async_debug_recognize = AsyncMock(
            return_value=recognition("HassTurnOn", {}, unmatched={"name": "주방"})
        )
        converse = AsyncMock(side_effect=[
            agent_module.conversation.ConversationResult(failed, "test"),
            agent_module.conversation.ConversationResult(fallback, "test"),
        ])
        with (
            patch.object(agent_module.conversation, "async_converse", converse),
            patch.object(agent_module.conversation, "async_get_agent", return_value=self.local),
            patch.object(agent_module, "async_fallback_agents", return_value={"conversation.llm"}),
            patch.object(agent_module, "async_conversation_trace_append"),
        ):
            result = await self.agent._async_handle_message(
                _ConversationInput("주방 켜줘"), SimpleNamespace(conversation_id="test")
            )
        self.assertIs(result.response, fallback)
        self.assertFalse(result.continue_conversation)
        self.assertEqual([call.kwargs["agent_id"] for call in converse.await_args_list], [None, "conversation.llm"])

    async def test_recovers_contiguous_area_and_name_when_ha_consumes_area_prefix(self):
        self.agent.entry.options = {MASTER: True, NAME: True}
        self.targets.extend([
            Target("name", "light.study", ("서재 등",), frozenset({"light"}), area_id="study"),
            Target("name", "light.indirect", ("컴퓨터 간접등",), frozenset({"light"}), area_id="study"),
            Target("name", "light.living", ("서재 등",), frozenset({"light"}), area_id="living"),
        ])
        self.local.async_debug_recognize = AsyncMock(
            side_effect=[
                recognition("HassTurnOn", {"area": "서재"}, unmatched={"name": "등"}),
                recognition("HassTurnOn", {"name": "서재 등"}, targets={"light.study": True}),
            ]
        )
        with (
            patch.object(agent_module.intent, "find_areas", return_value=[SimpleNamespace(id="study")]),
            patch.object(agent_module.area_registry, "async_get", return_value=object()),
            patch.object(agent_module, "async_conversation_trace_append"),
        ):
            diagnostics = await self.agent._async_check_correction(
                _ConversationInput("서재등 켜 줘"), self.local
            )
        self.assertTrue(diagnostics["verified_entity"])
        self.assertEqual(diagnostics["input"], "서재등")
        self.assertEqual(diagnostics["top"], 100)
        self.assertEqual(diagnostics["corrected_text"], "서재 등 켜줘")

    def test_spaced_area_and_name_does_not_build_compound_input(self):
        original = recognition("HassTurnOn", {"area": "서재"}, unmatched={"name": "스탠드"})
        self.assertIsNone(compound_area_name_input("서재 스탠드 켜 줘", original, "스탠드"))
        self.assertEqual(compound_area_name_input("서재등 켜 줘", original, "등") if False else compound_area_name_input("서재등 켜 줘", recognition("HassTurnOn", {"area": "서재"}, unmatched={"name": "등"}), "등"), "서재등")

    async def test_compound_area_name_respects_original_area_scope(self):
        self.agent.entry.options = {MASTER: True, NAME: True}
        self.targets.append(
            Target("name", "light.living", ("서재 등",), frozenset({"light"}), area_id="living")
        )
        self.local.async_debug_recognize = AsyncMock(
            return_value=recognition("HassTurnOn", {"area": "서재"}, unmatched={"name": "등"})
        )
        with (
            patch.object(agent_module.intent, "find_areas", return_value=[SimpleNamespace(id="study")]),
            patch.object(agent_module.area_registry, "async_get", return_value=object()),
            patch.object(agent_module, "async_conversation_trace_append"),
        ):
            diagnostics = await self.agent._async_check_correction(
                _ConversationInput("서재등 켜 줘"), self.local
            )
        self.assertFalse(diagnostics.get("verified_entity", False))
        self.assertEqual(diagnostics["reason"], "no_candidates")
