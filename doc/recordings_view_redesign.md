# Recordings View (`View 2`) Redesign — Architecture, API Contracts & Phased Execution Plan (Rev 1 — Locked)

> **Status:** Locked for Execution (`Phase R1` → `Phase R2`; optional `Phase R3` contingency only if needed)  
> **Scope:** Transform `View 2` (Recordings) from a paged clip table into a **Player-First Continuous Review Surface** with server-canonical local-day indexing, scalable multi-camera timelines (`1–20+` cameras), a **Dual-`<video>` preloaded continuous player**, non-destructive range selection/export/lock/delete workflows, and a Phase R2 background trickplay sprite preview pipeline.  
> **Companion Docs:** [engineering_phases.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/engineering_phases.md) · [architecture_and_coding_standards.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/architecture_and_coding_standards.md) · [recording_modes_and_schedule.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/recording_modes_and_schedule.md) · [camera_hardware_parity.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/camera_hardware_parity.md) · [ui_design_and_layouts.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/ui_design_and_layouts.md)

---

## 1. Confirmed Decisions & Non-Negotiable Guardrails

### 1.1 Confirmed Architecture & Delivery Order
1. **Playback Engine:** **Dual-`<video>` preloaded continuous player** built directly on top of the existing, lease-protected `GET /api/recordings/{clip_id}/stream` (HTTP `206` Range) + `?compat=h264` endpoint. Zero new third-party JS dependencies (`hls.js` is NOT vendored in Phase R1).
2. **Delivery Sequence:**
   - **Phase R1 (Core Redesign & Continuous Player):** Canonical local-day backend (`index`, `coverage`, `days`), Dual-`<video>` continuous player, scalable multi-camera DPR-aware canvas timeline, range tools, secondary `List` tab with bulk ZIP, and full Dark/Light/6-accent theme parity.
   - **Phase R2 (Trickplay Scrub Previews):** Executed immediately after Phase R1 Exit Gate passes — SQLite `v5 → v6` migration, low-priority background `SpriteWorkerQueue` in `nvr-recorder`, `/api/recordings/{clip_id}/sprite.jpg`, retention/reconcile cleanup, and rAF-throttled scrub thumbnail preview card.
   - **Phase R3 (Optional HLS Byte-Range Contingency):** Deferred. Only triggered if real-device `lab` testing of Phase R1 shows perceptible boundary stutter across consecutive MediaMTX `fMP4` clips.

### 1.2 Four Mandatory Phase R1 Guardrails
Every PR/commit in Phase R1 **must** enforce and test all four guardrails:

| # | Guardrail | Concrete Requirement |
| :---: | :--- | :--- |
| **G1** | **Dual-`<video>` Audio, Rate & Preload Hygiene** | Unlock **both** `<video>` elements (`slot A` and `slot B`) on the first user gesture (so browser autoplay policies never mute/block an A↔B swap). Synchronize `muted`, `volume`, `playbackRate`, and `compatH264` on **every** slot swap. Scale the next-clip preload threshold dynamically to `Math.max(8, 3 * playbackRate)` seconds of remaining media (centralized in `NVR_CONSTANTS.RECORDINGS_PLAYER`). |
| **G2** | **Zero HTTP 206 Abort Storms on Scrub** | Commit `<video>` seeks **strictly on `pointerup`** (or discrete click / keyboard commit). During `pointermove` dragging, update only the visual playhead position, cursor timestamp readout, and (in R2) hover sprite preview — **never** assign `video.currentTime` or switch `video.src` on `pointermove`. |
| **G3** | **Forward-Compatible `/api/recordings/index` Schema** | Include `media_offset_sec` (exact offset into the underlying `.mp4` corresponding to `trimmed_start_utc` after overlap normalization) and `tp: null` on every clip in `GET /api/recordings/index`. This guarantees accurate seeking inside overlap-trimmed clips in R1 and lets R2 populate `tp: { url, interval_ms, cols, count, w, h }` with **zero API schema change**. |
| **G4** | **RBAC, Safe Range Delete, ZIP & `LIVE` Wiring** | Enforce **Admin RBAC** (`AdminDep`) + a **clip-count & duration confirmation modal** on range Delete that explicitly skips locked clips (`is_locked == True` / `.locked` sidecar) and displays the exact snapped range, deletable clip count, skipped locked count, and duration. Preserve **Download ZIP** (`/api/recordings/download-zip`) in the secondary `List` tab. Wire the **`LIVE`** button and the hatched in-progress live tail to open **Live View focused on that camera**. |

### 1.3 Root-Cause Bugs Eliminated by This Redesign
1. **UTC-Day Misalignment (`19:00 → 19:00` bug):** Current `dayBoundsUtc()` in [recordings_ctrl.js](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/static/js/recordings_ctrl.js#L67-L79) queries `${dateStr}T00:00:00Z` to `+24h` instead of local midnight-to-midnight in the active display IANA timezone. Replaced by server-canonical `day_bounds(date, tz)` using Python `ZoneInfo` (supporting `23h` spring-forward and `25h` fall-back DST days).
2. **Totals & Coverage Coupling:** Totals (`clip_count`, `total_bytes`, `total_duration_sec`) and timeline coverage must come from dedicated SQL aggregate / coverage queries — never derived from a paged table slice.
3. **Unnormalized Clip Overlaps & Unexplained Holes:** MediaMTX reconnect boundaries can produce 1–5 s overlapping clips and 10–20 s holes. `normalize_clips()` trims overlaps deterministically (while recording `media_offset_sec` for exact seeking), and `find_gaps()` pairs holes with operational `events` using the inverted attribution contract from [recording_modes_and_schedule.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/recording_modes_and_schedule.md#L94-L100).
4. **Separate Investigation (Out of UI Scope, Tracked Alongside):** Frequent 2–3 minute short clips followed by 13–16 s holes on `50ft Road` indicate upstream stream reconnects, and burned-in OSD drift (`UTC` vs `America/Toronto`) indicates `cameras.timezone` / clock sync state. Those are tracked separately via `Telemetry` and `Camera Settings → Sync Device Time`; View 2 surfaces every gap honestly rather than hiding it.

### 1.4 Project-Wide Production & CI Invariants (Zero Regressions)
- **Zero Runtime CDNs:** All JS/CSS/icons self-hosted inside `app/static/`.
- **Zero Unicode Emojis:** No `⚠` (`\u26a0`), `▶`, `❚❚`, `✎`, or emoji glyphs anywhere in HTML/JS/CSS — crisp inline `<svg aria-hidden="true">` icons only.
- **Typography & Viewport Safety:** Zero `text-[10px]` (minimum `11px` / `0.6875rem`), zero `100vh` / `vh` units (use `dvh`), zero `<template>` tags inside `<svg>`.
- **Theme Parity:** Full Dark & Light + all 6 calibrated accents (`blue`, `indigo`, `emerald`, `violet`, `rose`, `amber`) authored in [frontend/input.css](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/frontend/input.css) and compiled into [app/static/css/app.css](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/static/css/app.css) with zero uncompiled Tailwind utility classes.
- **Zero Magic Numbers:** Every backend constant lives in `AppConstants` ([app/config.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/config.py)); every frontend constant lives in `NVR_CONSTANTS` ([app/static/js/constants.js](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/static/js/constants.js)).
- **Quality Bar:** `ruff check .` clean, `mypy --strict app tests` clean, `pytest` `>= 95%` (target `99.9%+`) branch coverage, all UI contract suites green.

---

## 2. Phase R1 — Canonical Backend Domain, Repository & API Contracts

### 2.1 File Segregation (Single Responsibility)

| File | Layer | Single Responsibility |
| :--- | :--- | :--- |
| `app/domain/recording_index.py` *(new)* | Domain Core (100% Pure, Zero I/O) | `day_bounds()`, `normalize_clips()`, `find_gaps()`, `merge_coverage_spans()`, `select_snapped_range()`, immutable value objects (`NormalizedClip`, `TimelineGap`, `CoverageSpan`, `DayTotals`, `TrickplayMeta`). |
| `app/db/recording_repo.py` *(extend)* | Persistence | Add `summarize_in_range()`, `list_in_range_for_cameras()` (single batch SQL query for 1–20+ cameras), `list_days_with_footage()`, and `list_events_in_range()` (in `app/db/event_repo.py`). |
| `app/services/vod_service.py` *(extend)* | Application Service | Orchestrate `get_day_index()`, `get_multi_camera_coverage()`, `get_footage_days()`, `bulk_set_lock()`, and `delete_range()` (Admin RBAC, skips locked & actively leased clips, emits audit entries). |
| `app/schemas/system.py` *(or `app/schemas/recordings.py`)* | Interface / Frozen DTOs | Frozen Pydantic v2 (`ConfigDict(frozen=True, extra="forbid")`) DTOs for `/index`, `/coverage`, `/days`, `/range/lock`, `/range/delete`. |
| `app/web/routers/recordings.py` *(extend)* | HTTP Router | Register new routes **above** `/{clip_id}/...` dynamic routes while keeping all existing endpoints (`GET /api/recordings`, `/stream`, `/export-range`, `/download-zip`, `/{id}/lock`, `DELETE /{id}`) 100% backward compatible. |
| `app/config.py` *(extend)* | Configuration | Add `TIMELINE_MIN_GAP_SEC = 5.0`, `TIMELINE_COVERAGE_MERGE_TOLERANCE_SEC = 2.0`, `TIMELINE_MAX_CAMERA_IDS = 64`, `RECORDING_RANGE_MAX_BULK_CLIPS = 500`, and Phase R2 sprite constants. |

### 2.2 Pure Domain Module (`app/domain/recording_index.py`)

```python
@dataclass(frozen=True, slots=True)
class TrickplayMeta:
    """Phase R2 sprite sheet descriptor; None in Phase R1 (zero schema change on R2)."""
    url: str
    interval_ms: int
    cols: int
    count: int
    w: int
    h: int


@dataclass(frozen=True, slots=True)
class NormalizedClip:
    """Non-overlapping playback slice derived from a physical RecordingClip."""
    clip: RecordingClip
    trimmed_start_utc: str      # >= clip.start_utc (clamped after prior clip end)
    trimmed_end_utc: str        # <= clip.end_utc
    trimmed_duration_sec: float # > 0.0
    media_offset_sec: float     # >= 0.0 offset into underlying MP4 for trimmed_start_utc
    tp: TrickplayMeta | None = None


@dataclass(frozen=True, slots=True)
class TimelineGap:
    """Attributed gap on the timeline (never extends past now_utc)."""
    start_utc: str
    end_utc: str
    duration_sec: float
    category: Literal["expected", "fault"]
    reason: str   # e.g. "schedule_window_end" | "camera_disabled" | "paused_for_app" |
                  #      "mode_live_only" | "camera_reboot" | "schedule_missed_busy" |
                  #      "schedule_missed_offline" | "usb_offline" | "unknown_offline"
    label: str    # human-readable concise UI label (no emoji)


@dataclass(frozen=True, slots=True)
class CoverageSpan:
    """Merged visual coverage block for lightweight multi-camera lane rendering."""
    start_utc: str
    end_utc: str
    kind: Literal["footage", "locked", "fault"]
```

#### Exact Pure Algorithm Rules
1. **`day_bounds(local_date: date, tz_name: str) -> tuple[datetime, datetime]`:**
   - Resolves `tz = ZoneInfo(tz_name)` (raises `ValidationError` on invalid IANA timezone; never silently falls back to UTC).
   - Computes local midnight `start_local = datetime(d.year, d.month, d.day, 0, 0, 0, tzinfo=tz)` and `next_local = datetime(next_d.year, next_d.month, next_d.day, 0, 0, 0, tzinfo=tz)`.
   - Handles **nonexistent local midnight** (e.g., `America/Havana` spring-forward at `00:00 → 01:00`): checks round-trip `start_local.astimezone(UTC).astimezone(tz)` and advances cleanly to the first valid instant of that calendar date.
   - Returns `(start_utc, end_utc)` in UTC — yields exact `23h`, `24h`, or `25h` span on DST transition days.
2. **`normalize_clips(clips: Sequence[RecordingClip]) -> tuple[NormalizedClip, ...]`:**
   - Filters out clips with `duration_sec <= 0` or `end_utc <= start_utc`.
   - Sorts deterministically by `(start_utc, end_utc, id)`.
   - Maintains running `watermark_utc`:
     - If `clip.start_utc < watermark_utc`: trims `trimmed_start_utc = watermark_utc`, computes `media_offset_sec = (watermark_utc - clip.start_utc).total_seconds()`.
     - If `trimmed_start_utc >= clip.end_utc`: clip is completely covered by a prior segment → dropped cleanly.
     - Otherwise emits `NormalizedClip` and advances `watermark_utc = clip.end_utc`.
   - **Property (Hypothesis-verified):** Output is strictly monotonic, non-overlapping (`prev.trimmed_end_utc <= next.trimmed_start_utc`), `media_offset_sec >= 0.0`, `trimmed_duration_sec > 0.0`, and **idempotent**.
3. **`find_gaps(clips, day_start_utc, day_end_utc, now_utc, events, min_gap_sec) -> tuple[TimelineGap, ...]`:**
   - Clamps upper search bound to `effective_end = min(day_end_utc, now_utc)` so future hours of `"Today"` are **never** classified as gaps.
   - Computes uncovered spans `[gap_start, gap_end]` with duration `>= min_gap_sec` (`AppConstants.TIMELINE_MIN_GAP_SEC = 5.0`).
   - Looks up the most recent relevant event at or before `gap_start` (within lookback window) and any fault events overlapping `[gap_start, gap_end]`:
     - **Expected (`category="expected"`):** `schedule_window_end`, `mode_live_only`, `camera_disabled`, `paused_for_app`, `camera_reboot`.
     - **Fault (`category="fault"`):** `schedule_missed_busy`, `schedule_missed_offline`, `usb_offline`, or **unmarked gap** → `reason="unknown_offline"`, `label="Offline / unexpected gap"` (matching the inverted attribution contract in `recording_modes_and_schedule.md`).
4. **`merge_coverage_spans(clips, gaps, tolerance_sec)`:**
   - Merges adjacent `NormalizedClip` intervals separated by `<= tolerance_sec` (`2.0 s`) into lightweight `CoverageSpan` segments (`locked` spans preserved distinctly so locked clips stay visible on multi-camera overview lanes), plus fault gap spans (`kind="fault"`).

### 2.3 New & Extended SQLite Queries

1. **`SqliteRecordingRepository.summarize_in_range(camera_id, start_utc, end_utc, locked_only=False)`:**
   - Single SQL aggregate returning `(clip_count, total_bytes, total_duration_sec)` independent of pagination.
2. **`SqliteRecordingRepository.list_in_range_for_cameras(camera_ids, start_utc, end_utc)`:**
   - Single parameterized `WHERE camera_id IN (?, ?, ...) AND end_utc >= ? AND start_utc <= ? ORDER BY camera_id ASC, start_utc ASC` query — eliminates `N+1` query storms when rendering 10–20+ camera lanes.
3. **`SqliteRecordingRepository.list_days_with_footage(camera_ids, start_utc, end_utc)`:**
   - Lightweight projection selecting only `start_utc, end_utc` (no full row hydration) across the month padded by `±14h`, bucketed into local `YYYY-MM-DD` dates in `tz` by `VodService.get_footage_days()`.
4. **`SqliteEventRepository.list_events_in_range(camera_id, start_utc, end_utc, lookback_start_utc)`:**
   - Uses existing index `idx_events_cam_ts (camera_id, ts_utc)` to fetch events for gap attribution without full-table scans.

### 2.4 REST API Contracts (`app/web/routers/recordings.py`)

> **Route Ordering Rule:** Static paths (`/index`, `/coverage`, `/days`, `/range/lock`, `/range/delete`, `/download-zip`, `/export-range`) MUST be registered before `/{clip_id}/...` so FastAPI never matches them as `clip_id`.

| Method & Path | Auth | Request Parameters / Body | Response Payload |
| :--- | :--- | :--- | :--- |
| `GET /api/recordings/index` | `PrincipalDep` | `camera_id`, `date` (`YYYY-MM-DD`), `tz` (IANA), `locked_only: bool = false`, `page: int \| None`, `page_size: int \| None` | `{ camera_id, date, tz, day_start_utc, day_end_utc, now_utc, totals: { clip_count, total_bytes, total_duration_sec }, clips: [NormalizedClipResponse], gaps: [TimelineGapResponse] }` — every clip includes **`media_offset_sec`** and **`tp: null`** (R2 populates `TrickplayMetaResponse`). |
| `GET /api/recordings/coverage` | `PrincipalDep` | `camera_ids` (comma-separated, max `64`), `date` (`YYYY-MM-DD`), `tz` (IANA) | `{ date, tz, day_start_utc, day_end_utc, now_utc, cameras: { "<cam_id>": { spans: [CoverageSpanResponse], recorded_sec, fault_count, clip_count, is_recording_now } } }` — **1 SQL query** for all cameras. |
| `GET /api/recordings/days` | `PrincipalDep` | `camera_ids` (optional comma-separated; empty = all cameras), `month` (`YYYY-MM`), `tz` (IANA) | `{ month, tz, days_with_footage: ["2026-12-01", "2026-12-07"] }` — drives calendar picker footage dots. |
| `POST /api/recordings/range/lock` | **`AdminDep`** | `{ camera_id, start_utc, end_utc, locked: bool }` | `{ matched_count, updated_count, skipped_count, clip_ids }` — locks/unlocks all clips intersecting snapped range; syncs `.locked` sidecar + SQLite + `audit_log`. |
| `POST /api/recordings/range/delete` | **`AdminDep`** | `{ camera_id, start_utc, end_utc, dry_run: bool = false }` | `{ matched_count, deletable_count, deleted_count, skipped_locked_count, skipped_leased_count, total_duration_sec, total_bytes, snapped_start_utc, snapped_end_utc }` — `dry_run=true` powers the confirmation modal accurately; `dry_run=false` deletes **only unlocked, unleased clips**, **never deletes locked clips**, writes `audit_log`. |
| `GET /api/recordings` | `PrincipalDep` | *(existing — unchanged)* | Backward-compatible `list[RecordingResponse]`. |
| `GET /api/recordings/{clip_id}/stream` | `PrincipalDep` | `?compat=h264` *(existing — unchanged)* | HTTP `206` Range streaming MP4 (used by Dual-`<video>` engine). |
| `GET /api/recordings/export-range` | `PrincipalDep` | `camera_id, start_utc, end_utc` *(existing)* | FFmpeg `-c copy` concatenated MP4 download. |
| `GET /api/recordings/download-zip` | `PrincipalDep` | `ids` *(existing — preserved for List tab)* | Streaming uncompressed ZIP download. |
| `POST /api/recordings/{clip_id}/lock` | **`AdminDep`** | `{ locked }` *(existing)* | Single-clip lock toggle. |
| `DELETE /api/recordings/{clip_id}` | **`AdminDep`** | *(existing)* | Single-clip unlocked delete. |

---

## 3. Phase R1 — Dual-`<video>` Preloaded Continuous Player (`recordings_player.js`)

### 3.1 Frontend Module Segregation (Zero Monolith)

| File | Single Responsibility |
| :--- | :--- |
| `app/static/js/constants.js` *(extend)* | `NVR_CONSTANTS.RECORDINGS_PLAYER` (preload base/multiplier, playback rates, seek steps, stall timeout) & `NVR_CONSTANTS.TIMELINE` (lane heights, max default lanes, compact breakpoint, zoom presets, range default half-span). |
| `app/static/js/recordings_ctrl.js` *(refactor)* | Pure time/clip/gap/range math: clip lookup by wall-clock epoch, wall-clock ↔ `(clip, mediaTime)` mapping using **`media_offset_sec`**, snapped range bounds, gap jump resolution, duration/size formatting, and backward-compatible timezone formatting helpers. Zero DOM access. |
| `app/static/js/recordings_player.js` *(new)* | **Dual-`<video>` Continuous Player Engine:** manages `slot A` and `slot B` DOM elements, gesture unlock, audio/rate/compat synchronization, dynamic preload scheduling, gap-skip transitions, HEVC→H.264 auto-fallback, frame-accurate canvas snapshot, and strict teardown on route leave / `signOut()`. |
| `app/static/js/recordings_timeline.js` *(new)* | **Multi-Camera Canvas Timeline & Range Controller:** DPR-aware `<canvas>` lane painter, sticky active lane, dimmed inactive lanes, zoom/pan viewport, `pointermove`-only hover cursor & playhead preview, **`pointerup`-only seek commit (G2)**, draggable `[ ‹ \| › ]` range handles, and keyboard/ARIA slider interactions. |
| `app/static/js/app.js` *(refactor View 2 glue)* | Thin Alpine state bridge wiring `/api/recordings/index`, `/coverage`, `/days`, calendar popover, searchable camera selector, `Lanes (X/N)` popover, `Player \| List` switcher, range confirm modal, `Download ZIP`, and `LIVE` navigation. |

### 3.2 Dual-`<video>` Engine State Machine & Guardrails

```text
┌─────────────────────────────────────────────────────────────────────────┐
│                    Dual-<video> Player Stage (16:9)                     │
│  ┌──────────────────────────────┐  ┌──────────────────────────────┐     │
│  │ Slot A (Active, opacity: 1)  │  │ Slot B (Preload, opacity: 0) │     │
│  │ src: /recordings/c1/stream   │  │ src: /recordings/c2/stream   │     │
│  │ preload="auto" playsinline   │  │ preload="auto" playsinline   │     │
│  └──────────────┬───────────────┘  └──────────────┬───────────────┘     │
│                 └─────── atomic swap on ended ────┘                     │
└─────────────────────────────────────────────────────────────────────────┘
```

1. **First-Gesture Dual Unlock (Guardrail G1):**
   - Maintain `unlocked: boolean` per player instance.
   - On the first user interaction (`pointerdown` / `click` / `keydown` on Play, timeline seek, or Watch button), prime **both** `slotA` and `slotB`: if the inactive slot has not yet been gesture-unlocked, call `muted = true; play().then(() => pause()).catch(() => {})` synchronously inside the user gesture turn, then mark `unlocked = true`. This prevents Safari/Chrome mobile and desktop autoplay policies from blocking audio or playback when `slotB` becomes active 3 minutes later.
2. **Atomic State Sync on Every Swap (Guardrail G1):**
   - Single source of truth state object: `{ playing, muted, volume, playbackRate, compatH264, skipGaps }`.
   - Before making the preloaded slot visible (`opacity-100 z-10` vs `opacity-0 z-0 pointer-events-none`), atomically copy:
     - `nextEl.muted = state.muted`
     - `nextEl.volume = state.volume`
     - `nextEl.playbackRate = state.playbackRate`
     - `nextEl.currentTime = nextClip.media_offset_sec` (if `> 0`)
   - Call `nextEl.play()`, pause & clear the retired slot's `src` + `load()` after swap completes to keep memory & HTTP connections bounded.
3. **Rate-Scaled Preload Threshold (Guardrail G1):**
   - On `timeupdate` of the active slot, compute remaining trimmed media seconds: `remainingSec = trimmedEndMediaSec - activeEl.currentTime`.
   - Compute threshold:
     ```js
     const preloadLeadSec = Math.max(
       PLAYER_C.PRELOAD_MIN_SEC,                       // 8
       PLAYER_C.PRELOAD_RATE_MULTIPLIER * playbackRate // 3 * playbackRate
     );
     ```
     (`8s` at `0.5×`/`1×`/`2×`, `12s` at `4×`).
   - When `remainingSec <= preloadLeadSec` and `nextClip` exists and is not yet preloaded in the standby slot, assign `standbyEl.src = buildStreamUrl(nextClip.id, compatH264)` and `standbyEl.load()`.
   - When `nextClip.media_offset_sec > 0`, seek `standbyEl.currentTime = nextClip.media_offset_sec` once `loadedmetadata` fires so overlapped head frames are skipped cleanly.
4. **Seek Commit Strictly on `pointerup` (Guardrail G2):**
   - `previewTimestamp(epochMs)`: updates visual playhead position, time overlay readout, and (Phase R2) hover thumbnail card — **zero `<video>` calls, zero network fetches**.
   - `commitSeek(epochMs)`: invoked **only** on `pointerup`, discrete lane click, keyboard seek, or `List → Watch`:
     - Maps `epochMs` → target `NormalizedClip` + exact `targetMediaTime = clip.media_offset_sec + (epochMs - trimmedStartMs) / 1000`.
     - If `targetClip.id === activeClip.id`, performs an in-place `activeEl.currentTime = targetMediaTime` (no `src` reload).
     - If `targetClip.id === preloadedClip.id`, promotes the preloaded slot immediately and seeks to `targetMediaTime`.
     - Otherwise loads `targetClip` into the active slot, invalidates any stale standby preload, and resumes playing if `state.playing` was true.
5. **Gap-Skip Behavior & Honest Gap Notice:**
   - When reaching the end of a clip followed by a `TimelineGap`:
     - If `skipGaps === true`: automatically advances to the next clip after the gap. If the skipped gap has `category === "fault"`, displays a crisp, auto-dismissing (`4.5s`) on-player notice pill with an inline SVG warning icon (zero emoji): `"Skipped 16s offline gap"`. Intentional `expected` gaps (e.g., `schedule_window_end`) advance silently without alarm fatigue.
     - If `skipGaps === false`: pauses at the gap boundary with a clear inline overlay card naming the gap reason + duration and a 1-click **`Jump to Next Footage`** button.
6. **HEVC → H.264 Auto-Fallback & Snapshot:**
   - If the browser fires `MEDIA_ERR_SRC_NOT_SUPPORTED` / `MEDIA_ERR_DECODE` (or `videoWidth === 0` after `loadeddata`) on native H.265 while `compatH264 === false`, automatically retry the active clip with `?compat=h264`, persist preference via `NVR_CONSTANTS.STORAGE_KEYS.COMPAT_H264_PREF`, and surface the subtle **`H.264 Compat`** toggle in transport controls.
   - **Snapshot button (`S`):** Calls shared `NVR_PLAYER.captureVideoFrameDataUrl(activeVideoEl, NVR_CONSTANTS.SNAPSHOT_JPEG_QUALITY)` to download a crisp JPEG directly from the decoded playback frame — zero camera wake, zero 4G traffic.
7. **Memory & Session Hygiene (`signOut()` & Route Leave):**
   - Leaving `View 2` or calling `signOut()` calls `recordingsPlayer.destroy()`, which pauses both `<video>` elements, removes `src` attributes, calls `load()` on both, aborts in-flight fetch `AbortController`s, and clears clip/coverage arrays.

---

## 4. Phase R1 — Scalable Multi-Camera Timeline & Player-First UI Spec

### 4.1 Layout Architecture (Deference to Video)

```text
┌─ Rail ─┬────────────────────────────────────────────────────────────────────────────┐
│  56px  │ Recordings  [Dec 7 ▾][<][>][Today]  [50ft Road ▾]  [Lanes (2/2) ▾]         │
│        │                                      [All|Locked|Issues]  [Player | List]  │
├────────┼────────────────────────────────────────────────────────────────────────────┤
│        │  ┌──────────────────────────────────────────────────────────────────────┐  │
│        │  │                     PLAYER STAGE (16:9, fluid)                       │  │
│        │  │  Top-left pill: Dec 7, 12:41:07 AM · 50ft Road (America/Toronto)     │  │
│        │  │  Top-right (optional): Skipped 16s offline gap (auto-dismiss)        │  │
│        │  └──────────────────────────────────────────────────────────────────────┘  │
│        │  [Play/Pause] [-10s][+10s] [0.5x|1x|2x|4x] [Vol] [Skip Gaps]               │
│        │           [Select Range] [Snapshot] [Compat] [Fullscreen]  [● LIVE]        │
│        ├────────────────────────────────────────────────────────────────────────────┤
│        │  [24h | 6h | 1h | 15m]  [-][+]  Dec 7 · 14h 22m recorded · 1.84 GB  [?]    │
│        │  ┌──────────────┬───────────────────────────────────────────────────────┐  │
│        │  │ 50ft Road  ★ │ ██████████░████████████████████████████▓▓▓ [NOW]      │  │ ← Sticky pinned active lane
│        │  ├──────────────┼───────────────────────────────────────────────────────┤  │
│        │  │ 30ft Road1   │ ░░░░░░░░██████████████░░░░█████████████▓▓▓            │  │ ← Dimmed inactive lane (0.58)
│        │  └──────────────┴───────────────────────────────────────────────────────┘  │
│        │  (+N cameras hidden · Show all)   ← Shown only when lanes are filtered     │
│        │  [ Range bar (when active): 12:35:00 – 12:45:00 (2 clips · 10m · 14 MB)    │
│        │    [Export MP4] [Lock] [Delete*] [Cancel] ]                                │
└────────┴────────────────────────────────────────────────────────────────────────────┘
```

### 4.2 Top Bar Controls (Direct, Uncluttered, Responsive)
1. **Date Picker (`[Dec 7 ▾]` + `[<]` `[>]` + `[Today]`):**
   - Custom compact calendar popover rendered in the active IANA timezone (zero native browser date-input inconsistency) with subtle accent dots on days returned by `GET /api/recordings/days`.
   - `[Today]` button disabled/muted when already viewing today in the display timezone.
2. **Searchable Active Camera Selector (`[50ft Road ▾]`):**
   - Single-click dropdown listing all cameras with live status dot, today's recorded duration badge (from `/coverage`), and inline search filter (auto-shown when camera count `> 6`).
   - Switching cameras preserves the current playhead wall-clock timestamp (`epochMs`) if that camera has footage nearby; otherwise snaps to the nearest clip on the selected date.
3. **Lane Visibility Selector (`[Lanes (X/N) ▾]`):**
   - Presets: **`Active only`**, **`Default (Max 4)`**, **`With footage today`**, **`Show all (compact)`**.
   - Below presets: scrollable checkbox list of all cameras (persisted in `localStorage` under `NVR_CONSTANTS.STORAGE_KEYS.RECORDINGS_LANES_PREF`).
4. **Filter Segmented Control (`All | Locked | Issues`):**
   - `All`: normal continuous view.
   - `Locked`: highlights/filters locked segments and next/prev jump steps through locked clips.
   - `Issues`: highlights `fault` gaps and enables `E` / `Shift+E` jump-to-next/previous issue.
5. **View Switcher (`Player | List`):**
   - Default: **`Player`**.
   - Secondary: **`List`** (preserves clip-level inspection, SQL aggregate day summary, single-clip `Watch`/`Lock`/`Delete`, and multi-select bulk **`Download ZIP`**).

### 4.3 Multi-Camera Scalability Rules (`1` to `20+` Cameras)
- **Adaptive Defaults:**
  - `1–4` cameras: show all lanes at comfortable `44px` height.
  - `5+` cameras: default to **`Active + 3 others`** (max 4 visible lanes inside a bounded `max-height` scrollable timeline container so the 16:9 player never gets pushed off-screen).
  - Auto-compact lane height drops to `28px` when `> 4` lanes are explicitly enabled (`Show all (compact)`).
- **Sticky Active Lane & Visual Hierarchy:**
  - The active camera lane is pinned to the top of the lane stack (`position: sticky; top: 0; z-index: 20`) with a `3px` left accent bar (`rgb(var(--rgb-accent))`), subtle tinted surface, and `100%` contrast.
  - Inactive lanes render at `opacity: 0.58` (hover lifts to `0.85`). Clicking any inactive lane switches the active camera **and** commits a seek to the clicked wall-clock timestamp in one gesture.
- **Hidden Cameras Summary Strip:**
  - Whenever `hiddenCount > 0`, render a single compact footer line below the lanes: `"+12 cameras hidden (8 with footage today) · Manage lanes"`.
- **Mobile (`< 640px`):**
  - Automatically defaults to **`Active only`** (single full-width lane; zero `140px` left label gutter wasted).
  - Tapping the playhead timestamp pill opens a lightweight inline **Jump to time (`HH:MM`)** popover for fat-finger precision on touchscreens.
  - All interactive controls maintain `>= 44px` touch target (`NVR_CONSTANTS.MIN_TOUCH_TARGET_PX`).

### 4.4 Canvas Timeline Semantics, Legend & Visual Encoding (Never Color Alone)
- **DPR-Aware `<canvas>` Rendering:** Each lane draws onto a `devicePixelRatio`-scaled canvas inside a ResizeObserver-driven fluid container (zero hardcoded pixel `width`s).
- **Visual Encoding (Color + Pattern/Glyph for Color-Blind Accessibility):**
  - **Continuous Footage:** Solid accent fill (`rgb(var(--rgb-accent))` on active lane, muted neutral-accent on inactive lanes).
  - **Locked Footage:** Solid emerald/amber accent + crisp top lock bar (`2px` high-contrast stripe) + inline lock indicator on hover.
  - **Expected Non-Recording Gap (`schedule_window_end`, `camera_disabled`, `paused_for_app`, `mode_live_only`, `camera_reboot`):** Clean recessed neutral track (`bg-surface-2`); hover tooltip states exact reason & duration.
  - **Unexpected / Fault Gap (`schedule_missed_busy`, `schedule_missed_offline`, `usb_offline`, `unknown_offline`):** Diagonal warning hatch + bottom amber/rose caution underline (`2px`) so faults stand out immediately even without color vision.
  - **In-Progress Live Segment (Active Recording Tail):** Animated diagonal hatched bar extending from last closed clip to the crisp **`NOW`** vertical line. Clicking the live tail or the **`LIVE`** transport button navigates directly to **Live View focused on that camera (Guardrail G4)**.
  - **Future Hours (`> now_utc` on Today):** Subtle dimmed/empty track beyond the `NOW` line; seeking past `NOW` snaps to latest clip or offers `LIVE`.
- **On-Demand Legend Popover (`[?]` icon button):** Replaces the always-on 5-swatch legend clutter. Opens a crisp popover showing each track pattern + label on demand.

### 4.5 Discoverable Range Selection & Safe Bulk Actions (Guardrail G4)
- **Entry Points:**
  1. Visible **`Select Range`** toggle button in the transport bar (drops draggable `[ ‹ | › ]` bracket handles spanning `±5 min` around the current playhead, snapped cleanly to whole clip boundaries).
  2. Power-user shortcuts: `Shift+Drag` directly on the active lane, or `[` (mark In) and `]` (mark Out) keys.
- **Sticky Range Action Bar (appears only when a range is active):**
  - Displays exact snapped local start → end, clip count, total duration, and combined file size (e.g., `12:35:00 – 12:45:00 · 2 clips · 10m 00s · 14.2 MB`).
  - **Actions:**
    - **`Export MP4`** (All roles): triggers `GET /api/recordings/export-range?camera_id=...&start_utc=...&end_utc=...` with progress spinner state.
    - **`Lock` / `Unlock`** (**Admin only**, hidden for Viewers): calls `POST /api/recordings/range/lock`.
    - **`Delete`** (**Admin only**, hidden for Viewers):
      1. First calls `POST /api/recordings/range/delete` with `dry_run: true` to obtain exact server-verified `deletable_count`, `skipped_locked_count`, `skipped_leased_count`, `total_duration_sec`, `total_bytes`, and snapped range.
      2. Opens a **destructive confirmation modal** displaying:
         - Camera name + exact snapped time range
         - Number of unlocked clips to be permanently deleted + total duration & size
         - Explicit notice when `skipped_locked_count > 0` (e.g., *"3 locked clips in this range will be kept and skipped."*), or disables Confirm if `deletable_count === 0`.
      3. On confirm, calls `POST /api/recordings/range/delete` (`dry_run: false`), refreshes `/index` and `/coverage`, and shows a clear status toast.
    - **`Cancel` (`Esc`)**: clears handles immediately.

### 4.6 Secondary `List` Tab (Preserving Bulk Download ZIP — Guardrail G4)
- Displays the SQL aggregate header (`42 clips · 3h 28m · 412 MB` — never truncated to page size).
- Server-paged table (`50` per page default, `Previous / Next` pagination) with clean columns: Checkbox, `Local Time`, `Duration`, `Size`, `Profile / Codec`, `Lock`, and concise actions (`Watch`, Admin `Lock/Unlock`, Admin confirmed `Delete`). No dead `Status` column.
- **Bulk Selection Bar** (when `>= 1` row checked):
  - **`Download ZIP`** (All roles): triggers existing `GET /api/recordings/download-zip?ids=...` streaming ZIP endpoint.
  - **`Lock Selected`** / **`Unlock Selected`** (Admin only).
  - **`Delete Selected`** (Admin only, routes through the same clip-count/duration confirmation modal skipping locked clips).
- Clicking **`Watch`** on any row switches back to the `Player` tab and commits playback at that exact clip's `trimmed_start_utc`.

### 4.7 Keyboard Shortcuts & Accessibility
- Timeline track carries `role="slider"`, `tabindex="0"`, `aria-label`, `aria-valuemin`, `aria-valuemax`, `aria-valuenow`, and `aria-valuetext` (formatted local timestamp).
- Live status announcements (`"Skipped 16s offline gap"`, `"Switched to H.264 compatibility mode"`, `"Range selected: 12:35 to 12:45"`) use an `aria-live="polite"` region.
- Keyboard map (active when focus is not inside an `<input>`/`<textarea>`/`<select>`):
  - `Space` / `K`: Play / Pause
  - `←` / `→`: Seek `-5s` / `+5s` (`Shift+←` / `Shift+→`: `-30s` / `+30s`)
  - `,` / `.`: Step `-1` / `+1` frame (`~1/15s` when paused)
  - `E` / `Shift+E`: Jump to Next / Previous fault gap (or locked clip when `Locked` filter active)
  - `[` / `]`: Set Range In / Out handle at playhead
  - `+` / `-`: Zoom timeline in / out (`24h ↔ 6h ↔ 1h ↔ 15m`)
  - `S`: Capture frame snapshot
  - `M`: Mute / Unmute
  - `Esc`: Clear active range selection or close open popover

---

## 5. Phase R2 — Trickplay Scrub Previews (Background Sprite Pipeline)

> Executed immediately after Phase R1 Exit Gate passes. Because Phase R1 already includes `tp: null` in `/api/recordings/index` (**Guardrail G3**), Phase R2 requires **zero breaking API changes**.

### 5.1 Database Migration (`v5 → v6` in `app/db/database.py`)
- Bump `AppConstants.DB_LATEST_SCHEMA_VERSION` to `6`.
- Add `_V6_MIGRATION_SQL`:
  ```sql
  ALTER TABLE recordings ADD COLUMN sprite_rel_path TEXT;
  ALTER TABLE recordings ADD COLUMN sprite_meta_json TEXT;
  ```
- Pre-migration WAL backup guard runs automatically via `SqliteDatabase.initialize()`.
- Update `RecordingClip` (`app/domain/models.py`) and `SqliteRecordingRepository` (`upsert_clip`, `_row_to_clip`, `set_sprite_metadata`, `list_missing_sprites`) cleanly.

### 5.2 Non-Blocking Background `SpriteWorkerQueue` (`app/services/sprite_worker.py`)
- Runs inside `nvr-recorder` (never blocks `nvr-web` HTTP workers or live ingest).
- Triggered on segment completion (`segment_hook` / `RecordingIndexer.index_file()`) and via a low-priority startup backfill pass for recent clips missing `sprite_rel_path`.
- **Resource & Stability Caps (Zero CPU/IO Starvation):**
  - Bounded `asyncio.Queue(maxsize=AppConstants.SPRITE_QUEUE_MAX)` + `concurrency = 1` (`AppConstants.SPRITE_CONCURRENCY = 1`).
  - Runs FFmpeg at low OS priority (`nice -n 15`) with bounded timeout (`AppConstants.SPRITE_FFMPEG_TIMEOUT_SEC = 20.0`).
  - **Keyframe-only fast extraction** (minimal CPU, handles HEVC & H.264 natively):
    ```text
    ffmpeg -nostdin -loglevel error -skip_frame nokey -i <clip.mp4> \
      -vf "fps=1/15,scale=160:-2,tile=6x<rows>" \
      -frames:v 1 -an -q:v 6 -y <clip.mp4>.sprite.jpg.tmp
    ```
  - Atomic rename `<clip>.sprite.jpg.tmp` → `<clip>.sprite.jpg`, then records `sprite_rel_path` (relative to `recordings_root`) and `sprite_meta_json` (`{"interval_ms":15000,"cols":6,"count":N,"w":160,"h":90}`) in SQLite.
  - On FFmpeg failure/timeout or short clip (`< 2s`): logs warning, cleans `.tmp`, leaves `sprite_rel_path = NULL` (never blocks indexing or crashes recorder).

### 5.3 Storage Lifecycle & Cleanup Parity
- **Helper (`sprite_path_for_clip(clip_path)` in `app/services/recording_indexer.py`):** canonical `<clip_path>.sprite.jpg` alongside `.mp4` and `.locked`.
- **`RetentionReaper` (`app/services/retention_reaper.py`):** unlinks `.sprite.jpg` whenever deleting expired/quota-evicted clips and includes `.sprite.jpg` sizes in storage cap accounting.
- **`VodService.delete_clip()` & `delete_range()`:** unlinks `.sprite.jpg` alongside `.mp4` and `.locked`.
- **`RecordingIndexer.reconcile()`:** deletes orphaned `.sprite.jpg` files whose parent `.mp4` no longer exists on disk.

### 5.4 Sprite HTTP Endpoint & Frontend Scrub Tooltip
- **Endpoint:** `GET /api/recordings/{clip_id}/sprite.jpg` (`PrincipalDep`):
  - Enforces strict path containment under `recordings_root` (zero path traversal).
  - Returns `404` cleanly if clip or sprite does not exist.
  - Sets `Content-Type: image/jpeg` and `Cache-Control: private, max-age=86400`.
- **`/api/recordings/index` Hydration:**
  - When `clip.sprite_rel_path` and `clip.sprite_meta_json` are present, populates:
    ```json
    "tp": {
      "url": "/api/recordings/<clip_id>/sprite.jpg",
      "interval_ms": 15000,
      "cols": 6,
      "count": 12,
      "w": 160,
      "h": 90
    }
    ```
  - When unavailable (backfill pending or old clip), stays `"tp": null` and the UI falls back gracefully to a crisp time-only pill.
- **Frontend Scrub Preview Card (`recordings_timeline.js`):**
  - Updates inside `requestAnimationFrame` on `pointermove` (zero `pointermove` `<video>` seeks — strictly preserves **Guardrail G2**).
  - Computes tile index `idx = Math.min(tp.count - 1, Math.floor((mediaTimeSec * 1000) / tp.interval_ms))`, `col = idx % tp.cols`, `row = Math.floor(idx / tp.cols)`, and sets `background-position: -${col * tp.w}px -${row * tp.h}px`.
  - Preloads each hovered clip's sprite URL once into a small bounded LRU `Map` (`MAX_SPRITE_CACHE = 24`) to prevent repeated fetches while scrubbing across one clip.
  - Horizontally clamped within timeline bounds so it never clips off the viewport edge; displays the gap reason badge instead of a frame when hovering over a gap.

---

## 6. Phase R3 — Optional HLS Byte-Range Spike (Deferred Contingency Gate)

**Trigger Condition:** Only initiate Phase R3 if live verification of Phase R1 on `lab` (`50ft Road` & `30ft Road1`) demonstrates unacceptable visual/audio hitching (`> 150 ms` blank frame or audio pop) at clip boundaries across Safari and Chrome despite Dual-`<video>` preloading.

If triggered, Phase R3 runs a strict spike before any production refactor:
1. Inspect 12 real consecutive MediaMTX `fMP4` clips from `lab` using `ffprobe` / MP4 box inspection to verify `ftyp+moov` init byte ranges and `tfdt` monotonicity (`#EXT-X-DISCONTINUITY` requirement at every MediaMTX segment boundary).
2. Vendor a pinned local copy of `hls.js` inside `app/static/vendor/` (strictly zero runtime CDN).
3. Verify native Safari HLS vs Chrome/Firefox MSE HEVC/H.264 playback and `?compat=h264` playlist fallback.
4. Keep Dual-`<video>` as fallback if MediaMTX `fMP4` boxes require remuxing.

---

## 7. Exhaustive Checkable Execution Plan & Exit Gates

### Phase R1.1 — Canonical Backend Domain & Constants
- [x] Add centralized timeline, player, and bulk-range constants to `AppConstants` in [app/config.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/config.py) (zero magic numbers).
- [x] Create pure domain module `app/domain/recording_index.py` with `TrickplayMeta`, `NormalizedClip`, `TimelineGap`, `CoverageSpan`, `DayTotals`, `day_bounds()`, `normalize_clips()`, `find_gaps()`, `merge_coverage_spans()`, and `extract_local_footage_days()`.
- [x] Write unit + Hypothesis property-based tests (`tests/unit/test_recording_index.py`) covering:
  - [x] `day_bounds` on normal 24h day, spring-forward 23h DST (`America/Toronto`), fall-back 25h DST, nonexistent midnight (`America/Havana`), and invalid IANA timezone (`ValidationError`).
  - [x] `normalize_clips` idempotency, strict monotonicity, zero/negative duration filtering, full-shadow drop, and exact `media_offset_sec` calculation on overlapping clips (**Guardrail G3**).
  - [x] `find_gaps` clamping to `min(day_end, now_utc)` (zero future gaps), expected-gap attribution (`schedule_window_end`, `camera_disabled`, `paused_for_app`, `mode_live_only`, `camera_reboot`), and fault attribution (`schedule_missed_busy`, `schedule_missed_offline`, `usb_offline`, unmarked → `unknown_offline`).
  - [x] `merge_coverage_spans` preserving `locked` and `fault` spans accurately.

### Phase R1.2 — Repository, Service & REST API Endpoints
- [x] Extend [app/db/recording_repo.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/db/recording_repo.py) with `summarize_in_range()`, `list_in_range_for_cameras()` (single batch SQL query), and `list_intervals_in_range()`.
- [x] Extend [app/db/event_repo.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/db/event_repo.py) with `list_events_in_range()` and single-batch `list_events_in_range_for_cameras()` using `idx_events_cam_ts` (including system-wide `camera_id IS NULL` events).
- [x] Create dedicated `app/services/recording_index_service.py` (composed into `VodService`) with `get_day_index()`, `get_multi_camera_coverage()`, `get_footage_days()`, `bulk_set_lock()` (Admin-only, audited), and `delete_range()` (Admin-only, `dry_run` preview, skips locked & leased clips, audited — **Guardrail G4**).
- [x] Add frozen Pydantic schemas in `app/schemas/recordings.py` including `media_offset_sec` and `tp: TrickplayMetaResponse | None = None` (**Guardrail G3**).
- [x] Register `GET /api/recordings/index`, `GET /api/recordings/coverage`, `GET /api/recordings/days`, `POST /api/recordings/range/lock`, and `POST /api/recordings/range/delete` in [app/web/routers/recordings.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/web/routers/recordings.py) above `/{clip_id}/...`, keeping all existing routes intact.
- [x] Write integration & unit tests (`tests/integration/test_recordings_index_api.py`):
  - [x] 50-clip day returns exact aggregate `totals.clip_count == 51` (proving zero 20-clip truncation).
  - [x] Local-day query in `America/Toronto` excludes prior-day `18:55` clip and includes local `23:55` clip.
  - [x] Every clip in `/api/recordings/index` carries `media_offset_sec` and `tp: null`.
  - [x] `/api/recordings/coverage` resolves 20 cameras in 2 batch queries total (1 clip + 1 event query, zero N+1).
  - [x] `/api/recordings/days` returns local footage dates accurately across timezone boundaries.
  - [x] Viewer receives `403 Forbidden` on `POST /range/lock` and `POST /range/delete`; Admin `dry_run=true` accurately reports `deletable_count` & `skipped_locked_count`; Admin `dry_run=false` deletes only unlocked clips and preserves locked clips on disk & SQLite (**Guardrail G4**).
  - [x] Existing `GET /api/recordings`, `/stream`, `/export-range`, `/download-zip`, `/{id}/lock`, `DELETE /{id}` routes preserved intact.

### Phase R2 — Trickplay Scrub Previews (Background Sprite Pipeline)
- [x] Database migration `v5 → v6` (`sprite_rel_path`, `sprite_meta_json` in `app/db/database.py`), `RecordingClip` (`app/domain/models.py`), `RecordingRepository` (`app/domain/interfaces.py`, `app/db/recording_repo.py` with `set_sprite_metadata` & `list_missing_sprites`).
- [x] Non-blocking background `SpriteWorkerQueue` (`app/services/sprite_worker.py`) with bounded `asyncio.Queue`, `concurrency=1`, `nice -n 15`, keyframe-only FFmpeg command, atomic rename, `.tmp` cleanup, and backfill helper.
- [x] Storage cleanup parity (`sprite_path_for_clip`, `remove_sprite_sidecar` in `app/services/recording_indexer.py` + orphan cleanup in `reconcile_storage()`, `RetentionReaper`, `VodService.delete_clip()`, `RecordingIndexService.delete_range()`).
- [x] `GET /api/recordings/{clip_id}/sprite.jpg` (`FileResponse`, strict containment, `Cache-Control: private, max-age=86400`) and `/api/recordings/index` `tp` hydration (`_parse_trickplay_meta` falling back to `null` on missing/corrupt JSON).
- [x] Frontend trickplay hover preview card (`computeSpriteFrame`, bounded 24-entry LRU `preloadSprite` in `recordings_timeline.js`, `.ui-rec-hover-thumb` in `frontend/input.css` + `app/static/css/app.css` + `index.html`).
- [x] Unit + UI contract tests (`tests/unit/test_sprite_worker.py`, `tests/ui/test_recordings_redesign_ui.py`).

### Phase R3 — Optional HLS Byte-Range Spike (Deferred Contingency Gate)
- [ ] Deferred behind trigger gate: initiate ONLY if live `lab` testing of Dual-`<video>` shows `> 150 ms` clip-boundary hitches on Chrome/Safari.

---

### Phase R1.3 — Pure Frontend Controllers & Dual-`<video>` Player Engine
- [x] Add `RECORDINGS_PLAYER` and updated `TIMELINE` constants + `RECORDINGS_LANES_PREF` storage key in [app/static/js/constants.js](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/static/js/constants.js).
- [x] Refactor [app/static/js/recordings_ctrl.js](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/static/js/recordings_ctrl.js) with pure helpers for wall-clock ↔ `(clip, media_offset_sec + delta)` mapping, gap resolution, range snapping, and calendar grid generation.
- [x] Create `app/static/js/recordings_player.js` implementing the Dual-`<video>` continuous player:
  - [x] Unlocks **both** `<video>` slots on first user gesture (**Guardrail G1**).
  - [x] Copies `muted`, `volume`, `playbackRate`, and `compatH264` on every A↔B swap (**Guardrail G1**).
  - [x] Preloads next clip when remaining trimmed duration `<= Math.max(8, 3 * playbackRate)` (**Guardrail G1**).
  - [x] Applies `media_offset_sec` on trimmed clips (**Guardrail G3**).
  - [x] Auto-skips gaps when `skipGaps` is ON and emits non-emoji warning pill on skipped `fault` gaps.
  - [x] Supports `0.5× / 1× / 2× / 4×`, HEVC→H.264 compat fallback, frame-accurate canvas snapshot (`NVR_PLAYER.captureVideoFrameDataUrl`), and full teardown in `destroy()` (wired into route change & `signOut()`).

### Phase R1.4 — Scalable Multi-Camera Canvas Timeline & Range Controller
- [x] Create `app/static/js/recordings_timeline.js`:
  - [x] DPR-aware `<canvas>` lane renderer supporting footage, locked stripes, expected neutral gaps, fault hatched/underlined gaps, animated hatched in-progress live tail, and `NOW` marker.
  - [x] Updates hover/cursor timestamp strictly on `pointermove` and commits `<video>` seeks strictly on `pointerup` / click (**Guardrail G2**).
  - [x] Implements zoom levels (`24h / 6h / 1h / 15m`), wheel/pinch/button zoom anchored around cursor/playhead, horizontal pan, sticky active lane, dimmed inactive lanes, and auto-compact lane height (`44px` vs `28px`).
  - [x] Implements draggable `[ ‹ | › ]` range handles (toggled via `Select Range` button, `Shift+Drag`, or `[`/`]`), snapped cleanly to clip boundaries.
  - [x] Wires ARIA slider attributes (`role="slider"`, `aria-valuenow`, `aria-valuetext`), `aria-live="polite"`, and full keyboard shortcut map.

### Phase R1.5 — View 2 UI Assembly, Styling & Secondary `List` Tab
- [x] Author View 2 semantic styles (Dark + Light + 6 accents, sticky active lane, hatched fault/live patterns, frosted popovers, responsive `<640px` mobile layout) in [frontend/input.css](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/frontend/input.css) and update [app/static/css/app.css](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/static/css/app.css).
- [x] Replace View 2 markup in [app/static/index.html](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/static/index.html) and load `recordings_player.js` + `recordings_timeline.js` (zero CDN, zero emojis, zero `vh`, zero `text-[10px]`).
- [x] Wire top bar (calendar footage-dot popover, `<`/`>`/`Today`, searchable camera selector, `Lanes (X/N)` popover, `All | Locked | Issues` chips, `Player | List` switch) in [app/static/js/app.js](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/static/js/app.js).
- [x] Wire **`LIVE`** button & hatched live tail click to open Live View focused on the active camera (**Guardrail G4**).
- [x] Wire Range Action Bar (`Export MP4`, Admin `Lock/Unlock`, Admin `Delete` → confirmation modal showing snapped range, deletable clip count, duration, size, and skipped locked count — **Guardrail G4**).
- [x] Wire secondary `List` tab with SQL aggregate summary, paged table, `Watch` jump-to-player, and multi-select bulk **`Download ZIP`** (`/api/recordings/download-zip`), bulk Lock, and bulk confirmed Delete (**Guardrail G4**).
- [x] Wire `recordingsPlayer.destroy()` into `signOut()` and view navigation.

### Phase R1.6 — Phase R1 Verification & Exit Gate
- [x] Add UI contract tests in `tests/ui/test_phase3_batch3b_ui.py` and `tests/ui/test_recordings_redesign_ui.py` asserting:
  - [x] Zero CDN links, zero Unicode emojis, zero `text-[10px]`, zero `vh`, zero uncompiled Tailwind classes.
  - [x] Dark + Light + 6-accent CSS token usage for timeline/player controls.
  - [x] Dual-`<video>` slots exist, gesture unlock + `muted`/`volume`/`playbackRate` sync + `Math.max(8, 3 * playbackRate)` preload math verified (**Guardrail G1**).
  - [x] `pointermove` never invokes seek/src change; `pointerup` commits seek (**Guardrail G2**).
  - [x] `Download ZIP` button and `/api/recordings/download-zip` wiring preserved in `List` tab; `LIVE` button wired to Live View; Admin-only range Delete modal explicitly mentions locked clips are skipped (**Guardrail G4**).
- [x] Run full automated suite on `lab`: `ruff check .`, `mypy --strict app tests`, `docker compose --profile test run --rm nvr-test`, and `pytest -s tests/integration` (`>= 95%` / target `99.9%+` branch coverage).
- [ ] Live visual & playback sign-off on `lab` (`50ft Road` + `30ft Road1`):
  - [ ] Timeline displays full local Toronto day (`00:00 → 24:00`) with zero truncation.
  - [ ] Continuous playback crosses 3+ clip boundaries smoothly at `1×`, `2×`, and `4×` with audio intact.
  - [ ] Scrubbing continuously across the timeline fires **zero** aborted HTTP 206 requests in browser DevTools Network tab until mouse release.
  - [ ] Range Export MP4, Admin Range Delete (confirming locked clips survive), List `Download ZIP`, Snapshot, and `LIVE` jump all verified in Dark & Light modes on desktop and mobile widths.

---

### Phase R2.1 — SQLite v6 Migration & Background Sprite Pipeline
- [x] Add `DB_LATEST_SCHEMA_VERSION = 6` and sprite constants (`SPRITE_INTERVAL_SEC = 15`, `SPRITE_WIDTH_PX = 160`, `SPRITE_COLS = 6`, `SPRITE_JPEG_QUALITY = 6`, `SPRITE_CONCURRENCY = 1`, `SPRITE_QUEUE_MAX = 128`, `SPRITE_FFMPEG_TIMEOUT_SEC = 20.0`, `SPRITE_SUFFIX = ".sprite.jpg"`) to [app/config.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/config.py).
- [x] Add `_V6_MIGRATION_SQL` (`sprite_rel_path`, `sprite_meta_json` on `recordings`) to [app/db/database.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/db/database.py) and verify pre-migration backup + idempotent upgrade.
- [x] Extend `RecordingClip` (`app/domain/models.py`) and `SqliteRecordingRepository` (`set_sprite_metadata`, `list_missing_sprites`).
- [x] Create `app/services/sprite_worker.py` (`SpriteWorkerQueue` with `concurrency=1`, `nice -n 15`, `-skip_frame nokey` FFmpeg sprite builder, atomic `.tmp` rename, bounded timeout, and startup backfill task).
- [x] Wire `SpriteWorkerQueue` into `RecorderManager` & `app/bootstrap.py` on segment close and startup backfill (strictly non-blocking).

### Phase R2.2 — Lifecycle Cleanup & Sprite Endpoint
- [x] Add `sprite_path_for_clip()` helper in [app/services/recording_indexer.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/services/recording_indexer.py) and orphan `.sprite.jpg` cleanup in `reconcile_storage()`.
- [x] Update [app/services/retention_reaper.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/services/retention_reaper.py), [app/services/vod_service.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/services/vod_service.py), and [app/services/recording_index_service.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/services/recording_index_service.py) to unlink `.sprite.jpg` on retention eviction, single delete, and range delete.
- [x] Add `GET /api/recordings/{clip_id}/sprite.jpg` (`PrincipalDep`, strict path containment, `Cache-Control: private, max-age=86400`) in [app/web/routers/recordings.py](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/app/web/routers/recordings.py).
- [x] Hydrate `tp` in `GET /api/recordings/index` automatically whenever `sprite_rel_path` & `sprite_meta_json` exist (zero schema change from R1).

### Phase R2.3 — Frontend Scrub Preview Card
- [x] Implement rAF-throttled floating trickplay preview card in `app/static/js/recordings_timeline.js` with `background-position` tile math, bounded 24-entry LRU sprite image cache, viewport edge clamping, gap-reason fallback, and graceful time-only fallback when `tp === null`.
- [x] Verify `pointermove` hover/scrub still triggers zero `<video>` seeks (**Guardrail G2**).

### Phase R2.4 — Phase R2 Verification & Exit Gate
- [x] Unit & integration tests (`tests/unit/test_sprite_worker.py`, `tests/integration/test_recordings_index_api.py`):
  - [x] `v5 → v6` migration backup & schema integrity.
  - [x] Sprite generation FFmpeg command flags (`-skip_frame nokey`), atomic write, timeout/failure resilience (clip stays playable with `tp: null`).
  - [x] Path-traversal rejection on `/sprite.jpg` + `Cache-Control` header + `404` on missing sprite.
  - [x] Retention reaper, `delete_clip`, `delete_range`, and `reconcile_storage` unlink `.sprite.jpg` cleanly with zero orphan leaks.
- [ ] Run full suite on `lab` (`ruff`, `mypy --strict`, `pytest`, `tests/integration`) and verify live hover scrub thumbnails on real `50ft Road` clips without CPU spikes during recording.

---

### Phase R3 — Optional HLS Byte-Range Spike *(Deferred — Only If Triggered by R1 Live Gate)*
- [ ] Evaluate boundary transition smoothness on `lab` across Safari & Chrome after Phase R1 completes.
- [ ] *(Only if boundary stutter > 150 ms)* Run 12-clip real MediaMTX `fMP4` box/timestamp spike and report Go/No-Go before any production HLS work.

---

## 8. Phase R4 — Pro NVR Enhancements (View-Switch Pause, List Quick-Preview & Synchronized Multi-Camera Playback)

### 8.1 Playback Lifecycle on Tab / Route Transitions
1. **Switch to `List` tab (`Player → List`):** Immediately **pause** `_recPlayer` inside `setRecViewMode("list")` while preserving `playheadMs` and buffer state, so audio never leaks behind the table and returning to `Player` resumes at the exact frame.
2. **Navigate away from `Recordings` (`Recordings → Live / Telemetry`):** Pause and run `teardownRecordingsWorkspace()` so HTTP `206` connections and hardware video decoders are released immediately for Live View WebRTC.

### 8.2 `List` Tab Dual-Action `Watch` Pattern (Quick-Preview Modal + Timeline Escalation)
- **Why:** Users triaging clips in `List` (bulk lock, download, delete) should not lose their scroll position, page number, or checkbox selection every time they inspect a clip.
- **Interaction:**
  - **`Watch` (primary action on a List row):** Opens a lightweight **Inline Clip Quick-Preview Modal** right over the `List` tab with standalone playback controls (`Play/Pause`, scrub bar, `0.5×–4×`, `H.264 Compat`, `Snapshot`, `Download`, `Lock`).
  - **`Open in Timeline →` (inside Quick-Preview Modal + row icon):** Closes the modal, switches to `Player` tab, and commits `playClip(clip, true)` on the continuous timeline so the user can inspect surrounding gaps and other cameras.

### 8.3 Synchronized Multi-Camera Playback (`Active Only` vs `Multi-Cam Sync`)
- **Mode Switcher (in `Lanes` popover & stage header):**
  - **`Single Focus` (default, 1 decoder):** Plays only the active/primary camera for minimum bandwidth and mobile battery usage.
  - **`Sync All Visible` (up to `AppConstants.MAX_SYNC_VIDEO_TILES = 4` decoders):** Plays all visible timeline lanes together against a **single shared master wall-clock (`masterEpochMs`)**.
- **Master Clock & Gap/Drift Rules (Professional NVR Standard):**
  - **Shared Transport:** `Play/Pause`, `±10s`, `0.5×–4×`, and timeline scrub drive `masterEpochMs` across all active tiles simultaneously.
  - **Per-Tile Gap Handling:** If a secondary camera has no clip at `masterEpochMs`, that tile pauses cleanly with a subtle `"No footage"` badge while other cameras keep playing; it auto-resumes as soon as `masterEpochMs` enters its next clip.
  - **Drift Guard:** Every `500 ms`, secondary tiles drifting `> 750 ms` from `masterEpochMs` resync in-place (`currentTime` adjust, or clip reload if across a boundary).
  - **Single-Audio Rule:** Only the **Primary** camera outputs audio (`muted = false`); all secondary tiles remain muted (`muted = true`).
- **1-Click Promote to Primary (`Spotlight 1+N` Layout):**
  - Displays the **Primary** camera in a large `16:9` spotlight frame with secondary synced cameras in a compact side/bottom strip.
  - Clicking any secondary tile (or its **`Make Primary`** button, or its timeline lane) promotes it to the Primary spotlight, transfers audio unmute to it, and pins its lane to the top of the timeline without interrupting playback.

### Phase R4 Tasks
- [x] **R4.1 (Quick Win):** Pause `_recPlayer` (and any secondary sync tiles) on `setRecViewMode("list")` in `app/static/js/app.js`.
- [x] **R4.2:** Add lightweight **Inline Clip Quick-Preview Modal** for `List → Watch` (`nvr-rec-quick-video`, speed `0.5×–4×`, `H.264 Compat`, `Snapshot`, `Download`, `Lock`) with **`Open in Timeline →`** escalation button.
- [x] **R4.3:** Add `SyncPlaybackCoordinator` (`app/static/js/recordings_sync.js`) driving up to 4 total decoders from a shared `masterEpochMs` clock with `750 ms` drift correction, strict muted secondary tiles, and per-tile `"No footage"` gap badges.
- [x] **R4.4:** Add `Active only | All visible` toggle in `Lanes` menu + `Spotlight (1+N)` layout with 1-click **`Make Primary`** promotion on every synced tile.
