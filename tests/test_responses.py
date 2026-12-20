"""Verify editable local-tool response catalogs and representative speech."""

from types import SimpleNamespace
from datetime import timedelta
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, patch

from custom_components.korean_assist_agent import alarm, climate, history, responses, scheduled_control, weather


class ResponseCatalogTests(TestCase):
    # Recognize short silence commands separately from alarm cancellation.
    # Related files: alarm.py, sentences/ko/alarm/KoreanAssistStopAlarm.yaml.
    def test_alarm_stop_and_cancel_sentences(self):
        for text in ("알람 꺼", "알람 꺼줘", "알람을 꺼줘", "알람 꺼주세요", "알람 꺼 주세요", "알람 멈춰"):
            with self.subTest(text=text):
                match = alarm._recognize_alarm(text)
                self.assertIsNotNone(match)
                self.assertEqual(match.intent.name, "KoreanAssistStopAlarm")
        match = alarm._recognize_alarm("알람 취소")
        self.assertIsNotNone(match)
        self.assertEqual(match.intent.name, "KoreanAssistCancelAlarm")

    def test_all_catalog_entries_are_text_and_formatable(self):
        from string import Formatter

        catalogs = responses.load_responses()
        self.assertEqual(set(catalogs), {"alarm", "climate", "scheduled_control", "weather", "history", "radio", "google_tv"})
        for section, catalog in catalogs.items():
            for key, template in catalog.items():
                with self.subTest(section=section, key=key):
                    self.assertIsInstance(key, str)
                    self.assertIsInstance(template, str)
                    values = {name: 1 for _, name, _, _ in Formatter().parse(template) if name}
                    self.assertIsInstance(responses.response(section, key, **values), str)

    def test_existing_clock_and_state_wording(self):
        with self.assertRaisesRegex(ValueError, "오전인지 오후인지 함께 말해 주세요"):
            alarm.alarm_clock({"hour": 7})
        state = SimpleNamespace(domain="binary_sensor", attributes={"device_class": "door"})
        self.assertEqual(history._state_label(state, "on"), "열렸어요")
        self.assertEqual(history._state_label(state, "off"), "닫혔어요")


class LocalResponseTests(IsolatedAsyncioTestCase):
    # Check that questions retain alarm slots without invoking the provider.
    # Related files: alarm.py, sentences/ko/alarm/.
    async def test_alarm_followup_creates_only_after_period(self):
        class Hass:
            async def async_add_executor_job(self, function, *args):
                return function(*args)

        request = SimpleNamespace(text="내일 7시에 알람 맞춰줘")
        call = AsyncMock(return_value=SimpleNamespace(error=False, data={"execute_at_local": "2030-01-02T07:00:00+09:00"}))
        with patch.object(alarm, "async_call_local_tool", call):
            question = await alarm.async_alarm_response(Hass(), request)
            self.assertIsInstance(question, alarm.AlarmQuestion)
            self.assertEqual(question.field, "period")
            call.assert_not_awaited()
            request.text = "오전"
            result = await alarm.async_alarm_response(Hass(), request, question)
            self.assertIsInstance(result, str)
            call.assert_awaited_once()
            self.assertEqual(call.await_args.args[3], "AssistAlarmsCreate")

    async def test_alarm_ambiguous_cancel_requires_date(self):
        from datetime import datetime, timezone

        now = datetime(2030, 1, 1, 7, tzinfo=timezone.utc)
        jobs = [
            {"execute_at_local": "2030-01-01T07:00:00+00:00", "job_id": "a"},
            {"execute_at_local": "2030-01-02T07:00:00+00:00", "job_id": "b"},
        ]
        call = AsyncMock()
        with patch.object(alarm, "async_call_local_tool", call):
            result = await alarm._async_cancel_alarm(None, None, jobs, now, match_date=False, slots={"hour": 7, "period": "am"})
        self.assertIsInstance(result, alarm.AlarmQuestion)
        self.assertEqual(result.field, "day")
        call.assert_not_awaited()

    async def test_climate_supported_wording(self):
        class Hass:
            async def async_add_executor_job(self, function, *args):
                return function(*args)

        match = SimpleNamespace(intent=SimpleNamespace(name="KoreanAssistCheckHvacMode"), entities_list=[
            SimpleNamespace(name="target", value="에어컨"), SimpleNamespace(name="mode", value="cool"),
        ])
        target = SimpleNamespace(identity="climate.test", labels=["에어컨"])
        async def call(*args):
            return SimpleNamespace(error=False, data={"hvac_modes": ["cool"]})

        with patch.object(climate, "_recognize_climate", return_value=match), patch.object(climate, "corrected_local_targets", return_value=[target]), patch.object(climate, "async_call_local_tool", call):
            speech = await climate.async_climate_response(Hass(), SimpleNamespace(text="냉방 있어"), lambda: [], {})
        self.assertEqual(speech, "에어컨 기기는 냉방 모드를 지원해요.")

    async def test_alarm_missing_time_wording(self):
        class Hass:
            async def async_add_executor_job(self, function, *args):
                return function(*args)

        match = SimpleNamespace(intent=SimpleNamespace(name="KoreanAssistCancelAlarm"), entities_list=[])
        with patch.object(alarm, "_recognize_alarm", return_value=match):
            speech = await alarm.async_alarm_response(Hass(), SimpleNamespace(text="알람 취소"))
        self.assertIsInstance(speech, alarm.AlarmQuestion)
        self.assertEqual(speech.speech, responses.response("alarm", "ask_cancel_time"))

    async def test_schedule_empty_wording(self):
        class Hass:
            async def async_add_executor_job(self, function, *args):
                return function(*args)

        match = SimpleNamespace(intent=SimpleNamespace(name="KoreanAssistListScheduledPower"), entities_list=[])
        async def call(*args):
            return SimpleNamespace(error=False, data={"jobs": []})

        with patch.object(scheduled_control, "_recognize_schedule", return_value=match), patch.object(scheduled_control, "async_call_local_tool", call):
            speech = await scheduled_control.async_scheduled_control_response(Hass(), SimpleNamespace(text="기기 예약 뭐 있어"), lambda: [], {})
        self.assertEqual(speech, "대기 중인 일회성 기기 예약이 없어요.")

    # Never schedule a different device after an ambiguous target selection.
    # Related files: scheduled_control.py, conversation.py.
    async def test_schedule_ambiguous_target_keeps_original_candidates(self):
        class Hass:
            async def async_add_executor_job(self, function, *args):
                return function(*args)

        parsed = scheduled_control.ScheduleRequest("Create", "조명", "turn_off", 600)
        question = scheduled_control.ScheduleQuestion("어느 기기인가요?", parsed, "target", candidates=("light.a", "light.b"))
        outsider = SimpleNamespace(identity="light.c", labels=["다른 조명"])
        call = AsyncMock()
        with patch.object(scheduled_control, "corrected_local_targets", return_value=[outsider]), patch.object(scheduled_control, "async_call_local_tool", call):
            result = await scheduled_control.async_scheduled_control_response(
                Hass(), SimpleNamespace(text="다른 조명"), lambda: [], {}, question,
            )
        self.assertIsInstance(result, scheduled_control.ScheduleQuestion)
        self.assertEqual(result.candidates, ("light.a", "light.b"))
        call.assert_not_awaited()

    async def test_weather_missing_default_wording(self):
        class Hass:
            async def async_add_executor_job(self, function, *args):
                return function(*args)

        match = SimpleNamespace(entities_list=[])
        with patch.object(weather, "_recognize", return_value=match), patch.object(weather.llm, "async_get_apis", return_value=[], create=True):
            speech = await weather.async_weather_response(Hass(), SimpleNamespace(text="내일 날씨"), ["assist_weather_a", "assist_weather_b"])
        self.assertEqual(speech, "기본 날씨 지역을 설정해 주세요.")

    async def test_weather_combines_available_forecast_fields(self):
        class Hass:
            async def async_add_executor_job(self, function, *args):
                return function(*args)

        cases = [
            ({"condition": "rainy", "templow": 3, "temperature": 7, "precipitation_probability": 60, "precipitation": 5},
             "내일은 비가 오겠어요. 기온은 최저 3도에서 최고 7도로 예상되며 강수 확률은 60퍼센트, 강수량은 5mm로 예상돼요."),
            ({"condition": "sunny", "templow": 3, "temperature": 7, "precipitation_probability": 60},
             "내일은 맑겠어요. 기온은 최저 3도에서 최고 7도로 예상돼요."),
            ({"condition": "rainy", "templow": 0, "precipitation_probability": 0},
             "내일은 비가 오겠어요. 기온은 최저 0도로 예상되며 강수 확률은 0퍼센트로 예상돼요."),
            ({"condition": "rainy", "temperature": 7, "precipitation": 0},
             "내일은 비가 오겠어요. 기온은 최고 7도로 예상되며 강수량은 0mm로 예상돼요."),
            ({"condition": "rainy", "temperature": 7}, "내일은 비가 오겠어요. 기온은 최고 7도로 예상돼요."),
            ({"condition": "rainy", "precipitation_probability": 60}, "내일은 비가 오겠어요. 강수 확률은 60퍼센트로 예상돼요."),
        ]
        match = SimpleNamespace(entities_list=[])
        for forecast, expected in cases:
            async def call(*args):
                return SimpleNamespace(error=False, data={"forecast_daily": [forecast], "current": {"temperature_unit": "도", "precipitation_unit": "mm"}})
            with self.subTest(forecast=forecast), patch.object(weather, "_recognize", return_value=match), patch.object(weather.llm, "async_get_apis", return_value=[], create=True), patch.object(weather, "async_call_local_tool", call), patch.object(weather, "_forecast_date", return_value=weather.dt_util.now().date() + timedelta(days=1)):
                speech = await weather.async_weather_response(Hass(), SimpleNamespace(text="내일 날씨"), ["assist_weather_a"])
                self.assertEqual(speech, expected)

    async def test_history_missing_device_wording(self):
        class Hass:
            async def async_add_executor_job(self, function, *args):
                return function(*args)

        match = SimpleNamespace(intent=SimpleNamespace(name="KoreanAssistHistoryState"), entities_list=[SimpleNamespace(name="target", value="전등")])
        with patch.object(history, "_recognize", return_value=match), patch.object(history, "corrected_local_targets", return_value=[]):
            speech = await history.async_history_response(Hass(), SimpleNamespace(text="전등 상태"), lambda: [], {})
        self.assertIsInstance(speech, history.HistoryQuestion)
        self.assertIn("기기 이름", speech.speech)
