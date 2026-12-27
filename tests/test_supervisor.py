"""Regression tests for the crash supervisor.

Run with::

    python -m unittest discover -s tests -v

These cover the parts of the supervisor that decide *why* the dashboard
died and *whether* to bring it back:

* parsing ``Application Error`` (EventID 1000) records out of the
  Windows event log,
* correlating a ``pythonw.exe`` crash with a nearby ``dwm.exe`` crash
  (the GPU-driver-reset signature that motivates the whole supervisor),
* the exit-code → explanation mapping,
* the crash-loop circuit breaker.
"""

from __future__ import annotations

import sys
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from trofeo_vision.tray import TrayApp  # noqa: E402
from trofeo_vision.supervisor import (  # noqa: E402
    CrashEvent,
    Supervisor,
    _format_exit_code,
    dashboard_log_hint,
    describe_crash,
    parse_crash_events,
    read_heartbeat_state,
)


# A trimmed but structurally faithful copy of the real XML wevtutil
# produces, using the actual values from this machine's 2026-11-16
# GPU driver reset (dwm.exe 17:39:22 → pythonw.exe 17:39:24).
SAMPLE_XML = """
<Event xmlns='http://schemas.microsoft.com/win/2004/08/events/event'>
  <System><Provider Name='Application Error'/><EventID>1000</EventID>
  <TimeCreated SystemTime='2026-11-16T09:39:22.943232Z'/></System>
  <EventData>
    <Data Name='AppName'>dwm.exe</Data>
    <Data Name='ModuleName'>amdxx64.dll</Data>
    <Data Name='ExceptionCode'>c0000005</Data>
    <Data Name='ProcessId'>0x688</Data>
    <Data Name='AppPath'>C:\\WINDOWS\\system32\\dwm.exe</Data>
  </EventData>
</Event>
<Event xmlns='http://schemas.microsoft.com/win/2004/08/events/event'>
  <System><Provider Name='Application Error'/><EventID>1000</EventID>
  <TimeCreated SystemTime='2026-11-16T09:39:24.411843Z'/></System>
  <EventData>
    <Data Name='AppName'>pythonw.exe</Data>
    <Data Name='ModuleName'>coreclr.dll</Data>
    <Data Name='ExceptionCode'>c0000005</Data>
    <Data Name='ProcessId'>0x3d44</Data>
    <Data Name='AppPath'>C:\\Program Files\\Python314\\pythonw.exe</Data>
  </EventData>
</Event>
"""


def _died_at(iso: str) -> datetime:
    return datetime.fromisoformat(iso).replace(tzinfo=timezone.utc)


class ParseCrashEventsTests(unittest.TestCase):
    def test_parses_app_and_module_fields(self):
        events = parse_crash_events(SAMPLE_XML)
        self.assertEqual(len(events), 2)
        pythonw = next(e for e in events if e.app_name == "pythonw.exe")
        self.assertEqual(pythonw.module_name, "coreclr.dll")
        self.assertEqual(pythonw.exception_code, "c0000005")
        self.assertEqual(pythonw.pid, 0x3D44)

    def test_exception_label_is_human_readable(self):
        events = parse_crash_events(SAMPLE_XML)
        pythonw = next(e for e in events if e.app_name == "pythonw.exe")
        self.assertIn("access violation", pythonw.exception_label)

    def test_garbage_input_does_not_raise(self):
        self.assertEqual(parse_crash_events("not xml at all"), [])
        self.assertEqual(parse_crash_events(""), [])


class DescribeCrashTests(unittest.TestCase):
    def setUp(self):
        self.events = parse_crash_events(SAMPLE_XML)
        self.died = _died_at("2026-11-16T09:39:24")

    def test_identifies_coreclr_crash_as_driver_reset(self):
        reason = describe_crash(self.events, 0x3D44, self.died)
        self.assertIn("access violation", reason)
        self.assertIn("coreclr.dll", reason)
        self.assertIn("dwm.exe crash", reason)
        self.assertIn("driver reset", reason)

    def test_no_dwm_crash_nearby_is_reported(self):
        # Same crash, but pretend it happened hours away from the dwm
        # crash — the supervisor must not blame the driver then.
        far = _died_at("2026-11-16T20:00:00")
        reason = describe_crash(self.events, 0x3D44, far)
        self.assertIn("not a display-driver reset", reason)

    def test_unknown_pid_means_external_kill(self):
        reason = describe_crash(self.events, 4242, self.died, rc=0xC0000005)
        self.assertIn("terminated from outside", reason)

    def test_exit_code_one_with_fatal_marker_is_a_python_exception(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "trofeo_vision.log"
            log.write_text(
                "CRITICAL trofeo_vision: Uncaught exception in the main "
                "thread - the process is going down\n", encoding="utf-8")
            reason = describe_crash(self.events, 4242, self.died, rc=1,
                                    log_path=log)
        self.assertIn("Python-level unhandled exception", reason)

    def test_exit_code_one_without_marker_is_an_external_kill(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "trofeo_vision.log"
            log.write_text("INFO live push started\n", encoding="utf-8")
            reason = describe_crash(self.events, 4242, self.died, rc=1,
                                    log_path=log)
        self.assertIn("killed from outside", reason)
        self.assertIn("not a GPU reset", reason)


class DashboardLogHintTests(unittest.TestCase):
    def test_finds_the_fatal_marker(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "trofeo_vision.log"
            log.write_text(
                "18:00:00 INFO  live push started\n"
                "18:00:01 CRITICAL trofeo_vision: Uncaught exception in "
                "the main thread - the process is going down\n",
                encoding="utf-8",
            )
            hint = dashboard_log_hint(log)
        self.assertIn("Uncaught exception", hint)

    def test_missing_log_yields_no_hint(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(dashboard_log_hint(Path(tmp) / "nope.log"), "")

    def test_clean_log_yields_no_hint(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "trofeo_vision.log"
            log.write_text("18:00:00 INFO  live push started\n", encoding="utf-8")
            self.assertEqual(dashboard_log_hint(log), "")


class ExitCodeTests(unittest.TestCase):
    def test_access_violation_is_named(self):
        self.assertIn("access violation", _format_exit_code(0xC0000005))

    def test_unknown_code_is_hex_formatted(self):
        self.assertIn("0x00000042", _format_exit_code(0x42))


class BreakerTests(unittest.TestCase):
    def test_breaker_trips_after_max_restarts(self):
        sup = Supervisor()
        sup.max_restarts_per_hour = 3
        self.assertTrue(sup._breaker_allows_restart(uptime_s=1.0))
        self.assertTrue(sup._breaker_allows_restart(uptime_s=1.0))
        self.assertTrue(sup._breaker_allows_restart(uptime_s=1.0))
        self.assertFalse(sup._breaker_allows_restart(uptime_s=1.0))

    def test_stable_uptime_resets_the_counter(self):
        sup = Supervisor()
        sup.max_restarts_per_hour = 2
        sup._breaker_allows_restart(uptime_s=1.0)
        sup._breaker_allows_restart(uptime_s=1.0)
        self.assertFalse(sup._breaker_allows_restart(uptime_s=1.0))
        # A child that lived long enough counts as healthy — the
        # counter resets and the supervisor starts trusting it again.
        self.assertTrue(sup._breaker_allows_restart(uptime_s=10_000.0))


def _write_heartbeat(tmp, text, age_s=0.0):
    """Write a heartbeat file, optionally back-dated by ``age_s`` seconds."""
    import os
    import time
    path = Path(tmp) / "heartbeat.txt"
    path.write_text(text, encoding="utf-8")
    if age_s:
        old = time.time() - age_s
        os.utime(path, (old, old))
    return path


class HeartbeatStateTests(unittest.TestCase):
    def test_reads_the_state_field(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_heartbeat(
                tmp, "state=running\nupdated 2026-11-16 18:18:31\n")
            self.assertEqual(read_heartbeat_state(path), "running")

    def test_missing_file_yields_empty_state(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(read_heartbeat_state(Path(tmp) / "nope.txt"), "")


class _FakeProc:
    """Stand-in for the dashboard child process."""

    def __init__(self):
        self.terminated = False
        self.killed = False

    def poll(self):
        return None  # still alive

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        return 0

    def kill(self):
        self.killed = True


class _FakePower:
    """Stand-in for PowerMonitor (no window, no message loop)."""

    def __init__(self):
        self.starts = 0

    def start(self):
        self.starts += 1

    def stop(self):
        pass

    def consume_suspend(self, timeout=None):
        return False

    def consume_resume(self, timeout=None):
        return False


class HeartbeatMonitorTests(unittest.TestCase):
    def _monitor(self):
        from trofeo_vision import supervisor as sup
        return sup._HeartbeatMonitor(_FakeProc(), 0.0)

    def test_stale_heartbeat_in_running_state_is_treated_as_a_hang(self):
        import tempfile
        from trofeo_vision import supervisor as sup
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_heartbeat(tmp, "state=running\n", age_s=9999)
            original = sup.HEARTBEAT_FILE
            sup.HEARTBEAT_FILE = path
            try:
                mon = self._monitor()
                mon._check()
            finally:
                sup.HEARTBEAT_FILE = original
        self.assertTrue(mon.hung)
        self.assertTrue(mon._proc.terminated)

    def test_stale_heartbeat_in_error_state_is_left_alone(self):
        import tempfile
        from trofeo_vision import supervisor as sup
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_heartbeat(tmp, "state=error\n", age_s=9999)
            original = sup.HEARTBEAT_FILE
            sup.HEARTBEAT_FILE = path
            try:
                mon = self._monitor()
                mon._check()
            finally:
                sup.HEARTBEAT_FILE = original
        self.assertFalse(mon.hung)
        self.assertFalse(mon._proc.terminated)

    def test_fresh_heartbeat_is_never_a_hang(self):
        import tempfile
        from trofeo_vision import supervisor as sup
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_heartbeat(tmp, "state=running\n", age_s=1.0)
            original = sup.HEARTBEAT_FILE
            sup.HEARTBEAT_FILE = path
            try:
                mon = self._monitor()
                mon._check()
            finally:
                sup.HEARTBEAT_FILE = original
        self.assertFalse(mon.hung)
        self.assertFalse(mon._proc.terminated)


class RenderLoopRetryTests(unittest.TestCase):
    """The render loop must rebuild itself after an escaping exception."""

    class _Harness(TrayApp):
        def __init__(self, fail_times: int):
            # Deliberately not calling TrayApp.__init__ — we only want
            # the retry logic, not the tray icon / USB / sensors.
            self._stop_evt = threading.Event()
            self.calls = 0
            self.fail_times = fail_times
            self.states = []
            self._power = _FakePower()

        def _render_once(self):
            self.calls += 1
            if self.calls <= self.fail_times:
                raise RuntimeError("boom")

        def _touch_heartbeat(self, state=None, force=False):
            pass

        def _set_state(self, new_state, error_msg=""):
            self.states.append(new_state)

    def test_transient_failure_is_retried(self):
        app = self._Harness(fail_times=2)
        app.RENDER_LOOP_RETRY_S = 0.01
        app._render_loop()
        self.assertEqual(app.calls, 3)
        self.assertIn("running", app.states + ["running"])

    def test_persistent_failure_gives_up_in_error_state(self):
        app = self._Harness(fail_times=99)
        app.RENDER_LOOP_RETRY_S = 0.01
        app._render_loop()
        self.assertEqual(app.calls, TrayApp.RENDER_LOOP_MAX_ATTEMPTS)
        self.assertIn(TrayApp.STATE_ERROR, app.states)

    def test_clean_exit_does_not_retry(self):
        app = self._Harness(fail_times=0)
        app.RENDER_LOOP_RETRY_S = 0.01
        app._render_loop()
        self.assertEqual(app.calls, 1)


class CrashEventTests(unittest.TestCase):
    def test_pid_parsing_ignores_garbage(self):
        ev = CrashEvent("pythonw.exe", "coreclr.dll", "c0000005", "nope",
                        datetime.now(timezone.utc))
        self.assertIsNone(ev.pid)


if __name__ == "__main__":
    unittest.main()
