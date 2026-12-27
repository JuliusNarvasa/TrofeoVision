"""Supervisor entry point — launched by ``start.bat`` via ``pythonw.exe``.

This is the process the scheduled task starts. It runs the dashboard
(``scripts/run_tray.py``) as a **child process** and revives it if it
crashes — the dashboard itself cannot recover, because the crash it
suffers during a GPU driver reset is a native access violation inside
``coreclr.dll`` that no Python-level handler can catch.

See ``trofeo_vision/supervisor.py`` for the full rationale and the
crash-reason capture that explains *why* the dashboard died.

Run directly (debugging, with a console)::

    python scripts/run_supervisor.py --verbose
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from trofeo_vision.supervisor import Supervisor  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Trofeo Vision crash supervisor")
    parser.add_argument("--rate", type=float, default=None,
                        help="Target FPS, forwarded to the dashboard.")
    parser.add_argument("--verbose", action="store_true",
                        help="DEBUG-level logging (also forwarded).")
    args = parser.parse_args()

    child_args: list[str] = []
    if args.rate is not None:
        child_args += ["--rate", str(args.rate)]
    if args.verbose:
        child_args.append("--verbose")

    return Supervisor(child_args=child_args, verbose=args.verbose).run()


if __name__ == "__main__":
    sys.exit(main())
