"""Request-local timing and preview reuse. Related files: conversation.py, local_tools.py."""

from contextvars import ContextVar
from copy import deepcopy
from dataclasses import fields, is_dataclass
from functools import wraps
from inspect import iscoroutinefunction
import logging
from time import perf_counter

_LOGGER = logging.getLogger(__name__)
_TIMINGS = ContextVar("korean_assist_timings", default=None)
_PREVIEWS = ContextVar("korean_assist_previews", default=None)


# Record fixed stages for sync and async functions without changing their call style.
# Related files: conversation.py, alarm.py, climate.py, weather.py, history.py.
def timed(stage):
    def decorate(function):
        if not iscoroutinefunction(function):
            @wraps(function)
            def wrapped_sync(*args, **kwargs):
                timings = _TIMINGS.get()
                if timings is None:
                    return function(*args, **kwargs)
                started = perf_counter()
                try:
                    return function(*args, **kwargs)
                finally:
                    entry = timings.setdefault(stage, {"count": 0, "ms": 0.0})
                    entry["count"] += 1
                    entry["ms"] += (perf_counter() - started) * 1000
            return wrapped_sync
        @wraps(function)
        async def wrapped(*args, **kwargs):
            timings = _TIMINGS.get()
            if timings is None:
                return await function(*args, **kwargs)
            started = perf_counter()
            try:
                return await function(*args, **kwargs)
            finally:
                entry = timings.setdefault(stage, {"count": 0, "ms": 0.0})
                entry["count"] += 1
                entry["ms"] += (perf_counter() - started) * 1000
        return wrapped
    return decorate


# Emit one aggregate per request; nested stage durations are inclusive.
# Related files: conversation.py, tests/test_performance.py.
def request_timing(function):
    @wraps(function)
    async def wrapped(*args, **kwargs):
        timings = {}
        token = _TIMINGS.set(timings)
        started = perf_counter()
        try:
            return await function(*args, **kwargs)
        finally:
            _TIMINGS.reset(token)
            stages = {name: {"count": entry["count"], "ms": round(entry["ms"], 2)}
                      for name, entry in timings.items()}
            _LOGGER.info("Assist processing total_ms=%.2f stages=%s",
                         (perf_counter() - started) * 1000, stages)
    return wrapped


# Give each delegated clause its own cache; never share across requests or actions.
# Related files: conversation.py, tests/test_performance.py.
def preview_scope(function):
    @wraps(function)
    async def wrapped(*args, **kwargs):
        token = _PREVIEWS.set({})
        try:
            return await function(*args, **kwargs)
        finally:
            _PREVIEWS.reset(token)
    return wrapped


def clear_previews():
    """Invalidate recognition before and after a real conversation action."""
    previews = _PREVIEWS.get()
    if previews is not None:
        previews.clear()


# Include executor queue time and count every local parser invocation.
# Related files: alarm.py, climate.py, scheduled_control.py, weather.py, history.py, radio.py, google_tv.py.
async def recognize_local(hass, stage, function, *args):
    # HA can submit through a synchronous callback returning a Future: time the await too.
    # Related file: tests/test_performance.py.
    @timed(stage)
    async def recognize():
        return await hass.async_add_executor_job(function, *args)
    return await recognize()


# Include every input field and agent identity; protect cached values from mutation.
# Related files: conversation.py, tests/test_performance.py.
@timed("preview")
async def recognize_preview(agent, request):
    previews = _PREVIEWS.get()
    if previews is None:
        return await _recognize_uncached(agent, request)
    names = (field.name for field in fields(request)) if is_dataclass(request) else vars(request)
    values = ((name, getattr(request, name)) for name in names)
    key = (id(agent), tuple((name, (type(value), value) if isinstance(value, (str, int, float, bool, type(None)))
                            else (type(value), id(value))) for name, value in values))
    if key not in previews:
        result = await _recognize_uncached(agent, request)
        previews[key] = (agent, request, deepcopy(result))
    return deepcopy(previews[key][2])


@timed("preview_recognition")
async def _recognize_uncached(agent, request):
    return await agent.async_debug_recognize(request)
