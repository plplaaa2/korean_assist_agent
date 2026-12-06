"""Resolve device targets and invoke HA tools. Related files: climate.py, scheduled_control.py."""

from collections.abc import Iterator
from typing import Any

from homeassistant.components.conversation import ConversationInput
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import llm

from .correction import Target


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
        elif spoken.endswith(("을", "를", "는", "은", "이", "가")) and spoken[:-1] in labels:
            particle_matches.append(target)
    return matches or particle_matches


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
