/**
 * Pure SVG analytics builders and KPI calculators for View 3 (Telemetry & System Health).
 *
 * Architectural Layer: Pure Frontend Presentation / Data Visualization Helper.
 * Invariant: Zero third-party charting libraries, zero magic numbers (reads NVR_CONSTANTS),
 * and deterministic output even for empty fleets or zero-byte recordings.
 */
(function attachChartsController(root) {
  "use strict";

  const C = root.NVR_CONSTANTS;
  const TEL = C.TELEMETRY;

  /**
   * Build SVG stroke-dasharray / stroke-dashoffset donut slices for per-camera USB usage.
   * @param {Record<string, number>} bytesByCameraId
   * @param {Array<{id: string, name: string}>} cameras
   * @returns {{totalBytes: number, slices: Array<{cameraId: string, name: string, bytes: number, pct: number, color: string, dashArray: string, dashOffset: number}>}}
   */
  function buildStorageDonut(bytesByCameraId, cameras) {
    const map = bytesByCameraId || {};
    const list = Array.isArray(cameras) ? cameras : [];
    const rows = list.map((cam, idx) => ({
      cameraId: cam.id,
      name: cam.name,
      bytes: Math.max(0, Number(map[cam.id] || 0)),
      color: C.CHART_PALETTE[idx % C.CHART_PALETTE.length],
    }));
    const totalBytes = rows.reduce((sum, item) => sum + item.bytes, 0);
    if (totalBytes <= 0) {
      return { totalBytes: 0, slices: [] };
    }

    let offset = 0;
    const slices = rows
      .filter((item) => item.bytes > 0)
      .map((item) => {
        const fraction = item.bytes / totalBytes;
        const arcLen = Number((fraction * TEL.DONUT_CIRCUMFERENCE).toFixed(2));
        const gapLen = Number(Math.max(0, TEL.DONUT_CIRCUMFERENCE - arcLen).toFixed(2));
        const slice = {
          cameraId: item.cameraId,
          name: item.name,
          bytes: item.bytes,
          pct: Math.round(fraction * 100),
          color: item.color,
          dashArray: `${arcLen} ${gapLen}`,
          dashOffset: Number((-offset).toFixed(2)),
        };
        offset += arcLen;
        return slice;
      });
    return { totalBytes, slices };
  }

  /**
   * Aggregate recorded clip bytes into an N-day daily bar chart series (ending on endDateStr).
   * @param {Array<{start_utc: string, size_bytes: number}>} clips
   * @param {string} endDateStr YYYY-MM-DD
   * @param {number} [daysCount]
   * @returns {{bars: Array<{date: string, label: string, bytes: number, gb: number, heightPct: number}>, totalBytes: number, avgGbPerDay: number}}
   */
  function buildDailyBandwidthBars(clips, endDateStr, daysCount = TEL.ANALYTICS_DAYS) {
    const safeDays = Math.max(1, Math.min(31, Number(daysCount) || TEL.ANALYTICS_DAYS));
    const endMs = Date.parse(`${endDateStr}T12:00:00Z`);
    const safeEndMs = Number.isFinite(endMs) ? endMs : Date.now();

    const buckets = new Map();
    const orderedDates = [];
    for (let i = safeDays - 1; i >= 0; i -= 1) {
      const dt = new Date(safeEndMs - i * C.TIMELINE.MS_PER_DAY);
      const ymd = dt.toISOString().slice(0, 10);
      orderedDates.push(ymd);
      buckets.set(ymd, 0);
    }

    for (const clip of Array.isArray(clips) ? clips : []) {
      const dayKey = typeof clip.start_utc === "string" ? clip.start_utc.slice(0, 10) : "";
      if (buckets.has(dayKey)) {
        const add = Math.max(0, Number(clip.size_bytes) || 0);
        buckets.set(dayKey, buckets.get(dayKey) + add);
      }
    }

    let maxBytes = 0;
    let totalBytes = 0;
    for (const bytes of buckets.values()) {
      totalBytes += bytes;
      if (bytes > maxBytes) {
        maxBytes = bytes;
      }
    }

    const bars = orderedDates.map((ymd) => {
      const bytes = buckets.get(ymd) || 0;
      const gb = Number((bytes / C.BYTES_PER_GB).toFixed(2));
      const heightPct =
        maxBytes > 0 && bytes > 0
          ? Math.max(TEL.MIN_BAR_HEIGHT_PCT, Math.round((bytes / maxBytes) * 100))
          : 0;
      return {
        date: ymd,
        label: ymd.slice(5),
        bytes,
        gb,
        heightPct,
      };
    });

    const avgGbPerDay = Number((totalBytes / C.BYTES_PER_GB / safeDays).toFixed(2));
    return { bars, totalBytes, avgGbPerDay };
  }

  /**
   * Estimate monthly 4G cellular consumption across wan_4g cameras based on active profiles.
   * @param {Array<{id: string, enabled: boolean, network_scope: string, default_stream: number, monthly_cap_gb: number|null}>} cameras
   * @param {Record<string, {active_stream?: number}>} workers
   * @returns {{wanCameraCount: number, estimatedMonthlyGb: number, combinedCapGb: number|null}}
   */
  function estimateMonthly4gBudget(cameras, workers) {
    const wanCams = (Array.isArray(cameras) ? cameras : []).filter(
      (c) => c.enabled && c.network_scope === "wan_4g"
    );
    let estGb = 0;
    let capSum = 0;
    let hasCap = false;

    for (const cam of wanCams) {
      const w = workers && workers[cam.id];
      const stream = w && typeof w.active_stream === "number" ? w.active_stream : cam.default_stream;
      estGb +=
        stream === 0 ? TEL.ESTIMATED_4G_HD_GB_PER_MONTH : TEL.ESTIMATED_4G_SD_GB_PER_MONTH;
      if (typeof cam.monthly_cap_gb === "number" && cam.monthly_cap_gb > 0) {
        capSum += cam.monthly_cap_gb;
        hasCap = true;
      }
    }

    return {
      wanCameraCount: wanCams.length,
      estimatedMonthlyGb: estGb,
      combinedCapGb: hasCap ? Number(capSum.toFixed(1)) : null,
    };
  }

  /**
   * Count offline/stall/storage gap events occurring within the trailing 24 hours.
   * @param {Array<{ts_utc: string, event_type: string}>} events
   * @param {number} [nowMs]
   * @returns {{total24h: number, stallCount24h: number}}
   */
  function summarizeRecentGapEvents(events, nowMs = Date.now()) {
    const cutoff = nowMs - C.TIMELINE.MS_PER_DAY;
    let total24h = 0;
    let stallCount24h = 0;
    for (const ev of Array.isArray(events) ? events : []) {
      const ts = Date.parse(ev.ts_utc);
      if (!Number.isFinite(ts) || ts < cutoff) {
        continue;
      }
      total24h += 1;
      const t = String(ev.event_type || "").toLowerCase();
      if (t.includes("stall") || t.includes("drift") || t.includes("usb")) {
        stallCount24h += 1;
      }
    }
    return { total24h, stallCount24h };
  }

  /**
   * Render pure inline SVG markup for the storage donut chart (avoids invalid HTML5
   * <template> elements inside <svg> namespaces, which break Alpine.js tree walks).
   * @param {{slices: Array<{color: string, dashArray: string, dashOffset: number}>}} donut
   * @returns {string}
   */
  function renderStorageDonutSvg(donut) {
    const r = TEL.DONUT_RADIUS;
    const slices = donut && Array.isArray(donut.slices) ? donut.slices : [];
    const arcs = slices
      .map((sl) => {
        const color = /^#[0-9A-Fa-f]{6}$/.test(String(sl.color || "")) ? sl.color : "#3B82F6";
        const dashArray = String(sl.dashArray || "").replace(/[^0-9.\s]/g, "");
        const dashOffset = Number.isFinite(Number(sl.dashOffset)) ? Number(sl.dashOffset) : 0;
        return `<circle cx="56" cy="56" r="${r}" fill="none" stroke="${color}" stroke-width="12" stroke-dasharray="${dashArray}" stroke-dashoffset="${dashOffset}"></circle>`;
      })
      .join("");
    return `<svg class="w-28 h-28 -rotate-90" viewBox="0 0 112 112" aria-label="Storage breakdown donut chart"><circle cx="56" cy="56" r="${r}" fill="none" stroke="var(--color-border-subtle)" stroke-width="12"></circle>${arcs}</svg>`;
  }

  root.NVR_CHARTS = Object.freeze({
    buildStorageDonut,
    renderStorageDonutSvg,
    buildDailyBandwidthBars,
    estimateMonthly4gBudget,
    summarizeRecentGapEvents,
  });
})(typeof window !== "undefined" ? window : globalThis);
