/**
 * Pure Live Dashboard attention engine, viewport auto-fit grid, fault copy, and header formatters.
 *
 * Architectural Layer: Pure UI Presentation Controller (Zero DOM / Zero Network Side Effects).
 * Invariant: Consumes authoritative server ``effective_state`` and real storage telemetry;
 * never invents fallback timestamps or hides recording/storage faults.
 */
(function attachLiveController(root) {
  "use strict";

  const C = root.NVR_CONSTANTS;
  const TONE_RANK = Object.freeze({ error: 2, warn: 1 });
  const DAY_MS = 86400000;

  /**
   * Compute optimal viewport-filling 16:9 auto-fit grid for ``n`` visible tiles.
   * Ties prefer fewer columns; enforces ``minTileW`` floor so dense walls scroll cleanly.
   * @param {number} n
   * @param {number} width
   * @param {number} height
   * @param {number} [gap]
   * @param {number} [aspect]
   * @param {number} [minTileW]
   * @returns {{cols: number, rows: number, w: number, h: number}}
   */
  function bestGrid(
    n,
    width,
    height,
    gap = C.LIVE_GRID.GAP_PX,
    aspect = C.LIVE_GRID.ASPECT_RATIO,
    minTileW = C.LIVE_GRID.MIN_TILE_W
  ) {
    const safeMinW = Math.max(200, Number(minTileW) || C.LIVE_GRID.MIN_TILE_W);
    const fallback = { cols: 1, rows: Math.max(1, Number(n) || 1), w: safeMinW, h: Math.floor(safeMinW / aspect) };
    if (!(n >= 1) || !(width > 0) || !(height > 0)) {
      return fallback;
    }
    let best = null;
    for (let cols = 1; cols <= n; cols += 1) {
      const rows = Math.ceil(n / cols);
      const cellW = (width - gap * (cols - 1)) / cols;
      const cellH = (height - gap * (rows - 1)) / rows;
      const rawW = Math.min(cellW, cellH * aspect);
      if (rawW > 0 && (!best || rawW > best.rawW)) {
        const clampedW = Math.min(cellW, Math.max(safeMinW, Math.floor(rawW)));
        best = {
          rawW,
          cols,
          rows,
          w: Math.max(1, Math.floor(clampedW)),
          h: Math.max(1, Math.floor(clampedW / aspect)),
        };
      }
    }
    if (!best) {
      return fallback;
    }
    return { cols: best.cols, rows: best.rows, w: best.w, h: best.h };
  }

  /**
   * Derive truthful observed-write recording state from camera, server effective_state,
   * USB storage health, and first-class pause state.
   * Guarantees storage faults NEVER leave a camera showing red ``REC``.
   * @param {object} cam
   * @param {object|null} eff
   * @param {boolean} storageHealthy
   * @param {boolean} isPaused
   * @returns {string}
   */
  function effectiveRecordingState(cam, eff, storageHealthy, isPaused) {
    if (!cam || cam.enabled === false || isPaused) {
      return "stopped";
    }
    const base = eff && eff.recording ? String(eff.recording) : "";
    const intendsRecording = base === "recording" || base === "starting" || base === "fault";
    if (intendsRecording && storageHealthy === false) {
      return "fault";
    }
    if (base) {
      return base;
    }
    if (cam.recording_mode === "live_only") return "live_only";
    if (cam.recording_mode === "scheduled") return "scheduled_idle";
    return storageHealthy === false ? "fault" : "starting";
  }

  /**
   * Map a normalized connection state to truthful tone, title, and actionable hint.
   * @param {string} connection
   * @returns {{tone: "warn"|"error", title: string, hint: string}}
   */
  function resolveFaultCopy(connection) {
    const map = C.LIVE_FAULT_COPY;
    if (connection && Object.prototype.hasOwnProperty.call(map, connection)) {
      return map[connection];
    }
    return map.fallback;
  }

  /**
   * Format an observed UTC timestamp in ``displayTz``. Never fabricates a fallback time.
   * @param {number|null|undefined} utcMs
   * @param {string} displayTz
   * @param {number} [nowMs]
   * @returns {string|null}
   */
  function formatSinceTime(utcMs, displayTz, nowMs = Date.now()) {
    if (utcMs === null || utcMs === undefined || !Number.isFinite(Number(utcMs))) {
      return null;
    }
    const ts = Number(utcMs);
    const opts = {
      timeZone: displayTz || "UTC",
      hour: "numeric",
      minute: "2-digit",
    };
    if (nowMs - ts > DAY_MS) {
      opts.month = "short";
      opts.day = "numeric";
    }
    try {
      return new Intl.DateTimeFormat(undefined, opts).format(new Date(ts));
    } catch (_err) {
      try {
        return new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" }).format(
          new Date(ts)
        );
      } catch (_err2) {
        return null;
      }
    }
  }

  /**
   * Compute global attention items driving the banner, rail badge, and header summary.
   * Returns empty array before telemetry loads; deduplicates storage-caused camera faults;
   * excludes disabled and paused cameras; sorts by severity then oldest fault first.
   * @param {object} params
   * @returns {Array<{id: string, camId: string|null, tone: "warn"|"error", since: number|null, sinceFormatted: string|null, text: string, hint: string}>}
   */
  function buildAttentionItems(params) {
    const p = params || {};
    if (!p.telemetryLoaded) {
      return [];
    }
    const nowMs = Number(p.nowMs) || Date.now();
    const displayTz = p.displayTz || "UTC";
    const cameras = Array.isArray(p.cameras) ? p.cameras : [];
    const cameraStates = p.cameraStates || {};
    const streamStates = p.streamStates || {};
    const pausedSet = p.pausedCameraIds instanceof Set ? p.pausedCameraIds : new Set();
    const faultSinceMap = p.faultSinceMap || {};
    const storageHealthy = p.storageHealthy !== false;
    const storageReason = String(p.storageReason || "");
    const items = [];

    if (
      p.lastTelemetryAtMs &&
      nowMs - Number(p.lastTelemetryAtMs) > C.TIMINGS_MS.STALE_TELEMETRY
    ) {
      items.push({
        id: "stale_nvr",
        camId: null,
        tone: "error",
        since: Number(p.lastTelemetryAtMs),
        sinceFormatted: formatSinceTime(p.lastTelemetryAtMs, displayTz, nowMs),
        text: "Lost connection to NVR.",
        hint: "Live indicators may be outdated.",
      });
    }

    for (const cam of cameras) {
      const isPaused = pausedSet.has(cam.id);
      const eff = cameraStates[cam.id] || null;
      const effRec = effectiveRecordingState(cam, eff, storageHealthy, isPaused);
      const st = streamStates[cam.id] || "";
      const conn =
        st === "busy" || st === "wake_timeout"
          ? st
          : eff && eff.connection
            ? eff.connection
            : st === "playing"
              ? "live"
              : "offline";

      const isFault =
        effRec === "fault" ||
        (cam.enabled !== false && !isPaused && (conn === "busy" || conn === "wake_timeout"));
      if (!isFault) {
        continue;
      }
      // Root cause is storage: surface ONE storage alert rather than N duplicate camera items.
      if (!storageHealthy && conn === "live") {
        continue;
      }
      const copy = resolveFaultCopy(conn);
      const sinceMs = faultSinceMap[cam.id] != null ? Number(faultSinceMap[cam.id]) : null;
      const actionText =
        effRec === "fault"
          ? `${cam.name} is not recording. ${copy.title}.`
          : `${cam.name}: ${copy.title}.`;
      items.push({
        id: `cam:${cam.id}`,
        camId: cam.id,
        tone: copy.tone,
        since: sinceMs,
        sinceFormatted: formatSinceTime(sinceMs, displayTz, nowMs),
        text: actionText,
        hint: copy.hint,
      });
    }

    if (!storageHealthy) {
      const lowDisk = /low|space|floor|full/i.test(storageReason);
      const storageSince = p.storageFaultSinceMs != null ? Number(p.storageFaultSinceMs) : null;
      items.push({
        id: "storage",
        camId: null,
        tone: "error",
        since: storageSince,
        sinceFormatted: formatSinceTime(storageSince, displayTz, nowMs),
        text: lowDisk
          ? "Storage is below the free-space floor."
          : "USB drive is not mounted. Nothing is being saved.",
        hint: "",
      });
    }

    return items.sort(
      (a, b) =>
        (TONE_RANK[b.tone] || 0) - (TONE_RANK[a.tone] || 0) ||
        (a.since !== null ? a.since : Infinity) - (b.since !== null ? b.since : Infinity)
    );
  }

  /**
   * Build single-source-of-truth Live header status string.
   * @param {Array<object>} cameras
   * @param {Record<string, string>} effectiveRecById
   * @param {number} pausedCount
   * @param {number} attentionCount
   * @returns {string}
   */
  function buildHeaderSummary(cameras, effectiveRecById, pausedCount, attentionCount) {
    const list = Array.isArray(cameras) ? cameras : [];
    const recCount = list.filter((c) => {
      const r = effectiveRecById[c.id];
      return r === "recording" || r === "starting";
    }).length;
    const parts = [
      `${list.length} camera${list.length === 1 ? "" : "s"}`,
      `${recCount} recording`,
    ];
    if (pausedCount > 0) {
      parts.push(`${pausedCount} paused`);
    }
    if (attentionCount > 0) {
      parts.push(`${attentionCount} need${attentionCount === 1 ? "s" : ""} attention`);
    }
    return parts.join(" · ");
  }

  /**
   * Format header retention readout from shared ``NVR_SETTINGS.computeRetentionPlan``.
   * Always floors days, handles <1 day explicitly, and surfaces cap/floor shortfall.
   * @param {{storageHealthy: boolean, plan: {heldDays: number, limitedBy: string}|null, retentionDays: number}} ctx
   * @returns {string}
   */
  function buildRetentionCaption(ctx) {
    if (!ctx) return "";
    if (!ctx.storageHealthy) {
      return "Storage offline";
    }
    const plan = ctx.plan;
    if (!plan || !Number.isFinite(plan.heldDays)) {
      return "";
    }
    if (plan.heldDays < 1) {
      return "Under 1 day of footage";
    }
    const d = Math.floor(plan.heldDays);
    const targetDays = Number(ctx.retentionDays) || 0;
    const isShort = targetDays > 0 && plan.heldDays < targetDays;
    return `Keeping ~${d} ${d === 1 ? "day" : "days"}${isShort ? ` (set to ${targetDays})` : ""}`;
  }

  root.NVR_LIVE = Object.freeze({
    bestGrid,
    effectiveRecordingState,
    resolveFaultCopy,
    formatSinceTime,
    buildAttentionItems,
    buildHeaderSummary,
    buildRetentionCaption,
  });
})(typeof window !== "undefined" ? window : globalThis);
