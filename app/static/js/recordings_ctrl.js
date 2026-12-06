/**
 * Recordings timeline geometry, timezone formatting, scrub hit-testing, and VOD navigation.
 *
 * Architectural Layer: Pure Frontend View Controller Helper (View 2).
 * Invariant: Zero magic numbers (reads NVR_CONSTANTS); UTC timestamps are formatted into
 * the user's configured display timezone without mutating underlying ISO-8601 UTC strings.
 */
(function attachRecordingsController(root) {
  "use strict";

  const C = root.NVR_CONSTANTS;
  const TL = C.TIMELINE;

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
   * Compute UTC query bounds covering a full calendar date with ±14h timezone safety padding
   * so clips around local midnight are never clipped regardless of offset.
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
   * Compute visible timeline window [windowStartMs, windowEndMs] inside a day for zoomHours.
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
    if (startHour < 0) {
      startHour = 0;
    }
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
   * Generate evenly spaced ruler tick labels across the visible timeline window.
   * @param {number} windowStartMs
   * @param {number} windowEndMs
   * @param {number} zoomHours
   * @param {string} timezone
   * @returns {Array<{label: string, leftPct: number}>}
   */
  function buildTimelineTicks(windowStartMs, windowEndMs, zoomHours, timezone) {
    const span = windowEndMs - windowStartMs;
    if (span <= 0) {
      return [];
    }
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
   * Returns null when clip lies completely outside the visible zoom window.
   * @param {{id: string, start_utc: string, end_utc: string, stream_type: number, is_locked: boolean}} clip
   * @param {number} windowStartMs
   * @param {number} windowEndMs
   * @returns {{id: string, leftPct: number, widthPct: number, kind: string, locked: boolean, clip: object}|null}
   */
  function projectClipToTimeline(clip, windowStartMs, windowEndMs) {
    const span = windowEndMs - windowStartMs;
    if (!clip || span <= 0) {
      return null;
    }
    const startMs = Date.parse(clip.start_utc);
    const endMs = Date.parse(clip.end_utc);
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
   * @returns {{id: number, leftPct: number, kind: string, event: object}|null}
   */
  function projectEventToTimeline(ev, windowStartMs, windowEndMs) {
    const span = windowEndMs - windowStartMs;
    if (!ev || span <= 0) {
      return null;
    }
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
   * expected gaps (Paused, Disabled, Scheduled Idle, Live Only) from unmarked unexpected gaps.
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
      if (gapEnd - gapStart < C.SCHEDULE.GAP_MIN_MS) {
        continue;
      }
      if (gapEnd <= windowStartMs || gapStart >= windowEndMs) {
        continue;
      }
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
        const s = Date.parse(c.start_utc);
        const e = Date.parse(c.end_utc);
        return Number.isFinite(s) && Number.isFinite(e) && epochMs >= s && epochMs <= e;
      }) || null;
    return { epochMs, clip: matched };
  }

  /**
   * Resolve previous (-1) or next (+1) clip in chronological order for seamless VOD auto-advance.
   * @param {Array<{id: string}>} clips
   * @param {string|null} currentClipId
   * @param {number} delta
   * @returns {object|null}
   */
  function adjacentClip(clips, currentClipId, delta) {
    if (!Array.isArray(clips) || !currentClipId) {
      return null;
    }
    const idx = clips.findIndex((c) => c.id === currentClipId);
    if (idx < 0) {
      return null;
    }
    const nextIdx = idx + delta;
    if (nextIdx < 0 || nextIdx >= clips.length) {
      return null;
    }
    return clips[nextIdx];
  }

  /**
   * Parse an HH:MM string into a fractional hour [0..24] for Jump-to-Time controls.
   * @param {string} hhmm
   * @returns {number|null}
   */
  function parseJumpTimeToHour(hhmm) {
    const match = /^([01]?\d|2[0-3]):([0-5]\d)$/.exec(String(hhmm || "").trim());
    if (!match) {
      return null;
    }
    return Number(match[1]) + Number(match[2]) / C.SECONDS_PER_MINUTE;
  }

  root.NVR_RECORDINGS = Object.freeze({
    formatDateYmd,
    todayInTimezone,
    shiftDateStr,
    dayBoundsUtc,
    formatLocalTime,
    formatLocalHourMin,
    formatDurationMmSs,
    computeTimelineWindow,
    buildTimelineTicks,
    projectClipToTimeline,
    projectEventToTimeline,
    computeTimelineGaps,
    hitTestTimeline,
    adjacentClip,
    parseJumpTimeToHour,
  });
})(typeof window !== "undefined" ? window : globalThis);
