"""Match Korean clock alarms and call Assist Alarm. Related files: local_tools.py, sentences/ko/alarm/."""

import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import cache
from pathlib import Path

import yaml
from hassil import Intents, recognize
from homeassistant.components.conversation import ConversationInput
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

# Measure fixed stages without request values. Related file: performance.py.
from .performance import recognize_local, timed
from .local_tools import async_call_local_tool
from .responses import load_responses, response
from .settings import ALARM_PROVIDER

_LOGGER = logging.getLogger(__name__)
_TOOLS = {
    "KoreanAssistCreateAlarm": "AssistAlarmsCreate",
    "KoreanAssistCreateWeeklyAlarm": "AssistAlarmsCreateWeekly",
    "KoreanAssistCancelAlarm": "AssistAlarmsList",
    "KoreanAssistListAlarms": "AssistAlarmsList",
    "KoreanAssistStopAlarm": "AssistAlarmsStop",
}
_WEEK_GROUPS = {
    "weekdays": ["mon", "tue", "wed", "thu", "fri"],
    "weekend": ["sat", "sun"],
    "daily": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
}
_WEEKDAY_NAMES = {
    "월요일": "mon", "화요일": "tue", "수요일": "wed", "목요일": "thu",
    "금요일": "fri", "토요일": "sat", "일요일": "sun",
    "월": "mon", "화": "tue", "수": "wed", "목": "thu",
    "금": "fri", "토": "sat", "일": "sun",
}
# Parse full and abbreviated weekday names in canonical order.
# Related files: KoreanAssistCreateWeeklyAlarm.yaml, responses/ko/alarm.yaml.
_WEEKDAY_ORDER = tuple(_WEEK_GROUPS["daily"])
_WEEKDAY_TOKEN = "(?:월요일|화요일|수요일|목요일|금요일|토요일|일요일|[월화수목금토일])"
_WEEKDAY_LIST = re.compile(
    rf"{_WEEKDAY_TOKEN}(?:\s*(?:,|과|와|이랑|랑|하고|및)?\s*{_WEEKDAY_TOKEN})*"
)
_SENTENCES = Path(__file__).parent / "sentences" / "ko" / "alarm"


# Keep only validated alarm slots while requesting one missing value.
# Related files: conversation.py, responses/ko/alarm.yaml.
@dataclass(frozen=True)
class AlarmQuestion:
    speech: str
    name: str
    slots: dict
    field: str
    failures: int = 0


@cache
def _load_intents() -> Intents:
    """Load the bundled HA sentence templates off the event loop."""
    documents = []
    for path in sorted(_SENTENCES.glob("*.yaml")):
        with path.open(encoding="utf-8") as file:
            documents.append(yaml.safe_load(file))
    return Intents.from_dict(
        {
            "language": "ko",
            **{
                key: {
                    name: value
                    for document in documents
                    for name, value in document.get(key, {}).items()
                }
                for key in ("intents", "lists", "expansion_rules")
            },
        }
    )


def _recognize_alarm(text: str):
    """Recognize numeric slots and common spoken Korean hour forms."""
    return recognize(text, _load_intents())


# Accept only complete weekday lists; never infer a range or silently discard words.
# Related files: KoreanAssistCreateWeeklyAlarm.yaml, responses/ko/alarm.yaml.
def _parse_weekdays(text: str) -> list[str] | None:
    text = text.strip()
    if text.startswith("매주 "):
        text = text[3:].strip()
    if text.endswith("마다"):
        text = text[:-2].strip()
    if text == "평일":
        return list(_WEEK_GROUPS["weekdays"])
    if text == "주말":
        return list(_WEEK_GROUPS["weekend"])
    if text == "매일":
        return list(_WEEKDAY_ORDER)
    if not _WEEKDAY_LIST.fullmatch(text):
        return None
    selected = {_WEEKDAY_NAMES[match.group()] for match in re.finditer(_WEEKDAY_TOKEN, text)}
    return [day for day in _WEEKDAY_ORDER if day in selected]


# Reuse clock slots across alarm schedules. Related files: KoreanAssistCreateAlarm.yaml, KoreanAssistCreateWeeklyAlarm.yaml.
def alarm_clock(slots: dict) -> tuple[int, int]:
    """Resolve the requested local hour and minute."""
    hour = int(slots["hour"])
    minute = int(slots.get("minute", 0))
    period = slots.get("period")
    if period is not None:
        if not 1 <= hour <= 12:
            raise ValueError(response("alarm", "invalid_hour"))
        hour = hour % 12 + (12 if period == "pm" else 0)
    elif 1 <= hour <= 12:
        raise ValueError(response("alarm", "missing_period"))
    return hour, minute


def _alarm_time(now: datetime, slots: dict) -> datetime:
    """Resolve a future alarm in the configured local time zone."""
    hour, minute = alarm_clock(slots)
    day = slots.get("day")
    alarm = (now + timedelta(days=day or 0)).replace(
        hour=hour, minute=minute, second=0, microsecond=0, fold=0
    )
    if alarm <= now and day is None:
        alarm += timedelta(days=1)
    if alarm <= now:
        raise ValueError(response("alarm", "past_time"))
    if alarm.astimezone(UTC).astimezone(now.tzinfo) != alarm:
        raise ValueError(response("alarm", "invalid_local_time"))
    return alarm


def _job_time(job: dict) -> str:
    """Format the next scheduled local run returned by Assist Alarm."""
    return datetime.fromisoformat(job["execute_at_local"]).strftime(response("alarm", "time_format"))


# Cancel only a uniquely identified pending one-time alarm. Related file: KoreanAssistCancelAlarm.yaml.
async def _async_cancel_alarm(
    hass: HomeAssistant,
    request: ConversationInput,
    jobs: list[dict],
    alarm: datetime,
    *,
    match_date: bool,
    slots: dict | None = None,
) -> str | AlarmQuestion:
    matches = []
    for job in jobs:
        scheduled = datetime.fromisoformat(job["execute_at_local"]).astimezone(alarm.tzinfo)
        if (scheduled.hour, scheduled.minute) == (alarm.hour, alarm.minute) and (
            not match_date or scheduled.date() == alarm.date()
        ):
            matches.append(job)
    if not matches:
        return response("alarm", "cancel_missing")
    if len(matches) != 1:
        if not match_date:
            return AlarmQuestion(response("alarm", "ask_date"), "KoreanAssistCancelAlarm", slots or {}, "day")
        return response("alarm", "cancel_ambiguous")
    job = matches[0]
    if job.get("weekdays"):
        return response("alarm", "cancel_recurring")
    result = await async_call_local_tool(
        hass, request, ALARM_PROVIDER, "AssistAlarmsCancel", {"job_id": job["job_id"]}
    )
    if result.error or result.data.get("state") != "cancelled":
        return response("alarm", "cancel_failed")
    return response("alarm", "cancelled", time=_job_time(job))


# Include executor waits and execution. Related file: performance.py.
@timed("route_alarm")
async def async_alarm_response(
    hass: HomeAssistant, request: ConversationInput, question: AlarmQuestion | None = None,
) -> str | AlarmQuestion | None:
    """Return speech for owned alarm requests, or None for other requests."""
    await hass.async_add_executor_job(load_responses)
    if question is None:
        match = await recognize_local(hass, "recognition_alarm", _recognize_alarm, request.text)
        if match is None:
            return None
        name = match.intent.name
        slots = {entity.name: entity.value for entity in match.entities_list}
    else:
        text = request.text.strip()
        if text in ("취소", "그만", "아니", "됐어", "그만해"):
            return response("alarm", "conversation_cancelled")
        # An explicit new alarm command starts a fresh request.
        # Related files: conversation.py, sentences/ko/alarm/.
        if "알람" in text or "알랑" in text:
            return await async_alarm_response(hass, request)
        if re.search(r"(?:켜|꺼|열어|닫아|틀어|멈춰|알려|보여)(?:\s*(?:줘|주세요|줄래))?$", text):
            return None
        slots = dict(question.slots)
        name = question.name
        if question.field == "period" and text in ("오전", "아침", "새벽", "오후", "낮", "저녁"):
            slots["period"] = "am" if text in ("오전", "아침", "새벽") else "pm"
        elif question.field == "day" and text in ("오늘", "내일", "모레"):
            slots["day"] = {"오늘": 0, "내일": 1, "모레": 2}[text]
        elif question.field == "weekdays":
            weekdays = _parse_weekdays(text)
            if weekdays:
                slots["weekdays"] = weekdays
        elif question.field == "hour":
            match = await recognize_local(hass, "recognition_alarm", _recognize_alarm, f"{text} 알람 설정")
            if match is not None:
                slots.update({entity.name: entity.value for entity in match.entities_list})
        if question.field not in slots:
            if question.failures:
                return response("alarm", "conversation_failed")
            key = "retry_weekdays" if question.field == "weekdays" else "retry_answer"
            return AlarmQuestion(response("alarm", key), name, slots, question.field, 1)
    arguments = {}
    alarm = None
    if name == "KoreanAssistCreateWeeklyAlarm" and "weekdays" not in slots:
        if "week_group" in slots:
            slots["weekdays"] = list(_WEEK_GROUPS[slots["week_group"]])
        elif "weekday_text" in slots:
            slots["weekdays"] = _parse_weekdays(slots.pop("weekday_text"))
        if not slots.get("weekdays"):
            slots.pop("weekdays", None)
            return AlarmQuestion(response("alarm", "ask_weekdays"), name, slots, "weekdays")
    if name in ("KoreanAssistCreateAlarm", "KoreanAssistCreateWeeklyAlarm", "KoreanAssistCancelAlarm"):
        if "hour" not in slots:
            key = "ask_cancel_time" if name == "KoreanAssistCancelAlarm" else "ask_time"
            return AlarmQuestion(response("alarm", key), name, slots, "hour")
        if 1 <= int(slots["hour"]) <= 12 and "period" not in slots:
            return AlarmQuestion(response("alarm", "ask_period"), name, slots, "period")
    # Submit a weekly rule only after the weekdays and clock are complete.
    # Related files: conversation.py, responses/ko/alarm.yaml.
    try:
        if name == "KoreanAssistCreateWeeklyAlarm":
            hour, minute = alarm_clock(slots)
            weekdays = slots["weekdays"]
            label = (
                response("alarm", slots["week_group"]) if "week_group" in slots
                else response("alarm", "weekday_separator").join(
                    response("alarm", f"day_{day}") for day in weekdays
                )
            )
            arguments = {"weekdays": weekdays, "at_time": f"{hour:02d}:{minute:02d}"}
        elif name in ("KoreanAssistCreateAlarm", "KoreanAssistCancelAlarm"):
            alarm = _alarm_time(dt_util.now(), slots)
            if name == "KoreanAssistCreateAlarm":
                arguments["execute_at"] = alarm.isoformat()
    except ValueError as error:
        if str(error) in (response("alarm", "past_time"), response("alarm", "invalid_local_time")):
            remaining = {key: value for key, value in slots.items() if key not in ("hour", "minute", "period")}
            return AlarmQuestion(str(error), name, remaining, "hour")
        return str(error) if name == "KoreanAssistCancelAlarm" else None
    try:
        result = await async_call_local_tool(
            hass, request, ALARM_PROVIDER, _TOOLS[name], arguments
        )
        if result.error:
            if result.data.get("error") == "target_satellite_required":
                return response("alarm", "satellite_required")
            return response("alarm", "tool_error")
        if name == "KoreanAssistCreateAlarm":
            return response("alarm", "created", time=_job_time(result.data))
        if name == "KoreanAssistCreateWeeklyAlarm":
            return response("alarm", "weekly_created", label=label, hour=hour, minute=minute, next_time=_job_time(result.data))
        if name == "KoreanAssistStopAlarm":
            return response("alarm", "stopped" if result.data["stopped"] else "not_ringing")
        jobs = [job for job in result.data["jobs"] if job["state"] == "pending"]
        if name == "KoreanAssistCancelAlarm" and alarm is not None:
            return await _async_cancel_alarm(
                hass, request, jobs, alarm, match_date="day" in slots, slots=slots,
            )
        if not jobs:
            return response("alarm", "empty")
        jobs.sort(key=lambda job: job["execute_at"])
        times = ", ".join(_job_time(job) for job in jobs)
        return response("alarm", "list", times=times)
    except Exception as error:
        _LOGGER.debug("Local alarm tool failed (%s)", type(error).__name__)
        return response("alarm", "failed")
