/**
 * First-run Onboarding (Admin setup + auto-detected timezone) and Sign-In helper logic.
 *
 * Architectural Layer: UI View Controller Helper.
 */
(function attachAuthController(root) {
  "use strict";

  /**
   * Auto-detect browser IANA timezone (e.g. "America/Toronto"), falling back cleanly to "UTC".
   * @returns {string}
   */
  function detectBrowserTimezone() {
    try {
      const tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
      return typeof tz === "string" && tz.trim() ? tz.trim() : "UTC";
    } catch (_err) {
      return "UTC";
    }
  }

  /**
   * Build initial auth form state for Alpine root integration.
   * @returns {{username: string, password: string, confirmPassword: string, timezone: string, busy: boolean, error: string}}
   */
  function createAuthFormState() {
    return {
      username: "",
      password: "",
      confirmPassword: "",
      timezone: detectBrowserTimezone(),
      busy: false,
      error: "",
    };
  }

  root.NVR_AUTH = Object.freeze({
    detectBrowserTimezone,
    createAuthFormState,
  });
})(typeof window !== "undefined" ? window : globalThis);
