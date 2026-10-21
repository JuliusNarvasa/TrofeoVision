"""Settings dialog for Trofeo Vision (tkinter).

Opened from the tray menu ("Settings…"). Returns an updated ``Config`` on
Save, or ``None`` on Cancel / when a dialog was already open.

Tabs: Weather (OpenWeatherMap), Air Quality (Open-Meteo, keyless) and
Pings (the ping/curl target list).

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

import queue
import gc
import threading
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Optional

from .config import AirQualityConfig, Config, PingsConfig, WeatherConfig

# ─────────────────────────────────────────────────────────────────────────────
# Palette — light, native-feeling dialog (a dark body inside the native
# light title bar reads as broken, so we stay light and keep the colour
# budget for a single accent on the primary action).
# ─────────────────────────────────────────────────────────────────────────────
BG = "#ffffff"
FIELD = "#ffffff"
BORDER = "#e2e3ea"
TEXT = "#17181d"
MUTED = "#6c6f7b"
ACCENT = "#2f6bdd"
ACCENT_HOVER = "#3d7aef"
ACCENT_DOWN = "#2455bd"
HOVER = "#eceef4"
HEAD_BG = "#f5f6fa"
OK_GREEN = "#1c7a4a"
ERR_RED = "#b3261e"

FONT = ("Segoe UI", 10)
FONT_SMALL = ("Segoe UI", 9)
FONT_TITLE = ("Segoe UI", 12, "bold")

_DIALOG_W = 660
_DIALOG_H = 700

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
        _install_look(root)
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
# Window setup + styling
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

    # Build off-screen, show once everything is laid out (no flash of a
    # half-built window, no resize jitter).
    root.withdraw()
    root.title("Trofeo Vision — Settings")
    root.configure(background=BG)
    root.resizable(False, True)
    root.minsize(_DIALOG_W, 560)
    root.geometry(f"{_DIALOG_W}x{_DIALOG_H}")
    # Above the tray click that spawned us, unpinned again a moment later.
    try:
        root.attributes("-topmost", True)
    except tk.TclError:
        pass
    return root


def _install_look(root: tk.Misc) -> None:
    root.option_add("*Font", FONT)
    root.option_add("*Text.Font", FONT)
    root.option_add("*TCombobox*Listbox.font", FONT)
    root.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
    root.option_add("*TCombobox*Listbox.selectForeground", "#ffffff")
    _install_styles(root)


def _install_styles(root: tk.Misc) -> None:
    style = ttk.Style(root)
    try:
        style.theme_use("clam")  # the only bundled theme that honours colours
    except tk.TclError:
        pass

    style.configure(
        ".",
        background=BG,
        foreground=TEXT,
        font=FONT,
        bordercolor=BORDER,
        focuscolor=ACCENT,
        troughcolor="#eceef3",
        fieldbackground=FIELD,
        selectbackground=ACCENT,
        selectforeground="#ffffff",
    )

    style.configure("TFrame", background=BG)
    style.configure("TLabel", background=BG, foreground=TEXT)
    style.configure("Muted.TLabel", background=BG, foreground=MUTED, font=FONT_SMALL)
    style.configure("Section.TLabel", background=BG, foreground=TEXT, font=FONT_TITLE)
    style.configure("TSeparator", background=BORDER)

    # Notebook: quiet, compact tabs — the selected one melts into the page.
    style.configure("TNotebook", background=BG, borderwidth=0, tabmargins=(6, 6, 6, 0))
    style.configure(
        "TNotebook.Tab",
        background=HEAD_BG,
        foreground=MUTED,
        padding=(12, 5),
        borderwidth=0,
        # 9 pt on both states — same box size, so clicking a tab never
        # makes the row jump; weight + colour do the selected/unselected
        # differentiation instead of size.
        font=FONT_SMALL,
    )
    style.map(
        "TNotebook.Tab",
        # Selected first, so a hovered *selected* tab keeps the page colour.
        background=[("selected", BG), ("active", "#f0f1f6")],
        foreground=[("selected", TEXT), ("active", "#3c3f4a")],
        font=[
            # Selected first: bold face of the same 9 pt size.
            ("selected", ("Segoe UI", 9, "bold", "normal", "normal")),
            ("!selected", ("Segoe UI", 9, "normal", "normal", "normal")),
        ],
        # Keep every tab the same size — clam otherwise grows the selected
        # tab by a pixel, which makes the whole row jump on click.
        expand=[("selected", (0, 0, 0, 0))],
    )

    # Buttons: flat neutral by default, one accent for the primary action.
    style.configure(
        "TButton",
        background="#f3f4f8",
        foreground=TEXT,
        borderwidth=1,
        relief="flat",
        padding=(14, 7),
        font=FONT,
    )
    style.map(
        "TButton",
        background=[("pressed", "#e2e4ec"), ("active", HOVER)],
        bordercolor=[("active", "#cdd0da")],
    )
    style.configure(
        "Accent.TButton",
        background=ACCENT,
        foreground="#ffffff",
        borderwidth=0,
        padding=(20, 8),
        font=FONT,
    )
    style.map(
        "Accent.TButton",
        background=[("pressed", ACCENT_DOWN), ("active", ACCENT_HOVER)],
        foreground=[("disabled", "#e4ebfa")],
    )
    style.configure("Tool.TButton", padding=(10, 6), font=FONT_SMALL)
    style.configure("Icon.TButton", padding=(4, 1), font=FONT_SMALL)
    style.map("Icon.TButton", background=[("active", "#e6e9f1")])

    style.configure("TCheckbutton", background=BG, foreground=TEXT)
    style.map("TCheckbutton", background=[("active", BG)])

    style.configure("TEntry", fieldbackground=FIELD, foreground=TEXT,
                    borderwidth=1, relief="flat", padding=6, insertcolor=TEXT)
    style.map("TEntry", bordercolor=[("focus", ACCENT)])

    style.configure("TCombobox", fieldbackground=FIELD, foreground=TEXT,
                    borderwidth=1, relief="flat", padding=6, arrowcolor=MUTED)
    style.map(
        "TCombobox",
        fieldbackground=[("readonly", FIELD), ("disabled", "#f4f5f8")],
        bordercolor=[("focus", ACCENT)],
        foreground=[("disabled", MUTED)],
    )

    style.configure(
        "TLabelframe",
        background=BG,
        borderwidth=1,
        relief="solid",
        bordercolor=BORDER,
        padding=(14, 12),
    )
    style.configure("TLabelframe.Label", background=BG, foreground=MUTED,
                    font=("Segoe UI", 9, "bold"))

    style.configure("Treeview", background=FIELD, fieldbackground=FIELD,
                    foreground=TEXT, borderwidth=0, relief="flat",
                    rowheight=28, font=FONT)
    style.map(
        "Treeview",
        background=[("selected", ACCENT)],
        foreground=[("selected", "#ffffff")],
    )
    style.configure("Treeview.Heading", background=HEAD_BG, foreground=MUTED,
                    font=("Segoe UI", 9, "bold"), padding=(8, 7), relief="flat")
    style.map("Treeview.Heading", background=[("active", HOVER)])

    style.configure("Vertical.TScrollbar", background="#d8dae2",
                    troughcolor=BG, bordercolor=BG, arrowcolor=MUTED,
                    relief="flat", width=12)
    style.map("Vertical.TScrollbar", background=[("active", "#c3c6d2")])


# ─────────────────────────────────────────────────────────────────────────────
# Small layout helpers
# ─────────────────────────────────────────────────────────────────────────────
class _Rows:
    """Adds label-left / widget-right rows to a frame on a shared grid."""

    def __init__(self, parent: tk.Misc):
        self.parent = parent
        self.row = 0
        parent.columnconfigure(0, minsize=132)
        parent.columnconfigure(1, weight=1)

    def field(self, label, widget, *, hint: Optional[str] = None,
              sticky: str = "ew", pady: int = 8):
        if isinstance(label, tk.Variable):
            lbl = ttk.Label(self.parent, textvariable=label)
        else:
            lbl = ttk.Label(self.parent, text=label)
        lbl.grid(row=self.row, column=0, sticky="w", padx=(0, 14), pady=(0, pady))
        widget.grid(row=self.row, column=1, sticky=sticky, pady=(0, pady))
        self.row += 1
        if hint:
            ttk.Label(self.parent, text=hint, style="Muted.TLabel",
                      wraplength=380, justify="left").grid(
                row=self.row, column=1, sticky="w", pady=(0, pady))
            self.row += 1
        return widget

    def check(self, text: str, variable: tk.Variable, command=None) -> ttk.Checkbutton:
        cb = ttk.Checkbutton(self.parent, text=text, variable=variable,
                             command=command)
        cb.grid(row=self.row, column=0, columnspan=2, sticky="w",
                pady=(0, 12))
        self.row += 1
        return cb


def _page_header(parent: tk.Misc, title: str, subtitle: str = "") -> None:
    ttk.Label(parent, text=title, style="Section.TLabel").pack(anchor="w")
    if subtitle:
        ttk.Label(parent, text=subtitle, style="Muted.TLabel",
                  wraplength=560, justify="left").pack(anchor="w", pady=(3, 0))
    ttk.Separator(parent, orient="horizontal").pack(fill="x", pady=(10, 14))


def _entry(parent: tk.Misc, value="", *, width: Optional[int] = None) -> ttk.Entry:
    e = ttk.Entry(parent)
    if value not in (None, ""):
        e.insert(0, str(value))
    if width:
        e.configure(width=width)
    return e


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


# ─────────────────────────────────────────────────────────────────────────────
# Main dialog
# ─────────────────────────────────────────────────────────────────────────────
class _SettingsDialog:
    def __init__(self, root: tk.Misc, cfg: Config, parent):
        self.root = root
        self.cfg = cfg
        self.parent = parent
        self.result: Optional[Config] = None
        self.targets = [dict(t) for t in (cfg.pings.targets or [])]
        self._closed = False
        self._raise_job = None
        self._unpin_job = None
        self._test_job = None

    # ── lifecycle ────────────────────────────────────────────────────────
    def run(self) -> Optional[Config]:
        self._build()
        self._present()
        self.root.wait_window()
        return self.result

    def _build(self) -> None:
        root = self.root
        root.protocol("WM_DELETE_WINDOW", self._cancel)

        # Pack bottom-up: footer strip, hairline, then the tab body.
        footer = ttk.Frame(root, padding=(18, 12, 18, 14))
        footer.pack(side="bottom", fill="x")
        ttk.Button(footer, text="Save", style="Accent.TButton",
                   command=self._save, cursor="hand2").pack(side="right")
        ttk.Button(footer, text="Cancel", command=self._cancel,
                   cursor="hand2").pack(side="right", padx=(0, 10))
        ttk.Label(footer, text="Saved to config.toml and applied right away.",
                  style="Muted.TLabel").pack(side="left")

        ttk.Separator(root, orient="horizontal").pack(side="bottom", fill="x")

        nb = ttk.Notebook(root)
        nb.pack(fill="both", expand=True, padx=16, pady=(14, 12))
        self._weather_tab(nb)
        self._air_quality_tab(nb)
        self._pings_tab(nb)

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

    # ── Weather tab ──────────────────────────────────────────────────────
    def _weather_tab(self, nb: ttk.Notebook) -> None:
        cfgw = self.cfg.weather
        tab = ttk.Frame(nb, padding=(18, 16))
        nb.add(tab, text="Weather")
        _page_header(tab, "Weather",
                     "Live conditions for the greeting tile at the top of the dashboard.")

        self.w_enabled = tk.BooleanVar(master=tab, value=cfgw.enabled)

        box = ttk.LabelFrame(tab, text="OpenWeatherMap", padding=(16, 12))
        box.pack(fill="x")
        rows = _Rows(box)
        rows.check("Show weather on the tile", self.w_enabled)

        # API key row: masked entry + inline reveal toggle.
        api_row = ttk.Frame(box)
        self.w_api = ttk.Entry(api_row, show="*")
        self.w_api.insert(0, cfgw.api_key)
        self.w_api.pack(side="left", fill="x", expand=True)
        show_api = tk.BooleanVar(master=tab, value=False)

        def _toggle_api() -> None:
            self.w_api.configure(show="" if show_api.get() else "*")

        ttk.Checkbutton(api_row, text="Show", variable=show_api,
                        command=_toggle_api).pack(side="left", padx=(10, 0))
        rows.field("API key", api_row,
                   hint="Get a free key at home.openweathermap.org/api_keys "
                        "and paste it here.")

        self.w_city = rows.field("City", _entry(box, cfgw.city))
        self.w_country = rows.field(
            "Country", _entry(box, cfgw.country, width=6), sticky="w",
            hint="Two-letter country code, e.g. PH.")

        self.w_units = ttk.Combobox(box, values=("metric", "imperial"),
                                    state="readonly", width=12)
        self.w_units.set(cfgw.units if cfgw.units in ("metric", "imperial")
                         else "metric")
        rows.field("Units", self.w_units, sticky="w")

        self.w_refresh = rows.field(
            "Refresh", _entry(box, cfgw.refresh_seconds, width=8),
            sticky="w", hint="Seconds between updates.")

        status_row = ttk.Frame(tab)
        status_row.pack(fill="x", padx=2, pady=(14, 0))
        self.w_test_btn = ttk.Button(status_row, text="Test connection",
                                     command=self._test_weather,
                                     cursor="hand2")
        self.w_test_btn.pack(side="left")
        self.w_status = ttk.Label(status_row, text="", style="Muted.TLabel")
        self.w_status.pack(side="left", padx=(12, 0))

    def _test_weather(self) -> None:
        self.w_status.configure(text="Checking…", foreground=MUTED)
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

    def _poll_test(self, results: "queue.Queue") -> None:
        if self._closed:
            return
        try:
            ok, msg = results.get_nowait()
        except queue.Empty:
            try:
                self._test_job = self.root.after(
                    120, lambda: self._poll_test(results))
            except tk.TclError:
                pass
            return
        try:
            self.w_status.configure(text=msg,
                                    foreground=OK_GREEN if ok else ERR_RED)
            self.w_test_btn.state(["!disabled"])
        except tk.TclError:
            pass

    # ── Air quality tab ──────────────────────────────────────────────────
    def _air_quality_tab(self, nb: ttk.Notebook) -> None:
        cfga = self.cfg.air_quality
        tab = ttk.Frame(nb, padding=(18, 16))
        nb.add(tab, text="Air Quality")
        _page_header(tab, "Air Quality",
                     "Air quality for the greeting tile, from the free "
                     "Open-Meteo service.")

        self.a_enabled = tk.BooleanVar(master=tab, value=cfga.enabled)

        box = ttk.LabelFrame(tab, text="Open-Meteo (no API key needed)",
                             padding=(16, 12))
        box.pack(fill="x")
        rows = _Rows(box)
        rows.check("Show air quality on the tile", self.a_enabled)

        self.a_city = rows.field(
            "City", _entry(box, cfga.city),
            hint="Leave blank to use the city from the Weather tab.")
        self.a_country = rows.field(
            "Country", _entry(box, cfga.country, width=6), sticky="w",
            hint="Two-letter country code — keeps similarly named cities apart.")
        self.a_refresh = rows.field(
            "Refresh", _entry(box, cfga.refresh_seconds, width=8),
            sticky="w", hint="Seconds between updates. Air quality moves "
                             "slowly, so a longer interval is fine.")

    # ── Pings tab ────────────────────────────────────────────────────────
    def _pings_tab(self, nb: ttk.Notebook) -> None:
        tab = ttk.Frame(nb, padding=(18, 16))
        nb.add(tab, text="Pings")
        _page_header(tab, "Pings",
                     "Hosts and pages checked in the background. They show up "
                     "on the device when the top tile is set to Pings.")

        box = ttk.LabelFrame(tab, text="Ping / curl targets",
                             padding=(12, 12))
        box.pack(fill="both", expand=True)

        body = ttk.Frame(box)
        body.pack(fill="both", expand=True)

        # Pack order matters: the fixed-width toolbar must be packed
        # BEFORE the expanding tree, otherwise the tree's expand consumes
        # the whole body and the toolbar renders at zero width (invisible
        # but still clickable). Fixed first, expanding last.
        tools = ttk.Frame(body)
        tools.pack(side="right", fill="y", padx=(12, 0))

        tree_wrap = ttk.Frame(body)
        tree_wrap.pack(side="left", fill="both", expand=True)

        self.tree = ttk.Treeview(tree_wrap,
                                 columns=("name", "type", "target", "interval"),
                                 show="headings", selectmode="browse", height=8)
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

        self.p_add = ttk.Button(tools, text="Add", style="Tool.TButton",
                                width=9, command=self._add_target,
                                cursor="hand2")
        self.p_add.pack(fill="x", pady=(0, 6))
        self.p_edit = ttk.Button(tools, text="Edit", style="Tool.TButton",
                                 width=9, command=self._edit_target,
                                 cursor="hand2")
        self.p_edit.pack(fill="x", pady=(0, 6))
        self.p_remove = ttk.Button(tools, text="Remove", style="Tool.TButton",
                                   width=9, command=self._remove_target,
                                   cursor="hand2")
        self.p_remove.pack(fill="x")

        meta = ttk.Frame(tab)
        meta.pack(fill="x", pady=(12, 0))
        ttk.Label(meta, text="Default check interval").pack(side="left")
        self.p_refresh = _entry(meta, self.cfg.pings.refresh_seconds, width=6)
        self.p_refresh.pack(side="left", padx=(10, 6))
        ttk.Label(meta, text="seconds", style="Muted.TLabel").pack(side="left")
        ttk.Label(meta, text="Double-click a row to edit · Del removes it.",
                  style="Muted.TLabel").pack(side="right")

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
        self.result = Config(
            usb=cfg.usb,
            weather=weather,
            air_quality=air_quality,
            pings=pings,
            top_tile=cfg.top_tile,
            greeting=cfg.greeting,
            display=cfg.display,
            theme=cfg.theme,
        )
        self._close()


# ─────────────────────────────────────────────────────────────────────────────
# Per-target editor (modal to the settings dialog)
# ─────────────────────────────────────────────────────────────────────────────
class _TargetDialog:
    """Add/edit one ping or curl target."""

    def __init__(self, parent: tk.Misc, target: dict,
                 default_interval: int = 30):
        self.parent = parent
        self.target = dict(target or {})
        self.default_interval = int(default_interval or 30)
        self.result: Optional[dict] = None
        self._header_rows: list[tuple[ttk.Entry, ttk.Entry, tk.Misc]] = []

        win = tk.Toplevel(parent)
        self.win = win
        win.withdraw()
        win.title("Ping target")
        win.configure(background=BG)
        win.transient(parent)          # keeps it above the settings dialog
        win.resizable(False, True)
        win.geometry("540x620")
        win.minsize(540, 520)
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

    # ── build ────────────────────────────────────────────────────────────
    def _build(self) -> None:
        win = self.win
        t = self.target
        win.protocol("WM_DELETE_WINDOW", self._cancel)

        footer = ttk.Frame(win, padding=(18, 12, 18, 14))
        footer.pack(side="bottom", fill="x")
        ttk.Button(footer, text="Save", style="Accent.TButton",
                   command=self._save, cursor="hand2").pack(side="right")
        ttk.Button(footer, text="Cancel", command=self._cancel,
                   cursor="hand2").pack(side="right", padx=(0, 10))
        ttk.Separator(win, orient="horizontal").pack(side="bottom", fill="x")

        body = ttk.Frame(win, padding=(18, 16))
        body.pack(fill="both", expand=True)

        form = ttk.Frame(body)
        form.pack(fill="x")
        rows = _Rows(form)

        self.e_name = rows.field("Name", _entry(form, t.get("name", "")),
                                 hint="Shown on the tile. Falls back to the "
                                      "host or URL when left blank.")

        kind = str(t.get("type", "ping")).lower()
        self.e_type = ttk.Combobox(form, values=("ping", "curl"),
                                   state="readonly", width=10)
        self.e_type.set(kind if kind in ("ping", "curl") else "ping")
        rows.field("Type", self.e_type, sticky="w",
                   hint="ping sends an ICMP echo, curl fetches a page.")

        self.target_label = tk.StringVar(master=win, value="Host (ICMP)")
        self.e_target = rows.field(
            self.target_label,
            _entry(form, t.get("host") or t.get("url") or ""))

        self.e_method = rows.field(
            "Method", _entry(form, t.get("method", "GET"), width=10),
            sticky="w", hint="Only used for curl targets.")

        self.e_expected = rows.field(
            "Expected status",
            _entry(form, t.get("expected_status", 0), width=10), sticky="w",
            hint="0 accepts any 2xx response. Only used for curl targets.")

        timeout = rows.field(
            "Timeout", _entry(form, t.get("timeout_s", 3.0), width=10),
            sticky="w", hint="Seconds to wait before the check counts as down.")

        interval = rows.field(
            "Check every", _entry(form, t.get("refresh_seconds",
                                              self.default_interval), width=10),
            sticky="w", hint="Seconds between checks for this target.")

        self.e_timeout = timeout
        self.e_refresh = interval

        headers_box = ttk.LabelFrame(body, text="Request headers",
                                     padding=(12, 10))
        headers_box.pack(fill="both", expand=True, pady=(14, 0))
        ttk.Label(headers_box, text="Only used for curl targets.",
                  style="Muted.TLabel").pack(anchor="w", pady=(0, 8))
        self.hdr_host = ttk.Frame(headers_box)
        self.hdr_host.pack(fill="x")
        ttk.Button(headers_box, text="Add header", style="Tool.TButton",
                   command=lambda: self._add_header(), cursor="hand2").pack(
            anchor="w", pady=(10, 0))

        for key, value in (t.get("headers") or {}).items():
            self._add_header(str(key), str(value))

        self.e_type.bind("<<ComboboxSelected>>", self._sync_type)
        self._sync_type()

    def _sync_type(self, *_args) -> None:
        curl = (self.e_type.get() or "ping").lower() == "curl"
        self.target_label.set("URL (HTTP)" if curl else "Host (ICMP)")
        for widget in (self.e_method, self.e_expected):
            widget.state(["!disabled"] if curl else ["disabled"])

    def _add_header(self, key: str = "", value: str = "") -> None:
        row = ttk.Frame(self.hdr_host)
        row.pack(fill="x", pady=(0, 6))

        k = ttk.Entry(row, width=16)
        k.insert(0, key)
        k.pack(side="left", fill="x", expand=True)
        ttk.Label(row, text=":", style="Muted.TLabel").pack(side="left",
                                                            padx=(6, 6))
        v = ttk.Entry(row, width=20)
        v.insert(0, value)
        v.pack(side="left", fill="x", expand=True)

        remove = ttk.Button(row, text="×", style="Icon.TButton", width=3,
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
        try:
            self.win.grab_release()
        except tk.TclError:
            pass
        try:
            self.win.destroy()
        except tk.TclError:
            pass
