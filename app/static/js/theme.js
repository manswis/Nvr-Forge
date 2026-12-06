/**
 * Theme mode (Dark / Light / System), WCAG-AA accent, and root font-scale controller.
 *
 * Architectural Layer: UI Presentation Controller.
 * Invariant: Keeps documentElement attributes and <meta name="theme-color"> synchronized
 * with localStorage so PWA chrome and first paint stay flicker-free.
 */
(function attachThemeController(root) {
  "use strict";

  const C = root.NVR_CONSTANTS;
  const DARK_BG_HEX = "#09090B";
  const LIGHT_BG_HEX = "#F4F4F5";

  /**
   * Resolve effective theme ("dark" | "light") from mode and OS preference.
   * @param {string} mode
   * @returns {"dark"|"light"}
   */
  function resolveEffectiveTheme(mode) {
    if (mode === "dark" || mode === "light") {
      return mode;
    }
    const prefersLight =
      typeof window !== "undefined" &&
      typeof window.matchMedia === "function" &&
      window.matchMedia("(prefers-color-scheme: light)").matches;
    return prefersLight ? "light" : "dark";
  }

  /**
   * Clamp numeric font scale percentage within configured bounds (85..125).
   * @param {number} rawPct
   * @returns {number}
   */
  function clampFontScale(rawPct) {
    const num = Number(rawPct);
    if (!Number.isFinite(num)) {
      return C.FONT_SCALE.DEFAULT_PCT;
    }
    return Math.min(C.FONT_SCALE.MAX_PCT, Math.max(C.FONT_SCALE.MIN_PCT, Math.round(num)));
  }

  /**
   * Validate accent ID against the 6 supported WCAG-AA accent tokens.
   * @param {string} rawAccent
   * @returns {string}
   */
  function sanitizeAccent(rawAccent) {
    const valid = C.ACCENTS.some((item) => item.id === rawAccent);
    return valid ? rawAccent : C.DEFAULT_ACCENT;
  }

  /**
   * Apply theme, accent, and font-scale attributes directly to documentElement.
   * @param {string} mode
   * @param {string} accent
   * @param {number} fontScalePct
   */
  function applyThemeToDom(mode, accent, fontScalePct) {
    if (typeof document === "undefined") {
      return;
    }
    const effective = resolveEffectiveTheme(mode);
    const safeAccent = sanitizeAccent(accent);
    const safeScale = clampFontScale(fontScalePct);
    const html = document.documentElement;
    html.setAttribute("data-theme", effective);
    html.setAttribute("data-accent", safeAccent);
    html.style.fontSize = `${safeScale}%`;

    const themeMeta = document.querySelector('meta[name="theme-color"]');
    if (themeMeta) {
      themeMeta.setAttribute("content", effective === "light" ? LIGHT_BG_HEX : DARK_BG_HEX);
    }
  }

  /**
   * Read persisted appearance settings safely from localStorage.
   * @returns {{mode: string, accent: string, fontScale: number}}
   */
  function loadThemePreferences() {
    try {
      const modeRaw = root.localStorage.getItem(C.STORAGE_KEYS.THEME_MODE) || C.DEFAULT_THEME_MODE;
      const mode = C.THEME_MODES.includes(modeRaw) ? modeRaw : C.DEFAULT_THEME_MODE;
      const accent = sanitizeAccent(
        root.localStorage.getItem(C.STORAGE_KEYS.ACCENT) || C.DEFAULT_ACCENT
      );
      const scale = clampFontScale(
        Number(root.localStorage.getItem(C.STORAGE_KEYS.FONT_SCALE) || C.FONT_SCALE.DEFAULT_PCT)
      );
      return { mode, accent, fontScale: scale };
    } catch (_err) {
      return {
        mode: C.DEFAULT_THEME_MODE,
        accent: C.DEFAULT_ACCENT,
        fontScale: C.FONT_SCALE.DEFAULT_PCT,
      };
    }
  }

  /**
   * Persist appearance settings and immediately apply to DOM.
   * @param {string} mode
   * @param {string} accent
   * @param {number} fontScale
   */
  function saveThemePreferences(mode, accent, fontScale) {
    const safeMode = C.THEME_MODES.includes(mode) ? mode : C.DEFAULT_THEME_MODE;
    const safeAccent = sanitizeAccent(accent);
    const safeScale = clampFontScale(fontScale);
    try {
      root.localStorage.setItem(C.STORAGE_KEYS.THEME_MODE, safeMode);
      root.localStorage.setItem(C.STORAGE_KEYS.ACCENT, safeAccent);
      root.localStorage.setItem(C.STORAGE_KEYS.FONT_SCALE, String(safeScale));
    } catch (_err) {
      // Storage quota/private mode: still update active DOM session.
    }
    applyThemeToDom(safeMode, safeAccent, safeScale);
    return { mode: safeMode, accent: safeAccent, fontScale: safeScale };
  }

  /**
   * Subscribe to OS dark/light theme changes when mode === "system".
   * @param {() => {mode: string, accent: string, fontScale: number}} getState
   */
  function attachSystemThemeListener(getState) {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") {
      return;
    }
    const mq = window.matchMedia("(prefers-color-scheme: light)");
    const onChange = () => {
      const current = getState();
      if (current.mode === "system") {
        applyThemeToDom(current.mode, current.accent, current.fontScale);
      }
    };
    if (typeof mq.addEventListener === "function") {
      mq.addEventListener("change", onChange);
    }
  }

  root.NVR_THEME = Object.freeze({
    resolveEffectiveTheme,
    clampFontScale,
    sanitizeAccent,
    applyThemeToDom,
    loadThemePreferences,
    saveThemePreferences,
    attachSystemThemeListener,
  });
})(typeof window !== "undefined" ? window : globalThis);
