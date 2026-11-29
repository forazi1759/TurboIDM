"""First-Run & One-Click Browser Extension Setup Dialog for TurboIDM."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
)

from core.config import AppConfig
from core.extension_installer import (
    detect_installed_browsers,
    launch_browser_extension_setup,
    sync_browser_extension_files,
)
from core.utils import open_folder_os
from ui.icons import get_app_icon


class ExtensionSetupDialog(QDialog):
    """Guides users through 1-click Browser Extension installation right after installing TurboIDM."""

    def __init__(self, config: AppConfig, parent=None) -> None:
        super().__init__(parent)
        self.config = config
        self.ext_dir: Path = sync_browser_extension_files()
        self.browsers = detect_installed_browsers()

        self.setWindowTitle("TurboIDM — Browser Extension Integration")
        self.setWindowIcon(get_app_icon())
        self.setMinimumWidth(540)
        self.resize(560, 390)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(12)

        # Header banner
        hdr = QLabel(
            "<h3 style='margin:0; color:#124F9E;'>Add TurboIDM Browser Extension</h3>"
            "<p style='margin:4px 0 0 0; color:#3B4F66; font-size:9pt;'>"
            "Enable automatic browser download capture &amp; the floating "
            "<b>\"Download this video\"</b> bar on YouTube, Dailymotion, Facebook, and any video site!"
            "</p>"
        )
        hdr.setWordWrap(True)
        root.addWidget(hdr)

        # Extension folder box with instant copy & open buttons
        path_box = QGroupBox("Extension Folder (Permanent Location)")
        p_lay = QHBoxLayout(path_box)
        p_lay.setSpacing(6)
        self.path_edit = QLineEdit(str(self.ext_dir))
        self.path_edit.setReadOnly(True)
        self.copy_btn = QPushButton("Copy Path")
        self.copy_btn.setMinimumWidth(86)
        self.copy_btn.clicked.connect(self._copy_path)
        self.open_dir_btn = QPushButton("Open Folder")
        self.open_dir_btn.setMinimumWidth(92)
        self.open_dir_btn.clicked.connect(lambda: open_folder_os(str(self.ext_dir)))
        p_lay.addWidget(self.path_edit, 1)
        p_lay.addWidget(self.copy_btn)
        p_lay.addWidget(self.open_dir_btn)
        root.addWidget(path_box)

        # 1-Click browser launcher buttons
        br_box = QGroupBox("1-Click Browser Setup (Auto-Opens Browser && Extensions Tab)")
        br_lay = QVBoxLayout(br_box)
        br_lay.setSpacing(8)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        if self.browsers:
            for b in self.browsers:
                btn = QPushButton(f"Install in {b['name']}")
                btn.setMinimumHeight(30)
                btn.setStyleSheet(
                    "QPushButton { background: qlineargradient(x1:0,y1:0,x2:0,y2:1, "
                    "stop:0 #3890EE, stop:1 #1B64C0); color: white; font-weight: 600; "
                    "border: 1px solid #134B93; border-radius: 3px; padding: 4px 12px; }"
                    "QPushButton:hover { background: #2A7FE0; }"
                )
                btn.clicked.connect(lambda _=False, key=b["key"]: self._launch_browser(key))
                btn_row.addWidget(btn)
        else:
            btn = QPushButton("Open Browser Extension Setup Guide")
            btn.setMinimumHeight(30)
            btn.clicked.connect(lambda: self._launch_browser(None))
            btn_row.addWidget(btn)
        btn_row.addStretch()
        br_lay.addLayout(btn_row)

        steps_lbl = QLabel(
            "<ol style='margin:4px 0 0 0; padding-left:18px; color:#23374D; font-size:9pt;'>"
            "<li>Click your browser button above — it copies the folder path &amp; opens <b>Extensions</b> automatically.</li>"
            "<li>Turn <b>ON</b> <b>Developer mode</b> (top-right switch in Chrome/Brave, left panel in Edge).</li>"
            "<li>Click <b>Load unpacked</b> → paste path (<b>Ctrl+V</b>) → click <b>Select Folder</b>.</li>"
            "</ol>"
        )
        steps_lbl.setWordWrap(True)
        br_lay.addWidget(steps_lbl)
        root.addWidget(br_box)

        self.status_lbl = QLabel("")
        self.status_lbl.setStyleSheet("color: #1A7F18; font-weight: 600;")
        root.addWidget(self.status_lbl)

        # Bottom row
        bottom = QHBoxLayout()
        self.dont_show_chk = QCheckBox("Don't show this automatically on startup")
        self.dont_show_chk.setChecked(True)
        bottom.addWidget(self.dont_show_chk)
        bottom.addStretch()

        close_btn = QPushButton("Done / Close")
        close_btn.setMinimumWidth(98)
        close_btn.clicked.connect(self._on_close)
        bottom.addWidget(close_btn)
        root.addLayout(bottom)

    def _copy_path(self) -> None:
        cb = QApplication.clipboard()
        if cb:
            cb.setText(str(self.ext_dir))
        self.copy_btn.setText("Copied!")
        self.status_lbl.setText("Extension folder path copied to clipboard — press Ctrl+V in Load unpacked!")

    def _launch_browser(self, browser_key: Optional[str]) -> None:
        self._copy_path()
        port = int(self.config.get("browser_bridge_port", 9614))
        ok, _dir, name = launch_browser_extension_setup(
            browser_key=browser_key, port=port, open_folder=False
        )
        if ok:
            self.status_lbl.setText(
                f"Opened {name} with Extension Setup Guide & Extensions tab (path copied to clipboard)!"
            )
        else:
            self.status_lbl.setText("Could not auto-launch browser. Click 'Open Folder' and load unpacked manually.")

    def _on_close(self) -> None:
        if self.dont_show_chk.isChecked():
            self.config.set("extension_setup_done", True)
        self.accept()
