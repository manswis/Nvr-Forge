/**
 * Per-device Live Widget grid layout state & persistence (localStorage["nvr_live_layout_v1"]).
 *
 * Architectural Layer: Pure Presentation State Store.
 * Invariant: Newly added cameras default to { visible: true, span: "standard" };
 * deleted cameras are pruned cleanly; invalid localStorage payloads degrade safely.
 */
(function attachLayoutStore(root) {
  "use strict";

  const C = root.NVR_CONSTANTS;
  const VALID_SPANS = new Set(C.WIDGET_SPAN_ORDER);

  /**
   * Load raw layout JSON from localStorage safely.
   * @returns {{order: string[], widgets: Record<string, {visible: boolean, span: string}>}|null}
   */
  function loadRawLayout() {
    try {
      const raw = root.localStorage.getItem(C.STORAGE_KEYS.LIVE_LAYOUT);
      if (!raw) {
        return null;
      }
      const parsed = JSON.parse(raw);
      if (!parsed || typeof parsed !== "object") {
        return null;
      }
      return parsed;
    } catch (_err) {
      return null;
    }
  }

  /**
   * Persist reconciled widget layout to localStorage.
   * @param {{order: string[], widgets: Record<string, {visible: boolean, span: string}>}} layout
   */
  function saveLayout(layout) {
    try {
      root.localStorage.setItem(C.STORAGE_KEYS.LIVE_LAYOUT, JSON.stringify(layout));
    } catch (_err) {
      // Ignore private-browsing quota failures.
    }
  }

  /**
   * Reconcile persisted layout against live camera IDs (auto-append new, prune deleted).
   * @param {{order?: string[], widgets?: Record<string, {visible?: boolean, span?: string}>}|null} saved
   * @param {Array<{id: string}>} cameras
   * @returns {{order: string[], widgets: Record<string, {visible: boolean, span: string}>}}
   */
  function reconcileLayout(saved, cameras) {
    const camIds = cameras.map((c) => String(c.id));
    const camSet = new Set(camIds);
    const savedOrder = Array.isArray(saved && saved.order) ? saved.order : [];
    const savedWidgets = saved && typeof saved.widgets === "object" && saved.widgets ? saved.widgets : {};

    const order = [];
    const seen = new Set();
    for (const id of savedOrder) {
      const key = String(id);
      if (camSet.has(key) && !seen.has(key)) {
        order.push(key);
        seen.add(key);
      }
    }
    for (const id of camIds) {
      if (!seen.has(id)) {
        order.push(id);
        seen.add(id);
      }
    }

    const widgets = {};
    for (const id of order) {
      const prev = savedWidgets[id];
      const span = prev && VALID_SPANS.has(prev.span) ? prev.span : C.WIDGET_SPANS.STANDARD;
      const visible = prev && typeof prev.visible === "boolean" ? prev.visible : true;
      widgets[id] = { visible, span };
    }
    const mode =
      saved && (saved.mode === C.LIVE_GRID.MODE_AUTO || saved.mode === C.LIVE_GRID.MODE_MANUAL)
        ? saved.mode
        : C.LIVE_GRID.MODE_AUTO;
    return { mode, order, widgets };
  }

  /**
   * Cycle desktop span standard -> wide -> compact -> standard.
   * @param {string} currentSpan
   * @returns {string}
   */
  function cycleWidgetSpan(currentSpan) {
    return C.WIDGET_SPAN_CYCLE[currentSpan] || C.WIDGET_SPANS.STANDARD;
  }

  /**
   * Snap desktop widget span based on horizontal drag delta in pixels.
   * @param {string} startSpan
   * @param {number} deltaX
   * @returns {string}
   */
  function snapSpanFromDelta(startSpan, deltaX) {
    const idx = C.WIDGET_SPAN_ORDER.indexOf(startSpan);
    const baseIdx = idx >= 0 ? idx : 1;
    const steps = Math.trunc(deltaX / C.RESIZE_DRAG_THRESHOLD_PX);
    const nextIdx = Math.max(0, Math.min(C.WIDGET_SPAN_ORDER.length - 1, baseIdx + steps));
    return C.WIDGET_SPAN_ORDER[nextIdx];
  }

  /**
   * Reorder one camera ID up (-1) or down (+1) inside order array safely.
   * @param {string[]} order
   * @param {string} camId
   * @param {number} delta
   * @returns {string[]}
   */
  function moveWidget(order, camId, delta) {
    const next = order.slice();
    const idx = next.indexOf(camId);
    if (idx < 0) {
      return next;
    }
    const target = idx + delta;
    if (target < 0 || target >= next.length) {
      return next;
    }
    const tmp = next[target];
    next[target] = next[idx];
    next[idx] = tmp;
    return next;
  }

  /**
   * Move ``sourceId`` to the position of ``targetId`` cleanly for drag-and-drop reordering.
   * @param {string[]} order
   * @param {string} sourceId
   * @param {string} targetId
   * @returns {string[]}
   */
  function moveWidgetToTarget(order, sourceId, targetId) {
    const next = order.slice();
    const fromIdx = next.indexOf(sourceId);
    const toIdx = next.indexOf(targetId);
    if (fromIdx < 0 || toIdx < 0 || fromIdx === toIdx) {
      return next;
    }
    next.splice(fromIdx, 1);
    next.splice(toIdx, 0, sourceId);
    return next;
  }

  /**
   * Return fresh default layout with every camera visible at standard span.
   * @param {Array<{id: string}>} cameras
   * @returns {{order: string[], widgets: Record<string, {visible: boolean, span: string}>}}
   */
  function resetLayout(cameras) {
    return reconcileLayout(null, cameras);
  }

  /**
   * Determine whether a live tile's overlay chrome must stay pinned instead of auto-hiding.
   * Chrome stays visible during paused, fault, offline, busy, disabled, or open-popover states.
   * @param {{visualState?: string, recordingState?: string, hasOpenOverlay?: boolean, isPaused?: boolean}} ctx
   * @returns {boolean}
   */
  function shouldPinTileChrome(ctx) {
    if (!ctx) return false;
    if (ctx.isPaused || ctx.hasOpenOverlay) return true;
    const pinnedVisual = (C.LIVE_TILE && C.LIVE_TILE.PINNED_VISUAL_STATES) || [];
    const pinnedRec = (C.LIVE_TILE && C.LIVE_TILE.PINNED_RECORDING_STATES) || [];
    if (ctx.visualState && pinnedVisual.includes(ctx.visualState)) return true;
    if (ctx.recordingState && pinnedRec.includes(ctx.recordingState)) return true;
    return false;
  }

  /**
   * Build structured read-only details rows for the live tile Details (i) popover.
   * @param {{networkScope?: string, sessionDataLabel?: string, streamLabel?: string, hdRevertLabel?: string, recordingModeLabel?: string, statusLabel?: string}} info
   * @returns {Array<{key: string, label: string, value: string}>}
   */
  function buildTileDetailsSummary(info) {
    const src = info || {};
    const rows = [
      {
        key: "network",
        label: "Network",
        value: src.networkScope === "wan_4g" ? "4G LTE" : "Local LAN",
      },
      {
        key: "session_data",
        label: "Session received",
        value: src.sessionDataLabel || "0 B",
      },
      {
        key: "stream",
        label: "Stream",
        value: src.hdRevertLabel ? `${src.streamLabel || "HD"} (${src.hdRevertLabel})` : (src.streamLabel || "Sub SD"),
      },
      {
        key: "recording",
        label: "Recording",
        value: src.recordingModeLabel || "24/7",
      },
      {
        key: "status",
        label: "Connection",
        value: src.statusLabel || "Connecting",
      },
    ];
    return rows;
  }

  root.NVR_LAYOUT = Object.freeze({
    loadRawLayout,
    saveLayout,
    reconcileLayout,
    cycleWidgetSpan,
    snapSpanFromDelta,
    moveWidget,
    moveWidgetToTarget,
    resetLayout,
    shouldPinTileChrome,
    buildTileDetailsSummary,
  });
})(typeof window !== "undefined" ? window : globalThis);
