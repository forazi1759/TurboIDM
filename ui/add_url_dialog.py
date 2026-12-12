"""Classic IDM two-step Add Download dialogs:
1. EnterUrlDialog ("Enter new address to download")
2. DownloadInfoDialog (Hubahu Classic IDM "Download File Info" dialog with Category+,
   Save As combo, "Remember this path for <Category> category", 321 Video Clapperboard icon,
   exact instant file size, and Download Later / Start Download / Cancel buttons)
"""

from __future__ import annotations

import os
from typing import Dict, Optional

from PyQt6.QtCore import Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core.config import AppConfig
from core.models import CATEGORIES, DownloadItem
from core.terabox_extractor import is_hls_like_url, probe_hls_playlist_and_size
from core.utils import ProbeResult, format_bytes, is_valid_url, probe_url
from ui.icons import get_app_icon, get_info_dialog_icon
from ui.window_utils import bring_window_to_front, center_on_active_screen


class _ProbeThread(QThread):
    finished_probe = pyqtSignal(object)

    def __init__(
        self,
        url: str,
        headers: Dict[str, str],
        auth: Optional[tuple[str, str]],
        config: AppConfig,
    ) -> None:
        super().__init__()
        self.url = url
        self.headers = headers
        self.auth = auth
        self.config = config

    def run(self) -> None:
        res = probe_url(
            url=self.url,
            headers=self.headers,
            auth=self.auth,
            proxies=self.config.get_proxies(),
            timeout=int(self.config.get("connect_timeout", 15)),
            verify_ssl=bool(self.config.get("verify_ssl", True)),
            user_agent=self.config.get("user_agent", ""),
        )
        self.finished_probe.emit(res)


class _HlsSizeProbeThread(QThread):
    finished_hls_probe = pyqtSignal(int, bool)

    def __init__(self, url: str, headers: Dict[str, str], config: AppConfig) -> None:
        super().__init__()
        self.url = url
        self.headers = dict(headers or {})
        self.config = config

    def run(self) -> None:
        clean_h = {k: v for k, v in self.headers.items() if v and k != "X-TurboIDM-Source-Page"}
        sz, is_exact, _, _ = probe_hls_playlist_and_size(
            self.url,
            headers=clean_h,
            proxies=self.config.get_proxies(),
            timeout=8,
            sample_segments=True,
        )
        self.finished_hls_probe.emit(int(sz), bool(is_exact))


class EnterUrlDialog(QDialog):
    """Step 1: Classic IDM 'Enter new address to download' popup."""

    def __init__(self, initial_url: str = "", parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Enter new address to download")
        self.setWindowIcon(get_app_icon())
        self.setMinimumWidth(520)
        self.setModal(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        addr_row = QHBoxLayout()
        addr_lbl = QLabel("Address:")
        addr_lbl.setMinimumWidth(62)
        self.url_edit = QLineEdit(initial_url)
        self.url_edit.setPlaceholderText("https://example.com/file.zip")
        self.url_edit.selectAll()
        addr_row.addWidget(addr_lbl)
        addr_row.addWidget(self.url_edit)
        layout.addLayout(addr_row)

        self.auth_check = QCheckBox("Use authorization")
        layout.addWidget(self.auth_check)

        self.auth_box = QGroupBox("Server Authentication")
        auth_form = QFormLayout(self.auth_box)
        self.user_edit = QLineEdit()
        self.pass_edit = QLineEdit()
        self.pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
        auth_form.addRow("Login:", self.user_edit)
        auth_form.addRow("Password:", self.pass_edit)
        self.auth_box.setVisible(False)
        self.auth_check.toggled.connect(self.auth_box.setVisible)
        layout.addWidget(self.auth_box)

        self.adv_check = QCheckBox("Custom HTTP headers (Referer / Cookie)")
        layout.addWidget(self.adv_check)

        self.adv_box = QGroupBox("Optional Headers")
        adv_form = QFormLayout(self.adv_box)
        self.referer_edit = QLineEdit()
        self.referer_edit.setPlaceholderText("https://referring-site.com/")
        self.cookie_edit = QLineEdit()
        self.cookie_edit.setPlaceholderText("session=abc123; ...")
        adv_form.addRow("Referer:", self.referer_edit)
        adv_form.addRow("Cookie:", self.cookie_edit)
        self.adv_box.setVisible(False)
        self.adv_check.toggled.connect(self.adv_box.setVisible)
        layout.addWidget(self.adv_box)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self.ok_btn = QPushButton("OK")
        self.ok_btn.setObjectName("BlueButton")
        self.ok_btn.setDefault(True)
        self.ok_btn.setMinimumWidth(88)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setMinimumWidth(88)
        btn_row.addWidget(self.ok_btn)
        btn_row.addWidget(self.cancel_btn)
        layout.addLayout(btn_row)

        self.ok_btn.clicked.connect(self._on_ok)
        self.cancel_btn.clicked.connect(self.reject)

    def _on_ok(self) -> None:
        url = self.url_edit.text().strip()
        if not is_valid_url(url):
            QMessageBox.warning(
                self,
                "Invalid Address",
                "Please enter a valid HTTP or HTTPS download URL.",
            )
            self.url_edit.setFocus()
            return
        self.accept()

    def get_result(self) -> dict:
        headers: Dict[str, str] = {}
        if self.adv_check.isChecked():
            if self.referer_edit.text().strip():
                headers["Referer"] = self.referer_edit.text().strip()
            if self.cookie_edit.text().strip():
                headers["Cookie"] = self.cookie_edit.text().strip()
        return {
            "url": self.url_edit.text().strip(),
            "auth_user": self.user_edit.text().strip() if self.auth_check.isChecked() else "",
            "auth_pass": self.pass_edit.text() if self.auth_check.isChecked() else "",
            "headers": headers,
        }


class DownloadInfoDialog(QDialog):
    """Step 2: Hubahu Classic IDM 'Download File Info' popup dialog."""

    ACTION_CANCEL = 0
    ACTION_START_NOW = 1
    ACTION_DOWNLOAD_LATER = 2

    def __init__(
        self,
        url: str,
        config: AppConfig,
        headers: Optional[Dict[str, str]] = None,
        auth_user: str = "",
        auth_pass: str = "",
        suggested_filename: str = "",
        suggested_size: int = 0,
        is_video_stream: bool = False,
        yt_format_id: str = "",
        yt_extract_audio: bool = False,
        video_quality_label: str = "",
        direct_video_url: str = "",
        direct_audio_url: str = "",
        video_exact_size: int = 0,
        audio_exact_size: int = 0,
        pop_above_browser: bool = False,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.url = url
        self.headers = dict(headers or {})
        self.auth_user = auth_user
        self.auth_pass = auth_pass
        self.chosen_action = self.ACTION_CANCEL
        self._probed_size = suggested_size
        self._suggested_filename = suggested_filename.strip()
        self._resume_capable = is_video_stream
        self._user_edited_path = False
        self._is_video_stream = is_video_stream
        self._yt_format_id = yt_format_id
        self._yt_extract_audio = yt_extract_audio
        self._video_quality_label = video_quality_label
        self._direct_video_url = direct_video_url
        self._direct_audio_url = direct_audio_url
        self._video_exact_size = video_exact_size
        self._audio_exact_size = audio_exact_size
        self._pop_above_browser = pop_above_browser
        self._did_initial_show = False

        self.setWindowTitle("Download File Info")
        self.setWindowIcon(get_app_icon())
        self.setWindowFlags(
            self.windowFlags()
            | Qt.WindowType.WindowMinimizeButtonHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        self.setMinimumWidth(620)
        self.resize(655, 255)
        self.setModal(True)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 16, 12)
        root.setSpacing(10)

        # === Main Grid: Left Fields + Right Iconic 321 Clapperboard & File Size ===
        main_grid = QGridLayout()
        main_grid.setHorizontalSpacing(10)
        main_grid.setVerticalSpacing(8)

        def _lbl(text: str) -> QLabel:
            l = QLabel(text)
            l.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            l.setMinimumWidth(72)
            l.setStyleSheet("color: #243342; font-size: 9pt;")
            return l

        # Row 0: URL
        main_grid.addWidget(_lbl("URL"), 0, 0)
        display_url = direct_video_url or url
        self.url_edit = QLineEdit(display_url)
        self.url_edit.setReadOnly(True)
        self.url_edit.setCursorPosition(0)
        self.url_edit.setToolTip(display_url)
        main_grid.addWidget(self.url_edit, 0, 1)

        # Row 1: Category + [ + ] button
        main_grid.addWidget(_lbl("Category"), 1, 0)
        cat_row = QHBoxLayout()
        cat_row.setContentsMargins(0, 0, 0, 0)
        cat_row.setSpacing(6)
        self.cat_combo = QComboBox()
        # Include standard categories plus any custom categories stored in config
        all_cats = list(CATEGORIES)
        for k in (self.config.get("category_dirs", {}) or {}).keys():
            if k not in all_cats:
                all_cats.append(k)
        self.cat_combo.addItems(all_cats)
        self.cat_combo.setMinimumWidth(205)
        self.add_cat_btn = QPushButton("+")
        self.add_cat_btn.setFixedSize(28, 26)
        self.add_cat_btn.setStyleSheet(
            "QPushButton { padding: 0px; min-width: 28px; max-width: 28px; font-size: 11pt; font-weight: 700; }"
        )
        self.add_cat_btn.setToolTip("Add a new custom download category")
        cat_row.addWidget(self.cat_combo)
        cat_row.addWidget(self.add_cat_btn)
        cat_row.addStretch(1)
        main_grid.addLayout(cat_row, 1, 1)

        # Row 2: Save As (editable combobox) + [ ... ] button
        main_grid.addWidget(_lbl("Save As"), 2, 0)
        save_row = QHBoxLayout()
        save_row.setContentsMargins(0, 0, 0, 0)
        save_row.setSpacing(6)
        self.save_path_combo = QComboBox()
        self.save_path_combo.setEditable(True)
        self.save_path_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.save_path_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.save_path_combo.setMinimumContentsLength(24)
        self.save_path_edit = self.save_path_combo.lineEdit()
        self.browse_btn = QPushButton("...")
        self.browse_btn.setObjectName("BrowseButton")
        self.browse_btn.setFixedSize(38, 26)
        self.browse_btn.setStyleSheet(
            "QPushButton { padding: 0px; min-width: 38px; max-width: 38px; font-weight: 700; }"
        )
        self.browse_btn.setToolTip("Choose save location and filename")
        save_row.addWidget(self.save_path_combo, 1)
        save_row.addWidget(self.browse_btn)
        main_grid.addLayout(save_row, 2, 1)

        # Row 3: Exact Classic IDM checkable groupbox: "[✓] Remember this path for 'Video' category"
        self.remember_group = QGroupBox('Remember this path for "Video" category')
        self.remember_group.setCheckable(True)
        self.remember_group.setChecked(True)
        self.remember_group.setStyleSheet(
            """
            QGroupBox {
                border: 1px solid #B7C4D4;
                border-radius: 3px;
                margin-top: 9px;
                padding: 8px 8px 7px 8px;
                color: #243342;
                font-weight: 500;
            }
            QGroupBox::title {
                subcontrol-origin: margin;
                subcontrol-position: top left;
                left: 8px;
                padding: 0 4px;
            }
            """
        )
        rem_lay = QVBoxLayout(self.remember_group)
        rem_lay.setContentsMargins(4, 4, 4, 2)
        self.remember_dir_edit = QLineEdit()
        self.remember_dir_edit.setReadOnly(False)
        rem_lay.addWidget(self.remember_dir_edit)
        main_grid.addWidget(self.remember_group, 3, 1)

        # Row 4: Description
        main_grid.addWidget(_lbl("Description"), 4, 0)
        self.desc_edit = QLineEdit()
        self.desc_edit.setPlaceholderText("")
        main_grid.addWidget(self.desc_edit, 4, 1)

        # Right Column (spanning Rows 0..3): Iconic 321 Clapperboard Icon + Exact Size
        right_box = QWidget()
        right_box.setFixedWidth(104)
        right_lay = QVBoxLayout(right_box)
        right_lay.setContentsMargins(6, 12, 0, 4)
        right_lay.setSpacing(10)
        right_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.file_icon_lbl = QLabel()
        self.file_icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        right_lay.addWidget(self.file_icon_lbl)

        self.size_lbl = QLabel(
            format_bytes(suggested_size) if suggested_size > 0 else "Probing..."
        )
        self.size_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sz_font = QFont("Segoe UI", 10, QFont.Weight.DemiBold)
        self.size_lbl.setFont(sz_font)
        self.size_lbl.setStyleSheet("color: #1F2E3E;")
        right_lay.addWidget(self.size_lbl)

        main_grid.addWidget(right_box, 0, 2, 4, 1, Qt.AlignmentFlag.AlignCenter)
        main_grid.setColumnStretch(1, 1)
        root.addLayout(main_grid)

        # === Bottom Action Row (Exact IDM 3-button layout!) ===
        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(82, 4, 108, 0)
        btn_row.setSpacing(14)

        self.later_btn = QPushButton("Download Later")
        self.later_btn.setMinimumHeight(28)
        self.later_btn.setMinimumWidth(132)

        self.start_btn = QPushButton("Start Download")
        self.start_btn.setObjectName("PrimaryButton")
        self.start_btn.setDefault(True)
        self.start_btn.setAutoDefault(True)
        self.start_btn.setMinimumHeight(28)
        self.start_btn.setMinimumWidth(136)

        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setMinimumHeight(28)
        self.cancel_btn.setMinimumWidth(116)

        btn_row.addWidget(self.later_btn, 1)
        btn_row.addWidget(self.start_btn, 1)
        btn_row.addWidget(self.cancel_btn, 1)
        root.addLayout(btn_row)

        # Initialize filename, category, recent paths & icon
        init_name = suggested_filename or os.path.basename(url.split("?")[0]) or "download.bin"
        self._apply_filename_and_category(init_name)
        if self._video_quality_label:
            self.desc_edit.setPlaceholderText(self._video_quality_label)

        # Connect signals
        self.cat_combo.currentTextChanged.connect(self._on_category_changed)
        self.add_cat_btn.clicked.connect(self._on_add_category)
        self.browse_btn.clicked.connect(self._on_browse)
        self.save_path_edit.textEdited.connect(self._on_save_path_edited)
        self.remember_dir_edit.textEdited.connect(self._on_remember_dir_edited)
        self.later_btn.clicked.connect(self._on_download_later)
        self.start_btn.clicked.connect(self._on_start_now)
        self.cancel_btn.clicked.connect(self.reject)

        # Background HTTP probe for non-video generic URLs (plus HLS size probe when stream size unknown!)
        self._probe_thread: Optional[_ProbeThread] = None
        self._hls_probe_thread: Optional[_HlsSizeProbeThread] = None
        if self._is_video_stream:
            stream_cand = self._direct_video_url or url
            if suggested_size > 0:
                self.size_lbl.setText(format_bytes(suggested_size))
            elif is_hls_like_url(stream_cand):
                self.size_lbl.setText("Probing...")
                self._hls_probe_thread = _HlsSizeProbeThread(stream_cand, self.headers, config)
                self._hls_probe_thread.finished_hls_probe.connect(self._on_hls_probe_finished)
                self._hls_probe_thread.start()
            else:
                self.size_lbl.setText("Unknown")
        else:
            auth = (auth_user, auth_pass) if auth_user else None
            self._probe_thread = _ProbeThread(url, self.headers, auth, config)
            self._probe_thread.finished_probe.connect(self._on_probe_finished)
            self._probe_thread.start()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._did_initial_show:
            self._did_initial_show = True
            center_on_active_screen(self, y_bias=0.42)
            if self._pop_above_browser:
                QTimer.singleShot(25, lambda: bring_window_to_front(self))
            self.start_btn.setFocus()

    def _populate_recent_paths(self, current_full_path: str) -> None:
        """Populate Save As dropdown with current path + category folders for quick switching."""
        filename = os.path.basename(current_full_path) or "download.bin"
        self.save_path_combo.blockSignals(True)
        self.save_path_combo.clear()
        seen = set()
        candidates = [current_full_path]
        for cat in CATEGORIES:
            d = self.config.get_save_dir_for_category(cat)
            candidates.append(os.path.join(d, filename))
        for path in candidates:
            if path and path not in seen:
                seen.add(path)
                self.save_path_combo.addItem(path)
        self.save_path_combo.setCurrentText(current_full_path)
        self.save_path_edit.setCursorPosition(0)
        self.save_path_combo.blockSignals(False)

    def _update_remember_box(self, category: str, folder: str) -> None:
        self.remember_group.setTitle(f'Remember this path for "{category}" category')
        norm_dir = folder.rstrip("\\/") + os.sep if folder else ""
        self.remember_dir_edit.blockSignals(True)
        self.remember_dir_edit.setText(norm_dir)
        self.remember_dir_edit.setCursorPosition(0)
        self.remember_dir_edit.blockSignals(False)

    def _apply_filename_and_category(self, filename: str) -> None:
        cat = "Music" if self._yt_extract_audio else self.config.detect_category(filename)
        if self._is_video_stream and not self._yt_extract_audio:
            cat = "Video"
        idx = self.cat_combo.findText(cat)
        if idx >= 0:
            self.cat_combo.blockSignals(True)
            self.cat_combo.setCurrentIndex(idx)
            self.cat_combo.blockSignals(False)
        save_dir = self.config.get_save_dir_for_category(cat)
        if not self._user_edited_path:
            full_path = os.path.join(save_dir, filename)
            self._populate_recent_paths(full_path)
            self._update_remember_box(cat, save_dir)
        self._update_icon(cat)

    def _update_icon(self, category: str) -> None:
        pm = get_info_dialog_icon(category, 64).pixmap(58, 58)
        self.file_icon_lbl.setPixmap(pm)

    def _on_category_changed(self, cat: str) -> None:
        self._update_icon(cat)
        current_path = self.save_path_edit.text().strip()
        filename = os.path.basename(current_path) if current_path else "download.bin"
        new_dir = self.config.get_save_dir_for_category(cat)
        self._populate_recent_paths(os.path.join(new_dir, filename))
        self._update_remember_box(cat, new_dir)

    def _on_add_category(self) -> None:
        name, ok = QInputDialog.getText(
            self, "New Category", "Enter new category name (e.g. Tutorials, Movies):"
        )
        name = name.strip()
        if not ok or not name:
            return
        folder = QFileDialog.getExistingDirectory(
            self,
            f'Select default folder for "{name}" category',
            self.config.get("default_save_dir", ""),
        )
        if not folder:
            return
        cat_dirs = dict(self.config.get("category_dirs", {}) or {})
        cat_dirs[name] = folder
        self.config.set("category_dirs", cat_dirs)
        self.config.save()
        if self.cat_combo.findText(name) < 0:
            self.cat_combo.addItem(name)
        self.cat_combo.setCurrentText(name)

    def _on_save_path_edited(self, text: str) -> None:
        self._user_edited_path = True
        folder = os.path.dirname(text.strip())
        if folder:
            self._update_remember_box(self.cat_combo.currentText(), folder)

    def _on_remember_dir_edited(self, text: str) -> None:
        folder = text.strip().rstrip("\\/")
        if not folder:
            return
        filename = os.path.basename(self.save_path_edit.text().strip()) or "download.bin"
        self.save_path_edit.blockSignals(True)
        self.save_path_edit.setText(os.path.join(folder, filename))
        self.save_path_edit.blockSignals(False)

    def _on_browse(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Save Download As", self.save_path_edit.text()
        )
        if path:
            self._user_edited_path = True
            self._populate_recent_paths(path)
            self._update_remember_box(self.cat_combo.currentText(), os.path.dirname(path))

    def _on_hls_probe_finished(self, sz: int, is_exact: bool) -> None:
        if sz > 0:
            self._probed_size = sz
            prefix = "" if is_exact else "~"
            self.size_lbl.setText(f"{prefix}{format_bytes(sz)}")
        else:
            self.size_lbl.setText("Stream")

    def _on_probe_finished(self, res: ProbeResult) -> None:
        if res.error:
            if self._probed_size <= 0:
                self.size_lbl.setText("Unknown")
            return

        self.url = res.final_url or self.url
        if res.total_size > 0:
            self._probed_size = res.total_size
        self._resume_capable = res.resume_capable

        # Preserve Chrome's exact filename if probe only got an extensionless endpoint ("streaming") or .bin/.m3u8
        has_good_suggested = bool(
            self._suggested_filename
            and "." in self._suggested_filename
            and not self._suggested_filename.lower().endswith(".bin")
        )
        probe_is_generic = (
            not res.filename
            or "." not in res.filename
            or res.filename.lower().endswith((".bin", ".m3u8", ".mpd", ".php", ".ashx"))
        )
        if res.filename and not self._user_edited_path and not (has_good_suggested and probe_is_generic):
            self._apply_filename_and_category(res.filename)

        self.size_lbl.setText(
            format_bytes(self._probed_size) if self._probed_size > 0 else "Unknown"
        )

    def _persist_remembered_path(self) -> None:
        if not self.remember_group.isChecked():
            return
        cat = self.cat_combo.currentText()
        folder = self.remember_dir_edit.text().strip().rstrip("\\/")
        if cat and folder:
            cat_dirs = dict(self.config.get("category_dirs", {}) or {})
            if cat_dirs.get(cat) != folder:
                cat_dirs[cat] = folder
                self.config.set("category_dirs", cat_dirs)
                self.config.save()

    def _on_start_now(self) -> None:
        self._persist_remembered_path()
        self.chosen_action = self.ACTION_START_NOW
        self.accept()

    def _on_download_later(self) -> None:
        self._persist_remembered_path()
        self.chosen_action = self.ACTION_DOWNLOAD_LATER
        self.accept()

    def build_download_item(self) -> DownloadItem:
        full_path = self.save_path_edit.text().strip()
        save_dir = os.path.dirname(full_path) or self.config.get_save_dir_for_category(
            self.cat_combo.currentText()
        )
        filename = os.path.basename(full_path) or "download.bin"
        queue_name = "Main Download Queue" if self.chosen_action == self.ACTION_DOWNLOAD_LATER else ""

        return DownloadItem(
            url=self.url,
            filename=filename,
            save_dir=save_dir,
            category=self.cat_combo.currentText(),
            total_size=self._probed_size,
            resume_capable=self._resume_capable,
            num_connections=int(self.config.get("default_connections", 16)),
            queue_name=queue_name,
            description=self.desc_edit.text().strip() or self._video_quality_label,
            headers=self.headers,
            auth_user=self.auth_user,
            auth_pass=self.auth_pass,
            is_video_stream=self._is_video_stream,
            yt_format_id=self._yt_format_id,
            yt_extract_audio=self._yt_extract_audio,
            direct_video_url=self._direct_video_url,
            direct_audio_url=self._direct_audio_url,
            video_exact_size=self._video_exact_size,
            audio_exact_size=self._audio_exact_size,
            show_complete_dialog=bool(self.config.get("show_complete_dialog", True)),
            close_dialog_on_done=bool(self.config.get("auto_close_progress_dialog", True)),
        )

    def closeEvent(self, event) -> None:
        if self._probe_thread and self._probe_thread.isRunning():
            self._probe_thread.quit()
            self._probe_thread.wait(300)
        super().closeEvent(event)
