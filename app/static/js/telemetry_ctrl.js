/**
 * Pure domain adapters, formatters, and scrubber interaction helpers for View 3 (Telemetry).
 *
 * Architectural Layer: Frontend Domain & Interaction Helper.
 * Invariants:
 * - Zero magic numbers (reads NVR_CONSTANTS.TELEMETRY).
 * - Zero network or Alpine coupling; deterministic outputs for unit testing.
 * - Handles empty fleets, null host sensors (containers/macOS), and missing 4G signals safely.
 */
(function attachTelemetryController(root) {
  "use strict";

  const C = root.NVR_CONSTANTS;
  const TEL = C.TELEMETRY;
  const THR = TEL.THRESHOLDS;
  const CHARTS = root.NVR_TELEMETRY_CHARTS;

  const RULER_STEPS_H = Object.freeze([1, 2, 3, 4, 6, 8, 12, 24]);
  const GROUP_COLLAPSE_WINDOW_MS = 20 * 60 * 1000;

  function escHtml(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, (ch) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch])
    );
  }

  function isOff(state) {
    return state === "off" || state === "missed";
  }

  function isBad(state) {
    return isOff(state) || state === "gap";
  }

  function durMs(ms) {
    const m = Math.max(0, Math.round((Number(ms) || 0) / 60000));
    if (m >= 60) {
      return `${Math.floor(m / 60)}h ${String(m % 60).padStart(2, "0")}m`;
    }
    return `${m} min`;
  }

  function tzOpts(tz) {
    return tz ? { timeZone: tz } : {};
  }

  function formatHmParts(epochMs, tz) {
    try {
      const fmt = new Intl.DateTimeFormat("en-GB", {
        hour: "2-digit",
        minute: "2-digit",
        hourCycle: "h23",
        ...tzOpts(tz),
      });
      const parts = fmt.formatToParts(new Date(epochMs));
      const h = Number((parts.find((p) => p.type === "hour") || {}).value || 0);
      const m = Number((parts.find((p) => p.type === "minute") || {}).value || 0);
      return [h, m];
    } catch (_err) {
      const d = new Date(epochMs);
      return [d.getUTCHours(), d.getUTCMinutes()];
    }
  }

  function formatTime(epochMs, tz) {
    try {
      return new Date(epochMs).toLocaleTimeString([], {
        hour: "2-digit",
        minute: "2-digit",
        ...tzOpts(tz),
      });
    } catch (_err) {
      return new Date(epochMs).toISOString().slice(11, 16);
    }
  }

  function formatTimeSec(epochMs, tz) {
    try {
      return new Date(epochMs).toLocaleTimeString([], {
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
        ...tzOpts(tz),
      });
    } catch (_err) {
      return new Date(epochMs).toISOString().slice(11, 19);
    }
  }

  function formatWeekday(epochMs, tz) {
    try {
      return new Date(epochMs).toLocaleDateString([], { weekday: "short", ...tzOpts(tz) });
    } catch (_err) {
      return "";
    }
  }

  function formatDayTime(epochMs, tz) {
    return `${formatWeekday(epochMs, tz)} ${formatTime(epochMs, tz)}`.trim();
  }

  function formatDateKey(epochMs, tz) {
    try {
      return new Date(epochMs).toLocaleDateString("en-CA", tzOpts(tz));
    } catch (_err) {
      return new Date(epochMs).toISOString().slice(0, 10);
    }
  }

  function formatDayHeader(epochMs, tz, nowMs = Date.now()) {
    const dk = formatDateKey(epochMs, tz);
    if (dk === formatDateKey(nowMs, tz)) return "Today";
    if (dk === formatDateKey(nowMs - C.TIMELINE.MS_PER_DAY, tz)) return "Yesterday";
    try {
      return new Date(epochMs).toLocaleDateString([], {
        weekday: "long",
        month: "short",
        day: "numeric",
        ...tzOpts(tz),
      });
    } catch (_err) {
      return dk;
    }
  }

  function formatTzLabel(tzMode, cameraTz, browserTz) {
    if (tzMode === "utc") return "UTC";
    if (tzMode === "camera") {
      return `${String(cameraTz || "UTC").replace(/_/g, " ")} (camera)`;
    }
    return `${String(browserTz || "UTC").replace(/_/g, " ")} (browser)`;
  }

  function resolveActiveTz(tzMode, cameraTz, browserTz) {
    if (tzMode === "utc") return "UTC";
    if (tzMode === "camera") return cameraTz || "UTC";
    return browserTz || undefined;
  }

  function computeAdaptiveStepHours(widthPx, totalHours) {
    const w = Math.max(120, Number(widthPx) || 700);
    const hrs = Math.max(1, Number(totalHours) || 24);
    for (const st of RULER_STEPS_H) {
      const minPx = st >= 24 ? 30 : st >= 12 ? 84 : 100;
      if (hrs / st <= Math.max(1, Math.floor(w / minPx))) {
        return st;
      }
    }
    return 24;
  }

  function computeTimelineRuns(states, lo, hi) {
    const arr = Array.isArray(states) ? states : [];
    if (arr.length === 0 || hi < lo) return [];
    const out = [];
    let start = lo;
    for (let i = lo + 1; i <= hi + 1; i += 1) {
      if (i > hi || arr[i] !== arr[start]) {
        out.push([arr[start] || "idle", start, i]);
        start = i;
      }
    }
    return out;
  }

  function findClosestBucketIndex(bucketMs, targetMs) {
    if (!Array.isArray(bucketMs) || bucketMs.length === 0) return 0;
    if (targetMs <= bucketMs[0]) return 0;
    const last = bucketMs.length - 1;
    if (targetMs >= bucketMs[last]) return last;
    let best = 0;
    let bestDist = Infinity;
    for (let i = 0; i < bucketMs.length; i += 1) {
      const d = Math.abs(bucketMs[i] - targetMs);
      if (d < bestDist) {
        bestDist = d;
        best = i;
      }
    }
    return best;
  }

  function groupEvents(rawEvents, bucketMs, camNameById) {
    const mapped = (Array.isArray(rawEvents) ? rawEvents : [])
      .map((ev) => {
        const t = Date.parse(ev.ts_utc);
        if (!Number.isFinite(t)) return null;
        const camName = ev.camera_id ? camNameById[ev.camera_id] || ev.camera_id : "Host";
        const type = String(ev.event_type || "event");
        const sev =
          type.includes("missed") || type.includes("offline") || type.includes("remount")
            ? "crit"
            : type.includes("stall") || type.includes("gap") || type.includes("slow") || type.includes("drift")
            ? "warn"
            : "info";
        return {
          id: ev.id,
          t,
          i: findClosestBucketIndex(bucketMs, t),
          camId: ev.camera_id || null,
          cam: camName,
          sev,
          type,
          msg: String(ev.detail || ""),
          attempt: null,
        };
      })
      .filter(Boolean)
      .sort((a, b) => b.t - a.t);

    const groups = [];
    for (const e of mapped) {
      const prev = groups[groups.length - 1];
      if (
        prev &&
        prev.type === e.type &&
        prev.cam === e.cam &&
        prev.t0 - e.t < GROUP_COLLAPSE_WINDOW_MS
      ) {
        prev.n += 1;
        prev.t0 = e.t;
        prev.i0 = e.i;
      } else {
        groups.push(Object.assign({}, e, { n: 1, t0: e.t, i0: e.i }));
      }
    }
    return { events: mapped, groups };
  }

  function buildDailyVolumeMatrix(volume14d, cameras, tz, nowMs = Date.now()) {
    const daysCount = TEL.ANALYTICS_DAYS;
    const keys = [];
    const labels = [];
    for (let k = daysCount - 1; k >= 0; k -= 1) {
      const ms = nowMs - k * C.TIMELINE.MS_PER_DAY;
      const ymd = new Date(ms).toISOString().slice(0, 10);
      keys.push(ymd);
      if (k === 0) {
        labels.push("Today");
      } else {
        try {
          labels.push(
            new Date(ms).toLocaleDateString([], {
              month: "short",
              day: "numeric",
              ...tzOpts(tz),
            })
          );
        } catch (_err) {
          labels.push(ymd.slice(5));
        }
      }
    }

    const camIndex = new Map();
    cameras.forEach((c, idx) => camIndex.set(c.id, idx));
    const dayIndex = new Map();
    keys.forEach((k, idx) => dayIndex.set(k, idx));

    const matrix = keys.map(() => cameras.map(() => 0));
    for (const row of Array.isArray(volume14d) ? volume14d : []) {
      const di = dayIndex.get(row.day_utc);
      const ci = camIndex.get(row.camera_id);
      if (di != null && ci != null) {
        const gb = (Number(row.total_bytes) || 0) / C.BYTES_PER_GB;
        matrix[di][ci] = Number((matrix[di][ci] + gb).toFixed(2));
      }
    }
    return { keys, labels, matrix };
  }

  function adaptWindowPayload(dto, cameraRecords, health, globalSettings, tz) {
    const safeDto = dto || {};
    const bucketKeys = Array.isArray(safeDto.bucket_keys) ? safeDto.bucket_keys : [];
    const bucketMs = bucketKeys.map((k) => Date.parse(k)).filter((ms) => Number.isFinite(ms));
    const camRecordMap = new Map((Array.isArray(cameraRecords) ? cameraRecords : []).map((c) => [c.id, c]));
    const camNameById = {};

    const cams = (Array.isArray(safeDto.cameras) ? safeDto.cameras : []).map((c, idx) => {
      const rec = camRecordMap.get(c.camera_id);
      camNameById[c.camera_id] = c.name || (rec && rec.name) || c.camera_id;
      const scope = c.network_scope || (rec && rec.network_scope) || "lan";
      const link = scope === "wan_4g" ? "4G" : "LAN";
      const mode = (rec && rec.recording_mode) || "continuous";
      const streamLbl = rec && rec.default_stream === 0 ? "HD" : "SD";
      const token = CHARTS ? CHARTS.camTokenForIndex(idx) : "--rgb-accent";
      return {
        id: c.camera_id,
        name: camNameById[c.camera_id],
        scope,
        link,
        token,
        cont: mode === "continuous",
        profile: `${streamLbl} · ${(rec && rec.driver) || "kp2p"}`,
        sched: mode === "scheduled" ? "Scheduled" : mode === "live_only" ? "Live-only" : "24/7 continuous",
        st: Array.isArray(c.states) ? c.states : [],
        br: Array.isArray(c.bitrates_kbps) ? c.bitrates_kbps : [],
        fps: Array.isArray(c.fps) ? c.fps : [],
        loss: Array.isArray(c.loss_pcts) ? c.loss_pcts : [],
        sig: Array.isArray(c.signal_dbms) ? c.signal_dbms : [],
        p10: Number(c.p10_kbps) || 0,
        p90: Number(c.p90_kbps) || 0,
        availabilityPct: Number(c.availability_pct) || 0,
      };
    });

    const hostDto = safeDto.host || {};
    const host = {
      disk: Array.isArray(hostDto.disk_write_p95_ms) ? hostDto.disk_write_p95_ms : [],
      cpu: Array.isArray(hostDto.cpu_pct) ? hostDto.cpu_pct : [],
      ai: Array.isArray(hostDto.ai_p95_ms) ? hostDto.ai_p95_ms : [],
      drops: Array.isArray(hostDto.dropped_frames) ? hostDto.dropped_frames : [],
    };

    const issueStartSet = new Set();
    for (const c of cams) {
      for (let i = 0; i < c.st.length; i += 1) {
        if (isBad(c.st[i]) && (i === 0 || !isBad(c.st[i - 1]))) {
          issueStartSet.add(i);
        }
      }
    }
    const issueStarts = [...issueStartSet].sort((a, b) => a - b);

    const incidents = (Array.isArray(safeDto.incidents) ? safeDto.incidents : []).map((inc) => {
      const ts = Date.parse(inc.started_at_utc);
      const te = inc.ended_at_utc ? Date.parse(inc.ended_at_utc) : (bucketMs[bucketMs.length - 1] || Date.now()) + TEL.BUCKET_MS;
      const a = findClosestBucketIndex(bucketMs, ts);
      const b = findClosestBucketIndex(bucketMs, te);
      return {
        key: inc.incident_key,
        cameraId: inc.camera_id,
        cameraName: camNameById[inc.camera_id] || inc.camera_id,
        startedAtUtc: inc.started_at_utc,
        ts,
        te,
        a,
        b,
        ong: Boolean(inc.ongoing),
        sev: inc.severity || "warn",
        title: inc.title || "Incident",
        miss: Number(inc.missed_buckets) || 0,
        lost: Number(inc.lost_minutes) || 0,
        fail: Number(inc.failed_stage) || 0,
        diagnosed: Boolean(inc.diagnosed),
        cause: inc.cause || "",
        ladder: Array.isArray(inc.ladder_labels) && inc.ladder_labels.length ? inc.ladder_labels : TEL.LADDER_STAGES,
        ackAt: inc.ack_at_utc || null,
        ackBy: inc.ack_by || null,
        notes: Array.isArray(inc.notes) ? inc.notes : [],
      };
    });

    const freeBytes = safeDto.storage_free_bytes != null
      ? Number(safeDto.storage_free_bytes)
      : health && health.storage_free_bytes != null
      ? Number(health.storage_free_bytes)
      : null;
    const freeGb = freeBytes != null ? Number((freeBytes / C.BYTES_PER_GB).toFixed(1)) : null;
    const capGb = Number((globalSettings && globalSettings.max_storage_gb) || 0);
    const floorGb = Number((globalSettings && globalSettings.min_free_disk_gb) || 10);
    const storage = {
      healthy: Boolean(safeDto.storage_healthy),
      reason: safeDto.storage_reason || "ok",
      fsType: safeDto.storage_fs_type || "ext4",
      freeGb,
      capGb,
      floorGb,
      rateGbPerDay: Number(safeDto.rate_gb_per_day) || 0,
      daysLeft: safeDto.days_left != null ? Number(safeDto.days_left) : null,
      policy: (globalSettings && globalSettings.lock_quota_policy) || "alert_only",
    };

    const vol = buildDailyVolumeMatrix(safeDto.volume_14d, cams, tz);

    return {
      generatedUtc: safeDto.generated_utc || new Date().toISOString(),
      hours: Number(safeDto.hours) || TEL.DEFAULT_RANGE_HOURS,
      recorderConnected: Boolean(safeDto.recorder_connected),
      bucketKeys,
      bucketMs,
      rules: Array.isArray(safeDto.rules) ? safeDto.rules : [],
      cams,
      camNameById,
      host,
      issueStarts,
      incidents,
      storage,
      vol,
    };
  }

  function buildMiniSpecs(cams, host) {
    const signalCams = cams.filter((c) => (c.sig || []).some((v) => v != null));
    return [
      {
        grp: "link",
        t: "Cellular signal",
        u: " dBm",
        min: -115,
        max: -70,
        thr: THR.SIGNAL_DBM,
        ser: signalCams.map((c) => ({ d: c.sig, token: c.token })),
      },
      {
        grp: "link",
        t: "Packet loss",
        u: "%",
        min: 0,
        max: 5,
        ser: cams.map((c) => ({ d: c.loss, token: c.token })),
      },
      {
        grp: "host",
        t: "AI inference p95",
        u: " ms",
        min: 0,
        max: 60,
        thr: THR.AI_INFERENCE_P95_MS,
        ser: [{ d: host.ai || [], token: "--rgb-tel-violet" }],
      },
      {
        grp: "host",
        t: "Dropped frames",
        u: "",
        min: 0,
        max: 10,
        thr: THR.DROPPED_FRAMES_PER_5M,
        ser: [{ d: host.drops || [], token: "--rgb-status-error" }],
      },
      {
        grp: "host",
        t: "USB write p95",
        u: " ms",
        min: 0,
        max: 200,
        thr: THR.DISK_WRITE_P95_MS,
        ser: [{ d: host.disk || [], token: "--rgb-status-warn" }],
      },
      {
        grp: "host",
        t: "Host CPU",
        u: "%",
        min: 0,
        max: 100,
        ser: [{ d: host.cpu || [], token: "--rgb-status-ok" }],
      },
    ];
  }

  function buildDiagnosticCopyText(inc, tz, tzLabel) {
    const ladderStr = (inc.ladder || TEL.LADDER_STAGES)
      .map((lbl, idx) => `${lbl}:${idx < inc.fail ? "ok" : idx === inc.fail ? "FAIL" : "skipped"}`)
      .join(" -> ");
    const endLabel = inc.ong ? "now (ongoing)" : formatTime(inc.te, tz);
    const notesStr = (inc.notes || []).length
      ? `\nNotes:\n${inc.notes.map((n) => `- [${n.author}] ${n.note_text}`).join("\n")}`
      : "";
    return (
      `${inc.title} · ${inc.cameraName}\n` +
      `${formatDayTime(inc.ts, tz)} -> ${endLabel} (${durMs(inc.te - inc.ts)}) · ${tzLabel}\n` +
      `${inc.cause}\n` +
      `Diagnostic ladder: ${ladderStr}\n` +
      `Missed windows: ${inc.miss} · Recording lost: ~${inc.lost} min` +
      notesStr
    );
  }

  function attachScrubber(el, opts) {
    if (!el) return () => {};
    let x0 = null;
    let box = null;
    let drag = false;
    let skipClick = false;

    const resolveBox = (ev) => (opts.selector ? ev.target.closest(opts.selector) : el);
    const resolveIdx = (b, clientX) => {
      const r = b.getBoundingClientRect();
      const width = Math.max(1, r.width);
      const lo = Number(opts.getLo()) || 0;
      const count = Math.max(1, Number(opts.getCount()) || 1);
      const ch = typeof opts.getChartFor === "function" ? opts.getChartFor(b) : null;
      const k = CHARTS ? CHARTS.chartIdx(ch, clientX - r.left, count) : null;
      if (k != null) return lo + k;
      return lo + Math.min(count - 1, Math.max(0, Math.floor(((clientX - r.left) / width) * count)));
    };

    const onDown = (ev) => {
      box = resolveBox(ev);
      if (!box) return;
      x0 = ev.clientX;
      drag = false;
      try {
        el.setPointerCapture(ev.pointerId);
      } catch (_err) {}
    };

    const onMove = (ev) => {
      const b = box || resolveBox(ev);
      if (!b) return;
      if (x0 !== null) {
        if (Math.abs(ev.clientX - x0) > TEL.DRAG_THRESHOLD_PX) {
          drag = true;
          const r = b.getBoundingClientRect();
          const selEl = b.querySelector(".tel-sel");
          if (selEl) {
            selEl.style.display = "block";
            selEl.style.left = `${Math.min(x0, ev.clientX) - r.left}px`;
            selEl.style.width = `${Math.abs(ev.clientX - x0)}px`;
          }
        }
        return;
      }
      if (ev.pointerType !== "touch" && typeof opts.onHoverIdx === "function") {
        opts.onHoverIdx(resolveIdx(b, ev.clientX));
      }
    };

    const onUp = (ev) => {
      if (x0 === null) return;
      const b = box;
      document.querySelectorAll(".tel-sel").forEach((s) => {
        s.style.display = "none";
      });
      if (drag && b && typeof opts.onZoomRange === "function") {
        let a = resolveIdx(b, x0);
        let z = resolveIdx(b, ev.clientX);
        if (a > z) [a, z] = [z, a];
        opts.onZoomRange(a, z);
        skipClick = true;
      }
      x0 = null;
      box = null;
      drag = false;
    };

    const onLeave = () => {
      if (x0 === null && typeof opts.onLeave === "function") {
        opts.onLeave();
      }
    };

    const onClick = (ev) => {
      if (skipClick) {
        skipClick = false;
        return;
      }
      const b = resolveBox(ev);
      if (!b) return;
      if (typeof opts.onPinIdx === "function") {
        opts.onPinIdx(resolveIdx(b, ev.clientX));
      }
    };

    const onKey = (ev) => {
      if (ev.key === "ArrowLeft" || ev.key === "ArrowRight") {
        ev.preventDefault();
        if (typeof opts.onStep === "function") {
          opts.onStep(ev.key === "ArrowRight" ? 1 : -1);
        }
      }
    };

    el.addEventListener("pointerdown", onDown);
    el.addEventListener("pointermove", onMove);
    el.addEventListener("pointerup", onUp);
    el.addEventListener("pointerleave", onLeave);
    el.addEventListener("click", onClick);
    el.addEventListener("keydown", onKey);

    return () => {
      el.removeEventListener("pointerdown", onDown);
      el.removeEventListener("pointermove", onMove);
      el.removeEventListener("pointerup", onUp);
      el.removeEventListener("pointerleave", onLeave);
      el.removeEventListener("click", onClick);
      el.removeEventListener("keydown", onKey);
    };
  }

  root.NVR_TELEMETRY = Object.freeze({
    escHtml,
    isOff,
    isBad,
    durMs,
    formatHmParts,
    formatTime,
    formatTimeSec,
    formatDayTime,
    formatDateKey,
    formatDayHeader,
    formatTzLabel,
    resolveActiveTz,
    computeAdaptiveStepHours,
    computeTimelineRuns,
    findClosestBucketIndex,
    groupEvents,
    buildDailyVolumeMatrix,
    adaptWindowPayload,
    buildMiniSpecs,
    buildDiagnosticCopyText,
    attachScrubber,
  });
})(typeof window !== "undefined" ? window : globalThis);
