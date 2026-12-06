/**
 * Root Alpine.js shell controller coordinating auth, SSE telemetry, and Live Widgets.
 *
 * Architectural Layer: UI Application Coordinator.
 * Invariant: Zero magic numbers (reads NVR_CONSTANTS), zero runtime CDN assumptions,
 * and strict cleanup of WebRTC PeerConnections & SSE streams on disconnect/hide.
 */
(function attachAppController(root) {
  "use strict";

  const C = root.NVR_CONSTANTS;
  const THEME = root.NVR_THEME;
  const API = root.NVR_API;
  const LAYOUT = root.NVR_LAYOUT;
  const PLAYER = root.NVR_PLAYER;
  const AUTH = root.NVR_AUTH;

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
   * Create the Alpine.js root component state for NVR-Forge.
   * @returns {Record<string, any>}
   */
  function nvrApp() {
    const initialTheme = THEME.loadThemePreferences();
    const playerPool = new PLAYER.LivePlayerPool();

    return {
      C,
      accents: C.ACCENTS,
      ready: false,
      route: routeFromPathname(),
      theme: initialTheme,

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
      },

      cameras: [],
      layout: { order: [], widgets: {} },
      providerCatalog: [],

      // Live widget interactive states
      maximizedCameraId: null,
      unmutedCameraId: null,
      hevcSupported: PLAYER.supportsWebRtcHevc(),
      preferH264Compat: false,
      streamStates: {},
      hudVisible: {},
      hudTimers: {},
      hdRevertDeadlines: {},
      nowMs: Date.now(),

      // Drag-to-resize state (desktop corner grip)
      resizing: null,

      // Popovers, sheets & overlays
      widgetsMenuOpen: false,
      mobileMenuOpen: false,
      settingsModalOpen: false,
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

      // SSE connection health & toast stack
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
        try {
          this.preferH264Compat =
            root.localStorage.getItem(C.STORAGE_KEYS.COMPAT_H264_PREF) === "true";
        } catch (_err) {
          this.preferH264Compat = false;
        }

        API.setUnauthorizedHandler(() => {
          this.authStatus.authenticated = false;
          this.stopRealtime();
        });

        window.addEventListener("keydown", (ev) => this.handleGlobalKeydown(ev));
        window.addEventListener("popstate", () => {
          this.route = routeFromPathname();
        });

        this._tickTimer = setInterval(() => {
          this.nowMs = Date.now();
        }, C.TIMINGS_MS.COUNTDOWN_TICK);

        try {
          await this.bootstrapSession();
        } finally {
          this.ready = true;
        }
      },

      get isAdmin() {
        return this.authStatus.role === "admin";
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
        const workers = this.health.workers || {};
        return Object.values(workers).filter((w) => w && w.state === "streaming").length;
      },

      get storageFreeLabel() {
        return this.health.storage_free_bytes != null
          ? `${formatBytes(this.health.storage_free_bytes)} free`
          : this.health.storage_reason;
      },

      /** Check initial auth/onboarding status and load fleet when signed in. */
      async bootstrapSession() {
        try {
          const [authSt, healthSt] = await Promise.all([API.getAuthStatus(), API.getHealth()]);
          this.authStatus = authSt;
          this.health = healthSt;
          if (authSt.authenticated) {
            await this.loadFleetData();
            this.startRealtime();
          }
        } catch (err) {
          this.pushToast(err.detail || "Unable to reach NVR-Forge backend", "error");
        }
      },

      /** Load cameras, provider catalog, and reconcile persisted widget layout. */
      async loadFleetData() {
        const [cams, catalog] = await Promise.all([
          API.listCameras(),
          API.listProviderCatalog().catch(() => []),
        ]);
        this.cameras = cams;
        this.providerCatalog = catalog;
        this.layout = LAYOUT.reconcileLayout(LAYOUT.loadRawLayout(), cams);
        LAYOUT.saveLayout(this.layout);
        this.$nextTick(() => this.syncVisibleStreams());
      },

      /** Start health polling and authenticated SSE listener. */
      startRealtime() {
        this.stopRealtime();
        this._pollTimer = setInterval(() => this.refreshHealth(), C.TIMINGS_MS.HEALTH_POLL);
        this.connectSse();
      },

      /** Stop health polling, SSE stream, and active WebRTC PeerConnections. */
      stopRealtime() {
        if (this._pollTimer) {
          clearInterval(this._pollTimer);
          this._pollTimer = null;
        }
        if (this.sseSource) {
          this.sseSource.close();
          this.sseSource = null;
        }
        playerPool.disconnectAll();
      },

      /** Refresh /api/health snapshot and auto-connect newly streaming cameras. */
      async refreshHealth() {
        try {
          this.health = await API.getHealth();
          if (this.route === C.ROUTES.LIVE) {
            for (const cam of this.visibleCameras) {
              const w = this.workerFor(cam.id);
              const st = this.streamStates[cam.id];
              if (
                w &&
                w.state === "streaming" &&
                !this.isCameraPaused(cam) &&
                st !== "playing" &&
                st !== "connecting"
              ) {
                this.connectCameraStream(cam.id);
              }
            }
          }
        } catch (_err) {
          // Transient poll failure surfaced via SSE state.
        }
      },

      /** Open bounded EventSource to /api/events/stream with backoff reconnect. */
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
        };
        es.addEventListener("camera_state", () => this.refreshHealth());
        es.addEventListener("storage_alert", () => this.refreshHealth());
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

      /** Navigate cleanly between top-level SPA routes without full reload. */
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
        if (nextRoute === C.ROUTES.LIVE) {
          this.$nextTick(() => this.syncVisibleStreams());
        } else {
          playerPool.disconnectAll();
        }
      },

      /** Submit first-run admin setup or returning-user login form. */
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

      /** Sign out, tear down active streams, and return to login screen. */
      async signOut() {
        this.mobileMenuOpen = false;
        await API.logout().catch(() => {});
        this.stopRealtime();
        this.cameras = [];
        this.authStatus.authenticated = false;
        this.authStatus.username = null;
        this.authStatus.role = null;
      },

      // --- Theme & Accessibility Controls ---
      setThemeMode(mode) {
        this.theme = THEME.saveThemePreferences(mode, this.theme.accent, this.theme.fontScale);
      },
      setAccent(accentId) {
        this.theme = THEME.saveThemePreferences(this.theme.mode, accentId, this.theme.fontScale);
      },
      setFontScale(pct) {
        this.theme = THEME.saveThemePreferences(this.theme.mode, this.theme.accent, pct);
      },
      resetFontScale() {
        this.setFontScale(C.FONT_SCALE.DEFAULT_PCT);
      },

      // --- Live Widget Window System ---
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
        if (!this.layout.widgets[cameraId]) {
          return;
        }
        this.layout.widgets[cameraId].span = span;
        LAYOUT.saveLayout(this.layout);
      },
      cycleWidgetSpan(cameraId) {
        const current = this.widgetState(cameraId).span;
        this.setWidgetSpan(cameraId, LAYOUT.cycleWidgetSpan(current));
      },
      startResizeDrag(cameraId, event) {
        event.preventDefault();
        const startSpan = this.widgetState(cameraId).span;
        this.resizing = {
          cameraId,
          startX: event.clientX,
          startSpan,
          previewSpan: startSpan,
        };
        const onMove = (moveEv) => {
          if (!this.resizing) {
            return;
          }
          const deltaX = moveEv.clientX - this.resizing.startX;
          this.resizing.previewSpan = LAYOUT.snapSpanFromDelta(this.resizing.startSpan, deltaX);
        };
        const onUp = () => {
          window.removeEventListener("pointermove", onMove);
          window.removeEventListener("pointerup", onUp);
          if (this.resizing) {
            this.setWidgetSpan(this.resizing.cameraId, this.resizing.previewSpan);
            this.resizing = null;
          }
        };
        window.addEventListener("pointermove", onMove);
        window.addEventListener("pointerup", onUp);
      },
      toggleMaximize(cameraId) {
        this.maximizedCameraId = this.maximizedCameraId === cameraId ? null : cameraId;
      },
      hideWidget(camera) {
        if (this.maximizedCameraId === camera.id) {
          this.maximizedCameraId = null;
        }
        this.layout.widgets[camera.id].visible = false;
        LAYOUT.saveLayout(this.layout);
        playerPool.disconnect(camera.id);
        this.pushToast(
          `${camera.name} hidden from Live view (recording continues)`,
          "info",
          {
            label: "Undo",
            handler: () => this.showWidget(camera.id),
          }
        );
      },
      showWidget(cameraId) {
        if (!this.layout.widgets[cameraId]) {
          return;
        }
        this.layout.widgets[cameraId].visible = true;
        LAYOUT.saveLayout(this.layout);
        this.$nextTick(() => this.connectCameraStream(cameraId));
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
        this.$nextTick(() => this.syncVisibleStreams());
      },
      reorderWidget(cameraId, delta) {
        this.layout.order = LAYOUT.moveWidget(this.layout.order, cameraId, delta);
        LAYOUT.saveLayout(this.layout);
      },
      resetWidgetLayout() {
        this.maximizedCameraId = null;
        this.layout = LAYOUT.resetLayout(this.cameras);
        LAYOUT.saveLayout(this.layout);
        this.$nextTick(() => this.syncVisibleStreams());
        this.pushToast("Live widget layout reset", "info");
      },

      // --- Per-Camera Telemetry, Pause & WebRTC Controls ---
      workerFor(cameraId) {
        return (this.health.workers && this.health.workers[cameraId]) || null;
      },
      isCameraPaused(camera) {
        if (!camera.paused_until_utc) {
          return false;
        }
        return Date.parse(camera.paused_until_utc) > this.nowMs;
      },
      pauseRemainingLabel(camera) {
        if (!camera.paused_until_utc) {
          return "00:00";
        }
        const remSec = (Date.parse(camera.paused_until_utc) - this.nowMs) / 1000;
        return formatCountdown(remSec);
      },
      hdRevertLabel(camera) {
        if (camera.network_scope !== "wan_4g") {
          return "";
        }
        const deadline = this.hdRevertDeadlines[camera.id];
        if (!deadline || deadline <= this.nowMs) {
          return "";
        }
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
        if (w && w.state === "streaming") {
          return true;
        }
        return this.streamStates[camera.id] === "playing";
      },

      cameraOfflineLabel(camera) {
        if (!this.health.storage_healthy) {
          return `Storage Offline (${this.health.storage_reason})`;
        }
        const w = this.workerFor(camera.id);
        if (w && w.last_error) {
          return w.last_error;
        }
        if (w && w.state === "starting") {
          return "Connecting to camera...";
        }
        return "Stream Offline";
      },

      /** Sync WebRTC PeerConnections for all currently visible camera tiles. */
      syncVisibleStreams() {
        if (this.route !== C.ROUTES.LIVE) {
          return;
        }
        for (const cam of this.visibleCameras) {
          if (!this.isCameraPaused(cam)) {
            this.connectCameraStream(cam.id);
          }
        }
      },

      /** Attach WebRTC WHEP stream to one camera tile's <video> element. */
      connectCameraStream(cameraId) {
        const videoEl = document.getElementById(`nvr-video-${cameraId}`);
        if (!videoEl) {
          return;
        }
        const useCompat = this.preferH264Compat || !this.hevcSupported;
        playerPool.connect(cameraId, videoEl, useCompat, (state) => {
          this.streamStates[cameraId] = state;
        });
      },

      enableH264Compat() {
        this.preferH264Compat = true;
        try {
          root.localStorage.setItem(C.STORAGE_KEYS.COMPAT_H264_PREF, "true");
        } catch (_err) {
          // Ignore storage error.
        }
        this.syncVisibleStreams();
        this.pushToast("Switched live player to H.264 Compat mode", "info");
      },

      toggleMute(cameraId) {
        this.unmutedCameraId = playerPool.toggleMute(cameraId);
      },

      revealHud(cameraId) {
        this.hudVisible[cameraId] = true;
        if (this.hudTimers[cameraId]) {
          clearTimeout(this.hudTimers[cameraId]);
        }
        this.hudTimers[cameraId] = setTimeout(() => {
          this.hudVisible[cameraId] = false;
        }, C.TIMINGS_MS.HUD_AUTO_HIDE);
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
          if (until) {
            camera.paused_until_utc = until;
          }
          await playerPool.disconnect(camera.id);
          this.pushToast(`${camera.name} paused for mobile app (15m)`, "info");
        } catch (err) {
          this.pushToast(err.detail || "Failed to pause camera", "error");
        }
      },

      async resumeCamera(camera) {
        try {
          await API.resumeCamera(camera.id);
          camera.paused_until_utc = null;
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
        const link = document.createElement("a");
        link.href = `/api/cameras/${encodeURIComponent(camera.id)}/snapshot`;
        link.download = `${camera.id}_${ts}.jpg`;
        document.body.appendChild(link);
        link.click();
        document.body.removeChild(link);
        this.pushToast(`Snapshot requested for ${camera.name}`, "info");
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

      // --- Keyboard & Toasts ---
      handleGlobalKeydown(ev) {
        if (ev.key !== "Escape") {
          return;
        }
        if (this.maximizedCameraId) {
          this.maximizedCameraId = null;
        } else if (this.addCameraModalOpen) {
          this.addCameraModalOpen = false;
        } else if (this.settingsModalOpen) {
          this.settingsModalOpen = false;
        } else if (this.widgetsMenuOpen) {
          this.widgetsMenuOpen = false;
        } else if (this.mobileMenuOpen) {
          this.mobileMenuOpen = false;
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
