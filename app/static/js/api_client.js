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
     */
    constructor(status, detail) {
      super(detail || `HTTP ${status}`);
      this.name = "ApiError";
      this.status = status;
      this.detail = detail || `HTTP ${status}`;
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
    const resp = await fetch(path, Object.assign({ credentials: "same-origin" }, options, { headers }));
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
        payload && typeof payload.detail === "string" ? payload.detail : `Request failed (${resp.status})`;
      if (resp.status === 401 && typeof onUnauthorizedCallback === "function") {
        onUnauthorizedCallback();
      }
      throw new ApiError(resp.status, detail);
    }
    return payload;
  }

  const NVR_API = Object.freeze({
    ApiError,
    setUnauthorizedHandler,
    getHealth: () => requestJson("/api/health"),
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
    listCameras: () => requestJson("/api/cameras"),
    createCamera: (payload) =>
      requestJson("/api/cameras", { method: "POST", body: JSON.stringify(payload) }),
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
    listProviderCatalog: () => requestJson("/api/providers/catalog"),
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
    getSettings: () => requestJson("/api/settings"),
    updateSettings: (payload) =>
      requestJson("/api/settings", { method: "PATCH", body: JSON.stringify(payload) }),
  });

  root.NVR_API = NVR_API;
})(typeof window !== "undefined" ? window : globalThis);
