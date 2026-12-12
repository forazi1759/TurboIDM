#!/usr/bin/env python3
"""TurboIDM — Classic Internet Download Manager Desktop Application Entry Point."""

from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.request
import json

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

from core import APP_NAME, APP_VERSION
from core.config import AppConfig
from core.database import DownloadDatabase
from ui.icons import get_app_icon
from ui.main_window import MainWindow
from ui.styles import CLASSIC_IDM_STYLESHEET


def _evict_stale_tray_instance(port: int, force_replace: bool = False) -> None:
    """Ensure no older minimized tray instance holds the Browser Bridge port (`9614`)."""
    ping_url = f"http://127.0.0.1:{port}/api/ping"
    running_ver = ""
    try:
        with urllib.request.urlopen(ping_url, timeout=0.45) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            running_ver = str(data.get("version") or "")
    except Exception:
        return

    if not force_replace and running_ver == APP_VERSION:
        return

    if os.name == "nt":
        my_pid = os.getpid()
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        for img in ("TurboIDM.exe", "TurboIDM-Portable.exe"):
            try:
                subprocess.run(
                    ["taskkill", "/F", "/FI", f"PID ne {my_pid}", "/IM", img],
                    capture_output=True,
                    timeout=3,
                    creationflags=creationflags,
                )
            except Exception:
                pass
        time.sleep(0.35)


def main() -> int:
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(APP_VERSION)
    app.setStyle("Fusion")
    app.setStyleSheet(CLASSIC_IDM_STYLESHEET)
    app.setWindowIcon(get_app_icon())
    app.setQuitOnLastWindowClosed(False)

    config = AppConfig()
    first_run_flag = any(arg in ("--first-run", "--setup-extension") for arg in sys.argv[1:])
    _evict_stale_tray_instance(
        int(config.get("browser_bridge_port", 9614)),
        force_replace=first_run_flag,
    )
    db = DownloadDatabase(config.data_dir / "downloads.db")

    window = MainWindow(config, db, force_extension_setup=first_run_flag)
    window.show()

    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
