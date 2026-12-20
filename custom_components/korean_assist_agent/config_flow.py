"""Set up a single local agent. Related files: manifest.json, __init__.py."""

from __future__ import annotations

from typing import Any

import probatio

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers import llm
from homeassistant.helpers.selector import (
    BooleanSelector,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .fallback import async_fallback_agents
from .settings import (
    AREA,
    AREA_THRESHOLD,
    DEBUG,
    FALLBACK_AGENT,
    GOOGLE_TV_PROVIDER,
    LEGACY_THRESHOLD,
    LLM_FIRST,
    LLM_FIRST_QUERIES,
    LOCAL_TOOL_PROVIDERS,
    LOCAL_PROVIDER_LABELS,
    MASTER,
    NAME,
    NAME_THRESHOLD,
    SCORE_CHOICES,
    SPACING,
    SWITCH_DEFAULTS,
    WEATHER_QUERY,
    similarity_score,
    weather_priority_selected,
)

DISABLED = "disabled"

# Use Korean form labels without a translation bundle. Related file: settings.py.
_SWITCH_FIELDS = {
    MASTER: "STT 자동 교정",
    SPACING: "동작 교정",
    AREA: "영역 이름 교정",
    NAME: "기기 이름 교정",
}
_SCORE_FIELDS = {
    AREA_THRESHOLD: "영역 이름 최소 유사도",
    NAME_THRESHOLD: "기기 이름 최소 유사도",
}
_FALLBACK_FIELD = "LLM 폴백 에이전트"
_DEBUG_FIELD = "상세 디버그"
_LLM_FIRST_FIELD = "LLM 우선 사용"
_LLM_FIRST_QUERIES_FIELD = "LLM 우선 조회 항목"
_CORRECTION_SECTION = "교정 세부 설정"
_LLM_SECTION = "LLM 우선 조회 설정"
_LOCAL_TOOLS_SECTION = "로컬 Assist 도구"
_LOCAL_PROVIDERS_FIELD = "도구 제공자"
_WEATHER_DEFAULT_FIELD = "기본 날씨 지역"


class KoreanAssistConfigFlow(ConfigFlow, domain="korean_assist_agent"):
    """Create the local agent without credentials."""

    VERSION = 1

    # Open the agent settings. Related files: fallback.py, settings.py.
    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> FallbackOptionsFlow:
        """Allow the agent settings to be changed after setup."""
        return FallbackOptionsFlow()

    async def async_step_user(self, user_input=None) -> ConfigFlowResult:
        """Create the only configuration entry."""
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")
        return self.async_create_entry(title="Korean Assist Agent", data={})


class FallbackOptionsFlow(OptionsFlow):
    """Configure correction and fallback for the Korean agent."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Save correction settings and the fallback choice together."""
        agents = async_fallback_agents(self.hass, self.config_entry.entry_id)
        options = dict(self.config_entry.options)
        saved = options.get(FALLBACK_AGENT)
        # Show supported local providers. Related files: settings.py, alarm.py, climate.py.
        saved_providers = options.get(LOCAL_TOOL_PROVIDERS, [])
        # Select registered weather providers and prevent conflicting sources.
        # Related files: weather.py, translations/.
        selected_providers = [key for key in saved_providers if key in LOCAL_PROVIDER_LABELS or key.startswith(("assist_weather_", "naver_weather_", "korea_radio_hacs_"))]
        available = {api.id: api.name for api in llm.async_get_apis(self.hass)}
        # Treat the TV integration's three APIs as one local choice. Related files: settings.py, google_tv.py.
        if any(key in available for key in (GOOGLE_TV_PROVIDER, f"{GOOGLE_TV_PROVIDER}_netflix", f"{GOOGLE_TV_PROVIDER}_apps")):
            available[GOOGLE_TV_PROVIDER] = "Assist Google TV"
        provider_labels = {**LOCAL_PROVIDER_LABELS, **{key: label for key, label in available.items() if key.startswith(("assist_weather_", "naver_weather_", "korea_radio_hacs_"))}}
        provider_labels.update({key: "Korea Radio" if key.startswith("korea_radio_hacs_") else "Naver Weather" if key.startswith("naver_weather_") else "Assist Weather" for key in selected_providers if key not in provider_labels})
        provider_choices = [
            {"value": key, "label": available.get(key, f"{label} (현재 사용할 수 없음)")}
            for key, label in provider_labels.items()
            if key in available or key in selected_providers
        ]
        weather_choices = [{"value": DISABLED, "label": "선택 안 함"}]
        weather_choices.extend({"value": key, "label": label} for key, label in provider_labels.items() if key.startswith(("assist_weather_", "naver_weather_")))
        default_weather = options.get("default_weather_provider", DISABLED)
        if default_weather not in {choice["value"] for choice in weather_choices}:
            default_weather = DISABLED
        errors = {}
        if user_input is not None:
            selected = user_input.get(_FALLBACK_FIELD)
            chosen_tools = user_input[_LOCAL_TOOLS_SECTION][_LOCAL_PROVIDERS_FIELD]
            naver = [key for key in chosen_tools if key.startswith("naver_weather_")]
            assist = [key for key in chosen_tools if key.startswith("assist_weather_")]
            if (naver and assist) or len(naver) > 1:
                errors["base"] = "weather_provider_conflict"
            elif selected and (selected == DISABLED or selected == saved or selected in agents):
                # Flatten section data to retain existing option keys. Related files: settings.py, conversation.py.
                correction = user_input[_CORRECTION_SECTION]
                options[MASTER] = user_input[_SWITCH_FIELDS[MASTER]]
                options.update({key: correction[field] for key, field in _SWITCH_FIELDS.items() if key != MASTER})
                options.update({key: int(correction[field]) for key, field in _SCORE_FIELDS.items()})
                options[LLM_FIRST] = user_input[_LLM_FIRST_FIELD]
                options[LLM_FIRST_QUERIES] = user_input[_LLM_SECTION][_LLM_FIRST_QUERIES_FIELD]
                options[LOCAL_TOOL_PROVIDERS] = [
                    provider_id for provider_id in saved_providers if provider_id not in provider_labels
                ] + user_input[_LOCAL_TOOLS_SECTION][_LOCAL_PROVIDERS_FIELD]
                options["default_weather_provider"] = user_input[_LOCAL_TOOLS_SECTION][_WEATHER_DEFAULT_FIELD]
                options[DEBUG] = user_input[_DEBUG_FIELD]
                options.pop(LEGACY_THRESHOLD, None)
                # Remove retired options when saving. Related files: settings.py, conversation.py.
                options.pop("action_correction", None)
                options.pop("action_similarity", None)
                if selected == DISABLED:
                    options.pop(FALLBACK_AGENT, None)
                else:
                    options[FALLBACK_AGENT] = selected
                return self.async_create_entry(title="", data=options)
            else:
                errors[_FALLBACK_FIELD] = "invalid_agent"

        choices = [{"value": DISABLED, "label": "사용 안 함"}]
        choices.extend(
            {"value": agent_id, "label": label}
            for agent_id, label in sorted(agents.items(), key=lambda item: item[1])
        )
        if saved and saved not in agents:
            choices.append({"value": saved, "label": f"{saved} (현재 사용할 수 없음)"})
        score_choices = [{"value": str(score), "label": f"{score}%"} for score in SCORE_CHOICES]
        return self.async_show_form(
            step_id="init",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        _SWITCH_FIELDS[MASTER], default=options.get(MASTER, SWITCH_DEFAULTS[MASTER])
                    ): BooleanSelector(),
                    probatio.Required(_CORRECTION_SECTION): section(
                        probatio.Schema(
                            {
                                **{
                                    probatio.Required(
                                        field, default=options.get(key, SWITCH_DEFAULTS[key])
                                    ): BooleanSelector()
                                    for key, field in _SWITCH_FIELDS.items() if key != MASTER
                                },
                                **{
                                    probatio.Required(
                                        field, default=str(similarity_score(options, key))
                                    ): SelectSelector(
                                        SelectSelectorConfig(
                                            options=score_choices, mode=SelectSelectorMode.DROPDOWN
                                        )
                                    )
                                    for key, field in _SCORE_FIELDS.items()
                                },
                            }
                        ),
                        {"collapsed": False},
                    ),
                    probatio.Required(
                        _DEBUG_FIELD, default=options.get(DEBUG, False)
                    ): BooleanSelector(),
                    probatio.Required(
                        _FALLBACK_FIELD, default=saved or DISABLED
                    ): SelectSelector(
                        SelectSelectorConfig(options=choices, mode=SelectSelectorMode.DROPDOWN)
                    ),
                    probatio.Required(
                        _LLM_FIRST_FIELD, default=options.get(LLM_FIRST, False)
                    ): BooleanSelector(),
                    probatio.Required(_LLM_SECTION): section(
                        probatio.Schema(
                            {
                                probatio.Required(
                                    _LLM_FIRST_QUERIES_FIELD,
                                    default=[WEATHER_QUERY] if weather_priority_selected(options) else [],
                                ): SelectSelector(
                                    SelectSelectorConfig(
                                        options=[{"value": WEATHER_QUERY, "label": "날씨 조회"}],
                                        multiple=True,
                                        mode=SelectSelectorMode.LIST,
                                    )
                                ),
                            }
                        ),
                        {"collapsed": False},
                    ),
                    probatio.Required(_LOCAL_TOOLS_SECTION): section(
                        probatio.Schema(
                            {
                                probatio.Required(
                                    _LOCAL_PROVIDERS_FIELD, default=selected_providers
                                ): SelectSelector(
                                    SelectSelectorConfig(
                                        options=provider_choices,
                                        multiple=True,
                                        mode=SelectSelectorMode.LIST,
                                    )
                                ),
                                probatio.Required(_WEATHER_DEFAULT_FIELD, default=default_weather): SelectSelector(
                                    SelectSelectorConfig(options=weather_choices, mode=SelectSelectorMode.DROPDOWN)
                                ),
                            }
                        ),
                        {"collapsed": False},
                    ),
                }
            ),
            errors=errors,
        )
