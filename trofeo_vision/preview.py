"""Live preview window — a mirror of what is being pushed to the USB display.

The render thread in ``tray.py`` hands every rendered frame to
:class:`PreviewController`; this module owns the window that shows it.
The frame shown is the portrait 462×1920 buffer — exactly the content
the device displays after its firmware rotation — so the window is a
true "what the LCD shows" mirror, updated live.

Threading contract (same as ``settings_dialog``): the controller is
called from the render thread and the tray thread and only ever touches
a lock-protected slot; the window lives on its own thread with its own
Tk root and polls the slot with ``after()``. No Tk call ever crosses
threads.
"""
from __future__ import annotations

import gc
import threading
import tkinter as tk
import tkinter.ttk as ttk
from typing import Any, Optional

from PIL import Image, ImageTk

from .winui import (Palette, TitleBar, WindowChrome, app_icon,
                    current_palette, install_widget_theme)

# How often the window polls the controller slot.
POLL_MS = 100

# Zoom presets the −/+ buttons walk through (fraction of native size).
ZOOM_LADDER = (0.10, 0.15, 0.20, 0.25, 0.35, 0.50, 0.65, 0.80,
               1.00, 1.25, 1.50, 2.00)

# Native buffer size the preview scales from.
NATIVE_W = 462
NATIVE_H = 1920


def fit_zoom(area_w: int, area_h: int) -> float:
    """Largest zoom that fits the native buffer inside ``area``."""
    if area_w <= 4 or area_h <= 4:
        return 0.25
    return min(area_w / NATIVE_W, area_h / NATIVE_H)


def step_zoom(current: float, direction: int) -> float:
    """Move one step along the zoom ladder (direction ±1)."""
    current = max(0.01, current)
    if direction > 0:
        for value in ZOOM_LADDER:
            if value > current + 1e-6:
                return value
        return ZOOM_LADDER[-1]
    for value in reversed(ZOOM_LADDER):
        if value < current - 1e-6:
            return value
    return ZOOM_LADDER[0]


class PreviewController:
    """Lock-protected handoff between the render thread and the window.

    ``publish`` stores the newest frame reference (the renderer builds a
    fresh image every frame, so handing the reference over is safe and
    copy-free) and bumps a sequence number the window polls for.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._image: Optional[Image.Image] = None
        self._seq = 0
        self._state = "starting"
        self._error = ""
        self._stats: Optional[Any] = None
        self._fps = 0.0
        self._open = False
        self._close_req = threading.Event()
        self._raise_req = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # ── producer side (render / tray threads) ───────────────────────────
    def publish(self, image: Optional[Image.Image]) -> None:
        if image is None:
            return
        with self._lock:
            self._image = image
            self._seq += 1

    def publish_state(self, state: str, error: str = "") -> None:
        with self._lock:
            self._state = state
            self._error = error

    def publish_stats(self, stats: Any) -> None:
        with self._lock:
            self._stats = stats

    def set_fps(self, fps: float) -> None:
        with self._lock:
            self._fps = float(fps or 0.0)

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "image": self._image,
                "seq": self._seq,
                "state": self._state,
                "error": self._error,
                "stats": self._stats,
                "fps": self._fps,
            }

    # ── consumer side (tray menu thread) ────────────────────────────────
    def is_open(self) -> bool:
        return self._open

    def toggle(self) -> None:
        if self._open:
            self.close()
        else:
            self.open_window()

    def open_window(self) -> None:
        if self._open:
            self._raise_req.set()
            return
        self._open = True
        self._close_req.clear()
        self._raise_req.clear()
        self._thread = threading.Thread(target=self._run,
                                        name="PreviewWindow", daemon=True)
        self._thread.start()

    def close(self) -> None:
        """Ask the window (if any) to close. Safe to call when closed."""
        if not self._open:
            return
        self._close_req.set()

    def _mark_closed(self) -> None:
        self._open = False
        self._close_req.clear()

    def _run(self) -> None:
        if self._close_req.is_set():
            self._mark_closed()
            return
        try:
            _PreviewWindow(self).run()
        finally:
            self._mark_closed()


class _PreviewWindow:
    """The window itself. One instance per open; built on its own thread."""

    def __init__(self, controller: PreviewController):
        self.controller = controller
        self.palette: Palette = current_palette()
        self.root = tk.Tk()
        self.root.title("Trofeo Vision — Preview")
        self._photo: Optional[ImageTk.PhotoImage] = None
        self._last_seq = -1
        self._zoom = 0.0
        self._last_drawn_zoom = -1.0
        self._fit = True
        self._closed = False
        self._job: Optional[str] = None
        self._chrome: Optional[WindowChrome] = None

    # ── lifecycle ────────────────────────────────────────────────────────
    def run(self) -> None:
        self._build()
        self._present()
        self.root.wait_window()
        self._closed = True
        root = self.root
        self.root = None  # noqa: F841 — drop the reference before GC
        try:
            root.destroy()
        except tk.TclError:
            pass
        gc.collect()

    def _build(self) -> None:
        root = self.root
        pal = self.palette
        root.configure(background=pal.page)
        root.geometry("300x1060")

        self._chrome = WindowChrome(
            root, pal, min_size=(250, 480),
            on_minimize=self._chrome_minimize,
            on_maximize=lambda: self._chrome.toggle_maximize(),
            on_close=self._close,
            on_escape=self._close,
        )
        titlebar = TitleBar(
            root, pal, "Display Preview", icon=app_icon(16), height=40,
            on_minimize=self._chrome_minimize,
            on_maximize=self._chrome.toggle_maximize,
            on_close=self._close,
            on_double=self._chrome.toggle_maximize,
        )
        titlebar.pack(side="top", fill="x")
        self._chrome.titlebar = titlebar

        install_widget_theme(root, pal)

        # ── zoom toolbar ────────────────────────────────────────────────
        bar = tk.Frame(root, bg=pal.page)
        bar.pack(side="top", fill="x", padx=10, pady=(8, 4))
        self._zoom_out = ttk.Button(bar, text="−", width=3,
                                    style="Tool.TButton",
                                    command=self._zoom_out_click)
        self._zoom_out.pack(side="left")
        self._zoom_label = ttk.Label(bar, text="—", style="Dim.TLabel",
                                     width=6, anchor="center")
        self._zoom_label.pack(side="left", padx=(6, 6))
        self._zoom_in = ttk.Button(bar, text="+", width=3,
                                   style="Tool.TButton",
                                   command=self._zoom_in_click)
        self._zoom_in.pack(side="left")
        ttk.Button(bar, text="Fit", style="Tool.TButton",
                  command=self._fit_click).pack(side="right")

        # ── image area ──────────────────────────────────────────────────
        wrap = tk.Frame(root, bg=pal.page)
        wrap.pack(side="top", fill="both", expand=True, padx=10, pady=(0, 4))
        self._canvas = tk.Canvas(wrap, bg=pal.page, highlightthickness=0,
                                 bd=0)
        self._vscroll = ttk.Scrollbar(wrap, orient="vertical",
                                      command=self._canvas.yview)
        self._canvas.configure(yscrollcommand=self._vscroll.set)
        self._vscroll.pack(side="right", fill="y", padx=(6, 0))
        self._canvas.pack(side="left", fill="both", expand=True)
        self._canvas.bind("<Configure>", self._on_canvas_resize)

        # ── status footer ───────────────────────────────────────────────
        footer = tk.Frame(root, bg=pal.page)
        footer.pack(side="bottom", fill="x", padx=12, pady=(2, 8))
        line1 = tk.Frame(footer, bg=pal.page)
        line1.pack(side="top", fill="x")
        self._dot = tk.Canvas(line1, bg=pal.page, width=10, height=10,
                              highlightthickness=0, bd=0)
        self._dot.pack(side="left", pady=3)
        self._dot.create_oval(1, 1, 9, 9, fill=pal.text_dim, outline="")
        self._status = ttk.Label(line1, text="waiting for first frame…",
                                 style="Dim.TLabel")
        self._status.pack(side="left", padx=(8, 0))
        self._stats_label = ttk.Label(footer, text="",
                                      style="Dim.TLabel")
        self._stats_label.pack(side="top", fill="x", padx=(18, 0))

    def _present(self) -> None:
        root = self.root
        root.update_idletasks()
        try:
            sw = root.winfo_screenwidth()
            sh = root.winfo_screenheight()
            root.geometry(f"+{(sw - 300) // 2}+{max(0, (sh - 1060) // 2)}")
        except tk.TclError:
            pass
        try:
            root.attributes("-topmost", True)
        except tk.TclError:
            pass

        def _unpin() -> None:
            try:
                root.attributes("-topmost", False)
            except tk.TclError:
                pass

        try:
            root.after(450, _unpin)
        except tk.TclError:
            pass
        self._poll()

    # ── chrome callbacks ─────────────────────────────────────────────────
    def _chrome_minimize(self) -> None:
        if self._chrome:
            self._chrome.minimize()

    def _close(self) -> None:
        self._closed = True
        if self._job:
            try:
                self.root.after_cancel(self._job)
            except tk.TclError:
                pass
            self._job = None
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    # ── zoom ─────────────────────────────────────────────────────────────
    def _area(self) -> tuple[int, int]:
        w = self._canvas.winfo_width()
        h = self._canvas.winfo_height()
        return max(1, w), max(1, h)

    def _on_canvas_resize(self, _event) -> None:
        if self._fit:
            self._redraw_image(self.controller.snapshot()["image"])

    def _zoom_out_click(self) -> None:
        self._fit = False
        self._apply_zoom(step_zoom(self._zoom, -1))

    def _zoom_in_click(self) -> None:
        self._fit = False
        self._apply_zoom(step_zoom(self._zoom, +1))

    def _fit_click(self) -> None:
        self._fit = True
        self._redraw_image(self.controller.snapshot()["image"])

    def _apply_zoom(self, zoom: float) -> None:
        self._zoom = zoom
        self._redraw_image(self.controller.snapshot()["image"])

    # ── frame drawing ────────────────────────────────────────────────────
    def _redraw_image(self, image: Optional[Image.Image]) -> None:
        if self._closed or image is None:
            return
        area_w, area_h = self._area()
        zoom = fit_zoom(area_w - 8, area_h - 8) if self._fit else self._zoom
        if zoom <= 0:
            return
        self._zoom = zoom
        w = max(1, round(NATIVE_W * zoom))
        h = max(1, round(NATIVE_H * zoom))
        try:
            scaled = image.resize((w, h), Image.LANCZOS)
        except Exception:  # noqa: BLE001 — a bad frame must not kill the loop
            return
        self._photo = ImageTk.PhotoImage(scaled, master=self.root)
        canvas = self._canvas
        canvas.delete("all")
        cw = canvas.winfo_width() or area_w
        ch = canvas.winfo_height() or area_h
        item = canvas.create_image(cw / 2, ch / 2, anchor="center",
                                   image=self._photo)
        # The image is centred, so when it is taller than the viewport
        # its bbox starts above y=0 — the scroll region has to be the
        # bbox, not (0, 0, w, h), or the scrollbar lies about the range.
        bbox = canvas.bbox(item)
        canvas.configure(scrollregion=bbox or (0, 0, cw, ch))
        if zoom != self._last_drawn_zoom:
            self._last_drawn_zoom = zoom
            canvas.yview_moveto(0.0)
        try:
            self._zoom_label.configure(text=f"{round(zoom * 100)}%")
        except tk.TclError:
            pass

    # ── status footer ────────────────────────────────────────────────────
    def _state_text(self, snap: dict) -> tuple[str, str]:
        state = snap["state"]
        if state == "running":
            return "running", self.palette.ok
        if state == "reconnecting":
            return "reconnecting — waiting for device", self.palette.warn
        if state == "error":
            return f"error: {snap['error'] or 'unknown'}", self.palette.err
        if state == "stopped":
            return "stopped", self.palette.text_dim
        return state or "starting", self.palette.text_dim

    def _update_footer(self, snap: dict) -> None:
        text, color = self._state_text(snap)
        parts = [text]
        if snap["fps"]:
            parts.append(f"{snap['fps']:.1f} fps")
        try:
            self._status.configure(text="  ·  ".join(parts))
            self._dot.delete("all")
            self._dot.create_oval(1, 1, 9, 9, fill=color, outline="")
        except tk.TclError:
            pass
        stats = snap["stats"]
        bits = []
        if snap["seq"]:
            bits.append(f"frame #{snap['seq']}")
        if stats is not None:
            bits.append(f"{stats.bytes / 1024:.1f} KB")
            bits.append(f"{stats.duration_ms:.0f} ms push")
        try:
            self._stats_label.configure(text="  ·  ".join(bits))
        except tk.TclError:
            pass

    # ── poll loop ────────────────────────────────────────────────────────
    def _poll(self) -> None:
        if self._closed:
            return
        if self.controller._close_req.is_set():
            self._close()
            return
        if self.controller._raise_req.is_set():
            self.controller._raise_req.clear()
            try:
                self.root.deiconify()
                self.root.lift()
                self.root.focus_force()
            except tk.TclError:
                pass
        snap = self.controller.snapshot()
        if snap["seq"] != self._last_seq:
            self._last_seq = snap["seq"]
            self._redraw_image(snap["image"])
        self._update_footer(snap)
        try:
            self._job = self.root.after(POLL_MS, self._poll)
        except tk.TclError:
            pass