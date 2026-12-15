"""Persist correction controls in config entry options.

Related files: config_flow.py, conversation.py, __init__.py.
"""

from collections.abc import Mapping

MASTER = "correction_enabled"
AREA = "area_correction"
NAME = "name_correction"
SPACING = "spacing_correction"
DEBUG = "detailed_debug"
LEGACY_THRESHOLD = "minimum_similarity"
AREA_THRESHOLD = "area_similarity"
NAME_THRESHOLD = "name_similarity"
FALLBACK_AGENT = "fallback_agent"
LLM_FIRST = "llm_first"
LLM_FIRST_QUERIES = "llm_first_queries"
# Store provider IDs for the local tool selector. Related file: config_flow.py.
LOCAL_TOOL_PROVIDERS = "local_tool_providers"
ALARM_PROVIDER = "assist_alarms"
CLIMATE_PROVIDER = "assist_climate"
SCHEDULED_CONTROL_PROVIDER = "assist_devices"
HISTORY_PROVIDER = "assist_history"
# Group the Google TV APIs under one local selector. Related files: config_flow.py, google_tv.py.
GOOGLE_TV_PROVIDER = "assist_google_tv"
LOCAL_PROVIDER_LABELS = {
    ALARM_PROVIDER: "Assist Alarm",
    CLIMATE_PROVIDER: "Assist Climate",
    SCHEDULED_CONTROL_PROVIDER: "Assist Scheduled Control",
    HISTORY_PROVIDER: "Assist History",
    GOOGLE_TV_PROVIDER: "Assist Google TV",
}
WEATHER_QUERY = "weather"
SCORE_CHOICES = tuple(range(50, 96, 5))
DEFAULT_SCORE = 75

# Keep spacing retries enabled for existing entries. Related files: config_flow.py, conversation.py.
SWITCH_DEFAULTS = {MASTER: False, AREA: True, NAME: True, SPACING: True}


# Read old and new weather options. Related files: config_flow.py, conversation.py.
def weather_priority_selected(options: Mapping[str, object]) -> bool:
    """Keep weather enabled for entries that selected an Assist Weather provider."""
    selected = options.get(LLM_FIRST_QUERIES)
    return isinstance(selected, (list, tuple)) and any(
        isinstance(item, str) and (item == WEATHER_QUERY or item.startswith("assist_weather_"))
        for item in selected
    )


# Migrate the shared score on read. Related files: config_flow.py, conversation.py.
def similarity_score(options: Mapping[str, object], key: str) -> int:
    """Use the saved score or the nearest supported legacy value."""
    value = options.get(key, options.get(LEGACY_THRESHOLD, DEFAULT_SCORE))
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return DEFAULT_SCORE
    return min(SCORE_CHOICES, key=lambda score: abs(score - value))
