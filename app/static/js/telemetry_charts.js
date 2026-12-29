/**
 * ECharts visualization builders for View 3 (Telemetry & System Health).
 *
 * Architectural Layer: Frontend Presentation / ECharts Adapter.
 * Invariants:
 * - Uses vendored window.echarts only (zero CDN).
 * - Resolves colors dynamically from NVR-Forge CSS theme & 6-accent tokens.
 * - Straight-line segments (smooth: false) so 5-minute buckets are never interpolated.
 * - All axis labels >= 11px (zero sub-11px fonts).
 */
(function attachTelemetryCharts(root) {
  "use strict";

  const C = root.NVR_CONSTANTS;
  const TEL = C.TELEMETRY;
  const AXIS_FONT_PX = 11;
  const DEFAULT_COLOR_TOKENS = Object.freeze([
    "--rgb-accent",
    "--rgb-tel-violet",
    "--rgb-status-ok",
    "--rgb-status-warn",
    "--rgb-status-error",
  ]);

  function escHtml(s) {
    return String(s).replace(/[&<>"']/g, (ch) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch])
    );
  }

  function cssVar(name) {
    if (typeof document === "undefined" || typeof getComputedStyle !== "function") {
      return "";
    }
    const telRoot = document.querySelector(".tel-page") || document.documentElement;
    return getComputedStyle(telRoot).getPropertyValue(name).trim() ||
      getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  }

  function parseRgbTriplet(raw, fallback = "59,130,246") {
    const parts = String(raw || "").trim().split(/\s+/);
    if (parts.length >= 3 && parts.slice(0, 3).every((p) => /^\d+$/.test(p))) {
      return parts.slice(0, 3).join(",");
    }
    return fallback;
  }

  function rgbToken(name, fallback = "59,130,246") {
    return `rgb(${parseRgbTriplet(cssVar(name), fallback)})`;
  }

  function rgbaToken(name, alpha, fallback = "59,130,246") {
    return `rgba(${parseRgbTriplet(cssVar(name), fallback)},${alpha})`;
  }

  function hairlineRgba(alpha) {
    const isLight =
      typeof document !== "undefined" &&
      document.documentElement.getAttribute("data-theme") === "light";
    return isLight ? `rgba(24,24,27,${alpha})` : `rgba(255,255,255,${alpha})`;
  }

  function camTokenForIndex(idx) {
    return DEFAULT_COLOR_TOKENS[idx % DEFAULT_COLOR_TOKENS.length];
  }

  function buildGradient(echartsLib, token, topAlpha, bottomAlpha) {
    return new echartsLib.graphic.LinearGradient(0, 0, 0, 1, [
      { offset: 0, color: rgbaToken(token, topAlpha) },
      { offset: 1, color: rgbaToken(token, bottomAlpha) },
    ]);
  }

  function buildBitrateChart(canvasEl, existingChart, opts) {
    const echartsLib = root.echarts;
    if (!canvasEl || !echartsLib) return existingChart || null;
    const chart = existingChart || echartsLib.init(canvasEl);

    const cameras = Array.isArray(opts.cameras) ? opts.cameras : [];
    const hiddenSet = opts.hiddenCamIds || new Set();
    const lo = Number(opts.lo) || 0;
    const hi = Number(opts.hi) || 0;
    const totalCols = Math.max(1, hi - lo + 1);
    const labels = Array.isArray(opts.labels) ? opts.labels : [];
    const runsFn = opts.runsFn;
    const isOffFn = opts.isOffFn;

    const offAreas = [];
    if (typeof runsFn === "function" && typeof isOffFn === "function") {
      for (const cam of cameras) {
        if (hiddenSet.has(cam.id)) continue;
        for (const [st, a, b] of runsFn(cam)) {
          if (isOffFn(st)) {
            offAreas.push([{ xAxis: a - lo }, { xAxis: Math.min(totalCols - 1, b - lo) }]);
          }
        }
      }
    }

    const visibleCams = cameras.filter((c) => !hiddenSet.has(c.id));
    const series = visibleCams.map((cam, visIdx) => {
      const camIdx = cameras.indexOf(cam);
      const token = camTokenForIndex(Math.max(0, camIdx));
      const sliceData = (cam.br || []).slice(lo, hi + 1).map((v) => Math.round(Number(v) || 0));
      const p10 = Number(cam.p10) || 0;
      const p90 = Number(cam.p90) || 0;
      const bandData = p90 > p10
        ? [[{ yAxis: p10, itemStyle: { color: rgbaToken(token, 0.1) } }, { yAxis: p90 }]]
        : [];
      return {
        name: cam.name,
        type: "line",
        smooth: false,
        showSymbol: false,
        symbol: "circle",
        symbolSize: 5,
        lineStyle: { width: 2, color: rgbToken(token) },
        itemStyle: { color: rgbToken(token) },
        areaStyle: { color: buildGradient(echartsLib, token, 0.26, 0.01) },
        markArea: {
          silent: true,
          itemStyle: { color: rgbaToken("--rgb-status-error", 0.12, "248,113,113") },
          data: [...(visIdx === 0 ? offAreas : []), ...bandData],
        },
        data: sliceData,
      };
    });

    let peak = 0;
    for (const cam of visibleCams) {
      for (const v of (cam.br || []).slice(lo, hi + 1)) {
        if (v > peak) peak = v;
      }
    }
    const yMax = Math.max(3000, Math.ceil(peak / 1000) * 1000);
    const widthPx = canvasEl.clientWidth || 600;
    const labelCount = Math.max(2, Math.min(6, Math.floor(widthPx / 90)));
    const interval = Math.max(1, Math.floor(totalCols / labelCount) - 1);

    chart.setOption(
      {
        animationDuration: 250,
        grid: { left: 44, right: 10, top: 14, bottom: 22 },
        xAxis: {
          type: "category",
          boundaryGap: false,
          data: labels,
          axisLine: { lineStyle: { color: hairlineRgba(0.12) } },
          axisTick: { show: false },
          axisLabel: {
            color: rgbToken("--rgb-text-muted", "132,132,142"),
            fontSize: AXIS_FONT_PX,
            hideOverlap: true,
            interval,
          },
        },
        yAxis: {
          type: "value",
          min: 0,
          max: yMax,
          interval: yMax > 6000 ? 2000 : 1000,
          axisLabel: {
            color: rgbToken("--rgb-text-muted", "132,132,142"),
            fontSize: AXIS_FONT_PX,
            formatter: (v) => (v === 0 ? "0" : `${v / 1000} Mb`),
          },
          splitLine: { lineStyle: { color: hairlineRgba(0.08) } },
        },
        series,
      },
      true
    );
    return chart;
  }

  function buildMiniCharts(miniSpecs, getCanvasEl, existingCharts, opts) {
    const echartsLib = root.echarts;
    const prev = Array.isArray(existingCharts) ? existingCharts : [];
    for (const ch of prev) {
      if (ch && typeof ch.dispose === "function") ch.dispose();
    }
    if (!echartsLib) return [];

    const lo = Number(opts.lo) || 0;
    const hi = Number(opts.hi) || 0;
    const labels = Array.isArray(opts.labels) ? opts.labels : [];
    const nextCharts = [];

    miniSpecs.forEach((spec, idx) => {
      const el = getCanvasEl(idx);
      if (!el) {
        nextCharts.push(null);
        return;
      }
      const ch = echartsLib.init(el);
      const series = (spec.ser || []).map((s, si) => ({
        type: "line",
        smooth: false,
        showSymbol: false,
        lineStyle: { width: 1.8, color: rgbToken(s.token) },
        areaStyle: { color: buildGradient(echartsLib, s.token, 0.24, 0.01) },
        markLine:
          si === 0 && spec.thr != null
            ? {
                silent: true,
                symbol: "none",
                lineStyle: {
                  color: rgbToken("--rgb-status-error", "248,113,113"),
                  type: "dashed",
                  width: 1,
                  opacity: 0.75,
                },
                label: { show: false },
                data: [{ yAxis: spec.thr }],
              }
            : undefined,
        data: (s.d || []).slice(lo, hi + 1),
      }));

      ch.setOption({
        animation: false,
        grid: { left: 4, right: 4, top: 6, bottom: 6 },
        xAxis: { type: "category", boundaryGap: false, show: false, data: labels },
        yAxis: { type: "value", min: spec.min, max: spec.max, show: false },
        series,
      });
      nextCharts.push(ch);
    });
    return nextCharts;
  }

  function buildDailyVolumeChart(canvasEl, existingChart, opts) {
    const echartsLib = root.echarts;
    if (!canvasEl || !echartsLib) return existingChart || null;
    const chart = existingChart || echartsLib.init(canvasEl);

    const cameras = Array.isArray(opts.cameras) ? opts.cameras : [];
    const hiddenSet = opts.hiddenCamIds || new Set();
    const labels = Array.isArray(opts.labels) ? opts.labels : [];
    const dayMatrix = Array.isArray(opts.dayMatrix) ? opts.dayMatrix : [];
    const activeCams = cameras.filter((c) => !hiddenSet.has(c.id));

    const series = activeCams.map((cam, idx) => {
      const ci = cameras.indexOf(cam);
      const token = camTokenForIndex(Math.max(0, ci));
      const isTop = idx === activeCams.length - 1;
      return {
        name: cam.name,
        type: "bar",
        stack: "total",
        barMaxWidth: 18,
        emphasis: { focus: "series" },
        itemStyle: {
          color: buildGradient(echartsLib, token, 0.95, 0.55),
          borderRadius: isTop ? [5, 5, 0, 0] : [0, 0, 0, 0],
        },
        data: dayMatrix.map((row) => (Array.isArray(row) ? Number(row[ci]) || 0 : 0)),
      };
    });

    chart.setOption(
      {
        animationDuration: 300,
        grid: { left: 36, right: 10, top: 14, bottom: 22 },
        tooltip: {
          trigger: "axis",
          axisPointer: { type: "shadow", shadowStyle: { color: hairlineRgba(0.05) } },
          backgroundColor: rgbToken("--rgb-elevated", "24,24,28"),
          borderColor: hairlineRgba(0.14),
          textStyle: {
            color: rgbToken("--rgb-text-primary", "244,244,245"),
            fontSize: AXIS_FONT_PX,
          },
          formatter: (params) => {
            if (!Array.isArray(params) || params.length === 0) return "";
            const total = params.reduce((s, p) => s + (Number(p.value) || 0), 0);
            const lines = params.map(
              (p) => `${p.marker} ${escHtml(p.seriesName)}: <b>${Number(p.value).toFixed(2)} GB</b>`
            );
            return `<b>${escHtml(params[0].axisValue)}</b> · <b>${total.toFixed(2)} GB</b><br/>${lines.join("<br/>")}`;
          },
        },
        xAxis: {
          type: "category",
          data: labels,
          axisLine: { lineStyle: { color: hairlineRgba(0.12) } },
          axisTick: { show: false },
          axisLabel: {
            color: rgbToken("--rgb-text-muted", "132,132,142"),
            fontSize: AXIS_FONT_PX,
            interval: 2,
          },
        },
        yAxis: {
          type: "value",
          splitNumber: 3,
          axisLabel: {
            color: rgbToken("--rgb-text-muted", "132,132,142"),
            fontSize: AXIS_FONT_PX,
            formatter: "{value}G",
          },
          splitLine: { lineStyle: { color: hairlineRgba(0.08) } },
        },
        series,
      },
      true
    );
    return chart;
  }

  function chartX(chart, k, totalCols) {
    if (!chart) return null;
    try {
      const clamped = Math.min(Math.max(0, totalCols - 1), Math.max(0, k));
      const p = chart.convertToPixel({ xAxisIndex: 0 }, clamped);
      return Number.isFinite(p) ? p : null;
    } catch (_err) {
      return null;
    }
  }

  function chartIdx(chart, px, totalCols) {
    if (!chart) return null;
    try {
      let v = chart.convertFromPixel({ xAxisIndex: 0 }, px);
      if (Array.isArray(v)) v = v[0];
      v = Math.round(Number(v));
      return Number.isFinite(v)
        ? Math.min(Math.max(0, totalCols - 1), Math.max(0, v))
        : null;
    } catch (_err) {
      return null;
    }
  }

  function disposeChart(chart) {
    if (chart && typeof chart.dispose === "function") {
      chart.dispose();
    }
    return null;
  }

  root.NVR_TELEMETRY_CHARTS = Object.freeze({
    camTokenForIndex,
    rgbToken,
    rgbaToken,
    buildBitrateChart,
    buildMiniCharts,
    buildDailyVolumeChart,
    chartX,
    chartIdx,
    disposeChart,
    THRESHOLDS: TEL.THRESHOLDS,
  });
})(typeof window !== "undefined" ? window : globalThis);
