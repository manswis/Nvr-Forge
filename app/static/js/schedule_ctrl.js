/**
 * Pure schedule display formatter and 24-hour coverage bar projector (Phase R4a).
 *
 * Architectural Layer: Pure Frontend View Helper.
 * Invariant: Zero duplicated overlap validation logic — authoritative schedule validation
 * is delegated to backend ``POST /api/cameras/validate-schedule``. Zero magic numbers.
 */
(function attachScheduleController(root) {
  "use strict";

  const C = root.NVR_CONSTANTS;
  const S = C.SCHEDULE;

  /**
   * Detect whether the user's browser locale prefers 24-hour clock display.
   * @returns {boolean}
   */
  function detect24HourLocale() {
    try {
      const opts = new Intl.DateTimeFormat(undefined, { hour: "numeric" }).resolvedOptions();
      return opts.hourCycle === "h23" || opts.hourCycle === "h24" || opts.hour12 === false;
    } catch (_err) {
      return false;
    }
  }

  /**
   * Format minute-of-day offset (0..1440) as crisp 12-hour or 24-hour label.
   * @param {number} minutes
   * @param {boolean} [use24h]
   * @param {boolean} [isEnd]
   * @returns {string}
   */
  function formatMinutes(minutes, use24h = false, isEnd = false) {
    const num = Number(minutes);
    if (!Number.isFinite(num)) {
      return "--:--";
    }
    if (isEnd && num === S.MINUTES_PER_DAY) {
      return use24h ? "24:00" : "12:00 AM";
    }
    const norm = ((Math.round(num) % S.MINUTES_PER_DAY) + S.MINUTES_PER_DAY) % S.MINUTES_PER_DAY;
    const hour24 = Math.floor(norm / S.MINUTES_PER_HOUR);
    const min = norm % S.MINUTES_PER_HOUR;
    if (use24h) {
      return `${String(hour24).padStart(2, "0")}:${String(min).padStart(2, "0")}`;
    }
    const period = hour24 < S.NOON_HOUR ? "AM" : "PM";
    const hour12 = hour24 % S.NOON_HOUR || S.NOON_HOUR;
    return `${String(hour12).padStart(2, "0")}:${String(min).padStart(2, "0")} ${period}`;
  }

  /**
   * Return true when an interval wraps past midnight into the following weekday.
   * @param {{start_min: number, end_min: number}|null|undefined} interval
   * @returns {boolean}
   */
  function isOvernightInterval(interval) {
    if (!interval) {
      return false;
    }
    return Number(interval.start_min) > Number(interval.end_min);
  }

  /**
   * Format a human-readable interval range label (appending ``(+1d)`` when overnight).
   * @param {{start_min: number, end_min: number}} interval
   * @param {boolean} [use24h]
   * @returns {string}
   */
  function formatIntervalRange(interval, use24h = false) {
    if (!interval) {
      return "";
    }
    const startLbl = formatMinutes(interval.start_min, use24h, false);
    const endLbl = formatMinutes(interval.end_min, use24h, true);
    const suffix = isOvernightInterval(interval) ? " (+1d)" : "";
    return `${startLbl} – ${endLbl}${suffix}`;
  }

  /**
   * Build the 5-minute aligned time options list for Start (0..1435) or End (5..1440).
   * @param {boolean} [use24h]
   * @param {boolean} [isEnd]
   * @returns {Array<{value: number, label: string}>}
   */
  function build5MinTimeOptions(use24h = false, isEnd = false) {
    const startVal = isEnd ? S.SLOT_MIN : 0;
    const endVal = isEnd ? S.MINUTES_PER_DAY : S.MINUTES_PER_DAY - S.SLOT_MIN;
    const out = [];
    for (let m = startVal; m <= endVal; m += S.SLOT_MIN) {
      out.push({ value: m, label: formatMinutes(m, use24h, isEnd) });
    }
    return out;
  }

  /**
   * Construct a fresh unsaved default interval (09:00 AM - 05:00 PM, Every Day) with unique ID.
   * @param {Array<{id?: string}>} [existing]
   * @returns {{id: string, start_min: number, end_min: number, days: number[], kind: string}}
   */
  function buildDefaultInterval(existing = []) {
    const used = new Set((existing || []).map((item) => String(item.id || "")));
    let seq = (existing || []).length + 1;
    while (used.has(`sch_${String(seq).padStart(2, "0")}`)) {
      seq += 1;
    }
    return {
      id: `sch_${String(seq).padStart(2, "0")}`,
      start_min: S.DEFAULT_START_MIN,
      end_min: S.DEFAULT_END_MIN,
      days: Array.from(S.DEFAULT_DAYS),
      kind: S.DEFAULT_KIND,
    };
  }

  /**
   * Project schedule intervals onto [0..100]% spans for one weekday's 24-hour coverage bar,
   * splitting overnight (+1d) spans cleanly across ``dayIndex`` and ``(dayIndex + 1) % 7``.
   * @param {Array<{id: string, start_min: number, end_min: number, days: number[]}>} intervals
   * @param {number} dayIndex
   * @returns {Array<{key: string, leftPct: number, widthPct: number, overnight: boolean}>}
   */
  function projectDayCoverageSegments(intervals, dayIndex) {
    const day = Number(dayIndex);
    const prevDay = (day + S.WEEKDAYS.length - 1) % S.WEEKDAYS.length;
    const segments = [];
    for (const item of intervals || []) {
      const days = Array.isArray(item.days) ? item.days : [];
      const start = Number(item.start_min);
      const end = Number(item.end_min);
      if (!Number.isFinite(start) || !Number.isFinite(end) || start === end) {
        continue;
      }
      if (start < end) {
        if (days.includes(day)) {
          segments.push({
            key: `${item.id}_${day}`,
            leftPct: Number(((start / S.MINUTES_PER_DAY) * 100).toFixed(2)),
            widthPct: Number((((end - start) / S.MINUTES_PER_DAY) * 100).toFixed(2)),
            overnight: false,
          });
        }
      } else {
        if (days.includes(day)) {
          segments.push({
            key: `${item.id}_${day}_head`,
            leftPct: Number(((start / S.MINUTES_PER_DAY) * 100).toFixed(2)),
            widthPct: Number((((S.MINUTES_PER_DAY - start) / S.MINUTES_PER_DAY) * 100).toFixed(2)),
            overnight: true,
          });
        }
        if (days.includes(prevDay) && end > 0) {
          segments.push({
            key: `${item.id}_${day}_tail`,
            leftPct: 0,
            widthPct: Number(((end / S.MINUTES_PER_DAY) * 100).toFixed(2)),
            overnight: true,
          });
        }
      }
    }
    return segments;
  }

  /**
   * Format ``next_transition_utc`` concisely in camera timezone for Live View scheduled pill.
   * @param {string|null|undefined} isoUtc
   * @param {string} timezone
   * @param {boolean} [use24h]
   * @returns {string}
   */
  function formatNextTransitionLabel(isoUtc, timezone, use24h = false) {
    if (!isoUtc) {
      return "";
    }
    const ms = Date.parse(isoUtc);
    if (!Number.isFinite(ms)) {
      return "";
    }
    try {
      const dt = new Date(ms);
      const tz = timezone || "UTC";
      const nowDay = new Intl.DateTimeFormat("en-CA", {
        timeZone: tz,
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
      }).format(new Date());
      const targetDay = new Intl.DateTimeFormat("en-CA", {
        timeZone: tz,
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
      }).format(dt);
      const timeStr = new Intl.DateTimeFormat(undefined, {
        timeZone: tz,
        hour: "2-digit",
        minute: "2-digit",
        hour12: !use24h,
      }).format(dt);
      if (nowDay === targetDay) {
        return timeStr;
      }
      const weekday = new Intl.DateTimeFormat("en-US", {
        timeZone: tz,
        weekday: "short",
      }).format(dt);
      return `${weekday} ${timeStr}`;
    } catch (_err) {
      return new Date(ms).toISOString().slice(11, 16) + " UTC";
    }
  }

  /**
   * Serialize draft schedule rows cleanly for backend validation and PATCH API payloads.
   * @param {Array<{id: string, start_min: number, end_min: number, days: number[], kind?: string}>} intervals
   * @returns {Array<{id: string, start_min: number, end_min: number, days: number[], kind: string}>}
   */
  function serializeIntervalsForApi(intervals) {
    return (intervals || []).map((item, idx) => ({
      id: String(item.id || `sch_${String(idx + 1).padStart(2, "0")}`),
      start_min: Number(item.start_min),
      end_min: Number(item.end_min),
      days: Array.from(new Set((item.days || []).map((d) => Number(d)))).sort((a, b) => a - b),
      kind: String(item.kind || S.DEFAULT_KIND),
    }));
  }

  /**
   * Return human label for a recording mode enum value.
   * @param {string} mode
   * @returns {string}
   */
  function modeLabel(mode) {
    const found = C.RECORDING_MODES.find((m) => m.id === mode);
    return found ? found.label : "24/7";
  }

  root.NVR_SCHEDULE = Object.freeze({
    detect24HourLocale,
    formatMinutes,
    isOvernightInterval,
    formatIntervalRange,
    build5MinTimeOptions,
    buildDefaultInterval,
    projectDayCoverageSegments,
    formatNextTransitionLabel,
    serializeIntervalsForApi,
    modeLabel,
  });
})(typeof window !== "undefined" ? window : globalThis);
