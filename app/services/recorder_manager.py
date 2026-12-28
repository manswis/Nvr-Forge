"""Headless nvr-recorder orchestrator uniting KP2P/RTSP workers, storage guard, and UDS IPC.

Architectural Layer: Application Service (Recorder Composition).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from app.config import AppConstants, SpikeTargetConfig
from app.domain.enums import (
    CameraDriver,
    CameraEventType,
    CameraSessionOutcome,
    RecordingMode,
    StreamProfile,
    WorkerState,
)
from app.domain.errors import (
    CameraOfflineError,
    MediaServerError,
    NvrError,
    RelayLookupError,
    SlotBusyError,
    StorageUnavailableError,
    ValidationError,
)
from app.domain.interfaces import (
    CameraRepository,
    Clock,
    EventRepository,
    SecretVault,
    TsPacketSink,
)
from app.domain.models import (
    AlertMessage,
    CameraRecord,
    EffectiveCameraState,
    ReconcileSummary,
    RetentionPolicy,
    RetentionRunSummary,
    WebhookTarget,
)
from app.domain.schedule import compute_effective_state
from app.services.kp2p.ngw_locator import NgwRelayLocator
from app.services.kp2p.srt_publisher import FfmpegSrtPublisher
from app.services.kp2p.stream_worker import CameraStreamWorker, compute_startup_jitter_sec
from app.services.kp2p.ws_client import InBandRpcChannel, Kp2pRelayClient
from app.services.kp2p.ws_transport import WebSocketsTransportFactory
from app.services.mediamtx_manager import MediaMtxControlClient, build_srt_publish_url
from app.services.providers.rtsp_provider import parse_rtsp_source_config
from app.services.recorder_ipc import IpcHandler, RecorderIpcServer
from app.services.recording_indexer import RecordingIndexer
from app.services.retention_reaper import RetentionReaper, SystemClock
from app.services.sprite_worker import SpriteWorkerQueue
from app.services.telemetry_sampler import TelemetrySampler
from app.services.usb_guard import UsbStorageGuard
from app.services.webhook_notifier import WebhookNotifier

SessionRunner = Callable[
    [CameraRecord, str, StreamProfile, CameraStreamWorker, asyncio.Event],
    Awaitable[CameraSessionOutcome],
]
IdleRpcExecutor = Callable[
    [CameraRecord, str, dict[str, object]],
    Awaitable[dict[str, object]],
]

_PAUSED_POLL_SEC = 1.0
_DEFAULT_RECONCILE_INTERVAL_SEC = 300.0
_DEFAULT_RETENTION_INTERVAL_SEC = 60.0
_DEFAULT_RTSP_POLL_INTERVAL_SEC = 10.0
logger = logging.getLogger(__name__)


def _is_in_preroll(camera: CameraRecord, eff: EffectiveCameraState, now_utc: datetime) -> bool:
    """Return True when a scheduled camera is within ``SCHEDULE_PREROLL_SEC`` of window start."""
    if camera.recording_mode != RecordingMode.SCHEDULED.value or eff.should_record:
        return False
    if eff.next_transition_utc is None:
        return False
    delta_sec = (eff.next_transition_utc - now_utc).total_seconds()
    return 0.0 <= delta_sec <= AppConstants.SCHEDULE_PREROLL_SEC


def _count_path_readers(paths_payload: dict[str, object], camera_id: str) -> int:
    """Sum external viewer readers across ``cam_<id>``, ``_audio``, and ``_live`` paths.

    Ignores internal ``rtspSession`` readers on the raw ``cam_<id>`` path (loopback FFmpeg
    republishers for ``_audio``/``_live`` and snapshot captures) so closing a browser tab
    does not self-extend the on-demand lease during ``runOnDemandCloseAfter``.
    """
    raw = f"{AppConstants.MEDIAMTX_PATH_PREFIX}{camera_id}"
    watched = {
        raw,
        f"{raw}{AppConstants.MEDIAMTX_AUDIO_SUFFIX}",
        f"{raw}{AppConstants.MEDIAMTX_LIVE_SUFFIX}",
    }
    items = paths_payload.get("items")
    if not isinstance(items, list):
        return 0
    total = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        if name not in watched:
            continue
        readers = item.get("readers")
        if not isinstance(readers, list):
            continue
        for reader in readers:
            if (
                name == raw
                and isinstance(reader, dict)
                and str(reader.get("type", "")) == "rtspSession"
            ):
                continue
            total += 1
    return total


class _WorkerTelemetrySink:
    """TsPacketSink proxy updating CameraStreamWorker live telemetry before SRT write."""

    def __init__(self, inner: TsPacketSink, worker: CameraStreamWorker) -> None:
        self._inner = inner
        self._worker = worker

    def write(self, ts_chunk: bytes) -> None:
        """Record live transport bytes on worker and forward chunk to publisher."""
        self._worker.record_transport_bytes(len(ts_chunk))
        self._inner.write(ts_chunk)

    def flush(self) -> None:
        """Delegate flush to underlying TsPacketSink."""
        self._inner.flush()


def build_live_kp2p_session_runner(
    internal_user: str,
    internal_password: str,
    locator: NgwRelayLocator | None = None,
    relay_client: Kp2pRelayClient | None = None,
    rpc_channels: dict[str, InBandRpcChannel] | None = None,
) -> SessionRunner:
    """Create production KP2P session runner streaming MPEG-TS into loopback SRT."""
    ngw = locator or NgwRelayLocator()
    client = relay_client or Kp2pRelayClient(transport_factory=WebSocketsTransportFactory())

    async def _run_session(
        camera: CameraRecord,
        password: str,
        profile: StreamProfile,
        worker: CameraStreamWorker,
        stop_event: asyncio.Event,
    ) -> CameraSessionOutcome:
        try:
            endpoint = await ngw.locate(camera.device_id)
        except RelayLookupError:
            return CameraSessionOutcome.CAMERA_OFFLINE

        raw_path = f"{AppConstants.MEDIAMTX_PATH_PREFIX}{camera.id}"
        srt_url = build_srt_publish_url(raw_path, internal_user, internal_password)
        publisher = FfmpegSrtPublisher(srt_url)
        sink = _WorkerTelemetrySink(publisher, worker)
        await publisher.start()
        target = SpikeTargetConfig(
            device_id=camera.device_id,
            username=camera.username,
            password=password,
            channel=camera.channel,
            stream_profile=int(profile),
            duration_sec=0.0,
            probe_setup=False,
        )
        rpc_channel: InBandRpcChannel | None = None
        if rpc_channels is not None:
            rpc_channel = InBandRpcChannel()
            rpc_channels[camera.id] = rpc_channel
            session_coro = client.run_spike_session(
                endpoint, target, sink, rpc_channel=rpc_channel
            )
        else:
            session_coro = client.run_spike_session(endpoint, target, sink)
        session_task = asyncio.create_task(session_coro)
        stop_waiter = asyncio.create_task(stop_event.wait())
        try:
            done, _pending = await asyncio.wait(
                {session_task, stop_waiter},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if session_task in done:
                metrics = await session_task
                return CameraSessionOutcome(metrics.outcome)
            return CameraSessionOutcome.STREAMING_COMPLETED
        finally:
            for task in (session_task, stop_waiter):
                if not task.done():
                    task.cancel()
            await asyncio.gather(session_task, stop_waiter, return_exceptions=True)
            if rpc_channels is not None:
                rpc_channels.pop(camera.id, None)
            await publisher.close()

    return _run_session


def build_live_idle_rpc_executor(
    locator: NgwRelayLocator | None = None,
    relay_client: Kp2pRelayClient | None = None,
) -> IdleRpcExecutor:  # pragma: no cover - live Stage 2 transient amconv transport
    """Create production idle KP2P Stage 2 RPC executor owned strictly by ``nvr-recorder``."""
    ngw = locator or NgwRelayLocator()
    client = relay_client or Kp2pRelayClient(transport_factory=WebSocketsTransportFactory())

    async def _exec(
        camera: CameraRecord,
        password: str,
        request_body: dict[str, object],
    ) -> dict[str, object]:
        endpoint = await ngw.locate(camera.device_id)
        target = SpikeTargetConfig(
            device_id=camera.device_id,
            username=camera.username,
            password=password,
            channel=camera.channel,
            duration_sec=0.0,
            probe_setup=False,
        )
        media_target = await client._probe_dispatcher(endpoint, target, camera.device_id)
        transport = await client._connect_media_target(
            endpoint=endpoint,
            media_target=media_target,
            use_tls=False,
            timeout_sec=AppConstants.HANDSHAKE_TIMEOUT_SEC,
        )
        try:
            await client._perform_handshake(transport, endpoint, target)
            return await client.execute_setup_rpc(transport, endpoint.sid, request_body)
        finally:
            with suppress(Exception):
                await transport.close()

    return _exec


class RecorderManager:
    """Coordinates all camera workers, storage guard, indexing, retention, and UDS IPC."""

    def __init__(
        self,
        camera_repo: CameraRepository,
        event_repo: EventRepository,
        vault: SecretVault,
        usb_guard: UsbStorageGuard,
        indexer: RecordingIndexer,
        reaper: RetentionReaper,
        mediamtx: MediaMtxControlClient,
        notifier: WebhookNotifier,
        session_runner: SessionRunner,
        retention_policy: RetentionPolicy,
        clock: Clock | None = None,
        webhook_target: WebhookTarget | None = None,
        deadman_url: str | None = None,
        ipc_socket_path: Path | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] | None = None,
        watchdog_interval_sec: float = AppConstants.USB_WATCHDOG_INTERVAL_SEC,
        reconcile_interval_sec: float = _DEFAULT_RECONCILE_INTERVAL_SEC,
        retention_interval_sec: float = _DEFAULT_RETENTION_INTERVAL_SEC,
        rtsp_poll_interval_sec: float = _DEFAULT_RTSP_POLL_INTERVAL_SEC,
        scheduler_interval_sec: float = AppConstants.LIVE_ON_DEMAND_KEEPALIVE_POLL_SEC,
        rpc_channels: dict[str, InBandRpcChannel] | None = None,
        idle_rpc_executor: IdleRpcExecutor | None = None,
        rpc_lock_wait_sec: float = AppConstants.HW_RPC_LOCK_WAIT_SEC,
        sprite_worker: SpriteWorkerQueue | None = None,
        telemetry_sampler: TelemetrySampler | None = None,
    ) -> None:
        self._camera_repo = camera_repo
        self._event_repo = event_repo
        self._vault = vault
        self._usb_guard = usb_guard
        self._indexer = indexer
        self._reaper = reaper
        self._mediamtx = mediamtx
        self._notifier = notifier
        self._session_runner = session_runner
        self._retention_policy = retention_policy
        self._clock = clock or SystemClock()
        self._webhook_target = webhook_target
        self._deadman_url = deadman_url
        self._ipc_socket_path = ipc_socket_path
        self._sleep = sleep_fn or asyncio.sleep
        self._custom_sleep = sleep_fn is not None
        self._watchdog_interval_sec = watchdog_interval_sec
        self._reconcile_interval_sec = reconcile_interval_sec
        self._retention_interval_sec = retention_interval_sec
        self._rtsp_poll_interval_sec = rtsp_poll_interval_sec
        self._scheduler_interval_sec = scheduler_interval_sec

        self._workers: dict[str, CameraStreamWorker] = {}
        self._camera_tasks: dict[str, asyncio.Task[None]] = {}
        self._camera_stop_events: dict[str, asyncio.Event] = {}
        self._camera_wake_events: dict[str, asyncio.Event] = {}
        self._last_should_record: dict[str, bool] = {}
        self._applied_record: dict[str, bool] = {}
        self._applied_source_on_demand: dict[str, bool] = {}
        self._last_alert_mono: dict[tuple[str, str], float] = {}
        self._tasks: list[asyncio.Task[None]] = []
        self._rpc_channels: dict[str, InBandRpcChannel] = (
            rpc_channels if rpc_channels is not None else {}
        )
        self._idle_rpc_executor: IdleRpcExecutor | None = idle_rpc_executor
        self._rpc_lock_wait_sec: float = rpc_lock_wait_sec
        self._sprite_worker: SpriteWorkerQueue | None = sprite_worker
        self._telemetry_sampler: TelemetrySampler | None = telemetry_sampler
        self._rpc_locks: dict[str, asyncio.Lock] = {}
        self._ipc_server: RecorderIpcServer | None = None
        self._stop_event = asyncio.Event()
        self._running = False
        self._storage_healthy = True

    @property
    def storage_healthy(self) -> bool:
        """Return latest USB storage health status."""
        return self._storage_healthy

    def run_telemetry_sample_once(self) -> int:
        """Persist one 5-minute telemetry sample batch for active workers and host."""
        if self._telemetry_sampler is None:
            return 0
        now_utc = datetime.fromtimestamp(self._clock.now_epoch_sec(), tz=UTC)
        now_mono = self._clock.monotonic()
        cameras = self._camera_repo.list_all()
        workers = {cid: w.telemetry() for cid, w in self._workers.items()}
        rows = self._telemetry_sampler.collect_and_persist_once(
            cameras=cameras,
            workers=workers,
            storage_healthy=self._storage_healthy,
            now_utc=now_utc,
            now_mono=now_mono,
        )
        return len(rows)

    def worker_for(self, camera_id: str) -> CameraStreamWorker:
        """Return managed CameraStreamWorker for ``camera_id`` or raise ValidationError."""
        worker = self._workers.get(camera_id)
        if worker is None:
            raise ValidationError(f"Unknown or disabled camera_id: {camera_id!r}")
        return worker

    def _decrypt_rtsp_pull_url(self, camera: CameraRecord, profile: StreamProfile) -> str:
        """Decrypt and select main or sub RTSP pull URL for a local RTSP/ONVIF camera."""
        if not camera.source_config_enc:
            raise ValidationError(f"RTSP camera {camera.id!r} missing source_config_enc")
        cfg = parse_rtsp_source_config(self._vault.decrypt(camera.source_config_enc))
        if profile == StreamProfile.SUB_SD and cfg.sub_rtsp_url is not None:
            return cfg.sub_rtsp_url
        return cfg.main_rtsp_url

    def _now_utc(self) -> datetime:
        """Return current UTC datetime derived from injected monotonic/epoch Clock."""
        return datetime.fromtimestamp(self._clock.now_epoch_sec(), tz=UTC)

    def _emit_rate_limited_event(
        self,
        camera_id: str,
        event_type: str,
        detail: str,
        *,
        audit: bool = False,
    ) -> bool:
        """Emit deduplicated event (and optional audit entry) bounded by cooldown."""
        now_mono = self._clock.monotonic()
        key = (camera_id, event_type)
        last = self._last_alert_mono.get(key)
        if last is not None and (now_mono - last) < AppConstants.DEGRADED_AUDIT_COOLDOWN_SEC:
            return False
        self._last_alert_mono[key] = now_mono
        ts = self._now_utc().strftime("%Y-%m-%dT%H:%M:%SZ")
        self._event_repo.append_event(
            ts_utc=ts, camera_id=camera_id, event_type=event_type, detail=detail
        )
        if audit:
            self._event_repo.append_audit(
                ts_utc=ts,
                actor="nvr-recorder",
                action=f"scheduler.{event_type}",
                target=f"camera:{camera_id}",
                detail=detail,
            )
        return True

    async def sync_cameras_from_db(self) -> list[str]:
        """Load enabled cameras, configure MediaMTX paths, and synchronize worker registry."""
        enabled_cams = [cam for cam in self._camera_repo.list_all() if cam.enabled]
        active_ids = {cam.id for cam in enabled_cams}

        for stale_id in list(self._workers):
            if stale_id not in active_ids:
                self._camera_stop_events.pop(stale_id, asyncio.Event()).set()
                self._camera_wake_events.pop(stale_id, asyncio.Event()).set()
                self._last_should_record.pop(stale_id, None)
                self._applied_record.pop(stale_id, None)
                self._applied_source_on_demand.pop(stale_id, None)
                self._workers[stale_id].stop()
                del self._workers[stale_id]

        now_utc = self._now_utc()
        now_mono = self._clock.monotonic()
        for cam in enabled_cams:
            pull_url: str | None = None
            if cam.driver == CameraDriver.RTSP.value:
                pull_url = self._decrypt_rtsp_pull_url(cam, StreamProfile(cam.default_stream))
            existing = self._workers.get(cam.id)
            eff = compute_effective_state(
                cam,
                existing.telemetry() if existing is not None else None,
                self._storage_healthy,
                now_utc,
                now_mono,
            )
            want_record = eff.should_record and self._storage_healthy
            # Defer RTSP sourceOnDemand=True on existing paths until readers == 0 (Phase R0).
            if cam.driver == CameraDriver.RTSP.value:
                init_sod = (
                    (not want_record)
                    if existing is None
                    else self._applied_source_on_demand.get(cam.id, False)
                )
            else:
                init_sod = False
            try:
                await self._mediamtx.upsert_camera_paths(
                    cam.id,
                    pull_rtsp_url=pull_url,
                    segment_sec_override=cam.segment_sec_override,
                    record_enabled=want_record,
                    source_on_demand=init_sod,
                )
            except MediaServerError:
                pass
            if existing is None:
                worker = CameraStreamWorker(
                    camera=cam,
                    camera_repo=self._camera_repo,
                    event_repo=self._event_repo,
                    clock=self._clock,
                )
                self._workers[cam.id] = worker
                self._camera_stop_events[cam.id] = asyncio.Event()
                self._camera_wake_events[cam.id] = asyncio.Event()
            else:
                worker = existing
                worker.update_camera(cam)
            self._applied_record[cam.id] = want_record
            self._applied_source_on_demand[cam.id] = init_sod
            self._last_should_record[cam.id] = eff.should_record
            worker.mark_recording_enabled(want_record)

        return [cam.id for cam in enabled_cams]

    async def reload_cameras(self) -> list[str]:
        """Hot-sync cameras from SQLite, cancel removed loops, and spawn new worker loops."""
        cam_ids = await self.sync_cameras_from_db()
        active_set = set(cam_ids)

        stale_tasks: list[asyncio.Task[None]] = []
        for cid in list(self._camera_tasks):
            if cid not in active_set:
                task = self._camera_tasks.pop(cid)
                task.cancel()
                stale_tasks.append(task)
        if stale_tasks:
            await asyncio.gather(*stale_tasks, return_exceptions=True)

        if self._running and not self._stop_event.is_set():
            for cid in cam_ids:
                existing = self._camera_tasks.get(cid)
                if existing is None or existing.done():
                    self._camera_tasks[cid] = asyncio.create_task(self._camera_loop(cid, 0.0))
        await self.run_scheduler_tick_once()
        return cam_ids

    async def _reconcile_camera_policy(
        self,
        camera_id: str,
        worker: CameraStreamWorker,
        paths_payload: dict[str, object],
        now_utc: datetime,
        now_mono: float,
    ) -> bool:
        """Apply schedule, pre-roll, on-demand keepalive, and Phase R0 hot-patch for one camera."""
        eff = compute_effective_state(
            worker.camera, worker.telemetry(), self._storage_healthy, now_utc, now_mono
        )
        if eff.degraded_reason is not None:
            self._emit_rate_limited_event(
                camera_id,
                f"degraded_{eff.degraded_reason}",
                f"Fail-safe continuous recording active ({eff.degraded_reason})",
                audit=True,
            )

        prev_rec = self._last_should_record.get(camera_id)
        self._last_should_record[camera_id] = eff.should_record
        if (
            prev_rec is True
            and not eff.should_record
            and worker.camera.recording_mode == RecordingMode.SCHEDULED.value
            and worker.camera.enabled
            and not worker.is_paused()
        ):
            self._event_repo.append_event(
                ts_utc=now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
                camera_id=camera_id,
                event_type=CameraEventType.SCHEDULE_WINDOW_END.value,
                detail="Scheduled recording window ended",
            )

        readers = _count_path_readers(paths_payload, camera_id)
        if readers > 0:
            worker.grant_live_lease(AppConstants.LIVE_ON_DEMAND_GRACE_SEC)

        want_record = eff.should_record and self._storage_healthy
        in_preroll = _is_in_preroll(worker.camera, eff, now_utc)
        want_stream = (
            worker.camera.enabled
            and not worker.is_paused()
            and (want_record or in_preroll or worker.has_active_live_lease())
        )

        if worker.camera.driver == CameraDriver.RTSP.value:
            # Phase R0 Verified Rule: never flip sourceOnDemand=True while viewers are attached.
            want_sod = (not want_record) and (readers == 0)
            if (
                self._applied_record.get(camera_id) != want_record
                or self._applied_source_on_demand.get(camera_id) != want_sod
            ):
                try:
                    await self._mediamtx.patch_path_recording(
                        camera_id,
                        record=want_record,
                        source_on_demand=want_sod,
                        source_on_demand_close_after=(
                            AppConstants.MEDIAMTX_SOURCE_ON_DEMAND_CLOSE_AFTER
                            if want_sod
                            else None
                        ),
                    )
                    self._applied_record[camera_id] = want_record
                    self._applied_source_on_demand[camera_id] = want_sod
                    worker.mark_recording_enabled(want_record)
                except MediaServerError:
                    pass
            return want_stream

        if self._applied_record.get(camera_id) != want_record:
            try:
                await self._mediamtx.patch_path_recording(camera_id, record=want_record)
                self._applied_record[camera_id] = want_record
                worker.mark_recording_enabled(want_record)
            except MediaServerError:
                pass

        stop_ev = self._camera_stop_events.setdefault(camera_id, asyncio.Event())
        wake_ev = self._camera_wake_events.setdefault(camera_id, asyncio.Event())
        if want_stream:
            stop_ev.clear()
            wake_ev.set()
        else:
            stop_ev.set()
        return want_stream

    async def run_scheduler_tick_once(self) -> dict[str, bool]:
        """Run one isolated scheduler + shared `/v3/paths/list` reader-keepalive tick."""
        try:
            paths_payload = await self._mediamtx.list_paths()
        except MediaServerError:
            paths_payload = {}

        now_utc = self._now_utc()
        now_mono = self._clock.monotonic()
        decisions: dict[str, bool] = {}
        for cid, worker in list(self._workers.items()):
            try:
                decisions[cid] = await self._reconcile_camera_policy(
                    cid, worker, paths_payload, now_utc, now_mono
                )
            except Exception as exc:  # noqa: BLE001  # isolate per-camera failures (§3.3)
                logger.warning("Scheduler tick isolated error for camera=%s: %s", cid, exc)
        return decisions

    async def run_storage_watchdog_once(self) -> bool:
        """Check USB storage health, alerting and pausing ingest on failure."""
        try:
            self._usb_guard.assert_healthy()
            self._storage_healthy = True
            return True
        except StorageUnavailableError as exc:
            self._storage_healthy = False
            if self._webhook_target is not None:
                ts = datetime.fromtimestamp(self._clock.now_epoch_sec(), tz=UTC).strftime(
                    "%Y-%m-%dT%H:%M:%SZ"
                )
                await self._notifier.notify(
                    self._webhook_target,
                    AlertMessage(
                        event_type=CameraEventType.USB_OFFLINE.value,
                        title="NVR-Forge Storage Offline",
                        body=str(exc),
                        severity="critical",
                        ts_utc=ts,
                    ),
                )
            return False

    async def run_camera_cycle(self, camera_id: str) -> float | None:
        """Execute one ingest/health step for ``camera_id`` returning next wait seconds or None."""
        worker = self.worker_for(camera_id)
        if worker.is_paused() or worker.is_monthly_cap_exceeded():
            return _PAUSED_POLL_SEC
        if not self._storage_healthy and not worker.has_active_live_lease():
            return _PAUSED_POLL_SEC

        worker.check_hd_auto_revert()
        cam = worker.camera
        now_utc = self._now_utc()
        eff = compute_effective_state(
            cam, worker.telemetry(), self._storage_healthy, now_utc, self._clock.monotonic()
        )
        want_record = eff.should_record and self._storage_healthy
        in_preroll = _is_in_preroll(cam, eff, now_utc)
        want_stream = cam.enabled and (want_record or in_preroll or worker.has_active_live_lease())

        if cam.driver == CameraDriver.RTSP.value:
            try:
                paths_payload = await self._mediamtx.list_paths()
                worker.evaluate_rtsp_path_health(paths_payload, allow_idle=not want_record)
            except MediaServerError:
                worker.evaluate_rtsp_path_health({}, allow_idle=not want_record)
            return self._rtsp_poll_interval_sec

        if not want_stream:
            worker.mark_idle()
            return AppConstants.SCHEDULE_IDLE_POLL_SEC

        cam_stop = self._camera_stop_events.setdefault(camera_id, asyncio.Event())
        cam_stop.clear()
        worker.set_connecting()
        password = self._vault.decrypt(cam.password_enc)
        profile = StreamProfile(worker.telemetry().active_stream)
        outcome = await self._session_runner(cam, password, profile, worker, cam_stop)
        delay = worker.handle_session_outcome(outcome)
        if cam.recording_mode == RecordingMode.SCHEDULED.value and (
            eff.should_record or in_preroll
        ):
            if outcome in (CameraSessionOutcome.SLOT_BUSY, CameraSessionOutcome.PLACEHOLDER_BUSY):
                self._emit_rate_limited_event(
                    camera_id,
                    CameraEventType.SCHEDULE_MISSED_BUSY.value,
                    "Scheduled recording delayed: camera slot busy (mobile app active)",
                )
            elif outcome in (
                CameraSessionOutcome.CAMERA_OFFLINE,
                CameraSessionOutcome.STREAM_STALLED,
                CameraSessionOutcome.PROTOCOL_ERROR,
            ):
                self._emit_rate_limited_event(
                    camera_id,
                    CameraEventType.SCHEDULE_MISSED_OFFLINE.value,
                    f"Scheduled recording missed: {outcome.value}",
                )
        return delay

    def run_reconcile_once(self) -> ReconcileSummary:
        """Run one RecordingIndexer orphan/sidecar reconciliation across all configured cameras."""
        return self._indexer.reconcile_storage(self._camera_repo.list_all())

    def run_retention_once(self) -> RetentionRunSummary:
        """Run one RetentionReaper cycle across all configured cameras."""
        return self._reaper.run_once(self._camera_repo.list_all(), self._retention_policy)

    async def run_maintenance_once(self) -> tuple[ReconcileSummary, RetentionRunSummary, bool]:
        """Run reconciliation, retention (off event loop), and optional dead-man ping."""
        reconcile = await asyncio.to_thread(self.run_reconcile_once)
        reap = await asyncio.to_thread(self.run_retention_once)
        deadman_ok = (
            await self._notifier.ping_deadman(self._deadman_url)
            if self._deadman_url is not None
            else True
        )
        return reconcile, reap, deadman_ok

    async def _dispatch_camera_rpc_locked(
        self,
        camera_id: str,
        cam: CameraRecord,
        worker: CameraStreamWorker | None,
        request_body: dict[str, object],
    ) -> dict[str, object]:
        """Execute one serialized camera RPC inside the per-camera lock."""
        if worker is not None and worker.is_paused():
            return {"status": "paused", "reason": "paused_for_app"}

        channel = self._rpc_channels.get(camera_id)
        if channel is not None:
            started = self._clock.monotonic()
            try:
                reply = await channel.execute(request_body)
            except SlotBusyError:
                return {"status": "busy", "reason": "slot_busy"}
            except CameraOfflineError:
                return {"status": "offline", "reason": "camera_offline"}
            except (TimeoutError, MediaServerError):
                return {"status": "timeout", "reason": "inband_timeout"}
            except NvrError:
                return {"status": "offline", "reason": "inband_error"}
            rtt = max(0.0, self._clock.monotonic() - started)
            return {"status": "ok", "in_band": True, "reply": reply, "rtt_sec": round(rtt, 4)}

        if worker is not None:
            state = worker.telemetry().state
            if state == WorkerState.SLOT_BUSY:
                return {"status": "busy", "reason": "slot_busy"}
            now_utc = self._now_utc()
            eff = compute_effective_state(
                cam, worker.telemetry(), self._storage_healthy, now_utc, self._clock.monotonic()
            )
            if cam.enabled and (
                (eff.should_record and self._storage_healthy) or _is_in_preroll(cam, eff, now_utc)
            ):
                return {"status": "busy", "reason": "recording_precedence"}
            if state in (
                WorkerState.CONNECTING,
                WorkerState.OFFLINE_BACKOFF,
                WorkerState.AUTH_LOCKED,
            ):
                return {"status": "offline", "reason": state.value}

        if self._idle_rpc_executor is None:
            return {"status": "offline", "reason": "no_idle_transport"}

        password = self._vault.decrypt(cam.password_enc)
        started = self._clock.monotonic()
        try:
            reply = await self._idle_rpc_executor(cam, password, request_body)
        except SlotBusyError:
            return {"status": "busy", "reason": "slot_busy"}
        except CameraOfflineError:
            return {"status": "offline", "reason": "camera_offline"}
        except TimeoutError:
            return {"status": "timeout", "reason": "idle_timeout"}
        except NvrError:
            return {"status": "offline", "reason": "idle_error"}
        rtt = max(0.0, self._clock.monotonic() - started)
        return {"status": "ok", "in_band": False, "reply": reply, "rtt_sec": round(rtt, 4)}

    async def execute_camera_rpc(
        self,
        camera_id: str,
        request_body: dict[str, object],
    ) -> dict[str, object]:
        """Serialize both in-band and idle KP2P RPCs under one per-camera ``asyncio.Lock``."""
        worker = self._workers.get(camera_id)
        cam = worker.camera if worker is not None else self._camera_repo.get_by_id(camera_id)
        if cam is None:
            return {"status": "offline", "reason": "camera_not_found"}

        lock = self._rpc_locks.setdefault(camera_id, asyncio.Lock())
        try:
            await asyncio.wait_for(lock.acquire(), timeout=self._rpc_lock_wait_sec)
        except TimeoutError:
            return {"status": "busy", "reason": "lock_timeout"}
        try:
            return await self._dispatch_camera_rpc_locked(camera_id, cam, worker, request_body)
        finally:
            lock.release()

    def ipc_handlers(self) -> dict[str, IpcHandler]:
        """Build UDS JSON-RPC handler table exposed to ``nvr-web`` and MediaMTX hooks."""

        async def _health(_params: dict[str, object]) -> dict[str, object]:
            return {
                "storage_healthy": self._storage_healthy,
                "now_mono": self._clock.monotonic(),
                "workers": {cid: asdict(w.telemetry()) for cid, w in self._workers.items()},
            }

        async def _pause(params: dict[str, object]) -> dict[str, object]:
            cid = str(params.get("camera_id", "")).strip()
            mins = int(str(params.get("minutes", AppConstants.PAUSE_APP_DEFAULT_MIN)))
            until = self.worker_for(cid).pause_for_app(mins)
            return {"camera_id": cid, "paused_until_utc": until}

        async def _resume(params: dict[str, object]) -> dict[str, object]:
            cid = str(params.get("camera_id", "")).strip()
            self.worker_for(cid).resume_from_pause()
            return {"camera_id": cid, "resumed": True}

        async def _switch_stream(params: dict[str, object]) -> dict[str, object]:
            cid = str(params.get("camera_id", "")).strip()
            try:
                profile = StreamProfile(int(str(params.get("stream", ""))))
            except ValueError as exc:
                raise ValidationError("stream must be 0 (HD) or 1 (SD)") from exc
            worker = self.worker_for(cid)
            worker.request_stream_switch(profile)
            if worker.camera.driver == CameraDriver.RTSP.value:
                pull_url = self._decrypt_rtsp_pull_url(worker.camera, profile)
                await self._mediamtx.upsert_camera_paths(
                    cid,
                    pull_rtsp_url=pull_url,
                    segment_sec_override=worker.camera.segment_sec_override,
                    record_enabled=self._applied_record.get(cid, True),
                    source_on_demand=self._applied_source_on_demand.get(cid, False),
                )
            return {"camera_id": cid, "active_stream": int(profile)}

        async def _index_segment(params: dict[str, object]) -> dict[str, object]:
            cid = str(params.get("camera_id", "")).strip()
            file_path = str(params.get("file_path", "")).strip()
            if not file_path:
                raise ValidationError("file_path must be non-empty")
            worker = self.worker_for(cid)
            expected_sec = (
                worker.camera.segment_sec_override or AppConstants.DEFAULT_SEGMENT_SEC
            )
            res = await asyncio.to_thread(
                self._indexer.index_segment,
                camera_id=cid,
                file_path=Path(file_path),
                stream_type=worker.telemetry().active_stream,
                expected_segment_sec=expected_sec,
            )
            if res.clip is not None:
                worker.mark_segment_written()
                if self._sprite_worker is not None:
                    self._sprite_worker.enqueue(res.clip)
            return {"action": res.action, "clip_id": res.clip.id if res.clip else None}

        async def _request_live(params: dict[str, object]) -> dict[str, object]:
            cid = str(params.get("camera_id", "")).strip()
            worker = self.worker_for(cid)
            if worker.is_paused():
                return {
                    "camera_id": cid,
                    "status": "paused",
                    "lease_until_mono": worker.live_lease_until_mono,
                }
            if worker.telemetry().state == WorkerState.SLOT_BUSY:
                return {
                    "camera_id": cid,
                    "status": "busy",
                    "lease_until_mono": worker.live_lease_until_mono,
                }
            deadline = worker.grant_live_lease(AppConstants.LIVE_ON_DEMAND_INITIAL_LEASE_SEC)
            self._camera_stop_events.setdefault(cid, asyncio.Event()).clear()
            self._camera_wake_events.setdefault(cid, asyncio.Event()).set()
            status = "live" if worker.telemetry().state == WorkerState.STREAMING else "waking"
            return {"camera_id": cid, "status": status, "lease_until_mono": deadline}

        async def _release_live(params: dict[str, object]) -> dict[str, object]:
            cid = str(params.get("camera_id", "")).strip()
            worker = self.worker_for(cid)
            deadline = worker.clamp_live_lease(AppConstants.LIVE_ON_DEMAND_GRACE_SEC)
            return {"camera_id": cid, "lease_until_mono": deadline}

        async def _reconcile_now(_params: dict[str, object]) -> dict[str, object]:
            return asdict(await asyncio.to_thread(self.run_reconcile_once))

        async def _reap_now(_params: dict[str, object]) -> dict[str, object]:
            return asdict(await asyncio.to_thread(self.run_retention_once))

        async def _reload_cameras(_params: dict[str, object]) -> dict[str, object]:
            return {"active_camera_ids": await self.reload_cameras()}

        async def _setup_rpc(params: dict[str, object]) -> dict[str, object]:
            cid = str(params.get("camera_id", "")).strip()
            request_body = params.get("request_body")
            if not cid or not isinstance(request_body, dict):
                raise ValidationError("setup_rpc requires camera_id and dict request_body")
            lock = self._rpc_locks.setdefault(cid, asyncio.Lock())
            async with lock:
                channel = self._rpc_channels.get(cid)
                if channel is None:
                    logger.info(
                        "Recorder IPC setup_rpc miss camera=%s active_channels=%s",
                        cid,
                        sorted(self._rpc_channels.keys()),
                    )
                    return {"in_band": False}
                logger.info("Recorder IPC setup_rpc dispatching in-band camera=%s", cid)
                reply = await channel.execute(request_body)
                logger.info(
                    "Recorder IPC setup_rpc done camera=%s reply_keys=%s",
                    cid,
                    sorted(reply.keys()),
                )
                return {"in_band": True, "reply": reply}

        async def _run_rpc(params: dict[str, object]) -> dict[str, object]:
            cid = str(params.get("camera_id", "")).strip()
            request_body = params.get("request_body")
            if not cid or not isinstance(request_body, dict):
                raise ValidationError("run_rpc requires camera_id and dict request_body")
            return await self.execute_camera_rpc(cid, request_body)

        return {
            "health": _health,
            "pause_15m": _pause,
            "resume": _resume,
            "switch_stream": _switch_stream,
            "index_segment": _index_segment,
            "reconcile_now": _reconcile_now,
            "reap_now": _reap_now,
            "reload_cameras": _reload_cameras,
            "setup_rpc": _setup_rpc,
            "run_rpc": _run_rpc,
            "request_live": _request_live,
            "release_live": _release_live,
        }

    async def _wait_camera_delay(self, camera_id: str, delay: float) -> None:
        """Sleep up to ``delay`` seconds, waking immediately if ``request_live`` triggers."""
        wake_ev = self._camera_wake_events.get(camera_id)
        if self._custom_sleep or wake_ev is None:
            await self._sleep(delay)
            return
        try:
            await asyncio.wait_for(wake_ev.wait(), timeout=delay)
        except TimeoutError:
            return
        wake_ev.clear()

    async def _camera_loop(self, camera_id: str, startup_delay: float) -> None:
        if startup_delay > 0.0:
            await self._sleep(startup_delay)
        while not self._stop_event.is_set():
            try:
                delay = await self.run_camera_cycle(camera_id)
            except NvrError:
                delay = AppConstants.BUSY_RETRY_WAIT_SEC
            if delay is None:
                return
            if delay > 0.0 and not self._stop_event.is_set():
                await self._wait_camera_delay(camera_id, delay)

    async def _periodic_loop(
        self,
        interval_sec: float,
        action: Callable[[], Awaitable[object]],
        *,
        initial_delay: bool = False,
    ) -> None:
        if initial_delay and not self._stop_event.is_set():
            await self._sleep(interval_sec)
        while not self._stop_event.is_set():
            await action()
            if not self._stop_event.is_set():
                await self._sleep(interval_sec)

    async def start(self) -> None:
        """Start UDS IPC server, reconcile storage, sync cameras, and launch worker loops."""
        self._stop_event.clear()
        self._running = True
        if self._ipc_socket_path is not None:
            self._ipc_server = RecorderIpcServer(self._ipc_socket_path, self.ipc_handlers())
            await self._ipc_server.start()

        await self.run_storage_watchdog_once()
        if self._storage_healthy:
            await asyncio.to_thread(self.run_reconcile_once)
        if self._sprite_worker is not None:
            self._sprite_worker.start()
            if self._storage_healthy:
                self._sprite_worker.enqueue_missing_sprites()
        cam_ids = await self.sync_cameras_from_db()

        total = max(1, len(cam_ids))
        for idx, cid in enumerate(cam_ids):
            jitter = compute_startup_jitter_sec(idx, total)
            self._camera_tasks[cid] = asyncio.create_task(self._camera_loop(cid, jitter))

        self._tasks.append(
            asyncio.create_task(
                self._periodic_loop(self._watchdog_interval_sec, self.run_storage_watchdog_once)
            )
        )
        self._tasks.append(
            asyncio.create_task(
                self._periodic_loop(
                    self._retention_interval_sec,
                    self.run_maintenance_once,
                    initial_delay=True,
                )
            )
        )
        self._tasks.append(
            asyncio.create_task(
                self._periodic_loop(self._scheduler_interval_sec, self.run_scheduler_tick_once)
            )
        )
        if self._telemetry_sampler is not None:
            await asyncio.to_thread(self.run_telemetry_sample_once)
            self._tasks.append(
                asyncio.create_task(
                    self._periodic_loop(
                        float(AppConstants.TELEMETRY_BUCKET_SEC),
                        lambda: asyncio.to_thread(self.run_telemetry_sample_once),
                        initial_delay=True,
                    )
                )
            )

    async def stop(self) -> None:
        """Signal graceful stop, cancel background tasks, drain workers, and close UDS IPC."""
        self._running = False
        self._stop_event.set()
        for stop_ev in self._camera_stop_events.values():
            stop_ev.set()
        for wake_ev in self._camera_wake_events.values():
            wake_ev.set()
        all_tasks = list(self._tasks) + list(self._camera_tasks.values())
        for task in all_tasks:
            task.cancel()
        if all_tasks:
            await asyncio.gather(*all_tasks, return_exceptions=True)
        self._tasks.clear()
        self._camera_tasks.clear()
        for worker in self._workers.values():
            worker.stop()
        if self._sprite_worker is not None:
            await self._sprite_worker.stop()
        if self._ipc_server is not None:
            await self._ipc_server.stop()
            self._ipc_server = None
