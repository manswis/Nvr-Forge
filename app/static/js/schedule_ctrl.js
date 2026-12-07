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
   * Convert 12-hour clock (1..12) + period ("AM"|"PM") into 24-hour clock (0..23).
   * @param {number} hour12
   * @param {"AM"|"PM"} period
   * @returns {number}
   */
  function hour12To24(hour12, period) {
    const h = Number(hour12) % S.NOON_HOUR;
    return period === "PM" ? h + S.NOON_HOUR : h;
  }

  /**
   * Decompose minute-of-day offset (0..1440) into snapped 5-minute picker coordinates.
   * @param {number} minutes
   * @param {boolean} [isEnd]
   * @returns {{hour24: number, hour12: number, minute: number, period: "AM"|"PM", isEndOfDay: boolean}}
   */
  function decomposeMinutes(minutes, isEnd = false) {
    const num = Number(minutes);
    if (!Number.isFinite(num)) {
      const defH = Math.floor(S.DEFAULT_START_MIN / S.MINUTES_PER_HOUR);
      return { hour24: defH, hour12: defH, minute: 0, period: "AM", isEndOfDay: false };
    }
    if (isEnd && num === S.MINUTES_PER_DAY) {
      return { hour24: 0, hour12: S.NOON_HOUR, minute: 0, period: "AM", isEndOfDay: true };
    }
    const clamped = Math.max(0, Math.min(S.MINUTES_PER_DAY - S.SLOT_MIN, Math.round(num)));
    const snapped = Math.floor(clamped / S.SLOT_MIN) * S.SLOT_MIN;
    const hour24 = Math.floor(snapped / S.MINUTES_PER_HOUR);
    const minute = snapped % S.MINUTES_PER_HOUR;
    const period = hour24 < S.NOON_HOUR ? "AM" : "PM";
    const hour12 = hour24 % S.NOON_HOUR || S.NOON_HOUR;
    return { hour24, hour12, minute, period, isEndOfDay: false };
  }

  /**
   * Compose 24-hour + 5-minute offset into backend minute-of-day value (0..1435 or 5..1440).
   * Maps 00:00 on an End picker cleanly to 1440 (End of Day / 24:00).
   * @param {number} hour24
   * @param {number} minute
   * @param {boolean} [isEnd]
   * @returns {number}
   */
  function composeMinutes(hour24, minute, isEnd = false) {
    const maxHour = S.HOURS_24.length - 1;
    const safeH = Math.max(0, Math.min(maxHour, Math.floor(Number(hour24) || 0)));
    const safeM = Math.max(
      0,
      Math.min(S.MINUTES_PER_HOUR - S.SLOT_MIN, Math.floor((Number(minute) || 0) / S.SLOT_MIN) * S.SLOT_MIN)
    );
    const total = safeH * S.MINUTES_PER_HOUR + safeM;
    if (isEnd && total === 0) {
      return S.MINUTES_PER_DAY;
    }
    return total;
  }

  /**
   * Match a rule's active weekday array against built-in presets (Every Day / Weekdays / Weekends).
   * @param {number[]} days
   * @returns {"everyday"|"weekdays"|"weekends"|"custom"}
   */
  function matchDayPreset(days) {
    const sorted = Array.from(new Set((days || []).map((d) => Number(d)))).sort((a, b) => a - b);
    const key = sorted.join(",");
    for (const preset of S.DAY_PRESETS) {
      if (preset.days.join(",") === key) {
        return preset.id;
      }
    }
    return "custom";
  }

  /**
   * Lightweight helper checking whether two time-of-day windows intersect on any minute.
   * Authoritative cross-day validation always runs on backend POST /api/cameras/validate-schedule.
   * @param {number} aStart
   * @param {number} aEnd
   * @param {number} bStart
   * @param {number} bEnd
   * @returns {boolean}
   */
  function _rangesTouch(aStart, aEnd, bStart, bEnd) {
    const expand = (s, e) => (s < e ? [[s, e]] : [[s, S.MINUTES_PER_DAY], [0, e]]);
    for (const [s1, e1] of expand(aStart, aEnd)) {
      for (const [s2, e2] of expand(bStart, bEnd)) {
        if (s1 < e2 && s2 < e1) {
          return true;
        }
      }
    }
    return false;
  }

  /**
   * Construct a smart non-overlapping default interval for "+ Add Interval" UX polish.
   * @param {Array<{id?: string, start_min: number, end_min: number}>} [existing]
   * @returns {{id: string, start_min: number, end_min: number, days: number[], kind: string}}
   */
  function buildSmartNextInterval(existing = []) {
    const base = buildDefaultInterval(existing);
    const list = existing || [];
    for (const cand of S.FALLBACK_INTERVAL_CANDIDATES) {
      const collides = list.some((item) =>
        _rangesTouch(cand.start_min, cand.end_min, Number(item.start_min), Number(item.end_min))
      );
      if (!collides) {
        return Object.assign({}, base, {
          start_min: cand.start_min,
          end_min: cand.end_min,
        });
      }
    }
    return base;
  }

  /**
   * Build the complete 7-row read-only Weekly Overview matrix across Mon..Sun.
   * @param {Array<{id: string, start_min: number, end_min: number, days: number[]}>} intervals
   * @returns {Array<{id: number, label: string, segments: Array<{key: string, leftPct: number, widthPct: number, overnight: boolean}>}>}
   */
  function buildWeeklyMatrix(intervals) {
    return S.WEEKDAYS.map((wd) => ({
      id: wd.id,
      label: wd.label,
      segments: projectDayCoverageSegments(intervals, wd.id),
    }));
  }

  /**
   * Format a sorted list of weekday indices (0=Mon..6=Sun) into a concise human range.
   * @param {number[]} days
   * @returns {string}
   */
  function _formatCollapsedDayLabel(days) {
    const key = days.join(",");
    if (days.length === S.WEEKDAYS.length) return "Every day";
    if (key === "0,1,2,3,4") return "Mon – Fri";
    if (key === "5,6") return "Sat – Sun";
    return days
      .map((d) => {
        const found = S.WEEKDAYS.find((w) => w.id === d);
        return found ? found.label : String(d);
      })
      .join(", ");
  }

  /**
   * Collapse identical weekdays into unified summary rows (1 row when uniform, grouped when mixed).
   * @param {Array<{id: string, start_min: number, end_min: number, days: number[]}>} intervals
   * @param {boolean} [use24h]
   * @returns {Array<{key: string, dayLabel: string, summaryText: string, segments: Array<{key: string, leftPct: number, widthPct: number, overnight: boolean}>}>}
   */
  function buildCollapsedScheduleGroups(intervals, use24h = false) {
    const dayBuckets = new Map();
    for (const wd of S.WEEKDAYS) {
      const segs = projectDayCoverageSegments(intervals, wd.id);
      const dayIntervals = (intervals || [])
        .filter((iv) => Array.isArray(iv.days) && iv.days.includes(wd.id))
        .sort((a, b) => Number(a.start_min) - Number(b.start_min));
      const sig = segs.map((s) => `${s.leftPct}:${s.widthPct}`).join("|");
      if (!dayBuckets.has(sig)) {
        dayBuckets.set(sig, {
          days: [],
          segments: segs,
          intervals: dayIntervals,
        });
      }
      dayBuckets.get(sig).days.push(wd.id);
    }

    const out = [];
    for (const [sig, entry] of dayBuckets.entries()) {
      const summaryText =
        entry.intervals.length > 0
          ? entry.intervals.map((iv) => formatIntervalRange(iv, use24h)).join(", ")
          : entry.segments.length > 0
            ? "Overnight carryover"
            : "Off";
      out.push({
        key: `${entry.days.join("-")}_${sig}`,
        dayLabel: _formatCollapsedDayLabel(entry.days),
        summaryText,
        segments: entry.segments,
      });
    }
    return out;
  }

  /**
   * Return sorted list of all supported IANA timezone identifiers (always includes UTC + extraTz).
   * @param {string|null|undefined} [extraTz]
   * @returns {string[]}
   */
  function listAllTimezones(extraTz = null) {
    let raw = [];
    try {
      if (typeof Intl !== "undefined" && typeof Intl.supportedValuesOf === "function") {
        raw = Intl.supportedValuesOf("timeZone");
      }
    } catch (_err) {
      raw = [];
    }
    const set = new Set(raw && raw.length > 0 ? raw : C.FALLBACK_TIMEZONES);
    set.add("UTC");
    if (extraTz && typeof extraTz === "string" && extraTz.trim()) {
      set.add(extraTz.trim());
    }
    return Array.from(set).sort((a, b) => (a === "UTC" ? -1 : b === "UTC" ? 1 : a.localeCompare(b)));
  }

  /**
   * Format live clock "Now: HH:MM" in the target camera timezone.
   * @param {string} timezone
   * @param {number} [nowMs]
   * @param {boolean} [use24h]
   * @returns {string}
   */
  function formatCurrentTimeInTimezone(timezone, nowMs = Date.now(), use24h = false) {
    const dt = new Date(Number.isFinite(nowMs) ? nowMs : Date.now());
    try {
      return new Intl.DateTimeFormat(undefined, {
        timeZone: timezone || "UTC",
        hour: "numeric",
        minute: "2-digit",
        hour12: !use24h,
      }).format(dt);
    } catch (_err) {
      return dt.toISOString().slice(11, 16) + " UTC";
    }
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
    hour12To24,
    decomposeMinutes,
    composeMinutes,
    matchDayPreset,
    build5MinTimeOptions,
    buildDefaultInterval,
    buildSmartNextInterval,
    projectDayCoverageSegments,
    buildWeeklyMatrix,
    buildCollapsedScheduleGroups,
    listAllTimezones,
    formatCurrentTimeInTimezone,
    formatNextTransitionLabel,
    serializeIntervalsForApi,
    modeLabel,
  });
})(typeof window !== "undefined" ? window : globalThis);
