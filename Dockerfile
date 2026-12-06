# syntax=docker/dockerfile:1

ARG APP_VERSION=0.1.0
ARG MEDIAMTX_VERSION=v1.22.1

# ---------------------------------------------------------------------------
# Base image: Python 3.13 + FFmpeg + gosu + pinned MediaMTX (multi-arch)
# ---------------------------------------------------------------------------
FROM python:3.13-slim-trixie AS base

ARG TARGETARCH
ARG APP_VERSION
ARG MEDIAMTX_VERSION

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PUID=1000 \
    PGID=1000 \
    UMASK=022 \
    NVR_APP_VERSION=${APP_VERSION} \
    NVR_DATA_DIR=/app/data \
    NVR_STORAGE_DIR=/storage \
    NVR_PORT=7799

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       ca-certificates \
       curl \
       ffmpeg \
       gosu \
       tzdata \
    && case "${TARGETARCH}" in \
      amd64|arm64) MTX_ARCH="${TARGETARCH}" ;; \
      *) echo "Unsupported TARGETARCH: ${TARGETARCH}" >&2; exit 1 ;; \
    esac \
    && curl -fsSL --retry 3 --retry-delay 2 \
       "https://github.com/bluenviron/mediamtx/releases/download/${MEDIAMTX_VERSION}/mediamtx_${MEDIAMTX_VERSION}_linux_${MTX_ARCH}.tar.gz" \
       -o /tmp/mediamtx.tar.gz \
    && tar -xzf /tmp/mediamtx.tar.gz -C /usr/local/bin mediamtx \
    && chmod +x /usr/local/bin/mediamtx \
    && rm -f /tmp/mediamtx.tar.gz \
    && apt-get purge -y --auto-remove curl \
    && rm -rf /var/lib/apt/lists/* \
    && mediamtx --version \
    && ffmpeg -version

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt

COPY app/ ./app/
COPY spike/ ./spike/
RUN test -s app/static/css/app.css && test -s app/static/js/vendor/alpine.min.js

# ---------------------------------------------------------------------------
# Test / Verification stage (Phase 0b+ pytest, coverage, ruff, mypy)
# ---------------------------------------------------------------------------
FROM base AS test

COPY requirements-dev.txt pyproject.toml ./
RUN pip install --no-cache-dir -r requirements-dev.txt

COPY tests/ ./tests/

CMD ["pytest", "--cov=app", "--cov-branch", "--cov-fail-under=95"]

# ---------------------------------------------------------------------------
# Runtime stage (Unified NVR container behind Nginx on isolated_lan)
# ---------------------------------------------------------------------------
FROM base AS runtime

COPY entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod +x /usr/local/bin/entrypoint.sh \
    && mkdir -p /app/data /storage /run/nvr-forge/leases

EXPOSE 7799 8555/tcp 8555/udp

STOPSIGNAL SIGTERM

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
