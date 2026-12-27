"""OpenCode Go usage-limits client for the ``opencode_go`` top tile.

Calls the same endpoint the OpenCode client itself uses:

    GET https://opencode.ai/zen/go/v1/usage
    Authorization: Bearer <API key from OpenCode Console → API keys>

Response shape::

    {"usage": {
        "rolling": {"status": "ok", "percent": 0, "resetsAt": "2026-12-27T22:33:46.000Z"},
        "weekly":  {"status": "ok", "percent": 0, "resetsAt": "..."},
        "monthly": {"status": "ok", "percent": 0, "resetsAt": "..."}
    }}

``rolling`` is the 5-hour window. ``status`` is ``"ok"`` or
``"rate-limited"``. Results are cached for ``[opencode_go].refresh_seconds``
(default 60 s) and failures get a short negative cache (mirroring
``AirQualityClient`` / ``WeatherClient``) so a down API can never stall the
frame loop for long.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Optional

import requests

from .config import OpenCodeGoConfig
from .sensors_types import GoUsageMeter, GoUsageStats


log = logging.getLogger(__name__)


def _parse_reset_at(value) -> float:
    """Parse the API's ``resetsAt`` (ISO-8601 string or epoch) to seconds."""
    if value is None:
        return 0.0
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        v = float(value)
        # Be tolerant of millisecond epochs (OpenCode's own JS client gets
        # a JS Date, but a numeric payload would be ms if present).
        if v > 1e12:
            v /= 1000.0
        return v
    if isinstance(value, str) and value.strip():
        s = value.strip()
        if s.endswith("Z") or s.endswith("z"):
            s = s[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(s)
        except ValueError:
            return 0.0
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    return 0.0


def format_resets_in(resets_at: float, now: Optional[float] = None) -> str:
    """Human countdown for a reset timestamp, e.g. ``"Resets in 4h 59m"``."""
    if not resets_at:
        return "Resets unknown"
    remaining = float(resets_at) - (time.time() if now is None else now)
    if remaining <= 0:
        return "Resets soon"
    total_min = int(remaining // 60)
    if total_min < 1:
        return "Resets in <1m"
    days, rem = divmod(total_min, 1440)
    hours, mins = divmod(rem, 60)
    if days > 0:
        return f"Resets in {days}d {hours}h"
    if hours > 0:
        return f"Resets in {hours}h {mins}m"
    return f"Resets in {mins}m"


class OpenCodeGoClient:
    """Cached fetch of OpenCode Go usage limits. ``get()`` never raises."""

    ENDPOINT = "https://opencode.ai/zen/go/v1/usage"
    REQUEST_TIMEOUT_S = 5.0
    FAILURE_BACKOFF_S = 60.0

    def __init__(self, cfg: OpenCodeGoConfig):
        self.cfg = cfg
        self._cached: Optional[GoUsageStats] = None
        self._last_fetch = 0.0
        self._last_failure = 0.0
        self._last_error = ""

    def get(self) -> GoUsageStats:
        """Latest usage limits, refreshing when stale. Never raises."""
        try:
            if not self.cfg.enabled:
                return GoUsageStats(available=False,
                                    error="OpenCode Go usage disabled")
            if not (self.cfg.api_key or "").strip():
                return GoUsageStats(available=False,
                                    error="set [opencode_go] api_key")
            now = time.time()
            if self._cached and (now - self._last_fetch) < self.cfg.refresh_seconds:
                return self._cached
            if (self._last_failure
                    and (now - self._last_failure) < self.FAILURE_BACKOFF_S):
                if self._cached:
                    return self._cached
                return GoUsageStats(available=False,
                                    error=self._last_error or "backing off")
            return self._fetch()
        except Exception as e:  # noqa: BLE001 — get() must never raise
            log.warning("OpenCode Go usage get() unexpected error: %s", e)
            if self._cached:
                return self._cached
            return GoUsageStats(available=False, error=f"unexpected: {e}")

    def _fetch(self) -> GoUsageStats:
        key = self.cfg.api_key.strip()
        headers = {
            "Authorization": f"Bearer {key}",
            "Accept": "application/json",
        }
        try:
            r = requests.get(self.ENDPOINT, headers=headers,
                             timeout=self.REQUEST_TIMEOUT_S)
        except requests.RequestException as e:
            log.warning("OpenCode Go usage fetch failed: %s", e)
            return self._fail(f"network error: {e}")
        except Exception as e:  # noqa: BLE001 — never let _fetch raise
            log.warning("OpenCode Go usage fetch unexpected error: %s", e)
            return self._fail(f"unexpected: {e}")

        if r.status_code != 200:
            detail = ""
            try:
                payload = r.json()
                err = payload.get("error") if isinstance(payload, dict) else None
                if isinstance(err, dict):
                    detail = str(err.get("message") or err.get("code") or "")
                elif err:
                    detail = str(err)
            except Exception:  # noqa: BLE001 — non-JSON error body
                pass
            if not detail:
                try:
                    detail = (r.text or "").strip()[:120]
                except Exception:  # noqa: BLE001
                    detail = "<unreadable body>"
            return self._fail(f"HTTP {r.status_code}: {detail}"[:160])

        try:
            usage = r.json().get("usage")
        except Exception as e:  # noqa: BLE001 — malformed JSON
            return self._fail(f"parse error: {e}")

        try:
            self._cached = self._parse(usage)
        except Exception as e:  # noqa: BLE001
            return self._fail(f"parse error: {e}")

        self._last_fetch = time.time()
        self._last_failure = 0.0
        return self._cached

    def _parse(self, usage) -> GoUsageStats:
        """Build ``GoUsageStats`` from the ``usage`` object of the response."""
        if not isinstance(usage, dict):
            raise ValueError("missing 'usage' object")

        def meter(raw) -> GoUsageMeter:
            raw = raw if isinstance(raw, dict) else {}
            try:
                pct = float(raw.get("percent") or 0.0)
            except (TypeError, ValueError):
                pct = 0.0
            pct = max(0.0, min(100.0, pct))
            status = str(raw.get("status") or "ok")
            return GoUsageMeter(
                percent=pct,
                resets_at=_parse_reset_at(raw.get("resetsAt")),
                status=status,
                limited=status.lower() == "rate-limited",
            )

        return GoUsageStats(
            available=True,
            rolling=meter(usage.get("rolling")),
            weekly=meter(usage.get("weekly")),
            monthly=meter(usage.get("monthly")),
            error="",
            last_fetch=time.time(),
        )

    def _fail(self, msg: str) -> GoUsageStats:
        log.warning("OpenCode Go usage: %s", msg)
        self._last_failure = time.time()
        self._last_error = msg
        if self._cached:
            return self._cached
        return GoUsageStats(available=False, error=msg)
