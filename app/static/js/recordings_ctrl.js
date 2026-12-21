/**
 * Recordings timeline geometry, timezone formatting, continuous playback mapping, and range math.
 *
 * Architectural Layer: Pure Frontend View Controller Helper (View 2).
 * Invariant: Zero DOM access, zero network calls, zero magic numbers (reads NVR_CONSTANTS).
 */
(function attachRecordingsController(root) {
  "use strict";

  const C = root.NVR_CONSTANTS;
  const TL = C.TIMELINE;
  const RP = C.RECORDINGS_PLAYER;
  const DAYS_IN_WEEK = 7;
  const MONTHS_IN_YEAR = 12;

  /**
   * Format a Date as YYYY-MM-DD in the given IANA timezone (fallback: UTC).
   * @param {Date} dateObj
   * @param {string} timezone
   * @returns {string}
   */
  function formatDateYmd(dateObj, timezone) {
    try {
      const parts = new Intl.DateTimeFormat("en-CA", {
        timeZone: timezone || "UTC",
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
      }).formatToParts(dateObj);
      const y = parts.find((p) => p.type === "year")?.value || "1970";
      const m = parts.find((p) => p.type === "month")?.value || "01";
      const d = parts.find((p) => p.type === "day")?.value || "01";
      return `${y}-${m}-${d}`;
    } catch (_err) {
      return dateObj.toISOString().slice(0, 10);
    }
  }

  /**
   * Return today's YYYY-MM-DD date string in the user's display timezone.
   * @param {string} timezone
   * @returns {string}
   */
  function todayInTimezone(timezone) {
    return formatDateYmd(new Date(), timezone);
  }

  /**
   * Shift a YYYY-MM-DD date string by deltaDays (handles month/year rollovers safely).
   * @param {string} dateStr
   * @param {number} deltaDays
   * @returns {string}
   */
  function shiftDateStr(dateStr, deltaDays) {
    const parsed = Date.parse(`${dateStr}T12:00:00Z`);
    if (!Number.isFinite(parsed)) {
      return todayInTimezone("UTC");
    }
    const shifted = new Date(parsed + deltaDays * TL.MS_PER_DAY);
    return shifted.toISOString().slice(0, 10);
  }

  /**
   * Shift a YYYY-MM calendar month string by deltaMonths cleanly.
   * @param {string} monthStr
   * @param {number} deltaMonths
   * @returns {string}
   */
  function shiftMonthStr(monthStr, deltaMonths) {
    const match = /^(\d{4})-(\d{2})$/.exec(String(monthStr || "").trim());
    const baseYear = match ? Number(match[1]) : Number(todayInTimezone("UTC").slice(0, 4));
    const baseMonth = match ? Number(match[2]) : Number(todayInTimezone("UTC").slice(5, 7));
    const total = baseYear * MONTHS_IN_YEAR + (baseMonth - 1) + Number(deltaMonths || 0);
    const nextYear = Math.floor(total / MONTHS_IN_YEAR);
    const nextMonth = ((total % MONTHS_IN_YEAR) + MONTHS_IN_YEAR) % MONTHS_IN_YEAR + 1;
    return `${String(nextYear).padStart(4, "0")}-${String(nextMonth).padStart(2, "0")}`;
  }

  /**
   * Compute UTC query bounds for legacy date callers (epoch ms & ISO).
   * @param {string} dateStr
   * @returns {{startUtc: string, endUtc: string, dayStartMs: number, dayEndMs: number}}
   */
  function dayBoundsUtc(dateStr) {
    const baseMs = Date.parse(`${dateStr}T00:00:00Z`);
    const safeStart = Number.isFinite(baseMs)
      ? baseMs
      : Date.parse(`${todayInTimezone("UTC")}T00:00:00Z`);
    const safeEnd = safeStart + TL.MS_PER_DAY;
    return {
      startUtc: new Date(safeStart).toISOString().replace(".000Z", "Z"),
      endUtc: new Date(safeEnd).toISOString().replace(".000Z", "Z"),
      dayStartMs: safeStart,
      dayEndMs: safeEnd,
    };
  }

  /**
   * Resolve server-canonical local-day [dayStartMs, dayEndMs] supporting 23h/24h/25h DST days.
   * @param {string|null|undefined} dayStartUtc
   * @param {string|null|undefined} dayEndUtc
   * @param {string} fallbackDateStr
   * @returns {{dayStartMs: number, dayEndMs: number}}
   */
  function resolveLocalDaySpanMs(dayStartUtc, dayEndUtc, fallbackDateStr) {
    const startMs = Date.parse(String(dayStartUtc || ""));
    const endMs = Date.parse(String(dayEndUtc || ""));
    if (Number.isFinite(startMs) && Number.isFinite(endMs) && endMs > startMs) {
      return { dayStartMs: startMs, dayEndMs: endMs };
    }
    const fb = dayBoundsUtc(fallbackDateStr);
    return { dayStartMs: fb.dayStartMs, dayEndMs: fb.dayEndMs };
  }

  /**
   * Format an ISO-8601 UTC string as HH:MM:SS in the chosen IANA timezone.
   * @param {string|null|undefined} isoUtc
   * @param {string} timezone
   * @returns {string}
   */
  function formatLocalTime(isoUtc, timezone) {
    if (!isoUtc) {
      return "--:--:--";
    }
    const ms = Date.parse(isoUtc);
    if (!Number.isFinite(ms)) {
      return "--:--:--";
    }
    try {
      return new Intl.DateTimeFormat("en-GB", {
        timeZone: timezone || "UTC",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
        hour12: false,
      }).format(new Date(ms));
    } catch (_err) {
      return new Date(ms).toISOString().slice(11, 19);
    }
  }

  /**
   * Format a timestamp in milliseconds as HH:MM in the chosen IANA timezone.
   * @param {number} epochMs
   * @param {string} timezone
   * @returns {string}
   */
  function formatLocalHourMin(epochMs, timezone) {
    if (!Number.isFinite(epochMs)) {
      return "--:--";
    }
    try {
      return new Intl.DateTimeFormat("en-GB", {
        timeZone: timezone || "UTC",
        hour: "2-digit",
        minute: "2-digit",
        hour12: false,
      }).format(new Date(epochMs));
    } catch (_err) {
      return new Date(epochMs).toISOString().slice(11, 16);
    }
  }

  /**
   * Format compact date chip label (e.g. "Dec 7") without UTC day-shift bugs.
   * @param {string} dateStr
   * @returns {string}
   */
  function formatDateChip(dateStr) {
    const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(dateStr || "").trim());
    if (!match) {
      return String(dateStr || "");
    }
    const dt = new Date(Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3]), 12, 0, 0));
    try {
      return new Intl.DateTimeFormat("en-US", {
        timeZone: "UTC",
        month: "short",
        day: "numeric",
      }).format(dt);
    } catch (_err) {
      return dateStr;
    }
  }

  /**
   * Format player top-left timestamp overlay pill in active timezone (e.g. "Dec 7, 12:41:07 AM").
   * @param {number} epochMs
   * @param {string} timezone
   * @param {boolean} [use24h=false]
   * @returns {string}
   */
  function formatOverlayTimestamp(epochMs, timezone, use24h = false) {
    if (!Number.isFinite(epochMs)) {
      return "--:--:--";
    }
    try {
      return new Intl.DateTimeFormat("en-US", {
        timeZone: timezone || "UTC",
        month: "short",
        day: "numeric",
        hour: "numeric",
        minute: "2-digit",
        second: "2-digit",
        hour12: !use24h,
      }).format(new Date(epochMs));
    } catch (_err) {
      return new Date(epochMs).toISOString().slice(0, 19).replace("T", " ");
    }
  }

  /**
   * Format YYYY-MM month title cleanly (e.g. "December 2026").
   * @param {string} monthStr
   * @returns {string}
   */
  function formatMonthTitle(monthStr) {
    const match = /^(\d{4})-(\d{2})$/.exec(String(monthStr || "").trim());
    if (!match) return String(monthStr || "");
    const dt = new Date(Date.UTC(Number(match[1]), Number(match[2]) - 1, 15, 12, 0, 0));
    try {
      return new Intl.DateTimeFormat("en-US", {
        timeZone: "UTC",
        month: "long",
        year: "numeric",
      }).format(dt);
    } catch (_err) {
      return monthStr;
    }
  }

  /**
   * Format clip duration in seconds as tabular MM:SS.
   * @param {number|null|undefined} seconds
   * @returns {string}
   */
  function formatDurationMmSs(seconds) {
    if (typeof seconds !== "number" || !Number.isFinite(seconds) || seconds < 0) {
      return "00:00";
    }
    const rounded = Math.round(seconds);
    const mins = Math.floor(rounded / C.SECONDS_PER_MINUTE);
    const secs = rounded % C.SECONDS_PER_MINUTE;
    return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
  }

  /**
   * Format a duration cleanly for summaries/modals (e.g. "14h 22m", "6m 40s", "16s").
   * @param {number|null|undefined} totalSec
   * @returns {string}
   */
  function formatDurationHuman(totalSec) {
    const sec = Math.max(0, Math.round(Number(totalSec) || 0));
    const hrs = Math.floor(sec / 3600);
    const mins = Math.floor((sec % 3600) / C.SECONDS_PER_MINUTE);
    const remSec = sec % C.SECONDS_PER_MINUTE;
    if (hrs > 0) {
      return mins > 0 ? `${hrs}h ${mins}m` : `${hrs}h`;
    }
    if (mins > 0) {
      return remSec > 0 ? `${mins}m ${remSec}s` : `${mins}m`;
    }
    return `${remSec}s`;
  }

  /**
   * Extract trimmed playback bounds and media_offset_sec from a normalized or raw clip.
   * Strictly honors Guardrail G3 (``media_offset_sec``).
   * @param {object} clip
   * @returns {{startMs: number, endMs: number, mediaOffsetSec: number, trimmedDurSec: number}|null}
   */
  function clipBoundsMs(clip) {
    if (!clip) return null;
    const startMs = Date.parse(clip.trimmed_start_utc || clip.start_utc || "");
    const endMs = Date.parse(clip.trimmed_end_utc || clip.end_utc || "");
    if (!Number.isFinite(startMs) || !Number.isFinite(endMs) || endMs <= startMs) {
      return null;
    }
    const mediaOffsetSec = Math.max(0, Number(clip.media_offset_sec) || 0);
    const trimmedDurSec = (endMs - startMs) / 1000;
    return { startMs, endMs, mediaOffsetSec, trimmedDurSec };
  }

  /**
   * Compute dynamic next-clip preload lead threshold scaled by playback speed (Guardrail G1).
   * @param {number} playbackRate
   * @returns {number}
   */
  function computePreloadLeadSec(playbackRate) {
    const rate = Math.max(0.5, Number(playbackRate) || RP.DEFAULT_SPEED);
    return Math.max(RP.PRELOAD_MIN_SEC, RP.PRELOAD_RATE_MULTIPLIER * rate);
  }

  /**
   * Map a wall-clock epochMs to an exact clip + mediaTimeSec (using media_offset_sec),
   * or identify the covering gap and next playable clip.
   * @param {Array<object>} clips
   * @param {Array<object>} gaps
   * @param {number} epochMs
   * @returns {{kind: "clip"|"gap"|"empty", clip: object|null, mediaTimeSec: number, gap: object|null, nextClip: object|null}}
   */
  function resolvePlaybackAtEpoch(clips, gaps, epochMs) {
    const list = Array.isArray(clips) ? clips : [];
    const gapList = Array.isArray(gaps) ? gaps : [];
    const target = Number(epochMs);
    if (!Number.isFinite(target) || list.length === 0) {
      return { kind: "empty", clip: null, mediaTimeSec: 0, gap: null, nextClip: null };
    }

    for (const clip of list) {
      const b = clipBoundsMs(clip);
      if (!b) continue;
      if (target >= b.startMs && target < b.endMs) {
        const deltaSec = Math.max(0, (target - b.startMs) / 1000);
        return {
          kind: "clip",
          clip,
          mediaTimeSec: b.mediaOffsetSec + deltaSec,
          gap: null,
          nextClip: null,
        };
      }
    }

    let matchedGap = null;
    for (const g of gapList) {
      const gs = Date.parse(g.start_utc || "");
      const ge = Date.parse(g.end_utc || "");
      if (Number.isFinite(gs) && Number.isFinite(ge) && target >= gs && target <= ge) {
        matchedGap = g;
        break;
      }
    }

    const nextClip = findNextClipAfter(list, target);
    return {
      kind: "gap",
      clip: null,
      mediaTimeSec: 0,
      gap: matchedGap,
      nextClip,
    };
  }

  /**
   * Return the first clip ending after ``epochMs`` (with boundary tolerance).
   * @param {Array<object>} clips
   * @param {number} epochMs
   * @returns {object|null}
   */
  function findNextClipAfter(clips, epochMs) {
    if (!Array.isArray(clips) || clips.length === 0 || !Number.isFinite(epochMs)) {
      return null;
    }
    for (const clip of clips) {
      const b = clipBoundsMs(clip);
      if (!b) continue;
      if (b.startMs >= epochMs - TL.GAP_TOLERANCE_MS) {
        return clip;
      }
    }
    return null;
  }

  /**
   * Resolve gap metadata crossed between two clips, if any.
   * @param {Array<object>} gaps
   * @param {number} prevEndMs
   * @param {number} nextStartMs
   * @returns {{gap: object|null, isFault: boolean, durationSec: number, label: string}|null}
   */
  function findGapBetween(gaps, prevEndMs, nextStartMs) {
    if (!Number.isFinite(prevEndMs) || !Number.isFinite(nextStartMs)) {
      return null;
    }
    const diffSec = (nextStartMs - prevEndMs) / 1000;
    if (diffSec < C.TIMELINE.MIN_BLOCK_WIDTH_PCT && diffSec < 1) {
      return null;
    }
    const midMs = (prevEndMs + nextStartMs) / 2;
    const matched = (gaps || []).find((g) => {
      const gs = Date.parse(g.start_utc || "");
      const ge = Date.parse(g.end_utc || "");
      return Number.isFinite(gs) && Number.isFinite(ge) && midMs >= gs - 1000 && midMs <= ge + 1000;
    });
    if (!matched && diffSec < 5) {
      return null;
    }
    return {
      gap: matched || null,
      isFault: matched ? matched.category === "fault" : diffSec >= 5,
      durationSec: matched ? Number(matched.duration_sec) || Math.round(diffSec) : Math.round(diffSec),
      label: matched && matched.label ? matched.label : "offline gap",
    };
  }

  /**
   * Compute visible timeline window [windowStartMs, windowEndMs] inside an arbitrary local day span.
   * Supports 23h/24h/25h DST days cleanly.
   * @param {number} dayStartMs
   * @param {number} dayEndMs
   * @param {number} spanMs
   * @param {number} focusMs
   * @returns {{windowStartMs: number, windowEndMs: number, spanMs: number}}
   */
  function computeTimelineWindowFromSpan(dayStartMs, dayEndMs, spanMs, focusMs) {
    const fullDayMs = Math.max(TL.MS_PER_HOUR, dayEndMs - dayStartMs);
    const clampedSpan = Math.max(TL.MIN_ZOOM_SPAN_MS, Math.min(fullDayMs, Number(spanMs) || fullDayMs));
    if (clampedSpan >= fullDayMs) {
      return { windowStartMs: dayStartMs, windowEndMs: dayEndMs, spanMs: fullDayMs };
    }
    const center = Number.isFinite(focusMs) ? focusMs : (dayStartMs + dayEndMs) / 2;
    let startMs = center - clampedSpan / 2;
    if (startMs < dayStartMs) {
      startMs = dayStartMs;
    }
    if (startMs + clampedSpan > dayEndMs) {
      startMs = dayEndMs - clampedSpan;
    }
    return {
      windowStartMs: startMs,
      windowEndMs: startMs + clampedSpan,
      spanMs: clampedSpan,
    };
  }

  /**
   * Legacy helper: Compute visible timeline window [windowStartMs, windowEndMs] inside a day for zoomHours.
   * @param {number} dayStartMs
   * @param {number} zoomHours
   * @param {number} focusHour
   * @returns {{windowStartMs: number, windowEndMs: number, zoomHours: number}}
   */
  function computeTimelineWindow(dayStartMs, zoomHours, focusHour) {
    const validZoom = TL.ZOOM_HOURS.includes(zoomHours) ? zoomHours : TL.DEFAULT_ZOOM_HOURS;
    if (validZoom >= TL.HOURS_PER_DAY) {
      return {
        windowStartMs: dayStartMs,
        windowEndMs: dayStartMs + TL.MS_PER_DAY,
        zoomHours: TL.HOURS_PER_DAY,
      };
    }
    const clampedFocus = Math.max(0, Math.min(TL.HOURS_PER_DAY, Number(focusHour) || 0));
    const half = validZoom / 2;
    let startHour = clampedFocus - half;
    if (startHour < 0) startHour = 0;
    if (startHour + validZoom > TL.HOURS_PER_DAY) {
      startHour = TL.HOURS_PER_DAY - validZoom;
    }
    const windowStartMs = dayStartMs + startHour * TL.MS_PER_HOUR;
    return {
      windowStartMs,
      windowEndMs: windowStartMs + validZoom * TL.MS_PER_HOUR,
      zoomHours: validZoom,
    };
  }

  /**
   * Generate ruler ticks across any visible [windowStartMs, windowEndMs].
   * @param {number} windowStartMs
   * @param {number} windowEndMs
   * @param {string} timezone
   * @returns {Array<{label: string, leftPct: number}>}
   */
  function buildTimelineTicksFromSpan(windowStartMs, windowEndMs, timezone) {
    const span = windowEndMs - windowStartMs;
    if (span <= 0) {
      return [];
    }
    const spanMin = span / TL.MS_PER_MINUTE;
    let count = TL.TICKS_24H;
    if (spanMin <= 20) count = TL.TICKS_15M;
    else if (spanMin <= 90) count = TL.TICKS_1H;
    else if (spanMin <= 420) count = TL.TICKS_6H;
    const ticks = [];
    for (let i = 0; i <= count; i += 1) {
      const ratio = i / count;
      const ms = windowStartMs + span * ratio;
      ticks.push({
        label: formatLocalHourMin(ms, timezone),
        leftPct: Number((ratio * 100).toFixed(2)),
      });
    }
    return ticks;
  }

  /**
   * Legacy helper: Generate evenly spaced ruler tick labels across the visible timeline window.
   * @param {number} windowStartMs
   * @param {number} windowEndMs
   * @param {number} zoomHours
   * @param {string} timezone
   * @returns {Array<{label: string, leftPct: number}>}
   */
  function buildTimelineTicks(windowStartMs, windowEndMs, zoomHours, timezone) {
    const span = windowEndMs - windowStartMs;
    if (span <= 0) return [];
    const count =
      zoomHours === 1 ? TL.TICKS_1H : zoomHours === 6 ? TL.TICKS_6H : TL.TICKS_24H;
    const ticks = [];
    for (let i = 0; i <= count; i += 1) {
      const ratio = i / count;
      const ms = windowStartMs + span * ratio;
      ticks.push({
        label: formatLocalHourMin(ms, timezone),
        leftPct: Number((ratio * 100).toFixed(2)),
      });
    }
    return ticks;
  }

  /**
   * Project one recording clip onto [0..100]% horizontal coordinates inside the active window.
   * @param {{id: string, start_utc: string, end_utc: string, stream_type: number, is_locked: boolean}} clip
   * @param {number} windowStartMs
   * @param {number} windowEndMs
   * @returns {{id: string, leftPct: number, widthPct: number, kind: string, locked: boolean, clip: object}|null}
   */
  function projectClipToTimeline(clip, windowStartMs, windowEndMs) {
    const span = windowEndMs - windowStartMs;
    if (!clip || span <= 0) return null;
    const startMs = Date.parse(clip.trimmed_start_utc || clip.start_utc);
    const endMs = Date.parse(clip.trimmed_end_utc || clip.end_utc);
    if (!Number.isFinite(startMs) || !Number.isFinite(endMs) || endMs <= windowStartMs || startMs >= windowEndMs) {
      return null;
    }
    const clampedStart = Math.max(windowStartMs, startMs);
    const clampedEnd = Math.min(windowEndMs, endMs);
    const leftPct = ((clampedStart - windowStartMs) / span) * 100;
    const rawWidth = ((clampedEnd - clampedStart) / span) * 100;
    const widthPct = Math.max(TL.MIN_BLOCK_WIDTH_PCT, Math.min(100 - leftPct, rawWidth));
    return {
      id: clip.id,
      leftPct: Number(leftPct.toFixed(3)),
      widthPct: Number(widthPct.toFixed(3)),
      kind: clip.stream_type === 0 ? "hd" : "sd",
      locked: Boolean(clip.is_locked),
      clip,
    };
  }

  /**
   * Project operational gap/pause events onto the active timeline window.
   * @param {{id: number, ts_utc: string, event_type: string, detail: string}} ev
   * @param {number} windowStartMs
   * @param {number} windowEndMs
   * @returns {{id: number, leftPct: number, kind: string, label: string, event: object}|null}
   */
  function projectEventToTimeline(ev, windowStartMs, windowEndMs) {
    const span = windowEndMs - windowStartMs;
    if (!ev || span <= 0) return null;
    const tsMs = Date.parse(ev.ts_utc);
    if (!Number.isFinite(tsMs) || tsMs < windowStartMs || tsMs > windowEndMs) {
      return null;
    }
    const leftPct = ((tsMs - windowStartMs) / span) * 100;
    const evType = String(ev.event_type || "");
    const expectedMap = C.SCHEDULE.EXPECTED_GAP_LABELS;
    let kind = "offline";
    let label = evType;
    if (Object.prototype.hasOwnProperty.call(expectedMap, evType)) {
      kind = evType === "paused_for_app" ? "paused" : "expected";
      label = expectedMap[evType];
    } else if (C.SCHEDULE.MISSED_GAP_EVENT_TYPES.includes(evType)) {
      kind = "missed";
      label = evType === "schedule_missed_busy" ? "Scheduled Missed (Busy)" : "Scheduled Missed (Offline)";
    } else if (evType.includes("usb")) {
      kind = "usb";
      label = "USB Storage Alert";
    }
    return {
      id: ev.id,
      leftPct: Number(leftPct.toFixed(3)),
      kind,
      label,
      event: ev,
    };
  }

  /**
   * Compute recording gap spans inside the visible timeline window, distinguishing deliberate
   * expected gaps from unmarked unexpected gaps.
   * @param {Array<{start_utc: string, end_utc: string}>} clips
   * @param {Array<{ts_utc: string, event_type: string, detail?: string}>} events
   * @param {number} windowStartMs
   * @param {number} windowEndMs
   * @returns {Array<{key: string, leftPct: number, widthPct: number, expected: boolean, label: string}>}
   */
  function computeTimelineGaps(clips, events, windowStartMs, windowEndMs) {
    const span = windowEndMs - windowStartMs;
    if (!Array.isArray(clips) || clips.length < 2 || span <= 0) {
      return [];
    }
    const sortedClips = clips
      .map((c) => ({ s: Date.parse(c.start_utc), e: Date.parse(c.end_utc) }))
      .filter((c) => Number.isFinite(c.s) && Number.isFinite(c.e))
      .sort((a, b) => a.s - b.s);
    const expectedEvents = (events || [])
      .filter((ev) => C.SCHEDULE.EXPECTED_GAP_EVENT_TYPES.includes(String(ev.event_type || "")))
      .map((ev) => ({ ms: Date.parse(ev.ts_utc), type: String(ev.event_type) }))
      .filter((ev) => Number.isFinite(ev.ms));

    const gaps = [];
    for (let i = 0; i < sortedClips.length - 1; i += 1) {
      const gapStart = sortedClips[i].e;
      const gapEnd = sortedClips[i + 1].s;
      if (gapEnd - gapStart < C.SCHEDULE.GAP_MIN_MS) continue;
      if (gapEnd <= windowStartMs || gapStart >= windowEndMs) continue;
      const clampedStart = Math.max(windowStartMs, gapStart);
      const clampedEnd = Math.min(windowEndMs, gapEnd);
      const leftPct = ((clampedStart - windowStartMs) / span) * 100;
      const widthPct = Math.max(TL.MIN_BLOCK_WIDTH_PCT, ((clampedEnd - clampedStart) / span) * 100);
      const matched = expectedEvents.find(
        (ev) =>
          ev.ms >= gapStart - C.SCHEDULE.GAP_EVENT_MATCH_WINDOW_MS &&
          ev.ms <= gapEnd + C.SCHEDULE.GAP_EVENT_MATCH_WINDOW_MS
      );
      gaps.push({
        key: `gap_${i}_${gapStart}`,
        leftPct: Number(leftPct.toFixed(3)),
        widthPct: Number(Math.min(100 - leftPct, widthPct).toFixed(3)),
        expected: Boolean(matched),
        label: matched
          ? C.SCHEDULE.EXPECTED_GAP_LABELS[matched.type]
          : "Unexpected recording gap",
      });
    }
    return gaps;
  }

  /**
   * Snap a user-selected [rawStartMs, rawEndMs] interval cleanly to intersecting clips.
   * @param {Array<object>} clips
   * @param {number} rawStartMs
   * @param {number} rawEndMs
   * @returns {{startMs: number, endMs: number, startUtc: string, endUtc: string, clipCount: number, unlockedCount: number, lockedCount: number, durationSec: number, totalBytes: number, clips: Array<object>}}
   */
  function snapRangeToClips(clips, rawStartMs, rawEndMs) {
    const lo = Math.min(rawStartMs, rawEndMs);
    const hi = Math.max(rawStartMs, rawEndMs);
    const matching = (clips || []).filter((c) => {
      const s = Date.parse(c.start_utc || "");
      const e = Date.parse(c.end_utc || "");
      return Number.isFinite(s) && Number.isFinite(e) && e > lo && s < hi;
    });
    if (matching.length === 0) {
      return {
        startMs: lo,
        endMs: hi,
        startUtc: new Date(lo).toISOString().replace(/\.\d{3}Z$/, "Z"),
        endUtc: new Date(hi).toISOString().replace(/\.\d{3}Z$/, "Z"),
        clipCount: 0,
        unlockedCount: 0,
        lockedCount: 0,
        durationSec: Math.max(0, (hi - lo) / 1000),
        totalBytes: 0,
        clips: [],
      };
    }
    const minS = Math.min(...matching.map((c) => Date.parse(c.start_utc)));
    const maxE = Math.max(...matching.map((c) => Date.parse(c.end_utc)));
    let lockedCount = 0;
    let totalDuration = 0;
    let totalBytes = 0;
    for (const c of matching) {
      if (c.is_locked) lockedCount += 1;
      totalDuration += Number(c.duration_sec) || 0;
      totalBytes += Number(c.size_bytes) || 0;
    }
    return {
      startMs: minS,
      endMs: maxE,
      startUtc: new Date(minS).toISOString().replace(/\.\d{3}Z$/, "Z"),
      endUtc: new Date(maxE).toISOString().replace(/\.\d{3}Z$/, "Z"),
      clipCount: matching.length,
      unlockedCount: matching.length - lockedCount,
      lockedCount,
      durationSec: Math.round(totalDuration),
      totalBytes,
      clips: matching,
    };
  }

  /**
   * Select visible lanes for 1-20+ camera scalability: active camera always pinned first,
   * <=4 cameras show all by default, 5+ default to active + 3 others, mobile defaults active-only.
   * @param {Array<object>} cameras
   * @param {Record<string, {recorded_sec?: number, fault_count?: number}>} coverageMap
   * @param {string|null} activeCameraId
   * @param {{preset?: string, customIds?: string[]}|null} pref
   * @param {boolean} isMobile
   * @returns {{visible: Array<object>, hiddenCount: number, hiddenWithFootageCount: number, isCompact: boolean}}
   */
  function selectVisibleLanes(cameras, coverageMap, activeCameraId, pref, isMobile) {
    const all = Array.isArray(cameras) ? cameras : [];
    if (all.length === 0) {
      return { visible: [], hiddenCount: 0, hiddenWithFootageCount: 0, isCompact: false };
    }
    const active = all.find((c) => c.id === activeCameraId) || all[0];
    const preset = (pref && pref.preset) || (isMobile ? "active_only" : "default");

    let selected = [];
    if (preset === "active_only") {
      selected = [active];
    } else if (preset === "all") {
      selected = [active, ...all.filter((c) => c.id !== active.id)];
    } else if (preset === "with_footage") {
      const others = all.filter(
        (c) =>
          c.id !== active.id &&
          coverageMap &&
          coverageMap[c.id] &&
          (coverageMap[c.id].recorded_sec || 0) > 0
      );
      selected = [active, ...others];
    } else if (preset === "custom" && pref && Array.isArray(pref.customIds)) {
      const idSet = new Set(pref.customIds);
      const others = all.filter((c) => c.id !== active.id && idSet.has(c.id));
      selected = [active, ...others];
    } else {
      // "default": <=4 show all, 5+ cap at MAX_DEFAULT_LANES (active + 3 others, preferring footage)
      const others = all.filter((c) => c.id !== active.id);
      if (all.length <= TL.MAX_DEFAULT_LANES) {
        selected = [active, ...others];
      } else {
        const sortedOthers = [...others].sort((a, b) => {
          const recA = (coverageMap && coverageMap[a.id] && coverageMap[a.id].recorded_sec) || 0;
          const recB = (coverageMap && coverageMap[b.id] && coverageMap[b.id].recorded_sec) || 0;
          return recB - recA;
        });
        selected = [active, ...sortedOthers.slice(0, TL.MAX_DEFAULT_LANES - 1)];
      }
    }

    const visibleSet = new Set(selected.map((c) => c.id));
    const hidden = all.filter((c) => !visibleSet.has(c.id));
    const hiddenWithFootageCount = hidden.filter(
      (c) => coverageMap && coverageMap[c.id] && (coverageMap[c.id].recorded_sec || 0) > 0
    ).length;

    return {
      visible: selected,
      hiddenCount: hidden.length,
      hiddenWithFootageCount,
      isCompact: selected.length > TL.COMPACT_LANE_THRESHOLD,
    };
  }

  /**
   * Build 42-cell Sunday-Saturday calendar grid for month YYYY-MM with footage dot markers.
   * @param {string} monthStr
   * @param {Set<string>|Array<string>} footageDays
   * @param {string} todayStr
   * @param {string} selectedDateStr
   * @returns {Array<{ymd: string, dayNum: number, inMonth: boolean, hasFootage: boolean, isToday: boolean, isSelected: boolean, isFuture: boolean}>}
   */
  function buildCalendarMonthGrid(monthStr, footageDays, todayStr, selectedDateStr) {
    const match = /^(\d{4})-(\d{2})$/.exec(String(monthStr || "").trim());
    if (!match) return [];
    const year = Number(match[1]);
    const month = Number(match[2]);
    const firstUtc = new Date(Date.UTC(year, month - 1, 1, 12, 0, 0));
    const startWeekday = firstUtc.getUTCDay(); // 0=Sun..6=Sat
    const dotSet = footageDays instanceof Set ? footageDays : new Set(footageDays || []);
    const cells = [];
    const totalCells = DAYS_IN_WEEK * 6;
    for (let i = 0; i < totalCells; i += 1) {
      const dt = new Date(Date.UTC(year, month - 1, 1 - startWeekday + i, 12, 0, 0));
      const ymd = dt.toISOString().slice(0, 10);
      cells.push({
        ymd,
        dayNum: dt.getUTCDate(),
        inMonth: ymd.startsWith(monthStr),
        hasFootage: dotSet.has(ymd),
        isToday: ymd === todayStr,
        isSelected: ymd === selectedDateStr,
        isFuture: Boolean(todayStr && ymd > todayStr),
      });
    }
    return cells;
  }

  /**
   * Step to next (+1) or previous (-1) fault gap or locked clip for keyboard shortcuts E / Shift+E.
   * @param {Array<object>} clips
   * @param {Array<object>} gaps
   * @param {"all"|"locked"|"issues"} filterMode
   * @param {number} currentMs
   * @param {number} delta
   * @returns {number|null}
   */
  function stepTargetEpoch(clips, gaps, filterMode, currentMs, delta) {
    const targets = [];
    if (filterMode === "locked") {
      for (const c of clips || []) {
        if (c.is_locked) {
          const b = clipBoundsMs(c);
          if (b) targets.push(b.startMs);
        }
      }
    } else {
      for (const g of gaps || []) {
        if (g.category === "fault") {
          const gs = Date.parse(g.start_utc || "");
          if (Number.isFinite(gs)) targets.push(gs);
        }
      }
    }
    targets.sort((a, b) => a - b);
    if (targets.length === 0) return null;
    if (delta >= 0) {
      return targets.find((t) => t > currentMs + 1000) ?? targets[0];
    }
    const rev = [...targets].reverse();
    return rev.find((t) => t < currentMs - 1000) ?? targets[targets.length - 1];
  }

  /**
   * Hit-test a normalized pointer fraction [0..1] across a camera's clips for scrub tooltips.
   * @param {Array<object>} clips
   * @param {number} windowStartMs
   * @param {number} windowEndMs
   * @param {number} fraction
   * @returns {{epochMs: number, clip: object|null}}
   */
  function hitTestTimeline(clips, windowStartMs, windowEndMs, fraction) {
    const clamped = Math.max(0, Math.min(1, Number(fraction) || 0));
    const epochMs = windowStartMs + (windowEndMs - windowStartMs) * clamped;
    const matched =
      (clips || []).find((c) => {
        const s = Date.parse(c.trimmed_start_utc || c.start_utc);
        const e = Date.parse(c.trimmed_end_utc || c.end_utc);
        return Number.isFinite(s) && Number.isFinite(e) && epochMs >= s && epochMs <= e;
      }) || null;
    return { epochMs, clip: matched };
  }

  /**
   * Resolve previous (-1) or next (+1) clip in chronological order.
   * @param {Array<{id: string}>} clips
   * @param {string|null} currentClipId
   * @param {number} delta
   * @returns {object|null}
   */
  function adjacentClip(clips, currentClipId, delta) {
    if (!Array.isArray(clips) || !currentClipId) return null;
    const idx = clips.findIndex((c) => c.id === currentClipId);
    if (idx < 0) return null;
    const nextIdx = idx + delta;
    if (nextIdx < 0 || nextIdx >= clips.length) return null;
    return clips[nextIdx];
  }

  /**
   * Parse an HH:MM string into a fractional hour [0..24] for Jump-to-Time controls.
   * @param {string} hhmm
   * @returns {number|null}
   */
  function parseJumpTimeToHour(hhmm) {
    const match = /^([01]?\d|2[0-3]):([0-5]\d)$/.exec(String(hhmm || "").trim());
    if (!match) return null;
    return Number(match[1]) + Number(match[2]) / C.SECONDS_PER_MINUTE;
  }

  root.NVR_RECORDINGS = Object.freeze({
    formatDateYmd,
    todayInTimezone,
    shiftDateStr,
    shiftMonthStr,
    dayBoundsUtc,
    resolveLocalDaySpanMs,
    formatLocalTime,
    formatLocalHourMin,
    formatDateChip,
    formatOverlayTimestamp,
    formatMonthTitle,
    formatDurationMmSs,
    formatDurationHuman,
    clipBoundsMs,
    computePreloadLeadSec,
    resolvePlaybackAtEpoch,
    findNextClipAfter,
    findGapBetween,
    computeTimelineWindowFromSpan,
    computeTimelineWindow,
    buildTimelineTicksFromSpan,
    buildTimelineTicks,
    projectClipToTimeline,
    projectEventToTimeline,
    computeTimelineGaps,
    snapRangeToClips,
    selectVisibleLanes,
    buildCalendarMonthGrid,
    stepTargetEpoch,
    hitTestTimeline,
    adjacentClip,
    parseJumpTimeToHour,
  });
})(typeof window !== "undefined" ? window : globalThis);
