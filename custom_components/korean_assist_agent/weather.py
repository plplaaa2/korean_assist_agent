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
from .responses import load_responses, response

_LOGGER = logging.getLogger(__name__)
_SENTENCES = Path(__file__).parent / "sentences" / "ko" / "weather" / "KoreanAssistTomorrowWeather.yaml"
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
    await hass.async_add_executor_job(load_responses)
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
            return response("weather", "ambiguous")
        if not selected:
            return response("weather", "location_missing", location=location)
    if not selected:
        return response("weather", "default_missing")
    try:
        result = await async_call_local_tool(hass, request, selected[0], "assist_weather__get_weather", {})
        if result.error:
            return response("weather", "tool_error")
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
        unit = result.data.get("current", {}).get("temperature_unit", "")
        for key, label in (("templow", "low_temperature"), ("temperature", "high_temperature")):
            if forecast.get(key) is not None:
                parts.append(response("weather", label, value=forecast[key], unit=unit))
        if condition in _RAIN:
            if forecast.get("precipitation_probability") is not None:
                parts.append(response("weather", "rain_probability", value=forecast["precipitation_probability"]))
            if forecast.get("precipitation") is not None:
                rain_unit = result.data.get("current", {}).get("precipitation_unit", "")
                parts.append(response("weather", "precipitation", value=forecast["precipitation"], unit=rain_unit))
        return " ".join(parts)
    except Exception as error:
        _LOGGER.warning("Local weather tool failed (%s)", type(error).__name__)
        return response("weather", "forecast_missing")
