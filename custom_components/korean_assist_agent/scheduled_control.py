"""Manage one-time device schedules. Related files: local_tools.py, sentences/ko/scheduled_control/."""

import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import cache
from pathlib import Path
from typing import Any

import yaml
from hassil import Intents, TextSlotList, recognize, recognize_all
from homeassistant.components.conversation import ConversationInput
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .alarm import alarm_clock
from .correction import Target, parse_korean_integer
from .local_tools import async_call_local_tool, corrected_local_targets, local_target_labels
from .settings import SCHEDULED_CONTROL_PROVIDER

_LOGGER = logging.getLogger(__name__)
_SENTENCES = Path(__file__).parent / "sentences" / "ko" / "scheduled_control" / "KoreanAssistSchedulePower.yaml"
_ALARM_SENTENCES = _SENTENCES.parent.parent / "alarm" / "KoreanAssistCreateAlarm.yaml"
_POWER_DOMAINS = frozenset({"light", "switch", "fan", "climate", "media_player", "humidifier", "water_heater"})
_COVER_DOMAINS = frozenset({"cover"})
_ACTION_LABELS = {"turn_on": "켜기", "turn_off": "끄기", "open_cover": "열기", "close_cover": "닫기"}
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
    return datetime.fromisoformat(job["execute_at_local"]).strftime("%m월 %d일 %H시 %M분 %S초")


def _job_matches(job: dict, request: ScheduleRequest, device: Target, now: datetime) -> bool:
    """Match a pending one-time reservation by device, action and optional local time."""
    if job["entity_id"] != device.identity or job["action"] != request.action:
        return False
    when = datetime.fromisoformat(job["execute_at_local"]).astimezone(now.tzinfo)
    if request.clock is not None and (when.hour, when.minute) != request.clock:
        return False
    return request.day_offset is None or when.date() == now.date() + timedelta(days=request.day_offset)


# Apply configured correction to the target only. Related files: local_tools.py, conversation.py.
async def async_scheduled_control_response(
    hass: HomeAssistant, request: ConversationInput, targets: Callable[[], list[Target]],
    options: Mapping[str, Any],
) -> str | None:
    """Use the existing scheduler for the single verified device."""
    match = await hass.async_add_executor_job(_recognize_schedule, request.text)
    snapshot = None
    try:
        parsed = _parsed_request(match) if match is not None else None
        if (match is None and (_DELAY_MARKER.search(request.text) or "예약" in request.text)) or (
            parsed is not None and parsed.operation in ("Cancel", "Reschedule")
        ):
            snapshot = targets()
            labels = {
                name for _, names in local_target_labels(snapshot, _POWER_DOMAINS | _COVER_DOMAINS)
                for name in names
            }
            candidates = await hass.async_add_executor_job(_explicit_requests, request.text, labels)
            if len(candidates) > 1:
                return "예약할 기기와 시간을 하나씩 말해 주세요."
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
        if not devices:
            return "예약할 기기를 찾지 못했어요. 기기 이름을 확인해 주세요."
        if len(devices) != 1:
            return "해당하는 기기가 여러 대예요. 구역과 기기 이름을 함께 말해 주세요."
        device = devices[0]
        if parsed.operation == "Create":
            args = {"entity_id": device.identity, "action": parsed.action, "delay_seconds": parsed.delay}

    create = parsed.operation == "Create"
    tool = "AssistScheduledControlCreate" if create else "AssistScheduledControlList"
    try:
        result = await async_call_local_tool(hass, request, SCHEDULED_CONTROL_PROVIDER, tool, args)
        if result.error:
            return "기기 예약을 처리하지 못했어요. 기기와 Assist Scheduled Control 설정을 확인해 주세요."
        if create:
            if result.data.get("state") != "pending":
                return "기기 예약이 대기 상태인지 확인하지 못했어요."
            return f"{_job_time(result.data)}에 {device.labels[0]} {_ACTION_LABELS[parsed.action]}를 예약했어요."
        jobs = [
            job for job in result.data["jobs"]
            if job["state"] == "pending" and not job["weekdays"] and job["action"] in _ACTION_LABELS
        ]
        if parsed.operation in ("Cancel", "Reschedule"):
            now = dt_util.now()
            matches = [job for job in jobs if _job_matches(job, parsed, device, now)]
            if not matches:
                return "조건에 맞는 대기 중인 일회성 예약이 없어요."
            if len(matches) != 1:
                return "일치하는 예약이 여러 개예요. 기존 예약 날짜와 시각을 함께 말해 주세요."
            job = matches[0]
            args = {"job_id": job["job_id"]}
            if parsed.operation == "Reschedule":
                args["delay_seconds"] = parsed.delay
            result = await async_call_local_tool(
                hass, request, SCHEDULED_CONTROL_PROVIDER, f"AssistScheduledControl{parsed.operation}", args
            )
            operation_label = "취소" if parsed.operation == "Cancel" else "변경"
            expected_state = "cancelled" if parsed.operation == "Cancel" else "pending"
            if result.error or result.data.get("state") != expected_state:
                return f"예약을 {operation_label}하지 못했어요. 예약 목록을 다시 확인해 주세요."
            description = f"{device.labels[0]} {_ACTION_LABELS[parsed.action]} 예약"
            if parsed.operation == "Cancel":
                return f"{_job_time(job)} {description}을 취소했어요."
            return f"{description}을 {_job_time(result.data)}으로 변경했어요."
        if not jobs:
            return "대기 중인 일회성 기기 예약이 없어요."
        jobs.sort(key=lambda job: job["execute_at"])
        descriptions = []
        for job in jobs:
            state = hass.states.get(job["entity_id"])
            name = state.name if state is not None else job["entity_id"]
            descriptions.append(f"{_job_time(job)} {name} {_ACTION_LABELS[job['action']]}")
        return f"대기 중인 일회성 기기 예약은 {', '.join(descriptions)}예요."
    except Exception as error:
        _LOGGER.debug("Local device schedule failed (%s)", type(error).__name__)
        return "기기 예약 요청 결과를 확인하지 못했어요."
