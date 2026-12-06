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
      const timer = setTimeout(() => {
        pc.removeEventListener("icegatheringstatechange", onChange);
        resolve();
      }, C.TIMINGS_MS.WEBRTC_ICE_GATHER_WAIT);

      function onChange() {
        if (pc.iceGatheringState === "complete") {
          clearTimeout(timer);
          pc.removeEventListener("icegatheringstatechange", onChange);
          resolve();
        }
      }
      pc.addEventListener("icegatheringstatechange", onChange);
    });
  }

  class LivePlayerPool {
    constructor() {
      /** @type {Map<string, {pc: RTCPeerConnection, sessionUrl: string|null, videoEl: HTMLVideoElement, useCompat: boolean}>} */
      this._sessions = new Map();
      this._unmutedCameraId = null;
    }

    /**
     * Return camera ID currently unmuted (or null if all tiles are muted).
     * @returns {string|null}
     */
    get unmutedCameraId() {
      return this._unmutedCameraId;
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
      if (this._unmutedCameraId === cameraId) {
        this._unmutedCameraId = null;
      }
      try {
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
     * Start WebRTC WHEP playback on ``videoEl`` (always starts muted for reliable autoplay).
     * @param {string} cameraId
     * @param {HTMLVideoElement} videoEl
     * @param {boolean} useCompatH264
     * @param {(state: string, detail?: string) => void} onState
     */
    async connect(cameraId, videoEl, useCompatH264, onState) {
      await this.disconnect(cameraId);
      if (typeof RTCPeerConnection === "undefined") {
        onState("error", "WebRTC unsupported in this browser");
        return;
      }
      onState("connecting");
      const pc = new RTCPeerConnection({ iceServers: [] });
      const entry = { pc, sessionUrl: null, videoEl, useCompat: Boolean(useCompatH264) };
      this._sessions.set(cameraId, entry);

      videoEl.muted = true;
      videoEl.playsInline = true;

      pc.addTransceiver("video", { direction: "recvonly" });
      pc.addTransceiver("audio", { direction: "recvonly" });

      pc.ontrack = (ev) => {
        if (ev.streams && ev.streams[0]) {
          videoEl.srcObject = ev.streams[0];
          videoEl.play().catch(() => {});
          onState("playing");
        }
      };

      pc.onconnectionstatechange = () => {
        if (pc.connectionState === "failed" || pc.connectionState === "disconnected") {
          onState("offline", "Stream disconnected");
        }
      };

      try {
        const offer = await pc.createOffer();
        await pc.setLocalDescription(offer);
        await waitForIceGathering(pc);

        const slug = useCompatH264 ? `${cameraId}_live` : cameraId;
        const resp = await fetch(`/stream/${encodeURIComponent(slug)}/whep`, {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/sdp" },
          body: pc.localDescription ? pc.localDescription.sdp : offer.sdp,
        });
        if (!resp.ok) {
          throw new Error(`WHEP HTTP ${resp.status}`);
        }
        entry.sessionUrl = resp.headers.get("location");
        const answerSdp = await resp.text();
        if (this._sessions.get(cameraId) !== entry) {
          return;
        }
        await pc.setRemoteDescription({ type: "answer", sdp: answerSdp });
      } catch (err) {
        if (this._sessions.get(cameraId) === entry) {
          await this.disconnect(cameraId);
          onState("offline", err instanceof Error ? err.message : "WHEP connection failed");
        }
      }
    }

    /**
     * Toggle mute with single-focus audio guarantee (at most one tile unmuted at a time).
     * @param {string} cameraId
     * @returns {string|null} Currently unmuted cameraId or null
     */
    toggleMute(cameraId) {
      const target = this._sessions.get(cameraId);
      if (!target || !target.videoEl) {
        return this._unmutedCameraId;
      }
      if (this._unmutedCameraId === cameraId) {
        target.videoEl.muted = true;
        this._unmutedCameraId = null;
        return null;
      }
      for (const [id, sess] of this._sessions.entries()) {
        if (sess.videoEl) {
          sess.videoEl.muted = id !== cameraId;
        }
      }
      this._unmutedCameraId = cameraId;
      return cameraId;
    }
  }

  root.NVR_PLAYER = Object.freeze({
    supportsWebRtcHevc,
    LivePlayerPool,
  });
})(typeof window !== "undefined" ? window : globalThis);
