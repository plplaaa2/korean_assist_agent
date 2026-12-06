"""Korean Assist Agent integration."""

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry

from .settings import LEGACY_THRESHOLD, SWITCH_DEFAULTS

# Register only the conversation entity. Related files: conversation.py, config_flow.py.
PLATFORMS = [Platform.CONVERSATION]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up the conversation platform."""
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # Remove retired controls for this entry. Related file: settings.py.
    registry = entity_registry.async_get(hass)
    for platform, keys in (
        (Platform.SWITCH, SWITCH_DEFAULTS),
        (Platform.NUMBER, (LEGACY_THRESHOLD,)),
    ):
        for key in keys:
            entity_id = registry.async_get_entity_id(
                platform, entry.domain, f"{entry.entry_id}_{key}"
            )
            if entity_id is not None:
                registry.async_remove(entity_id)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload the conversation platform."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
