"""Rank Korean target names without running an intent.

Related files: conversation.py, settings.py.
"""

from dataclasses import dataclass
import re
import unicodedata

_MIN_GAP = 5

# Normalize name and action spacing together. Related file: conversation.py.
_SPACING_COMMAND = re.compile(
    r"(?P<name>.+?)\s+(?P<verb>켜|꺼|열어|닫아|틀어)(?:[ \t]*(?P<ending>줘|주세요))?"
)

# Build one exact state query for an exposed entity. Related file: conversation.py.
_STATE_QUESTION = re.compile(r"(?P<name>.+?)\s+어때(?:요)?[?？.!。]?$")

# Recognize explicit read-only state expressions even when HA cannot locate a name slot.
# Related file: conversation.py.
_STATE_EXISTS = r"[ \t]*(?:있어|있니|있나요)"
_NAMED_STATE_QUERIES = {
    "powered_on": (rf"(?:켜져|켜짐|켬){_STATE_EXISTS}|켜졌(?:어|니|나요)", frozenset({"on"})),
    "powered_off": (rf"(?:꺼져|꺼짐|끔){_STATE_EXISTS}|꺼졌(?:어|니|나요)", frozenset({"off"})),
    "opened": (rf"(?:열려|열림|걷혀|걷음){_STATE_EXISTS}|열렸(?:어|니|나요)", frozenset({"open", "on", "unlocked"})),
    "closed": (rf"(?:닫혀|닫힘|침){_STATE_EXISTS}|닫혔(?:어|니|나요)", frozenset({"closed", "off"})),
    "opening": (rf"(?:여는 중|걷는 중){_STATE_EXISTS}", frozenset({"opening"})),
    "closing": (rf"(?:닫는 중|치는 중){_STATE_EXISTS}", frozenset({"closing"})),
    "locked": (rf"(?:잠겨|잠김|잠금 설정(?:되어)?|잠금){_STATE_EXISTS}|잠겼(?:어|니|나요)", frozenset({"locked", "off"})),
    "unlocked": (rf"잠금 해제(?:되어)?{_STATE_EXISTS}", frozenset({"unlocked", "on"})),
    "detected": (r"(?:감지(?:됨)?|누수|진동 감지|탬퍼 감지)됐어", frozenset({"on"})),
    "cleared": (r"(?:감지\s*해제(?:됨)?|없음|건조)됐어", frozenset({"off"})),
    "current": (r"상태[가는은]?[ \t]*(?:어때(?:요)?|어떠니|어떤가요|알려[ \t]*줘|알아|아니)", frozenset()),
}
_NAMED_STATE_QUERY = re.compile(
    r"\s*(?P<name>.+?)\s+(?:상태가\s+)?(?:"
    + "|".join(f"(?P<{kind}>{pattern})" for kind, (pattern, _) in _NAMED_STATE_QUERIES.items())
    + r")[.!?。！？]*\s*$"
)
_STATE_QUERY_SCOPE = re.compile(
    r"(?:^|\s)(?:모든|전체|전부|모두|여기|이곳|이\s+방)(?=\s|$)"
    r"|(?:에|에서|에는|의)\s+"
    r"|(?:^|\s)(?:지하\s*)?(?:[0-9]+|[일이삼사오육칠팔구십한두세네]+)\s*층(?=\s|$)"
)


def named_state_query(text: str) -> tuple[str, frozenset[str]] | None:
    """Return the name span and allowed state values for a single-entity query."""
    match = _NAMED_STATE_QUERY.fullmatch(text)
    if match is None or match.lastgroup is None:
        return None
    name = match["name"].strip()
    if not name or _STATE_QUERY_SCOPE.search(name):
        return None
    return name, _NAMED_STATE_QUERIES[match.lastgroup][1]


# Normalize only documented query endings without changing question scope. Related file: conversation.py.
_QUERY_ENDINGS = {
    "있니": "있어",
    "있나요": "있어",
    "아니": "알아",
    "알어": "알아",
    "어떠니": "어때",
    "어때요": "어때",
    "어떤가요": "어때",
    "몇이니": "몇이야",
    "몇 도니": "몇 도야",
    "몇도니": "몇 도야",
    "몇도야": "몇 도야",
    "몇 시지": "몇 시야",
    "몇 시니": "몇 시야",
    "몇 시인가요": "몇 시야",
    "몇시야": "몇 시야",
    "며칠이지": "며칠이야",
    "며칠이니": "며칠이야",
    "며칠인가요": "며칠이야",
    "얼마니": "얼마야",
    "얼마나 남았나요": "얼마 남았어",
    "얼마 남았나요": "얼마 남았어",
}
_QUERY_ENDING = re.compile(
    r"(?:있니|있나요|(?<![가-힣])(?:"
    + "|".join(re.escape(ending) for ending in _QUERY_ENDINGS if ending not in {"있니", "있나요"})
    + r"))(?=[.!?。！？]*\s*$)"
)
_KNOW_QUERY = re.compile(r"(?:^|\s)(?:상태|온도|값)[가이은는]?\s+$")

# Join or shorten a request ending without changing the preceding verb. Related file: conversation.py.
_REQUEST_ENDING = re.compile(r"(?<=[가-힣])(?:[ \t]+줘|[ \t]*(?:주세요|줄래))(?=[.!?。！？]*\s*$)")
_BASIC_ACTIONS = {
    "내려": ("HassTurnOff", "HassLightSet", "HassClimateSetTemperature"),
    "올려": ("HassTurnOn", "HassLightSet", "HassClimateSetTemperature"),
    "열어": ("HassTurnOn",),
    "닫아": ("HassTurnOff",),
    "멈춰": ("HassMediaPause", "HassPauseTimer"),
    "일시정지해": ("HassMediaPause", "HassPauseTimer"),
    "정지해": ("HassMediaPause", "HassPauseTimer"),
    "재개해": ("HassMediaUnpause", "HassUnpauseTimer"),
    "계속해": ("HassMediaUnpause", "HassUnpauseTimer"),
    "시작해": ("HassStartTimer", "HassUnpauseTimer"),
    "설정해": ("HassStartTimer",),
    "취소해": ("HassCancelTimer", "HassCancelAllTimers"),
    "삭제해": ("HassCancelTimer", "HassCancelAllTimers"),
    "맞춰": ("HassStartTimer", "HassClimateSetTemperature"),
    "걸어": ("HassStartTimer",),
    "청소해": ("HassVacuumCleanArea",),
    "잠가": ("HassTurnOn",),
}
_BASIC_ACTION_ENDING = re.compile(
    r"(?<![가-힣])(" + "|".join(_BASIC_ACTIONS) + r")줘(?=[.!?。！？]*\s*$)"
)
# Correct the specific STT mishearing only in a closing request.
# Related files: conversation.py, tests/test_correction.py.
_MISHEARD_CLOSE_ENDING = re.compile(r"(?<![가-힣])닫았줘(?=[.!?。！？]*\s*$)")


def normalize_request_ending(text: str) -> str:
    """Join a polite request ending to the preceding verb."""
    return _REQUEST_ENDING.sub("줘", text)


def request_ending_candidates(text: str) -> list[tuple[str, tuple[str, ...] | None]]:
    """Return verified spelling candidates in official basic-form order."""
    joined = normalize_request_ending(text)
    candidates: list[tuple[str, tuple[str, ...] | None]] = []
    if ending := _MISHEARD_CLOSE_ENDING.search(joined):
        prefix, suffix = joined[:ending.start()], joined[ending.end():]
        return [(prefix + action + suffix, _BASIC_ACTIONS["닫아"]) for action in ("닫아", "닫아줘")]
    if ending := _BASIC_ACTION_ENDING.search(joined):
        action = ending[1]
        candidates.append((joined[:ending.start()] + action + joined[ending.end():], _BASIC_ACTIONS[action]))
    if joined != text:
        candidates.append((joined, None))
    return candidates


def normalize_query_ending(text: str) -> str:
    """Return a standard read-only question ending when its meaning is clear."""
    ending = _QUERY_ENDING.search(text)
    if ending is None:
        return text
    prefix = text[:ending.start()]
    if ending.group() == "아니" and not _KNOW_QUERY.search(prefix):
        return text
    return prefix + _QUERY_ENDINGS[ending.group()] + text[ending.end():]


# Parse Korean integers and identify explicit timer durations. Related file: conversation.py.
_SINO_DIGITS = {digit: value for value, digit in enumerate("영일이삼사오육칠팔구")}
_SINO_DIGITS["공"] = 0
_SINO_PLACES = {"십": 10, "백": 100, "천": 1000}
_SINO_GROUPS = {"만": 10**4, "억": 10**8, "조": 10**12, "경": 10**16}
_SINO_SECTION = re.compile(r"(?:[일이삼사오육칠팔구]?천)?(?:[일이삼사오육칠팔구]?백)?(?:[일이삼사오육칠팔구]?십)?[일이삼사오육칠팔구]?")
_NATIVE_ONES = dict(zip("하나 둘 셋 넷 다섯 여섯 일곱 여덟 아홉".split(), range(1, 10), strict=True))
_NATIVE_ONES.update({"한": 1, "두": 2, "세": 3, "네": 4, "석": 3, "넉": 4})
_NATIVE_TENS = dict(zip("열 스물 서른 마흔 쉰 예순 일흔 여든 아흔".split(), range(10, 100, 10), strict=True))
_NATIVE_TENS["스무"] = 20
_DURATION_SLOTS = {"시간": "hours", "분": "minutes", "초": "seconds"}
_DURATION_CHARACTERS = "".join(sorted(set("".join(
    [*_SINO_DIGITS, *_SINO_PLACES, *_SINO_GROUPS, *_NATIVE_ONES, *_NATIVE_TENS],
))))
_DURATION_NUMBER = rf"(?:[0-9]{{1,20}}|[{_DURATION_CHARACTERS}](?:[ \t]?[{_DURATION_CHARACTERS}]){{0,31}})"
_DURATION_PART = rf"{_DURATION_NUMBER}[ \t]*(?:시간|분|초)"
_DURATION = re.compile(rf"(?P<number>{_DURATION_NUMBER})[ \t]*(?P<unit>시간|분|초)")
_BEFORE_TIMER = re.compile(rf"(?<![가-힣0-9.+-]){_DURATION_PART}(?:[ \t]*{_DURATION_PART})*[ \t]*$")
_AFTER_TIMER = re.compile(rf"[ \t]*{_DURATION_PART}(?:[ \t]*{_DURATION_PART})*")
_TIMER_WORD = re.compile(r"(?<![가-힣])타이머(?:에서|를|는|에)?(?![가-힣])")
_DURATION_PREFIX = re.compile(r"(?:[+−-]|(?:^|[ \t])(?:마이너스|점|이름(?:이|은)?))[ \t]*$")

# Recognize timer operations at the end of an explicit timer request. Related file: conversation.py.
_TIMER_ACTIONS = {
    "HassStartTimer": ("설정", "설정해", "맞춰", "시작", "시작해", "걸어"),
    "HassCancelTimer": ("취소", "취소해", "삭제", "삭제해", "없애", "종료", "종료해"),
    "HassPauseTimer": ("일시정지", "일시 정지", "일시정지해", "일시 정지해", "멈춰", "정지", "정지해"),
    "HassUnpauseTimer": ("다시 시작", "다시 시작해", "재개", "재개해", "계속", "계속해"),
    "HassIncreaseTimer": ("늘려",),
    "HassDecreaseTimer": ("줄여",),
    "HassTimerStatus": (
        "얼마나 남았어", "얼마 남았어", "얼마나 남았나요", "얼마 남았나요", "남은 시간 알려",
        "상태", "확인", "어때", "어때요", "어떠니", "어떤가요",
    ),
}
_TIMER_INTENTS = {action: intent for intent, actions in _TIMER_ACTIONS.items() for action in actions}
TIMER_CONTROL_INTENTS = _TIMER_ACTIONS.keys() - {"HassTimerStatus"} | {"HassCancelAllTimers"}
_TIMER_ACTION = re.compile(
    r"(?<![가-힣])(" + "|".join(re.escape(action) for action in _TIMER_INTENTS)
    + r")(?:[ \t]*(?:줘|주세요|줄래))?(?=[.!?。！？]*\s*$)"
)
_JOINED_TIMER_END = re.compile(r"(?<![가-힣])타이머(?=종료(?:해)?(?:[ \t]*(?:줘|주세요|줄래))?[.!。！]*\s*$)")
_ALL_TIMERS_PREFIX = re.compile(r"^\s*(?:내[ \t]+)?(?:모든|전체)[ \t]+")
_ALL_TIMERS_SUFFIX = re.compile(r"[ \t]+(?:전부|모두|전체)[ \t]+")
_TIMER_CHANGES = {"HassIncreaseTimer", "HassDecreaseTimer"}


def _parse_sino_section(section: str) -> int:
    value = 0
    digit = 0
    for character in section:
        if character in _SINO_PLACES:
            value += (digit or 1) * _SINO_PLACES[character]
            digit = 0
        else:
            digit = _SINO_DIGITS[character]
    return value + digit


def parse_korean_integer(text: str) -> int | None:
    """Parse standard Korean cardinal numbers, including compounded units."""
    text = text.strip()
    if text.isascii() and text.isdecimal() and len(text) <= 20:
        return int(text)
    text = text.replace(" ", "").replace("\t", "")
    if text in _SINO_DIGITS:
        return _SINO_DIGITS[text]
    if text in _NATIVE_ONES:
        return _NATIVE_ONES[text]
    for stem, value in _NATIVE_TENS.items():
        if text.startswith(stem):
            remainder = text[len(stem):]
            if not remainder:
                return value
            if stem != "스무" and remainder in _NATIVE_ONES:
                return value + _NATIVE_ONES[remainder]
            return None

    groups = re.split(r"([만억조경])", text)
    total = 0
    previous = float("inf")
    for index in range(0, len(groups), 2):
        section = groups[index]
        if not _SINO_SECTION.fullmatch(section):
            return None
        if index == len(groups) - 1:
            return total + _parse_sino_section(section) if section or total else None
        group = _SINO_GROUPS[groups[index + 1]]
        if group >= previous or (not section and index):
            return None
        total += (_parse_sino_section(section) or 1) * group
        previous = group
    return None


# Parse both duration groups even when the spelling needs no replacement. Related file: conversation.py.
def normalize_timer_duration(
    text: str, *, include_unchanged: bool = False,
) -> tuple[str, dict[str, int], dict[str, int]] | None:
    """Normalize duration groups immediately beside the explicit timer keyword."""
    timers = list(_TIMER_WORD.finditer(text))
    if len(timers) != 1:
        return None
    timer = timers[0]
    before = _BEFORE_TIMER.search(text, 0, timer.start())
    after = _AFTER_TIMER.match(text, timer.end())
    if before is not None and _DURATION_PREFIX.search(text, 0, before.start()):
        return None
    replacements: list[tuple[int, int, str]] = []
    durations: list[dict[str, int]] = []
    for group in (before, after):
        values: dict[str, int] = {}
        durations.append(values)
        if group is None:
            continue
        for duration in _DURATION.finditer(text, group.start(), group.end()):
            number = duration["number"]
            value = parse_korean_integer(number)
            unit = _DURATION_SLOTS[duration["unit"]]
            if value is None or unit in values:
                return None
            values[unit] = value
            if not number.isascii():
                replacements.append((duration.start(), duration.end(), f"{value}{duration['unit']}"))
    if not replacements and not include_unchanged:
        return None
    for start, end, replacement in reversed(replacements):
        text = text[:start] + replacement + text[end:]
    return text, durations[0], durations[1]


# Carry the intended operation and separate timer amounts into the preview. Related file: conversation.py.
@dataclass(frozen=True)
class TimerCorrection:
    intent: str
    candidates: tuple[str, ...]
    duration: dict[str, int]
    selector: dict[str, int]
    status_selector_text: str | None = None


def timer_request_correction(text: str, *, correct_action: bool) -> TimerCorrection | None:
    """Compose corrections for an explicit timer request and identify its expected slots."""
    base = _JOINED_TIMER_END.sub("타이머 ", text) if correct_action else text
    timers = list(_TIMER_WORD.finditer(base))
    if len(timers) != 1:
        return None
    timer = timers[0]
    action = _TIMER_ACTION.search(base, timer.end())
    if action:
        verb = action[1]
        intent = _TIMER_INTENTS[verb]
        after_timer = base[timer.end():action.start()]
        trailing_all = _ALL_TIMERS_SUFFIX.fullmatch(after_timer)
        if intent == "HassCancelTimer" and (
            _ALL_TIMERS_PREFIX.match(base[:timer.start()]) or trailing_all
        ):
            intent = "HassCancelAllTimers"
        if verb in {"종료", "종료해"}:
            if (
                not correct_action or (after_timer.strip() and not trailing_all)
                or base[action.end():].lstrip().startswith(("?", "？"))
            ):
                return None
            prefix = base[:action.start()]
            if timer[0] == "타이머를":
                prefix = base[:timer.end() - 1] + after_timer
            base = prefix + "취소" + base[action.end():]
    elif not base[timer.end():].strip(" \t.!。！"):
        intent = "HassStartTimer"
    else:
        return None

    parsed = normalize_timer_duration(base, include_unchanged=True)
    if parsed is None:
        return None
    normalized, before, after = parsed
    duration: dict[str, int] = {}
    selector: dict[str, int] = {}
    if intent == "HassStartTimer":
        if (before and after) or not any((after or before).values()):
            return None
        duration = after or before
    elif intent in _TIMER_CHANGES:
        if not any((after or before).values()):
            return None
        duration, selector = (after, before) if after else (before, {})
    elif not after:
        selector = before
    else:
        # A phrase after 'timer' can be its name, so keep its original spelling.
        normalized = base

    candidates: list[str] = []
    if correct_action:
        candidates.extend(candidate for candidate, _ in request_ending_candidates(normalized))
        query = normalize_query_ending(normalized)
        if intent == "HassTimerStatus" and query != normalized:
            candidates.append(query)
    candidates.append(normalized)
    status_selector = None
    if intent == "HassTimerStatus" and selector:
        spoken_selector = _BEFORE_TIMER.search(base, 0, timer.start())
        if spoken_selector:
            status_selector = spoken_selector[0].strip()
    return TimerCorrection(
        intent, tuple(candidate for candidate in dict.fromkeys(candidates) if candidate != text),
        duration, selector, status_selector,
    )


def exact_state_candidate(text: str, targets: list[Target]) -> tuple[str | None, str | None, str]:
    """Resolve a single entity and use a standard state-query sentence."""
    question = _STATE_QUESTION.fullmatch(text.strip())
    if question is None:
        return None, None, "unsupported_shape"
    name = question["name"].strip()
    matches: dict[str, str] = {}
    for target in targets:
        if target.kind != "name":
            continue
        for label in target.labels:
            if isinstance(label, str) and label.casefold() == name.casefold():
                matches[target.identity] = label
    if len(matches) != 1:
        return None, None, "ambiguous_name" if matches else "no_exact_name"
    entity_id, label = next(iter(matches.items()))
    return f"{label} 상태", entity_id, "candidate"


def spacing_candidate(
    text: str, targets: list[Target]
) -> tuple[str, str | None, str | None, str]:
    """Return the candidate, expected entity and intent, and decision reason."""
    command = _SPACING_COMMAND.fullmatch(text.strip())
    if command is None:
        return text, None, None, "unsupported_shape"
    name, verb, ending = command.groups()
    compact_name = "".join(name.split())
    matches: dict[str, str] = {}
    for target in targets:
        if target.kind != "name":
            continue
        for label in target.labels:
            if isinstance(label, str) and "".join(label.split()) == compact_name:
                if target.identity not in matches or label == name:
                    matches[target.identity] = label
    if len(matches) > 1:
        return text, None, None, "ambiguous_name"
    if not matches:
        return text, None, None, "no_exact_name"
    entity_id, label = next(iter(matches.items()))
    original = text.strip()
    candidate = f"{label} {verb}{ending or ''}"
    expected = "HassTurnOff" if verb in ("꺼", "닫아") else "HassTurnOn"
    return candidate, entity_id, expected, "candidate" if candidate != original else "unchanged"


@dataclass(frozen=True)
class Target:
    """Group all labels for one area or entity under one identity."""

    kind: str
    identity: str
    labels: tuple[str, ...]
    domains: frozenset[str] = frozenset()
    has_temperature: bool = False
    area_id: str | None = None
    floor_id: str | None = None


@dataclass(frozen=True)
class Correction:
    """Keep the candidate separate from metadata sent to Assist traces."""

    details: dict[str, object]
    candidate: str | None = None


# Rank only the area span identified by HA. Related file: conversation.py.
def area_candidate(
    text: str, unmatched: str, targets: list[Target], threshold: int, *,
    allow_exact: bool = False,
) -> tuple[Correction, Target | None]:
    """Return a single area replacement and the ranking diagnostics."""
    spans = list(re.finditer(re.escape(unmatched.strip()), text, re.IGNORECASE))
    if not unmatched.strip() or len(spans) != 1:
        return Correction({"reason": "area_span_unclear"}), None
    normalized = _normalized(unmatched)
    ranked = []
    for target in targets:
        labels = [label for label in target.labels if isinstance(label, str) and label.strip()]
        if labels:
            score = max(_score(normalized, _normalized(label)) for label in labels)
            ranked.append((score, target))
    ranked.sort(key=lambda item: item[0], reverse=True)
    top = ranked[0][0] if ranked else 0
    runner_up = ranked[1][0] if len(ranked) > 1 else 0
    minimum = threshold
    eligible = sum(score >= minimum for score, _ in ranked)
    details = {
        "kind": "area",
        "input": unmatched,
        "candidates": [
            {"name": target.labels[0], "score": score}
            for score, target in ranked[:3]
        ],
        "candidate_count": len(ranked),
        "top": top,
        "runner_up": runner_up,
        "threshold": minimum,
        "eligible_count": eligible,
    }
    if not eligible:
        return Correction({**details, "reason": "below_threshold" if ranked else "no_candidates"}), None
    if eligible != 1:
        return Correction({**details, "reason": "ambiguous_target"}), None
    if top == 100:
        if allow_exact:
            return Correction({**details, "reason": "exact_target"}, text), ranked[0][1]
        return Correction({**details, "reason": "exact_target"}), None
    target = ranked[0][1]
    start, end = spans[0].span()
    candidate = text[:start] + target.labels[0] + text[end:]
    return Correction({**details, "reason": "eligible"}, candidate), target


def _normalized(text: str) -> str:
    return unicodedata.normalize("NFD", "".join(text.casefold().split()))


def _score(left: str, right: str) -> int:
    """Compute normalized edit similarity over decomposed Hangul."""
    width = max(len(left), len(right))
    if not width:
        return 100
    row = list(range(len(right) + 1))
    for index, left_char in enumerate(left, 1):
        next_row = [index]
        for column, right_char in enumerate(right, 1):
            next_row.append(
                min(row[column] + 1, next_row[-1] + 1, row[column - 1] + (left_char != right_char))
            )
        row = next_row
    return 100 * (width - row[-1]) // width


# Build a local-only candidate and safe trace metadata. Related file: conversation.py.
def name_slot_candidate(
    text: str, unmatched: str, targets: list[Target], threshold: int, *, allow_exact: bool = False
) -> Correction:
    """Rank exposed entity names for a single unresolved query slot."""
    name = unmatched.strip()
    if not name:
        return Correction({"reason": "name_span_unclear"})
    spans = list(re.finditer(re.escape(name), text, re.IGNORECASE))
    if len(spans) != 1:
        return Correction({"reason": "name_span_unclear"})
    ranked: list[tuple[int, Target, str]] = []
    for target in targets:
        if target.kind != "name":
            continue
        labels = [label for label in target.labels if isinstance(label, str) and label.strip()]
        if not labels:
            continue
        label = max(labels, key=lambda value: _score(_normalized(name), _normalized(value)))
        ranked.append((_score(_normalized(name), _normalized(label)), target, label))
    ranked.sort(key=lambda item: item[0], reverse=True)
    top = ranked[0][0] if ranked else 0
    runner_up = ranked[1][0] if len(ranked) > 1 else 0
    details: dict[str, object] = {
        "kind": "name", "input": name, "top": top, "runner_up": runner_up,
        "threshold": threshold, "candidates": len(ranked),
        "top_candidates": [{"name": label, "score": score} for score, _, label in ranked[:3]],
    }
    if not ranked or top < threshold:
        return Correction({**details, "reason": "below_threshold" if ranked else "no_candidates"})
    if top - runner_up < _MIN_GAP:
        return Correction({**details, "reason": "ambiguous_target"})
    if top == 100 and not allow_exact:
        return Correction({**details, "reason": "exact_target"})
    _, target, label = ranked[0]
    start, end = spans[0].span()
    return Correction(
        {**details, "reason": "eligible", "decision": "candidate_only",
         "candidate_entity_id": target.identity},
        text[:start] + label + text[end:],
    )


# Recover a contiguous <area><name> span when HA consumed the area prefix separately.
# Related file: conversation.py.
def compound_area_name_input(text: str, original: dict, unmatched_name: str) -> str | None:
    """Return a unique contiguous area+name span from the original utterance."""
    area_detail = original.get("details", {}).get("area", {})
    area_text = area_detail.get("text") or area_detail.get("value")
    tail = unmatched_name.strip()
    if not isinstance(area_text, str) or not area_text.strip() or not tail:
        return None
    compound = f"{area_text.strip()}{tail}"
    matches = list(re.finditer(re.escape(compound), text, re.IGNORECASE))
    if len(matches) != 1:
        return None
    return matches[0].group(0)
