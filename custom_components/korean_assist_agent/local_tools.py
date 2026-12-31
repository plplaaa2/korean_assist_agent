"""Resolve device targets and invoke HA tools. Related files: climate.py, scheduled_control.py."""

from collections.abc import Iterator, Mapping
from typing import Any

from homeassistant.components.conversation import ConversationInput
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import llm

# Measure fixed stages without request values. Related file: performance.py.
from .performance import timed
from .correction import Target, area_candidate, name_slot_candidate
from .settings import (
    AREA,
    AREA_THRESHOLD,
    MASTER,
    NAME,
    NAME_THRESHOLD,
    SWITCH_DEFAULTS,
    similarity_score,
)

_PARTICLES = ("을", "를", "는", "은", "이", "가")


def _label_key(label: str) -> str:
    """Ignore spacing and case when matching a device label."""
    return "".join(label.casefold().split())


def local_target_labels(
    targets: list[Target], domains: frozenset[str]
) -> Iterator[tuple[Target, set[str]]]:
    """Collect exposed names, aliases and area-qualified labels for the requested domains."""
    areas = {target.identity: target.labels for target in targets if target.kind == "area"}
    for target in targets:
        if target.kind != "name" or not domains.intersection(target.domains):
            continue
        yield target, set(target.labels) | {
            f"{area} {name}"
            for area in areas.get(target.area_id, ())
            for name in target.labels
        }


def matching_local_targets(
    label: str, targets: list[Target], domains: frozenset[str]
) -> list[Target]:
    """Find exposed entities by exact name, alias, or area-qualified label."""
    spoken = _label_key(label)
    matches = []
    particle_matches = []
    for target, names in local_target_labels(targets, domains):
        labels = {_label_key(name) for name in names}
        if spoken in labels:
            matches.append(target)
        elif spoken.endswith(_PARTICLES) and spoken[:-1] in labels:
            particle_matches.append(target)
    return matches or particle_matches


# Resolve only the device slot with the existing correction settings.
# Related files: correction.py, settings.py, climate.py, scheduled_control.py.
def corrected_local_targets(
    label: str, targets: list[Target], domains: frozenset[str], options: Mapping[str, Any],
) -> list[Target]:
    """Resolve an exact match or a uniquely corrected local tool target."""
    matches = matching_local_targets(label, targets, domains)
    if matches or not options.get(MASTER, SWITCH_DEFAULTS[MASTER]):
        return matches

    correct_area = options.get(AREA, SWITCH_DEFAULTS[AREA])
    correct_name = options.get(NAME, SWITCH_DEFAULTS[NAME])
    devices = [
        target for target in targets if target.kind == "name" and domains.intersection(target.domains)
    ]
    areas = [target for target in targets if target.kind == "area"]
    words = label.split()
    splits = [
        (" ".join(words[:index]), " ".join(words[index:]))
        for index in range(len(words) - 1, 0, -1)
    ]
    for area_label, name in splits:
        exact = [
            area for area in areas
            if any(_label_key(alias) == _label_key(area_label) for alias in area.labels)
        ]
        if exact:
            if len(exact) != 1:
                return []
            scoped = [target for target in devices if target.area_id == exact[0].identity]
            return _resolve_local_name(name, scoped, domains, options, correct_name)

    if correct_area:
        threshold = similarity_score(options, AREA_THRESHOLD)
        qualified: list[tuple[Target, str]] = []
        for area_label, name in splits:
            correction, area = area_candidate(area_label, area_label, areas, threshold)
            if correction.details.get("reason") == "ambiguous_target":
                return []
            if area is not None:
                qualified.append((area, name))
        if qualified:
            if len(qualified) != 1:
                return []
            area, name = qualified[0]
            scoped = [target for target in devices if target.area_id == area.identity]
            return _resolve_local_name(name, scoped, domains, options, correct_name)

    return _resolve_local_name(label, devices, domains, options, correct_name)


def _resolve_local_name(
    label: str, devices: list[Target], domains: frozenset[str],
    options: Mapping[str, Any], correct_name: bool,
) -> list[Target]:
    """Match a device label within the already established area scope."""
    matches = matching_local_targets(label, devices, domains)
    if matches or not correct_name:
        return matches
    name = label.strip()
    correction = name_slot_candidate(
        name, name, devices, similarity_score(options, NAME_THRESHOLD),
    )
    identity = correction.details.get("candidate_entity_id")
    return [target for target in devices if target.identity == identity]


# Include executor waits and execution. Related file: performance.py.
@timed("local_tool_execute")
async def async_call_local_tool(
    hass: HomeAssistant,
    request: ConversationInput,
    provider: str,
    tool_name: str,
    arguments: dict[str, Any],
) -> llm.ToolResult:
    """Resolve the API with HA authorization and pass in validated arguments."""
    context = request.as_llm_context("korean_assist_agent")
    api = await llm.async_get_api(hass, provider, context)
    tool = next((tool for tool in api.tools if tool.name == tool_name), None)
    if tool is None:
        raise HomeAssistantError("Local Assist tool unavailable")
    return await api.async_call_tool(llm.ToolInput(tool_name, tool.parameters(arguments)))
