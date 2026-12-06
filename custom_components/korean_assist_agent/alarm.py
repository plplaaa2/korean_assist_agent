"""Match Korean clock alarms and call Assist Alarm. Related files: local_tools.py, sentences/ko/alarm/."""

import logging
from datetime import UTC, datetime, timedelta
from functools import cache
from pathlib import Path

import yaml
from hassil import Intents, recognize
from homeassistant.components.conversation import ConversationInput
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .local_tools import async_call_local_tool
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
    "weekdays": ("평일", ["mon", "tue", "wed", "thu", "fri"]),
    "weekend": ("주말", ["sat", "sun"]),
}
_SENTENCES = Path(__file__).parent / "sentences" / "ko" / "alarm"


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


# Reuse clock slots across alarm schedules. Related files: KoreanAssistCreateAlarm.yaml, KoreanAssistCreateWeeklyAlarm.yaml.
def alarm_clock(slots: dict) -> tuple[int, int]:
    """Resolve the requested local hour and minute."""
    hour = int(slots["hour"])
    minute = int(slots.get("minute", 0))
    period = slots.get("period")
    if period is not None:
        if not 1 <= hour <= 12:
            raise ValueError("오전이나 오후에는 1시부터 12시까지 말해 주세요.")
        hour = hour % 12 + (12 if period == "pm" else 0)
    elif 1 <= hour <= 12:
        raise ValueError("오전인지 오후인지 함께 말해 주세요.")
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
        raise ValueError("이미 지난 시각이에요. 앞으로 울릴 시각을 말해 주세요.")
    if alarm.astimezone(UTC).astimezone(now.tzinfo) != alarm:
        raise ValueError("현지 시각에 없는 시간이에요. 다른 시각을 말해 주세요.")
    return alarm


def _job_time(job: dict) -> str:
    """Format the next scheduled local run returned by Assist Alarm."""
    return datetime.fromisoformat(job["execute_at_local"]).strftime("%m월 %d일 %H시 %M분")


# Cancel only a uniquely identified pending one-time alarm. Related file: KoreanAssistCancelAlarm.yaml.
async def _async_cancel_alarm(
    hass: HomeAssistant,
    request: ConversationInput,
    jobs: list[dict],
    alarm: datetime,
    *,
    match_date: bool,
) -> str:
    matches = []
    for job in jobs:
        scheduled = datetime.fromisoformat(job["execute_at_local"]).astimezone(alarm.tzinfo)
        if (scheduled.hour, scheduled.minute) == (alarm.hour, alarm.minute) and (
            not match_date or scheduled.date() == alarm.date()
        ):
            matches.append(job)
    if not matches:
        return "그 시각에 예약된 알람이 없어요."
    if len(matches) != 1:
        if not match_date:
            return "같은 시각에 예약된 알람이 여러 개 있어요. 날짜도 함께 말해 주세요."
        return "같은 날짜와 시각의 알람이 여러 개 있어요. Assist Alarm에서 예약을 확인해 주세요."
    job = matches[0]
    if job.get("weekdays"):
        return "그 시각의 알람은 요일 반복 알람이에요. Assist Alarm에서 반복 일정을 관리해 주세요."
    result = await async_call_local_tool(
        hass, request, ALARM_PROVIDER, "AssistAlarmsCancel", {"job_id": job["job_id"]}
    )
    if result.error or result.data.get("state") != "cancelled":
        return "알람을 취소하지 못했어요. 알람 목록을 다시 확인해 주세요."
    return f"{_job_time(job)} 알람을 취소했어요."


async def async_alarm_response(
    hass: HomeAssistant, request: ConversationInput
) -> str | None:
    """Return speech for owned alarm requests, or None for other requests."""
    match = await hass.async_add_executor_job(_recognize_alarm, request.text)
    if match is None:
        return None
    name = match.intent.name
    arguments = {}
    alarm = None
    slots = {entity.name: entity.value for entity in match.entities_list}
    if name == "KoreanAssistCancelAlarm" and "hour" not in slots:
        return "몇 시 알람을 취소할까요? 내일 오전 7시 알람 취소, 처럼 말해 주세요."
    # Leave incomplete creation requests to the existing fallback. Related file: conversation.py.
    try:
        if name == "KoreanAssistCreateWeeklyAlarm":
            hour, minute = alarm_clock(slots)
            label, weekdays = _WEEK_GROUPS[slots["week_group"]]
            arguments = {"weekdays": weekdays, "at_time": f"{hour:02d}:{minute:02d}"}
        elif name in ("KoreanAssistCreateAlarm", "KoreanAssistCancelAlarm"):
            alarm = _alarm_time(dt_util.now(), slots)
            if name == "KoreanAssistCreateAlarm":
                arguments["execute_at"] = alarm.isoformat()
    except ValueError as error:
        return str(error) if name == "KoreanAssistCancelAlarm" else None
    try:
        result = await async_call_local_tool(
            hass, request, ALARM_PROVIDER, _TOOLS[name], arguments
        )
        if result.error:
            if result.data.get("error") == "target_satellite_required":
                return "알람을 관리할 스피커의 Assist 기기에서 다시 요청해 주세요."
            return "이 기기에서 알람을 처리하지 못했어요. Assist Alarm 설정을 확인해 주세요."
        if name == "KoreanAssistCreateAlarm":
            return f"{_job_time(result.data)}에 알람을 설정했어요."
        if name == "KoreanAssistCreateWeeklyAlarm":
            return f"{label} {hour:02d}시 {minute:02d}분에 반복 알람을 설정했어요. 다음 알람은 {_job_time(result.data)}이에요."
        if name == "KoreanAssistStopAlarm":
            return "울리는 알람을 멈췄어요." if result.data["stopped"] else "지금 울리는 알람이 없어요."
        jobs = [job for job in result.data["jobs"] if job["state"] == "pending"]
        if name == "KoreanAssistCancelAlarm" and alarm is not None:
            return await _async_cancel_alarm(
                hass, request, jobs, alarm, match_date="day" in slots
            )
        if not jobs:
            return "예약된 알람이 없어요."
        jobs.sort(key=lambda job: job["execute_at"])
        times = ", ".join(_job_time(job) for job in jobs)
        return f"예약된 알람은 {times}이에요."
    except Exception as error:
        _LOGGER.debug("Local alarm tool failed (%s)", type(error).__name__)
        return "알람 요청 결과를 확인하지 못했어요."
