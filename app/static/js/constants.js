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
      RECORDINGS_LANES_PREF: "nvr_rec_lanes_pref_v1",
      RECORDINGS_SKIP_GAPS: "nvr_rec_skip_gaps",
      RECORDINGS_SPEED: "nvr_rec_speed",
      RECORDINGS_SYNC_MODE: "nvr_rec_sync_mode",
      RECORDINGS_SYNC_LIMIT: "nvr_rec_sync_limit",
      DISPLAY_TIMEZONE_OVERRIDE: "nvr_display_timezone_override",
    }),

    THEME_MODES: Object.freeze(["light", "dark", "system"]),
    DEFAULT_THEME_MODE: "system",
    DEFAULT_ACCENT: "blue",

    ACCENTS: Object.freeze([
      Object.freeze({ id: "blue", label: "Blue", swatch: "#3B82F6", darkSwatch: "#3B82F6", lightSwatch: "#1D4ED8" }),
      Object.freeze({ id: "indigo", label: "Indigo", swatch: "#818CF8", darkSwatch: "#818CF8", lightSwatch: "#4338CA" }),
      Object.freeze({ id: "emerald", label: "Emerald", swatch: "#34D399", darkSwatch: "#34D399", lightSwatch: "#047857" }),
      Object.freeze({ id: "violet", label: "Violet", swatch: "#C084FC", darkSwatch: "#C084FC", lightSwatch: "#6D28D9" }),
      Object.freeze({ id: "rose", label: "Rose", swatch: "#FB7185", darkSwatch: "#FB7185", lightSwatch: "#BE123C" }),
      Object.freeze({ id: "amber", label: "Amber", swatch: "#F59E0B", darkSwatch: "#F59E0B", lightSwatch: "#92400E" }),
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
      MIN_PCT: 90,
      MAX_PCT: 150,
      DEFAULT_PCT: 100,
      STEP_PCT: 5,
      STEPS: Object.freeze([90, 100, 110, 125, 150]),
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
    LIVE_TILE: Object.freeze({
      PAN_DRAG_THRESHOLD_PX: 6,
      PINNED_VISUAL_STATES: Object.freeze([
        "paused",
        "disabled",
        "idle",
        "waking",
        "busy",
        "wake_timeout",
        "offline",
      ]),
      PINNED_RECORDING_STATES: Object.freeze(["fault"]),
    }),

    LIVE_GRID: Object.freeze({
      MODE_AUTO: "auto",
      MODE_MANUAL: "manual",
      GAP_PX: 16,
      ASPECT_RATIO: 16 / 9,
      MIN_TILE_W: 320,
      COMPACT_TILE_W: 400,
      STAGE_PAD_X: 40,
      VIEWPORT_CHROME_RESERVE_PX: 165,
    }),

    LIVE_FAULT_COPY: Object.freeze({
      busy: Object.freeze({
        tone: "warn",
        title: "Camera in use",
        hint: "Close the TrueCloud app, then retry.",
      }),
      wake_timeout: Object.freeze({
        tone: "error",
        title: "Camera didn't respond",
        hint: "No reply after 8 seconds. Check power and signal.",
      }),
      offline: Object.freeze({
        tone: "error",
        title: "Camera offline",
        hint: "Retrying automatically.",
      }),
      live: Object.freeze({
        tone: "error",
        title: "Recording stalled",
        hint: "Video is live, but clips are not saving to USB.",
      }),
      fallback: Object.freeze({
        tone: "error",
        title: "Not recording",
        hint: "Check the camera.",
      }),
    }),

    TIMINGS_MS: Object.freeze({
      HEALTH_POLL: 10000,
      COUNTDOWN_TICK: 1000,
      HUD_AUTO_HIDE: 3000,
      TILE_INFO_AUTO_HIDE: 5000,
      RETRY_COOLDOWN: 10000,
      ATTN_SHOW_DEBOUNCE: 3000,
      ATTN_CLEAR_DEBOUNCE: 10000,
      STALE_TELEMETRY: 15000,
      TILE_HIGHLIGHT: 2200,
      TOAST_TTL: 5000,
      SSE_RECONNECT_INITIAL: 1500,
      SSE_RECONNECT_MAX: 15000,
      WEBRTC_ICE_GATHER_WAIT: 350,
      WEBRTC_ICE_SETTLE_AFTER_CANDIDATE: 80,
      FRAME_CAPTURE_DELAY: 350,
      SCHEDULE_VALIDATE_DEBOUNCE: 150,
    }),

    RECORDING_MODES: Object.freeze([
      Object.freeze({ id: "live_only", label: "Live Only" }),
      Object.freeze({ id: "continuous", label: "24/7" }),
      Object.freeze({ id: "scheduled", label: "Scheduled" }),
    ]),

    SCHEDULE: Object.freeze({
      SLOT_MIN: 5,
      MINUTES_PER_DAY: 1440,
      MINUTES_PER_HOUR: 60,
      NOON_HOUR: 12,
      MAX_INTERVALS: 16,
      DEFAULT_START_MIN: 540,
      DEFAULT_END_MIN: 1020,
      DEFAULT_DAYS: Object.freeze([0, 1, 2, 3, 4, 5, 6]),
      DEFAULT_KIND: "continuous",
      WEEKDAYS: Object.freeze([
        Object.freeze({ id: 0, short: "M", label: "Mon" }),
        Object.freeze({ id: 1, short: "T", label: "Tue" }),
        Object.freeze({ id: 2, short: "W", label: "Wed" }),
        Object.freeze({ id: 3, short: "T", label: "Thu" }),
        Object.freeze({ id: 4, short: "F", label: "Fri" }),
        Object.freeze({ id: 5, short: "S", label: "Sat" }),
        Object.freeze({ id: 6, short: "S", label: "Sun" }),
      ]),
      HOURS_12: Object.freeze([12, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11]),
      HOURS_24: Object.freeze([
        0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11,
        12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23,
      ]),
      MINUTES_5: Object.freeze([0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55]),
      DAY_PRESETS: Object.freeze([
        Object.freeze({ id: "everyday", label: "Every Day", days: Object.freeze([0, 1, 2, 3, 4, 5, 6]) }),
        Object.freeze({ id: "weekdays", label: "Weekdays", days: Object.freeze([0, 1, 2, 3, 4]) }),
        Object.freeze({ id: "weekends", label: "Weekends", days: Object.freeze([5, 6]) }),
      ]),
      TIME_PRESETS: Object.freeze([
        Object.freeze({ id: "work", label: "Work 9A-5P", start_min: 540, end_min: 1020 }),
        Object.freeze({ id: "daytime", label: "Day 6A-6P", start_min: 360, end_min: 1080 }),
        Object.freeze({ id: "evening", label: "Eve 6P-12A", start_min: 1080, end_min: 1440 }),
        Object.freeze({ id: "night", label: "Night 10P-6A (+1d)", start_min: 1320, end_min: 360 }),
      ]),
      FALLBACK_INTERVAL_CANDIDATES: Object.freeze([
        Object.freeze({ start_min: 540, end_min: 1020 }),
        Object.freeze({ start_min: 1320, end_min: 360 }),
        Object.freeze({ start_min: 1020, end_min: 1320 }),
        Object.freeze({ start_min: 360, end_min: 540 }),
      ]),
      GAP_MIN_MS: 15000,
      GAP_EVENT_MATCH_WINDOW_MS: 180000,
      EXPECTED_GAP_EVENT_TYPES: Object.freeze([
        "camera_disabled",
        "mode_live_only",
        "schedule_window_end",
        "paused_for_app",
      ]),
      EXPECTED_GAP_LABELS: Object.freeze({
        camera_disabled: "Camera Disabled",
        mode_live_only: "Live Only Mode",
        schedule_window_end: "Scheduled Idle",
        paused_for_app: "Paused (App)",
      }),
      MISSED_GAP_EVENT_TYPES: Object.freeze([
        "schedule_missed_busy",
        "schedule_missed_offline",
      ]),
    }),

    ROUTES: Object.freeze({
      LIVE: "live",
      RECORDINGS: "recordings",
      TELEMETRY: "telemetry",
    }),

    TIMELINE: Object.freeze({
      ZOOM_HOURS: Object.freeze([24, 6, 1]),
      ZOOM_PRESETS_MIN: Object.freeze([1440, 360, 60, 15]),
      ZOOM_LABELS: Object.freeze({
        "1440": "24h",
        "360": "6h",
        "60": "1h",
        "15": "15m",
      }),
      DEFAULT_ZOOM_HOURS: 24,
      DEFAULT_ZOOM_MIN: 1440,
      MIN_ZOOM_SPAN_MS: 5 * 60 * 1000,
      HOURS_PER_DAY: 24,
      MINUTES_PER_DAY: 1440,
      SECONDS_PER_DAY: 86400,
      MS_PER_MINUTE: 60000,
      MS_PER_HOUR: 3600000,
      MS_PER_DAY: 86400000,
      MIN_BLOCK_WIDTH_PCT: 0.35,
      TICKS_24H: 6,
      TICKS_6H: 6,
      TICKS_1H: 4,
      TICKS_15M: 5,
      LANE_HEIGHT_NORMAL_PX: 44,
      LANE_HEIGHT_COMPACT_PX: 28,
      COMPACT_LANE_THRESHOLD: 4,
      MAX_DEFAULT_LANES: 4,
      MOBILE_BREAKPOINT_PX: 640,
      SEARCH_CAM_THRESHOLD: 6,
      DEFAULT_RANGE_HALF_SPAN_SEC: 300,
      LIST_PAGE_SIZE: 50,
      HATCH_STEP_PX: 8,
      MIN_SEGMENT_DRAW_PX: 2,
      HANDLE_HIT_RADIUS_PX: 12,
      GAP_TOLERANCE_MS: 1500,
      HOVER_CLAMP_PAD_PX: 90,
    }),

    RECORDINGS_PLAYER: Object.freeze({
      SPEEDS: Object.freeze([0.5, 1, 2, 4]),
      DEFAULT_SPEED: 1,
      SEEK_STEP_SEC: 5,
      SEEK_COARSE_STEP_SEC: 30,
      SKIP_BUTTON_SEC: 10,
      FRAME_STEP_SEC: 1 / 15,
      PRELOAD_MIN_SEC: 8,
      PRELOAD_RATE_MULTIPLIER: 3,
      BOUNDARY_LOOKAHEAD_SEC: 0.08,
      SKIP_GAP_NOTICE_MS: 4500,
      STALL_GUARD_MS: 8000,
      SNAPSHOT_JPEG_QUALITY: 0.92,
      MAX_SYNC_VIDEO_TILES: 4,
      SYNC_GRID_LIMITS: Object.freeze([2, 4, 6, 9]),
      SYNC_DRIFT_INTERVAL_MS: 500,
      SYNC_DRIFT_THRESHOLD_MS: 750,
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
      IR_MODES: Object.freeze(["smart", "ir", "light", "daylight", "night"]),
      POWER_FREQS: Object.freeze([0, 50, 60]),
      NETWORK_MODES: Object.freeze(["Auto", "Wifi", "Gsm"]),
      LIGHT_ON_DURATION_SEC: 600,
      CONFIRM_WORDS: Object.freeze({
        FORMAT_TF: "FORMAT",
        DELETE_CAMERA: "DELETE",
      }),
    }),

    HARDWARE: Object.freeze({
      ALERTS_SUBTITLE: "Camera alerts are independent of NVR recording.",
      ALERTS_DISABLED_FOOTER: "Turn on motion detection to configure alerts and deterrence.",
      UNSUPPORTED_FW_FALLBACK:
        "This firmware version is read-only. Hardware edits are not supported yet.",
      NEVER_PROBED_CTA: "Load hardware settings from camera",
      MOTION_GATE_FIELD: "alarm.motion_enabled",
      MOTION_DEPENDENT_FIELDS: Object.freeze([
        "alarm.sensitivity",
        "alarm.humanoid_enabled",
        "alarm.siren_enabled",
        "mode.alarm_volume",
        "alarm.siren_duration_sec",
        "alarm.white_light_enabled",
        "alarm.white_light_duration_sec",
      ]),
      RELATIVE_TIME_SEC: Object.freeze({
        MINUTE: 60,
        HOUR: 3600,
        DAY: 86400,
      }),
      FIELD_LABEL_OVERRIDES: Object.freeze({
        "alarm.motion_enabled": "Motion detection",
        "alarm.sensitivity": "Sensitivity",
        "alarm.humanoid_enabled": "Humanoid detection",
        "alarm.siren_enabled": "Siren",
        "mode.alarm_volume": "Siren volume",
        "alarm.siren_duration_sec": "Siren duration",
        "alarm.white_light_enabled": "White light",
        "alarm.white_light_duration_sec": "White light duration",
        "mode.ir_cut_filter": "Night vision",
        "mode.speaker_volume": "Speaker volume",
        "mode.mic_volume": "Microphone volume",
        "video.flip_enabled": "Flip vertically",
        "video.mirror_enabled": "Mirror horizontally",
      }),
      DEFAULT_REBOOT_PAUSE_SEC: 60,
      DEFAULT_BUSY_RETRY_SEC: 5,
      CLOCK_DRIFT_WARN_SEC: 5.0,
      CLOCK_DRIFT_IN_SYNC_SEC: 0.5,
      BUSY_COOLDOWN_TICK_MS: 1000,
      RAW_INSPECT_SECTIONS: Object.freeze([
        "DeviceInfo",
        "CapabilitySet",
        "ModeSetting",
        "PromptSounds",
        "VideoManager",
        "SystemOperation",
        "TfcardManager",
        "Osd",
        "AlarmSetting",
        "V2",
        "ChannelStatus",
      ]),
      RAW_INSPECT_DEFAULT_SECTIONS: Object.freeze([
        "DeviceInfo",
        "ModeSetting",
        "AlarmSetting",
        "VideoManager",
      ]),
      FIELD_OPTION_ORDER: Object.freeze({
        "alarm.sensitivity": Object.freeze(["lowest", "low", "normal", "high", "highest"]),
        "alarm.siren_duration_sec": Object.freeze([10, 30, 60, 120]),
        "alarm.white_light_duration_sec": Object.freeze([10, 30, 60, 120]),
        "mode.ir_cut_filter": Object.freeze(["smart", "ir", "light", "daylight", "night"]),
        "system.power_frequency": Object.freeze([0, 50, 60]),
        "mode.convenient_setting": Object.freeze(["outside", "inside"]),
        "prompt.type": Object.freeze(["english", "chinese", "japanese"]),
      }),
      FIELD_OPTION_LABELS: Object.freeze({
        "alarm.sensitivity": Object.freeze({
          lowest: "Lowest",
          low: "Low",
          normal: "Normal (Recommended)",
          high: "High",
          highest: "Highest",
        }),
        "alarm.siren_duration_sec": Object.freeze({
          "10": "10 sec",
          "30": "30 sec",
          "60": "60 sec",
          "120": "120 sec",
        }),
        "alarm.white_light_duration_sec": Object.freeze({
          "10": "10 sec",
          "30": "30 sec",
          "60": "60 sec",
          "120": "120 sec",
        }),
        "mode.ir_cut_filter": Object.freeze({
          smart: "Smart Night Vision",
          ir: "Infrared (B&W)",
          light: "Full-Color Spotlight",
          daylight: "Daylight Only",
          night: "Night Mode",
        }),
        "system.power_frequency": Object.freeze({
          "0": "Auto",
          "50": "50 Hz",
          "60": "60 Hz",
        }),
        "mode.convenient_setting": Object.freeze({
          outside: "Outdoor",
          inside: "Indoor",
        }),
        "prompt.type": Object.freeze({
          english: "English",
          chinese: "Chinese",
          japanese: "Japanese",
        }),
      }),
      FIELD_PARENT_ENABLE: Object.freeze({
        "mode.alarm_volume": "alarm.siren_enabled",
        "alarm.siren_duration_sec": "alarm.siren_enabled",
        "alarm.white_light_duration_sec": "alarm.white_light_enabled",
      }),
      FIELD_DESCRIPTIONS: Object.freeze({
        "alarm.siren_enabled": "Sounds the camera's siren when motion is detected.",
        "alarm.white_light_enabled": "Flashes the camera spotlight when motion is detected.",
        "video.flip_enabled": "Flips camera video 180 degrees vertically without dropping the stream.",
        "video.mirror_enabled": "Mirrors camera video horizontally without dropping the stream.",
        "system.network_mode": "Read-only so remote cellular cameras cannot lose connection.",
      }),
      TF_STATUS_LABELS: Object.freeze({
        no_tfcard: "No MicroSD card inserted",
        normal: "Inserted & Healthy",
        formatting: "Formatting...",
        error: "Card Error",
        unknown: "Unknown",
      }),
      TF_NON_FORMATTABLE_STATUSES: Object.freeze(["no_tfcard", "unknown", "formatting", ""]),
      STATUS_META: Object.freeze({
        applied: Object.freeze({
          label: "Applied",
          cssClass: "ui-status-ok",
          defaultDetail: "Verified on camera",
        }),
        pending_reboot: Object.freeze({
          label: "Pending Reboot",
          cssClass: "ui-status-warn",
          defaultDetail: "Accepted. Will verify automatically after camera reboot.",
        }),
        verified_mismatch: Object.freeze({
          label: "Read-Back Mismatch",
          cssClass: "ui-status-warn",
          defaultDetail: "Camera coerced or ignored the requested value",
        }),
        unsupported: Object.freeze({
          label: "Unsupported",
          cssClass: "ui-status-muted",
          defaultDetail: "Camera firmware does not support this setting",
        }),
        busy: Object.freeze({
          label: "Camera Busy",
          cssClass: "ui-status-warn",
          defaultDetail: "Camera slot is busy. Wait briefly and retry.",
        }),
        paused: Object.freeze({
          label: "Paused (App)",
          cssClass: "ui-status-warn",
          defaultDetail: "Camera is yielded for the mobile app",
        }),
        offline: Object.freeze({
          label: "Offline",
          cssClass: "ui-status-error",
          defaultDetail: "Camera is offline or reconnecting",
        }),
        timeout: Object.freeze({
          label: "Timeout",
          cssClass: "ui-status-error",
          defaultDetail: "Camera did not reply within the RPC timeout window",
        }),
        rejected: Object.freeze({
          label: "Rejected",
          cssClass: "ui-status-error",
          defaultDetail: "Blocked by backend validation or safety policy",
        }),
      }),
    }),

    SETTINGS_SECTIONS: Object.freeze([
      Object.freeze({
        id: "general",
        label: "General",
        icon: "sliders",
        minRole: "viewer",
        keywords: "theme dark light system accent color text size font timezone audio sound player video compatibility layout widget",
      }),
      Object.freeze({
        id: "cameras",
        label: "Cameras",
        icon: "camera",
        minRole: "admin",
        keywords: "camera fleet truecloud rtsp provider account sync import unlink",
      }),
      Object.freeze({
        id: "recording",
        label: "Recording & Storage",
        icon: "drive",
        minRole: "admin",
        keywords: "recording segment duration retention days storage cap free floor disk usb locked clip reconcile estimate",
      }),
      Object.freeze({
        id: "notifications",
        label: "Notifications",
        icon: "bell",
        minRole: "admin",
        keywords: "webhook ntfy discord telegram home assistant alert delivery test",
      }),
      Object.freeze({
        id: "access",
        label: "Users & Access",
        icon: "person",
        minRole: "viewer",
        keywords: "account user admin viewer role password api key bearer token security auth",
      }),
      Object.freeze({
        id: "diagnostics",
        label: "Diagnostics",
        icon: "wrench",
        minRole: "admin",
        keywords: "diagnostics export config json backup version license health status advanced rpc inspector",
      }),
    ]),

    STORAGE_ESTIMATE: Object.freeze({
      BYTES_PER_DECIMAL_GB: 1e9,
      BITS_PER_BYTE: 8,
      SECONDS_PER_DAY: 86400,
      MIN_SEGMENT_SEC: 30,
      MAX_SEGMENT_SEC: 3600,
      MIN_RETENTION_DAYS: 1,
      MAX_RETENTION_DAYS: 365,
      MIN_CAP_GB: 1,
      MIN_FLOOR_GB: 1,
    }),

    TZ_POPOVER_MAX_RESULTS: 80,
    LOOPBACK_HOSTS: Object.freeze(["localhost", "127.0.0.1", "::1", "0.0.0.0"]),

    WEBHOOK_KINDS: Object.freeze([
      Object.freeze({ id: "ntfy", label: "ntfy.sh", placeholder: "https://ntfy.sh/your-topic" }),
      Object.freeze({ id: "discord", label: "Discord", placeholder: "https://discord.com/api/webhooks/..." }),
      Object.freeze({ id: "telegram", label: "Telegram", placeholder: "https://api.telegram.org/bot<token>/sendMessage" }),
      Object.freeze({
        id: "home_assistant",
        label: "Home Assistant",
        placeholder: "http://homeassistant.local:8123/api/webhook/...",
      }),
      Object.freeze({ id: "generic", label: "Generic JSON", placeholder: "https://example.com/webhook" }),
    ]),

    LOCK_QUOTA_POLICIES: Object.freeze([
      Object.freeze({ id: "alert_only", label: "Alert Only (Preserve Locked)" }),
      Object.freeze({ id: "oldest_locked_override", label: "Evict Oldest Locked Over Cap" }),
    ]),

    FALLBACK_TIMEZONES: Object.freeze([
      "UTC",
      "America/New_York",
      "America/Chicago",
      "America/Denver",
      "America/Los_Angeles",
      "Europe/London",
      "Europe/Berlin",
      "Asia/Dubai",
      "Asia/Kolkata",
      "Asia/Singapore",
      "Asia/Tokyo",
      "Australia/Sydney",
    ]),

    BYTES_PER_KB: 1024,
    BYTES_PER_MB: 1024 * 1024,
    BYTES_PER_GB: 1024 * 1024 * 1024,
    SECONDS_PER_MINUTE: 60,
  });

  root.NVR_CONSTANTS = NVR_CONSTANTS;
})(typeof window !== "undefined" ? window : globalThis);
