"""Route Korean radio playback. Related files: conversation.py, local_tools.py, sentences/ko/radio/."""

import logging
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import yaml
from hassil import Intents, recognize

from .local_tools import async_call_local_tool, corrected_local_targets
from .responses import load_responses, response

_LOGGER = logging.getLogger(__name__)
_SENTENCES = Path(__file__).parent / "sentences" / "ko" / "radio" / "KoreanAssistRadio.yaml"
_MEDIA_PLAYERS = frozenset({"media_player"})


# Keep playback slots only while asking for one missing value.
# Related files: conversation.py, responses/ko/radio.yaml.
@dataclass(frozen=True)
class RadioQuestion:
    speech: str
    channel: str | None = None
    channel_name: str | None = None
    target: str | None = None
    field: str = "channel"
    failures: int = 0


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
async def async_radio_response(hass, request, providers, targets, options, question=None):
    await hass.async_add_executor_job(load_responses)
    if question is None:
        match = await hass.async_add_executor_job(_recognize_radio, request.text)
        if match is None:
            return None
        slots = {entity.name: entity.value for entity in match.entities_list}
        channel = slots.get("channel")
        channel_name = next((entity.text for entity in match.entities_list if entity.name == "channel"), None)
        target = slots.get("target")
    else:
        text = request.text.strip()
        if text in ("취소", "그만", "아니", "됐어", "그만해"):
            return response("radio", "conversation_cancelled")
        # Give a complete new request precedence over the pending answer.
        # Related files: conversation.py, sentences/ko/radio/.
        full = await hass.async_add_executor_job(_recognize_radio, text)
        if full is not None:
            return await async_radio_response(hass, request, providers, targets, options)
        if re.search(r"(?:켜|꺼|열어|닫아|틀어|멈춰|알려|보여)(?:\s*(?:줘|주세요|줄래))?$", text):
            return None
        channel, channel_name, target = question.channel, question.channel_name, question.target
        if question.field == "channel":
            match = await hass.async_add_executor_job(_recognize_radio, f"{text} 틀어줘")
            if match is not None and all(entity.name == "channel" for entity in match.entities_list):
                channel_entity = next((entity for entity in match.entities_list if entity.name == "channel"), None)
                if channel_entity is not None:
                    channel, channel_name = channel_entity.value, channel_entity.text
        else:
            target = text
    selected = [item for item in providers if isinstance(item, str) and item.startswith("korea_radio_hacs_")]
    if len(selected) != 1:
        return response("radio", "provider")
    if not channel:
        if question is not None and question.field == "channel":
            if question.failures:
                return response("radio", "conversation_failed")
            return RadioQuestion(response("radio", "retry_channel"), target=target, failures=1)
        return RadioQuestion(response("radio", "ask_channel"), target=target)
    if not target:
        return RadioQuestion(response("radio", "ask_target"), channel, channel_name, field="target")
    candidates = corrected_local_targets(target, targets(), _MEDIA_PLAYERS, options)
    if len(candidates) != 1:
        if question is not None and question.field == "target":
            if question.failures:
                return response("radio", "conversation_failed")
            return RadioQuestion(response("radio", "retry_target"), channel, channel_name, field="target", failures=1)
        return response("radio", "target_ambiguous" if candidates else "target_missing")
    try:
        result = await async_call_local_tool(hass, request, selected[0], "korea_radio", {
            "entity_id": candidates[0].identity, "channel": channel,
        })
        if not result.error:
            return response("radio", "requested", name=candidates[0].labels[0], channel=channel_name)
    except Exception as error:
        _LOGGER.warning("Local radio tool failed (%s)", type(error).__name__)
    return response("radio", "failed")
