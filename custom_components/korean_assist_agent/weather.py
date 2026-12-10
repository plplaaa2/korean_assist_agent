"""Handle local tomorrow forecasts. Related files: conversation.py, local_tools.py, sentences/ko/weather/."""

import logging
from datetime import datetime, timedelta
from functools import cache
from pathlib import Path

import yaml
from hassil import Intents, recognize
from homeassistant.helpers import entity_registry, llm
from homeassistant.util import dt as dt_util

from .local_tools import async_call_local_tool

_LOGGER = logging.getLogger(__name__)
_SENTENCES = Path(__file__).parent / "sentences" / "ko" / "weather" / "KoreanAssistTomorrowWeather.yaml"
_CONDITIONS = {
    "clear-night": "맑겠어요", "cloudy": "흐리겠어요", "fog": "안개가 끼겠어요",
    "hail": "우박이 내리겠어요", "lightning": "천둥과 번개가 치겠어요",
    "lightning-rainy": "천둥과 번개를 동반한 비가 오겠어요", "partlycloudy": "구름이 조금 끼겠어요",
    "pouring": "비가 많이 오겠어요", "rainy": "비가 오겠어요", "snowy": "눈이 오겠어요",
    "snowy-rainy": "비와 눈이 오겠어요", "sunny": "맑겠어요", "windy": "바람이 불겠어요",
    "windy-variant": "흐리고 바람이 불겠어요", "exceptional": "특이 기상 상태가 예상돼요",
}
_RAIN = {"rainy", "pouring", "lightning-rainy", "snowy-rainy"}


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
    return await hass.async_add_executor_job(_recognize, text) is not None


# Match provider labels and entity aliases before invoking the weather tool.
# Related files: config_flow.py, local_tools.py.
async def async_weather_response(hass, request, providers, default_provider=None):
    match = await hass.async_add_executor_job(_recognize, request.text)
    if match is None:
        return None
    weather_providers = [item for item in providers if isinstance(item, str) and item.startswith("assist_weather_")]
    if not weather_providers:
        return None
    slots = {entity.name: entity.value for entity in match.entities_list}
    location = slots.get("location")
    available = {api.id: api for api in llm.async_get_apis(hass)}
    selected = [default_provider] if default_provider in weather_providers else weather_providers[:1] if len(weather_providers) == 1 else []
    if location:
        query = "".join(location.split()).casefold()
        registry = entity_registry.async_get(hass)
        selected = []
        for provider in weather_providers:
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
        if len(selected) > 1:
            return "시·군·구를 포함해 지역명과 날씨 요청을 다시 말해 주세요."
        if not selected:
            return f"{location} 지역의 날씨를 조회할 수 없어요."
    if not selected:
        return "기본 날씨 지역을 설정해 주세요."
    try:
        result = await async_call_local_tool(hass, request, selected[0], "assist_weather__get_weather", {})
        if result.error:
            return "날씨를 조회할 수 없어요."
        tomorrow = dt_util.now().date() + timedelta(days=1)
        forecast = next((item for item in result.data.get("forecast_daily", [])
                         if _forecast_date(item.get("datetime")) == tomorrow), None)
        if forecast is None:
            return "내일 날씨 예보를 조회할 수 없어요."
        condition = forecast.get("condition")
        parts = ["내일 " + _CONDITIONS.get(condition, "날씨 상태를 확인할 수 없어요") + "."]
        unit = result.data.get("current", {}).get("temperature_unit", "")
        for key, label in (("templow", "최저 기온"), ("temperature", "최고 기온")):
            if forecast.get(key) is not None:
                parts.append(f"{label}은 {forecast[key]}{unit}예요.")
        if condition in _RAIN:
            if forecast.get("precipitation_probability") is not None:
                parts.append(f"강수 확률은 {forecast['precipitation_probability']}퍼센트예요.")
            if forecast.get("precipitation") is not None:
                rain_unit = result.data.get("current", {}).get("precipitation_unit", "")
                parts.append(f"예상 강수량은 {forecast['precipitation']}{rain_unit}예요.")
        return " ".join(parts)
    except Exception as error:
        _LOGGER.warning("Local weather tool failed (%s)", type(error).__name__)
        return "내일 날씨 예보를 조회할 수 없어요."
