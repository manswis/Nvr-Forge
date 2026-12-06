/**
 * Centralized frontend constants for NVR-Forge.
 *
 * Architectural Layer: Configuration (Zero Magic Numbers).
 * Every timing interval, storage key, accent token, touch-target bound, and
 * widget snap rule lives exclusively in this module.
 */
(function attachConstants(root) {
  "use strict";

  const NVR_CONSTANTS = Object.freeze({
    STORAGE_KEYS: Object.freeze({
      THEME_MODE: "nvr_theme_mode",
      ACCENT: "nvr_accent",
      FONT_SCALE: "nvr_font_scale",
      LIVE_LAYOUT: "nvr_live_layout_v1",
      COMPAT_H264_PREF: "nvr_prefer_h264_compat",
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

    TIMINGS_MS: Object.freeze({
      HEALTH_POLL: 10000,
      COUNTDOWN_TICK: 1000,
      HUD_AUTO_HIDE: 3500,
      TOAST_TTL: 5000,
      SSE_RECONNECT_INITIAL: 1500,
      SSE_RECONNECT_MAX: 15000,
      WEBRTC_ICE_GATHER_WAIT: 1200,
    }),

    ROUTES: Object.freeze({
      LIVE: "live",
      RECORDINGS: "recordings",
      TELEMETRY: "telemetry",
    }),

    BYTES_PER_KB: 1024,
    BYTES_PER_MB: 1024 * 1024,
    BYTES_PER_GB: 1024 * 1024 * 1024,
    SECONDS_PER_MINUTE: 60,
  });

  root.NVR_CONSTANTS = NVR_CONSTANTS;
})(typeof window !== "undefined" ? window : globalThis);
