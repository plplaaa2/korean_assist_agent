"""Resolve recent state changes. Related files: conversation.py, local_tools.py, sentences/ko/history/."""

import logging
import re
from dataclasses import dataclass
from datetime import timedelta
from functools import cache
from pathlib import Path

import yaml
from hassil import Intents, recognize
from homeassistant.util import dt as dt_util

# Measure fixed stages without request values. Related file: performance.py.
from .performance import recognize_local, timed
from .local_tools import async_call_local_tool, corrected_local_targets
from .responses import load_responses, response
from .settings import HISTORY_PROVIDER, MASTER, SPACING, SWITCH_DEFAULTS

_LOGGER = logging.getLogger(__name__)
_SENTENCES = Path(__file__).parent / "sentences" / "ko" / "history" / "KoreanAssistHistory.yaml"
_UNKNOWN = {"unknown", "unavailable"}
_OPEN_CLASSES = {"door", "window", "opening", "garage_door"}
_DETECTION_CLASSES = {"motion", "occupancy", "presence", "smoke", "gas", "moisture", "vibration", "sound", "moving"}
# Map spoken detection types to the compatible Home Assistant device classes.
# Related files: sentences/ko/history/, responses/ko/history.yaml.
_DETECTION_KIND_CLASSES = {
    "presence": {"occupancy", "presence"}, "motion": {"motion", "moving"},
    "moisture": {"moisture"}, "smoke": {"smoke"}, "gas": {"gas"},
    "vibration": {"vibration"}, "sound": {"sound"},
}
# Correct only a time question ending, and verify the exact exposed opening target.
# Related files: local_tools.py, conversation.py, sentences/ko/history/.
_MISHEARD_CLOSE = re.compile(r"(?<=\s)(?:다쳤어|다혔어)(?=[.!?。！？]*\s*$)")
_CLOSE_TIME_QUESTION = re.compile(r"(?:^|\s)언제(?:부터)?\s+(?:다쳤어|다혔어)(?=[.!?。！？]*\s*$)")


# Retain recognized history semantics while asking for an exposed target.
# Related files: conversation.py, responses/ko/history.yaml.
@dataclass(frozen=True)
class HistoryQuestion:
    speech: str
    intent: str
    slots: dict
    text: str
    candidates: tuple[str, ...] = ()
    failures: int = 0


@cache
def _intents():
    with _SENTENCES.open(encoding="utf-8") as file:
        return Intents.from_dict(yaml.safe_load(file))


def _recognize(text):
    return recognize(text, _intents())


def _state_label(state, value):
    device_class = state.attributes.get("device_class")
    # Interpret person states separately from device on/off values.
    # Related files: responses/ko/history.yaml, sentences/ko/history/.
    if state.domain == "person":
        return response("history", f"person_{value}") if value in ("home", "not_home") else None
    if state.domain == "binary_sensor":
        if device_class in _OPEN_CLASSES:
            return response("history", {"on": "open", "off": "closed"}[value]) if value in ("on", "off") else None
        # Keep detected/cleared responses specific to the sensor class.
        # Related files: responses/ko/history.yaml, sentences/ko/history/.
        if device_class in _DETECTION_CLASSES:
            if value not in ("on", "off"):
                return None
            kind = next((name for name, classes in _DETECTION_KIND_CLASSES.items() if device_class in classes), None)
            return response("history", f"{kind}_{'detected' if value == 'on' else 'cleared'}") if kind else None
    if state.domain == "cover":
        return response("history", value) if value in ("open", "closed") else None
    return response("history", value) if value in ("on", "off") else None


# Map both question endings to the same requested state. Related file: sentences/ko/history/KoreanAssistHistory.yaml.
def _wanted_state(text, state):
    if "켜졌" in text or "켜진" in text:
        return "on"
    if "꺼졌" in text or "꺼진" in text:
        return "off"
    if "열렸" in text or "열린" in text:
        return "open" if state.domain == "cover" else "on"
    if "닫혔" in text or "닫힌" in text:
        return "closed" if state.domain == "cover" else "off"
    return None


def _numeric_sensor(state):
    if state.domain != "sensor":
        return False
    if state.attributes.get("state_class"):
        return True
    try:
        float(state.state)
    except (TypeError, ValueError):
        return False
    return True


# Walk backwards and split truncated windows before accepting a result.
# Related files: local_tools.py, Assist Tools history_tools.py.
async def _find_change(hass, request, entity_id, mode, wanted, supported_states):
    end = dt_util.utcnow()
    earliest = end - timedelta(days=7)
    windows = [(max(earliest, end - timedelta(days=1)), end)]
    calls = 0
    # Track the next known state across windows, including gaps in Recorder history.
    # Related files: responses/ko/history.yaml, tests/test_weather_history.py.
    newer_state = None
    gap = False
    while windows or end > earliest:
        if not windows:
            windows.append((max(earliest, end - timedelta(days=1)), end))
        start, stop = windows.pop()
        calls += 1
        if calls > 80:
            return None, True
        result = await async_call_local_tool(hass, request, HISTORY_PROVIDER, "AssistHistoryGetStateChanges", {
            "entity_id": entity_id, "start_time": start.isoformat(), "end_time": stop.isoformat(), "limit": 100,
        })
        if result.error:
            raise ValueError("history tool failed")
        data = result.data
        if data.get("truncated"):
            if stop - start <= timedelta(seconds=1):
                return None, True
            middle = start + (stop - start) / 2
            windows.extend([(start, middle), (middle, stop)])
            continue
        if mode == "state":
            records = list(reversed(data.get("changes", [])))
            initial = data.get("initial_state")
            if initial is not None:
                records.append({"state": initial.get("state"), "at": None})
            for change in records:
                current = change.get("state")
                if current in _UNKNOWN or current is None:
                    if newer_state is not None:
                        gap = True
                    continue
                if current not in supported_states:
                    if newer_state is not None:
                        gap = True
                    continue
                if newer_state is not None and current != newer_state["state"]:
                    if newer_state.get("at") and (wanted is None or newer_state["state"] == wanted):
                        return {**newer_state, "uncertain": gap}, False
                    newer_state = change
                    gap = False
                elif newer_state is None or change.get("at") or gap:
                    newer_state = change
                    gap = False
            if initial is None and newer_state is not None:
                gap = True
            if not windows:
                end = start
            continue
        previous = (data.get("initial_state") or {}).get("state")
        found = None
        for change in data.get("changes", []):
            current = change.get("state")
            if previous is not None and current != previous:
                if mode == "disconnect":
                    matches = current == "unavailable" and previous not in _UNKNOWN
                elif mode == "reconnect":
                    matches = previous == "unavailable" and current not in _UNKNOWN
                else:
                    matches = previous not in _UNKNOWN and current in supported_states and (wanted is None or current == wanted)
                if matches:
                    found = change
            previous = current
        if found:
            return found, False
        if not windows:
            end = start
    return None, False


# Resolve one exposed entity and render its most recent state change.
# Related files: correction.py, local_tools.py, conversation.py.
# Include executor waits and execution. Related file: performance.py.
@timed("route_history")
async def async_history_response(hass, request, targets, options, diagnostics=None, question=None):
    if question is not None:
        text = request.text.strip()
        await hass.async_add_executor_job(load_responses)
        if text in ("취소", "그만", "아니", "됐어", "그만해"):
            return response("history", "conversation_cancelled")
        if await recognize_local(hass, "recognition_history", _recognize, text) is not None:
            return await async_history_response(hass, request, targets, options, diagnostics)
        if re.search(r"(?:켜|꺼|열어|닫아|틀어|멈춰|알려|보여)(?:\s*(?:줘|주세요|줄래))?$", text):
            return None
        match = None
        corrected_text = question.text
        name = question.intent
        slots = {**question.slots, "target": text}
    else:
        match = await recognize_local(hass, "recognition_history", _recognize, request.text)
        corrected_text = request.text
    corrected_candidates = None
    if match is None and question is None:
        if not (options.get(MASTER, SWITCH_DEFAULTS[MASTER]) and options.get(SPACING, SWITCH_DEFAULTS[SPACING])):
            return None
        if not _CLOSE_TIME_QUESTION.search(request.text):
            return None
        corrected_text = _MISHEARD_CLOSE.sub("닫혔어", request.text)
        match = await recognize_local(hass, "recognition_history", _recognize, corrected_text)
        if diagnostics is not None:
            diagnostics.append({"stage": "history_correction", "corrected_text": corrected_text, "reason": "candidate_unrecognized"})
        if match is None or match.intent.name != "KoreanAssistHistoryState":
            return None
        slots = {entity.name: entity.value for entity in match.entities_list}
        corrected_candidates = corrected_local_targets(slots.get("target", ""), targets(), frozenset({"cover", "binary_sensor"}), options)
        if len(corrected_candidates) != 1:
            if diagnostics is not None:
                diagnostics[-1]["reason"] = "target_not_unique"
            if len(corrected_candidates) > 1:
                await hass.async_add_executor_job(load_responses)
                return response("history", "ambiguous")
            return None
        state = hass.states.get(corrected_candidates[0].identity)
        if state is None or not (
            state.domain == "cover" or
            (state.domain == "binary_sensor" and state.attributes.get("device_class") in _OPEN_CLASSES)
        ):
            if diagnostics is not None:
                diagnostics[-1]["reason"] = "unsupported_target"
            return None
        if diagnostics is not None:
            diagnostics[-1].update({"reason": "accepted", "target": corrected_candidates[0].identity})
    await hass.async_add_executor_job(load_responses)
    if question is None:
        slots = {entity.name: entity.value for entity in match.entities_list}
        name = match.intent.name
    all_targets = targets()
    person_intents = {"KoreanAssistHistoryPersonHome": "home", "KoreanAssistHistoryPersonAway": "not_home"}
    detection_intents = {"KoreanAssistHistoryDetected": "on", "KoreanAssistHistoryDetectionCleared": "off"}
    domains = (frozenset({"person"}) if name in person_intents else
               frozenset({"binary_sensor"}) if name in detection_intents else
               frozenset(domain for target in all_targets if target.kind == "name" for domain in target.domains))
    candidates = corrected_candidates if corrected_candidates is not None else corrected_local_targets(slots["target"], all_targets, domains, options)
    if question is not None and question.candidates:
        candidates = [candidate for candidate in candidates if candidate.identity in question.candidates]
    if len(candidates) != 1:
        if question is not None and question.failures:
            return response("history", "conversation_failed")
        choices = question.candidates if question is not None and question.candidates else tuple(candidate.identity for candidate in candidates) if len(candidates) > 1 else ()
        key = "ask_ambiguous" if len(candidates) > 1 else "ask_device"
        return HistoryQuestion(response("history", key), name, slots, corrected_text, choices, 1 if question is not None else 0)
    target = candidates[0]
    state = hass.states.get(target.identity)
    if state is None:
        return response("history", "missing_device")
    if name in detection_intents:
        # Reject a spoken detection kind that does not match the resolved entity.
        # Related files: correction.py, sentences/ko/history/.
        kind = slots.get("kind")
        device_class = state.attributes.get("device_class")
        if state.domain != "binary_sensor" or device_class not in _DETECTION_CLASSES:
            return response("history", "unsupported_detection")
        if kind is not None and device_class not in _DETECTION_KIND_CLASSES.get(kind, set()):
            return response("history", "detection_type_mismatch")
    mode = {"KoreanAssistHistoryDisconnect": "disconnect", "KoreanAssistHistoryReconnect": "reconnect"}.get(name, "state")
    if mode == "state" and _numeric_sensor(state):
        return response("history", "numeric_sensor")
    wanted = person_intents.get(name) or detection_intents.get(name) or _wanted_state(corrected_text, state)
    try:
        state_values = ("home", "not_home") if state.domain == "person" else ("on", "off", "open", "closed")
        supported_states = {value for value in state_values if _state_label(state, value)}
        change, incomplete = await _find_change(hass, request, target.identity, mode, wanted, supported_states)
        if incomplete:
            return response("history", "too_many")
        if not change:
            return response("history", "not_found")
        timestamp = dt_util.parse_datetime(change.get("at", ""))
        if timestamp is None:
            return response("history", "missing_time")
        local = dt_util.as_local(timestamp)
        today = dt_util.now().date()
        date = response("history", "today") if local.date() == today else response("history", "yesterday") if local.date() == today - timedelta(days=1) else response("history", "date", month=local.month, day=local.day)
        period = response("history", "am" if local.hour < 12 else "pm")
        hour = local.hour % 12 or 12
        label = response("history", "disconnected") if mode == "disconnect" else response("history", "reconnected") if mode == "reconnect" else _state_label(state, change.get("state"))
        if not label:
            return response("history", "unknown_state")
        if change.get("uncertain"):
            return response("history", "change_uncertain", date=date, period=period, hour=hour, minute=local.minute)
        return response("history", "changed", date=date, period=period, hour=hour, minute=local.minute, state=label)
    except Exception as error:
        _LOGGER.warning("Local history tool failed (%s)", type(error).__name__)
        return response("history", "failed")
