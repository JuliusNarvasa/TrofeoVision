"""PIL-based dashboard renderer for the Thermalright Trofeo Vision 9.16".

Buffer is 462x1920 portrait. Each frame is drawn from a SensorSnapshot.

Design notes:
    * All measurements in pixels at native resolution — no scaling.
    * The visual style is monochrome (matching the reference image),
      with subtle gray accents and white cards on a light gray background.
    * Every draw helper is small and self-contained so the layout is
      easy to tweak.
"""

from __future__ import annotations

import io
import math
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from PIL import Image, ImageChops, ImageDraw, ImageFont

from .sensors_types import SensorSnapshot
from .weather import (
    WeatherImages,
    greeting_for_bucket,
    icon_to_state,
    time_bucket,
)
from .air_quality import (
    AirQualityImages,
    greeting_for_bucket as aq_greeting_for_bucket,
    time_bucket as aq_time_bucket,
    aqi_to_state,
    aqi_category_label,
)
from .opencode_go import format_resets_in


# ─────────────────────────────────────────────────────────────────────────────
# Color palette — swappable via set_theme() at the start of each frame.
# Defaults to LIGHT so renderers that don't pass a ThemeConfig still produce
# the original look.
# ─────────────────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Theme:
    """All color slots used by the renderer.

    Two presets are provided: ``Theme.light()`` (default — matches the
    reference image) and ``Theme.dark()`` (low-light friendly). Pass a
    ``Theme`` to ``set_theme()`` once per frame to swap the active palette;
    the rest of the renderer reads from the ``C`` class as before.
    """

    name: str
    bg: tuple          # page background
    card: tuple        # card surface
    card_edge: tuple   # card border
    shadow: tuple      # drop-shadow tint under cards
    divider: tuple     # horizontal rules + cross-dividers in misc strip
    title: tuple       # section / card headers
    label: tuple       # field labels (medium emphasis)
    value: tuple       # primary values
    value_dim: tuple   # secondary values
    bar_bg: tuple
    bar_fill: tuple
    tag_bg: tuple      # "ON DEMAND" pill background
    tag_fg: tuple      # pill text
    accent: tuple      # reserved for tiny highlights
    time_fg: tuple     # clock glyph stroke in TIME card
    # History-chart series colors.
    usage_line: tuple
    temp_line: tuple
    power_line: tuple
    # Greeting-tile text (drawn on top of a photo background — same in both
    # themes; the readability gradient overlay is what makes text legible).
    greet_fg: tuple
    greet_dim: tuple

    @classmethod
    def light(cls) -> "Theme":
        """The original monochrome light palette (matches the reference image)."""
        return cls(
            name="light",
            bg=(240, 240, 244),
            card=(255, 255, 255),
            card_edge=(228, 228, 232),
            shadow=(220, 220, 225),
            divider=(235, 235, 240),
            title=(24, 24, 28),
            label=(130, 130, 138),
            value=(30, 30, 34),
            value_dim=(90, 90, 98),
            bar_bg=(235, 235, 240),
            bar_fill=(60, 60, 68),
            tag_bg=(28, 28, 32),
            tag_fg=(255, 255, 255),
            accent=(30, 144, 255),
            time_fg=(28, 28, 28),
            usage_line=(50, 50, 58),
            temp_line=(220, 130, 50),
            power_line=(60, 130, 200),
            greet_fg=(255, 255, 255),
            greet_dim=(220, 220, 228),
        )

    @classmethod
    def dark(cls) -> "Theme":
        """Low-light friendly palette. Designed for an OLED-style dark surface
        with inverted pill (bright bg + dark text) so the "ON DEMAND" tag
        still pops against the now-dark card surface.
        """
        return cls(
            name="dark",
            bg=(18, 18, 22),
            card=(32, 32, 38),
            card_edge=(60, 60, 70),
            shadow=(0, 0, 0),           # invisible on dark bg — that's fine
            divider=(55, 55, 65),
            title=(240, 240, 248),
            label=(155, 155, 165),
            value=(245, 245, 250),
            value_dim=(170, 170, 180),
            bar_bg=(50, 50, 60),
            bar_fill=(220, 220, 230),
            tag_bg=(240, 240, 248),     # inverted: bright pill on dark card
            tag_fg=(24, 24, 28),
            accent=(30, 144, 255),
            time_fg=(245, 245, 250),
            usage_line=(220, 220, 230), # inverted from dark gray to light gray
            temp_line=(240, 160, 80),   # slightly brighter orange for dark bg
            power_line=(100, 170, 230), # slightly brighter blue for dark bg
            greet_fg=(255, 255, 255),
            greet_dim=(220, 220, 228),
        )


class C:
    """Color slots read by every drawing helper.

    Treated as a swappable singleton — ``set_theme()`` overwrites these
    class attributes at the start of each frame. Keeping the read sites
    pointed at ``C.XXX`` (instead of threading a Theme parameter through
    every helper) means existing call sites don't change.
    """
    BG          = (240, 240, 244)
    CARD        = (255, 255, 255)
    CARD_EDGE   = (228, 228, 232)
    SHADOW      = (220, 220, 225)
    DIVIDER     = (235, 235, 240)
    TITLE       = ( 24,  24,  28)
    LABEL       = (130, 130, 138)
    VALUE       = ( 30,  30,  34)
    VALUE_DIM   = ( 90,  90,  98)
    BAR_BG      = (235, 235, 240)
    BAR_FILL    = ( 60,  60,  68)
    TAG_BG      = ( 28,  28,  32)
    TAG_FG      = (255, 255, 255)
    ACCENT      = ( 30, 144, 255)
    TIME_FG     = ( 28,  28,  28)
    USAGE_LINE  = ( 50,  50,  58)
    TEMP_LINE   = (220, 130,  50)
    POWER_LINE  = ( 60, 130, 200)
    GREET_FG    = (255, 255, 255)
    GREET_DIM   = (220, 220, 228)


def set_theme(theme: Theme) -> None:
    """Swap the active palette. Call once at the start of each frame.

    All drawing helpers read from the ``C`` class, so this single call
    changes the look of every subsequent draw within the frame.
    """
    C.BG         = theme.bg
    C.CARD       = theme.card
    C.CARD_EDGE  = theme.card_edge
    C.SHADOW     = theme.shadow
    C.DIVIDER    = theme.divider
    C.TITLE      = theme.title
    C.LABEL      = theme.label
    C.VALUE      = theme.value
    C.VALUE_DIM  = theme.value_dim
    C.BAR_BG     = theme.bar_bg
    C.BAR_FILL   = theme.bar_fill
    C.TAG_BG     = theme.tag_bg
    C.TAG_FG     = theme.tag_fg
    C.ACCENT     = theme.accent
    C.TIME_FG    = theme.time_fg
    C.USAGE_LINE = theme.usage_line
    C.TEMP_LINE  = theme.temp_line
    C.POWER_LINE = theme.power_line
    C.GREET_FG   = theme.greet_fg
    C.GREET_DIM  = theme.greet_dim


def should_use_dark_theme(hour: int, *, dark_start: int, dark_end: int) -> bool:
    """Whether the given local hour falls inside the dark-mode window.

    Handles a midnight-wrapping window (e.g. dark 18-6 means 18:00–05:59)
    as well as a non-wrapping one (e.g. dark 20-23 means 20:00–22:59).
    If ``dark_start == dark_end`` the window is treated as disabled (always
    light) so a misconfigured value doesn't make the whole day dark.
    """
    if dark_start == dark_end:
        return False
    if dark_start < dark_end:
        return dark_start <= hour < dark_end
    # dark_start > dark_end → wraps midnight
    return hour >= dark_start or hour < dark_end


def resolve_theme(theme_cfg: Any, dt: Optional[datetime] = None) -> Theme:
    """Pick the active Theme from a ThemeConfig (or None for default light).

    ``mode`` is "auto" (time-based), "light", or "dark". When "auto", the
    current local hour is checked against ``dark_start_hour`` /
    ``dark_end_hour`` (which may wrap midnight, e.g. 18-6).
    """
    if theme_cfg is None:
        return Theme.light()
    mode = getattr(theme_cfg, "mode", "auto")
    if mode == "dark":
        return Theme.dark()
    if mode == "light":
        return Theme.light()
    # auto
    when = dt if dt is not None else datetime.now()
    dark = should_use_dark_theme(
        when.hour,
        dark_start=int(getattr(theme_cfg, "dark_start_hour", 18)),
        dark_end=int(getattr(theme_cfg, "dark_end_hour", 6)),
    )
    return Theme.dark() if dark else Theme.light()


# ─────────────────────────────────────────────────────────────────────────────
# Typography — bumped for readability on the 9.16" LCD (small viewing distance).
# ─────────────────────────────────────────────────────────────────────────────
class T:
    SECTION     = 28
    HERO_BIG    = 72     # big % number
    HERO_LABEL  = 18     # "CPU USAGE"
    GRID_LBL    = 14     # "CPU FAN", "CLOCK", etc
    GRID_VAL    = 22     # main value (bigger so the measurement reads at distance)
    GRID_UNIT   = 14     # inline unit suffix ("MHz", "RPM") — still smaller + dimmer than value
    HERO_SUB_LBL = 18    # "TEMP", "POWER"
    HERO_SUB_VAL = 24    # "54°", "48W"
    METRIC_VAL  = 42     # RAM/ROM big
    METRIC_LBL  = 17
    CARD_TITLE  = 18     # "NETWORK SPEED", "TIME", "WEATHER"
    NET_VAL     = 30
    NET_LBL     = 15     # "UP", "DOWN"
    TIME_VAL    = 38
    TIME_LBL    = 19     # day + date
    WX_BIG      = 44
    WX_LOC      = 15
    WX_DAY      = 17
    WX_HI       = 19
    FOOTER      = 14
    TAG         = 14     # "ON DEMAND" pill text
    HIST_TITLE  = 11     # history-chart header label
    HIST_DOT    = 11     # history-chart legend dots (font size for spacing)
    # Greeting-tile typography (sits over a photo background).
    GREETING     = 30    # "Good evening, Bambaw"
    GREET_LOC    = 18    # location + condition secondary lines
    GREET_TEMP   = 84    # big temperature
    GREET_COND   = 26    # condition text (right side)
    GREET_HILO   = 18    # hi/lo + feels-like line


# ─────────────────────────────────────────────────────────────────────────────
# Font loading — use Microsoft YaHei (same as TRCC) on Windows, with fallbacks.
# ─────────────────────────────────────────────────────────────────────────────
_FONT_CACHE: dict[tuple[str, int], Any] = {}
# Cache for `_text_wh` measurements. Many labels (section "ON DEMAND" pill,
# chart legend "USE"/"TEMP"/"PWR", misc grid labels) are static and called
# every frame; ``draw.textbbox`` walks font internals each call. We key on
# ``(text, id(font))`` — fonts are kept alive by `_FONT_CACHE`, so their
# object ids are stable for the program's lifetime.
_TEXT_WH_CACHE: dict[tuple[str, int], tuple[int, int]] = {}
# Pre-baked rounded + gradient masks for the greeting tile. Inputs (w, h,
# radius) are constant for the one call site, so the 280-row PIL gradient
# loop and the pieslice mask only need to run once. Cached here so the
# per-frame draw path just does an ImageChops lookup.
_GREETING_MASK_CACHE: dict[tuple, Image.Image] = {}


def _font(name: str, size: int):
    key = (name, size)
    cached = _FONT_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        f = ImageFont.truetype(name, size=size)
    except OSError:
        f = ImageFont.load_default(size=size)
    _FONT_CACHE[key] = f
    return f


# Windows ships these. We try them in order.
YAHEI = "msyh.ttc"
SEGOE  = "seguisb.ttf"


# ─────────────────────────────────────────────────────────────────────────────
# Drawing primitives
# ─────────────────────────────────────────────────────────────────────────────
def _round_rect(draw: ImageDraw.ImageDraw, xy, radius, fill=None, outline=None, width=1):
    draw.rounded_rectangle(xy, radius=radius, fill=fill, outline=outline, width=width)


def _shadow_rect(draw: ImageDraw.ImageDraw, xy, radius, offset=(0, 6)):
    """Cheap drop shadow: draw offset gray rounded rect underneath."""
    x0, y0, x1, y1 = xy
    sx0, sy0 = x0 + offset[0], y0 + offset[1]
    sx1, sy1 = x1 + offset[0], y1 + offset[1]
    draw.rounded_rectangle((sx0, sy0, sx1, sy1), radius=radius, fill=C.SHADOW)


def _bar(draw: ImageDraw.ImageDraw, x, y, w, h, pct: float):
    """Draw a thin progress bar. pct in [0, 100]."""
    pct = max(0.0, min(100.0, pct))
    _round_rect(draw, (x, y, x + w, y + h), radius=h // 2, fill=C.BAR_BG)
    fill_w = max(2, int(w * (pct / 100.0)))
    if fill_w > 0:
        _round_rect(draw, (x, y, x + fill_w, y + h), radius=h // 2, fill=C.BAR_FILL)


def _text(draw, xy, text, font, fill=C.VALUE, anchor="la"):
    draw.text(xy, text, font=font, fill=fill, anchor=anchor)


def _text_wh(draw, text, font):
    """Return (w, h) of text in given font.

    Result depends only on (text, font), so we cache it at module scope.
    The ``draw`` arg is unused on cache hits.
    """
    key = (text, id(font))
    cached = _TEXT_WH_CACHE.get(key)
    if cached is not None:
        return cached
    bbox = draw.textbbox((0, 0), text, font=font)
    size = (bbox[2] - bbox[0], bbox[3] - bbox[1])
    _TEXT_WH_CACHE[key] = size
    return size


# ─────────────────────────────────────────────────────────────────────────────
# Card builders
# ─────────────────────────────────────────────────────────────────────────────
def draw_section_header(draw: ImageDraw.ImageDraw, y: int, title: str) -> int:
    """Draw a section header (small caps + horizontal rule). Returns new y.

    Returns ``y + 46`` so the gap between the header text bottom and the
    next card top matches the 16-px gap above the header (where the
    previous card ends + 16 px). The text itself is ~28 px tall, so this
    leaves 18 px of padding between the text and the card.
    """
    font = _font(YAHEI, T.SECTION)
    _text(draw, (24, y), title.upper(), font=font, fill=C.TITLE)
    w, _ = _text_wh(draw, title.upper(), font)
    rule_y = y + 16
    draw.line((24 + w + 12, rule_y, 462 - 24, rule_y), fill=C.DIVIDER, width=1)
    return y + 46


def draw_usage_hero(draw, x, y, w, h, big_value: str, label: str, temp_str: str,
                     power_str: str, tag: str = "ON DEMAND",
                     history: Optional[list] = None):
    """Big-number hero card with usage, temp, power, and a horizontal chart strip.

    Designed for a wide-but-short card (414×340 in the current layout).
    The full card width is used so the history chart is ~2× wider than the
    old side-by-side layout — gives the line plot real horizontal room to
    show trends without being cramped.

    Layout:
        [TAG]                              <-- top-left pill
        20%   CPU USAGE     TEMP 54°       <-- big number + label on left,
                              POWER 48W       stats stacked on right
        [──── history chart strip ────]    <-- full card width, below stats

    ``history`` is a list of (usage%, temp°C, powerW) tuples, oldest first.
    When omitted, the chart area is left blank (still gets its card frame).
    """
    card_xy = (x, y, x + w, y + h)
    _shadow_rect(draw, card_xy, radius=14)
    _round_rect(draw, card_xy, radius=14, fill=C.CARD, outline=C.CARD_EDGE)

    # Tag pill (top-left) — text vertically centered using anchor="lm" (left-middle).
    tag_font = _font(SEGOE, T.TAG)
    tag_text = tag
    tw, th = _text_wh(draw, tag_text, tag_font)
    pad_x, pad_y = 12, 8
    pill_xy = (x + 20, y + 20, x + 20 + tw + pad_x * 2, y + 20 + th + pad_y * 2)
    _round_rect(draw, pill_xy, radius=6, fill=C.TAG_BG)
    # Center text horizontally and vertically inside the pill using anchor="lm".
    pill_cy = (pill_xy[1] + pill_xy[3]) // 2
    _text(draw, (x + 20 + pad_x, pill_cy), tag_text,
          font=tag_font, fill=C.TAG_FG, anchor="lm")

    # ── Big number + label (left column) ────────────────────────────
    big_font = _font(SEGOE, T.HERO_BIG)
    lbl_font = _font(SEGOE, T.HERO_LABEL)
    _text(draw, (x + 20, y + 50), big_value, font=big_font, fill=C.VALUE)
    _text(draw, (x + 20, y + 50 + T.HERO_BIG + 8),
          label.upper(), font=lbl_font, fill=C.LABEL)

    # ── TEMP and POWER stacked on the right side ────────────────────
    small = _font(SEGOE, T.HERO_SUB_LBL)
    val = _font(SEGOE, T.HERO_SUB_VAL)
    # Right column starts a bit past card mid-line so the big number has
    # room to breathe. Value column offset to the right of the label so
    # values are visually grouped.
    right_label_x = x + w // 2 + 30
    right_val_x = right_label_x + 90
    _text(draw, (right_label_x, y + 50), "TEMP", font=small, fill=C.LABEL)
    _text(draw, (right_val_x, y + 50), temp_str, font=val, fill=C.VALUE)
    _text(draw, (right_label_x, y + 92), "POWER", font=small, fill=C.LABEL)
    _text(draw, (right_val_x, y + 92), power_str, font=val, fill=C.VALUE)

    # ── History chart strip — full card width ───────────────────────
    # Below the stats area; height is whatever the card has left after
    # the stats block + 20px bottom padding.
    chart_x = x + 20
    chart_y = y + 180
    chart_w = w - 40
    chart_h = h - 180 - 20
    samples = history if history is not None else []
    draw_mixed_history_chart(draw, chart_x, chart_y, chart_w, chart_h,
                             samples)


def draw_side_grid(draw, x, y, w, h, items):
    """2x2 grid for the right side of a hero card.

    items can be (label, value) or (label, value, unit). When a unit is
    provided, it's rendered inline after the value in a smaller font — so
    "1342" + " MHz" both fit comfortably inside a narrow cell.
    """
    _round_rect(draw, (x, y, x + w, y + h), radius=14, fill=C.CARD, outline=C.CARD_EDGE)
    pad_x = 16
    pad_y = 18
    col_w = (w - pad_x * 2 - pad_y) // 2
    row_h = (h - pad_y * 3) // 2
    lbl_font = _font(SEGOE, T.GRID_LBL)
    val_font = _font(SEGOE, T.GRID_VAL)
    unit_font = _font(SEGOE, T.GRID_UNIT)
    for idx, item in enumerate(items[:4]):
        # Accept (label, value) or (label, value, unit).
        if len(item) == 2:
            label, value = item
            unit = None
        else:
            label, value, unit = item
        col = idx % 2
        row = idx // 2
        cx = x + pad_y + col * (col_w + pad_y)
        cy = y + pad_x + row * (row_h + pad_x)
        _, lh = _text_wh(draw, label.upper(), lbl_font)
        _text(draw, (cx, cy), label.upper(), font=lbl_font, fill=C.LABEL)
        val_y = cy + lh + 14
        _text(draw, (cx, val_y), value, font=val_font, fill=C.VALUE)
        if unit:
            vw, _ = _text_wh(draw, value, val_font)
            # Vertically center the smaller unit against the larger value glyph.
            unit_y = val_y + (T.GRID_VAL - T.GRID_UNIT) // 2
            _text(draw, (cx + vw + 4, unit_y),
                  unit, font=unit_font, fill=C.LABEL)


def draw_misc_strip(draw, x, y, w, h, items):
    """2×2 grid of sub-stats inside ONE big card.

    Sits below the hero card. All four cells share a single rounded
    rectangle, separated by a vertical divider (between columns) and a
    horizontal divider (between rows). In each cell the label sits at
    top-left and the value sits at bottom-right (right-aligned), so the
    four cells read as a balanced 2×2 dashboard.

    items can be (label, value) or (label, value, unit). When a unit is
    provided it's rendered inline after the value in a smaller font —
    same pattern as draw_side_grid.
    """
    # Single shared card for the whole 2×2.
    _round_rect(draw, (x, y, x + w, y + h), radius=14, fill=C.CARD, outline=C.CARD_EDGE)
    pad_outer = 16
    cols = 2
    rows = 2
    cell_w = (w - pad_outer * 2) // cols
    cell_h = (h - pad_outer * 2) // rows
    lbl_font = _font(SEGOE, T.GRID_LBL)
    val_font = _font(SEGOE, T.GRID_VAL)
    unit_font = _font(SEGOE, T.GRID_UNIT)

    # Cross dividers — vertical down the middle, horizontal across the middle.
    # Inset by ``pad_outer`` so the lines don't kiss the rounded corners.
    cx_mid = x + pad_outer + cell_w
    cy_mid = y + pad_outer + cell_h
    draw.line((cx_mid, y + pad_outer, cx_mid, y + h - pad_outer),
              fill=C.DIVIDER, width=1)
    draw.line((x + pad_outer, cy_mid, x + w - pad_outer, cy_mid),
              fill=C.DIVIDER, width=1)

    for idx, item in enumerate(items[:4]):
        if len(item) == 2:
            label, value = item
            unit = None
        else:
            label, value, unit = item
        col = idx % cols
        row = idx // cols
        # Cell origin (top-left of the cell, after pad_outer).
        cell_x = x + pad_outer + col * cell_w
        cell_y = y + pad_outer + row * cell_h
        cell_right = cell_x + cell_w
        cell_bottom = cell_y + cell_h
        # Inset for label/values so they don't sit flush against the
        # divider lines (the right-column label was touching the divider
        # before this padding was added).
        inner_pad_x = 12
        inner_pad_y = 8   # extra room above the label so the bottom-row
                           # header doesn't sit right on the horizontal divider
        # Label at top-left of the cell, offset by inner_pad so it has
        # breathing room from both the card edge (left col) and the
        # divider (right col).
        _text(draw, (cell_x + inner_pad_x, cell_y + inner_pad_y), label.upper(),
              font=lbl_font, fill=C.LABEL)
        # Value (with unit glued to its right) is centered in the cell —
        # both horizontally and vertically — so each quadrant reads as a
        # balanced labelled cell rather than left/right-anchored.
        vw, vh = _text_wh(draw, value, val_font)
        uw = _text_wh(draw, unit, unit_font)[0] if unit else 0
        gap = 4
        combined_w = vw + (gap + uw if unit else 0)
        pair_x = cell_x + (cell_w - combined_w) // 2
        val_y = cell_y + (cell_h - vh) // 2
        _text(draw, (pair_x, val_y), value, font=val_font, fill=C.VALUE)
        if unit:
            # Vertically center the smaller unit against the larger value glyph.
            uh = _text_wh(draw, unit, unit_font)[1]
            unit_y = val_y + (vh - uh) // 2
            _text(draw, (pair_x + vw + gap, unit_y), unit,
                  font=unit_font, fill=C.LABEL)


def draw_mixed_history_chart(draw, x, y, w, h, samples, label: str = ""):
    """Small mixed line chart: usage / temp / power, all normalized.

    ``samples`` is a list of ``(usage%, temp°C, powerW)`` tuples, oldest
    first. Each series is normalized against its own floor (so the line
    stays in the same vertical position even when the absolute value is
    low) — this gives stable visual range across loads.

    The card has an optional title row (pass ``label=""`` to skip) plus
    3 colored legend dots on the right, then a plot area with 2 gridlines
    and the three lines drawn on top.
    """
    _round_rect(draw, (x, y, x + w, y + h), radius=10,
                fill=C.CARD, outline=C.CARD_EDGE)

    # ── Header row (optional title + legend dots) ──────────────────
    title_font = _font(SEGOE, T.HIST_TITLE)
    if label:
        _text(draw, (x + 12, y + 8), label, font=title_font, fill=C.LABEL)

    # 3 colored dots, right-aligned in the header row, each with a tiny
    # abbreviated label so the user knows what each color means.
    dot_meta = [
        ("USE",  C.USAGE_LINE),
        ("TEMP", C.TEMP_LINE),
        ("PWR",  C.POWER_LINE),
    ]
    dot_label_font = _font(SEGOE, T.HIST_DOT)
    leg_right = x + w - 10
    # Build right-to-left so we can right-align cleanly.
    for name, color in reversed(dot_meta):
        lw, _ = _text_wh(draw, name, dot_label_font)
        leg_right -= lw
        _text(draw, (leg_right, y + 8), name, font=dot_label_font,
              fill=C.LABEL, anchor="la")
        leg_right -= 4
        leg_right -= 8  # dot width
        dot_cy = y + 8 + T.HIST_DOT // 2
        draw.ellipse((leg_right, dot_cy - 3, leg_right + 6, dot_cy + 3),
                     fill=color)
        leg_right -= 12  # gap before next legend group

    # ── Inner plot area ─────────────────────────────────────────────
    pad_l, pad_r = 12, 12
    # The legend dots sit in the top ~22 px of the strip — pad_t must clear
    # them so a maxed-out series can't touch the legend text. 26 gives ~4 px
    # of breathing room even when font rendering runs slightly taller than
    # expected.
    pad_t = 26 if not label else 30
    pad_b = 14         # leave a little breathing room at the bottom
    px = x + pad_l
    py = y + pad_t
    pw = w - pad_l - pad_r
    ph = h - pad_t - pad_b

    # Faint gridlines (baseline + 2 upper divisions)
    draw.line((px, py + ph, px + pw, py + ph), fill=C.DIVIDER, width=1)
    for i in (1, 2):
        gy = py + int(ph * i / 3)
        draw.line((px, gy, px + pw, gy), fill=C.DIVIDER, width=1)

    if len(samples) < 2:
        return  # need at least two points to draw a line

    # ── Draw each series ────────────────────────────────────────────
    # Floor values give visual stability when the actual data is low —
    # e.g. CPU temp floor 60°C keeps the line from "stuck to the bottom"
    # when the chip is idle at 40°C.
    series_cfg = [
        (C.USAGE_LINE, 100.0, [s[0] for s in samples]),  # usage %
        (C.TEMP_LINE,   60.0, [s[1] for s in samples]),  # °C
        (C.POWER_LINE,  80.0, [s[2] for s in samples]),  # W
    ]
    n = len(samples)
    for color, floor, values in series_cfg:
        if not values:
            continue
        max_v = max(floor, max(values))
        pts = []
        for i, v in enumerate(values):
            xi = px + int(pw * i / max(1, n - 1))
            ratio = max(0.0, min(1.0, v / max_v))
            yi = py + ph - int(ph * ratio)
            pts.append((xi, yi))
        if len(pts) >= 2:
            draw.line(pts, fill=color, width=2)


def draw_metric_card(draw, x, y, w, h, value: str, label: str, pct: float):
    """Small bottom-row card (RAM / ROM) with big number + label + bar."""
    _shadow_rect(draw, (x, y, x + w, y + h), radius=12)
    _round_rect(draw, (x, y, x + w, y + h), radius=12, fill=C.CARD, outline=C.CARD_EDGE)
    val_font = _font(SEGOE, T.METRIC_VAL)
    lbl_font = _font(SEGOE, T.METRIC_LBL)
    _text(draw, (x + 18, y + 18), value, font=val_font, fill=C.VALUE)
    _text(draw, (x + 18, y + 70), label.upper(), font=lbl_font, fill=C.LABEL)
    _bar(draw, x + 18, y + h - 20, w - 36, 6, pct)


def draw_network_card(draw, x, y, w, h, up: str, down: str):
    """NETWORK SPEED card with UP / DOWN rows."""
    _shadow_rect(draw, (x, y, x + w, y + h), radius=12)
    _round_rect(draw, (x, y, x + w, y + h), radius=12, fill=C.CARD, outline=C.CARD_EDGE)
    title_font = _font(SEGOE, T.CARD_TITLE)
    val_font = _font(SEGOE, T.NET_VAL)
    lbl_font = _font(SEGOE, T.NET_LBL)

    _text(draw, (x + 18, y + 16), "NETWORK SPEED", font=title_font, fill=C.TITLE)

    # UP row
    _text(draw, (x + 18, y + 64), "UP", font=lbl_font, fill=C.LABEL)
    _text(draw, (x + w - 18, y + 56), up, font=val_font, fill=C.VALUE, anchor="ra")
    # Down row
    _text(draw, (x + 18, y + 110), "DOWN", font=lbl_font, fill=C.LABEL)
    _text(draw, (x + w - 18, y + 102), down, font=val_font, fill=C.VALUE, anchor="ra")


def draw_time_card(draw, x, y, w, h, now: datetime):
    """TIME card with day name, time, date, plus a small clock icon."""
    _shadow_rect(draw, (x, y, x + w, y + h), radius=12)
    _round_rect(draw, (x, y, x + w, y + h), radius=12, fill=C.CARD, outline=C.CARD_EDGE)
    title_font = _font(SEGOE, T.CARD_TITLE)
    time_font = _font(SEGOE, T.TIME_VAL)
    date_font = _font(SEGOE, T.TIME_LBL)

    _text(draw, (x + 18, y + 16), "TIME", font=title_font, fill=C.TITLE)
    # Draw a small clock icon whose hands reflect the current time.
    # No second hand — at ~4 FPS the second tick would just stutter, and the
    # card's own time text doesn't show seconds.
    cx, cy, r = x + w - 36, y + 38, 18
    draw.ellipse((cx - r, cy - r, cx + r, cy + r), outline=C.TIME_FG, width=2)
    minute_angle = (now.minute + now.second / 60.0) * 6.0           # 0° = 12, cw
    hour_angle = (now.hour % 12 + now.minute / 60.0) * 30.0         # 0° = 12, cw
    # 12 o'clock = "up" on screen (y increases downward) → subtract 90°.
    m_rad = math.radians(minute_angle - 90.0)
    h_rad = math.radians(hour_angle - 90.0)
    # minute hand (longer, thinner): from center → 80% of radius.
    draw.line((cx, cy, cx + (r - 4) * math.cos(m_rad),
               cy + (r - 4) * math.sin(m_rad)), fill=C.TIME_FG, width=2)
    # hour hand (shorter): from center → 55% of radius.
    draw.line((cx, cy, cx + (r - 8) * math.cos(h_rad),
               cy + (r - 8) * math.sin(h_rad)), fill=C.TIME_FG, width=2)
    # 12-hour with AM/PM, no leading zero on hour ("6:15 PM").
    time_str = now.strftime("%I:%M %p").lstrip("0")
    _text(draw, (x + 18, y + 54), time_str, font=time_font, fill=C.VALUE)
    day_str = now.strftime("%a").upper()
    date_str = now.strftime("%Y-%m-%d")
    _text(draw, (x + 18, y + 100), day_str, font=date_font, fill=C.LABEL)
    _text(draw, (x + 18, y + 124), date_str, font=date_font, fill=C.LABEL)


def draw_clock_icon(draw, cx, cy, r):
    """Small clock glyph: circle outline + minute hand up + hour hand right."""
    draw.ellipse((cx - r, cy - r, cx + r, cy + r), outline=C.VALUE, width=2)
    draw.line((cx, cy, cx, cy - r + 4), fill=C.VALUE, width=2)
    draw.line((cx, cy, cx + r - 7, cy + 2), fill=C.VALUE, width=2)


def _apply_gradient_overlay(image: Image.Image, x: int, y: int, w: int, h: int,
                             max_alpha: int = 90):
    """Paint a vertical top→bottom dark gradient over (x, y, w, h).

    Ensures the greeting-tile text stays legible across any photo
    background — even the bright noon images. ``max_alpha`` is the alpha
    value (0-255) at the bottom of the gradient; the top stays 0 so
    bright skies in the photos are preserved.
    """
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    for row in range(h):
        # Quadratic falloff so the bottom is darker faster — text rows sit
        # near the bottom of the tile, so a stronger gradient there helps.
        ratio = row / max(1, h - 1)
        a = int(max_alpha * ratio * ratio)
        od.line([(0, row), (w, row)], fill=(0, 0, 0, a))
    image.paste(overlay, (x, y), overlay)


def _make_rounded_mask(w: int, h: int, radius: int) -> Image.Image:
    """Build a binary rounded-rectangle mask of size (w, h).

    Implemented manually with 4 pieslices + an interior rect because
    Pillow's ``ImageDraw.rounded_rectangle`` is marked experimental and
    effectively ignores the ``radius`` argument in some versions (only
    chamfers a couple of corner pixels). The pieslice + rect combo draws
    a true quarter-circle at every corner.

    Cached by (w, h, radius) — the same inputs always produce the same
    pixels, and the greeting tile is the only call site so the cache
    stays bounded.
    """
    key = (w, h, radius)
    cached = _GREETING_MASK_CACHE.get(key)
    if cached is not None:
        return cached
    r = max(0, min(radius, w // 2, h // 2))
    mask = Image.new("L", (w, h), 0)
    d = ImageDraw.Draw(mask)
    if r == 0:
        d.rectangle((0, 0, w - 1, h - 1), fill=255)
        _GREETING_MASK_CACHE[key] = mask
        return mask
    # Four corner pieslices fill the rounded quadrant at each corner.
    d.pieslice((0, 0, 2 * r - 1, 2 * r - 1), 180, 270, fill=255)
    d.pieslice((w - 2 * r, 0, w - 1, 2 * r - 1), 270, 360, fill=255)
    d.pieslice((0, h - 2 * r, 2 * r - 1, h - 1), 90, 180, fill=255)
    d.pieslice((w - 2 * r, h - 2 * r, w - 1, h - 1), 0, 90, fill=255)
    # Interior rectangle (excluding the four corner quadrants).
    d.rectangle((r, 0, w - r - 1, h - 1), fill=255)
    d.rectangle((0, r, w - 1, h - r - 1), fill=255)
    _GREETING_MASK_CACHE[key] = mask
    return mask


# Quadratic top→bottom dark gradient (max_alpha=110/255) intersected with
# the rounded mask. The greeting tile calls this with the same (w, h, radius)
# every frame, so cache the combined mask — the per-frame draw path becomes
# a single ``image.paste(..., combined)``.
def _make_greeting_overlay(w: int, h: int, radius: int,
                           max_alpha: int = 110) -> Image.Image:
    key = (w, h, radius, max_alpha)
    cached = _GREETING_MASK_CACHE.get(key)
    if cached is not None:
        return cached
    grad_alpha = Image.new("L", (w, h), 0)
    gd = ImageDraw.Draw(grad_alpha)
    for row in range(h):
        ratio = row / max(1, h - 1)
        a = int(max_alpha * ratio * ratio)
        gd.line([(0, row), (w - 1, row)], fill=a)
    rounded = _make_rounded_mask(w, h, radius)
    combined = ImageChops.multiply(grad_alpha, rounded)
    _GREETING_MASK_CACHE[key] = combined
    return combined


def _paste_rounded(image: Image.Image, source: Image.Image,
                   x: int, y: int, w: int, h: int, radius: int = 14):
    """Paste ``source`` into ``image`` at (x, y) clipped to a rounded rect.

    Used for the greeting tile so the photo background matches the rounded
    card corners of every other tile on the dashboard. Falls back to a
    plain paste if the source image is the wrong mode for alpha masking.
    """
    if source.size != (w, h):
        resample = getattr(Image.Resampling, "LANCZOS", Image.LANCZOS)
        source = source.resize((w, h), resample)
    mask = _make_rounded_mask(w, h, radius)
    try:
        image.paste(source, (x, y), mask)
    except ValueError:
        # Source has no alpha channel (e.g. "P" or "1" mode) — convert
        # to RGBA first so the mask has something to clip against.
        image.paste(source.convert("RGBA"), (x, y), mask)


def draw_greeting_tile(image: Image.Image, draw: ImageDraw.ImageDraw,
                       x: int, y: int, w: int, h: int,
                       snapshot: SensorSnapshot,
                       greeting_name: str,
                       weather_images: Optional[WeatherImages]):
    """Top-of-dashboard greeting + weather tile.

    Layout (414 × 268, full card width minus side margins) — vertical
    stack so the big temperature stays the focal point without colliding
    with the greeting horizontally:

        y+ 22  Good <time>, <name>                              ← greeting (left)
        y+ 56  • <location>                                     ← location (left, dim)
        y+ 95
        y+110  26°                       Mostly Cloudy          ← big temp (left), condition (right of temp)
        y+194  ↑30° ↓24° • Feels like 30°                       ← hi/lo + feels-like (left)

    Background: weather-state image from ``weather_images`` (falls back to
    a solid dark-blue if the asset set is missing). Both the photo AND
    the readability gradient are clipped to a rounded rect so the tile
    corners match every other card on the dashboard.

    The greeting text + bucket come from the local-time hour; if weather
    is disabled (``snapshot.weather.available=False``), the temp + hi/lo
    placeholders still render but show em-dashes.
    """
    radius = 14
    # ── 1. Background image (rounded) ──────────────────────────────────
    now = datetime.fromtimestamp(snapshot.timestamp)
    bucket = time_bucket(now)
    if weather_images is not None and snapshot.weather.available:
        state = icon_to_state(snapshot.weather.current_icon)
        bg = weather_images.get(state, bucket)
    else:
        # Weather not configured: pick a neutral background (clear + current
        # bucket so the tile still looks intentional).
        from .weather import TIME_BUCKETS, _FALLBACK_STATE, _FALLBACK_BUCKET
        state = _FALLBACK_STATE
        bucket = bucket if bucket in TIME_BUCKETS else _FALLBACK_BUCKET
        bg = weather_images.get(state, bucket) if weather_images is not None else None

    if bg is not None:
        _paste_rounded(image, bg, x, y, w, h, radius=radius)

    # ── 2. Readability overlay (rounded) ───────────────────────────────
    # Pre-baked combined mask: vertical gradient × rounded clip. Same inputs
    # every frame, so the heavy 280-row PIL loop runs once at first use.
    # ``paste`` only composites correctly when the source is RGB and the
    # mask is L; RGBA-on-L composites oddly.
    overlay_mask = _make_greeting_overlay(w, h, radius)
    image.paste((0, 0, 0), (x, y), overlay_mask)

    # ── 3. Text ─────────────────────────────────────────────────────────
    greet_font = _font(SEGOE, T.GREETING)
    loc_font   = _font(SEGOE, T.GREET_LOC)
    temp_font  = _font(SEGOE, T.GREET_TEMP)
    cond_font  = _font(SEGOE, T.GREET_COND)
    hilo_font  = _font(SEGOE, T.GREET_HILO)

    pad_x = 24

    # Greeting (top-left).
    greet_text = f"{greeting_for_bucket(bucket)}, {greeting_name}"
    _text(draw, (x + pad_x, y + 22), greet_text,
          font=greet_font, fill=C.GREET_FG)

    # Location + weather payload.
    wx = snapshot.weather
    if wx.available:
        location = wx.location or "—"
        temp_str = f"{int(round(wx.current_temp_c))}°"
        condition = _wx_condition_text(wx.current_icon)
        # Today's hi/lo from the first forecast entry (label == "Today").
        hi_lo = "—"
        for day in wx.forecast:
            if day.label == "Today":
                hi_lo = f"↑{int(round(day.high_c))}° ↓{int(round(day.low_c))}°"
                break
    else:
        location = "weather disabled"
        temp_str = "?°"
        condition = "—"
        hi_lo = "—"

    # Location (left, below greeting).
    _text(draw, (x + pad_x, y + 56),
          f"\u2022 {location}",  # bullet glyph as a stand-in for a pin icon
          font=loc_font, fill=C.GREET_DIM)

    # Big temperature (left, dominant). anchor="la" (default) so it grows
    # rightward but stays clear of the greeting column on the left.
    _text(draw, (x + pad_x, y + 110), temp_str,
          font=temp_font, fill=C.GREET_FG)

    # Condition (right of the temp, on the same baseline). Measure the
    # temp's width so we can offset the condition cleanly without overlap.
    temp_w, _ = _text_wh(draw, temp_str, temp_font)
    cond_x = x + pad_x + temp_w + 18
    _text(draw, (cond_x, y + 134), condition,
          font=cond_font, fill=C.GREET_FG)

    # Hi/lo + feels-like (bottom-left).
    feels_like_str = (
        f"{int(round(wx.current_feels_like_c))}°"
        if wx.current_feels_like_c > 0
        else "—"
    )
    hilo_text = f"{hi_lo}  \u2022  Feels like {feels_like_str}"
    _text(draw, (x + pad_x, y + h - 26), hilo_text,
          font=hilo_font, fill=C.GREET_DIM)


def draw_air_quality_tile(image: Image.Image, draw: ImageDraw.ImageDraw,
                          x: int, y: int, w: int, h: int,
                          snapshot: SensorSnapshot,
                          greeting_name: str,
                          air_quality_images: Optional[AirQualityImages]):
    """Top-of-dashboard greeting + air quality tile.

    Mirrors ``draw_greeting_tile``'s layout (414×268 area, same y-positions)
    so flipping between weather and air quality in the tray swaps the
    payload but keeps the visual rhythm identical. Layout::

        y+ 22  Good <time>, <name>                              ← greeting (left)
        y+ 56  • <location>                                     ← location (left, dim)
        y+110  3                          Moderate              ← big AQI (left), category (right)
        y+194  PM2.5 12.4 µg/m³ · PM10 18.0 µg/m³              ← pollutant line

    Background: AQI-state image from ``air_quality_images`` (falls back
    to a category-color vertical gradient). Both the photo AND the
    readability overlay are clipped to the same rounded rect as the
    weather tile so the corners match every other card.

    When air quality is disabled or fetch fails
    (``snapshot.air_quality.available=False``), the tile still renders
    with the greeting intact and em-dash placeholders for the payload.
    """
    radius = 14
    # ── 1. Background image (rounded) ──────────────────────────────────
    now = datetime.fromtimestamp(snapshot.timestamp)
    bucket = aq_time_bucket(now)
    aq = snapshot.air_quality
    if air_quality_images is not None and aq.available and aq.aqi_label:
        state = aq.aqi_label
        bg = air_quality_images.get(state, bucket)
    else:
        # Disabled / failed: show the "good" gradient so the tile still
        # looks intentional rather than blank or defaulting to a "severe"
        # color that would be misleading.
        state = "good"
        bg = air_quality_images.get(state, bucket) if air_quality_images is not None else None

    if bg is not None:
        _paste_rounded(image, bg, x, y, w, h, radius=radius)

    # ── 2. Readability overlay (rounded) — same as the weather tile ────
    overlay_mask = _make_greeting_overlay(w, h, radius)
    image.paste((0, 0, 0), (x, y), overlay_mask)

    # ── 3. Text ─────────────────────────────────────────────────────────
    greet_font = _font(SEGOE, T.GREETING)
    loc_font   = _font(SEGOE, T.GREET_LOC)
    aqi_font   = _font(SEGOE, T.GREET_TEMP)
    cat_font   = _font(SEGOE, T.GREET_COND)
    hilo_font  = _font(SEGOE, T.GREET_HILO)

    pad_x = 24

    # Greeting (top-left) — same string + same bucket logic as weather.
    greet_text = f"{aq_greeting_for_bucket(bucket)}, {greeting_name}"
    _text(draw, (x + pad_x, y + 22), greet_text,
          font=greet_font, fill=C.GREET_FG)

    # Location + payload.
    if aq.available:
        location = aq.location or "—"
        # Bare 1–5 integer — same vertical slot as the weather temp so the
        # big-number layout is visually consistent across modes.
        aqi_str = str(aq.aqi) if aq.aqi else "—"
        category = aqi_category_label(aq.aqi)
        # Pollutant line. Show PM2.5 + PM10 with one decimal — that's
        # what most AQI dashboards show, and the column width is plenty.
        pm25 = aq.pm25
        pm10 = aq.pm10
        pm25_str = f"{pm25:.1f}" if pm25 > 0 else "—"
        pm10_str = f"{pm10:.1f}" if pm10 > 0 else "—"
        pollutants = (
            f"PM2.5 {pm25_str} \u00b5g/m\u00b3  \u2022  "
            f"PM10 {pm10_str} \u00b5g/m\u00b3"
        )
    else:
        # Disabled state — surface the actionable next step. Open-Meteo
        # doesn't require an API key, so the only "disabled" reasons
        # are: ``enabled=false`` in config, or a fetch/parse error
        # (geocode miss, CAMS no-reading, network). The renderer
        # surfaces the error verbatim for the latter.
        if aq.error == "air quality disabled":
            location = "set [air_quality] enabled = true"
        else:
            location = aq.error or "weather station offline"
        aqi_str = "—"
        category = "—"
        pollutants = "PM2.5 —  •  PM10 —"

    # Location (left, below greeting).
    _text(draw, (x + pad_x, y + 56),
          f"\u2022 {location}",
          font=loc_font, fill=C.GREET_DIM)

    # Big AQI number (left, dominant). Bare integer; bare "—" when
    # unavailable so the layout doesn't shift between frames.
    _text(draw, (x + pad_x, y + 110), aqi_str,
          font=aqi_font, fill=C.GREET_FG)

    # Category label (right of the AQI, same baseline as the weather
    # tile's "Mostly Cloudy" treatment).
    aqi_w, _ = _text_wh(draw, aqi_str, aqi_font)
    cat_x = x + pad_x + aqi_w + 18
    _text(draw, (cat_x, y + 134), category,
          font=cat_font, fill=C.GREET_FG)

    # Pollutant line (bottom-left) — same y slot as the weather tile's
    # hi/lo + feels-like row.
    _text(draw, (x + pad_x, y + h - 26), pollutants,
          font=hilo_font, fill=C.GREET_DIM)


# Status-dot colors (fixed, not theme-swapped — the dot *is* the signal).
_PING_DOT_UP = (72, 200, 125)
_PING_DOT_DOWN = (230, 90, 90)
_PING_DOT_PENDING = (160, 160, 165)


def _ping_card_is_light() -> bool:
    """True when the active theme's card fill is light (luma > 128).

    The status dots above are deliberately theme-fixed, but *text* on this
    tile needs contrast against ``C.CARD`` which flips between themes.
    """
    card = C.CARD
    luma = (card[0] * 299 + card[1] * 587 + card[2] * 114) // 1000
    return luma > 128


def _ping_up_text_color():
    """Green tint for 'N up' — deeper green on light cards, bright on dark."""
    return (44, 152, 94) if _ping_card_is_light() else (118, 216, 150)


def _ping_down_text_color():
    """Dim-red tint for error detail lines — readable on both palettes."""
    return (182, 62, 62) if _ping_card_is_light() else (238, 150, 150)


def _ping_fit(draw, text, font, max_w: int) -> str:
    """Hard-clip ``text`` to ``max_w`` px wide with a trailing ellipsis."""
    text = str(text)
    if not text or _text_wh(draw, text, font)[0] <= max_w:
        return text
    while text and _text_wh(draw, text + "…", font)[0] > max_w:
        text = text[:-1]
    return text + "…"


def draw_pings_tile(image: Image.Image, draw: ImageDraw.ImageDraw,
                    x: int, y: int, w: int, h: int,
                    snapshot: SensorSnapshot,
                    greeting_name: str) -> None:
    """Top tile showing a 2×3 grid of ping/curl targets.

    Layout (metrics tuned for the 414×268 slot, but every size derives
    from ``x/y/w/h`` so other slots keep working):

        y+ 40   PINGS                     (baseline)
        y+ 62   6 targets · 3 up          (baseline; up-count is green)
        y+ 75   ── thin divider ────────
        y+ 87   target grid — rows vertically
                centered between divider and footer
        y+h-16  Last check 11:33:20       (baseline, bottom-anchored)

    Each cell is at most two lines: dot + name with the latency
    right-aligned on the *name* line, plus a second line that only exists
    when something is wrong ("checking…" / error text). Every string is
    hard-clipped to its own column, so long errors never bleed into the
    neighbouring cell or off the card edge.
    """
    radius = 14
    pings = getattr(snapshot, "pings", None)
    targets = list(getattr(pings, "targets", []) or []) if pings is not None else []
    total = len(targets)
    shown = targets[:6]
    up_count = sum(1 for t in targets if getattr(t, "ok", False))
    checked = bool(getattr(pings, "available", False))

    draw.rounded_rectangle((x, y, x + w, y + h), radius=radius,
                           fill=C.CARD, outline=C.CARD_EDGE, width=1)

    if total == 0:
        accent = C.CARD_EDGE
    elif not checked:
        accent = _PING_DOT_PENDING
    elif up_count == total:
        accent = _PING_DOT_UP
    else:
        accent = _PING_DOT_DOWN
    draw.rounded_rectangle((x + 2, y + 2, x + w - 2, y + h - 2),
                           radius=radius - 2, outline=accent, width=2)

    title_font = _font(SEGOE, T.GREETING)   # 30 — "PINGS"
    sub_font = _font(SEGOE, T.GREET_LOC)    # 18 — summary line
    row_font = _font(SEGOE, T.GREET_LOC)    # 18 — target names
    lat_font = _font(SEGOE, T.FOOTER)       # 14 — latency / footer stamp
    err_font = _font(SEGOE, 15)             # detail line (only on problems)

    pad_x = 20
    title_base = y + 40
    sub_base = y + 62

    _text(draw, (x + pad_x, title_base), "PINGS",
          font=title_font, fill=C.TITLE, anchor="ls")

    if total == 0:
        _text(draw, (x + pad_x, sub_base), "No targets configured",
              font=sub_font, fill=C.LABEL, anchor="ls")
        _text(draw, (x + pad_x, y + 92), "Open Settings... to add some",
              font=err_font, fill=C.VALUE_DIM, anchor="ls")
    else:
        # Summary line as one type system: muted head, then status-tinted
        # tail segments — all up → "6 up" in green; mixed → "3 up" (dim)
        # plus "3 down" (dim red) so the mix is visible at a glance;
        # unchecked → muted "checking…".
        head = "{} target{}  ·  ".format(total, "s" if total != 1 else "")
        sep = "  ·  "
        if not checked:
            segments = [(head, C.LABEL), ("checking…", C.VALUE_DIM)]
        else:
            down_count = total - up_count
            segments = [(head, C.LABEL)]
            if down_count == 0:
                segments.append(("{} up".format(up_count),
                                 _ping_up_text_color()))
            else:
                if up_count:
                    segments.append(("{} up".format(up_count), C.VALUE_DIM))
                segments.append((sep + "{} down".format(down_count),
                                 _ping_down_text_color()))
        seg_x = x + pad_x
        for seg_text, seg_fill in segments:
            _text(draw, (seg_x, sub_base), seg_text,
                  font=sub_font, fill=seg_fill, anchor="ls")
            seg_x += _text_wh(draw, seg_text, sub_font)[0]

    if total > 0:
        gut = 16
        col_w = (w - pad_x * 2 - gut) // 2

        # ── body: thin divider under the header, grid rows spread evenly
        #      in the space between divider and footer ──
        divider_y = y + 75
        draw.line((x + pad_x, divider_y, x + w - pad_x, divider_y),
                  fill=C.DIVIDER, width=1)

        grid_top = y + 87
        body_bottom = y + h - 34        # keep clear of the footer text
        rows = (len(shown) + 1) // 2
        row_h = max(40, min(52, (body_bottom - grid_top) // rows))
        block_h = row_h * rows
        grid_y = grid_top + max(0, (body_bottom - grid_top - block_h) // 2)

        for i, t in enumerate(shown):
            col, row = i % 2, i // 2
            cx = x + pad_x + col * (col_w + gut)
            cy = grid_y + row * row_h
            ok = bool(getattr(t, "ok", False))
            dot_color = (_PING_DOT_PENDING if not checked
                         else _PING_DOT_UP if ok else _PING_DOT_DOWN)
            # Dot rides the name line's cap height (baseline cy + 20).
            draw.ellipse((cx, cy + 9, cx + 10, cy + 19), fill=dot_color)

            name = str(getattr(t, "name", "") or getattr(t, "target", "")) or "?"
            name_x = cx + 18
            name_right = cx + col_w
            lat_text = ""
            if checked and ok:
                # Latency only — the raw HTTP status code was dropped as
                # noise; up cells stay a clean "name .... 12 ms" pair.
                lat_text = "{:.0f} ms".format(
                    float(getattr(t, "latency_ms", 0.0) or 0.0))
            if lat_text:
                # Reserve room for the right-aligned latency, THEN clip
                # the name, so the two never collide inside the column.
                lat_w = _text_wh(draw, lat_text, lat_font)[0]
                name_right -= lat_w + 10
                _text(draw, (cx + col_w, cy + 20), lat_text,
                      font=lat_font, fill=C.VALUE_DIM, anchor="rs")
            _text(draw, (name_x, cy + 20),
                  _ping_fit(draw, name, row_font, name_right - name_x),
                  font=row_font, fill=C.TITLE, anchor="ls")

            # Second line — only when there is something to say.
            if not checked:
                info, info_fill = "checking…", C.VALUE_DIM
            elif not ok:
                info = str(getattr(t, "error", "") or "down").replace("\n", " ")
                info = _ping_fit(draw, info, err_font, col_w - 18)
                info_fill = _ping_down_text_color()
            else:
                info, info_fill = "", None
            if info:
                _text(draw, (name_x, cy + 40), info,
                      font=err_font, fill=info_fill, anchor="ls")

        # ── footer: bottom-anchored (baseline) so it never clips ──
        more = "… +{} more".format(total - 6) if total > 6 else ""
        stamp = _last_check_text(pings) if checked else ""
        footer = "  ·  ".join(s for s in (more, stamp) if s)
        if footer:
            _text(draw, (x + pad_x, y + h - 16), footer,
                  font=lat_font, fill=C.VALUE_DIM, anchor="ls")


def _last_check_text(pings) -> str:
    lc = getattr(pings, "last_check", 0) or 0 if pings is not None else 0
    if not lc:
        return "checking…"
    try:
        return "Last check {}".format(datetime.fromtimestamp(lc).strftime("%H:%M:%S"))
    except Exception:
        return "checking…"


# Accent / meter colours for the OpenCode Go usage tile (theme-fixed signal
# colours, same idea as the ping dots above).
_GO_OK = (72, 200, 125)
_GO_WARN = (240, 175, 70)
_GO_CRIT = (230, 90, 90)
_GO_PENDING = (160, 160, 165)
_GO_WARN_PCT = 80.0


def draw_opencode_go_tile(image: Image.Image, draw: ImageDraw.ImageDraw,
                          x: int, y: int, w: int, h: int,
                          snapshot: SensorSnapshot,
                          greeting_name: str) -> None:
    """Top tile showing OpenCode Go 5-hour / weekly / monthly usage limits.

    Card layout (same 414×268 slot as the pings tile)::

        y+ 40   OPENCODE GO                     Usage limits
        y+ 52   ── divider ──────────────────────────────
        y+ 66   5-hour window  [0% used]     Resets in 4h 59m
                ██████░░░░░░░░░░░░░░░░░░░░░░░░░
        y+130   Weekly         [0% used]     Resets in 6h 26m
                ██████░░░░░░░░░░░░░░░░░░░░░░░░░
        y+194   Monthly        [0% used]     Resets in 30d 23h
                ██████░░░░░░░░░░░░░░░░░░░░░░░░░
        y+h-16  Updated 12:34:56

    The card border and bars use a fixed signal palette (green normal,
    amber ≥ 80 %, red at the limit / ``rate-limited``) while text uses the
    active theme's card colours so it reads in light and dark mode.

    Disabled / unconfigured / failed fetches show a plain message state
    instead of the three rows, mirroring the pings tile's empty state.
    """
    radius = 14
    go = getattr(snapshot, "opencode_go", None)
    available = bool(getattr(go, "available", False))
    meters = [
        ("5-hour window", getattr(go, "rolling", None)),
        ("Weekly", getattr(go, "weekly", None)),
        ("Monthly", getattr(go, "monthly", None)),
    ] if go is not None else []

    if not available:
        accent = _GO_PENDING
    else:
        pcts = [float(getattr(m, "percent", 0.0) or 0.0) for _, m in meters]
        if any(bool(getattr(m, "limited", False)) or p >= 100.0 for (_, m), p in zip(meters, pcts)):
            accent = _GO_CRIT
        elif any(p >= _GO_WARN_PCT for p in pcts):
            accent = _GO_WARN
        else:
            accent = _GO_OK

    draw.rounded_rectangle((x, y, x + w, y + h), radius=radius,
                           fill=C.CARD, outline=C.CARD_EDGE, width=1)
    draw.rounded_rectangle((x + 2, y + 2, x + w - 2, y + h - 2),
                           radius=radius - 2, outline=accent, width=2)

    title_font = _font(SEGOE, T.GREETING)      # 30 — "OPENCODE GO"
    row_font = _font(SEGOE, T.GREET_LOC)       # 18 — meter labels
    pill_font = _font(SEGOE, 13)               # pill text "0% used"
    small_font = _font(SEGOE, T.FOOTER)        # 14 — resets / footer
    pad_x = 20
    base_x = x + pad_x
    base_right = x + w - pad_x

    _text(draw, (base_x, y + 40), "OPENCODE GO",
          font=title_font, fill=C.TITLE, anchor="ls")
    _text(draw, (base_right, y + 40), "Usage limits",
          font=small_font, fill=C.VALUE_DIM, anchor="rs")
    divider_y = y + 52
    draw.line((base_x, divider_y, base_right, divider_y),
              fill=C.DIVIDER, width=1)

    if not available:
        err = str(getattr(go, "error", "") if go is not None else "") or ""
        low = err.lower()
        if "disabled" in low:
            line1, line2 = "Usage limits disabled", \
                "Enable it in Settings → OpenCode Go."
        elif "api_key" in low:
            line1, line2 = "API key not set", \
                "Add your key in Settings → OpenCode Go."
        else:
            line1, line2 = "Usage unavailable", err or "Waiting for first update"
        _text(draw, (base_x, y + 88), line1,
              font=row_font, fill=C.LABEL, anchor="ls")
        _text(draw, (base_x, y + 116),
              _ping_fit(draw, line2, small_font, w - pad_x * 2),
              font=small_font, fill=C.VALUE_DIM, anchor="ls")
        return

    now = float(getattr(snapshot, "timestamp", 0.0) or time.time())
    bar_w = w - pad_x * 2
    row_h = 64
    grid_top = y + 66
    for idx, (label, meter) in enumerate(meters):
        ry = grid_top + idx * row_h
        label_base = ry + 18
        _text(draw, (base_x, label_base), label,
              font=row_font, fill=C.TITLE, anchor="ls")
        label_w = _text_wh(draw, label, row_font)[0]

        pct = float(getattr(meter, "percent", 0.0) or 0.0)
        pct = max(0.0, min(100.0, pct))
        limited = bool(getattr(meter, "limited", False))
        pill_text = f"{int(round(pct))}% used"
        tw, _th = _text_wh(draw, pill_text, pill_font)
        pill_w = tw + 14
        pill_h = 20
        pill_x = base_x + label_w + 10
        pill_y = ry + 1
        draw.rounded_rectangle(
            (pill_x, pill_y, pill_x + pill_w, pill_y + pill_h),
            radius=10, fill=C.BAR_BG,
        )
        _text(draw, (pill_x + pill_w / 2, pill_y + pill_h / 2), pill_text,
              font=pill_font, fill=(_GO_CRIT if limited else C.VALUE_DIM),
              anchor="mm")

        resets_at = float(getattr(meter, "resets_at", 0.0) or 0.0)
        reset_text = format_resets_in(resets_at, now=now)
        _text(draw, (base_right, label_base), reset_text,
              font=small_font,
              fill=(_GO_CRIT if limited else C.VALUE_DIM), anchor="rs")

        bar_y = ry + 30
        bar_h = 8
        draw.rounded_rectangle(
            (base_x, bar_y, base_x + bar_w, bar_y + bar_h),
            radius=4, fill=C.BAR_BG,
        )
        fill_w = int(round(bar_w * (pct / 100.0)))
        if fill_w > 0:
            fill_w = max(4, min(bar_w, fill_w))
            if limited or pct >= 100.0:
                fill_color = _GO_CRIT
            elif pct >= _GO_WARN_PCT:
                fill_color = _GO_WARN
            else:
                fill_color = C.BAR_FILL
            draw.rounded_rectangle(
                (base_x, bar_y, base_x + fill_w, bar_y + bar_h),
                radius=4, fill=fill_color,
            )

    last_fetch = float(getattr(go, "last_fetch", 0.0) or 0.0)
    if last_fetch:
        try:
            stamp = "Updated " + datetime.fromtimestamp(last_fetch).strftime("%H:%M:%S")
        except Exception:
            stamp = ""
        if stamp:
            _text(draw, (base_x, y + h - 16), stamp,
                  font=small_font, fill=C.VALUE_DIM, anchor="ls")


def draw_top_tile(image: Image.Image, draw: ImageDraw.ImageDraw,
                  x: int, y: int, w: int, h: int,
                  snapshot: SensorSnapshot,
                  greeting_name: str,
                  top_tile_mode: str,
                  weather_images: Optional[WeatherImages],
                  air_quality_images: Optional[AirQualityImages]) -> None:
    """Dispatcher: pick the top-tile payload based on ``top_tile_mode``.

    ``top_tile_mode`` is one of:
        "weather"     — draw_greeting_tile (original layout).
        "air_quality" — draw_air_quality_tile (greeting + AQI + PM2.5/PM10).
        "pings"       — draw_pings_tile (ping/curl target grid).
        "opencode_go" — draw_opencode_go_tile (usage limits).

    Unknown modes fall back to weather so a typo in config.toml never
    breaks the dashboard.

    The two tile renderers share the same dimensions, y-positions, color
    slots, fonts, and overlay mask — so flipping modes looks like a
    payload swap, not a layout rebuild.
    """
    if top_tile_mode == "air_quality":
        draw_air_quality_tile(image, draw, x, y, w, h, snapshot,
                              greeting_name, air_quality_images)
        return
    if top_tile_mode == "pings":
        draw_pings_tile(image, draw, x, y, w, h, snapshot, greeting_name)
        return
    if top_tile_mode == "opencode_go":
        draw_opencode_go_tile(image, draw, x, y, w, h, snapshot,
                              greeting_name)
        return
    # Default: weather (also the safe fallback for unknown modes).
    draw_greeting_tile(image, draw, x, y, w, h, snapshot,
                       greeting_name, weather_images)


# OpenWeatherMap icon prefix → human-readable condition string.
# Covers the 9 prefixes exposed by OWM; anything else falls back to "".
_WX_CONDITION_LABELS = {
    "01": "Clear",
    "02": "Partly Cloudy",
    "03": "Cloudy",
    "04": "Overcast",
    "09": "Drizzle",
    "10": "Rain",
    "11": "Thunderstorms",
    "13": "Snow",
    "50": "Fog",
}


def _wx_condition_text(icon_code: str) -> str:
    """Return a short human label for an OpenWeatherMap icon code."""
    prefix = icon_code[:2] if icon_code else ""
    return _WX_CONDITION_LABELS.get(prefix, "—")


def draw_weather_icon(draw, cx, cy, r, code: str):
    """Tiny weather glyph based on OpenWeatherMap icon code prefix.

    01 = sun, 02 = partly cloudy, 03/04 = cloud, 09/10 = rain, 11 = thunder,
    13 = snow, 50 = mist.
    """
    prefix = code[:2] if code else "01"
    if prefix == "01":  # clear
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(255, 196, 60))
    elif prefix in ("02",):  # partly cloudy: sun + cloud
        draw.ellipse((cx - r, cy - r, cx + r // 2, cy - r // 2),
                     fill=(255, 196, 60))
        draw.ellipse((cx - 2, cy - r // 2, cx + r, cy + r // 2), fill=(180, 195, 215))
    elif prefix in ("03", "04"):  # cloudy
        draw.ellipse((cx - r, cy - r // 2, cx + r // 2, cy + r // 2), fill=(180, 195, 215))
        draw.ellipse((cx - 2, cy - r // 2, cx + r, cy + r // 2), fill=(180, 195, 215))
    elif prefix in ("09", "10"):  # rain
        draw.ellipse((cx - r, cy - r // 2, cx + r // 2, cy + r // 4), fill=(180, 195, 215))
        draw.line((cx - 4, cy + r // 2, cx - 6, cy + r), fill=(80, 140, 200), width=2)
        draw.line((cx + 2, cy + r // 2, cx, cy + r), fill=(80, 140, 200), width=2)
        draw.line((cx + 8, cy + r // 2, cx + 6, cy + r), fill=(80, 140, 200), width=2)
    elif prefix == "11":  # thunder
        draw.ellipse((cx - r, cy - r // 2, cx + r // 2, cy + r // 4), fill=(180, 195, 215))
        draw.polygon([(cx - 2, cy), (cx + 4, cy), (cx, cy + 8),
                      (cx + 6, cy + 8), (cx, cy + r)], fill=(255, 196, 60))
    elif prefix == "13":  # snow
        draw.ellipse((cx - r, cy - r // 2, cx + r // 2, cy + r // 4), fill=(180, 195, 215))
        for dx in (-4, 0, 4):
            draw.line((cx + dx - 2, cy + r // 2 + 2, cx + dx + 2, cy + r // 2 + 6),
                      fill=(120, 170, 220), width=2)
    else:  # mist / unknown
        for dy in (-4, 0, 4):
            draw.line((cx - r + 2, cy + dy, cx + r - 2, cy + dy),
                      fill=(180, 195, 215), width=2)


def draw_weather_card(draw, x, y, w, h, snapshot: SensorSnapshot):
    """Bottom weather card with today's icon + 3-day forecast."""
    _shadow_rect(draw, (x, y, x + w, y + h), radius=12)
    _round_rect(draw, (x, y, x + w, y + h), radius=12, fill=C.CARD, outline=C.CARD_EDGE)

    title_font = _font(SEGOE, T.CARD_TITLE)
    loc_font   = _font(SEGOE, T.WX_LOC)
    big_font   = _font(SEGOE, T.WX_BIG)
    day_font   = _font(SEGOE, T.WX_DAY)
    hi_font    = _font(SEGOE, T.WX_HI)

    _text(draw, (x + 18, y + 16), "WEATHER", font=title_font, fill=C.TITLE)

    if not snapshot.weather.available:
        msg = snapshot.weather.error or "weather disabled"
        _text(draw, (x + 18, y + 60), msg, font=loc_font, fill=C.LABEL)
        _text(draw, (x + 18, y + 90), "Set weather.api_key in config.toml to enable.",
              font=loc_font, fill=C.LABEL)
        draw_weather_icon(draw, x + w - 50, y + 60, 22, "")
        return

    wx = snapshot.weather
    _text(draw, (x + 18, y + 60), wx.location or "Today", font=loc_font, fill=C.LABEL)
    _text(draw, (x + 18, y + 88), f"{int(round(wx.current_temp_c))}°",
          font=big_font, fill=C.VALUE)
    # Draw the weather icon at top-right of the weather block
    draw_weather_icon(draw, x + w - 52, y + 62, 26, wx.current_icon)

    # 3-day forecast (right) — small columns
    col_x = x + 200
    col_w = (w - 200 - 18) // max(1, len(wx.forecast))
    for i, day in enumerate(wx.forecast[:3]):
        cx = col_x + i * col_w
        _text(draw, (cx, y + 50), day.label, font=day_font, fill=C.LABEL)
        draw_weather_icon(draw, cx + 16, y + 84, 18, day.icon_code)
        _text(draw, (cx, y + 124), f"{int(round(day.high_c))}°",
              font=hi_font, fill=C.VALUE)
        _text(draw, (cx, y + 148), f"{int(round(day.low_c))}°",
              font=day_font, fill=C.LABEL)


# ─────────────────────────────────────────────────────────────────────────────
# Main renderer
# ─────────────────────────────────────────────────────────────────────────────
class Renderer:
    """Owns a fresh PIL.Image + ImageDraw and renders one frame per call."""

    WIDTH = 462
    HEIGHT = 1920

    def __init__(self, width: int = WIDTH, height: int = HEIGHT):
        self.width = width
        self.height = height
        self.image: Optional[Image.Image] = None
        self.draw: Optional[ImageDraw.ImageDraw] = None

    def _fresh(self) -> tuple[Image.Image, ImageDraw.ImageDraw]:
        img = Image.new("RGB", (self.width, self.height), C.BG)
        draw = ImageDraw.Draw(img)
        return img, draw

    def render(self, snapshot: SensorSnapshot,
               history: Optional[Any] = None,
               greeting_name: str = "",
               weather_images: Optional[WeatherImages] = None,
               theme_cfg: Optional[Any] = None,
               now: Optional[datetime] = None,
               top_tile_mode: str = "weather",
               air_quality_images: Optional[AirQualityImages] = None) -> Image.Image:
        """Draw a full frame and return it as a PIL.Image (RGB).

        ``history`` is an optional HistoryBuffer; when provided, its
        CPU/GPU sample lists are drawn into the matching hero cards.

        ``greeting_name``, ``weather_images`` and ``air_quality_images``
        drive the top tile. ``top_tile_mode`` picks which payload is
        shown — "weather" (default, original layout) or "air_quality"
        (greeting + AQI + PM2.5/PM10). When the chosen mode's image
        loader is None the dispatcher still renders the greeting + a
        graceful fallback so the layout stays intact on a fresh install.

        ``theme_cfg`` is an optional ThemeConfig (see ``config.py``). When
        ``None`` the renderer falls back to light mode for backwards
        compatibility. ``now`` overrides the time used by ``theme_cfg``
        in auto mode (defaults to ``datetime.now()``); useful for tests
        and for forcing a snapshot of "night" during the day.
        """
        # Pick + activate the palette for this frame. Must happen before
        # _fresh() so the page background already matches the active theme.
        set_theme(resolve_theme(theme_cfg, now))

        img, draw = self._fresh()
        self.image, self.draw = img, draw
        self._draw_layout(snapshot, history, greeting_name,
                          top_tile_mode, weather_images, air_quality_images)
        return img

    def _draw_layout(self, snap: SensorSnapshot, history: Optional[Any] = None,
                     greeting_name: str = "",
                     top_tile_mode: str = "weather",
                     weather_images: Optional[WeatherImages] = None,
                     air_quality_images: Optional[AirQualityImages] = None):
        d = self.draw
        assert d is not None
        img = self.image
        assert img is not None

        # Pull sample lists out of the history buffer (or empty if None).
        cpu_hist = history.cpu_tuples() if history is not None else []
        gpu_hist = history.gpu_tuples() if history is not None else []

        # Two-row stack per section: hero card (with chart strip) on top,
        # misc tiles strip below. Hero gets the favored ~63% of the height
        # so the usage number and history chart both breathe.
        # Note: section_h below is visual reference only — actual y tracking
        # is done with explicit positions because the greeting tile shifts
        # the first CPU header by a non-uniform amount vs the rest.
        section_h = 540
        hero_h = 340
        gap = 16
        misc_h = section_h - hero_h - gap  # 184
        card_w = self.width - 24 * 2
        left_x = 24

        # ── Top tile (weather or air quality — picked by the tray/config)
        # Height trimmed 280 → 268 so the layout still fits after the
        # header-bottom-padding increase below. draw_top_tile dispatches
        # to draw_greeting_tile or draw_air_quality_tile based on mode.
        greet_h = 268
        draw_top_tile(img, d, left_x, 30, card_w, greet_h,
                      snap, greeting_name or "friend",
                      top_tile_mode, weather_images, air_quality_images)
        y = 30 + greet_h + gap  # 314

# ── CPU section ──────────────────────────────────────────────
        # Section header shows the actual CPU model name when known
        # (LHM or registry fallback), otherwise "CPU" so the layout still
        # reads cleanly when running with --no-lhm and no registry hit.
        cpu_title = snap.cpu.name or "CPU"
        y = draw_section_header(d, y, cpu_title)  # y → 360
        draw_usage_hero(d, left_x, y, card_w, hero_h,
                        snap.cpu.usage_str, "CPU USAGE",
                        snap.cpu.temp_str, snap.cpu.power_str,
                        tag="ON DEMAND",
                        history=cpu_hist)
        draw_misc_strip(d, left_x, y + hero_h + gap, card_w, misc_h, [
            ("CPU FAN",   snap.cpu.fan_str,   "RPM"),
            ("CPU CLOCK", snap.cpu.clock_str, "MHz"),
            ("AIO PUMP",  snap.cpu.pump_str,  "RPM"),
            ("VOLTAGE",   snap.cpu.voltage_str),
        ])
        y = y + hero_h + gap + misc_h + gap  # 916 — explicit step to absorb
                                              # header-height changes

        # ── GPU section ──────────────────────────────────────────────
        gpu_title = snap.gpu.name or "GPU"
        y = draw_section_header(d, y, gpu_title)  # y → 962
        draw_usage_hero(d, left_x, y, card_w, hero_h,
                        snap.gpu.usage_str, "GPU USAGE",
                        snap.gpu.temp_str, snap.gpu.power_str,
                        tag="ON DEMAND",
                        history=gpu_hist)
        draw_misc_strip(d, left_x, y + hero_h + gap, card_w, misc_h, [
            ("VRAM",       snap.gpu.vram_used_str),
            ("GPU CLOCK",  snap.gpu.clock_str,    "MHz"),
            ("GPU FAN",    snap.gpu.fan_str,      "RPM"),
            ("VRAM CLOCK", snap.gpu.vram_clock_str, "MHz"),
        ])
        y = y + hero_h + gap + misc_h + gap  # 1518

        # ── Bottom row: 2 mini cards (RAM / ROM) + network + time ──────
        # FPS tile was removed; the freed slot is folded back into RAM + ROM
        # so each card is wider and the bar/labels breathe.
        bottom_h = 160
        mini_w = (self.width - 24 * 2 - 12) // 2
        draw_metric_card(d, left_x, y, mini_w, bottom_h,
                         snap.mem.ram_str, "RAM", snap.mem.ram_percent)
        draw_metric_card(d, left_x + mini_w + 12, y, mini_w, bottom_h,
                         snap.mem.disk_str, "ROM", snap.mem.disk_percent)
        y += bottom_h + gap  # 1694

        # Network + Time on a single compact row.
        wide_card_w = (self.width - 24 * 2 - 12) // 2
        net_h = 160
        draw_network_card(d, left_x, y, wide_card_w, net_h,
                          snap.net.up_str, snap.net.down_str)
        draw_time_card(d, left_x + wide_card_w + 12, y, wide_card_w, net_h,
                       datetime.fromtimestamp(snap.timestamp))
        y += net_h + gap  # 1870

        # ── Brand strip / footer (50-px band at bottom) ──────────────
        # Footer line moved from height-70 → height-50 so the divider no
        # longer clips the rounded bottom corners of the Net/Time cards.
        footer_y = self.height - 50  # 1870
        d.line((24, footer_y, self.width - 24, footer_y), fill=C.DIVIDER, width=1)
        brand_font = _font(YAHEI, T.FOOTER)
        _text(d, (24, footer_y + 14), "TROFEO VISION 9.16\"",
              font=brand_font, fill=C.LABEL)
        _text(d, (self.width - 24, footer_y + 14), "PYTHON  ·  PIL  ·  WINUSB",
              font=brand_font, fill=C.LABEL, anchor="ra")

    # ─── Output helpers ────────────────────────────────────────────
    def to_jpeg(self, quality: int = 85) -> bytes:
        assert self.image is not None, "Call render() first"
        buf = io.BytesIO()
        self.image.save(buf, format="JPEG", quality=quality, subsampling=0)
        return buf.getvalue()

    def save_png(self, path: Path) -> Path:
        assert self.image is not None, "Call render() first"
        path.parent.mkdir(parents=True, exist_ok=True)
        self.image.save(path)
        return path