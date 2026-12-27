"""Tray entry point — launched by ``start.bat`` via ``pythonw.exe``.

Has no console (pythonw.exe), no CLI surface, no logging of its own:
just constructs the ``TrayApp`` and lets it block on the pystray
message loop. All process behavior lives in ``trofeo_vision.tray``.

Run directly (debugging)::
    python scripts/run_tray.py
"""

from __future__ import annotations

import argparse
import logging
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from trofeo_vision.config import Config  # noqa: E402
from trofeo_vision.tray import TrayApp  # noqa: E402


def _ensure_log_handler() -> None:
    """Guarantee the root logger has a file handler.

    The fatal-error hooks can fire before ``TrayApp.run()`` configures
    logging — without this, the hook would write to ``lastResort``
    (stderr), which is ``None`` under ``pythonw.exe``, and the crash
    would be lost.
    """
    root = logging.getLogger()
    if root.handlers:
        return
    from trofeo_vision.tray import LOG_DIR, LOG_FILE
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        handler = logging.FileHandler(LOG_FILE, encoding="utf-8")
        handler.setFormatter(logging.Formatter(
            "%(asctime)s %(levelname)-7s %(name)s: %(message)s",
            datefmt="%H:%M:%S",
        ))
        root.addHandler(handler)
    except Exception:  # noqa: BLE001 — logging must never raise here
        pass


def _install_excepthooks() -> None:
    """Log Python-level fatal errors before the process disappears.

    A native crash inside ``coreclr.dll`` (the GPU-driver-reset case)
    bypasses these hooks entirely — that is what the out-of-process
    supervisor exists for. But an ordinary Python exception escaping the
    pystray main thread would otherwise kill the process with nothing
    in the log, and a dead render thread would silently blank the LCD.
    """

    def _hook(exc_type, exc, tb):
        _ensure_log_handler()
        logging.getLogger("trofeo_vision").critical(
            "Uncaught exception in the main thread — the process is going down",
            exc_info=(exc_type, exc, tb),
        )

    def _thread_hook(args):
        _ensure_log_handler()
        name = getattr(args.thread, "name", "?")
        logging.getLogger("trofeo_vision").critical(
            "Uncaught exception in thread %s — the thread is going down",
            name, exc_info=(args.exc_type, args.exc, args.exc_traceback),
        )

    sys.excepthook = _hook
    threading.excepthook = _thread_hook


def main() -> int:
    p = argparse.ArgumentParser(description="Trofeo Vision tray launcher")
    p.add_argument("--rate", type=float, default=None,
                   help="Target FPS (overrides config).")
    p.add_argument("--verbose", action="store_true",
                   help="DEBUG-level logging.")
    args = p.parse_args()
    _install_excepthooks()
    cfg = Config.load()
    TrayApp(cfg, rate=args.rate, verbose=args.verbose).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
