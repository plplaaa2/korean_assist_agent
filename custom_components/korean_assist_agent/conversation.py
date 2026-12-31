"""Delegate Assist requests to the built-in agent. Related files: __init__.py, config_flow.py."""

import re
from dataclasses import replace
from functools import partial
from time import monotonic

from homeassistant.components import conversation
from homeassistant.components.conversation.chat_log import AssistantContent, async_get_chat_log
from homeassistant.components.conversation.default_agent import DefaultAgent
from homeassistant.components.conversation.trace import (
    ConversationTraceEventType,
    async_conversation_trace_append,
)
from homeassistant.components.homeassistant.exposed_entities import async_should_expose
from homeassistant.components.vacuum import VacuumEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import area_registry, device_registry, entity_registry, floor_registry, intent, llm
from homeassistant.helpers.chat_session import async_get_chat_session
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .alarm import AlarmQuestion, async_alarm_response
from .climate import async_climate_response
from .correction import (
    TIMER_CONTROL_INTENTS,
    Target,
    TimerCorrection,
    area_candidate,
    compound_area_name_input,
    exact_state_candidate,
    name_slot_candidate,
    named_state_query,
    normalize_query_ending,
    request_ending_candidates,
    timer_request_correction,
)
from .fallback import async_fallback_agents, is_weather_query
from .history import HistoryQuestion, async_history_response
from .llm_api import KoreanAssistAPI
from .performance import clear_previews, preview_scope, recognize_preview, request_timing, timed
from .google_tv import GoogleTVQuestion, async_google_tv_response
from .radio import RadioQuestion, async_radio_response
from .scheduled_control import ScheduleQuestion, async_scheduled_control_response
from .weather import WeatherQuestion, async_matches_weather, async_weather_response
from .settings import (
    ALARM_PROVIDER,
    CLIMATE_PROVIDER,
    AREA,
    AREA_THRESHOLD,
    DEBUG,
    FALLBACK_AGENT,
    GOOGLE_TV_PROVIDER,
    HISTORY_PROVIDER,
    LLM_FIRST,
    LOCAL_TOOL_PROVIDERS,
    MASTER,
    NAME,
    NAME_THRESHOLD,
    SCHEDULED_CONTROL_PROVIDER,
    SPACING,
    SWITCH_DEFAULTS,
    WEATHER_QUERY,
    similarity_score,
    weather_priority_selected,
)
# Limit candidates to known intent domains. Related file: correction.py.
_VACUUM_CLEAN_AREA = "HassVacuumCleanArea"
_TARGET_DOMAINS = {
    "HassClimateSetFanMode": "climate",
    "HassClimateSetTemperature": "climate",
    "HassFanSetSpeed": "fan",
    "HassLightSet": "light",
    "HassSetPosition": "cover",
    "HassSetVolume": "media_player",
    "HassSetVolumeRelative": "media_player",
    _VACUUM_CLEAN_AREA: "vacuum",
}
# Prompt for one retry when similarity falls between 40 and the configured threshold.
# Related files: correction.py, tests/test_correction.py.
_TARGET_RETRY_MIN_SCORE = 40
_TARGET_RETRY_PROMPT = "대상을 찾지 못했어요. 명령을 다시 말해 주세요."
_TARGET_RETRY_MARKER = object()
_ALARM_QUESTION_MARKER = object()
_SCHEDULE_QUESTION_MARKER = object()
_RADIO_QUESTION_MARKER = object()
_GOOGLE_TV_QUESTION_MARKER = object()
_HISTORY_QUESTION_MARKER = object()
_WEATHER_QUESTION_MARKER = object()

# Split immediate action variations while preserving per-clause correction.
# Related files: correction.py, tests/test_correction.py.
def _power_commands(text: str, labels: tuple[str, ...] = ()) -> list[str]:
    text = text.strip().rstrip(".!")
    action_pattern = r"(?:켜|꺼|열어|닫아)(?:\s*(?:줘요|주세요|줘|줄래))?"
    if re.search(r"예약|타이머|알람|\d+시|시\s*에|(?:분|초|시간)\s*(?:뒤|후)|내일|말고|않|말아|말라|으면|다면|싶|[?？]", text):
        return []
    commands = []
    text = re.sub(
        r"(\s+(?:켜고|끄고|열고|닫고|(?:켜|꺼|열어|닫아)\s*주고))(?:,\s*|\s+)그리고\s+",
        r"\1 ", text,
    )
    for sentence in re.split(r"\s+그리고\s+", text):
        parts = re.split(
            r"\s+(켜고|끄고|열고|닫고|(?:켜|꺼|열어|닫아)\s*주고)(?:,\s*|\s+)",
            sentence,
        )
        for target, action in zip(parts[::2], parts[1::2]):
            ending = {"켜고": "켜", "끄고": "꺼", "열고": "열어", "닫고": "닫아"}.get(action)
            if ending is None:
                ending = re.sub(r"\s*주고$", "", action)
            commands.append(f"{target} {ending} 줘")
        commands.append(parts[-1])
    expanded = []
    for command in commands:
        match = re.fullmatch(r"(.+?)\s+(" + action_pattern + r")", command)
        if match is None:
            return []
        targets, action = match.groups()
        # Protect registered names and aliases before interpreting Korean particles.
        # Related files: correction.py, tests/test_correction.py.
        protected = [
            found.span() for label in labels if label
            for found in re.finditer(r"(?<!\S)" + re.escape(label) + r"(?=\s|,|과|와|이랑|랑|하고|$)", targets, re.IGNORECASE)
        ]
        boundaries = [
            found for found in re.finditer(r"(?:이랑|하고|과|와|랑)\s+|,\s*", targets)
            if not any(start <= found.start() < end for start, end in protected)
        ]
        start = 0
        for boundary in boundaries:
            target = targets[start:boundary.start()].strip()
            if not target:
                return []
            expanded.append(f"{target} {action}")
            start = boundary.end()
        target = targets[start:].strip()
        if not target:
            return []
        expanded.append(f"{target} {action}")
    return expanded if len(expanded) > 1 else []


# Build local responses and preserve follow-up state. Related files: weather.py, alarm.py, history.py, radio.py, scheduled_control.py.
def _local_response(speech, user_input, chat_log, history_debug=None, add_debug=None):
    markers = (
        (AlarmQuestion, _ALARM_QUESTION_MARKER),
        (ScheduleQuestion, _SCHEDULE_QUESTION_MARKER),
        (RadioQuestion, _RADIO_QUESTION_MARKER),
        (GoogleTVQuestion, _GOOGLE_TV_QUESTION_MARKER),
        (HistoryQuestion, _HISTORY_QUESTION_MARKER),
        (WeatherQuestion, _WEATHER_QUESTION_MARKER),
    )
    for question_type, marker in markers:
        if isinstance(speech, question_type):
            question = speech
            speech = question.speech
            if hasattr(chat_log, "async_add_assistant_content_without_tools"):
                chat_log.async_add_assistant_content_without_tools(
                    AssistantContent(
                        agent_id=user_input.agent_id,
                        content=speech,
                        native=(marker, monotonic(), (user_input.device_id, user_input.satellite_id), question),
                    )
                )
                response = intent.IntentResponse(language=user_input.language)
                response.async_set_speech(speech)
                return conversation.ConversationResult(response, chat_log.conversation_id, continue_conversation=True)
            break
    response = intent.IntentResponse(language=user_input.language)
    response.async_set_speech(speech)
    if history_debug and add_debug:
        add_debug(response, {"original_text": user_input.text, "steps": history_debug})
    return conversation.ConversationResult(response, chat_log.conversation_id)

_SCENE_TEMPLATES = {
    "{name} [장면|모드] [활성화|<turn>] [켜|작동|켜줘|켜줄래]",
    "{area}에서 {name} 장면 켜줘",
    "{area} {name} 장면으로 바꿔줘",
    "{name} 장면을 {area}에서 켜줘",
}


# Retry weak matches and rejected correction previews without executing either command.
# Related files: correction.py, tests/test_correction.py.
def _needs_similarity_retry(diagnostics: dict[str, object] | None) -> bool:
    if not isinstance(diagnostics, dict):
        return False
    if diagnostics.get("verified_entity") or diagnostics.get("verified_area"):
        return False
    area_debug = diagnostics.get("area_correction")
    candidates = [
        diagnostics,
        diagnostics.get("state_name_correction"),
        area_debug,
        area_debug.get("name_correction") if isinstance(area_debug, dict) else None,
    ]
    for entry in candidates:
        if not isinstance(entry, dict):
            continue
        top = entry.get("top")
        threshold = entry.get("threshold")
        if (
            isinstance(top, int)
            and isinstance(threshold, int)
            and top > _TARGET_RETRY_MIN_SCORE
            and (top < threshold or entry.get("intent_preview") == "unverified")
        ):
            return True
    return False


# Preserve resolved slot values rather than the spoken spelling. Related file: correction.py.
def _slot_values(preview: dict) -> dict[str, object]:
    return {name: slot["value"] for name, slot in preview.get("details", {}).items()}


def _preserves_recognition(
    original: dict, candidate: dict, corrected: set[str], *, absorbed: frozenset[str] = frozenset(),
) -> bool:
    if (
        not candidate.get("match")
        or candidate.get("unmatched_slots")
        or candidate.get("intent") != original.get("intent")
    ):
        return False
    values = _slot_values(candidate)
    original_values = _slot_values(original)
    ignored = corrected | absorbed
    return corrected <= values.keys() and all(
        values[key] == original_values.get(key) for key in absorbed if key in values
    ) and (
        {key: value for key, value in values.items() if key not in ignored}
        == {key: value for key, value in original_values.items() if key not in ignored}
    )


# Preserve the original operation and scope on a target miss. Related file: correction.py.
def _preserves_action_spacing_scope(original: dict, candidate: dict) -> bool:
    if original.get("intent") != candidate.get("intent"):
        return False
    original_targets = set(original.get("targets", {}))
    if original_targets and original_targets != set(candidate.get("targets", {})):
        return False

    unresolved = set(original.get("unmatched_slots", {}))
    if _preserves_recognition(original, candidate, unresolved):
        return True

    # A generic device class can be mistaken for a name before the verb spacing is fixed.
    original_slots = _slot_values(original)
    resolved = _slot_values(candidate)
    new_slots = resolved.keys() - original_slots.keys()
    return (
        unresolved == {"name"} and "area" in original_slots
        and bool(new_slots) and new_slots <= {"domain", "device_class"}
        and all(resolved.get(key) == value for key, value in original_slots.items())
    )


# Recover an explicit all-target action from a failed position interpretation.
# Related files: correction.py, tests/test_correction.py.
def _preserves_failed_all_action(original: dict, candidate: dict, expected: tuple[str, ...] | None) -> bool:
    if original.get("match") or original.get("targets") or not expected:
        return False
    if not candidate.get("match") or candidate.get("unmatched_slots"):
        return False
    unmatched = original.get("unmatched_slots", {})
    if set(unmatched) != {"position"} or not isinstance(unmatched["position"], str):
        return False
    quantifier = unmatched["position"].strip()
    if quantifier not in {"다", "모두", "전부"}:
        return False
    if candidate.get("intent", {}).get("name") not in expected:
        return False
    values = _slot_values(original)
    if not (values.get("area") or values.get("floor")) or not values.get("domain"):
        return False
    if _slot_values(candidate) != values:
        return False
    template = candidate.get("sentence_template", "")
    if not isinstance(template, str) or not re.search(r"(?<![가-힣])" + re.escape(quantifier) + r"(?![가-힣])", template):
        return False
    targets = candidate.get("targets", {})
    return bool(targets) and all(target.get("matched") is True for target in targets.values())


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Register the agent as an Assist conversation entity."""
    agent = KoreanAssistAgent(entry)
    async_add_entities([agent])
    # Register after entity creation and release on entry unload. Related file: llm_api.py.
    entry.async_on_unload(llm.async_register_api(hass, KoreanAssistAPI(hass, entry, agent)))


class KoreanAssistAgent(conversation.ConversationEntity):
    """Forward the original request to the local Home Assistant agent."""

    _attr_name = "Korean Assist Agent"
    _attr_supported_features = conversation.ConversationEntityFeature.CONTROL

    # Share options with the settings form. Related files: settings.py, config_flow.py.
    def __init__(self, entry: ConfigEntry) -> None:
        self.entry = entry
        self._attr_unique_id = entry.entry_id

    @property
    def supported_languages(self) -> list[str]:
        """Return the language supported by this integration."""
        return ["ko"]

    # Check the original and corrected text before LLM fallback. Related files: correction.py, fallback.py.
    async def _async_handle_message(
        self,
        user_input: conversation.ConversationInput,
        chat_log: conversation.ChatLog,
    ) -> conversation.ConversationResult:
        """Reuse the active conversation when delegating the original text."""
        return await self._async_process_message(user_input, chat_log)

    # Keep tool sessions separate from the calling LLM and disable every LLM route.
    # Related files: llm_api.py, tests/test_llm_api.py.
    async def async_process_local(self, user_input):
        """Execute a tool request using a fresh local-only conversation."""
        with (
            async_get_chat_session(self.hass, None, context=user_input.context) as session,
            async_get_chat_log(self.hass, session, user_input) as chat_log,
        ):
            return await self._async_process_message(user_input, chat_log, allow_llm=False)

    # Carry execution policy explicitly so simultaneous requests remain independent.
    # Related files: llm_api.py, tests/test_llm_api.py.
    @request_timing
    async def _async_process_message(self, user_input, chat_log, *, allow_llm=True):
        """Run shared local routing with an optional LLM fallback."""
        # Route supported local tools before delegation.
        # Related files: alarm.py, climate.py, scheduled_control.py, local_tools.py.
        providers = self.entry.options.get(LOCAL_TOOL_PROVIDERS, ())
        speech = None
        # Keep local history correction diagnostics only when detailed debug is enabled.
        # Related files: history.py, settings.py.
        history_debug = [] if self.entry.options.get(DEBUG, False) else None
        # Resume only the immediately preceding alarm question on the same device.
        # Related files: alarm.py, responses/ko/alarm.yaml.
        history = getattr(chat_log, "content", ())[:getattr(chat_log, "turn_start", 0)]
        previous = history[-1] if history else None
        pending = previous.native if isinstance(previous, AssistantContent) else None
        alarm_question = None
        if isinstance(pending, tuple) and len(pending) == 4 and pending[0] in (_ALARM_QUESTION_MARKER, _SCHEDULE_QUESTION_MARKER, _RADIO_QUESTION_MARKER, _GOOGLE_TV_QUESTION_MARKER, _HISTORY_QUESTION_MARKER, _WEATHER_QUESTION_MARKER):
            if monotonic() - pending[1] < 120 and pending[2] == (user_input.device_id, user_input.satellite_id):
                alarm_question = pending[3]
        if ALARM_PROVIDER in providers and isinstance(alarm_question, AlarmQuestion):
            speech = await async_alarm_response(self.hass, user_input, alarm_question)
        elif SCHEDULED_CONTROL_PROVIDER in providers and isinstance(alarm_question, ScheduleQuestion):
            speech = await async_scheduled_control_response(
                self.hass, user_input, self._correction_targets, self.entry.options, alarm_question,
            )
        elif isinstance(alarm_question, RadioQuestion) and any(isinstance(item, str) and item.startswith("korea_radio_hacs_") for item in providers):
            speech = await async_radio_response(
                self.hass, user_input, providers, self._correction_targets, self.entry.options, alarm_question,
            )
        elif GOOGLE_TV_PROVIDER in providers and isinstance(alarm_question, GoogleTVQuestion):
            speech = await async_google_tv_response(self.hass, user_input, self._correction_targets, alarm_question, options=self.entry.options)
        elif isinstance(alarm_question, HistoryQuestion) and HISTORY_PROVIDER in providers:
            speech = await async_history_response(self.hass, user_input, self._correction_targets, self.entry.options, history_debug, alarm_question)
        elif isinstance(alarm_question, WeatherQuestion):
            speech = await async_weather_response(self.hass, user_input, providers, self.entry.options.get("default_weather_provider"), alarm_question)
        # Honor weather LLM priority before the local forecast. Related files: weather.py, fallback.py.
        weather_llm_first = allow_llm and self.entry.options.get(LLM_FIRST, False) and weather_priority_selected(self.entry.options)
        weather_query = is_weather_query(user_input.text)
        if weather_llm_first and not weather_query:
            weather_query = await async_matches_weather(self.hass, user_input.text)
        if speech is None and not (weather_llm_first and weather_query):
            speech = await async_weather_response(self.hass, user_input, providers, self.entry.options.get("default_weather_provider"))
        if ALARM_PROVIDER in providers:
            if speech is None:
                speech = await async_alarm_response(self.hass, user_input)
        if speech is None and CLIMATE_PROVIDER in providers:
            speech = await async_climate_response(
                self.hass, user_input, self._correction_targets, self.entry.options,
            )
        if speech is None and SCHEDULED_CONTROL_PROVIDER in providers:
            speech = await async_scheduled_control_response(
                self.hass, user_input, self._correction_targets, self.entry.options,
            )
        if speech is None and HISTORY_PROVIDER in providers:
            speech = await async_history_response(
                self.hass, user_input, self._correction_targets, self.entry.options, history_debug,
            )
        # Route explicit Google TV requests to the selected integration. Related file: google_tv.py.
        if speech is None and GOOGLE_TV_PROVIDER in providers:
            speech = await async_google_tv_response(self.hass, user_input, self._correction_targets, options=self.entry.options)
        # Route radio playback through the selected provider. Related file: radio.py.
        if speech is None and any(isinstance(item, str) and item.startswith("korea_radio_hacs_") for item in providers):
            speech = await async_radio_response(
                self.hass, user_input, providers, self._correction_targets, self.entry.options,
            )
        if speech is not None:
            return _local_response(speech, user_input, chat_log, history_debug, self._add_correction_debug)
        # Reuse the same correction pipeline per clause without replaying the whole request.
        # Related files: correction.py, fallback.py, tests/test_correction.py.
        labels = ()
        if re.search(r"(?:과|와|이랑|랑|하고)\s+|,", user_input.text):
            labels = tuple(label for target in self._correction_targets() for label in target.labels)
        commands = _power_commands(user_input.text, labels)
        if commands and alarm_question is None and not weather_query:
            return await self._async_power_commands(user_input, chat_log, commands, allow_llm=allow_llm)
        return await self._async_delegate(user_input, chat_log, history_debug, weather_llm_first and weather_query, allow_llm=allow_llm)

    # Preserve ordered speech and HA target results across independent actions.
    # Keep command outcomes separate from entity results, including unknown execution.
    # Related files: llm_api.py, tests/test_llm_api.py, tests/test_correction.py.
    async def _async_power_commands(self, user_input, chat_log, commands, *, allow_llm=True):
        response = intent.IntentResponse(language=user_input.language)
        messages, successes, failures, details = [], [], [], []
        counts = dict.fromkeys(
            ("success", "partial_success", "failed", "needs_clarification", "unknown"), 0,
        )
        outcomes = []
        for index, command in enumerate(commands, 1):
            try:
                result = await self._async_delegate(replace(user_input, text=command), chat_log, batch=True, allow_llm=allow_llm)
            except Exception as err:
                messages.append(f"{index}번 명령의 결과를 확인하지 못했어요. 자동으로 다시 실행하지 마세요.")
                details.append({"exception": type(err).__name__})
                counts["unknown"] += 1
                outcomes.append({"index": index, "status": "unknown"})
                continue
            child = result.response
            successes.extend(child.success_results)
            failures.extend(child.failed_results)
            plain = child.speech.get("plain", {})
            extra = plain.get("extra_data")
            details.append(extra.get("korean_assist_agent", {}) if isinstance(extra, dict) else {})
            failed = child.response_type == intent.IntentResponseType.ERROR
            status = (
                "unknown" if failed and child.error_code == intent.IntentResponseErrorCode.UNKNOWN else
                "partial_success" if child.success_results and (failed or child.failed_results or result.continue_conversation) else
                "needs_clarification" if result.continue_conversation else
                "failed" if failed or child.failed_results else "success"
            )
            counts[status] += 1
            outcomes.append({"index": index, "status": status})
            if status == "unknown":
                messages.append(f"{index}번 명령의 결과를 확인하지 못했어요. 자동으로 다시 실행하지 마세요.")
                continue
            if result.continue_conversation:
                messages.append(f"{index}번 명령은 따로 다시 말해 주세요.")
                continue
            message = plain.get("speech") or ("실패했어요." if failed else "완료했어요.")
            messages.append(f"{index}번, {message}")
        speech = " ".join(messages)
        response.async_set_results(successes, failures)
        if counts["success"] or counts["partial_success"] or successes:
            response.async_set_speech(speech)
        else:
            response.async_set_error(intent.IntentResponseErrorCode.FAILED_TO_HANDLE, speech)
        self._add_correction_debug(response, {
            "commands": details, "command_counts": counts, "command_results": outcomes,
        })
        return conversation.ConversationResult(response, chat_log.conversation_id)

    # Delegate a single request with its original context. Related files: correction.py, fallback.py.
    @preview_scope
    async def _async_delegate(self, user_input, chat_log, history_debug=None, prefer_weather=False, *, batch=False, allow_llm=True):
        converse = partial(
            conversation.async_converse,
            self.hass,
            conversation_id=chat_log.conversation_id,
            context=user_input.context,
            language=user_input.language,
            device_id=user_input.device_id,
            satellite_id=user_input.satellite_id,
            extra_system_prompt=user_input.extra_system_prompt,
        )
        # Keep ordered request diagnostics in Assist response data. Related file: correction.py.
        steps: list[dict[str, object]] = list(history_debug or [])
        debug_enabled = bool(self.entry.options.get(DEBUG, False))
        # Read the previous turn before the built-in agent adds its response.
        # Related file: tests/test_correction.py.
        history = getattr(chat_log, "content", ())[:getattr(chat_log, "turn_start", 0)]
        previous = history[-1] if history else None
        retry_turn = isinstance(previous, AssistantContent) and previous.native is _TARGET_RETRY_MARKER

        async def traced_converse(*, text: str, agent_id: str | None = None, stage: str | None = None):
            if stage is None:
                stage = "llm" if agent_id else ("local_original" if not steps else "local_retry")
            clear_previews()
            try:
                outcome = await timed("llm" if agent_id else "local_execute")(converse)(text=text, agent_id=agent_id)
            except Exception as err:
                steps.append({"stage": stage, "input": text, "exception": type(err).__name__})
                raise
            finally:
                clear_previews()
            data = outcome.response.as_dict()
            steps.append({
                "stage": stage,
                "input": text,
                "response_type": data.get("response_type"),
                "data": data.get("data", {}),
            })
            return outcome

        def finish(outcome: conversation.ConversationResult, route: str):
            data = outcome.response.as_dict()
            steps.append({
                "stage": "final",
                "route": route,
                "response_type": data.get("response_type"),
                "data": data.get("data", {}),
            })
            if debug_enabled:
                self._add_correction_debug(
                    outcome.response, {"original_text": user_input.text, "steps": steps}
                )
            return outcome

        # Delegate failed local requests at most once; never replay partial actions.
        # Related files: fallback.py, correction.py.
        async def finish_local(outcome, route, diagnostics=None):
            # Tool calls must terminate locally, including recognition failures.
            # Related file: llm_api.py.
            if not allow_llm:
                return finish(outcome, route)
            if outcome.response.response_type != intent.IntentResponseType.ERROR:
                return finish(outcome, route)
            data = outcome.response.as_dict().get("data", {})
            if outcome.response.success_results or (isinstance(data, dict) and data.get("success")):
                steps.append({"stage": "llm_fallback", "reason": "partial_success"})
                return finish(outcome, route)
            selected = self.entry.options.get(FALLBACK_AGENT)
            if not selected or selected not in async_fallback_agents(self.hass, self.entry.entry_id):
                steps.append({"stage": "llm_fallback", "reason": "agent_unavailable"})
                return finish(outcome, route)
            error = outcome.response.error_code
            reason = error.value if error else "local_error"
            async_conversation_trace_append(
                ConversationTraceEventType.AGENT_DETAIL,
                {"source": "korean_assist_agent", "mode": "llm_fallback", "reason": reason},
            )
            steps.append({"stage": "llm_fallback", "reason": reason})
            try:
                fallback_result = await traced_converse(text=user_input.text, agent_id=selected)
            except Exception:
                steps.append({"stage": "llm_fallback", "reason": "agent_error"})
                return finish(outcome, route)
            self._add_correction_debug(
                fallback_result.response, {**(diagnostics or {}), "llm_fallback": reason}
            )
            return finish(fallback_result, "llm_fallback")

        # Finish weather routing here to avoid a second LLM call. Related file: fallback.py.
        options = self.entry.options
        if prefer_weather and allow_llm:
            providers = options.get(LOCAL_TOOL_PROVIDERS, ())
            selected = options.get(FALLBACK_AGENT)
            reason = "agent_unavailable"
            if selected and selected in async_fallback_agents(self.hass, self.entry.entry_id):
                try:
                    llm_result = await traced_converse(text=user_input.text, agent_id=selected)
                except TimeoutError:
                    reason = "api_timeout"
                except Exception:
                    reason = "agent_error"
                else:
                    speech = llm_result.response.speech.get("plain", {}).get("speech")
                    if llm_result.response.response_type == intent.IntentResponseType.ERROR:
                        reason = "agent_error"
                    elif not isinstance(speech, str) or not speech.strip():
                        reason = "empty_response"
                    else:
                        self._add_correction_debug(llm_result.response, {"llm_first": WEATHER_QUERY})
                        return finish(llm_result, "llm_first")
            steps.append({"stage": "llm_to_local_fallback", "reason": reason})
            speech = await async_weather_response(self.hass, user_input, providers, options.get("default_weather_provider"))
            if speech is not None:
                return _local_response(speech, user_input, chat_log)
            result = await traced_converse(text=user_input.text)
            self._add_correction_debug(
                result.response, {"llm_first": WEATHER_QUERY, "llm_to_local_fallback": reason}
            )
            return finish(result, "local_fallback")
        # Verify name, area, and ending corrections before dispatch. Related files: correction.py, settings.py.
        correction_enabled = options.get(MASTER, SWITCH_DEFAULTS[MASTER])
        default_agent = conversation.async_get_agent(self.hass) if correction_enabled else None
        local_input = replace(
            user_input, agent_id=conversation.HOME_ASSISTANT_AGENT,
            conversation_id=chat_log.conversation_id,
        )
        correction_debug = None
        # Record gate decisions only in the opt-in Assist debug response.
        # Related files: correction.py, README.md.
        if debug_enabled:
            steps.append({
                "stage": "correction_gate",
                "correction_enabled": bool(correction_enabled),
                "default_agent_available": isinstance(default_agent, DefaultAgent),
                "spacing_enabled": bool(options.get(SPACING, SWITCH_DEFAULTS[SPACING])),
            })
        if isinstance(default_agent, DefaultAgent):
            spacing_enabled = options.get(SPACING, SWITCH_DEFAULTS[SPACING])
            timer = timer_request_correction(
                local_input.text, correct_action=spacing_enabled,
            )
            if timer is not None:
                corrected = await self._async_preview_timer_request(local_input, default_agent, timer)
                if corrected is not None:
                    result = await traced_converse(text=corrected, stage="local_timer_correction_first")
                    return await finish_local(result, "local_timer_correction_first")
            else:
                original = None
                check_names = options.get(NAME, SWITCH_DEFAULTS[NAME]) or options.get(AREA, SWITCH_DEFAULTS[AREA])
                has_action_candidate = spacing_enabled and bool(request_ending_candidates(local_input.text))
                if check_names or has_action_candidate:
                    original = await recognize_preview(default_agent, local_input) or {}
                # Prefer a full registered name before ranking only the unresolved fragment.
                # Related files: correction.py, settings.py.
                split_targets = (
                    self._exact_split_name_targets(local_input.text, original)
                    if original and has_action_candidate else set()
                )
                if len(split_targets) == 1:
                    corrected = await self._async_preview_normalized_request(
                        local_input, agent=default_agent, original=original, split_entity_id=next(iter(split_targets)),
                        diagnostics=steps if debug_enabled else None,
                    )
                    if corrected is not None:
                        result = await traced_converse(text=corrected, stage="local_exact_name_first")
                        return await finish_local(result, "local_exact_name_first")
                if check_names and not split_targets:
                    correction_debug = await self._async_check_correction(
                        local_input, default_agent, original=original,
                    )
                if correction_debug is not None:
                    steps.append({"stage": "similarity", "result": correction_debug})
                    if correction_debug.get("verified_entity") or correction_debug.get("verified_area"):
                        corrected = correction_debug.get("corrected_text")
                        if isinstance(corrected, str):
                            result = await traced_converse(text=corrected, stage="local_correction_first")
                            self._add_correction_debug(result.response, correction_debug)
                            return await finish_local(result, "local_correction_first", correction_debug)
                    if not retry_turn and _needs_similarity_retry(correction_debug):
                        response = intent.IntentResponse(language=user_input.language)
                        response.async_set_speech(_TARGET_RETRY_PROMPT)
                        self._add_correction_debug(response, correction_debug)
                        if not batch and hasattr(chat_log, "async_add_assistant_content_without_tools"):
                            chat_log.async_add_assistant_content_without_tools(
                                AssistantContent(
                                    agent_id=user_input.agent_id,
                                    content=_TARGET_RETRY_PROMPT,
                                    native=_TARGET_RETRY_MARKER,
                                )
                            )
                        return finish(
                            conversation.ConversationResult(
                                response, chat_log.conversation_id, continue_conversation=True,
                            ),
                            "local_similarity_retry_prompt",
                        )
                # Keep an unverified entity correction from becoming an area action. Related file: correction.py.
                name_candidate = correction_debug and correction_debug.get("candidate_entity_id")
                if debug_enabled and (not spacing_enabled or split_targets or name_candidate):
                    steps.append({
                        "stage": "spacing_preview_skipped",
                        "reason": "spacing_disabled" if not spacing_enabled else "split_target" if split_targets else "name_candidate",
                    })
                if spacing_enabled and not split_targets and not name_candidate:
                    corrected = await self._async_preview_normalized_request(
                        local_input, agent=default_agent, original=original,
                        diagnostics=steps if debug_enabled else None,
                    )
                    if corrected is not None:
                        result = await traced_converse(text=corrected, stage="local_spacing_first")
                        return await finish_local(result, "local_spacing_first")

        result = await traced_converse(text=user_input.text, stage="local_original")
        if correction_debug is not None:
            self._add_correction_debug(result.response, correction_debug)
        error_code = result.response.error_code
        if (
            result.response.success_results or result.response.response_type != intent.IntentResponseType.ERROR
            or error_code != intent.IntentResponseErrorCode.NO_INTENT_MATCH
        ):
            return await finish_local(result, "local", correction_debug)

        # Recover an exact state query after a recognition miss.
        # Related file: correction.py.
        if options.get(NAME, SWITCH_DEFAULTS[NAME]) and isinstance(default_agent, DefaultAgent):
            candidate, entity_id, reason = timed("name_candidates")(exact_state_candidate)(
                user_input.text, self._correction_targets()
            )
            if candidate:
                preview = await recognize_preview(default_agent,
                    replace(
                        user_input, text=candidate,
                        agent_id=conversation.HOME_ASSISTANT_AGENT,
                        conversation_id=chat_log.conversation_id,
                    )
                )
                matched_targets = {
                    key for key, target in (preview or {}).get("targets", {}).items()
                    if target.get("matched") is True
                }
                verified = bool(
                    preview and preview.get("match")
                    and preview.get("intent", {}).get("name") == "HassGetState"
                    and set(preview.get("slots", {})) == {"name"}
                    and matched_targets == {entity_id}
                )
                state_debug = {
                    "reason": "verified_target" if verified else "preview_unverified",
                    "corrected_text": candidate,
                    "preview_details": preview,
                }
                correction_debug = {**(correction_debug or {}), "state_query": state_debug}
                steps.append({"stage": "state_query_preview", "result": preview, **state_debug})
                if verified:
                    retry_result = await traced_converse(text=candidate)
                    self._add_correction_debug(retry_result.response, correction_debug)
                    return await finish_local(retry_result, "local_retry", correction_debug)
                steps.append({"stage": "state_query_decision", **state_debug})
                self._add_correction_debug(result.response, correction_debug)
        return await finish_local(result, "local", correction_debug)

    # Preview the normalized request before dispatch and preserve existing scope. Related file: correction.py.
    async def _async_preview_normalized_request(
        self, user_input: conversation.ConversationInput, *,
        agent: DefaultAgent | None = None, original: dict | None = None,
        split_entity_id: str | None = None,
        diagnostics: list[dict[str, object]] | None = None,
    ) -> str | None:
        candidates = request_ending_candidates(user_input.text)
        query_ending = not candidates
        if query_ending:
            corrected = normalize_query_ending(user_input.text)
            if corrected == user_input.text:
                if diagnostics is not None:
                    diagnostics.append({"stage": "spacing_candidates", "reason": "no_candidates"})
                return None
            candidates.append((corrected, None))

        if diagnostics is not None:
            diagnostics.append({"stage": "spacing_candidates", "candidates": [text for text, _ in candidates]})
        if agent is None:
            agent = conversation.async_get_agent(self.hass)
        if not isinstance(agent, DefaultAgent):
            if diagnostics is not None:
                diagnostics.append({"stage": "spacing_preview_skipped", "reason": "default_agent_unavailable"})
            return None
        local_input = replace(user_input, agent_id=conversation.HOME_ASSISTANT_AGENT)
        for corrected, expected in candidates:
            preview = await recognize_preview(agent, replace(local_input, text=corrected)) or {}
            intent_name = preview.get("intent", {}).get("name")
            # Keep full previews inside opt-in diagnostics, never the default log.
            # Related files: correction.py, README.md.
            entry = {"stage": "spacing_preview", "candidate": corrected, "expected_intents": expected,
                     "original_preview": original, "candidate_preview": preview, "split_entity_id": split_entity_id}
            if (
                not intent_name or not preview.get("match") or preview.get("unmatched_slots")
                or intent_name in TIMER_CONTROL_INTENTS
                or (expected is not None and intent_name not in expected)
            ):
                if diagnostics is not None:
                    entry["reason"] = (
                        "no_intent" if not intent_name else
                        "unmatched_slots" if preview.get("unmatched_slots") else
                        "no_match" if not preview.get("match") else
                        "timer_intent" if intent_name in TIMER_CONTROL_INTENTS else "unexpected_intent"
                    )
                    diagnostics.append(entry)
                continue
            targets = preview.get("targets", {})
            if intent_name == "HassGetState":
                # A resolved entity can give a negative answer to a state query.
                valid_target = bool(targets)
            elif intent_name in {
                "HassClimateGetTemperature", "HassGetCurrentDate", "HassGetCurrentTime",
                "HassGetWeather", "HassTimerStatus",
            }:
                valid_target = True
            elif intent_name == "HassShoppingListAddItem" and not query_ending:
                # The default shopping list has an item slot without an entity target.
                item = _slot_values(preview).get("item")
                valid_target = isinstance(item, str) and bool(item.strip()) and item.casefold() in user_input.text.casefold()
            else:
                valid_target = not query_ending and any(target.get("matched") is True for target in targets.values())
            if not valid_target:
                if diagnostics is not None:
                    entry["reason"] = "invalid_target"
                    diagnostics.append(entry)
                continue

            if original is None:
                original = await recognize_preview(agent, local_input) or {}
            entry["original_preview"] = original
            if split_entity_id is not None:
                original_slots = _slot_values(original)
                area = original_slots.pop("area", None)
                resolved = _slot_values(preview)
                if (
                    preview.get("intent") == original.get("intent") and area is not None
                    and isinstance(resolved.pop("name", None), str)
                    and resolved.pop("area", area) == area and resolved == original_slots
                    and targets.keys() == {split_entity_id}
                    and targets[split_entity_id].get("matched") is True
                ):
                    if diagnostics is not None:
                        entry["reason"] = "accepted"
                        diagnostics.append(entry)
                    return corrected
            elif not original or _preserves_action_spacing_scope(original, preview):
                if diagnostics is not None:
                    entry["reason"] = "accepted"
                    diagnostics.append(entry)
                return corrected
            elif _preserves_failed_all_action(original, preview, expected):
                if diagnostics is not None:
                    entry["reason"] = "accepted_failed_all_action"
                    diagnostics.append(entry)
                return corrected
            if diagnostics is not None:
                original_targets = set(original.get("targets", {}))
                entry["reason"] = (
                    "intent_changed" if original.get("intent") != preview.get("intent") else
                    "targets_changed" if original_targets and original_targets != set(targets) else
                    "split_target_or_slots_mismatch" if split_entity_id is not None else
                    "slots_or_scope_changed"
                )
                diagnostics.append(entry)
        return None

    # Reassemble adjacent slots only when they name an exposed entity in the recognized area.
    # Include exact compound-name evaluation in candidate timing. Related files: correction.py, performance.py.
    @timed("name_candidates")
    def _exact_split_name_targets(self, text: str, original: dict) -> set[str]:
        intent_name = original.get("intent", {}).get("name")
        unmatched = original.get("unmatched_slots", {})
        if (
            intent_name not in {"HassTurnOn", "HassTurnOff"}
            or original.get("match") or original.get("targets") or unmatched.keys() != {"name"}
        ):
            return set()
        area = original.get("details", {}).get("area", {}).get("text")
        name = unmatched["name"]
        if not isinstance(area, str) or not area.strip() or not isinstance(name, str) or not name.strip():
            return set()
        spoken_name = " ".join(f"{area} {name}".casefold().split())
        utterance = " ".join(text.casefold().split())
        if f" {utterance} ".count(f" {spoken_name} ") != 1:
            return set()

        scoped = self._scoped_targets(self._correction_targets(), _slot_values(original), intent_name)
        return {
            target.identity for target in scoped if target.kind == "name"
            and any(
                isinstance(label, str) and " ".join(label.casefold().split()) == spoken_name
                for label in target.labels
            )
        }

    # Verify timer scope and duration slots before dispatch. Related file: correction.py.
    async def _async_preview_timer_request(
        self, user_input: conversation.ConversationInput, agent: DefaultAgent, timer: TimerCorrection,
    ) -> str | None:
        if not timer.candidates:
            return None
        original = await recognize_preview(agent, user_input) or {}
        original_intent = original.get("intent", {}).get("name")
        if (
            original_intent not in (None, timer.intent)
            or (original_intent is None and original.get("match"))
            or original.get("unmatched_slots", {}).keys() & {"name", "area"}
        ):
            return None

        original_values = _slot_values(original)
        if timer.status_selector_text and original_values.get("name") == timer.status_selector_text:
            # Treat a spoken duration as a selector when checking remaining time.
            original_values.pop("name")
        units = {"hours", "minutes", "seconds"}
        for text in timer.candidates:
            preview = await recognize_preview(agent, replace(user_input, text=text)) or {}
            if (
                preview.get("intent", {}).get("name") != timer.intent
                or not preview.get("match") or preview.get("unmatched_slots")
            ):
                continue

            values = _slot_values(preview)
            if "conversation_command" in values or (timer.selector and "name" in values):
                continue
            duration = {unit: values[unit] for unit in units if unit in values}
            selector = {unit: values[f"start_{unit}"] for unit in units if f"start_{unit}" in values}
            if (
                duration == timer.duration and selector == timer.selector
                and all(values.get(key) == value for key, value in original_values.items())
            ):
                return text
        return None

    # Correct an unresolved HA slot and verify the preview. Related files: correction.py, settings.py.
    async def _async_check_correction(
        self,
        user_input: conversation.ConversationInput,
        default_agent: DefaultAgent,
        *,
        original: dict | None = None,
    ) -> dict[str, object] | None:
        """Return diagnostics without executing fuzzy corrections."""
        options = self.entry.options
        if not options.get(MASTER, SWITCH_DEFAULTS[MASTER]):
            return None

        correct_name = options.get(NAME, SWITCH_DEFAULTS[NAME])
        correct_area = options.get(AREA, SWITCH_DEFAULTS[AREA])
        if not (correct_name or correct_area):
            return None

        if original is None:
            original = await recognize_preview(default_agent, user_input) or {}
        # Retry an unresolved floor as an area only in homes without floors.
        # Related files: correction.py, settings.py, tests/test_correction.py.
        floor = original.get("unmatched_slots", {}).get("floor")
        retry_area = (
            correct_area and isinstance(floor, str) and bool(floor.strip())
            and original["unmatched_slots"].keys() == {"floor"}
            and not original.get("match") and not original.get("targets")
            and not (_slot_values(original).keys() & {"area", "floor"})
            and not any(floor_registry.async_get(self.hass).async_list_floors())
        )
        if not original or retry_area:
            # An ending change can expose unresolved slots without dispatching the utterance.
            # Related file: correction.py.
            for text, expected in self._target_ending_candidates(user_input.text):
                normalized_input = replace(user_input, text=text)
                preview = await recognize_preview(default_agent, normalized_input) or {}
                intent_name = preview.get("intent", {}).get("name")
                if retry_area:
                    missing = preview.get("unmatched_slots", {})
                    if (
                        preview.get("intent") != original.get("intent")
                        or _slot_values(preview) != _slot_values(original)
                        or preview.get("targets") or preview.get("match")
                        or missing.keys() != {"area"}
                        or not isinstance(missing["area"], str)
                        or missing["area"].strip() != floor.strip()
                    ):
                        continue
                if (
                    intent_name and (expected is None or intent_name in expected)
                    and preview.get("unmatched_slots", {}).keys() & {"area", "name"}
                ):
                    user_input = normalized_input
                    original = preview
                    break
        unmatched = original.get("unmatched_slots", {})
        intent_name = original.get("intent", {}).get("name")
        # Recover an entire device name when a read-only query has no usable name slot.
        # Related files: correction.py, settings.py.
        original_slots = _slot_values(original)
        state_debug = None
        if correct_name and (
            not original or (
                intent_name == "HassGetState" and not original.get("match") and not original.get("targets")
                and unmatched.keys() == {"area"} and original_slots.keys() <= {"domain", "state"}
            )
        ):
            state_debug = await self._async_preview_named_state(user_input, default_agent, original_slots)
            if state_debug and state_debug.get("verified_entity"):
                return state_debug

        # Gate each name correction by its option and unresolved slot. Related files: settings.py, correction.py.
        correct_name = correct_name and unmatched.keys() == {"name"} and isinstance(unmatched["name"], str)
        correct_area = correct_area and "area" in unmatched
        if not intent_name or not (correct_name or correct_area):
            return state_debug

        targets = self._correction_targets()
        diagnostics: dict[str, object] = {"mode": "correction_preview"}
        if state_debug is not None:
            diagnostics["state_name_correction"] = state_debug
        if correct_name:
            # Retain the original recognition for diagnosing rejected previews.
            # Related files: correction.py, tests/test_correction.py.
            diagnostics["original_preview"] = original
            names = self._scoped_targets(targets, original_slots, intent_name)
            if intent_name == "HassTurnOn" and original.get("sentence_template") in _SCENE_TEMPLATES:
                names = [target for target in names if "scene" in target.domains]
            threshold = similarity_score(options, NAME_THRESHOLD)
            correction, text, candidate, verified = await self._async_try_name_correction(
                user_input, default_agent, original, unmatched["name"], names, threshold,
            )
            # Retry with contiguous <area><name> when HA split a compound device name (issue #7).
            # Related file: correction.py.
            if not verified and (
                compound := compound_area_name_input(user_input.text, original, unmatched["name"])
            ):
                comp_correction, comp_text, comp_candidate, comp_verified = (
                    await self._async_try_name_correction(
                        user_input, default_agent, original, compound, names, threshold,
                        absorbed_slots=frozenset({"area"}),
                    )
                )
                if comp_verified or comp_correction.details.get("top", 0) > correction.details.get("top", 0):
                    correction, text, candidate, verified = (
                        comp_correction, comp_text, comp_candidate, comp_verified
                    )
            diagnostics.update(correction.details)
            diagnostics["corrected_text"] = correction.candidate
            if correction.candidate:
                diagnostics.update({
                    "corrected_text": text,
                    "preview_details": candidate,
                    "intent_preview": "matched" if verified else "unverified",
                    "verified_entity": verified,
                })
                if verified:
                    diagnostics["decision"] = "verified"

        if correct_area:
            area_debug = await self._async_preview_area(
                user_input, default_agent, original, targets, similarity_score(options, AREA_THRESHOLD)
            )
            diagnostics["area_correction"] = area_debug
            if area_debug.get("verified_area"):
                diagnostics["corrected_text"] = area_debug["corrected_text"]
                diagnostics["verified_area"] = True

        async_conversation_trace_append(
            ConversationTraceEventType.AGENT_DETAIL,
            {
                "source": "korean_assist_agent",
                **(diagnostics if options.get(DEBUG, False) else self._summary_debug(diagnostics)),
            },
        )
        return diagnostics

    # Require the same state question and one exposed entity, including a negative answer.
    # Related files: correction.py, settings.py.
    async def _async_preview_named_state(
        self, user_input: conversation.ConversationInput, agent: DefaultAgent, original_slots: dict[str, object],
    ) -> dict[str, object] | None:
        query = named_state_query(user_input.text)
        if query is None:
            return None
        name, states = query
        targets = self._scoped_targets(self._correction_targets(), original_slots, "HassGetState")
        correction = timed("name_candidates")(name_slot_candidate)(
            user_input.text, name, targets, similarity_score(self.entry.options, NAME_THRESHOLD), allow_exact=True,
        )
        diagnostics: dict[str, object] = {
            **correction.details, "mode": "state_name_correction", "corrected_text": correction.candidate,
        }
        if correction.candidate is None:
            return diagnostics

        candidates = [text for text, _ in self._target_ending_candidates(correction.candidate)]
        candidates.append(correction.candidate)
        expected_slots = {"name", "state"} if states else {"name"}
        entity_id = correction.details["candidate_entity_id"]
        for text in candidates:
            if text == user_input.text:
                continue
            preview = await recognize_preview(agent, replace(user_input, text=text)) or {}
            values = _slot_values(preview)
            state = values.get("state")
            verified = bool(
                preview.get("match") and not preview.get("unmatched_slots")
                and preview.get("intent", {}).get("name") == "HassGetState"
                and values.keys() == expected_slots and isinstance(values.get("name"), str)
                and (not states or (isinstance(state, str) and state in states))
                and ("state" not in original_slots or original_slots["state"] == state)
                and self._verified_targets(preview, targets, "HassGetState") == {entity_id}
            )
            diagnostics.update({
                "corrected_text": text, "preview_details": preview,
                "intent_preview": "matched" if verified else "unverified", "verified_entity": verified,
            })
            if verified:
                diagnostics["decision"] = "verified"
                break
        return diagnostics

    # Normalize the ending independently of the area and name spans. Related file: correction.py.
    def _target_ending_candidates(self, text: str) -> list[tuple[str, tuple[str, ...] | None]]:
        if not self.entry.options.get(SPACING, SWITCH_DEFAULTS[SPACING]):
            return []
        candidates = request_ending_candidates(text)
        if candidates:
            return candidates
        query = normalize_query_ending(text)
        if query != text:
            return [(query, ("HassGetState", "HassClimateGetTemperature"))]
        return []

    # Rank one name input and verify its replacement against the scoped targets.
    # Related file: correction.py.
    async def _async_try_name_correction(
        self,
        user_input: conversation.ConversationInput,
        agent: DefaultAgent,
        original: dict,
        name_input: str,
        names: list[Target],
        threshold: int,
        *,
        absorbed_slots: frozenset[str] = frozenset(),
    ) -> tuple[object, str | None, dict, bool]:
        correction = timed("name_candidates")(name_slot_candidate)(
            user_input.text, name_input, names, threshold, allow_exact=True,
        )
        if not correction.candidate:
            return correction, None, {}, False
        text, candidate, verified = await self._async_preview_corrected_slots(
            user_input, agent, original, correction.candidate, names,
            entity_id=correction.details["candidate_entity_id"], absorbed_slots=absorbed_slots,
        )
        return correction, text, candidate, verified

    # Check the combined text against the original intent and target scope. Related file: correction.py.
    async def _async_preview_corrected_slots(
        self, user_input: conversation.ConversationInput, agent: DefaultAgent,
        original: dict, corrected: str, targets: list[Target], *,
        entity_id: str | None = None, area: Target | None = None,
        absorbed_slots: frozenset[str] = frozenset(),
    ) -> tuple[str, dict, bool]:
        candidates = self._target_ending_candidates(corrected)
        candidates.append((corrected, None))
        corrected_slots = set(original["unmatched_slots"])
        intent_name = original["intent"]["name"]
        first_preview = None
        for text, expected in candidates:
            if text == user_input.text or (expected is not None and intent_name not in expected):
                continue
            preview = await recognize_preview(agent, replace(user_input, text=text)) or {}
            if first_preview is None:
                first_preview = (text, preview, False)
            if not _preserves_recognition(original, preview, corrected_slots, absorbed=absorbed_slots):
                continue
            values = _slot_values(preview)
            if area is not None:
                area_name = values["area"]
                if not isinstance(area_name, str):
                    continue
                resolved = list(intent.find_areas(area_name, area_registry.async_get(self.hass)))
                if [entry.id for entry in resolved] != [area.identity]:
                    continue
            scoped = self._scoped_targets(targets, values, intent_name) if area is not None else targets
            verified_ids = self._verified_targets(preview, scoped, intent_name)
            if entity_id is not None:
                verified = verified_ids == {entity_id}
            else:
                verified = len(verified_ids) == 1 if "name" in values else bool(verified_ids)
            if verified:
                return text, preview, True
        return first_preview or (corrected, {}, False)

    # Verify the area slot separately from entity IDs. Related files: correction.py, settings.py.
    async def _async_preview_area(
        self,
        user_input: conversation.ConversationInput,
        agent: DefaultAgent,
        original: dict,
        targets: list[Target],
        threshold: int,
    ) -> dict[str, object]:
        """Check the area slot that HA could not resolve."""
        unmatched = original["unmatched_slots"]
        intent_name = original["intent"]["name"]
        if not set(unmatched) <= {"area", "name"} or not isinstance(unmatched["area"], str):
            return {"reason": "other_unresolved_slots"}

        slots = {key: value for key, value in _slot_values(original).items() if key not in unmatched}
        eligible = [
            target for target in self._scoped_targets(targets, slots, intent_name)
            if target.kind == "area"
            and (intent_name != "HassClimateGetTemperature" or target.has_temperature)
        ]
        correction, area = timed("area_candidates")(area_candidate)(
            user_input.text, unmatched["area"], eligible, threshold, allow_exact="name" in unmatched,
        )
        diagnostics: dict[str, object] = {**correction.details, "intent": intent_name}
        if correction.candidate is None or area is None:
            return diagnostics

        corrected = correction.candidate
        expected_entity = None
        if "name" in unmatched:
            if not self.entry.options.get(NAME, SWITCH_DEFAULTS[NAME]) or not isinstance(unmatched["name"], str):
                return {**diagnostics, "reason": "name_correction_disabled_or_unclear"}
            names = self._scoped_targets(targets, {**slots, "area": area.identity}, intent_name)
            if intent_name == "HassTurnOn" and original.get("sentence_template") in _SCENE_TEMPLATES:
                names = [target for target in names if "scene" in target.domains]
            name_correction = timed("name_candidates")(name_slot_candidate)(
                corrected, unmatched["name"], names, similarity_score(self.entry.options, NAME_THRESHOLD),
                allow_exact=True,
            )
            diagnostics["name_correction"] = name_correction.details
            if name_correction.candidate is None:
                return diagnostics
            corrected = name_correction.candidate
            expected_entity = name_correction.details["candidate_entity_id"]

        corrected, confirmed, verified = await self._async_preview_corrected_slots(
            user_input, agent, original, corrected, targets, entity_id=expected_entity, area=area,
        )
        diagnostics.update({
            "corrected_text": corrected,
            "original_preview": original,
            "candidate_preview": confirmed,
        })
        diagnostics["intent_preview"] = "matched" if verified else "unverified"
        diagnostics["verified_area"] = verified
        return diagnostics

    # Enforce recognized area and floor constraints before ranking. Related file: correction.py.
    def _scoped_targets(
        self, targets: list[Target], slots: dict[str, object], intent_name: str
    ) -> list[Target]:
        area_name = slots.get("area")
        if area_name is not None:
            if not isinstance(area_name, str):
                return []
            areas = list(intent.find_areas(area_name, area_registry.async_get(self.hass)))
            if len(areas) != 1:
                return []
            if intent_name != _VACUUM_CLEAN_AREA:
                targets = [target for target in targets if target.area_id == areas[0].id]

        floor_name = slots.get("floor")
        if floor_name is not None:
            if not isinstance(floor_name, str):
                return []
            floors = list(intent.find_floors(floor_name, floor_registry.async_get(self.hass)))
            if len(floors) != 1:
                return []
            targets = [target for target in targets if target.floor_id == floors[0].floor_id]

        domain = slots.get("domain") or _TARGET_DOMAINS.get(intent_name)
        if domain is None and intent_name.startswith("HassMedia"):
            domain = "media_player"
        domains = {domain} if isinstance(domain, str) else set(domain or ())
        return [
            target for target in targets
            if not domains or domains & target.domains
            or (intent_name == _VACUUM_CLEAN_AREA and target.kind == "area")
        ]

    # Check exposed entity IDs, including false state-query results. Related file: correction.py.
    def _verified_targets(self, preview: dict, scoped: list[Target], intent_name: str) -> set[str]:
        allowed = {target.identity for target in scoped if target.kind == "name"}
        if intent_name == _VACUUM_CLEAN_AREA:
            # The cleaning destination is a service argument, not a device location filter.
            values = _slot_values(preview)
            area_name = values.get("area")
            entity_name = values.get("name")
            if not isinstance(area_name, str) or (entity_name is not None and not isinstance(entity_name, str)):
                return set()
            areas = list(intent.find_areas(area_name, area_registry.async_get(self.hass)))
            if len(areas) != 1:
                return set()
            area = areas[0]
            result = intent.async_match_targets(
                self.hass,
                intent.MatchTargetsConstraints(
                    name=entity_name,
                    domains={"vacuum"},
                    features=VacuumEntityFeature.CLEAN_AREA,
                    assistant=conversation.DOMAIN,
                ),
                intent.MatchTargetsPreferences(area_id=area.id, floor_id=area.floor_id),
            )
            if not result.is_match or len(result.states) != 1:
                return set()
            verified = {state.entity_id for state in result.states}
        else:
            verified = set(preview.get("targets", {}))
        return verified if verified <= allowed else set()

    @staticmethod
    def _summary_debug(diagnostics: dict[str, object]) -> dict[str, object]:
        """Keep numerical decisions while excluding detailed input and targets."""
        sensitive = {
            "original_text", "steps", "input", "corrected_text", "preview_details",
            "original_preview", "candidate_preview", "top_candidates", "candidates",
            "candidate_entity_id",
        }
        return {
            key: KoreanAssistAgent._summary_debug(value) if isinstance(value, dict) else value
            for key, value in diagnostics.items()
            if key not in sensitive or (key == "candidates" and isinstance(value, int))
        }

    def _add_correction_debug(
        self, response: intent.IntentResponse, diagnostics: dict[str, object]
    ) -> None:
        """Expose correction diagnostics in the Assist intent output."""
        if not self.entry.options.get(DEBUG, False):
            diagnostics = self._summary_debug(diagnostics)
        plain_speech = response.speech.get("plain")
        if plain_speech is None:
            return
        existing = plain_speech.get("extra_data")
        correction_data = {"korean_assist_agent": diagnostics}
        if isinstance(existing, dict):
            current = existing.get("korean_assist_agent")
            if isinstance(current, dict):
                correction_data["korean_assist_agent"] = {**current, **diagnostics}
            extra_data = {**existing, **correction_data}
        elif existing is None:
            extra_data = correction_data
        else:
            extra_data = {"original": existing, **correction_data}
        response.async_set_speech(plain_speech.get("speech", ""), extra_data=extra_data)

    # Account for registry/state scans in every local target consumer. Related file: performance.py.
    @callback
    @timed("target_collection")
    def _correction_targets(self) -> list[Target]:
        """Collect exposed names and capabilities of registered areas."""
        entities = entity_registry.async_get(self.hass)
        devices = device_registry.async_get(self.hass)
        areas = area_registry.async_get(self.hass).async_list_areas()
        floor_by_area = {area.id: area.floor_id for area in areas}
        targets: list[Target] = []
        area_domains: dict[str, set[str]] = {}
        temperature_areas: set[str] = set()
        for state in self.hass.states.async_all():
            entry = entities.async_get(state.entity_id)
            if entry and entry.config_entry_id == self.entry.entry_id:
                continue
            if not async_should_expose(self.hass, "conversation", state.entity_id):
                continue
            # Resolve computed aliases before ranking. Related file: correction.py.
            aliases = entity_registry.async_get_entity_aliases(self.hass, entry) if entry else ()
            area_id = entry.area_id if entry else None
            if not area_id and entry and entry.device_id:
                device = devices.async_get(entry.device_id)
                if device:
                    area_id = device_registry.async_get_effective_area_id(self.hass, device)
            targets.append(Target(
                "name", state.entity_id, (state.name, *aliases),
                domains=frozenset({state.domain}),
                area_id=area_id, floor_id=floor_by_area.get(area_id),
            ))
            if area_id:
                area_domains.setdefault(area_id, set()).add(state.domain)
                if state.domain == "climate" or (
                    state.domain == "sensor" and state.attributes.get("device_class") == "temperature"
                ):
                    temperature_areas.add(area_id)
        for area in areas:
            targets.append(Target(
                "area",
                area.id,
                (area.name, *area.aliases),
                frozenset(area_domains.get(area.id, ())),
                area.id in temperature_areas,
                area_id=area.id, floor_id=area.floor_id,
            ))
        return targets
