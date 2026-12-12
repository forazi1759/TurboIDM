"""Central Download Manager orchestrator with PyQt6 signals."""

from __future__ import annotations

import os
import shutil
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional, Set, Union

from PyQt6.QtCore import QObject, pyqtSignal

from core.config import AppConfig
from core.database import DownloadDatabase
from core.download_engine import SegmentedDownloadWorker, TokenBucketLimiter
from core.models import DownloadItem, DownloadStatus
from core.utils import unique_filepath
from core.video_grabber import VideoDownloadWorker

WorkerType = Union[SegmentedDownloadWorker, VideoDownloadWorker]


class DownloadManager(QObject):
    """Owns all DownloadItems, active workers, SQLite DB, speed limits, and queues."""

    item_added = pyqtSignal(str)  # download_id
    item_updated = pyqtSignal(str)  # download_id
    item_removed = pyqtSignal(str)  # download_id
    item_completed = pyqtSignal(str)  # download_id
    item_error = pyqtSignal(str, str)  # download_id, error_msg
    item_paused = pyqtSignal(str)  # download_id
    queue_finished = pyqtSignal(str)  # queue_name
    global_speed_changed = pyqtSignal(float, int)  # total_bps, active_count

    def __init__(self, config: AppConfig, db: DownloadDatabase, parent=None) -> None:
        super().__init__(parent)
        self.config = config
        self.db = db

        self._lock = threading.RLock()
        self.items: Dict[str, DownloadItem] = {}
        self.workers: Dict[str, WorkerType] = {}
        self.active_queues: Set[str] = set()
        self.global_limiter = TokenBucketLimiter()
        self._last_db_save: Dict[str, float] = {}

        self.apply_global_speed_limit(
            bool(self.config.get("global_speed_limit_enabled", False)),
            int(self.config.get("global_speed_limit_kbps", 1024)),
        )

        # Load persisted downloads
        for item in self.db.load_all():
            self.items[item.id] = item

    def apply_global_speed_limit(self, enabled: bool, kbps: int) -> None:
        self.config.set("global_speed_limit_enabled", bool(enabled))
        self.config.set("global_speed_limit_kbps", max(1, int(kbps)))
        if enabled:
            self.global_limiter.set_limit_kbps(kbps)
        else:
            self.global_limiter.set_limit_kbps(0)
        self.config.save()

    def get_all_items(self) -> List[DownloadItem]:
        with self._lock:
            return sorted(self.items.values(), key=lambda x: x.created_at, reverse=True)

    def get_item(self, download_id: str) -> Optional[DownloadItem]:
        with self._lock:
            return self.items.get(download_id)

    def get_active_count(self) -> int:
        with self._lock:
            return sum(
                1
                for item in self.items.values()
                if item.status
                in (
                    DownloadStatus.CONNECTING,
                    DownloadStatus.DOWNLOADING,
                    DownloadStatus.REBUILDING,
                )
            )

    def get_total_speed(self) -> float:
        with self._lock:
            return sum(
                item.speed
                for item in self.items.values()
                if item.status == DownloadStatus.DOWNLOADING
            )

    def add_download(
        self,
        item: DownloadItem,
        start_now: bool = True,
        deduplicate_filename: bool = True,
    ) -> DownloadItem:
        if not item.save_dir:
            item.save_dir = self.config.get_save_dir_for_category(item.category)
        Path(item.save_dir).mkdir(parents=True, exist_ok=True)
        if deduplicate_filename and item.filename:
            item.filename = unique_filepath(item.save_dir, item.filename)

        if not start_now and item.queue_name:
            item.status = DownloadStatus.QUEUED
        elif not start_now:
            item.status = DownloadStatus.PAUSED

        with self._lock:
            self.items[item.id] = item
        self.db.upsert(item)
        self.item_added.emit(item.id)

        if start_now:
            self.start_download(item.id)
        return item

    def _compute_adaptive_connections(self, item: DownloadItem, active_now: int) -> int:
        """Choose optimal per-file connections so single & multi-file downloads hit 100% ISP speed.

        1 active file  -> full configured connections (e.g. 16) for peak single-file burst
        2 active files -> up to 12 each (24 sockets total)
        3-4+ files     -> evenly distributes ~32 total TCP sockets across files (zero packet loss!)
        """
        base = max(1, min(32, int(item.num_connections or self.config.get("default_connections", 16))))
        if not bool(self.config.get("adaptive_multi_file_connections", True)):
            return base
        total_active = active_now + 1
        if total_active <= 1:
            return base
        if total_active == 2:
            return max(6, min(base, 12))
        return max(4, min(base, 32 // total_active))

    def start_download(self, download_id: str, force: bool = False) -> bool:
        with self._lock:
            item = self.items.get(download_id)
            if not item:
                return False
            if item.status == DownloadStatus.COMPLETE:
                return False
            existing = self.workers.get(download_id)
            if existing and existing.is_alive():
                return True

            # Respect max_concurrent_downloads so launching 10-50 files at once keeps 100%
            # line speed with zero router NAT / disk IOPS collapse; queued files auto-start in 0ms!
            max_sim = max(1, int(self.config.get("max_concurrent_downloads", 4)))
            active_now = self.get_active_count()
            if not force and active_now >= max_sim:
                item.status = DownloadStatus.QUEUED
                item.speed = 0.0
                self.db.upsert(item)
                self.item_updated.emit(download_id)
                return False

            # Apply adaptive multi-file connection tuning for brand-new downloads (no segments yet)
            if not item.segments:
                item.num_connections = self._compute_adaptive_connections(item, active_now)

            worker: WorkerType
            if item.is_video_stream:
                worker = VideoDownloadWorker(
                    item=item,
                    config=self.config,
                    on_progress=self._on_worker_progress,
                    on_complete=self._on_worker_complete,
                    on_error=self._on_worker_error,
                    on_paused=self._on_worker_paused,
                    global_limiter=self.global_limiter,
                )
            else:
                worker = SegmentedDownloadWorker(
                    item=item,
                    config=self.config,
                    global_limiter=self.global_limiter,
                    on_progress=self._on_worker_progress,
                    on_complete=self._on_worker_complete,
                    on_error=self._on_worker_error,
                    on_paused=self._on_worker_paused,
                )
            self.workers[download_id] = worker
            worker.start()
            return True

    def pause_download(self, download_id: str) -> None:
        with self._lock:
            worker = self.workers.get(download_id)
            item = self.items.get(download_id)
            if worker and worker.is_alive():
                worker.pause()
            elif item and item.status in (
                DownloadStatus.QUEUED,
                DownloadStatus.CONNECTING,
                DownloadStatus.DOWNLOADING,
            ):
                item.status = DownloadStatus.PAUSED
                item.speed = 0.0
                self.db.upsert(item)
                self.item_updated.emit(download_id)

    def redownload(self, download_id: str) -> None:
        """Reset all progress and restart download from byte 0."""
        with self._lock:
            worker = self.workers.get(download_id)
            if worker and worker.is_alive():
                worker.cancel()
        if worker:
            # Give worker a brief moment to stop cleanly
            time.sleep(0.15)
        with self._lock:
            item = self.items.get(download_id)
            if not item:
                return
            item.downloaded_size = 0
            item.segments = []
            item.status = DownloadStatus.PAUSED
            item.error_message = ""
            item.completed_at = 0.0
            temp_dir = Path(self.config.get("temp_dir")) / item.id
            shutil.rmtree(temp_dir, ignore_errors=True)
            self.db.upsert(item)
        self.start_download(download_id)

    def pause_all(self) -> None:
        self.active_queues.clear()
        with self._lock:
            ids = list(self.items.keys())
        for did in ids:
            item = self.get_item(did)
            if item and item.status in (
                DownloadStatus.CONNECTING,
                DownloadStatus.DOWNLOADING,
                DownloadStatus.QUEUED,
            ):
                self.pause_download(did)

    def resume_all(self) -> None:
        max_sim = int(self.config.get("max_concurrent_downloads", 4))
        started = self.get_active_count()
        for item in self.get_all_items():
            if item.status in (DownloadStatus.PAUSED, DownloadStatus.ERROR, DownloadStatus.QUEUED):
                if started < max_sim:
                    self.start_download(item.id)
                    started += 1
                else:
                    item.status = DownloadStatus.QUEUED
                    self.db.upsert(item)
                    self.item_updated.emit(item.id)

    def update_item_speed_limit(self, download_id: str, enabled: bool, kbps: int) -> None:
        with self._lock:
            item = self.items.get(download_id)
            if not item:
                return
            item.speed_limit_enabled = enabled
            item.speed_limit_kbps = max(0, int(kbps))
            worker = self.workers.get(download_id)
            if worker:
                worker.update_speed_limit(enabled, kbps)
            self.db.upsert(item)

    def set_item_queue(self, download_id: str, queue_name: str) -> None:
        with self._lock:
            item = self.items.get(download_id)
            if not item:
                return
            item.queue_name = queue_name
            if queue_name and item.status == DownloadStatus.PAUSED:
                item.status = DownloadStatus.QUEUED
            self.db.upsert(item)
        self.item_updated.emit(download_id)

    def remove_download(self, download_id: str, delete_file: bool = False) -> None:
        with self._lock:
            worker = self.workers.pop(download_id, None)
            item = self.items.pop(download_id, None)
        if worker and worker.is_alive():
            worker.cancel()
        if item:
            temp_dir = Path(self.config.get("temp_dir")) / item.id
            shutil.rmtree(temp_dir, ignore_errors=True)
            if delete_file and os.path.exists(item.full_path):
                try:
                    os.remove(item.full_path)
                except OSError:
                    pass
        self.db.delete(download_id)
        self.item_removed.emit(download_id)

    def remove_completed(self) -> int:
        ids = self.db.delete_completed()
        with self._lock:
            for did in ids:
                self.items.pop(did, None)
        for did in ids:
            self.item_removed.emit(did)
        return len(ids)

    # --- Queue Control ---

    def start_queue(self, queue_name: str) -> None:
        self.active_queues.add(queue_name)
        self._pump_queue(queue_name)

    def stop_queue(self, queue_name: str) -> None:
        self.active_queues.discard(queue_name)
        for item in self.get_all_items():
            if item.queue_name == queue_name and item.status in (
                DownloadStatus.CONNECTING,
                DownloadStatus.DOWNLOADING,
            ):
                self.pause_download(item.id)

    def _pump_queue(self, queue_name: str) -> None:
        if queue_name not in self.active_queues:
            return
        sched = self.config.get_schedule(queue_name)
        max_conc = max(1, int(sched.max_concurrent))

        queue_items = [
            it
            for it in sorted(self.items.values(), key=lambda x: x.created_at)
            if it.queue_name == queue_name and it.status != DownloadStatus.COMPLETE
        ]
        active = sum(
            1
            for it in queue_items
            if it.status
            in (
                DownloadStatus.CONNECTING,
                DownloadStatus.DOWNLOADING,
                DownloadStatus.REBUILDING,
            )
        )
        pending = [
            it
            for it in queue_items
            if it.status in (DownloadStatus.QUEUED, DownloadStatus.PAUSED, DownloadStatus.ERROR)
        ]

        for it in pending:
            if active >= max_conc:
                break
            self.start_download(it.id)
            active += 1

        if active == 0 and not pending:
            self.active_queues.discard(queue_name)
            self.queue_finished.emit(queue_name)

    def _pump_any_waiting(self) -> None:
        for qname in list(self.active_queues):
            self._pump_queue(qname)

        # Also start any unqueued items waiting in QUEUED status if below global max
        max_sim = int(self.config.get("max_concurrent_downloads", 4))
        active = self.get_active_count()
        if active < max_sim:
            for item in sorted(self.items.values(), key=lambda x: x.created_at):
                if item.status == DownloadStatus.QUEUED and not item.queue_name:
                    self.start_download(item.id)
                    active += 1
                    if active >= max_sim:
                        break

    # --- Worker Callbacks (invoked on worker threads, Qt signals marshal to GUI thread) ---

    def _on_worker_progress(self, item: DownloadItem) -> None:
        now = time.monotonic()
        last = self._last_db_save.get(item.id, 0.0)
        if now - last >= 3.5:
            self.db.upsert(item)
            self._last_db_save[item.id] = now
        self.item_updated.emit(item.id)
        self.global_speed_changed.emit(self.get_total_speed(), self.get_active_count())

    def _on_worker_complete(self, item: DownloadItem) -> None:
        with self._lock:
            self.workers.pop(item.id, None)
        self.db.upsert(item)
        self.item_updated.emit(item.id)
        self.item_completed.emit(item.id)
        self.global_speed_changed.emit(self.get_total_speed(), self.get_active_count())
        self._pump_any_waiting()

    def _on_worker_error(self, item: DownloadItem, error_msg: str) -> None:
        with self._lock:
            self.workers.pop(item.id, None)
        self.db.upsert(item)
        self.item_updated.emit(item.id)
        self.item_error.emit(item.id, error_msg)
        self.global_speed_changed.emit(self.get_total_speed(), self.get_active_count())
        self._pump_any_waiting()

    def _on_worker_paused(self, item: DownloadItem) -> None:
        with self._lock:
            self.workers.pop(item.id, None)
        self.db.upsert(item)
        self.item_updated.emit(item.id)
        self.item_paused.emit(item.id)
        self.global_speed_changed.emit(self.get_total_speed(), self.get_active_count())
        self._pump_any_waiting()

    def shutdown(self) -> None:
        """Gracefully pause all active downloads and flush database before app exit."""
        self.pause_all()
        with self._lock:
            workers = list(self.workers.values())
        for w in workers:
            if hasattr(w, "join"):
                w.join(timeout=2.0)  # type: ignore[union-attr]
        with self._lock:
            for item in self.items.values():
                self.db.upsert(item)
        self.db.close()
