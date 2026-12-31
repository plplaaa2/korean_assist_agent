"""Expose local-only natural-language control. Related files: conversation.py, tests/test_llm_api.py."""

import probatio as pr

from homeassistant.components import conversation
from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import intent, llm

from .settings import (
    ALARM_PROVIDER,
    CLIMATE_PROVIDER,
    GOOGLE_TV_PROVIDER,
    HISTORY_PROVIDER,
    LOCAL_TOOL_PROVIDERS,
    SCHEDULED_CONTROL_PROVIDER,
)

DOMAIN = "korean_assist_agent"
# Prefer short spoken commands without expanding target names or action phrases.
# Related files: conversation.py, tests/test_llm_api.py.
API_PROMPT = (
    "Use korean_assist_command for Korean Home Assistant control and state queries. "
    "Pass a short, colloquial Korean command, such as '서재 등 꺼줘'. "
    "Preserve the user's target names and requested action. Keep already short commands unchanged; "
    "do not expand them with formal wording or extra phrases such as '의 전원을'. "
    "Do not invent device names. If clarification is needed, ask the user and send a "
    "complete command with their answer. Never replay successful parts of a partial result. "
    "The tool runs locally and cannot consult an LLM."
)


# Describe only locally routed capabilities, without provider labels or device data.
# Related files: settings.py, config_flow.py, conversation.py, tests/test_llm_api.py.
_LOCAL_TOOL_SUMMARIES = {
    ALARM_PROVIDER: "Assist Alarm: set/list alarms, cancel one-time alarms, silence ringing",
    CLIMATE_PROVIDER: "Assist Climate: set HVAC mode and check mode support",
    SCHEDULED_CONTROL_PROVIDER: "Assist Scheduled Control: schedule/list/reschedule/cancel one-time power and cover actions",
    HISTORY_PROVIDER: "Assist History: recent state changes and connectivity history",
    GOOGLE_TV_PROVIDER: "Assist Google TV: playback, apps, inputs and power",
    "assist_weather_": "Assist Weather: current weather and forecasts",
    "naver_weather_": "Naver Weather: current weather and forecasts",
    "korea_radio_hacs_": "Korea Radio: radio playback and stop",
}
_LOCAL_TOOL_PREFIXES = ("assist_weather_", "naver_weather_", "korea_radio_hacs_")


def selected_tool_summary(options) -> str:
    """Summarize selected tool families once in a fixed order."""
    providers = options.get(LOCAL_TOOL_PROVIDERS, ())
    if not isinstance(providers, (list, tuple)):
        return ""
    selected = set()
    for provider in providers:
        if not isinstance(provider, str):
            continue
        if provider in _LOCAL_TOOL_SUMMARIES and provider not in _LOCAL_TOOL_PREFIXES:
            selected.add(provider)
        else:
            selected.update(prefix for prefix in _LOCAL_TOOL_PREFIXES if provider.startswith(prefix))
    summaries = [text for key, text in _LOCAL_TOOL_SUMMARIES.items() if key in selected]
    return (
        " Selected local tools (use korean_assist_command): " + "; ".join(summaries) + "."
        if summaries else ""
    )


# Bind each API to one configured agent without enumerating entities or areas.
# Related files: conversation.py, __init__.py.
class KoreanAssistAPI(llm.API):
    """Offer a compact API in the LLM integration's Assist tools selector."""

    def __init__(self, hass, entry, agent):
        super().__init__(
            hass=hass, id=f"{DOMAIN}_{entry.entry_id}",
            name=f"Korean Assist Agent: {entry.title}",
        )
        self.agent = agent

    async def async_get_api_instance(self, llm_context):
        # Read current options for every request, including tool selection changes.
        # Related files: settings.py, config_flow.py, tests/test_llm_api.py.
        prompt = API_PROMPT + selected_tool_summary(self.agent.entry.options)
        return llm.APIInstance(
            api=self, api_prompt=prompt, llm_context=llm_context,
            tools=[KoreanAssistCommand(self.agent)],
        )


# Accept only natural-language text; authority and execution policy are internal.
# Related files: conversation.py, tests/test_llm_api.py.
class KoreanAssistCommand(llm.Tool):
    """Forward a complete Korean command to the selected local agent."""

    name = "korean_assist_command"
    integration = DOMAIN
    description = (
        "Execute local home control or state queries. The command must be short, colloquial Korean, "
        "such as '서재 등 꺼줘'. Preserve target names and avoid formal or expanded wording."
    )
    parameters = pr.Schema({pr.Required("command"): pr.All(str, pr.Length(min=1, max=2000))})

    def __init__(self, agent):
        self.agent = agent

    async def async_call(self, hass, tool_input, llm_context):
        arguments = self.parameters(tool_input.tool_args)
        command = arguments["command"].strip()
        if not command:
            return llm.ToolResult(data={"status": "error", "error_code": "empty_command"}, error=True)
        request = conversation.ConversationInput(
            text=command, context=llm_context.context or Context(),
            conversation_id=None, device_id=llm_context.device_id,
            satellite_id=None, language="ko", agent_id=self.agent.entity_id,
        )
        try:
            result = await self.agent.async_process_local(request)
        except (HomeAssistantError, TimeoutError):
            # Execution may already have started; avoid disclosing errors or advising retries.
            # Related files: conversation.py, tests/test_llm_api.py.
            return llm.ToolResult(data={
                "status": "error", "error_code": "execution_unknown",
                "speech": "실행 결과를 확인하지 못했어요. 자동으로 다시 실행하지 마세요.",
            }, error=True)
        response = result.response
        failed = response.response_type == intent.IntentResponseType.ERROR
        partial = bool(response.success_results and response.failed_results)
        status = (
            "partial_success" if partial else
            "needs_clarification" if result.continue_conversation else
            "error" if failed else "success"
        )
        # Return speech and counts only; omit entity identities and correction traces.
        # Related files: conversation.py, tests/test_llm_api.py.
        data = {
            "status": status,
            "speech": response.speech.get("plain", {}).get("speech", ""),
            "success_count": len(response.success_results),
            "failed_count": len(response.failed_results),
        }
        if response.error_code:
            data["error_code"] = response.error_code.value
        # Compound errors may have no failed entity: use command outcomes without fabricating entities.
        # Related files: conversation.py, tests/test_llm_api.py.
        extra = response.speech.get("plain", {}).get("extra_data")
        metadata = extra.get("korean_assist_agent", {}) if isinstance(extra, dict) else {}
        counts = metadata.get("command_counts") if isinstance(metadata, dict) else None
        keys = ("success", "partial_success", "failed", "needs_clarification", "unknown")
        if (
            isinstance(counts, dict)
            and all(type(counts.get(key)) is int and counts[key] >= 0 for key in keys)
            and sum(counts[key] for key in keys)
        ):
            data["command_counts"] = {key: counts[key] for key in keys}
            known_success = counts["success"] or counts["partial_success"]
            if counts["unknown"]:
                status = "execution_unknown"
                data.update(error_code="execution_unknown", retry_allowed=False)
            elif known_success and (
                counts["partial_success"] or counts["failed"] or counts["needs_clarification"]
            ):
                status = "partial_success"
            elif counts["failed"]:
                status = "error"
            elif counts["needs_clarification"]:
                status = "needs_clarification"
                data.pop("error_code", None)
            else:
                status = "success"
            data["status"] = status
            return llm.ToolResult(data=data, error=status in ("error", "execution_unknown"))
        return llm.ToolResult(data=data, error=failed and not partial)
