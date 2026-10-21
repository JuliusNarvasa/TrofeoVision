"""Ping / curl reachability client for the "pings" top tile.

``PingsClient`` owns a background daemon thread that checks each configured
target on its own cadence (default 30 s, overridable per target) and keeps the
latest results in memory. ``get()`` is non-blocking and never raises — it just
hands back the most recent snapshot (``available=False`` until the first check
lands), mirroring ``WeatherClient.get()`` / ``AirQualityClient.get()``.

Two target kinds (see ``PingsConfig`` in ``config.py``):

* ``ping`` — ICMP reachability via the OS ``ping`` binary
  (``ping -n 1 -w <ms> <host>`` on Windows, ``ping -c 1 -W <s> <host>``
  elsewhere). Up = exit code 0; latency parsed from the ``time=<N>ms`` token.
* ``curl`` — HTTP(S) request via ``requests`` with optional headers, method
  and timeout. Up = 2xx (default) or an exact ``expected_status``.

Scheduling is deliberately simple: the loop wakes every 0.5 s, collects the
targets whose ``last_check + refresh_seconds`` has elapsed, and runs those in
a short-lived ``ThreadPoolExecutor`` (max 8 workers) so a hung target can't
delay the others. Checks inside the pool are bounded by ``subprocess`` /
``requests`` timeouts, never by the scheduler.

Robustness rules (same spirit as ``weather.py`` / ``air_quality.py``):

* A failing target simply reports ``ok=False`` on its normal cadence — no
  exponential backoff, because a down host is the *information* the tile
  exists to show.
* A client-level failure (bad config, unparsable target) is logged and the
  target is skipped rather than crashing the loop.
* Results are published after every completed check, so the tile fills in
  incrementally during the first pass.
* An empty target list is a valid state: ``available=True`` with no targets
  so the renderer can show its "no targets configured" empty state instead
  of a loading spinner forever.
"""

from __future__ import annotations

import concurrent.futures
import logging
import re
import subprocess
import sys
import threading
import time
from typing import Any, Optional

import requests

from .config import PingsConfig
from .sensors_types import PingResult, PingsStats


log = logging.getLogger(__name__)

_IS_WINDOWS = sys.platform.startswith("win")

# How often the scheduler wakes to look for due targets. Small enough that a
# 30 s cadence lands within half a second, large enough to stay idle.
_TICK_S = 0.5

# Never run more than this many checks at once — the tile only shows 6
# targets anyway, and ICMP/HTTP fan-out beyond 8 buys nothing.
_MAX_WORKERS = 8

# Floor for per-target cadence so a hand-edited config can't hammer a host
# (or spawn a ping process) every second.
_MIN_REFRESH_S = 5

# RTT token in ping output. Primary pattern covers English Windows
# ("time=12ms", "time<1ms") and Unix ("time=12.3 ms"). Locale-specific
# Windows builds translate the "time" word, so _RTT_ANY_RE is a
# language-agnostic fallback that grabs any "<N> ms" token — we then take
# the smallest value, which is the RTT on every ping implementation.
_RTT_RE = re.compile(r"time[=<]\s*(\d+(?:[.,]\d+)?)\s*ms", re.IGNORECASE)
_RTT_ANY_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*ms", re.IGNORECASE)

# Target types the client knows how to check.
_KINDS = ("ping", "curl")


# ─────────────────────────────────────────────────────────────────────────────
# Per-target checks
# ─────────────────────────────────────────────────────────────────────────────
def _parse_rtt_ms(stdout: str) -> float:
    """Extract the round-trip time in milliseconds from ``ping`` output.

    Returns ``0.0`` when nothing parseable is found (some Windows locales
    translate the "time=" prefix, some ping builds omit the RTT entirely on
    fast LAN replies like ``time<1ms`` — the latter still parses as 1 ms
    through the ``[=<]`` class).
    """
    if not stdout:
        return 0.0
    m = _RTT_RE.search(stdout)
    if m is None:
        matches = _RTT_ANY_RE.findall(stdout)
        if not matches:
            return 0.0
        try:
            values = [float(v.replace(",", ".")) for v in matches]
        except ValueError:
            return 0.0
        # Minimum is the RTT; the other "ms" numbers are lose/approximate
        # round-trip summary lines.
        return min(values) if values else 0.0
    try:
        return float(m.group(1).replace(",", "."))
    except ValueError:
        return 0.0


def _check_ping(target: dict) -> PingResult:
    """Run a single ICMP ping via the OS binary. Never raises."""
    host = str(target.get("host") or "")
    name = str(target.get("name") or host)
    timeout_s = float(target.get("timeout_s") or 3.0)
    checked_at = time.time()

    if not host:
        return PingResult(name=name, kind="ping", target=host, ok=False,
                          error="no host configured", checked_at=checked_at)

    if _IS_WINDOWS:
        cmd = ["ping", "-n", "1", "-w", str(int(timeout_s * 1000)), host]
    else:
        cmd = ["ping", "-c", "1", "-W", str(max(1, int(timeout_s))), host]

    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        # A mangled locale/latin-1 byte in ping's output must not turn a
        # reachable host into an exception.
        "errors": "replace",
        "timeout": timeout_s + 1.0,
    }
    if _IS_WINDOWS:
        # pythonw.exe has no console; without this flag every check would
        # flash a console window on screen.
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    try:
        proc = subprocess.run(cmd, **kwargs)  # noqa: S603 — fixed argv, no shell
    except subprocess.TimeoutExpired:
        return PingResult(name=name, kind="ping", target=host, ok=False,
                          error=f"timeout after {timeout_s:.1f}s",
                          checked_at=time.time())
    except FileNotFoundError:
        return PingResult(name=name, kind="ping", target=host, ok=False,
                          error="ping binary not found", checked_at=time.time())
    except Exception as e:  # noqa: BLE001 — checks must never raise
        return PingResult(name=name, kind="ping", target=host, ok=False,
                          error=str(e) or e.__class__.__name__,
                          checked_at=time.time())

    ok = proc.returncode == 0
    latency = _parse_rtt_ms(proc.stdout or "")
    error = "" if ok else (proc.stderr or proc.stdout or "").strip()[:120]
    if not ok and not error:
        error = f"ping exit {proc.returncode}"
    return PingResult(name=name, kind="ping", target=host, ok=ok,
                      latency_ms=latency if ok else 0.0, error=error,
                      checked_at=time.time())


def _check_curl(target: dict) -> PingResult:
    """Run a single HTTP(S) request. Never raises."""
    url = str(target.get("url") or "")
    name = str(target.get("name") or url)
    headers = target.get("headers") or {}
    if not isinstance(headers, dict):
        headers = {}
    method = str(target.get("method") or "GET").upper()
    timeout_s = float(target.get("timeout_s") or 5.0)
    try:
        expected = int(target.get("expected_status") or 0)
    except (TypeError, ValueError):
        expected = 0

    if not url:
        return PingResult(name=name, kind="curl", target=url, ok=False,
                          error="no url configured", checked_at=time.time())

    try:
        resp = requests.request(method, url, headers=headers,
                                timeout=timeout_s, allow_redirects=True)
    except requests.RequestException as e:
        return PingResult(name=name, kind="curl", target=url, ok=False,
                          error=f"{e.__class__.__name__}: {e}"[:160],
                          checked_at=time.time())
    except Exception as e:  # noqa: BLE001 — checks must never raise
        return PingResult(name=name, kind="curl", target=url, ok=False,
                          error=str(e) or e.__class__.__name__,
                          checked_at=time.time())

    status = int(getattr(resp, "status_code", 0) or 0)
    if expected:
        ok = status == expected
    else:
        ok = 200 <= status < 300
    latency = float(getattr(resp, "elapsed", None).total_seconds() * 1000.0) \
        if getattr(resp, "elapsed", None) is not None else 0.0
    return PingResult(name=name, kind="curl", target=url, ok=ok,
                      latency_ms=latency if ok else 0.0,
                      status_code=status,
                      error="" if ok else f"HTTP {status}",
                      checked_at=time.time())


def _check_target(target: dict) -> PingResult:
    """Dispatch on ``target["type"]``. Never raises."""
    if target.get("type") == "curl":
        return _check_curl(target)
    return _check_ping(target)


# ─────────────────────────────────────────────────────────────────────────────
# Client
# ─────────────────────────────────────────────────────────────────────────────
def _normalize_targets(raw: Any, default_refresh: int) -> list[tuple[str, dict]]:
    """Validate + normalize the config's raw target dicts.

    Returns ``[(key, target_dict), ...]``. Bad entries are logged and
    dropped — a hand-edited config with one broken block must not stop the
    other targets from being checked. Keys are index-based so duplicate
    names can't collide in the result map.
    """
    out: list[tuple[str, dict]] = []
    if not isinstance(raw, (list, tuple)):
        return out
    for i, entry in enumerate(raw):
        if not isinstance(entry, dict):
            log.warning("Pings: skipping target #%d — not a table", i)
            continue
        kind = str(entry.get("type") or "ping").strip().lower()
        if kind not in _KINDS:
            log.warning("Pings: skipping target #%d — unknown type %r", i, kind)
            continue
        if kind == "ping":
            endpoint = str(entry.get("host") or "").strip()
            field_name = "host"
        else:
            endpoint = str(entry.get("url") or "").strip()
            field_name = "url"
        if not endpoint:
            log.warning("Pings: skipping target #%d — no %s", i, field_name)
            continue

        name = str(entry.get("name") or "").strip() or endpoint

        headers: dict[str, str] = {}
        raw_headers = entry.get("headers") or {}
        if isinstance(raw_headers, dict):
            headers = {str(k): str(v) for k, v in raw_headers.items()
                       if str(k).strip()}

        try:
            timeout_s = float(entry.get("timeout_s") or 3.0)
        except (TypeError, ValueError):
            timeout_s = 3.0
        timeout_s = min(max(timeout_s, 0.5), 60.0)

        try:
            refresh = int(entry.get("refresh_seconds") or 0)
        except (TypeError, ValueError):
            refresh = 0
        if refresh <= 0:
            refresh = int(default_refresh or 30)
        refresh = max(_MIN_REFRESH_S, refresh)

        try:
            expected = int(entry.get("expected_status") or 0)
        except (TypeError, ValueError):
            expected = 0

        target = {
            "name": name,
            "type": kind,
            "host": endpoint if kind == "ping" else "",
            "url": endpoint if kind == "curl" else "",
            "headers": headers,
            "timeout_s": timeout_s,
            "refresh_seconds": refresh,
            "method": str(entry.get("method") or "GET").upper(),
            "expected_status": max(0, expected),
        }
        out.append((f"{i}:{name}", target))
    return out


class PingsClient:
    """Background ping/curl checker with a non-blocking ``get()``.

    Construction kicks off the daemon refresh thread (unless disabled), so
    the first ``get()`` returns immediately with a placeholder and later
    calls return progressively-filled snapshots. Call ``stop()`` (or
    ``close()``) when discarding the client — the tray rebuilds clients on
    settings save, so a leaked thread per save would otherwise accumulate.

    The config is frozen and the client owns a normalized copy of its
    targets; changing targets means building a new client (which is exactly
    what ``TrayApp._apply_settings`` does).
    """

    def __init__(self, cfg: PingsConfig):
        self.cfg = cfg
        self._lock = threading.Lock()
        self._cache = PingsStats(
            available=False,
            targets=[],
            error="" if cfg.enabled else "pings disabled",
            last_check=0.0,
        )
        self._stop_evt = threading.Event()
        self._wake_evt = threading.Event()
        self._last_check: dict[str, float] = {}
        self._results: dict[str, PingResult] = {}
        self._thread: Optional[threading.Thread] = None

        if not cfg.enabled:
            # Disabled: no thread, and `get()` already returns the placeholder.
            self._targets: list[tuple[str, dict]] = []
            return

        self._targets = _normalize_targets(cfg.targets, cfg.refresh_seconds)
        if not self._targets:
            # Empty target list is a settled state, not a pending one — the
            # tile shows its "no targets configured" empty state.
            with self._lock:
                self._cache = PingsStats(available=True, targets=[], error="",
                                         last_check=time.time())

        self._thread = threading.Thread(
            target=self._run_loop, name="pings-refresh", daemon=True)
        self._thread.start()

    # ── public API ───────────────────────────────────────────────────────────
    def get(self) -> PingsStats:
        """Latest snapshot. Non-blocking, never raises."""
        try:
            with self._lock:
                return PingsStats(
                    available=self._cache.available,
                    targets=list(self._cache.targets),
                    error=self._cache.error,
                    last_check=self._cache.last_check,
                )
        except Exception as e:  # noqa: BLE001 — get() must never raise
            log.warning("Pings get() unexpected error: %s", e)
            return PingsStats(available=False, targets=[], error=f"unexpected: {e}")

    def refresh_now(self) -> None:
        """Force every target to be re-checked on the next scheduler tick."""
        try:
            with self._lock:
                self._last_check.clear()
            self._wake_evt.set()
        except Exception as e:  # noqa: BLE001 — best-effort nudge
            log.warning("Pings refresh_now() failed: %s", e)

    def stop(self) -> None:
        """Signal the refresh thread to exit and wait briefly for it."""
        self._stop_evt.set()
        self._wake_evt.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=3.0)
            if thread.is_alive():
                log.warning("Pings refresh thread did not stop within 3s")

    # Alias so the client can be used as a context manager or closed like a
    # file handle without surprising callers.
    close = stop

    def __enter__(self) -> "PingsClient":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.stop()

    # ── scheduler ────────────────────────────────────────────────────────────
    def _run_loop(self) -> None:
        while not self._stop_evt.is_set():
            try:
                self._tick()
            except Exception as e:  # noqa: BLE001 — loop must survive anything
                log.warning("Pings refresh tick failed: %s", e)
            # Wakes early on stop()/refresh_now(); otherwise paces the loop.
            self._wake_evt.wait(_TICK_S)
            self._wake_evt.clear()

    def _tick(self) -> None:
        """Run every target that is due, in parallel. Never raises."""
        now = time.time()
        with self._lock:
            last_seen = dict(self._last_check)
        due = [
            (key, target)
            for key, target in self._targets
            if now >= last_seen.get(key, 0.0) + float(target["refresh_seconds"])
        ]
        if not due:
            return

        workers = max(1, min(_MAX_WORKERS, len(due)))
        try:
            with concurrent.futures.ThreadPoolExecutor(
                    max_workers=workers, thread_name_prefix="pings") as pool:
                futures = {pool.submit(_check_target, target): key
                           for key, target in due}
                for future in concurrent.futures.as_completed(futures):
                    key = futures[future]
                    try:
                        result = future.result()
                    except Exception as e:  # noqa: BLE001 — one check, not all
                        name = key.split(":", 1)[-1]
                        result = PingResult(name=name, ok=False,
                                            error=str(e) or e.__class__.__name__,
                                            checked_at=time.time())
                    self._record(key, result)
        except Exception as e:  # noqa: BLE001 — executor setup failure
            log.warning("Pings: check batch failed: %s", e)

    def _record(self, key: str, result: PingResult) -> None:
        """Store one result and republish the snapshot."""
        with self._lock:
            self._results[key] = result
            self._last_check[key] = time.time()
        if not result.ok:
            log.debug("Pings: %s down (%s)", result.name, result.error)
        self._publish()

    def _publish(self) -> None:
        """Rebuild ``PingsStats`` from the result map, in configured order."""
        with self._lock:
            results = [
                self._results[key]
                for key, _target in self._targets
                if key in self._results
            ]
            last_check = max((r.checked_at for r in results), default=0.0)
            self._cache = PingsStats(
                # At least one check completed — even if every target is down,
                # the snapshot is real data, not a loading placeholder.
                available=bool(results),
                targets=results,
                error="",
                last_check=last_check,
            )
