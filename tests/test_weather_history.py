"""Regression tests for weather timestamps and recent history lookup."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch

from custom_components.korean_assist_agent import history, weather


class WeatherTimestampTests(TestCase):
    def test_accepts_datetime_and_string(self):
        stamp = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)
        self.assertEqual(weather._forecast_date(stamp), weather._forecast_date(stamp.isoformat()))


class HistoryTests(IsolatedAsyncioTestCase):
    def test_korean_utterances(self):
        for phrase in (
            "보일러 마지막으로 상태가 언제 바뀌었어",
            "현관문 마지막으로 언제 닫혔어",
            "보일러 마지막으로 언제 끊겼어",
            "보일러 마지막으로 언제 다시 연결됐어",
            "보일러 마지막으로 상태 바뀐 게 언제야",
        ):
            with self.subTest(phrase=phrase):
                self.assertIsNotNone(history._recognize(phrase))

    async def test_skips_attribute_only_and_connection_changes(self):
        now = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
        async def call(*args):
            return SimpleNamespace(error=False, data={
                "initial_state": {"state": "off"},
                "changes": [
                    {"state": "on", "at": "first"},
                    {"state": "on", "at": "attribute"},
                    {"state": "unavailable", "at": "disconnected"},
                    {"state": "off", "at": "reconnected"},
                ], "truncated": False,
            })
        with patch.object(history.dt_util, "utcnow", return_value=now), patch.object(history, "async_call_local_tool", call):
            found, incomplete = await history._find_change(None, None, "switch.test", "state", None, {"on", "off"})
        self.assertFalse(incomplete)
        self.assertEqual(found["at"], "first")

    async def test_split_truncated_window_and_search_newest_first(self):
        now = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
        calls = []
        async def call(hass, request, provider, tool, args):
            start = datetime.fromisoformat(args["start_time"])
            end = datetime.fromisoformat(args["end_time"])
            calls.append((start, end))
            truncated = end - start > timedelta(hours=12)
            return SimpleNamespace(error=False, data={
                "initial_state": {"state": "on"},
                "changes": [{"state": "off", "at": "latest"}], "truncated": truncated,
            })
        with patch.object(history.dt_util, "utcnow", return_value=now), patch.object(history, "async_call_local_tool", call):
            found, incomplete = await history._find_change(None, None, "switch.test", "state", "off", {"on", "off"})
        self.assertFalse(incomplete)
        self.assertEqual(found["at"], "latest")
        self.assertEqual(calls[1][1], now)

    async def test_connectivity_events_ignore_unknown(self):
        now = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
        async def call(*args):
            return SimpleNamespace(error=False, data={
                "initial_state": {"state": "on"},
                "changes": [
                    {"state": "unavailable", "at": "lost"},
                    {"state": "unknown", "at": "unknown"},
                    {"state": "off", "at": "not_recovery"},
                    {"state": "unavailable", "at": "lost_again"},
                    {"state": "on", "at": "restored"},
                ], "truncated": False,
            })
        with patch.object(history.dt_util, "utcnow", return_value=now), patch.object(history, "async_call_local_tool", call):
            disconnect, _ = await history._find_change(None, None, "sensor.test", "disconnect", None, set())
            reconnect, _ = await history._find_change(None, None, "sensor.test", "reconnect", None, set())
        self.assertEqual(disconnect["at"], "lost_again")
        self.assertEqual(reconnect["at"], "restored")
