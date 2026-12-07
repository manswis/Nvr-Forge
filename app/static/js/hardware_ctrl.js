/**
 * Pure Tab 2 (Camera Hardware) state projection, diffing, partial-failure, and 409-stale merge logic.
 *
 * Architectural Layer: Pure Frontend View Controller Helper (View 4, Tab 2).
 * Invariant: Zero DOM or network calls; backend HardwareStateResponse DTO is the sole authority
 * for field writability, allowed values, apply modes, and available actions.
 */
(function attachHardwareController(root) {
  "use strict";

  const C = root.NVR_CONSTANTS;

  /**
   * Return an empty Tab 2 state object before a camera DTO is loaded.
   * @returns {Record<string, any>}
   */
  function createEmptyState() {
    return {
      dto: null,
      draftValues: {},
      baselineValues: {},
      fieldStatuses: {},
      staleConflicts: {},
      pendingRebootFields: {},
      rebootVerifications: [],
      syncTimeResult: null,
      busyRetryAfterSec: 0,
      rawInspectSelected: C.HARDWARE.RAW_INSPECT_DEFAULT_SECTIONS.slice(),
      rawInspectOutput: "",
      rawInspectBusy: false,
      syncTimeBusy: false,
      rebootConfirmOpen: false,
    };
  }

  /**
   * Deep-compare scalar hardware values without conflating bool/number/string types.
   * @param {any} a
   * @param {any} b
   * @returns {boolean}
   */
  function valuesEqual(a, b) {
    if (a === b) return true;
    if (a === null || b === null || a === undefined || b === undefined) {
      return a == null && b == null;
    }
    if (typeof a === "boolean" || typeof b === "boolean") {
      return typeof a === "boolean" && typeof b === "boolean" && a === b;
    }
    return false;
  }

  /**
   * Coerce a control input value into the strict primitive type expected by the backend HwField DTO.
   * @param {{allowed?: {kind?: string, min?: number, max?: number, values?: Array<any>}|null}} field
   * @param {any} rawValue
   * @returns {any}
   */
  function coerceFieldValue(field, rawValue) {
    if (rawValue === null || rawValue === undefined) {
      return rawValue;
    }
    const allowed = field && field.allowed;
    if (!allowed || typeof allowed !== "object") {
      return rawValue;
    }
    if (allowed.kind === "bool") {
      return Boolean(rawValue);
    }
    if (allowed.kind === "range") {
      const parsed = Number(rawValue);
      if (!Number.isFinite(parsed)) return Number(allowed.min || 0);
      const minVal = typeof allowed.min === "number" ? allowed.min : 0;
      const maxVal = typeof allowed.max === "number" ? allowed.max : 100;
      return Math.max(minVal, Math.min(maxVal, Math.round(parsed)));
    }
    if (allowed.kind === "enum" && Array.isArray(allowed.values)) {
      const hasNumeric = allowed.values.some((v) => typeof v === "number");
      if (hasNumeric && typeof rawValue === "string" && rawValue.trim() !== "") {
        const num = Number(rawValue);
        if (Number.isFinite(num) && allowed.values.includes(num)) {
          return num;
        }
      }
    }
    return rawValue;
  }

  /**
   * Hydrate Tab 2 baseline and draft value maps directly from a backend HardwareStateResponse DTO.
   * @param {object|null|undefined} dto
   * @returns {{baselineValues: Record<string, any>, draftValues: Record<string, any>, pendingRebootFields: Record<string, any>, rebootVerifications: Array<object>}}
   */
  function hydrateFromDto(dto) {
    const baselineValues = {};
    const draftValues = {};
    const fields = dto && Array.isArray(dto.fields) ? dto.fields : [];
    for (const field of fields) {
      if (!field || typeof field.key !== "string") continue;
      baselineValues[field.key] = field.value;
      draftValues[field.key] = field.value;
    }
    const pendingRebootFields =
      dto && dto.pending_reboot_fields && typeof dto.pending_reboot_fields === "object"
        ? Object.assign({}, dto.pending_reboot_fields)
        : {};
    const rebootVerifications =
      dto && Array.isArray(dto.reboot_verifications) ? dto.reboot_verifications.slice() : [];
    return {
      baselineValues,
      draftValues,
      pendingRebootFields,
      rebootVerifications,
    };
  }

  /**
   * Return whether a single backend field descriptor can be edited by the current user.
   * @param {object|null|undefined} dto
   * @param {object|null|undefined} field
   * @param {boolean} isAdmin
   * @returns {boolean}
   */
  function isFieldEditable(dto, field, isAdmin) {
    if (!isAdmin || !dto || dto.never_probed || !dto.supported_for_edit) {
      return false;
    }
    return Boolean(field && field.writable && field.supported);
  }

  /**
   * Filter DTO fields belonging to one Tab 2 Cupertino section (`alerts`, `screen_sound`, `advanced`).
   * @param {object|null|undefined} dto
   * @param {string} sectionKey
   * @returns {Array<object>}
   */
  function fieldsForSection(dto, sectionKey) {
    if (!dto || !Array.isArray(dto.fields)) return [];
    return dto.fields.filter((f) => f && f.section === sectionKey && f.supported !== false);
  }

  /**
   * Return whether a hardware field is a contextual sub-control nested under a parent toggle.
   * @param {{key?: string}|null|undefined} field
   * @returns {boolean}
   */
  function isChildField(field) {
    if (!field || !field.key) return false;
    const map = C.HARDWARE.FIELD_PARENT_ENABLE || {};
    return Object.prototype.hasOwnProperty.call(map, field.key);
  }

  /**
   * Return whether a hardware field row should be visible given current draft parent toggles.
   * Always remains visible if an inline status or conflict notice is attached to the field.
   * @param {{key?: string}|null|undefined} field
   * @param {Record<string, any>} draftValues
   * @param {boolean} [hasNotice]
   * @returns {boolean}
   */
  function isFieldVisible(field, draftValues, hasNotice = false) {
    if (!field || !field.key) return false;
    if (hasNotice) return true;
    const map = C.HARDWARE.FIELD_PARENT_ENABLE || {};
    if (!Object.prototype.hasOwnProperty.call(map, field.key)) {
      return true;
    }
    const parentKey = map[field.key];
    return Boolean(draftValues && draftValues[parentKey]);
  }

  /**
   * Look up a backend-authorized HwAction descriptor by key (returns null when unauthorized/absent).
   * @param {object|null|undefined} dto
   * @param {string} actionKey
   * @returns {object|null}
   */
  function findAction(dto, actionKey) {
    if (!dto || !Array.isArray(dto.actions)) return null;
    return dto.actions.find((a) => a && a.key === actionKey) || null;
  }

  /**
   * Order and label enum options strictly from the backend DTO `allowed.values` list.
   * Never invents options absent from the backend DTO (zero JS/Python drift).
   * @param {{key?: string, allowed?: {kind?: string, values?: Array<any>}|null}} field
   * @returns {Array<{value: any, label: string}>}
   */
  function getFieldOptions(field) {
    const allowed = field && field.allowed;
    if (!allowed || allowed.kind !== "enum" || !Array.isArray(allowed.values)) {
      return [];
    }
    const key = String(field.key || "");
    const preferredOrder = (C.HARDWARE.FIELD_OPTION_ORDER && C.HARDWARE.FIELD_OPTION_ORDER[key]) || [];
    const labelMap = (C.HARDWARE.FIELD_OPTION_LABELS && C.HARDWARE.FIELD_OPTION_LABELS[key]) || {};

    const ordered = [];
    const remaining = allowed.values.slice();
    for (const candidate of preferredOrder) {
      const idx = remaining.findIndex((v) => valuesEqual(v, candidate));
      if (idx !== -1) {
        ordered.push(remaining.splice(idx, 1)[0]);
      }
    }
    for (const extra of remaining) {
      ordered.push(extra);
    }

    return ordered.map((val) => {
      const strKey = String(val);
      const friendly = Object.prototype.hasOwnProperty.call(labelMap, strKey)
        ? labelMap[strKey]
        : strKey;
      return { value: val, label: friendly };
    });
  }

  /**
   * Return human-readable display value for a hardware field (for read-only rows & conflict notices).
   * @param {object|null|undefined} field
   * @param {any} val
   * @returns {string}
   */
  function formatFieldValue(field, val) {
    if (val === null || val === undefined || val === "") return "—";
    if (typeof val === "boolean") return val ? "On" : "Off";
    const key = field && field.key ? String(field.key) : "";
    const labelMap = (C.HARDWARE.FIELD_OPTION_LABELS && C.HARDWARE.FIELD_OPTION_LABELS[key]) || {};
    const strKey = String(val);
    if (Object.prototype.hasOwnProperty.call(labelMap, strKey)) {
      return labelMap[strKey];
    }
    if (field && field.allowed && field.allowed.kind === "range") {
      return `${val}%`;
    }
    return strKey;
  }

  /**
   * Compute minimal dirty PATCH dictionary strictly across editable backend fields.
   * @param {object|null|undefined} dto
   * @param {Record<string, any>} draftValues
   * @param {Record<string, any>} baselineValues
   * @param {boolean} isAdmin
   * @returns {{fields: Record<string, any>, keys: Array<string>, count: number, hasChanges: boolean, requiresRebootConfirm: boolean, rebootFieldLabels: Array<string>}}
   */
  function computeDirtyFields(dto, draftValues, baselineValues, isAdmin) {
    const patch = {};
    const keys = [];
    const rebootFieldLabels = [];
    const allFields = dto && Array.isArray(dto.fields) ? dto.fields : [];
    for (const field of allFields) {
      if (!isFieldEditable(dto, field, isAdmin)) continue;
      const key = field.key;
      const rawDraft = draftValues[key];
      const baseVal = baselineValues[key];
      if (valuesEqual(rawDraft, baseVal)) continue;
      const nextVal = coerceFieldValue(field, rawDraft);
      if (!valuesEqual(nextVal, baseVal)) {
        patch[key] = nextVal;
        keys.push(key);
        if (field.apply === "reboot") {
          rebootFieldLabels.push(field.label || key);
        }
      }
    }
    return {
      fields: patch,
      keys,
      count: keys.length,
      hasChanges: keys.length > 0,
      requiresRebootConfirm: rebootFieldLabels.length > 0,
      rebootFieldLabels,
    };
  }

  /**
   * Format one per-field FieldResult into a Cupertino badge descriptor + detail message.
   * @param {{status?: string, detail?: string|null, value?: any}} result
   * @returns {{status: string, label: string, cssClass: string, detail: string}}
   */
  function formatFieldStatus(result) {
    const status = String((result && result.status) || "rejected").toLowerCase();
    const meta =
      (C.HARDWARE.STATUS_META && C.HARDWARE.STATUS_META[status]) ||
      C.HARDWARE.STATUS_META.rejected;
    return {
      status,
      label: meta.label,
      cssClass: meta.cssClass,
      detail: String((result && result.detail) || meta.defaultDetail || ""),
    };
  }

  /**
   * Reconcile a HTTP 200 or 202 PATCH HardwarePatchResponse into Tab 2 draft/baseline state.
   * Applied fields adopt authoritative read-back values; failed/coerced fields remain dirty
   * with inline per-field status badges.
   * @param {object} dto
   * @param {Record<string, any>} draftValues
   * @param {Record<string, any>} baselineValues
   * @param {object} patchResp
   * @returns {{dto: object, draftValues: Record<string, any>, baselineValues: Record<string, any>, fieldStatuses: Record<string, object>, pendingRebootFields: Record<string, any>, appliedCount: number, pendingRebootCount: number, failedCount: number}}
   */
  function applyPatchOutcome(dto, draftValues, baselineValues, patchResp) {
    const nextDraft = Object.assign({}, draftValues);
    const nextBase = Object.assign({}, baselineValues);
    const nextStatuses = {};
    const nextPending = Object.assign(
      {},
      (dto && dto.pending_reboot_fields) || {}
    );
    const results = patchResp && Array.isArray(patchResp.results) ? patchResp.results : [];
    const fieldByKey = new Map(
      ((dto && Array.isArray(dto.fields) ? dto.fields : [])).map((f) => [f.key, f])
    );

    let appliedCount = 0;
    let pendingRebootCount = 0;
    let failedCount = 0;

    for (const res of results) {
      if (!res || typeof res.key !== "string") continue;
      const key = res.key;
      const status = String(res.status || "").toLowerCase();
      const formatted = formatFieldStatus(res);
      if (status === "applied") {
        appliedCount += 1;
        const fld = fieldByKey.get(key);
        const authoritative =
          res.value !== undefined && res.value !== null
            ? coerceFieldValue(fld, res.value)
            : nextDraft[key];
        nextBase[key] = authoritative;
        nextDraft[key] = authoritative;
        delete nextPending[key];
        // Clean success is surfaced via toast; inline per-field badges are reserved for
        // pending_reboot, conflicts, or failures that need admin attention.
      } else if (status === "pending_reboot") {
        pendingRebootCount += 1;
        const fld = fieldByKey.get(key);
        const authoritative =
          res.value !== undefined && res.value !== null
            ? coerceFieldValue(fld, res.value)
            : nextDraft[key];
        nextBase[key] = authoritative;
        nextDraft[key] = authoritative;
        nextPending[key] = authoritative;
        nextStatuses[key] = formatted;
      } else {
        failedCount += 1;
        if (res.value !== undefined && res.value !== null) {
          nextBase[key] = res.value;
        }
        // Keep nextDraft[key] dirty so the admin sees their attempted edit alongside inline status.
        if (status === "verified_mismatch" && !formatted.detail) {
          const fld = fieldByKey.get(key);
          formatted.detail = `Camera read back ${formatFieldValue(fld, res.value)}`;
        }
        nextStatuses[key] = formatted;
      }
    }

    const updatedFields = ((dto && Array.isArray(dto.fields) ? dto.fields : [])).map((f) =>
      Object.prototype.hasOwnProperty.call(nextBase, f.key)
        ? Object.assign({}, f, { value: nextBase[f.key] })
        : f
    );

    const nextDto = Object.assign({}, dto, {
      settings_version:
        patchResp && typeof patchResp.settings_version === "number"
          ? patchResp.settings_version
          : (dto && dto.settings_version) || 0,
      fields: updatedFields,
      pending_reboot_fields: nextPending,
    });

    return {
      dto: nextDto,
      draftValues: nextDraft,
      baselineValues: nextBase,
      fieldStatuses: nextStatuses,
      pendingRebootFields: nextPending,
      appliedCount,
      pendingRebootCount,
      failedCount,
    };
  }

  /**
   * Merge a fresh server snapshot after HTTP 409 stale-version conflict:
   * - Clean fields silently refresh to the latest server value.
   * - Non-conflicting dirty fields are preserved on top of the refreshed snapshot.
   * - Conflicting dirty fields (where server also changed the same key) stay dirty and are flagged.
   * @param {Record<string, any>} prevBaseline
   * @param {Record<string, any>} prevDraft
   * @param {object} freshDto
   * @returns {{dto: object, baselineValues: Record<string, any>, draftValues: Record<string, any>, staleConflicts: Record<string, object>, mergedDirtyCount: number, conflictCount: number}}
   */
  function mergeStaleSnapshot(prevBaseline, prevDraft, freshDto) {
    const hydrated = hydrateFromDto(freshDto);
    const nextBase = hydrated.baselineValues;
    const nextDraft = Object.assign({}, hydrated.draftValues);
    const staleConflicts = {};
    const fields = freshDto && Array.isArray(freshDto.fields) ? freshDto.fields : [];

    let mergedDirtyCount = 0;
    let conflictCount = 0;

    for (const field of fields) {
      const key = field.key;
      const oldBase = prevBaseline[key];
      const userDraft = prevDraft[key];
      const serverVal = nextBase[key];
      const userEdited =
        Object.prototype.hasOwnProperty.call(prevDraft, key) && !valuesEqual(userDraft, oldBase);

      if (!userEdited) {
        nextDraft[key] = serverVal;
        continue;
      }

      if (valuesEqual(serverVal, userDraft)) {
        nextDraft[key] = serverVal;
        continue;
      }

      // Preserve user's edit in the draft; flag conflict only if server value also moved.
      nextDraft[key] = userDraft;
      if (valuesEqual(serverVal, oldBase)) {
        mergedDirtyCount += 1;
      } else {
        conflictCount += 1;
        staleConflicts[key] = {
          status: "stale_conflict",
          label: "Conflict",
          cssClass: "ui-status-warn",
          serverValue: serverVal,
          detail: `Updated elsewhere to ${formatFieldValue(field, serverVal)}. Review and save again.`,
        };
      }
    }

    return {
      dto: freshDto,
      baselineValues: nextBase,
      draftValues: nextDraft,
      staleConflicts,
      mergedDirtyCount,
      conflictCount,
    };
  }

  /**
   * Format an ISO-8601 UTC timestamp into a concise local "HH:MM" label for live-only signal readout.
   * @param {string|null|undefined} isoUtc
   * @param {string} timezone
   * @returns {string}
   */
  function formatTimeHm(isoUtc, timezone) {
    if (!isoUtc) return "";
    const parsed = new Date(isoUtc);
    if (Number.isNaN(parsed.getTime())) return "";
    try {
      return new Intl.DateTimeFormat(undefined, {
        timeZone: timezone || "UTC",
        hour: "2-digit",
        minute: "2-digit",
        hour12: false,
      }).format(parsed);
    } catch (_err) {
      const hh = String(parsed.getUTCHours()).padStart(2, "0");
      const mm = String(parsed.getUTCMinutes()).padStart(2, "0");
      return `${hh}:${mm}`;
    }
  }

  /**
   * Format an ISO-8601 UTC timestamp into a concise local date+time for "Last synced".
   * @param {string|null|undefined} isoUtc
   * @param {string} timezone
   * @returns {string}
   */
  function formatSyncedAt(isoUtc, timezone) {
    if (!isoUtc) return "";
    const parsed = new Date(isoUtc);
    if (Number.isNaN(parsed.getTime())) return String(isoUtc);
    try {
      return new Intl.DateTimeFormat(undefined, {
        timeZone: timezone || "UTC",
        month: "short",
        day: "numeric",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
      }).format(parsed);
    } catch (_err) {
      return String(isoUtc);
    }
  }

  /**
   * Format half-RTT clock drift into a concise Cupertino badge label.
   * @param {number|null|undefined} driftSec
   * @returns {string}
   */
  function formatClockDrift(driftSec) {
    if (typeof driftSec !== "number" || !Number.isFinite(driftSec)) {
      return "Unknown";
    }
    const abs = Math.abs(driftSec);
    if (abs < C.HARDWARE.CLOCK_DRIFT_IN_SYNC_SEC) {
      return `In sync (< ${C.HARDWARE.CLOCK_DRIFT_IN_SYNC_SEC}s)`;
    }
    const sign = driftSec >= 0 ? "+" : "-";
    return `${sign}${abs.toFixed(1)}s drift`;
  }

  /**
   * Map raw IPCam TF card status token into a human-friendly label.
   * @param {string|null|undefined} status
   * @returns {string}
   */
  function formatTfStatus(status) {
    const key = String(status || "unknown").trim().toLowerCase();
    const map = C.HARDWARE.TF_STATUS_LABELS || {};
    return Object.prototype.hasOwnProperty.call(map, key) ? map[key] : String(status || "Unknown");
  }

  /**
   * Return true only when a physical MicroSD/TF card is present and eligible to be formatted.
   * Keeps corrupted/unformatted cards formattable while disabling format on missing/unknown cards.
   * @param {string|null|undefined} status
   * @returns {boolean}
   */
  function isTfCardFormattable(status) {
    const key = String(status || "").trim().toLowerCase();
    const blocked = C.HARDWARE.TF_NON_FORMATTABLE_STATUSES || [];
    return Boolean(key) && !blocked.includes(key);
  }

  /**
   * Return contextual helper text for a hardware field (e.g. "Normal recommended", disruptive warnings).
   * @param {{key?: string, risk?: string, apply?: string}} field
   * @returns {string}
   */
  function fieldSubtitle(field) {
    if (!field || !field.key) return "";
    const map = C.HARDWARE.FIELD_DESCRIPTIONS || {};
    if (Object.prototype.hasOwnProperty.call(map, field.key)) {
      return map[field.key];
    }
    if (field.apply === "reboot") {
      return "Applies after camera reboot";
    }
    return "";
  }

  /**
   * Format an ISO-8601 UTC timestamp into neutral relative copy ("Updated 2 hr ago", no seconds).
   * @param {string|null|undefined} isoUtc
   * @param {number} [nowMs]
   * @returns {string}
   */
  function formatRelativeSynced(isoUtc, nowMs = Date.now()) {
    if (!isoUtc) return "Not loaded yet";
    const parsedMs = Date.parse(isoUtc);
    if (!Number.isFinite(parsedMs)) return "Updated recently";
    const diffSec = Math.max(0, Math.round((nowMs - parsedMs) / 1000));
    const units = C.HARDWARE.RELATIVE_TIME_SEC;
    if (diffSec < units.MINUTE) return "Updated just now";
    let value;
    let unit;
    if (diffSec < units.HOUR) {
      value = -Math.floor(diffSec / units.MINUTE);
      unit = "minute";
    } else if (diffSec < units.DAY) {
      value = -Math.floor(diffSec / units.HOUR);
      unit = "hour";
    } else {
      value = -Math.floor(diffSec / units.DAY);
      unit = "day";
    }
    try {
      if (typeof Intl !== "undefined" && typeof Intl.RelativeTimeFormat === "function") {
        const rtf = new Intl.RelativeTimeFormat("en", { style: "short", numeric: "auto" });
        return `Updated ${rtf.format(value, unit)}`;
      }
    } catch (_err) {
      // Fall through to concise numeric fallback.
    }
    const abs = Math.abs(value);
    const shortUnit = unit === "minute" ? "min" : unit === "hour" ? "hr" : "d";
    return `Updated ${abs} ${shortUnit} ago`;
  }

  /**
   * Resolve sentence-case human display label for a hardware field.
   * @param {{key?: string, label?: string}|null|undefined} field
   * @returns {string}
   */
  function fieldDisplayLabel(field) {
    if (!field) return "";
    const overrides = C.HARDWARE.FIELD_LABEL_OVERRIDES || {};
    if (field.key && Object.prototype.hasOwnProperty.call(overrides, field.key)) {
      return overrides[field.key];
    }
    return String(field.label || field.key || "");
  }

  /**
   * Return true when a motion-dependent alert control is disabled because Motion detection is OFF.
   * @param {{key?: string}|null|undefined} field
   * @param {Record<string, any>} draftValues
   * @returns {boolean}
   */
  function isMotionGatedDisabled(field, draftValues) {
    if (!field || !field.key) return false;
    const deps = C.HARDWARE.MOTION_DEPENDENT_FIELDS || [];
    if (!deps.includes(field.key)) return false;
    const gateKey = C.HARDWARE.MOTION_GATE_FIELD;
    if (!draftValues || !Object.prototype.hasOwnProperty.call(draftValues, gateKey)) {
      return false;
    }
    return !Boolean(draftValues[gateKey]);
  }

  /**
   * Return true only when a disruptive deterrence toggle (Siren / White light) is actively enabled.
   * @param {{key?: string, risk?: string}|null|undefined} field
   * @param {Record<string, any>} draftValues
   * @returns {boolean}
   */
  function isFieldActiveWarning(field, draftValues) {
    if (!field || field.risk !== "disruptive") return false;
    if (isMotionGatedDisabled(field, draftValues)) return false;
    return Boolean(draftValues && draftValues[field.key]);
  }

  /**
   * Extract human-readable Retry-After seconds from a 503 busy ApiError (min 1s).
   * @param {any} err
   * @returns {number}
   */
  function extractRetryAfterSec(err) {
    const raw = err && Number(err.retryAfterSec);
    if (Number.isFinite(raw) && raw > 0) {
      return Math.ceil(raw);
    }
    return C.HARDWARE.DEFAULT_BUSY_RETRY_SEC;
  }

  root.NVR_HARDWARE = Object.freeze({
    createEmptyState,
    valuesEqual,
    coerceFieldValue,
    hydrateFromDto,
    isFieldEditable,
    fieldsForSection,
    isChildField,
    isFieldVisible,
    findAction,
    getFieldOptions,
    formatFieldValue,
    computeDirtyFields,
    formatFieldStatus,
    applyPatchOutcome,
    mergeStaleSnapshot,
    formatTimeHm,
    formatSyncedAt,
    formatRelativeSynced,
    fieldDisplayLabel,
    isMotionGatedDisabled,
    isFieldActiveWarning,
    formatClockDrift,
    formatTfStatus,
    isTfCardFormattable,
    fieldSubtitle,
    extractRetryAfterSec,
  });
})(typeof window !== "undefined" ? window : globalThis);
