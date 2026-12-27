"""Expose local-only natural-language control. Related files: conversation.py, tests/test_llm_api.py."""

import probatio as pr

from homeassistant.components import conversation
from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import intent, llm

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
        return llm.APIInstance(
            api=self, api_prompt=API_PROMPT, llm_context=llm_context,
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
        return llm.ToolResult(data=data, error=failed and not partial)
