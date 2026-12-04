"""Classic IDM Multi-Tab Configuration / Options Dialog."""

from __future__ import annotations

from pathlib import Path
from typing import Dict

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from core.config import AppConfig
from core.models import CATEGORIES
from core.utils import open_folder_os
from ui.icons import get_app_icon


class OptionsDialog(QDialog):
    """Exact Classic IDM Configuration dialog (General, File Types, Save To, Connection, Proxy, Browser)."""

    def __init__(self, config: AppConfig, bridge_running: bool = True, parent=None) -> None:
        super().__init__(parent)
        self.config = config
        self._bridge_running = bridge_running

        self.setWindowTitle("TurboIDM Configuration")
        self.setWindowIcon(get_app_icon())
        self.setMinimumSize(620, 480)

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(10)

        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        self._build_general_tab()
        self._build_file_types_tab()
        self._build_save_to_tab()
        self._build_connection_tab()
        self._build_proxy_tab()
        self._build_browser_tab()

        # Bottom OK / Cancel
        btn_row = QHBoxLayout()
        btn_row.addStretch()
        ok_btn = QPushButton("OK")
        ok_btn.setObjectName("BlueButton")
        ok_btn.setDefault(True)
        ok_btn.setMinimumWidth(90)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.setMinimumWidth(90)
        btn_row.addWidget(ok_btn)
        btn_row.addWidget(cancel_btn)
        root.addLayout(btn_row)

        ok_btn.clicked.connect(self._save_and_accept)
        cancel_btn.clicked.connect(self.reject)

    def _build_general_tab(self) -> None:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(14, 14, 14, 14)
        lay.setSpacing(10)

        beh_box = QGroupBox("General Behavior")
        b_lay = QVBoxLayout(beh_box)
        self.tray_chk = QCheckBox("Minimize to system tray when closing main window")
        self.tray_chk.setChecked(bool(self.config.get("minimize_to_tray", True)))
        self.show_prog_chk = QCheckBox("Show classic download progress dialog when starting download")
        self.show_prog_chk.setChecked(bool(self.config.get("show_progress_dialog", True)))
        self.auto_close_prog_chk = QCheckBox(
            "Automatically close download progress dialog when download completes"
        )
        self.auto_close_prog_chk.setChecked(
            bool(self.config.get("auto_close_progress_dialog", True))
        )
        self.show_comp_chk = QCheckBox("Show 'Download Complete' dialog when download finishes")
        self.show_comp_chk.setChecked(bool(self.config.get("show_complete_dialog", True)))
        self.show_info_vid_chk = QCheckBox(
            "Show 'Download File Info' dialog before starting browser video downloads (Classic IDM)"
        )
        self.show_info_vid_chk.setChecked(bool(self.config.get("show_video_file_info", True)))
        b_lay.addWidget(self.tray_chk)
        b_lay.addWidget(self.show_prog_chk)
        b_lay.addWidget(self.auto_close_prog_chk)
        b_lay.addWidget(self.show_comp_chk)
        b_lay.addWidget(self.show_info_vid_chk)
        lay.addWidget(beh_box)

        clip_box = QGroupBox("Clipboard URL Auto-Capture")
        c_lay = QVBoxLayout(clip_box)
        self.clip_chk = QCheckBox("Monitor clipboard for downloadable file links automatically")
        self.clip_chk.setChecked(bool(self.config.get("clipboard_monitor", True)))
        c_lay.addWidget(self.clip_chk)
        c_lay.addWidget(QLabel("Monitored file extensions (space-separated):"))
        self.clip_exts_edit = QLineEdit(" ".join(self.config.get("clipboard_extensions", [])))
        c_lay.addWidget(self.clip_exts_edit)
        lay.addWidget(clip_box)

        lay.addStretch()
        self.tabs.addTab(tab, "General")

    def _build_file_types_tab(self) -> None:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(14, 14, 14, 14)
        lay.setSpacing(8)
        lay.addWidget(QLabel("Automatically assign downloaded files to categories by extension:"))

        form = QFormLayout()
        self.cat_ext_edits: Dict[str, QLineEdit] = {}
        cat_exts = self.config.get("category_extensions", {})
        for cat in CATEGORIES:
            if cat == "General":
                continue
            edit = QLineEdit(" ".join(cat_exts.get(cat, [])))
            self.cat_ext_edits[cat] = edit
            form.addRow(f"{cat}:", edit)
        lay.addLayout(form)
        lay.addStretch()
        self.tabs.addTab(tab, "File Types")

    def _build_save_to_tab(self) -> None:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(14, 14, 14, 14)
        lay.setSpacing(8)

        form = QFormLayout()
        self.cat_dir_edits: Dict[str, QLineEdit] = {}
        cat_dirs = self.config.get("category_dirs", {})
        for cat in CATEGORIES:
            row = QHBoxLayout()
            edit = QLineEdit(cat_dirs.get(cat, self.config.get("default_save_dir", "")))
            btn = QPushButton("Browse...")
            btn.clicked.connect(lambda _=False, e=edit: self._pick_dir(e))
            row.addWidget(edit)
            row.addWidget(btn)
            self.cat_dir_edits[cat] = edit
            form.addRow(f"{cat}:", row)

        # Temp directory (like IDM's DwnlData!)
        t_row = QHBoxLayout()
        self.temp_dir_edit = QLineEdit(self.config.get("temp_dir", ""))
        t_btn = QPushButton("Browse...")
        t_btn.clicked.connect(lambda: self._pick_dir(self.temp_dir_edit))
        t_row.addWidget(self.temp_dir_edit)
        t_row.addWidget(t_btn)
        form.addRow("Temporary folder:", t_row)

        lay.addLayout(form)
        lay.addStretch()
        self.tabs.addTab(tab, "Save to")

    def _build_connection_tab(self) -> None:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(14, 14, 14, 14)
        lay.setSpacing(10)

        box = QGroupBox("Multi-Connection Acceleration")
        form = QFormLayout(box)

        self.def_conn_spin = QSpinBox()
        self.def_conn_spin.setRange(1, 32)
        self.def_conn_spin.setValue(int(self.config.get("default_connections", 16)))
        form.addRow("Default max. connection number:", self.def_conn_spin)

        self.max_sim_spin = QSpinBox()
        self.max_sim_spin.setRange(1, 16)
        self.max_sim_spin.setValue(int(self.config.get("max_concurrent_downloads", 4)))
        form.addRow("Max simultaneous downloads:", self.max_sim_spin)

        self.adaptive_conn_chk = QCheckBox(
            "Adaptive multi-file connection scaling (saturates 100% ISP speed with many files)"
        )
        self.adaptive_conn_chk.setChecked(
            bool(self.config.get("adaptive_multi_file_connections", True))
        )
        form.addRow("", self.adaptive_conn_chk)

        self.timeout_spin = QSpinBox()
        self.timeout_spin.setRange(5, 120)
        self.timeout_spin.setSuffix(" sec")
        self.timeout_spin.setValue(int(self.config.get("connect_timeout", 20)))
        form.addRow("Connection timeout:", self.timeout_spin)

        self.retries_spin = QSpinBox()
        self.retries_spin.setRange(0, 20)
        self.retries_spin.setValue(int(self.config.get("max_retries", 5)))
        form.addRow("Auto-retry attempts on error:", self.retries_spin)

        self.ssl_chk = QCheckBox("Verify SSL/TLS certificates (recommended)")
        self.ssl_chk.setChecked(bool(self.config.get("verify_ssl", True)))
        form.addRow("", self.ssl_chk)

        self.ua_edit = QLineEdit(self.config.get("user_agent", ""))
        form.addRow("User-Agent:", self.ua_edit)

        lay.addWidget(box)

        lim_box = QGroupBox("Global Speed Limiter")
        l_form = QFormLayout(lim_box)
        self.global_lim_chk = QCheckBox("Enable global speed limit")
        self.global_lim_chk.setChecked(bool(self.config.get("global_speed_limit_enabled", False)))
        self.global_lim_spin = QSpinBox()
        self.global_lim_spin.setRange(10, 1000000)
        self.global_lim_spin.setSuffix(" KB/sec")
        self.global_lim_spin.setValue(int(self.config.get("global_speed_limit_kbps", 1024)))
        l_form.addRow(self.global_lim_chk)
        l_form.addRow("Global maximum speed:", self.global_lim_spin)
        lay.addWidget(lim_box)

        lay.addStretch()
        self.tabs.addTab(tab, "Connection")

    def _build_proxy_tab(self) -> None:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(14, 14, 14, 14)

        box = QGroupBox("Proxy / SOCKS Settings")
        form = QFormLayout(box)

        self.proxy_chk = QCheckBox("Use proxy server")
        self.proxy_chk.setChecked(bool(self.config.get("proxy_enabled", False)))
        form.addRow(self.proxy_chk)

        self.proxy_type = QComboBox()
        self.proxy_type.addItems(["http", "https", "socks5"])
        self.proxy_type.setCurrentText(str(self.config.get("proxy_type", "http")))
        form.addRow("Protocol:", self.proxy_type)

        self.proxy_host = QLineEdit(str(self.config.get("proxy_host", "")))
        self.proxy_host.setPlaceholderText("127.0.0.1")
        form.addRow("Proxy host:", self.proxy_host)

        self.proxy_port = QSpinBox()
        self.proxy_port.setRange(1, 65535)
        self.proxy_port.setValue(int(self.config.get("proxy_port", 8080)))
        form.addRow("Port:", self.proxy_port)

        self.proxy_user = QLineEdit(str(self.config.get("proxy_user", "")))
        form.addRow("Username:", self.proxy_user)

        self.proxy_pass = QLineEdit(str(self.config.get("proxy_pass", "")))
        self.proxy_pass.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow("Password:", self.proxy_pass)

        lay.addWidget(box)
        lay.addStretch()
        self.tabs.addTab(tab, "Proxy / Socks")

    def _build_browser_tab(self) -> None:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(14, 14, 14, 14)
        lay.setSpacing(10)

        box = QGroupBox("Chrome / Edge / Brave Integration Bridge")
        b_form = QFormLayout(box)
        self.bridge_chk = QCheckBox("Enable Browser Integration Server (recommended)")
        self.bridge_chk.setChecked(bool(self.config.get("browser_bridge_enabled", True)))
        b_form.addRow(self.bridge_chk)

        self.bridge_port = QSpinBox()
        self.bridge_port.setRange(1024, 65535)
        self.bridge_port.setValue(int(self.config.get("browser_bridge_port", 9614)))
        b_form.addRow("Local Bridge Port:", self.bridge_port)

        st_txt = (
            "<b style='color:#1A8718'>Listening on 127.0.0.1:"
            f"{self.config.get('browser_bridge_port', 9614)}</b>"
            if self._bridge_running
            else "<b style='color:#C41E18'>Stopped</b>"
        )
        b_form.addRow("Bridge Status:", QLabel(st_txt))
        lay.addWidget(box)

        # ★ Chrome Download Hijack Info Panel (IDM er moto full takeover!)
        hijack_box = QGroupBox("🔒 Chrome Download Hijack — Intercept (IDM er moto)")
        h_lay = QVBoxLayout(hijack_box)
        h_lay.setSpacing(6)
        hijack_lbl = QLabel(
            "<b style='color:#154A16;'>TurboIDM ekhon Chrome er sob download auto hijack korbe!</b><br/>"
            "<span style='color:#334E6B;'>"
            "Chrome e kono file download click korle Chrome er default downloader cancel hoye TurboIDM e chole asbe. "
            "Extension er popup theke <b>'Chrome Download Hijack'</b> ON/OFF korte parben.<br/>"
            "• <b>TurboIDM Desktop App open thakte hobe</b>, nahole Chrome default e cholbe (IDM er moto).<br/>"
            "• Extension popup e <b>Min size (KB)</b> = 0 mane sob size intercept, barale choto file Chrome e thakbe.<br/>"
            "• Extension v6.42 theke sob file type by default hijack hoy — html/htm/crx chara."
            "</span>"
        )
        hijack_lbl.setWordWrap(True)
        hijack_lbl.setTextFormat(Qt.TextFormat.RichText)
        h_lay.addWidget(hijack_lbl)
        lay.addWidget(hijack_box)

        from core.extension_installer import launch_browser_extension_setup, sync_browser_extension_files

        ext_dir = sync_browser_extension_files()
        guide = QTextBrowser()
        guide.setHtml(
            f"""
            <p><b>How to install the TurboIDM Browser Extension (Chrome / Edge / Brave):</b></p>
            <ol>
                <li>Click <b>"Auto-Open Browser &amp; Add Extension"</b> below (or open <b>chrome://extensions</b> / <b>edge://extensions</b>).</li>
                <li>Turn ON <b>Developer mode</b> (top-right toggle).</li>
                <li>Click <b>Load unpacked</b> and select this permanent folder:<br>
                    <code>{ext_dir}</code></li>
                <li>Downloads clicked in Chrome/Edge will automatically open in TurboIDM, and video players on YouTube, Dailymotion, Facebook, and any website will show the draggable <b>"Download this video"</b> bar!</li>
            </ol>
            """
        )
        lay.addWidget(guide, 1)

        ext_btn_row = QHBoxLayout()
        auto_ext_btn = QPushButton("Auto-Open Browser && Add Extension")
        auto_ext_btn.clicked.connect(
            lambda: launch_browser_extension_setup(
                port=int(self.config.get("browser_bridge_port", 9614)), open_folder=False
            )
        )
        open_ext_btn = QPushButton("Open Extension Folder")
        open_ext_btn.clicked.connect(lambda: open_folder_os(str(ext_dir)))
        ext_btn_row.addWidget(auto_ext_btn)
        ext_btn_row.addWidget(open_ext_btn)
        ext_btn_row.addStretch()
        lay.addLayout(ext_btn_row)

        self.tabs.addTab(tab, "Browser Integration")

    def _pick_dir(self, line_edit: QLineEdit) -> None:
        d = QFileDialog.getExistingDirectory(self, "Select Folder", line_edit.text())
        if d:
            line_edit.setText(d)

    def _save_and_accept(self) -> None:
        self.config.set("minimize_to_tray", self.tray_chk.isChecked())
        self.config.set("show_progress_dialog", self.show_prog_chk.isChecked())
        self.config.set("auto_close_progress_dialog", self.auto_close_prog_chk.isChecked())
        self.config.set("show_complete_dialog", self.show_comp_chk.isChecked())
        self.config.set("show_video_file_info", self.show_info_vid_chk.isChecked())
        self.config.set("clipboard_monitor", self.clip_chk.isChecked())
        self.config.set(
            "clipboard_extensions",
            [e.strip().lower().lstrip(".") for e in self.clip_exts_edit.text().split() if e.strip()],
        )

        cat_exts = dict(self.config.get("category_extensions", {}))
        for cat, edit in self.cat_ext_edits.items():
            cat_exts[cat] = [e.strip().lower().lstrip(".") for e in edit.text().split() if e.strip()]
        self.config.set("category_extensions", cat_exts)

        cat_dirs = dict(self.config.get("category_dirs", {}))
        for cat, edit in self.cat_dir_edits.items():
            val = edit.text().strip()
            if val:
                cat_dirs[cat] = val
                Path(val).mkdir(parents=True, exist_ok=True)
        self.config.set("category_dirs", cat_dirs)
        self.config.set("default_save_dir", cat_dirs.get("General", self.config.get("default_save_dir")))

        temp_val = self.temp_dir_edit.text().strip()
        if temp_val:
            Path(temp_val).mkdir(parents=True, exist_ok=True)
            self.config.set("temp_dir", temp_val)

        self.config.set("default_connections", self.def_conn_spin.value())
        self.config.set("max_concurrent_downloads", self.max_sim_spin.value())
        self.config.set("adaptive_multi_file_connections", self.adaptive_conn_chk.isChecked())
        self.config.set("connect_timeout", self.timeout_spin.value())
        self.config.set("max_retries", self.retries_spin.value())
        self.config.set("verify_ssl", self.ssl_chk.isChecked())
        self.config.set("user_agent", self.ua_edit.text().strip())

        self.config.set("global_speed_limit_enabled", self.global_lim_chk.isChecked())
        self.config.set("global_speed_limit_kbps", self.global_lim_spin.value())

        self.config.set("proxy_enabled", self.proxy_chk.isChecked())
        self.config.set("proxy_type", self.proxy_type.currentText())
        self.config.set("proxy_host", self.proxy_host.text().strip())
        self.config.set("proxy_port", self.proxy_port.value())
        self.config.set("proxy_user", self.proxy_user.text().strip())
        self.config.set("proxy_pass", self.proxy_pass.text())

        self.config.set("browser_bridge_enabled", self.bridge_chk.isChecked())
        self.config.set("browser_bridge_port", self.bridge_port.value())

        self.config.save()
        self.accept()
