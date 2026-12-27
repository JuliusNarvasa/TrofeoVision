"""Out-of-process crash supervisor for the Trofeo Vision dashboard.

Why this exists
---------------
When the AMD display driver resets (the TDR crashes documented in the
root ``AGENTS.md``), ``dwm.exe`` dies and Windows restarts it. Any
process that has the **.NET runtime loaded** dies with it — an access
violation inside ``coreclr.dll`` (exception ``0xc0000005``) takes the
whole process down instantly.

The dashboard loads .NET through pythonnet, because
LibreHardwareMonitor is a .NET library and the sensor reader talks to
it in-process. So the dashboard is one of the casualties of every GPU
driver reset. Verified on this machine (Application log, EventID 1000):

    2026-11-16 17:39:22  dwm.exe            crash
    2026-11-16 17:39:24  pythonw.exe        coreclr.dll / c0000005
    2026-11-14 16:46:19  dwm.exe            crash
    2026-11-14 16:46:19  pythonw.exe        coreclr.dll / c0000005
    2026-10-21 02:30:59  dwm.exe            crash
    2026-10-21 02:31:01  pythonw.exe        coreclr.dll / c0000005

The same reset also killed FanControl and Lossless Scaling on 11/16 —
any .NET process in the box goes down with it.

A native access violation cannot be caught from Python: no
``try/except``, no ``sys.excepthook``, no signal handler. The only way
to recover is to **watch the process from outside** and start a fresh
one.

Design
------
* This module is **stdlib only on purpose**. It must never import
  pythonnet / LibreHardwareMonitor, so that ``coreclr.dll`` is not even
  loaded in the supervisor — the supervisor cannot die from the same
  fault it is there to recover from.
* The supervisor owns the dashboard process as a **child**. When the
  child dies abnormally, the supervisor reads the Windows Application
  event log, works out *why* it died (faulting module, exception code,
  and whether a ``dwm.exe`` crash correlates), writes that to
  ``logs/supervisor.log`` + ``logs/last_crash.txt``, and relaunches.
* Exit code contract with the child:
    ``0``  → intentional stop (tray "Quit", or tray "Restart" which
             relaunches a fresh instance through the scheduled task)
             → the supervisor exits too.
    other → abnormal death (native crash, external kill, OOM kill)
             → the supervisor recovers.
* A circuit breaker stops a crash loop from hot-looping: at most
  ``MAX_RESTARTS_PER_HOUR`` recoveries per rolling hour. A child that
  stayed up for ``STABLE_UPTIME_RESET_S`` is considered healthy and
  clears the counter.

Usage::

    python scripts/run_supervisor.py            # launched by start.bat
    python scripts/run_supervisor.py --verbose  # same, with a console
"""

from __future__ import annotations

import logging
import logging.handlers
import os
import subprocess
import sys
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional


REPO_ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = REPO_ROOT / "logs"
SUPERVISOR_LOG = LOG_DIR / "supervisor.log"
LAST_CRASH_FILE = LOG_DIR / "last_crash.txt"
RUN_TRAY = REPO_ROOT / "scripts" / "run_tray.py"
# Heartbeat file written by the dashboard's render loop (see
# ``tray.py`` → ``_touch_heartbeat``). A stale mtime means the render
# thread is wedged — the process is alive but the LCD has gone blank.
HEARTBEAT_FILE = LOG_DIR / "heartbeat.txt"


# ── Tunables ───────────────────────────────────────────────────────────────
CHILD_RESTART_DELAY_S = 5.0     # pause before relaunching after a crash
STABLE_UPTIME_RESET_S = 600.0   # child uptime that counts as "healthy"
MAX_RESTARTS_PER_HOUR = 5       # circuit breaker — recoveries per hour
EVENTLOG_LOOKBACK_MS = 15 * 60 * 1000   # how far back to search the log
EVENTLOG_LAG_WAIT_S = 6.0        # WER writes the crash entry a few s late
DWM_CORRELATION_WINDOW_S = 90.0 # how close a dwm crash must be to count
SPAWN_RETRY_DELAY_S = 5.0       # delay between spawn attempts
HEARTBEAT_CHECK_INTERVAL_S = 20.0  # how often the supervisor checks it
HEARTBEAT_STALE_S = 120.0       # no heartbeat for this long = wedged
HEARTBEAT_GRACE_S = 180.0       # pause checks after a resume
STARTUP_GRACE_S = 120.0         # give the child time to boot first

# Child exit code that means "intentional stop".
EXIT_CLEAN = 0

# Windows exit codes we can put a name on.
EXCEPTION_NAMES = {
    0xC0000005: "access violation (0xc0000005)",
    0xC0000409: "stack buffer overrun / fast-fail (0xc0000409)",
    0xC0000374: "heap corruption (0xc0000374)",
    0xC000001D: "illegal instruction (0xc000001d)",
    0xC000008C: "array bounds exceeded (0xc000008c)",
    0xE0434352: "unhandled .NET exception (0xe0434352)",
    0x80000003: "breakpoint / debug trap (0x80000003)",
}


log = logging.getLogger("trofeo_vision.supervisor")


# ── Logging ───────────────────────────────────────────────────────────────
def setup_logging(verbose: bool = False) -> None:
    """Log to ``logs/supervisor.log``.

    Deliberately a **separate file** from ``logs/trofeo_vision.log``:
    the dashboard child process rotates its own log with a
    ``RotatingFileHandler``, and two processes rotating the same file
    races (the loser truncates the file the winner just wrote).
    """
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    for h in list(root.handlers):
        root.removeHandler(h)
    handler = logging.handlers.RotatingFileHandler(
        SUPERVISOR_LOG, maxBytes=1_000_000, backupCount=3, encoding="utf-8",
    )
    handler.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    ))
    root.addHandler(handler)
    # Under python.exe (debug) also mirror to the console; under
    # pythonw.exe sys.stderr is None and this is skipped.
    if getattr(sys, "stderr", None) is not None:
        stream = logging.StreamHandler(sys.stderr)
        stream.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s"))
        root.addHandler(stream)


# ── Event-log parsing ─────────────────────────────────────────────────────
@dataclass
class CrashEvent:
    """One ``Application Error`` (EventID 1000) record."""
    app_name: str
    module_name: str
    exception_code: str
    process_id: str          # hex string as Windows logged it, e.g. "0x3D44"
    time_utc: datetime
    app_path: str = ""

    @property
    def pid(self) -> Optional[int]:
        try:
            return int(self.process_id, 16)
        except (TypeError, ValueError):
            return None

    @property
    def exception_label(self) -> str:
        try:
            code = int(self.exception_code, 16)
        except (TypeError, ValueError):
            return self.exception_code
        return EXCEPTION_NAMES.get(code, f"exception 0x{code:08x}")


def query_crash_events(lookback_ms: int = EVENTLOG_LOOKBACK_MS,
                       limit: int = 60) -> list[CrashEvent]:
    """Return recent ``Application Error`` (EventID 1000) records.

    Uses ``wevtutil`` because it needs no extra dependency (no
    pywin32) and works the same way for an elevated or non-elevated
    process. Failures are non-fatal — an empty list just means "no
    reason found".
    """
    xpath = (f"*[System[EventID=1000 and "
             f"TimeCreated[timediff(@SystemTime) <= {int(lookback_ms)}]]]")
    cmd = ["wevtutil", "qe", "Application", f"/q:{xpath}",
           f"/c:{int(limit)}", "/rd:true", "/f:xml"]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=30)
    except Exception as exc:  # noqa: BLE001 — diagnostics must never crash us
        log.warning("Event-log query failed: %s", exc)
        return []
    if proc.returncode != 0:
        log.warning("wevtutil exited rc=%s: %s", proc.returncode,
                    (proc.stderr or b"").decode("utf-8", "replace")[:200])
        return []
    raw = proc.stdout or b""
    if raw.startswith(b"\xff\xfe"):
        text = raw.decode("utf-16", "replace")
    else:
        text = raw.decode("utf-8", "replace")
    return parse_crash_events(text)


def parse_crash_events(xml_text: str) -> list[CrashEvent]:
    """Parse ``wevtutil /f:xml`` output into :class:`CrashEvent` objects."""
    if not xml_text.strip():
        return []
    try:
        root = ET.fromstring(f"<events>{xml_text}</events>")
    except ET.ParseError as exc:
        log.warning("Could not parse event-log XML: %s", exc)
        return []
    events: list[CrashEvent] = []
    for node in root.iter():
        if not node.tag.endswith("Event"):
            continue
        data: dict[str, str] = {}
        system_time = None
        for child in node.iter():
            tag = child.tag.rsplit("}", 1)[-1]
            if tag == "Data" and child.get("Name"):
                data[child.get("Name")] = (child.text or "").strip()
            elif tag == "TimeCreated":
                system_time = child.get("SystemTime")
        if system_time is None:
            continue
        try:
            when = datetime.fromisoformat(system_time.replace("Z", "+00:00"))
        except ValueError:
            continue
        events.append(CrashEvent(
            app_name=data.get("AppName", ""),
            module_name=data.get("ModuleName", ""),
            exception_code=data.get("ExceptionCode", ""),
            process_id=data.get("ProcessId", ""),
            time_utc=when,
            app_path=data.get("AppPath", ""),
        ))
    return events


def read_heartbeat_state(path: Optional[Path] = None) -> str:
    """Read the state the dashboard wrote into its heartbeat file.

    The file looks like::

        state=running
        updated 2026-11-16 18:18:31

    ``"error"`` means the app stopped pushing *on purpose* and the
    tray is showing the reason — the supervisor leaves it alone.
    Anything else that goes stale is a hang.
    """
    target = path or HEARTBEAT_FILE
    try:
        with open(target, "r", encoding="utf-8", errors="replace") as fh:
            for _ in range(4):
                line = fh.readline()
                if not line:
                    break
                if line.startswith("state="):
                    return line.split("=", 1)[1].strip()
    except OSError:
        pass
    return ""


def dashboard_log_hint(path: Optional[Path] = None) -> str:
    """Look for a fatal-error marker in the dashboard's own log.

    Exit code 1 is ambiguous: it is what both an unhandled Python
    exception and a forced ``taskkill`` produce. The dashboard's
    fatal-error hooks write a marker into ``trofeo_vision.log``, so
    checking for it separates "the app threw" from "something outside
    killed it".
    """
    target = path or (LOG_DIR / "trofeo_vision.log")
    try:
        with open(target, "r", encoding="utf-8", errors="replace") as fh:
            tail = fh.read()[-16_000:]
    except OSError:
        return ""
    for marker in ("Uncaught exception in the main thread",
                   "Uncaught exception in thread",
                   "Render loop crashed",
                   "Traceback (most recent call last)"):
        if marker in tail:
            return marker
    return ""


def describe_crash(events: list[CrashEvent], pid: int,
                   died_utc: datetime,
                   rc: Optional[int] = None,
                   log_path: Optional[Path] = None) -> str:
    """Build a human-readable reason for the child's death.

    Matches the ``Application Error`` record for this exact PID and
    then looks for a ``dwm.exe`` crash in the same window — that
    pairing is what identifies "the GPU driver reset took us down".

    ``log_path`` points at the dashboard's own log (used to tell a
    Python-level exception apart from an external kill); it defaults
    to ``logs/trofeo_vision.log``.
    """
    mine = [
        ev for ev in events
        if ev.pid == pid
        and ev.app_name.lower() in ("pythonw.exe", "python.exe")
    ]
    if not mine:
        # No crash record for our PID. Either the child died from a
        # Python-level exception (exit code 1 — the fatal-error hooks
        # write the traceback to trofeo_vision.log) or something
        # outside the process killed it.
        if rc == 1:
            marker = dashboard_log_hint(log_path)
            if marker:
                return ("child exited with code 1 — a Python-level unhandled "
                        f"exception (dashboard log marker: {marker!r}); "
                        "no native crash record, so this was not a GPU reset")
            return ("child exited with code 1 and the dashboard log has no "
                    "fatal-error marker — the process was killed from "
                    "outside (taskkill, scheduled task, or session logoff); "
                    "no native crash record, so this was not a GPU reset")
        if rc is not None and rc != 0:
            return (f"no Application-log crash entry for this PID and exit "
                    f"code {_format_exit_code(rc)} — the process was "
                    f"terminated from outside (taskkill, scheduled task, "
                    f"or session logoff) rather than crashing on its own")
        return ("no Application-log crash entry for this PID — the process "
                "was terminated externally (taskkill, scheduled task, or "
                "session logoff)")

    ev = min(mine, key=lambda e: abs((e.time_utc - died_utc).total_seconds()))
    parts = [
        f"{ev.app_name} crashed: {ev.exception_label} in "
        f"{ev.module_name or 'unknown module'}"
    ]
    if ev.module_name.lower() == "coreclr.dll":
        parts.append(
            "(the .NET runtime hosting LibreHardwareMonitor — this is "
            "the GPU-driver-reset casualty signature)")
    delta = (died_utc - ev.time_utc).total_seconds()
    parts.append(f"crash event {delta:+.0f} s relative to death")

    # Correlate with a dwm.exe crash — the GPU reset marker.
    for other in events:
        if other.app_name.lower() != "dwm.exe":
            continue
        gap = (died_utc - other.time_utc).total_seconds()
        if abs(gap) <= DWM_CORRELATION_WINDOW_S:
            parts.append(
                f"correlates with a dwm.exe crash {gap:+.0f} s earlier — "
                f"GPU display driver reset (the known AMD TDR fault on "
                f"this machine; every .NET process in the box dies with it)")
            break
    else:
        parts.append("no dwm.exe crash nearby — not a display-driver reset")

    return "; ".join(parts)


class _HeartbeatMonitor(threading.Thread):
    """Detects a *hung* dashboard — process alive, render thread wedged.

    The crash path covers "the process died". This covers the other
    failure mode: the process is fine but the render thread stopped
    making progress (e.g. a LibreHardwareMonitor call that never
    returns after a GPU driver reset), which blanks the LCD with
    nothing visible in the tray.

    Suspend-aware: during sleep the whole process is frozen, so the
    heartbeat inevitably goes stale. The monitor listens for the same
    ``WM_POWERBROADCAST`` events the dashboard uses and pauses its
    checks across a suspend/resume cycle. ``power.py`` is ctypes-only,
    so importing it here does NOT pull in .NET — the supervisor must
    never be able to die from the fault it exists to recover from.
    """

    def __init__(self, proc: subprocess.Popen, spawned_at: float):
        super().__init__(name="HeartbeatMonitor", daemon=True)
        self._proc = proc
        self._spawned_at = spawned_at
        self._stop_evt = threading.Event()
        self._power = None
        self._suspended = False
        self._grace_until = 0.0
        # Set when the monitor killed the child for being wedged.
        self.hung = False
        # One-shot note so we don't repeat the "app is in the error
        # state" warning on every check.
        self._error_state_noted = False

    def stop(self) -> None:
        self._stop_evt.set()

    def run(self) -> None:
        try:
            from .power import PowerMonitor
            self._power = PowerMonitor()
            self._power.start()
        except Exception:  # noqa: BLE001 — suspend-awareness is a bonus
            log.debug("PowerMonitor unavailable in the supervisor — "
                      "hang checks will not be suspend-aware")
        while not self._stop_evt.wait(HEARTBEAT_CHECK_INTERVAL_S):
            try:
                self._check()
            except Exception:  # noqa: BLE001
                log.exception("Heartbeat check failed")

    def _check(self) -> None:
        proc = self._proc
        if proc.poll() is not None:
            return

        # ── Suspend / resume awareness ─────────────────────────────────
        if self._power is not None:
            if self._power.consume_suspend(timeout=0):
                self._suspended = True
                log.info("System suspending — pausing heartbeat checks")
            if self._power.consume_resume(timeout=0):
                self._suspended = False
                self._grace_until = time.monotonic() + HEARTBEAT_GRACE_S
                log.info("System resumed — pausing heartbeat checks for %.0f s",
                         HEARTBEAT_GRACE_S)
        if self._suspended or time.monotonic() < self._grace_until:
            return

        # Give the child time to boot before judging it.
        if time.monotonic() - self._spawned_at < STARTUP_GRACE_S:
            return

        try:
            stat = HEARTBEAT_FILE.stat()
            age = time.time() - stat.st_mtime
            state = read_heartbeat_state(HEARTBEAT_FILE)
        except OSError:
            # No heartbeat file yet — the child may still be starting.
            return

        if age <= HEARTBEAT_STALE_S:
            return

        # The app is alive and *reporting* a problem (e.g. "USB
        # unreachable") — it stopped pushing on purpose and the tray
        # shows the reason. Killing it would destroy that message and
        # restart-looping against a device that isn't there.
        if state == "error":
            if not self._error_state_noted:
                self._error_state_noted = True
                log.warning(
                    "Dashboard heartbeat is %.0f s stale but the app is in "
                    "the 'error' state — it stopped on purpose and the tray "
                    "shows the reason. Leaving it alone; use the tray's "
                    "Restart if the problem is fixed.", age)
            return
        self._error_state_noted = False

        log.error(
            "Dashboard heartbeat is %.0f s stale (%s, state=%s) — the render "
            "thread looks wedged. Terminating the process so the supervisor "
            "can restart it.", age, HEARTBEAT_FILE, state or "unknown",
        )
        self.hung = True
        self._terminate()

    def _terminate(self) -> None:
        try:
            self._proc.terminate()
        except Exception:  # noqa: BLE001
            log.exception("Could not terminate the wedged dashboard")
            return
        try:
            self._proc.wait(timeout=10)
            return
        except subprocess.TimeoutExpired:
            pass
        except Exception:  # noqa: BLE001
            pass
        log.error("Wedged dashboard ignored terminate() — killing it")
        try:
            self._proc.kill()
        except Exception:  # noqa: BLE001
            log.exception("Could not kill the wedged dashboard")


# ── Supervisor ────────────────────────────────────────────────────────────
class Supervisor:
    """Spawns the dashboard as a child process and revives it on crash."""

    def __init__(self, child_args: Optional[list[str]] = None,
                 verbose: bool = False):
        self.child_args = list(child_args or [])
        self.verbose = verbose
        self._restart_times: list[float] = []
        # Per-instance limits (module constants are the defaults) so the
        # policy can be tuned per deployment and overridden in tests.
        self.max_restarts_per_hour = MAX_RESTARTS_PER_HOUR
        self.stable_uptime_reset_s = STABLE_UPTIME_RESET_S
        self.restart_delay_s = CHILD_RESTART_DELAY_S

    # ── Child process ────────────────────────────────────────────────────
    def _child_argv(self) -> list[str]:
        exe = Path(sys.executable).with_name("pythonw.exe")
        if not exe.exists():
            exe = Path(sys.executable)
        return [str(exe), str(RUN_TRAY), *self.child_args]

    def _spawn(self) -> subprocess.Popen:
        argv = self._child_argv()
        log.info("Starting dashboard: %s", " ".join(argv))
        proc = subprocess.Popen(
            argv,
            cwd=str(REPO_ROOT),
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        log.info("Dashboard started (pid=%d)", proc.pid)
        return proc

    def _spawn_with_retry(self) -> Optional[subprocess.Popen]:
        """Spawn the child, retrying a few times if the spawn itself
        fails (e.g. the interpreter path is temporarily unavailable)."""
        for attempt in range(1, 4):
            try:
                return self._spawn()
            except Exception as exc:  # noqa: BLE001
                log.error("Spawn attempt %d/3 failed: %s", attempt, exc)
                if attempt < 3:
                    time.sleep(SPAWN_RETRY_DELAY_S)
        return None

    # ── Recovery bookkeeping ─────────────────────────────────────────────
    def _breaker_allows_restart(self, uptime_s: float) -> bool:
        """Rolling-hour circuit breaker. A child that lived long enough
        to be considered healthy clears the counter."""
        now = time.monotonic()
        if uptime_s >= self.stable_uptime_reset_s:
            if self._restart_times:
                log.info("Child was stable for %.0f s — crash counter reset",
                         uptime_s)
            self._restart_times.clear()
        self._restart_times = [
            t for t in self._restart_times if (now - t) < 3600.0
        ]
        if len(self._restart_times) >= self.max_restarts_per_hour:
            return False
        self._restart_times.append(now)
        return True

    def _write_last_crash(self, reason: str) -> None:
        """Drop a one-line summary of the last failure next to the logs."""
        try:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            LAST_CRASH_FILE.write_text(
                f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} — {reason}\n",
                encoding="utf-8",
            )
        except Exception:  # noqa: BLE001
            log.exception("Could not write %s", LAST_CRASH_FILE)

    def _record_crash(self, proc: subprocess.Popen, rc: int,
                      uptime_s: float) -> str:
        """Log why the child died. Returns the reason string."""
        died_utc = datetime.now(timezone.utc)
        reason = "unknown"
        try:
            # WER writes the Application-log entry a few seconds after
            # the process dies — give it a moment to land.
            time.sleep(EVENTLOG_LAG_WAIT_S)
            events = query_crash_events()
            reason = describe_crash(events, proc.pid, died_utc, rc=rc)
        except Exception:  # noqa: BLE001 — never let diagnostics kill us
            log.exception("Crash-reason lookup failed")
            reason = "crash-reason lookup failed (see traceback above)"

        log.warning(
            "Dashboard process died abnormally (pid=%d, exit=%s, uptime=%.0f s)",
            proc.pid, _format_exit_code(rc), uptime_s,
        )
        log.warning("  reason: %s", reason)
        self._write_last_crash(
            f"pid={proc.pid} exit={_format_exit_code(rc)} "
            f"uptime={uptime_s:.0f}s\n{reason}"
        )
        return reason

    # ── Main loop ────────────────────────────────────────────────────────
    def run(self) -> int:
        """Run until the child exits cleanly (or the breaker trips)."""
        setup_logging(verbose=self.verbose)
        log.info("=" * 60)
        log.info("Trofeo Vision supervisor starting (pid=%d)", os.getpid())
        log.info("Watchdog: dashboard crash → relaunch, with crash-reason "
                 "capture from the Windows event log")

        proc = self._spawn_with_retry()
        if proc is None:
            log.error("Could not start the dashboard at all — giving up")
            return 3
        spawned_at = time.monotonic()
        monitor = _HeartbeatMonitor(proc, spawned_at)
        monitor.start()

        try:
            while True:
                rc = proc.wait()
                uptime_s = time.monotonic() - spawned_at
                if rc == EXIT_CLEAN:
                    log.info(
                        "Dashboard exited cleanly (rc=0, uptime=%.0f s) — "
                        "supervisor exiting too (tray Quit / tray Restart)",
                        uptime_s,
                    )
                    return 0

                if monitor.hung:
                    log.warning("Dashboard was terminated by the supervisor "
                                "(render thread hung, uptime=%.0f s)",
                                uptime_s)
                    self._write_last_crash(
                        "render thread hung — heartbeat stale for more "
                        f"than {HEARTBEAT_STALE_S:.0f} s; the process was "
                        "terminated and restarted by the supervisor"
                    )
                else:
                    self._record_crash(proc, rc, uptime_s)

                monitor.stop()
                monitor = None

                if not self._breaker_allows_restart(uptime_s):
                    log.error(
                        "Crash-loop breaker tripped — %d recoveries in the "
                        "last hour. Giving up; the dashboard needs a manual "
                        "relaunch (start.bat / the TrofeoVision scheduled task).",
                        len(self._restart_times),
                    )
                    return 2

                log.info("Relaunching the dashboard in %.0f s", self.restart_delay_s)
                time.sleep(self.restart_delay_s)
                proc = self._spawn_with_retry()
                if proc is None:
                    log.error("Relaunch failed — supervisor giving up")
                    return 3
                spawned_at = time.monotonic()
                monitor = _HeartbeatMonitor(proc, spawned_at)
                monitor.start()
        finally:
            if monitor is not None:
                monitor.stop()
            spawned_at = time.monotonic()


# ── Helpers ───────────────────────────────────────────────────────────────
def _format_exit_code(rc: int) -> str:
    """Render a Windows exit code with a name when we recognise it."""
    try:
        code = rc & 0xFFFFFFFF
    except TypeError:
        return str(rc)
    label = EXCEPTION_NAMES.get(code)
    suffix = f" ({label})" if label else ""
    return f"0x{code:08x}{suffix}"
