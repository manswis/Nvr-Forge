/**
 * Dual-<video> Preloaded Continuous Playback Engine for View 2 Recordings.
 *
 * Architectural Layer: Frontend Media Player Service (Single Responsibility).
 * Mandatory Phase R1 Guardrails Enforced Here:
 * - G1: Unlocks BOTH <video> slots on first user gesture; syncs muted/volume/playbackRate on
 *       every A<->B swap; scales next-clip preload lead to Math.max(8, 3 * playbackRate) sec.
 * - G2: Zero scrub-seek storms — mutates video elements strictly inside commitSeek().
 * - G3: Applies clip.media_offset_sec so overlap-trimmed clips seek and swap frame-accurately.
 */
(function attachRecordingsPlayer(root) {
  "use strict";

  const C = root.NVR_CONSTANTS;
  const RP = C.RECORDINGS_PLAYER;
  const REC = root.NVR_RECORDINGS;
  const API = root.NVR_API;
  const PLAYER = root.NVR_PLAYER;

  /**
   * Release media buffer on an idle or retiring HTMLVideoElement safely.
   * @param {HTMLVideoElement|null|undefined} el
   */
  function clearVideoElement(el) {
    if (!el) return;
    try {
      el.pause();
      el.removeAttribute("src");
      el.load();
    } catch (_err) {
      // Ignore torn-down DOM element errors.
    }
  }

  /**
   * Manages slot A & slot B <video> elements for glitch-free clip-to-clip playback.
   */
  class ContinuousDualVideoPlayer {
    /**
     * @param {{
     *   onStateChange?: (snap: object) => void,
     *   onFaultGapSkipped?: (info: object) => void,
     *   onGapHold?: (info: object) => void,
     *   onCompatFallback?: () => void,
     *   onError?: (msg: string) => void,
     * }} [callbacks]
     */
    constructor(callbacks = {}) {
      this._cb = callbacks;
      /** @type {[HTMLVideoElement|null, HTMLVideoElement|null]} */
      this._slots = [null, null];
      this._unlocked = [false, false];
      this._boundListeners = [null, null];
      this._activeSlot = 0;

      this._clips = [];
      this._gaps = [];
      this._activeClip = null;
      this._preloadedClipId = null;
      this._pendingSeekMediaSec = [null, null];
      this._swapTriggeredForClipId = null;

      this._state = {
        playing: false,
        muted: false,
        volume: 1.0,
        playbackRate: RP.DEFAULT_SPEED,
        compatH264: false,
        skipGaps: true,
        playheadMs: null,
        waitingAtGap: null,
        loading: false,
        activeSlot: 0,
      };
    }

    /**
     * Attach both stacked <video> DOM nodes once View 2 renders.
     * @param {HTMLVideoElement|null} slotA
     * @param {HTMLVideoElement|null} slotB
     */
    attachElements(slotA, slotB) {
      if (this._slots[0] === slotA && this._slots[1] === slotB) {
        return;
      }
      this._detachListeners();
      this._slots = [slotA || null, slotB || null];
      this._unlocked = [false, false];
      this._slots.forEach((el, idx) => {
        if (!el) return;
        this._attachSlotListeners(el, idx);
      });
      this._syncVisibility();
    }

    /**
     * Unlock BOTH <video> slots on first user gesture so A<->B swaps never hit autoplay blocks (G1).
     */
    unlockBothSlots() {
      this._slots.forEach((el, idx) => {
        if (!el || this._unlocked[idx]) return;
        this._unlocked[idx] = true;
        if (idx === this._activeSlot && el.getAttribute("src")) {
          return;
        }
        const prevMuted = el.muted;
        el.muted = true;
        try {
          if (typeof el.play === "function") {
            const p = el.play();
            if (p && typeof p.then === "function") {
              p.then(() => {
                if (idx !== this._activeSlot || !this._state.playing) {
                  el.pause();
                }
                el.muted = idx === this._activeSlot ? this._state.muted : prevMuted;
              }).catch(() => {
                el.muted = prevMuted;
              });
            }
          }
        } catch (_err) {
          el.muted = prevMuted;
        }
      });
    }

    /**
     * Replace playlist context when switching camera or date (preserves user audio/rate prefs).
     * @param {Array<object>} clips
     * @param {Array<object>} gaps
     * @param {boolean} [compatH264]
     */
    setTimelineData(clips, gaps, compatH264 = this._state.compatH264) {
      this._clips = Array.isArray(clips) ? clips : [];
      this._gaps = Array.isArray(gaps) ? gaps : [];
      this._state.compatH264 = Boolean(compatH264);
      this._preloadedClipId = null;
      this._swapTriggeredForClipId = null;
      this._pendingSeekMediaSec = [null, null];
      clearVideoElement(this._standbyEl());
      if (this._clips.length === 0) {
        clearVideoElement(this._activeEl());
        this._activeClip = null;
        this._state.playing = false;
        this._state.loading = false;
        this._state.waitingAtGap = null;
        this._emitState();
      }
    }

    /**
     * Synchronize muted, volume, and playbackRate onto any active/swapped <video> element (G1).
     * @param {HTMLVideoElement|null} el
     */
    _syncMediaProps(el) {
      if (!el) return;
      el.muted = Boolean(this._state.muted);
      el.volume = Math.max(0, Math.min(1, Number(this._state.volume) || 1));
      el.playbackRate = Number(this._state.playbackRate) || RP.DEFAULT_SPEED;
    }

    /**
     * @returns {HTMLVideoElement|null}
     */
    _activeEl() {
      return this._slots[this._activeSlot] || null;
    }

    /**
     * @returns {HTMLVideoElement|null}
     */
    _standbyEl() {
      return this._slots[this._standbySlotIndex()] || null;
    }

    _standbySlotIndex() {
      return this._activeSlot === 0 ? 1 : 0;
    }

    _syncVisibility() {
      this._slots.forEach((el, idx) => {
        if (!el) return;
        const isActive = idx === this._activeSlot;
        el.style.opacity = isActive ? "1" : "0";
        el.style.zIndex = isActive ? "10" : "0";
        el.style.pointerEvents = isActive ? "auto" : "none";
      });
    }

    /**
     * Commit playback to a specific UTC epoch timestamp (called strictly on pointerup/click/key) (G2).
     * @param {number} epochMs
     * @param {{autoplay?: boolean}} [opts]
     */
    commitSeek(epochMs, opts = {}) {
      this.unlockBothSlots();
      const shouldPlay =
        opts.autoplay !== undefined ? Boolean(opts.autoplay) : Boolean(this._state.playing);
      this._state.waitingAtGap = null;

      let resolved = REC.resolvePlaybackAtEpoch(this._clips, this._gaps, epochMs);
      let targetEpochMs = epochMs;

      if (resolved.kind === "gap") {
        if (!resolved.nextClip) {
          this._state.playing = false;
          this._state.playheadMs = epochMs;
          this._emitState();
          return;
        }
        const nextBounds = REC.clipBoundsMs(resolved.nextClip);
        if (!nextBounds) return;
        if (resolved.gap && resolved.gap.category === "fault" && this._state.skipGaps) {
          this._notifyFaultGapSkipped(resolved.gap);
        }
        targetEpochMs = nextBounds.startMs;
        resolved = {
          kind: "clip",
          clip: resolved.nextClip,
          mediaTimeSec: nextBounds.mediaOffsetSec,
          gap: null,
          nextClip: null,
        };
      }

      if (resolved.kind !== "clip" || !resolved.clip) {
        this._state.playing = false;
        this._state.loading = false;
        this._state.playheadMs = epochMs;
        this._emitState();
        return;
      }

      this._loadClipAtTime(resolved.clip, resolved.mediaTimeSec, targetEpochMs, shouldPlay);
    }

    /**
     * Play directly from a specific clip record (e.g. clicking Watch in List tab).
     * @param {object} clip
     * @param {boolean} [autoplay=true]
     */
    playClip(clip, autoplay = true) {
      const b = REC.clipBoundsMs(clip);
      if (!b) return;
      this.commitSeek(b.startMs, { autoplay });
    }

    togglePlay() {
      this.unlockBothSlots();
      if (this._state.waitingAtGap && this._state.waitingAtGap.nextClip) {
        this.jumpOverHeldGap();
        return;
      }
      if (!this._activeClip) {
        const first = this._clips[0];
        if (first) {
          this.playClip(first, true);
        }
        return;
      }
      const el = this._activeEl();
      if (!el) return;
      if (this._state.playing) {
        el.pause();
        this._state.playing = false;
        this._emitState();
        return;
      }
      this._syncMediaProps(el);
      this._state.playing = true;
      this._emitState();
      if (typeof el.play === "function") {
        el.play().catch(() => {});
      }
    }

    pause() {
      const el = this._activeEl();
      if (el) el.pause();
      this._state.playing = false;
      this._emitState();
    }

    stepSeconds(deltaSec) {
      const baseMs = Number.isFinite(this._state.playheadMs)
        ? this._state.playheadMs
        : REC.clipBoundsMs(this._activeClip)?.startMs;
      if (!Number.isFinite(baseMs)) return;
      this.commitSeek(baseMs + Number(deltaSec || 0) * 1000, { autoplay: this._state.playing });
    }

    stepFrame(direction) {
      if (this._state.playing) return;
      this.stepSeconds((direction >= 0 ? 1 : -1) * RP.FRAME_STEP_SEC);
    }

    jumpAdjacentClip(delta) {
      if (!this._clips.length) return;
      if (!this._activeClip) {
        this.playClip(this._clips[0], this._state.playing);
        return;
      }
      const target = REC.adjacentClip(this._clips, this._activeClip.id, delta);
      if (target) {
        this.playClip(target, this._state.playing);
      }
    }

    jumpOverHeldGap() {
      const held = this._state.waitingAtGap;
      if (!held || !held.nextClip) return;
      this._state.waitingAtGap = null;
      this.playClip(held.nextClip, true);
    }

    setPlaybackRate(rate) {
      const numeric = Number(rate);
      const valid = RP.SPEEDS.includes(numeric) ? numeric : RP.DEFAULT_SPEED;
      this._state.playbackRate = valid;
      this._syncMediaProps(this._activeEl());
      this._maybePreloadNext();
      this._emitState();
    }

    setMuted(muted) {
      this.unlockBothSlots();
      this._state.muted = Boolean(muted);
      this._syncMediaProps(this._activeEl());
      this._emitState();
    }

    setVolume(vol) {
      this._state.volume = Math.max(0, Math.min(1, Number(vol)));
      if (this._state.volume > 0 && this._state.muted) {
        this._state.muted = false;
      }
      this._syncMediaProps(this._activeEl());
      this._emitState();
    }

    setSkipGaps(enabled) {
      this._state.skipGaps = Boolean(enabled);
      this._emitState();
    }

    setCompatH264(enabled) {
      const next = Boolean(enabled);
      if (this._state.compatH264 === next) return;
      this._state.compatH264 = next;
      const anchorMs = this._state.playheadMs;
      this._preloadedClipId = null;
      clearVideoElement(this._standbyEl());
      if (this._activeClip && Number.isFinite(anchorMs)) {
        this.commitSeek(anchorMs, { autoplay: this._state.playing });
      } else {
        this._emitState();
      }
    }

    /**
     * Capture crisp JPEG from the currently active decoded <video> frame (zero camera wake).
     * @param {string} cameraName
     * @returns {{dataUrl: string, filename: string}|null}
     */
    captureSnapshot(cameraName) {
      const el = this._activeEl();
      if (!PLAYER || typeof PLAYER.captureVideoFrameDataUrl !== "function") {
        return null;
      }
      const dataUrl = PLAYER.captureVideoFrameDataUrl(el, RP.SNAPSHOT_JPEG_QUALITY);
      if (!dataUrl) {
        return null;
      }
      const tsIso = Number.isFinite(this._state.playheadMs)
        ? new Date(this._state.playheadMs).toISOString().replace(/[:.]/g, "-")
        : new Date().toISOString().replace(/[:.]/g, "-");
      const safeName = String(cameraName || "camera").replace(/[^a-zA-Z0-9_-]+/g, "_");
      return { dataUrl, filename: `${safeName}_${tsIso}.jpg` };
    }

    /**
     * Return immutable state snapshot for Alpine UI bindings.
     */
    getSnapshot() {
      return Object.assign({}, this._state, {
        activeClip: this._activeClip,
      });
    }

    /**
     * Release all media elements and reset buffers cleanly on route leave or signOut().
     */
    destroy() {
      this._state.playing = false;
      this._state.loading = false;
      this._state.waitingAtGap = null;
      this._activeClip = null;
      this._preloadedClipId = null;
      this._swapTriggeredForClipId = null;
      this._pendingSeekMediaSec = [null, null];
      this._slots.forEach((el) => clearVideoElement(el));
      this._emitState();
    }

    _loadClipAtTime(clip, mediaTimeSec, targetEpochMs, shouldPlay) {
      const activeEl = this._activeEl();
      if (!activeEl) {
        this._state.playheadMs = targetEpochMs;
        this._emitState();
        return;
      }

      // Fast path 1: Same clip already active -> seek cleanly in-place (zero network reload).
      if (this._activeClip && this._activeClip.id === clip.id && activeEl.getAttribute("src")) {
        this._state.playheadMs = targetEpochMs;
        this._state.playing = shouldPlay;
        this._syncMediaProps(activeEl);
        this._applyMediaSeek(activeEl, this._activeSlot, mediaTimeSec);
        if (shouldPlay && typeof activeEl.play === "function") {
          activeEl.play().catch(() => {});
        } else if (!shouldPlay) {
          activeEl.pause();
        }
        this._maybePreloadNext();
        this._emitState();
        return;
      }

      // Fast path 2: Target clip is already preloaded in standby slot -> promote standby slot.
      const standbyIdx = this._standbySlotIndex();
      const standbyEl = this._standbyEl();
      if (this._preloadedClipId === clip.id && standbyEl && standbyEl.getAttribute("src")) {
        this._promoteStandbySlot(clip, mediaTimeSec, targetEpochMs, shouldPlay, standbyIdx);
        return;
      }

      // Standard load on active slot; clear stale standby preload.
      this._activeClip = clip;
      this._preloadedClipId = null;
      this._swapTriggeredForClipId = null;
      clearVideoElement(standbyEl);

      this._state.playing = shouldPlay;
      this._state.loading = true;
      this._state.playheadMs = targetEpochMs;
      this._pendingSeekMediaSec[this._activeSlot] = mediaTimeSec > 0 ? mediaTimeSec : null;

      this._syncMediaProps(activeEl);
      activeEl.src = API.recordingStreamUrl(clip.id, this._state.compatH264);
      activeEl.load();
      if (shouldPlay && typeof activeEl.play === "function") {
        activeEl.play().catch(() => {});
      }
      this._emitState();
    }

    _promoteStandbySlot(clip, mediaTimeSec, targetEpochMs, shouldPlay, standbyIdx) {
      const retiredEl = this._activeEl();
      const nextEl = this._slots[standbyIdx];
      if (!nextEl) return;

      this._activeSlot = standbyIdx;
      this._state.activeSlot = standbyIdx;
      this._activeClip = clip;
      this._preloadedClipId = null;
      this._swapTriggeredForClipId = null;
      this._state.playing = shouldPlay;
      this._state.loading = false;
      this._state.playheadMs = targetEpochMs;

      // Sync muted, volume, and playbackRate BEFORE exposing and playing swapped slot (G1).
      this._syncMediaProps(nextEl);
      this._applyMediaSeek(nextEl, standbyIdx, mediaTimeSec);
      this._syncVisibility();

      if (shouldPlay && typeof nextEl.play === "function") {
        nextEl.play().catch(() => {});
      } else if (!shouldPlay) {
        nextEl.pause();
      }

      clearVideoElement(retiredEl);
      this._maybePreloadNext();
      this._emitState();
    }

    _applyMediaSeek(el, slotIdx, mediaTimeSec) {
      const target = Math.max(0, Number(mediaTimeSec) || 0);
      if (el.readyState >= 1) {
        try {
          el.currentTime = target;
        } catch (_err) {
          this._pendingSeekMediaSec[slotIdx] = target;
        }
      } else {
        this._pendingSeekMediaSec[slotIdx] = target > 0 ? target : null;
      }
    }

    _maybePreloadNext() {
      if (!this._activeClip) return;
      const activeEl = this._activeEl();
      const standbyEl = this._standbyEl();
      if (!activeEl || !standbyEl) return;

      const curBounds = REC.clipBoundsMs(this._activeClip);
      if (!curBounds) return;
      const endMediaSec = curBounds.mediaOffsetSec + curBounds.trimmedDurSec;
      const curTimeSec = Number(activeEl.currentTime) || 0;
      const remainingSec = Math.max(0, endMediaSec - curTimeSec);

      // Guardrail G1: scale preload threshold dynamically by playbackRate.
      const leadSec = REC.computePreloadLeadSec(this._state.playbackRate);
      if (remainingSec > leadSec) return;

      const nextClip = REC.adjacentClip(this._clips, this._activeClip.id, 1);
      if (!nextClip || this._preloadedClipId === nextClip.id) return;

      const nextBounds = REC.clipBoundsMs(nextClip);
      const standbyIdx = this._standbySlotIndex();
      this._preloadedClipId = nextClip.id;
      this._pendingSeekMediaSec[standbyIdx] =
        nextBounds && nextBounds.mediaOffsetSec > 0 ? nextBounds.mediaOffsetSec : null;
      standbyEl.muted = true;
      standbyEl.preload = "auto";
      standbyEl.src = API.recordingStreamUrl(nextClip.id, this._state.compatH264);
      standbyEl.load();
    }

    _advanceToNextClipOnBoundary() {
      if (!this._activeClip) return;
      if (this._swapTriggeredForClipId === this._activeClip.id) return;
      this._swapTriggeredForClipId = this._activeClip.id;

      const curBounds = REC.clipBoundsMs(this._activeClip);
      const nextClip = REC.adjacentClip(this._clips, this._activeClip.id, 1);
      if (!nextClip || !curBounds) {
        this._state.playing = false;
        this._emitState();
        return;
      }

      const nextBounds = REC.clipBoundsMs(nextClip);
      if (!nextBounds) return;
      const boundaryGap = REC.findGapBetween(this._gaps, curBounds.endMs, nextBounds.startMs);

      if (boundaryGap && !this._state.skipGaps) {
        const activeEl = this._activeEl();
        if (activeEl) activeEl.pause();
        this._state.playing = false;
        this._state.waitingAtGap = {
          label: boundaryGap.label,
          durationSec: boundaryGap.durationSec,
          isFault: boundaryGap.isFault,
          nextClip,
        };
        if (typeof this._cb.onGapHold === "function") {
          this._cb.onGapHold(this._state.waitingAtGap);
        }
        this._emitState();
        return;
      }

      if (boundaryGap && boundaryGap.isFault && typeof this._cb.onFaultGapSkipped === "function") {
        this._cb.onFaultGapSkipped(boundaryGap);
      }

      const standbyIdx = this._standbySlotIndex();
      const standbyEl = this._standbyEl();
      if (this._preloadedClipId === nextClip.id && standbyEl && standbyEl.getAttribute("src")) {
        this._promoteStandbySlot(
          nextClip,
          nextBounds.mediaOffsetSec,
          nextBounds.startMs,
          true,
          standbyIdx
        );
      } else {
        this._loadClipAtTime(nextClip, nextBounds.mediaOffsetSec, nextBounds.startMs, true);
      }
    }

    _notifyFaultGapSkipped(gap) {
      if (typeof this._cb.onFaultGapSkipped !== "function" || !gap) return;
      this._cb.onFaultGapSkipped({
        gap,
        isFault: true,
        durationSec: Number(gap.duration_sec) || 0,
        label: gap.label || "offline gap",
      });
    }

    _attachSlotListeners(el, slotIdx) {
      const onLoadedMetadata = () => {
        const pending = this._pendingSeekMediaSec[slotIdx];
        if (pending !== null && Number.isFinite(pending)) {
          this._pendingSeekMediaSec[slotIdx] = null;
          try {
            el.currentTime = pending;
          } catch (_err) {
            // Ignore seek before buffer available.
          }
        }
        if (slotIdx === this._activeSlot) {
          this._state.loading = false;
          this._syncMediaProps(el);
          this._emitState();
        }
      };

      const onCanPlay = () => {
        if (slotIdx !== this._activeSlot) return;
        this._state.loading = false;
        this._emitState();
      };

      const onTimeUpdate = () => {
        if (slotIdx !== this._activeSlot || !this._activeClip) return;
        const b = REC.clipBoundsMs(this._activeClip);
        if (!b) return;
        const relSec = Math.max(0, (Number(el.currentTime) || 0) - b.mediaOffsetSec);
        this._state.playheadMs = Math.min(b.endMs, b.startMs + relSec * 1000);
        this._maybePreloadNext();
        if (
          this._state.playing &&
          relSec >= b.trimmedDurSec - RP.BOUNDARY_LOOKAHEAD_SEC &&
          REC.adjacentClip(this._clips, this._activeClip.id, 1)
        ) {
          this._advanceToNextClipOnBoundary();
          return;
        }
        this._emitState();
      };

      const onEnded = () => {
        if (slotIdx !== this._activeSlot) return;
        this._advanceToNextClipOnBoundary();
      };

      const onError = () => {
        if (slotIdx !== this._activeSlot) {
          this._preloadedClipId = null;
          return;
        }
        if (!this._state.compatH264 && this._activeClip) {
          this._state.compatH264 = true;
          this._preloadedClipId = null;
          if (typeof this._cb.onCompatFallback === "function") {
            this._cb.onCompatFallback();
          }
          const anchor = this._state.playheadMs || REC.clipBoundsMs(this._activeClip)?.startMs;
          if (Number.isFinite(anchor)) {
            this._activeClip = null;
            this.commitSeek(anchor, { autoplay: this._state.playing });
            return;
          }
        }
        this._state.playing = false;
        this._state.loading = false;
        if (typeof this._cb.onError === "function") {
          this._cb.onError("Unable to decode recording clip");
        }
        this._emitState();
      };

      el.addEventListener("loadedmetadata", onLoadedMetadata);
      el.addEventListener("canplay", onCanPlay);
      el.addEventListener("timeupdate", onTimeUpdate);
      el.addEventListener("ended", onEnded);
      el.addEventListener("error", onError);
      this._boundListeners[slotIdx] = {
        onLoadedMetadata,
        onCanPlay,
        onTimeUpdate,
        onEnded,
        onError,
      };
    }

    _detachListeners() {
      this._slots.forEach((el, idx) => {
        const l = this._boundListeners[idx];
        if (!el || !l) return;
        el.removeEventListener("loadedmetadata", l.onLoadedMetadata);
        el.removeEventListener("canplay", l.onCanPlay);
        el.removeEventListener("timeupdate", l.onTimeUpdate);
        el.removeEventListener("ended", l.onEnded);
        el.removeEventListener("error", l.onError);
        this._boundListeners[idx] = null;
      });
    }

    _emitState() {
      if (typeof this._cb.onStateChange === "function") {
        this._cb.onStateChange(this.getSnapshot());
      }
    }
  }

  root.NVR_RECORDINGS_PLAYER = Object.freeze({
    ContinuousDualVideoPlayer,
    createContinuousPlayer: (callbacks) => new ContinuousDualVideoPlayer(callbacks),
    clearVideoElement,
  });
})(typeof window !== "undefined" ? window : globalThis);
