/**
 * Multi-Camera Synchronized Playback Coordinator (Phase R4.3-R4.4).
 *
 * Architectural Layer: Frontend Sync Playback Service (Single Responsibility).
 * Invariants:
 * - Caps total active hardware decoders at C.RECORDINGS_PLAYER.MAX_SYNC_VIDEO_TILES (4).
 * - Secondary tiles are strictly muted (Single-Audio Rule: only Primary plays audio).
 * - Drift > 750 ms resyncs in-place; gaps pause secondary tiles with a "No footage" status.
 */
(function attachRecordingsSync(root) {
  "use strict";

  const C = root.NVR_CONSTANTS;
  const RP = C.RECORDINGS_PLAYER;
  const REC = root.NVR_RECORDINGS;
  const API = root.NVR_API;
  const PLAYER = root.NVR_RECORDINGS_PLAYER;

  class SyncPlaybackCoordinator {
    /**
     * @param {{
     *   onTilesChanged?: (states: Record<string, object>) => void,
     * }} [callbacks]
     */
    constructor(callbacks = {}) {
      this._cb = callbacks;
      this._enabled = false;
      this._contextKey = "";
      this._date = "";
      this._tz = "UTC";
      this._lockedOnly = false;
      this._compatH264 = false;
      this._playbackRate = RP.DEFAULT_SPEED;

      /** @type {Map<string, {clips: Array<object>, gaps: Array<object>}>} */
      this._cache = new Map();
      /** @type {Set<string>} */
      this._loadingIds = new Set();
      /** @type {Map<string, {el: HTMLVideoElement, clipId: string|null, pendingSeekSec: number|null}>} */
      this._tiles = new Map();
      /** @type {Record<string, {status: "idle"|"loading"|"playing"|"paused"|"no_footage", label: string}>} */
      this._tileStates = {};
      this._abortCtrl = null;
    }

    setContext(dateStr, tz, lockedOnly) {
      const nextKey = `${dateStr}|${tz}|${Boolean(lockedOnly)}`;
      if (nextKey === this._contextKey) return;
      this._contextKey = nextKey;
      this._date = dateStr;
      this._tz = tz;
      this._lockedOnly = Boolean(lockedOnly);
      this._cache.clear();
      this._loadingIds.clear();
      this._tileStates = {};
      if (this._abortCtrl) {
        this._abortCtrl.abort();
        this._abortCtrl = null;
      }
      this._emit();
    }

    setEnabled(enabled) {
      const next = Boolean(enabled);
      if (this._enabled === next) return;
      this._enabled = next;
      if (!next) {
        this.pauseAll();
        this._clearAllVideoElements();
      }
    }

    setCompatH264(compat) {
      const next = Boolean(compat);
      if (this._compatH264 === next) return;
      this._compatH264 = next;
      for (const entry of this._tiles.values()) {
        entry.clipId = null;
        PLAYER.clearVideoElement(entry.el);
      }
    }

    setPlaybackRate(rate) {
      this._playbackRate = RP.SPEEDS.includes(Number(rate)) ? Number(rate) : RP.DEFAULT_SPEED;
      for (const entry of this._tiles.values()) {
        if (entry.el) entry.el.playbackRate = this._playbackRate;
      }
    }

    attachTileElement(camId, el) {
      if (!camId) return;
      if (!el) {
        const existing = this._tiles.get(camId);
        if (existing) {
          PLAYER.clearVideoElement(existing.el);
          this._tiles.delete(camId);
        }
        return;
      }
      const prev = this._tiles.get(camId);
      if (prev && prev.el === el) return;
      if (prev) PLAYER.clearVideoElement(prev.el);
      el.muted = true;
      el.playbackRate = this._playbackRate;
      const entry = { el, clipId: null, pendingSeekSec: null };
      el.addEventListener("loadedmetadata", () => {
        if (entry.pendingSeekSec !== null && Number.isFinite(entry.pendingSeekSec)) {
          const sec = entry.pendingSeekSec;
          entry.pendingSeekSec = null;
          try {
            el.currentTime = sec;
          } catch (_err) {
            // Ignore seek before buffer ready.
          }
        }
      });
      this._tiles.set(camId, entry);
    }

    async ensureLoaded(cameraIds) {
      if (!this._enabled || !this._date) return;
      const needed = (cameraIds || []).filter(
        (id) => id && !this._cache.has(id) && !this._loadingIds.has(id)
      );
      if (needed.length === 0) return;
      if (!this._abortCtrl) {
        this._abortCtrl = new AbortController();
      }
      const signal = this._abortCtrl.signal;
      const ctxSnap = this._contextKey;
      await Promise.all(
        needed.map(async (camId) => {
          this._loadingIds.add(camId);
          this._setTileState(camId, "loading", "Loading...");
          try {
            const data = await API.getRecordingsIndex(
              camId,
              this._date,
              this._tz,
              this._lockedOnly,
              { signal }
            );
            if (signal.aborted || this._contextKey !== ctxSnap) return;
            this._cache.set(camId, {
              clips: Array.isArray(data.clips) ? data.clips : [],
              gaps: Array.isArray(data.gaps) ? data.gaps : [],
            });
          } catch (err) {
            if (err && err.name === "AbortError") return;
            this._cache.set(camId, { clips: [], gaps: [] });
          } finally {
            this._loadingIds.delete(camId);
          }
        })
      );
    }

    syncToMaster(secondaryCamIds, masterEpochMs, isPlaying, forceSeek = false) {
      if (!this._enabled) return;
      const activeIds = new Set(secondaryCamIds || []);
      for (const [cid, entry] of this._tiles.entries()) {
        if (!activeIds.has(cid)) {
          PLAYER.clearVideoElement(entry.el);
          entry.clipId = null;
        }
      }
      for (const camId of activeIds) {
        this._syncOneCamera(camId, masterEpochMs, isPlaying, forceSeek);
      }
      this._emit();
    }

    _syncOneCamera(camId, masterEpochMs, isPlaying, forceSeek) {
      const entry = this._tiles.get(camId);
      const cached = this._cache.get(camId);
      if (!entry || !entry.el || !cached) return;

      const resolved = REC.resolvePlaybackAtEpoch(cached.clips, cached.gaps, masterEpochMs);
      if (resolved.kind !== "clip" || !resolved.clip) {
        if (!entry.el.paused) entry.el.pause();
        const reason = (resolved.gap && resolved.gap.label) || "No footage";
        this._setTileState(camId, "no_footage", reason);
        return;
      }

      const clip = resolved.clip;
      const targetSec = Math.max(0, Number(resolved.mediaTimeSec) || 0);
      entry.el.muted = true;
      entry.el.playbackRate = this._playbackRate;

      if (entry.clipId !== clip.id || !entry.el.getAttribute("src")) {
        entry.clipId = clip.id;
        entry.pendingSeekSec = targetSec > 0 ? targetSec : null;
        entry.el.src = API.recordingStreamUrl(clip.id, this._compatH264);
        entry.el.load();
      } else if (entry.el.readyState >= 1) {
        const driftMs = Math.abs((Number(entry.el.currentTime) || 0) - targetSec) * 1000;
        if (forceSeek || driftMs > RP.SYNC_DRIFT_THRESHOLD_MS) {
          try {
            entry.el.currentTime = targetSec;
          } catch (_err) {
            // Ignore transient seek errors.
          }
        }
      }

      if (isPlaying) {
        if (entry.el.paused && typeof entry.el.play === "function") {
          entry.el.play().catch(() => {});
        }
        this._setTileState(camId, "playing", clip.stream_type === 0 ? "HD" : "SD");
      } else {
        if (!entry.el.paused) entry.el.pause();
        this._setTileState(camId, "paused", "Paused");
      }
    }

    pauseAll() {
      for (const [camId, entry] of this._tiles.entries()) {
        if (entry.el && !entry.el.paused) {
          entry.el.pause();
        }
        if (this._tileStates[camId] && this._tileStates[camId].status === "playing") {
          this._setTileState(camId, "paused", "Paused");
        }
      }
      this._emit();
    }

    _clearAllVideoElements() {
      for (const entry of this._tiles.values()) {
        entry.clipId = null;
        entry.pendingSeekSec = null;
        PLAYER.clearVideoElement(entry.el);
      }
      this._tileStates = {};
      this._emit();
    }

    destroy() {
      if (this._abortCtrl) {
        this._abortCtrl.abort();
        this._abortCtrl = null;
      }
      this._clearAllVideoElements();
      this._tiles.clear();
      this._cache.clear();
      this._loadingIds.clear();
    }

    _setTileState(camId, status, label) {
      this._tileStates[camId] = { status, label };
    }

    _emit() {
      if (typeof this._cb.onTilesChanged === "function") {
        this._cb.onTilesChanged(Object.assign({}, this._tileStates));
      }
    }
  }

  root.NVR_RECORDINGS_SYNC = Object.freeze({
    SyncPlaybackCoordinator,
    createSyncCoordinator: (callbacks) => new SyncPlaybackCoordinator(callbacks),
  });
})(typeof window !== "undefined" ? window : globalThis);
