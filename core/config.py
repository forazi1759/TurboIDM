"""Persistent JSON application configuration for TurboIDM."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Dict, List

from core.models import QueueSchedule


def get_app_data_dir() -> Path:
    """Return persistent configuration & state directory (~/.turboidm)."""
    env_override = os.environ.get("TURBOIDM_DATA_DIR")
    if env_override:
        base = Path(env_override)
    else:
        base = Path.home() / ".turboidm"
    base.mkdir(parents=True, exist_ok=True)
    return base


def get_default_downloads_dir() -> Path:
    """Return user's default Downloads folder."""
    dl = Path.home() / "Downloads" / "TurboIDM"
    dl.mkdir(parents=True, exist_ok=True)
    return dl


DEFAULT_CATEGORY_EXTENSIONS: Dict[str, List[str]] = {
    "Compressed": ["zip", "rar", "7z", "tar", "gz", "bz2", "xz", "iso", "cab", "zst", "arj", "lzh"],
    "Documents": ["pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt", "rtf", "csv", "epub", "odt", "md"],
    "Music": ["mp3", "wav", "flac", "aac", "ogg", "m4a", "wma", "opus", "aiff", "mid"],
    "Programs": ["exe", "msi", "dmg", "pkg", "deb", "rpm", "apk", "appimage", "bin", "bat", "sh", "msix"],
    "Video": ["mp4", "mkv", "avi", "mov", "webm", "flv", "wmv", "m4v", "ts", "mpg", "mpeg", "3gp", "m3u8"],
    "General": [],
}


class AppConfig:
    """Manages persistent settings in ~/.turboidm/config.json."""

    def __init__(self, data_dir: Path | None = None):
        self.data_dir = data_dir or get_app_data_dir()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.config_path = self.data_dir / "config.json"
        self.temp_dir = self.data_dir / "temp"
        self.temp_dir.mkdir(parents=True, exist_ok=True)

        default_dl = get_default_downloads_dir()
        self.data: dict = {
            "default_save_dir": str(default_dl),
            "temp_dir": str(self.temp_dir),
            "category_dirs": {
                "Compressed": str(default_dl / "Compressed"),
                "Documents": str(default_dl / "Documents"),
                "Music": str(default_dl / "Music"),
                "Programs": str(default_dl / "Programs"),
                "Video": str(default_dl / "Video"),
                "General": str(default_dl),
            },
            "category_extensions": {k: list(v) for k, v in DEFAULT_CATEGORY_EXTENSIONS.items()},
            "default_connections": 16,
            "max_concurrent_downloads": 4,
            "adaptive_multi_file_connections": True,
            "speed_profile_v2": True,
            "global_speed_limit_enabled": False,
            "global_speed_limit_kbps": 1024,
            "connect_timeout": 20,
            "max_retries": 5,
            "verify_ssl": True,
            "user_agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
            "clipboard_monitor": True,
            "clipboard_extensions": [
                "zip", "rar", "7z", "iso", "exe", "msi", "apk", "deb", "dmg",
                "pdf", "mp4", "mkv", "avi", "mov", "webm", "mp3", "flac", "tar", "gz",
            ],
            "minimize_to_tray": True,
            "show_complete_dialog": True,
            "show_progress_dialog": True,
            "auto_close_progress_dialog": True,
            "show_video_file_info": True,
            "extension_setup_done": False,
            "browser_bridge_enabled": True,
            "browser_bridge_port": 9614,
            "proxy_enabled": False,
            "proxy_type": "http",  # http, https, socks5
            "proxy_host": "",
            "proxy_port": 8080,
            "proxy_user": "",
            "proxy_pass": "",
            "schedules": {
                "Main Download Queue": QueueSchedule("Main Download Queue").to_dict(),
                "Synchronization Queue": QueueSchedule("Synchronization Queue", max_concurrent=2).to_dict(),
            },
        }
        self.load()

    def load(self) -> None:
        if self.config_path.exists():
            try:
                with open(self.config_path, "r", encoding="utf-8") as fh:
                    loaded = json.load(fh)
                if isinstance(loaded, dict):
                    # One-time automatic turbo upgrade for existing configs stuck on old 8-conn default
                    if not loaded.get("speed_profile_v2") and loaded.get("default_connections") == 8:
                        loaded["default_connections"] = 16
                    loaded["speed_profile_v2"] = True
                    self._deep_merge(self.data, loaded)
            except Exception:
                pass
        # Ensure configured directories exist
        Path(self.data["temp_dir"]).mkdir(parents=True, exist_ok=True)
        Path(self.data["default_save_dir"]).mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _deep_merge(base: dict, override: dict) -> None:
        for key, value in override.items():
            if key in base and isinstance(base[key], dict) and isinstance(value, dict):
                AppConfig._deep_merge(base[key], value)
            else:
                base[key] = value

    def save(self) -> None:
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.config_path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.data, fh, indent=2)
        os.replace(tmp, self.config_path)

    def get(self, key: str, default=None):
        return self.data.get(key, default)

    def set(self, key: str, value) -> None:
        self.data[key] = value

    def detect_category(self, filename: str) -> str:
        ext = Path(filename).suffix.lower().lstrip(".")
        if not ext:
            return "General"
        cat_exts = self.data.get("category_extensions", DEFAULT_CATEGORY_EXTENSIONS)
        for cat, exts in cat_exts.items():
            if ext in [e.lower().lstrip(".") for e in exts]:
                return cat
        return "General"

    def get_save_dir_for_category(self, category: str) -> str:
        dirs = self.data.get("category_dirs", {})
        folder = dirs.get(category) or self.data.get("default_save_dir", str(get_default_downloads_dir()))
        Path(folder).mkdir(parents=True, exist_ok=True)
        return folder

    def get_proxies(self) -> Dict[str, str] | None:
        if not self.data.get("proxy_enabled") or not self.data.get("proxy_host"):
            return None
        ptype = self.data.get("proxy_type", "http")
        host = self.data.get("proxy_host", "").strip()
        port = int(self.data.get("proxy_port", 8080))
        user = self.data.get("proxy_user", "").strip()
        pwd = self.data.get("proxy_pass", "")
        auth = f"{user}:{pwd}@" if user else ""
        proxy_url = f"{ptype}://{auth}{host}:{port}"
        return {"http": proxy_url, "https": proxy_url}

    def get_schedule(self, queue_name: str) -> QueueSchedule:
        schedules = self.data.get("schedules", {})
        if queue_name in schedules:
            return QueueSchedule.from_dict(schedules[queue_name])
        return QueueSchedule(queue_name=queue_name)

    def save_schedule(self, schedule: QueueSchedule) -> None:
        schedules = self.data.setdefault("schedules", {})
        schedules[schedule.queue_name] = schedule.to_dict()
        self.save()
