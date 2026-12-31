"""Handle local weather forecasts. Related files: conversation.py, local_tools.py, sentences/ko/weather/."""

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from functools import cache
from pathlib import Path

import yaml
from hassil import Intents, recognize
from homeassistant.helpers import entity_registry, llm
from homeassistant.util import dt as dt_util

# Measure fixed stages without request values. Related file: performance.py.
from .performance import recognize_local, timed
from .local_tools import async_call_local_tool
from .responses import load_responses, response

_LOGGER = logging.getLogger(__name__)
_SENTENCES = Path(__file__).parent / "sentences" / "ko" / "weather" / "KoreanAssistTomorrowWeather.yaml"
_RAIN = {"rainy", "pouring", "lightning-rainy", "snowy-rainy"}


# Keep the requested forecast period while clarifying a provider location.
# Related files: conversation.py, responses/ko/weather.yaml.
@dataclass(frozen=True)
class WeatherQuestion:
    speech: str
    today: bool
    candidates: tuple[str, ...] = ()
    failures: int = 0


@cache
def _intents():
    with _SENTENCES.open(encoding="utf-8") as file:
        return Intents.from_dict(yaml.safe_load(file))


def _recognize(text):
    return recognize(text, _intents())


# Accept both HA datetime objects and serialized timestamps. Related file: tests/test_weather_history.py.
def _forecast_date(value):
    if isinstance(value, datetime):
        return dt_util.as_local(value).date()
    if isinstance(value, str) and (parsed := dt_util.parse_datetime(value)):
        return dt_util.as_local(parsed).date()
    return None


async def async_matches_weather(hass, text):
    """Recognize local weather requests for LLM priority routing."""
    return await recognize_local(hass, "recognition_weather", _recognize, text) is not None


# Format tomorrow's Celsius temperatures without implying missing values.
# Related files: responses/ko/weather.yaml, tests/test_weather_history.py.
def _naver_degrees(value):
    try:
        number = Decimal(str(value).strip())
        if not number.is_finite():
            return None
    except (InvalidOperation, ValueError):
        return None
    magnitude = format(abs(number).normalize(), "f")
    return response("weather", "naver_degrees", value=magnitude, sign="영하 " if number < 0 else "")


# Combine the separately reported morning and afternoon forecasts.
# Related files: responses/ko/weather.yaml, tests/test_weather_history.py.
def _naver_tomorrow_speech(data, valid):
    tomorrow = data.get("tomorrow") or {}
    location = data.get("location")
    prefix = response("weather", "naver_tomorrow_place", location=location) if valid(location) else response("weather", "naver_tomorrow_default")
    parts = []
    catalog = load_responses()["weather"]
    am, pm = tomorrow.get("state_am"), tomorrow.get("state_pm")
    # Summarize matching periods and announce probabilities only for rain forecasts.
    # Related files: responses/ko/weather.yaml, tests/test_weather_history.py.
    if valid(am) and valid(pm) and str(am).strip() == str(pm).strip():
        value = str(am).strip()
        ending = catalog.get(f"naver_condition_end_{value}")
        parts.append(response("weather", "naver_same_condition" if ending else "naver_same_condition_raw", prefix=prefix, value=ending or value))
    elif valid(am) and valid(pm):
        connector = catalog.get(f"naver_condition_join_{am}")
        ending = catalog.get(f"naver_condition_end_{pm}")
        if connector and ending:
            parts.append(response("weather", "naver_both_conditions", prefix=prefix, am=connector, pm=ending))
        else:
            parts.append(response("weather", "naver_both_conditions_raw", prefix=prefix, am=am, pm=pm))
    elif valid(am) or valid(pm):
        value, period = (am, "오전") if valid(am) else (pm, "오후")
        ending = catalog.get(f"naver_condition_end_{value}")
        key = "naver_one_condition" if ending else "naver_one_condition_raw"
        parts.append(response("weather", key, prefix=prefix, period=period, value=ending or value))

    low = _naver_degrees(tomorrow.get("temp_min"))
    high = _naver_degrees(tomorrow.get("temp_max"))
    if low and high:
        parts.append(response("weather", "naver_temperature_range", low=low, high=high))
    elif low or high:
        parts.append(response("weather", "naver_temperature_one", kind="최저" if low else "최고", value=low or high))

    date = dt_util.now().date() + timedelta(days=1)
    forecast = next((item for item in data.get("forecast", []) if _forecast_date(item.get("date")) == date), {})
    rain_am, rain_pm = forecast.get("rain_rate_am"), forecast.get("rain_rate_pm")
    rain_expected = any(valid(value) and ("비" in str(value) or "소나기" in str(value))
                        for value in (am, pm))
    if rain_expected:
        if valid(rain_am) and valid(rain_pm):
            try:
                equal_rain = Decimal(str(rain_am).strip()) == Decimal(str(rain_pm).strip())
            except InvalidOperation:
                equal_rain = str(rain_am).strip() == str(rain_pm).strip()
            if equal_rain:
                parts.append(response("weather", "naver_rain_same", value=rain_am))
            else:
                parts.append(response("weather", "naver_rain_both", am=rain_am, pm=rain_pm))
        elif valid(rain_am) or valid(rain_pm):
            parts.append(response("weather", "naver_rain_one", period="오전" if valid(rain_am) else "오후", value=rain_am if valid(rain_am) else rain_pm))
    if not parts:
        return response("weather", "naver_missing", day="내일")
    if not (valid(am) or valid(pm)):
        parts.insert(0, response("weather", "naver_location", location=location, day="내일") if valid(location) else response("weather", "naver_tomorrow_intro"))
    return " ".join(parts)


# Join current weather and validated air-quality grades from Naver.
# Related files: responses/ko/weather.yaml, tests/test_weather_history.py.
def _naver_today_speech(data, valid, observed_rain=False):
    parts = []
    location = data.get("location")
    current = data.get("current") or {}
    condition = current.get("condition_text")
    condition_code = current.get("condition")
    values = []
    for key, template in (("today_min_temp", "naver_today_low"), ("today_max_temp", "naver_today_high"),
                          ("temperature", "naver_today_current"), ("apparent_temperature", "naver_today_apparent")):
        degrees = _naver_degrees(current.get(key))
        if degrees:
            values.append(response("weather", template, value=degrees))
    humidity = current.get("humidity")
    if valid(humidity):
        values.append(response("weather", "naver_humidity", value=humidity))
    # Connect recognizable conditions to measurements, with a safe text fallback.
    # Related files: responses/ko/weather.yaml, tests/test_weather_history.py.
    catalog = load_responses()["weather"]
    key = str(condition_code).strip().lower() if valid(condition_code) else ""
    if f"naver_now_join_{key}" not in catalog and valid(condition):
        key = str(condition).strip().replace(" ", "")
    join = catalog.get(f"naver_now_join_{key}")
    end = catalog.get(f"naver_now_end_{key}")
    if join and end:
        prefix = response("weather", "naver_current_prefix_location", location=location) if valid(location) else response("weather", "naver_current_prefix")
        parts.append(response("weather", "naver_current_join", prefix=prefix, condition=join, values=", ".join(values)) if values
                     else response("weather", "naver_current_end", prefix=prefix, condition=end))
    elif valid(condition):
        parts.append(response("weather", "naver_current_location_condition", location=location, value=condition) if valid(location)
                     else response("weather", "naver_condition", value=condition))
        if values:
            parts.append(response("weather", "naver_today_values", values=", ".join(values)))
    elif values:
        parts.append(response("weather", "naver_today_values", values=", ".join(values)))
    wind = current.get("wind_speed")
    try:
        speed = Decimal(str(wind))
        if speed.is_finite() and speed >= 0:
            parts.append(response("weather", "naver_wind_calm") if speed == 0 else response("weather", "naver_wind", value=format(speed.normalize(), "f")))
    except (InvalidOperation, ValueError):
        pass
    # Suppress zero rainfall and probabilities without a confirmed rain start today.
    # Related files: responses/ko/weather.yaml, tests/test_weather_history.py.
    rainfall = current.get("rainfall")
    try:
        amount = Decimal(str(rainfall))
        if amount.is_finite() and amount > 0:
            parts.append(response("weather", "naver_rainfall", value=rainfall))
    except (InvalidOperation, ValueError):
        pass
    rain_start = current.get("rain_start_time")
    normalized_start = "".join(str(rain_start or "").split())
    has_rain_today = valid(rain_start) and "비안옴" not in normalized_start and "내일" not in normalized_start
    if has_rain_today:
        if valid(current.get("rain_probability")):
            parts.append(response("weather", "naver_probability", value=current["rain_probability"]))
        parts.append(response("weather", "naver_rain_start", value=rain_start))
    air = current.get("air_quality") or {}
    normalize = lambda key: "".join(str(air.get(key) or "").split())
    dust, fine, ozone, uv = (normalize(key) for key in ("pm10_grade", "pm2_5_grade", "ozone_grade", "uv_grade"))
    bad = {"나쁨", "매우나쁨", "높음", "매우높음", "위험"}
    uv_bad = {"높음", "매우높음", "위험", "나쁨", "매우나쁨"}
    display = {"매우나쁨": "매우 나쁨", "매우높음": "매우 높음"}
    air_parts = []
    for grade, allowed, template in ((dust, bad, "naver_air_pm10"), (fine, bad, "naver_air_pm25"),
                                     (ozone, bad, "naver_air_ozone"), (uv, uv_bad, "naver_air_uv")):
        if grade in allowed:
            air_parts.append(response("weather", template, value=display.get(grade, grade)))
    if air_parts:
        parts.append(response("weather", "naver_air_summary", values=", ".join(air_parts)))
    warning = None
    if ozone in bad and uv in uv_bad:
        warning = "naver_ozone_uv_advice"
    elif ozone in bad:
        warning = "naver_ozone_advice"
    elif uv in uv_bad:
        warning = "naver_uv_advice"
    if not parts:
        return response("weather", "naver_missing", day="오늘")
    # Combine clothing, mask, and umbrella guidance in one outdoor sentence.
    # Related files: responses/ko/weather.yaml, tests/test_weather_history.py.
    actions = []
    try:
        temperature = Decimal(str(current.get("temperature")))
        if temperature.is_finite():
            if temperature < 5:
                key = "naver_clothing_cold"
            elif temperature < 12:
                key = "naver_clothing_coat"
            elif temperature < 20:
                key = "naver_clothing_light_jacket"
            elif temperature < 28:
                key = "naver_clothing_light"
            else:
                key = "naver_clothing_cool"
            actions.append(key)
    except (InvalidOperation, ValueError):
        pass
    if dust in bad or fine in bad:
        actions.append("naver_outdoor_mask")
    if has_rain_today or observed_rain:
        actions.append("naver_outdoor_umbrella")
    if actions:
        phrases = [response("weather", f"{action}_join") for action in actions[:-1]]
        phrases.append(response("weather", f"{actions[-1]}_end"))
        parts.append(response("weather", "naver_outdoor_summary", actions=" ".join(phrases)))
    if warning:
        parts.append(response("weather", warning))
    if valid(location) and not (valid(condition) or (join and end)):
        parts.insert(0, response("weather", "naver_current_location", location=location))
    return " ".join(parts)


# Keep today and tomorrow information in separate responses.
# Related files: responses/ko/weather.yaml, tests/test_weather_history.py.
def _naver_speech(data, today, observed_rain=False):
    def valid(value):
        return value is not None and str(value).strip() not in ("", "-", "데이터 없음", "점검중")
    return _naver_today_speech(data, valid, observed_rain) if today else _naver_tomorrow_speech(data, valid)


# Convert supported Assist Weather units before reusing current-weather speech.
# Related files: responses/ko/weather.yaml, tests/test_weather_history.py.
def _assist_today_speech(data):
    current = data.get("current") or {}
    unit = str(current.get("temperature_unit") or "").strip()

    def celsius(value):
        try:
            number = Decimal(str(value))
            if not number.is_finite() or unit not in ("°C", "°F"):
                return None
            return number if unit == "°C" else ((number - 32) * 5 / 9).quantize(Decimal("0.1"))
        except (InvalidOperation, ValueError):
            return None

    converted = {"condition": current.get("condition"), "temperature": celsius(current.get("temperature"))}
    try:
        humidity = Decimal(str(current.get("humidity")))
        if humidity.is_finite() and 0 <= humidity <= 100:
            converted["humidity"] = format(humidity.normalize(), "f")
    except (InvalidOperation, ValueError):
        pass
    factors = {"m/s": Decimal("1"), "km/h": Decimal("0.2777777778"), "mph": Decimal("0.44704"),
               "kn": Decimal("0.5144444444"), "ft/s": Decimal("0.3048")}
    wind_unit = current.get("wind_speed_unit")
    try:
        speed = Decimal(str(current.get("wind_speed")))
        if speed.is_finite() and speed >= 0 and wind_unit in factors:
            converted["wind_speed"] = (speed * factors[wind_unit]).quantize(Decimal("0.1"))
    except (InvalidOperation, ValueError):
        pass
    today = dt_util.now().date()
    forecast = next((item for item in data.get("forecast_daily", []) if _forecast_date(item.get("datetime")) == today), {})
    converted["today_min_temp"] = celsius(forecast.get("templow"))
    converted["today_max_temp"] = celsius(forecast.get("temperature"))
    return _naver_speech({"location": data.get("location"), "current": converted}, True,
                         observed_rain=current.get("condition") in _RAIN)


# Match provider labels and entity aliases before invoking the weather tool.
# Related files: config_flow.py, local_tools.py.
# Include executor waits and execution. Related file: performance.py.
@timed("route_weather")
async def async_weather_response(hass, request, providers, default_provider=None, question=None):
    if question is None:
        match = await recognize_local(hass, "recognition_weather", _recognize, request.text)
        if match is None:
            return None
        slots = {entity.name: entity.value for entity in match.entities_list}
        location = slots.get("location")
        today = getattr(getattr(match, "intent", None), "name", "") in ("KoreanAssistTodayWeather", "KoreanAssistCurrentWeather")
    else:
        text = request.text.strip()
        await hass.async_add_executor_job(load_responses)
        if text in ("취소", "그만", "아니", "됐어", "그만해"):
            return response("weather", "conversation_cancelled")
        if await recognize_local(hass, "recognition_weather", _recognize, text) is not None:
            return await async_weather_response(hass, request, providers, default_provider)
        if re.search(r"(?:켜|꺼|열어|닫아|틀어|멈춰|알려|보여)(?:\s*(?:줘|주세요|줄래))?$", text):
            return None
        location, today = text, question.today
    await hass.async_add_executor_job(load_responses)
    weather_providers = [item for item in providers if isinstance(item, str) and item.startswith("assist_weather_")]
    # Pass the spoken location directly to the separately registered Naver API.
    # Related files: config_flow.py, responses/ko/weather.yaml.
    naver_providers = [item for item in providers if isinstance(item, str) and item.startswith("naver_weather_")]
    if not weather_providers and not naver_providers:
        return None
    if question is not None and (naver_providers or not weather_providers):
        return response("weather", "tool_error")
    if location in ("바깥", "밖", "밖에"):
        if question is not None:
            if question.failures:
                return response("weather", "conversation_failed")
            return WeatherQuestion(response("weather", "ask_location"), today, question.candidates, 1)
        location = None
    if naver_providers:
        if weather_providers or len(naver_providers) != 1:
            return response("weather", "provider_conflict")
        try:
            result = await async_call_local_tool(hass, request, naver_providers[0], "naver_weather__get_weather", {"location": location} if location else {})
            return response("weather", "tool_error") if result.error else _naver_speech(result.data, today)
        except Exception as error:
            _LOGGER.warning("Local Naver weather tool failed (%s)", type(error).__name__)
            return response("weather", "tool_error")
    available = {api.id: api for api in llm.async_get_apis(hass)}
    selected = [default_provider] if default_provider in weather_providers else weather_providers[:1] if len(weather_providers) == 1 else []
    if location:
        query = "".join(location.split()).casefold()
        registry = entity_registry.async_get(hass)
        selected = []
        for provider in weather_providers:
            if question is not None and question.candidates and provider not in question.candidates:
                continue
            api = available.get(provider)
            entity_id = getattr(api, "_entity_id", None)
            state = hass.states.get(entity_id) if entity_id else None
            entry = registry.async_get(entity_id) if entity_id else None
            labels = [getattr(api, "name", "").removeprefix("Assist Weather: ")]
            if state:
                labels.append(state.name)
            if entry:
                labels.extend(entry.aliases)
            if any(query == "".join(label.split()).casefold() for label in labels if label):
                selected.append(provider)
        if len(selected) != 1:
            if question is not None and question.failures:
                return response("weather", "conversation_failed")
            choices = question.candidates if question is not None and question.candidates else tuple(selected) if len(selected) > 1 else ()
            key = "ask_ambiguous" if len(selected) > 1 else "ask_location"
            return WeatherQuestion(response("weather", key), today, choices, 1 if question is not None else 0)
    if not selected:
        return response("weather", "default_missing")
    try:
        result = await async_call_local_tool(hass, request, selected[0], "assist_weather__get_weather", {})
        if result.error:
            return response("weather", "tool_error")
        if today:
            return _assist_today_speech(result.data)
        tomorrow = dt_util.now().date() + timedelta(days=1)
        forecast = next((item for item in result.data.get("forecast_daily", [])
                         if _forecast_date(item.get("datetime")) == tomorrow), None)
        if forecast is None:
            return response("weather", "forecast_missing")
        condition = forecast.get("condition")
        condition_key = f"condition_{condition}"
        if condition_key not in load_responses()["weather"]:
            condition_key = "condition_unknown"
        parts = [response("weather", "condition", condition=response("weather", condition_key))]
        # Connect temperature and available rain data in one forecast sentence.
        # Related files: responses/ko/weather.yaml, tests/test_weather_history.py.
        current = result.data.get("current", {})
        unit = current.get("temperature_unit", "")
        low, high = forecast.get("templow"), forecast.get("temperature")
        temperature = None
        if low is not None and high is not None:
            temperature = response("weather", "temperature_range", low=low, high=high, unit=unit)
        elif low is not None:
            temperature = response("weather", "low_temperature", value=low, unit=unit)
        elif high is not None:
            temperature = response("weather", "high_temperature", value=high, unit=unit)
        probability = forecast.get("precipitation_probability") if condition in _RAIN else None
        amount = forecast.get("precipitation") if condition in _RAIN else None
        has_rain_data = probability is not None or amount is not None
        if temperature:
            ending = "temperature_connect" if has_rain_data else "temperature_end"
            parts.append(response("weather", ending, temperature=temperature))
        rain_unit = current.get("precipitation_unit", "")
        if probability is not None and amount is not None:
            parts.append(response("weather", "rain_summary", probability=probability, amount=amount, unit=rain_unit))
        elif probability is not None:
            parts.append(response("weather", "rain_probability", value=probability))
        elif amount is not None:
            parts.append(response("weather", "precipitation", value=amount, unit=rain_unit))
        return " ".join(parts)
    except Exception as error:
        _LOGGER.warning("Local weather tool failed (%s)", type(error).__name__)
        return response("weather", "forecast_missing")
