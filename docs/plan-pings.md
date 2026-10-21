# Plan: "Pings" top-tile section + Settings popup

Status: **draft — awaiting user confirmation.** No code changes yet.

## 1. Summary

Add a third top-tile payload, **"Pings"**, alongside `weather` and `air_quality`.
The tile shows a list of configured ping/curl targets, each with a green (up)
or red (down) indicator. Targets are managed through a new **Settings…**
entry in the tray menu, whose dialog has three tabs:

- **Weather** — API key + location/units/refresh (full OWM param set; see §6.1).
- **Air Quality** — location/refresh + headline index/pollutants/domains/timezone (full
  Open-Meteo AQ param set; keyless — see §6.2).
- **Pings** — list of ping/curl targets with CRUD (key/value headers, per-target
  cadence).

Settings persist to `config.toml` via the existing `Config.save()` path and
take effect on the next frame (no restart) for the top-tile mode; API-key /
target changes rebuild the affected clients.

## 2. Data model

### 2.1 Config (`trofeo_vision/config.py`)

- `TopTileConfig.mode` accepts `"pings"` in addition to `"weather"` /
  `"air_quality"`.
- New `PingsConfig`:
  ```python
  @dataclass(frozen=True)
  class PingsConfig:
      enabled: bool = True
      refresh_seconds: int = 30
      targets: list[dict] = field(default_factory=list)
  ```
  Each target dict (validated in the client) carries:
  `{name, type: "ping"|"curl", host|url, headers: dict, timeout_s: float,
    refresh_seconds: int (per-target cadence, default 30),
    method: str (curl only, default GET), expected_status: int (curl only, default 2xx)}`.
  Using `list[dict]` (not a nested dataclass) keeps TOML serialization
  trivial (`[[pings.targets]]` array-of-tables) and matches how the rest of
  the config is splatted.
- Add `pings: PingsConfig` to `Config` and to `Config.load()` (splatted via
  `PingsConfig(**data.get("pings", {}))`), `_to_toml_template()` (new
  `[pings]` section + `[[pings.targets]]` blocks), and `write_default()`.
- Add `api_key: str = ""` to `AirQualityConfig` only if we decide to support
  a keyed provider (see §9.1). Default empty keeps Open-Meteo path working.

### 2.2 Sensors (`trofeo_vision/sensors_types.py`)

- `PingResult` dataclass: `{name, kind, target, ok, latency_ms, status_code,
  error, checked_at}`.
- `PingsStats`: `{available, targets: list[PingResult], error, last_check}`.
- `SensorSnapshot.pings: PingsStats`.

## 3. Pings client (`trofeo_vision/pings.py`, new)

- `PingsClient(PingsConfig)` runs a **background daemon thread** (started in
  `__init__`, stopped via `stop()`) that refreshes targets on their own
  cadence. `get() -> PingsStats` is non-blocking and returns the latest
  cached snapshot (placeholder stats until the first check lands).
- Default global cadence = 30 s (≈2 requests/min); each target may override
  via `refresh_seconds`. The scheduler only fires a target when
  `now >= last_check + refresh_seconds`.
- Per-target checks run in parallel via `concurrent.futures.ThreadPoolExecutor`
  (max_workers = min(8, len(targets))), each capped at `timeout_s` (default 3s):
  - `ping`: subprocess `ping -n 1 -w <ms> <host>` on Windows
    (`-c 1 -W <s>` elsewhere), parse exit code + RTT.
  - `curl`: `requests` (already a dep) with headers, method, timeout; success =
    2xx (or `expected_status`), record latency + status code.
- Per-target backoff: a failing target retries on its normal cadence; a total
  client failure (no targets reachable) keeps last-good results and logs.
- `PingsStats.available = True` once at least one check has completed.

## 4. Renderer (`trofeo_vision/renderer.py`)

- `draw_pings_tile(image, draw, x, y, w, h, snapshot, greeting_name)`:
  - Same 414×268 slot and rounded corners.
  - Header: `Good <time>, <name>` + `• <N> targets · <M> up`.
  - Body: **2 columns × 3 rows** (max 6 targets). Each cell = colored dot
    (green/red/gray for pending) + name (truncated) + latency (right-aligned).
  - Footer: last-check timestamp or "checking…" when no result yet.
  - Background: solid `C.CARD` with a **stylized accent border** (designer to
    refine — accent color per overall health: green if all up, red if any down).
- `draw_top_tile(...)` gains a `"pings"` branch and a `pings_stats`/snapshot
  already carries pings, so no new image-loader arg needed. Signature stays
  `draw_top_tile(..., top_tile_mode, weather_images, air_quality_images)`;
  pings tile ignores image loaders.
- `Renderer.render()` / `_draw_layout()` unchanged signatures (pings data is
  inside `snapshot`).

## 5. Entry points

- `main.py`: import `PingsClient`, `PingsStats`; build client in `run_dry` /
  `run_live`; extend `snapshot_with_weather` → `snapshot_with_top_tiles`
  (add pings fill when unavailable), thread `pings` through `SensorSnapshot`.
  CLI `--top-tile` choices += `pings`.
- `render_offline.py`: same plumbing; `--top-tile` choices += `pings`.
- `tray.py`: build `PingsClient` in `_render_loop`; store clients on `self`
  (see §6); refetch guard for pings; render call unchanged.

## 6. Tray: Settings dialog + client rebuild

- Menu: add `MenuItem("Settings…", self._on_settings)` (after Force Refresh)
  and a third radio `MenuItem("Pings", … checked on mode == "pings")`.
  `_on_choose_top_tile` valid set becomes `("weather", "air_quality", "pings")`.
- `_on_settings()` opens a **tkinter** modal dialog (`tkinter.Tk`/`Toplevel`
  with `ttk.Notebook`, 3 tabs) on the UI thread. pystray callbacks run on
  the UI thread, so a blocking Tk mainloop is acceptable (tray icon pauses
  until closed).
- Dialog tabs (fields per librarian research in plan appendix §A):
  - **Weather** (OWM): `api_key` (masked + show/hide + "Test" button),
    `city`, `country` (ISO alpha2 combo), `units` (Metric/Imperial),
    `refresh_seconds` (floor 600). Advanced (collapsed): `lang`, `cnt`,
    lat/lon/id/zip override. Note: `units` requires renderer update to
    display the unit symbol (currently hardcoded `°`).
  - **Air Quality** (Open-Meteo, keyless): `city`, `country` (blank → inherit
    from Weather), `refresh_seconds`, headline index (US/European radio),
    pollutant toggles, `domains`, `timezone`, `cell_selection`, lat/lon
    override. "Test location" button runs both geocoders and shows resolved
    name + coords.
  - **Pings**: listbox of targets (max 6, shown as 2×3 in tile) + Add / Edit /
    Remove; Add/Edit sub-dialog: type (ping/curl), name, host/url, headers
    (key/value grid), timeout, method, expected status, `refresh_seconds`.
    Empty state: tile shows "No targets configured — open Settings…".
  - Common: Save / Cancel. Save builds a new `Config` (refactor the duplicated
    rebuild blocks into `dataclasses.replace` or a helper) and calls
    `cfg.save()`.
- After save, tray calls `self._apply_settings(new_cfg)` which, under lock:
  swaps `self.cfg`, rebuilds `weather`/`air_quality`/`pings` clients and
  image loaders on `self`, updates `_top_tile_mode`. Render loop reads
  `self.weather_client` etc. each frame (atomic attr swap).

## 7. SensorSnapshot plumbing for clients on `self`

Refactor `_render_loop` to store `self.weather_client`, `self.air_quality_client`,
`self.pings_client`, `self.weather_images`, `self.air_quality_images` instead
of locals, so the UI thread can swap them. Render loop references
`self.weather_client.get()` etc.

## 8. Tests (new, `tests/` currently empty)

- `tests/test_config_roundtrip.py`: load/save round-trip with pings targets,
  unknown-key tolerance.
- `tests/test_pings.py`: mock `subprocess.run` / `urllib` to assert up/down
  parsing, timeout handling, never-raise `get()`, backoff.
- `tests/test_renderer_smoke.py`: render one frame in each top-tile mode
  (weather/air_quality/pings) and save PNG to `tmp_path`.

Add `pytest` to `requirements.txt` (dev). No CI config exists today.

## 9. Resolved decisions (from user)

1. AQ tab exposes the full Open-Meteo param set (city, country, refresh,
   headline index, pollutants, domains, timezone, cell_selection, lat/lon) —
   no API key (keyless). Weather tab exposes the full OWM param set
   (api_key, city, country, units, refresh, plus advanced lang/cnt/lat/lon).
   See appendix §A for the complete advertised param lists.
2. Pings tile uses a **stylized accent border** (designer to refine) rather
   than a plain solid card.
3. Cap at **6 targets, 3 per column** (2 columns). Targets beyond 6 are not
   shown in the tile (list in Settings still holds them; tile shows first 6
   + "…+N more").
4. **Background refresh thread** with per-target cadence (default 30 s ≈
   2 req/min); non-blocking `get()`.
5. Curl headers use a **key/value grid**.
6. Empty state: tile shows "No targets configured — open Settings…".

## 10. Touch list (files)

New:
- `trofeo_vision/pings.py`
- `trofeo_vision/settings_dialog.py`
- `tests/test_config_roundtrip.py`, `tests/test_pings.py`,
  `tests/test_renderer_smoke.py`

Modified:
- `trofeo_vision/config.py`
- `trofeo_vision/sensors_types.py`
- `trofeo_vision/renderer.py`
- `trofeo_vision/main.py`
- `trofeo_vision/tray.py`
- `scripts/render_offline.py`
- `AGENTS.md`, `README.md`
- `requirements.txt` (pytest, dev)

## 11. Suggested implementation order

1. Config + sensors_types (foundation; unblocks everything).
2. `pings.py` client + unit tests.
3. Renderer `draw_pings_tile` + dispatcher + smoke render.
4. Thread through `main.py` / `render_offline.py` / `tray.py` (without settings).
5. Tray Settings dialog + client rebuild + menu radios.
6. Docs + AGENTS.md update + requirements.
7. Full manual render verification (`render_offline.py --top-tile pings`).

Estimated scope: ~600–900 LOC across new + modified files. Medium risk mainly
in the tkinter dialog threading and the config rebuild refactor.

---

## Appendix A — Complete advertised API parameter lists (librarian research)

### A.1 OpenWeatherMap 2.5

Endpoints: `/data/2.5/forecast` (app's), `/data/2.5/weather`, `/geo/1.0/{direct,reverse,zip}`.

`/forecast` & `/weather` shared params: `q` (city[,state,country]) | `id` (city id) |
`lat`+`lon` | `zip`; `appid` (required); `units` (standard/metric/imperial);
`lang` (~50 codes); `mode` (json/xml — **never expose xml**).
`/forecast`-only: `cnt` (1–40, clamped silently). `/weather` ignores `cnt`.
Geocoding: `q`, `limit` (≤5), `lat`/`lon`, `zip`, `appid`.

Quirks: invalid `units` silently falls back to Kelvin; `cnt>40` clamps to 40;
`lang` only affects `weather[].description` (app derives condition from icon
code, so no visible effect today); built-in `q=` geocoder is deprecated;
activation of a new key can take up to 2 h; free tier = 60 calls/min.
Model updates ≤1/10 min → floor `refresh_seconds` at 600.

### A.2 Open-Meteo Air Quality

Endpoints: `geocoding-api.open-meteo.com/v1/search` (and `/v1/get?id=`),
`air-quality-api.open-meteo.com/v1/air-quality`.

Geocoding params: `name` (required, or postal code; `"<loc>[, <country|admin1>]"`),
`count` (1–100, default 10), `language` (default en), `countryCode` (ISO alpha2,
unknown → 200 + no `results`), `format` (json/protobuf), `apikey` (commercial).

Air Quality params: `latitude`,`longitude` (required); `current`/`hourly` variable
lists; `domains` (auto/cams_europe/cams_global); `timezone` (IANA or auto);
`timeformat` (iso8601/unixtime); `forecast_days` (0–7, default 5); `past_days`
(0–92); `forecast_hours`/`past_hours`; `start_date`/`end_date`;
`start_hour`/`end_hour`; `cell_selection` (land/sea/nearest); `apikey`.

Current variables (all hourly vars also valid as current): pollutants
`pm10, pm2_5, carbon_monoxide, carbon_dioxide, nitrogen_dioxide, sulphur_dioxide,
ozone, ammonia (Europe only), methane, dust, aerosol_optical_depth, uv_index,
uv_index_clear_sky`; pollen (Europe only, 4-day, in season) `alder_pollen,
birch_pollen, grass_pollen, mugwort_pollen, olive_pollen, ragweed_pollen`;
indices European `european_aqi (+_pm2_5/_pm10/_no2/_o3/_so2)` and US
`us_aqi (+_pm2_5/_pm10/_no2/_o3/_so2/_co)`. Short/long name aliases accepted
(e.g. `european_aqi_no2` == `european_aqi_nitrogen_dioxide`). Pollen + ammonia
return `null` (HTTP 200) outside Europe; `european_aqi_*` works globally.
Invalid variable → HTTP 400 `Cannot initialize … from invalid String value`.
Invalid timezone → HTTP 400 `Invalid timezone`.

Free tier: 600 calls/min, 5 000/hour, 10 000/day, 300 000/month; commercial use
requires paid plan + `apikey` + `customer-` host. Attribution to CAMS + Open-Meteo
required (CC BY 4.0).