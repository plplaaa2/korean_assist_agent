"""Select conversation agents and identify weather lookup requests.

Related files: config_flow.py, conversation.py, settings.py.
"""

import re

from homeassistant.components import conversation
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry


# Route only stand-alone weather queries. Related file: conversation.py.
_WEATHER_QUERY = re.compile(
    r"(?:(?:지금|현재|오늘|내일|모레|이번\s*주(?:말)?|다음\s*주)\s*)?"
    r"(?:날씨|일기\s*예보|날씨\s*예보|기상\s*예보)"
    r"(?:\s*(?:어때(?:요)?|어떤가요|알려\s*(?:줘|주세요)|"
    r"말해\s*(?:줘|주세요)|보여\s*(?:줘|주세요)|궁금해(?:요)?))?[?？.!。]?"
)


def is_weather_query(text: str) -> bool:
    """Return whether the utterance is a standalone weather lookup."""
    return _WEATHER_QUERY.fullmatch(text.strip()) is not None

@callback
def async_fallback_agents(hass: HomeAssistant, entry_id: str) -> dict[str, str]:
    """List available fallback entities for the options flow and dispatch."""
    registry = entity_registry.async_get(hass)
    default_agent = conversation.async_get_agent(hass)
    agents = {}
    for state in hass.states.async_all(conversation.DOMAIN):
        if state.state == STATE_UNAVAILABLE:
            continue
        entry = registry.async_get(state.entity_id)
        if entry is not None and entry.config_entry_id == entry_id:
            continue
        agent = conversation.async_get_agent(hass, state.entity_id)
        if not isinstance(agent, conversation.ConversationEntity) or agent is default_agent:
            continue
        # Keep selector labels textual. Related file: config_flow.py.
        name = state.name
        agents[state.entity_id] = name if isinstance(name, str) and name else state.entity_id
    return agents
