"""Resolve recent state changes. Related files: conversation.py, local_tools.py, sentences/ko/history/."""

import logging
from datetime import timedelta
from functools import cache
from pathlib import Path

import yaml
from hassil import Intents, recognize
from homeassistant.util import dt as dt_util

from .local_tools import async_call_local_tool, corrected_local_targets
from .settings import HISTORY_PROVIDER

_LOGGER = logging.getLogger(__name__)
_SENTENCES = Path(__file__).parent / "sentences" / "ko" / "history" / "KoreanAssistHistory.yaml"
_UNKNOWN = {"unknown", "unavailable"}
_OPEN_CLASSES = {"door", "window", "opening", "garage_door"}
_DETECTION_CLASSES = {"motion", "occupancy", "presence", "smoke", "gas", "moisture", "vibration", "sound", "moving"}


@cache
def _intents():
    with _SENTENCES.open(encoding="utf-8") as file:
        return Intents.from_dict(yaml.safe_load(file))


def _recognize(text):
    return recognize(text, _intents())


def _state_label(state, value):
    device_class = state.attributes.get("device_class")
    if state.domain == "binary_sensor":
        if device_class in _OPEN_CLASSES:
            return {"on": "열렸어요", "off": "닫혔어요"}.get(value)
        if device_class in _DETECTION_CLASSES:
            return {"on": "감지됐어요", "off": "감지가 해제됐어요"}.get(value)
    if state.domain == "cover":
        return {"open": "열렸어요", "closed": "닫혔어요"}.get(value)
    return {"on": "켜졌어요", "off": "꺼졌어요"}.get(value)


def _wanted_state(text, state):
    if "켜졌" in text:
        return "on"
    if "꺼졌" in text:
        return "off"
    if "열렸" in text:
        return "open" if state.domain == "cover" else "on"
    if "닫혔" in text:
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
async def async_history_response(hass, request, targets, options):
    match = await hass.async_add_executor_job(_recognize, request.text)
    if match is None:
        return None
    slots = {entity.name: entity.value for entity in match.entities_list}
    all_targets = targets()
    domains = frozenset(domain for target in all_targets if target.kind == "name" for domain in target.domains)
    candidates = corrected_local_targets(slots["target"], all_targets, domains, options)
    if not candidates:
        return "해당 기기를 찾을 수 없어요."
    if len(candidates) != 1:
        return "해당하는 기기가 여러 대예요. 구역과 기기 이름을 함께 말해 주세요."
    target = candidates[0]
    state = hass.states.get(target.identity)
    if state is None:
        return "해당 기기를 찾을 수 없어요."
    mode = {"KoreanAssistHistoryDisconnect": "disconnect", "KoreanAssistHistoryReconnect": "reconnect"}.get(match.intent.name, "state")
    if mode == "state" and _numeric_sensor(state):
        return "수치형 센서의 일반 상태 변화는 조회할 수 없어요."
    wanted = _wanted_state(request.text, state)
    try:
        supported_states = {value for value in ("on", "off", "open", "closed") if _state_label(state, value)}
        change, incomplete = await _find_change(hass, request, target.identity, mode, wanted, supported_states)
        if incomplete:
            return "기록이 많아 마지막 상태 변화를 확인하지 못했어요."
        if not change:
            return "최근 7일 동안 기록된 해당 상태 변화를 찾지 못했어요."
        timestamp = dt_util.parse_datetime(change.get("at", ""))
        if timestamp is None:
            return "상태가 바뀐 시각을 확인하지 못했어요."
        local = dt_util.as_local(timestamp)
        today = dt_util.now().date()
        date = "오늘" if local.date() == today else "어제" if local.date() == today - timedelta(days=1) else f"{local.month}월 {local.day}일"
        period = "오전" if local.hour < 12 else "오후"
        hour = local.hour % 12 or 12
        label = "연결이 끊겼어요" if mode == "disconnect" else "다시 연결됐어요" if mode == "reconnect" else _state_label(state, change.get("state"))
        if not label:
            return "해당 기기의 상태 변화를 표현할 수 없어요."
        return f"{date} {period} {hour}시 {local.minute}분에 {label}."
    except Exception as error:
        _LOGGER.warning("Local history tool failed (%s)", type(error).__name__)
        return "기기 상태 이력을 조회할 수 없어요."
