"""Headless nvr-recorder orchestrator uniting KP2P/RTSP workers, storage guard, and UDS IPC.

Architectural Layer: Application Service (Recorder Composition).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from app.config import AppConstants, SpikeTargetConfig
from app.domain.enums import (
    CameraDriver,
    CameraEventType,
    CameraSessionOutcome,
    StreamProfile,
)
from app.domain.errors import (
    MediaServerError,
    NvrError,
    RelayLookupError,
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
    ReconcileSummary,
    RetentionPolicy,
    RetentionRunSummary,
    WebhookTarget,
)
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
from app.services.usb_guard import UsbStorageGuard
from app.services.webhook_notifier import WebhookNotifier

SessionRunner = Callable[
    [CameraRecord, str, StreamProfile, CameraStreamWorker, asyncio.Event],
    Awaitable[CameraSessionOutcome],
]

_PAUSED_POLL_SEC = 1.0
_DEFAULT_RECONCILE_INTERVAL_SEC = 300.0
_DEFAULT_RETENTION_INTERVAL_SEC = 60.0
_DEFAULT_RTSP_POLL_INTERVAL_SEC = 10.0
logger = logging.getLogger(__name__)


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
        rpc_channels: dict[str, InBandRpcChannel] | None = None,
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
        self._watchdog_interval_sec = watchdog_interval_sec
        self._reconcile_interval_sec = reconcile_interval_sec
        self._retention_interval_sec = retention_interval_sec
        self._rtsp_poll_interval_sec = rtsp_poll_interval_sec

        self._workers: dict[str, CameraStreamWorker] = {}
        self._camera_tasks: dict[str, asyncio.Task[None]] = {}
        self._tasks: list[asyncio.Task[None]] = []
        self._rpc_channels: dict[str, InBandRpcChannel] = (
            rpc_channels if rpc_channels is not None else {}
        )
        self._ipc_server: RecorderIpcServer | None = None
        self._stop_event = asyncio.Event()
        self._running = False
        self._storage_healthy = True

    @property
    def storage_healthy(self) -> bool:
        """Return latest USB storage health status."""
        return self._storage_healthy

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

    async def sync_cameras_from_db(self) -> list[str]:
        """Load enabled cameras, configure MediaMTX paths, and synchronize worker registry."""
        enabled_cams = [cam for cam in self._camera_repo.list_all() if cam.enabled]
        active_ids = {cam.id for cam in enabled_cams}

        for stale_id in list(self._workers):
            if stale_id not in active_ids:
                self._workers[stale_id].stop()
                del self._workers[stale_id]

        for cam in enabled_cams:
            pull_url: str | None = None
            if cam.driver == CameraDriver.RTSP.value:
                pull_url = self._decrypt_rtsp_pull_url(cam, StreamProfile(cam.default_stream))
            try:
                await self._mediamtx.upsert_camera_paths(
                    cam.id,
                    pull_rtsp_url=pull_url,
                    segment_sec_override=cam.segment_sec_override,
                )
            except MediaServerError:
                pass
            if cam.id not in self._workers:
                self._workers[cam.id] = CameraStreamWorker(
                    camera=cam,
                    camera_repo=self._camera_repo,
                    event_repo=self._event_repo,
                    clock=self._clock,
                )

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
        return cam_ids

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
        if not self._storage_healthy or worker.is_paused() or worker.is_monthly_cap_exceeded():
            return _PAUSED_POLL_SEC

        worker.check_hd_auto_revert()
        cam = worker.camera
        if cam.driver == CameraDriver.RTSP.value:
            try:
                paths_payload = await self._mediamtx.list_paths()
                worker.evaluate_rtsp_path_health(paths_payload)
            except MediaServerError:
                worker.evaluate_rtsp_path_health({})
            return self._rtsp_poll_interval_sec

        password = self._vault.decrypt(cam.password_enc)
        profile = StreamProfile(worker.telemetry().active_stream)
        outcome = await self._session_runner(cam, password, profile, worker, self._stop_event)
        return worker.handle_session_outcome(outcome)

    def run_reconcile_once(self) -> ReconcileSummary:
        """Run one RecordingIndexer orphan/sidecar reconciliation across all configured cameras."""
        return self._indexer.reconcile_storage(self._camera_repo.list_all())

    def run_retention_once(self) -> RetentionRunSummary:
        """Run one RetentionReaper cycle across all configured cameras."""
        return self._reaper.run_once(self._camera_repo.list_all(), self._retention_policy)

    async def run_maintenance_once(self) -> tuple[ReconcileSummary, RetentionRunSummary, bool]:
        """Run reconciliation, retention, and optional dead-man ping."""
        reconcile = self.run_reconcile_once()
        reap = self.run_retention_once()
        deadman_ok = (
            await self._notifier.ping_deadman(self._deadman_url)
            if self._deadman_url is not None
            else True
        )
        return reconcile, reap, deadman_ok

    def ipc_handlers(self) -> dict[str, IpcHandler]:
        """Build UDS JSON-RPC handler table exposed to ``nvr-web`` and MediaMTX hooks."""

        async def _health(_params: dict[str, object]) -> dict[str, object]:
            return {
                "storage_healthy": self._storage_healthy,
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
            res = self._indexer.index_segment(
                camera_id=cid,
                file_path=Path(file_path),
                stream_type=worker.telemetry().active_stream,
                expected_segment_sec=expected_sec,
            )
            return {"action": res.action, "clip_id": res.clip.id if res.clip else None}

        async def _reconcile_now(_params: dict[str, object]) -> dict[str, object]:
            return asdict(self.run_reconcile_once())

        async def _reap_now(_params: dict[str, object]) -> dict[str, object]:
            return asdict(self.run_retention_once())

        async def _reload_cameras(_params: dict[str, object]) -> dict[str, object]:
            return {"active_camera_ids": await self.reload_cameras()}

        async def _setup_rpc(params: dict[str, object]) -> dict[str, object]:
            cid = str(params.get("camera_id", "")).strip()
            request_body = params.get("request_body")
            if not cid or not isinstance(request_body, dict):
                raise ValidationError("setup_rpc requires camera_id and dict request_body")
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
                "Recorder IPC setup_rpc done camera=%s reply_keys=%s", cid, sorted(reply.keys())
            )
            return {"in_band": True, "reply": reply}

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
        }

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
                await self._sleep(delay)

    async def _periodic_loop(
        self,
        interval_sec: float,
        action: Callable[[], Awaitable[object]],
    ) -> None:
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
            self.run_reconcile_once()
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
                self._periodic_loop(self._retention_interval_sec, self.run_maintenance_once)
            )
        )

    async def stop(self) -> None:
        """Signal graceful stop, cancel background tasks, drain workers, and close UDS IPC."""
        self._running = False
        self._stop_event.set()
        all_tasks = list(self._tasks) + list(self._camera_tasks.values())
        for task in all_tasks:
            task.cancel()
        if all_tasks:
            await asyncio.gather(*all_tasks, return_exceptions=True)
        self._tasks.clear()
        self._camera_tasks.clear()
        for worker in self._workers.values():
            worker.stop()
        if self._ipc_server is not None:
            await self._ipc_server.stop()
            self._ipc_server = None
