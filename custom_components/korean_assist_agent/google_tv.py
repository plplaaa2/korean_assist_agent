"""Route explicit Google TV commands. Related files: conversation.py, local_tools.py, settings.py."""

import logging
import re

from .local_tools import async_call_local_tool, matching_local_targets

_LOGGER = logging.getLogger(__name__)
_PREFIX = r"(?:구글\s*)?(?:티비|tv)"
_ENDING = r"(?:\s*(?:줘|주세요|해줘|해주세요))?"

# Limit the initial routing to unambiguous configured-TV operations.
# Related files: conversation.py, tests/test_google_tv.py.
_COMMANDS = (
    (re.compile(rf"{_PREFIX}\s*(?:홈(?:\s*화면)?(?:으로)?\s*(?:가|이동)|홈으로){_ENDING}", re.I),
     "assist_google_tv__go_home", "홈 화면으로 이동을 요청했어요."),
    (re.compile(rf"{_PREFIX}\s*(?:를|을)?\s*완전(?:히|하게)?\s*(?:꺼|종료){_ENDING}", re.I),
     "assist_google_tv__shutdown_tv", "TV 완전 종료를 요청했어요."),
    (re.compile(rf"{_PREFIX}\s*(?:를|을)?\s*(?:꺼|끄기){_ENDING}", re.I),
     "assist_google_tv__turn_off_tv", "TV 대기 모드를 요청했어요."),
)


def recognize_google_tv(text):
    """Recognize a complete command without guessing an additional target."""
    for pattern, tool, speech in _COMMANDS:
        if pattern.fullmatch(text.strip().rstrip(".!?")):
            return tool, speech
    return None


# Parse explicit provider and action names and preserve any requested target.
# Related files: conversation.py, tests/test_google_tv.py.
def recognize_extended(text):
    text = text.strip().rstrip(".!?")
    play = re.fullmatch(
        rf"(?:(?P<target>.+?)에서\s+)?(?P<service>유튜브|youtube|넷플릭스|netflix)(?:에서|로)\s+(?P<title>.+?)\s*(?:틀어|재생해|재생|보여){_ENDING}",
        text, re.I,
    )
    if play:
        service = play.group("service").casefold()
        provider = "assist_google_tv" if service in ("유튜브", "youtube") else "assist_google_tv_netflix"
        tool = "assist_google_tv__youtube_search_play" if provider == "assist_google_tv" else "assist_google_tv__netflix_play"
        title = play.group("title").strip()
        arguments = {"query": title}
        if provider == "assist_google_tv" and (re.match(r"https?://", title, re.I) or re.fullmatch(r"[A-Za-z0-9_-]{11}", title)):
            arguments = {"video": title}
        elif provider == "assist_google_tv_netflix":
            latest = re.fullmatch(r"(.+?)\s+최신(?:화|편)", title)
            episode = re.fullmatch(r"(.+?)\s+(?:시즌\s*(\d+)\s*)?(\d+)\s*화", title)
            if latest:
                arguments = {"query": latest.group(1), "latest": True}
            elif episode:
                arguments = {"query": episode.group(1), "episode": int(episode.group(3))}
                if episode.group(2):
                    arguments["season"] = int(episode.group(2))
        return provider, tool, arguments, "playback_requested", play.group("target")
    app = re.fullmatch(
        rf"{_PREFIX}\s*(?:에서\s*)?(?P<app>.+?)\s*(?:앱을?|앱)?\s*(?P<action>열어|실행해|실행|종료해|종료){_ENDING}",
        text, re.I,
    )
    if app:
        name = app.group("app").strip()
        name = {"유튜브": "YouTube", "넷플릭스": "Netflix"}.get(name.casefold(), name)
        stop = app.group("action").startswith("종료")
        return "assist_google_tv_apps", "assist_google_tv__stop_app" if stop else "assist_google_tv__open_app", {"app_name": name}, "app_stop_requested" if stop else "app_launch_requested", None
    source = re.fullmatch(
        rf"{_PREFIX}\s*(?:입력을?\s*)?(?P<input>HDMI\s*[1-9][0-9]*|AV|TV|생방송)(?:으로|로)\s*(?:바꿔|전환해|전환){_ENDING}",
        text, re.I,
    )
    if source:
        value = source.group("input")
        value = "live_tv" if value == "생방송" else re.sub(r"\s+", " ", value.upper()).strip()
        return "assist_google_tv_apps", "assist_google_tv__select_input", {"input": value}, "input_selected", None
    return None


# Find a single exposed and authorized compatible target for playback.
# Related files: local_tools.py, assist_google_tv/llm.py, tests/test_google_tv.py.
async def _playback_targets(hass, request, provider, target_label, targets):
    from homeassistant.auth.permissions.const import POLICY_CONTROL
    from homeassistant.components.homeassistant import exposed_entities
    from homeassistant.helpers import entity_registry
    from custom_components.assist_google_tv.const import PLAYBACK_MODE_APP_LINKS, PLAYBACK_MODE_CAST_FALLBACK
    from custom_components.assist_google_tv.services import is_app_link_player, is_cast_player, playback_mode

    user_id = getattr(request.context, "user_id", None)
    user = await hass.auth.async_get_user(user_id) if user_id else None
    if user_id and (user is None or not user.is_active):
        return None

    def allowed(state, predicate):
        entity_id = state.entity_id
        return (state.state not in ("unknown", "unavailable")
                and predicate(hass, entity_id)
                and exposed_entities.async_should_expose(hass, "conversation", entity_id)
                and (user is None or user.permissions.check_entity(entity_id, POLICY_CONTROL)))

    states = hass.states.async_all()
    app_link = provider == "assist_google_tv_netflix" or playback_mode(hass) in (*PLAYBACK_MODE_APP_LINKS, PLAYBACK_MODE_CAST_FALLBACK)
    domain = "remote." if app_link else "media_player."
    predicate = is_app_link_player if app_link else is_cast_player
    players = [state.entity_id for state in states if state.entity_id.startswith(domain) and allowed(state, predicate)]
    if target_label:
        matching = matching_local_targets(target_label, targets(), frozenset({domain[:-1]}))
        identities = {target.identity for target in matching}
        players = [entity_id for entity_id in players if entity_id in identities]
    if len(players) != 1:
        return None
    arguments = {"entity_id": players[0]}
    if provider == "assist_google_tv" and app_link:
        registry = entity_registry.async_get(hass)
        selected = registry.async_get(players[0])
        device_id = selected.device_id if selected else None
        if not device_id:
            return None
        cast = [state.entity_id for state in states if state.entity_id.startswith("media_player.")
                and allowed(state, is_cast_player)
                and (entry := registry.async_get(state.entity_id)) is not None
                and entry.device_id == device_id]
        if len(cast) != 1:
            return None
        arguments["cast_entity_id"] = cast[0]
    return arguments


# Invoke the registered provider with the original request context.
# Related files: local_tools.py, tests/test_google_tv.py.
async def async_google_tv_response(hass, request, targets):
    """Return None for other commands and avoid exposing provider errors."""
    command = recognize_google_tv(request.text)
    extended = recognize_extended(request.text) if command is None else None
    if command is None and extended is None:
        return None
    try:
        if extended:
            provider, tool, arguments, expected_status, target_label = extended
            if provider in ("assist_google_tv", "assist_google_tv_netflix"):
                playback_targets = await _playback_targets(hass, request, provider, target_label, targets)
                if playback_targets is None:
                    return "사용할 TV를 하나로 확인하지 못했어요. TV 이름, Assist 노출과 Google TV 설정을 확인해 주세요."
                arguments.update(playback_targets)
            speech = "Google TV에 요청했어요."
        else:
            tool, speech = command
            provider, arguments = "assist_google_tv_apps", {}
            expected_status = {
                "assist_google_tv__go_home": "home_navigation_requested",
                "assist_google_tv__shutdown_tv": "shutdown_requested",
                "assist_google_tv__turn_off_tv": "standby_requested",
            }[tool]
        result = await async_call_local_tool(hass, request, provider, tool, arguments)
        data = getattr(result, "data", result)
        if not getattr(result, "error", False) and isinstance(data, dict) and data.get("status") == "shutdown_already_requested":
            return "TV 완전 종료가 이미 요청됐어요."
        if not getattr(result, "error", False) and isinstance(data, dict) and data.get("status") == expected_status:
            return speech
    except Exception as error:
        _LOGGER.warning("Local Google TV tool failed (%s)", type(error).__name__)
    return "Google TV 요청을 처리하지 못했어요. 연결과 도구 설정을 확인해 주세요."
