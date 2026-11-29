"""Classic IDM Video / Media Grabber dialog powered by yt-dlp."""

from __future__ import annotations

import os
from typing import Optional

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from core.config import AppConfig
from core.models import DownloadItem
from core.utils import format_bytes, format_eta, is_valid_url, sanitize_filename
from core.video_grabber import VideoFormatOption, VideoInfo, fetch_video_info
from ui.icons import get_app_icon


class _FetchVideoThread(QThread):
    result_ready = pyqtSignal(object)

    def __init__(self, url: str, config: AppConfig) -> None:
        super().__init__()
        self.url = url
        self.config = config

    def run(self) -> None:
        info = fetch_video_info(self.url, self.config)
        self.result_ready.emit(info)


class VideoGrabberDialog(QDialog):
    """IDM 'Download this video' / Media Grabber dialog with quality selection."""

    def __init__(
        self, config: AppConfig, initial_url: str = "", parent=None
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.video_info: Optional[VideoInfo] = None
        self.chosen_item: Optional[DownloadItem] = None
        self.start_immediately: bool = True
        self._fetch_thread: Optional[_FetchVideoThread] = None

        self.setWindowTitle("Video / Media Grabber - TurboIDM")
        self.setWindowIcon(get_app_icon())
        self.setMinimumSize(640, 480)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 12)
        root.setSpacing(10)

        # Banner
        banner = QFrame()
        banner.setObjectName("DialogBanner")
        b_lay = QVBoxLayout(banner)
        b_lay.setContentsMargins(14, 9, 14, 9)
        t = QLabel("Video & Media Grabber")
        t.setObjectName("DialogBannerTitle")
        s = QLabel("Download videos & audio from YouTube, Vimeo, Facebook, TikTok, HLS streams & 1000+ sites")
        s.setObjectName("DialogBannerSubtitle")
        b_lay.addWidget(t)
        b_lay.addWidget(s)
        root.addWidget(banner)

        body = QVBoxLayout()
        body.setContentsMargins(14, 0, 14, 0)
        body.setSpacing(9)

        # URL + Fetch button
        url_row = QHBoxLayout()
        url_row.addWidget(QLabel("Video URL:"))
        self.url_edit = QLineEdit(initial_url)
        self.url_edit.setPlaceholderText("https://www.youtube.com/watch?v=...")
        self.fetch_btn = QPushButton("Fetch Qualities")
        self.fetch_btn.setObjectName("BlueButton")
        self.fetch_btn.setMinimumWidth(120)
        url_row.addWidget(self.url_edit, 1)
        url_row.addWidget(self.fetch_btn)
        body.addLayout(url_row)

        # Video metadata box
        self.meta_lbl = QLabel("Paste a video page URL and click 'Fetch Qualities'.")
        self.meta_lbl.setStyleSheet(
            "background: #FFFFFF; border: 1px solid #C0CEE0; border-radius: 3px; "
            "padding: 8px; color: #24384E;"
        )
        self.meta_lbl.setWordWrap(True)
        body.addWidget(self.meta_lbl)

        # Formats table
        self.fmt_table = QTableWidget(0, 4)
        self.fmt_table.setHorizontalHeaderLabels(["Quality / Format", "Resolution", "Codec", "Est. Size"])
        self.fmt_table.verticalHeader().setVisible(False)
        self.fmt_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.fmt_table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.fmt_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.fmt_table.setAlternatingRowColors(True)
        hdr = self.fmt_table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        hdr.resizeSection(1, 85)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        hdr.resizeSection(2, 100)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        hdr.resizeSection(3, 95)
        body.addWidget(self.fmt_table, 1)

        # Save folder row
        save_row = QHBoxLayout()
        save_row.addWidget(QLabel("Save to:"))
        self.save_dir_edit = QLineEdit(config.get_save_dir_for_category("Video"))
        browse_btn = QPushButton("...")
        browse_btn.setObjectName("BrowseButton")
        browse_btn.setFixedWidth(36)
        browse_btn.clicked.connect(self._browse)
        save_row.addWidget(self.save_dir_edit, 1)
        save_row.addWidget(browse_btn)
        body.addLayout(save_row)

        # Action buttons
        btn_row = QHBoxLayout()
        self.later_btn = QPushButton("Download Later")
        self.later_btn.setEnabled(False)
        self.start_btn = QPushButton("Start Download")
        self.start_btn.setObjectName("PrimaryButton")
        self.start_btn.setMinimumWidth(130)
        self.start_btn.setEnabled(False)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.setMinimumWidth(85)
        btn_row.addWidget(self.later_btn)
        btn_row.addStretch()
        btn_row.addWidget(self.start_btn)
        btn_row.addWidget(cancel_btn)
        body.addLayout(btn_row)

        root.addLayout(body, 1)

        self.fetch_btn.clicked.connect(self._start_fetch)
        self.start_btn.clicked.connect(lambda: self._accept_with(True))
        self.later_btn.clicked.connect(lambda: self._accept_with(False))
        cancel_btn.clicked.connect(self.reject)

        if initial_url and is_valid_url(initial_url):
            self._start_fetch()

    def _browse(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Choose Save Folder", self.save_dir_edit.text())
        if d:
            self.save_dir_edit.setText(d)

    def _start_fetch(self) -> None:
        url = self.url_edit.text().strip()
        if not is_valid_url(url):
            QMessageBox.warning(self, "Invalid URL", "Please enter a valid video URL.")
            return
        self.fetch_btn.setEnabled(False)
        self.start_btn.setEnabled(False)
        self.later_btn.setEnabled(False)
        self.fmt_table.setRowCount(0)
        self.meta_lbl.setText("Analyzing video page & extracting available formats... Please wait.")
        self._fetch_thread = _FetchVideoThread(url, self.config)
        self._fetch_thread.result_ready.connect(self._on_fetch_done)
        self._fetch_thread.start()

    def _on_fetch_done(self, info: VideoInfo) -> None:
        self.fetch_btn.setEnabled(True)
        if info.error:
            self.meta_lbl.setText(f"<span style='color:#C0201A'><b>Error:</b> {info.error}</span>")
            return

        self.video_info = info
        dur_str = format_eta(info.duration) if info.duration > 0 else "Unknown"
        self.meta_lbl.setText(
            f"<b>{info.title}</b><br>"
            f"<span style='color:#4A6078'>Channel: {info.uploader or 'N/A'}  •  Duration: {dur_str}  •  "
            f"{len(info.formats)} quality options found</span>"
        )

        self.fmt_table.setRowCount(len(info.formats))
        for i, opt in enumerate(info.formats):
            self.fmt_table.setItem(i, 0, QTableWidgetItem(opt.label))
            c1 = QTableWidgetItem(opt.resolution)
            c1.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.fmt_table.setItem(i, 1, c1)
            codec_txt = f"{opt.vcodec}/{opt.acodec}" if not opt.is_audio_only else opt.acodec
            self.fmt_table.setItem(i, 2, QTableWidgetItem(codec_txt))
            c3 = QTableWidgetItem(format_bytes(opt.filesize) if opt.filesize > 0 else "Auto")
            c3.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.fmt_table.setItem(i, 3, c3)

        if info.formats:
            self.fmt_table.selectRow(0)
            self.start_btn.setEnabled(True)
            self.later_btn.setEnabled(True)

    def _accept_with(self, start_now: bool) -> None:
        if not self.video_info or not self.video_info.formats:
            return
        row = self.fmt_table.currentRow()
        if row < 0:
            row = 0
        opt: VideoFormatOption = self.video_info.formats[row]
        save_dir = self.save_dir_edit.text().strip() or self.config.get_save_dir_for_category(
            "Music" if opt.is_audio_only else "Video"
        )
        filename = sanitize_filename(f"{self.video_info.title}.{opt.ext}")
        category = "Music" if opt.is_audio_only else "Video"

        self.chosen_item = DownloadItem(
            url=self.video_info.url,
            filename=filename,
            save_dir=save_dir,
            category=category,
            total_size=opt.filesize,
            resume_capable=True,
            num_connections=int(self.config.get("default_connections", 16)),
            queue_name="" if start_now else "Main Download Queue",
            description=opt.idm_label or f"{opt.resolution} - {self.video_info.uploader}",
            headers=dict(opt.http_headers or {}),
            is_video_stream=True,
            yt_format_id=opt.format_id,
            yt_extract_audio=opt.is_audio_only,
            direct_video_url=opt.direct_url,
            direct_audio_url=opt.direct_audio_url,
            video_exact_size=opt.video_exact_size,
            audio_exact_size=opt.audio_exact_size,
            show_complete_dialog=bool(self.config.get("show_complete_dialog", True)),
            close_dialog_on_done=bool(self.config.get("auto_close_progress_dialog", True)),
        )
        self.start_immediately = start_now
        self.accept()
