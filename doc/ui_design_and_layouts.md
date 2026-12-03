# NVR Forge (`NVR-Forge`) — UI/UX Architecture, Desktop & Mobile Screen Layouts

> **Companion Documents:** [architecture_and_coding_standards.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/architecture_and_coding_standards.md) · [implementation_plan.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/implementation_plan.md) · [engineering_phases.md](file:///Users/manojbiswas/Documents/Projects/Nvr-Forge/doc/engineering_phases.md)  
> **Design Baseline:** Modeled faithfully on the **`MKV-Forge`** visual system (Dark `#09090B` / Light `#F4F4F5` / System canvas, hairline-divided `.ui-panel` & `.ui-list-group` cards, 6 WCAG-AA accents, `85%–125%` font scale, zero fixed element pixel boxes, Desktop Split Settings + Mobile iOS Grouped Accordion Settings).

---

## 1. Where Things Live — Navigation & Settings Placement

To match `MKV-Forge` ergonomics while tailoring the workspace for a 24/7 NVR, navigation is intentionally minimal (**3 top-level destinations + 1 full-screen Settings overlay + contextual `.ui-sheet` drawers**):

| Control | Desktop (`md:` >= 768px) | Mobile (`< md` < 768px) |
| :--- | :--- | :--- |
| **Primary Navigation** | Fixed left rail (`220px` wide): **Live**, **Recordings**, **Telemetry** | Fixed bottom tab bar (`min-h-[44px]` targets, `pb-safe`): **Live**, **Recordings**, **Telemetry** |
| **Global App Settings (`⚙`)** | Top-right of page header on Home/Dashboard (`h-9 w-9` gear button beside Refresh/Add toolbar) + `About & Legal` shortcut in sidebar footer + optional Gear shortcut next to user role | Top-right sticky mobile header (`h-11 w-11` / `44×44px` gear icon immediately left of `⋮` menu) |
| **Settings UI Layout** | **Floating Full-Screen Split Popup (`max-w-6xl`, iPadOS style):** Left category list rail (`w-72 lg:w-80`) + Right active detail pane (`max-w-3xl`) | **Edge-to-Edge Full-Screen Sheet (iOS style):** Category headings + collapsible `.ui-panel` accordion rows that expand inline (`0` nested modals) |
| **Per-Camera Hardware Settings (`IPCam 2.1.0`)** | Right/Center `.ui-sheet` opened directly from the **`⚙ Hardware`** button on any camera tile (or from Settings → Cameras Fleet) | Bottom-up `.ui-sheet` (`max-h-[92dvh]`) opened from the camera tile's **`⚙`** button |
| **Live Ingest / USB Activity Pill** | Docked widget inside lower left sidebar (shows active recording count, MB/s, USB free space; clicks through to Telemetry) | Top-docked slim banner immediately below mobile sticky header (never obscures bottom controls) |
| **User Profile & Sign Out** | Pinned in bottom-left sidebar footer (Avatar initial, Username, `Admin`/`Viewer` role badge, Sign Out icon) | Inside the **`⋮`** top-right mobile action menu (always positioned last below Quick Actions & `About & Legal`) |

---

## 2. Shared Shell Blueprint (Desktop vs. Mobile)

### 2.1 Desktop App Shell (`>= 768px`)

```text
┌────────────────────────┬──────────────────────────────────────────────────────────────────┐
│  [Logo] NVR Forge      │  PAGE HEADER (Title + Health/USB Pills)       [⚙] [Toolbar...]   │
│  Sidebar (220px)       │──────────────────────────────────────────────────────────────────│
├────────────────────────┤                                                                  │
│  ● Live         [2]    │                                                                  │
│  ◷ Recordings          │                                                                  │
│  ▥ Telemetry           │                  MAIN SCROLLABLE VIEWPORT                        │
│                        │                  (mx-auto max-w-6xl, px-8 py-7)                  │
│                        │                                                                  │
│                        │                                                                  │
│ ┌────────────────────┐ │                                                                  │
│ │ ● Recording 2 Cams │ │                                                                  │
│ │ 1.4 Mbps · 312 GB  │ │                                                                  │
│ │ ███████░░░░░ 62%   │ │                                                                  │
│ └────────────────────┘ │                                                                  │
├────────────────────────┤                                                                  │
│ v1.0.0 · NVR Forge     │                                                                  │
│ About & Legal          │                                                                  │
│ [M] manoj (Admin) [⇥]  │                                                                  │
└────────────────────────┴──────────────────────────────────────────────────────────────────┘
```

### 2.2 Mobile App Shell (`< 768px`)

```text
┌──────────────────────────────────────────────┐
│ [Logo] NVR Forge               [⚙]   [⋮]     │  ← Sticky Header (h-11 touch targets)
├──────────────────────────────────────────────┤
│ ● Recording 2 Cams · 1.4 Mbps · 312 GB free  │  ← Slim Top-Docked Strip (auto-hides if idle;
│   (Switches to "Reconnecting to NVR…" if SSE drops) │ switches cleanly on SSE disconnect + auto-resync)
├──────────────────────────────────────────────┤
│                                              │
│          MAIN VIEWPORT (px-3 py-4)           │
│      (Scroll-safe above bottom tab bar)      │
│                                              │
│                                              │
├──────────────────────────────────────────────┤
│   [ 🎥 Live ]  [ ◷ Recordings ] [ ▥ Stats ]  │  ← Fixed Bottom Tab Bar (min-h-11 + pb-safe)
└──────────────────────────────────────────────┘
```

**Mobile `⋮` Action Menu Contents (Ordered Top-to-Bottom):**
1. Current route quick jumps (`Live`, `Recordings`, `Telemetry`)
2. Contextual view actions (`+ Add Camera`, `Pause All 15m (App)`, `Refresh Status`)
3. `About & Legal Terms` (jumps straight to Settings → About)
4. Divider + User Avatar (`@username`, `Admin`/`Viewer`) + `Sign Out` (danger item, always last)

---

## 3. View-by-View Custom Layouts (Desktop & Mobile)

### 3.1 View 0: First-Run Onboarding & Local Sign-In (`/`)
Follows `MKV-Forge`'s `.onboarding-wizard-shell` contract (`h-[min(36rem,calc(100dvh-2rem))]` centered card, zero keyboard button clipping):
- **First Launch:** Step card prompts creation of the first **Admin** account (`Argon2id`) + optional Display Timezone & Theme Mode before revealing camera setup.
- **Returning User:** Compact centered sign-in panel (`.ui-panel p-6 max-w-md`) with Username, Password, persistent cookie session, and inline validation error banner (`role="alert"`).
- **Mobile Adaptation:** Full-height safe flex layout with scrollable middle body (`.onboarding-body`) and `pb-safe` sticky bottom `Sign In` button so the mobile soft keyboard never hides the submit CTA.

---

### 3.2 View 1: Home View — Live Streams (`/`)

**Primary Job:** Instant glance at all camera feeds, fast `SD ↔ HD` toggle, yielding relay slot to the mobile app (`Pause 15m`), snapshots, and 1-click camera hardware settings.

#### Desktop View (`1440px` — Multi-Cam Responsive Grid)

```text
Live Streams                                      [USB ● 312 GB Free]  [Auto | 1×1 | 2×2]  [+ Add Camera]  [⚙]
Monitor live WebRTC feeds & control relay streams

┌───────────────────────────────────────────────┐  ┌───────────────────────────────────────────────┐
│ ● Cam 1 · Front Gate    [SD] [800×448] [28KB] │  │ ○ Cam 2 · Yard Gate       [Offline · Next 14s]│
├───────────────────────────────────────────────┤  ├───────────────────────────────────────────────┤
│                                               │  │  ░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░  │
│            16:9 Live WebRTC Video             │  │  ░ Last Cached Snapshot (Dimmed 50%)        ░  │
│            (Click to Fullscreen)              │  │  ░      [ Relay ecode=-1003: Unreachable ]  ░  │
│                                               │  │  ░             [ ↻ Retry Now ]             ░  │
├───────────────────────────────────────────────┤  ├───────────────────────────────────────────────┤
│ [SD |●HD] (14m) [⏸ Pause 15m] [● Rec] [🔇] [📷] [⚙]│  │ [SD | HD]  [⏸ Pause 15m]     [📷 Last]  [⚙]   │
└───────────────────────────────────────────────┘  └───────────────────────────────────────────────┘
```

- **Zero-Camera Post-Onboarding State:** Immediately after Admin onboarding when `cameras.length === 0`, Live Home displays a centered empty-state hero card with two clear setup paths (**`Import from TrueCloud Account`** vs. **`Add Camera Manually`**) alongside a live **USB Mount Readiness Check** pill (`ext4 mounted & writable` vs. warning banner).
- **Grid Behavior:** `grid-cols-1 md:grid-cols-2` in `Auto`/`2×2`, expanding to single-column full-width in `1×1`. Never fixes pixel widths (`min-w-0` + `aspect-video` keeps `16:9` intact).
- **Autoplay Audio Policy (Muted by Default + Single-Focus Unmute):** Modern browsers block unmuted WebRTC autoplay. Every tile initializes **Muted (`🔇`)** so video starts instantaneously; unmuting one tile automatically mutes all other active live tiles so two audio tracks never collide.
- **Snapshot Action (`[📷]`):** Clicking Snapshot triggers an instant JPEG browser download (`{cam_slug}_{utc_ts}.jpg`), updates the camera's cached offline-preview thumbnail under `/app/data/snapshots/`, and raises a non-blocking confirmation toast.
- **Non-HEVC Browser Banner:** When `RTCRtpReceiver.getCapabilities('video')` shows no HEVC support and Compat mode is off, displays a sleek dismissible strip inside the video overlay: `"Browser does not decode native H.265 WebRTC — [Switch to H.264 Compat]"`.
- **`15m` HD Auto-Revert Pill:** Switching a tile to `[HD]` activates a subtle live countdown chip `(14m left)` to protect 4G SIM data caps.

#### Mobile View (`390px` — Vertical Stacked Live Cards)

```text
┌──────────────────────────────────────────────┐
│ Live Streams         [+ Add]  [Pause All 15m]│
├──────────────────────────────────────────────┤
│ ┌──────────────────────────────────────────┐ │
│ │ ● Cam 1 · Front Gate   [REC ●]  [28 KB/s]│ │
│ ├──────────────────────────────────────────┤ │
│ │          16:9 Video Player               │ │
│ │   (Tap for overlay Fullscreen / Unmute)  │ │
│ ├──────────────────────────────────────────┤ │
│ │ [SD|HD] [Pause 15m] [🔊] [📷] [⚙ Config] │ │  ← flex-wrap, every target >= 44×44px
│ └──────────────────────────────────────────┘ │
│ ┌──────────────────────────────────────────┐ │
│ │ ○ Cam 2 · Yard Gate    [Offline · 14s]   │ │
│ │  Dimmed Last Snapshot + [↻ Retry Now]    │ │
│ │ [⚙ Config]                               │ │
│ └──────────────────────────────────────────┘ │
└──────────────────────────────────────────────┘
```

- **Mobile Ergonomics:** Forces 1-column stack (no cramped 2-up microscopic mobile tiles), places large `44×44px` `flex-wrap` control pills below video so thumbs never accidentally pause recording while tapping mute, and clips 10× long camera names cleanly with `min-w-0 truncate`.

---

### 3.3 View 2: Recordings, 24h Timeline & Export (`/recordings`)

**Primary Job:** Scrub a camera's 24-hour recording history (localized from UTC), understand gaps cleanly (`Offline`, `Paused for App`, `USB Offline`), preview MP4 clips with seek/speed controls, lock important clips, and export continuous ranges or ZIP bundles.

#### Desktop View

```text
Recordings                                                        [UTC+05:30 Local]  [24 Clips · 132 MB]
──────────────────────────────────────────────────────────────────────────────────────────────────────────
Filter Bar:  [Cam 1 · Front Gate ▾]   [◀] [ 2026-12-03 ] [▶]   [All | Locked Only]   [🔍 Jump to HH:MM]

24h Timeline Strip   Zoom: [ 24h | 6h | 1h ]   Hover/Touch Scrub Tooltip: [ 14:03:00 · HD · 24.1 MB ]
00h       04h       08h       12h       16h       20h       24h
├─────────██████████▓▓███████░░░░█████──████████████████──────┤
  Legend: █ SD Recorded  █ HD Recorded  ▓ Paused (App)  ░ Cam Offline  ─ No Data

Clip Table (.ui-panel):
[ ]  Local Start–End (UTC Stored)     Stream    Dur     Size      Status        Actions
──────────────────────────────────────────────────────────────────────────────────────────────────────────
[✓]  14:00:00 – 14:03:00              SD H.265  03:00   5.4 MB    [🔒 Locked]   [▶ Play] [🔓] [⬇] [🗑]
[✓]  14:03:00 – 14:06:00              HD H.265  03:00  24.1 MB    —             [▶ Play] [🔒] [⬇] [🗑]

Sticky Multi-Select Action Bar (appears when >= 1 clip checked or Range active):
  2 selected (29.5 MB)     [Export Time Range (.mp4)]   [Download ZIP]   [Lock]   [Delete]
```

#### Mobile View (`390px`)

- Filter row collapses cleanly into a stacked `[Camera ▾] + [Date ◀ 📅 ▶]` bar (`min-h-[44px]` inputs).
- **Timeline Zoom & Touch Scrub (`[ 24h | 6h | 1h ]`):** At `24h` on a `390px` viewport, a 3-minute clip is `< 1 px` wide (`0.27 px/min`). Providing `[ 24h | 6h | 1h ]` zoom pills plus an interactive touch/hover scrub tooltip (showing exact local timestamp and clip/gap status) lets users tap any 3-minute clip accurately on a phone.
- Table switches automatically to **`.ui-list-group` Card Rows** (`md:hidden`): Row 1 = Checkbox (`44×44px` hit box) + Time range (`tabular-nums`) + `HD`/`SD` & Lock tags; Row 2 = Size + Duration + `[▶ Play]` & `[⋮ Clip Actions]`.
- Bottom sticky selection bar docks cleanly right above the Mobile Bottom Tab Bar (`pb-safe`) so thumbs can tap `ZIP` or `Range Export` without scrolling to the page bottom.

#### Inline VOD Player `.ui-sheet` (Shared Desktop Center / Mobile Full Sheet)
- Opens when clicking `[▶ Play]`.
- Contains `<video controls playsinline>` backed by `/api/recordings/{id}/stream` (HTTP `206` Range) with automatic `?compat=h264` fallback toggle if browser lacks HEVC decode.
- Controls & Keyboard Accessibility: `[0.5x | 1x | 2x | 4x]` playback speed segmented bar, `[← Prev Clip]` / `[Next Clip →]`, `[🔒 Lock / Unlock]`, `[⬇ Download MP4]`; supports `Space` (play/pause), `←`/`→` (`5s` seek), and `Esc` (close active `.ui-sheet` or Settings modal). Every icon-only button carries an explicit `aria-label`, and UI animations honor `prefers-reduced-motion`.

---

### 3.4 View 3: Telemetry & System Health (`/telemetry`)

Directly modeled on `MKV-Forge`'s **Hairline-Divided KPI Strip + Host Metrics Strip + Clean SVG Charts + Event Stream**:

#### Desktop View (`1440px`)

```text
Telemetry & System Health                                                [● Recorder Alive · ● USB ext4 OK]
──────────────────────────────────────────────────────────────────────────────────────────────────────────
Hairline KPI Strip (grid-cols-2 lg:grid-cols-4 gap-px, min-h-[104px] tiles):
┌───────────────────┬───────────────────┬───────────────────┬───────────────────┐
│ Online Cameras    │ USB Storage Used  │ 4G Monthly Est.   │ Silent Stalls /   │
│ 1 / 2 Online      │ 34.2 / 500 GB     │ 156 GB (2 Cams)   │ Gap Events (24h)  │
│ Cam 2 offline 14m │ 91 GB free floor  │ 68% under cap     │ 0 Writer Stalls   │
└───────────────────┴───────────────────┴───────────────────┴───────────────────┘

Host Engine Strip (.ui-panel):
● Pipelines Active    CPU [███░░░░░] 18%    RAM [████░░░░] 410 / 1536 MB    USB I/O: 0 Dropped (IDR)

2-Column Analytics Grid (grid-cols-1 lg:grid-cols-2 gap-4):
┌──────────────────────────────────────┐  ┌──────────────────────────────────────┐
│ USB Usage Breakdown (SVG Donut)      │  │ Daily 4G Bandwidth (14-Day Bars)     │
│ ● Cam 1 (24.1 GB)  ● Cam 2 (10.1 GB) │  │ ▂▃▄▃▄▅▄▃▂▃▄▄▅▄   Avg 2.6 GB/cam/day  │
└──────────────────────────────────────┘  └──────────────────────────────────────┘

Events & Audit Log Tabs ([System Events | Admin Audit Log | Recorder Logs]):
  2026-12-03 14:12:04  [WARN]  Cam 2   offline_ecode    Relay returned 0x10 ecode=-1003 (backoff 60s)
  2026-12-03 13:58:10  [INFO]  manoj   audit_setting    Changed Cam 1 IRCutFilterMode -> auto
```

#### Mobile View (`390px`)
- KPI Strip collapses cleanly to `2×2` hairline grid (all `tabular-nums`, readable `>= 11px` labels).
- Host Engine Strip wraps CPU / RAM / Drop counters cleanly with `flex-wrap`.
- Charts stack vertically (`grid-cols-1`).
- Events & Audit Log rows render as clean stacked log cards with badge pills rather than horizontally scrolling tables.

---

### 3.5 View 4: Add Camera & Per-Camera Hardware Settings Sheets

1. **Add Camera Sheet (`+ Add Camera`):**
   - Two tabs via `.ui-segmented`: **`Manual Entry`** (`Device ID`, `Channel`, `Username`, `Password`, `Display Name`, `Default Stream`, `Record Audio`, `Timezone`) vs. **`Import from TrueCloud`** (`Region / Account Phone or Email`, `Password`, `Fetch Devices`).
   - Selecting cameras from TrueCloud pre-fills device IDs & derived local passwords via `openapi-dualstack.dvr163.com` `list_v3` and explicitly confirms: *"Your TrueCloud password is never saved on this server."*
2. **Per-Camera Hardware Settings Sheet (`⚙` on Tile — `IPCam 2.1.0`):**
   - Header: Camera Name, Device ID, Model/FW (`CapabilitySet` probed), Last Seen, `Live Control Available / Offline` pill.
   - Sections gated dynamically by `CapabilitySet` (with `res=-70` fields cleanly hidden/disabled):
     - **Device & Network:** Model, Firmware, LTE/SIM Info (`LteModuleDetail`), `V2.System.NetworkMode` (**Warning banner before switching `Lte` camera to `Wifi`**), Power Frequency (`50Hz/60Hz`).
     - **Night Vision & Lights:** `IRCutFilterMode` (`smart` / `auto` / `ir` / `color`), `LedEnabled`, `V2.Stat.Light` / `AlarmLight`.
     - **Audio & OSD:** Camera Mic/Speaker volumes + NVR-side `record_audio` toggle; OSD Title text & toggle; Motion Detection toggle & sensitivity.
     - **TF / MicroSD Card (`sdCard: true`):** Free/Total status, Recording toggle, **`Format TF Card…`** (triggers typed confirmation modal).
     - **Danger Zone & Raw JSON:** Confirmed **`Reboot Camera…`**, **`Factory Reset Camera…`**, and a collapsed **`▸ Advanced Raw JSON Inspector`** (gated behind Admin toggle; every write records an `audit_log` entry).
   - **Desktop vs. Mobile:** Right/Centered `.ui-sheet` (`max-w-2xl`) on Desktop; bottom-docked full-height scrollable `.ui-sheet` (`max-h-[92dvh] pb-safe-modal`) on Mobile.

---

### 3.6 View 5: `MKV-Forge`-Style Full-Screen Settings Popup

Triggered from the **Gear (`⚙`) button** anywhere in the app (`settingsModalOpen`). Uses the exact **two-pattern responsive architecture** from `MKV-Forge`:

#### Desktop Layout (`md:` >= 768px — iPadOS Split Settings)

```text
┌─────────────────────────────────────────────────────────────────────────────────────────────────┐
│ [⚙] Settings                                                                                [✕] │
│     Appearance, live stream defaults, retention policies, USB storage & alerts                  │
├──────────────────────────────┬──────────────────────────────────────────────────────────────────┤
│ LEFT CATEGORY RAIL (w-72)    │ RIGHT ACTIVE SECTION PANE (max-w-3xl)                            │
│                              │                                                                  │
│ GENERAL & DISPLAY            │ Appearance & Display                                             │
│ ┌──────────────────────────┐ │ Theme mode, accent color, font scale & timezone.                 │
│ │▍[🖥] Appearance & Disp ›│ │                                                                  │
│ │ [🎥] Live View & Player ›│ │ ┌──────────────────────────────────────────────────────────────┐ │
│ │ [👤] Account & Security ›│ │ │ Theme Mode                 [ Dark | Light | System ]         │ │
│ └──────────────────────────┘ │ ├──────────────────────────────────────────────────────────────┤ │
│                              │ │ Accent Color                                                 │ │
│ CAMERAS & RECORDING          │ │ [●Blue] [●Indigo] [●Emerald] [●Violet] [●Rose] [●Amber]      │ │
│ ┌──────────────────────────┐ │ ├──────────────────────────────────────────────────────────────┤ │
│ │ [📷] Cameras Fleet      ›│ │ │ Font Size Scale             [100% (Default)]                 │ │
│ │ [🎞] Recording & Clips  ›│ │ │ A− ━━━━━━━━●━━━━━━━━ A+                                      │ │
│ │ [🗄] Retention & Locks  ›│ │ ├──────────────────────────────────────────────────────────────┤ │
│ └──────────────────────────┘ │ │ Global Display Timezone    [ Asia/Kolkata (UTC+05:30) ▾ ]    │ │
│                              │ └──────────────────────────────────────────────────────────────┘ │
│ STORAGE & SYSTEM             │                                                                  │
│ ┌──────────────────────────┐ │                                                                  │
│ │ [💾] USB Storage & Guard›│ │                                                                  │
│ │ [🔔] Webhooks & Health  ›│ │                                                                  │
│ │ [📜] Logs & Audit       ›│ │                                                                  │
│ └──────────────────────────┘ │                                                                  │
│                              │                                                                  │
│ ABOUT & LEGAL                │                                                                  │
│ ┌──────────────────────────┐ │                                                                  │
│ │ [ℹ] About & Legal Terms ›│ │                                                                  │
│ └──────────────────────────┘ │                                                                  │
└──────────────────────────────┴──────────────────────────────────────────────────────────────────┘
```

#### Mobile Layout (`< md` — iOS Grouped Collapsible Accordions)

```text
┌──────────────────────────────────────────────┐
│ [⚙] Settings                             [✕] │
├──────────────────────────────────────────────┤
│ GENERAL & DISPLAY                            │
│ ┌──────────────────────────────────────────┐ │
│ │ [🖥] Appearance & Display            [⌃] │ │  ← Expanded inline! Zero nested popups
│ ├──────────────────────────────────────────┤ │
│ │ Theme Mode         [Dark|Light|System]   │ │
│ │ Accent Color       [●] [●] [●] (3×2 grid)│ │
│ │ Font Scale (100%)  A− ━━━━●━━━━ A+       │ │
│ │ Timezone           [Asia/Kolkata ▾]      │ │
│ └──────────────────────────────────────────┘ │
│ ┌──────────────────────────────────────────┐ │
│ │ [🎥] Live View & Player              [⌄] │ │  ← Collapsed accordion row (min-h-14)
│ └──────────────────────────────────────────┘ │
│ ┌──────────────────────────────────────────┐ │
│ │ [👤] Account & Security              [⌄] │ │
│ └──────────────────────────────────────────┘ │
│                                              │
│ CAMERAS & RECORDING                          │
│ ┌──────────────────────────────────────────┐ │
│ │ [📷] Cameras Fleet                   [⌄] │ │
│ │ [🎞] Recording & Clips               [⌄] │ │
│ │ [🗄] Retention & Locks               [⌄] │ │
│ └──────────────────────────────────────────┘ │
│ STORAGE & SYSTEM                             │
│ ┌──────────────────────────────────────────┐ │
│ │ [💾] USB Storage & Guard             [⌄] │ │
│ │ [🔔] Webhooks & Heartbeat            [⌄] │ │
│ │ [📜] Logs & Audit                    [⌄] │ │
│ └──────────────────────────────────────────┘ │
│ ABOUT & LEGAL                                │
│ ┌──────────────────────────────────────────┐ │
│ │ [ℹ] About & Legal Terms              [⌄] │ │
│ └──────────────────────────────────────────┘ │
└──────────────────────────────────────────────┘
```

### 3.7 Complete Settings Section Inventory

| Category | Section ID | Controls & Data Bound |
| :--- | :--- | :--- |
| **General & Display** | `appearance` | Theme Mode (`Dark`/`Light`/`System`), 6 WCAG-AA Accents (`Blue`, `Indigo`, `Emerald`, `Violet`, `Rose`, `Amber`), Font Scale (`85%–125%` + Reset), Global Display Timezone, Interface Language |
| **General & Display** | `live_player` | Default Live Grid (`Auto` / `1×1` / `2×2`), Default Stream Profile (`Sub SD` / `Main HD`), HD Auto-Revert Minutes (`15m`), Default Browser H.264 Compat Preference |
| **General & Display** | `account` | Active Account (`Admin`/`Viewer`), Change Password (`Argon2id`), Create/Remove Viewer Users, API Key Management |
| **Cameras & Recording** | `cameras_fleet` | Fleet overview table/cards, `+ Add Camera` / `Import from TrueCloud`, per-cam `Enabled` toggle, `⚙ Hardware` shortcut, Delete Camera confirmation |
| **Cameras & Recording** | `recording_clips` | Default Segment Duration (`30s–3600s`, default `180s`), Container Format badge (`fMP4 — Crash-Safe Invariant`), Record Audio Default toggle, Global/Per-Cam Monthly 4G GB Cap Policy |
| **Cameras & Recording** | `retention_locks` | Rolling Retention Window (`1–365` days, default `7d`), Max Storage Cap (`GB`), Min Free Disk Floor (`10 GB`), Locked Clip Quota (`25%` max), Over-Quota Behavior, `[Run Reconcile Now]` |
| **Storage & System** | `usb_storage` | USB Drive Mount Status (`/storage`, `ext4` check, `.nvr_usb_mounted` sentinel, `rw`/`ro` flag), Control DB (`/app/data/nvr.db` internal SSD size), `[Vacuum DB / Prune Compat Cache]` |
| **Storage & System** | `webhooks` | Notification Provider (`ntfy.sh` / Discord / Telegram / Home Assistant / Generic JSON), Trigger Toggles (`camera_offline > 5m`, `no_segment_closed_2x`, `usb_offline`, `remount_ro`, `4g_cap_reached`, `pts_drift`), External Dead-Man Heartbeat URL (`60s`), `[Send Test Webhook]` |
| **Storage & System** | `logs_audit` | Export/Import Configuration JSON (with masked/optional secrets), Audit Log Export, Live Recorder Log Tail Viewer |
| **About & Legal** | `about` | Version (`v1.0.0`), GitHub Repository link, Releases link, MIT License, Development Transparency & Zero-Liability Terms |
