"""Settings dialog for Trofeo Vision — Windows 11 styling.

Opened from the tray menu ("Settings…"). Returns an updated ``Config``
on Save, or ``None`` on Cancel / when a dialog was already open.

The window is built from the primitives in ``winui`` so it reads as a
Windows 11 settings window instead of a Tk one: borderless window with
a custom title bar, a nav rail (Weather / Air Quality / Pings / OpenCode
Go / Theme), rounded settings cards with title+description rows, Win11
toggle switches and option cards, and the system light/dark palette.

Tabs: Weather (OpenWeatherMap), Air Quality (Open-Meteo, keyless),
Pings (the ping/curl target list), OpenCode Go (usage-limits API key)
and Theme (Cycle / Light / Dark).

Threading contract
------------------
pystray menu callbacks run on the Win32 message-loop thread, and that
thread has to return before the native context menu closes. Building a Tk
window (nested mainloop + ``grab_set``) inside such a callback deadlocks:
the menu still owns input while Tk waits for it. ``tray.TrayApp``
therefore calls :func:`open_settings` on a dedicated thread, and every Tk
call in this module stays on the thread that created the window.

Only one dialog can exist at a time. A second call while a dialog is open
raises the existing window and returns ``None`` — it never stacks a
second, frozen copy.
"""
from __future__ import annotations

import gc
import queue
import threading
import tkinter as tk
import tkinter.ttk as ttk
from tkinter import messagebox
from typing import Optional

from .config import (AirQualityConfig, Config, OpenCodeGoConfig, PingsConfig,
                     ThemeConfig, WeatherConfig)
from .winui import (FONT_PAGE, FONT_ROW, FONT_SMALL, Card, EyeButton,
                    NavItem, OptionCard, Palette, RowStack, TitleBar, Toggle,
                    WindowChrome, app_icon, current_palette, hairline,
                    install_widget_theme, nav_icon)
from PIL import ImageTk

DIALOG_W = 980
DIALOG_H = 720
MIN_W = 860
MIN_H = 600
NAV_W = 232

# (id, nav label, icon kind, page title, page description)
PAGES = (
    ("weather", "Weather", "weather", "Weather",
     "Live conditions for the greeting tile at the top of the dashboard."),
    ("air", "Air Quality", "air", "Air Quality",
     "Air quality for the greeting tile, from the free Open-Meteo service."),
    ("pings", "Pings", "pings", "Pings",
     "Hosts and pages checked in the background. They show up on the "
     "device when the top tile is set to Pings."),
    ("opencode_go", "OpenCode Go", "usage", "OpenCode Go",
     "5-hour, weekly and monthly usage limits for the OpenCode Go plan, "
     "shown on the device when the top tile is set to OpenCode Go."),
    ("theme", "Theme", "theme", "Theme",
     "Dashboard colours. Cycle follows the clock below — dark during the "
     "dark window, light the rest of the day."),
)

# ─────────────────────────────────────────────────────────────────────────────
# Single-open guard
# ─────────────────────────────────────────────────────────────────────────────
_current: Optional[tk.Misc] = None
_state_lock = threading.Lock()
# Cross-thread "raise the window that's already open" request. The dialog's
# owning thread polls this; the requesting thread only ever touches this
# Event, never Tk (a Tk call from a foreign thread raises "main thread is
# not in main loop" while the owner sits in tkwait).
_raise_request = threading.Event()
# Test hook: called with the dialog instance right after the window is
# built (before it blocks). Used by the visual-check scripts to flip
# pages without a mouse. None in production.
_debug_hook = None


def open_settings(parent, cfg: Config) -> Optional[Config]:
    """Show the Settings dialog; return the edited config or ``None``.

    Safe to call from any thread (the tray calls it from a worker thread).
    Returns ``None`` immediately if a dialog is already on screen — the
    request to raise it is handed to the owning thread instead of a second
    window being built.
    """
    global _current

    with _state_lock:
        if _current is not None:
            # Someone already has the dialog. Never build a second one:
            # two Tk interpreters on two threads fight over
            # ``tkinter._default_root`` and the loser crashes.
            _raise_request.set()
            return None
        _raise_request.clear()
        root = _create_root(parent)
        _current = root

    # Master-less Tk calls inside this thread must resolve to *our* root,
    # never to a stale default root left behind by an earlier dialog.
    previous_root = getattr(tk, "_default_root", None)
    tk._default_root = root

    try:
        return _SettingsDialog(root, cfg, parent).run()
    finally:
        with _state_lock:
            if _current is root:
                _current = None
        try:
            root.destroy()
        except tk.TclError:
            pass
        try:
            tk._default_root = (previous_root
                                if previous_root is not None
                                and previous_root is not root else None)
        except Exception:  # noqa: BLE001
            pass
        # Free the Tk object on the thread that created it. Widget trees are
        # reference cycles, and deleting a Tcl interpreter from a *different*
        # thread aborts the process ("Tcl_AsyncDelete: async handler deleted
        # by the wrong thread"). Drop our last reference first, then collect
        # here — so the cleanup lands on the dialog thread instead of
        # whichever thread happens to run the next GC pass.
        root = None  # noqa: F841 — releasing the reference is the point
        try:
            gc.collect()
        except Exception:  # noqa: BLE001
            pass


# ─────────────────────────────────────────────────────────────────────────────
# Window setup
# ─────────────────────────────────────────────────────────────────────────────
def _create_root(parent) -> tk.Misc:
    if parent is None:
        root: tk.Misc = tk.Tk()
    else:
        root = tk.Toplevel(parent)
        try:
            root.transient(parent)
        except tk.TclError:
            pass
    root.withdraw()
    root.configure(background="#202020")
    root.title("Trofeo Vision — Settings")
    root.geometry(f"{DIALOG_W}x{DIALOG_H}")
    return root


def _center(win: tk.Misc, parent: Optional[tk.Misc]) -> None:
    try:
        win.update_idletasks()
        w = max(win.winfo_width(), win.winfo_reqwidth())
        h = max(win.winfo_height(), win.winfo_reqheight())
        if parent is not None and int(parent.winfo_exists()):
            x = parent.winfo_rootx() + (parent.winfo_width() - w) // 2
            y = parent.winfo_rooty() + (parent.winfo_height() - h) // 2
        else:
            x = (win.winfo_screenwidth() - w) // 2
            y = (win.winfo_screenheight() - h) // 2 - 40
        win.geometry(f"+{max(x, 0)}+{max(y, 0)}")
    except tk.TclError:
        pass


def _read_int(entry: ttk.Entry, label: str, parent: tk.Misc) -> Optional[int]:
    """Parse a positive whole number; show an error + refocus on failure."""
    text = entry.get().strip()
    try:
        value = int(text)
    except ValueError:
        messagebox.showerror("Settings", f"{label} needs a whole number.",
                             parent=parent)
        entry.focus_set()
        entry.selection_range(0, "end")
        return None
    if value <= 0:
        messagebox.showerror("Settings", f"{label} needs to be greater than 0.",
                             parent=parent)
        entry.focus_set()
        entry.selection_range(0, "end")
        return None
    return value


def _read_hour(entry: ttk.Entry, label: str, parent: tk.Misc) -> Optional[int]:
    """Parse a clock hour (0–23); show an error + refocus on failure.

    Unlike :func:`_read_int` this accepts 0 — midnight is a valid hour for
    the dark-theme window (e.g. dark from 20 to 0).
    """
    text = entry.get().strip()
    try:
        value = int(text)
    except ValueError:
        messagebox.showerror("Settings", f"{label} needs a whole number.",
                             parent=parent)
        entry.focus_set()
        entry.selection_range(0, "end")
        return None
    if not 0 <= value <= 23:
        messagebox.showerror("Settings",
                             f"{label} needs to be between 0 and 23.",
                             parent=parent)
        entry.focus_set()
        entry.selection_range(0, "end")
        return None
    return value


def _entry(parent: tk.Misc, value="", *, width: Optional[int] = None) -> ttk.Entry:
    e = ttk.Entry(parent)
    if value not in (None, ""):
        e.insert(0, str(value))
    if width:
        e.configure(width=width)
    return e


# ─────────────────────────────────────────────────────────────────────────────
# Main dialog
# ─────────────────────────────────────────────────────────────────────────────
class _SettingsDialog:
    def __init__(self, root: tk.Misc, cfg: Config, parent):
        self.root = root
        self.cfg = cfg
        self.parent = parent
        self.palette: Palette = current_palette()
        self.result: Optional[Config] = None
        self.targets = [dict(t) for t in (cfg.pings.targets or [])]
        self._closed = False
        self._raise_job = None
        self._unpin_job = None
        self._test_job = None
        self._page = PAGES[0][0]
        self._nav_items: dict = {}
        self._pages: dict = {}
        self._page_title = None
        self._page_desc = None
        self._chrome: Optional[WindowChrome] = None

    # ── lifecycle ────────────────────────────────────────────────────────
    def run(self) -> Optional[Config]:
        self._build()
        if _debug_hook is not None:
            try:
                _debug_hook(self)
            except Exception:  # noqa: BLE001 — a broken hook must not block
                pass
        self._present()
        self.root.wait_window()
        return self.result

    def _build(self) -> None:
        root = self.root
        pal = self.palette

        self._chrome = WindowChrome(
            root, pal, min_size=(MIN_W, MIN_H),
            on_minimize=self._chrome_minimize,
            on_maximize=lambda: self._chrome.toggle_maximize(),
            on_close=self._cancel,
            on_escape=self._cancel,
        )
        titlebar = TitleBar(
            root, pal, "Settings", icon=app_icon(16), height=40,
            on_minimize=self._chrome_minimize,
            on_maximize=self._chrome.toggle_maximize,
            on_close=self._cancel,
            on_double=self._chrome.toggle_maximize,
        )
        titlebar.pack(side="top", fill="x")
        self._chrome.titlebar = titlebar

        install_widget_theme(root, pal)

        body = tk.Frame(root, bg=pal.page)
        body.pack(side="top", fill="both", expand=True)

        # ── nav rail ─────────────────────────────────────────────────────
        nav = tk.Frame(body, bg=pal.page, width=NAV_W)
        nav.pack(side="left", fill="y")
        nav.pack_propagate(False)

        head = tk.Frame(nav, bg=pal.page)
        head.pack(side="top", fill="x", padx=16, pady=(18, 14))
        icon = app_icon(28)
        photo = ImageTk.PhotoImage(icon, master=root)
        head._photo = photo  # keep a reference alive
        tk.Label(head, image=photo, bg=pal.page).pack(side="left",
                                                      padx=(0, 10))
        cols = tk.Frame(head, bg=pal.page)
        cols.pack(side="left")
        tk.Label(cols, text="Trofeo Vision", bg=pal.page, fg=pal.text,
                 font=FONT_ROW, anchor="w").pack(anchor="w")
        tk.Label(cols, text="9.16\" dashboard", bg=pal.page, fg=pal.text_dim,
                 font=FONT_SMALL, anchor="w").pack(anchor="w")

        for pid, label, kind, _title, _desc in PAGES:
            item = NavItem(nav, pal, label, nav_icon(kind, pal.accent),
                           on_click=lambda p=pid: self._select(p))
            item.pack(side="top", fill="x", padx=8, pady=1)
            self._nav_items[pid] = item

        # ── content column ───────────────────────────────────────────────
        content = tk.Frame(body, bg=pal.page)
        content.pack(side="left", fill="both", expand=True)

        head_col = tk.Frame(content, bg=pal.page)
        head_col.pack(side="top", fill="x", padx=28, pady=(16, 10))
        self._page_title = tk.Label(head_col, text="", bg=pal.page,
                                    fg=pal.text, font=FONT_PAGE, anchor="w")
        self._page_title.pack(anchor="w")
        self._page_desc = tk.Label(head_col, text="", bg=pal.page,
                                   fg=pal.text_dim, font=FONT_SMALL,
                                   anchor="w", justify="left",
                                   wraplength=560)
        self._page_desc.pack(anchor="w", pady=(6, 0))

        # Scrollable page area — Win11 settings pages scroll when the
        # cards outgrow the window instead of clipping.
        wrap = tk.Frame(content, bg=pal.page)
        wrap.pack(side="top", fill="both", expand=True, padx=28,
                  pady=(0, 8))
        self._canvas = tk.Canvas(wrap, bg=pal.page, highlightthickness=0,
                                 bd=0)
        self._vscroll = ttk.Scrollbar(wrap, orient="vertical",
                                      command=self._canvas.yview)
        self._canvas.configure(yscrollcommand=self._vscroll.set)
        self._vscroll.pack(side="right", fill="y", padx=(8, 0))
        self._canvas.pack(side="left", fill="both", expand=True)
        pages = tk.Frame(self._canvas, bg=pal.page)
        self._pages_box = pages
        self._canvas_win = self._canvas.create_window((0, 0),
                                                      window=pages,
                                                      anchor="nw")
        pages.bind("<Configure>", lambda _e: self._canvas.configure(
            scrollregion=self._canvas.bbox("all")))
        self._canvas.bind("<Configure>", lambda e: self._canvas.itemconfigure(
            self._canvas_win, width=e.width))
        for target in (self._canvas, pages):
            target.bind("<MouseWheel>", self._on_wheel)
            target.bind("<Button-4>", self._on_wheel)
            target.bind("<Button-5>", self._on_wheel)
        self._weather_tab(pages)
        self._air_quality_tab(pages)
        self._pings_tab(pages)
        self._opencode_go_tab(pages)
        self._theme_tab(pages)

        # ── footer ───────────────────────────────────────────────────────
        footer = tk.Frame(root, bg=pal.page)
        footer.pack(side="bottom", fill="x", padx=28, pady=(10, 12))
        ttk.Label(footer, text="Saved to config.toml and applied right away.",
                  style="Dim.TLabel").pack(side="left")
        ttk.Button(footer, text="Save", style="Accent.TButton",
                  command=self._save, cursor="hand2").pack(side="right")
        ttk.Button(footer, text="Cancel", command=self._cancel,
                  cursor="hand2").pack(side="right", padx=(0, 10))
        tk.Frame(root, bg=pal.card_border, height=1).pack(side="bottom",
                                                          fill="x")

        self._select(self._page)

    def _on_wheel(self, event) -> None:
        if getattr(event, "delta", 0):
            steps = -int(event.delta / 120) or (-1 if event.delta < 0 else 1)
        else:  # Linux-style button events
            steps = -1 if event.num == 4 else 1
        self._canvas.yview_scroll(-steps, "units")

    # ── page switching ───────────────────────────────────────────────────
    def _select(self, pid: str) -> None:
        self._page = pid
        for key, frame in self._pages.items():
            frame.pack_forget()
        self._pages[pid].pack(side="top", fill="both", expand=True)
        for key, item in self._nav_items.items():
            item.set_selected(key == pid)
        for key, _label, _kind, title, desc in PAGES:
            if key == pid:
                self._page_title.configure(text=title)
                self._page_desc.configure(text=desc)

    # ── chrome callbacks ─────────────────────────────────────────────────
    def _chrome_minimize(self) -> None:
        if self._chrome:
            self._chrome.minimize()

    def _present(self) -> None:
        root = self.root
        root.update_idletasks()
        _center(root, self.parent)
        root.deiconify()
        root.lift()
        try:
            root.focus_force()
        except tk.TclError:
            pass
        # Grab only when there's a real owner window — a grab taken by a
        # parentless dialog can eat input for the whole desktop, which is
        # one of the ways users end up "stuck".
        if self.parent is not None:
            try:
                root.grab_set()
            except tk.TclError:
                pass

        def _unpin() -> None:
            try:
                root.attributes("-topmost", False)
            except tk.TclError:
                pass

        try:
            root.attributes("-topmost", True)
        except tk.TclError:
            pass
        try:
            self._unpin_job = root.after(450, _unpin)
        except tk.TclError:
            pass

        # A second "Settings…" click is serviced here, on the thread that
        # owns this window.
        self._poll_raise()

    def _poll_raise(self) -> None:
        if self._closed:
            return
        if _raise_request.is_set():
            _raise_request.clear()
            try:
                self.root.deiconify()
                self.root.lift()
                self.root.focus_force()
            except tk.TclError:
                pass
        try:
            self._raise_job = self.root.after(250, self._poll_raise)
        except tk.TclError:
            pass

    def _close(self) -> None:
        self._closed = True
        for attr in ("_raise_job", "_unpin_job", "_test_job"):
            job = getattr(self, attr, None)
            if job:
                try:
                    self.root.after_cancel(job)
                except tk.TclError:
                    pass
                setattr(self, attr, None)
        try:
            self.root.grab_release()
        except tk.TclError:
            pass
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def _cancel(self) -> None:
        self.result = None
        self._close()

    # ── Weather page ─────────────────────────────────────────────────────
    def _weather_tab(self, pages: tk.Frame) -> None:
        cfgw = self.cfg.weather
        pal = self.palette
        tab = tk.Frame(pages, bg=pal.page)
        self._pages["weather"] = tab

        card = Card(tab, pal, body_pad=(20, 12))
        card.pack(fill="x")
        rows = RowStack(card.body, pal)

        self.w_enabled = tk.BooleanVar(master=tab, value=cfgw.enabled)
        rows.row("Show weather on the tile",
                 lambda p: Toggle(p, pal, self.w_enabled),
                 "Turn the greeting tile's weather payload off without "
                 "losing the saved key and city.")

        def _api_row(parent):
            row = tk.Frame(parent, bg=pal.card)
            self.w_api = ttk.Entry(row, show="*", width=26)
            self.w_api.insert(0, cfgw.api_key)
            self.w_api.pack(side="left", fill="x", expand=True)
            self.w_eye = EyeButton(row, pal,
                                   on_click=self._toggle_api_reveal)
            self.w_eye.pack(side="left", padx=(6, 0))
            return row

        rows.row("API key", _api_row,
                 "Get a free key at "
                 "home.openweathermap.org/api_keys and paste it here.")

        def _city(parent):
            self.w_city = _entry(parent, cfgw.city, width=16)
            return self.w_city

        def _country(parent):
            self.w_country = _entry(parent, cfgw.country, width=4)
            return self.w_country

        def _units(parent):
            self.w_units = ttk.Combobox(parent, values=("metric", "imperial"),
                                        state="readonly", width=10)
            self.w_units.set(cfgw.units if cfgw.units in ("metric", "imperial")
                             else "metric")
            return self.w_units

        def _refresh(parent):
            self.w_refresh = _entry(parent, cfgw.refresh_seconds, width=6)
            return self.w_refresh

        rows.row("City", _city, "City the forecast is fetched for.")
        rows.row("Country", _country,
                 "Two-letter country code, e.g. PH.")
        rows.row("Units", _units,
                 "metric = °C and km/h, imperial = °F and mph.")
        rows.row("Refresh", _refresh,
                 "Seconds between updates.")

        card2 = Card(tab, pal, body_pad=(20, 12))
        card2.pack(fill="x", pady=(10, 0))
        rows2 = RowStack(card2.body, pal)

        def _test_row(parent):
            row = tk.Frame(parent, bg=pal.card)
            self.w_test_btn = ttk.Button(row, text="Test connection",
                                         command=self._test_weather,
                                         cursor="hand2")
            self.w_test_btn.pack(side="left")
            self.w_status = ttk.Label(row, text="", style="Dim.TLabel")
            self.w_status.pack(side="left", padx=(12, 0))
            return row

        rows2.row("Connection test", _test_row,
                  "Checks the key and city against OpenWeatherMap right "
                  "now.")

    def _toggle_api_reveal(self, revealed: bool) -> None:
        self.w_api.configure(show="" if revealed else "*")

    def _test_weather(self) -> None:
        self.w_status.configure(text="Checking…")
        self.w_test_btn.state(["disabled"])

        api_key = self.w_api.get().strip()
        city = self.w_city.get().strip() or self.cfg.weather.city
        country = (self.w_country.get().strip() or
                   self.cfg.weather.country).upper()
        units = self.w_units.get() or "metric"

        # The HTTP call runs off the dialog thread; the result comes back
        # through a queue polled with after() so Tk is only touched from
        # the thread that owns it.
        results: queue.Queue = queue.Queue()

        def work() -> None:
            try:
                from .weather import WeatherClient
                client = WeatherClient(WeatherConfig(
                    enabled=True, api_key=api_key, city=city, country=country,
                    units=units, refresh_seconds=self.cfg.weather.refresh_seconds,
                    assets_dir=self.cfg.weather.assets_dir,
                ))
                stats = client.get()
                if stats.available:
                    where = stats.location or city
                    results.put((True, f"Connected — {where} "
                                       f"{stats.current_temp_c:.0f}°C"))
                else:
                    results.put((False, f"No data — {stats.error or 'unknown error'}"))
            except Exception as exc:  # noqa: BLE001
                results.put((False, f"Failed — {exc}"))

        threading.Thread(target=work, daemon=True).start()
        self._poll_test(results)

    def _poll_test(self, results: "queue.Queue", status_label=None,
                   button=None) -> None:
        if self._closed:
            return
        try:
            ok, msg = results.get_nowait()
        except queue.Empty:
            try:
                self._test_job = self.root.after(
                    120, lambda: self._poll_test(results, status_label, button))
            except tk.TclError:
                pass
            return
        try:
            (status_label or self.w_status).configure(text=msg)
            (button or self.w_test_btn).state(["!disabled"])
        except tk.TclError:
            pass

    # ── Air quality page ─────────────────────────────────────────────────
    def _air_quality_tab(self, pages: tk.Frame) -> None:
        cfga = self.cfg.air_quality
        pal = self.palette
        tab = tk.Frame(pages, bg=pal.page)
        self._pages["air"] = tab

        card = Card(tab, pal, body_pad=(20, 12))
        card.pack(fill="x")
        rows = RowStack(card.body, pal)

        self.a_enabled = tk.BooleanVar(master=tab, value=cfga.enabled)
        rows.row("Show air quality on the tile",
                 lambda p: Toggle(p, pal, self.a_enabled),
                 "Open-Meteo needs no API key — it is free and keyless.")

        def _city(parent):
            self.a_city = _entry(parent, cfga.city, width=16)
            return self.a_city

        def _country(parent):
            self.a_country = _entry(parent, cfga.country, width=4)
            return self.a_country

        def _refresh(parent):
            self.a_refresh = _entry(parent, cfga.refresh_seconds, width=6)
            return self.a_refresh

        rows.row("City", _city,
                 "Leave blank to use the city from the Weather page.")
        rows.row("Country", _country,
                 "Two-letter country code — keeps similarly named cities "
                 "apart.")
        rows.row("Refresh", _refresh,
                 "Seconds between updates. Air quality moves slowly, so a "
                 "longer interval is fine.")

    # ── Pings page ───────────────────────────────────────────────────────
    def _pings_tab(self, pages: tk.Frame) -> None:
        pal = self.palette
        tab = tk.Frame(pages, bg=pal.page)
        self._pages["pings"] = tab

        card = Card(tab, pal, body_pad=(14, 10))
        card.pack(fill="both", expand=True)
        body = card.body

        tools = tk.Frame(body, bg=pal.card)
        tools.pack(side="top", fill="x", pady=(0, 8))
        self.p_add = ttk.Button(tools, text="Add", style="Tool.TButton",
                                command=self._add_target, cursor="hand2")
        self.p_add.pack(side="left")
        self.p_remove = ttk.Button(tools, text="Remove",
                                   style="Tool.TButton",
                                   command=self._remove_target,
                                   cursor="hand2")
        self.p_remove.pack(side="right")
        self.p_edit = ttk.Button(tools, text="Edit", style="Tool.TButton",
                                 command=self._edit_target, cursor="hand2")
        self.p_edit.pack(side="right", padx=(0, 8))

        tree_wrap = tk.Frame(body, bg=pal.card)
        tree_wrap.pack(side="top", fill="both", expand=True)
        self.tree = ttk.Treeview(tree_wrap,
                                 columns=("name", "type", "target", "interval"),
                                 show="headings", selectmode="browse",
                                 height=8)
        for col, heading, width, anchor, stretch in (
            ("name", "Name", 132, "w", False),
            ("type", "Type", 70, "center", False),
            ("target", "Target", 248, "w", True),
            ("interval", "Interval", 82, "center", False),
        ):
            self.tree.heading(col, text=heading, anchor=anchor)
            self.tree.column(col, width=width, minwidth=60, anchor=anchor,
                             stretch=stretch)
        scroll = ttk.Scrollbar(tree_wrap, orient="vertical",
                               command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y", padx=(6, 0))

        hairline(body, pal)
        meta = tk.Frame(body, bg=pal.card)
        meta.pack(side="top", fill="x", pady=(8, 0))
        tk.Label(meta, text="Default check interval", bg=pal.card,
                 fg=pal.text, font=FONT_ROW).pack(side="left")
        self.p_refresh = _entry(meta, self.cfg.pings.refresh_seconds,
                                width=6)
        self.p_refresh.pack(side="left", padx=(10, 6))
        tk.Label(meta, text="seconds", bg=pal.card, fg=pal.text_dim,
                 font=FONT_SMALL).pack(side="left")
        tk.Label(meta, text="Double-click a row to edit · Del removes it.",
                 bg=pal.card, fg=pal.text_dim, font=FONT_SMALL).pack(
            side="right")

        self.tree.bind("<Double-1>", lambda _e: self._edit_target())
        self.tree.bind("<Return>", lambda _e: self._edit_target())
        self.tree.bind("<Delete>", lambda _e: self._remove_target())
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._sync_tools())

        self._refresh_tree()

    def _interval_default(self) -> int:
        try:
            return max(1, int(self.p_refresh.get().strip()))
        except (ValueError, AttributeError):
            return self.cfg.pings.refresh_seconds

    def _refresh_tree(self, select: Optional[int] = None) -> None:
        tree = self.tree
        tree.delete(*tree.get_children())
        default = self._interval_default()
        for i, target in enumerate(self.targets):
            dest = str(target.get("host") or target.get("url") or "")
            try:
                interval = int(target.get("refresh_seconds") or default)
            except (TypeError, ValueError):
                interval = default
            tree.insert(
                "", "end", iid=str(i),
                values=(target.get("name") or dest or "(unnamed)",
                        str(target.get("type", "ping")).lower(),
                        dest, f"{interval} s"),
            )
        if select is not None and self.targets:
            iid = str(min(max(select, 0), len(self.targets) - 1))
            tree.selection_set(iid)
            tree.focus(iid)
            tree.see(iid)
        self._sync_tools()

    def _selected_index(self) -> Optional[int]:
        sel = self.tree.selection()
        if not sel:
            return None
        try:
            return int(sel[0])
        except ValueError:
            return None

    def _sync_tools(self) -> None:
        has_sel = bool(self.tree.selection())
        for btn in (self.p_edit, self.p_remove):
            btn.state(["!disabled"] if has_sel else ["disabled"])

    def _add_target(self) -> None:
        value = _TargetDialog(self.root, {},
                              default_interval=self._interval_default()).run()
        if value is None:
            return
        self.targets.append(value)
        self._refresh_tree(select=len(self.targets) - 1)

    def _edit_target(self) -> None:
        idx = self._selected_index()
        if idx is None or idx >= len(self.targets):
            return
        value = _TargetDialog(self.root, self.targets[idx],
                              default_interval=self._interval_default()).run()
        if value is None:
            return
        self.targets[idx] = value
        self._refresh_tree(select=idx)

    def _remove_target(self) -> None:
        idx = self._selected_index()
        if idx is None or idx >= len(self.targets):
            return
        label = str(self.targets[idx].get("name")
                    or self.targets[idx].get("host")
                    or self.targets[idx].get("url") or "this target")
        if not messagebox.askyesno("Remove target", f"Remove “{label}”?",
                                   parent=self.root):
            return
        del self.targets[idx]
        self._refresh_tree(select=idx if self.targets else None)

    # ── OpenCode Go page ─────────────────────────────────────────────────
    def _opencode_go_tab(self, pages: tk.Frame) -> None:
        cfgo = self.cfg.opencode_go
        pal = self.palette
        tab = tk.Frame(pages, bg=pal.page)
        self._pages["opencode_go"] = tab

        card = Card(tab, pal, body_pad=(20, 12))
        card.pack(fill="x")
        rows = RowStack(card.body, pal)

        self.o_enabled = tk.BooleanVar(master=tab, value=cfgo.enabled)
        rows.row("Show usage limits on the tile",
                 lambda p: Toggle(p, pal, self.o_enabled),
                 "5-hour, weekly and monthly limits from the OpenCode Go "
                 "usage endpoint. Pick OpenCode Go in the tray menu to "
                 "display it.")

        def _api_row(parent):
            row = tk.Frame(parent, bg=pal.card)
            self.o_api = ttk.Entry(row, show="*", width=26)
            self.o_api.insert(0, cfgo.api_key)
            self.o_api.pack(side="left", fill="x", expand=True)
            self.o_eye = EyeButton(row, pal,
                                   on_click=self._toggle_o_api_reveal)
            self.o_eye.pack(side="left", padx=(6, 0))
            return row

        rows.row("API key", _api_row,
                 "OpenCode Console → API keys (starts with oc_sk_). "
                 "Stored only in config.toml.")

        def _refresh(parent):
            self.o_refresh = _entry(parent, cfgo.refresh_seconds, width=6)
            return self.o_refresh

        rows.row("Refresh", _refresh,
                 "Seconds between updates. 60 s keeps the countdowns fresh "
                 "without hammering the API.")

        card2 = Card(tab, pal, body_pad=(20, 12))
        card2.pack(fill="x", pady=(10, 0))
        rows2 = RowStack(card2.body, pal)

        def _test_row(parent):
            row = tk.Frame(parent, bg=pal.card)
            self.o_test_btn = ttk.Button(row, text="Test connection",
                                         command=self._test_opencode_go,
                                         cursor="hand2")
            self.o_test_btn.pack(side="left")
            self.o_status = ttk.Label(row, text="", style="Dim.TLabel")
            self.o_status.pack(side="left", padx=(12, 0))
            return row

        rows2.row("Connection test", _test_row,
                  "Fetches the current usage limits with the key above.")

    def _toggle_o_api_reveal(self, revealed: bool) -> None:
        self.o_api.configure(show="" if revealed else "*")

    def _test_opencode_go(self) -> None:
        self.o_status.configure(text="Checking…")
        self.o_test_btn.state(["disabled"])
        api_key = self.o_api.get().strip()
        results: queue.Queue = queue.Queue()

        def work() -> None:
            try:
                from .opencode_go import OpenCodeGoClient
                client = OpenCodeGoClient(OpenCodeGoConfig(
                    enabled=True, api_key=api_key,
                    refresh_seconds=self.cfg.opencode_go.refresh_seconds,
                ))
                stats = client.get()
                if stats.available:
                    msg = (f"Connected — 5h {stats.rolling.percent:.0f}% · "
                           f"week {stats.weekly.percent:.0f}% · "
                           f"month {stats.monthly.percent:.0f}%")
                    results.put((True, msg))
                else:
                    results.put((False, f"No data — {stats.error or 'unknown error'}"))
            except Exception as exc:  # noqa: BLE001
                results.put((False, f"Failed — {exc}"))

        threading.Thread(target=work, daemon=True).start()
        self._poll_test(results, self.o_status, self.o_test_btn)

    # ── Theme page ───────────────────────────────────────────────────────
    def _theme_tab(self, pages: tk.Frame) -> None:
        cfgt = self.cfg.theme
        pal = self.palette
        tab = tk.Frame(pages, bg=pal.page)
        self._pages["theme"] = tab

        card = Card(tab, pal, body_pad=(20, 14))
        card.pack(fill="x")
        rows = RowStack(card.body, pal)

        # UI shows "Cycle"; config.toml stores the same thing as "auto".
        self.t_mode = tk.StringVar(master=tab, value=cfgt.mode or "auto")
        self._option_cards = {}

        def _mode_row(parent):
            row = tk.Frame(parent, bg=pal.card)
            for label, value, desc in (
                ("Cycle", "auto", "Follow the clock below"),
                ("Light", "light", "Stay light all day"),
                ("Dark", "dark", "Stay dark all day"),
            ):
                opt = OptionCard(row, pal, label, desc,
                                 on_click=lambda v=value: self._set_mode(v))
                opt.pack(side="left", padx=(0, 10))
                self._option_cards[value] = opt
            return row

        rows.row("Mode", _mode_row,
                 "Cycle = switch by time of day. Light / Dark stay on one "
                 "theme all day.")

        card2 = Card(tab, pal, body_pad=(20, 12))
        card2.pack(fill="x", pady=(10, 0))
        rows2 = RowStack(card2.body, pal)

        def _dark_from(parent):
            self.t_dark_start = _entry(parent, cfgt.dark_start_hour,
                                       width=4)
            return self.t_dark_start

        def _dark_to(parent):
            self.t_dark_end = _entry(parent, cfgt.dark_end_hour, width=4)
            return self.t_dark_end

        rows2.row("Dark from", _dark_from,
                  "Clock hour (0–23, 24h) when the dark theme turns on.")
        rows2.row("Dark to", _dark_to,
                  "Hour when it turns back to light. May wrap midnight: "
                  "18 to 6 means dark 18:00–05:59. Same hour both sides = "
                  "always light.")
        self._sync_theme()

    def _set_mode(self, value: str) -> None:
        self.t_mode.set(value)
        self._sync_theme()

    def _sync_theme(self) -> None:
        """Grey out the dark-window hours unless Cycle is selected."""
        cycling = self.t_mode.get() == "auto"
        state = "normal" if cycling else "disabled"
        self.t_dark_start.configure(state=state)
        self.t_dark_end.configure(state=state)
        for value, opt in self._option_cards.items():
            opt.set_selected(value == self.t_mode.get())

    # ── Save ─────────────────────────────────────────────────────────────
    def _save(self) -> None:
        refresh_w = _read_int(self.w_refresh, "Weather refresh", self.root)
        if refresh_w is None:
            return
        refresh_a = _read_int(self.a_refresh, "Air quality refresh", self.root)
        if refresh_a is None:
            return
        refresh_p = _read_int(self.p_refresh, "Default check interval",
                              self.root)
        if refresh_p is None:
            return
        refresh_o = _read_int(self.o_refresh, "OpenCode Go refresh",
                              self.root)
        if refresh_o is None:
            return
        dark_start = _read_hour(self.t_dark_start, "Dark-from hour", self.root)
        if dark_start is None:
            return
        dark_end = _read_hour(self.t_dark_end, "Dark-to hour", self.root)
        if dark_end is None:
            return

        cfg = self.cfg
        weather = WeatherConfig(
            enabled=bool(self.w_enabled.get()),
            api_key=self.w_api.get().strip(),
            city=self.w_city.get().strip(),
            country=self.w_country.get().strip().upper(),
            units=self.w_units.get() or "metric",
            refresh_seconds=refresh_w,
            assets_dir=cfg.weather.assets_dir,
        )
        air_quality = AirQualityConfig(
            enabled=bool(self.a_enabled.get()),
            city=self.a_city.get().strip(),
            country=self.a_country.get().strip().upper(),
            refresh_seconds=refresh_a,
            assets_dir=cfg.air_quality.assets_dir,
        )
        pings = PingsConfig(
            enabled=cfg.pings.enabled,
            refresh_seconds=refresh_p,
            targets=[dict(t) for t in self.targets],
        )
        opencode_go = OpenCodeGoConfig(
            enabled=bool(self.o_enabled.get()),
            api_key=self.o_api.get().strip(),
            refresh_seconds=refresh_o,
        )
        theme = ThemeConfig(
            mode=self.t_mode.get() or "auto",
            dark_start_hour=dark_start,
            dark_end_hour=dark_end,
        )
        self.result = Config(
            usb=cfg.usb,
            weather=weather,
            air_quality=air_quality,
            pings=pings,
            opencode_go=opencode_go,
            top_tile=cfg.top_tile,
            greeting=cfg.greeting,
            display=cfg.display,
            theme=theme,
        )
        self._close()


# ─────────────────────────────────────────────────────────────────────────────
# Per-target editor (modal to the settings dialog)
# ─────────────────────────────────────────────────────────────────────────────
class _TargetDialog:
    """Add/edit one ping or curl target — same Win11 chrome as the main
    dialog, in a smaller window."""

    def __init__(self, parent: tk.Misc, target: dict,
                 default_interval: int = 30):
        self.parent = parent
        self.target = dict(target or {})
        self.default_interval = int(default_interval or 30)
        self.palette = current_palette()
        self.result: Optional[dict] = None
        self._header_rows: list = []
        self._closed = False

        win = tk.Toplevel(parent)
        self.win = win
        win.withdraw()
        win.title("Ping target")
        win.configure(background=self.palette.page)
        win.geometry("560x760")
        try:
            win.transient(parent)
        except tk.TclError:
            pass
        self._chrome = WindowChrome(
            win, self.palette, min_size=(520, 560),
            on_minimize=self._chrome_minimize,
            on_maximize=lambda: self._chrome.toggle_maximize(),
            on_close=self._cancel,
            on_escape=self._cancel,
        )
        titlebar = TitleBar(
            win, self.palette, "Ping target", icon=app_icon(16), height=40,
            on_minimize=self._chrome_minimize,
            on_maximize=self._chrome.toggle_maximize,
            on_close=self._cancel,
            on_double=self._chrome.toggle_maximize,
        )
        titlebar.pack(side="top", fill="x")
        self._chrome.titlebar = titlebar
        self._build()

    def run(self) -> Optional[dict]:
        try:
            self.win.grab_set()
        except tk.TclError:
            pass
        self.win.update_idletasks()
        _center(self.win, self.parent)
        self.win.deiconify()
        self.win.lift()
        try:
            self.win.focus_force()
        except tk.TclError:
            pass
        self.win.wait_window()
        return self.result

    def _chrome_minimize(self) -> None:
        if self._chrome:
            self._chrome.minimize()

    # ── build ────────────────────────────────────────────────────────────
    def _build(self) -> None:
        win = self.win
        pal = self.palette
        t = self.target
        install_widget_theme(win, pal)

        body = tk.Frame(win, bg=pal.page)
        body.pack(side="top", fill="both", expand=True, padx=20,
                  pady=(14, 8))

        card = Card(body, pal, body_pad=(18, 12))
        card.pack(fill="x")
        rows = RowStack(card.body, pal)

        self.target_label = tk.StringVar(master=win, value="Host (ICMP)")

        def _name(parent):
            self.e_name = _entry(parent, t.get("name", ""), width=18)
            return self.e_name

        def _type(parent):
            self.e_type = ttk.Combobox(parent, values=("ping", "curl"),
                                       state="readonly", width=10)
            kind = str(t.get("type", "ping")).lower()
            self.e_type.set(kind if kind in ("ping", "curl") else "ping")
            return self.e_type

        def _target(parent):
            self.e_target = _entry(parent,
                                   t.get("host") or t.get("url") or "",
                                   width=26)
            return self.e_target

        def _method(parent):
            self.e_method = _entry(parent, t.get("method", "GET"), width=8)
            return self.e_method

        def _expected(parent):
            self.e_expected = _entry(parent, t.get("expected_status", 0),
                                     width=8)
            return self.e_expected

        def _timeout(parent):
            self.e_timeout = _entry(parent, t.get("timeout_s", 3.0),
                                    width=8)
            return self.e_timeout

        def _interval(parent):
            self.e_refresh = _entry(parent,
                                    t.get("refresh_seconds",
                                          self.default_interval),
                                    width=8)
            return self.e_refresh

        rows.row("Name", _name,
                 "Shown on the tile. Falls back to the host or URL when "
                 "left blank.")
        rows.row("Type", _type,
                 "ping sends an ICMP echo, curl fetches a page.")
        rows.row(self.target_label, _target)
        rows.row("Method", _method, "Only used for curl targets.")
        rows.row("Expected status", _expected,
                 "0 accepts any 2xx response. Only used for curl targets.")
        rows.row("Timeout", _timeout,
                 "Seconds to wait before the check counts as down.")
        rows.row("Check every", _interval,
                 "Seconds between checks for this target.")

        headers_card = Card(body, pal, body_pad=(18, 12))
        headers_card.pack(fill="both", expand=True, pady=(10, 0))
        hb = headers_card.body
        tk.Label(hb, text="Request headers", bg=pal.card, fg=pal.text,
                 font=FONT_ROW, anchor="w").pack(anchor="w")
        tk.Label(hb, text="Only used for curl targets.", bg=pal.card,
                 fg=pal.text_dim, font=FONT_SMALL, anchor="w").pack(
            anchor="w", pady=(2, 8))
        self._hdr_box = tk.Frame(hb, bg=pal.card)
        self._hdr_box.pack(fill="x")
        ttk.Button(hb, text="Add header", style="Tool.TButton",
                  command=self._add_header, cursor="hand2").pack(
            anchor="w", pady=(8, 0))

        for key, value in (t.get("headers") or {}).items():
            self._add_header(str(key), str(value))

        footer = tk.Frame(win, bg=pal.page)
        footer.pack(side="bottom", fill="x", padx=20, pady=(0, 12))
        ttk.Button(footer, text="Save", style="Accent.TButton",
                  command=self._save, cursor="hand2").pack(side="right")
        ttk.Button(footer, text="Cancel", command=self._cancel,
                  cursor="hand2").pack(side="right", padx=(0, 10))

        self.e_type.bind("<<ComboboxSelected>>", self._sync_type)
        self._sync_type()

    def _sync_type(self, *_args) -> None:
        curl = (self.e_type.get() or "ping").lower() == "curl"
        self.target_label.set("URL (HTTP)" if curl else "Host (ICMP)")
        for widget in (self.e_method, self.e_expected):
            widget.state(["!disabled"] if curl else ["disabled"])

    def _add_header(self, key: str = "", value: str = "") -> None:
        pal = self.palette
        row = tk.Frame(self._hdr_box, bg=pal.card)
        row.pack(fill="x", pady=(0, 6))
        k = ttk.Entry(row, width=16)
        k.insert(0, key)
        k.pack(side="left", fill="x", expand=True)
        tk.Label(row, text=":", bg=pal.card, fg=pal.text_dim).pack(
            side="left", padx=(6, 6))
        v = ttk.Entry(row, width=20)
        v.insert(0, value)
        v.pack(side="left", fill="x", expand=True)
        remove = ttk.Button(row, text="×", style="Tool.TButton", width=3,
                            cursor="hand2",
                            command=lambda: self._remove_header(row))
        remove.pack(side="left", padx=(6, 0))
        self._header_rows.append((k, v, row))

    def _remove_header(self, row: tk.Misc) -> None:
        self._header_rows = [hr for hr in self._header_rows if hr[2] is not row]
        try:
            row.destroy()
        except tk.TclError:
            pass

    # ── save ─────────────────────────────────────────────────────────────
    def _save(self) -> None:
        win = self.win
        name = self.e_name.get().strip()
        kind = (self.e_type.get() or "ping").strip().lower()
        dest = self.e_target.get().strip()

        if not dest:
            messagebox.showerror(
                "Ping target",
                "Enter a host for a ping target, or a full URL for a curl "
                "target.", parent=win)
            self.e_target.focus_set()
            return

        try:
            timeout = float(self.e_timeout.get().strip() or 3.0)
        except ValueError:
            messagebox.showerror("Ping target",
                                 "Timeout needs a number, e.g. 3 or 2.5.",
                                 parent=win)
            self.e_timeout.focus_set()
            return
        if timeout <= 0:
            messagebox.showerror("Ping target",
                                 "Timeout needs to be greater than 0.",
                                 parent=win)
            self.e_timeout.focus_set()
            return

        interval = _read_int(self.e_refresh, "Check interval", win)
        if interval is None:
            return

        try:
            expected = int(self.e_expected.get().strip() or 0)
        except ValueError:
            messagebox.showerror("Ping target",
                                 "Expected status needs a number — use 0 for "
                                 "any successful response.", parent=win)
            self.e_expected.focus_set()
            return

        headers = {}
        for k_entry, v_entry, _row in self._header_rows:
            key = k_entry.get().strip()
            if key:
                headers[key] = v_entry.get().strip()

        out = {
            "name": name or dest,
            "type": kind,
            "headers": headers,
            "timeout_s": timeout,
            "refresh_seconds": interval,
            "method": (self.e_method.get().strip().upper() or "GET")
                      if kind == "curl" else "GET",
            "expected_status": expected if kind == "curl" else 0,
        }
        if kind == "curl":
            out["url"] = dest
        else:
            out["host"] = dest

        self.result = out
        self._close()

    def _cancel(self) -> None:
        self.result = None
        self._close()

    def _close(self) -> None:
        self._closed = True
        try:
            self.win.grab_release()
        except tk.TclError:
            pass
        try:
            self.win.destroy()
        except tk.TclError:
            pass