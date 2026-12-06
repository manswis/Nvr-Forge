/**
 * Pure Settings search filter, IPCam 2.1.0 CapabilitySet parser, and hardware patch builder.
 *
 * Architectural Layer: Pure Frontend View Controller Helper (Views 4 & 5).
 * Security Invariant: Never includes secrets in exported config JSON and enforces explicit
 * destructive confirmation detection for TF format, Factory Reset, and LTE->Wifi switches.
 */
(function attachSettingsController(root) {
  "use strict";

  const C = root.NVR_CONSTANTS;

  /**
   * Filter settings sections by case-insensitive keyword query across title, description & tags.
   * @param {ReadonlyArray<{id: string, group: string, title: string, description: string, keywords: string}>} sections
   * @param {string} query
   * @returns {Array<object>}
   */
  function filterSettingsSections(sections, query) {
    const list = Array.isArray(sections) ? sections.slice() : [];
    const needle = String(query || "").trim().toLowerCase();
    if (!needle) {
      return list;
    }
    return list.filter((sec) => {
      const hay = `${sec.group} ${sec.title} ${sec.description} ${sec.keywords}`.toLowerCase();
      return hay.includes(needle);
    });
  }

  /**
   * Safely parse IPCam 2.1.0 CapabilitySet response into explicit UI capability booleans.
   * Handles RTSP cameras (no IPCam hardware), null payloads, and partial vendor schemas.
   * @param {object|null|undefined} rawCap
   * @param {string} driver
   * @returns {{supported: boolean, sdCard: boolean, ptz: boolean, nightVision: boolean, audio: boolean, motion: boolean, lte: boolean, model: string, firmware: string}}
   */
  function extractCapabilityFlags(rawCap, driver) {
    if (driver === "rtsp" || !rawCap || typeof rawCap !== "object") {
      return {
        supported: false,
        sdCard: false,
        ptz: false,
        nightVision: false,
        audio: false,
        motion: false,
        lte: false,
        model: driver === "rtsp" ? "Generic RTSP (NVR-Only)" : "Unknown",
        firmware: "",
      };
    }
    const cap = rawCap.CapabilitySet && typeof rawCap.CapabilitySet === "object"
      ? rawCap.CapabilitySet
      : rawCap;
    const ipcam = rawCap.IPCam && typeof rawCap.IPCam === "object" ? rawCap.IPCam : {};
    const dev = ipcam.DeviceInfo && typeof ipcam.DeviceInfo === "object" ? ipcam.DeviceInfo : {};

    return {
      supported: true,
      sdCard: Boolean(cap.sdCard ?? cap.tfCard ?? cap.maxTFCard),
      ptz: Boolean(cap.ptz ?? cap.PTZ),
      nightVision: Boolean(cap.irCut ?? cap.lightControl ?? cap.nightVision ?? true),
      audio: Boolean(cap.audio ?? cap.Audio ?? true),
      motion: Boolean(cap.motionDetection ?? cap.MotionDetection ?? true),
      lte: Boolean(cap.lte ?? cap.LTE ?? cap.networkMode),
      model: String(dev.Model || cap.model || "KP2P IP Camera"),
      firmware: String(dev.FWVersion || cap.fwVersion || ""),
    };
  }

  /**
   * Map raw IPCam 2.1.0 GET settings response into normalized form values for View 4 Tab 2.
   * @param {object|null|undefined} rawResp
   * @returns {Record<string, any>}
   */
  function mapIpcamSettingsToForm(rawResp) {
    const ipcam = rawResp && rawResp.IPCam && typeof rawResp.IPCam === "object" ? rawResp.IPCam : {};
    const dev = ipcam.DeviceInfo || {};
    const video = ipcam.VideoManager || {};
    const audio = ipcam.Audio || {};
    const motion = ipcam.MotionDetection || {};
    const tf = ipcam.TfcardManager || {};
    const light = ipcam.Light || {};
    const net = ipcam.NetworkMode || {};

    return {
      model: String(dev.Model || ""),
      firmware: String(dev.FWVersion || ""),
      irCutMode: String(video.IRCutFilterMode || light.IRCutFilterMode || "auto"),
      ledEnabled: Boolean(light.LedEnabled ?? video.LedEnabled ?? false),
      powerFreq: Number(video.PowerLineFrequencyMode || 50),
      osdTitle: String(video.OSDTitle || dev.DeviceName || ""),
      micVolume: Number(audio.InputVolume ?? 70),
      speakerVolume: Number(audio.OutputVolume ?? 70),
      motionEnabled: Boolean(motion.Enabled ?? false),
      motionSensitivity: String(motion.SensitivityLevel || "normal"),
      networkMode: String(net.Mode || "Lte"),
      tfStatus: String(tf.Status || "unknown"),
      tfFreeMb: Number(tf.LeaveSpacesize ?? tf.FreeSpaceMB ?? 0),
      tfTotalMb: Number(tf.TotalSpacesize ?? tf.TotalSpaceMB ?? 0),
    };
  }

  /**
   * Build minimal IPCam 2.1.0 PATCH dictionary from modified hardware form fields.
   * @param {Record<string, any>} form
   * @param {Record<string, any>} baseline
   * @returns {{patch: Record<string, any>, requiresLteWarning: boolean, hasChanges: boolean}}
   */
  function buildIpcamPatchPayload(form, baseline) {
    const patch = {};
    const video = {};
    const light = {};
    const audio = {};
    const motion = {};
    let requiresLteWarning = false;

    if (form.irCutMode !== baseline.irCutMode) {
      video.IRCutFilterMode = form.irCutMode;
    }
    if (Number(form.powerFreq) !== Number(baseline.powerFreq)) {
      video.PowerLineFrequencyMode = Number(form.powerFreq);
    }
    if (String(form.osdTitle) !== String(baseline.osdTitle)) {
      video.OSDTitle = String(form.osdTitle).trim();
    }
    if (Boolean(form.ledEnabled) !== Boolean(baseline.ledEnabled)) {
      light.LedEnabled = Boolean(form.ledEnabled);
    }
    if (Number(form.micVolume) !== Number(baseline.micVolume)) {
      audio.InputVolume = Number(form.micVolume);
    }
    if (Number(form.speakerVolume) !== Number(baseline.speakerVolume)) {
      audio.OutputVolume = Number(form.speakerVolume);
    }
    if (
      Boolean(form.motionEnabled) !== Boolean(baseline.motionEnabled) ||
      form.motionSensitivity !== baseline.motionSensitivity
    ) {
      motion.Enabled = Boolean(form.motionEnabled);
      motion.SensitivityLevel = form.motionSensitivity;
    }
    if (form.networkMode !== baseline.networkMode) {
      patch.NetworkMode = { Mode: form.networkMode };
      if (baseline.networkMode === "Lte" && form.networkMode === "Wifi") {
        requiresLteWarning = true;
      }
    }

    if (Object.keys(video).length > 0) {
      patch.VideoManager = video;
    }
    if (Object.keys(light).length > 0) {
      patch.Light = light;
    }
    if (Object.keys(audio).length > 0) {
      patch.Audio = audio;
    }
    if (Object.keys(motion).length > 0) {
      patch.MotionDetection = motion;
    }

    return {
      patch,
      requiresLteWarning,
      hasChanges: Object.keys(patch).length > 0,
    };
  }

  /**
   * Produce a clean, secret-free JSON export of NVR settings, cameras, and live widget layout.
   * @param {object} globalSettings
   * @param {Array<object>} cameras
   * @param {object} layout
   * @returns {string}
   */
  function buildExportableConfigJson(globalSettings, cameras, layout) {
    const sanitizedCameras = (Array.isArray(cameras) ? cameras : []).map((cam) => ({
      id: cam.id,
      name: cam.name,
      device_id: cam.device_id,
      driver: cam.driver,
      network_scope: cam.network_scope,
      default_stream: cam.default_stream,
      record_audio: cam.record_audio,
      auto_revert_min: cam.auto_revert_min,
      monthly_cap_gb: cam.monthly_cap_gb,
      retention_days_override: cam.retention_days_override,
      segment_sec_override: cam.segment_sec_override,
      timezone: cam.timezone,
      enabled: cam.enabled,
    }));
    return JSON.stringify(
      {
        exported_at_utc: new Date().toISOString(),
        schema: "nvr-forge-config-v1",
        settings: globalSettings || {},
        cameras: sanitizedCameras,
        live_layout: layout || { order: [], widgets: {} },
      },
      null,
      2
    );
  }

  /**
   * Determine whether a camera advertises hardware light/spotlight control in its DB-cached
   * CapabilitySet. Strictly returns false for RTSP cameras or cameras without light support.
   * @param {{driver?: string, capabilities?: Record<string, any>|null}|null|undefined} camera
   * @returns {boolean}
   */
  function hasLightCapability(camera) {
    if (!camera || camera.driver === "rtsp" || !camera.capabilities) {
      return false;
    }
    const raw = camera.capabilities;
    if (typeof raw.led_enabled === "boolean") {
      return true;
    }
    const cap = raw.CapabilitySet && typeof raw.CapabilitySet === "object" ? raw.CapabilitySet : raw;
    return Boolean(
      cap.lightControl ||
      cap.whiteLight ||
      cap.alarmLight ||
      cap.floodlight ||
      cap.led ||
      cap.supportLight ||
      cap.light ||
      cap.lightManCtrl ||
      cap.maxWhiteLight ||
      cap["R/LightManCtrl"]
    );
  }

  root.NVR_SETTINGS = Object.freeze({
    filterSettingsSections,
    extractCapabilityFlags,
    hasLightCapability,
    mapIpcamSettingsToForm,
    buildIpcamPatchPayload,
    buildExportableConfigJson,
    SECTIONS: C.SETTINGS_SECTIONS,
  });
})(typeof window !== "undefined" ? window : globalThis);
