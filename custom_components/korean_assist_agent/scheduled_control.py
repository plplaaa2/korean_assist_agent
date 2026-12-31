"""Manage one-time device schedules. Related files: local_tools.py, sentences/ko/scheduled_control/."""

import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from functools import cache
from pathlib import Path
from typing import Any

import yaml
from hassil import Intents, TextSlotList, recognize, recognize_all
from homeassistant.components.conversation import ConversationInput
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

# Measure fixed stages without request values. Related file: performance.py.
from .performance import recognize_local, timed
from .alarm import _recognize_alarm, alarm_clock
from .correction import Target, parse_korean_integer
from .local_tools import async_call_local_tool, corrected_local_targets, local_target_labels
from .responses import load_responses, response
from .settings import SCHEDULED_CONTROL_PROVIDER

_LOGGER = logging.getLogger(__name__)
_SENTENCES = Path(__file__).parent / "sentences" / "ko" / "scheduled_control" / "KoreanAssistSchedulePower.yaml"
_ALARM_SENTENCES = _SENTENCES.parent.parent / "alarm" / "KoreanAssistCreateAlarm.yaml"
_POWER_DOMAINS = frozenset({"light", "switch", "fan", "climate", "media_player", "humidifier", "water_heater"})
_COVER_DOMAINS = frozenset({"cover"})
_ACTIONS = frozenset({"turn_on", "turn_off", "open_cover", "close_cover"})
_OPERATIONS = {
    "KoreanAssistSchedulePower": "Create",
    "KoreanAssistListScheduledPower": "List",
    "KoreanAssistCancelScheduledPower": "Cancel",
    "KoreanAssistReschedulePower": "Reschedule",
}
_UNIT_SECONDS = {"시간": 3600, "분": 60, "초": 1}
_DURATION_PART = re.compile(r"\s*([0-9]+|[가-힣]+?(?:\s+[가-힣]+?)*?)\s*(시간|분|초)")
_DELAY_MARKER = re.compile(r"(?:시간|분|초)\s*(?:뒤|후|있다가)")
_MAX_DELAY = 7 * 24 * 60 * 60


@dataclass(frozen=True)
class ScheduleRequest:
    """Hold only the validated slots needed for one schedule operation."""

    operation: str
    target: str = ""
    action: str = ""
    delay: int | None = None
    clock: tuple[int, int] | None = None
    day_offset: int | None = None


# Retain the requested operation until the user identifies a device or reservation.
# Related files: conversation.py, responses/ko/scheduled_control.yaml.
@dataclass(frozen=True)
class ScheduleQuestion:
    speech: str
    parsed: ScheduleRequest
    field: str
    failures: int = 0
    candidates: tuple[str, ...] = ()


@cache
def _load_intents() -> Intents:
    """Load the bundled schedule templates off the event loop."""
    with _SENTENCES.open(encoding="utf-8") as file:
        sentences = yaml.safe_load(file)
    # Share clock expressions with alarms. Related file: KoreanAssistCreateAlarm.yaml.
    with _ALARM_SENTENCES.open(encoding="utf-8") as file:
        alarm = yaml.safe_load(file)
    sentences["lists"].update(alarm["lists"])
    for rule in ("alarm_time", "alarm_clock"):
        sentences["expansion_rules"][rule] = alarm["expansion_rules"][rule]
    return Intents.from_dict(sentences)


def _recognize_schedule(text: str):
    """Parse a one-time power request or a read-only schedule query."""
    return recognize(text, _load_intents())


def _delay_seconds(text: str) -> int | None:
    """Accept only a complete duration with unique, ordered units."""
    remaining = text.strip()
    previous_unit = _MAX_DELAY
    total = 0
    while remaining:
        part = _DURATION_PART.match(remaining)
        if part is None:
            return None
        amount = parse_korean_integer(part[1])
        unit = _UNIT_SECONDS[part[2]]
        if amount is None or unit >= previous_unit:
            return None
        total += amount * unit
        previous_unit = unit
        remaining = remaining[part.end():].lstrip()
    return total if 1 <= total <= _MAX_DELAY else None


def _parsed_request(match) -> ScheduleRequest | None:
    """Convert matched slots into a one-time schedule request."""
    operation = _OPERATIONS[match.intent.name]
    if operation == "List":
        return ScheduleRequest(operation)
    slots = {entity.name: entity.value for entity in match.entities_list}
    delay = _delay_seconds(slots["duration"]) if "duration" in slots else None
    if operation in ("Create", "Reschedule") and delay is None:
        return None
    return ScheduleRequest(
        operation, slots["target"], slots["action"], delay,
        alarm_clock(slots) if "hour" in slots else None, slots.get("day"),
    )


def _explicit_requests(text: str, labels: set[str]) -> set[ScheduleRequest]:
    """Use exact registered labels to separate adjacent target and duration slots."""
    if not labels:
        return set()
    results = recognize_all(
        text,
        _load_intents(),
        slot_lists={"schedule_target": TextSlotList.from_strings(sorted(labels), allow_template=False)},
    )
    candidates: set[ScheduleRequest] = set()
    for match in results:
        parsed = _parsed_request(match)
        if parsed is not None and parsed.operation != "List":
            candidates.add(parsed)
    return candidates


def _job_time(job: dict) -> str:
    """Format the scheduled local execution time from the provider."""
    return datetime.fromisoformat(job["execute_at_local"]).strftime(response("scheduled_control", "time_format"))


def _job_matches(job: dict, request: ScheduleRequest, device: Target, now: datetime) -> bool:
    """Match a pending one-time reservation by device, action and optional local time."""
    if job["entity_id"] != device.identity or job["action"] != request.action:
        return False
    when = datetime.fromisoformat(job["execute_at_local"]).astimezone(now.tzinfo)
    if request.clock is not None and (when.hour, when.minute) != request.clock:
        return False
    return request.day_offset is None or when.date() == now.date() + timedelta(days=request.day_offset)


# Apply configured correction to the target only. Related files: local_tools.py, conversation.py.
# Include executor waits and execution. Related file: performance.py.
@timed("route_schedule")
async def async_scheduled_control_response(
    hass: HomeAssistant, request: ConversationInput, targets: Callable[[], list[Target]],
    options: Mapping[str, Any], question: ScheduleQuestion | None = None,
) -> str | ScheduleQuestion | None:
    """Use the existing scheduler for the single verified device."""
    await hass.async_add_executor_job(load_responses)
    snapshot = None
    if question is not None:
        text = request.text.strip()
        if text in ("취소", "그만", "아니", "됐어", "그만해"):
            return response("scheduled_control", "conversation_cancelled")
        if re.search(r"(?:켜|꺼|열어|닫아|틀어|멈춰|알려|보여)(?:\s*(?:줘|주세요|줄래))?$", text) or "예약" in text:
            return None
        parsed = question.parsed
        if question.field == "target":
            parsed = replace(parsed, target=text)
        else:
            match = await recognize_local(hass, "recognition_scheduled_control", _recognize_alarm, f"{text} 알람 설정")
            slots = {entity.name: entity.value for entity in match.entities_list} if match else {}
            try:
                clock = alarm_clock(slots) if "hour" in slots else None
            except ValueError:
                clock = None
            if clock is None:
                if question.failures:
                    return response("scheduled_control", "conversation_failed")
                return ScheduleQuestion(response("scheduled_control", "retry_time"), parsed, "time", 1)
            parsed = replace(parsed, clock=clock, day_offset=slots.get("day"))
    else:
        match = await recognize_local(hass, "recognition_scheduled_control", _recognize_schedule, request.text)
        parsed = None
    try:
        if question is None:
            parsed = _parsed_request(match) if match is not None else None
        if question is None and ((match is None and (_DELAY_MARKER.search(request.text) or "예약" in request.text)) or (
            parsed is not None and parsed.operation in ("Cancel", "Reschedule")
        )):
            snapshot = targets()
            labels = {
                name for _, names in local_target_labels(snapshot, _POWER_DOMAINS | _COVER_DOMAINS)
                for name in names
            }
            candidates = await recognize_local(hass, "recognition_scheduled_control", _explicit_requests, request.text, labels)
            if len(candidates) > 1:
                return response("scheduled_control", "multiple_requests")
            parsed = next(iter(candidates), parsed)
    except ValueError as error:
        return str(error)
    if parsed is None:
        return None

    args = {}
    if parsed.operation != "List":
        domains = _COVER_DOMAINS if parsed.action in ("open_cover", "close_cover") else _POWER_DOMAINS
        devices = corrected_local_targets(
            parsed.target, snapshot if snapshot is not None else targets(), domains, options,
        )
        if question is not None and question.field == "target" and question.candidates:
            devices = [device for device in devices if device.identity in question.candidates]
        if not devices:
            if question is not None and question.field == "target" and question.failures:
                return response("scheduled_control", "conversation_failed")
            failures = 1 if question is not None and question.field == "target" else 0
            candidates = question.candidates if question is not None and question.field == "target" else ()
            return ScheduleQuestion(response("scheduled_control", "ask_device"), parsed, "target", failures, candidates)
        if len(devices) != 1:
            if question is not None and question.field == "target" and question.failures:
                return response("scheduled_control", "conversation_failed")
            failures = 1 if question is not None and question.field == "target" else 0
            return ScheduleQuestion(response("scheduled_control", "ask_ambiguous_device"), parsed, "target", failures, tuple(device.identity for device in devices))
        device = devices[0]
        if parsed.operation == "Create":
            args = {"entity_id": device.identity, "action": parsed.action, "delay_seconds": parsed.delay}

    create = parsed.operation == "Create"
    tool = "AssistScheduledControlCreate" if create else "AssistScheduledControlList"
    try:
        result = await async_call_local_tool(hass, request, SCHEDULED_CONTROL_PROVIDER, tool, args)
        if result.error:
            return response("scheduled_control", "tool_error")
        if create:
            if result.data.get("state") != "pending":
                return response("scheduled_control", "not_pending")
            return response("scheduled_control", "created", time=_job_time(result.data), device=device.labels[0], action=response("scheduled_control", f"action_{parsed.action}"))
        jobs = [
            job for job in result.data["jobs"]
            if job["state"] == "pending" and not job["weekdays"] and job["action"] in _ACTIONS
        ]
        if parsed.operation in ("Cancel", "Reschedule"):
            now = dt_util.now()
            matches = [job for job in jobs if _job_matches(job, parsed, device, now)]
            if not matches:
                return response("scheduled_control", "no_matches")
            if len(matches) != 1:
                if question is not None and question.field == "time" and question.failures:
                    return response("scheduled_control", "conversation_failed")
                failures = 1 if question is not None and question.field == "time" else 0
                return ScheduleQuestion(response("scheduled_control", "ask_existing_time"), parsed, "time", failures)
            job = matches[0]
            args = {"job_id": job["job_id"]}
            if parsed.operation == "Reschedule":
                args["delay_seconds"] = parsed.delay
            result = await async_call_local_tool(
                hass, request, SCHEDULED_CONTROL_PROVIDER, f"AssistScheduledControl{parsed.operation}", args
            )
            operation_label = response("scheduled_control", "operation_cancel" if parsed.operation == "Cancel" else "operation_reschedule")
            expected_state = "cancelled" if parsed.operation == "Cancel" else "pending"
            if result.error or result.data.get("state") != expected_state:
                return response("scheduled_control", "operation_failed", operation=operation_label)
            description = response("scheduled_control", "description", device=device.labels[0], action=response("scheduled_control", f"action_{parsed.action}"))
            if parsed.operation == "Cancel":
                return response("scheduled_control", "cancelled", time=_job_time(job), description=description)
            return response("scheduled_control", "rescheduled", description=description, time=_job_time(result.data))
        if not jobs:
            return response("scheduled_control", "empty")
        jobs.sort(key=lambda job: job["execute_at"])
        descriptions = []
        for job in jobs:
            state = hass.states.get(job["entity_id"])
            name = state.name if state is not None else job["entity_id"]
            descriptions.append(response("scheduled_control", "list_item", time=_job_time(job), device=name, action=response("scheduled_control", f"action_{job['action']}")))
        return response("scheduled_control", "list", items=", ".join(descriptions))
    except Exception as error:
        _LOGGER.debug("Local device schedule failed (%s)", type(error).__name__)
        return response("scheduled_control", "unknown")
