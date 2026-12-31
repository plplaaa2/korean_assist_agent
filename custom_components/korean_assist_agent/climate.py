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

# Measure fixed stages without request values. Related file: performance.py.
from .performance import recognize_local, timed
from .correction import Target
from .local_tools import async_call_local_tool, corrected_local_targets
from .responses import load_responses, response
from .settings import CLIMATE_PROVIDER

_LOGGER = logging.getLogger(__name__)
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
# Include executor waits and execution. Related file: performance.py.
@timed("route_climate")
async def async_climate_response(
    hass: HomeAssistant, request: ConversationInput, targets: Callable[[], list[Target]],
    options: Mapping[str, Any],
) -> str | None:
    """Call the matched tool once and leave unrelated requests to the normal agent."""
    match = await recognize_local(hass, "recognition_climate", _recognize_climate, request.text)
    if match is None:
        return None
    await hass.async_add_executor_job(load_responses)
    slots = {entity.name: entity.value for entity in match.entities_list}
    candidates = corrected_local_targets(slots["target"], targets(), _CLIMATE_DOMAINS, options)
    if not candidates:
        return None
    if len(candidates) != 1:
        return response("climate", "ambiguous")

    target = candidates[0]
    mode = slots["mode"]
    label = response("climate", f"mode_{mode}")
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
                return response("climate", "unsupported", name=name, mode=label)
            return response("climate", "failed", name=name, mode=label)
        if query:
            supported = mode in result.data["hvac_modes"]
            return response("climate", "supported" if supported else "unsupported", name=name, mode=label)
        if result.data.get("command_sent"):
            return response("climate", "requested", name=name, mode=label)
    except probatio.Invalid:
        return response("climate", "invalid", name=name, mode=label)
    except Exception as error:
        _LOGGER.debug("Local climate tool failed (%s)", type(error).__name__)
    return response("climate", "unknown", name=name, mode=label)
