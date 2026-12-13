"""Route Korean radio playback. Related files: conversation.py, local_tools.py, sentences/ko/radio/."""

import logging
from functools import cache
from pathlib import Path

import yaml
from hassil import Intents, recognize

from .local_tools import async_call_local_tool, corrected_local_targets
from .responses import load_responses, response

_LOGGER = logging.getLogger(__name__)
_SENTENCES = Path(__file__).parent / "sentences" / "ko" / "radio" / "KoreanAssistRadio.yaml"
_MEDIA_PLAYERS = frozenset({"media_player"})


@cache
def _load_intents():
    """Load radio sentences outside the event loop."""
    with _SENTENCES.open(encoding="utf-8") as file:
        return Intents.from_dict(yaml.safe_load(file))


def _recognize_radio(text):
    """Parse only explicit channel playback requests."""
    return recognize(text, _load_intents())


# Require one provider and one exposed target before playback.
# Related files: local_tools.py, conversation.py, responses/ko/radio.yaml.
async def async_radio_response(hass, request, providers, targets, options):
    match = await hass.async_add_executor_job(_recognize_radio, request.text)
    if match is None:
        return None
    await hass.async_add_executor_job(load_responses)
    slots = {entity.name: entity.value for entity in match.entities_list}
    channel_name = next((entity.text for entity in match.entities_list if entity.name == "channel"), slots["channel"])
    selected = [item for item in providers if isinstance(item, str) and item.startswith("korea_radio_hacs_")]
    if len(selected) != 1:
        return response("radio", "provider")
    if not slots.get("target"):
        return response("radio", "target_required")
    candidates = corrected_local_targets(slots["target"], targets(), _MEDIA_PLAYERS, options)
    if len(candidates) != 1:
        return response("radio", "target_ambiguous" if candidates else "target_missing")
    try:
        result = await async_call_local_tool(hass, request, selected[0], "korea_radio", {
            "entity_id": candidates[0].identity, "channel": slots["channel"],
        })
        if not result.error:
            return response("radio", "requested", name=candidates[0].labels[0], channel=channel_name)
    except Exception as error:
        _LOGGER.warning("Local radio tool failed (%s)", type(error).__name__)
    return response("radio", "failed")
