"""Render the pings tile with mocked PingsStats data for visual inspection.

Usage:
    python scripts/render_pings_test.py            # full grid of states
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PIL import Image  # noqa: E402

from trofeo_vision.history import HistoryBuffer  # noqa: E402
from trofeo_vision.renderer import Renderer  # noqa: E402
from trofeo_vision.sensors_types import (  # noqa: E402
    PingsStats,
    PingResult,
    SensorSnapshot,
)
from trofeo_vision.weather import WeatherImages  # noqa: E402
from trofeo_vision.config import ThemeConfig  # noqa: E402

OUT = ROOT / "output"


def _p(**kw) -> PingResult:
    return PingResult(**kw)


def mixed() -> PingsStats:
    targets = [
        _p(name="Router", kind="ping", target="192.168.1.1", ok=True,
           latency_ms=1.8, status_code=0, error="", checked_at=1.0),
        _p(name="Cloudflare", kind="ping", target="1.1.1.1", ok=True,
           latency_ms=12.4, status_code=0, error="", checked_at=1.0),
        _p(name="OWM API", kind="curl", target="api.openweathermap.org",
           ok=True, latency_ms=580.0, status_code=200, error="", checked_at=1.0),
        _p(name="NAS", kind="ping", target="192.168.1.50", ok=False,
           latency_ms=0.0, status_code=0,
           error="Ping request could not find host 192.168.1.50",
           checked_at=1.0),
        _p(name="Pinknull API", kind="curl",
           target="https://api.example.com/v1/health", ok=False,
           latency_ms=0.0, status_code=503, error="HTTP 503", checked_at=1.0),
        _p(name="Google", kind="ping", target="8.8.8.8", ok=False,
           latency_ms=0.0, status_code=0, error="Request timed out",
           checked_at=1.0),
    ]
    return PingsStats(available=True, targets=targets,
                      error="", last_check=1730000000.0)


def all_up() -> PingsStats:
    targets = [
        _p(name="Router", kind="ping", target="192.168.1.1", ok=True,
           latency_ms=1.2, status_code=0, error="", checked_at=1.0),
        _p(name="Cloudflare", kind="ping", target="1.1.1.1", ok=True,
           latency_ms=11.9, status_code=0, error="", checked_at=1.0),
        _p(name="OpenWeather", kind="curl", target="api.openweathermap.org",
           ok=True, latency_ms=402.5, status_code=200, error="", checked_at=1.0),
        _p(name="Open-Meteo", kind="curl",
           target="https://api.open-meteo.com/v1/airquality", ok=True,
           latency_ms=310.1, status_code=200, error="", checked_at=1.0),
        _p(name="Sansmart S3", kind="curl", target="nas.local:5000", ok=True,
           latency_ms=8.6, status_code=200, error="", checked_at=1.0),
        _p(name="Google", kind="ping", target="8.8.8.8", ok=True,
           latency_ms=14.7, status_code=0, error="", checked_at=1.0),
    ]
    return PingsStats(available=True, targets=targets, error="",
                      last_check=1730000000.0)


def long_names() -> PingsStats:
    targets = [
        _p(name="Very Long Target Name Here", kind="curl",
           target="https://api.very-long-domain-name.example.com/v2/health",
           ok=True, latency_ms=1200.5, status_code=200, error="", checked_at=1.0),
        _p(name="S", kind="ping", target="x", ok=False,
           latency_ms=0.0, status_code=0, error="Destination host unreachable",
           checked_at=1.0),
        _p(name="Another Extremely Long Name For Truncation Test", kind="ping",
           target="somehost.local", ok=True, latency_ms=3.3,
           status_code=0, error="", checked_at=1.0),
    ]
    return PingsStats(available=True, targets=targets, error="",
                      last_check=1730000000.0)


def pending() -> PingsStats:
    targets = [
        _p(name="Router", kind="ping", target="192.168.1.1",
           ok=False, latency_ms=0.0, status_code=0, error="", checked_at=0.0),
        _p(name="Cloudflare", kind="ping", target="1.1.1.1",
           ok=False, latency_ms=0.0, status_code=0, error="", checked_at=0.0),
        _p(name="OWM API", kind="curl", target="api.openweathermap.org",
           ok=False, latency_ms=0.0, status_code=0, error="", checked_at=0.0),
    ]
    return PingsStats(available=False, targets=targets, error="",
                      last_check=0.0)


def empty() -> PingsStats:
    return PingsStats(available=True, targets=[], error="", last_check=0.0)


def overflow() -> PingsStats:
    targets = []
    for i in range(8):
        targets.append(_p(
            name=f"Host {i + 1}", kind="ping" if i % 3 else "curl",
            target=f"10.0.0.{i}", ok=(i % 4 != 0),
            latency_ms=2.0 + i * 3, status_code=(200 if i % 3 == 0 else 0),
            error=(("" if i % 4 else "Destination host unreachable")),
            checked_at=1.0))
    return PingsStats(available=True, targets=targets, error="",
                      last_check=1730000000.0)


def render_case(name: str, pings: PingsStats, dark: bool) -> None:
    snap = SensorSnapshot(pings=pings)
    history = HistoryBuffer()
    renderer = Renderer()
    renderer.render(snap, history=history, greeting_name="Bambaw",
                    weather_images=WeatherImages(
                        WeatherImages.default_assets_dir()),
                    theme_cfg=ThemeConfig(mode="dark" if dark else "light"),
                    top_tile_mode="pings")
    # Crop the tile region with a little margin, upscale x2 for readability.
    img = renderer.image
    tile = img.crop((24, 30, 24 + 414, 30 + 268))
    tile = tile.resize((414 * 2, 268 * 2), Image.LANCZOS)
    theme = "dark" if dark else "light"
    path = OUT / f"pings_tile_{name}_{theme}.png"
    tile.save(path)
    print("saved", path)


def main() -> int:
    OUT.mkdir(exist_ok=True)
    cases = [("mixed", mixed()), ("all_up", all_up()),
             ("long_names", long_names()), ("pending", pending()),
             ("empty", empty()), ("overflow", overflow())]
    for name, stats in cases:
        for dark in (True, False):
            render_case(name, stats, dark)
    return 0


if __name__ == "__main__":
    sys.exit(main())
