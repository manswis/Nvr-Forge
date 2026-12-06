#!/usr/bin/env bash
# Offline static frontend asset compiler for NVR-Forge (Tailwind CSS v3.4.17 + Alpine.js v3.14.8).
# Zero runtime CDN dependency: compiles frontend/input.css -> app/static/css/app.css and pins Alpine.js locally.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TOOLS_DIR="${ROOT_DIR}/.tools"
TAILWIND_VERSION="v3.4.17"
ALPINE_VERSION="3.14.8"
ALPINE_DST="${ROOT_DIR}/app/static/js/vendor/alpine.min.js"
CSS_SRC="${ROOT_DIR}/frontend/input.css"
CSS_DST="${ROOT_DIR}/app/static/css/app.css"

mkdir -p "${TOOLS_DIR}" "$(dirname "${ALPINE_DST}")" "$(dirname "${CSS_DST}")"

OS_NAME="$(uname -s | tr '[:upper:]' '[:lower:]')"
ARCH_NAME="$(uname -m)"
case "${OS_NAME}-${ARCH_NAME}" in
  linux-x86_64)  TW_BIN="tailwindcss-linux-x64" ;;
  linux-aarch64) TW_BIN="tailwindcss-linux-arm64" ;;
  darwin-arm64)  TW_BIN="tailwindcss-macos-arm64" ;;
  darwin-x86_64) TW_BIN="tailwindcss-macos-x64" ;;
  *)
    echo "Unsupported platform for standalone Tailwind CLI: ${OS_NAME}-${ARCH_NAME}" >&2
    exit 1
    ;;
esac

TW_PATH="${TOOLS_DIR}/${TW_BIN}-${TAILWIND_VERSION}"
if [ ! -x "${TW_PATH}" ]; then
  echo "Downloading Tailwind CSS ${TAILWIND_VERSION} (${TW_BIN})..."
  curl -fsSL "https://github.com/tailwindlabs/tailwindcss/releases/download/${TAILWIND_VERSION}/${TW_BIN}" -o "${TW_PATH}"
  chmod +x "${TW_PATH}"
fi

if [ ! -s "${ALPINE_DST}" ]; then
  echo "Downloading pinned Alpine.js ${ALPINE_VERSION} into ${ALPINE_DST}..."
  curl -fsSL "https://cdn.jsdelivr.net/npm/alpinejs@${ALPINE_VERSION}/dist/cdn.min.js" -o "${ALPINE_DST}"
fi

echo "Compiling ${CSS_SRC} -> ${CSS_DST}..."
cd "${ROOT_DIR}"
"${TW_PATH}" -c "${ROOT_DIR}/tailwind.config.js" -i "${CSS_SRC}" -o "${CSS_DST}" --minify
echo "Static UI build complete: $(wc -c < "${CSS_DST}") bytes CSS, $(wc -c < "${ALPINE_DST}") bytes Alpine.js"
