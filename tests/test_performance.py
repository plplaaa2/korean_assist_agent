"""Exercise real timing/cache code without HA. Related file: performance.py."""

import asyncio
from dataclasses import dataclass, replace
from pathlib import Path
from runpy import run_path
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

PERFORMANCE = run_path(str(Path(__file__).parents[1] / "custom_components/korean_assist_agent/performance.py"))
scope = PERFORMANCE["preview_scope"]
preview = PERFORMANCE["recognize_preview"]
clear = PERFORMANCE["clear_previews"]
timed = PERFORMANCE["timed"]
request_timing = PERFORMANCE["request_timing"]


@dataclass
class Request:
    text: str
    context: object = None
    device_id: str | None = None
    language: str = "ko"


class PerformanceTests(IsolatedAsyncioTestCase):
    # Reuse misses too, but return independent mutable values. Related file: conversation.py.
    async def test_reuse_and_mutation_isolation(self):
        agent = SimpleNamespace(async_debug_recognize=AsyncMock(return_value={"slots": {"name": "original"}}))
        request = Request("private text")

        @scope
        async def run():
            first = await preview(agent, request)
            first["slots"]["name"] = "changed"
            self.assertEqual((await preview(agent, replace(request)))["slots"]["name"], "original")
        await run()
        agent.async_debug_recognize.assert_awaited_once()
        agent.async_debug_recognize.reset_mock(return_value=True)
        agent.async_debug_recognize.return_value = None

        @scope
        async def miss():
            self.assertIsNone(await preview(agent, request))
            self.assertIsNone(await preview(agent, request))
        await miss()
        agent.async_debug_recognize.assert_awaited_once()

    async def test_all_input_fields_and_agent_are_part_of_key(self):
        agent = SimpleNamespace(async_debug_recognize=AsyncMock(return_value={}))
        other = SimpleNamespace(async_debug_recognize=AsyncMock(return_value={}))
        request = Request("text", context=object())

        @scope
        async def run():
            for item in (request, replace(request, text="other"), replace(request, context=object()),
                         replace(request, device_id="other"), replace(request, language="en")):
                await preview(agent, item)
            await preview(other, request)
        await run()
        self.assertEqual(agent.async_debug_recognize.await_count, 5)
        other.async_debug_recognize.assert_awaited_once()

    async def test_sequential_clauses_and_concurrent_requests_are_isolated(self):
        async def recognize(request):
            await asyncio.sleep(0)
            return {"match": True}
        agent = SimpleNamespace(async_debug_recognize=AsyncMock(side_effect=recognize))

        @scope
        async def run():
            await preview(agent, Request("same"))
            await preview(agent, Request("same"))
        await run()
        await run()
        await asyncio.gather(run(), run())
        self.assertEqual(agent.async_debug_recognize.await_count, 4)

    async def test_actions_exceptions_and_cancellation_clear_scope(self):
        agent = SimpleNamespace(async_debug_recognize=AsyncMock(return_value={}))

        @scope
        async def run(error):
            await preview(agent, Request("same"))
            clear()
            await preview(agent, Request("same"))
            raise error
        for error in (ValueError("private exception"), asyncio.CancelledError()):
            with self.assertRaises(type(error)):
                await run(error)
            self.assertIsNone(PERFORMANCE["_PREVIEWS"].get())
        self.assertEqual(agent.async_debug_recognize.await_count, 4)

    async def test_preview_exception_is_not_cached(self):
        agent = SimpleNamespace(async_debug_recognize=AsyncMock(side_effect=[ValueError(), {}]))

        @scope
        async def run():
            with self.assertRaises(ValueError):
                await preview(agent, Request("same"))
            self.assertEqual(await preview(agent, Request("same")), {})
        await run()
        self.assertEqual(agent.async_debug_recognize.await_count, 2)

    async def test_numeric_timing_and_private_data_exclusion(self):
        @timed("route_test")
        async def route(text):
            raise ValueError(text)

        @request_timing
        async def run():
            await route("private text and target")
        with patch.object(PERFORMANCE["_LOGGER"], "info") as log:
            with self.assertRaises(ValueError):
                await run()
        log.assert_called_once()
        self.assertNotIn("private", str(log.call_args))
        self.assertGreaterEqual(log.call_args.args[1], 0)
        self.assertEqual(log.call_args.args[2]["route_test"]["count"], 1)
        self.assertIsNone(PERFORMANCE["_TIMINGS"].get())

    async def test_preview_counts_separate_cache_hits_from_real_recognition(self):
        agent = SimpleNamespace(async_debug_recognize=AsyncMock(return_value={}))

        @request_timing
        @scope
        async def run():
            await preview(agent, Request("same"))
            await preview(agent, Request("same"))
        with patch.object(PERFORMANCE["_LOGGER"], "info") as log:
            await run()
        stages = log.call_args.args[2]
        self.assertEqual(stages["preview"]["count"], 2)
        self.assertEqual(stages["preview_recognition"]["count"], 1)

    async def test_nested_scopes_restore_outer_cache(self):
        agent = SimpleNamespace(async_debug_recognize=AsyncMock(return_value={}))

        @scope
        async def inner():
            await preview(agent, Request("same"))

        @scope
        async def outer():
            await preview(agent, Request("same"))
            await inner()
            await preview(agent, Request("same"))
        await outer()
        self.assertEqual(agent.async_debug_recognize.await_count, 2)

    # Account for executor waits using fixed stage names. Related files: weather.py, google_tv.py.
    async def test_local_recognition_counts_and_timing(self):
        async def executor(function, *args):
            await asyncio.sleep(0)
            return function(*args)

        @request_timing
        async def run():
            return await PERFORMANCE["recognize_local"](
                SimpleNamespace(async_add_executor_job=executor), "recognition_tv", lambda text: text, "private")
        with patch.object(PERFORMANCE["_LOGGER"], "info") as log:
            self.assertEqual(await run(), "private")
        self.assertEqual(log.call_args.args[2]["recognition_tv"]["count"], 1)
        self.assertNotIn("private", str(log.call_args))

    # Sync functions must keep their return type and exception behavior. Related file: conversation.py.
    async def test_sync_timing_counts_returns_and_failures(self):
        @timed("target_collection")
        def collect(value):
            if isinstance(value, Exception):
                raise value
            return value

        marker = object()
        self.assertIs(collect(marker), marker)

        @request_timing
        async def run():
            self.assertIs(collect(marker), marker)
            with self.assertRaises(ValueError):
                collect(ValueError("private exception"))
        with patch.object(PERFORMANCE["_LOGGER"], "info") as log:
            await run()
        self.assertEqual(log.call_args.args[2]["target_collection"]["count"], 2)
        self.assertGreaterEqual(log.call_args.args[2]["target_collection"]["ms"], 0)
        self.assertNotIn("private", str(log.call_args))

    async def test_sync_timing_isolates_concurrent_requests(self):
        @timed("name_candidates")
        def rank():
            return "private target"

        @request_timing
        async def run(count):
            for _ in range(count):
                self.assertEqual(rank(), "private target")
                await asyncio.sleep(0)
        with patch.object(PERFORMANCE["_LOGGER"], "info") as log:
            await asyncio.gather(run(1), run(3))
        self.assertEqual(sorted(call.args[2]["name_candidates"]["count"] for call in log.call_args_list), [1, 3])
        self.assertNotIn("private", str(log.call_args_list))

    # Model HA's sync executor submission separately from the work completing later.
    # Related file: performance.py.
    async def test_sync_executor_submission_includes_future_wait(self):
        clock = [0.0]

        def executor(function, *args):
            loop = asyncio.get_running_loop()
            future = loop.create_future()
            def finish():
                clock[0] = 0.25
                future.set_result(function(*args))
            loop.call_soon(finish)
            return future

        @request_timing
        async def run():
            return await PERFORMANCE["recognize_local"](
                SimpleNamespace(async_add_executor_job=executor), "recognition_tv", lambda: "done")
        with patch.dict(request_timing.__globals__, perf_counter=lambda: clock[0]), patch.object(PERFORMANCE["_LOGGER"], "info") as log:
            self.assertEqual(await run(), "done")
        self.assertEqual(log.call_args.args[2]["recognition_tv"]["ms"], 250)
