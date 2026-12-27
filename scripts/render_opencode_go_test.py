"""Render the OpenCode Go usage tile with mocked data for visual inspection.

Usage:
    python scripts/render_opencode_go_test.py     # grid of states, dark + light
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PIL import Image  # noqa: E402

from trofeo_vision.config import ThemeConfig  # noqa: E402
from trofeo_vision.history import HistoryBuffer  # noqa: E402
from trofeo_vision.renderer import Renderer  # noqa: E402
from trofeo_vision.sensors_types import (  # noqa: E402
    GoUsageMeter,
    GoUsageStats,
    SensorSnapshot,
)

OUT = ROOT / "output"
NOW = 1798393402.0  # fixed so reset countdowns are deterministic


def _m(pct: float, hours: float, *, limited: bool = False) -> GoUsageMeter:
    return GoUsageMeter(
        percent=pct,
        resets_at=NOW + hours * 3600.0,
        status="rate-limited" if limited else "ok",
        limited=limited,
    )


def fresh() -> GoUsageStats:
    return GoUsageStats(
        available=True,
        rolling=_m(0, 4.9),
        weekly=_m(0, 6.3),
        monthly=_m(0, 30.9),
        last_fetch=NOW,
    )


def active() -> GoUsageStats:
    return GoUsageStats(
        available=True,
        rolling=_m(42, 2.4),
        weekly=_m(18, 26.1),
        monthly=_m(9, 18 * 24.0),
        last_fetch=NOW,
    )


def near_limit() -> GoUsageStats:
    return GoUsageStats(
        available=True,
        rolling=_m(86, 1.1),
        weekly=_m(81, 12.5),
        monthly=_m(33, 12 * 24.0),
        last_fetch=NOW,
    )


def rate_limited() -> GoUsageStats:
    return GoUsageStats(
        available=True,
        rolling=_m(100, 0.4, limited=True),
        weekly=_m(63, 18.0),
        monthly=_m(12, 22 * 24.0),
        last_fetch=NOW,
    )


def disabled() -> GoUsageStats:
    return GoUsageStats(available=False, error="OpenCode Go usage disabled")


def no_key() -> GoUsageStats:
    return GoUsageStats(available=False, error="set [opencode_go] api_key")


def failed() -> GoUsageStats:
    return GoUsageStats(
        available=False,
        error="HTTP 401: This API key has expired. Create a new API key in "
              "OpenCode Console and replace it in your client or secret store.",
    )


def render_case(name: str, stats: GoUsageStats, dark: bool) -> None:
    snap = SensorSnapshot(timestamp=NOW, opencode_go=stats)
    history = HistoryBuffer()
    renderer = Renderer()
    renderer.render(snap, history=history, greeting_name="Bambaw",
                    theme_cfg=ThemeConfig(mode="dark" if dark else "light"),
                    top_tile_mode="opencode_go")
    img = renderer.image
    tile = img.crop((24, 30, 24 + 414, 30 + 268))
    tile = tile.resize((414 * 2, 268 * 2), Image.LANCZOS)
    theme = "dark" if dark else "light"
    path = OUT / f"opencode_go_tile_{name}_{theme}.png"
    tile.save(path)
    print("saved", path)


def main() -> int:
    OUT.mkdir(exist_ok=True)
    cases = [
        ("fresh", fresh()), ("active", active()), ("near_limit", near_limit()),
        ("rate_limited", rate_limited()), ("disabled", disabled()),
        ("no_key", no_key()), ("failed", failed()),
    ]
    for name, stats in cases:
        for dark in (True, False):
            render_case(name, stats, dark)
    return 0


if __name__ == "__main__":
    sys.exit(main())
