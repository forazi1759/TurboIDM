"""High-speed multi-segment HTTP/HTTPS download engine (IDM-style architecture).

Features:
- Multi-connection segmented downloading (1..32 connections)
- Dynamic segmentation (work-stealing when a fast connection finishes early)
- Byte-accurate Pause & Resume persisted across restarts via per-segment .part files
- Token-bucket Global & Per-Download Speed Limiter
- Automatic retries with exponential backoff
- Classic IDM "Rebuilding file..." atomic merge verification
"""

from __future__ import annotations

import os
import shutil
import threading
import time
from collections import deque
from pathlib import Path
from typing import Callable, Deque, List, Optional, Tuple

import requests

from core.config import AppConfig
from core.http_turbo import (
    DISK_WRITE_BUFFER,
    REBUILD_COPY_CHUNK,
    STREAM_READ_CHUNK,
    create_turbo_session,
    iter_raw_chunks,
)
from core.models import DownloadItem, DownloadStatus, SegmentState
from core.utils import probe_url


class TokenBucketLimiter:
    """Thread-safe token bucket bandwidth throttle with lock-free unlimited fast path."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rate_bps: float = 0.0  # 0 = unlimited
        self._tokens: float = 0.0
        self._last_refill: float = time.monotonic()

    def set_limit_kbps(self, kbps: float) -> None:
        with self._lock:
            self._rate_bps = max(0.0, float(kbps) * 1024.0)
            self._tokens = min(self._tokens, self._rate_bps) if self._rate_bps > 0 else 0.0
            self._last_refill = time.monotonic()

    @property
    def rate_bps(self) -> float:
        return self._rate_bps

    def consume(self, num_bytes: int, cancel_event: threading.Event) -> None:
        # Lock-free fast path: ZERO mutex contention across 32-64 threads when unlimited!
        if self._rate_bps <= 0.0 or num_bytes <= 0:
            return
        remaining = float(num_bytes)
        while remaining > 0.0 and not cancel_event.is_set():
            with self._lock:
                rate = self._rate_bps
                if rate <= 0.0:
                    return
                now = time.monotonic()
                elapsed = now - self._last_refill
                self._last_refill = now
                max_burst = max(rate * 0.5, 32768.0)
                self._tokens = min(max_burst, self._tokens + elapsed * rate)
                take = min(remaining, max_burst)
                if self._tokens >= take:
                    self._tokens -= take
                    remaining -= take
                    if remaining <= 0.0:
                        return
                    continue
                deficit = take - self._tokens
                wait_time = min(0.15, deficit / rate)
            cancel_event.wait(timeout=max(0.005, wait_time))


class SegmentedDownloadWorker:
    """Executes one DownloadItem using N concurrent high-speed TCP byte-range connections."""

    CHUNK_SIZE = STREAM_READ_CHUNK  # 256 KB direct raw socket reads
    MIN_SEGMENT_SIZE = 256 * 1024  # Don't split below 256 KB
    MIN_STEAL_REMAINING = 2 * 1024 * 1024  # Only split slow segments when >= 2 MB remains (avoids wasteful TLS handshakes!)

    def __init__(
        self,
        item: DownloadItem,
        config: AppConfig,
        global_limiter: TokenBucketLimiter,
        on_progress: Callable[[DownloadItem], None],
        on_complete: Callable[[DownloadItem], None],
        on_error: Callable[[DownloadItem, str], None],
        on_paused: Callable[[DownloadItem], None],
    ) -> None:
        self.item = item
        self.config = config
        self.global_limiter = global_limiter
        self.local_limiter = TokenBucketLimiter()
        self.on_progress = on_progress
        self.on_complete = on_complete
        self.on_error = on_error
        self.on_paused = on_paused

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._pause_requested = False
        self._thread: Optional[threading.Thread] = None
        self._fatal_error: str = ""
        self._speed_samples: Deque[Tuple[float, int]] = deque()
        self._last_bytes_total: int = 0
        self._apply_local_limit()

    def _apply_local_limit(self) -> None:
        if self.item.speed_limit_enabled and self.item.speed_limit_kbps > 0:
            self.local_limiter.set_limit_kbps(self.item.speed_limit_kbps)
        else:
            self.local_limiter.set_limit_kbps(0)

    def update_speed_limit(self, enabled: bool, kbps: int) -> None:
        self.item.speed_limit_enabled = enabled
        self.item.speed_limit_kbps = max(0, int(kbps))
        self._apply_local_limit()

    @property
    def temp_folder(self) -> Path:
        folder = Path(self.config.get("temp_dir")) / self.item.id
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def _part_path(self, seg_index: int) -> Path:
        return self.temp_folder / f"part_{seg_index:03d}.part"

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._pause_requested = False
        self._fatal_error = ""
        self._thread = threading.Thread(
            target=self._run, name=f"IDMWorker-{self.item.id}", daemon=True
        )
        self._thread.start()

    def pause(self) -> None:
        self._pause_requested = True
        self._stop_event.set()

    def cancel(self) -> None:
        self._pause_requested = False
        self._stop_event.set()

    def is_alive(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def join(self, timeout: Optional[float] = None) -> None:
        if self._thread:
            self._thread.join(timeout=timeout)

    def _build_request_kwargs(self, extra_headers: Optional[dict] = None) -> dict:
        headers = {
            k: v
            for k, v in (self.item.headers or {}).items()
            if v and not k.lower().startswith("x-turboidm-")
        }
        ua = self.config.get("user_agent", "")
        if ua and not any(k.lower() == "user-agent" for k in headers):
            headers["User-Agent"] = ua
        if extra_headers:
            headers.update(extra_headers)
        auth = (
            (self.item.auth_user, self.item.auth_pass)
            if self.item.auth_user
            else None
        )
        return {
            "headers": headers,
            "auth": auth,
            "proxies": self.config.get_proxies(),
            "timeout": int(self.config.get("connect_timeout", 20)),
            "verify": bool(self.config.get("verify_ssl", True)),
            "allow_redirects": True,
        }

    def _run(self) -> None:
        try:
            self.item.status = DownloadStatus.CONNECTING
            self.item.error_message = ""
            self.item.last_try_at = time.time()
            self.on_progress(self.item)

            # Probe metadata if unknown or no segments exist yet
            if not self.item.segments or self.item.total_size <= 0:
                auth = (
                    (self.item.auth_user, self.item.auth_pass)
                    if self.item.auth_user
                    else None
                )
                probe = probe_url(
                    self.item.url,
                    headers=self.item.headers,
                    auth=auth,
                    proxies=self.config.get_proxies(),
                    timeout=int(self.config.get("connect_timeout", 20)),
                    verify_ssl=bool(self.config.get("verify_ssl", True)),
                    user_agent=self.config.get("user_agent", ""),
                )
                if probe.error and probe.status_code >= 400:
                    raise RuntimeError(probe.error)
                if probe.total_size > 0:
                    self.item.total_size = probe.total_size
                self.item.resume_capable = probe.resume_capable
                if not self.item.filename and probe.filename:
                    self.item.filename = probe.filename

            if self._stop_event.is_set():
                self._finish_paused()
                return

            self._prepare_segments()
            self.item.status = DownloadStatus.DOWNLOADING
            self._last_bytes_total = self._sum_downloaded()
            self._speed_samples.clear()
            self._speed_samples.append((time.monotonic(), self._last_bytes_total))
            self.on_progress(self.item)

            # Launch segment worker threads
            active_threads: List[threading.Thread] = []
            if self.item.resume_capable and self.item.total_size > 0:
                for seg in list(self.item.segments):
                    if not seg.finished:
                        t = threading.Thread(
                            target=self._segment_worker_loop,
                            args=(seg,),
                            daemon=True,
                        )
                        active_threads.append(t)
                        t.start()
            else:
                # Single-stream download
                seg = self.item.segments[0]
                t = threading.Thread(
                    target=self._single_stream_worker,
                    args=(seg,),
                    daemon=True,
                )
                active_threads.append(t)
                t.start()

            # Progress monitor loop while worker threads run
            while any(t.is_alive() for t in active_threads):
                self._update_metrics()
                self.on_progress(self.item)
                time.sleep(0.2)

            for t in active_threads:
                t.join()

            self._update_metrics()

            if self._stop_event.is_set():
                if self._pause_requested:
                    self._finish_paused()
                return

            if self._fatal_error:
                raise RuntimeError(self._fatal_error)

            # Verify all segments finished
            with self._lock:
                incomplete = [s for s in self.item.segments if not s.finished]
            if incomplete:
                raise RuntimeError(
                    f"{len(incomplete)} connection segment(s) did not complete."
                )

            # Classic IDM "Rebuilding file..." assembly phase
            self.item.status = DownloadStatus.REBUILDING
            self.item.speed = 0.0
            self.item.eta_seconds = 0.0
            self.on_progress(self.item)
            self._rebuild_final_file()

            # Cleanup temp part files
            shutil.rmtree(self.temp_folder, ignore_errors=True)

            self.item.status = DownloadStatus.COMPLETE
            self.item.downloaded_size = (
                self.item.total_size
                if self.item.total_size > 0
                else os.path.getsize(self.item.full_path)
            )
            if self.item.total_size <= 0:
                self.item.total_size = self.item.downloaded_size
            self.item.speed = 0.0
            self.item.eta_seconds = 0.0
            self.item.completed_at = time.time()
            self.on_progress(self.item)
            self.on_complete(self.item)

        except Exception as exc:
            if self._pause_requested:
                self._finish_paused()
                return
            self.item.status = DownloadStatus.ERROR
            self.item.speed = 0.0
            self.item.eta_seconds = -1.0
            self.item.error_message = str(exc)
            self.on_progress(self.item)
            self.on_error(self.item, str(exc))

    def _finish_paused(self) -> None:
        with self._lock:
            for seg in self.item.segments:
                if not seg.finished:
                    seg.status = "Paused"
                    seg.speed = 0.0
        self.item.status = DownloadStatus.PAUSED
        self.item.speed = 0.0
        self.item.eta_seconds = -1.0
        self.item.downloaded_size = self._sum_downloaded()
        self.on_progress(self.item)
        self.on_paused(self.item)

    def _prepare_segments(self) -> None:
        """Create initial segments or reconcile persisted segments with on-disk .part files."""
        with self._lock:
            if (
                self.item.segments
                and self.item.resume_capable
                and self.item.total_size > 0
            ):
                # Reconcile byte offsets with actual .part files on disk
                valid = True
                for seg in self.item.segments:
                    part = self._part_path(seg.index)
                    on_disk = part.stat().st_size if part.exists() else 0
                    seg_total = seg.total_bytes
                    if on_disk > seg_total and seg_total > 0:
                        # Truncate excess bytes if any
                        with open(part, "r+b") as fh:
                            fh.truncate(seg_total)
                        on_disk = seg_total
                    seg.downloaded = on_disk
                    seg.finished = seg_total > 0 and on_disk >= seg_total
                    seg.status = "Finished" if seg.finished else "Connecting..."
                if valid:
                    self.item.downloaded_size = self._sum_downloaded()
                    return

            # Start fresh segments
            shutil.rmtree(self.temp_folder, ignore_errors=True)
            self.temp_folder.mkdir(parents=True, exist_ok=True)
            self.item.segments = []

            if not self.item.resume_capable or self.item.total_size <= 0:
                self.item.segments.append(
                    SegmentState(
                        index=0,
                        start_byte=0,
                        end_byte=self.item.total_size - 1
                        if self.item.total_size > 0
                        else -1,
                        downloaded=0,
                        status="Connecting...",
                    )
                )
                self.item.downloaded_size = 0
                return

            desired = max(1, min(32, int(self.item.num_connections or 8)))
            max_sensible = max(1, self.item.total_size // self.MIN_SEGMENT_SIZE)
            count = max(1, min(desired, max_sensible))
            base_chunk = self.item.total_size // count
            offset = 0
            for i in range(count):
                end = (
                    self.item.total_size - 1
                    if i == count - 1
                    else offset + base_chunk - 1
                )
                self.item.segments.append(
                    SegmentState(
                        index=i,
                        start_byte=offset,
                        end_byte=end,
                        downloaded=0,
                        status="Connecting...",
                    )
                )
                offset = end + 1
            self.item.downloaded_size = 0

    def _segment_worker_loop(self, initial_seg: SegmentState) -> None:
        """Download assigned segment over a persistent TurboSession, then dynamically steal work."""
        session = create_turbo_session(proxies=self.config.get_proxies(), pool_size=8)
        seg: Optional[SegmentState] = initial_seg
        try:
            while seg is not None and not self._stop_event.is_set():
                ok = self._download_segment(seg, session)
                if not ok or self._stop_event.is_set():
                    return
                # Dynamic work-stealing just like real IDM!
                seg = self._steal_work()
        finally:
            session.close()

    def _steal_work(self) -> Optional[SegmentState]:
        """Split the largest remaining active segment in half so fast connections help."""
        with self._lock:
            max_segments = max(16, int(self.item.num_connections or 8) * 2)
            if len(self.item.segments) >= max_segments:
                return None
            victim: Optional[SegmentState] = None
            best_rem = 0
            for s in self.item.segments:
                if not s.finished and s.end_byte >= 0:
                    rem = s.remaining
                    if rem > best_rem:
                        best_rem = rem
                        victim = s
            if victim is None or best_rem < self.MIN_STEAL_REMAINING:
                return None

            cur_pos = victim.start_byte + victim.downloaded
            half = (victim.end_byte - cur_pos) // 2
            if half < self.MIN_SEGMENT_SIZE:
                return None
            split_point = cur_pos + half
            old_end = victim.end_byte
            victim.end_byte = split_point

            new_seg = SegmentState(
                index=len(self.item.segments),
                start_byte=split_point + 1,
                end_byte=old_end,
                downloaded=0,
                status="Connecting...",
            )
            self.item.segments.append(new_seg)
            return new_seg

    def _download_segment(self, seg: SegmentState, session: requests.Session) -> bool:
        max_retries = int(self.config.get("max_retries", 5))
        attempt = 0

        while not self._stop_event.is_set():
            with self._lock:
                if seg.downloaded >= seg.total_bytes and seg.total_bytes > 0:
                    seg.finished = True
                    seg.status = "Finished"
                    seg.speed = 0.0
                    return True
                range_start = seg.start_byte + seg.downloaded
                range_end = seg.end_byte

            try:
                seg.status = "Connecting..." if attempt == 0 else f"Retrying ({attempt}/{max_retries})..."
                kwargs = self._build_request_kwargs(
                    extra_headers={
                        "Range": f"bytes={range_start}-{range_end}",
                        "Accept-Encoding": "identity",
                    }
                )
                kwargs.pop("proxies", None)  # Already configured on TurboSession
                with session.get(self.item.url, stream=True, **kwargs) as resp:
                    if resp.status_code not in (200, 206):
                        raise RuntimeError(f"HTTP {resp.status_code}")

                    # Server ignored Range header and sent full file
                    if resp.status_code == 200 and range_start > 0:
                        raise RuntimeError("Server refused byte-range resume (HTTP 200)")

                    attempt = 0
                    seg.status = "Receiving data..."
                    part_file = self._part_path(seg.index)
                    mode = "ab" if seg.downloaded > 0 and part_file.exists() else "wb"
                    last_tick = time.monotonic()
                    tick_bytes = 0

                    with open(part_file, mode, buffering=DISK_WRITE_BUFFER) as fh:
                        for chunk in iter_raw_chunks(resp, self.CHUNK_SIZE):
                            if self._stop_event.is_set():
                                seg.status = "Paused"
                                seg.speed = 0.0
                                return False
                            if not chunk:
                                continue

                            # Respect global & per-download speed limiters (lock-free when unlimited!)
                            self.local_limiter.consume(len(chunk), self._stop_event)
                            self.global_limiter.consume(len(chunk), self._stop_event)
                            if self._stop_event.is_set():
                                seg.status = "Paused"
                                seg.speed = 0.0
                                return False

                            with self._lock:
                                allowed = seg.end_byte - (seg.start_byte + seg.downloaded) + 1
                                if allowed <= 0:
                                    seg.finished = True
                                    seg.status = "Finished"
                                    seg.speed = 0.0
                                    return True
                                if len(chunk) > allowed:
                                    chunk = chunk[:allowed]

                            fh.write(chunk)
                            written = len(chunk)
                            tick_bytes += written
                            now = time.monotonic()
                            dt = now - last_tick
                            if dt >= 0.35:
                                seg.speed = tick_bytes / dt
                                tick_bytes = 0
                                last_tick = now

                            with self._lock:
                                seg.downloaded += written
                                if seg.downloaded >= seg.total_bytes:
                                    seg.finished = True
                                    seg.status = "Finished"
                                    seg.speed = 0.0
                                    return True

                    with self._lock:
                        if seg.downloaded >= seg.total_bytes:
                            seg.finished = True
                            seg.status = "Finished"
                            seg.speed = 0.0
                            return True
                        # Connection closed early by server -> retry remaining bytes
                        raise RuntimeError("Connection closed before segment completed")

            except Exception as exc:
                if self._stop_event.is_set():
                    seg.status = "Paused"
                    seg.speed = 0.0
                    return False
                attempt += 1
                if attempt > max_retries:
                    seg.status = f"Error: {str(exc)[:30]}"
                    seg.speed = 0.0
                    with self._lock:
                        if not self._fatal_error:
                            self._fatal_error = f"Segment {seg.index + 1}: {exc}"
                        self._stop_event.set()
                    return False
                backoff = min(5.0, 0.5 * (2 ** (attempt - 1)))
                seg.status = f"Wait {backoff:.1f}s (retry {attempt})..."
                seg.speed = 0.0
                self._stop_event.wait(timeout=backoff)

        return False

    def _single_stream_worker(self, seg: SegmentState) -> None:
        """Fallback for servers that do not support Range requests."""
        max_retries = int(self.config.get("max_retries", 5))
        attempt = 0
        session = create_turbo_session(proxies=self.config.get_proxies(), pool_size=4)
        try:
            while not self._stop_event.is_set():
                try:
                    seg.status = "Connecting..."
                    kwargs = self._build_request_kwargs(
                        extra_headers={"Accept-Encoding": "identity"}
                    )
                    kwargs.pop("proxies", None)
                    with session.get(self.item.url, stream=True, **kwargs) as resp:
                        if resp.status_code >= 400:
                            raise RuntimeError(f"HTTP {resp.status_code}")
                        cl = resp.headers.get("Content-Length")
                        if cl and cl.isdigit():
                            self.item.total_size = int(cl)
                            seg.end_byte = self.item.total_size - 1

                        seg.status = "Receiving data..."
                        seg.downloaded = 0
                        part_file = self._part_path(seg.index)
                        with open(part_file, "wb", buffering=DISK_WRITE_BUFFER) as fh:
                            for chunk in iter_raw_chunks(resp, self.CHUNK_SIZE):
                                if self._stop_event.is_set():
                                    seg.status = "Paused"
                                    return
                                if not chunk:
                                    continue
                                self.local_limiter.consume(len(chunk), self._stop_event)
                                self.global_limiter.consume(len(chunk), self._stop_event)
                                if self._stop_event.is_set():
                                    seg.status = "Paused"
                                    return
                                fh.write(chunk)
                                with self._lock:
                                    seg.downloaded += len(chunk)

                        with self._lock:
                            seg.finished = True
                            seg.status = "Finished"
                            seg.speed = 0.0
                            if self.item.total_size <= 0:
                                self.item.total_size = seg.downloaded
                                seg.end_byte = seg.downloaded - 1
                        return
                except Exception as exc:
                    if self._stop_event.is_set():
                        return
                    attempt += 1
                    if attempt > max_retries:
                        seg.status = f"Error: {str(exc)[:30]}"
                        with self._lock:
                            self._fatal_error = str(exc)
                        return
                    self._stop_event.wait(timeout=min(5.0, 0.8 * attempt))
        finally:
            session.close()

    def _rebuild_final_file(self) -> None:
        """Sequentially merge verified .part files into the destination file atomically."""
        save_dir = Path(self.item.save_dir)
        save_dir.mkdir(parents=True, exist_ok=True)
        final_path = Path(self.item.full_path)
        staging_path = final_path.with_name(final_path.name + ".idm_building")

        ordered = sorted(self.item.segments, key=lambda s: s.start_byte)
        expected_offset = 0

        with open(staging_path, "wb", buffering=REBUILD_COPY_CHUNK) as out_fh:
            for seg in ordered:
                if seg.end_byte >= 0 and seg.start_byte != expected_offset:
                    raise RuntimeError(
                        f"Integrity gap detected at byte {expected_offset} (got {seg.start_byte})"
                    )
                part_file = self._part_path(seg.index)
                if not part_file.exists():
                    raise RuntimeError(f"Missing temporary part file: {part_file.name}")

                copied = 0
                seg_expected = seg.total_bytes if seg.end_byte >= 0 else None
                with open(part_file, "rb", buffering=REBUILD_COPY_CHUNK) as in_fh:
                    while True:
                        buf = in_fh.read(REBUILD_COPY_CHUNK)
                        if not buf:
                            break
                        if seg_expected is not None and copied + len(buf) > seg_expected:
                            buf = buf[: seg_expected - copied]
                        out_fh.write(buf)
                        copied += len(buf)
                        if seg_expected is not None and copied >= seg_expected:
                            break

                if seg_expected is not None and copied != seg_expected:
                    raise RuntimeError(
                        f"Part {seg.index + 1} size mismatch: expected {seg_expected}, got {copied}"
                    )
                expected_offset += copied

        os.replace(staging_path, final_path)

    def _sum_downloaded(self) -> int:
        with self._lock:
            return sum(s.downloaded for s in self.item.segments)

    def _update_metrics(self) -> None:
        now = time.monotonic()
        total_dl = self._sum_downloaded()
        self.item.downloaded_size = total_dl
        self._speed_samples.append((now, total_dl))
        # Keep 2.5-second sliding window for silky-smooth IDM speed readout
        cutoff = now - 2.5
        while len(self._speed_samples) > 2 and self._speed_samples[0][0] < cutoff:
            self._speed_samples.popleft()

        if len(self._speed_samples) >= 2:
            t0, b0 = self._speed_samples[0]
            t1, b1 = self._speed_samples[-1]
            dt = t1 - t0
            if dt > 0.05:
                self.item.speed = max(0.0, (b1 - b0) / dt)
        if self.item.speed > 0 and self.item.total_size > 0:
            remaining = max(0, self.item.total_size - total_dl)
            self.item.eta_seconds = remaining / self.item.speed
        else:
            self.item.eta_seconds = -1.0
