#!/usr/bin/env python3
"""TurboIDM — Classic Internet Download Manager Desktop Application Entry Point."""

from __future__ import annotations

import sys

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

from core import APP_NAME, APP_VERSION
from core.config import AppConfig
from core.database import DownloadDatabase
from ui.icons import get_app_icon
from ui.main_window import MainWindow
from ui.styles import CLASSIC_IDM_STYLESHEET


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
    db = DownloadDatabase(config.data_dir / "downloads.db")

    first_run_flag = any(arg in ("--first-run", "--setup-extension") for arg in sys.argv[1:])
    window = MainWindow(config, db, force_extension_setup=first_run_flag)
    window.show()

    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
