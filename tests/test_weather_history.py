"""Regression tests for weather timestamps and recent history lookup."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, patch

from custom_components.korean_assist_agent import history, weather
from custom_components.korean_assist_agent.correction import Target
from custom_components.korean_assist_agent.settings import MASTER, SPACING


# Preserve the original forecast and history operation during clarification.
# Related files: weather.py, history.py, conversation.py.
class FollowupTests(IsolatedAsyncioTestCase):
    async def test_weather_location_keeps_tomorrow_and_cancel(self):
        class Hass:
            states = SimpleNamespace(get=lambda entity_id: None)
            async def async_add_executor_job(self, function, *args):
                return function(*args)

        api = SimpleNamespace(id="assist_weather_a", name="Assist Weather: 부산", _entity_id=None)
        registry = SimpleNamespace(async_get=lambda entity_id: None)
        tomorrow = (weather.dt_util.now() + timedelta(days=1)).isoformat()
        call = AsyncMock(return_value=SimpleNamespace(error=False, data={"current": {}, "forecast_daily": [{"datetime": tomorrow, "condition": "sunny"}]}))
        with patch.object(weather.llm, "async_get_apis", return_value=[api]), patch.object(weather.entity_registry, "async_get", return_value=registry), patch.object(weather, "async_call_local_tool", call):
            question = await weather.async_weather_response(Hass(), SimpleNamespace(text="내일 잘못된지역 날씨 어때"), [api.id])
            self.assertIsInstance(question, weather.WeatherQuestion)
            self.assertFalse(question.today)
            self.assertIn("취소", await weather.async_weather_response(Hass(), SimpleNamespace(text="취소"), [api.id], question=question))
            speech = await weather.async_weather_response(Hass(), SimpleNamespace(text="부산"), [api.id], question=question)
            self.assertIn("내일", speech)
            self.assertEqual(call.await_args.args[2], api.id)

    async def test_weather_unresolved_does_not_use_default(self):
        class Hass:
            states = SimpleNamespace(get=lambda entity_id: None)
            async def async_add_executor_job(self, function, *args):
                return function(*args)

        api = SimpleNamespace(id="assist_weather_a", name="Assist Weather: 부산", _entity_id=None)
        call = AsyncMock()
        with patch.object(weather.llm, "async_get_apis", return_value=[api]), patch.object(weather.entity_registry, "async_get", return_value=SimpleNamespace()), patch.object(weather, "async_call_local_tool", call):
            question = await weather.async_weather_response(Hass(), SimpleNamespace(text="내일 없는곳 날씨 어때"), [api.id])
            retry = await weather.async_weather_response(Hass(), SimpleNamespace(text="밖에"), [api.id], question=question)
            self.assertEqual(retry.failures, 1)
            result = await weather.async_weather_response(Hass(), SimpleNamespace(text="없는곳"), [api.id], question=retry)
            self.assertIn("마쳤어요", result)
            call.assert_not_awaited()

    async def test_history_preserves_state_and_candidate_scope(self):
        class Hass:
            states = SimpleNamespace(get=lambda entity_id: SimpleNamespace(domain="light", attributes={}, state="off"))
            async def async_add_executor_job(self, function, *args):
                return function(*args)

        a = Target("name", "light.a", ("조명", "거실 조명"), frozenset({"light"}))
        b = Target("name", "light.b", ("조명", "서재 조명"), frozenset({"light"}))
        outside = Target("name", "light.c", ("다른 등",), frozenset({"light"}))
        finder = AsyncMock(return_value=(None, False))
        with patch.object(history, "_find_change", finder):
            question = await history.async_history_response(Hass(), SimpleNamespace(text="조명 언제 꺼졌어"), lambda: [a, b, outside], {})
            self.assertIsInstance(question, history.HistoryQuestion)
            self.assertEqual(set(question.candidates), {a.identity, b.identity})
            retry = await history.async_history_response(Hass(), SimpleNamespace(text="다른 등"), lambda: [a, b, outside], {}, question=question)
            self.assertEqual(retry.failures, 1)
            finder.assert_not_awaited()
            speech = await history.async_history_response(Hass(), SimpleNamespace(text="거실 조명"), lambda: [a, b, outside], {}, question=question)
            self.assertIn("찾지 못했어요", speech)
            self.assertEqual(finder.await_args.args[2:5], ("light.a", "state", "off"))

    async def test_history_missing_retry_and_cancel(self):
        class Hass:
            async def async_add_executor_job(self, function, *args):
                return function(*args)

        question = await history.async_history_response(Hass(), SimpleNamespace(text="없는 조명 언제 꺼졌어"), lambda: [], {})
        self.assertIsInstance(question, history.HistoryQuestion)
        self.assertIn("취소", await history.async_history_response(Hass(), SimpleNamespace(text="그만"), lambda: [], {}, question=question))
        retry = await history.async_history_response(Hass(), SimpleNamespace(text="없는 스위치"), lambda: [], {}, question=question)
        self.assertEqual(retry.failures, 1)
        result = await history.async_history_response(Hass(), SimpleNamespace(text="또 다른 조명"), lambda: [], {}, question=retry)
        self.assertIn("마쳤어요", result)

class WeatherTimestampTests(TestCase):
    def test_accepts_datetime_and_string(self):
        stamp = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)
        self.assertEqual(weather._forecast_date(stamp), weather._forecast_date(stamp.isoformat()))

    # Preserve the requested date and location in Naver weather requests.
    # Related files: weather.py, sentences/ko/weather/.
    def test_today_and_tomorrow_weather_sentences(self):
        for phrase, intent in (("오늘 부산 날씨 어때", "KoreanAssistTodayWeather"),
                               ("내일 부산 날씨 어때", "KoreanAssistTomorrowWeather")):
            with self.subTest(phrase=phrase):
                match = weather._recognize(phrase)
                self.assertIsNotNone(match)
                self.assertEqual(match.intent.name, intent)
                self.assertEqual({item.name: item.value for item in match.entities_list}["location"], "부산")

        for phrase, location in (("날씨 어때", None), ("부산 날씨 알려줘", "부산"),
                                 ("지금 밖에 날씨 어때", None), ("지금 날씨 어때", None),
                                 ("현재 바깥 날씨 어때", None), ("지금 부산 날씨 어때", "부산")):
            with self.subTest(phrase=phrase):
                match = weather._recognize(phrase)
                self.assertIsNotNone(match)
                self.assertEqual(match.intent.name, "KoreanAssistCurrentWeather")
                slots = {item.name: item.value for item in match.entities_list}
                self.assertEqual(slots.get("location"), location)


class NaverWeatherTests(IsolatedAsyncioTestCase):
    # Combine outdoor actions once and preserve separate air-quality warnings.
    # Related files: weather.py, responses/ko/weather.yaml.
    def test_outdoor_guidance_is_combined(self):
        cases = (
            ({"temperature": 3, "rain_start_time": "15시", "air_quality": {"pm10_grade": "나쁨", "uv_grade": "높음"}},
             "외출할 때 두꺼운 겉옷을 입고 보건용 마스크를 착용하고 우산을 챙겨 주세요.", "자외선이 강하니"),
            ({"temperature": 8, "air_quality": {"pm10_grade": "나쁨"}},
             "외출할 때 코트나 따뜻한 겉옷을 입고 보건용 마스크를 착용해 주세요.", None),
            ({"rain_start_time": "15시", "air_quality": {"pm10_grade": "나쁨"}},
             "외출할 때 보건용 마스크를 착용하고 우산을 챙겨 주세요.", None),
            ({"temperature": 15}, "외출할 때 가벼운 겉옷을 챙겨 주세요.", None),
            ({"air_quality": {"pm10_grade": "나쁨"}}, "외출할 때 보건용 마스크를 착용해 주세요.", None),
            ({"rain_start_time": "15시"}, "외출할 때 우산을 챙겨 주세요.", None),
        )
        for current, expected, warning in cases:
            with self.subTest(current=current):
                speech = weather._naver_speech({"location": "부산", "current": {"condition_text": "흐림", **current}}, True)
                self.assertEqual(speech.count("외출할 때"), 1)
                self.assertIn(expected, speech)
                if warning:
                    self.assertIn(warning, speech)
                    self.assertLess(speech.index(expected), speech.index(warning))
        assist = weather._assist_today_speech({"location": "부산", "current": {"condition": "rainy", "temperature": 3, "temperature_unit": "°C"}})
        self.assertIn("외출할 때 두꺼운 겉옷을 입고 우산을 챙겨 주세요.", assist)
        self.assertEqual(assist.count("외출할 때"), 1)
        no_actions = weather._naver_speech({"current": {"condition_text": "맑음", "air_quality": {"uv_grade": "높음"}}}, True)
        self.assertNotIn("외출할 때", no_actions)
        self.assertIn("자외선이 강하니", no_actions)

    # Recommend clothing by current temperature and umbrellas only for confirmed rain.
    # Related files: weather.py, responses/ko/weather.yaml.
    def test_clothing_boundaries_and_umbrella(self):
        for temperature, expected in ((-3, "두꺼운 겉옷"), (4.9, "두꺼운 겉옷"),
                                      (5, "코트나 따뜻한 겉옷"), (11.9, "코트나 따뜻한 겉옷"),
                                      (12, "가벼운 겉옷"), (19.9, "가벼운 겉옷"),
                                      (20, "얇은 옷"), (27.9, "얇은 옷"), (28, "시원한 옷")):
            for location in ("은평구 불광2동", "부산"):
                with self.subTest(temperature=temperature, location=location):
                    speech = weather._naver_speech({"location": location, "current": {"temperature": temperature, "rain_start_time": "15시"}}, True)
                    self.assertIn(expected, speech)
                    self.assertIn("우산을 챙겨", speech)
        for start in (None, "비안옴", "오늘 비 안옴", "내일 00시"):
            speech = weather._naver_speech({"current": {"temperature": 10, "rain_start_time": start}}, True)
            self.assertNotIn("우산", speech)
        for temperature in (None, "-", "NaN", "Infinity"):
            speech = weather._naver_speech({"current": {"condition_text": "맑음", "temperature": temperature}}, True)
            self.assertNotIn("겉옷", speech)
            self.assertNotIn("옷을 입으세요", speech)
        tomorrow = weather._naver_speech({"tomorrow": {"temp_min": 5, "temp_max": 10}, "current": {"temperature": 1, "rain_start_time": "15시"}}, False)
        self.assertNotIn("우산", tomorrow)
        self.assertNotIn("겉옷", tomorrow)

    # Keep current conditions and air warnings separate from tomorrow.
    # Related files: weather.py, responses/ko/weather.yaml.
    def test_today_details_and_grade_warnings(self):
        data = {"location": "부산", "current": {"condition_text": "맑음", "today_min_temp": -2,
                "today_max_temp": 7, "temperature": 1, "apparent_temperature": -0.5,
                "humidity": 50, "wind_speed": 1.2, "rainfall": 2, "rain_probability": 60,
                "rain_start_time": "15시", "air_quality": {"pm10_grade": "매우 나쁨",
                "pm2_5_grade": "좋음", "ozone_grade": "나쁨", "uv_grade": "매우 높음"}}}
        result = weather._naver_speech(data, True)
        for expected in ("최저 기온은 영하 2도", "최고 기온은 7도", "현재 기온은 1도", "체감 온도는 영하 0.5도",
                         "습도는 50퍼센트", "초속 1.2미터", "시간당 강수량은 2밀리미터", "15시",
                         "부산의 현재 날씨는 맑고, 최저 기온은", "미세먼지는 매우 나쁨", "오존은 나쁨", "자외선은 매우 높음",
                         "보건용 마스크", "오존과 자외선이 높으니"):
            self.assertIn(expected, result)
        self.assertNotIn("초미세먼지는 좋음", result)
        safe = weather._naver_speech({"current": {"wind_speed": 0, "air_quality": {"pm10_grade": "점검중", "ozone_grade": "보통"}}}, True)
        self.assertIn("바람은 거의 불지 않아요", safe)
        self.assertNotIn("마스크", safe)
        self.assertNotIn("실외 활동을 줄여", safe)
        self.assertNotIn("점검중", safe)

    # Apply the same concise criteria to default and explicitly requested locations.
    # Related files: weather.py, responses/ko/weather.yaml.
    def test_current_weather_omits_clear_air_and_dry_precipitation(self):
        for location in ("은평구 불광2동", "부산"):
            for no_rain in ("비안옴", "오늘 비 안옴", None, "내일 00시"):
                with self.subTest(location=location, no_rain=no_rain):
                    data = {"location": location, "current": {"condition_text": "흐림", "rainfall": "0.0",
                            "rain_start_time": no_rain, "rain_probability": 30,
                            "air_quality": {"pm10_grade": "좋음", "pm2_5_grade": "보통", "ozone_grade": "좋음", "uv_grade": "낮음"}}}
                    result = weather._naver_speech(data, True)
                    self.assertEqual(result, f"{location}의 현재 날씨는 흐려요.")
        wet = {"location": "부산", "current": {"rainfall": 1, "rain_start_time": "15시", "rain_probability": 30,
               "air_quality": {"pm10_grade": "나쁨", "uv_grade": "높음"}}}
        result = weather._naver_speech(wet, True)
        for expected in ("강수량은 1밀리미터", "30퍼센트", "15시", "미세먼지는 나쁨", "자외선은 높음"):
            self.assertIn(expected, result)

    # Cover warning combinations and unrecognized weather descriptions.
    # Related files: weather.py, responses/ko/weather.yaml.
    def test_current_condition_and_advice_combinations(self):
        for air, expected, absent in (
            ({"pm10_grade": "높음"}, "보건용 마스크", "실외 활동을 줄여"),
            ({"ozone_grade": "나쁨"}, "오존 농도가 높으니", "자외선이 강하니"),
            ({"uv_grade": "높음"}, "자외선이 강하니", "오존 농도가 높으니"),
            ({"ozone_grade": "나쁨", "uv_grade": "높음"}, "오존과 자외선이 높으니", "오존 농도가 높으니"),
        ):
            with self.subTest(air=air):
                speech = weather._naver_speech({"location": "부산", "current": {"condition": "cloudy", "temperature": 5.3, "air_quality": air}}, True)
                self.assertIn("부산의 현재 날씨는 흐리고, 현재 기온은 5.3도예요.", speech)
                self.assertIn(expected, speech)
                self.assertNotIn(absent, speech)
        fallback = weather._naver_speech({"location": "부산", "current": {"condition_text": "특이한 날씨", "temperature": 2}}, True)
        self.assertIn("부산의 현재 날씨는 특이한 날씨 상태예요. 현재 기온은 2도예요.", fallback)

    # Combine available tomorrow values without using current air quality.
    # Related files: weather.py, responses/ko/weather.yaml.
    def test_tomorrow_summary_and_partial_values(self):
        stamp = (weather.dt_util.now() + timedelta(days=1)).isoformat()
        data = {"location": "부산", "tomorrow": {"state_am": "맑음", "state_pm": "흐림", "temp_min": "-2.0", "temp_max": 7},
                "forecast": [{"date": stamp, "rain_rate_am": 20, "rain_rate_pm": 60}],
                "current": {"air_quality": {"pm10_grade": "나쁨"}}}
        self.assertEqual(weather._naver_speech(data, False),
                         "부산의 내일은 오전에 맑고 오후에는 흐리겠어요. 기온은 최저 영하 2도에서 최고 7도로 예상돼요.")
        partial = {"tomorrow": {"state_pm": "비", "temp_min": "-0.5", "temp_max": "-"}}
        self.assertEqual(weather._naver_speech(partial, False),
                         "내일은 오후에 비가 오겠어요. 최저 기온은 영하 0.5도로 예상돼요.")
        unusual = {"tomorrow": {"state_am": "소낙 눈", "temp_min": 0}}
        self.assertEqual(weather._naver_speech(unusual, False),
                         "내일은 오전에 소낙 눈 예보가 있어요. 최저 기온은 0도로 예상돼요.")
        self.assertEqual(weather._naver_speech({"tomorrow": {"temp_min": "-"}}, False), "내일 날씨 정보를 확인할 수 없어요.")

    # Combine identical periods and suppress rain probabilities without rain.
    # Related files: weather.py, responses/ko/weather.yaml.
    def test_tomorrow_matching_periods_and_rain(self):
        stamp = (weather.dt_util.now() + timedelta(days=1)).isoformat()
        def speak(am, pm, rain_am, rain_pm):
            return weather._naver_speech({"tomorrow": {"state_am": am, "state_pm": pm},
                "forecast": [{"date": stamp, "rain_rate_am": rain_am, "rain_rate_pm": rain_pm}]}, False)
        self.assertEqual(speak("맑음", "맑음", 20, 20), "내일은 맑겠어요.")
        self.assertEqual(speak("비", "비", 60, "60"), "내일은 비가 오겠어요. 강수 확률은 60퍼센트예요.")
        self.assertEqual(speak("흐림", "소나기", 20, 60), "내일은 오전에 흐리고 오후에는 소나기가 오겠어요. 강수 확률은 오전 20퍼센트, 오후 60퍼센트예요.")
        self.assertIn("강수 확률은 40퍼센트", speak("비 또는 눈", "비 또는 눈", 40, 40))
        self.assertIn("오후 강수 확률은 60퍼센트", speak(None, "비", None, 60))
        self.assertNotIn("강수 확률", speak("눈", None, 30, 40))
        self.assertEqual(speak("안개", "안개", None, None), "내일은 안개 예보예요.")

    async def test_naver_location_and_day_do_not_mix_values(self):
        class Hass:
            async def async_add_executor_job(self, function, *args):
                return function(*args)

        now = weather.dt_util.now()
        forecast_date = (now + timedelta(days=1)).isoformat()
        data = {"location": "부산", "current": {"temperature": 10, "rain_start_time": "15시",
                "rain_probability": 70, "rainfall": 2, "air_quality": {"pm10_grade": "좋음", "ozone_grade": "보통", "uv_grade": "낮음"}},
                "tomorrow": {"state_am": "맑음", "temp_max": 20},
                "forecast": [{"date": forecast_date, "rain_rate_am": 30}]}
        call = AsyncMock(return_value=SimpleNamespace(error=False, data=data))
        with patch.object(weather, "async_call_local_tool", call):
            today = await weather.async_weather_response(Hass(), SimpleNamespace(text="오늘 부산 날씨 어때"), ["naver_weather_entry"])
            tomorrow = await weather.async_weather_response(Hass(), SimpleNamespace(text="내일 부산 날씨 어때"), ["naver_weather_entry"])
        self.assertEqual(call.await_args.args[3:], ("naver_weather__get_weather", {"location": "부산"}))
        self.assertIn("현재 기온은 10도", today)
        self.assertIn("비 시작 시간은 15시", today)
        self.assertNotIn("미세먼지", today)
        self.assertNotIn("최고 기온은 20도", today)
        self.assertIn("최고 기온은 20도", tomorrow)
        self.assertNotIn("강수 확률", tomorrow)
        self.assertNotIn("현재 기온", tomorrow)
        self.assertNotIn("미세먼지", tomorrow)

    async def test_conflicting_providers_are_not_called(self):
        class Hass:
            async def async_add_executor_job(self, function, *args):
                return function(*args)

        call = AsyncMock()
        with patch.object(weather, "async_call_local_tool", call):
            result = await weather.async_weather_response(Hass(), SimpleNamespace(text="내일 날씨 어때"), ["naver_weather_a", "assist_weather_a"])
        self.assertEqual(result, "날씨 제공자 설정을 확인해 주세요.")
        call.assert_not_awaited()


# Verify only supported Assist Weather values contribute to today's advice.
# Related files: weather.py, responses/ko/weather.yaml.
class AssistCurrentWeatherTests(IsolatedAsyncioTestCase):
    def test_units_rain_and_missing_information(self):
        for condition, temperature, unit, expected in (
            ("rainy", 5, "°C", "코트나 따뜻한 겉옷"),
            ("sunny", 50, "°F", "코트나 따뜻한 겉옷"),
            ("snowy-rainy", 28, "°C", "시원한 옷"),
        ):
            with self.subTest(condition=condition, temperature=temperature, unit=unit):
                speech = weather._assist_today_speech({"location": "부산", "current": {"condition": condition,
                    "temperature": temperature, "temperature_unit": unit, "wind_speed": 36,
                    "wind_speed_unit": "km/h", "humidity": 50}, "forecast_daily": []})
                self.assertIn("부산의 현재 날씨는", speech)
                self.assertIn(expected, speech)
                self.assertIn("초속 10미터", speech)
                self.assertIn("습도는 50퍼센트", speech)
                self.assertEqual("우산을 챙겨" in speech, condition in weather._RAIN)
        unknown = weather._assist_today_speech({"current": {"condition": "sunny", "temperature": 40,
            "temperature_unit": "unknown", "wind_speed": 3}, "forecast_daily": []})
        self.assertNotIn("기온", unknown)
        self.assertNotIn("옷을", unknown)
        self.assertNotIn("초속", unknown)
        self.assertNotIn("우산", unknown)
        self.assertNotIn("강수 확률", unknown)

    async def test_today_routes_to_assist_tool(self):
        class Hass:
            async def async_add_executor_job(self, function, *args):
                return function(*args)

        match = SimpleNamespace(intent=SimpleNamespace(name="KoreanAssistCurrentWeather"), entities_list=[])
        call = AsyncMock(return_value=SimpleNamespace(error=False, data={"location": "집",
            "current": {"condition": "rainy", "temperature": 4, "temperature_unit": "°C"}, "forecast_daily": []}))
        with patch.object(weather, "_recognize", return_value=match), patch.object(weather.llm, "async_get_apis", return_value=[], create=True), patch.object(weather, "async_call_local_tool", call):
            speech = await weather.async_weather_response(Hass(), SimpleNamespace(text="날씨 어때"), ["assist_weather_home"])
        self.assertIn("두꺼운 겉옷", speech)
        self.assertIn("우산을 챙겨", speech)
        self.assertEqual(call.await_args.args[3:], ("assist_weather__get_weather", {}))


class HistoryTests(IsolatedAsyncioTestCase):
    # Keep detected and cleared questions scoped to motion/presence sensors.
    # Related files: history.py, sentences/ko/history/, responses/ko/history.yaml.
    async def test_motion_presence_history_detection_and_clear(self):
        class Hass:
            def __init__(self, kind):
                self.states = SimpleNamespace(get=lambda entity_id: SimpleNamespace(domain="binary_sensor", attributes={"device_class": kind}))

            async def async_add_executor_job(self, function, *args):
                return function(*args)

        target = Target("name", "binary_sensor.test", ("서재 센서",), frozenset({"binary_sensor"}))
        for kind in ("motion", "moving", "presence", "occupancy", "moisture", "smoke", "gas", "vibration", "sound"):
            for text, wanted in (("서재 센서 언제 감지됐어", "on"), ("서재 센서 감지가 언제 해제됐어", "off")):
                with self.subTest(kind=kind, text=text):
                    lookup = AsyncMock(return_value=(None, False))
                    with patch.object(history, "_find_change", lookup):
                        result = await history.async_history_response(Hass(kind), SimpleNamespace(text=text), lambda: [target], {})
                    self.assertEqual(result, "최근 7일 동안 기록된 해당 상태 변화를 찾지 못했어요.")
                    self.assertEqual(lookup.await_args.args[4], wanted)
                    self.assertEqual(lookup.await_args.args[5], {"on", "off"})

        lookup = AsyncMock()
        with patch.object(history, "_find_change", lookup):
            result = await history.async_history_response(Hass("door"), SimpleNamespace(text="서재 센서 언제 감지됐어"), lambda: [target], {})
        self.assertEqual(result, "해당 기기는 지원되는 감지 센서가 아니에요.")
        lookup.assert_not_awaited()

        for text, kind in (("서재 센서 언제 모션 감지 됐어", "motion"),
                           ("서재 센서 언제 모션 감지했어", "motion"),
                           ("서재 센서 언제 모션 감지 했어", "motion"),
                           ("서재 센서 언제 누수 감지했어", "moisture")):
            lookup = AsyncMock(return_value=(None, False))
            with self.subTest(text=text), patch.object(history, "_find_change", lookup):
                result = await history.async_history_response(Hass(kind), SimpleNamespace(text=text), lambda: [target], {})
            self.assertEqual(result, "최근 7일 동안 기록된 해당 상태 변화를 찾지 못했어요.")
            self.assertEqual(lookup.await_args.args[4], "on")

        lookup = AsyncMock()
        with patch.object(history, "_find_change", lookup):
            result = await history.async_history_response(Hass("motion"), SimpleNamespace(text="서재 센서 언제 누수 감지했어"), lambda: [target], {})
        self.assertEqual(result, "말씀하신 감지 유형이 해당 센서와 일치하지 않아요.")
        lookup.assert_not_awaited()

    # Check named person queries and keep named zones out of the supported states.
    # Related files: history.py, sentences/ko/history/, responses/ko/history.yaml.
    async def test_person_history_home_and_away(self):
        class Hass:
            states = SimpleNamespace(get=lambda entity_id: SimpleNamespace(domain="person", attributes={}))

            async def async_add_executor_job(self, function, *args):
                return function(*args)

        target = Target("name", "person.test", ("철수",), frozenset({"person"}))
        for text, wanted in (("철수 언제 집에 왔어", "home"), ("철수 언제 나갔어", "not_home")):
            with self.subTest(text=text):
                lookup = AsyncMock(return_value=(None, False))
                with patch.object(history, "_find_change", lookup):
                    result = await history.async_history_response(Hass(), SimpleNamespace(text=text), lambda: [target], {})
                self.assertEqual(result, "최근 7일 동안 기록된 해당 상태 변화를 찾지 못했어요.")
                self.assertEqual(lookup.await_args.args[4], wanted)
                self.assertEqual(lookup.await_args.args[5], {"home", "not_home"})

    # Limit phonetic corrections to one exposed opening target.
    # Related files: history.py, conversation.py.
    async def test_misheard_close_requires_enabled_unique_opening_target(self):
        class Hass:
            def __init__(self, state):
                self.states = SimpleNamespace(get=lambda entity_id: state)

            async def async_add_executor_job(self, function, *args):
                return function(*args)

        cover = Target("name", "cover.blind", ("우측 블라인드",), frozenset({"cover"}))
        state = SimpleNamespace(domain="cover", attributes={"device_class": "blind"})
        for ending in ("다쳤어", "다혔어"):
            with self.subTest(ending=ending):
                lookup = AsyncMock(return_value=(None, False))
                diagnostic = []
                with patch.object(history, "_find_change", lookup):
                    result = await history.async_history_response(
                        Hass(state), SimpleNamespace(text=f"우측 블라인드 언제 {ending}"),
                        lambda: [cover], {MASTER: True, SPACING: True}, diagnostic,
                    )
                self.assertEqual(result, "최근 7일 동안 기록된 해당 상태 변화를 찾지 못했어요.")
                self.assertEqual(lookup.await_args.args[4], "closed")
                self.assertEqual(diagnostic[0]["reason"], "accepted")

        # Correct the target and closing verb together, respecting the name setting.
        # Related files: history.py, local_tools.py.
        lookup = AsyncMock(return_value=(None, False))
        with patch.object(history, "_find_change", lookup):
            result = await history.async_history_response(
                Hass(state), SimpleNamespace(text="우측 블라인더 언제 다쳤어"),
                lambda: [cover], {MASTER: True, SPACING: True, "name_correction": True},
            )
        self.assertEqual(result, "최근 7일 동안 기록된 해당 상태 변화를 찾지 못했어요.")
        lookup.assert_awaited_once()

        for target_list, state_value, options, expected in (
            ([cover], state, {MASTER: False, SPACING: True}, None),
            ([cover], state, {MASTER: True, SPACING: False}, None),
            ([cover, Target("name", "cover.other", ("우측 블라인드",), frozenset({"cover"}))], state, {MASTER: True}, "해당하는 기기가 여러 대예요. 구역과 기기 이름을 함께 말해 주세요."),
            ([cover], SimpleNamespace(domain="binary_sensor", attributes={"device_class": "motion"}), {MASTER: True}, None),
        ):
            lookup = AsyncMock()
            with patch.object(history, "_find_change", lookup):
                result = await history.async_history_response(
                    Hass(state_value), SimpleNamespace(text="우측 블라인드 언제 다쳤어"),
                    lambda: target_list, options,
                )
            self.assertEqual(result, expected)
            lookup.assert_not_awaited()

    def test_korean_utterances(self):
        for phrase in (
            "보일러 마지막으로 상태가 언제 바뀌었어",
            "현관문 마지막으로 언제 닫혔어",
            "보일러 마지막으로 언제 끊겼어",
            "보일러 마지막으로 언제 다시 연결됐어",
            "보일러 마지막으로 상태 바뀐 게 언제야",
            "서재 등 언제 꺼졌어",
            "서재 등이 언제 켜졌나요",
            "현관문 언제 열렸어",
            "현관문 마지막으로 닫힌 게 언제야",
            "보일러 상태가 언제 바뀌었어",
            "보일러 언제 끊겼어",
            "보일러 언제 다시 연결됐어",
        ):
            with self.subTest(phrase=phrase):
                self.assertIsNotNone(history._recognize(phrase))

    def test_short_questions_preserve_target_and_operation(self):
        for phrase, expected_target, expected_state in (
            ("서재 등 언제 꺼졌어", "서재 등", "off"),
            ("서재 등 꺼진 게 언제야", "서재 등", "off"),
            ("현관문 마지막으로 열린 게 언제야", "현관문", "on"),
        ):
            with self.subTest(phrase=phrase):
                match = history._recognize(phrase)
                self.assertIsNotNone(match)
                slots = {item.name: item.value for item in match.entities_list}
                self.assertEqual(slots["target"], expected_target)
                self.assertEqual(history._wanted_state(phrase, SimpleNamespace(domain="binary_sensor")), expected_state)

    def test_ordinary_state_and_control_are_not_history(self):
        for phrase in ("서재 등 꺼졌어", "서재 등 꺼줘", "현관문 열어줘", "서재 등 켜져 있어"):
            with self.subTest(phrase=phrase):
                self.assertIsNone(history._recognize(phrase))

    async def test_reports_latest_state_change_across_unknown_gap(self):
        now = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
        async def call(*args):
            return SimpleNamespace(error=False, data={
                "initial_state": {"state": "off"},
                "changes": [
                    {"state": "on", "at": "first"},
                    {"state": "on", "at": "attribute"},
                    {"state": "unavailable", "at": "disconnected"},
                    {"state": "off", "at": "reconnected"},
                ], "truncated": False,
            })
        with patch.object(history.dt_util, "utcnow", return_value=now), patch.object(history, "async_call_local_tool", call):
            found, incomplete = await history._find_change(None, None, "switch.test", "state", None, {"on", "off"})
        self.assertFalse(incomplete)
        self.assertEqual(found["at"], "reconnected")
        self.assertTrue(found["uncertain"])

    # Check the gap both within one response and across day boundaries.
    # Related files: history.py, responses/ko/history.yaml.
    async def test_state_gap_across_windows_uses_first_confirmed_state(self):
        now = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
        calls = []
        async def call(hass, request, provider, tool, args):
            calls.append(args)
            if len(calls) == 1:
                return SimpleNamespace(error=False, data={"initial_state": {"state": "unknown"},
                    "changes": [{"state": "closed", "at": "first_confirmed"},
                                {"state": "unavailable", "at": "lost_again"},
                                {"state": "closed", "at": "second_confirmed"}], "truncated": False})
            return SimpleNamespace(error=False, data={"initial_state": {"state": "open"},
                "changes": [{"state": "unavailable", "at": "lost"}], "truncated": False})
        with patch.object(history.dt_util, "utcnow", return_value=now), patch.object(history, "async_call_local_tool", call):
            found, incomplete = await history._find_change(None, None, "cover.test", "state", "closed", {"open", "closed"})
        self.assertFalse(incomplete)
        self.assertEqual(found["at"], "first_confirmed")
        self.assertTrue(found["uncertain"])

    async def test_direct_transition_remains_exact(self):
        now = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
        async def call(*args):
            return SimpleNamespace(error=False, data={"initial_state": {"state": "open"},
                "changes": [{"state": "closed", "at": "direct"}], "truncated": False})
        with patch.object(history.dt_util, "utcnow", return_value=now), patch.object(history, "async_call_local_tool", call):
            found, incomplete = await history._find_change(None, None, "cover.test", "state", "closed", {"open", "closed"})
        self.assertFalse(incomplete)
        self.assertEqual(found["at"], "direct")
        self.assertFalse(found["uncertain"])

    async def test_split_truncated_window_and_search_newest_first(self):
        now = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
        calls = []
        async def call(hass, request, provider, tool, args):
            start = datetime.fromisoformat(args["start_time"])
            end = datetime.fromisoformat(args["end_time"])
            calls.append((start, end))
            truncated = end - start > timedelta(hours=12)
            return SimpleNamespace(error=False, data={
                "initial_state": {"state": "on"},
                "changes": [{"state": "off", "at": "latest"}], "truncated": truncated,
            })
        with patch.object(history.dt_util, "utcnow", return_value=now), patch.object(history, "async_call_local_tool", call):
            found, incomplete = await history._find_change(None, None, "switch.test", "state", "off", {"on", "off"})
        self.assertFalse(incomplete)
        self.assertEqual(found["at"], "latest")
        self.assertEqual(calls[1][1], now)

    async def test_connectivity_events_ignore_unknown(self):
        now = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
        async def call(*args):
            return SimpleNamespace(error=False, data={
                "initial_state": {"state": "on"},
                "changes": [
                    {"state": "unavailable", "at": "lost"},
                    {"state": "unknown", "at": "unknown"},
                    {"state": "off", "at": "not_recovery"},
                    {"state": "unavailable", "at": "lost_again"},
                    {"state": "on", "at": "restored"},
                ], "truncated": False,
            })
        with patch.object(history.dt_util, "utcnow", return_value=now), patch.object(history, "async_call_local_tool", call):
            disconnect, _ = await history._find_change(None, None, "sensor.test", "disconnect", None, set())
            reconnect, _ = await history._find_change(None, None, "sensor.test", "reconnect", None, set())
        self.assertEqual(disconnect["at"], "lost_again")
        self.assertEqual(reconnect["at"], "restored")
