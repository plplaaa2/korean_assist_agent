"""Resolve Korean HVAC requests. Related files: local_tools.py, sentences/ko/climate/."""

import logging
from collections.abc import Callable, Mapping
from functools import cache
from pathlib import Path
from typing import Any

import probatio
import yaml
from hassil import Intents, recognize
from homeassistant.components.conversation import ConversationInput
from homeassistant.core import HomeAssistant

from .correction import Target
from .local_tools import async_call_local_tool, corrected_local_targets
from .settings import CLIMATE_PROVIDER

_LOGGER = logging.getLogger(__name__)
_MODES = {"cool": "냉방", "heat": "난방", "dry": "제습", "fan_only": "송풍"}
_CLIMATE_DOMAINS = frozenset({"climate"})
_SENTENCES = Path(__file__).parent / "sentences" / "ko" / "climate" / "KoreanAssistSetHvacMode.yaml"


@cache
def _load_intents() -> Intents:
    """Load the bundled sentences off the event loop."""
    with _SENTENCES.open(encoding="utf-8") as file:
        return Intents.from_dict(yaml.safe_load(file))


def _recognize_climate(text: str):
    """Parse the target label and HVAC mode."""
    return recognize(text, _load_intents())


# Apply configured correction to the target only. Related files: local_tools.py, conversation.py.
async def async_climate_response(
    hass: HomeAssistant, request: ConversationInput, targets: Callable[[], list[Target]],
    options: Mapping[str, Any],
) -> str | None:
    """Call the matched tool once and leave unrelated requests to the normal agent."""
    match = await hass.async_add_executor_job(_recognize_climate, request.text)
    if match is None:
        return None
    slots = {entity.name: entity.value for entity in match.entities_list}
    candidates = corrected_local_targets(slots["target"], targets(), _CLIMATE_DOMAINS, options)
    if not candidates:
        return None
    if len(candidates) != 1:
        return "해당하는 냉난방 기기가 여러 대예요. 구역과 기기 이름을 함께 말해 주세요."

    target = candidates[0]
    mode = slots["mode"]
    label = _MODES[mode]
    name = target.labels[0]
    query = match.intent.name == "KoreanAssistCheckHvacMode"
    args = {"entity_id": target.identity}
    if not query:
        args["hvac_mode"] = mode
    tool = "AssistClimateGetStatus" if query else "AssistClimateSetHvacMode"
    try:
        result = await async_call_local_tool(hass, request, CLIMATE_PROVIDER, tool, args)
        if result.error:
            if result.data.get("error") == "unsupported_climate_mode":
                return f"{name} 기기는 {label} 모드를 지원하지 않아요."
            return f"{name} 기기의 {label} 모드 요청을 처리하지 못했어요."
        if query:
            supported = mode in result.data["hvac_modes"]
            return f"{name} 기기는 {label} 모드를 {'지원해요' if supported else '지원하지 않아요'}."
        if result.data.get("command_sent"):
            return f"{name} 기기에 {label} 모드 전환을 요청했어요."
    except probatio.Invalid:
        return f"{name} 기기에서 {label} 모드를 사용할 수 없어요."
    except Exception as error:
        _LOGGER.debug("Local climate tool failed (%s)", type(error).__name__)
    return f"{name} 기기의 {label} 모드 요청 결과를 확인하지 못했어요."
