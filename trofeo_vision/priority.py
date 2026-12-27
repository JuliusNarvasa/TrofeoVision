"""Process/thread priority helpers for the Trofeo Vision dashboard.

The dashboard must keep pushing frames to the LCD even when the CPU is
pinned at 100% by other workloads — otherwise the device blanks (it shows
nothing once frames stop arriving). Boosting the process and the render
thread above normal priority makes the OS keep scheduling them under load.

All calls are best-effort and never raise: on non-Windows hosts (or if the
Win32 calls fail) they are silent no-ops so dry-run / dev paths are
unaffected.
"""
from __future__ import annotations

import ctypes
import logging
import sys

log = logging.getLogger(__name__)

# Win32 constants
_ABOVE_NORMAL_PRIORITY_CLASS = 0x00008000
_HIGH_PRIORITY_CLASS = 0x00000080
_THREAD_PRIORITY_ABOVE_NORMAL = 2
_THREAD_PRIORITY_HIGHEST = 2  # alias-ish; keep conservative


def boost_process(priority_class: int = _ABOVE_NORMAL_PRIORITY_CLASS) -> bool:
    """Raise the priority class of the current process. Returns True on success."""
    if sys.platform != "win32":
        return False
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        kernel32.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        kernel32.SetPriorityClass.restype = ctypes.c_int
        handle = kernel32.GetCurrentProcess()
        ok = kernel32.SetPriorityClass(handle, priority_class)
        if not ok:
            log.debug("SetPriorityClass failed (err=%d)", ctypes.get_last_error())
            return False
        return True
    except Exception as e:  # noqa: BLE001
        log.debug("boost_process failed: %s", e)
        return False


def boost_thread(priority: int = _THREAD_PRIORITY_ABOVE_NORMAL) -> bool:
    """Raise the priority of the current thread. Returns True on success."""
    if sys.platform != "win32":
        return False
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentThread.restype = ctypes.c_void_p
        kernel32.SetThreadPriority.argtypes = [ctypes.c_void_p, ctypes.c_int]
        kernel32.SetThreadPriority.restype = ctypes.c_int
        handle = kernel32.GetCurrentThread()
        ok = kernel32.SetThreadPriority(handle, priority)
        if not ok:
            log.debug("SetThreadPriority failed (err=%d)", ctypes.get_last_error())
            return False
        return True
    except Exception as e:  # noqa: BLE001
        log.debug("boost_thread failed: %s", e)
        return False


def boost_all() -> None:
    """Boost process + current thread. Safe to call anywhere."""
    boost_process()
    boost_thread()