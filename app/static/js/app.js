/**
 * Root Alpine.js shell controller coordinating Live Widgets, Recordings/VOD,
 * Telemetry Analytics, Unified Per-Camera Sheet, and Full Split Settings.
 *
 * Architectural Layer: UI Application Coordinator.
 * Invariant: Zero magic numbers (reads NVR_CONSTANTS), zero runtime CDN assumptions,
 * strict cleanup of WebRTC PeerConnections & SSE streams, and delegated pure domain logic.
 */
(function attachAppController(root) {
  "use strict";

  const C = root.NVR_CONSTANTS;
  const THEME = root.NVR_THEME;
  const API = root.NVR_API;
  const LAYOUT = root.NVR_LAYOUT;
  const PLAYER = root.NVR_PLAYER;
  const AUTH = root.NVR_AUTH;
  const REC = root.NVR_RECORDINGS;
  const REC_PLAYER = root.NVR_RECORDINGS_PLAYER;
  const REC_TL = root.NVR_RECORDINGS_TIMELINE;
  const REC_SYNC = root.NVR_RECORDINGS_SYNC;
  const CHARTS = root.NVR_CHARTS;
  const TEL = root.NVR_TELEMETRY;
  const TEL_CHARTS = root.NVR_TELEMETRY_CHARTS;
  const CFG = root.NVR_SETTINGS;
  const SCHED = root.NVR_SCHEDULE;
  const HW = root.NVR_HARDWARE;
  const LIVE = root.NVR_LIVE;

  /**
   * Format byte count into concise tabular-nums string (e.g. "312.4 GB" or "48 KB").
   * @param {number|null|undefined} bytes
   * @returns {string}
   */
  function formatBytes(bytes) {
    if (typeof bytes !== "number" || !Number.isFinite(bytes) || bytes < 0) {
      return "0 B";
    }
    if (bytes >= C.BYTES_PER_GB) {
      return `${(bytes / C.BYTES_PER_GB).toFixed(1)} GB`;
    }
    if (bytes >= C.BYTES_PER_MB) {
      return `${(bytes / C.BYTES_PER_MB).toFixed(1)} MB`;
    }
    if (bytes >= C.BYTES_PER_KB) {
      return `${Math.round(bytes / C.BYTES_PER_KB)} KB`;
    }
    return `${Math.round(bytes)} B`;
  }

  /**
   * Format remaining seconds into tabular MM:SS countdown.
   * @param {number} totalSec
   * @returns {string}
   */
  function formatCountdown(totalSec) {
    const safe = Math.max(0, Math.floor(totalSec));
    const mins = Math.floor(safe / C.SECONDS_PER_MINUTE);
    const secs = safe % C.SECONDS_PER_MINUTE;
    return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
  }

  /**
   * Determine initial route from window.location.pathname.
   * @returns {string}
   */
  function routeFromPathname() {
    if (typeof window === "undefined") {
      return C.ROUTES.LIVE;
    }
    const path = window.location.pathname;
    if (path.startsWith("/recordings")) {
      return C.ROUTES.RECORDINGS;
    }
    if (path.startsWith("/telemetry")) {
      return C.ROUTES.TELEMETRY;
    }
    return C.ROUTES.LIVE;
  }

  /**
   * Read persisted boolean preference safely from localStorage.
   * @param {string} key
   * @param {boolean} fallback
   * @returns {boolean}
   */
  function readBoolPref(key, fallback) {
    try {
      const val = root.localStorage.getItem(key);
      if (val === "true") return true;
      if (val === "false") return false;
      return fallback;
    } catch (_err) {
      return fallback;
    }
  }

  /**
   * Persist boolean preference safely into localStorage.
   * @param {string} key
   * @param {boolean} value
   */
  function writeBoolPref(key, value) {
    try {
      root.localStorage.setItem(key, value ? "true" : "false");
    } catch (_err) {
      // Ignore storage quota/private mode failures.
    }
  }

  /**
   * Read persisted JSON preference safely from localStorage.
   * @param {string} key
   * @param {any} fallback
   * @returns {any}
   */
  function readJsonPref(key, fallback) {
    try {
      const raw = root.localStorage.getItem(key);
      if (!raw) return fallback;
      const parsed = JSON.parse(raw);
      return parsed && typeof parsed === "object" ? parsed : fallback;
    } catch (_err) {
      return fallback;
    }
  }

  /**
   * Persist JSON preference safely into localStorage.
   * @param {string} key
   * @param {any} value
   */
  function writeJsonPref(key, value) {
    try {
      root.localStorage.setItem(key, JSON.stringify(value));
    } catch (_err) {
      // Ignore storage quota/private mode failures.
    }
  }

  /**
   * Create the Alpine.js root component state for NVR-Forge.
   * @returns {Record<string, any>}
   */
  function nvrApp() {
    const initialTheme = THEME.loadThemePreferences();
    const playerPool = new PLAYER.LivePlayerPool();
    const browserTz = AUTH.detectBrowserTimezone();
    const initial24h = SCHED.detect24HourLocale();

    return {
      C,
      accents: C.ACCENTS,
      ready: false,
      route: routeFromPathname(),
      theme: initialTheme,
      browserTimezone: browserTz,
      allTimezoneOptions: SCHED.listAllTimezones(browserTz),

      authStatus: {
        auth_mode: "local",
        needs_setup: false,
        authenticated: false,
        username: null,
        role: null,
        no_auth_warning: null,
      },
      authForm: AUTH.createAuthFormState(),

      health: {
        status: "ok",
        version: "0.1.0",
        storage_healthy: true,
        storage_reason: "ok",
        storage_fs_type: null,
        storage_free_bytes: null,
        recorder_connected: false,
        camera_count: 0,
        enabled_camera_count: 0,
        workers: {},
        camera_states: {},
        degraded_cameras: {},
      },

      globalSettings: {
        segment_sec: 180,
        retention_days: 7,
        max_storage_gb: 500,
        min_free_disk_gb: 10,
        lock_quota_policy: "alert_only",
        timezone: browserTz,
        enable_raw_rpc: false,
        webhook_kind: null,
        webhook_url_masked: "",
      },

      cameras: [],
      layout: { mode: C.LIVE_GRID.MODE_AUTO, order: [], widgets: {} },
      providerCatalog: [],

      // --- View 1: Live Widget States & Global Attention Engine ---
      telemetryLoaded: false,
      lastTelemetryAtMs: 0,
      faultSinceMap: {},
      storageFaultSinceMs: null,
      retryCooldowns: {},
      manualAwakeCameraIds: {},
      compactTiles: {},
      gridFit: { cols: 2, rows: 1, w: 680, h: 382 },
      attentionItems: [],
      attentionExpanded: false,
      _attnTimer: null,
      _wallObserver: null,
      _tileObserver: null,
      highlightedCameraId: null,
      draggingCameraId: null,
      dragOverCameraId: null,
      maximizedCameraId: null,
      unmutedCameraIds: [],
      allowMultiAudio: false,
      hevcSupported: PLAYER.supportsWebRtcHevc(),
      preferH264Compat: false,
      streamStates: {},
      lastFrames: {},
      lightStates: {},
      lightBusy: {},
      zoomLevelOptions: Array.from(C.LIVE_ZOOM_LEVELS),
      zoomLevels: {},
      zoomPan: {},
      zoomMenuCamId: null,
      tileInfoCamId: null,
      tileMoreCamId: null,
      tilePauseConfirmCamId: null,
      panningCamId: null,
      _panMoved: false,
      hudVisible: {},
      hudTimers: {},
      _tileInfoTimer: null,
      hdRevertDeadlines: {},
      nowMs: Date.now(),
      resizing: null,

      // --- View 2: Player-First Recordings & Scalable Multi-Cam Timeline ---
      recActiveCameraId: null,
      recDate: REC.todayInTimezone(browserTz),
      recFilterMode: "all",
      recViewMode: "player",
      recZoomMin: C.TIMELINE.DEFAULT_ZOOM_MIN,
      recFocusMs: null,
      recPreviewPlayheadMs: null,
      recHoverInfo: null,
      recCalendarOpen: false,
      recCalendarMonth: REC.todayInTimezone(browserTz).slice(0, 7),
      recFootageDays: [],
      recCamMenuOpen: false,
      recCamSearch: "",
      recLanesMenuOpen: false,
      recLanesPref: readJsonPref(C.STORAGE_KEYS.RECORDINGS_LANES_PREF, {
        preset: "default",
        customIds: [],
      }),
      recJumpOpen: false,
      recJumpInput: "",
      recLegendOpen: false,
      recLoading: false,
      recDayStartUtc: null,
      recDayEndUtc: null,
      recServerNowUtc: null,
      recIndexTotals: { clip_count: 0, total_bytes: 0, total_duration_sec: 0 },
      recIndexClips: [],
      recIndexGaps: [],
      recListPage: 1,
      recListClips: [],
      recCoverageMap: {},
      recSelectedIds: [],
      recRange: { active: false, startMs: 0, endMs: 0 },
      recDeleteModal: {
        open: false,
        startUtc: "",
        endUtc: "",
        snappedLabel: "",
        deletableCount: 0,
        skippedLockedCount: 0,
        totalDurationSec: 0,
        totalBytes: 0,
        busy: false,
        error: "",
        sourceMode: "range",
      },
      recSkippedGapNotice: "",
      recSrAnnouncement: "",
      _recSkipNoticeTimer: null,
      _recAbortCtrl: null,
      _recPlayer: null,
      _recLaneCleanups: [],
      _recResizeObs: null,
      _recHatchOffset: 0,
      _recHatchTimer: null,
      recSyncMode: readBoolPref(C.STORAGE_KEYS.RECORDINGS_SYNC_MODE, false),
      recSyncLimit: Number(
        readJsonPref(C.STORAGE_KEYS.RECORDINGS_SYNC_LIMIT, C.RECORDINGS_PLAYER.MAX_SYNC_VIDEO_TILES)
      ) || C.RECORDINGS_PLAYER.MAX_SYNC_VIDEO_TILES,
      recSyncFocused: false,
      recSyncTileStates: {},
      _recSyncCoordinator: null,
      _recSyncTimer: null,
      recQuickModal: {
        open: false,
        clip: null,
        compatH264: false,
        speed: C.RECORDINGS_PLAYER.DEFAULT_SPEED,
      },
      vodAutoPlayNext: readBoolPref(C.STORAGE_KEYS.VOD_AUTOPLAY_NEXT, true),
      recPlayerSnap: {
        playing: false,
        muted: false,
        volume: 1.0,
        playbackRate: C.RECORDINGS_PLAYER.DEFAULT_SPEED,
        compatH264: false,
        skipGaps: readBoolPref(C.STORAGE_KEYS.RECORDINGS_SKIP_GAPS, true),
        playheadMs: null,
        waitingAtGap: null,
        loading: false,
        activeClip: null,
      },

      // --- View 3: Telemetry & System Health ---
      telemetryTab: "inc",
      telemetryLoading: false,
      telemetryQuery: "",
      telemetryEvents: [],
      telemetryAudit: [],
      telemetryClips14d: [],
      telData: null,
      telHours:
        typeof window !== "undefined" && window.innerWidth <= C.TELEMETRY.PHONE_BREAKPOINT_PX
          ? C.TELEMETRY.MOBILE_RANGE_HOURS
          : C.TELEMETRY.DEFAULT_RANGE_HOURS,
      telEndUtc: null,
      telTzMode: "browser",
      telLo: 0,
      telHi: 0,
      telCur: 0,
      telPin: false,
      telHiddenCamIds: [],
      telIncFilter: "",
      telSevFilter: "",
      telCamFilter: "",
      telEventLimit: C.TELEMETRY.EVENT_LOG_PAGE_SIZE,
      telOpenIncidents: {},
      telNoteDrafts: {},
      telExpandedDiagCams: {},
      telCollapsedDiagCams: {},
      telShowNearEvents: false,
      telInspOpen: false,
      telTbMenuOpen: false,
      telFeedAgeSec: 0,
      telStale: false,
      telVolReadout: "Hover a day bar to inspect",
      _telBrChart: null,
      _telBarsChart: null,
      _telMiniCharts: [],
      _telScrubCleanups: [],
      _telResizeObs: null,
      _telResizeBound: null,
      _telTickTimer: null,
      _telRafPending: false,
      _telAbortCtrl: null,

      // --- View 4: Unified Per-Camera Sheet ---
      cameraSheetOpen: false,
      cameraSheetTab: "nvr",
      cameraSheetId: null,
      cameraNvrForm: {
        name: "",
        enabled: true,
        default_stream: 1,
        record_audio: true,
        auto_revert_min: C.AUTO_REVERT_DEFAULT_MIN,
        monthly_cap_gb: "",
        retention_days_override: "",
        segment_sec_override: "",
        timezone: "UTC",
        timezone_confirmed: false,
        busy: false,
        error: "",
      },
      cameraHwLoading: false,
      cameraHwError: "",
      cameraHwBusy: false,
      cameraHw: HW.createEmptyState(),
      _hwBusyTimer: null,
      cameraRawRpcOpen: false,
      cameraConfirmAction: null,
      cameraConfirmInput: "",
      cameraNvrBaselineJson: "",
      cameraDiscardAlertOpen: false,
      use24HourClock: initial24h,
      scheduleStartOptions: SCHED.build5MinTimeOptions(initial24h, false),
      scheduleEndOptions: SCHED.build5MinTimeOptions(initial24h, true),
      cameraRecDraft: {
        mode: "continuous",
        intervals: [],
        baselineJson: "",
        previewDay: 0,
        valid: true,
        validationError: "",
        validating: false,
        totalHoursPerWeek: 0,
        saving: false,
        _validateTimer: null,
      },
      copyRecModal: {
        open: false,
        sourceId: null,
        selectedIds: [],
        busy: false,
        error: "",
      },
      timePicker: {
        open: false,
        intervalIdx: -1,
        field: "start_min",
        hour24: Math.floor(C.SCHEDULE.DEFAULT_START_MIN / C.SCHEDULE.MINUTES_PER_HOUR),
        minute: 0,
        isEndOfDay: false,
      },

      // --- View 5: Two-Pane Frosted Global Settings & Reusable Timezone Popover ---
      settingsModalOpen: false,
      settingsSection: "general",
      settingsSearch: "",
      settingsIsMobile: typeof window !== "undefined" ? window.innerWidth < 768 : false,
      settingsMobileDetailOpen: false,
      settingsSubDialog: null,
      settingsPendingTarget: null,
      settingsAdvancedOpen: false,
      settingsBusy: false,
      _settingsOpener: null,
      _subDialogOpener: null,
      displayTimezonePref: (() => {
        try {
          return root.localStorage.getItem(C.STORAGE_KEYS.DISPLAY_TIMEZONE_OVERRIDE) || "browser";
        } catch (_e) {
          return "browser";
        }
      })(),
      tzPopover: {
        target: null,
        search: "",
        triggerEl: null,
      },
      settingsRecSaved: {
        segment_sec: 180,
        retention_days: 7,
        max_storage_gb: 500,
        min_free_disk_gb: 10,
        lock_quota_policy: "alert_only",
      },
      settingsRecDraft: {
        segment_sec: 180,
        retention_days: 7,
        max_storage_gb: 500,
        min_free_disk_gb: 10,
        lock_quota_policy: "alert_only",
      },
      settingsNotifSaved: {
        webhook_kind: "ntfy",
        webhook_url: "",
        replacing: false,
      },
      settingsNotifDraft: {
        webhook_kind: "ntfy",
        webhook_url: "",
        replacing: false,
      },
      settingsForm: {
        timezone: browserTz,
        segment_sec: 180,
        retention_days: 7,
        max_storage_gb: 500,
        min_free_disk_gb: 10,
        lock_quota_policy: "alert_only",
        enable_raw_rpc: false,
        webhook_kind: "ntfy",
        webhook_url: "",
      },
      usersList: [],
      newUserForm: { username: "", password: "", role: "viewer", busy: false, error: "" },
      apiKeysList: [],
      newKeyForm: { name: "", role: "viewer", busy: false, error: "", createdPlaintext: "" },
      providerAccounts: [],
      reconcileBusy: false,
      webhookTestBusy: false,
      webhookLastTestLabel: "",

      // --- Popovers, Add Camera Sheet & Toasts ---
      widgetsMenuOpen: false,
      mobileMenuOpen: false,
      addCameraModalOpen: false,
      addCameraTab: "truecloud",
      addForm: {
        tcAccount: "",
        tcPassword: "",
        tcSaveCreds: false,
        rtspName: "",
        rtspMainUrl: "",
        rtspSubUrl: "",
        manualName: "",
        manualDeviceId: "",
        manualUser: "admin",
        manualPassword: "",
        busy: false,
        error: "",
      },

      // --- SSE & Timers ---
      sseState: "connecting",
      sseSource: null,
      sseRetryMs: C.TIMINGS_MS.SSE_RECONNECT_INITIAL,
      toasts: [],
      _pollTimer: null,
      _tickTimer: null,

      /** Initialize theme listeners, auth check, and live polling. */
      async init() {
        THEME.applyThemeToDom(this.theme.mode, this.theme.accent, this.theme.fontScale);
        THEME.attachSystemThemeListener(() => this.theme);
        this.preferH264Compat = readBoolPref(C.STORAGE_KEYS.COMPAT_H264_PREF, false);
        this.allowMultiAudio = readBoolPref(C.STORAGE_KEYS.MULTI_AUDIO_PREF, false);

        API.setUnauthorizedHandler(() => {
          this.authStatus.authenticated = false;
          this.stopRealtime();
        });

        window.addEventListener("keydown", (ev) => this.handleGlobalKeydown(ev));
        window.addEventListener("resize", () => {
          this.settingsIsMobile = window.innerWidth < 768;
          this.recomputeAutoGrid();
        });
        document.addEventListener("visibilitychange", () => {
          if (document.visibilityState === "hidden") {
            this.releaseIdleCameraLeases();
          }
        });
        window.addEventListener("popstate", () => {
          this.route = routeFromPathname();
          this.onRouteEntered(this.route);
          this.syncSettingsFromHash();
        });

        this._tickTimer = setInterval(() => {
          this.nowMs = Date.now();
          if (
            this.telemetryLoaded &&
            this.lastTelemetryAtMs > 0 &&
            this.nowMs - this.lastTelemetryAtMs > C.TIMINGS_MS.STALE_TELEMETRY
          ) {
            this.evaluateAttention(true);
          }
        }, C.TIMINGS_MS.COUNTDOWN_TICK);

        try {
          await this.bootstrapSession();
          if (this.authStatus.authenticated) {
            this.syncSettingsFromHash();
          }
        } finally {
          this.ready = true;
        }
      },

      // --- Core Computed Getters ---
      get isAdmin() {
        return this.authStatus.role === "admin";
      },

      get effectiveTheme() {
        return THEME.resolveEffectiveTheme(this.theme.mode);
      },

      get displayTimezone() {
        if (this.displayTimezonePref && this.displayTimezonePref !== "browser") {
          return this.displayTimezonePref;
        }
        return this.browserTimezone || (this.globalSettings && this.globalSettings.timezone) || "UTC";
      },

      get displayCurrentTimeLabel() {
        return SCHED.formatCurrentTimeInTimezone(
          this.displayTimezone,
          this.nowMs,
          this.use24HourClock
        );
      },

      get displayTimezoneButtonLabel() {
        return this.displayTimezone;
      },

      get filteredTzPopoverOptions() {
        if (!this.tzPopover || !this.tzPopover.target) {
          return [];
        }
        const term = String(this.tzPopover.search || "").trim().toLowerCase();
        const selected = this.tzPopoverSelectedValue;
        const seen = new Set();
        const list = [];
        if (!term && selected) {
          seen.add(selected);
          list.push({ value: selected, label: selected });
        }
        for (const tz of this.cameraTimezoneOptions) {
          if (seen.has(tz)) continue;
          seen.add(tz);
          list.push({ value: tz, label: tz });
        }
        if (selected && !seen.has(selected)) {
          list.unshift({ value: selected, label: selected });
        }
        return term
          ? list.filter((item) => item.label.toLowerCase().includes(term))
          : list;
      },

      get tzPopoverSelectedValue() {
        if (this.tzPopover && this.tzPopover.target === "display") {
          return this.displayTimezone;
        }
        return (this.cameraNvrForm && this.cameraNvrForm.timezone) || "UTC";
      },

      get orderedCameras() {
        const byId = new Map(this.cameras.map((c) => [c.id, c]));
        return this.layout.order.map((id) => byId.get(id)).filter(Boolean);
      },

      get visibleCameras() {
        return this.orderedCameras.filter((cam) => this.isWidgetVisible(cam.id));
      },

      get visibleCount() {
        return this.visibleCameras.length;
      },

      get activeRecordingCount() {
        const states = this.health.camera_states || {};
        const stateVals = Object.values(states);
        if (stateVals.length > 0) {
          return stateVals.filter((st) => st && st.recording === "recording").length;
        }
        const workers = this.health.workers || {};
        return Object.values(workers).filter((w) => w && w.state === "streaming").length;
      },

      get degradedCameraEntries() {
        const map = this.health.degraded_cameras || {};
        return Object.entries(map).map(([cameraId, reason]) => ({
          cameraId,
          cameraName: this.cameraNameById(cameraId),
          reason: String(reason || "corrupt_schedule"),
          label:
            reason === "bad_timezone"
              ? "Invalid timezone — fail-safe 24/7 recording active"
              : "Corrupt schedule JSON — fail-safe 24/7 recording active",
        }));
      },

      get storageFreeLabel() {
        return this.health.storage_free_bytes != null
          ? `${formatBytes(this.health.storage_free_bytes)} free`
          : this.health.storage_reason;
      },

      get isLiveAutoFit() {
        return !this.resizing && (!this.layout || this.layout.mode !== C.LIVE_GRID.MODE_MANUAL);
      },

      get liveHeaderSummary() {
        const recMap = {};
        let pausedCount = 0;
        for (const cam of this.cameras) {
          recMap[cam.id] = this.effectiveRecordingFor(cam);
          if (cam.enabled && this.isCameraPaused(cam)) {
            pausedCount += 1;
          }
        }
        return LIVE.buildHeaderSummary(
          this.cameras,
          recMap,
          pausedCount,
          this.attentionItems.length
        );
      },

      get liveRetentionCaption() {
        const freeBytes = Number(this.health && this.health.storage_free_bytes);
        const recBytes = Number((this.health && this.health.recordings_total_bytes) || 0);
        const plan =
          this.health.storage_healthy && Number.isFinite(freeBytes)
            ? CFG.computeRetentionPlan({
                avgMbps: this.settingsObservedMbps,
                retentionDays: this.globalSettings.retention_days,
                capGB: this.globalSettings.max_storage_gb,
                floorGB: this.globalSettings.min_free_disk_gb,
                existingRecordingsGB: recBytes / C.STORAGE_ESTIMATE.BYTES_PER_DECIMAL_GB,
                diskFreeGB: freeBytes / C.STORAGE_ESTIMATE.BYTES_PER_DECIMAL_GB,
              })
            : null;
        return LIVE.buildRetentionCaption({
          storageHealthy: Boolean(this.health.storage_healthy),
          plan,
          retentionDays: this.globalSettings.retention_days,
        });
      },

      get hiddenWallCaption() {
        const anyRec = this.cameras.some((c) => this.effectiveRecordingFor(c) === "recording");
        return anyRec
          ? "Active background recording continues for enabled cameras."
          : "No cameras are currently recording in the background.";
      },

      // --- Recordings Computed Getters ---
      get recFormattedDateLabel() {
        return REC.formatDateChip(this.recDate);
      },

      get recIsToday() {
        return this.recDate >= REC.todayInTimezone(this.displayTimezone);
      },

      get recCalendarMonthTitle() {
        return REC.formatMonthTitle(this.recCalendarMonth);
      },

      get recCalendarCells() {
        return REC.buildCalendarMonthGrid(
          this.recCalendarMonth,
          this.recFootageDays,
          REC.todayInTimezone(this.displayTimezone),
          this.recDate
        );
      },

      get recActiveCamera() {
        return (
          this.cameras.find((c) => c.id === this.recActiveCameraId) ||
          this.cameras[0] ||
          null
        );
      },

      get recActiveCoverage() {
        return (this.recActiveCameraId && this.recCoverageMap[this.recActiveCameraId]) || null;
      },

      get recSearchedCameras() {
        const q = String(this.recCamSearch || "").trim().toLowerCase();
        if (!q) return this.cameras;
        return this.cameras.filter((c) =>
          `${c.name} ${c.device_id}`.toLowerCase().includes(q)
        );
      },

      get recVisibleLanesInfo() {
        const isMobile =
          typeof window !== "undefined" &&
          window.innerWidth < C.TIMELINE.MOBILE_BREAKPOINT_PX;
        return REC.selectVisibleLanes(
          this.cameras,
          this.recCoverageMap,
          this.recActiveCameraId,
          this.recLanesPref,
          isMobile
        );
      },

      get recSyncSecondaryCameras() {
        const limit = C.RECORDINGS_PLAYER.SYNC_GRID_LIMITS.includes(Number(this.recSyncLimit))
          ? Number(this.recSyncLimit)
          : C.RECORDINGS_PLAYER.MAX_SYNC_VIDEO_TILES;
        const maxSecondary = Math.max(0, limit - 1);
        return (this.recVisibleLanesInfo.visible || [])
          .filter((c) => c.id !== this.recActiveCameraId)
          .slice(0, maxSecondary);
      },

      get recDaySpanMs() {
        return REC.resolveLocalDaySpanMs(this.recDayStartUtc, this.recDayEndUtc, this.recDate);
      },

      get recEffectivePlayheadMs() {
        if (Number.isFinite(this.recPreviewPlayheadMs)) {
          return this.recPreviewPlayheadMs;
        }
        if (Number.isFinite(this.recPlayerSnap.playheadMs)) {
          return this.recPlayerSnap.playheadMs;
        }
        return this.recDaySpanMs.dayStartMs;
      },

      get recTimelineWindow() {
        const span = this.recDaySpanMs;
        const focus = Number.isFinite(this.recFocusMs)
          ? this.recFocusMs
          : this.recEffectivePlayheadMs;
        return REC.computeTimelineWindowFromSpan(
          span.dayStartMs,
          span.dayEndMs,
          this.recZoomMin * C.TIMELINE.MS_PER_MINUTE,
          focus
        );
      },

      get recTimelineTicks() {
        const win = this.recTimelineWindow;
        return REC.buildTimelineTicksFromSpan(
          win.windowStartMs,
          win.windowEndMs,
          this.displayTimezone
        );
      },

      get recPlayerOverlayLabel() {
        const camName = this.recActiveCamera ? this.recActiveCamera.name : "No camera";
        const tsLabel = REC.formatOverlayTimestamp(
          this.recEffectivePlayheadMs,
          this.displayTimezone,
          this.use24HourClock
        );
        return `${tsLabel} · ${camName}`;
      },

      get recTimelineSummaryLabel() {
        const dur = REC.formatDurationHuman(this.recIndexTotals.total_duration_sec);
        const bytes = formatBytes(this.recIndexTotals.total_bytes);
        return `${this.recFormattedDateLabel} · ${dur} · ${bytes} · ${this.recIndexTotals.clip_count} clips`;
      },

      get recListTotalPages() {
        return Math.max(
          1,
          Math.ceil((this.recIndexTotals.clip_count || 0) / C.TIMELINE.LIST_PAGE_SIZE)
        );
      },

      get recSelectedBytes() {
        const set = new Set(this.recSelectedIds);
        return this.recListClips
          .filter((c) => set.has(c.id))
          .reduce((sum, c) => sum + (Number(c.size_bytes) || 0), 0);
      },

      get recAllSelected() {
        return (
          this.recListClips.length > 0 &&
          this.recSelectedIds.length === this.recListClips.length
        );
      },

      get recRangeSnapped() {
        return REC.snapRangeToClips(
          this.recIndexClips,
          this.recRange.startMs,
          this.recRange.endMs
        );
      },

      get recRangeSummaryTitle() {
        const s = this.recRangeSnapped;
        return `${REC.formatLocalTime(s.startUtc, this.displayTimezone)} - ${REC.formatLocalTime(
          s.endUtc,
          this.displayTimezone
        )}`;
      },

      get recRangeSummarySubtitle() {
        const s = this.recRangeSnapped;
        const lockNote = s.lockedCount > 0 ? ` · ${s.lockedCount} locked skipped on delete` : "";
        return `${s.clipCount} clips · ${REC.formatDurationHuman(s.durationSec)} · ${formatBytes(
          s.totalBytes
        )}${lockNote}`;
      },

      // --- Telemetry Computed Getters ---
      get telemetryStorageDonut() {
        const map = {};
        for (const clip of this.telemetryClips14d) {
          map[clip.camera_id] = (map[clip.camera_id] || 0) + (Number(clip.size_bytes) || 0);
        }
        return CHARTS.buildStorageDonut(map, this.cameras);
      },

      get telemetryStorageDonutSvg() {
        return CHARTS.renderStorageDonutSvg(this.telemetryStorageDonut);
      },

      get telemetryBandwidthBars() {
        return CHARTS.buildDailyBandwidthBars(
          this.telemetryClips14d,
          REC.todayInTimezone(this.displayTimezone),
          C.TELEMETRY.ANALYTICS_DAYS
        );
      },

      get telemetry4gBudget() {
        return CHARTS.estimateMonthly4gBudget(this.cameras, this.health.workers || {});
      },

      get telemetryGapSummary() {
        return CHARTS.summarizeRecentGapEvents(this.telemetryEvents, this.nowMs);
      },

      get filteredTelemetryEvents() {
        const q = this.telemetryQuery.trim().toLowerCase();
        if (!q) return this.telemetryEvents;
        return this.telemetryEvents.filter((ev) =>
          `${ev.event_type} ${ev.camera_id || ""} ${ev.detail} ${ev.ts_utc}`
            .toLowerCase()
            .includes(q)
        );
      },

      get filteredTelemetryAudit() {
        const q = this.telemetryQuery.trim().toLowerCase();
        if (!q) return this.telemetryAudit;
        return this.telemetryAudit.filter((a) =>
          `${a.actor} ${a.action} ${a.target} ${a.detail} ${a.ts_utc}`.toLowerCase().includes(q)
        );
      },

      // --- Settings Computed Getters ---
      get visibleSettingsSections() {
        return CFG.filterSettingsSections(C.SETTINGS_SECTIONS, "", this.authStatus.role || "viewer");
      },

      get filteredSettingsSections() {
        return CFG.filterSettingsSections(
          C.SETTINGS_SECTIONS,
          this.settingsSearch,
          this.authStatus.role || "viewer"
        );
      },

      get settingsDirty() {
        const recDirty =
          JSON.stringify(this.settingsRecDraft) !== JSON.stringify(this.settingsRecSaved);
        const notifDirty =
          JSON.stringify(this.settingsNotifDraft) !== JSON.stringify(this.settingsNotifSaved);
        return {
          general: false,
          cameras: false,
          recording: recDirty,
          notifications: notifDirty,
          access: false,
          diagnostics: false,
        };
      },

      get settingsAnyDirty() {
        return Object.values(this.settingsDirty).some(Boolean);
      },

      get settingsDirtyLabel() {
        const key = Object.keys(this.settingsDirty).find((k) => this.settingsDirty[k]);
        const found = C.SETTINGS_SECTIONS.find((s) => s.id === key);
        return found ? found.label : "Settings";
      },

      get settingsRecValidationError() {
        return CFG.validateRecordingDraft(this.settingsRecDraft);
      },

      get settingsNotifValidationError() {
        const d = this.settingsNotifDraft;
        if (!d) return null;
        const hasUrl = Boolean(String(d.webhook_url || "").trim());
        const kindChanged = d.webhook_kind !== this.settingsNotifSaved.webhook_kind;
        if (d.replacing && !this.settingsNotifSaved.replacing && !hasUrl) {
          return "Enter a replacement webhook URL.";
        }
        if ((d.replacing || kindChanged) && hasUrl) {
          return CFG.validateWebhookUrl(d.webhook_url);
        }
        if ((d.replacing || kindChanged) && !hasUrl && !this.globalSettings.webhook_url_masked) {
          return "Enter a webhook URL to save.";
        }
        if (hasUrl) {
          return CFG.validateWebhookUrl(d.webhook_url);
        }
        return null;
      },

      get settingsCurrentSectionError() {
        if (this.settingsSection === "recording") return this.settingsRecValidationError;
        if (this.settingsSection === "notifications") return this.settingsNotifValidationError;
        return null;
      },

      get webhookUrlPlaceholder() {
        const kind = (this.settingsNotifDraft && this.settingsNotifDraft.webhook_kind) || "ntfy";
        const match = C.WEBHOOK_KINDS.find((wk) => wk.id === kind);
        return (match && match.placeholder) || "https://example.com/webhook";
      },

      get settingsAnySectionError() {
        if (this.settingsDirty.recording && this.settingsRecValidationError) {
          return this.settingsRecValidationError;
        }
        if (this.settingsDirty.notifications && this.settingsNotifValidationError) {
          return this.settingsNotifValidationError;
        }
        return null;
      },

      get settingsStorageUsedPct() {
        const total = Number(this.health && this.health.storage_total_bytes);
        const free = Number(this.health && this.health.storage_free_bytes);
        if (!(total > 0) || !Number.isFinite(free)) return null;
        const used = Math.max(0, Math.min(total, total - free));
        return Math.round((used / total) * 100);
      },

      get settingsStorageUsageLabel() {
        const total = Number(this.health && this.health.storage_total_bytes);
        const free = Number(this.health && this.health.storage_free_bytes);
        if (total > 0 && Number.isFinite(free)) {
          const used = Math.max(0, Math.min(total, total - free));
          return `${formatBytes(used)} used of ${formatBytes(total)} · ${formatBytes(free)} free`;
        }
        return this.storageFreeLabel;
      },

      get settingsObservedMbps() {
        const workers = (this.health && this.health.workers) || {};
        let totalBps = 0;
        for (const w of Object.values(workers)) {
          if (w && w.state === "streaming" && Number(w.bytes_rx) > 0 && Number(w.uptime_sec) > 0) {
            totalBps += Number(w.bytes_rx) / Number(w.uptime_sec);
          }
        }
        return totalBps > 0 ? (totalBps * C.STORAGE_ESTIMATE.BITS_PER_BYTE) / 1e6 : 0;
      },

      get settingsRetentionEstimate() {
        if (this.settingsRecValidationError) return null;
        const freeBytes = Number(this.health && this.health.storage_free_bytes);
        if (!Number.isFinite(freeBytes)) return null;
        const recBytes = Number((this.health && this.health.recordings_total_bytes) || 0);
        const plan = CFG.computeRetentionPlan({
          avgMbps: this.settingsObservedMbps,
          retentionDays: this.settingsRecDraft.retention_days,
          capGB: this.settingsRecDraft.max_storage_gb,
          floorGB: this.settingsRecDraft.min_free_disk_gb,
          existingRecordingsGB: recBytes / C.STORAGE_ESTIMATE.BYTES_PER_DECIMAL_GB,
          diskFreeGB: freeBytes / C.STORAGE_ESTIMATE.BYTES_PER_DECIMAL_GB,
        });
        if (!plan) return null;
        let summaryLine = "Your storage limit covers the full retention window.";
        if (plan.limitedBy === "cap") {
          summaryLine = `Footage will be deleted after ~${Math.floor(plan.heldDays)} days, before the ${this.settingsRecDraft.retention_days}-day setting.`;
        } else if (plan.limitedBy === "free_floor") {
          summaryLine = `Free-space floor limits retention to ~${Math.floor(plan.heldDays)} days.`;
        }
        return Object.assign({}, plan, { summaryLine });
      },

      get settingsLockedPreview() {
        const lockedBytes = Number((this.health && this.health.locked_clips_bytes) || 0);
        if (lockedBytes <= 0) {
          return "No locked clips currently stored.";
        }
        return `${formatBytes(lockedBytes)} of locked clips are eligible if the cap is exceeded.`;
      },

      get settingsHealthSummary() {
        const camCount = Number((this.health && this.health.camera_count) || 0);
        const storageTxt = this.health && this.health.storage_healthy ? "Storage OK" : "Storage fault";
        const recTxt = this.health && this.health.recorder_connected ? "Recorder OK" : "Recorder offline";
        return `${camCount} camera${camCount === 1 ? "" : "s"} · ${storageTxt} · ${recTxt}`;
      },

      get settingsAdminCount() {
        return (this.usersList || []).filter((u) => u && u.role === "admin").length;
      },

      get activeCameraSheetRecord() {
        return this.cameras.find((c) => c.id === this.cameraSheetId) || null;
      },

      get cameraHwDiff() {
        return HW.computeDirtyFields(
          this.cameraHw.dto,
          this.cameraHw.draftValues,
          this.cameraHw.baselineValues,
          this.isAdmin
        );
      },

      get hwAlertFields() {
        return HW.fieldsForSection(this.cameraHw.dto, "alerts");
      },

      get hwScreenSoundFields() {
        return HW.fieldsForSection(this.cameraHw.dto, "screen_sound");
      },

      get hwAdvancedFields() {
        return HW.fieldsForSection(this.cameraHw.dto, "advanced");
      },

      get cameraHwCacheBadge() {
        if (this.cameraHwLoading) {
          return { label: "Probing...", cssClass: "ui-status-muted" };
        }
        const dto = this.cameraHw.dto;
        if (!dto || dto.never_probed) {
          return { label: "Never Probed", cssClass: "ui-status-muted" };
        }
        if (dto.cached) {
          return { label: "Cached in DB", cssClass: "ui-status-ok" };
        }
        return { label: "Live Probed", cssClass: "ui-status-ok" };
      },

      get cameraHwLastSyncedLabel() {
        const dto = this.cameraHw.dto;
        if (!dto || dto.never_probed || !dto.fetched_at) {
          return "Not loaded yet";
        }
        return HW.formatRelativeSynced(dto.fetched_at, this.nowMs);
      },

      get isHwMotionEnabled() {
        const draft = this.cameraHw && this.cameraHw.draftValues;
        const gateKey = C.HARDWARE.MOTION_GATE_FIELD;
        if (!draft || !Object.prototype.hasOwnProperty.call(draft, gateKey)) {
          return true;
        }
        return Boolean(draft[gateKey]);
      },

      get cameraTimezoneOptions() {
        const currentTz = (this.cameraNvrForm && this.cameraNvrForm.timezone) || "UTC";
        if (this.allTimezoneOptions.includes(currentTz)) {
          return this.allTimezoneOptions;
        }
        return SCHED.listAllTimezones(currentTz);
      },

      get needsCameraTimezoneConfirmation() {
        const tz = String((this.cameraNvrForm && this.cameraNvrForm.timezone) || "UTC").trim() || "UTC";
        return tz === "UTC" && !Boolean(this.cameraNvrForm && this.cameraNvrForm.timezone_confirmed);
      },

      get cameraCurrentTimeLabel() {
        const tz = String((this.cameraNvrForm && this.cameraNvrForm.timezone) || "UTC").trim() || "UTC";
        return SCHED.formatCurrentTimeInTimezone(tz, this.nowMs, this.use24HourClock);
      },

      get cameraModalSubtitle() {
        const cam = this.activeCameraSheetRecord;
        if (!cam) return "";
        if (!this.cameraNvrForm.enabled) return "Disabled";
        if (this.isCameraPaused(cam)) return "Paused for mobile app";
        const net = cam.network_scope === "wan_4g" ? "4G" : "LAN";
        const eff = this.effectiveStateFor(cam.id);
        const conn = eff && eff.connection ? eff.connection : "live";
        if (conn === "offline" || conn === "reconnecting") return `Offline · ${net}`;
        return `Online · ${net}`;
      },

      get cameraHwSignalAsOfLabel() {
        const dto = this.cameraHw.dto;
        if (!dto || !dto.signal_as_of_utc) return "";
        const hm = HW.formatTimeHm(dto.signal_as_of_utc, this.displayTimezone);
        return hm ? `as of ${hm}` : "";
      },

      get cameraHwDriftLabel() {
        const dto = this.cameraHw.dto;
        return HW.formatClockDrift(dto ? dto.clock_drift_sec : null);
      },

      get hwTfStatusLabel() {
        const dto = this.cameraHw.dto;
        return HW.formatTfStatus(dto ? dto.tf_card_status : null);
      },

      get isCameraTfCardFormattable() {
        const dto = this.cameraHw.dto;
        return HW.isTfCardFormattable(dto ? dto.tf_card_status : null);
      },

      get cameraHwPendingRebootKeys() {
        return Object.keys(this.cameraHw.pendingRebootFields || {});
      },

      get cameraHwRebootPauseSec() {
        const rebootAction = HW.findAction(this.cameraHw.dto, "reboot");
        if (rebootAction && Number(rebootAction.estimated_pause_sec) > 0) {
          return Number(rebootAction.estimated_pause_sec);
        }
        return C.HARDWARE.DEFAULT_REBOOT_PAUSE_SEC;
      },

      get cameraConfirmTitle() {
        if (this.cameraConfirmAction === "delete") return "Delete Camera";
        if (this.cameraConfirmAction === "format_tf") return "Format TF / MicroSD Card";
        if (this.cameraConfirmAction === "reboot") return "Reboot Camera";
        return "Confirm Action";
      },

      get cameraConfirmDescription() {
        if (this.cameraConfirmAction === "delete") {
          return "This removes the camera configuration from NVR-Forge. Type DELETE to confirm.";
        }
        if (this.cameraConfirmAction === "format_tf") {
          return "Formatting permanently erases local MicroSD fallback recordings on the camera. NVR-Forge cannot recover erased SD footage. Type FORMAT to confirm.";
        }
        if (this.cameraConfirmAction === "reboot") {
          return `Recording will pause for approximately ~${this.cameraHwRebootPauseSec} s while the camera restarts. NVR-Forge logs an expected offline window so reboot recovery is not flagged as a fault.`;
        }
        return "";
      },

      get isCameraRecDraftDirty() {
        const currentJson = JSON.stringify({
          mode: this.cameraRecDraft.mode,
          intervals: SCHED.serializeIntervalsForApi(this.cameraRecDraft.intervals),
        });
        return currentJson !== this.cameraRecDraft.baselineJson;
      },

      get isCameraNvrFormDirty() {
        if (!this.cameraNvrBaselineJson) return false;
        return this.snapshotCameraNvrForm(this.cameraNvrForm) !== this.cameraNvrBaselineJson;
      },

      get isCameraNvrTabDirty() {
        return this.isCameraNvrFormDirty || this.isCameraRecDraftDirty;
      },

      get isCameraHwTabDirty() {
        const cam = this.activeCameraSheetRecord;
        return Boolean(
          cam && cam.driver !== "rtsp" && !this.cameraHwLoading && this.cameraHwDiff.hasChanges
        );
      },

      get isCameraSheetAnyDirty() {
        return this.isCameraNvrTabDirty || this.isCameraHwTabDirty;
      },

      get isCameraFloatingSaveVisible() {
        if (!this.isAdmin || !this.cameraSheetOpen) return false;
        if (this.cameraSheetTab === "nvr") return this.isCameraNvrTabDirty;
        if (this.cameraSheetTab === "hardware") return this.isCameraHwTabDirty;
        return false;
      },

      get isCameraFloatingSaveDisabled() {
        if (this.cameraSheetTab === "nvr") {
          return (
            this.cameraNvrForm.busy ||
            this.cameraRecDraft.saving ||
            this.cameraRecDraft.validating ||
            (this.cameraRecDraft.mode === "scheduled" &&
              (!this.cameraRecDraft.valid || this.needsCameraTimezoneConfirmation))
          );
        }
        return (
          this.cameraHwBusy ||
          this.cameraHwLoading ||
          this.cameraHw.busyRetryAfterSec > 0
        );
      },

      get cameraFloatingSaveLabel() {
        if (this.cameraSheetTab === "nvr") {
          if (this.cameraNvrForm.busy || this.cameraRecDraft.saving) return "Saving...";
          if (this.cameraRecDraft.mode === "scheduled" && this.needsCameraTimezoneConfirmation) {
            return "Confirm timezone";
          }
          if (this.cameraRecDraft.mode === "scheduled" && !this.cameraRecDraft.valid) {
            return "Fix schedule";
          }
          return "Save";
        }
        return this.cameraHwBusy ? "Applying..." : "Save";
      },

      get copySourceCamera() {
        return this.cameras.find((c) => c.id === this.copyRecModal.sourceId) || null;
      },

      get copyTargetCameras() {
        return this.cameras.filter((c) => c.id !== this.copyRecModal.sourceId);
      },

      get copyTargetTimezoneWarnings() {
        const src = this.copySourceCamera;
        if (!src) return [];
        const srcTz = src.timezone || "UTC";
        const selectedSet = new Set(this.copyRecModal.selectedIds);
        return this.copyTargetCameras
          .filter((cam) => selectedSet.has(cam.id) && (cam.timezone || "UTC") !== srcTz)
          .map((cam) => ({
            id: cam.id,
            name: cam.name,
            timezone: cam.timezone || "UTC",
            sourceTimezone: srcTz,
          }));
      },

      get weeklyScheduleMatrix() {
        return SCHED.buildWeeklyMatrix(this.cameraRecDraft.intervals);
      },

      get collapsedScheduleGroups() {
        return SCHED.buildCollapsedScheduleGroups(
          this.cameraRecDraft.intervals,
          this.use24HourClock
        );
      },

      get timePickerPeriod() {
        if (this.timePicker.isEndOfDay) return "AM";
        return this.timePicker.hour24 < C.SCHEDULE.NOON_HOUR ? "AM" : "PM";
      },

      get timePickerHour12() {
        if (this.timePicker.isEndOfDay) return C.SCHEDULE.NOON_HOUR;
        return this.timePicker.hour24 % C.SCHEDULE.NOON_HOUR || C.SCHEDULE.NOON_HOUR;
      },

      get timePickerDisplayLabel() {
        const isEnd = this.timePicker.field === "end_min";
        const mins = this.timePicker.isEndOfDay
          ? C.SCHEDULE.MINUTES_PER_DAY
          : SCHED.composeMinutes(this.timePicker.hour24, this.timePicker.minute, isEnd);
        return SCHED.formatMinutes(mins, this.use24HourClock, isEnd);
      },

      // --- Session & Fleet Lifecycle ---
      async bootstrapSession() {
        try {
          const [authSt, healthSt] = await Promise.all([API.getAuthStatus(), API.getHealth()]);
          this.authStatus = authSt;
          this.health = healthSt;
          this.telemetryLoaded = true;
          this.lastTelemetryAtMs = Date.now();
          console.info("[NVR-AUTH]", {
            authenticated: authSt.authenticated,
            role: authSt.role,
            isAdmin: this.isAdmin,
            auth_mode: authSt.auth_mode,
          });
          if (authSt.authenticated) {
            await this.loadFleetData(false);
            this._syncFaultTimestamps();
            this.evaluateAttention(true);
            this.startRealtime();
            await this.onRouteEntered(this.route);
            this.$nextTick(() => this.setupLiveWallObservers());
          }
        } catch (err) {
          this.pushToast(err.detail || "Unable to reach NVR-Forge backend", "error");
        }
      },

      async loadFleetData(connectStreams = true) {
        const [cams, catalog, settingsSnap] = await Promise.all([
          API.listCameras(),
          API.listProviderCatalog().catch(() => []),
          API.getSettings().catch(() => null),
        ]);
        this.cameras = cams;
        const nextLightStates = Object.assign({}, this.lightStates);
        const nextStreamStates = Object.assign({}, this.streamStates);
        for (const cam of cams) {
          if (cam.capabilities && typeof cam.capabilities.led_enabled === "boolean") {
            nextLightStates[cam.id] = cam.capabilities.led_enabled;
          }
          if (!cam.enabled) {
            nextStreamStates[cam.id] = "offline";
          } else if (!nextStreamStates[cam.id] && !this.isCameraPaused(cam)) {
            nextStreamStates[cam.id] = "connecting";
          }
        }
        this.lightStates = nextLightStates;
        this.streamStates = nextStreamStates;
        this.providerCatalog = catalog;
        if (settingsSnap) {
          this.applyGlobalSettingsSnapshot(settingsSnap);
        }
        this.layout = LAYOUT.reconcileLayout(LAYOUT.loadRawLayout(), cams);
        LAYOUT.saveLayout(this.layout);
        if (cams.length > 0 && !cams.some((c) => c.id === this.recActiveCameraId)) {
          this.recActiveCameraId = cams[0].id;
        } else if (cams.length === 0) {
          this.recActiveCameraId = null;
        }
        if (connectStreams) {
          this.$nextTick(() => {
            this.setupLiveWallObservers();
            this.recomputeAutoGrid();
            this.syncVisibleStreams();
          });
        }
      },

      applyGlobalSettingsSnapshot(snap) {
        this.globalSettings = snap;
        const recSnap = {
          segment_sec: snap.segment_sec,
          retention_days: snap.retention_days,
          max_storage_gb: snap.max_storage_gb,
          min_free_disk_gb: snap.min_free_disk_gb,
          lock_quota_policy: snap.lock_quota_policy,
        };
        const notifSnap = {
          webhook_kind: snap.webhook_kind || "ntfy",
          webhook_url: "",
          replacing: !Boolean(snap.webhook_url_masked),
        };
        this.settingsRecSaved = Object.assign({}, recSnap);
        this.settingsRecDraft = Object.assign({}, recSnap);
        this.settingsNotifSaved = Object.assign({}, notifSnap);
        this.settingsNotifDraft = Object.assign({}, notifSnap);
        this.settingsForm = {
          timezone: snap.timezone || browserTz,
          segment_sec: snap.segment_sec,
          retention_days: snap.retention_days,
          max_storage_gb: snap.max_storage_gb,
          min_free_disk_gb: snap.min_free_disk_gb,
          lock_quota_policy: snap.lock_quota_policy,
          enable_raw_rpc: Boolean(snap.enable_raw_rpc),
          webhook_kind: snap.webhook_kind || "ntfy",
          webhook_url: "",
        };
      },

      startRealtime() {
        this.stopRealtime();
        root.nvrHeartbeat = () => {
          this.lastTelemetryAtMs = Date.now();
          this.telFeedAgeSec = 0;
          this.telStale = false;
        };
        this._pollTimer = setInterval(() => this.refreshHealth(), C.TIMINGS_MS.HEALTH_POLL);
        this.connectSse();
      },

      stopRealtime() {
        if (this._pollTimer) {
          clearInterval(this._pollTimer);
          this._pollTimer = null;
        }
        if (this.sseSource) {
          this.sseSource.close();
          this.sseSource = null;
        }
        if (this._attnTimer) {
          clearTimeout(this._attnTimer);
          this._attnTimer = null;
        }
        if (this._wallObserver) {
          this._wallObserver.disconnect();
          this._wallObserver = null;
        }
        if (this._tileObserver) {
          this._tileObserver.disconnect();
          this._tileObserver = null;
        }
        this.clearHwBusyCooldown();
        this.clearAllHudTimers();
        playerPool.disconnectAll();
      },

      async refreshHealth() {
        try {
          const wasLoaded = this.telemetryLoaded;
          this.health = await API.getHealth();
          this.telemetryLoaded = true;
          this.lastTelemetryAtMs = Date.now();
          if (typeof root.nvrHeartbeat === "function") root.nvrHeartbeat();
          this._syncFaultTimestamps();
          this.evaluateAttention(!wasLoaded);
          if (this.route === C.ROUTES.LIVE) {
            for (const cam of this.visibleCameras) {
              const w = this.workerFor(cam.id);
              const st = this.streamStates[cam.id];
              if (
                cam.enabled &&
                w &&
                w.state === "streaming" &&
                !this.isCameraPaused(cam) &&
                st !== "playing" &&
                st !== "connecting" &&
                st !== "busy"
              ) {
                this.connectCameraStream(cam.id);
              }
            }
          }
        } catch (_err) {
          // Transient poll failure surfaced via stale telemetry / SSE state.
        }
      },

      connectSse() {
        if (typeof EventSource === "undefined" || !this.authStatus.authenticated) {
          return;
        }
        if (this.sseSource) {
          this.sseSource.close();
        }
        this.sseState = "connecting";
        const es = new EventSource("/api/events/stream");
        this.sseSource = es;
        es.onopen = () => {
          this.sseState = "connected";
          this.sseRetryMs = C.TIMINGS_MS.SSE_RECONNECT_INITIAL;
          this.lastTelemetryAtMs = Date.now();
          if (typeof root.nvrHeartbeat === "function") root.nvrHeartbeat();
          this.evaluateAttention(false);
        };
        es.addEventListener("heartbeat", () => {
          if (typeof root.nvrHeartbeat === "function") root.nvrHeartbeat();
        });
        es.addEventListener("camera_state", () => {
          if (typeof root.nvrHeartbeat === "function") root.nvrHeartbeat();
          this.refreshHealth();
        });
        es.addEventListener("storage_alert", () => {
          if (typeof root.nvrHeartbeat === "function") root.nvrHeartbeat();
          this.refreshHealth();
        });
        es.addEventListener("recording_closed", () => {
          if (typeof root.nvrHeartbeat === "function") root.nvrHeartbeat();
          if (this.route === C.ROUTES.RECORDINGS) {
            this.loadRecordings(true);
          }
        });
        es.onerror = () => {
          es.close();
          if (this.sseSource !== es) {
            return;
          }
          this.sseState = "reconnecting";
          const delay = this.sseRetryMs;
          this.sseRetryMs = Math.min(C.TIMINGS_MS.SSE_RECONNECT_MAX, Math.round(delay * 1.8));
          setTimeout(() => {
            if (this.authStatus.authenticated) {
              this.connectSse();
            }
          }, delay);
        };
      },

      navigate(nextRoute) {
        this.route = nextRoute;
        this.mobileMenuOpen = false;
        const pathMap = {
          live: "/",
          recordings: "/recordings",
          telemetry: "/telemetry",
        };
        const targetPath = pathMap[nextRoute] || "/";
        if (typeof window !== "undefined" && window.location.pathname !== targetPath) {
          window.history.pushState({}, "", targetPath);
        }
        this.onRouteEntered(nextRoute);
      },

      async onRouteEntered(nextRoute) {
        if (nextRoute === C.ROUTES.LIVE) {
          const nextStates = Object.assign({}, this.streamStates);
          for (const cam of this.visibleCameras) {
            const eff = this.effectiveStateFor(cam.id);
            const isIdle = Boolean(
              eff && eff.connection === "idle" && !eff.should_record && !this.manualAwakeCameraIds[cam.id]
            );
            if (cam.enabled && !this.isCameraPaused(cam) && nextStates[cam.id] !== "playing") {
              nextStates[cam.id] = isIdle ? "idle" : "connecting";
            }
          }
          this.streamStates = nextStates;
          this.$nextTick(() => {
            this.setupLiveWallObservers();
            this.recomputeAutoGrid();
            this.syncVisibleStreams(true);
          });
          return;
        }
        this.captureVisibleLastFrames();
        const leavingStates = Object.assign({}, this.streamStates);
        for (const cam of this.cameras) {
          if (cam.enabled && !this.isCameraPaused(cam)) {
            leavingStates[cam.id] = "connecting";
          }
        }
        this.streamStates = leavingStates;
        playerPool.disconnectAll();
        if (nextRoute === C.ROUTES.RECORDINGS) {
          this.teardownTelemetryWorkspace();
          this.initRecordingsWorkspace();
          return;
        }
        this.teardownRecordingsWorkspace();
        if (nextRoute === C.ROUTES.TELEMETRY) {
          this.initTelemetryWorkspace();
          return;
        }
        this.teardownTelemetryWorkspace();
      },

      // --- Auth Handlers ---
      async submitAuth() {
        this.authForm.error = "";
        this.authForm.busy = true;
        try {
          if (this.authStatus.needs_setup) {
            if (this.authForm.password !== this.authForm.confirmPassword) {
              this.authForm.error = "Passwords do not match";
              return;
            }
            await API.setupAdmin(
              this.authForm.username.trim(),
              this.authForm.password,
              this.authForm.timezone
            );
          } else {
            await API.login(this.authForm.username.trim(), this.authForm.password);
          }
          this.authForm.password = "";
          this.authForm.confirmPassword = "";
          await this.bootstrapSession();
        } catch (err) {
          this.authForm.error = err.detail || "Authentication failed";
        } finally {
          this.authForm.busy = false;
        }
      },

      async signOut() {
        this.mobileMenuOpen = false;
        this.widgetsMenuOpen = false;
        this.maximizedCameraId = null;
        this.settingsModalOpen = false;
        this.settingsSubDialog = null;
        this.cameraSheetOpen = false;
        this.cameraDiscardAlertOpen = false;
        this.copyRecModal.open = false;
        this.timePicker.open = false;
        this.newKeyForm.createdPlaintext = "";
        this.teardownRecordingsWorkspace();
        this.teardownTelemetryWorkspace();
        await API.logout().catch(() => {});
        this.stopRealtime();
        this.cameras = [];
        this.lastFrames = {};
        this.streamStates = {};
        this.manualAwakeCameraIds = {};
        this.attentionItems = [];
        this.attentionExpanded = false;
        this.faultSinceMap = {};
        this.storageFaultSinceMs = null;
        this.retryCooldowns = {};
        this.telemetryLoaded = false;
        this.lastTelemetryAtMs = 0;
        this.usersList = [];
        this.apiKeysList = [];
        this.providerAccounts = [];
        this.authStatus.authenticated = false;
        this.authStatus.username = null;
        this.authStatus.role = null;
      },

      // --- Theme & Accessibility ---
      accentSwatchFor(acc) {
        if (!acc) return "#3B82F6";
        return this.effectiveTheme === "light" ? acc.lightSwatch || acc.swatch : acc.darkSwatch || acc.swatch;
      },
      setThemeMode(mode) {
        this.theme = THEME.saveThemePreferences(mode, this.theme.accent, this.theme.fontScale);
        if (this.route === C.ROUTES.TELEMETRY) {
          this.$nextTick(() => this.renderTelemetryCharts());
        }
      },
      setAccent(accentId) {
        this.theme = THEME.saveThemePreferences(this.theme.mode, accentId, this.theme.fontScale);
        if (this.route === C.ROUTES.TELEMETRY) {
          this.$nextTick(() => this.renderTelemetryCharts());
        }
      },
      setFontScale(pct) {
        this.theme = THEME.saveThemePreferences(this.theme.mode, this.theme.accent, pct);
      },
      stepFontScale(delta) {
        const steps = C.FONT_SCALE.STEPS;
        let idx = steps.indexOf(this.theme.fontScale);
        if (idx < 0) {
          idx = steps.reduce(
            (best, val, i) =>
              Math.abs(val - this.theme.fontScale) < Math.abs(steps[best] - this.theme.fontScale)
                ? i
                : best,
            0
          );
        }
        const next = steps[idx + delta];
        if (next) this.setFontScale(next);
      },
      resetFontScale() {
        this.setFontScale(C.FONT_SCALE.DEFAULT_PCT);
      },
      setDisplayTimezonePref(val) {
        const clean = String(val || "browser").trim() || "browser";
        this.displayTimezonePref = clean;
        try {
          root.localStorage.setItem(C.STORAGE_KEYS.DISPLAY_TIMEZONE_OVERRIDE, clean);
        } catch (_err) {
          // Ignore private-browsing quota failures.
        }
        if (this.isAdmin && clean !== "browser") {
          this.saveGlobalSettings({ timezone: clean }, true);
        }
      },
      setVideoCompatMode(mode) {
        const nextCompat = mode === "compat";
        if (this.preferH264Compat === nextCompat) return;
        this.preferH264Compat = nextCompat;
        writeBoolPref(C.STORAGE_KEYS.COMPAT_H264_PREF, this.preferH264Compat);
        this.syncVisibleStreams(true);
      },
      toggleSingleAudioMode() {
        this.toggleAllowMultiAudio();
      },
      openTzPopover(target, triggerEl) {
        this.tzPopover.target = target;
        this.tzPopover.search = "";
        this.tzPopover.triggerEl = triggerEl || null;
        const pop = document.getElementById("tz-popover");
        if (!pop) return;
        if (triggerEl && typeof triggerEl.getBoundingClientRect === "function") {
          const rect = triggerEl.getBoundingClientRect();
          const estHeight = 290;
          const topPx =
            rect.bottom + estHeight <= window.innerHeight
              ? rect.bottom + 6
              : Math.max(12, rect.top - estHeight - 6);
          const leftPx = Math.max(12, Math.min(rect.right - 320, window.innerWidth - 332));
          pop.style.top = `${Math.round(topPx)}px`;
          pop.style.left = `${Math.round(leftPx)}px`;
        }
        if (typeof pop.showPopover === "function") {
          try {
            pop.showPopover();
          } catch (_err) {
            // Ignore already-open state.
          }
        }
        this.$nextTick(() => {
          const inp = pop.querySelector('input[type="search"]');
          if (inp && typeof inp.focus === "function") inp.focus();
        });
      },
      closeTzPopover() {
        const pop = document.getElementById("tz-popover");
        if (pop && typeof pop.hidePopover === "function") {
          try {
            if (pop.matches(":popover-open")) pop.hidePopover();
          } catch (_err) {
            // Ignore closed state.
          }
        }
        this.tzPopover.target = null;
        if (this.tzPopover.triggerEl && typeof this.tzPopover.triggerEl.focus === "function") {
          this.tzPopover.triggerEl.focus();
        }
      },
      selectTzPopoverValue(val) {
        if (this.tzPopover.target === "display") {
          this.setDisplayTimezonePref(val);
        } else if (this.tzPopover.target === "camera") {
          this.cameraNvrForm.timezone = val;
          this.cameraNvrForm.timezone_confirmed = true;
        }
        this.closeTzPopover();
      },

      // --- View 1: Live Widget Window System ---
      widgetState(cameraId) {
        return (
          this.layout.widgets[cameraId] || {
            visible: true,
            span: C.WIDGET_SPANS.STANDARD,
          }
        );
      },
      isWidgetVisible(cameraId) {
        return this.widgetState(cameraId).visible !== false;
      },
      widgetSpanClass(cameraId) {
        if (this.maximizedCameraId === cameraId) {
          return "live-widget-maximized";
        }
        const span =
          this.resizing && this.resizing.cameraId === cameraId
            ? this.resizing.previewSpan
            : this.widgetState(cameraId).span;
        return C.WIDGET_SPAN_CLASSES[span] || C.WIDGET_SPAN_CLASSES.standard;
      },
      widgetSpanLabel(cameraId) {
        const span = this.widgetState(cameraId).span;
        return C.WIDGET_SPAN_LABELS[span] || C.WIDGET_SPAN_LABELS.standard;
      },
      setWidgetSpan(cameraId, span) {
        if (!this.layout.widgets[cameraId]) return;
        const prevLayout = JSON.parse(JSON.stringify(this.layout));
        this.layout.mode = C.LIVE_GRID.MODE_MANUAL;
        this.layout.widgets[cameraId].span = span;
        LAYOUT.saveLayout(this.layout);
        this.pushToast("Tile resized", "info", {
          label: "Undo",
          handler: () => {
            this.layout = prevLayout;
            LAYOUT.saveLayout(this.layout);
            this.$nextTick(() => this.recomputeAutoGrid());
          },
        });
      },
      setLayoutMode(mode) {
        this.layout.mode =
          mode === C.LIVE_GRID.MODE_MANUAL ? C.LIVE_GRID.MODE_MANUAL : C.LIVE_GRID.MODE_AUTO;
        LAYOUT.saveLayout(this.layout);
        this.$nextTick(() => this.recomputeAutoGrid());
      },
      onTileDragStart(event, camId) {
        if (this.resizing) {
          if (event) event.preventDefault();
          return;
        }
        this.draggingCameraId = camId;
        if (event && event.dataTransfer) {
          event.dataTransfer.effectAllowed = "move";
          event.dataTransfer.setData("text/plain", camId);
        }
      },
      onTileDrop(targetId) {
        const sourceId = this.draggingCameraId;
        this.draggingCameraId = null;
        this.dragOverCameraId = null;
        if (!sourceId || sourceId === targetId) return;
        const prevLayout = JSON.parse(JSON.stringify(this.layout));
        this.layout.order = LAYOUT.moveWidgetToTarget(this.layout.order, sourceId, targetId);
        this.layout.mode = C.LIVE_GRID.MODE_MANUAL;
        LAYOUT.saveLayout(this.layout);
        this.pushToast("Tile order updated", "info", {
          label: "Undo",
          handler: () => {
            this.layout = prevLayout;
            LAYOUT.saveLayout(this.layout);
            this.$nextTick(() => this.recomputeAutoGrid());
          },
        });
      },
      setupLiveWallObservers() {
        if (typeof ResizeObserver === "undefined") return;
        const stage = document.getElementById("nvr-live-wall-stage");
        if (stage) {
          if (this._wallObserver) this._wallObserver.disconnect();
          this._wallObserver = new ResizeObserver(() => this.recomputeAutoGrid());
          this._wallObserver.observe(stage);
          this.recomputeAutoGrid();
        }
        if (this._tileObserver) this._tileObserver.disconnect();
        this._tileObserver = new ResizeObserver((entries) => {
          let changed = false;
          const next = Object.assign({}, this.compactTiles);
          for (const entry of entries) {
            const id = entry.target.getAttribute("data-cam-tile");
            if (!id) continue;
            const isCompact = entry.contentRect.width > 0 && entry.contentRect.width < C.LIVE_GRID.COMPACT_TILE_W;
            if (Boolean(next[id]) !== isCompact) {
              next[id] = isCompact;
              changed = true;
            }
          }
          if (changed) {
            this.compactTiles = next;
          }
        });
        document.querySelectorAll("[data-cam-tile]").forEach((el) => this._tileObserver.observe(el));
      },
      recomputeAutoGrid() {
        const stage = document.getElementById("nvr-live-wall-stage");
        const count = this.visibleCameras.length;
        if (!stage || count < 1) return;
        const width = Math.max(C.LIVE_GRID.MIN_TILE_W, stage.clientWidth - C.LIVE_GRID.STAGE_PAD_X);
        const height = Math.max(
          240,
          window.innerHeight - C.LIVE_GRID.VIEWPORT_CHROME_RESERVE_PX
        );
        this.gridFit = LIVE.bestGrid(
          count,
          width,
          height,
          C.LIVE_GRID.GAP_PX,
          C.LIVE_GRID.ASPECT_RATIO,
          C.LIVE_GRID.MIN_TILE_W
        );
      },
      cycleWidgetSpan(cameraId) {
        const current = this.widgetState(cameraId).span;
        this.setWidgetSpan(cameraId, LAYOUT.cycleWidgetSpan(current));
      },
      startResizeDrag(cameraId, event) {
        event.preventDefault();
        const startSpan = this.widgetState(cameraId).span;
        this.resizing = { cameraId, startX: event.clientX, startSpan, previewSpan: startSpan };
        const onMove = (moveEv) => {
          if (!this.resizing) return;
          const deltaX = moveEv.clientX - this.resizing.startX;
          this.resizing.previewSpan = LAYOUT.snapSpanFromDelta(this.resizing.startSpan, deltaX);
        };
        const onUp = () => {
          window.removeEventListener("pointermove", onMove);
          window.removeEventListener("pointerup", onUp);
          if (this.resizing) {
            const { cameraId: cid, startSpan: prevSpan, previewSpan } = this.resizing;
            this.resizing = null;
            if (previewSpan !== prevSpan) {
              this.setWidgetSpan(cid, previewSpan);
            }
          }
        };
        window.addEventListener("pointermove", onMove);
        window.addEventListener("pointerup", onUp);
      },
      toggleMaximize(cameraId) {
        this.maximizedCameraId = this.maximizedCameraId === cameraId ? null : cameraId;
        this.pokeTileChrome(cameraId);
      },
      keyResizeWidget(cameraId, ev) {
        const idx = C.WIDGET_SPAN_ORDER.indexOf(this.widgetState(cameraId).span);
        const cur = idx >= 0 ? idx : 1;
        let next = cur;
        if (ev.key === "ArrowRight" || ev.key === "ArrowDown") {
          next = Math.min(C.WIDGET_SPAN_ORDER.length - 1, cur + 1);
        } else if (ev.key === "ArrowLeft" || ev.key === "ArrowUp") {
          next = Math.max(0, cur - 1);
        } else {
          return;
        }
        ev.preventDefault();
        this.setWidgetSpan(cameraId, C.WIDGET_SPAN_ORDER[next]);
        this.pokeTileChrome(cameraId);
      },
      hideWidget(camera) {
        if (this.maximizedCameraId === camera.id) {
          this.maximizedCameraId = null;
        }
        this.closeTileOverlays(camera.id);
        this.hideTileChrome(camera.id);
        if (this.layout.widgets[camera.id]) {
          this.layout.widgets[camera.id].visible = false;
        }
        LAYOUT.saveLayout(this.layout);
        delete this.manualAwakeCameraIds[camera.id];
        playerPool.disconnect(camera.id);
        this.$nextTick(() => this.recomputeAutoGrid());
        const isRec = this.effectiveRecordingFor(camera) === "recording";
        this.pushToast(
          isRec
            ? `${camera.name} hidden from Live view (recording continues)`
            : `${camera.name} hidden from Live view`,
          "info",
          { label: "Undo", handler: () => this.showWidget(camera.id) }
        );
      },
      showWidget(cameraId) {
        if (!this.layout.widgets[cameraId]) return;
        this.layout.widgets[cameraId].visible = true;
        LAYOUT.saveLayout(this.layout);
        if (this.route === C.ROUTES.LIVE) {
          this.$nextTick(() => {
            this.setupLiveWallObservers();
            this.recomputeAutoGrid();
            const cam = this.cameras.find((c) => c.id === cameraId);
            const eff = this.effectiveStateFor(cameraId);
            if (cam && cam.enabled && !this.isCameraPaused(cam) && !(eff && eff.connection === "idle" && !eff.should_record)) {
              this.connectCameraStream(cameraId);
            }
          });
        }
      },
      toggleWidgetVisibility(camera) {
        if (this.isWidgetVisible(camera.id)) {
          this.hideWidget(camera);
        } else {
          this.showWidget(camera.id);
        }
      },
      showAllWidgets() {
        for (const id of this.layout.order) {
          this.layout.widgets[id].visible = true;
        }
        LAYOUT.saveLayout(this.layout);
        this.$nextTick(() => {
          this.setupLiveWallObservers();
          this.recomputeAutoGrid();
          this.syncVisibleStreams();
        });
      },
      reorderWidget(cameraId, delta) {
        this.layout.order = LAYOUT.moveWidget(this.layout.order, cameraId, delta);
        this.layout.mode = C.LIVE_GRID.MODE_MANUAL;
        LAYOUT.saveLayout(this.layout);
      },
      resetWidgetLayout() {
        const prevLayout = JSON.parse(JSON.stringify(this.layout));
        this.maximizedCameraId = null;
        this.widgetsMenuOpen = false;
        this.layout = LAYOUT.resetLayout(this.cameras);
        LAYOUT.saveLayout(this.layout);
        this.$nextTick(() => {
          this.setupLiveWallObservers();
          this.recomputeAutoGrid();
          this.syncVisibleStreams();
        });
        this.pushToast("Live widget layout reset", "info", {
          label: "Undo",
          handler: () => {
            this.layout = prevLayout;
            LAYOUT.saveLayout(this.layout);
            this.$nextTick(() => {
              this.setupLiveWallObservers();
              this.recomputeAutoGrid();
              this.syncVisibleStreams();
            });
            this.pushToast("Layout restored", "info");
          },
        });
      },

      // --- Per-Camera Telemetry, Pause & WebRTC Controls ---
      cameraNameById(cameraId) {
        const cam = this.cameras.find((c) => c.id === cameraId);
        return cam ? cam.name : cameraId;
      },
      workerFor(cameraId) {
        return (this.health.workers && this.health.workers[cameraId]) || null;
      },
      effectiveStateFor(cameraId) {
        return (this.health.camera_states && this.health.camera_states[cameraId]) || null;
      },
      cameraDegradedReason(cameraId) {
        return (this.health.degraded_cameras && this.health.degraded_cameras[cameraId]) || null;
      },
      effectiveRecordingFor(camera) {
        if (!camera) return "stopped";
        return LIVE.effectiveRecordingState(
          camera,
          this.effectiveStateFor(camera.id),
          this.health.storage_healthy !== false,
          this.isCameraPaused(camera)
        );
      },
      cameraConnectionState(camera) {
        if (!camera || camera.enabled === false) return "disabled";
        if (this.isCameraPaused(camera)) return "paused";
        const st = this.streamStates[camera.id];
        if (st === "playing") return "live";
        if (st === "busy" || st === "wake_timeout") return st;
        const eff = this.effectiveStateFor(camera.id);
        if (eff && eff.connection) {
          if (eff.connection === "idle" && !eff.should_record && !this.manualAwakeCameraIds[camera.id]) {
            return "idle";
          }
          return eff.connection;
        }
        return st === "idle" ? "idle" : "offline";
      },
      cameraFaultCopy(camera) {
        return LIVE.resolveFaultCopy(this.cameraConnectionState(camera));
      },
      cameraFaultSinceLabel(camera) {
        if (!camera) return null;
        return LIVE.formatSinceTime(
          this.faultSinceMap[camera.id],
          this.displayTimezone,
          this.nowMs
        );
      },
      isTileFaultOrDisconnected(camera) {
        if (!camera || camera.enabled === false || this.isCameraPaused(camera)) {
          return false;
        }
        const vs = this.cameraVisualState(camera);
        if (vs === "idle" || vs === "waking" || vs === "loading") {
          return false;
        }
        if (vs === "busy" || vs === "wake_timeout" || vs === "offline") {
          return true;
        }
        // Writer stall: video is live, storage is healthy, but recording is faulted.
        return (
          vs === "live" &&
          this.effectiveRecordingFor(camera) === "fault" &&
          this.health.storage_healthy !== false
        );
      },
      _syncFaultTimestamps() {
        const now = Date.now();
        const nextMap = Object.assign({}, this.faultSinceMap);
        for (const cam of this.cameras) {
          const effRec = this.effectiveRecordingFor(cam);
          const conn = this.cameraConnectionState(cam);
          const faulted =
            effRec === "fault" ||
            (cam.enabled !== false &&
              !this.isCameraPaused(cam) &&
              (conn === "busy" || conn === "wake_timeout"));
          if (faulted) {
            if (nextMap[cam.id] == null) {
              nextMap[cam.id] = now;
            }
          } else {
            delete nextMap[cam.id];
          }
        }
        this.faultSinceMap = nextMap;
        if (this.health.storage_healthy === false) {
          if (this.storageFaultSinceMs == null) {
            this.storageFaultSinceMs = now;
          }
        } else {
          this.storageFaultSinceMs = null;
        }
      },
      _computeAttentionNow() {
        const pausedIds = new Set();
        for (const cam of this.cameras) {
          if (this.isCameraPaused(cam)) pausedIds.add(cam.id);
        }
        return LIVE.buildAttentionItems({
          cameras: this.cameras,
          cameraStates: this.health.camera_states || {},
          streamStates: this.streamStates || {},
          pausedCameraIds: pausedIds,
          faultSinceMap: this.faultSinceMap,
          storageHealthy: this.health.storage_healthy !== false,
          storageReason: this.health.storage_reason || "",
          storageFaultSinceMs: this.storageFaultSinceMs,
          telemetryLoaded: this.telemetryLoaded,
          lastTelemetryAtMs: this.lastTelemetryAtMs,
          nowMs: this.nowMs,
          displayTz: this.displayTimezone,
        });
      },
      evaluateAttention(immediate = false) {
        const next = this._computeAttentionNow();
        if (immediate) {
          if (this._attnTimer) {
            clearTimeout(this._attnTimer);
            this._attnTimer = null;
          }
          this.attentionItems = next;
          if (next.length <= 1) this.attentionExpanded = false;
          return;
        }
        const curIds = this.attentionItems.map((i) => i.id).join(",");
        const nextIds = next.map((i) => i.id).join(",");
        if (curIds === nextIds) {
          this.attentionItems = next;
          return;
        }
        const delay =
          next.length > this.attentionItems.length
            ? C.TIMINGS_MS.ATTN_SHOW_DEBOUNCE
            : C.TIMINGS_MS.ATTN_CLEAR_DEBOUNCE;
        if (this._attnTimer) clearTimeout(this._attnTimer);
        this._attnTimer = setTimeout(() => {
          this._attnTimer = null;
          this.attentionItems = this._computeAttentionNow();
          if (this.attentionItems.length <= 1) this.attentionExpanded = false;
        }, delay);
      },
      cooldownLeft(camera) {
        if (!camera) return 0;
        const until = this.retryCooldowns[camera.id] || 0;
        return Math.max(0, Math.ceil((until - this.nowMs) / 1000));
      },
      retryCameraWithCooldown(camera) {
        if (!camera || this.cooldownLeft(camera) > 0) return;
        this.retryCooldowns = Object.assign({}, this.retryCooldowns, {
          [camera.id]: Date.now() + C.TIMINGS_MS.RETRY_COOLDOWN,
        });
        this.manualAwakeCameraIds[camera.id] = true;
        this.streamStates = Object.assign({}, this.streamStates, { [camera.id]: "connecting" });
        this.connectCameraStream(camera.id);
      },
      wakeIdleCamera(camera) {
        if (!camera) return;
        this.manualAwakeCameraIds[camera.id] = true;
        this.streamStates = Object.assign({}, this.streamStates, { [camera.id]: "connecting" });
        this.connectCameraStream(camera.id);
      },
      releaseIdleCameraLeases() {
        const ids = Object.keys(this.manualAwakeCameraIds || {});
        for (const id of ids) {
          const eff = this.effectiveStateFor(id);
          if (eff && !eff.should_record) {
            delete this.manualAwakeCameraIds[id];
            playerPool.disconnect(id);
            this.streamStates = Object.assign({}, this.streamStates, { [id]: "idle" });
          }
        }
      },
      focusOrInspectCamera(cameraId) {
        const cam = this.cameras.find((c) => c.id === cameraId);
        if (!cam) return;
        if (!this.isWidgetVisible(cam.id) || this.route !== C.ROUTES.LIVE) {
          this.openCameraSheet(cam, "nvr");
          return;
        }
        this.highlightedCameraId = cam.id;
        const el = document.querySelector(`[data-cam-tile="${cam.id}"]`);
        if (el) {
          el.scrollIntoView({ behavior: "smooth", block: "center" });
          if (typeof el.focus === "function") el.focus({ preventScroll: true });
        }
        setTimeout(() => {
          if (this.highlightedCameraId === cam.id) {
            this.highlightedCameraId = null;
          }
        }, C.TIMINGS_MS.TILE_HIGHLIGHT);
      },
      cameraConnectionDotClass(camera) {
        if (!camera || camera.enabled === false) {
          return "bg-text-muted";
        }
        if (this.isCameraPaused(camera)) {
          return "bg-status-warn";
        }
        const st = this.streamStates[camera.id];
        if (st === "playing") {
          return "bg-status-ok";
        }
        if (st === "busy" || st === "wake_timeout") {
          return "bg-status-warn";
        }
        const eff = this.effectiveStateFor(camera.id);
        if (eff) {
          if (eff.connection === "live") return "bg-status-ok";
          if (eff.connection === "waking" || eff.connection === "paused") return "bg-status-warn";
          if (eff.connection === "idle" || eff.connection === "disabled") return "bg-text-muted";
          return "bg-status-error";
        }
        return this.isCameraOnline(camera) ? "bg-status-ok" : "bg-status-error";
      },
      cameraConnectionTitle(camera) {
        if (!camera || camera.enabled === false) return "Camera Disabled";
        if (this.isCameraPaused(camera)) return "Paused for Mobile App";
        const st = this.streamStates[camera.id];
        if (st === "playing") return "Live stream connected";
        if (st === "busy") return "Camera Busy (Mobile App Active)";
        if (st === "wake_timeout") return "Couldn't Wake Camera";
        const eff = this.effectiveStateFor(camera.id);
        if (eff) {
          if (eff.connection === "live") return "Live stream connected";
          if (eff.connection === "waking") return "Waking camera...";
          if (eff.connection === "idle") return "Idle (On-Demand)";
          if (eff.connection === "paused") return "Paused for Mobile App";
          if (eff.connection === "disabled") return "Camera Disabled";
        }
        return "Offline / Connecting";
      },
      /**
       * Resolve explicit observed-write recording status badge for Live View tile titlebar.
       * @param {{id: string, enabled?: boolean, recording_mode?: string, timezone?: string}} camera
       * @returns {{label: string, cssClass: string, dotClass: string, title: string}}
       */
      cameraRecordingBadge(camera) {
        if (!camera || camera.enabled === false) {
          return {
            label: "Disabled",
            cssClass: "ui-status-muted",
            dotClass: "bg-text-muted",
            title: "Camera disabled — recording stopped",
          };
        }
        if (this.isCameraPaused(camera)) {
          return {
            label: "Paused 15m",
            cssClass: "ui-status-warn",
            dotClass: "bg-status-warn",
            title: "Paused for mobile app",
          };
        }
        const eff = this.effectiveStateFor(camera.id);
        const rec = this.effectiveRecordingFor(camera);
        if (rec === "recording") {
          return {
            label: "REC",
            cssClass: "ui-status-error",
            dotClass: "bg-status-error",
            title: "Actively writing verified fMP4 segments to USB storage",
          };
        }
        if (rec === "starting") {
          return {
            label: "Starting",
            cssClass: "ui-status-warn",
            dotClass: "bg-status-warn",
            title: "Recording requested — awaiting first verified fMP4 segment",
          };
        }
        if (rec === "fault") {
          const copy = this.cameraFaultCopy(camera);
          const isWarn = copy.tone === "warn";
          return {
            label: "REC Fault",
            cssClass: isWarn ? "ui-status-warn" : "ui-status-error",
            dotClass: isWarn ? "bg-status-warn" : "bg-status-error",
            title: copy.title,
          };
        }
        if (rec === "live_only") {
          return {
            label: "Live Only",
            cssClass: "ui-status-muted",
            dotClass: "bg-text-muted",
            title: "Live Only mode — no background recording",
          };
        }
        if (rec === "scheduled_idle") {
          const nextLbl =
            eff && eff.next_transition_utc
              ? SCHED.formatNextTransitionLabel(
                  eff.next_transition_utc,
                  camera.timezone || this.displayTimezone,
                  this.use24HourClock
                )
              : "";
          return {
            label: "Scheduled · Idle",
            cssClass: "ui-status-muted",
            dotClass: "bg-text-muted",
            title: nextLbl
              ? `Scheduled idle — next recording window at ${nextLbl}`
              : "Scheduled recording idle",
          };
        }
        if (rec === "stopped") {
          return {
            label: "Stopped",
            cssClass: "ui-status-muted",
            dotClass: "bg-text-muted",
            title: "Recording stopped",
          };
        }
        return {
          label: SCHED.modeLabel(camera.recording_mode),
          cssClass: "ui-status-muted",
          dotClass: "bg-text-muted",
          title: "Recording mode status loading",
        };
      },
      isCameraPaused(camera) {
        if (!camera.paused_until_utc) return false;
        return Date.parse(camera.paused_until_utc) > this.nowMs;
      },
      pauseRemainingLabel(camera) {
        if (!camera.paused_until_utc) return "00:00";
        const remSec = (Date.parse(camera.paused_until_utc) - this.nowMs) / 1000;
        return formatCountdown(remSec);
      },
      hdRevertLabel(camera) {
        if (camera.network_scope !== "wan_4g") return "";
        const deadline = this.hdRevertDeadlines[camera.id];
        if (!deadline || deadline <= this.nowMs) return "";
        const minsLeft = Math.ceil((deadline - this.nowMs) / 60000);
        return `(${minsLeft}m)`;
      },
      activeStreamProfile(camera) {
        const w = this.workerFor(camera.id);
        return w && typeof w.active_stream === "number" ? w.active_stream : camera.default_stream;
      },
      cameraThroughputLabel(camera) {
        const w = this.workerFor(camera.id);
        return w && typeof w.bytes_rx === "number" ? formatBytes(w.bytes_rx) : "0 B";
      },
      isCameraOnline(camera) {
        const w = this.workerFor(camera.id);
        if (w && w.state === "streaming") return true;
        return this.streamStates[camera.id] === "playing";
      },
      isCameraStreamLive(camera) {
        return this.streamStates[camera.id] === "playing";
      },
      /**
       * Resolve honest tile UI status:
       * "disabled" | "paused" | "live" | "waking" | "busy" | "wake_timeout" | "loading" | "offline".
       * Never shows "offline" while initial health/WHEP handshake or on-demand wake is in flight,
       * and never blocks Live View when USB storage is degraded (REC Fault surfaces that separately).
       * @param {{id: string, enabled?: boolean, paused_until_utc?: string|null}} camera
       * @returns {"disabled"|"paused"|"live"|"waking"|"busy"|"wake_timeout"|"loading"|"offline"}
       */
      cameraVisualState(camera) {
        if (camera && camera.enabled === false) {
          return "disabled";
        }
        if (this.isCameraPaused(camera)) {
          return "paused";
        }
        const st = this.streamStates[camera.id];
        if (st === "playing") {
          return "live";
        }
        if (st === "disabled" || st === "paused" || st === "busy" || st === "wake_timeout") {
          return st;
        }
        const eff = this.effectiveStateFor(camera.id);
        const w = this.workerFor(camera.id);
        if (
          st === "idle" ||
          (eff &&
            eff.connection === "idle" &&
            !eff.should_record &&
            !this.manualAwakeCameraIds[camera.id] &&
            st !== "connecting")
        ) {
          return "idle";
        }
        if (!st || st === "connecting") {
          if (
            (eff && (eff.connection === "waking" || eff.connection === "idle")) ||
            (w && w.state === "idle")
          ) {
            return "waking";
          }
          return "loading";
        }
        return "offline";
      },
      cameraHasLight(camera) {
        return CFG.hasLightCapability(camera);
      },
      isCameraLightOn(camera) {
        return Boolean(this.lightStates[camera.id]);
      },
      cameraZoom(cameraId) {
        return this.zoomLevels[cameraId] || C.LIVE_DEFAULT_ZOOM;
      },
      clearTileInfoTimer() {
        if (this._tileInfoTimer) {
          clearTimeout(this._tileInfoTimer);
          this._tileInfoTimer = null;
        }
      },
      toggleZoomMenu(cameraId) {
        this.clearTileInfoTimer();
        this.tileInfoCamId = null;
        this.tileMoreCamId = null;
        this.tilePauseConfirmCamId = null;
        this.zoomMenuCamId = this.zoomMenuCamId === cameraId ? null : cameraId;
        this.pokeTileChrome(cameraId);
      },
      toggleTileInfo(cameraId) {
        this.clearTileInfoTimer();
        this.tileMoreCamId = null;
        this.zoomMenuCamId = null;
        this.tilePauseConfirmCamId = null;
        const opening = this.tileInfoCamId !== cameraId;
        this.tileInfoCamId = opening ? cameraId : null;
        if (opening) {
          this._tileInfoTimer = setTimeout(() => {
            if (this.tileInfoCamId === cameraId) {
              this.tileInfoCamId = null;
            }
            this._tileInfoTimer = null;
          }, C.TIMINGS_MS.TILE_INFO_AUTO_HIDE);
        }
        this.pokeTileChrome(cameraId);
      },
      toggleTileMore(cameraId) {
        this.clearTileInfoTimer();
        this.tileInfoCamId = null;
        this.zoomMenuCamId = null;
        this.tilePauseConfirmCamId = null;
        this.tileMoreCamId = this.tileMoreCamId === cameraId ? null : cameraId;
        this.pokeTileChrome(cameraId);
      },
      closeTileOverlays(cameraId = null) {
        if (cameraId === null || this.tileInfoCamId === cameraId) {
          this.clearTileInfoTimer();
          this.tileInfoCamId = null;
        }
        if (cameraId === null || this.tileMoreCamId === cameraId) this.tileMoreCamId = null;
        if (cameraId === null || this.zoomMenuCamId === cameraId) this.zoomMenuCamId = null;
        if (cameraId === null || this.tilePauseConfirmCamId === cameraId) {
          this.tilePauseConfirmCamId = null;
        }
      },
      isTileChromeVisible(camera) {
        if (!camera) return true;
        const eff = this.effectiveStateFor(camera.id);
        const hasOpenOverlay = Boolean(
          this.tileInfoCamId === camera.id ||
            this.tileMoreCamId === camera.id ||
            this.zoomMenuCamId === camera.id ||
            this.tilePauseConfirmCamId === camera.id
        );
        if (
          LAYOUT.shouldPinTileChrome({
            visualState: this.cameraVisualState(camera),
            recordingState: eff ? eff.recording : null,
            hasOpenOverlay,
            isPaused: this.isCameraPaused(camera),
          })
        ) {
          return true;
        }
        return Boolean(this.hudVisible[camera.id]);
      },
      pokeTileChrome(cameraId) {
        this.hudVisible = Object.assign({}, this.hudVisible, { [cameraId]: true });
        if (this.hudTimers[cameraId]) clearTimeout(this.hudTimers[cameraId]);
        this.hudTimers[cameraId] = setTimeout(() => {
          const tileEl = document.querySelector(`[data-cam-tile="${cameraId}"]`);
          if (tileEl && tileEl.contains(document.activeElement)) {
            this.pokeTileChrome(cameraId);
            return;
          }
          this.hudVisible = Object.assign({}, this.hudVisible, { [cameraId]: false });
        }, C.TIMINGS_MS.HUD_AUTO_HIDE);
      },
      hideTileChrome(cameraId) {
        if (this.hudTimers[cameraId]) {
          clearTimeout(this.hudTimers[cameraId]);
          delete this.hudTimers[cameraId];
        }
        this.hudVisible = Object.assign({}, this.hudVisible, { [cameraId]: false });
      },
      clearAllHudTimers() {
        this.clearTileInfoTimer();
        for (const id of Object.keys(this.hudTimers || {})) {
          clearTimeout(this.hudTimers[id]);
        }
        this.hudTimers = {};
      },
      handleTileStageClick(camera) {
        if (this._panMoved) {
          this._panMoved = false;
          return;
        }
        const hasOpen =
          this.tileInfoCamId === camera.id ||
          this.tileMoreCamId === camera.id ||
          this.zoomMenuCamId === camera.id ||
          this.tilePauseConfirmCamId === camera.id;
        if (hasOpen) {
          this.closeTileOverlays(camera.id);
          this.pokeTileChrome(camera.id);
          return;
        }
        if (this.hudVisible[camera.id]) {
          this.hideTileChrome(camera.id);
        } else {
          this.pokeTileChrome(camera.id);
        }
      },
      tileDetailsRows(camera) {
        return LAYOUT.buildTileDetailsSummary({
          networkScope: camera.network_scope,
          sessionDataLabel: this.cameraThroughputLabel(camera),
          streamLabel: this.activeStreamProfile(camera) === 0 ? "Main HD" : "Sub SD",
          hdRevertLabel: this.hdRevertLabel(camera),
          recordingModeLabel: this.recordingModeLabel(camera.recording_mode),
          statusLabel: this.cameraConnectionTitle(camera),
        });
      },
      async requestPauseForAppFromTile(camera) {
        if (!camera || !this.isAdmin) return;
        const eff = this.effectiveStateFor(camera.id);
        const isActivelyRecording = Boolean(eff && eff.recording === "recording");
        if (isActivelyRecording && this.tilePauseConfirmCamId !== camera.id) {
          this.tilePauseConfirmCamId = camera.id;
          return;
        }
        this.closeTileOverlays(camera.id);
        await this.pauseForApp(camera);
      },
      setCameraZoom(cameraId, level) {
        const numeric = Number(level);
        const safe = C.LIVE_ZOOM_LEVELS.includes(numeric) ? numeric : C.LIVE_DEFAULT_ZOOM;
        this.zoomLevels = Object.assign({}, this.zoomLevels, { [cameraId]: safe });
        this.zoomPan = Object.assign({}, this.zoomPan, { [cameraId]: { x: 0, y: 0 } });
        this.zoomMenuCamId = null;
        const videoEl = document.getElementById(`nvr-video-${cameraId}`);
        console.info("[NVR-ZOOM]", {
          cameraId,
          zoom: safe,
          transform: this.cameraVideoTransform(cameraId),
          videoWidth: videoEl ? videoEl.videoWidth : 0,
          videoHeight: videoEl ? videoEl.videoHeight : 0,
          clientWidth: videoEl ? videoEl.clientWidth : 0,
          clientHeight: videoEl ? videoEl.clientHeight : 0,
          readyState: videoEl ? videoEl.readyState : -1,
        });
      },
      cameraVideoTransform(cameraId) {
        const z = this.cameraZoom(cameraId);
        if (z <= C.LIVE_DEFAULT_ZOOM) {
          return "scale(1)";
        }
        const pan = this.zoomPan[cameraId] || { x: 0, y: 0 };
        return `scale(${z}) translate(${pan.x}px, ${pan.y}px)`;
      },
      startVideoPan(cameraId, event) {
        const z = this.cameraZoom(cameraId);
        if (z <= C.LIVE_DEFAULT_ZOOM) return;
        this.panningCamId = cameraId;
        this._panMoved = false;
        const rect = event.currentTarget.getBoundingClientRect();
        const startX = event.clientX;
        const startY = event.clientY;
        const orig = this.zoomPan[cameraId] || { x: 0, y: 0 };
        const maxPanX = (rect.width * (z - 1)) / (2 * z);
        const maxPanY = (rect.height * (z - 1)) / (2 * z);
        const onMove = (mv) => {
          if (
            Math.hypot(mv.clientX - startX, mv.clientY - startY) >=
            C.LIVE_TILE.PAN_DRAG_THRESHOLD_PX
          ) {
            this._panMoved = true;
          }
          const dx = (mv.clientX - startX) / z;
          const dy = (mv.clientY - startY) / z;
          this.zoomPan = Object.assign({}, this.zoomPan, {
            [cameraId]: {
              x: Math.max(-maxPanX, Math.min(maxPanX, orig.x + dx)),
              y: Math.max(-maxPanY, Math.min(maxPanY, orig.y + dy)),
            },
          });
        };
        const onUp = () => {
          this.panningCamId = null;
          window.removeEventListener("pointermove", onMove);
          window.removeEventListener("pointerup", onUp);
        };
        window.addEventListener("pointermove", onMove);
        window.addEventListener("pointerup", onUp);
      },
      captureVisibleLastFrames() {
        const nextFrames = Object.assign({}, this.lastFrames);
        for (const cam of this.visibleCameras) {
          const el = document.getElementById(`nvr-video-${cam.id}`);
          const dataUrl = PLAYER.captureVideoFrameDataUrl(el);
          if (dataUrl) {
            nextFrames[cam.id] = dataUrl;
          }
        }
        this.lastFrames = nextFrames;
      },
      async toggleCameraLight(camera) {
        console.info("[NVR-LIGHT] click", {
          cameraId: camera.id,
          isAdmin: this.isAdmin,
          role: this.authStatus.role,
          busy: Boolean(this.lightBusy[camera.id]),
          current: Boolean(this.lightStates[camera.id]),
          hasLight: this.cameraHasLight(camera),
        });
        if (!this.isAdmin || this.lightBusy[camera.id]) return;
        const prev = Boolean(this.lightStates[camera.id]);
        const next = !prev;
        this.lightBusy = Object.assign({}, this.lightBusy, { [camera.id]: true });
        this.lightStates = Object.assign({}, this.lightStates, { [camera.id]: next });
        try {
          const resp = await API.patchCameraHardwareSettings(
            camera.id,
            {
              V2: {
                "R/LightManCtrl": {
                  Operate: next ? "ON" : "OFF",
                  DurSec: next ? C.IPCAM.LIGHT_ON_DURATION_SEC : 0,
                },
              },
            },
            false
          );
          console.info("[NVR-LIGHT] response", { cameraId: camera.id, next, resp });
          this.pushToast(`${camera.name} light turned ${next ? "ON" : "OFF"}`, "info");
        } catch (err) {
          console.error("[NVR-LIGHT] error", { cameraId: camera.id, err });
          this.lightStates = Object.assign({}, this.lightStates, { [camera.id]: prev });
          this.pushToast(err.detail || "Failed to toggle camera light", "error");
        } finally {
          this.lightBusy = Object.assign({}, this.lightBusy, { [camera.id]: false });
        }
      },
      cameraOfflineLabel(camera) {
        if (!this.health.storage_healthy) {
          return `Storage Offline (${this.health.storage_reason})`;
        }
        const w = this.workerFor(camera.id);
        if (w && w.last_error) return w.last_error;
        if (w && w.state === "starting") return "Connecting to camera...";
        return "Stream Offline";
      },
      syncVisibleStreams(forceReconnect = false) {
        if (this.route !== C.ROUTES.LIVE) return;
        for (const cam of this.visibleCameras) {
          if (!cam.enabled) {
            playerPool.disconnect(cam.id);
            this.streamStates = Object.assign({}, this.streamStates, { [cam.id]: "offline" });
            continue;
          }
          if (this.isCameraPaused(cam)) {
            continue;
          }
          const eff = this.effectiveStateFor(cam.id);
          if (
            eff &&
            eff.connection === "idle" &&
            !eff.should_record &&
            !this.manualAwakeCameraIds[cam.id]
          ) {
            playerPool.disconnect(cam.id);
            this.streamStates = Object.assign({}, this.streamStates, { [cam.id]: "idle" });
            continue;
          }
          if (!forceReconnect && playerPool.hasSession(cam.id)) {
            continue;
          }
          this.connectCameraStream(cam.id);
        }
      },
      connectCameraStream(cameraId, preferOpusAudio = null, startUnmuted = false) {
        const videoEl = document.getElementById(`nvr-video-${cameraId}`);
        if (!videoEl) return;
        const cam = this.cameras.find((c) => c.id === cameraId) || null;
        const worker = this.workerFor(cameraId);
        const streamIsOnline = Boolean(
          (worker && worker.state === "streaming") || (cam && cam.driver === "rtsp")
        );
        const useOpus =
          preferOpusAudio !== null
            ? Boolean(preferOpusAudio)
            : Boolean(streamIsOnline && (!cam || cam.record_audio !== false));
        const useCompat = this.preferH264Compat || !this.hevcSupported;
        playerPool.connect(
          cameraId,
          videoEl,
          useCompat,
          (state) => {
            this.streamStates = Object.assign({}, this.streamStates, { [cameraId]: state });
            if (state === "offline" || state === "error" || state === "busy" || state === "wake_timeout") {
              this.unmutedCameraIds = playerPool.unmutedCameraIds;
              this._syncFaultTimestamps();
              this.evaluateAttention(false);
            }
            if (state === "playing") {
              this.unmutedCameraIds = playerPool.unmutedCameraIds;
              this.pokeTileChrome(cameraId);
              this._syncFaultTimestamps();
              this.evaluateAttention(true);
              const eff = this.effectiveStateFor(cameraId);
              if (!eff || eff.connection !== "live") {
                this.refreshHealth();
              }
              setTimeout(() => {
                const snap = PLAYER.captureVideoFrameDataUrl(videoEl);
                if (snap) {
                  this.lastFrames = Object.assign({}, this.lastFrames, { [cameraId]: snap });
                }
              }, C.TIMINGS_MS.FRAME_CAPTURE_DELAY);
            }
          },
          startUnmuted,
          this.allowMultiAudio,
          () => {
            this.unmutedCameraIds = playerPool.unmutedCameraIds;
            this.pushToast("Live audio ready — tap speaker once to play", "info");
          },
          useOpus
        );
      },
      enableH264Compat() {
        this.preferH264Compat = true;
        writeBoolPref(C.STORAGE_KEYS.COMPAT_H264_PREF, true);
        this.syncVisibleStreams(true);
        this.pushToast("Switched live player to H.264 Compat mode", "info");
      },
      togglePreferH264Compat() {
        this.preferH264Compat = !this.preferH264Compat;
        writeBoolPref(C.STORAGE_KEYS.COMPAT_H264_PREF, this.preferH264Compat);
        this.syncVisibleStreams(true);
      },
      toggleAllowMultiAudio() {
        this.allowMultiAudio = !this.allowMultiAudio;
        writeBoolPref(C.STORAGE_KEYS.MULTI_AUDIO_PREF, this.allowMultiAudio);
        this.unmutedCameraIds = playerPool.applyMultiAudioPolicy(this.allowMultiAudio);
      },
      isCameraUnmuted(cameraId) {
        return this.unmutedCameraIds.includes(cameraId);
      },
      toggleMute(cameraId) {
        const currentlyUnmuted = this.isCameraUnmuted(cameraId);
        console.info("[NVR-AUDIO] toggleMute", {
          cameraId,
          currentlyUnmuted,
          hasAudioTrack: playerPool.hasAudioTrack(cameraId),
          allowMultiAudio: this.allowMultiAudio,
        });
        if (!currentlyUnmuted && !playerPool.hasAudioTrack(cameraId)) {
          // Raw HEVC+AAC stream lacks WebRTC Opus audio -> upgrade this tile to _live Opus stream
          const videoEl = document.getElementById(`nvr-video-${cameraId}`);
          if (videoEl) {
            videoEl.muted = false;
            if (typeof videoEl.play === "function") {
              const p = videoEl.play();
              if (p && typeof p.catch === "function") p.catch(() => {});
            }
          }
          if (!this.allowMultiAudio) {
            for (const id of this.unmutedCameraIds) {
              const other = document.getElementById(`nvr-video-${id}`);
              if (other) other.muted = true;
            }
            this.unmutedCameraIds = [cameraId];
          } else if (!this.unmutedCameraIds.includes(cameraId)) {
            this.unmutedCameraIds = this.unmutedCameraIds.concat([cameraId]);
          }
          this.pushToast("Enabling live Opus audio...", "info");
          this.connectCameraStream(cameraId, true, true);
          return;
        }
        this.unmutedCameraIds = playerPool.toggleMute(cameraId, this.allowMultiAudio);
        const targetVideo = document.getElementById(`nvr-video-${cameraId}`);
        if (targetVideo && !targetVideo.muted && typeof targetVideo.play === "function") {
          const p = targetVideo.play();
          if (p && typeof p.catch === "function") p.catch(() => {});
        }
      },
      revealHud(cameraId) {
        this.pokeTileChrome(cameraId);
      },
      async switchStream(camera, profile) {
        try {
          await API.switchCameraStream(camera.id, profile);
          if (camera.network_scope === "wan_4g" && profile === 0) {
            const mins = camera.auto_revert_min || C.AUTO_REVERT_DEFAULT_MIN;
            this.hdRevertDeadlines[camera.id] = Date.now() + mins * 60000;
          } else {
            delete this.hdRevertDeadlines[camera.id];
          }
          await this.refreshHealth();
          this.pushToast(
            `${camera.name} switched to ${profile === 0 ? "Main HD" : "Sub SD"}`,
            "info"
          );
        } catch (err) {
          this.pushToast(err.detail || "Failed to switch stream", "error");
        }
      },
      async pauseForApp(camera) {
        try {
          const resp = await API.pauseCamera(camera.id, C.PAUSE_APP_DEFAULT_MIN);
          const until = resp && resp.result && resp.result.paused_until_utc;
          if (until) camera.paused_until_utc = until;
          delete this.manualAwakeCameraIds[camera.id];
          await playerPool.disconnect(camera.id);
          this._syncFaultTimestamps();
          this.evaluateAttention(true);
          this.pushToast(`${camera.name} paused for mobile app (15m)`, "info");
        } catch (err) {
          this.pushToast(err.detail || "Failed to pause camera", "error");
        }
      },
      async resumeCamera(camera) {
        try {
          await API.resumeCamera(camera.id);
          camera.paused_until_utc = null;
          this._syncFaultTimestamps();
          this.evaluateAttention(true);
          this.$nextTick(() => this.connectCameraStream(camera.id));
          this.pushToast(`${camera.name} resumed`, "info");
        } catch (err) {
          this.pushToast(err.detail || "Failed to resume camera", "error");
        }
      },
      async pauseAllCameras() {
        this.mobileMenuOpen = false;
        const wanCams = this.cameras.filter((c) => c.network_scope === "wan_4g");
        for (const cam of wanCams) {
          await this.pauseForApp(cam);
        }
      },
      downloadSnapshot(camera) {
        const ts = new Date().toISOString().replace(/[:.]/g, "-");
        const safeName = String(camera.name || camera.id).replace(/[^a-zA-Z0-9_-]+/g, "_");
        const videoEl = document.getElementById(`nvr-video-${camera.id}`);
        const dataUrl = PLAYER.captureVideoFrameDataUrl(videoEl, PLAYER.SNAPSHOT_JPEG_QUALITY);
        const link = document.createElement("a");
        link.href = dataUrl || `/api/cameras/${encodeURIComponent(camera.id)}/snapshot`;
        link.download = `${safeName}_${ts}.jpg`;
        document.body.appendChild(link);
        link.click();
        document.body.removeChild(link);
        this.pushToast(
          dataUrl ? `Snapshot saved for ${camera.name}` : `Snapshot requested for ${camera.name}`,
          "info"
        );
      },

      // --- View 2: Player-First Recordings, Dual-<video> Engine & Multi-Cam Timeline ---
      formatBytes,
      formatLocalTime(isoUtc) {
        return REC.formatLocalTime(isoUtc, this.displayTimezone);
      },
      formatDuration(sec) {
        return REC.formatDurationMmSs(sec);
      },
      recFormatDurationHuman(sec) {
        return REC.formatDurationHuman(sec);
      },

      _ensureRecPlayerAttached() {
        if (!this._recPlayer) return;
        const slotA = document.getElementById("nvr-rec-video-a");
        const slotB = document.getElementById("nvr-rec-video-b");
        if (slotA || slotB) {
          this._recPlayer.attachElements(slotA, slotB);
        }
      },

      initRecordingsWorkspace() {
        if (!this.authStatus.authenticated) return;
        if (
          this.cameras.length > 0 &&
          (!this.recActiveCameraId || !this.cameras.some((c) => c.id === this.recActiveCameraId))
        ) {
          this.recActiveCameraId = this.cameras[0].id;
        }
        if (!this._recPlayer) {
          this._recPlayer = REC_PLAYER.createContinuousPlayer({
            onStateChange: (snap) => {
              this.recPlayerSnap = Object.assign({}, snap);
              this.redrawRecTimeline();
            },
            onFaultGapSkipped: (info) => {
              const durLabel = REC.formatDurationHuman(info.durationSec || 0);
              const label = `Skipped ${durLabel} offline gap (${info.label})`;
              this.recSkippedGapNotice = label;
              this.recSrAnnouncement = label;
              clearTimeout(this._recSkipNoticeTimer);
              this._recSkipNoticeTimer = setTimeout(() => {
                this.recSkippedGapNotice = "";
              }, C.RECORDINGS_PLAYER.SKIP_GAP_NOTICE_MS);
            },
            onCompatFallback: () => {
              this.pushToast("Switched recording player to H.264 compatibility mode", "info");
            },
            onError: (msg) => {
              this.pushToast(msg || "Recording playback error", "error");
            },
          });
          this._recPlayer.setSkipGaps(this.recPlayerSnap.skipGaps);
        }

        if (!this._recSyncCoordinator && REC_SYNC) {
          this._recSyncCoordinator = REC_SYNC.createSyncCoordinator({
            onTilesChanged: (states) => {
              this.recSyncTileStates = states;
            },
          });
        }
        if (this._recSyncCoordinator) {
          this._recSyncCoordinator.setEnabled(this.recSyncMode);
        }

        this.$nextTick(() => {
          this._ensureRecPlayerAttached();
          this.attachRecTimelineLanes();
          if (this.recSyncMode) {
            this.refreshRecSyncTiles(true);
          }
        });

        clearInterval(this._recSyncTimer);
        this._recSyncTimer = setInterval(() => {
          if (
            this.route !== C.ROUTES.RECORDINGS ||
            this.recViewMode !== "player" ||
            !this.recSyncMode ||
            !this._recSyncCoordinator
          ) {
            return;
          }
          const secIds = this.recSyncSecondaryCameras.map((c) => c.id);
          if (secIds.length === 0) return;
          this._recSyncCoordinator.syncToMaster(
            secIds,
            this.recEffectivePlayheadMs,
            Boolean(this.recPlayerSnap.playing),
            false
          );
        }, C.RECORDINGS_PLAYER.SYNC_DRIFT_INTERVAL_MS);

        clearInterval(this._recHatchTimer);
        this._recHatchTimer = setInterval(() => {
          if (this.route !== C.ROUTES.RECORDINGS || this.recViewMode !== "player") return;
          this._recHatchOffset = (this._recHatchOffset + 1) % C.TIMELINE.HATCH_STEP_PX;
          this.redrawRecTimeline();
        }, 250);

        this.loadRecordings();
      },

      teardownRecordingsWorkspace() {
        if (this._recAbortCtrl) {
          this._recAbortCtrl.abort();
          this._recAbortCtrl = null;
        }
        if (this._recPlayer) {
          this._recPlayer.destroy();
        }
        this._clearRecLaneBindings();
        if (this._recResizeObs) {
          this._recResizeObs.disconnect();
          this._recResizeObs = null;
        }
        clearInterval(this._recHatchTimer);
        this._recHatchTimer = null;
        clearInterval(this._recSyncTimer);
        this._recSyncTimer = null;
        if (this._recSyncCoordinator) {
          this._recSyncCoordinator.destroy();
        }
        this.recSyncTileStates = {};
        this.closeRecQuickPreview();
        clearTimeout(this._recSkipNoticeTimer);
        this._recSkipNoticeTimer = null;
        this.recSkippedGapNotice = "";
        this.recPreviewPlayheadMs = null;
        this.recHoverInfo = null;
        this.recIndexClips = [];
        this.recIndexGaps = [];
        this.recListClips = [];
        this.recCoverageMap = {};
        this.recSelectedIds = [];
        this.recRange = { active: false, startMs: 0, endMs: 0 };
        this.recDeleteModal.open = false;
      },

      _clearRecLaneBindings() {
        if (Array.isArray(this._recLaneCleanups)) {
          for (const fn of this._recLaneCleanups) {
            if (typeof fn === "function") fn();
          }
        }
        this._recLaneCleanups = [];
      },

      attachRecTimelineLanes() {
        this._clearRecLaneBindings();
        const rootEl = document.getElementById("view-recordings-root");
        if (!rootEl) return;

        const tracks = rootEl.querySelectorAll(".ui-rec-lane-track");
        tracks.forEach((trackEl) => {
          const camId = trackEl.dataset.recLane || trackEl.dataset.camId || this.recActiveCameraId;
          const cleanup = REC_TL.attachLaneInteractions(trackEl, {
            getWindow: () => this.recTimelineWindow,
            getRange: () => this.recRange,
            onHover: (hover) => {
              if (!hover) {
                this.recHoverInfo = null;
                return;
              }
              const cam = this.cameras.find((c) => c.id === camId);
              const detail = this._describeRecHoverAt(camId, hover.epochMs);
              let thumb = null;
              if (camId === this.recActiveCameraId) {
                const hit = REC.resolvePlaybackAtEpoch(
                  this.recIndexClips,
                  this.recIndexGaps,
                  hover.epochMs
                );
                if (hit.kind === "clip" && hit.clip && hit.clip.tp) {
                  REC_TL.preloadSprite(hit.clip.tp.url);
                  thumb = REC_TL.computeSpriteFrame(hit.clip.tp, hit.mediaTimeSec);
                }
              }
              const clampedX = Math.max(
                C.TIMELINE.HOVER_CLAMP_PAD_PX,
                Math.min(
                  Math.max(C.TIMELINE.HOVER_CLAMP_PAD_PX, hover.rect.width - C.TIMELINE.HOVER_CLAMP_PAD_PX),
                  hover.clientX - hover.rect.left
                )
              );
              this.recHoverInfo = {
                cameraName: cam ? cam.name : "",
                timeLabel: REC.formatOverlayTimestamp(
                  hover.epochMs,
                  this.displayTimezone,
                  this.use24HourClock
                ),
                detail,
                thumb,
                leftPx: clampedX,
              };
            },
            onPreviewSeek: (epochMs) => {
              // Guardrail G2: ONLY update cursor timestamp during drag; never seek <video> here.
              this.recPreviewPlayheadMs = epochMs;
              this.redrawRecTimeline();
            },
            onCommitSeek: (epochMs) => {
              // Guardrail G2: Commit <video> seek strictly on pointerup/click.
              this.recPreviewPlayheadMs = null;
              if (camId && camId !== this.recActiveCameraId) {
                this.switchRecActiveCamera(camId, epochMs);
                return;
              }
              if (this._recPlayer) {
                this._ensureRecPlayerAttached();
                this._recPlayer.commitSeek(epochMs, { autoplay: true });
              }
              if (this.recSyncMode) {
                this.refreshRecSyncTiles(true);
              }
              this.redrawRecTimeline();
            },
            onPreviewRange: (startMs, endMs) => {
              this.recRange = { active: true, startMs, endMs };
              this.redrawRecTimeline();
            },
            onCommitRange: (startMs, endMs) => {
              this.recRange = { active: true, startMs, endMs };
              this.redrawRecTimeline();
            },
          });
          this._recLaneCleanups.push(cleanup);
        });

        if (this._recResizeObs) {
          this._recResizeObs.disconnect();
        }
        const lanesShell = rootEl.querySelector(".ui-rec-lanes-scroll");
        if (lanesShell && typeof ResizeObserver === "function") {
          this._recResizeObs = new ResizeObserver(() => this.redrawRecTimeline());
          this._recResizeObs.observe(lanesShell);
        }
        this.redrawRecTimeline();
      },

      _describeRecHoverAt(camId, epochMs) {
        if (camId === this.recActiveCameraId) {
          const hit = REC.resolvePlaybackAtEpoch(this.recIndexClips, this.recIndexGaps, epochMs);
          if (hit.kind === "clip" && hit.clip) {
            const prof = hit.clip.stream_type === 0 ? "HD" : "SD";
            const lockTag = hit.clip.is_locked ? " · Locked" : "";
            return `${prof} · ${formatBytes(hit.clip.size_bytes)}${lockTag}`;
          }
          if (hit.kind === "gap" && hit.gap) {
            return hit.gap.label || "No recording";
          }
          return "No recording at this time";
        }
        const cov = this.recCoverageMap[camId];
        if (!cov || !Array.isArray(cov.spans)) return "No recording";
        for (const span of cov.spans) {
          const s = Date.parse(span.start_utc);
          const e = Date.parse(span.end_utc);
          if (epochMs >= s && epochMs < e) {
            if (span.kind === "footage") return "Recorded footage (click to watch)";
            if (span.kind === "fault") return "Fault / offline gap";
            return "Scheduled off / paused";
          }
        }
        return "Click to switch camera";
      },

      redrawRecTimeline() {
        const rootEl = document.getElementById("view-recordings-root");
        if (!rootEl || this.recViewMode !== "player") return;
        const win = this.recTimelineWindow;
        const nowMs = this.recServerNowUtc ? Date.parse(this.recServerNowUtc) : Date.now();
        const playheadMs = this.recEffectivePlayheadMs;
        const canvases = rootEl.querySelectorAll(".ui-rec-lane-track canvas");

        canvases.forEach((canvas) => {
          const trackEl = canvas.closest(".ui-rec-lane-track");
          const camId =
            (trackEl && (trackEl.dataset.recLane || trackEl.dataset.camId)) ||
            this.recActiveCameraId;
          const isActive = camId === this.recActiveCameraId;
          const cov = this.recCoverageMap[camId] || null;
          const clips = isActive ? this.recIndexClips : [];
          const lastClip = clips.length > 0 ? clips[clips.length - 1] : null;
          const lastClosedClipEndMs = lastClip ? Date.parse(lastClip.end_utc) : null;

          REC_TL.drawLaneCanvas(canvas, {
            windowStartMs: win.windowStartMs,
            windowEndMs: win.windowEndMs,
            isActive,
            filterMode: this.recFilterMode,
            nowMs,
            hatchOffset: this._recHatchOffset,
            spans: cov ? cov.spans || [] : [],
            clips,
            gaps: isActive ? this.recIndexGaps : [],
            isRecordingNow: Boolean(cov && cov.is_recording_now),
            lastClosedClipEndMs,
            rangeSelection: isActive ? this.recRange : { active: false },
            playheadMs,
          });
        });
      },

      async loadRecDays(monthStr) {
        if (!this.authStatus.authenticated) return;
        try {
          const res = await API.getRecordingsDays(monthStr, this.displayTimezone);
          this.recFootageDays = Array.isArray(res.days_with_footage) ? res.days_with_footage : [];
        } catch (_err) {
          // Non-fatal calendar dot metadata error.
        }
      },

      async loadRecordings(silent = false, opts = {}) {
        if (this.cameras.length === 0) {
          this.recIndexClips = [];
          this.recIndexGaps = [];
          this.recListClips = [];
          this.recCoverageMap = {};
          this.recIndexTotals = { clip_count: 0, total_bytes: 0, total_duration_sec: 0 };
          return;
        }
        if (
          !this.recActiveCameraId ||
          !this.cameras.some((c) => c.id === this.recActiveCameraId)
        ) {
          this.recActiveCameraId = this.cameras[0].id;
        }
        const camId = this.recActiveCameraId;

        if (this._recAbortCtrl) {
          this._recAbortCtrl.abort();
        }
        const ctrl = new AbortController();
        this._recAbortCtrl = ctrl;
        const signal = ctrl.signal;

        const showSpinner = !silent || this.recIndexClips.length === 0;
        if (showSpinner) {
          this.recLoading = true;
        }
        try {
          const allCamIds = this.cameras.map((c) => c.id);
          const lockedOnly = this.recFilterMode === "locked";
          const [indexData, covData, daysData] = await Promise.all([
            API.getRecordingsIndex(camId, this.recDate, this.displayTimezone, lockedOnly, {
              signal,
            }),
            API.getRecordingsCoverage(allCamIds, this.recDate, this.displayTimezone, {
              signal,
            }).catch(() => null),
            API.getRecordingsDays(this.recCalendarMonth, this.displayTimezone, null, {
              signal,
            }).catch(() => null),
          ]);
          if (signal.aborted) return;

          this.recDayStartUtc = indexData.day_start_utc;
          this.recDayEndUtc = indexData.day_end_utc;
          this.recServerNowUtc = indexData.now_utc;
          this.recIndexTotals = indexData.totals || {
            clip_count: 0,
            total_bytes: 0,
            total_duration_sec: 0,
          };
          this.recIndexClips = Array.isArray(indexData.clips) ? indexData.clips : [];
          this.recIndexGaps = Array.isArray(indexData.gaps) ? indexData.gaps : [];

          if (covData && covData.cameras) {
            this.recCoverageMap = covData.cameras;
          }
          if (daysData && Array.isArray(daysData.days_with_footage)) {
            this.recFootageDays = daysData.days_with_footage;
          }

          if (this.recViewMode === "list") {
            await this.loadRecListPage(signal);
          }

          if (this._recPlayer) {
            this._recPlayer.setTimelineData(
              this.recIndexClips,
              this.recIndexGaps,
              this.recPlayerSnap.compatH264
            );
            const targetEpochMs = Number(opts.targetEpochMs);
            if (Number.isFinite(targetEpochMs) && this.recIndexClips.length > 0) {
              this._recPlayer.commitSeek(targetEpochMs, {
                autoplay: Boolean(opts.autoplay ?? true),
              });
            } else if (!silent && !this.recPlayerSnap.activeClip && this.recIndexClips.length > 0) {
              const firstBounds = REC.clipBoundsMs(this.recIndexClips[0]);
              if (firstBounds) {
                this._recPlayer.commitSeek(firstBounds.startMs, { autoplay: false });
              }
            }
          }

          this.$nextTick(() => {
            this.attachRecTimelineLanes();
            if (this.recSyncMode) this.refreshRecSyncTiles(true);
          });
        } catch (err) {
          if (err && err.name === "AbortError") return;
          if (!silent) {
            this.pushToast((err && err.detail) || "Failed to load recordings", "error");
          }
        } finally {
          if (showSpinner && (!this._recAbortCtrl || this._recAbortCtrl === ctrl)) {
            this.recLoading = false;
          }
        }
      },

      async loadRecListPage(signal = undefined) {
        if (!this.recActiveCameraId) {
          this.recListClips = [];
          return;
        }
        const dayBounds = this.recDayStartUtc && this.recDayEndUtc
          ? { startUtc: this.recDayStartUtc, endUtc: this.recDayEndUtc }
          : REC.dayBoundsUtc(this.recDate);
        const offset = Math.max(0, (this.recListPage - 1) * C.TIMELINE.LIST_PAGE_SIZE);
        try {
          const rows = await API.listRecordings(
            this.recActiveCameraId,
            dayBounds.startUtc,
            dayBounds.endUtc,
            this.recFilterMode === "locked",
            C.TIMELINE.LIST_PAGE_SIZE,
            offset,
            { signal }
          );
          if (signal && signal.aborted) return;
          this.recListClips = Array.isArray(rows) ? rows : [];
          const validIds = new Set(this.recListClips.map((c) => c.id));
          this.recSelectedIds = this.recSelectedIds.filter((id) => validIds.has(id));
        } catch (err) {
          if (err && err.name === "AbortError") return;
          this.pushToast((err && err.detail) || "Failed to load recordings list", "error");
        }
      },

      setRecListPage(page) {
        const clamped = Math.max(1, Math.min(this.recListTotalPages, Number(page) || 1));
        if (clamped === this.recListPage) return;
        this.recListPage = clamped;
        this.loadRecListPage();
      },

      shiftRecDate(deltaDays) {
        this.selectRecDate(REC.shiftDateStr(this.recDate, deltaDays));
      },

      toggleRecCalendar() {
        const next = !this.recCalendarOpen;
        this.recCamMenuOpen = false;
        this.recLanesMenuOpen = false;
        this.recJumpOpen = false;
        this.recLegendOpen = false;
        this.recCalendarOpen = next;
        if (next) {
          this.loadRecDays(this.recCalendarMonth);
        }
      },

      shiftRecCalendarMonth(deltaMonths) {
        this.recCalendarMonth = REC.shiftMonthStr(this.recCalendarMonth, deltaMonths);
        this.loadRecDays(this.recCalendarMonth);
      },

      selectRecDate(ymd) {
        if (!ymd || typeof ymd !== "string") return;
        this.recDate = ymd;
        this.recCalendarMonth = ymd.slice(0, 7);
        this.recCalendarOpen = false;
        this.recFocusMs = null;
        this.recPreviewPlayheadMs = null;
        this.recRange = { active: false, startMs: 0, endMs: 0 };
        this.recListPage = 1;
        this.recSelectedIds = [];
        if (this._recPlayer) {
          this._recPlayer.setTimelineData([], [], this.recPlayerSnap.compatH264);
        }
        this.loadRecordings();
      },

      selectRecToday() {
        this.selectRecDate(REC.todayInTimezone(this.displayTimezone));
      },

      async switchRecActiveCamera(camId, preserveEpochMs = null) {
        if (!camId) return;
        if (camId === this.recActiveCameraId && !Number.isFinite(preserveEpochMs)) {
          this.recCamMenuOpen = false;
          return;
        }
        this.recActiveCameraId = camId;
        this.recCamMenuOpen = false;
        this.recRange = { active: false, startMs: 0, endMs: 0 };
        this.recListPage = 1;
        this.recSelectedIds = [];
        if (this._recPlayer) {
          this._recPlayer.setTimelineData([], [], this.recPlayerSnap.compatH264);
        }
        await this.loadRecordings(false, {
          targetEpochMs: Number.isFinite(preserveEpochMs) ? preserveEpochMs : undefined,
          autoplay: Number.isFinite(preserveEpochMs),
        });
      },

      recCameraDurationLabel(camId) {
        const cov = this.recCoverageMap[camId];
        if (!cov || !cov.clip_count) return "No footage";
        return REC.formatDurationHuman(cov.recorded_sec || 0);
      },

      setRecLanePreset(preset) {
        this.recLanesPref = {
          preset,
          customIds: Array.isArray(this.recLanesPref.customIds) ? this.recLanesPref.customIds : [],
        };
        writeJsonPref(C.STORAGE_KEYS.RECORDINGS_LANES_PREF, this.recLanesPref);
        this.$nextTick(() => this.attachRecTimelineLanes());
      },

      isRecLaneSelected(camId) {
        if (this.recLanesPref.preset === "custom") {
          const list = Array.isArray(this.recLanesPref.customIds) ? this.recLanesPref.customIds : [];
          return camId === this.recActiveCameraId || list.includes(camId);
        }
        const visible = this.recVisibleLanesInfo.visible || [];
        return visible.some((c) => c.id === camId);
      },

      toggleRecLaneCamera(camId) {
        if (camId === this.recActiveCameraId) return;
        const base =
          this.recLanesPref.preset === "custom" && Array.isArray(this.recLanesPref.customIds)
            ? this.recLanesPref.customIds.slice()
            : (this.recVisibleLanesInfo.visible || []).map((c) => c.id);
        const set = new Set(base);
        if (set.has(camId)) {
          set.delete(camId);
        } else {
          set.add(camId);
        }
        if (this.recActiveCameraId) set.add(this.recActiveCameraId);
        this.recLanesPref = { preset: "custom", customIds: Array.from(set) };
        writeJsonPref(C.STORAGE_KEYS.RECORDINGS_LANES_PREF, this.recLanesPref);
        this.$nextTick(() => this.attachRecTimelineLanes());
      },

      setRecFilterMode(mode) {
        if (this.recFilterMode === mode) return;
        this.recFilterMode = mode;
        this.recListPage = 1;
        this.loadRecordings();
      },

      setRecViewMode(mode) {
        if (this.recViewMode === mode) return;
        this.recViewMode = mode;
        if (mode === "list") {
          // Phase R4.1: Pause active playback when switching to List view while preserving playhead.
          if (this._recPlayer) this._recPlayer.pause();
          if (this._recSyncCoordinator) this._recSyncCoordinator.pauseAll();
          this.loadRecListPage();
        } else {
          this.$nextTick(() => {
            this._ensureRecPlayerAttached();
            this.attachRecTimelineLanes();
            if (this.recSyncMode) {
              this.refreshRecSyncTiles(true);
            }
          });
        }
      },

      async setRecSyncMode(enabled) {
        const next = Boolean(enabled);
        this.recSyncMode = next;
        this.recSyncFocused = false;
        writeBoolPref(C.STORAGE_KEYS.RECORDINGS_SYNC_MODE, next);
        if (this._recSyncCoordinator) {
          this._recSyncCoordinator.setEnabled(next);
        }
        if (next) {
          await this.$nextTick();
          await this.refreshRecSyncTiles(true);
        }
      },

      async setRecSyncLimit(limit) {
        const num = Number(limit);
        if (!C.RECORDINGS_PLAYER.SYNC_GRID_LIMITS.includes(num)) return;
        this.recSyncLimit = num;
        writeJsonPref(C.STORAGE_KEYS.RECORDINGS_SYNC_LIMIT, num);
        if (this.recSyncMode) {
          await this.$nextTick();
          await this.refreshRecSyncTiles(true);
        }
      },

      toggleRecSyncFocused() {
        this.recSyncFocused = !this.recSyncFocused;
      },

      async refreshRecSyncTiles(forceSeek = false) {
        if (!this._recSyncCoordinator || !this.recSyncMode || this.recViewMode !== "player") {
          return;
        }
        const secCams = this.recSyncSecondaryCameras;
        const secIds = secCams.map((c) => c.id);
        this._recSyncCoordinator.setContext(
          this.recDate,
          this.displayTimezone,
          this.recFilterMode === "locked"
        );
        this._recSyncCoordinator.setCompatH264(this.recPlayerSnap.compatH264);
        this._recSyncCoordinator.setPlaybackRate(this.recPlayerSnap.playbackRate);
        secIds.forEach((cid) => {
          const el = document.getElementById(`nvr-rec-sync-${cid}`);
          this._recSyncCoordinator.attachTileElement(cid, el);
        });
        await this._recSyncCoordinator.ensureLoaded(secIds);
        this._recSyncCoordinator.syncToMaster(
          secIds,
          this.recEffectivePlayheadMs,
          Boolean(this.recPlayerSnap.playing),
          forceSeek
        );
      },

      promoteSyncCamera(camId, focusPrimary = false) {
        if (focusPrimary) {
          this.recSyncFocused = true;
        }
        if (!camId || camId === this.recActiveCameraId) return;
        this.switchRecActiveCamera(camId, this.recEffectivePlayheadMs);
      },

      openRecQuickPreview(clip) {
        if (!clip) return;
        this.recQuickModal = {
          open: true,
          clip,
          compatH264: this.preferH264Compat,
          speed: C.RECORDINGS_PLAYER.DEFAULT_SPEED,
        };
        this.$nextTick(() => this._syncRecQuickVideo());
      },

      closeRecQuickPreview() {
        const el = document.getElementById("nvr-rec-quick-video");
        if (el) REC_PLAYER.clearVideoElement(el);
        this.recQuickModal.open = false;
        this.recQuickModal.clip = null;
      },

      _syncRecQuickVideo() {
        const el = document.getElementById("nvr-rec-quick-video");
        if (!el || !this.recQuickModal.clip) return;
        el.src = API.recordingStreamUrl(this.recQuickModal.clip.id, this.recQuickModal.compatH264);
        el.playbackRate = this.recQuickModal.speed;
        el.play().catch(() => {});
      },

      setRecQuickSpeed(spd) {
        this.recQuickModal.speed = Number(spd) || C.RECORDINGS_PLAYER.DEFAULT_SPEED;
        const el = document.getElementById("nvr-rec-quick-video");
        if (el) el.playbackRate = this.recQuickModal.speed;
      },

      toggleRecQuickCompat() {
        this.recQuickModal.compatH264 = !this.recQuickModal.compatH264;
        this.$nextTick(() => this._syncRecQuickVideo());
      },

      captureRecQuickSnapshot() {
        const el = document.getElementById("nvr-rec-quick-video");
        const dataUrl = PLAYER.captureVideoFrameDataUrl(
          el,
          C.RECORDINGS_PLAYER.SNAPSHOT_JPEG_QUALITY
        );
        if (!dataUrl) {
          this.pushToast("No decoded frame ready for snapshot yet", "error");
          return;
        }
        const camName = this.recActiveCamera ? this.recActiveCamera.name : "clip";
        const link = document.createElement("a");
        link.href = dataUrl;
        link.download = `${camName.replace(/[^a-zA-Z0-9_-]+/g, "_")}_preview.jpg`;
        document.body.appendChild(link);
        link.click();
        link.remove();
        this.pushToast("Snapshot saved", "info");
      },

      openQuickPreviewInTimeline() {
        const clip = this.recQuickModal.clip;
        this.closeRecQuickPreview();
        if (clip) this.watchClipFromList(clip);
      },

      openActiveCameraLive() {
        this.recCalendarOpen = false;
        this.recCamMenuOpen = false;
        this.recLanesMenuOpen = false;
        this.recJumpOpen = false;
        this.recLegendOpen = false;
        const cam = this.recActiveCamera;
        if (cam) {
          this.highlightedCameraId = cam.id;
          this.maximizedCameraId = cam.id;
        }
        this.navigate(C.ROUTES.LIVE);
      },

      jumpOverHeldGap() {
        if (this._recPlayer) this._recPlayer.jumpOverHeldGap();
      },

      recStepSeconds(sec) {
        if (this._recPlayer) this._recPlayer.stepSeconds(sec);
      },

      toggleRecPlay() {
        if (this._recPlayer) {
          this._ensureRecPlayerAttached();
          this._recPlayer.togglePlay();
          if (this.recSyncMode) {
            this.refreshRecSyncTiles(false);
          }
        }
      },

      recStepClip(delta) {
        if (this._recPlayer) this._recPlayer.jumpAdjacentClip(delta);
      },

      recJumpTarget(delta) {
        this.recStepClip(delta);
      },

      setRecPlaybackRate(rate) {
        const numeric = Number(rate);
        writeJsonPref(C.STORAGE_KEYS.RECORDINGS_SPEED, numeric);
        if (this._recPlayer) this._recPlayer.setPlaybackRate(numeric);
        if (this._recSyncCoordinator) this._recSyncCoordinator.setPlaybackRate(numeric);
      },

      toggleRecMute() {
        if (this._recPlayer) this._recPlayer.setMuted(!this.recPlayerSnap.muted);
      },

      setRecVolume(val) {
        if (this._recPlayer) this._recPlayer.setVolume(Number(val));
      },

      toggleRecSkipGaps() {
        const next = !this.recPlayerSnap.skipGaps;
        writeBoolPref(C.STORAGE_KEYS.RECORDINGS_SKIP_GAPS, next);
        if (this._recPlayer) this._recPlayer.setSkipGaps(next);
      },

      toggleRecRangeSelect() {
        if (this.recRange.active) {
          this.clearRecRangeSelection();
          return;
        }
        const span = this.recDaySpanMs;
        const anchor = Number.isFinite(this.recEffectivePlayheadMs)
          ? this.recEffectivePlayheadMs
          : span.dayStartMs;
        const halfMs = C.TIMELINE.DEFAULT_RANGE_HALF_SPAN_SEC * 1000;
        const startMs = Math.max(span.dayStartMs, anchor - halfMs);
        const endMs = Math.min(
          span.dayEndMs,
          Math.max(startMs + C.TIMELINE.MS_PER_MINUTE, anchor + halfMs)
        );
        this.recRange = { active: true, startMs, endMs };
        this.redrawRecTimeline();
      },

      clearRecRangeSelection() {
        this.recRange = { active: false, startMs: 0, endMs: 0 };
        this.redrawRecTimeline();
      },

      captureRecSnapshot() {
        if (!this._recPlayer) return;
        const camName = this.recActiveCamera ? this.recActiveCamera.name : "camera";
        const shot = this._recPlayer.captureSnapshot(camName);
        if (!shot) {
          this.pushToast("No decoded frame ready for snapshot yet", "error");
          return;
        }
        const link = document.createElement("a");
        link.href = shot.dataUrl;
        link.download = shot.filename;
        document.body.appendChild(link);
        link.click();
        link.remove();
        this.pushToast(`Snapshot saved (${shot.filename})`, "info");
      },

      toggleRecCompatH264() {
        if (this._recPlayer) {
          this._recPlayer.setCompatH264(!this.recPlayerSnap.compatH264);
          if (this.recSyncMode) {
            this.refreshRecSyncTiles(true);
          }
        }
      },

      toggleRecFullscreen() {
        const stage = document.querySelector(".ui-rec-player-stage");
        if (!stage) return;
        if (document.fullscreenElement) {
          document.exitFullscreen().catch(() => {});
        } else if (typeof stage.requestFullscreen === "function") {
          stage.requestFullscreen().catch(() => {});
        }
      },

      setRecZoomMin(zoomMin) {
        const dayMin = Math.round(
          (this.recDaySpanMs.dayEndMs - this.recDaySpanMs.dayStartMs) / C.TIMELINE.MS_PER_MINUTE
        );
        const minPreset = C.TIMELINE.MIN_ZOOM_SPAN_MS / C.TIMELINE.MS_PER_MINUTE;
        this.recZoomMin = Math.max(minPreset, Math.min(dayMin, Number(zoomMin) || C.TIMELINE.DEFAULT_ZOOM_MIN));
        this.recFocusMs = this.recEffectivePlayheadMs;
        this.redrawRecTimeline();
      },

      stepRecZoom(dir) {
        const presets = Array.from(C.TIMELINE.ZOOM_PRESETS_MIN); // [1440, 360, 60, 15]
        let idx = presets.indexOf(this.recZoomMin);
        if (idx === -1) {
          idx = presets.reduce(
            (best, v, i) => (Math.abs(v - this.recZoomMin) < Math.abs(presets[best] - this.recZoomMin) ? i : best),
            0
          );
        }
        const nextIdx = Math.max(0, Math.min(presets.length - 1, idx + (dir > 0 ? 1 : -1)));
        this.setRecZoomMin(presets[nextIdx]);
      },

      onRecTimelineWheel(ev) {
        ev.preventDefault();
        const rect = ev.currentTarget.getBoundingClientRect();
        if (!rect.width) return;
        const win = this.recTimelineWindow;
        const day = this.recDaySpanMs;
        const hit = REC_TL.pointerXToEpoch(rect, ev.clientX, win.windowStartMs, win.windowEndMs);
        const factor = ev.deltaY > 0 ? 1.25 : 0.8;
        const daySpan = day.dayEndMs - day.dayStartMs;
        const curSpan = win.windowEndMs - win.windowStartMs;
        const nextSpan = Math.max(C.TIMELINE.MIN_ZOOM_SPAN_MS, Math.min(daySpan, curSpan * factor));
        const ratio = (hit.epochMs - win.windowStartMs) / Math.max(1, curSpan);
        const nextStart = Math.min(Math.max(hit.epochMs - ratio * nextSpan, day.dayStartMs), day.dayEndMs - nextSpan);
        this.recZoomMin = Math.round(nextSpan / C.TIMELINE.MS_PER_MINUTE);
        this.recFocusMs = nextStart + nextSpan / 2;
        this.redrawRecTimeline();
      },

      submitRecJumpTime() {
        const hour = REC.parseJumpTimeToHour(this.recJumpInput);
        if (hour === null) {
          this.pushToast("Enter time as HH:MM (24-hour)", "error");
          return;
        }
        const day = this.recDaySpanMs;
        const targetMs = Math.max(
          day.dayStartMs,
          Math.min(day.dayEndMs - 1000, day.dayStartMs + Math.round(hour * C.TIMELINE.MS_PER_HOUR))
        );
        this.recJumpOpen = false;
        this.recFocusMs = targetMs;
        if (this.recZoomMin >= C.TIMELINE.ZOOM_PRESETS_MIN[0]) {
          this.recZoomMin = C.TIMELINE.ZOOM_PRESETS_MIN[1];
        }
        if (this._recPlayer) {
          this._recPlayer.commitSeek(targetMs, { autoplay: this.recPlayerSnap.playing });
        }
        this.redrawRecTimeline();
      },

      onRecLaneRowClick(camId, ev) {
        if (ev && ev.target && typeof ev.target.closest === "function") {
          if (ev.target.closest(".ui-rec-lane-track")) {
            return; // Pointer commit handler on .ui-rec-lane-track already handles seeks/camera switch.
          }
        }
        this.switchRecActiveCamera(camId, this.recEffectivePlayheadMs);
      },

      exportRecRangeMp4() {
        if (!this.recRange.active || !this.recActiveCamera) return;
        const snap = this.recRangeSnapped;
        if (snap.clipCount === 0) {
          this.pushToast("No complete clips overlap this selection", "error");
          return;
        }
        window.location.href = API.exportRangeUrl(this.recActiveCamera.id, snap.startUtc, snap.endUtc);
        this.pushToast("Preparing lossless MP4 range export...", "info");
      },

      async lockRecRange(locked) {
        if (!this.recRange.active || !this.recActiveCamera) return;
        const snap = this.recRangeSnapped;
        if (snap.clipCount === 0) {
          this.pushToast("No complete clips in selected range", "error");
          return;
        }
        try {
          const res = await API.lockRecordingsRange(
            this.recActiveCamera.id,
            snap.startUtc,
            snap.endUtc,
            Boolean(locked)
          );
          this.pushToast(
            `${locked ? "Locked" : "Unlocked"} ${res.updated_count} clips`,
            "info"
          );
          await this.loadRecordings(true);
        } catch (err) {
          this.pushToast((err && err.detail) || "Failed to update range lock", "error");
        }
      },

      async openRangeDeleteConfirm(startUtc = null, endUtc = null, sourceMode = "range") {
        // Guardrail G4: Enforce Admin RBAC + dry_run preview modal before range Delete.
        if (this.authStatus.role !== "admin") {
          this.pushToast("Admin role required to delete recordings", "error");
          return;
        }
        if (!this.recActiveCamera) return;
        const snap = this.recRangeSnapped;
        const sUtc = startUtc || snap.startUtc;
        const eUtc = endUtc || snap.endUtc;
        if (!sUtc || !eUtc) return;

        this.recDeleteModal = {
          open: true,
          startUtc: sUtc,
          endUtc: eUtc,
          snappedLabel: `${REC.formatLocalTime(sUtc, this.displayTimezone)} - ${REC.formatLocalTime(
            eUtc,
            this.displayTimezone
          )}`,
          deletableCount: 0,
          skippedLockedCount: 0,
          totalDurationSec: 0,
          totalBytes: 0,
          busy: true,
          error: "",
          sourceMode,
        };
        try {
          const dry = await API.deleteRecordingsRange(
            this.recActiveCamera.id,
            sUtc,
            eUtc,
            true
          );
          this.recDeleteModal.startUtc = dry.snapped_start_utc || sUtc;
          this.recDeleteModal.endUtc = dry.snapped_end_utc || eUtc;
          this.recDeleteModal.snappedLabel = `${REC.formatLocalTime(
            this.recDeleteModal.startUtc,
            this.displayTimezone
          )} - ${REC.formatLocalTime(this.recDeleteModal.endUtc, this.displayTimezone)}`;
          this.recDeleteModal.deletableCount = Number(dry.deletable_count) || 0;
          this.recDeleteModal.skippedLockedCount = Number(dry.skipped_locked_count) || 0;
          this.recDeleteModal.totalDurationSec = Number(dry.total_duration_sec) || 0;
          this.recDeleteModal.totalBytes = Number(dry.total_bytes) || 0;
        } catch (err) {
          this.recDeleteModal.error = (err && err.detail) || "Failed to calculate delete summary";
        } finally {
          this.recDeleteModal.busy = false;
        }
      },

      closeRangeDeleteConfirm() {
        this.recDeleteModal.open = false;
        this.recDeleteModal.busy = false;
        this.recDeleteModal.error = "";
      },

      async confirmRangeDelete() {
        if (this.recDeleteModal.busy || !this.recActiveCamera) return;
        this.recDeleteModal.busy = true;
        this.recDeleteModal.error = "";
        try {
          const res = await API.deleteRecordingsRange(
            this.recActiveCamera.id,
            this.recDeleteModal.startUtc,
            this.recDeleteModal.endUtc,
            false
          );
          const msg = `Deleted ${res.deleted_count} clips${
            res.skipped_locked_count > 0 ? ` (${res.skipped_locked_count} locked skipped)` : ""
          }`;
          this.closeRangeDeleteConfirm();
          this.clearRecRangeSelection();
          this.recSelectedIds = [];
          this.pushToast(msg, "info");
          await this.loadRecordings(false);
        } catch (err) {
          this.recDeleteModal.error = (err && err.detail) || "Range delete failed";
        } finally {
          this.recDeleteModal.busy = false;
        }
      },

      watchClipFromList(clip) {
        if (!clip) return;
        this.recViewMode = "player";
        this.$nextTick(() => {
          this.attachRecTimelineLanes();
          if (this._recPlayer) {
            this._recPlayer.playClip(clip, true);
          }
        });
      },

      toggleSelectClip(clipId) {
        if (this.recSelectedIds.includes(clipId)) {
          this.recSelectedIds = this.recSelectedIds.filter((id) => id !== clipId);
        } else {
          this.recSelectedIds = this.recSelectedIds.concat([clipId]);
        }
      },

      toggleSelectAllClips() {
        if (this.recAllSelected) {
          this.recSelectedIds = [];
        } else {
          this.recSelectedIds = this.recListClips.map((c) => c.id);
        }
      },

      isClipSelected(clipId) {
        return this.recSelectedIds.includes(clipId);
      },

      downloadSingleClip(clip) {
        window.location.href = API.recordingStreamUrl(clip.id, false);
      },

      downloadSelectedZip() {
        if (this.recSelectedIds.length === 0) return;
        window.location.href = API.downloadZipUrl(this.recSelectedIds);
        this.pushToast(`Streaming ZIP (${this.recSelectedIds.length} clips)`, "info");
      },

      async toggleClipLock(clip) {
        try {
          const updated = await API.toggleRecordingLock(clip.id, !clip.is_locked);
          clip.is_locked = updated.is_locked;
          this.pushToast(updated.is_locked ? "Clip locked (protected)" : "Clip unlocked", "info");
          await this.loadRecordings(true);
        } catch (err) {
          this.pushToast((err && err.detail) || "Failed to update clip lock", "error");
        }
      },

      async lockSelectedClips(locked) {
        for (const id of this.recSelectedIds) {
          const clip = this.recListClips.find((c) => c.id === id);
          if (clip && clip.is_locked !== locked) {
            await this.toggleClipLock(clip);
          }
        }
      },

      async deleteClip(clip) {
        if (this.authStatus.role !== "admin") {
          this.pushToast("Admin role required to delete recordings", "error");
          return;
        }
        try {
          await API.deleteRecording(clip.id);
          this.recListClips = this.recListClips.filter((c) => c.id !== clip.id);
          this.recSelectedIds = this.recSelectedIds.filter((id) => id !== clip.id);
          this.pushToast("Recording deleted", "info");
          await this.loadRecordings(true);
        } catch (err) {
          this.pushToast((err && err.detail) || "Failed to delete recording", "error");
        }
      },

      async deleteSelectedClips() {
        if (this.authStatus.role !== "admin") {
          this.pushToast("Admin role required to delete recordings", "error");
          return;
        }
        const targets = this.recListClips.filter(
          (c) => this.recSelectedIds.includes(c.id) && !c.is_locked
        );
        for (const clip of targets) {
          await this.deleteClip(clip);
        }
      },

      // --- View 3: Telemetry & System Health ---
      openRecordingsAt(cameraId, targetEpochMs) {
        const ts = Number(targetEpochMs);
        const safeCam = cameraId && this.cameras.some((c) => c.id === cameraId)
          ? cameraId
          : (this.cameras[0] && this.cameras[0].id) || null;
        if (safeCam) {
          this.recActiveCameraId = safeCam;
        }
        if (Number.isFinite(ts) && ts > 0) {
          const ymd = TEL.formatDateKey(ts, this.displayTimezone);
          if (/^\d{4}-\d{2}-\d{2}$/.test(ymd)) {
            this.recDate = ymd;
            this.recCalendarMonth = ymd.slice(0, 7);
          }
          this._recPendingTargetEpochMs = ts;
        }
        this.recViewMode = "player";
        this.navigate(C.ROUTES.RECORDINGS);
        if (Number.isFinite(ts) && ts > 0) {
          this.$nextTick(() => this.loadRecordings(false, { targetEpochMs: ts }));
        }
      },

      get telActiveTz() {
        const camTz =
          (this.cameras.find((c) => c.timezone && c.timezone !== "UTC") || this.cameras[0] || {})
            .timezone ||
          (this.globalSettings && this.globalSettings.timezone) ||
          "UTC";
        return TEL.resolveActiveTz(this.telTzMode, camTz, this.browserTimezone);
      },

      get telTzLabel() {
        const camTz =
          (this.cameras.find((c) => c.timezone && c.timezone !== "UTC") || this.cameras[0] || {})
            .timezone ||
          (this.globalSettings && this.globalSettings.timezone) ||
          "UTC";
        return TEL.formatTzLabel(this.telTzMode, camTz, this.browserTimezone);
      },

      get telFeedStatusLabel() {
        if (this.telStale) {
          return `Last sample ${TEL.durMs(this.telFeedAgeSec * 1000)} ago`;
        }
        return `Live · last sample ${this.telFeedAgeSec} s ago`;
      },

      get telStaleAgeLabel() {
        return TEL.durMs(this.telFeedAgeSec * 1000);
      },

      get telFiringRulesCount() {
        const rules = (this.telData && this.telData.rules) || [];
        return rules.filter((r) => r.firing).length;
      },

      get telFiringRulesSummary() {
        const rules = (this.telData && this.telData.rules) || [];
        return rules.filter((r) => r.firing).map((r) => r.label).join(" · ");
      },

      get telCameraHealthRows() {
        if (!this.telData || !this.telData.cams.length) return [];
        const d = this.telData;
        const nLast = Math.max(0, d.bucketMs.length - 1);
        return d.cams.map((c) => {
          const s = c.st[nLast] || "idle";
          let k = nLast;
          while (k >= 0 && TEL.isOff(c.st[k])) k -= 1;
          const offDur = TEL.durMs((nLast - k) * C.TELEMETRY.BUCKET_MS);
          const sigVal = c.sig[nLast];
          return {
            id: c.id,
            name: c.name,
            stateLabel: C.TELEMETRY.STATE_LABELS[s] || s,
            stateClass: `tel-${C.TELEMETRY.STATE_CLASSES[s] || "mut"}`,
            availability: `${c.availabilityPct.toFixed(1)}%`,
            bitrate: s === "rec" ? `${Math.round(c.br[nLast] || 0)} kbps` : "—",
            fps: c.fps[nLast] ? String(Math.round(c.fps[nLast])) : "—",
            lastFrame: TEL.isOff(s) ? `${offDur} ago` : "< 1 s",
            link: `${c.link}${sigVal != null ? ` · ${Math.round(sigVal)} dBm` : ""}`,
            loss: `${(c.loss[nLast] != null ? c.loss[nLast] : 0).toFixed(1)}%`,
          };
        });
      },

      get telBannerInfo() {
        if (!this.telData || !this.telData.cams.length) {
          return { bad: false, title: "All systems operational", sub: "No configured cameras yet.", outageIdx: null };
        }
        const d = this.telData;
        const nLast = Math.max(0, d.bucketMs.length - 1);
        const badCam = d.cams.find((c) => TEL.isOff(c.st[nLast]));
        if (!badCam) {
          return {
            bad: false,
            title: "All systems operational",
            sub: "Every camera reachable and recording as expected.",
            outageIdx: null,
          };
        }
        let k = nLast;
        while (k > 0 && TEL.isOff(badCam.st[k - 1])) k -= 1;
        const ongoingInc = d.incidents.find((inc) => inc.ong && inc.cameraId === badCam.id) || d.incidents.find((inc) => inc.ong);
        const durLabel = TEL.durMs((nLast - k + 1) * C.TELEMETRY.BUCKET_MS);
        const missedCount = d.incidents
          .filter((inc) => inc.cameraId === badCam.id)
          .reduce((sum, inc) => sum + (inc.miss || 0), 0);
        return {
          bad: true,
          title: `Attention · ${badCam.name} offline for ${durLabel}`,
          sub: `${ongoingInc ? ongoingInc.cause + " · " : ""}${missedCount} missed bucket(s) in window`,
          outageIdx: k,
        };
      },

      get telKpiCards() {
        if (!this.telData) return [];
        const d = this.telData;
        const cams = d.cams;
        const nLast = Math.max(0, d.bucketMs.length - 1);
        const on = cams.filter((c) => !TEL.isOff(c.st[nLast]));
        const offNames = cams.filter((c) => TEL.isOff(c.st[nLast])).map((c) => c.name).join(", ");
        const avgCov = cams.length
          ? cams.reduce((s, c) => s + c.availabilityPct, 0) / cams.length
          : 100;
        const covSub = cams.length
          ? cams.map((c) => `${c.name} ${c.availabilityPct.toFixed(0)}%`).join(" · ")
          : "No cameras";

        const totAt = (idx) => cams.reduce((s, c) => s + (c.br[idx] || 0), 0);
        const tailCount = Math.min(12, Math.max(1, d.bucketMs.length));
        let tailSum = 0;
        for (let i = Math.max(0, nLast - tailCount + 1); i <= nLast; i += 1) tailSum += totAt(i);
        const avgKbps = tailSum / tailCount;
        let peakKbps = 0;
        for (let i = 0; i < d.bucketMs.length; i += 1) peakKbps = Math.max(peakKbps, totAt(i));

        const st = d.storage;
        const freeLabel = st.freeGb != null ? `${st.freeGb} GB` : st.reason;
        const daysTxt = st.daysLeft != null ? `≈${st.daysLeft.toFixed(1)} d left` : "—";
        const usedPct = st.capGb > 0 && st.freeGb != null
          ? Math.max(0, Math.min(100, Math.round(((st.capGb - st.freeGb) / st.capGb) * 100)))
          : 0;

        const wan4g = this.telemetry4gBudget;
        const capPct = wan4g.combinedCapGb > 0
          ? Math.min(100, Math.round((wan4g.estimatedMonthlyGb / wan4g.combinedCapGb) * 100))
          : 0;

        return [
          {
            label: "Cameras online",
            value: `${on.length} / ${cams.length}`,
            sub: on.length < cams.length ? `${offNames} offline` : "All reachable",
            barPct: 0,
          },
          {
            label: `Recording coverage · ${this.telHours}h`,
            value: `${avgCov.toFixed(1)}%`,
            sub: covSub,
            barPct: Math.max(0, Math.min(100, Math.round(avgCov))),
          },
          {
            label: "USB storage free",
            value: freeLabel,
            sub: `${daysTxt} (${st.rateGbPerDay.toFixed(1)} GB/d)`,
            barPct: usedPct,
          },
          {
            label: "Ingest now",
            value: `${(avgKbps / 1000).toFixed(1)} Mbps`,
            sub: `peak ${(peakKbps / 1000).toFixed(1)} Mbps · ${this.telHours}h`,
            barPct: 0,
          },
          {
            label: "4G data · month est.",
            value: `${wan4g.estimatedMonthlyGb} GB`,
            sub: wan4g.combinedCapGb
              ? `of ${wan4g.combinedCapGb} GB plan · ${wan4g.wanCameraCount} cam(s)`
              : `${wan4g.wanCameraCount} 4G cam(s)`,
            barPct: capPct,
          },
        ];
      },

      get telHostKvSummary() {
        const d = this.telData;
        const h = d ? d.host : { cpu: [], ai: [], drops: [], disk: [] };
        const nLast = d && d.bucketMs.length ? d.bucketMs.length - 1 : 0;
        const cams = d ? d.cams : [];
        const activePipes = cams.filter((c) => !TEL.isOff(c.st[nLast])).length;
        const drops24 = (h.drops || []).reduce((s, v) => s + (Number(v) || 0), 0);
        const cpuLast = h.cpu && h.cpu[nLast] != null ? `${Math.round(h.cpu[nLast])}%` : "—";
        const aiLast = h.ai && h.ai[nLast] != null ? `${Math.round(h.ai[nLast])} ms` : "— (no AI worker)";
        const diskLast = h.disk && h.disk[nLast] != null ? `${Math.round(h.disk[nLast])} ms` : "—";
        const hostLive = (this.health && this.health.host) || {};
        const memLabel =
          hostLive.mem_used_mb != null && hostLive.mem_total_mb != null
            ? `${Math.round(hostLive.mem_used_mb)} MB / ${Math.round(hostLive.mem_total_mb)} MB`
            : "—";
        const tempLabel = hostLive.temp_c != null ? `${Math.round(hostLive.temp_c)} °C` : "—";
        const uptimeLabel = hostLive.uptime_sec != null ? TEL.durMs(hostLive.uptime_sec * 1000) : "—";
        return {
          uptime: uptimeLabel,
          restarts: hostLive.restarts_24h != null ? String(hostLive.restarts_24h) : "0",
          pipes: `${activePipes} / ${cams.length}`,
          segment: `${this.globalSettings.segment_sec} s fMP4`,
          cpu: cpuLast,
          memory: memLabel,
          temp: tempLabel,
          ai: aiLast,
          drops24: `${drops24} frames`,
          disk: diskLast,
          usbDevice: `${(d && d.storage.fsType) || "ext4"} · ${(d && d.storage.healthy) ? "rw" : "fault"}`,
          sse: this.sseState || "connected",
          version: `v${this.health.version || "0.1.0"}`,
          retentionPool: `${this.globalSettings.max_storage_gb} GB max · ${this.globalSettings.retention_days}d · ${this.globalSettings.lock_quota_policy}`,
        };
      },

      get telTimelineTicks() {
        if (!this.telData || !this.telData.bucketMs.length) return [];
        const d = this.telData;
        const lo = this.telLo;
        const hi = this.telHi;
        const spanCount = Math.max(1, hi - lo + 1);
        const tracksEl = document.getElementById("tel-tracks");
        const widthPx = (tracksEl && tracksEl.clientWidth) || 700;
        const stepH = TEL.computeAdaptiveStepHours(widthPx, (spanCount * 5) / 60);
        const tz = this.telActiveTz;
        const ticks = [];
        for (let i = lo; i <= hi; i += 1) {
          const t = d.bucketMs[i];
          const [h, m] = TEL.formatHmParts(t, tz);
          if (m === 0 && h % stepH === 0) {
            const leftPct = ((i - lo + 0.5) / spanCount) * 100;
            const label =
              stepH >= 24
                ? TEL.formatWeekday(t, tz)
                : stepH >= 12
                ? `${TEL.formatWeekday(t, tz)} ${TEL.formatTime(t, tz)}`
                : TEL.formatTime(t, tz);
            ticks.push({ leftPct: leftPct.toFixed(3), label });
          }
        }
        return ticks;
      },

      get telTimelineLanes() {
        if (!this.telData) return [];
        const d = this.telData;
        const lo = this.telLo;
        const hi = this.telHi;
        const spanCount = Math.max(1, hi - lo + 1);
        return d.cams.map((c) => ({
          id: c.id,
          name: c.name,
          link: c.link,
          runs: TEL.computeTimelineRuns(c.st, lo, hi).map(([st, a, b]) => ({
            st,
            title: C.TELEMETRY.STATE_LABELS[st] || st,
            leftPct: (((a - lo) / spanCount) * 100).toFixed(3),
            widthPct: (((b - a) / spanCount) * 100).toFixed(3),
          })),
        }));
      },

      get telBrReadoutHtml() {
        if (!this.telData || !this.telData.bucketMs.length) return "";
        const d = this.telData;
        const cur = Math.min(d.bucketMs.length - 1, Math.max(0, this.telCur));
        const hiddenSet = new Set(this.telHiddenCamIds);
        const parts = d.cams.map((c) => {
          if (hiddenSet.has(c.id)) return `${TEL.escHtml(c.name)}: hidden`;
          const br = Math.round(c.br[cur] || 0);
          return `<b>${TEL.escHtml(c.name)}</b> ${TEL.isOff(c.st[cur]) ? '<span class="tel-crit">offline</span>' : `${br} kbps`}`;
        });
        return `<span>${TEL.escHtml(TEL.formatTime(d.bucketMs[cur], this.telActiveTz))}</span> · ${parts.join(" · ")}`;
      },

      get telInspectorData() {
        if (!this.telData || !this.telData.bucketMs.length) {
          return { timeLabel: "—", tag: "Live", cards: [], nearEvents: [] };
        }
        const d = this.telData;
        const cur = Math.min(d.bucketMs.length - 1, Math.max(0, this.telCur));
        const t = d.bucketMs[cur];
        const tz = this.telActiveTz;
        const tag = this.telPin ? "Pinned" : this.telHi === d.bucketMs.length - 1 ? "Live" : "Window end";

        const cards = d.cams.map((c) => {
          const s = c.st[cur] || "idle";
          let summary = "Outside schedule; camera asleep (live-only).";
          let detail = "";
          if (TEL.isOff(s)) {
            let k = cur;
            while (k > 0 && TEL.isOff(c.st[k - 1])) k -= 1;
            const inc = d.incidents.find((z) => z.cameraId === c.id && k >= z.a && k <= z.b);
            summary = `Unreachable since ${TEL.formatTime(d.bucketMs[k], tz)} (${TEL.durMs((cur - k + 1) * C.TELEMETRY.BUCKET_MS)})`;
            detail = `Last good frame ≈ ${TEL.formatTime(d.bucketMs[Math.max(0, k - 1)], tz)}.${inc ? ` ${inc.cause}` : ""}`;
          } else if (s === "gap") {
            summary = "Stream stalled for one interval; segment missing";
            detail = "Recovered on next interval.";
          } else if (s === "rec") {
            summary = "Recording normally.";
          }
          const isExp = Boolean(
            detail &&
              (this.telExpandedDiagCams[c.id] || (this.telPin && !this.telCollapsedDiagCams[c.id]))
          );
          return {
            id: c.id,
            name: c.name,
            state: s,
            stateLabel: C.TELEMETRY.STATE_LABELS[s] || s,
            stateClass: `tel-${C.TELEMETRY.STATE_CLASSES[s] || "mut"}`,
            bitrate: s === "rec" ? `${Math.round(c.br[cur] || 0)} kbps` : "—",
            usualBand: `usual ${Math.round(c.p10)}–${Math.round(c.p90)}`,
            fps: c.fps[cur] ? String(Math.round(c.fps[cur])) : "—",
            loss: `${(c.loss[cur] != null ? c.loss[cur] : 0).toFixed(1)}%`,
            signal: c.sig[cur] != null ? `${Math.round(c.sig[cur])} dBm` : "wired",
            meta: `${c.profile} · ${c.sched}`,
            summary,
            detail,
            showFull: isExp,
            hasFootage: s === "rec",
            targetMs: t,
          };
        });

        const near = (this._telEvents || []).filter(
          (e) => Math.abs(e.t - t) <= C.TELEMETRY.NEAR_EVENTS_WINDOW_MS
        );
        return {
          timeLabel: TEL.formatDayTime(t, tz),
          tag,
          cards,
          nearEvents: near.slice(0, C.TELEMETRY.NEAR_EVENTS_MAX).map((e) => ({
            time: TEL.formatTimeSec(e.t, tz),
            sev: e.sev,
            type: e.type,
            cam: e.cam,
          })),
          nearTotal: near.length,
          nearCrit: near.filter((e) => e.sev === "crit").length,
          nearWarn: near.filter((e) => e.sev === "warn").length,
        };
      },

      get telWindowStats() {
        if (!this.telData || !this.telData.bucketMs.length) {
          return { open: 0, resolved: 0, lost: "0 min", offline: "0 min", missed: 0 };
        }
        const d = this.telData;
        const L0 = d.bucketMs[this.telLo];
        const L1 = d.bucketMs[this.telHi] + C.TELEMETRY.BUCKET_MS;
        const cf = this.telCamFilter;
        const inRange = d.incidents.filter(
          (x) => x.ts <= L1 && x.te >= L0 && (!cf || x.cameraName === cf)
        );
        const open = inRange.filter((x) => x.ong).length;
        const scCams = d.cams.filter((c) => !cf || c.name === cf);
        const lostMin =
          scCams.reduce(
            (s, c) => s + c.st.slice(this.telLo, this.telHi + 1).filter((st) => st === "missed" || st === "gap").length,
            0
          ) * 5;
        const offMin =
          scCams.reduce(
            (s, c) => s + c.st.slice(this.telLo, this.telHi + 1).filter(TEL.isOff).length,
            0
          ) * 5;
        const missed = (this._telGroups || []).filter(
          (g) => g.type === "schedule_missed_offline" && g.t >= L0 && g.t < L1 && (!cf || g.cam === cf)
        ).length;
        return {
          open,
          resolved: Math.max(0, inRange.length - open),
          lost: TEL.durMs(lostMin * 60000),
          offline: TEL.durMs(offMin * 60000),
          missed,
        };
      },

      get telFilteredIncidents() {
        if (!this.telData || !this.telData.bucketMs.length) return [];
        const d = this.telData;
        const L0 = d.bucketMs[this.telLo];
        const L1 = d.bucketMs[this.telHi] + C.TELEMETRY.BUCKET_MS;
        const cf = this.telCamFilter;
        const q = this.telemetryQuery.trim().toLowerCase();
        const tz = this.telActiveTz;
        return d.incidents
          .filter((inc) => {
            if (inc.ts > L1 || inc.te < L0) return false;
            if (cf && inc.cameraName !== cf) return false;
            if (this.telIncFilter === "ong" && !inc.ong) return false;
            if (this.telIncFilter === "unack" && inc.ackAt) return false;
            if (this.telSevFilter && inc.sev !== this.telSevFilter) return false;
            if (!q) return true;
            const hay = [
              inc.title,
              inc.cameraName,
              inc.cause,
              ...(inc.notes || []).map((n) => n.note_text),
            ]
              .join(" ")
              .toLowerCase();
            return hay.includes(q);
          })
          .map((inc) => ({
            ...inc,
            startLabel: TEL.formatDayTime(inc.ts, tz),
            endLabel: inc.ong ? "now" : TEL.formatTime(inc.te, tz),
            durLabel: TEL.durMs(inc.te - inc.ts),
            ackLabel: inc.ackAt ? `Acknowledged ${TEL.formatTime(Date.parse(inc.ackAt), tz)}` : "",
            steps: (this._telEvents || [])
              .filter((e) => e.cam === inc.cameraName && e.t >= inc.ts && e.t <= inc.te + C.TELEMETRY.BUCKET_MS)
              .sort((a, b) => a.t - b.t)
              .map((e) => ({
                timeTxt: TEL.formatTimeSec(e.t, tz),
                offTxt: e.t - inc.ts < 60000 ? "start" : `+${TEL.durMs(e.t - inc.ts)}`,
                sev: e.sev,
                type: e.type,
                msg: e.msg,
              })),
          }));
      },

      get telFilteredEventGroups() {
        if (!this.telData || !this.telData.bucketMs.length) return { rows: [], remaining: 0 };
        const d = this.telData;
        const L0 = d.bucketMs[this.telLo];
        const L1 = d.bucketMs[this.telHi] + C.TELEMETRY.BUCKET_MS;
        const cf = this.telCamFilter;
        const q = this.telemetryQuery.trim().toLowerCase();
        const tz = this.telActiveTz;
        const matching = (this._telGroups || []).filter((g) => {
          if (g.t < L0 || g.t >= L1) return false;
          if (this.telSevFilter && g.sev !== this.telSevFilter) return false;
          if (cf && g.cam !== cf) return false;
          if (!q) return true;
          const lbl = C.TELEMETRY.EVENT_LABELS[g.type] || "";
          return `${lbl} ${g.type} ${g.cam} ${g.msg}`.toLowerCase().includes(q);
        });
        const sliced = matching.slice(0, this.telEventLimit);
        let prevDay = "";
        const rows = sliced.map((g) => {
          const day = TEL.formatDayHeader(g.t, tz, this.nowMs);
          const showDay = day !== prevDay;
          prevDay = day;
          const cam = d.cams.find((c) => c.name === g.cam);
          const lossVal = cam && cam.loss[g.i] != null ? `${cam.loss[g.i]}%` : "";
          const sigVal = cam && cam.sig[g.i] != null ? `${Math.round(cam.sig[g.i])} dBm` : "";
          return {
            id: `${g.id}_${g.t}`,
            i: g.i,
            day,
            showDay,
            time: TEL.formatTime(g.t, tz),
            ago: `${TEL.durMs(this.nowMs - g.t)} ago`,
            label: C.TELEMETRY.EVENT_LABELS[g.type] || g.type,
            type: g.type,
            sev: g.sev,
            cam: g.cam,
            msg: g.msg,
            repeatLabel: g.n > 1 ? `×${g.n} since ${TEL.formatTime(g.t0, tz)}` : "",
            ctx: [lossVal ? `loss ${lossVal}` : "", sigVal].filter(Boolean).join(" · "),
          };
        });
        return { rows, remaining: Math.max(0, matching.length - sliced.length) };
      },

      get telVolumeSummaryLabel() {
        if (!this.telData) return "";
        const hiddenSet = new Set(this.telHiddenCamIds);
        let total = 0;
        for (const row of this.telData.vol.matrix) {
          this.telData.cams.forEach((c, ci) => {
            if (!hiddenSet.has(c.id)) total += Number(row[ci]) || 0;
          });
        }
        return `${total.toFixed(0)} GB total · avg ${(total / C.TELEMETRY.ANALYTICS_DAYS).toFixed(1)} GB/day`;
      },

      get telDateBounds() {
        if (!this.telData || !this.telData.bucketMs.length) return { min: "", max: "", value: "" };
        const ms = this.telData.bucketMs;
        const tz = this.telActiveTz;
        return {
          min: TEL.formatDateKey(ms[0], tz),
          max: TEL.formatDateKey(ms[ms.length - 1], tz),
          value: TEL.formatDateKey(ms[Math.min(ms.length - 1, this.telHi)], tz),
        };
      },

      get telCanPrevIssue() {
        return Boolean(this.telData && this.telData.issueStarts.some((i) => i < this.telCur));
      },

      get telCanNextIssue() {
        return Boolean(this.telData && this.telData.issueStarts.some((i) => i > this.telCur));
      },

      initTelemetryWorkspace() {
        if (!this.authStatus.authenticated) return;
        clearInterval(this._telTickTimer);
        this._telTickTimer = setInterval(() => {
          if (!this.lastTelemetryAtMs) return;
          this.telFeedAgeSec = Math.max(0, Math.floor((Date.now() - this.lastTelemetryAtMs) / 1000));
          this.telStale = this.telFeedAgeSec > 15;
        }, 1000);

        if (!this._telResizeBound) {
          this._telResizeBound = () => {
            if (this.route !== C.ROUTES.TELEMETRY) return;
            if (this._telBrChart) this._telBrChart.resize();
            if (this._telBarsChart) this._telBarsChart.resize();
            for (const ch of this._telMiniCharts) {
              if (ch) ch.resize();
            }
            const tbEl = document.getElementById("tel-toolbar");
            if (tbEl) {
              document.documentElement.style.setProperty("--tb", `${tbEl.offsetHeight}px`);
            }
            requestAnimationFrame(() => this.syncTelemetryCursorDom());
          };
          window.addEventListener("resize", this._telResizeBound);
        }
        this.loadTelemetry(Boolean(this.telData));
      },

      teardownTelemetryWorkspace() {
        if (this._telAbortCtrl) {
          this._telAbortCtrl.abort();
          this._telAbortCtrl = null;
        }
        clearInterval(this._telTickTimer);
        this._telTickTimer = null;
        if (this._telResizeBound) {
          window.removeEventListener("resize", this._telResizeBound);
          this._telResizeBound = null;
        }
        if (Array.isArray(this._telScrubCleanups)) {
          for (const fn of this._telScrubCleanups) {
            if (typeof fn === "function") fn();
          }
          this._telScrubCleanups = [];
        }
        this._telBrChart = TEL_CHARTS.disposeChart(this._telBrChart);
        this._telBarsChart = TEL_CHARTS.disposeChart(this._telBarsChart);
        for (const ch of this._telMiniCharts || []) {
          TEL_CHARTS.disposeChart(ch);
        }
        this._telMiniCharts = [];
      },

      async loadTelemetry(silent = false) {
        if (this._telAbortCtrl) {
          this._telAbortCtrl.abort();
        }
        const ctrl = new AbortController();
        this._telAbortCtrl = ctrl;
        if (!silent) this.telemetryLoading = true;
        try {
          const tzParam = this.telActiveTz || "UTC";
          const [winDto, events, audit] = await Promise.all([
            API.getTelemetryWindow(this.telHours, this.telEndUtc, tzParam, { signal: ctrl.signal }),
            API.listEvents(null, C.TELEMETRY.EVENTS_LIMIT).catch(() => []),
            this.isAdmin ? API.listAuditLog(C.TELEMETRY.AUDIT_LIMIT).catch(() => []) : [],
          ]);
          if (ctrl.signal.aborted) return;

          if (typeof root.nvrHeartbeat === "function") root.nvrHeartbeat();
          const adapted = TEL.adaptWindowPayload(
            winDto,
            this.cameras,
            this.health,
            this.globalSettings,
            this.telActiveTz
          );
          const grouped = TEL.groupEvents(events, adapted.bucketMs, adapted.camNameById);
          this._telEvents = grouped.events;
          this._telGroups = grouped.groups;
          this.telemetryEvents = events;
          this.telemetryAudit = audit;
          this.telData = adapted;

          const n = Math.max(0, adapted.bucketMs.length - 1);
          this.telLo = 0;
          this.telHi = n;
          if (!this.telPin || this.telCur > n) {
            this.telCur = n;
          }
          for (const inc of adapted.incidents) {
            if (inc.ong && this.telOpenIncidents[inc.key] == null) {
              this.telOpenIncidents[inc.key] = true;
            }
          }
          this.$nextTick(() => {
            this.renderTelemetryCharts();
            this.attachTelemetryScrubbers();
            this.syncTelemetryCursorDom();
            const tbEl = document.getElementById("tel-toolbar");
            if (tbEl) {
              document.documentElement.style.setProperty("--tb", `${tbEl.offsetHeight}px`);
            }
          });
        } catch (err) {
          if (err && err.name === "AbortError") return;
          this.pushToast((err && err.detail) || "Failed to load telemetry window", "error");
        } finally {
          if (!silent) this.telemetryLoading = false;
        }
      },

      renderTelemetryCharts() {
        if (!this.telData) return;
        const d = this.telData;
        const lo = this.telLo;
        const hi = this.telHi;
        const tz = this.telActiveTz;
        const hiddenSet = new Set(this.telHiddenCamIds);
        const labels = [];
        for (let i = lo; i <= hi; i += 1) {
          labels.push(TEL.formatTime(d.bucketMs[i], tz));
        }

        const plotCanvas = document.getElementById("tel-plot-canvas");
        this._telBrChart = TEL_CHARTS.buildBitrateChart(plotCanvas, this._telBrChart, {
          cameras: d.cams,
          hiddenCamIds: hiddenSet,
          lo,
          hi,
          labels,
          runsFn: (c) => TEL.computeTimelineRuns(c.st, lo, hi),
          isOffFn: TEL.isOff,
        });

        const miniSpecs = TEL.buildMiniSpecs(d.cams, d.host);
        this._telMiniCharts = TEL_CHARTS.buildMiniCharts(
          miniSpecs,
          (idx) => document.getElementById(`tel-mini-canvas-${idx}`),
          this._telMiniCharts,
          { lo, hi, labels }
        );

        const barsCanvas = document.getElementById("tel-bars-canvas");
        this._telBarsChart = TEL_CHARTS.buildDailyVolumeChart(barsCanvas, this._telBarsChart, {
          cameras: d.cams,
          hiddenCamIds: hiddenSet,
          labels: d.vol.labels,
          dayMatrix: d.vol.matrix,
        });
        const lastRow = d.vol.matrix[d.vol.matrix.length - 1] || [];
        const todayTot = d.cams.reduce(
          (s, c, ci) => s + (hiddenSet.has(c.id) ? 0 : Number(lastRow[ci]) || 0),
          0
        );
        this.telVolReadout = `Today: ${todayTot.toFixed(2)} GB total`;
      },

      syncTelemetryCursorDom() {
        if (!this.telData || !this.telData.bucketMs.length) return;
        const d = this.telData;
        const lo = this.telLo;
        const hi = this.telHi;
        const spanCount = Math.max(1, hi - lo + 1);
        const cur = Math.min(hi, Math.max(lo, this.telCur));
        const pct = `${(((cur - lo + 0.5) / spanCount) * 100).toFixed(3)}%`;
        const tStr = TEL.formatTime(d.bucketMs[cur], this.telActiveTz);

        const miniEls = [...document.querySelectorAll("#view-telemetry-root .tel-mplot")];
        const chartForEl = (wp) => {
          if (!wp) return null;
          if (wp.id === "tel-plot") return this._telBrChart;
          if (wp.classList && wp.classList.contains("tel-mplot")) {
            return this._telMiniCharts[miniEls.indexOf(wp)] || null;
          }
          return null;
        };

        document.querySelectorAll("#view-telemetry-root .tel-cur").forEach((el) => {
          const wp = el.parentElement;
          const px = TEL_CHARTS.chartX(chartForEl(wp), cur - lo, spanCount);
          el.style.left = px != null ? `${px}px` : pct;
          el.dataset.t = tStr;
          const wd = (wp && wp.clientWidth) || 1;
          const xx = px != null ? px : (parseFloat(pct) / 100) * wd;
          el.classList.toggle("edge-r", xx > wd - 34);
          el.classList.toggle("edge-l", xx < 34);
        });

        const miniSpecs = TEL.buildMiniSpecs(d.cams, d.host);
        document.querySelectorAll("#view-telemetry-root .tel-mv").forEach((el) => {
          const spec = miniSpecs[Number(el.dataset.m)];
          if (!spec) return;
          el.textContent = spec.ser
            .map((s) => (s.d[cur] == null ? "—" : `${s.d[cur]}${spec.u}`))
            .join(" · ");
        });
      },

      scheduleTelemetryCursorSync() {
        if (this._telRafPending) return;
        this._telRafPending = true;
        requestAnimationFrame(() => {
          this._telRafPending = false;
          this.syncTelemetryCursorDom();
        });
      },

      attachTelemetryScrubbers() {
        for (const fn of this._telScrubCleanups || []) {
          if (typeof fn === "function") fn();
        }
        this._telScrubCleanups = [];
        const miniEls = [...document.querySelectorAll("#view-telemetry-root .tel-mplot")];
        const opts = {
          getLo: () => this.telLo,
          getCount: () => Math.max(1, this.telHi - this.telLo + 1),
          getChartFor: (wp) => {
            if (!wp) return null;
            if (wp.id === "tel-plot") return this._telBrChart;
            if (wp.classList && wp.classList.contains("tel-mplot")) {
              return this._telMiniCharts[miniEls.indexOf(wp)] || null;
            }
            return null;
          },
          onHoverIdx: (idx) => {
            if (!this.telPin && idx !== this.telCur) {
              this.telCur = idx;
              this.scheduleTelemetryCursorSync();
            }
          },
          onPinIdx: (idx) => {
            this.telPin = true;
            this.telCur = idx;
            this.syncTelemetryCursorDom();
          },
          onLeave: () => {
            if (!this.telPin && this.telCur !== this.telHi) {
              this.telCur = this.telHi;
              this.scheduleTelemetryCursorSync();
            }
          },
          onZoomRange: (a, z) => {
            const minSpan = C.TELEMETRY.MIN_ZOOM_BUCKETS - 1;
            const maxIdx = this.telData ? Math.max(0, this.telData.bucketMs.length - 1) : z;
            const end = z - a < minSpan ? Math.min(maxIdx, a + minSpan) : z;
            this.telLo = a;
            this.telHi = end;
            this.telPin = false;
            this.telCur = end;
            this.$nextTick(() => {
              this.renderTelemetryCharts();
              this.syncTelemetryCursorDom();
            });
          },
          onStep: (delta) => {
            this.telPin = true;
            this.telCur = Math.min(this.telHi, Math.max(this.telLo, this.telCur + delta));
            this.syncTelemetryCursorDom();
          },
        };

        for (const [id, sel] of [
          ["tel-tracks", null],
          ["tel-plot", null],
          ["tel-minis", ".tel-mplot"],
          ["tel-minis2", ".tel-mplot"],
        ]) {
          const el = document.getElementById(id);
          if (el) {
            this._telScrubCleanups.push(
              TEL.attachScrubber(el, sel ? Object.assign({ selector: sel }, opts) : opts)
            );
          }
        }
      },

      setTelemetryRange(hours) {
        this.telHours = Number(hours) || C.TELEMETRY.DEFAULT_RANGE_HOURS;
        this.telPin = false;
        this.loadTelemetry(false);
      },

      setTelemetryTzMode(mode) {
        this.telTzMode = mode;
        this.$nextTick(() => {
          this.renderTelemetryCharts();
          this.syncTelemetryCursorDom();
        });
      },

      jumpTelemetryDate(dateStr) {
        if (!dateStr) return;
        this.telEndUtc = `${dateStr}T23:59:59Z`;
        this.telPin = false;
        this.loadTelemetry(false);
      },

      jumpTelemetryNow() {
        this.telEndUtc = null;
        this.telPin = false;
        this.telTbMenuOpen = false;
        this.loadTelemetry(false);
      },

      stepTelemetryIssue(delta) {
        if (!this.telData) return;
        const starts = this.telData.issueStarts;
        const target =
          delta < 0
            ? [...starts].reverse().find((i) => i < this.telCur)
            : starts.find((i) => i > this.telCur);
        if (target != null) this.goToTelemetryBucket(target);
      },

      goToTelemetryBucket(idx) {
        if (!this.telData || !this.telData.bucketMs.length) return;
        const maxIdx = this.telData.bucketMs.length - 1;
        this.telPin = true;
        this.telCur = Math.min(maxIdx, Math.max(0, Number(idx) || 0));
        if (this.telCur < this.telLo || this.telCur > this.telHi) {
          this.telLo = 0;
          this.telHi = maxIdx;
          this.$nextTick(() => this.renderTelemetryCharts());
        }
        this.$nextTick(() => {
          this.syncTelemetryCursorDom();
          const tr = document.getElementById("tel-tracks");
          if (tr && typeof tr.scrollIntoView === "function") {
            tr.scrollIntoView({ behavior: "smooth", block: "center" });
          }
        });
      },

      toggleTelemetryCam(camId) {
        if (!this.telData) return;
        const next = new Set(this.telHiddenCamIds);
        if (next.has(camId)) {
          next.delete(camId);
        } else if (next.size < this.telData.cams.length - 1) {
          next.add(camId);
        }
        this.telHiddenCamIds = [...next];
        this.$nextTick(() => {
          this.renderTelemetryCharts();
          this.syncTelemetryCursorDom();
        });
      },

      isTelemetryCamVisible(camId) {
        return !this.telHiddenCamIds.includes(camId);
      },

      toggleTelemetryDiagExpand(camId) {
        const exp = Object.assign({}, this.telExpandedDiagCams);
        const col = Object.assign({}, this.telCollapsedDiagCams);
        const currentlyExpanded = Boolean(exp[camId] || (this.telPin && !col[camId]));
        if (currentlyExpanded) {
          delete exp[camId];
          col[camId] = true;
        } else {
          delete col[camId];
          exp[camId] = true;
        }
        this.telExpandedDiagCams = exp;
        this.telCollapsedDiagCams = col;
      },

      async ackTelemetryIncident(inc) {
        if (!this.isAdmin || !inc) return;
        try {
          const nextAck = !Boolean(inc.ackAt);
          const res = await API.ackTelemetryIncident(
            inc.key,
            inc.cameraId,
            inc.startedAtUtc,
            nextAck
          );
          inc.ackAt = res.ack_at_utc || null;
          this.pushToast(nextAck ? "Incident acknowledged" : "Acknowledgement cleared", "info");
        } catch (err) {
          this.pushToast((err && err.detail) || "Failed to update acknowledgement", "error");
        }
      },

      async saveTelemetryIncidentNote(inc) {
        if (!this.isAdmin || !inc) return;
        const raw = String(this.telNoteDrafts[inc.key] || "").trim().slice(0, C.TELEMETRY.NOTE_MAX_LEN);
        if (!raw) return;
        try {
          const note = await API.addTelemetryIncidentNote(
            inc.key,
            inc.cameraId,
            inc.startedAtUtc,
            raw
          );
          inc.notes = (inc.notes || []).concat([note]);
          this.telNoteDrafts = Object.assign({}, this.telNoteDrafts, { [inc.key]: "" });
          this.pushToast("Note saved", "info");
        } catch (err) {
          this.pushToast((err && err.detail) || "Failed to save note", "error");
        }
      },

      copyTelemetryDiagnostics(inc, btnEl) {
        const text = TEL.buildDiagnosticCopyText(inc, this.telActiveTz, this.telTzLabel);
        if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
          navigator.clipboard
            .writeText(text)
            .then(() => {
              if (btnEl) btnEl.textContent = "Copied";
              setTimeout(() => {
                if (btnEl) btnEl.textContent = "Copy diagnostics";
              }, 1500);
            })
            .catch(() => this.pushToast("Clipboard copy failed", "error"));
        }
      },

      exportTelemetryBundle() {
        this.telTbMenuOpen = false;
        window.location.href = API.exportTelemetryUrl(
          this.telHours,
          this.telEndUtc,
          this.telActiveTz || "UTC"
        );
      },

      // --- View 4: Unified Per-Camera Sheet ---
      snapshotCameraNvrForm(form) {
        return JSON.stringify({
          name: String((form && form.name) || "").trim(),
          default_stream: Number(form ? form.default_stream : 1),
          record_audio: Boolean(form && form.record_audio),
          auto_revert_min: Number(form ? form.auto_revert_min : 0) || 0,
          monthly_cap_gb: String((form && form.monthly_cap_gb) || "").trim(),
          retention_days_override: String((form && form.retention_days_override) || "").trim(),
          segment_sec_override: String((form && form.segment_sec_override) || "").trim(),
          timezone: String((form && form.timezone) || "UTC").trim() || "UTC",
        });
      },

      initCameraNvrForm(camera) {
        this.cameraNvrForm = {
          name: camera.name,
          enabled: Boolean(camera.enabled),
          default_stream: camera.default_stream,
          record_audio: Boolean(camera.record_audio),
          auto_revert_min: camera.auto_revert_min,
          monthly_cap_gb: camera.monthly_cap_gb != null ? String(camera.monthly_cap_gb) : "",
          retention_days_override:
            camera.retention_days_override != null ? String(camera.retention_days_override) : "",
          segment_sec_override:
            camera.segment_sec_override != null ? String(camera.segment_sec_override) : "",
          timezone: camera.timezone || "UTC",
          timezone_confirmed: Boolean(camera.timezone_confirmed),
          busy: false,
          error: "",
        };
        this.cameraNvrBaselineJson = this.snapshotCameraNvrForm(this.cameraNvrForm);
      },

      async confirmCameraTimezone(targetTz) {
        const cam = this.activeCameraSheetRecord;
        if (!cam || !this.isAdmin || this.cameraNvrForm.busy) return;
        const cleanTz = String(targetTz || "UTC").trim() || "UTC";
        this.cameraNvrForm.busy = true;
        this.cameraNvrForm.error = "";
        try {
          await API.updateCamera(cam.id, {
            timezone: cleanTz,
            timezone_confirmed: true,
          });
          this.cameraNvrForm.timezone = cleanTz;
          this.cameraNvrForm.timezone_confirmed = true;
          const prevBase = this.cameraNvrBaselineJson
            ? JSON.parse(this.cameraNvrBaselineJson)
            : {};
          prevBase.timezone = cleanTz;
          this.cameraNvrBaselineJson = JSON.stringify(prevBase);
          await Promise.all([this.loadFleetData(false), this.refreshHealth()]);
          this.pushToast(`Timezone set to ${cleanTz}`, "info");
        } catch (err) {
          const msg = (err && err.detail) || "Failed to confirm timezone";
          this.cameraNvrForm.error = msg;
          this.pushToast(msg, "error");
        } finally {
          this.cameraNvrForm.busy = false;
        }
      },

      openCameraSheet(camera, initialTab = "nvr") {
        this.cameraSheetId = camera.id;
        this.cameraSheetTab = initialTab;
        this.cameraConfirmAction = null;
        this.cameraConfirmInput = "";
        this.cameraDiscardAlertOpen = false;
        this.cameraRawRpcOpen = false;
        this.clearHwBusyCooldown();
        this.cameraHw = HW.createEmptyState();
        this.cameraHwError = "";
        this.initCameraNvrForm(camera);
        this.initCameraRecDraft(camera);
        this.cameraSheetOpen = true;
        if (initialTab === "hardware") {
          this.loadCameraHardware(camera, false);
        }
      },

      requestCloseCameraSheet() {
        if (this.isCameraSheetAnyDirty) {
          this.cameraDiscardAlertOpen = true;
          return;
        }
        this.clearHwBusyCooldown();
        this.cameraSheetOpen = false;
        this.cameraConfirmAction = null;
      },

      cancelDiscardCameraSheet() {
        this.cameraDiscardAlertOpen = false;
      },

      confirmDiscardAndCloseCameraSheet() {
        const cam = this.activeCameraSheetRecord;
        if (cam) {
          this.initCameraNvrForm(cam);
          this.initCameraRecDraft(cam);
        }
        this.discardCameraHwDraft();
        this.clearHwBusyCooldown();
        this.cameraDiscardAlertOpen = false;
        this.timePicker.open = false;
        this.cameraConfirmAction = null;
        this.cameraSheetOpen = false;
      },

      discardCameraHwDraft() {
        this.cameraHw.draftValues = Object.assign({}, this.cameraHw.baselineValues);
        this.cameraHw.fieldStatuses = {};
        this.cameraHw.staleConflicts = {};
        this.cameraHw.rebootConfirmOpen = false;
        this.cameraHwError = "";
      },

      discardActiveCameraTab() {
        if (this.cameraSheetTab === "nvr") {
          const cam = this.activeCameraSheetRecord;
          if (cam) {
            this.initCameraNvrForm(cam);
            this.initCameraRecDraft(cam);
          }
          return;
        }
        if (this.cameraSheetTab === "hardware") {
          this.discardCameraHwDraft();
        }
      },

      async saveActiveCameraTab() {
        if (this.cameraSheetTab === "nvr") {
          await this.saveCameraNvrSettings();
          return;
        }
        if (this.cameraSheetTab === "hardware") {
          await this.applyCameraHardwareSettings();
        }
      },

      openCameraSettingsById(cameraId, initialTab = "nvr") {
        const cam = this.cameras.find((c) => c.id === cameraId);
        if (cam) {
          this.openCameraSheet(cam, initialTab);
        }
      },

      initCameraRecDraft(camera) {
        if (this.cameraRecDraft && this.cameraRecDraft._validateTimer) {
          clearTimeout(this.cameraRecDraft._validateTimer);
        }
        const mode = (camera && camera.recording_mode) || "continuous";
        const intervals = SCHED.serializeIntervalsForApi(
          (camera && camera.recording_schedule) || []
        );
        const baselineJson = JSON.stringify({ mode, intervals });
        this.cameraRecDraft = {
          mode,
          intervals,
          baselineJson,
          previewDay: this.cameraRecDraft ? this.cameraRecDraft.previewDay || 0 : 0,
          valid: true,
          validationError: "",
          validating: false,
          totalHoursPerWeek: 0,
          saving: false,
          _validateTimer: null,
        };
        if (mode === "scheduled" && intervals.length > 0) {
          this.validateCameraRecDraftNow();
        }
      },

      toggleScheduleClockFormat() {
        this.use24HourClock = !this.use24HourClock;
        this.scheduleStartOptions = SCHED.build5MinTimeOptions(this.use24HourClock, false);
        this.scheduleEndOptions = SCHED.build5MinTimeOptions(this.use24HourClock, true);
      },

      selectRecordingMode(mode) {
        if (!this.isAdmin || !this.cameraNvrForm.enabled) return;
        this.cameraRecDraft.mode = mode;
        if (mode === "scheduled" && this.cameraRecDraft.intervals.length === 0) {
          this.cameraRecDraft.intervals = [SCHED.buildDefaultInterval([])];
        }
        if (mode === "scheduled") {
          this.scheduleValidateDraft();
        } else {
          this.cameraRecDraft.valid = true;
          this.cameraRecDraft.validationError = "";
        }
      },

      addScheduleInterval() {
        if (!this.isAdmin || !this.cameraNvrForm.enabled) return;
        if (this.cameraRecDraft.intervals.length >= C.SCHEDULE.MAX_INTERVALS) {
          this.pushToast(`Maximum ${C.SCHEDULE.MAX_INTERVALS} intervals per camera`, "error");
          return;
        }
        this.cameraRecDraft.intervals = this.cameraRecDraft.intervals.concat([
          SCHED.buildSmartNextInterval(this.cameraRecDraft.intervals),
        ]);
        this.scheduleValidateDraft();
      },

      scheduleDayPresetFor(interval) {
        return SCHED.matchDayPreset(interval ? interval.days : []);
      },

      applyScheduleDayPreset(idx, presetDays) {
        if (!this.isAdmin || !this.cameraNvrForm.enabled) return;
        const item = this.cameraRecDraft.intervals[idx];
        if (!item) return;
        item.days = Array.from(presetDays || []);
        this.scheduleValidateDraft();
      },

      formatScheduleMinutes(minutes, isEnd = false) {
        return SCHED.formatMinutes(minutes, this.use24HourClock, isEnd);
      },

      openTimePicker(idx, field) {
        if (!this.isAdmin || !this.cameraNvrForm.enabled) return;
        const item = this.cameraRecDraft.intervals[idx];
        if (!item) return;
        const isEnd = field === "end_min";
        const parts = SCHED.decomposeMinutes(item[field], isEnd);
        this.timePicker = {
          open: true,
          intervalIdx: idx,
          field,
          hour24: parts.hour24,
          minute: parts.minute,
          isEndOfDay: parts.isEndOfDay,
        };
        this.$nextTick(() => {
          const el = document.querySelector(".ui-time-picker [aria-selected='true']");
          if (el && typeof el.focus === "function") el.focus();
        });
      },

      closeTimePicker() {
        this.timePicker.open = false;
      },

      commitTimePickerValue() {
        const idx = this.timePicker.intervalIdx;
        const field = this.timePicker.field;
        const item = this.cameraRecDraft.intervals[idx];
        if (!item) return;
        const isEnd = field === "end_min";
        const nextMins = this.timePicker.isEndOfDay
          ? C.SCHEDULE.MINUTES_PER_DAY
          : SCHED.composeMinutes(this.timePicker.hour24, this.timePicker.minute, isEnd);
        item[field] = nextMins;
        this.scheduleValidateDraft();
      },

      selectTimePickerHour12(h12) {
        this.timePicker.isEndOfDay = false;
        this.timePicker.hour24 = SCHED.hour12To24(h12, this.timePickerPeriod);
        if (
          this.timePicker.field === "end_min" &&
          this.timePicker.hour24 === 0 &&
          this.timePicker.minute === 0
        ) {
          this.timePicker.isEndOfDay = true;
        }
        this.commitTimePickerValue();
      },

      selectTimePickerHour24(h24) {
        this.timePicker.isEndOfDay = false;
        this.timePicker.hour24 = Number(h24);
        if (
          this.timePicker.field === "end_min" &&
          this.timePicker.hour24 === 0 &&
          this.timePicker.minute === 0
        ) {
          this.timePicker.isEndOfDay = true;
        }
        this.commitTimePickerValue();
      },

      selectTimePickerMinute(min) {
        this.timePicker.isEndOfDay = false;
        this.timePicker.minute = Number(min);
        if (
          this.timePicker.field === "end_min" &&
          this.timePicker.hour24 === 0 &&
          this.timePicker.minute === 0
        ) {
          this.timePicker.isEndOfDay = true;
        }
        this.commitTimePickerValue();
      },

      selectTimePickerPeriod(period) {
        if (period !== "AM" && period !== "PM") return;
        const h12 = this.timePickerHour12;
        this.timePicker.isEndOfDay = false;
        this.timePicker.hour24 = SCHED.hour12To24(h12, period);
        if (
          this.timePicker.field === "end_min" &&
          this.timePicker.hour24 === 0 &&
          this.timePicker.minute === 0
        ) {
          this.timePicker.isEndOfDay = true;
        }
        this.commitTimePickerValue();
      },

      selectTimePickerEndOfDay() {
        if (this.timePicker.field !== "end_min") return;
        this.timePicker.isEndOfDay = true;
        this.timePicker.hour24 = 0;
        this.timePicker.minute = 0;
        this.commitTimePickerValue();
        this.closeTimePicker();
      },

      applyTimePresetToPicker(preset) {
        const idx = this.timePicker.intervalIdx;
        const item = this.cameraRecDraft.intervals[idx];
        if (!item || !preset) return;
        item.start_min = Number(preset.start_min);
        item.end_min = Number(preset.end_min);
        this.scheduleValidateDraft();
        this.closeTimePicker();
      },

      handleTimePickerKeydown(ev) {
        if (!this.timePicker.open) return;
        if (ev.key === "Enter") {
          ev.preventDefault();
          this.closeTimePicker();
          return;
        }
        if (ev.key === "ArrowUp" || ev.key === "ArrowDown") {
          ev.preventDefault();
          const step = ev.key === "ArrowUp" ? C.SCHEDULE.SLOT_MIN : -C.SCHEDULE.SLOT_MIN;
          const isEnd = this.timePicker.field === "end_min";
          const cur = this.timePicker.isEndOfDay
            ? C.SCHEDULE.MINUTES_PER_DAY
            : this.timePicker.hour24 * C.SCHEDULE.MINUTES_PER_HOUR + this.timePicker.minute;
          const maxVal = isEnd
            ? C.SCHEDULE.MINUTES_PER_DAY
            : C.SCHEDULE.MINUTES_PER_DAY - C.SCHEDULE.SLOT_MIN;
          const minVal = isEnd ? C.SCHEDULE.SLOT_MIN : 0;
          const next = Math.max(minVal, Math.min(maxVal, cur + step));
          const parts = SCHED.decomposeMinutes(next, isEnd);
          this.timePicker.hour24 = parts.hour24;
          this.timePicker.minute = parts.minute;
          this.timePicker.isEndOfDay = parts.isEndOfDay;
          this.commitTimePickerValue();
        }
      },

      removeScheduleInterval(idx) {
        if (!this.isAdmin || !this.cameraNvrForm.enabled) return;
        this.cameraRecDraft.intervals = this.cameraRecDraft.intervals.filter((_, i) => i !== idx);
        this.scheduleValidateDraft();
      },

      toggleScheduleDay(idx, dayId) {
        if (!this.isAdmin || !this.cameraNvrForm.enabled) return;
        const item = this.cameraRecDraft.intervals[idx];
        if (!item) return;
        const has = item.days.includes(dayId);
        const nextDays = has
          ? item.days.filter((d) => d !== dayId)
          : item.days.concat([dayId]).sort((a, b) => a - b);
        item.days = nextDays;
        this.scheduleValidateDraft();
      },

      updateScheduleIntervalTime(idx, field, val) {
        if (!this.isAdmin || !this.cameraNvrForm.enabled) return;
        const item = this.cameraRecDraft.intervals[idx];
        if (!item) return;
        item[field] = Number(val);
        this.scheduleValidateDraft();
      },

      scheduleValidateDraft() {
        if (this.cameraRecDraft._validateTimer) {
          clearTimeout(this.cameraRecDraft._validateTimer);
        }
        this.cameraRecDraft._validateTimer = setTimeout(() => {
          this.validateCameraRecDraftNow();
        }, C.TIMINGS_MS.SCHEDULE_VALIDATE_DEBOUNCE);
      },

      async validateCameraRecDraftNow() {
        if (this.cameraRecDraft.mode !== "scheduled") {
          this.cameraRecDraft.valid = true;
          this.cameraRecDraft.validationError = "";
          return true;
        }
        const serialized = SCHED.serializeIntervalsForApi(this.cameraRecDraft.intervals);
        if (serialized.length === 0) {
          this.cameraRecDraft.valid = false;
          this.cameraRecDraft.validationError = "Add at least one interval for Scheduled mode.";
          this.cameraRecDraft.totalHoursPerWeek = 0;
          return false;
        }
        this.cameraRecDraft.validating = true;
        try {
          const res = await API.validateSchedule(serialized);
          this.cameraRecDraft.valid = Boolean(res && res.valid);
          this.cameraRecDraft.validationError = (res && res.error) || "";
          this.cameraRecDraft.totalHoursPerWeek = Number((res && res.total_hours_per_week) || 0);
          return this.cameraRecDraft.valid;
        } catch (err) {
          this.cameraRecDraft.valid = false;
          this.cameraRecDraft.validationError = err.detail || "Invalid schedule";
          return false;
        } finally {
          this.cameraRecDraft.validating = false;
        }
      },

      scheduleCoverageForDay(dayIdx) {
        return SCHED.projectDayCoverageSegments(this.cameraRecDraft.intervals, dayIdx);
      },

      isOvernightInterval(interval) {
        return SCHED.isOvernightInterval(interval);
      },

      formatIntervalRange(interval) {
        return SCHED.formatIntervalRange(interval, this.use24HourClock);
      },

      recordingModeLabel(mode) {
        return SCHED.modeLabel(mode);
      },

      discardCameraRecDraft() {
        const cam = this.activeCameraSheetRecord;
        if (cam) {
          this.initCameraRecDraft(cam);
        }
      },

      async saveCameraRecDraft() {
        const cam = this.activeCameraSheetRecord;
        if (!cam || !this.isAdmin || this.cameraRecDraft.saving) return;
        if (this.cameraRecDraft.mode === "scheduled") {
          const ok = await this.validateCameraRecDraftNow();
          if (!ok) {
            return;
          }
        }
        this.cameraRecDraft.saving = true;
        this.cameraNvrForm.error = "";
        try {
          const intervals = SCHED.serializeIntervalsForApi(this.cameraRecDraft.intervals);
          const payload = {
            recording_mode: this.cameraRecDraft.mode,
            recording_schedule: intervals,
          };
          await API.updateCamera(cam.id, payload);
          await Promise.all([this.loadFleetData(), this.refreshHealth()]);
          const updated = this.cameras.find((c) => c.id === cam.id) || cam;
          this.initCameraRecDraft(updated);
          this.pushToast(
            `Saved recording settings (${SCHED.modeLabel(this.cameraRecDraft.mode)})`,
            "info"
          );
        } catch (err) {
          this.cameraNvrForm.error = err.detail || "Failed to save recording settings";
        } finally {
          this.cameraRecDraft.saving = false;
        }
      },

      openCopyRecordingConfigModal(camera) {
        if (!camera || !this.isAdmin) return;
        if (this.isCameraNvrTabDirty) {
          this.pushToast("Save pending camera settings before copying to other cameras", "error");
          return;
        }
        this.copyRecModal = {
          open: true,
          sourceId: camera.id,
          selectedIds: [],
          busy: false,
          error: "",
        };
      },

      toggleCopyTarget(cameraId) {
        if (this.copyRecModal.selectedIds.includes(cameraId)) {
          this.copyRecModal.selectedIds = this.copyRecModal.selectedIds.filter(
            (id) => id !== cameraId
          );
        } else {
          this.copyRecModal.selectedIds = this.copyRecModal.selectedIds.concat([cameraId]);
        }
      },

      async submitCopyRecordingConfig() {
        const src = this.copySourceCamera;
        if (!src || !this.isAdmin || this.copyRecModal.busy) return;
        if (this.copyRecModal.selectedIds.length === 0) {
          this.copyRecModal.error = "Select at least one target camera";
          return;
        }
        this.copyRecModal.busy = true;
        this.copyRecModal.error = "";
        try {
          const resp = await API.copyRecordingConfig(src.id, this.copyRecModal.selectedIds);
          const count = Array.isArray(resp.updated_camera_ids)
            ? resp.updated_camera_ids.length
            : this.copyRecModal.selectedIds.length;
          this.copyRecModal.open = false;
          await Promise.all([this.loadFleetData(), this.refreshHealth()]);
          this.pushToast(`Copied recording config to ${count} camera(s)`, "info");
        } catch (err) {
          this.copyRecModal.error = err.detail || "Failed to copy recording config";
        } finally {
          this.copyRecModal.busy = false;
        }
      },

      switchCameraSheetTab(tabId) {
        this.cameraSheetTab = tabId;
        this.cameraConfirmAction = null;
        const cam = this.activeCameraSheetRecord;
        if (
          tabId === "hardware" &&
          cam &&
          (!this.cameraHw.dto || this.cameraHw.dto.camera_id !== cam.id)
        ) {
          this.loadCameraHardware(cam, false);
        }
      },

      async toggleCameraEnabled(camera) {
        if (!camera || !this.isAdmin || this.cameraNvrForm.busy) return;
        const nextEnabled = !Boolean(camera.enabled);
        this.cameraNvrForm.error = "";
        this.cameraNvrForm.busy = true;
        this.cameraNvrForm.enabled = nextEnabled;
        console.info("[NVR-CAMERA] toggleCameraEnabled", {
          cameraId: camera.id,
          nextEnabled,
        });
        try {
          await API.updateCamera(camera.id, { enabled: nextEnabled });
          if (!nextEnabled) {
            await playerPool.disconnect(camera.id);
          }
          this.streamStates = Object.assign({}, this.streamStates, {
            [camera.id]: nextEnabled ? "connecting" : "offline",
          });
          await Promise.all([this.loadFleetData(), this.refreshHealth()]);
          this.pushToast(
            nextEnabled
              ? `${camera.name} enabled`
              : `${camera.name} disabled (recording mode & schedule preserved)`,
            "info"
          );
        } catch (err) {
          this.cameraNvrForm.enabled = Boolean(camera.enabled);
          const msg = err.detail || "Failed to toggle camera recording";
          this.cameraNvrForm.error = msg;
          this.pushToast(msg, "error");
        } finally {
          this.cameraNvrForm.busy = false;
        }
      },

      async saveCameraNvrSettings() {
        const cam = this.activeCameraSheetRecord;
        if (!cam || !this.isAdmin || this.cameraNvrForm.busy) return;
        if (this.cameraRecDraft.mode === "scheduled") {
          const ok = await this.validateCameraRecDraftNow();
          if (!ok) {
            return;
          }
        }
        this.cameraNvrForm.error = "";
        this.cameraNvrForm.busy = true;
        this.cameraRecDraft.saving = true;
        try {
          const intervals = SCHED.serializeIntervalsForApi(this.cameraRecDraft.intervals);
          const cleanTz = this.cameraNvrForm.timezone.trim() || "UTC";
          const payload = {
            name: this.cameraNvrForm.name.trim(),
            enabled: Boolean(this.cameraNvrForm.enabled),
            default_stream: Number(this.cameraNvrForm.default_stream),
            record_audio: Boolean(this.cameraNvrForm.record_audio),
            auto_revert_min: Number(this.cameraNvrForm.auto_revert_min) || 0,
            timezone: cleanTz,
            timezone_confirmed: Boolean(
              this.cameraNvrForm.timezone_confirmed || cleanTz !== "UTC"
            ),
            recording_mode: this.cameraRecDraft.mode,
            recording_schedule: intervals,
            clear_monthly_cap: !this.cameraNvrForm.monthly_cap_gb.trim(),
            monthly_cap_gb: this.cameraNvrForm.monthly_cap_gb.trim()
              ? Number(this.cameraNvrForm.monthly_cap_gb)
              : null,
            clear_retention_override: !this.cameraNvrForm.retention_days_override.trim(),
            retention_days_override: this.cameraNvrForm.retention_days_override.trim()
              ? Number(this.cameraNvrForm.retention_days_override)
              : null,
            clear_segment_override: !this.cameraNvrForm.segment_sec_override.trim(),
            segment_sec_override: this.cameraNvrForm.segment_sec_override.trim()
              ? Number(this.cameraNvrForm.segment_sec_override)
              : null,
          };
          await API.updateCamera(cam.id, payload);
          await Promise.all([this.loadFleetData(), this.refreshHealth()]);
          const updated = this.cameras.find((c) => c.id === cam.id) || cam;
          this.initCameraNvrForm(updated);
          this.initCameraRecDraft(updated);
          this.pushToast(`Saved settings for ${payload.name}`, "info");
        } catch (err) {
          const msg = err.detail || "Failed to update camera";
          this.cameraNvrForm.error = msg;
          this.pushToast(msg, "error");
        } finally {
          this.cameraNvrForm.busy = false;
          this.cameraRecDraft.saving = false;
        }
      },

      clearHwBusyCooldown() {
        if (this._hwBusyTimer) {
          clearInterval(this._hwBusyTimer);
          this._hwBusyTimer = null;
        }
        if (this.cameraHw) {
          this.cameraHw.busyRetryAfterSec = 0;
        }
      },

      startHwBusyCooldown(seconds) {
        this.clearHwBusyCooldown();
        const safe = Math.max(1, Math.ceil(Number(seconds) || C.HARDWARE.DEFAULT_BUSY_RETRY_SEC));
        this.cameraHw.busyRetryAfterSec = safe;
        this._hwBusyTimer = setInterval(() => {
          if (this.cameraHw.busyRetryAfterSec <= 1) {
            this.clearHwBusyCooldown();
          } else {
            this.cameraHw.busyRetryAfterSec -= 1;
          }
        }, C.HARDWARE.BUSY_COOLDOWN_TICK_MS);
      },

      hwAction(actionKey) {
        return HW.findAction(this.cameraHw.dto, actionKey);
      },

      hwFieldEditable(field) {
        if (HW.isMotionGatedDisabled(field, this.cameraHw.draftValues)) {
          return false;
        }
        return HW.isFieldEditable(this.cameraHw.dto, field, this.isAdmin);
      },

      hwFieldLabel(field) {
        return HW.fieldDisplayLabel(field);
      },

      hwIsMotionDisabled(field) {
        return HW.isMotionGatedDisabled(field, this.cameraHw.draftValues);
      },

      hwIsFieldWarnActive(field) {
        return HW.isFieldActiveWarning(field, this.cameraHw.draftValues);
      },

      hwIsChildField(field) {
        return HW.isChildField(field);
      },

      hwIsFieldVisible(field) {
        const hasNotice = Boolean(field && this.hwFieldNotice(field.key));
        return HW.isFieldVisible(field, this.cameraHw.draftValues, hasNotice);
      },

      hwFieldOptions(field) {
        return HW.getFieldOptions(field);
      },

      hwFieldSubtitle(field) {
        return HW.fieldSubtitle(field);
      },

      hwFormatFieldValue(field, val) {
        return HW.formatFieldValue(field, val);
      },

      hwFormatStatus(res) {
        return HW.formatFieldStatus(res);
      },

      hwFieldNotice(fieldKey) {
        if (this.cameraHw.staleConflicts && this.cameraHw.staleConflicts[fieldKey]) {
          return this.cameraHw.staleConflicts[fieldKey];
        }
        if (this.cameraHw.fieldStatuses && this.cameraHw.fieldStatuses[fieldKey]) {
          return this.cameraHw.fieldStatuses[fieldKey];
        }
        return null;
      },

      setCameraHwFieldValue(field, rawValue) {
        if (!this.hwFieldEditable(field)) return;
        const coerced = HW.coerceFieldValue(field, rawValue);
        this.cameraHw.draftValues = Object.assign({}, this.cameraHw.draftValues, {
          [field.key]: coerced,
        });
        if (this.cameraHw.fieldStatuses && this.cameraHw.fieldStatuses[field.key]) {
          const nextStatuses = Object.assign({}, this.cameraHw.fieldStatuses);
          delete nextStatuses[field.key];
          this.cameraHw.fieldStatuses = nextStatuses;
        }
        if (this.cameraHw.staleConflicts && this.cameraHw.staleConflicts[field.key]) {
          const nextConflicts = Object.assign({}, this.cameraHw.staleConflicts);
          delete nextConflicts[field.key];
          this.cameraHw.staleConflicts = nextConflicts;
        }
        this.cameraHw.rebootConfirmOpen = false;
      },

      async loadCameraHardware(camera, forceRefresh = false) {
        this.cameraHwError = "";
        if (!camera || camera.driver === "rtsp") {
          this.cameraHw = HW.createEmptyState();
          return;
        }
        this.cameraHwLoading = true;
        try {
          const dto = await API.getHardwareState(camera.id, Boolean(forceRefresh));
          const hydrated = HW.hydrateFromDto(dto);
          this.cameraHw.dto = dto;
          this.cameraHw.baselineValues = hydrated.baselineValues;
          this.cameraHw.draftValues = hydrated.draftValues;
          this.cameraHw.pendingRebootFields = hydrated.pendingRebootFields;
          this.cameraHw.rebootVerifications = hydrated.rebootVerifications;
          this.cameraHw.fieldStatuses = {};
          this.cameraHw.staleConflicts = {};
          this.cameraHw.rebootConfirmOpen = false;
          if (typeof hydrated.baselineValues["mode.led_enabled"] === "boolean") {
            this.lightStates[camera.id] = hydrated.baselineValues["mode.led_enabled"];
          }
          if (forceRefresh) {
            this.cameras = await API.listCameras().catch(() => this.cameras);
            this.pushToast(`Refreshed hardware profile from ${camera.name}`, "info");
          }
        } catch (err) {
          if (err && err.status === 503) {
            this.startHwBusyCooldown(HW.extractRetryAfterSec(err));
          }
          this.cameraHwError = (err && err.detail) || "Unable to load camera hardware state";
        } finally {
          this.cameraHwLoading = false;
        }
      },

      async applyCameraHardwareSettings(confirmReboot = false) {
        const cam = this.activeCameraSheetRecord;
        const dto = this.cameraHw.dto;
        if (!cam || !dto || !this.isAdmin || this.cameraHwBusy) return;
        const diff = this.cameraHwDiff;
        if (!diff.hasChanges) {
          this.pushToast("No hardware changes to apply", "info");
          return;
        }
        if (diff.requiresRebootConfirm && !confirmReboot) {
          this.cameraHw.rebootConfirmOpen = true;
          return;
        }
        this.cameraHwBusy = true;
        this.cameraHw.rebootConfirmOpen = false;
        this.cameraHwError = "";
        try {
          const resp = await API.patchHardwareState(
            cam.id,
            dto.settings_version,
            diff.fields,
            Boolean(confirmReboot)
          );
          const merged = HW.applyPatchOutcome(
            dto,
            this.cameraHw.draftValues,
            this.cameraHw.baselineValues,
            resp
          );
          this.cameraHw.dto = merged.dto;
          this.cameraHw.draftValues = merged.draftValues;
          this.cameraHw.baselineValues = merged.baselineValues;
          this.cameraHw.fieldStatuses = merged.fieldStatuses;
          this.cameraHw.staleConflicts = {};
          this.cameraHw.pendingRebootFields = merged.pendingRebootFields;
          if (typeof merged.baselineValues["mode.led_enabled"] === "boolean") {
            this.lightStates[cam.id] = merged.baselineValues["mode.led_enabled"];
          }
          if (merged.failedCount > 0) {
            this.pushToast(
              `Applied ${merged.appliedCount} setting(s); ${merged.failedCount} need attention`,
              "error"
            );
          } else if (merged.pendingRebootCount > 0) {
            this.pushToast(
              `Accepted ${merged.pendingRebootCount} setting(s) pending camera reboot`,
              "info"
            );
          } else {
            this.pushToast(`Verified ${merged.appliedCount} setting(s) on ${cam.name}`, "info");
          }
        } catch (err) {
          if (err && err.status === 409 && err.code === "stale" && err.payload && err.payload.snapshot) {
            const staleMerged = HW.mergeStaleSnapshot(
              this.cameraHw.baselineValues,
              this.cameraHw.draftValues,
              err.payload.snapshot
            );
            this.cameraHw.dto = staleMerged.dto;
            this.cameraHw.baselineValues = staleMerged.baselineValues;
            this.cameraHw.draftValues = staleMerged.draftValues;
            this.cameraHw.staleConflicts = staleMerged.staleConflicts;
            this.cameraHwError =
              staleMerged.conflictCount > 0
                ? `Settings changed elsewhere (${staleMerged.conflictCount} conflicting field(s) highlighted below). Review and click Save again.`
                : "Refreshed latest camera snapshot and preserved your unsaved edits. Click Save again.";
            return;
          }
          if (err && err.status === 503) {
            const sec = HW.extractRetryAfterSec(err);
            this.startHwBusyCooldown(sec);
            this.cameraHwError = `${err.detail || "Camera busy"} (retry in ${sec}s)`;
            this.pushToast(this.cameraHwError, "error");
            return;
          }
          const msg = (err && err.detail) || "Camera rejected hardware settings write";
          this.cameraHwError = msg;
          this.pushToast(msg, "error");
        } finally {
          this.cameraHwBusy = false;
        }
      },

      async syncActiveCameraTime() {
        const cam = this.activeCameraSheetRecord;
        if (!cam || !this.isAdmin || this.cameraHw.syncTimeBusy) return;
        if (this.needsCameraTimezoneConfirmation) {
          this.pushToast("Confirm camera timezone first", "error");
          return;
        }
        this.cameraHw.syncTimeBusy = true;
        this.cameraHwError = "";
        try {
          const res = await API.syncCameraTime(cam.id);
          this.cameraHw.syncTimeResult = res;
          if (res && res.status === "applied") {
            if (this.cameraHw.dto) {
              this.cameraHw.dto = Object.assign({}, this.cameraHw.dto, {
                clock_drift_sec: 0,
                clock_drift_warn: false,
              });
            }
            this.pushToast(`Synchronized OSD clock on ${cam.name}`, "info");
          } else {
            const label = res && !res.ntp_verified ? "NVR host NTP unverified" : (res && res.detail) || "Time sync did not complete";
            this.pushToast(label, "error");
          }
        } catch (err) {
          if (err && err.status === 503) {
            this.startHwBusyCooldown(HW.extractRetryAfterSec(err));
          }
          this.cameraHwError = (err && err.detail) || "Failed to synchronize camera clock";
        } finally {
          this.cameraHw.syncTimeBusy = false;
        }
      },

      requestCameraDestructiveAction(action) {
        if (action === "format_tf" && !this.isCameraTfCardFormattable) {
          return;
        }
        this.cameraConfirmAction = action;
        this.cameraConfirmInput = "";
        this.cameraHwError = "";
      },

      async executeConfirmedCameraAction() {
        const cam = this.activeCameraSheetRecord;
        const act = this.cameraConfirmAction;
        if (!cam || !act) return;
        this.cameraHwBusy = true;
        this.cameraHwError = "";
        try {
          if (act === "delete") {
            if (this.cameraConfirmInput.trim() !== C.IPCAM.CONFIRM_WORDS.DELETE_CAMERA) {
              this.cameraHwError = `Type ${C.IPCAM.CONFIRM_WORDS.DELETE_CAMERA} to confirm.`;
              return;
            }
            await API.deleteCamera(cam.id);
            this.cameraSheetOpen = false;
            await this.loadFleetData();
            this.pushToast(`Deleted camera ${cam.name}`, "info");
          } else if (act === "format_tf") {
            const token = this.cameraConfirmInput.trim();
            if (token !== C.IPCAM.CONFIRM_WORDS.FORMAT_TF) {
              this.cameraHwError = `Type ${C.IPCAM.CONFIRM_WORDS.FORMAT_TF} to confirm.`;
              return;
            }
            const res = await API.executeHardwareAction(cam.id, "format_tf", { confirm: token });
            if (res && res.status === "applied") {
              this.pushToast(`TF card format command sent to ${cam.name}`, "info");
            } else {
              this.cameraHwError = (res && res.detail) || `TF card format returned ${res && res.status}`;
            }
          } else if (act === "reboot") {
            const res = await API.executeHardwareAction(cam.id, "reboot", {});
            if (res && res.status === "applied") {
              this.pushToast(
                `Reboot command sent to ${cam.name} (~${this.cameraHwRebootPauseSec}s pause)`,
                "info"
              );
              await this.refreshHealth();
            } else {
              this.cameraHwError = (res && res.detail) || `Reboot returned ${res && res.status}`;
            }
          }
          this.cameraConfirmAction = null;
          this.cameraConfirmInput = "";
        } catch (err) {
          if (err && err.status === 503) {
            this.startHwBusyCooldown(HW.extractRetryAfterSec(err));
          }
          this.cameraHwError = (err && err.detail) || "Action failed";
        } finally {
          this.cameraHwBusy = false;
        }
      },

      toggleRawInspectSection(sectionName) {
        const current = Array.isArray(this.cameraHw.rawInspectSelected)
          ? this.cameraHw.rawInspectSelected
          : [];
        if (current.includes(sectionName)) {
          this.cameraHw.rawInspectSelected = current.filter((s) => s !== sectionName);
        } else {
          this.cameraHw.rawInspectSelected = current.concat([sectionName]);
        }
      },

      async runCameraRawInspect() {
        const cam = this.activeCameraSheetRecord;
        if (!cam || !this.isAdmin || this.cameraHw.rawInspectBusy) return;
        const sections = this.cameraHw.rawInspectSelected || [];
        if (sections.length === 0) return;
        this.cameraHw.rawInspectBusy = true;
        this.cameraHw.rawInspectOutput = "";
        try {
          const resp = await API.executeHardwareAction(cam.id, "raw_inspect", { sections });
          this.cameraHw.rawInspectOutput = JSON.stringify(resp, null, 2);
        } catch (err) {
          if (err && err.status === 503) {
            this.startHwBusyCooldown(HW.extractRetryAfterSec(err));
          }
          this.cameraHw.rawInspectOutput = (err && err.detail) || "Raw JSON inspection failed";
        } finally {
          this.cameraHw.rawInspectBusy = false;
        }
      },

      // --- View 5: Two-Pane Frosted Global Settings Popup ---
      _normalizeSettingsSectionId(rawId) {
        const aliases = {
          appearance: "general",
          account: "access",
          storage_alerts: "notifications",
        };
        const mapped = aliases[rawId] || rawId || "general";
        const allowed = this.visibleSettingsSections;
        return allowed.some((s) => s.id === mapped) ? mapped : "general";
      },

      syncSettingsFromHash() {
        const m = /^#settings(?:\/([a-z-]+))?$/.exec(window.location.hash || "");
        if (!m && this.settingsModalOpen && this.settingsAnyDirty) {
          window.history.pushState({ settings: true }, "", `#settings/${this.settingsSection}`);
          this.openSettingsSubDialog("unsaved");
          return;
        }
        if (m) {
          const nextSec = this._normalizeSettingsSectionId(m[1]);
          const wasOpen = this.settingsModalOpen;
          this.settingsSection = nextSec;
          this.settingsModalOpen = true;
          if (this.settingsIsMobile && m[1]) {
            this.settingsMobileDetailOpen = true;
          }
          if (!wasOpen) {
            this.loadSettingsModalData();
          }
        } else {
          this.settingsModalOpen = false;
          this.settingsSubDialog = null;
        }
      },

      async openSettingsModal(sectionId = "general") {
        this._settingsOpener = document.activeElement;
        const target = this._normalizeSettingsSectionId(sectionId);
        this.settingsSection = target;
        this.settingsSearch = "";
        this.settingsMobileDetailOpen = false;
        this.mobileMenuOpen = false;
        if (!this.settingsModalOpen) {
          window.history.pushState({ settings: true }, "", `#settings/${target}`);
        } else {
          window.history.replaceState(window.history.state, "", `#settings/${target}`);
        }
        this.settingsModalOpen = true;
        await this.loadSettingsModalData();
      },

      selectSettingsSection(id) {
        const safe = this._normalizeSettingsSectionId(id);
        this.settingsSection = safe;
        if (this.settingsIsMobile) {
          this.settingsMobileDetailOpen = true;
        }
        window.history.replaceState(window.history.state, "", `#settings/${safe}`);
      },

      handleSettingsTablistKeydown(ev) {
        const nav = ev.currentTarget;
        if (!nav) return;
        const tabs = Array.from(nav.querySelectorAll('[role="tab"]'));
        const idx = tabs.indexOf(document.activeElement);
        if (idx === -1) return;
        let nextIdx = null;
        if (ev.key === "ArrowDown") nextIdx = (idx + 1) % tabs.length;
        else if (ev.key === "ArrowUp") nextIdx = (idx - 1 + tabs.length) % tabs.length;
        else if (ev.key === "Home") nextIdx = 0;
        else if (ev.key === "End") nextIdx = tabs.length - 1;
        if (nextIdx === null) return;
        ev.preventDefault();
        tabs[nextIdx].focus();
        tabs[nextIdx].click();
      },

      requestCloseSettingsModal() {
        if (this.settingsAnyDirty) {
          this.openSettingsSubDialog("unsaved");
          return;
        }
        this.closeSettingsModalNow();
      },

      closeSettingsModalNow() {
        this.settingsModalOpen = false;
        this.settingsSubDialog = null;
        this.settingsPendingTarget = null;
        if (window.history.state && window.history.state.settings) {
          window.history.back();
        } else if (/^#settings/.test(window.location.hash || "")) {
          window.history.replaceState(null, "", window.location.pathname + window.location.search);
        }
        this.$nextTick(() => {
          if (this._settingsOpener && typeof this._settingsOpener.focus === "function") {
            this._settingsOpener.focus();
          }
          this._settingsOpener = null;
        });
      },

      openSettingsSubDialog(kind, target = null) {
        this._subDialogOpener = document.activeElement;
        this.settingsPendingTarget = target;
        this.settingsSubDialog = kind;
        if (kind === "addUser") {
          this.newUserForm = { username: "", password: "", role: "viewer", busy: false, error: "" };
        } else if (kind === "createKey") {
          this.newKeyForm = { name: "", role: "viewer", busy: false, error: "", createdPlaintext: "" };
        }
      },

      closeSettingsSubDialog() {
        if (this.settingsSubDialog === "createKey") {
          this.newKeyForm.createdPlaintext = "";
        }
        this.settingsSubDialog = null;
        this.settingsPendingTarget = null;
        this.$nextTick(() => {
          if (this._subDialogOpener && typeof this._subDialogOpener.focus === "function") {
            this._subDialogOpener.focus();
          }
          this._subDialogOpener = null;
        });
      },

      onSettingsSearchInput() {
        const matches = this.filteredSettingsSections;
        if (matches.length > 0 && !matches.some((s) => s.id === this.settingsSection)) {
          this.settingsSection = matches[0].id;
        }
      },

      maskProviderAccountLabel(rawLabel) {
        return CFG.maskAccountLabel(rawLabel);
      },

      formatRelativeSyncTime(isoUtc) {
        return isoUtc ? HW.formatRelativeSynced(isoUtc, this.nowMs).replace(/^Updated/, "Synced") : "Never synced";
      },

      cameraSettingsRowSubtitle(cam) {
        if (!cam) return "";
        const net = cam.network_scope === "wan_4g" ? "4G" : "LAN";
        const quality = cam.default_stream === 0 ? "HD quality" : "Standard quality";
        if (!cam.enabled) return `Disabled · ${net}`;
        if (this.isCameraPaused(cam)) return `Paused · ${net}`;
        const eff = this.effectiveStateFor(cam.id);
        const conn = eff && eff.connection ? eff.connection : "live";
        const online = conn === "offline" || conn === "reconnecting" ? "Offline" : "Online";
        return `${online} · ${net} · ${quality}`;
      },

      openCameraSettingsFromSettings(cam) {
        if (!cam) return;
        if (this.settingsAnyDirty) {
          this.openSettingsSubDialog("unsaved");
          return;
        }
        this.closeSettingsModalNow();
        this.$nextTick(() => this.openCameraSheet(cam, "nvr"));
      },

      openAddCameraFromSettings() {
        if (this.settingsAnyDirty) {
          this.openSettingsSubDialog("unsaved");
          return;
        }
        this.closeSettingsModalNow();
        this.$nextTick(() => this.openAddCamera("truecloud"));
      },

      async loadSettingsModalData() {
        const tasks = [
          API.getSettings().then((s) => this.applyGlobalSettingsSnapshot(s)).catch(() => {}),
          API.listApiKeys().then((k) => { this.apiKeysList = k; }).catch(() => {}),
          this.refreshHealth(),
        ];
        if (this.isAdmin) {
          tasks.push(
            API.listUsers().then((u) => { this.usersList = u; }).catch(() => {}),
            API.listProviderAccounts().then((a) => { this.providerAccounts = a; }).catch(() => {})
          );
        }
        await Promise.all(tasks);
      },

      async saveGlobalSettings(partialOverrides = null, silent = false) {
        if (!this.isAdmin) return false;
        this.settingsBusy = true;
        try {
          const body = partialOverrides || {
            timezone: this.displayTimezone,
            segment_sec: Number(this.settingsRecDraft.segment_sec),
            retention_days: Number(this.settingsRecDraft.retention_days),
            max_storage_gb: Number(this.settingsRecDraft.max_storage_gb),
            min_free_disk_gb: Number(this.settingsRecDraft.min_free_disk_gb),
            lock_quota_policy: this.settingsRecDraft.lock_quota_policy,
            enable_raw_rpc: Boolean(this.settingsForm.enable_raw_rpc),
          };
          const updated = await API.updateSettings(body);
          this.applyGlobalSettingsSnapshot(updated);
          if (!silent) {
            this.pushToast("Settings saved", "info");
          }
          return true;
        } catch (err) {
          this.pushToast(err.detail || "Failed to save settings", "error");
          return false;
        } finally {
          this.settingsBusy = false;
        }
      },

      async saveSettingsSection(sectionId) {
        if (sectionId === "recording") {
          if (this.settingsRecValidationError) return false;
          return this.saveGlobalSettings({
            segment_sec: Number(this.settingsRecDraft.segment_sec),
            retention_days: Number(this.settingsRecDraft.retention_days),
            max_storage_gb: Number(this.settingsRecDraft.max_storage_gb),
            min_free_disk_gb: Number(this.settingsRecDraft.min_free_disk_gb),
            lock_quota_policy: this.settingsRecDraft.lock_quota_policy,
          });
        }
        if (sectionId === "notifications") {
          if (this.settingsNotifValidationError) return false;
          const payload = { webhook_kind: this.settingsNotifDraft.webhook_kind };
          const urlClean = String(this.settingsNotifDraft.webhook_url || "").trim();
          if (urlClean) {
            payload.webhook_url = urlClean;
          }
          return this.saveGlobalSettings(payload);
        }
        return true;
      },

      discardSettingsSection(sectionId) {
        if (sectionId === "recording") {
          this.settingsRecDraft = Object.assign({}, this.settingsRecSaved);
        } else if (sectionId === "notifications") {
          this.settingsNotifDraft = Object.assign({}, this.settingsNotifSaved);
        }
        this.pushToast("Changes discarded", "info");
      },

      async saveAllSettingsAndClose() {
        if (this.settingsAnySectionError) return;
        let ok = true;
        if (this.settingsDirty.recording) ok = (await this.saveSettingsSection("recording")) && ok;
        if (ok && this.settingsDirty.notifications) {
          ok = (await this.saveSettingsSection("notifications")) && ok;
        }
        if (ok) {
          this.closeSettingsSubDialog();
          this.closeSettingsModalNow();
        }
      },

      discardAllSettingsAndClose() {
        this.settingsRecDraft = Object.assign({}, this.settingsRecSaved);
        this.settingsNotifDraft = Object.assign({}, this.settingsNotifSaved);
        this.closeSettingsSubDialog();
        this.closeSettingsModalNow();
      },

      toggleRawRpcSetting() {
        if (!this.isAdmin) return;
        if (this.settingsForm.enable_raw_rpc) {
          this.settingsForm.enable_raw_rpc = false;
          this.saveGlobalSettings({ enable_raw_rpc: false });
          return;
        }
        this.openSettingsSubDialog("confirmRpc");
      },

      async confirmEnableRawRpc() {
        this.settingsForm.enable_raw_rpc = true;
        this.closeSettingsSubDialog();
        await this.saveGlobalSettings({ enable_raw_rpc: true });
      },

      async copyPlaintextSecret(text) {
        let copied = false;
        try {
          if (navigator.clipboard && window.isSecureContext) {
            await navigator.clipboard.writeText(text);
            copied = true;
          }
        } catch (_err) {
          copied = false;
        }
        if (!copied) {
          try {
            const ta = document.createElement("textarea");
            ta.value = text;
            ta.style.position = "fixed";
            ta.style.opacity = "0";
            document.body.appendChild(ta);
            ta.select();
            copied = document.execCommand("copy");
            document.body.removeChild(ta);
          } catch (_err) {
            copied = false;
          }
        }
        this.pushToast(copied ? "Copied to clipboard" : "Select text and copy manually", "info");
      },

      async clearWebhookConfig() {
        await this.saveGlobalSettings({ clear_webhook: true });
      },

      async sendTestWebhook() {
        this.webhookTestBusy = true;
        try {
          const res = await API.testWebhook();
          const ok = Boolean(res && res.delivered);
          this.webhookLastTestLabel = ok ? "Last test: OK, just now" : "Last test: failed";
          this.pushToast(
            ok ? "Test webhook delivered" : "Webhook returned non-2xx status",
            ok ? "info" : "error"
          );
        } catch (err) {
          this.webhookLastTestLabel = "Last test: failed";
          this.pushToast(err.detail || "Test webhook failed", "error");
        } finally {
          this.webhookTestBusy = false;
        }
      },

      async runStorageReconcile() {
        this.reconcileBusy = true;
        try {
          await API.triggerReconcile();
          await this.refreshHealth();
          this.pushToast("Storage reconciliation completed", "info");
        } catch (err) {
          this.pushToast(err.detail || "Reconciliation failed", "error");
        } finally {
          this.reconcileBusy = false;
        }
      },

      async submitCreateUser() {
        this.newUserForm.error = "";
        this.newUserForm.busy = true;
        try {
          await API.createUser(
            this.newUserForm.username.trim(),
            this.newUserForm.password,
            this.newUserForm.role
          );
          this.newUserForm.username = "";
          this.newUserForm.password = "";
          this.usersList = await API.listUsers();
          if (this.settingsSubDialog === "addUser") {
            this.closeSettingsSubDialog();
          }
          this.pushToast("User account created", "info");
        } catch (err) {
          this.newUserForm.error = err.detail || "Failed to create user";
        } finally {
          this.newUserForm.busy = false;
        }
      },

      async confirmRemoveUser() {
        const user = this.settingsPendingTarget;
        if (!user) return;
        await this.removeUser(user);
        this.closeSettingsSubDialog();
      },

      async removeUser(user) {
        try {
          await API.deleteUser(user.id);
          this.usersList = this.usersList.filter((u) => u.id !== user.id);
          this.pushToast(`Removed user ${user.username}`, "info");
        } catch (err) {
          this.pushToast(err.detail || "Failed to delete user", "error");
        }
      },

      async submitCreateApiKey() {
        this.newKeyForm.error = "";
        this.newKeyForm.busy = true;
        try {
          const created = await API.createApiKey(this.newKeyForm.name.trim(), this.newKeyForm.role);
          this.newKeyForm.name = "";
          this.newKeyForm.createdPlaintext = created.plaintext_key || "";
          this.apiKeysList = await API.listApiKeys();
          this.pushToast("API key created (copy it now — shown once)", "info");
        } catch (err) {
          this.newKeyForm.error = err.detail || "Failed to create API key";
        } finally {
          this.newKeyForm.busy = false;
        }
      },

      async revokeKey(keyItem) {
        try {
          await API.revokeApiKey(keyItem.id);
          this.apiKeysList = this.apiKeysList.filter((k) => k.id !== keyItem.id);
          this.pushToast(`Revoked API key ${keyItem.name}`, "info");
        } catch (err) {
          this.pushToast(err.detail || "Failed to revoke API key", "error");
        }
      },

      async resyncProvider(account) {
        try {
          await API.resyncProviderAccount(account.id, null);
          await this.loadFleetData();
          this.providerAccounts = await API.listProviderAccounts();
          this.pushToast(`Re-synced ${account.display_name}`, "info");
        } catch (err) {
          this.pushToast(err.detail || "Provider re-sync failed", "error");
        }
      },

      async confirmUnlinkProvider() {
        const account = this.settingsPendingTarget;
        if (!account) return;
        await this.deleteProvider(account);
        this.closeSettingsSubDialog();
      },

      async deleteProvider(account) {
        try {
          await API.deleteProviderAccount(account.id);
          this.providerAccounts = this.providerAccounts.filter((a) => a.id !== account.id);
          this.pushToast(`Removed provider account ${account.display_name}`, "info");
        } catch (err) {
          this.pushToast(err.detail || "Failed to remove provider account", "error");
        }
      },

      exportConfigJson() {
        const json = CFG.buildExportableConfigJson(this.globalSettings, this.cameras, this.layout);
        const blob = new Blob([json], { type: "application/json" });
        const url = URL.createObjectURL(blob);
        const link = document.createElement("a");
        link.href = url;
        link.download = `nvr-forge-config-${REC.todayInTimezone(this.displayTimezone)}.json`;
        document.body.appendChild(link);
        link.click();
        document.body.removeChild(link);
        URL.revokeObjectURL(url);
        this.pushToast("Exported sanitized configuration JSON", "info");
      },

      // --- Add Camera Sheet ---
      openAddCamera(tab = "truecloud") {
        this.addCameraTab = tab;
        this.addForm.error = "";
        this.addCameraModalOpen = true;
        this.mobileMenuOpen = false;
      },

      async submitAddCamera() {
        this.addForm.error = "";
        this.addForm.busy = true;
        try {
          if (this.addCameraTab === "truecloud") {
            await API.importProvider({
              provider_id: "truecloud",
              inputs: {
                account: this.addForm.tcAccount.trim(),
                password: this.addForm.tcPassword,
              },
              save_credentials: this.addForm.tcSaveCreds,
            });
            this.addForm.tcPassword = "";
          } else if (this.addCameraTab === "local_rtsp") {
            await API.createCamera({
              name: this.addForm.rtspName.trim(),
              driver: "rtsp",
              main_rtsp_url: this.addForm.rtspMainUrl.trim(),
              sub_rtsp_url: this.addForm.rtspSubUrl.trim() || null,
            });
            this.addForm.rtspName = "";
            this.addForm.rtspMainUrl = "";
            this.addForm.rtspSubUrl = "";
          } else {
            await API.createCamera({
              name: this.addForm.manualName.trim(),
              device_id: this.addForm.manualDeviceId.trim(),
              username: this.addForm.manualUser.trim() || "admin",
              password: this.addForm.manualPassword,
              driver: "kp2p_cloud",
            });
            this.addForm.manualName = "";
            this.addForm.manualDeviceId = "";
            this.addForm.manualPassword = "";
          }
          this.addCameraModalOpen = false;
          await this.loadFleetData();
          await this.refreshHealth();
          this.pushToast("Camera added to fleet", "info");
        } catch (err) {
          this.addForm.error = err.detail || "Failed to add camera";
        } finally {
          this.addForm.busy = false;
        }
      },

      // --- Keyboard Shortcuts & Toasts ---
      handleGlobalKeydown(ev) {
        const tag = ev.target && ev.target.tagName ? ev.target.tagName.toLowerCase() : "";
        const isTyping = tag === "input" || tag === "textarea" || tag === "select";

        if (ev.key === "Escape") {
          const tzPop = document.getElementById("tz-popover");
          if (tzPop && typeof tzPop.matches === "function" && tzPop.matches(":popover-open")) {
            this.closeTzPopover();
          } else if (this.settingsSubDialog !== null) {
            this.closeSettingsSubDialog();
          } else if (this.recDeleteModal.open) {
            this.closeRangeDeleteConfirm();
          } else if (this.recQuickModal.open) {
            this.closeRecQuickPreview();
          } else if (this.recCalendarOpen) {
            this.recCalendarOpen = false;
          } else if (this.recCamMenuOpen) {
            this.recCamMenuOpen = false;
          } else if (this.recLanesMenuOpen) {
            this.recLanesMenuOpen = false;
          } else if (this.recJumpOpen) {
            this.recJumpOpen = false;
          } else if (this.recLegendOpen) {
            this.recLegendOpen = false;
          } else if (this.timePicker.open) {
            this.closeTimePicker();
          } else if (this.cameraDiscardAlertOpen) {
            this.cancelDiscardCameraSheet();
          } else if (this.copyRecModal.open) {
            this.copyRecModal.open = false;
          } else if (this.cameraSheetOpen) {
            this.requestCloseCameraSheet();
          } else if (this.tilePauseConfirmCamId) {
            this.tilePauseConfirmCamId = null;
          } else if (this.tileMoreCamId) {
            this.tileMoreCamId = null;
          } else if (this.tileInfoCamId) {
            this.tileInfoCamId = null;
          } else if (this.zoomMenuCamId) {
            this.zoomMenuCamId = null;
          } else if (this.widgetsMenuOpen) {
            this.widgetsMenuOpen = false;
          } else if (this.maximizedCameraId) {
            this.maximizedCameraId = null;
          } else if (this.addCameraModalOpen) {
            this.addCameraModalOpen = false;
          } else if (this.settingsModalOpen) {
            this.requestCloseSettingsModal();
          } else if (this.mobileMenuOpen) {
            this.mobileMenuOpen = false;
          } else if (this.route === C.ROUTES.RECORDINGS && this.recRange.active) {
            this.clearRecRangeSelection();
          } else if (this.route === C.ROUTES.TELEMETRY && this.telTbMenuOpen) {
            this.telTbMenuOpen = false;
          } else if (this.route === C.ROUTES.TELEMETRY && this.telPin) {
            this.telPin = false;
            this.telCur = this.telHi;
            this.syncTelemetryCursorDom();
          }
          return;
        }

        const hasOpenModal =
          this.settingsModalOpen ||
          this.settingsSubDialog !== null ||
          this.cameraSheetOpen ||
          this.addCameraModalOpen ||
          this.copyRecModal.open ||
          this.recDeleteModal.open ||
          this.recQuickModal.open;

        if (
          this.route === C.ROUTES.RECORDINGS &&
          this.recViewMode === "player" &&
          !isTyping &&
          !hasOpenModal &&
          !ev.ctrlKey &&
          !ev.metaKey &&
          !ev.altKey
        ) {
          if (ev.code === "Space" || ev.key === "k" || ev.key === "K") {
            ev.preventDefault();
            this.toggleRecPlay();
          } else if (ev.key === "ArrowLeft") {
            ev.preventDefault();
            const step = ev.shiftKey
              ? C.RECORDINGS_PLAYER.SEEK_COARSE_STEP_SEC
              : C.RECORDINGS_PLAYER.SEEK_STEP_SEC;
            this.recStepSeconds(-step);
          } else if (ev.key === "ArrowRight") {
            ev.preventDefault();
            const step = ev.shiftKey
              ? C.RECORDINGS_PLAYER.SEEK_COARSE_STEP_SEC
              : C.RECORDINGS_PLAYER.SEEK_STEP_SEC;
            this.recStepSeconds(step);
          } else if (ev.key === ",") {
            ev.preventDefault();
            if (this._recPlayer) this._recPlayer.stepFrame(-1);
          } else if (ev.key === ".") {
            ev.preventDefault();
            if (this._recPlayer) this._recPlayer.stepFrame(1);
          } else if (ev.key === "[") {
            ev.preventDefault();
            const anchor = this.recEffectivePlayheadMs;
            const end = this.recRange.active
              ? Math.max(anchor + 1000, this.recRange.endMs)
              : Math.min(this.recDaySpanMs.dayEndMs, anchor + C.TIMELINE.DEFAULT_RANGE_HALF_SPAN_SEC * 1000);
            this.recRange = { active: true, startMs: anchor, endMs: end };
            this.redrawRecTimeline();
          } else if (ev.key === "]") {
            ev.preventDefault();
            const anchor = this.recEffectivePlayheadMs;
            const start = this.recRange.active
              ? Math.min(anchor - 1000, this.recRange.startMs)
              : Math.max(this.recDaySpanMs.dayStartMs, anchor - C.TIMELINE.DEFAULT_RANGE_HALF_SPAN_SEC * 1000);
            this.recRange = { active: true, startMs: start, endMs: anchor };
            this.redrawRecTimeline();
          } else if (ev.key === "+" || ev.key === "=") {
            ev.preventDefault();
            this.stepRecZoom(1);
          } else if (ev.key === "-") {
            ev.preventDefault();
            this.stepRecZoom(-1);
          } else if (ev.key === "s" || ev.key === "S") {
            ev.preventDefault();
            this.captureRecSnapshot();
          } else if (ev.key === "m" || ev.key === "M") {
            ev.preventDefault();
            this.toggleRecMute();
          } else if (ev.key === "e" || ev.key === "E") {
            ev.preventDefault();
            this.exportRecRangeMp4();
          }
        }
      },

      pushToast(message, level = "info", action = null) {
        const id = `${Date.now()}_${Math.random().toString(16).slice(2, 6)}`;
        this.toasts.push({ id, message, level, action });
        setTimeout(() => {
          this.dismissToast(id);
        }, C.TIMINGS_MS.TOAST_TTL);
      },

      dismissToast(id) {
        this.toasts = this.toasts.filter((t) => t.id !== id);
      },

      triggerToastAction(toast) {
        if (toast.action && typeof toast.action.handler === "function") {
          toast.action.handler();
        }
        this.dismissToast(toast.id);
      },
    };
  }

  root.nvrApp = nvrApp;
  root.NVR_FORMAT = Object.freeze({ formatBytes, formatCountdown });
})(typeof window !== "undefined" ? window : globalThis);
