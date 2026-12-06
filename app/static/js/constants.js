/**
 * Centralized frontend constants for NVR-Forge.
 *
 * Architectural Layer: Configuration (Zero Magic Numbers).
 * Every timing interval, storage key, accent token, touch-target bound,
 * timeline zoom bound, chart geometry constant, and widget snap rule lives here.
 */
(function attachConstants(root) {
  "use strict";

  const DONUT_RADIUS = 44;

  const NVR_CONSTANTS = Object.freeze({
    STORAGE_KEYS: Object.freeze({
      THEME_MODE: "nvr_theme_mode",
      ACCENT: "nvr_accent",
      FONT_SCALE: "nvr_font_scale",
      LIVE_LAYOUT: "nvr_live_layout_v1",
      COMPAT_H264_PREF: "nvr_prefer_h264_compat",
      MULTI_AUDIO_PREF: "nvr_multi_audio_pref",
      VOD_AUTOPLAY_NEXT: "nvr_vod_autoplay_next",
    }),

    THEME_MODES: Object.freeze(["dark", "light", "system"]),
    DEFAULT_THEME_MODE: "system",
    DEFAULT_ACCENT: "blue",

    ACCENTS: Object.freeze([
      Object.freeze({ id: "blue", label: "Blue", swatch: "#3B82F6" }),
      Object.freeze({ id: "indigo", label: "Indigo", swatch: "#6366F1" }),
      Object.freeze({ id: "emerald", label: "Emerald", swatch: "#10B981" }),
      Object.freeze({ id: "violet", label: "Violet", swatch: "#8B5CF6" }),
      Object.freeze({ id: "rose", label: "Rose", swatch: "#F43F5E" }),
      Object.freeze({ id: "amber", label: "Amber", swatch: "#D97706" }),
    ]),

    CHART_PALETTE: Object.freeze([
      "#3B82F6",
      "#10B981",
      "#8B5CF6",
      "#D97706",
      "#F43F5E",
      "#6366F1",
    ]),

    FONT_SCALE: Object.freeze({
      MIN_PCT: 85,
      MAX_PCT: 125,
      DEFAULT_PCT: 100,
      STEP_PCT: 5,
    }),

    WIDGET_SPANS: Object.freeze({
      COMPACT: "compact",
      STANDARD: "standard",
      WIDE: "wide",
    }),

    WIDGET_SPAN_ORDER: Object.freeze(["compact", "standard", "wide"]),
    WIDGET_SPAN_CYCLE: Object.freeze({
      standard: "wide",
      wide: "compact",
      compact: "standard",
    }),
    WIDGET_SPAN_CLASSES: Object.freeze({
      compact: "col-span-1 md:col-span-4",
      standard: "col-span-1 md:col-span-6",
      wide: "col-span-1 md:col-span-12",
    }),
    WIDGET_SPAN_LABELS: Object.freeze({
      compact: "1/3",
      standard: "1/2",
      wide: "Full",
    }),

    RESIZE_DRAG_THRESHOLD_PX: 80,
    MIN_TOUCH_TARGET_PX: 44,
    PAUSE_APP_DEFAULT_MIN: 15,
    AUTO_REVERT_DEFAULT_MIN: 15,
    LIVE_ZOOM_LEVELS: Object.freeze([1, 2, 4, 10]),
    LIVE_DEFAULT_ZOOM: 1,

    TIMINGS_MS: Object.freeze({
      HEALTH_POLL: 10000,
      COUNTDOWN_TICK: 1000,
      HUD_AUTO_HIDE: 3500,
      TOAST_TTL: 5000,
      SSE_RECONNECT_INITIAL: 1500,
      SSE_RECONNECT_MAX: 15000,
      WEBRTC_ICE_GATHER_WAIT: 350,
      WEBRTC_ICE_SETTLE_AFTER_CANDIDATE: 80,
      FRAME_CAPTURE_DELAY: 350,
    }),

    ROUTES: Object.freeze({
      LIVE: "live",
      RECORDINGS: "recordings",
      TELEMETRY: "telemetry",
    }),

    TIMELINE: Object.freeze({
      ZOOM_HOURS: Object.freeze([24, 6, 1]),
      DEFAULT_ZOOM_HOURS: 24,
      HOURS_PER_DAY: 24,
      SECONDS_PER_DAY: 86400,
      MS_PER_HOUR: 3600000,
      MS_PER_DAY: 86400000,
      MIN_BLOCK_WIDTH_PCT: 0.35,
      TICKS_24H: 6,
      TICKS_6H: 6,
      TICKS_1H: 4,
    }),

    VOD: Object.freeze({
      SPEEDS: Object.freeze([0.5, 1, 2, 4]),
      DEFAULT_SPEED: 1,
      SEEK_STEP_SEC: 5,
    }),

    TELEMETRY: Object.freeze({
      TABS: Object.freeze([
        Object.freeze({ id: "events", label: "System Events" }),
        Object.freeze({ id: "audit", label: "Admin Audit Log" }),
        Object.freeze({ id: "workers", label: "Recorder Workers" }),
      ]),
      ANALYTICS_DAYS: 14,
      EVENTS_LIMIT: 150,
      AUDIT_LIMIT: 150,
      DONUT_RADIUS,
      DONUT_CIRCUMFERENCE: Number((2 * Math.PI * DONUT_RADIUS).toFixed(2)),
      MIN_BAR_HEIGHT_PCT: 4,
      ESTIMATED_4G_SD_GB_PER_MONTH: 78,
      ESTIMATED_4G_HD_GB_PER_MONTH: 350,
    }),

    CAMERA_SHEET_TABS: Object.freeze([
      Object.freeze({ id: "nvr", label: "NVR & Stream" }),
      Object.freeze({ id: "hardware", label: "Camera Hardware" }),
    ]),

    IPCAM: Object.freeze({
      DEFAULT_SECTIONS: "DeviceInfo,VideoManager,Audio,MotionDetection,TfcardManager,Light,NetworkMode",
      IR_MODES: Object.freeze(["smart", "auto", "ir", "color"]),
      POWER_FREQS: Object.freeze([50, 60]),
      NETWORK_MODES: Object.freeze(["Lte", "Wifi", "Auto"]),
      LIGHT_ON_DURATION_SEC: 600,
      CONFIRM_WORDS: Object.freeze({
        FORMAT_TF: "FORMAT",
        FACTORY_RESET: "RESET",
        DELETE_CAMERA: "DELETE",
      }),
    }),

    SETTINGS_SECTIONS: Object.freeze([
      Object.freeze({
        id: "appearance",
        group: "GENERAL & DISPLAY",
        title: "Appearance & Player",
        description: "Theme mode, WCAG-AA accent, font scale, timezone & live layout",
        keywords: "theme dark light system accent color font size scale timezone h264 compat layout widget",
      }),
      Object.freeze({
        id: "account",
        group: "GENERAL & DISPLAY",
        title: "Account & Security",
        description: "Local admin/viewer accounts and Bearer API keys",
        keywords: "account user admin viewer role password api key bearer token security auth",
      }),
      Object.freeze({
        id: "cameras",
        group: "CAMERAS & RECORDING",
        title: "Cameras & Providers",
        description: "Configured cameras, widget visibility & TrueCloud account sync",
        keywords: "camera fleet truecloud rtsp provider sync import hardware add delete",
      }),
      Object.freeze({
        id: "recording",
        group: "CAMERAS & RECORDING",
        title: "Recording & Retention",
        description: "Segment duration, retention days, storage cap, lock policy & reconcile",
        keywords: "recording segment duration fmp4 retention days quota locked disk free reconcile",
      }),
      Object.freeze({
        id: "storage_alerts",
        group: "SYSTEM & ALERTS",
        title: "USB Storage & Alerts",
        description: "USB mount guard status, webhook notifications & raw RPC gate",
        keywords: "usb storage ext4 sentinel webhook ntfy discord telegram home assistant test raw rpc",
      }),
      Object.freeze({
        id: "diagnostics",
        group: "ABOUT & DIAGNOSTICS",
        title: "Diagnostics & About",
        description: "Sanitized configuration export, version & open-source notice",
        keywords: "diagnostics export config json backup version license about",
      }),
    ]),

    WEBHOOK_KINDS: Object.freeze([
      Object.freeze({ id: "ntfy", label: "ntfy.sh" }),
      Object.freeze({ id: "discord", label: "Discord" }),
      Object.freeze({ id: "telegram", label: "Telegram" }),
      Object.freeze({ id: "home_assistant", label: "Home Assistant" }),
      Object.freeze({ id: "generic", label: "Generic JSON" }),
    ]),

    LOCK_QUOTA_POLICIES: Object.freeze([
      Object.freeze({ id: "alert_only", label: "Alert Only (Preserve Locked)" }),
      Object.freeze({ id: "oldest_locked_override", label: "Evict Oldest Locked Over Cap" }),
    ]),

    BYTES_PER_KB: 1024,
    BYTES_PER_MB: 1024 * 1024,
    BYTES_PER_GB: 1024 * 1024 * 1024,
    SECONDS_PER_MINUTE: 60,
  });

  root.NVR_CONSTANTS = NVR_CONSTANTS;
})(typeof window !== "undefined" ? window : globalThis);
