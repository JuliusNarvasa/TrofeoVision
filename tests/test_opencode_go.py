"""Unit tests for the OpenCode Go usage-limits client and tile parser."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from trofeo_vision.config import OpenCodeGoConfig  # noqa: E402
from trofeo_vision.opencode_go import (  # noqa: E402
    OpenCodeGoClient,
    _parse_reset_at,
    format_resets_in,
)
from trofeo_vision.renderer import Renderer  # noqa: E402
from trofeo_vision.history import HistoryBuffer  # noqa: E402
from trofeo_vision.sensors_types import (  # noqa: E402
    GoUsageMeter,
    GoUsageStats,
    SensorSnapshot,
)


SAMPLE = {
    "usage": {
        "rolling": {"status": "ok", "percent": 0,
                    "resetsAt": "2026-12-27T22:33:46.000Z"},
        "weekly": {"status": "rate-limited", "percent": 63.5,
                   "resetsAt": "2026-12-28T00:00:00.000Z"},
        "monthly": {"status": "ok", "percent": 12,
                    "resetsAt": "2027-01-27T16:52:44.000Z"},
    }
}


class _Resp:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class TestResetParsing(unittest.TestCase):
    def test_iso_z_string(self):
        self.assertEqual(_parse_reset_at("2026-12-27T22:33:46.000Z"),
                         1798410826.0)

    def test_numeric_seconds_and_milliseconds(self):
        self.assertEqual(_parse_reset_at(1798410826), 1798410826.0)
        self.assertEqual(_parse_reset_at(1798410826000), 1798410826.0)

    def test_bad_or_missing(self):
        self.assertEqual(_parse_reset_at(None), 0.0)
        self.assertEqual(_parse_reset_at("nonsense"), 0.0)
        self.assertEqual(_parse_reset_at(""), 0.0)


class TestFormatResetsIn(unittest.TestCase):
    NOW = 1798393402.0

    def test_hours_minutes(self):
        self.assertEqual(format_resets_in(self.NOW + 4 * 3600 + 59 * 60,
                                          now=self.NOW), "Resets in 4h 59m")

    def test_days_hours(self):
        self.assertEqual(format_resets_in(self.NOW + 30 * 86400 + 23 * 3600,
                                          now=self.NOW), "Resets in 30d 23h")

    def test_minutes_only(self):
        self.assertEqual(format_resets_in(self.NOW + 43 * 60, now=self.NOW),
                         "Resets in 43m")

    def test_under_a_minute(self):
        self.assertEqual(format_resets_in(self.NOW + 20, now=self.NOW),
                         "Resets in <1m")

    def test_past_is_resets_soon(self):
        self.assertEqual(format_resets_in(self.NOW - 5, now=self.NOW),
                         "Resets soon")

    def test_unknown(self):
        self.assertEqual(format_resets_in(0, now=self.NOW), "Resets unknown")


class TestClient(unittest.TestCase):
    def test_disabled_returns_placeholder_without_calling_api(self):
        client = OpenCodeGoClient(OpenCodeGoConfig(enabled=False))
        with mock.patch("trofeo_vision.opencode_go.requests.get") as get:
            stats = client.get()
        get.assert_not_called()
        self.assertFalse(stats.available)
        self.assertIn("disabled", stats.error)

    def test_missing_key_returns_placeholder(self):
        client = OpenCodeGoClient(OpenCodeGoConfig(enabled=True, api_key=" "))
        with mock.patch("trofeo_vision.opencode_go.requests.get") as get:
            stats = client.get()
        get.assert_not_called()
        self.assertFalse(stats.available)
        self.assertIn("api_key", stats.error)

    def test_parses_usage_response(self):
        cfg = OpenCodeGoConfig(enabled=True, api_key="oc_sk_test")
        client = OpenCodeGoClient(cfg)
        with mock.patch("trofeo_vision.opencode_go.requests.get",
                        return_value=_Resp(200, SAMPLE)) as get:
            stats = client.get()
        get.assert_called_once()
        args, kwargs = get.call_args
        self.assertEqual(args[0], OpenCodeGoClient.ENDPOINT)
        self.assertEqual(kwargs["headers"]["Authorization"],
                         "Bearer oc_sk_test")
        self.assertTrue(stats.available)
        self.assertEqual(stats.rolling.percent, 0.0)
        self.assertFalse(stats.rolling.limited)
        self.assertEqual(stats.rolling.resets_at, 1798410826.0)
        self.assertEqual(stats.weekly.percent, 63.5)
        self.assertTrue(stats.weekly.limited)
        self.assertEqual(stats.monthly.percent, 12.0)
        self.assertGreater(stats.last_fetch, 0.0)

    def test_http_error_surfaces_message(self):
        cfg = OpenCodeGoConfig(enabled=True, api_key="oc_sk_test")
        client = OpenCodeGoClient(cfg)
        resp = _Resp(401, {"error": {"message": "This API key has expired.",
                                     "code": "api_key_expired"}})
        with mock.patch("trofeo_vision.opencode_go.requests.get",
                        return_value=resp):
            stats = client.get()
        self.assertFalse(stats.available)
        self.assertIn("HTTP 401", stats.error)
        self.assertIn("expired", stats.error)

    def test_cached_result_is_reused_within_refresh(self):
        cfg = OpenCodeGoConfig(enabled=True, api_key="oc_sk_test",
                               refresh_seconds=60)
        client = OpenCodeGoClient(cfg)
        with mock.patch("trofeo_vision.opencode_go.requests.get",
                        return_value=_Resp(200, SAMPLE)) as get:
            a = client.get()
            b = client.get()
        self.assertEqual(get.call_count, 1)
        self.assertIs(a, b)

    def test_failure_keeps_last_good_cache(self):
        cfg = OpenCodeGoConfig(enabled=True, api_key="oc_sk_test",
                               refresh_seconds=0)
        client = OpenCodeGoClient(cfg)
        with mock.patch("trofeo_vision.opencode_go.requests.get",
                        side_effect=[_Resp(200, SAMPLE),
                                     _Resp(500, {"error": {"message": "boom"}})]):
            first = client.get()
            second = client.get()
        self.assertTrue(first.available)
        self.assertIs(second, first)


class TestTileRender(unittest.TestCase):
    def test_renders_all_states_without_crashing(self):
        states = [
            GoUsageStats(available=False, error="OpenCode Go usage disabled"),
            GoUsageStats(available=False, error="set [opencode_go] api_key"),
            GoUsageStats(available=False, error="HTTP 503: down"),
            GoUsageStats(
                available=True,
                rolling=GoUsageMeter(42, 1798410826.0),
                weekly=GoUsageMeter(86, 1798440000.0),
                monthly=GoUsageMeter(100, 1799000000.0, "rate-limited", True),
                last_fetch=1798393402.0,
            ),
        ]
        for stats in states:
            r = Renderer()
            img = r.render(SensorSnapshot(timestamp=1798393402.0,
                                          opencode_go=stats),
                           history=HistoryBuffer(),
                           top_tile_mode="opencode_go")
            self.assertEqual(img.size, (462, 1920))


if __name__ == "__main__":
    unittest.main()
