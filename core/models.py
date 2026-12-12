"""Data models for TurboIDM."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional


class DownloadStatus(str, Enum):
    QUEUED = "Queued"
    CONNECTING = "Connecting..."
    DOWNLOADING = "Downloading"
    REBUILDING = "Rebuilding file..."
    PAUSED = "Paused"
    COMPLETE = "Complete"
    ERROR = "Error"


CATEGORIES = [
    "Compressed",
    "Documents",
    "Music",
    "Programs",
    "Video",
    "General",
]

DEFAULT_QUEUES = [
    "Main Download Queue",
    "Synchronization Queue",
]


@dataclass
class SegmentState:
    """State of an individual byte-range connection segment."""

    index: int
    start_byte: int
    end_byte: int  # Inclusive; -1 means unknown total size (single-stream)
    downloaded: int = 0
    status: str = "Waiting..."
    finished: bool = False
    speed: float = 0.0
    stream_role: str = "main"  # "main", "video", or "audio"
    visual_offset: int = 0  # Offset on combined progress bar (e.g. audio placed after video)

    @property
    def total_bytes(self) -> int:
        if self.end_byte < 0:
            return 0
        return max(0, self.end_byte - self.start_byte + 1)

    @property
    def current_byte(self) -> int:
        return self.start_byte + self.downloaded

    @property
    def remaining(self) -> int:
        if self.end_byte < 0:
            return -1
        return max(0, self.total_bytes - self.downloaded)

    @property
    def progress_fraction(self) -> float:
        total = self.total_bytes
        if total <= 0:
            return 1.0 if self.finished else 0.0
        return min(1.0, self.downloaded / total)

    def to_dict(self) -> dict:
        return {
            "index": self.index,
            "start_byte": self.start_byte,
            "end_byte": self.end_byte,
            "downloaded": self.downloaded,
            "status": self.status,
            "finished": self.finished,
            "stream_role": self.stream_role,
            "visual_offset": self.visual_offset,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "SegmentState":
        return cls(
            index=int(data["index"]),
            start_byte=int(data["start_byte"]),
            end_byte=int(data["end_byte"]),
            downloaded=int(data.get("downloaded", 0)),
            status=str(data.get("status", "Paused")),
            finished=bool(data.get("finished", False)),
            stream_role=str(data.get("stream_role", "main")),
            visual_offset=int(data.get("visual_offset", 0)),
        )


@dataclass
class DownloadItem:
    """Represents a single download task managed by TurboIDM."""

    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    url: str = ""
    filename: str = ""
    save_dir: str = ""
    category: str = "General"
    total_size: int = 0  # 0 or -1 if unknown
    downloaded_size: int = 0
    status: DownloadStatus = DownloadStatus.PAUSED
    resume_capable: bool = False
    num_connections: int = 8
    speed: float = 0.0  # bytes/sec
    eta_seconds: float = -1.0
    queue_name: str = ""  # "", "Main Download Queue", etc.
    description: str = ""
    error_message: str = ""
    headers: Dict[str, str] = field(default_factory=dict)
    auth_user: str = ""
    auth_pass: str = ""
    speed_limit_kbps: int = 0  # 0 = unlimited (per-download)
    speed_limit_enabled: bool = False
    created_at: float = field(default_factory=time.time)
    last_try_at: float = field(default_factory=time.time)
    completed_at: float = 0.0
    is_video_stream: bool = False
    yt_format_id: str = ""
    yt_extract_audio: bool = False
    direct_video_url: str = ""
    direct_audio_url: str = ""
    video_exact_size: int = 0
    audio_exact_size: int = 0
    checksum_sha256: str = ""
    segments: List[SegmentState] = field(default_factory=list)
    # Completion options
    show_complete_dialog: bool = True
    open_file_on_done: bool = False
    open_folder_on_done: bool = False
    close_dialog_on_done: bool = True

    @property
    def full_path(self) -> str:
        import os

        return os.path.join(self.save_dir, self.filename)

    @property
    def progress_percent(self) -> float:
        if self.status == DownloadStatus.COMPLETE:
            return 100.0
        if self.total_size <= 0:
            return 0.0
        return min(100.0, (self.downloaded_size / self.total_size) * 100.0)

    @property
    def queue_code(self) -> str:
        if not self.queue_name:
            return ""
        if "Main" in self.queue_name:
            return "M"
        if "Sync" in self.queue_name:
            return "S"
        return self.queue_name[0].upper()

    @property
    def status_display(self) -> str:
        if self.status == DownloadStatus.COMPLETE:
            return "Complete"
        if self.status == DownloadStatus.DOWNLOADING:
            if self.total_size > 0:
                return f"{self.progress_percent:.2f}%"
            return "Downloading..."
        if self.status == DownloadStatus.PAUSED:
            if self.total_size > 0 and self.downloaded_size > 0:
                return f"Paused ({self.progress_percent:.1f}%)"
            return "Paused"
        if self.status == DownloadStatus.ERROR:
            return f"Error: {self.error_message[:40]}" if self.error_message else "Error"
        return self.status.value


@dataclass
class QueueSchedule:
    """Schedule configuration for a download queue."""

    queue_name: str = "Main Download Queue"
    max_concurrent: int = 4
    start_enabled: bool = False
    start_time: str = "02:00"  # HH:MM 24h
    stop_enabled: bool = False
    stop_time: str = "06:00"  # HH:MM 24h
    daily_repeat: bool = False
    exit_when_done: bool = False
    shutdown_when_done: bool = False

    def to_dict(self) -> dict:
        return {
            "queue_name": self.queue_name,
            "max_concurrent": self.max_concurrent,
            "start_enabled": self.start_enabled,
            "start_time": self.start_time,
            "stop_enabled": self.stop_enabled,
            "stop_time": self.stop_time,
            "daily_repeat": self.daily_repeat,
            "exit_when_done": self.exit_when_done,
            "shutdown_when_done": self.shutdown_when_done,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "QueueSchedule":
        return cls(
            queue_name=data.get("queue_name", "Main Download Queue"),
            max_concurrent=int(data.get("max_concurrent", 4)),
            start_enabled=bool(data.get("start_enabled", False)),
            start_time=str(data.get("start_time", "02:00")),
            stop_enabled=bool(data.get("stop_enabled", False)),
            stop_time=str(data.get("stop_time", "06:00")),
            daily_repeat=bool(data.get("daily_repeat", False)),
            exit_when_done=bool(data.get("exit_when_done", False)),
            shutdown_when_done=bool(data.get("shutdown_when_done", False)),
        )
