"""Route Korean radio playback. Related files: conversation.py, local_tools.py, sentences/ko/radio/."""

import logging
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import yaml
from hassil import Intents, recognize
from homeassistant.helpers import device_registry

# Measure fixed stages without request values. Related file: performance.py.
from .performance import recognize_local, timed
from .local_tools import async_call_local_tool, corrected_local_targets, matching_local_targets
from .correction import area_candidate
from .responses import load_responses, response
from .settings import AREA, AREA_THRESHOLD, MASTER, SWITCH_DEFAULTS, similarity_score

_LOGGER = logging.getLogger(__name__)
_SENTENCES = Path(__file__).parent / "sentences" / "ko" / "radio" / "KoreanAssistRadio.yaml"
_MEDIA_PLAYERS = frozenset({"media_player"})
_RADIO_PLAY_REQUEST = re.compile(r"라디오.*(?:틀어|켜|재생|들려)|(?:틀어|켜|재생|들려).*라디오")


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
    candidates: tuple[str, ...] = ()


@cache
def _load_intents():
    """Load radio sentences outside the event loop."""
    with _SENTENCES.open(encoding="utf-8") as file:
        return Intents.from_dict(yaml.safe_load(file))


def _recognize_radio(text):
    """Parse only explicit channel playback requests."""
    return recognize(text, _load_intents())


# Resolve an exact area before fuzzy device matching and preserve area scope.
# Related files: local_tools.py, correction.py, conversation.py.
def _area_players(label, targets, options=None):
    key = "".join(label.casefold().split())
    areas = [area for area in targets if area.kind == "area" and
             any("".join(name.casefold().split()) == key for name in area.labels)]
    if not areas:
        # Preserve an explicitly named device after an exact area prefix.
        # Related files: local_tools.py, tests/test_radio.py.
        if any(key.startswith(prefix) and len(key) > len(prefix)
               for area in targets if area.kind == "area" for name in area.labels
               if (prefix := "".join(name.casefold().split()))):
            return None
        options = options or {}
        if not (options.get(MASTER, SWITCH_DEFAULTS[MASTER]) and options.get(AREA, SWITCH_DEFAULTS[AREA])):
            return None
        correction, area = area_candidate(label, label, [item for item in targets if item.kind == "area"], similarity_score(options, AREA_THRESHOLD))
        if correction.details.get("reason") == "ambiguous_target":
            return []
        if area is None:
            return None
        areas = [area]
    if len(areas) != 1:
        return []
    return [item for item in targets if item.kind == "name" and
            "media_player" in item.domains and item.area_id == areas[0].identity]


# Resolve one exposed player before stopping playback using the caller's context.
# Related files: conversation.py, responses/ko/radio.yaml, tests/test_radio.py.
async def _stop_radio(hass, request, targets, options, target=None, question=None):
    snapshot = targets()
    if target:
        exact = matching_local_targets(target, snapshot, _MEDIA_PLAYERS)
        area = _area_players(target, snapshot, options if not exact else {MASTER: False})
        candidates = (list({item.identity: item for item in (*area, *exact)}.values())
                      if area is not None else corrected_local_targets(target, snapshot, _MEDIA_PLAYERS, options))
    else:
        device_id = getattr(request, "device_id", None)
        registry = device_registry.async_get(hass) if device_id else None
        device = registry.async_get(device_id) if registry else None
        area_id = device_registry.async_get_effective_area_id(hass, device) if device else None
        candidates = [item for item in snapshot if item.kind == "name" and
                      "media_player" in item.domains and area_id and item.area_id == area_id]
    if question is not None and question.candidates:
        candidates = [item for item in candidates if item.identity in question.candidates]
    if len(candidates) != 1:
        if question is not None and question.failures:
            return response("radio", "conversation_failed")
        choices = question.candidates if question and question.candidates else tuple(item.identity for item in candidates) if len(candidates) > 1 else ()
        return RadioQuestion(response("radio", "stop_ambiguous" if len(candidates) > 1 else "stop_ask_target"),
                             field="stop_target", failures=1 if question else 0, candidates=choices)
    try:
        await hass.services.async_call("media_player", "media_stop", {"entity_id": candidates[0].identity},
                                       blocking=True, context=request.context)
        return response("radio", "stopped", name=candidates[0].labels[0])
    except Exception as error:
        _LOGGER.warning("Local radio stop failed (%s)", type(error).__name__)
        return response("radio", "stop_failed")


# Require one provider and one exposed target before playback.
# Related files: local_tools.py, conversation.py, responses/ko/radio.yaml.
# Include executor waits and execution. Related file: performance.py.
@timed("route_radio")
async def async_radio_response(hass, request, providers, targets, options, question=None):
    await hass.async_add_executor_job(load_responses)
    if question is None:
        match = await recognize_local(hass, "recognition_radio", _recognize_radio, request.text)
        if match is None:
            # Keep explicit radio playback out of the default media search intent.
            # Related files: conversation.py, responses/ko/radio.yaml.
            if _RADIO_PLAY_REQUEST.search(request.text):
                target = None
                prefix = re.match(r"^(.+?)(?:에서|으로|에|로)\s+.+라디오", request.text.strip())
                if prefix:
                    spoken = prefix.group(1).strip()
                    snapshot = targets()
                    if _area_players(spoken, snapshot, options) is not None or matching_local_targets(spoken, snapshot, _MEDIA_PLAYERS):
                        target = spoken
                return RadioQuestion(response("radio", "retry_channel"), target=target)
            return None
        slots = {entity.name: entity.value for entity in match.entities_list}
        if match.intent.name == "KoreanAssistStopRadio":
            return await _stop_radio(hass, request, targets, options, slots.get("target"))
        channel = slots.get("channel")
        channel_name = next((entity.text for entity in match.entities_list if entity.name == "channel"), None)
        target = slots.get("target")
    else:
        text = request.text.strip()
        if text in ("취소", "그만", "아니", "됐어", "그만해"):
            return response("radio", "conversation_cancelled")
        # Give a complete new request precedence over the pending answer.
        # Related files: conversation.py, sentences/ko/radio/.
        full = await recognize_local(hass, "recognition_radio", _recognize_radio, text)
        if full is not None:
            return await async_radio_response(hass, request, providers, targets, options)
        if re.search(r"(?:켜|꺼|열어|닫아|틀어|멈춰|알려|보여)(?:\s*(?:줘|주세요|줄래))?$", text):
            return None
        if question.field == "stop_target":
            return await _stop_radio(hass, request, targets, options, text, question)
        channel, channel_name, target = question.channel, question.channel_name, question.target
        if question.field == "channel":
            match = await recognize_local(hass, "recognition_radio", _recognize_radio, f"{text} 틀어줘")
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
    snapshot = targets()
    exact_devices = matching_local_targets(target, snapshot, _MEDIA_PLAYERS)
    area_players = _area_players(target, snapshot, options if not exact_devices else {MASTER: False})
    if area_players is not None:
        exact_devices = matching_local_targets(target, snapshot, _MEDIA_PLAYERS) if area_players else []
        candidates = list({item.identity: item for item in (*area_players, *exact_devices)}.values())
    else:
        candidates = corrected_local_targets(target, snapshot, _MEDIA_PLAYERS, options)
    if question is not None and question.field == "target" and question.candidates:
        allowed = set(question.candidates)
        candidates = [candidate for candidate in candidates if candidate.identity in allowed]
    if len(candidates) != 1:
        if question is not None and question.field == "target":
            if question.failures:
                return response("radio", "conversation_failed")
            return RadioQuestion(response("radio", "retry_target"), channel, channel_name, field="target", failures=1, candidates=question.candidates)
        if len(candidates) > 1:
            return RadioQuestion(response("radio", "ask_ambiguous_target"), channel, channel_name, field="target", candidates=tuple(item.identity for item in candidates))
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
