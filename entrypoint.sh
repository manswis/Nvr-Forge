#!/usr/bin/env bash
set -euo pipefail

PUID="${PUID:-1000}"
PGID="${PGID:-1000}"
UMASK="${UMASK:-022}"
DATA_DIR="${NVR_DATA_DIR:-/app/data}"
STORAGE_DIR="${NVR_STORAGE_DIR:-/storage}"
RUN_DIR="/run/nvr-forge"
APP_USER="nvrforge"
APP_GROUP="nvrforge"

if ! [[ "${PUID}" =~ ^[0-9]+$ ]] || ! [[ "${PGID}" =~ ^[0-9]+$ ]]; then
  echo "ERROR: PUID and PGID must be non-negative integers (got PUID=${PUID}, PGID=${PGID})" >&2
  exit 1
fi

if ! [[ "${UMASK}" =~ ^[0-7]{3,4}$ ]]; then
  echo "ERROR: UMASK must be a valid 3- or 4-digit octal mask (got UMASK=${UMASK})" >&2
  exit 1
fi

umask "${UMASK}"

# Ensure group exists for PGID
if ! getent group "${PGID}" >/dev/null 2>&1; then
  if getent group "${APP_GROUP}" >/dev/null 2>&1; then
    groupmod -o -g "${PGID}" "${APP_GROUP}"
  else
    groupadd -o -g "${PGID}" "${APP_GROUP}"
  fi
fi

# Ensure user exists for PUID
if ! getent passwd "${PUID}" >/dev/null 2>&1; then
  if id -u "${APP_USER}" >/dev/null 2>&1; then
    usermod -o -u "${PUID}" -g "${PGID}" "${APP_USER}"
  else
    useradd -o -u "${PUID}" -g "${PGID}" -M -s /usr/sbin/nologin "${APP_USER}"
  fi
fi

mkdir -p "${DATA_DIR}" "${DATA_DIR}/snapshots" "${DATA_DIR}/logs" "${RUN_DIR}/leases" "${STORAGE_DIR}"
chown -R "${PUID}:${PGID}" "${DATA_DIR}" "${RUN_DIR}"
# Top-level non-recursive chown only (never recursive across large recording mounts)
chown "${PUID}:${PGID}" "${STORAGE_DIR}" 2>/dev/null || true

# Run explicit command when invoked via `docker compose run ...`
if [ "$#" -gt 0 ]; then
  exec gosu "${PUID}:${PGID}" "$@"
fi

# Launch unified supervisor once Phase 1+ supervisor module is present
if python3 -c "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('app.services.process_supervisor') else 1)"; then
  exec gosu "${PUID}:${PGID}" python3 -m app.services.process_supervisor
fi

echo "NVR-Forge Phase 0b image ready (process_supervisor arrives in Phase 1)."
echo "Use 'docker compose --profile test run --rm nvr-test' for tests or 'docker compose run --rm nvr-forge python -m spike.kp2p_spike ...' for live spikes."
exec gosu "${PUID}:${PGID}" sleep infinity
