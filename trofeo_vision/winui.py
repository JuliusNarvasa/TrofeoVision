"""Windows 11 look-and-feel primitives for the Trofeo Vision dialogs.

The settings dialog and the preview window used to be plain Tk widgets,
which read as "a Python window" no matter how they were arranged. This
module supplies the pieces that make a Tk window read as a Windows 11
window instead:

* a palette measured from the real Settings app on this machine (dark)
  plus the standard Win11 light tokens, switched by the system theme;
* a custom-drawn title bar (icon + title + Win11 caption buttons with
  hover states, drag-to-move, double-click-to-maximise);
* borderless window chrome (rounded-card window body, edge/corner
  resizing, minimise / maximise / restore, Esc to close);
* rounded settings cards, Win11 toggle switches, nav-rail items and
  option cards;
* ttk styles for the widgets Tk still draws itself (entries, combos,
  treeview, scrollbars, buttons).

Threading contract is the same as ``settings_dialog``: every widget in
here is created and touched only on the thread that owns its Tk root.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import threading
import tkinter as tk
from dataclasses import dataclass
from typing import Callable, Optional

from PIL import Image, ImageDraw, ImageTk


# ─────────────────────────────────────────────────────────────────────────────
# Palette
# ─────────────────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Palette:
    """Every colour the dialogs draw with.

    Dark values were pixel-sampled from the real Settings app on this
    machine (page #202020, card #2B2B2B with a 1 px #1D1D1D edge, nav
    pill #2D2D2D, accent #4CC2FF). Light values are the standard Win11
    light tokens.
    """

    name: str
    page: str            # window / nav pane / title bar background
    card: str            # settings card surface
    card_border: str     # 1 px card edge
    divider: str         # hairlines between rows inside a card
    text: str
    text_dim: str
    text_disabled: str
    accent: str
    accent_hover: str
    accent_pressed: str
    accent_text: str     # accent-tinted surface behind selected options
    nav_hover: str
    nav_selected: str
    caption_hover: str
    caption_close: str
    field_bg: str
    field_border: str
    field_disabled: str
    btn_bg: str
    btn_border: str
    btn_hover: str
    btn_pressed: str
    btn_text: str
    selection_bg: str
    selection_fg: str
    toggle_off: str
    toggle_knob: str
    ok: str
    warn: str
    err: str


LIGHT = Palette(
    name="light",
    page="#f3f3f3",
    card="#ffffff",
    card_border="#e6e6e6",
    divider="#ebebeb",
    text="#1a1a1a",
    text_dim="#606060",
    text_disabled="#a0a0a0",
    accent="#005fb8",
    accent_hover="#0067c0",
    accent_pressed="#00499e",
    accent_text="#eaf2fb",
    nav_hover="#ebebeb",
    nav_selected="#e4e4e4",
    caption_hover="#e1e1e1",
    caption_close="#c42b1c",
    field_bg="#ffffff",
    field_border="#999999",
    field_disabled="#f0f0f0",
    btn_bg="#fbfbfb",
    btn_border="#d1d1d1",
    btn_hover="#f0f0f0",
    btn_pressed="#e0e0e0",
    btn_text="#1a1a1a",
    selection_bg="#cce4f7",
    selection_fg="#1a1a1a",
    toggle_off="#666666",
    toggle_knob="#ffffff",
    ok="#107c10",
    warn="#9d5d00",
    err="#c42b1c",
)

DARK = Palette(
    name="dark",
    page="#202020",
    card="#2b2b2b",
    card_border="#1d1d1d",
    divider="#3d3d3d",
    text="#ffffff",
    text_dim="#c0c0c0",
    text_disabled="#6e6e6e",
    accent="#4cc2ff",
    accent_hover="#6bcdff",
    accent_pressed="#2ea8e6",
    accent_text="#133a52",
    nav_hover="#262626",
    nav_selected="#2d2d2d",
    caption_hover="#323232",
    caption_close="#c42b1c",
    field_bg="#2d2d2d",
    field_border="#5a5a5a",
    field_disabled="#262626",
    btn_bg="#2d2d2d",
    btn_border="#4a4a4a",
    btn_hover="#383838",
    btn_pressed="#262626",
    btn_text="#ffffff",
    selection_bg="#2a4d69",
    selection_fg="#ffffff",
    toggle_off="#666666",
    toggle_knob="#ffffff",
    ok="#6ccb45",
    warn="#e8a33d",
    err="#f14c4c",
)


def system_theme() -> str:
    """Return ``"light"`` or ``"dark"`` — the app theme of this user."""
    try:
        import winreg
        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        )
        try:
            value = winreg.QueryValueEx(key, "AppsUseLightTheme")[0]
        finally:
            key.Close()
        return "light" if int(value) else "dark"
    except Exception:  # noqa: BLE001 — no registry, no problem: assume light
        return "light"


def current_palette() -> Palette:
    return LIGHT if system_theme() == "light" else DARK


# ─────────────────────────────────────────────────────────────────────────────
# Fonts — Win11 uses Segoe UI everywhere; sizes mirror the reference.
# ─────────────────────────────────────────────────────────────────────────────
FONT = ("Segoe UI", 10)
FONT_SMALL = ("Segoe UI", 9)
FONT_ROW = ("Segoe UI", 10, "bold")
FONT_PAGE = ("Segoe UI", 18, "bold")
FONT_TITLEBAR = ("Segoe UI", 9, "bold")
FONT_NAV = ("Segoe UI", 10)


# ─────────────────────────────────────────────────────────────────────────────
# Icons — drawn with PIL so no asset files are needed.
# ─────────────────────────────────────────────────────────────────────────────
def app_icon(size: int = 16) -> Image.Image:
    """Mini version of the tray icon: dark rounded square, three series
    dots and an activity wave. Drawn at 4× and downscaled for smooth
    edges at tray/title-bar sizes."""
    s = size * 4
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((s * 0.06, s * 0.06, s * 0.94, s * 0.94),
                        radius=s * 0.16, fill=(18, 18, 22, 255),
                        outline=(90, 90, 100, 255), width=max(1, s // 16))
    r = s * 0.09
    for cx, col in ((0.30, (220, 220, 230, 255)),
                    (0.50, (240, 160, 80, 255)),
                    (0.70, (100, 170, 230, 255))):
        d.ellipse((s * cx - r, s * 0.30 - r, s * cx + r, s * 0.30 + r),
                  fill=col)
    d.line([(s * 0.18, s * 0.70), (s * 0.34, s * 0.58), (s * 0.52, s * 0.74),
            (s * 0.68, s * 0.62), (s * 0.84, s * 0.70)],
           fill=(220, 220, 230, 255), width=max(1, s // 12))
    return img.resize((size, size), Image.LANCZOS)


def nav_icon(kind: str, color: str, size: int = 16) -> Image.Image:
    """Simple line icons for the nav rail (cloud / leaf / pulse / palette)."""
    s = size * 4
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    w = max(2, s // 9)
    if kind == "weather":
        d.arc((s * 0.18, s * 0.30, s * 0.62, s * 0.74), 180, 340,
              fill=color, width=w)
        d.ellipse((s * 0.42, s * 0.34, s * 0.86, s * 0.78), outline=color,
                  width=w)
        d.line((s * 0.20, s * 0.62, s * 0.84, s * 0.62), fill=color, width=w)
    elif kind == "air":
        d.ellipse((s * 0.30, s * 0.16, s * 0.70, s * 0.56), outline=color,
                  width=w)
        d.line((s * 0.50, s * 0.56, s * 0.50, s * 0.84), fill=color, width=w)
        d.line((s * 0.24, s * 0.40, s * 0.34, s * 0.52), fill=color, width=w)
        d.line((s * 0.76, s * 0.40, s * 0.66, s * 0.52), fill=color, width=w)
    elif kind == "pings":
        d.line((s * 0.10, s * 0.55, s * 0.30, s * 0.55), fill=color, width=w)
        d.line((s * 0.30, s * 0.55, s * 0.42, s * 0.24), fill=color, width=w)
        d.line((s * 0.42, s * 0.24, s * 0.58, s * 0.80), fill=color, width=w)
        d.line((s * 0.58, s * 0.80, s * 0.70, s * 0.46), fill=color, width=w)
        d.line((s * 0.70, s * 0.46, s * 0.90, s * 0.46), fill=color, width=w)
    elif kind == "usage":
        for i, frac in enumerate((0.42, 0.66, 0.88)):
            yy = s * (0.28 + i * 0.22)
            d.line((s * 0.14, yy, s * 0.88, yy), fill=color,
                   width=max(1, w // 4))
            d.line((s * 0.14, yy, s * frac, yy), fill=color, width=w)
    else:  # theme
        d.ellipse((s * 0.16, s * 0.16, s * 0.84, s * 0.84), outline=color,
                  width=w)
        d.pieslice((s * 0.16, s * 0.16, s * 0.84, s * 0.84), 90, 270,
                  fill=color)
    return img.resize((size, size), Image.LANCZOS)


# ─────────────────────────────────────────────────────────────────────────────
# Rounded-rectangle helper shared by every canvas-drawn widget.
# ─────────────────────────────────────────────────────────────────────────────
def _round_rect(canvas: tk.Canvas, x0: float, y0: float, x1: float, y1: float,
               radius: float, **kw) -> int:
    """Canvas rounded rectangle that survives degenerate sizes."""
    radius = max(0.0, min(radius, (x1 - x0) / 2, (y1 - y0) / 2))
    if radius <= 0.5:
        return canvas.create_rectangle(x0, y0, x1, y1, **kw)
    points = [
        x0 + radius, y0, x1 - radius, y0,
        x1, y0, x1, y0 + radius,
        x1, y1 - radius, x1, y1,
        x1 - radius, y1, x0 + radius, y1,
        x0, y1, x0, y1 - radius,
        x0, y0 + radius, x0, y0,
    ]
    return canvas.create_polygon(points, smooth=True, **kw)


# ─────────────────────────────────────────────────────────────────────────────
# Title bar — icon + title on the left, Win11 caption buttons on the right.
# ─────────────────────────────────────────────────────────────────────────────
class TitleBar(tk.Frame):
    """Custom-drawn title bar for borderless windows.

    Win11 caption buttons are 46 px wide, full title-bar height, flat,
    with a grey hover and a red hover on Close. Glyphs are drawn with
    canvas lines so no font dependency is involved.
    """

    BTN_W = 46

    def __init__(self, master, palette: Palette, title: str,
                 icon: Optional[Image.Image] = None, height: int = 40,
                 on_minimize: Optional[Callable[[], None]] = None,
                 on_maximize: Optional[Callable[[], None]] = None,
                 on_close: Optional[Callable[[], None]] = None,
                 on_double: Optional[Callable[[], None]] = None):
        super().__init__(master, bg=palette.page, height=height)
        self.palette = palette
        self.title_text = title
        self.on_minimize = on_minimize
        self.on_maximize = on_maximize
        self.on_close = on_close
        self.on_double = on_double
        self.height = height
        self._icon_photo: Optional[ImageTk.PhotoImage] = None
        self._hover: Optional[str] = None
        self._drag: Optional[tuple] = None
        self._press_zone: Optional[str] = None
        self._maximized = False

        self.canvas = tk.Canvas(self, bg=palette.page, highlightthickness=0,
                                bd=0, height=height)
        self.canvas.pack(fill="both", expand=True)
        self._icon_photo: Optional[ImageTk.PhotoImage] = None
        if icon is not None:
            self._icon_photo = ImageTk.PhotoImage(icon, master=self)
        self.canvas.bind("<Configure>", lambda _e: self._redraw())
        self.canvas.bind("<Button-1>", self._press)
        self.canvas.bind("<B1-Motion>", self._drag_move)
        self.canvas.bind("<ButtonRelease-1>", self._release)
        self.canvas.bind("<Double-Button-1>", self._double)
        self.canvas.bind("<Motion>", self._hover_move)
        self._redraw()

    # ── drawing ──────────────────────────────────────────────────────────
    def _button_zones(self) -> dict:
        w = self.canvas.winfo_width() or self.winfo_width()
        h = self.height
        return {
            "min": (w - 3 * self.BTN_W, 0, w - 2 * self.BTN_W, h),
            "max": (w - 2 * self.BTN_W, 0, w - self.BTN_W, h),
            "close": (w - self.BTN_W, 0, w, h),
        }

    def _redraw(self) -> None:
        c = self.canvas
        c.delete("all")
        w = c.winfo_width() or self.winfo_width()
        h = self.height
        x = 12
        if self._icon_photo is not None:
            c.create_image(x, h // 2, anchor="w", image=self._icon_photo)
            x += self._icon_photo.width() + 10
        c.create_text(x, h // 2, anchor="w", text=self.title_text,
                      fill=self.palette.text, font=FONT_TITLEBAR)
        zones = self._button_zones()
        for name, (x0, y0, x1, y1) in zones.items():
            hovered = (self._hover == name)
            fill = self.palette.page
            glyph = self.palette.text
            if name == "close" and hovered:
                fill = self.palette.caption_close
                glyph = "#ffffff"
            elif hovered:
                fill = self.palette.caption_hover
            if fill != self.palette.page:
                _round_rect(c, x0, y0 + 1, x1, y1 - 1, 0, fill=fill,
                            outline="")
            cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
            g = 5
            if name == "min":
                c.create_line(cx - g, cy, cx + g, cy, fill=glyph, width=1)
            elif name == "max":
                if self._maximized:
                    c.create_rectangle(cx - g + 3, cy - g, cx + g, cy + g - 3,
                                       outline=glyph, width=1)
                    c.create_line(cx - g, cy - g + 3, cx + g - 3, cy - g + 3,
                                  fill=glyph, width=1)
                    c.create_line(cx - g, cy - g + 3, cx - g, cy + g,
                                  fill=glyph, width=1)
                else:
                    c.create_rectangle(cx - g, cy - g, cx + g, cy + g,
                                       outline=glyph, width=1)
            else:
                c.create_line(cx - g, cy - g, cx + g, cy + g, fill=glyph,
                              width=1)
                c.create_line(cx - g, cy + g, cx + g, cy - g, fill=glyph,
                              width=1)

    def set_maximized(self, value: bool) -> None:
        self._maximized = value
        self._redraw()

    # ── interaction ──────────────────────────────────────────────────────
    def _zone_at(self, x: int, y: int) -> Optional[str]:
        for name, (x0, y0, x1, y1) in self._button_zones().items():
            if x0 <= x < x1 and y0 <= y < y1:
                return name
        return None

    def _press(self, event) -> None:
        zone = self._zone_at(event.x, event.y)
        if zone is None:
            root = self.winfo_toplevel()
            self._drag = (event.x_root, event.y_root,
                          root.winfo_rootx(), root.winfo_rooty())
        else:
            self._press_zone = zone

    def _drag_move(self, event) -> None:
        if self._drag is None:
            return
        dx, dy, ox, oy = self._drag
        root = self.winfo_toplevel()
        root.geometry(f"+{ox + event.x_root - dx}+{oy + event.y_root - dy}")

    def _release(self, event) -> None:
        zone = self._zone_at(event.x, event.y)
        pressed = getattr(self, "_press_zone", None)
        self._press_zone = None
        if zone is not None and zone == pressed:
            if zone == "min" and self.on_minimize:
                self.on_minimize()
            elif zone == "max" and self.on_maximize:
                self.on_maximize()
            elif zone == "close" and self.on_close:
                self.on_close()
        self._drag = None

    def _double(self, event) -> None:
        if self._zone_at(event.x, event.y) is None and self.on_double:
            self.on_double()

    def _hover_move(self, event) -> None:
        zone = self._zone_at(event.x, event.y)
        if zone != self._hover:
            self._hover = zone
            self._redraw()


# ─────────────────────────────────────────────────────────────────────────────
# Window chrome — borderless window behaviour (drag, resize, maximise).
# ─────────────────────────────────────────────────────────────────────────────
class WindowChrome:
    """Gives an overrideredirect Tk window the behaviour Windows users
    expect: edge/corner resizing, minimise, maximise/restore, Esc.

    The window has no native frame, so all of it is manual. Resize zones
    are thin frames along each edge and at each corner; they are
    repositioned on every <Configure>.
    """

    EDGE = 6
    CORNER = 12

    def __init__(self, root: tk.Misc, palette: Palette,
                 min_size: tuple[int, int] = (720, 520),
                 on_minimize: Optional[Callable[[], None]] = None,
                 on_maximize: Optional[Callable[[], None]] = None,
                 on_close: Optional[Callable[[], None]] = None,
                 on_escape: Optional[Callable[[], None]] = None,
                 titlebar: Optional[TitleBar] = None):
        self.root = root
        self.palette = palette
        self.min_w, self.min_h = min_size
        self.titlebar = titlebar
        self.on_minimize = on_minimize
        self.on_maximize = on_maximize
        self.on_close = on_close
        self.on_escape = on_escape
        self.maximized = False
        self._restore_geom: Optional[str] = None
        self._resize: Optional[tuple] = None

        root.overrideredirect(True)
        root.configure(background=palette.page)
        root.minsize(self.min_w, self.min_h)

        self._zones: list[tuple[str, tk.Frame]] = []
        # Tk cursor names (X11 names like size_ew don't exist here).
        cursors = {"n": "sb_v_double_arrow", "s": "sb_v_double_arrow",
                   "e": "sb_h_double_arrow", "w": "sb_h_double_arrow",
                   "nw": "sizing", "se": "sizing",
                   "ne": "sizing", "sw": "sizing"}
        for name, cursor in cursors.items():
            zone = tk.Frame(root, bg=palette.page)
            try:
                zone.configure(cursor=cursor)
            except tk.TclError:
                pass
            zone.bind("<Button-1>",
                      lambda e, n=name: self._begin_resize(e, n))
            self._zones.append((name, zone))

        root.bind("<Escape>", lambda _e: self.on_escape()
                  if self.on_escape else None)
        root.bind("<Configure>", lambda _e: self._layout_zones())
        self._layout_zones()

    # ── zones ────────────────────────────────────────────────────────────
    def _layout_zones(self) -> None:
        w = self.root.winfo_width()
        h = self.root.winfo_height()
        if w <= 1 or h <= 1:
            return
        e, c = self.EDGE, self.CORNER
        boxes = {
            "n": (c, 0, w - c, e),
            "s": (c, h - e, w - c, h),
            "w": (0, c, e, h - c),
            "e": (w - e, c, w, h - c),
            "nw": (0, 0, c, c),
            "ne": (w - c, 0, w, c),
            "sw": (0, h - c, c, h),
            "se": (w - c, h - c, w, h),
        }
        for name, zone in self._zones:
            x0, y0, x1, y1 = boxes[name]
            zone.place(x=x0, y=y0, width=max(1, x1 - x0),
                       height=max(1, y1 - y0))
            if name in ("n", "nw", "ne"):
                # The title bar covers the top strip; lift the top-edge
                # resize zones above it so the window can still be
                # resized from the top like a normal window.
                zone.lift()

    # ── resize ───────────────────────────────────────────────────────────
    def _begin_resize(self, event, name: str) -> None:
        edges = {
            "n": "nw", "s": "sw", "e": "ne", "w": "nw",
            "nw": "nw", "ne": "ne", "sw": "sw", "se": "se",
        }[name]
        self._resize = (event.x_root, event.y_root,
                        self.root.winfo_rootx(), self.root.winfo_rooty(),
                        self.root.winfo_width(), self.root.winfo_height(),
                        edges)
        self.root.bind("<Motion>", self._do_resize, "+")
        self.root.bind("<ButtonRelease-1>", self._end_resize, "+")

    def _do_resize(self, event) -> None:
        if self._resize is None:
            return
        dx, dy, x, y, w, h, edges = self._resize
        nx, ny, nw, nh = x, y, w, h
        if "e" in edges:
            nw = max(self.min_w, w + dx)
        if "s" in edges:
            nh = max(self.min_h, h + dy)
        if "w" in edges:
            nw = max(self.min_w, w - dx)
            nx = x + (w - nw)
        if "n" in edges:
            nh = max(self.min_h, h - dy)
            ny = y + (h - nh)
        self.root.geometry(f"{nw}x{nh}+{nx}+{ny}")

    def _end_resize(self, _event) -> None:
        self._resize = None
        try:
            self.root.unbind("<Motion>", self._do_resize)
            self.root.unbind("<ButtonRelease-1>", self._end_resize)
        except tk.TclError:
            pass

    # ── window state ─────────────────────────────────────────────────────
    @staticmethod
    def _work_area() -> tuple[int, int, int, int]:
        rect = wt.RECT()
        ctypes.windll.user32.SystemParametersInfoW(0x0030, 0,
                                                   ctypes.byref(rect), 0)
        return rect.left, rect.top, rect.right, rect.bottom

    def toggle_maximize(self) -> None:
        if self.maximized:
            self.maximized = False
            if self._restore_geom:
                self.root.geometry(self._restore_geom)
        else:
            self._restore_geom = self.root.geometry()
            left, top, right, bottom = self._work_area()
            self.root.geometry(f"{right - left}x{bottom - top}+{left}+{top}")
            self.maximized = True
        if self.titlebar is not None:
            self.titlebar.set_maximized(self.maximized)

    def minimize(self) -> None:
        try:
            self.root.withdraw()
        except tk.TclError:
            pass

    def restore(self) -> None:
        try:
            self.root.deiconify()
            self.root.lift()
            self.root.focus_force()
        except tk.TclError:
            pass


# ─────────────────────────────────────────────────────────────────────────────
# Settings card — rounded surface with an inset body for rows.
# ─────────────────────────────────────────────────────────────────────────────
class Card(tk.Frame):
    """A Win11 settings card: rounded surface, 1 px edge, inset body.

    The body is gridded inside the card with a padding that is always
    >= the corner radius, so the body's square corners stay inside the
    rounded fill and the silhouette stays rounded.
    """

    def __init__(self, master, palette: Palette, radius: int = 6,
                 body_pad: tuple[int, int] = (20, 14)):
        super().__init__(master, bg=palette.page)
        self.palette = palette
        self.radius = radius
        self.body_pad = body_pad
        self.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)
        self._canvas = tk.Canvas(self, bg=palette.page,
                                 highlightthickness=0, bd=0)
        self._canvas.place(relx=0, rely=0, relwidth=1, relheight=1)
        self.body = tk.Frame(self, bg=palette.card)
        self.body.grid(row=0, column=0, sticky="nsew",
                       padx=body_pad[0], pady=body_pad[1])
        self._canvas.bind("<Configure>", lambda _e: self._redraw())
        self._redraw()

    def _redraw(self) -> None:
        c = self._canvas
        c.delete("all")
        w = c.winfo_width()
        h = c.winfo_height()
        if w <= 2 or h <= 2:
            return
        _round_rect(c, 0, 0, w, h, self.radius, fill=self.palette.card,
                   outline=self.palette.card_border, width=1)

    def set_body_bg(self, color: str) -> None:
        self.body.configure(background=color)


# ─────────────────────────────────────────────────────────────────────────────
# Win11 toggle switch.
# ─────────────────────────────────────────────────────────────────────────────
class Toggle(tk.Canvas):
    """The pill-and-knob switch from Win11 settings.

    The knob grows when the switch turns on (small knob left when off,
    large knob right when on) and slides between the two over a few
    frames. Bound to a ``tk.BooleanVar``.
    """

    def __init__(self, master, palette: Palette, variable,
                 command: Optional[Callable[[], None]] = None,
                 width: int = 40, height: int = 20):
        super().__init__(master, bg=palette.page, width=width, height=height,
                         highlightthickness=0, bd=0)
        self.palette = palette
        self.variable = variable
        self.command = command
        self.w = width
        self.h = height
        self._enabled = True
        self._anim: Optional[tuple] = None
        self._job: Optional[str] = None
        self.bind("<Button-1>", self._click)
        if variable is not None:
            try:
                variable.trace_add("write", lambda *_: self._redraw())
            except Exception:  # noqa: BLE001 — older Tk
                pass
        self._redraw()

    # ── state ────────────────────────────────────────────────────────────
    def _on(self) -> bool:
        return bool(self.variable.get()) if self.variable is not None else False

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = enabled
        self._redraw()

    def _click(self, _event) -> None:
        if not self._enabled or self.variable is None:
            return
        self.variable.set(not self._on())
        if self.command:
            self.command()
        self._animate()

    def _animate(self) -> None:
        if self._job:
            try:
                self.after_cancel(self._job)
            except Exception:  # noqa: BLE001
                pass
        steps = 6
        self._anim = (0, steps)
        self._step(0, steps)

    def _step(self, i: int, steps: int) -> None:
        t = i / steps
        self._anim = (i, steps)
        self._redraw(t)
        if i < steps:
            self._job = self.after(14, lambda: self._step(i + 1, steps))
        else:
            self._job = None
            self._anim = None
            self._redraw()

    # ── drawing ──────────────────────────────────────────────────────────
    def _redraw(self, _t: Optional[float] = None) -> None:
        self.delete("all")
        on = self._on()
        t = 1.0
        if self._anim is not None:
            i, steps = self._anim
            t = i / steps
        prog = t if on else 1.0 - t
        track = self.palette.accent if on else self.palette.toggle_off
        if not self._enabled:
            track = self.palette.field_disabled
        _round_rect(self, 0, 0, self.w, self.h, self.h / 2, fill=track,
                   outline="")
        # knob: small (off) → large (on), sliding left → right
        knob_off = self.h - 10
        knob_on = self.h - 4
        knob = knob_off + (knob_on - knob_off) * prog
        pad = (self.h - knob) / 2
        x0 = pad + (self.w - knob - 2 * pad) * prog
        self.create_oval(x0, pad, x0 + knob, pad + knob,
                         fill=self.palette.toggle_knob, outline="")


# ─────────────────────────────────────────────────────────────────────────────
# Nav-rail item.
# ─────────────────────────────────────────────────────────────────────────────
class NavItem(tk.Canvas):
    """One row in the settings nav rail: icon + label on a rounded pill.

    The selected item gets the lighter pill plus the accent bar on its
    left edge — exactly how Win11 marks the active section.
    """

    def __init__(self, master, palette: Palette, text: str,
                 icon: Optional[Image.Image], on_click: Callable[[], None],
                 height: int = 36):
        super().__init__(master, bg=palette.page, height=height,
                         highlightthickness=0, bd=0)
        self.palette = palette
        self.text = text
        self.on_click = on_click
        self.h = height
        self.selected = False
        self._hover = False
        self._icon_photo: Optional[ImageTk.PhotoImage] = None
        if icon is not None:
            self._icon_photo = ImageTk.PhotoImage(icon, master=self)
        self.bind("<Button-1>", lambda _e: self.on_click())
        self.bind("<Enter>", self._enter)
        self.bind("<Leave>", self._leave)
        self.bind("<Configure>", lambda _e: self._redraw())
        self._redraw()

    def set_selected(self, value: bool) -> None:
        if value != self.selected:
            self.selected = value
            self._redraw()

    def _enter(self, _e) -> None:
        self._hover = True
        self._redraw()

    def _leave(self, _e) -> None:
        self._hover = False
        self._redraw()

    def _redraw(self) -> None:
        self.delete("all")
        w = self.winfo_width() or 220
        if self.selected:
            fill = self.palette.nav_selected
        elif self._hover:
            fill = self.palette.nav_hover
        else:
            fill = self.palette.page
        _round_rect(self, 4, 2, w - 4, self.h - 2, 5, fill=fill, outline="")
        if self.selected:
            _round_rect(self, 4, self.h // 2 - 8, 7, self.h // 2 + 8, 2,
                        fill=self.palette.accent, outline="")
        x = 14
        if self._icon_photo is not None:
            self.create_image(x, self.h // 2, anchor="w",
                              image=self._icon_photo)
            x += self._icon_photo.width() + 12
        self.create_text(x, self.h // 2, anchor="w", text=self.text,
                         fill=self.palette.text, font=FONT_NAV)


# ─────────────────────────────────────────────────────────────────────────────
# Option card — the selectable tile Win11 uses for mode pickers.
# ─────────────────────────────────────────────────────────────────────────────
class OptionCard(tk.Canvas):
    """Title + description tile; the selected one gets an accent border
    and an accent-tinted surface, like Win11 option cards."""

    def __init__(self, master, palette: Palette, title: str, description: str,
                 on_click: Callable[[], None], width: int = 150,
                 height: int = 74):
        super().__init__(master, bg=palette.page, width=width,
                         height=height, highlightthickness=0, bd=0)
        self.palette = palette
        self.title_text = title
        self.description = description
        self.on_click = on_click
        self.w = width
        self.h = height
        self.selected = False
        self._hover = False
        self.bind("<Button-1>", lambda _e: self.on_click())
        self.bind("<Enter>", self._enter)
        self.bind("<Leave>", self._leave)
        self._redraw()

    def set_selected(self, value: bool) -> None:
        if value != self.selected:
            self.selected = value
            self._redraw()

    def _enter(self, _e) -> None:
        self._hover = True
        self._redraw()

    def _leave(self, _e) -> None:
        self._hover = False
        self._redraw()

    def _redraw(self) -> None:
        self.delete("all")
        fill = self.palette.card
        border = self.palette.card_border
        width = 1
        if self.selected:
            border = self.palette.accent
            width = 2
            fill = self.palette.accent_text
        elif self._hover:
            fill = self.palette.btn_hover
        _round_rect(self, 1, 1, self.w - 1, self.h - 1, 6, fill=fill,
                   outline=border, width=width)
        self.create_text(14, 14, anchor="nw", text=self.title_text,
                         fill=self.palette.text, font=FONT_ROW)
        self.create_text(14, 34, anchor="nw", text=self.description,
                         fill=self.palette.text_dim, font=FONT_SMALL,
                         width=self.w - 28)
        if self.selected:
            cx, cy = self.w - 18, 16
            self.create_oval(cx - 7, cy - 7, cx + 7, cy + 7,
                             fill=self.palette.accent, outline="")
            self.create_line(cx - 3, cy, cx - 1, cy + 3, cx + 4, cy - 3,
                             fill="#ffffff", width=2)


# ─────────────────────────────────────────────────────────────────────────────
# Eye button — reveal/hide for password-style entries.
# ─────────────────────────────────────────────────────────────────────────────
class EyeButton(tk.Canvas):
    """Small square button with a drawn eye; the slash marks "hidden"."""

    def __init__(self, master, palette: Palette,
                 on_click: Callable[[bool], None], size: int = 30):
        super().__init__(master, bg=palette.field_bg, width=size,
                         height=size, highlightthickness=0, bd=0)
        self.palette = palette
        self.on_click = on_click
        self.size = size
        self.revealed = False
        self._hover = False
        self.bind("<Button-1>", lambda _e: self._click())
        self.bind("<Enter>", self._enter)
        self.bind("<Leave>", self._leave)
        self._redraw()

    def set_revealed(self, value: bool) -> None:
        self.revealed = value
        self._redraw()

    def _click(self) -> None:
        self.revealed = not self.revealed
        self._redraw()
        self.on_click(self.revealed)

    def _enter(self, _e) -> None:
        self._hover = True
        self._redraw()

    def _leave(self, _e) -> None:
        self._hover = False
        self._redraw()

    def _redraw(self) -> None:
        self.delete("all")
        bg = self.palette.btn_hover if self._hover else self.palette.field_bg
        self.configure(background=bg)
        cx, cy = self.size / 2, self.size / 2
        col = self.palette.text_dim
        self.create_oval(cx - 8, cy - 4, cx + 8, cy + 4, outline=col,
                         width=1)
        self.create_oval(cx - 2, cy - 2, cx + 2, cy + 2, fill=col,
                         outline="")
        if not self.revealed:
            self.create_line(cx - 8, cy + 6, cx + 8, cy - 6, fill=col,
                             width=1)


# ─────────────────────────────────────────────────────────────────────────────
# ttk styling for the widgets Tk still draws itself.
# ─────────────────────────────────────────────────────────────────────────────
def install_widget_theme(root: tk.Misc, palette: Palette) -> None:
    root.option_add("*Font", FONT)
    root.option_add("*Text.Font", FONT)
    root.option_add("*TCombobox*Listbox.font", FONT)
    root.option_add("*TCombobox*Listbox.selectBackground", palette.accent)
    root.option_add("*TCombobox*Listbox.selectForeground",
                    "#ffffff" if palette.name == "dark" else "#ffffff")

    import tkinter.ttk as ttk
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass

    style.configure(".", background=palette.page, foreground=palette.text,
                   font=FONT, bordercolor=palette.card_border,
                   focuscolor=palette.accent, troughcolor=palette.page,
                   fieldbackground=palette.field_bg,
                   selectbackground=palette.accent,
                   selectforeground="#ffffff")
    style.configure("TFrame", background=palette.page)
    style.configure("TLabel", background=palette.page, foreground=palette.text)
    style.configure("Dim.TLabel", background=palette.page,
                   foreground=palette.text_dim, font=FONT_SMALL)
    style.configure("TSeparator", background=palette.divider)

    style.configure(
        "TButton", background=palette.btn_bg, foreground=palette.btn_text,
        bordercolor=palette.btn_border, borderwidth=1, relief="flat",
        padding=(14, 6), font=FONT, focuscolor=palette.btn_bg)
    style.map("TButton", background=[("pressed", palette.btn_pressed),
                                     ("active", palette.btn_hover)],
              bordercolor=[("active", palette.btn_border)])
    style.configure(
        "Accent.TButton", background=palette.accent,
        foreground="#ffffff", borderwidth=0, padding=(18, 7), font=FONT,
        focuscolor=palette.accent)
    style.map("Accent.TButton",
              background=[("pressed", palette.accent_pressed),
                            ("active", palette.accent_hover)],
              foreground=[("disabled", palette.accent_text)])
    style.configure("Tool.TButton", padding=(10, 5), font=FONT_SMALL)

    style.configure("TCheckbutton", background=palette.card,
                   foreground=palette.text)
    style.map("TCheckbutton", background=[("active", palette.card)])
    style.configure("TRadiobutton", background=palette.card,
                   foreground=palette.text)
    style.map("TRadiobutton", background=[("active", palette.card)])

    style.configure("TEntry", fieldbackground=palette.field_bg,
                   foreground=palette.text, borderwidth=1, relief="flat",
                   padding=(8, 6), insertcolor=palette.text,
                   bordercolor=palette.field_border)
    style.map("TEntry", bordercolor=[("focus", palette.accent)],
              fieldbackground=[("disabled", palette.field_disabled)],
              foreground=[("disabled", palette.text_disabled)])

    style.configure("TCombobox", fieldbackground=palette.field_bg,
                   foreground=palette.text, borderwidth=1, relief="flat",
                   padding=(6, 6), arrowcolor=palette.text_dim,
                   bordercolor=palette.field_border)
    style.map("TCombobox", fieldbackground=[("readonly", palette.field_bg),
                                           ("disabled", palette.field_disabled)],
              bordercolor=[("focus", palette.accent)],
              foreground=[("disabled", palette.text_disabled)],
              arrowcolor=[("disabled", palette.text_disabled)])

    style.configure("Treeview", background=palette.card,
                   fieldbackground=palette.card, foreground=palette.text,
                   borderwidth=0, relief="flat", rowheight=30, font=FONT)
    style.map("Treeview", background=[("selected", palette.selection_bg)],
              foreground=[("selected", palette.selection_fg)])
    style.configure("Treeview.Heading", background=palette.card,
                   foreground=palette.text_dim, font=FONT_SMALL,
                   padding=(8, 6), relief="flat", bordercolor=palette.card_border)
    style.map("Treeview.Heading", background=[("active", palette.btn_hover)])

    style.configure("Vertical.TScrollbar", background=palette.btn_bg,
                   troughcolor=palette.page, bordercolor=palette.page,
                   arrowcolor=palette.text_dim, relief="flat", width=12)
    style.map("Vertical.TScrollbar",
              background=[("active", palette.btn_hover)])


def hairline(parent: tk.Misc, palette: Palette, padx: int = 0) -> tk.Frame:
    """1 px row separator inside a card."""
    line = tk.Frame(parent, bg=palette.divider, height=1)
    line.pack(fill="x", padx=padx)
    return line


def pack_rows(parent: tk.Misc, palette: Palette) -> "RowStack":
    return RowStack(parent, palette)


class RowStack:
    """Stacks Win11 settings rows (title + description left, control
    right) separated by hairlines inside one card body."""

    def __init__(self, parent: tk.Misc, palette: Palette):
        self.parent = parent
        self.palette = palette
        self.first = True

    def row(self, title: str, control, description: str = "") -> tk.Frame:
        """Add one row: title + description left, control right.

        ``control`` is either a widget or a factory ``parent -> widget``.
        Prefer the factory: Tk fixes a widget's master at creation time
        (``pack(in_=...)`` only picks the layout container), so the
        widget has to be born inside the row's right-hand frame.
        """
        if not self.first:
            hairline(self.parent, self.palette)
        self.first = False
        frame = tk.Frame(self.parent, bg=self.palette.card)
        frame.pack(fill="x", pady=6)
        # The control column is built (and packed) BEFORE the expanding
        # text column: Tk's pack never grows a side-packed frame that
        # was placed while still empty, so the controls have to exist
        # (and the column be packed) before the text column takes the
        # remaining cavity.
        right = tk.Frame(frame, bg=self.palette.card)
        widget = control(right) if callable(control) else control
        widget.pack(in_=right)
        right.pack(side="right", padx=(16, 0))
        left = tk.Frame(frame, bg=self.palette.card)
        left.pack(side="left", fill="x", expand=True)
        if isinstance(title, tk.Variable):
            title_lbl = tk.Label(left, bg=self.palette.card,
                                 fg=self.palette.text, font=FONT_ROW,
                                 anchor="w")
            title_lbl.configure(textvariable=title)
        else:
            title_lbl = tk.Label(left, text=title, bg=self.palette.card,
                                 fg=self.palette.text, font=FONT_ROW,
                                 anchor="w")
        title_lbl.pack(anchor="w")
        if description:
            tk.Label(left, text=description, bg=self.palette.card,
                     fg=self.palette.text_dim, font=FONT_SMALL,
                     anchor="w", justify="left",
                     wraplength=360).pack(anchor="w", pady=(2, 0))
        return frame