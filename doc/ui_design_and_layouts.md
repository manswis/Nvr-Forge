# NVR Forge (`NVR-Forge`) — UI/UX Architecture, Widget System & Responsive Layouts

> **Document Role:** Authoritative Single Point of Truth for Phase 3 Frontend & UI/UX Implementation.
> **Companion Documents:** `architecture_and_coding_standards.md` · `implementation_plan_2.md` · `engineering_phases.md` · `lan_camera_support_spec.md`
> **Design Baseline:** Modeled faithfully on the **`MKV-Forge`** visual system and Apple Human Interface Guidelines (Cupertino spatial discipline, Dark `#09090B` / Light `#F4F4F5` / `System` canvas, hairline-divided `.ui-panel` & `.ui-list-group` cards, 6 WCAG-AA accents, `85%–125%` font scale, zero fixed element pixel boxes, standalone PWA ergonomics, resizable/maximizable/closeable live camera widgets, Desktop Split Settings + Mobile 5-Group iOS Settings).

---

## 1. Design Philosophy & Visual System Contract

### 1.1 Cupertino Spatial Discipline (Anti-"Generic AI" Rules)
1. **Strictly Banned Patterns:** Do **not** use decorative background gradients, neon glows, heavy drop shadows, stock illustrations, marketing hero banners, or nested "card-inside-card" wrappers.
2. **Crisp Vector Iconography Only:** All icons in production HTML/Templates must be clean `1.5px`-stroke inline SVGs (Lucide/Heroicons style, sized `w-4 h-4` or `w-5 h-5`). Never render Unicode emojis as UI icons in production markup (ASCII diagrams in this spec use symbols for layout readability only).
3. **Surface & Border Hierarchy (`frontend/input.css`):**
   - Derive every background, border, shadow, and text color strictly from semantic CSS custom properties (`--rgb-canvas`, `--rgb-surface`, `--rgb-elevated`, `--rgb-inset`, `--rgb-text-primary`, `--rgb-text-secondary`, `--rgb-text-muted`, `--color-border-subtle`, `--color-border-default`, `--color-border-strong`).
   - Dark Mode baseline canvas `#09090B`; Light Mode baseline canvas `#F4F4F5`; automatic `System` listener plus explicit user override.
4. **6 WCAG-AA Accent Tokens:** `Blue`, `Indigo`, `Emerald`, `Violet`, `Rose`, `Amber` driving `--rgb-accent` for primary buttons, focus rings, active nav pills, and timeline segments in both Dark and Light themes.
5. **Zero-FOUC Boot & Typography Floors:**
   - Inline synchronous `<script>` inside `<head>` restores theme mode, accent token, and root font scale (`85%–125%`) **before first browser paint**.
   - Enforce `tabular-nums` on every live clock, duration, bitrate, file size, percentage, GB metric, and timeline axis label.
   - Minimum operational font size is **`11px`** (`>= 0.75rem` preferred; zero `text-[10px]`).
6. **Canonical Component Primitives:** Reuse `.ui-panel`, `.ui-list-group`, `.ui-row`, `.ui-btn-primary`, `.ui-btn-secondary`, `.ui-btn-ghost`, `.ui-btn-danger`, `.ui-segmented`, `.ui-tag`, `.ui-status-*`, `.ui-input`, `.ui-select`, `.ui-sheet`, and `.ui-nav-item` across every view.

### 1.2 Native Mobile App Mechanics (`< 768px` & Standalone PWA)
To ensure mobile browsers and "Add to Home Screen" PWAs feel indistinguishable from a native iOS/Android app:
- **Standalone PWA Manifest & Viewport:** Include `manifest.json` (`"display": "standalone"`, theme-matched background color, custom SVG/PNG app icons), `apple-mobile-web-app-capable="yes"`, and `<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">`.
- **Viewport & Overscroll Lock:** Size app shells with `100dvh` (never `100vh`) and set `overscroll-behavior-y: none` on the root shell to prevent rubber-band pull-down on navigation chrome.
- **Zero Web-Tap Artifacts:** Apply `touch-action: manipulation`, `-webkit-tap-highlight-color: transparent`, and `user-select: none` on all buttons, nav tabs, segmented controls, widget titlebars, and headers (keep log wells, device IDs, and URLs selectable).
- **Tactile Press Feedback & Motion Respect:** Apply `transition-transform duration-150 active:scale-[0.98]` on primary buttons and interactive rows, honoring `@media (prefers-reduced-motion: reduce)`.
- **Thumb-Zone & Safe-Area Ergonomics:** Every interactive button, checkbox, segmented option, and row action on touch viewports must measure **`>= 44×44px`**, and all fixed bottom bars/sheets must respect `pb-safe` (`env(safe-area-inset-bottom)`).

---

## 2. Where Things Live — Navigation & Settings Placement

Navigation is intentionally minimal (**3 top-level destinations + 1 full-screen Global Settings popup + 1 unified Per-Camera `.ui-sheet`**):

| Control | Desktop (`md:` `>= 768px`) | Mobile (`< md` `< 768px`) |
| :--- | :--- | :--- |
| **Primary Navigation** | Fixed left rail (`220px` wide): **Live**, **Recordings**, **Telemetry** | Fixed bottom tab bar (`min-h-[44px]` targets, `pb-safe`): **Live**, **Recordings**, **Telemetry** |
| **Live Widget Manager** | **`[Widgets (X/Y) ▾]`** popover in Home header (toggle visibility, reset layout) + corner drag-to-resize & titlebar `[↔]`/`[⛶]`/`[✕]` controls | **`[Widgets (X/Y) ▾]`** sheet in Home header (toggle visibility, `↑`/`↓` reorder, reset layout) + card `[⛶]`/`[✕]` controls |
| **Global App Settings (`⚙`)** | Top-right of page header (`h-9 w-9` gear button beside toolbar) + `About & Legal` shortcut in sidebar footer | Top-right sticky translucent mobile header (`44×44px` gear icon immediately left of `⋮` menu) |
| **Global Settings Layout** | **Floating Full-Screen Split Popup (`max-w-6xl`, iPadOS style):** Top search filter + Left category rail (`w-72 lg:w-80`) + Right active pane (`max-w-3xl`) | **Edge-to-Edge Full-Screen Sheet (iOS style):** Top search filter + **5 flat iOS grouped sections** (everyday controls expanded inline; only `Diagnostics & About` collapsed) |
| **Unified Per-Camera Sheet (`⚙`)** | Centered/Right `.ui-sheet` (`max-w-2xl`) opened from any tile's `⚙` button or Settings → Cameras & Recording, featuring a **`[ NVR & Stream \| Camera Hardware ]`** switcher | Bottom-up `.ui-sheet` (`max-h-[92dvh]`) with drag handle, sticky `pb-safe` footer, and the same **`[ NVR & Stream \| Camera Hardware ]`** switcher |
| **Live Ingest / USB Activity Pill** | Docked widget inside lower left sidebar (active recording count, MB/s, USB free space; clicks through to Telemetry) | Top-docked slim strip immediately below mobile sticky header (auto-hides when idle; switches to `"Reconnecting to NVR…"` if SSE drops) |
| **User Profile & Sign Out** | Pinned in bottom-left sidebar footer (Avatar initial, Username, `Admin`/`Viewer` role badge, Sign Out icon) | Inside the **`⋮`** top-right mobile action menu (positioned last below Quick Actions & `About & Legal`) |

### 2.1 Desktop App Shell (`>= 768px`)

```text
┌────────────────────────┬──────────────────────────────────────────────────────────────────┐
│  [Logo] NVR Forge      │  PAGE HEADER (Title + Health/USB Pills)       [⚙] [Toolbar...]   │
│  Sidebar (220px)       │──────────────────────────────────────────────────────────────────│
├────────────────────────┤                                                                  │
│  ● Live         [2]    │                                                                  │
│  ◷ Recordings          │                  MAIN SCROLLABLE VIEWPORT                        │
│  ▥ Telemetry           │                  (mx-auto max-w-6xl, px-8 py-7)                  │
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
│ [Logo] NVR Forge               [⚙]   [⋮]     │  ← Sticky Translucent Header (44×44px targets)
├──────────────────────────────────────────────┤
│ ● Recording 2 Cams · 1.4 Mbps · 312 GB free  │  ← Slim Top-Docked Strip (SSE reconnect aware)
├──────────────────────────────────────────────┤
│                                              │
│          MAIN VIEWPORT (px-3 py-3)           │
│      (Scroll-safe above bottom tab bar)      │
│                                              │
│                                              │
├──────────────────────────────────────────────┤
│   [ 🎥 Live ]  [ ◷ Recordings ] [ ▥ Stats ]  │  ← Fixed Bottom Tab Bar (min-h-11 + pb-safe)
└──────────────────────────────────────────────┘
```

**Mobile `⋮` Action Menu Contents (Ordered Top-to-Bottom):**
1. Route quick jumps (`Live`, `Recordings`, `Telemetry`)
2. Contextual view actions (`+ Add Camera`, `Pause All 15m (App)`, `Refresh Status`)
3. `About & Legal Terms` (jumps straight to Settings → Diagnostics & About)
4. Divider + User Avatar (`@username`, `Admin`/`Viewer`) + `Sign Out` (danger item, always last)

---

## 3. View 0: First-Run Onboarding & Local Sign-In (`/`)

Follows `MKV-Forge`'s `.onboarding-wizard-shell` contract (`h-[min(36rem,calc(100dvh-2rem))]` centered card, zero soft-keyboard button clipping):
- **First Launch (Zero-Friction Admin Setup):** Prompts creation of the first **Admin** account (`Argon2id`) with the browser's timezone **auto-detected and pre-filled** via `Intl.DateTimeFormat().resolvedOptions().timeZone` (editable if needed) + Theme Mode (`System` default).
- **Returning User & PWA Persistence:** Compact centered sign-in panel (`.ui-panel p-6 max-w-md`) with proper `autocomplete="username"`, `autocomplete="new-password"`, and `autocomplete="current-password"` attributes for 1-tap FaceID/TouchID/Keychain autofill. Successful login issues a **sliding 30-day `HttpOnly` persistent cookie** so standalone Home Screen PWAs stay signed in across app suspensions.
- **Mobile Adaptation:** Safe flex layout with scrollable middle body (`.onboarding-body`) and `pb-safe` sticky bottom `Sign In` button so the soft keyboard never covers the submit CTA.

---

## 4. View 1: Home View — Resizable, Maximizable & Closeable Live Widgets (`/`)

**Primary Job:** Give users customizable window-like live camera widgets that stay 100% responsive across desktop and mobile, save bandwidth/CPU when closed, maximize in `0 ms` without dropping WebRTC connections, and keep critical controls reachable without clutter.

### 4.1 Desktop View (`1440px` — 12-Column Responsive Snap Grid)

```text
Live Streams                      [USB ● 312 GB Free]  [Widgets (3/4) ▾]  [+ Add Camera]  [⚙]
──────────────────────────────────────────────────────────────────────────────────────────────
┌────────────────────────────────────────────────────────────────────────────────────────────┐
│ ● Cam 1 · Front Gate  [4G] [HD 2304×1296] [112 KB/s]   [SD |●HD] (14m)   [↔ Wide] [⛶] [✕] │
├────────────────────────────────────────────────────────────────────────────────────────────┤
│                                                                                            │
│                         16:9 Live WebRTC Video (12-Col Full Span)                          │
│                                                                                    [◢ Grip]│
├────────────────────────────────────────────────────────────────────────────────────────────┤
│ [⏸ Pause 15m (App)]   [● Rec]   [🔇 Mute]   [📷 Snapshot]   [⚙ Settings]                   │
└────────────────────────────────────────────────────────────────────────────────────────────┘
┌───────────────────────────────────────────┐ ┌──────────────────────────────────────────────┐
│ ● Cam 2 · Yard Gate  [4G] [SD]  [↔ 1/2][⛶][✕]│ │ ● Cam 3 · Garage  [LAN] [HD]  [↔ 1/2][⛶][✕]│
├───────────────────────────────────────────┤ ├──────────────────────────────────────────────┤
│         16:9 Video (6-Col Half)           │ │           16:9 Video (6-Col Half)            │
│                                    [◢Grip]│ │                                       [◢Grip]│
├───────────────────────────────────────────┤ ├──────────────────────────────────────────────┤
│ [SD|HD] [⏸ Pause 15m] [🔇] [📷] [⚙]        │ │ [SD|HD] [● Rec] [🔇] [📷] [⚙]               │
└───────────────────────────────────────────┘ └──────────────────────────────────────────────┘
```

### 4.2 Mobile View (`390px` — Single-Line Compact Footer Keeps Both Cameras Visible)

```text
┌──────────────────────────────────────────────┐
│ Live Streams   [Widgets (2/3) ▾]  [+ Add]    │
├──────────────────────────────────────────────┤
│ ┌──────────────────────────────────────────┐ │
│ │ ● Cam 1 · Front Gate [4G] [28KB] [⛶] [✕] │ │  ← Window Maximize & Close in titlebar
│ ├──────────────────────────────────────────┤ │
│ │          16:9 Video Player               │ │
│ │  (Tap video for Pause 15m / 📷 / PTZ)    │ │
│ ├──────────────────────────────────────────┤ │
│ │ [ SD | HD ]        [ 🔇 Mute ]     [ ⚙ ] │ │  ← Single-line row (3 targets >= 44×44px)
│ └──────────────────────────────────────────┘ │
│ ┌──────────────────────────────────────────┐ │
│ │ ○ Cam 2 · Yard Gate   [Offline · 14s][✕] │ │
│ │  Dimmed Last Snapshot + [↻ Retry Now]    │ │
│ │ ⏸ Paused for Mobile App (12:14) [Resume] │ │  ← Replaces footer controls while yielded
│ └──────────────────────────────────────────┘ │
└──────────────────────────────────────────────┘
```

### 4.3 Live Widget Window System Mechanics (`Alpine.js` + `Tailwind CSS`)

Instead of rigid pixel-sized floating windows (`width: 437px; height: 311px`) that overlap or distort `16:9` aspect ratios, each camera card is a **proportion-locked grid widget** (`aspect-video` always preserved) inside a `grid-cols-1 md:grid-cols-12 gap-4` container:

1. **Three Desktop Snap Sizes (`span`):**
   - **`compact` (`md:col-span-4`):** 3 widgets per row (`33.3%` width) — ideal for secondary overview feeds.
   - **`standard` (`md:col-span-6`):** 2 widgets per row (`50%` width) — default size for newly added cameras.
   - **`wide` (`md:col-span-12`):** Full-width hero widget (`100%` width) — ideal for primary gates/driveways.
   - *(On mobile `< 768px`, all visible widgets automatically render `col-span-1` full-width while preserving `Maximize`, `Close`, and `Reorder`.)*
2. **Tactile Corner Drag-to-Resize (`[◢ Grip]` on Desktop) + Titlebar Toggle (`[↔]`):**
   - Each desktop widget has a subtle bottom-right resize handle (`cursor-nwse-resize`). Handling `pointerdown` → `pointermove` → `pointerup` tracks horizontal drag delta and snaps cleanly between `compact` $\leftrightarrow$ `standard` $\leftrightarrow$ `wide` with a live accent border preview.
   - Clicking `[↔]` in the titlebar cycles `standard` $\rightarrow$ `wide` $\rightarrow$ `compact` in a single click.
3. **In-Place CSS Maximize (`[⛶]` or Double-Click Video — Zero Reconnect):**
   - Maximizing applies `fixed inset-0 z-40 bg-black flex flex-col` directly to the **existing** widget container rather than mounting a separate modal `<video>` element.
   - Because the DOM `<video>` node is never unmounted, maximizing and restoring (`Esc` or `Restore` button) happens in **`0 ms` with zero WebRTC handshake delay**.
4. **Close / Hide Widget (`[✕]`) — Bandwidth & CPU Savings:**
   - Clicking `[✕]` sets `layout.widgets[camId].visible = false` in `localStorage`, tears down that tile's browser `RTCPeerConnection` (halting `cam_<id>_live` `runOnDemand` streaming/transcoding to save CPU and 4G data), and shows a toast: *"Cam 2 hidden from Live view (recording continues) — [Undo]"*.
   - **Important:** Closing a widget **never** stops background `24/7` recording to `/storage`.
5. **Restoring & Reordering Widgets (`[Widgets (X/Y) ▾]` + Settings):**
   - Clicking **`[Widgets (X/Y) ▾]`** in the Home header opens a clean popover/sheet listing all configured cameras with:
     - Visibility toggle (`Show` / `Hide`)
     - Desktop size pill (`1/3` | `1/2` | `Full`)
     - Mobile & Desktop `↑` / `↓` reorder buttons (plus titlebar drag-reorder on desktop)
     - **`Reset Layout`** button (restores all cameras to `visible: true`, `span: "standard"`).
   - Visibility can also be toggled from **Settings → Cameras & Recording** or inside the **Unified Per-Camera Sheet** (`Show Widget on Live Home`).
6. **Per-Device Layout Persistence (`localStorage["nvr_live_layout_v1"]`):**
   ```json
   {
     "order": ["cam_1", "cam_2", "cam_3"],
     "widgets": {
       "cam_1": { "visible": true, "span": "wide" },
       "cam_2": { "visible": true, "span": "standard" },
       "cam_3": { "visible": false, "span": "compact" }
     }
   }
   ```
   - **Reconciliation Rules:** Newly added cameras auto-append with `{ visible: true, span: "standard" }`; deleted cameras are pruned cleanly. If **all** widgets are closed (`visibleCount === 0`), Live Home renders a centered panel: *"All camera widgets are hidden from Live view (background recording is still active)"* with a 1-click **`Show All Cameras`** button.

### 4.4 Live Tile Interaction & Edge-Case Contracts
- **Zero-Camera Post-Onboarding Hero:** When `cameras.length === 0`, Live Home shows a centered onboarding card with two clear setup paths (**`Import from TrueCloud Account`** vs. **`Add Camera Manually`**) plus a live **USB Mount Readiness Check** pill (`ext4 mounted & writable` vs. warning banner).
- **`[4G]` vs. `[LAN]` Driver Adaptation:**
  - `wan_4g` cameras display a `[4G]` badge, default to `Sub SD`, show `(14m left)` auto-revert countdown when toggled to `HD`, and offer **`Pause 15m (App)`** to yield the relay slot to the TrueCloud mobile app.
  - `lan` (`rtsp`, `onvif`, `kp2p_lan`) cameras display a `[LAN]` badge, default to permanent `HD` (no 15m auto-revert or 4G cap warnings), and render a compact directional **PTZ D-Pad overlay** when `CapabilitySet.ptz === true`.
- **Yielded `Paused for Mobile App` State:** Whenever `paused_until_utc > now`, the normal stream/record footer buttons are replaced by a single full-width status bar: **`⏸ Paused for Mobile App (12:14 left) — [ Resume NVR ]`**, preventing accidental taps or premature slot-stealing.
- **Single-Line Mobile Footer (`< md`):** Keeps the mobile card footer to **one non-wrapping row of 3 primary actions** (`[ SD | HD ]`, `[ 🔇 Mute ]`, and `[ ⚙ ]`). Tapping the `16:9` video reveals a translucent auto-hiding HUD pill bar (`Snapshot`, `Pause 15m (App)`, `PTZ` if supported).
- **Autoplay Audio Policy (Default Muted + Single-Focus Unmute):** All tiles initialize **Muted (`🔇`)** so WebRTC video starts immediately without browser autoplay blocks; unmuting one tile automatically mutes any other active tile so two audio tracks never collide.
- **Snapshot Action (`[📷]`):** Triggers an instant `.jpg` download (`{cam_slug}_{utc_ts}.jpg`), updates the camera's cached offline-preview thumbnail under `/app/data/snapshots/`, and displays a non-blocking toast.
- **Non-HEVC Browser Banner:** Probes `RTCRtpReceiver.getCapabilities('video')` in `player.js` to offer a 1-click **`Switch to H.264 Compat`** banner when native HEVC WebRTC is unsupported.

---

## 5. View 2: Recordings, Multi-Cam Timeline & Export (`/recordings`)

**Primary Job:** Scrub 24-hour recording history across one or all cameras (localized from UTC), understand every gap (`Offline`, `Paused for App`, `USB Offline`), watch multi-clip incidents continuously without manual next-clip tapping, lock important clips, and export continuous ranges or ZIP bundles.

### 5.1 Desktop View (`1440px`)

```text
Recordings                                                        [UTC+05:30 Local]  [48 Clips · 264 MB]
──────────────────────────────────────────────────────────────────────────────────────────────────────────
Filter Bar:  [All Cameras ▾]   [◀] [ 2026-12-03 ] [▶]   [All | Locked Only]   [🔍 Jump to HH:MM]

Timeline Strip   Zoom: [ 24h | 6h | 1h ]   Hover/Touch Scrub Tooltip: [ Cam 1 · 14:03:00 · HD · 24.1 MB ]
Cam 1  00h       04h       08h       12h       16h       20h       24h
       ├─────────██████████▓▓███████░░░░█████──████████████████──────┤
Cam 2  ├─────────███████████████████░░░░░░░░░──████████████████──────┤
  Legend: █ SD Recorded  █ HD Recorded  ▓ Paused (App)  ░ Cam Offline  ─ No Data

Clip Table (.ui-panel):
[ ]  Camera   Local Start–End (UTC Stored)   Stream    Dur     Size      Status        Actions
──────────────────────────────────────────────────────────────────────────────────────────────────────────
[✓]  Cam 1    14:00:00 – 14:03:00            SD H.265  03:00   5.4 MB    [🔒 Locked]   [▶ Play] [🔓] [⬇] [🗑]
[✓]  Cam 1    14:03:00 – 14:06:00            HD H.265  03:00  24.1 MB    —             [▶ Play] [🔒] [⬇] [🗑]

Sticky Multi-Select Action Bar (appears when >= 1 clip checked or Range active):
  2 selected (29.5 MB)     [Export Time Range (.mp4)]   [Download ZIP]   [Lock]   [Delete]
```

### 5.2 Mobile View (`390px`) & Seamless Playback
- **Multi-Camera Correlation (`[All Cameras ▾]`):** Selecting `All Cameras` stacks compact synchronized timeline lanes for Cam 1 and Cam 2 so you can spot simultaneous events at a glance, or filter down to a single camera.
- **Timeline Zoom & Touch Scrub (`[ 24h | 6h | 1h ]`):** At `24h` on a `390px` viewport, a 3-minute clip is `$0.27\text{ px/min}$` (`< 1 px`). Zoom pills plus an interactive touch/hover scrub tooltip (showing exact local time, camera, and clip/gap status) make tapping individual 3-minute clips effortless on a phone.
- **Mobile Clip Cards (`md:hidden`):** `.ui-list-group` cards with `44×44px` selection hit boxes, `tabular-nums` timestamps, `HD`/`SD` + Lock tags, and a sticky selection bar docked cleanly above the Mobile Bottom Tab Bar (`pb-safe`).
- **Inline VOD Player `.ui-sheet` with Seamless Auto-Advance:**
  - Includes an **`Auto-Play Next Clip`** toggle (**ON by default**) so consecutive 3-minute segments play continuously like one unbroken recording without manual tapping.
  - Backed by HTTP `206` Range (`/api/recordings/{id}/stream`) with automatic `?compat=h264` fallback, `[0.5x | 1x | 2x | 4x]` speed bar, `[← Prev]` / `[Next →]`, `[🔒 Lock / Unlock]`, `[⬇ Download MP4]`, and keyboard shortcuts (`Space` play/pause, `←`/`→` `5s` seek, `Esc` close).

---

## 6. View 3: Telemetry & System Health (`/telemetry`)

Directly modeled on `MKV-Forge`'s **Hairline-Divided KPI Strip + Host Metrics Strip + Clean SVG Charts + Event Stream**:

### 6.1 Desktop View (`1440px`)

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

### 6.2 Mobile View (`390px`)
- KPI Strip collapses cleanly to `2×2` hairline grid (all `tabular-nums`, readable `>= 11px` labels), Host Engine Strip wraps cleanly (`flex-wrap`), charts stack (`grid-cols-1`), and Event/Audit rows render as stacked cards with badge pills.

---

## 7. View 4: Add Camera & Unified Per-Camera Sheet

1. **Add Camera Sheet (`+ Add Camera`):**
   - Clean `.ui-segmented` source switcher:
     - **`Import TrueCloud`:** One-time `openapi-dualstack.dvr163.com` `list_v3` discovery (*"Your TrueCloud password is never saved on this server"*).
     - **`Scan Local LAN`:** Runs `POST /api/cameras/discover-lan` (`3.0s` concurrent `ONVIF WS-Discovery` on `UDP 3702` + `SOUP v1.1` on `UDP 9014/9015`), listing discovered LAN cameras with 1-tap `+ Add`.
     - **`Manual Setup`:** Driver selector (`TrueCloud KP2P Cloud` | `Local KP2P LAN` | `ONVIF` | `Generic RTSP`) dynamically displaying only required fields + **`Test Stream`** probe (`ffprobe` 5s timeout).
2. **Unified Per-Camera Sheet (`⚙` on Tile — Eliminates Split-Menu Hunting):**
   - Clicking `⚙` on any camera tile (or selecting a camera in Settings → Cameras & Recording) opens **one unified `.ui-sheet`** with a top quick-action strip (`[⏸ Pause 15m (App)]`, `[📷 Snapshot]`, `[↻ Retry Now]`) and a 2-tab `.ui-segmented` switcher:
     - **Tab 1 — `NVR & Stream`:** `Camera Enabled` toggle, `Show Widget on Live Home` toggle, Display Name, Default Stream (`Sub SD` / `Main HD`), `15m` HD Auto-Revert timer (`wan_4g`), Monthly 4G GB Cap (`wan_4g`), Per-Camera Display Timezone, Custom Segment Duration & Retention Days overrides, and **`Delete Camera…`**.
     - **Tab 2 — `Camera Hardware` (`IPCam 2.1.0` / `ONVIF`):** Dynamically gated by `CapabilitySet` (with `res=-70` fields cleanly hidden; `NullHardwareController` shows NVR-only note for generic RTSP):
       - **Device & Network:** Model, Firmware, LTE/SIM Info (`LteModuleDetail`), `V2.System.NetworkMode` (**Warning banner before switching `Lte` camera to `Wifi`**), Power Frequency (`50Hz/60Hz`).
       - **Night Vision & Lights:** `IRCutFilterMode` (`smart` / `auto` / `ir` / `color`), `LedEnabled`, `V2.Stat.Light` / `AlarmLight`.
       - **Audio & OSD:** Camera Mic/Speaker volumes + NVR-side `record_audio` toggle; OSD Title text & toggle; Motion Detection toggle & sensitivity.
       - **TF / MicroSD Card (`sdCard: true`):** Free/Total status, Recording toggle, **`Format TF Card…`** (typed confirmation modal).
       - **Danger Zone & Raw JSON:** Confirmed **`Reboot Camera…`**, **`Factory Reset Camera…`**, and a collapsed **`▸ Advanced Raw JSON Inspector`** (gated behind Admin toggle; every write records an `audit_log` entry).
   - **Desktop vs. Mobile:** Right/Centered `.ui-sheet` (`max-w-2xl`) on Desktop; bottom-docked scrollable `.ui-sheet` (`max-h-[92dvh] pb-safe-modal`) on Mobile.

---

## 8. View 5: `MKV-Forge`-Style Full-Screen Settings Popup

Triggered from the **Gear (`⚙`) button** anywhere in the app (`settingsModalOpen`), with an instant **Filter Settings** search bar at the top:

### 8.1 Desktop Layout (`md:` `>= 768px` — iPadOS Split Settings)

```text
┌─────────────────────────────────────────────────────────────────────────────────────────────────┐
│ [⚙] Settings                                        [ 🔍 Filter settings... ]               [✕] │
│     Appearance, live player defaults, retention policies, USB storage & alerts                  │
├──────────────────────────────┬──────────────────────────────────────────────────────────────────┤
│ LEFT CATEGORY RAIL (w-72)    │ RIGHT ACTIVE SECTION PANE (max-w-3xl)                            │
│                              │                                                                  │
│ GENERAL & DISPLAY            │ Appearance & Player                                              │
│ ┌──────────────────────────┐ │ Theme mode, accent color, font scale & timezone.                 │
│ │▍[🖥] Appearance & Player›│ │                                                                  │
│ │ [👤] Account & Security ›│ │ ┌──────────────────────────────────────────────────────────────┐ │
│ └──────────────────────────┘ │ │ Theme Mode                 [ Dark | Light | System ]         │ │
│                              │ ├──────────────────────────────────────────────────────────────┤ │
│ CAMERAS & RECORDING          │ │ Accent Color                                                 │ │
│ ┌──────────────────────────┐ │ │ [●Blue] [●Indigo] [●Emerald] [●Violet] [●Rose] [●Amber]      │ │
│ │ [📷] Cameras Fleet      ›│ │ ├──────────────────────────────────────────────────────────────┤ │
│ │ [🎞] Recording & Storage›│ │ │ Font Size Scale             [100% (Default)]                 │ │
│ └──────────────────────────┘ │ │ A− ━━━━━━━━●━━━━━━━━ A+                                      │ │
│                              │ ├──────────────────────────────────────────────────────────────┤ │
│ SYSTEM & ALERTS              │ │ Global Display Timezone    [ Asia/Kolkata (UTC+05:30) ▾ ]    │ │
│ ┌──────────────────────────┐ │ └──────────────────────────────────────────────────────────────┘ │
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

### 8.2 Mobile Layout (`< md` — 5 Flat iOS Inset Grouped Sections)

```text
┌──────────────────────────────────────────────┐
│ [⚙] Settings                             [✕] │
│ [ 🔍 Filter settings...                    ] │
├──────────────────────────────────────────────┤
│ APPEARANCE & PLAYER (Expanded iOS Group)     │
│ ┌──────────────────────────────────────────┐ │
│ │ Theme Mode         [Dark|Light|System]   │ │
│ │ Accent Color       [●] [●] [●] (3×2 grid)│ │
│ │ Font Scale (100%)  A− ━━━━●━━━━ A+       │ │
│ │ Timezone           [Asia/Kolkata ▾]      │ │
│ │ Reset Home Widgets [Restore All / Reset] │ │
│ └──────────────────────────────────────────┘ │
│                                              │
│ ACCOUNT & SECURITY (Expanded iOS Group)      │
│ ┌──────────────────────────────────────────┐ │
│ │ Active Role        Admin (@manoj)        │ │
│ │ Change Password / Manage Viewer Users  › │ │
│ │ API Keys                               › │ │
│ └──────────────────────────────────────────┘ │
│                                              │
│ CAMERAS & RECORDING (Expanded iOS Group)     │
│ ┌──────────────────────────────────────────┐ │
│ │ Cam 1 · Front Gate  [4G · SD]  [Shown] › │ │  ← Opens Unified Per-Camera Sheet
│ │ Cam 2 · Yard Gate   [4G · SD]  [Hidden]› │ │
│ │ + Add Camera / Import / Scan LAN       › │ │
│ │ Segment Duration   [ 3 min (180s) ▾ ]    │ │
│ │ Retention Window   [ 7 days ▾ ]          │ │
│ │ Min Free Floor     [ 10 GB ]             │ │
│ └──────────────────────────────────────────┘ │
│                                              │
│ USB STORAGE & ALERTS (Expanded iOS Group)    │
│ ┌──────────────────────────────────────────┐ │
│ │ USB Drive (/storage)   ● ext4 · 312 GB   │ │
│ │ Webhook Alerts & Dead-Man Ping         › │ │
│ └──────────────────────────────────────────┘ │
│                                              │
│ DIAGNOSTICS & ABOUT (2 Collapsible Rows)     │
│ ┌──────────────────────────────────────────┐ │
│ │ [📜] Logs, Config Backup & Audit     [⌄] │ │
│ │ [ℹ]  About & Legal Terms             [⌄] │ │
│ └──────────────────────────────────────────┘ │
└──────────────────────────────────────────────┘
```

### 8.3 Complete Settings Inventory

| Group | Controls & Data Bound |
| :--- | :--- |
| **Appearance & Player** | Theme Mode (`Dark`/`Light`/`System`), 6 WCAG-AA Accents (`Blue`, `Indigo`, `Emerald`, `Violet`, `Rose`, `Amber`), Font Scale (`85%–125%` + Reset), Global Display Timezone, Default Stream (`Sub SD` / `Main HD`), HD Auto-Revert Minutes (`15m`), Browser H.264 Compat Preference, **`Reset Home Widget Layout`** |
| **Account & Security** | Active Account (`Admin`/`Viewer`), Change Password (`Argon2id`), Create/Remove Viewer Users, Bearer API Key Management |
| **Cameras & Recording** | Camera list with Home Widget visibility badge (opens Unified Per-Camera Sheet), `+ Add Camera` / `Import TrueCloud` / `Scan Local LAN`, Global Segment Duration (`30s–3600s`), Crash-Safe `fMP4` badge, Record Audio Default, Rolling Retention (`1–365` days, default `7d`), Max Storage Cap (`GB`), Min Free Disk Floor (`10 GB`), Locked Clip Quota (`25%`), `[Run Reconcile Now]` |
| **USB Storage & Alerts** | USB Drive Mount Status (`/storage`, `ext4` check, `.nvr_usb_mounted` sentinel, `rw`/`ro` flag), Control DB (`/app/data/nvr.db` internal SSD size), `[Vacuum DB / Prune Compat Cache]`, Webhook Provider (`ntfy.sh` / Discord / Telegram / Home Assistant / Generic JSON), Alert Triggers (`camera_offline > 5m`, `no_segment_closed_2x`, `usb_offline`, `remount_ro`, `4g_cap_reached`, `pts_drift`), Dead-Man Heartbeat URL (`60s`), `[Send Test Webhook]` |
| **Diagnostics & About** | Export/Import Configuration JSON (with masked/optional secrets), Audit Log Export, Live Recorder Log Tail Viewer, Version (`v1.0.0`), GitHub Repository & Releases links, MIT License, Development Transparency & Zero-Liability Terms |

---

## 9. Phase 3 Verification & Sign-Off Checklist

- [ ] **Responsive Breakpoints:** Verified at `1440px` desktop and `390px` mobile across Dark & Light modes, all 6 accents, and `85%–125%` font scales with zero horizontal overflow, zero `text-[10px]`, and zero Unicode emojis in production UI markup.
- [ ] **Live Widget System:** Verified drag-to-resize and `[↔]` snap (`compact` / `standard` / `wide`), `0 ms` CSS in-place `[⛶]` Maximize/Restore without WebRTC reconnect, `[✕]` Close/Hide (`RTCPeerConnection` teardown + `[Undo]` toast + restore via `[Widgets ▾]` & Settings), all-widgets-closed empty state, and `localStorage` persistence across reloads.
- [ ] **Native Mobile & A11y Polish:** Verified `manifest.json` standalone PWA tags, `pb-safe` sticky bottom tab bar & sheets, `>= 44×44px` touch targets, `10×` long camera names (`min-w-0 truncate`), default-muted single-focus WebRTC audio, `24h | 6h | 1h` mobile timeline zoom, default-ON VOD auto-advance, and `Esc` / `Space` / `←` / `→` keyboard shortcuts.