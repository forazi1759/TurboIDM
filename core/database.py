"""Thread-safe SQLite persistence for TurboIDM downloads with safe schema migrations."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import List, Optional

from core.models import DownloadItem, DownloadStatus, SegmentState


class DownloadDatabase:
    """Stores all downloads and segment metadata in ~/.turboidm/downloads.db."""

    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        # WAL mode + NORMAL sync eliminates blocking NTFS fsync() stalls during heavy multi-file downloads!
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA synchronous=NORMAL;")
        self._conn.execute("PRAGMA temp_store=MEMORY;")
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS downloads (
                    id TEXT PRIMARY KEY,
                    url TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    save_dir TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT 'General',
                    total_size INTEGER NOT NULL DEFAULT 0,
                    downloaded_size INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'Paused',
                    resume_capable INTEGER NOT NULL DEFAULT 0,
                    num_connections INTEGER NOT NULL DEFAULT 8,
                    queue_name TEXT NOT NULL DEFAULT '',
                    description TEXT NOT NULL DEFAULT '',
                    error_message TEXT NOT NULL DEFAULT '',
                    headers_json TEXT NOT NULL DEFAULT '{}',
                    auth_user TEXT NOT NULL DEFAULT '',
                    auth_pass TEXT NOT NULL DEFAULT '',
                    speed_limit_kbps INTEGER NOT NULL DEFAULT 0,
                    speed_limit_enabled INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL DEFAULT 0,
                    last_try_at REAL NOT NULL DEFAULT 0,
                    completed_at REAL NOT NULL DEFAULT 0,
                    is_video_stream INTEGER NOT NULL DEFAULT 0,
                    yt_format_id TEXT NOT NULL DEFAULT '',
                    yt_extract_audio INTEGER NOT NULL DEFAULT 0,
                    direct_video_url TEXT NOT NULL DEFAULT '',
                    direct_audio_url TEXT NOT NULL DEFAULT '',
                    video_exact_size INTEGER NOT NULL DEFAULT 0,
                    audio_exact_size INTEGER NOT NULL DEFAULT 0,
                    checksum_sha256 TEXT NOT NULL DEFAULT '',
                    segments_json TEXT NOT NULL DEFAULT '[]',
                    show_complete_dialog INTEGER NOT NULL DEFAULT 1,
                    open_file_on_done INTEGER NOT NULL DEFAULT 0,
                    open_folder_on_done INTEGER NOT NULL DEFAULT 0,
                    close_dialog_on_done INTEGER NOT NULL DEFAULT 1
                )
                """
            )
            # Safe migration for existing databases created by earlier versions
            existing_cols = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(downloads)").fetchall()
            }
            migrations = [
                ("direct_video_url", "TEXT NOT NULL DEFAULT ''"),
                ("direct_audio_url", "TEXT NOT NULL DEFAULT ''"),
                ("video_exact_size", "INTEGER NOT NULL DEFAULT 0"),
                ("audio_exact_size", "INTEGER NOT NULL DEFAULT 0"),
            ]
            for col_name, col_def in migrations:
                if col_name not in existing_cols:
                    self._conn.execute(
                        f"ALTER TABLE downloads ADD COLUMN {col_name} {col_def}"
                    )
            self._conn.commit()

    def upsert(self, item: DownloadItem) -> None:
        with self._lock:
            segments_json = json.dumps([s.to_dict() for s in item.segments])
            headers_json = json.dumps(item.headers or {})
            self._conn.execute(
                """
                INSERT INTO downloads (
                    id, url, filename, save_dir, category, total_size, downloaded_size,
                    status, resume_capable, num_connections, queue_name, description,
                    error_message, headers_json, auth_user, auth_pass,
                    speed_limit_kbps, speed_limit_enabled, created_at, last_try_at,
                    completed_at, is_video_stream, yt_format_id, yt_extract_audio,
                    direct_video_url, direct_audio_url, video_exact_size, audio_exact_size,
                    checksum_sha256, segments_json, show_complete_dialog,
                    open_file_on_done, open_folder_on_done, close_dialog_on_done
                ) VALUES (
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                )
                ON CONFLICT(id) DO UPDATE SET
                    url=excluded.url,
                    filename=excluded.filename,
                    save_dir=excluded.save_dir,
                    category=excluded.category,
                    total_size=excluded.total_size,
                    downloaded_size=excluded.downloaded_size,
                    status=excluded.status,
                    resume_capable=excluded.resume_capable,
                    num_connections=excluded.num_connections,
                    queue_name=excluded.queue_name,
                    description=excluded.description,
                    error_message=excluded.error_message,
                    headers_json=excluded.headers_json,
                    auth_user=excluded.auth_user,
                    auth_pass=excluded.auth_pass,
                    speed_limit_kbps=excluded.speed_limit_kbps,
                    speed_limit_enabled=excluded.speed_limit_enabled,
                    last_try_at=excluded.last_try_at,
                    completed_at=excluded.completed_at,
                    is_video_stream=excluded.is_video_stream,
                    yt_format_id=excluded.yt_format_id,
                    yt_extract_audio=excluded.yt_extract_audio,
                    direct_video_url=excluded.direct_video_url,
                    direct_audio_url=excluded.direct_audio_url,
                    video_exact_size=excluded.video_exact_size,
                    audio_exact_size=excluded.audio_exact_size,
                    checksum_sha256=excluded.checksum_sha256,
                    segments_json=excluded.segments_json,
                    show_complete_dialog=excluded.show_complete_dialog,
                    open_file_on_done=excluded.open_file_on_done,
                    open_folder_on_done=excluded.open_folder_on_done,
                    close_dialog_on_done=excluded.close_dialog_on_done
                """,
                (
                    item.id,
                    item.url,
                    item.filename,
                    item.save_dir,
                    item.category,
                    int(item.total_size),
                    int(item.downloaded_size),
                    item.status.value,
                    1 if item.resume_capable else 0,
                    int(item.num_connections),
                    item.queue_name,
                    item.description,
                    item.error_message,
                    headers_json,
                    item.auth_user,
                    item.auth_pass,
                    int(item.speed_limit_kbps),
                    1 if item.speed_limit_enabled else 0,
                    float(item.created_at),
                    float(item.last_try_at),
                    float(item.completed_at),
                    1 if item.is_video_stream else 0,
                    item.yt_format_id,
                    1 if item.yt_extract_audio else 0,
                    item.direct_video_url,
                    item.direct_audio_url,
                    int(item.video_exact_size),
                    int(item.audio_exact_size),
                    item.checksum_sha256,
                    segments_json,
                    1 if item.show_complete_dialog else 0,
                    1 if item.open_file_on_done else 0,
                    1 if item.open_folder_on_done else 0,
                    1 if item.close_dialog_on_done else 0,
                ),
            )
            self._conn.commit()

    def load_all(self) -> List[DownloadItem]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM downloads ORDER BY created_at DESC"
            ).fetchall()
            return [self._row_to_item(row) for row in rows]

    def get(self, download_id: str) -> Optional[DownloadItem]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM downloads WHERE id = ?", (download_id,)
            ).fetchone()
            return self._row_to_item(row) if row else None

    def delete(self, download_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM downloads WHERE id = ?", (download_id,))
            self._conn.commit()

    def delete_completed(self) -> List[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id FROM downloads WHERE status = ?",
                (DownloadStatus.COMPLETE.value,),
            ).fetchall()
            ids = [r["id"] for r in rows]
            self._conn.execute(
                "DELETE FROM downloads WHERE status = ?",
                (DownloadStatus.COMPLETE.value,),
            )
            self._conn.commit()
            return ids

    @staticmethod
    def _row_to_item(row: sqlite3.Row) -> DownloadItem:
        try:
            status = DownloadStatus(row["status"])
        except ValueError:
            status = DownloadStatus.PAUSED
        if status in (
            DownloadStatus.DOWNLOADING,
            DownloadStatus.CONNECTING,
            DownloadStatus.REBUILDING,
        ):
            status = DownloadStatus.PAUSED

        try:
            headers = json.loads(row["headers_json"] or "{}")
        except Exception:
            headers = {}

        try:
            seg_dicts = json.loads(row["segments_json"] or "[]")
            segments = [SegmentState.from_dict(d) for d in seg_dicts]
        except Exception:
            segments = []

        return DownloadItem(
            id=row["id"],
            url=row["url"],
            filename=row["filename"],
            save_dir=row["save_dir"],
            category=row["category"],
            total_size=int(row["total_size"]),
            downloaded_size=int(row["downloaded_size"]),
            status=status,
            resume_capable=bool(row["resume_capable"]),
            num_connections=int(row["num_connections"]),
            queue_name=row["queue_name"] or "",
            description=row["description"] or "",
            error_message=row["error_message"] or "",
            headers=headers,
            auth_user=row["auth_user"] or "",
            auth_pass=row["auth_pass"] or "",
            speed_limit_kbps=int(row["speed_limit_kbps"]),
            speed_limit_enabled=bool(row["speed_limit_enabled"]),
            created_at=float(row["created_at"]),
            last_try_at=float(row["last_try_at"]),
            completed_at=float(row["completed_at"]),
            is_video_stream=bool(row["is_video_stream"]),
            yt_format_id=row["yt_format_id"] or "",
            yt_extract_audio=bool(row["yt_extract_audio"]),
            direct_video_url=row["direct_video_url"] or "",
            direct_audio_url=row["direct_audio_url"] or "",
            video_exact_size=int(row["video_exact_size"] or 0),
            audio_exact_size=int(row["audio_exact_size"] or 0),
            checksum_sha256=row["checksum_sha256"] or "",
            segments=segments,
            show_complete_dialog=bool(row["show_complete_dialog"]),
            open_file_on_done=bool(row["open_file_on_done"]),
            open_folder_on_done=bool(row["open_folder_on_done"]),
            close_dialog_on_done=bool(row["close_dialog_on_done"]),
        )

    def close(self) -> None:
        with self._lock:
            self._conn.close()
