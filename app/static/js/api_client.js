/**
 * Typed HTTP API client wrapping NVR-Forge FastAPI endpoints with uniform error handling.
 *
 * Architectural Layer: Frontend Infrastructure Adapter.
 * Security Invariant: Always uses same-origin HttpOnly cookies and never stores secrets in JS.
 */
(function attachApiClient(root) {
  "use strict";

  class ApiError extends Error {
    /**
     * @param {number} status
     * @param {string} detail
     * @param {{code?: string|null, payload?: any, retryAfterSec?: number|null}} [meta]
     */
    constructor(status, detail, meta = {}) {
      super(detail || `HTTP ${status}`);
      this.name = "ApiError";
      this.status = status;
      this.detail = detail || `HTTP ${status}`;
      this.code = meta && typeof meta.code === "string" ? meta.code : null;
      this.payload = meta ? meta.payload : null;
      this.retryAfterSec =
        meta && typeof meta.retryAfterSec === "number" && Number.isFinite(meta.retryAfterSec)
          ? meta.retryAfterSec
          : null;
    }
  }

  let onUnauthorizedCallback = null;

  /**
   * Register callback invoked whenever an API endpoint responds with HTTP 401.
   * @param {(() => void)|null} cb
   */
  function setUnauthorizedHandler(cb) {
    onUnauthorizedCallback = cb;
  }

  /**
   * Execute a JSON HTTP request against the same-origin NVR-Forge API.
   * @param {string} path
   * @param {RequestInit} [options]
   * @returns {Promise<any>}
   */
  async function requestJson(path, options = {}) {
    const headers = Object.assign({ Accept: "application/json" }, options.headers || {});
    if (options.body && !headers["Content-Type"]) {
      headers["Content-Type"] = "application/json";
    }
    const resp = await fetch(
      path,
      Object.assign({ credentials: "same-origin" }, options, { headers })
    );
    if (resp.status === 204) {
      return null;
    }
    let payload = null;
    const contentType = resp.headers.get("content-type") || "";
    if (contentType.includes("application/json")) {
      payload = await resp.json().catch(() => null);
    }
    if (!resp.ok) {
      const detail =
        payload && typeof payload.detail === "string"
          ? payload.detail
          : `Request failed (${resp.status})`;
      const code = payload && typeof payload.code === "string" ? payload.code : null;
      const retryHeader = resp.headers.get("retry-after");
      const parsedRetry = retryHeader !== null ? Number(retryHeader) : NaN;
      const retryAfterSec = Number.isFinite(parsedRetry) && parsedRetry > 0 ? parsedRetry : null;
      if (resp.status === 401 && typeof onUnauthorizedCallback === "function") {
        onUnauthorizedCallback();
      }
      throw new ApiError(resp.status, detail, { code, payload, retryAfterSec });
    }
    return payload;
  }

  /**
   * Build URL query string safely omitting null/undefined/empty values.
   * @param {Record<string, string|number|boolean|null|undefined>} params
   * @returns {string}
   */
  function buildQuery(params) {
    const qs = new URLSearchParams();
    for (const [key, val] of Object.entries(params)) {
      if (val !== null && val !== undefined && val !== "") {
        qs.set(key, String(val));
      }
    }
    const encoded = qs.toString();
    return encoded ? `?${encoded}` : "";
  }

  const NVR_API = Object.freeze({
    ApiError,
    setUnauthorizedHandler,

    // --- System & Health ---
    getHealth: () => requestJson("/api/health"),
    triggerReconcile: () => requestJson("/api/system/reconcile", { method: "POST" }),

    // --- Auth, Users & API Keys ---
    getAuthStatus: () => requestJson("/api/auth/status"),
    setupAdmin: (username, password, timezone) =>
      requestJson("/api/auth/setup", {
        method: "POST",
        body: JSON.stringify({ username, password, timezone }),
      }),
    login: (username, password) =>
      requestJson("/api/auth/login", {
        method: "POST",
        body: JSON.stringify({ username, password }),
      }),
    logout: () => requestJson("/api/auth/logout", { method: "POST" }),
    listUsers: () => requestJson("/api/auth/users"),
    createUser: (username, password, role) =>
      requestJson("/api/auth/users", {
        method: "POST",
        body: JSON.stringify({ username, password, role }),
      }),
    deleteUser: (userId) =>
      requestJson(`/api/auth/users/${encodeURIComponent(userId)}`, { method: "DELETE" }),
    listApiKeys: () => requestJson("/api/auth/api-keys"),
    createApiKey: (name, role) =>
      requestJson("/api/auth/api-keys", {
        method: "POST",
        body: JSON.stringify({ name, role }),
      }),
    revokeApiKey: (keyId) =>
      requestJson(`/api/auth/api-keys/${encodeURIComponent(keyId)}`, { method: "DELETE" }),

    // --- Cameras & Hardware IPCam RPC ---
    listCameras: () => requestJson("/api/cameras"),
    createCamera: (payload) =>
      requestJson("/api/cameras", { method: "POST", body: JSON.stringify(payload) }),
    updateCamera: (cameraId, payload) =>
      requestJson(`/api/cameras/${encodeURIComponent(cameraId)}`, {
        method: "PATCH",
        body: JSON.stringify(payload),
      }),
    deleteCamera: (cameraId) =>
      requestJson(`/api/cameras/${encodeURIComponent(cameraId)}`, { method: "DELETE" }),
    pauseCamera: (cameraId, minutes) =>
      requestJson(`/api/cameras/${encodeURIComponent(cameraId)}/pause-app`, {
        method: "POST",
        body: JSON.stringify({ minutes }),
      }),
    resumeCamera: (cameraId) =>
      requestJson(`/api/cameras/${encodeURIComponent(cameraId)}/resume`, { method: "POST" }),
    switchCameraStream: (cameraId, stream) =>
      requestJson(`/api/cameras/${encodeURIComponent(cameraId)}/stream-switch`, {
        method: "POST",
        body: JSON.stringify({ stream }),
      }),
    validateSchedule: (intervals) =>
      requestJson("/api/cameras/validate-schedule", {
        method: "POST",
        body: JSON.stringify({ intervals }),
      }),
    copyRecordingConfig: (cameraId, targetCameraIds) =>
      requestJson(`/api/cameras/${encodeURIComponent(cameraId)}/copy-recording-config`, {
        method: "POST",
        body: JSON.stringify({ target_camera_ids: targetCameraIds }),
      }),
    probeCameraCapabilities: (cameraId, refresh = false) =>
      requestJson(
        `/api/cameras/${encodeURIComponent(cameraId)}/capabilities${buildQuery({
          refresh: refresh ? "true" : null,
        })}`
      ),
    getCameraHardwareSettings: (cameraId, sections, refresh = false) =>
      requestJson(
        `/api/cameras/${encodeURIComponent(cameraId)}/settings${buildQuery({
          sections,
          refresh: refresh ? "true" : null,
        })}`
      ),
    patchCameraHardwareSettings: (cameraId, ipcam, confirmDestructive = false) =>
      requestJson(`/api/cameras/${encodeURIComponent(cameraId)}/settings`, {
        method: "PATCH",
        body: JSON.stringify({ ipcam, confirm_destructive: Boolean(confirmDestructive) }),
      }),
    executeCameraRawRpc: (cameraId, body, confirmDestructive = false) =>
      requestJson(`/api/cameras/${encodeURIComponent(cameraId)}/raw-rpc`, {
        method: "POST",
        body: JSON.stringify({ body, confirm_destructive: Boolean(confirmDestructive) }),
      }),

    // --- Rev 4 Backend-Enforced Hardware Settings, Actions & Time Sync ---
    getHardwareState: (cameraId, refresh = false) =>
      requestJson(
        `/api/cameras/${encodeURIComponent(cameraId)}/hardware${buildQuery({
          refresh: refresh ? "true" : null,
        })}`
      ),
    patchHardwareState: (cameraId, expectedVersion, fields, confirmReboot = false) =>
      requestJson(`/api/cameras/${encodeURIComponent(cameraId)}/hardware`, {
        method: "PATCH",
        body: JSON.stringify({
          expected_version: Number(expectedVersion),
          fields: fields || {},
          confirm_reboot: Boolean(confirmReboot),
        }),
      }),
    syncCameraTime: (cameraId) =>
      requestJson(`/api/cameras/${encodeURIComponent(cameraId)}/sync-time`, {
        method: "POST",
      }),
    executeHardwareAction: (cameraId, actionKey, payload = {}) =>
      requestJson(
        `/api/cameras/${encodeURIComponent(cameraId)}/hardware/actions/${encodeURIComponent(
          actionKey
        )}`,
        {
          method: "POST",
          body: JSON.stringify(payload || {}),
        }
      ),

    // --- Providers ---
    listProviderCatalog: () => requestJson("/api/providers/catalog"),
    listProviderAccounts: () => requestJson("/api/providers/accounts"),
    discoverProvider: (providerId, inputs) =>
      requestJson("/api/providers/discover", {
        method: "POST",
        body: JSON.stringify({ provider_id: providerId, inputs }),
      }),
    importProvider: (payload) =>
      requestJson("/api/providers/import", {
        method: "POST",
        body: JSON.stringify(payload),
      }),
    resyncProviderAccount: (accountId, inputs = null) =>
      requestJson(`/api/providers/accounts/${encodeURIComponent(accountId)}/resync`, {
        method: "POST",
        body: JSON.stringify({ inputs }),
      }),
    deleteProviderAccount: (accountId) =>
      requestJson(`/api/providers/accounts/${encodeURIComponent(accountId)}`, {
        method: "DELETE",
      }),

    // --- Recordings & VOD ---
    getRecordingsIndex: (cameraId, date, tz, opts = {}) =>
      requestJson(
        `/api/recordings/index${buildQuery({
          camera_id: cameraId,
          date,
          tz,
          locked_only: opts.lockedOnly ? "true" : "false",
          page: opts.page ?? null,
          page_size: opts.pageSize ?? null,
        })}`,
        opts.signal ? { signal: opts.signal } : {}
      ),
    getRecordingsCoverage: (cameraIds, date, tz, opts = {}) =>
      requestJson(
        `/api/recordings/coverage${buildQuery({
          camera_ids: Array.isArray(cameraIds) ? cameraIds.join(",") : cameraIds,
          date,
          tz,
        })}`,
        opts.signal ? { signal: opts.signal } : {}
      ),
    getRecordingsDays: (month, tz, cameraIds = null, opts = {}) =>
      requestJson(
        `/api/recordings/days${buildQuery({
          month,
          tz,
          camera_ids:
            Array.isArray(cameraIds) && cameraIds.length > 0 ? cameraIds.join(",") : null,
        })}`,
        opts.signal ? { signal: opts.signal } : {}
      ),
    lockRecordingsRange: (cameraId, startUtc, endUtc, locked) =>
      requestJson("/api/recordings/range/lock", {
        method: "POST",
        body: JSON.stringify({
          camera_id: cameraId,
          start_utc: startUtc,
          end_utc: endUtc,
          locked: Boolean(locked),
        }),
      }),
    deleteRecordingsRange: (cameraId, startUtc, endUtc, dryRun = false) =>
      requestJson("/api/recordings/range/delete", {
        method: "POST",
        body: JSON.stringify({
          camera_id: cameraId,
          start_utc: startUtc,
          end_utc: endUtc,
          dry_run: Boolean(dryRun),
        }),
      }),
    listRecordings: (cameraId, startUtc, endUtc, lockedOnly = false) =>
      requestJson(
        `/api/recordings${buildQuery({
          camera_id: cameraId,
          start_utc: startUtc,
          end_utc: endUtc,
          locked_only: lockedOnly ? "true" : "false",
        })}`
      ),
    toggleRecordingLock: (clipId, locked) =>
      requestJson(`/api/recordings/${encodeURIComponent(clipId)}/lock`, {
        method: "POST",
        body: JSON.stringify({ locked: Boolean(locked) }),
      }),
    deleteRecording: (clipId) =>
      requestJson(`/api/recordings/${encodeURIComponent(clipId)}`, { method: "DELETE" }),
    recordingStreamUrl: (clipId, compatH264 = false) =>
      `/api/recordings/${encodeURIComponent(clipId)}/stream${compatH264 ? "?compat=h264" : ""}`,
    downloadZipUrl: (clipIds) =>
      `/api/recordings/download-zip${buildQuery({ ids: clipIds.join(",") })}`,
    exportRangeUrl: (cameraId, startUtc, endUtc) =>
      `/api/recordings/export-range${buildQuery({
        camera_id: cameraId,
        start_utc: startUtc,
        end_utc: endUtc,
      })}`,

    // --- Telemetry Window, Incidents & Diagnostics ---
    getTelemetryWindow: (hours = 24, endUtc = null, tz = "UTC", opts = {}) =>
      requestJson(
        `/api/telemetry/window${buildQuery({
          hours,
          end_utc: endUtc,
          tz,
        })}`,
        opts.signal ? { signal: opts.signal } : {}
      ),
    ackTelemetryIncident: (incidentKey, cameraId, startedAtUtc, acknowledged = true) =>
      requestJson(`/api/telemetry/incidents/${encodeURIComponent(incidentKey)}/ack`, {
        method: "POST",
        body: JSON.stringify({
          acknowledged: Boolean(acknowledged),
          camera_id: cameraId,
          started_at_utc: startedAtUtc,
        }),
      }),
    addTelemetryIncidentNote: (incidentKey, cameraId, startedAtUtc, text) =>
      requestJson(`/api/telemetry/incidents/${encodeURIComponent(incidentKey)}/notes`, {
        method: "POST",
        body: JSON.stringify({
          text,
          camera_id: cameraId,
          started_at_utc: startedAtUtc,
        }),
      }),
    exportTelemetryUrl: (hours = 24, endUtc = null, tz = "UTC") =>
      `/api/telemetry/export${buildQuery({
        hours,
        end_utc: endUtc,
        tz,
      })}`,

    // --- Settings, Webhooks, Events & Audit ---
    getSettings: () => requestJson("/api/settings"),
    updateSettings: (payload) =>
      requestJson("/api/settings", { method: "PATCH", body: JSON.stringify(payload) }),
    testWebhook: () => requestJson("/api/settings/webhook/test", { method: "POST" }),
    listEvents: (cameraId = null, limit = 150) =>
      requestJson(`/api/events${buildQuery({ camera_id: cameraId, limit })}`),
    listAuditLog: (limit = 150) => requestJson(`/api/audit-log${buildQuery({ limit })}`),
  });

  root.NVR_API = NVR_API;
})(typeof window !== "undefined" ? window : globalThis);
