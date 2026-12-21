/**
 * Multi-Camera DPR-Aware Canvas Timeline Renderer & Pointer/Range Engine (View 2).
 *
 * Architectural Layer: Frontend Timeline Visualization & Direct-Manipulation Engine.
 * Invariant (Guardrail G2): pointermove updates hover/preview timestamps via rAF ONLY and NEVER
 * calls <video> seek APIs; pointerup/click commits a single seek to recordings_player.js.
 */
(function attachRecordingsTimeline(root) {
  "use strict";

  const C = root.NVR_CONSTANTS;
  const TL = C.TIMELINE;

  /**
   * Read an `--rgb-*` CSS custom property from documentElement as `rgb(...)` or `rgba(...)`.
   * @param {string} cssVar
   * @param {number} [alpha=1]
   * @returns {string}
   */
  function readThemeColor(cssVar, alpha = 1) {
    try {
      const raw = getComputedStyle(document.documentElement).getPropertyValue(cssVar).trim();
      const parts = raw.split(/\s+/);
      if (parts.length === 3) {
        return alpha >= 1
          ? `rgb(${parts[0]}, ${parts[1]}, ${parts[2]})`
          : `rgba(${parts[0]}, ${parts[1]}, ${parts[2]}, ${alpha})`;
      }
    } catch (_err) {
      // Fallback for non-DOM tests.
    }
    return alpha >= 1 ? "rgb(59, 130, 246)" : `rgba(59, 130, 246, ${alpha})`;
  }

  /**
   * Build diagonal warning/live hatch CanvasPattern safely.
   * @param {CanvasRenderingContext2D} ctx
   * @param {string} strokeColor
   * @returns {CanvasPattern|null}
   */
  function buildHatchPattern(ctx, strokeColor) {
    const tile = document.createElement("canvas");
    const step = TL.HATCH_STEP_PX;
    tile.width = step;
    tile.height = step;
    const tctx = tile.getContext("2d");
    if (!tctx) return null;
    tctx.strokeStyle = strokeColor;
    tctx.lineWidth = 1.5;
    tctx.beginPath();
    tctx.moveTo(-2, step + 2);
    tctx.lineTo(step + 2, -2);
    tctx.moveTo(-2, 2);
    tctx.lineTo(2, -2);
    tctx.moveTo(step - 2, step + 2);
    tctx.lineTo(step + 2, step - 2);
    tctx.stroke();
    return ctx.createPattern(tile, "repeat");
  }

  /**
   * Convert clientX inside an element to a clamped epoch timestamp.
   * @param {DOMRect} rect
   * @param {number} clientX
   * @param {number} windowStartMs
   * @param {number} windowEndMs
   * @returns {{epochMs: number, frac: number, xPx: number}}
   */
  function pointerXToEpoch(rect, clientX, windowStartMs, windowEndMs) {
    const w = Math.max(1, rect.width || 1);
    const xPx = Math.max(0, Math.min(w, clientX - rect.left));
    const frac = xPx / w;
    const epochMs = windowStartMs + (windowEndMs - windowStartMs) * frac;
    return { epochMs, frac, xPx };
  }

  /**
   * Draw one camera's timeline lane onto its DPR-scaled <canvas>.
   * Supports active detailed clips/gaps OR lightweight coverage spans + fault underline +
   * locked top bars + animated hatched live tail + NOW marker + playhead + range selection.
   * @param {HTMLCanvasElement|null} canvas
   * @param {object} opts
   */
  function drawLaneCanvas(canvas, opts) {
    if (!canvas || typeof canvas.getContext !== "function") return;
    const rect = canvas.getBoundingClientRect();
    const width = Math.max(1, Math.floor(rect.width || canvas.clientWidth || 0));
    const height = Math.max(1, Math.floor(rect.height || canvas.clientHeight || TL.LANE_HEIGHT_NORMAL_PX));
    if (width <= 1 || height <= 1) return;

    const dpr = Math.min(3, Math.max(1, root.devicePixelRatio || 1));
    const pxW = Math.round(width * dpr);
    const pxH = Math.round(height * dpr);
    if (canvas.width !== pxW || canvas.height !== pxH) {
      canvas.width = pxW;
      canvas.height = pxH;
    }

    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);

    const winStart = Number(opts.windowStartMs);
    const winEnd = Number(opts.windowEndMs);
    const spanMs = winEnd - winStart;
    if (!Number.isFinite(spanMs) || spanMs <= 0) return;

    const toX = (ms) => ((ms - winStart) / spanMs) * width;
    const isActive = Boolean(opts.isActive);
    const filterMode = opts.filterMode || "all";
    const nowMs = Number(opts.nowMs);
    const hatchOffset = Number(opts.hatchOffset) || 0;

    // 1. Base recessed track
    ctx.fillStyle = readThemeColor("--rgb-inset", 1);
    ctx.fillRect(0, 0, width, height);

    const padY = height <= 32 ? 4 : 6;
    const barH = Math.max(8, height - padY * 2);

    // 2. Render coverage spans or detailed clips & gaps
    const spans = Array.isArray(opts.spans) ? opts.spans : [];
    const clips = Array.isArray(opts.clips) ? opts.clips : [];
    const gaps = Array.isArray(opts.gaps) ? opts.gaps : [];

    const drawRectSpan = (sMs, eMs, drawFn) => {
      if (eMs <= winStart || sMs >= winEnd) return;
      const x1 = Math.max(0, toX(sMs));
      const x2 = Math.min(width, toX(eMs));
      const w = Math.max(TL.MIN_SEGMENT_DRAW_PX, x2 - x1);
      drawFn(x1, w);
    };

    const faultHatch = buildHatchPattern(ctx, readThemeColor("--rgb-status-warn", 0.35));
    const faultStroke = readThemeColor("--rgb-status-warn", 0.92);
    const accentSolid = readThemeColor("--rgb-accent", isActive ? 0.92 : 0.62);
    const accentDim = readThemeColor("--rgb-accent", 0.24);
    const lockedFill = readThemeColor("--rgb-status-ok", isActive ? 0.85 : 0.55);
    const lockedBar = readThemeColor("--rgb-status-ok", 1);

    if (isActive && clips.length > 0) {
      for (const g of gaps) {
        if (g.category !== "fault") continue;
        const gs = Date.parse(g.start_utc);
        const ge = Date.parse(g.end_utc);
        drawRectSpan(gs, ge, (x, w) => {
          if (faultHatch) {
            ctx.fillStyle = faultHatch;
            ctx.fillRect(x, padY, w, barH);
          }
          ctx.fillStyle = faultStroke;
          ctx.fillRect(x, height - 3, w, 2);
        });
      }
      for (const c of clips) {
        const cs = Date.parse(c.trimmed_start_utc || c.start_utc);
        const ce = Date.parse(c.trimmed_end_utc || c.end_utc);
        const locked = Boolean(c.is_locked);
        drawRectSpan(cs, ce, (x, w) => {
          if (locked) {
            ctx.fillStyle = lockedFill;
            ctx.fillRect(x, padY, w, barH);
            ctx.fillStyle = lockedBar;
            ctx.fillRect(x, padY, w, 2);
          } else {
            ctx.fillStyle = filterMode === "locked" ? accentDim : accentSolid;
            ctx.fillRect(x, padY, w, barH);
          }
        });
      }
    } else {
      for (const sp of spans) {
        const ss = Date.parse(sp.start_utc);
        const se = Date.parse(sp.end_utc);
        if (sp.kind === "fault") {
          drawRectSpan(ss, se, (x, w) => {
            if (faultHatch) {
              ctx.fillStyle = faultHatch;
              ctx.fillRect(x, padY, w, barH);
            }
            ctx.fillStyle = faultStroke;
            ctx.fillRect(x, height - 3, w, 2);
          });
        } else if (sp.kind === "locked") {
          drawRectSpan(ss, se, (x, w) => {
            ctx.fillStyle = lockedFill;
            ctx.fillRect(x, padY, w, barH);
            ctx.fillStyle = lockedBar;
            ctx.fillRect(x, padY, w, 2);
          });
        } else {
          drawRectSpan(ss, se, (x, w) => {
            ctx.fillStyle = filterMode === "locked" ? accentDim : accentSolid;
            ctx.fillRect(x, padY, w, barH);
          });
        }
      }
    }

    // 3. In-progress live tail when camera is actively recording now (animated hatch)
    if (opts.isRecordingNow && Number.isFinite(nowMs) && nowMs > winStart) {
      const tailEnd = Math.min(nowMs, winEnd);
      const lastClipEnd = Number(opts.lastClosedClipEndMs);
      const tailStart = Number.isFinite(lastClipEnd) && lastClipEnd < tailEnd
        ? Math.max(winStart, Math.max(lastClipEnd, tailEnd - C.TIMELINE.DEFAULT_RANGE_HALF_SPAN_SEC * 2000))
        : Math.max(winStart, tailEnd - C.TIMELINE.DEFAULT_RANGE_HALF_SPAN_SEC * 1000);
      if (tailEnd > tailStart) {
        const x1 = toX(tailStart);
        const x2 = toX(tailEnd);
        const w = Math.max(4, x2 - x1);
        const livePat = buildHatchPattern(ctx, readThemeColor("--rgb-status-error", 0.72));
        ctx.save();
        ctx.translate(hatchOffset, 0);
        ctx.fillStyle = livePat || readThemeColor("--rgb-status-error", 0.35);
        ctx.fillRect(x1 - hatchOffset, padY, w, barH);
        ctx.restore();
      }
    }

    // 4. Range Selection overlay
    if (opts.rangeSelection && opts.rangeSelection.active && isActive) {
      const rs = Math.max(winStart, Number(opts.rangeSelection.startMs));
      const re = Math.min(winEnd, Number(opts.rangeSelection.endMs));
      if (re > rs) {
        const rx1 = toX(rs);
        const rx2 = toX(re);
        ctx.fillStyle = readThemeColor("--rgb-accent", 0.22);
        ctx.fillRect(rx1, 0, Math.max(2, rx2 - rx1), height);
        ctx.fillStyle = readThemeColor("--rgb-accent", 1);
        ctx.fillRect(rx1, 0, 2, height);
        ctx.fillRect(Math.max(0, rx2 - 2), 0, 2, height);
      }
    }

    // 5. NOW hairline marker
    if (Number.isFinite(nowMs) && nowMs >= winStart && nowMs <= winEnd) {
      const nowX = toX(nowMs);
      ctx.fillStyle = readThemeColor("--rgb-status-error", 0.85);
      ctx.fillRect(Math.round(nowX) - 0.5, 0, 1.5, height);
    }

    // 6. Active playhead vertical needle
    const playheadMs = Number(opts.playheadMs);
    if (Number.isFinite(playheadMs) && playheadMs >= winStart && playheadMs <= winEnd) {
      const px = toX(playheadMs);
      ctx.fillStyle = isActive ? "#ffffff" : "rgba(255, 255, 255, 0.45)";
      ctx.fillRect(Math.round(px) - 1, 0, 2, height);
      if (isActive) {
        ctx.fillStyle = readThemeColor("--rgb-accent", 1);
        ctx.beginPath();
        ctx.arc(Math.round(px), 4, 3.5, 0, Math.PI * 2);
        ctx.fill();
      }
    }
  }

  /**
   * Bind rAF-throttled pointer scrub & range drag onto a lane element.
   * Strictly calls onPreview(epochMs, ...) during pointermove and onCommit(epochMs, ...)
   * ONLY on pointerup (enforcing Guardrail G2 — zero aborted HTTP 206 storms).
   * @param {HTMLElement} laneEl
   * @param {{
   *   getWindow: () => {windowStartMs: number, windowEndMs: number},
   *   getRange: () => {active: boolean, startMs: number, endMs: number},
   *   onHover: (info: {epochMs: number, clientX: number, rect: DOMRect}|null) => void,
   *   onPreviewSeek: (epochMs: number) => void,
   *   onCommitSeek: (epochMs: number) => void,
   *   onPreviewRange: (startMs: number, endMs: number) => void,
   *   onCommitRange: (startMs: number, endMs: number) => void,
   * }} handlers
   * @returns {() => void} cleanup function
   */
  function attachLaneInteractions(laneEl, handlers) {
    if (!laneEl) return () => {};
    let dragMode = null; // null | "scrub" | "range-left" | "range-right" | "range-create"
    let rangeAnchorMs = 0;
    let lastEpochMs = null;
    let rafId = 0;
    let pendingEv = null;

    const processMove = () => {
      rafId = 0;
      if (!pendingEv) return;
      const ev = pendingEv;
      pendingEv = null;
      const rect = laneEl.getBoundingClientRect();
      const win = handlers.getWindow();
      const hit = pointerXToEpoch(rect, ev.clientX, win.windowStartMs, win.windowEndMs);
      lastEpochMs = hit.epochMs;

      if (dragMode === "scrub") {
        handlers.onPreviewSeek(hit.epochMs);
      } else if (dragMode === "range-left") {
        const cur = handlers.getRange();
        handlers.onPreviewRange(Math.min(hit.epochMs, cur.endMs - 5000), cur.endMs);
      } else if (dragMode === "range-right") {
        const cur = handlers.getRange();
        handlers.onPreviewRange(cur.startMs, Math.max(hit.epochMs, cur.startMs + 5000));
      } else if (dragMode === "range-create") {
        handlers.onPreviewRange(Math.min(rangeAnchorMs, hit.epochMs), Math.max(rangeAnchorMs, hit.epochMs));
      }

      handlers.onHover({ epochMs: hit.epochMs, clientX: ev.clientX, rect });
    };

    const scheduleMove = (ev) => {
      pendingEv = ev;
      if (!rafId) {
        rafId = requestAnimationFrame(processMove);
      }
    };

    const onPointerDown = (ev) => {
      if (ev.pointerType === "mouse" && ev.button !== 0) return;
      const rect = laneEl.getBoundingClientRect();
      const win = handlers.getWindow();
      const hit = pointerXToEpoch(rect, ev.clientX, win.windowStartMs, win.windowEndMs);
      lastEpochMs = hit.epochMs;

      const rng = handlers.getRange();
      if (rng && rng.active) {
        const span = win.windowEndMs - win.windowStartMs;
        const leftX = ((rng.startMs - win.windowStartMs) / span) * rect.width;
        const rightX = ((rng.endMs - win.windowStartMs) / span) * rect.width;
        if (Math.abs(hit.xPx - leftX) <= TL.HANDLE_HIT_RADIUS_PX) {
          dragMode = "range-left";
        } else if (Math.abs(hit.xPx - rightX) <= TL.HANDLE_HIT_RADIUS_PX) {
          dragMode = "range-right";
        }
      }

      if (!dragMode && ev.shiftKey) {
        dragMode = "range-create";
        rangeAnchorMs = hit.epochMs;
        handlers.onPreviewRange(hit.epochMs, hit.epochMs + 1000);
      } else if (!dragMode) {
        dragMode = "scrub";
        handlers.onPreviewSeek(hit.epochMs);
      }

      if (typeof laneEl.setPointerCapture === "function") {
        try {
          laneEl.setPointerCapture(ev.pointerId);
        } catch (_err) {
          // Ignore synthetic events without active pointer.
        }
      }
    };

    const onPointerUp = (ev) => {
      if (!dragMode) return;
      if (rafId) {
        cancelAnimationFrame(rafId);
        rafId = 0;
      }
      const rect = laneEl.getBoundingClientRect();
      const win = handlers.getWindow();
      const hit = pointerXToEpoch(rect, ev.clientX, win.windowStartMs, win.windowEndMs);
      const finalEpoch = Number.isFinite(hit.epochMs) ? hit.epochMs : lastEpochMs;
      const finishedMode = dragMode;
      dragMode = null;

      if (finishedMode === "scrub" && Number.isFinite(finalEpoch)) {
        // Strictly commit <video> seek ONLY on pointerup (Guardrail G2).
        handlers.onCommitSeek(finalEpoch);
      } else if (finishedMode && finishedMode.startsWith("range-")) {
        const rng = handlers.getRange();
        handlers.onCommitRange(rng.startMs, rng.endMs);
      }
    };

    const onPointerLeave = () => {
      if (!dragMode) {
        handlers.onHover(null);
      }
    };

    laneEl.addEventListener("pointerdown", onPointerDown);
    laneEl.addEventListener("pointermove", scheduleMove);
    laneEl.addEventListener("pointerup", onPointerUp);
    laneEl.addEventListener("pointercancel", onPointerUp);
    laneEl.addEventListener("pointerleave", onPointerLeave);

    return () => {
      if (rafId) cancelAnimationFrame(rafId);
      laneEl.removeEventListener("pointerdown", onPointerDown);
      laneEl.removeEventListener("pointermove", scheduleMove);
      laneEl.removeEventListener("pointerup", onPointerUp);
      laneEl.removeEventListener("pointercancel", onPointerUp);
      laneEl.removeEventListener("pointerleave", onPointerLeave);
    };
  }

  const MAX_SPRITE_CACHE = 24;
  /** @type {Map<string, HTMLImageElement>} */
  const _spriteCache = new Map();

  /**
   * Compute background-position and dimensions for one trickplay sprite frame.
   * @param {object|null|undefined} tp
   * @param {number} mediaTimeSec
   * @returns {{url: string, bgPos: string, w: number, h: number}|null}
   */
  function computeSpriteFrame(tp, mediaTimeSec) {
    if (!tp || !tp.url || !tp.interval_ms || !tp.cols || !tp.count || !tp.w || !tp.h) {
      return null;
    }
    const rawIdx = Math.floor((Math.max(0, Number(mediaTimeSec) || 0) * 1000) / tp.interval_ms);
    const idx = Math.max(0, Math.min(tp.count - 1, rawIdx));
    const col = idx % tp.cols;
    const row = Math.floor(idx / tp.cols);
    return {
      url: tp.url,
      bgPos: `-${col * tp.w}px -${row * tp.h}px`,
      w: tp.w,
      h: tp.h,
    };
  }

  /**
   * Preload a clip's sprite JPEG once inside a bounded LRU cache (max 24 URLs).
   * @param {string|null|undefined} url
   */
  function preloadSprite(url) {
    if (!url || typeof Image !== "function") return;
    if (_spriteCache.has(url)) {
      const existing = _spriteCache.get(url);
      _spriteCache.delete(url);
      _spriteCache.set(url, existing);
      return;
    }
    const img = new Image();
    img.src = url;
    _spriteCache.set(url, img);
    if (_spriteCache.size > MAX_SPRITE_CACHE) {
      const oldestKey = _spriteCache.keys().next().value;
      if (oldestKey !== undefined) {
        _spriteCache.delete(oldestKey);
      }
    }
  }

  root.NVR_RECORDINGS_TIMELINE = Object.freeze({
    pointerXToEpoch,
    drawLaneCanvas,
    attachLaneInteractions,
    computeSpriteFrame,
    preloadSprite,
  });
})(typeof window !== "undefined" ? window : globalThis);
