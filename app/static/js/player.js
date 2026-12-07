/**
 * WebRTC WHEP live stream player, HEVC capability detector, and single-focus audio manager.
 *
 * Architectural Layer: Media Streaming Frontend Service.
 * Invariant: All video tiles initialize muted for instant autoplay; unmuting one tile mutes
 * all siblings; closing a widget tears down its RTCPeerConnection and issues WHEP DELETE.
 */
(function attachLivePlayer(root) {
  "use strict";

  const C = root.NVR_CONSTANTS;
  const FRAME_JPEG_QUALITY = 0.72;
  const SNAPSHOT_JPEG_QUALITY = 0.92;

  /**
   * Map backend ``X-NVR-Wake-Status`` header values to typed frontend tile states.
   * @param {string|null|undefined} wakeHeader
   * @returns {"disabled"|"paused"|"busy"|"wake_timeout"|"offline"}
   */
  function mapWakeStatusHeader(wakeHeader) {
    const token = String(wakeHeader || "").trim().toLowerCase();
    if (token === "disabled") return "disabled";
    if (token === "paused") return "paused";
    if (token === "busy") return "busy";
    if (token === "timeout") return "wake_timeout";
    return "offline";
  }

  /**
   * Extract a human-readable error detail from a non-OK WHEP response.
   * @param {Response} resp
   * @returns {Promise<string>}
   */
  async function extractWhepErrorDetail(resp) {
    try {
      const contentType = String(resp.headers.get("content-type") || "").toLowerCase();
      if (contentType.includes("application/json")) {
        const body = await resp.json();
        if (body && typeof body.detail === "string" && body.detail.trim()) {
          return body.detail.trim();
        }
      }
    } catch (_err) {
      // Ignore malformed JSON error bodies.
    }
    return `WHEP HTTP ${resp.status}`;
  }

  /**
   * Capture current decoded video frame as a compact JPEG data URL for instant tab-return preview.
   * Returns null safely if video has not decoded a frame yet or canvas export fails.
   * @param {HTMLVideoElement|null|undefined} videoEl
   * @returns {string|null}
   */
  function captureVideoFrameDataUrl(videoEl, quality = FRAME_JPEG_QUALITY) {
    if (!videoEl || videoEl.readyState < 2 || !videoEl.videoWidth || !videoEl.videoHeight) {
      return null;
    }
    try {
      const canvas = document.createElement("canvas");
      canvas.width = videoEl.videoWidth;
      canvas.height = videoEl.videoHeight;
      const ctx = canvas.getContext("2d");
      if (!ctx) return null;
      ctx.drawImage(videoEl, 0, 0, canvas.width, canvas.height);
      const q = Number.isFinite(Number(quality)) ? Number(quality) : FRAME_JPEG_QUALITY;
      return canvas.toDataURL("image/jpeg", q);
    } catch (_err) {
      return null;
    }
  }

  /**
   * Return true only when a WHEP answer SDP negotiates an active WebRTC Opus audio media
   * section (non-zero port, sending direction, and ``opus/`` rtpmap). MediaMTX answers a
   * browser's ``recvonly`` audio transceiver with an empty ``PCMU`` placeholder on raw AAC
   * streams, so requiring ``opus/`` ensures unmuting upgrades raw streams to ``_live`` Opus.
   * @param {string|null|undefined} sdp
   * @returns {boolean}
   */
  function answerSdpHasActiveAudio(sdp) {
    const text = String(sdp || "");
    const match = text.match(/(?:^|\r?\n)m=audio\s+(\d+)\b([\s\S]*?)(?=\r?\nm=|$)/i);
    if (!match) {
      return false;
    }
    const port = Number(match[1]);
    const section = match[2] || "";
    if (!Number.isFinite(port) || port <= 0) {
      return false;
    }
    if (/(?:^|\r?\n)a=(inactive|recvonly)\b/i.test(section)) {
      return false;
    }
    return /(?:^|\r?\n)a=rtpmap:\d+\s+opus\//i.test(section);
  }

  /**
   * Probe browser WebRTC HEVC/H.265 decode capability using RTCRtpReceiver.getCapabilities.
   * @returns {boolean}
   */
  function supportsWebRtcHevc() {
    if (
      typeof RTCRtpReceiver === "undefined" ||
      typeof RTCRtpReceiver.getCapabilities !== "function"
    ) {
      return false;
    }
    const caps = RTCRtpReceiver.getCapabilities("video");
    if (!caps || !Array.isArray(caps.codecs)) {
      return false;
    }
    return caps.codecs.some((codec) => {
      const mime = String(codec.mimeType || "").toLowerCase();
      return mime === "video/h265" || mime === "video/hevc";
    });
  }

  /**
   * Wait briefly for ICE gathering to finish so WHEP SDP offer contains host candidates.
   * @param {RTCPeerConnection} pc
   * @returns {Promise<void>}
   */
  function waitForIceGathering(pc) {
    if (pc.iceGatheringState === "complete") {
      return Promise.resolve();
    }
    return new Promise((resolve) => {
      let settled = false;
      let settleTimer = null;
      const finish = () => {
        if (settled) return;
        settled = true;
        clearTimeout(hardTimer);
        if (settleTimer) clearTimeout(settleTimer);
        pc.removeEventListener("icegatheringstatechange", onChange);
        pc.removeEventListener("icecandidate", onCandidate);
        resolve();
      };
      const hardTimer = setTimeout(finish, C.TIMINGS_MS.WEBRTC_ICE_GATHER_WAIT);

      function onChange() {
        if (pc.iceGatheringState === "complete") {
          finish();
        }
      }
      function onCandidate(ev) {
        if (!ev || !ev.candidate) {
          finish();
          return;
        }
        if (!settleTimer) {
          settleTimer = setTimeout(finish, C.TIMINGS_MS.WEBRTC_ICE_SETTLE_AFTER_CANDIDATE);
        }
      }
      pc.addEventListener("icegatheringstatechange", onChange);
      pc.addEventListener("icecandidate", onCandidate);
    });
  }

  class LivePlayerPool {
    constructor() {
      /** @type {Map<string, {pc: RTCPeerConnection, sessionUrl: string|null, videoEl: HTMLVideoElement, useCompat: boolean}>} */
      this._sessions = new Map();
      /** @type {Set<string>} */
      this._unmutedIds = new Set();
      this._lastUnmutedId = null;
    }

    /**
     * Return array of currently unmuted camera IDs.
     * @returns {string[]}
     */
    get unmutedCameraIds() {
      return Array.from(this._unmutedIds);
    }

    /**
     * Return most recently unmuted camera ID (or null if all tiles are muted).
     * @returns {string|null}
     */
    get unmutedCameraId() {
      return this._lastUnmutedId;
    }

    /**
     * Tear down one camera's WebRTC PeerConnection and notify MediaMTX WHEP DELETE.
     * @param {string} cameraId
     */
    async disconnect(cameraId) {
      const existing = this._sessions.get(cameraId);
      if (!existing) {
        return;
      }
      this._sessions.delete(cameraId);
      this._unmutedIds.delete(cameraId);
      if (this._lastUnmutedId === cameraId) {
        const remaining = Array.from(this._unmutedIds);
        this._lastUnmutedId = remaining.length ? remaining[remaining.length - 1] : null;
      }
      try {
        existing.pc.onconnectionstatechange = null;
        existing.pc.ontrack = null;
        existing.pc.close();
      } catch (_err) {
        // Ignore already-closed PC.
      }
      if (existing.videoEl) {
        existing.videoEl.srcObject = null;
      }
      if (existing.sessionUrl) {
        fetch(existing.sessionUrl, { method: "DELETE", credentials: "same-origin" }).catch(
          () => {}
        );
      }
    }

    /**
     * Tear down every active PeerConnection (called on sign-out or route unmount).
     */
    async disconnectAll() {
      const ids = Array.from(this._sessions.keys());
      await Promise.all(ids.map((id) => this.disconnect(id)));
    }

    /**
     * Return true when an active PeerConnection session exists for ``cameraId``.
     * @param {string} cameraId
     * @returns {boolean}
     */
    hasSession(cameraId) {
      return this._sessions.has(cameraId);
    }

    /**
     * Return true when the active WebRTC PeerConnection negotiated an audio track (Opus/G.711).
     * @param {string} cameraId
     * @returns {boolean}
     */
    hasAudioTrack(cameraId) {
      const sess = this._sessions.get(cameraId);
      return Boolean(sess && sess.hasAudioTrack);
    }

    /**
     * Start WebRTC WHEP playback on ``videoEl`` (always starts muted unless user triggered unmute).
     * Uses a single persistent MediaStream so video + audio track arrivals never restart ``videoEl``,
     * and selects ``<id>_audio`` (zero-video-transcode copy + Opus) on HEVC browsers when unmuted,
     * ``<id>_live`` (H.264 + Opus) for non-HEVC compat browsers, or raw ``<id>`` when muted.
     * @param {string} cameraId
     * @param {HTMLVideoElement} videoEl
     * @param {boolean} useCompatH264
     * @param {(state: string, detail?: string) => void} onState
     * @param {boolean} [startUnmuted]
     * @param {boolean} [allowMultiple]
     * @param {(() => void)|null} [onAudioBlocked]
     * @param {boolean} [preferOpusAudio]
     */
    async connect(
      cameraId,
      videoEl,
      useCompatH264,
      onState,
      startUnmuted = false,
      allowMultiple = false,
      onAudioBlocked = null,
      preferOpusAudio = false
    ) {
      await this.disconnect(cameraId);
      if (typeof RTCPeerConnection === "undefined") {
        onState("error", "WebRTC unsupported in this browser");
        return;
      }
      onState("connecting");
      const pc = new RTCPeerConnection({ iceServers: [] });
      const remoteStream = typeof MediaStream !== "undefined" ? new MediaStream() : null;
      const entry = {
        pc,
        sessionUrl: null,
        videoEl,
        useCompat: Boolean(useCompatH264),
        hasAudioTrack: false,
      };
      this._sessions.set(cameraId, entry);

      if (startUnmuted) {
        if (!allowMultiple) {
          this._unmutedIds.clear();
          for (const [id, sess] of this._sessions.entries()) {
            if (id !== cameraId && sess.videoEl) {
              sess.videoEl.muted = true;
            }
          }
        }
        this._unmutedIds.add(cameraId);
        this._lastUnmutedId = cameraId;
      }
      videoEl.muted = !startUnmuted;
      videoEl.playsInline = true;
      if (remoteStream) {
        videoEl.srcObject = remoteStream;
      }

      pc.addTransceiver("video", { direction: "recvonly" });
      pc.addTransceiver("audio", { direction: "recvonly" });

      let playMarked = false;
      const markPlaying = () => {
        if (!playMarked && this._sessions.get(cameraId) === entry) {
          playMarked = true;
          onState("playing");
        }
      };
      videoEl.addEventListener("loadeddata", markPlaying, { once: true });
      videoEl.addEventListener("playing", markPlaying, { once: true });

      const attemptPlay = () => {
        const p = videoEl.play();
        if (!p || typeof p.catch !== "function") {
          return;
        }
        p.catch((err) => {
          if (this._sessions.get(cameraId) !== entry) {
            return;
          }
          console.warn("[NVR-AUDIO] play() rejected", {
            cameraId,
            muted: videoEl.muted,
            name: err && err.name,
            message: err && err.message,
          });
          if (!videoEl.muted) {
            videoEl.muted = true;
            this._unmutedIds.delete(cameraId);
            if (this._lastUnmutedId === cameraId) {
              const remaining = Array.from(this._unmutedIds);
              this._lastUnmutedId = remaining.length ? remaining[remaining.length - 1] : null;
            }
            if (typeof onAudioBlocked === "function") {
              onAudioBlocked();
            }
            videoEl.play().catch(() => {});
          }
        });
      };

      pc.ontrack = (ev) => {
        console.info("[NVR-AUDIO] ontrack", {
          cameraId,
          kind: ev.track && ev.track.kind,
          readyState: ev.track && ev.track.readyState,
          muted: videoEl.muted,
          useCompat: entry.useCompat,
          hasAudioTrack: entry.hasAudioTrack,
        });
        if (remoteStream && ev.track) {
          const alreadyAdded =
            typeof remoteStream.getTracks === "function" &&
            remoteStream.getTracks().some((t) => t.id === ev.track.id);
          if (!alreadyAdded) {
            remoteStream.addTrack(ev.track);
          }
          attemptPlay();
        } else if (ev.streams && ev.streams[0]) {
          if (videoEl.srcObject !== ev.streams[0]) {
            videoEl.srcObject = ev.streams[0];
          }
          attemptPlay();
        }
      };

      pc.onconnectionstatechange = () => {
        if (this._sessions.get(cameraId) !== entry) {
          return;
        }
        if (pc.connectionState === "failed" || pc.connectionState === "disconnected") {
          onState("offline", "Stream disconnected");
        }
      };

      try {
        const offer = await pc.createOffer();
        await pc.setLocalDescription(offer);
        await waitForIceGathering(pc);

        const slug = useCompatH264
          ? `${cameraId}_live`
          : preferOpusAudio
            ? `${cameraId}_audio`
            : cameraId;
        const resp = await fetch(`/stream/${encodeURIComponent(slug)}/whep`, {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/sdp" },
          body: pc.localDescription ? pc.localDescription.sdp : offer.sdp,
        });
        if (!resp.ok) {
          const mappedState = mapWakeStatusHeader(resp.headers.get("x-nvr-wake-status"));
          const detail = await extractWhepErrorDetail(resp);
          if (this._sessions.get(cameraId) === entry) {
            await this.disconnect(cameraId);
            onState(mappedState, detail);
          }
          return;
        }
        entry.sessionUrl = resp.headers.get("location");
        const answerSdp = await resp.text();
        if (this._sessions.get(cameraId) !== entry) {
          return;
        }
        entry.hasAudioTrack = answerSdpHasActiveAudio(answerSdp);
        console.info("[NVR-AUDIO] sdp", {
          cameraId,
          slug,
          useCompat: entry.useCompat,
          hasAudioTrack: entry.hasAudioTrack,
        });
        await pc.setRemoteDescription({ type: "answer", sdp: answerSdp });
      } catch (err) {
        if (this._sessions.get(cameraId) === entry) {
          await this.disconnect(cameraId);
          onState("offline", err instanceof Error ? err.message : "WHEP connection failed");
        }
      }
    }

    /**
     * Toggle mute for one tile. In single-focus mode (allowMultiple=false, default),
     * unmuting one tile automatically mutes all sibling tiles. When allowMultiple=true,
     * each tile toggles independently so multiple cameras can play audio together.
     * @param {string} cameraId
     * @param {boolean} [allowMultiple]
     * @returns {string[]} Currently unmuted camera IDs
     */
    toggleMute(cameraId, allowMultiple = false) {
      const target = this._sessions.get(cameraId);
      if (!target || !target.videoEl) {
        return this.unmutedCameraIds;
      }
      if (this._unmutedIds.has(cameraId)) {
        target.videoEl.muted = true;
        this._unmutedIds.delete(cameraId);
        if (this._lastUnmutedId === cameraId) {
          const remaining = Array.from(this._unmutedIds);
          this._lastUnmutedId = remaining.length ? remaining[remaining.length - 1] : null;
        }
        return this.unmutedCameraIds;
      }
      if (!allowMultiple) {
        this._unmutedIds.clear();
        for (const [id, sess] of this._sessions.entries()) {
          if (sess.videoEl) {
            sess.videoEl.muted = id !== cameraId;
          }
        }
      } else {
        target.videoEl.muted = false;
      }
      this._unmutedIds.add(cameraId);
      this._lastUnmutedId = cameraId;
      return this.unmutedCameraIds;
    }

    /**
     * Apply global multi-audio policy change immediately to active tiles.
     * Turning multi-audio OFF collapses audio back to at most one tile (last unmuted).
     * @param {boolean} allowMultiple
     * @returns {string[]} Currently unmuted camera IDs
     */
    applyMultiAudioPolicy(allowMultiple) {
      if (allowMultiple) {
        return this.unmutedCameraIds;
      }
      const keepId = this._lastUnmutedId;
      this._unmutedIds.clear();
      for (const [id, sess] of this._sessions.entries()) {
        const shouldUnmute = keepId !== null && id === keepId;
        if (sess.videoEl) {
          sess.videoEl.muted = !shouldUnmute;
        }
        if (shouldUnmute) {
          this._unmutedIds.add(id);
        }
      }
      return this.unmutedCameraIds;
    }
  }

  root.NVR_PLAYER = Object.freeze({
    SNAPSHOT_JPEG_QUALITY,
    supportsWebRtcHevc,
    answerSdpHasActiveAudio,
    captureVideoFrameDataUrl,
    mapWakeStatusHeader,
    LivePlayerPool,
  });
})(typeof window !== "undefined" ? window : globalThis);
