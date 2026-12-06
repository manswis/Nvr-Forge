/** @type {import('tailwindcss').Config} */
module.exports = {
  darkMode: ["class", '[data-theme="dark"]'],
  content: [
    "./app/static/index.html",
    "./app/static/js/**/*.js",
  ],
  theme: {
    extend: {
      colors: {
        canvas: "rgb(var(--rgb-canvas) / <alpha-value>)",
        surface: "rgb(var(--rgb-surface) / <alpha-value>)",
        elevated: "rgb(var(--rgb-elevated) / <alpha-value>)",
        inset: "rgb(var(--rgb-inset) / <alpha-value>)",
        accent: "rgb(var(--rgb-accent) / <alpha-value>)",
        "accent-hover": "rgb(var(--rgb-accent-hover) / <alpha-value>)",
        "text-primary": "rgb(var(--rgb-text-primary) / <alpha-value>)",
        "text-secondary": "rgb(var(--rgb-text-secondary) / <alpha-value>)",
        "text-muted": "rgb(var(--rgb-text-muted) / <alpha-value>)",
        "status-ok": "rgb(var(--rgb-status-ok) / <alpha-value>)",
        "status-warn": "rgb(var(--rgb-status-warn) / <alpha-value>)",
        "status-error": "rgb(var(--rgb-status-error) / <alpha-value>)",
      },
      borderColor: {
        subtle: "var(--color-border-subtle)",
        default: "var(--color-border-default)",
        strong: "var(--color-border-strong)",
      },
      fontFamily: {
        sans: [
          "-apple-system",
          "BlinkMacSystemFont",
          '"SF Pro Text"',
          '"Inter"',
          '"Segoe UI"',
          "Roboto",
          "sans-serif",
        ],
        mono: [
          '"SF Mono"',
          "ui-monospace",
          "SFMono-Regular",
          "Menlo",
          "Monaco",
          "Consolas",
          "monospace",
        ],
      },
    },
  },
  plugins: [],
};
