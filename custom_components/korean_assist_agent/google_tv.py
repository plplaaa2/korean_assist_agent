"""Route explicit Google TV commands. Related files: conversation.py, local_tools.py, settings.py."""

import logging
import re

from .local_tools import async_call_local_tool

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


# Invoke the registered provider with the original request context.
# Related files: local_tools.py, tests/test_google_tv.py.
async def async_google_tv_response(hass, request):
    """Return None for other commands and avoid exposing provider errors."""
    command = recognize_google_tv(request.text)
    if command is None:
        return None
    tool, speech = command
    try:
        result = await async_call_local_tool(hass, request, "assist_google_tv_apps", tool, {})
        data = getattr(result, "data", result)
        if isinstance(data, dict) and data.get("status") == "shutdown_already_requested":
            return "TV 완전 종료가 이미 요청됐어요."
        expected = {
            "assist_google_tv__go_home": "home_navigation_requested",
            "assist_google_tv__shutdown_tv": "shutdown_requested",
            "assist_google_tv__turn_off_tv": "standby_requested",
        }
        if isinstance(data, dict) and data.get("status") == expected[tool]:
            return speech
    except Exception as error:
        _LOGGER.warning("Local Google TV tool failed (%s)", type(error).__name__)
    return "Google TV 요청을 처리하지 못했어요. 연결과 도구 설정을 확인해 주세요."
