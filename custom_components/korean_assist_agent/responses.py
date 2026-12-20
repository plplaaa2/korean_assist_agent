"""Load local tool response templates. Related files: responses/ko/, alarm.py, climate.py, scheduled_control.py, weather.py, history.py."""

from functools import cache
from pathlib import Path

import yaml


@cache
def load_responses():
    """Load each tool's response catalog once outside the event loop."""
    directory = Path(__file__).parent / "responses" / "ko"
    catalogs = {}
    for name in ("alarm", "climate", "scheduled_control", "weather", "history", "radio", "google_tv"):
        with (directory / f"{name}.yaml").open(encoding="utf-8") as file:
            catalogs[name] = yaml.safe_load(file)
    return catalogs


def response(section, key, **values):
    """Format a named local tool response."""
    return load_responses()[section][key].format(**values)
