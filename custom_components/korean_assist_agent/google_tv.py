"""Route Google TV intents. Related files: conversation.py, local_tools.py, sentences/ko/google_tv/."""

import logging
import re
from dataclasses import dataclass, replace
from functools import cache
from pathlib import Path

import yaml
from hassil import Intents, recognize
from hassil.intents import TextSlotList

# Measure fixed stages without request values. Related file: performance.py.
from .performance import recognize_local, timed
from .correction import area_candidate, normalize_request_ending
from .local_tools import async_call_local_tool, corrected_local_targets, matching_local_targets
from .responses import load_responses, response
from .settings import AREA, AREA_THRESHOLD, MASTER, SPACING, SWITCH_DEFAULTS, similarity_score

_LOGGER = logging.getLogger(__name__)
_SENTENCES = Path(__file__).parent / "sentences" / "ko" / "google_tv" / "KoreanAssistGoogleTV.yaml"

# Limit the initial routing to unambiguous configured-TV operations.
# Related files: conversation.py, tests/test_google_tv.py.
_COMMANDS = {
    "KoreanGoogleTVHome": ("assist_google_tv__go_home", "home"),
    "KoreanGoogleTVShutdown": ("assist_google_tv__shutdown_tv", "shutdown"),
    "KoreanGoogleTVWake": ("assist_google_tv__turn_on_tv", "wake"),
    "KoreanGoogleTVStandby": ("assist_google_tv__turn_off_tv", "standby"),
}


@dataclass(frozen=True)
class GoogleTVQuestion:
    """Keep playback arguments and the authorized candidates for one follow-up."""

    speech: str
    provider: str
    tool: str
    arguments: dict
    expected_status: str
    field: str
    candidates: tuple[str, ...]
    selected_player: str | None = None
    failures: int = 0


@cache
def _load_intents():
    """Load the local sentence catalog in an executor."""
    with _SENTENCES.open(encoding="utf-8") as file:
        return Intents.from_dict(yaml.safe_load(file))


def _recognize(text, app_names=()):
    """Recognize one complete Google TV request."""
    slot_lists = {"tv_configured_app": TextSlotList.from_strings(app_names, allow_template=False)} if app_names else None
    return recognize(text, _load_intents(), slot_lists=slot_lists)


def recognize_google_tv(text, app_names=()):
    """Recognize a complete command without guessing an additional target."""
    match = _recognize(text, app_names)
    return _COMMANDS.get(match.intent.name) if match else None


# Parse explicit provider and action names and preserve any requested target.
# Related files: conversation.py, tests/test_google_tv.py.
def recognize_extended(text, app_names=()):
    return _extended_from_match(_recognize(text, app_names))


# Share the parsed result. Related file: tests/test_google_tv.py.
def _extended_from_match(match):
    if not match:
        return None
    intent = match.intent.name
    slots = {item.name: item.value for item in match.entities_list}
    # Keep named TV commands scoped to the configured provider target.
    # Related files: sentences/ko/google_tv/, tests/test_google_tv.py.
    target = slots.get("target")
    if target and intent in ("KoreanGoogleTVTargetHome", "KoreanGoogleTVTargetShutdown", "KoreanGoogleTVTargetStandby", "KoreanGoogleTVTargetWake", "KoreanGoogleTVTargetStopApp", "KoreanGoogleTVTargetInput", "KoreanGoogleTVTargetOpenNamedApp"):
        target = f"{target} TV"
    target_commands = {
        "KoreanGoogleTVTargetHome": ("assist_google_tv__go_home", "home_navigation_requested"),
        "KoreanGoogleTVTargetShutdown": ("assist_google_tv__shutdown_tv", "shutdown_requested"),
        "KoreanGoogleTVTargetStandby": ("assist_google_tv__turn_off_tv", "standby_requested"),
        "KoreanGoogleTVTargetWake": ("assist_google_tv__turn_on_tv", "wake_requested"),
    }
    if intent in target_commands:
        tool, status = target_commands[intent]
        return "assist_google_tv_apps", tool, {}, status, target
    if intent in ("KoreanGoogleTVYouTube", "KoreanGoogleTVNetflix", "KoreanGoogleTVNetflixLatest"):
        provider = "assist_google_tv" if intent == "KoreanGoogleTVYouTube" else "assist_google_tv_netflix"
        tool = "assist_google_tv__youtube_search_play" if provider == "assist_google_tv" else "assist_google_tv__netflix_play"
        title = slots["title"].strip()
        arguments = {"query": title}
        if provider == "assist_google_tv_netflix":
            # Parse only episode qualifiers and their grammatical particles; retain the title's internal words.
            # Related files: sentences/ko/google_tv/, tests/test_google_tv.py.
            if intent == "KoreanGoogleTVNetflixLatest":
                return provider, tool, {"query": title, "latest": True}, "playback_requested", slots.get("target")
            latest = re.fullmatch(r"(.+?)(?:의)?\s+최신(?:화|편|회)(?:을|를)?", title)
            episode = re.fullmatch(r"(.+?)(?:의)?\s+(?:시즌\s*(\d+)(?:의)?\s*)?(\d+)\s*화(?:을|를)?", title)
            if latest:
                arguments = {"query": latest.group(1), "latest": True}
            elif episode:
                arguments = {"query": episode.group(1), "episode": int(episode.group(3))}
                if episode.group(2):
                    arguments["season"] = int(episode.group(2))
        return provider, tool, arguments, "playback_requested", slots.get("target")
    if intent in ("KoreanGoogleTVOpenApp", "KoreanGoogleTVTargetOpenApp", "KoreanGoogleTVTargetOpenConfiguredApp", "KoreanGoogleTVTargetOpenNamedApp", "KoreanGoogleTVStopApp", "KoreanGoogleTVTargetStopApp", "KoreanGoogleTVTargetStopConfiguredApp"):
        name = slots["app"].strip()
        name = {"유튜브": "YouTube", "넷플릭스": "Netflix"}.get(name.casefold(), name)
        stop = intent in ("KoreanGoogleTVStopApp", "KoreanGoogleTVTargetStopApp", "KoreanGoogleTVTargetStopConfiguredApp")
        return "assist_google_tv_apps", "assist_google_tv__stop_app" if stop else "assist_google_tv__open_app", {"app_name": name}, "app_stop_requested" if stop else "app_launch_requested", target
    if intent in ("KoreanGoogleTVInput", "KoreanGoogleTVTargetInput", "KoreanGoogleTVLive"):
        if intent == "KoreanGoogleTVLive":
            return "assist_google_tv_apps", "assist_google_tv__select_input", {"input": "live_tv"}, "input_selected", None
        value = slots["input"]
        if not re.fullmatch(r"(?:HDMI\s*[1-9][0-9]*|AV|TV|생방송)", value, re.I):
            return None
        value = "live_tv" if value == "생방송" else re.sub(r"\s+", " ", value.upper()).strip()
        return "assist_google_tv_apps", "assist_google_tv__select_input", {"input": value}, "input_selected", target
    return None


# Recognize each text once. Related file: tests/test_google_tv.py.
def _recognize_request(text, app_names=()):
    match = _recognize(text, app_names)
    command = _COMMANDS.get(match.intent.name) if match else None
    return command, _extended_from_match(match) if command is None else None


# Read configured app names without copying provider configuration or credentials.
# Related files: assist_google_tv/app_tools.py, sentences/ko/google_tv/, tests/test_google_tv.py.
def _configured_apps(hass):
    from custom_components.assist_google_tv.app_tools import _settings
    from custom_components.assist_google_tv.const import DOMAIN

    entries = hass.config_entries.async_entries(DOMAIN)
    if len(entries) != 1:
        return ()
    _, _, apps = _settings(entries[0])
    return tuple(app["name"].strip() for app in apps)


_APP_ALIASES = (
    ("youtube", "유튜브"), ("netflix", "넷플릭스"), ("spotify", "스포티파이"),
    ("kodi", "코디"), ("smarttube", "스마트튜브"), ("plex", "플렉스"),
)


# Resolve only a unique configured name; aliases are enabled for configured apps only.
# Related files: assist_google_tv/app_tools.py, tests/test_google_tv.py.
def _configured_app_name(hass, spoken):
    names = _configured_apps(hass)
    def key(value):
        return "".join(value.casefold().split())
    original = key(spoken)
    exact = [name for name in names if key(name) == original]
    if len(exact) == 1:
        return exact[0]
    if exact:
        return None
    aliases = next((group for group in _APP_ALIASES if original in group), ())
    matching = [name for name in names if key(name) in aliases]
    return matching[0] if len(matching) == 1 else None


# Limit dynamic sentence options to the configured names and their known spoken forms.
# Related files: sentences/ko/google_tv/, tests/test_google_tv.py.
def _configured_app_labels(hass):
    names = _configured_apps(hass)
    labels = set(names)
    for name in names:
        key = "".join(name.casefold().split())
        for group in _APP_ALIASES:
            if key in group:
                labels.update(group)
    return tuple(sorted(labels))


# Treat spoken TV and 티비 as equivalent only in TV target labels.
# Related files: local_tools.py, tests/test_google_tv.py.
def _tv_label_variants(label):
    variants = [label]
    if re.search(r"티비(?=$|\s)", label):
        variants.append(re.sub(r"티비(?=$|\s)", "TV", label))
    elif re.search(r"(?i)tv(?=$|\s)", label):
        variants.append(re.sub(r"(?i)tv(?=$|\s)", "티비", label))
    return tuple(dict.fromkeys(variants))


# Resolve correction only within currently eligible targets, preserving exact out-of-scope matches.
# Related files: local_tools.py, correction.py, tests/test_google_tv.py.
def _matching_eligible(label, snapshot, domains, allowed, options):
    variants = _tv_label_variants(label)
    exact = list({target.identity: target for variant in variants
                  for target in matching_local_targets(variant, snapshot, domains)}.values())
    if exact:
        return [target for target in exact if target.identity in allowed]
    scoped = [target for target in snapshot if target.kind == "area" or target.identity in allowed]
    areas = [target for target in scoped if target.kind == "area"]
    spoken = "".join(label.casefold().split())
    matching_areas = [area for area in areas if any("".join(name.casefold().split()) == spoken for name in area.labels)]
    # Fuzzy area-only matching must not discard an explicitly spoken device name.
    # Related files: local_tools.py, radio.py, tests/test_google_tv.py.
    area_only = len(label.split()) == 1 and any(
        abs(len(spoken) - len("".join(name.casefold().split()))) <= 1
        for area in areas for name in area.labels
    )
    if not matching_areas and area_only and options.get(MASTER, SWITCH_DEFAULTS[MASTER]) and options.get(AREA, SWITCH_DEFAULTS[AREA]):
        correction, area = area_candidate(label, label, areas, similarity_score(options, AREA_THRESHOLD))
        if correction.details.get("reason") == "ambiguous_target":
            return []
        if area:
            matching_areas = [area]
    if matching_areas:
        if len(matching_areas) != 1:
            return []
        return [target for target in scoped if target.kind == "name" and target.area_id == matching_areas[0].identity
                and domains.intersection(target.domains)]
    # Score spoken TV aliases with existing name settings instead of hard-coding recognition errors.
    # Related files: local_tools.py, correction.py, tests/test_google_tv.py.
    original = {target.identity: target for target in scoped}
    scoring_targets = [
        replace(target, labels=tuple(dict.fromkeys(
            alias for name in target.labels if isinstance(name, str) for alias in _tv_label_variants(name)
        ))) if target.kind == "name" else target
        for target in scoped
    ]
    corrected = {target.identity: original[target.identity] for variant in variants
                 for target in corrected_local_targets(variant, scoring_targets, domains, options)}
    return list(corrected.values()) if len(corrected) == 1 else []


# Match a spoken TV against the provider's configured device before app control.
# Related files: conversation.py, local_tools.py, assist_google_tv/app_tools.py, tests/test_google_tv.py.
def _matches_configured_tv(hass, label, targets, options):
    from homeassistant.helpers import entity_registry
    from custom_components.assist_google_tv.const import CONF_TV_ENTITY_ID, DOMAIN

    configured = hass.data.get(DOMAIN, {}).get(CONF_TV_ENTITY_ID)
    if not isinstance(configured, str) or not configured:
        return False
    registry = entity_registry.async_get(hass)
    configured_entry = registry.async_get(configured)
    device_id = configured_entry.device_id if configured_entry else None
    snapshot = targets()
    domains = frozenset({"remote", "media_player"})
    eligible = {configured}
    if device_id:
        eligible.update(target.identity for target in snapshot if target.kind == "name"
                        and (entry := registry.async_get(target.identity)) is not None
                        and entry.device_id == device_id)
    # The configured provider target wins over matching Cast or Remote entities on other registry devices.
    # Related files: assist_google_tv/app_tools.py, tests/test_google_tv.py.
    matches = _matching_eligible(label, snapshot, domains, eligible, options)
    return bool(matches) and all(target.identity in eligible for target in matches)


# Find a single exposed and authorized compatible target for playback.
# Related files: local_tools.py, assist_google_tv/llm.py, tests/test_google_tv.py.
async def _playback_targets(hass, request, provider, target_label, targets, *,
                            cast_label=None, selected_player=None, candidates=(), options=None):
    from homeassistant.auth.permissions.const import POLICY_CONTROL
    from homeassistant.components.homeassistant import exposed_entities
    from homeassistant.helpers import entity_registry
    from custom_components.assist_google_tv.const import CONF_TV_ENTITY_ID, DOMAIN, PLAYBACK_MODE_APP_LINKS, PLAYBACK_MODE_CAST_FALLBACK
    from custom_components.assist_google_tv.services import is_app_link_player, is_cast_player, playback_mode

    user_id = getattr(request.context, "user_id", None)
    user = await hass.auth.async_get_user(user_id) if user_id else None
    if user_id and (user is None or not user.is_active):
        return ("unavailable", (), None)

    def allowed(state, predicate):
        entity_id = state.entity_id
        return (state.state not in ("unknown", "unavailable")
                and predicate(hass, entity_id)
                and exposed_entities.async_should_expose(hass, "conversation", entity_id)
                and (user is None or user.permissions.check_entity(entity_id, POLICY_CONTROL)))

    states = hass.states.async_all()
    registry = entity_registry.async_get(hass)
    app_link = provider == "assist_google_tv_netflix" or playback_mode(hass) in (*PLAYBACK_MODE_APP_LINKS, PLAYBACK_MODE_CAST_FALLBACK)
    domain = "remote." if app_link else "media_player."
    predicate = is_app_link_player if app_link else is_cast_player
    players = [state.entity_id for state in states if state.entity_id.startswith(domain) and allowed(state, predicate)]
    if selected_player:
        players = [entity_id for entity_id in players if entity_id == selected_player]
    if candidates and not cast_label:
        players = [entity_id for entity_id in players if entity_id in candidates]
    if target_label:
        matching = _matching_eligible(target_label, targets(), frozenset({domain[:-1]}), set(players), options or {})
        identities = {target.identity for target in matching}
        players = [entity_id for entity_id in players if entity_id in identities]
    elif not selected_player:
        configured = hass.data.get(DOMAIN, {}).get(CONF_TV_ENTITY_ID)
        if configured in players:
            players = [configured]
        elif configured and (configured_entry := registry.async_get(configured)) and configured_entry.device_id:
            related = [entity_id for entity_id in players
                       if (entry := registry.async_get(entity_id)) is not None
                       and entry.device_id == configured_entry.device_id]
            if len(related) == 1:
                players = related
    if len(players) > 1:
        return ("target", tuple(players), None)
    if not players:
        return ("unavailable", (), None)
    arguments = {"entity_id": players[0]}
    if provider == "assist_google_tv" and app_link:
        selected = registry.async_get(players[0])
        device_id = selected.device_id if selected else None
        available_cast = [state.entity_id for state in states if state.entity_id.startswith("media_player.")
                          and allowed(state, is_cast_player)]
        if cast_label:
            matching = _matching_eligible(cast_label, targets(), frozenset({"media_player"}), set(available_cast) & set(candidates), options or {})
            identities = {target.identity for target in matching}
            cast = [entity_id for entity_id in available_cast if entity_id in identities and entity_id in candidates]
        else:
            cast = [entity_id for entity_id in available_cast if device_id
                    and (entry := registry.async_get(entity_id)) is not None and entry.device_id == device_id]
            if len(cast) != 1:
                return ("cast", tuple(available_cast), players[0]) if available_cast else ("unavailable", (), None)
        if len(cast) != 1:
            return ("cast", tuple(candidates), players[0]) if candidates else ("unavailable", (), None)
        arguments["cast_entity_id"] = cast[0]
    return arguments


# Invoke the registered provider with the original request context.
# Related files: local_tools.py, tests/test_google_tv.py.
# Include executor waits and execution. Related file: performance.py.
@timed("route_tv")
async def async_google_tv_response(hass, request, targets, question=None, *, options=None):
    """Return None for other commands and avoid exposing provider errors."""
    await hass.async_add_executor_job(load_responses)
    text = request.text.strip()
    options = options or {}
    if question and text in ("취소", "그만", "아니", "됐어", "그만해"):
        return response("google_tv", "cancelled")
    try:
        app_labels = _configured_app_labels(hass)
    except Exception as error:
        _LOGGER.debug("Google TV app list unavailable (%s)", type(error).__name__)
        app_labels = ()
    command, extended = await recognize_local(hass, "recognition_google_tv", _recognize_request, text, app_labels)
    # Retry only request-ending normalization; it leaves the action and all preceding slots intact.
    # Related files: correction.py, sentences/ko/google_tv/, tests/test_google_tv.py.
    if not command and not extended and options.get(MASTER, SWITCH_DEFAULTS[MASTER]) and options.get(SPACING, SWITCH_DEFAULTS[SPACING]):
        normalized = normalize_request_ending(text)
        if normalized != text:
            command, extended = await recognize_local(hass, "recognition_google_tv", _recognize_request, normalized, app_labels)
    continuing = bool(question and not command and not extended)
    if continuing:
        if re.search(r"(?:켜|꺼|열어|닫아|틀어|멈춰|알려|보여)(?:\s*(?:줘|주세요|줄래))?$", text):
            return None
        extended = (question.provider, question.tool, dict(question.arguments), question.expected_status,
                    text if question.field == "target" else None)
    if command is None and extended is None:
        return None
    try:
        if extended:
            provider, tool, arguments, expected_status, target_label = extended
            if provider == "assist_google_tv_apps" and "app_name" in arguments:
                app_name = _configured_app_name(hass, arguments["app_name"])
                if app_name is None:
                    return response("google_tv", "app_unavailable")
                arguments["app_name"] = app_name
            # Never route an explicit TV name to the provider's different configured TV.
            # Related files: sentences/ko/google_tv/, assist_google_tv/app_tools.py.
            if provider == "assist_google_tv_apps" and target_label:
                if not _matches_configured_tv(hass, target_label, targets, options):
                    return response("google_tv", "unavailable")
            if provider in ("assist_google_tv", "assist_google_tv_netflix"):
                pending = question if continuing else None
                playback_targets = await _playback_targets(
                    hass, request, provider, target_label, targets,
                    cast_label=text if pending and pending.field == "cast" else None,
                    selected_player=pending.selected_player if pending else None,
                    candidates=pending.candidates if pending else (),
                    options=options,
                )
                if not isinstance(playback_targets, dict):
                    field, possible, selected = playback_targets
                    if field == "unavailable" or not possible:
                        return response("google_tv", "unavailable")
                    if pending and pending.field == field and pending.failures:
                        return response("google_tv", "unavailable")
                    key = "retry_target" if pending and pending.field == field else "ask_" + field
                    return GoogleTVQuestion(response("google_tv", key), provider, tool, dict(arguments),
                                            expected_status, field, possible, selected,
                                            1 if pending and pending.field == field else 0)
                arguments.update(playback_targets)
            speech = response("google_tv", "requested")
        else:
            tool, speech_key = command
            speech = response("google_tv", speech_key)
            provider, arguments = "assist_google_tv_apps", {}
            expected_status = {
                "assist_google_tv__go_home": "home_navigation_requested",
                "assist_google_tv__shutdown_tv": "shutdown_requested",
                "assist_google_tv__turn_off_tv": "standby_requested",
                "assist_google_tv__turn_on_tv": "wake_requested",
            }[tool]
        result = await async_call_local_tool(hass, request, provider, tool, arguments)
        data = getattr(result, "data", result)
        if not getattr(result, "error", False) and isinstance(data, dict) and data.get("status") == "shutdown_already_requested":
            return response("google_tv", "shutdown_pending")
        if not getattr(result, "error", False) and isinstance(data, dict) and data.get("status") == expected_status:
            return speech
    except Exception as error:
        _LOGGER.warning("Local Google TV tool failed (%s)", type(error).__name__)
    return response("google_tv", "failed")
