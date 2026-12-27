"""Live sensor snapshot.

All values are presentable strings + raw numbers. The renderer just
consumes the strings; numbers are kept for downstream logging/UI.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Optional


@dataclass(frozen=True)
class CpuStats:
    usage_percent: float = 0.0          # overall %
    temp_c: float = 0.0                 # package temp °C
    power_w: float = 0.0                # package power W
    fan_rpm: float = 0.0                # CPU fan RPM
    clock_mhz: float = 0.0              # current clock MHz
    pump_rpm: float = 0.0               # AIO pump RPM
    voltage_v: float = 0.0              # VCore voltage V
    name: str = ""                       # marketing name, e.g. "AMD Ryzen 5 5600X"

    @property
    def usage_str(self) -> str:   return f"{int(round(self.usage_percent))}%"
    @property
    def temp_str(self) -> str:    return f"{int(round(self.temp_c))}°"
    @property
    def power_str(self) -> str:   return f"{int(round(self.power_w))}W"
    @property
    def fan_str(self) -> str:
        # Unit (RPM) is rendered separately by draw_side_grid — value is bare number.
        return f"{int(round(self.fan_rpm))}" if self.fan_rpm > 0 else "-"
    @property
    def clock_str(self) -> str:
        if self.clock_mhz <= 0:
            return "-"
        return f"{int(round(self.clock_mhz))}"
    @property
    def pump_str(self) -> str:
        # Unit (RPM) is rendered separately by draw_side_grid.
        return f"{int(round(self.pump_rpm))}" if self.pump_rpm > 0 else "-"
    @property
    def voltage_str(self) -> str: return f"{self.voltage_v:.2f}V"


@dataclass(frozen=True)
class GpuStats:
    usage_percent: float = 0.0
    temp_c: float = 0.0
    power_w: float = 0.0
    fan_rpm: float = 0.0
    clock_mhz: float = 0.0
    vram_clock_mhz: float = 0.0    # GDDR memory clock (LHM "GPU Memory" Clock)
    vram_used_mb: float = 0.0
    vram_total_mb: float = 0.0
    voltage_v: float = 0.0
    name: str = ""                       # marketing name, e.g. "AMD Radeon RX 7800 XT"

    @property
    def usage_str(self) -> str:   return f"{int(round(self.usage_percent))}%"
    @property
    def temp_str(self) -> str:    return f"{int(round(self.temp_c))}°"
    @property
    def power_str(self) -> str:   return f"{int(round(self.power_w))}W"
    @property
    def fan_str(self) -> str:
        return f"{int(round(self.fan_rpm))}" if self.fan_rpm > 0 else "-"
    @property
    def clock_str(self) -> str:
        if self.clock_mhz <= 0:
            return "-"
        # Bare MHz number — the renderer appends " MHz" via draw_side_grid's
        # unit suffix (matching how CpuStats.clock_str is rendered).
        return f"{int(round(self.clock_mhz))}"
    @property
    def vram_clock_str(self) -> str:
        if self.vram_clock_mhz <= 0:
            return "-"
        # Bare MHz number — renderer appends " MHz" via the misc-strip unit.
        return f"{int(round(self.vram_clock_mhz))}"
    @property
    def vram_percent(self) -> float:
        if self.vram_total_mb <= 0:
            return 0.0
        return 100.0 * self.vram_used_mb / self.vram_total_mb
    @property
    def vram_used_str(self) -> str:
        """MB used — renderer just shows the string verbatim."""
        if self.vram_used_mb <= 0:
            return "-"
        return f"{int(round(self.vram_used_mb))} MB"
    @property
    def vram_str(self) -> str:
        # Kept for back-compat / dashboard progress bar; new layout uses
        # `vram_used_str` for the side grid.
        return f"{int(round(self.vram_percent))}%"
    @property
    def voltage_str(self) -> str: return f"{self.voltage_v:.2f}V"


@dataclass(frozen=True)
class MemDiskStats:
    ram_percent: float = 0.0
    ram_used_gb: float = 0.0
    ram_total_gb: float = 0.0
    disk_percent: float = 0.0
    disk_used_gb: float = 0.0
    disk_total_gb: float = 0.0

    @property
    def ram_str(self) -> str:     return f"{int(round(self.ram_percent))}%"
    @property
    def disk_str(self) -> str:    return f"{int(round(self.disk_percent))}%"


@dataclass(frozen=True)
class NetStats:
    up_bps: float = 0.0
    down_bps: float = 0.0

    def _fmt(self, bps: float) -> str:
        units = ["B", "K", "M", "G"]
        val = float(bps)
        idx = 0
        while val >= 1024 and idx < len(units) - 1:
            val /= 1024.0
            idx += 1
        return f"{val:.0f}{units[idx]}/s"

    @property
    def up_str(self) -> str:   return f"{self._fmt(self.up_bps):>7s}"
    @property
    def down_str(self) -> str: return f"{self._fmt(self.down_bps):>7s}"


@dataclass(frozen=True)
class WeatherDay:
    label: str       # "Today", "Tue", "Wed"
    high_c: float
    low_c: float
    icon_code: str   # OpenWeatherMap icon id (e.g. "01d", "10n")


@dataclass(frozen=True)
class WeatherStats:
    available: bool = False
    location: str = ""
    current_temp_c: float = 0.0
    current_feels_like_c: float = 0.0
    current_icon: str = ""
    forecast: list[WeatherDay] = field(default_factory=list)
    error: str = ""


@dataclass(frozen=True)
class AirQualityStats:
    """Live air quality snapshot — mirrors ``WeatherStats`` shape.

    Populated by ``AirQualityClient`` (Open-Meteo Air Quality API). ``aqi``
    is the numeric US AQI value (0–500); ``aqi_label`` is the bucket
    name (``good`` … ``very_poor``) that doubles as the asset filename
    stem and the background-gradient state.

    Pollutants in ``components`` are μg/m³ (PM2.5, PM10) or μg/m³ (O₃,
    NO₂) depending on the pollutant. The renderer only displays
    PM2.5/PM10 on the tile; the full dict is preserved for downstream
    consumers that want the headline US AQI or the gas readings.
    """

    available: bool = False
    location: str = ""
    aqi: int = 0              # 1–5 (European scale)
    aqi_label: str = ""       # "good" | "fair" | "moderate" | "poor" | "very_poor"
    pm25: float = 0.0         # μg/m³
    pm10: float = 0.0         # μg/m³
    components: dict = field(default_factory=dict)
    error: str = ""


@dataclass(frozen=True)
class PingResult:
    """Outcome of one ping/curl check against a single configured target.

    ``kind`` mirrors the target's ``type`` ("ping" | "curl"); ``target`` is
    the host or URL that was checked. ``ok`` is the up/down verdict (ping =
    reachable, curl = expected HTTP status). ``latency_ms`` is the measured
    round-trip in milliseconds (``0.0`` when unknown), and ``status_code``
    is the HTTP status for curl targets (``0`` for ping or on failure).
    ``checked_at`` is the ``time.time()`` of the completed check.
    """

    name: str = ""
    kind: str = ""                  # "ping" | "curl"
    target: str = ""                # host (ping) or url (curl)
    ok: bool = False
    latency_ms: float = 0.0
    status_code: int = 0            # HTTP status (curl only; 0 when N/A)
    error: str = ""
    checked_at: float = 0.0         # time.time() of the last check


@dataclass(frozen=True)
class PingsStats:
    """Latest snapshot of all ping/curl targets — mirrors ``WeatherStats``.

    Populated by ``PingsClient``'s background refresh thread. ``available``
    turns True once at least one check has completed (even if every target
    is down); ``error`` carries a client-level failure (e.g. all targets
    unreachable) and is empty on the happy path. ``last_check`` is the
    ``time.time()`` of the most recent completed check, or ``0.0`` before
    the first one lands.
    """

    available: bool = False
    targets: list[PingResult] = field(default_factory=list)
    error: str = ""
    last_check: float = 0.0


@dataclass(frozen=True)
class GoUsageMeter:
    """One OpenCode Go allowance window (5-hour, weekly or monthly).

    ``percent`` is the share of the allowance used (0–100). ``resets_at``
    is the reset moment as an epoch-seconds timestamp (``0.0`` when the
    API didn't give a parsable date). ``status`` is the raw API status
    (``"ok"`` or ``"rate-limited"``); ``limited`` is the convenience flag.
    """

    percent: float = 0.0
    resets_at: float = 0.0
    status: str = "ok"
    limited: bool = False


@dataclass(frozen=True)
class GoUsageStats:
    """OpenCode Go usage limits snapshot — mirrors ``PingsStats`` shape.

    ``rolling`` is the 5-hour window, ``weekly`` the weekly allowance and
    ``monthly`` the monthly allowance. ``available`` is True once a fetch
    has succeeded; ``error`` carries the reason the tile is empty when
    disabled, unconfigured or the API failed.
    """

    available: bool = False
    rolling: GoUsageMeter = field(default_factory=GoUsageMeter)
    weekly: GoUsageMeter = field(default_factory=GoUsageMeter)
    monthly: GoUsageMeter = field(default_factory=GoUsageMeter)
    error: str = ""
    last_fetch: float = 0.0


@dataclass(frozen=True)
class SensorSnapshot:
    """All live data needed to render one frame."""

    timestamp: float = field(default_factory=time.time)
    cpu: CpuStats = field(default_factory=CpuStats)
    gpu: GpuStats = field(default_factory=GpuStats)
    mem: MemDiskStats = field(default_factory=MemDiskStats)
    net: NetStats = field(default_factory=NetStats)
    weather: WeatherStats = field(default_factory=WeatherStats)
    air_quality: AirQualityStats = field(default_factory=AirQualityStats)
    pings: PingsStats = field(default_factory=PingsStats)
    opencode_go: GoUsageStats = field(default_factory=GoUsageStats)
