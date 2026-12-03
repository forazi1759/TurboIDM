"""The Iconic Classic IDM Download Progress Window (3-tab dialog with live 8-32 part segment bar
and Classic IDM title bar featuring the iconic Green Arrow 'Minimize to System Tray' button)."""

from __future__ import annotations

import time
from typing import Optional

from PyQt6.QtCore import QPoint, QPointF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QMouseEvent, QPainter, QPen, QPolygonF
from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from core.download_manager import DownloadManager
from core.models import DownloadItem, DownloadStatus
from core.utils import format_bytes, format_eta, format_speed
from ui.icons import get_app_icon
from ui.widgets import OverallProgressBar, SegmentProgressBar
from ui.window_utils import center_on_active_screen, enable_win_taskbar_minimize


class _IdmTrayArrowButton(QPushButton):
    """Exact replica of Classic IDM's iconic title-bar green-arrow 'Minimize to Tray' button (→▶)."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setFixedSize(36, 30)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Minimize to system tray (download continues in background)")
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFlat(True)
        self._hovered = False
        self._pressed = False

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self._pressed = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        self._pressed = True
        self.update()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._pressed = False
        self.update()
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        if self._pressed:
            p.fillRect(self.rect(), QColor("#CBE0F5"))
        elif self._hovered:
            p.fillRect(self.rect(), QColor("#E5EFFA"))

        cx = self.width() / 2.0
        cy = self.height() / 2.0

        # Horizontal shaft on the left (matching IDM's sleek ─▶ tray arrow)
        shaft_pen = QPen(QColor("#526478"), 1.6)
        p.setPen(shaft_pen)
        p.drawLine(QPointF(cx - 8.5, cy), QPointF(cx + 0.5, cy))

        # Crisp Classic IDM Green Right Arrowhead (▶)
        arrow = QPolygonF(
            [
                QPointF(cx + 0.5, cy - 4.4),
                QPointF(cx + 7.8, cy),
                QPointF(cx + 0.5, cy + 4.4),
            ]
        )
        p.setPen(QPen(QColor("#1A7F18"), 0.9))
        p.setBrush(QColor("#2FD128"))
        p.drawPolygon(arrow)
        p.end()


class _IdmTitleBar(QWidget):
    """Windows-native-styled title bar with Classic IDM's Green Arrow Tray button beside — □ ✕."""

    minimize_to_tray_clicked = pyqtSignal()
    minimize_clicked = pyqtSignal()
    close_clicked = pyqtSignal()

    def __init__(self, parent_window: QWidget) -> None:
        super().__init__(parent_window)
        self._win = parent_window
        self._drag_pos: Optional[QPoint] = None
        self._full_title: str = "TurboIDM"
        self.setFixedHeight(30)
        self.setObjectName("idmTitleBar")
        self.setStyleSheet(
            """
            #idmTitleBar {
                background-color: #FFFFFF;
                border-bottom: 1px solid #D5DEE8;
            }
            QLabel#titleText {
                color: #1A2330;
                font-family: "Segoe UI", Arial, sans-serif;
                font-size: 9pt;
                font-weight: 500;
                background: transparent;
            }
            QPushButton.winBtn {
                background: transparent;
                border: none;
                border-radius: 0px;
                color: #26313E;
                font-family: "Segoe UI", Arial, sans-serif;
                font-size: 10pt;
                padding: 0px;
                min-width: 38px;
                max-width: 38px;
                min-height: 30px;
                max-height: 30px;
            }
            QPushButton.winBtn:hover {
                background-color: #E6ECF4;
            }
            QPushButton.winBtn:pressed {
                background-color: #D2DCE8;
            }
            QPushButton.winBtn:disabled {
                color: #B4BFC9;
                background: transparent;
            }
            QPushButton#closeBtn {
                background: transparent;
                border: none;
                border-radius: 0px;
                color: #26313E;
                font-family: "Segoe UI", Arial, sans-serif;
                font-size: 10pt;
                padding: 0px;
                min-width: 42px;
                max-width: 42px;
                min-height: 30px;
                max-height: 30px;
            }
            QPushButton#closeBtn:hover {
                background-color: #E81123;
                color: #FFFFFF;
            }
            QPushButton#closeBtn:pressed {
                background-color: #C50F1F;
                color: #FFFFFF;
            }
            """
        )

        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 0, 0, 0)
        lay.setSpacing(0)

        self.icon_lbl = QLabel()
        self.icon_lbl.setPixmap(get_app_icon().pixmap(16, 16))
        self.icon_lbl.setFixedSize(20, 20)
        self.icon_lbl.setStyleSheet("background: transparent;")
        lay.addWidget(self.icon_lbl)
        lay.addSpacing(4)

        self.title_lbl = QLabel("TurboIDM")
        self.title_lbl.setObjectName("titleText")
        self.title_lbl.setMinimumWidth(120)
        lay.addWidget(self.title_lbl, 1)

        # Iconic IDM Green-Arrow "Minimize to System Tray" button (→▶)
        self.tray_btn = _IdmTrayArrowButton(self)
        self.tray_btn.clicked.connect(self.minimize_to_tray_clicked.emit)
        lay.addWidget(self.tray_btn)

        # Standard Minimize (—)
        self.min_btn = QPushButton("—")
        self.min_btn.setProperty("class", "winBtn")
        self.min_btn.setToolTip("Minimize to taskbar")
        self.min_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.min_btn.clicked.connect(self.minimize_clicked.emit)
        lay.addWidget(self.min_btn)

        # Standard Maximize (□, subtle disabled just like Classic IDM)
        self.max_btn = QPushButton("□")
        self.max_btn.setProperty("class", "winBtn")
        self.max_btn.setEnabled(False)
        self.max_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        lay.addWidget(self.max_btn)

        # Standard Close (✕)
        self.close_btn = QPushButton("✕")
        self.close_btn.setObjectName("closeBtn")
        self.close_btn.setToolTip("Hide window (download continues in background)")
        self.close_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.close_btn.clicked.connect(self.close_clicked.emit)
        lay.addWidget(self.close_btn)

    def set_title(self, text: str) -> None:
        self._full_title = text
        self._update_elided_title()

    def _update_elided_title(self) -> None:
        fm = self.title_lbl.fontMetrics()
        bar_w = self.width() if self.width() > 260 else self._win.width()
        avail = max(240, bar_w - 195)
        self.title_lbl.setText(fm.elidedText(self._full_title, Qt.TextElideMode.ElideRight, avail))
        self.title_lbl.setToolTip(self._full_title)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_elided_title()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self._win.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_pos is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            self._win.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_pos = None
        super().mouseReleaseEvent(event)


class DownloadProgressDialog(QDialog):
    """Exact replica of Classic IDM's iconic download progress popup window."""

    minimized_to_tray = pyqtSignal(str)

    def __init__(self, download_id: str, manager: DownloadManager, parent=None) -> None:
        super().__init__(parent)
        self.download_id = download_id
        self.manager = manager
        self._details_visible = True
        self._positioned = False
        init_item = self.manager.get_item(self.download_id)
        # Only keep open if user manually opened an older (>3s ago) already-completed item;
        # tiny files that finish in milliseconds right after Start still auto-close!
        self._opened_already_complete = bool(
            init_item
            and init_item.status == DownloadStatus.COMPLETE
            and init_item.completed_at > 0
            and (time.time() - init_item.completed_at) > 3.0
        )
        self._auto_close_scheduled = False

        self.setWindowIcon(get_app_icon())
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowMinimizeButtonHint
            | Qt.WindowType.WindowSystemMenuHint
        )
        self.setMinimumWidth(550)
        self.resize(575, 430)

        outer_lay = QVBoxLayout(self)
        outer_lay.setContentsMargins(0, 0, 0, 0)
        outer_lay.setSpacing(0)

        # Crisp 1px framed window shell (looks sharp over both dark YouTube & light Windows apps)
        self.frame_shell = QFrame(self)
        self.frame_shell.setObjectName("idmDialogShell")
        self.frame_shell.setStyleSheet(
            """
            #idmDialogShell {
                background-color: #F2F5F9;
                border: 1px solid #7E92A8;
            }
            """
        )
        outer_lay.addWidget(self.frame_shell)

        shell_lay = QVBoxLayout(self.frame_shell)
        shell_lay.setContentsMargins(1, 1, 1, 1)
        shell_lay.setSpacing(0)

        # === Classic IDM Custom Title Bar with Green Arrow Tray Button ===
        self.title_bar = _IdmTitleBar(self)
        self.title_bar.minimize_to_tray_clicked.connect(self._on_minimize_to_tray)
        self.title_bar.minimize_clicked.connect(self.showMinimized)
        self.title_bar.close_clicked.connect(self._on_title_close_click)
        shell_lay.addWidget(self.title_bar)

        body = QWidget(self.frame_shell)
        root = QVBoxLayout(body)
        root.setContentsMargins(10, 8, 10, 9)
        root.setSpacing(7)
        shell_lay.addWidget(body, 1)

        # === Classic 3-Tab Container ===
        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        # --- TAB 1: Download status ---
        status_tab = QWidget()
        st_lay = QVBoxLayout(status_tab)
        st_lay.setContentsMargins(10, 7, 10, 7)
        st_lay.setSpacing(6)

        self.url_lbl = QLabel("")
        self.url_lbl.setStyleSheet("color: #164C8A; font-weight: 600;")
        self.url_lbl.setWordWrap(False)
        st_lay.addWidget(self.url_lbl)

        # Classic IDM Status Metrics Grid
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(2)

        def _val_lbl(bold: bool = False) -> QLabel:
            lbl = QLabel("-")
            if bold:
                f = QFont("Segoe UI", 9, QFont.Weight.Bold)
                lbl.setFont(f)
            return lbl

        self.status_val = _val_lbl(bold=True)
        self.size_val = _val_lbl()
        self.downloaded_val = _val_lbl()
        self.speed_val = _val_lbl(bold=True)
        self.limit_warn_btn = QPushButton("")
        self.limit_warn_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.limit_warn_btn.setVisible(False)
        self.limit_warn_btn.setStyleSheet(
            "QPushButton { background: #FFF2CC; color: #9C5700; border: 1px solid #E0B44A; "
            "border-radius: 3px; padding: 1px 7px; font-size: 8pt; font-weight: 600; }"
            "QPushButton:hover { background: #FFE699; }"
        )
        self.limit_warn_btn.clicked.connect(self._turn_off_active_limits)
        speed_row = QHBoxLayout()
        speed_row.setContentsMargins(0, 0, 0, 0)
        speed_row.setSpacing(8)
        speed_row.addWidget(self.speed_val)
        speed_row.addWidget(self.limit_warn_btn)
        speed_row.addStretch(1)
        speed_container = QWidget()
        speed_container.setLayout(speed_row)

        self.eta_val = _val_lbl()
        self.resume_val = _val_lbl()

        rows = [
            ("Status", self.status_val),
            ("File size", self.size_val),
            ("Downloaded", self.downloaded_val),
            ("Transfer rate", speed_container),
            ("Time left", self.eta_val),
            ("Resume capability", self.resume_val),
        ]
        for idx, (label_text, widget) in enumerate(rows):
            k = QLabel(label_text)
            k.setStyleSheet("color: #3D4E60;")
            k.setMinimumWidth(120)
            grid.addWidget(k, idx, 0)
            grid.addWidget(widget, idx, 1)
        grid.setColumnStretch(1, 1)
        st_lay.addLayout(grid)

        # Overall Progress Bar
        self.overall_bar = OverallProgressBar()
        st_lay.addWidget(self.overall_bar)

        # Multi-Segment Progress Section (THE classic IDM signature!)
        seg_title = QLabel("Start positions and download progress by connections:")
        seg_title.setStyleSheet("color: #2A3C50; font-size: 8.5pt; margin-top: 1px;")
        st_lay.addWidget(seg_title)

        self.segment_bar = SegmentProgressBar()
        st_lay.addWidget(self.segment_bar)

        # Collapsible Individual Connections Table
        self.conn_table = QTableWidget(0, 3)
        self.conn_table.setHorizontalHeaderLabels(["N.", "Downloaded", "Info"])
        self.conn_table.verticalHeader().setVisible(False)
        self.conn_table.verticalHeader().setDefaultSectionSize(19)
        self.conn_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.conn_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.conn_table.setAlternatingRowColors(True)
        self.conn_table.setMinimumHeight(105)
        hdr = self.conn_table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        hdr.resizeSection(0, 38)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        hdr.resizeSection(1, 115)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        st_lay.addWidget(self.conn_table, 1)

        self.tabs.addTab(status_tab, "Download status")

        # --- TAB 2: Speed Limiter ---
        limiter_tab = QWidget()
        lim_lay = QVBoxLayout(limiter_tab)
        lim_lay.setContentsMargins(14, 14, 14, 14)
        lim_lay.setSpacing(12)

        lim_group = QGroupBox("Speed Limiter Settings for this Download")
        lg_lay = QVBoxLayout(lim_group)
        lg_lay.setSpacing(10)

        self.use_limiter_chk = QCheckBox("Use speed limiter")
        lg_lay.addWidget(self.use_limiter_chk)

        spd_row = QHBoxLayout()
        spd_row.addWidget(QLabel("Maximum download speed:"))
        self.speed_limit_spin = QSpinBox()
        self.speed_limit_spin.setRange(10, 1000000)
        self.speed_limit_spin.setSingleStep(50)
        self.speed_limit_spin.setValue(500)
        self.speed_limit_spin.setSuffix(" KB/sec")
        spd_row.addWidget(self.speed_limit_spin)
        spd_row.addStretch()
        lg_lay.addLayout(spd_row)

        info_note = QLabel(
            "Throttle this download's bandwidth in real time without affecting other tasks.\n"
            "You can also toggle a global speed limit from the main toolbar."
        )
        info_note.setStyleSheet("color: #4D5E70; font-size: 8.5pt;")
        info_note.setWordWrap(True)
        lg_lay.addWidget(info_note)

        lim_lay.addWidget(lim_group)
        lim_lay.addStretch()
        self.tabs.addTab(limiter_tab, "Speed Limiter")

        # --- TAB 3: Options on completion ---
        comp_tab = QWidget()
        comp_lay = QVBoxLayout(comp_tab)
        comp_lay.setContentsMargins(14, 14, 14, 14)
        comp_lay.setSpacing(10)

        comp_group = QGroupBox("When this download finishes")
        cg_lay = QVBoxLayout(comp_group)
        cg_lay.setSpacing(8)
        self.show_complete_chk = QCheckBox("Show download complete dialog")
        self.open_file_chk = QCheckBox("Open file automatically when complete")
        self.open_folder_chk = QCheckBox("Open containing folder when complete")
        self.close_dialog_chk = QCheckBox("Close this progress dialog automatically")
        cg_lay.addWidget(self.show_complete_chk)
        cg_lay.addWidget(self.open_file_chk)
        cg_lay.addWidget(self.open_folder_chk)
        cg_lay.addWidget(self.close_dialog_chk)

        comp_lay.addWidget(comp_group)
        comp_lay.addStretch()
        self.tabs.addTab(comp_tab, "Options on completion")

        # === Bottom Control Row (Exact IDM Buttons + Quick Auto-Close Tick Option) ===
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.details_btn = QPushButton("<< Hide details")
        self.details_btn.setMinimumWidth(110)

        self.auto_close_chk = QCheckBox("Auto close when complete")
        self.auto_close_chk.setToolTip(
            "Tick to automatically close this window when the download finishes.\n"
            "Untick to keep this window open until you close it manually."
        )
        self.auto_close_chk.setStyleSheet(
            "QCheckBox { color: #24374D; font-size: 8.5pt; spacing: 5px; }"
        )

        self.pause_btn = QPushButton("Pause")
        self.pause_btn.setMinimumWidth(86)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setMinimumWidth(78)

        btn_row.addWidget(self.details_btn)
        btn_row.addSpacing(4)
        btn_row.addWidget(self.auto_close_chk)
        btn_row.addStretch()
        btn_row.addWidget(self.pause_btn)
        btn_row.addWidget(self.cancel_btn)
        root.addLayout(btn_row)

        # Wire interactions
        self.details_btn.clicked.connect(self._toggle_details)
        self.pause_btn.clicked.connect(self._on_pause_resume)
        self.cancel_btn.clicked.connect(self._on_cancel_click)
        self.use_limiter_chk.toggled.connect(self._on_speed_limit_changed)
        self.speed_limit_spin.valueChanged.connect(self._on_speed_limit_changed)
        self.show_complete_chk.toggled.connect(self._on_completion_opt_changed)
        self.open_file_chk.toggled.connect(self._on_completion_opt_changed)
        self.open_folder_chk.toggled.connect(self._on_completion_opt_changed)
        self.close_dialog_chk.toggled.connect(self._on_tab_auto_close_toggled)
        self.auto_close_chk.toggled.connect(self._on_bottom_auto_close_toggled)

        self._init_controls_from_item()
        self.refresh()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        enable_win_taskbar_minimize(self)
        if not self._positioned:
            self._positioned = True
            center_on_active_screen(self, y_bias=0.42)

    def _on_minimize_to_tray(self) -> None:
        """Classic IDM Green-Arrow button: hide progress dialog to system tray while downloading."""
        self.hide()
        self.minimized_to_tray.emit(self.download_id)

    def _on_title_close_click(self) -> None:
        item = self.manager.get_item(self.download_id)
        if item and item.status in (
            DownloadStatus.DOWNLOADING,
            DownloadStatus.CONNECTING,
            DownloadStatus.REBUILDING,
        ):
            # Keep active download running cleanly in background/tray instead of killing it
            self._on_minimize_to_tray()
        else:
            self.close()

    def _init_controls_from_item(self) -> None:
        item = self.manager.get_item(self.download_id)
        if not item:
            return
        self.use_limiter_chk.blockSignals(True)
        self.speed_limit_spin.blockSignals(True)
        self.use_limiter_chk.setChecked(item.speed_limit_enabled)
        self.speed_limit_spin.setValue(item.speed_limit_kbps if item.speed_limit_kbps > 0 else 500)
        self.speed_limit_spin.setEnabled(item.speed_limit_enabled)
        self.use_limiter_chk.blockSignals(False)
        self.speed_limit_spin.blockSignals(False)

        self.show_complete_chk.blockSignals(True)
        self.open_file_chk.blockSignals(True)
        self.open_folder_chk.blockSignals(True)
        self.close_dialog_chk.blockSignals(True)
        self.auto_close_chk.blockSignals(True)
        self.show_complete_chk.setChecked(item.show_complete_dialog)
        self.open_file_chk.setChecked(item.open_file_on_done)
        self.open_folder_chk.setChecked(item.open_folder_on_done)
        self.close_dialog_chk.setChecked(item.close_dialog_on_done)
        self.auto_close_chk.setChecked(item.close_dialog_on_done)
        self.show_complete_chk.blockSignals(False)
        self.open_file_chk.blockSignals(False)
        self.open_folder_chk.blockSignals(False)
        self.close_dialog_chk.blockSignals(False)
        self.auto_close_chk.blockSignals(False)

    def _toggle_details(self) -> None:
        self._details_visible = not self._details_visible
        self.conn_table.setVisible(self._details_visible)
        self.details_btn.setText("<< Hide details" if self._details_visible else "Show details >>")
        if not self._details_visible:
            self.resize(self.width(), 310)
        else:
            self.resize(self.width(), 430)

    def _on_speed_limit_changed(self) -> None:
        enabled = self.use_limiter_chk.isChecked()
        self.speed_limit_spin.setEnabled(enabled)
        self.manager.update_item_speed_limit(
            self.download_id, enabled, self.speed_limit_spin.value()
        )

    def _turn_off_active_limits(self) -> None:
        """One-click disable of accidental Global or Per-Download speed cap."""
        if self.manager.global_limiter.rate_bps > 0:
            self.manager.apply_global_speed_limit(
                False, int(self.manager.config.get("global_speed_limit_kbps", 1024))
            )
        if self.use_limiter_chk.isChecked():
            self.use_limiter_chk.setChecked(False)
        self.refresh()

    def _on_completion_opt_changed(self) -> None:
        item = self.manager.get_item(self.download_id)
        if not item:
            return
        item.show_complete_dialog = self.show_complete_chk.isChecked()
        item.open_file_on_done = self.open_file_chk.isChecked()
        item.open_folder_on_done = self.open_folder_chk.isChecked()
        item.close_dialog_on_done = self.close_dialog_chk.isChecked()
        self.manager.db.upsert(item)

    def _apply_auto_close_preference(self, checked: bool) -> None:
        """Sync bottom & tab checkboxes and persist choice for this + all future downloads."""
        self.auto_close_chk.blockSignals(True)
        self.close_dialog_chk.blockSignals(True)
        self.auto_close_chk.setChecked(checked)
        self.close_dialog_chk.setChecked(checked)
        self.auto_close_chk.blockSignals(False)
        self.close_dialog_chk.blockSignals(False)

        self.manager.config.set("auto_close_progress_dialog", checked)
        item = self.manager.get_item(self.download_id)
        if item:
            item.close_dialog_on_done = checked
            self.manager.db.upsert(item)

    def _on_bottom_auto_close_toggled(self, checked: bool) -> None:
        self._apply_auto_close_preference(checked)

    def _on_tab_auto_close_toggled(self, checked: bool) -> None:
        self._apply_auto_close_preference(checked)

    def schedule_auto_close(self) -> None:
        """Automatically close this dialog shortly after completion when the tick option is ON."""
        if self._auto_close_scheduled:
            return
        item = self.manager.get_item(self.download_id)
        if not item or item.status != DownloadStatus.COMPLETE or not item.close_dialog_on_done:
            return
        self._auto_close_scheduled = True
        QTimer.singleShot(300, self._perform_auto_close)

    def _perform_auto_close(self) -> None:
        self._auto_close_scheduled = False
        item = self.manager.get_item(self.download_id)
        if item and item.status == DownloadStatus.COMPLETE and item.close_dialog_on_done:
            self.close()

    def _on_pause_resume(self) -> None:
        item = self.manager.get_item(self.download_id)
        if not item:
            return
        if item.status in (DownloadStatus.DOWNLOADING, DownloadStatus.CONNECTING):
            self.manager.pause_download(self.download_id)
        elif item.status in (DownloadStatus.PAUSED, DownloadStatus.ERROR, DownloadStatus.QUEUED):
            self.manager.start_download(self.download_id)

    def _on_cancel_click(self) -> None:
        item = self.manager.get_item(self.download_id)
        if item and item.status in (DownloadStatus.DOWNLOADING, DownloadStatus.CONNECTING):
            self.manager.pause_download(self.download_id)
        self.close()

    def refresh(self) -> None:
        item = self.manager.get_item(self.download_id)
        if not item:
            return

        pct = item.progress_percent
        if item.status == DownloadStatus.COMPLETE:
            title_txt = f"Download complete - {item.filename}"
        else:
            title_txt = f"{pct:.1f}% - {item.filename}"
        self.setWindowTitle(title_txt)
        self.title_bar.set_title(title_txt)

        display_url = item.url if len(item.url) <= 74 else item.url[:71] + "..."
        self.url_lbl.setText(display_url)
        self.url_lbl.setToolTip(item.url)

        # Status text + color
        if item.status == DownloadStatus.DOWNLOADING:
            self.status_val.setText("Receiving data...")
            self.status_val.setStyleSheet("color: #1261B8;")
        elif item.status == DownloadStatus.CONNECTING:
            self.status_val.setText("Connecting...")
            self.status_val.setStyleSheet("color: #1261B8;")
        elif item.status == DownloadStatus.REBUILDING:
            self.status_val.setText("Rebuilding file...")
            self.status_val.setStyleSheet("color: #B86B00;")
        elif item.status == DownloadStatus.COMPLETE:
            self.status_val.setText("Download complete")
            self.status_val.setStyleSheet("color: #1A8718;")
        elif item.status == DownloadStatus.ERROR:
            self.status_val.setText(f"Error: {item.error_message[:55]}")
            self.status_val.setStyleSheet("color: #C41E18;")
        else:
            self.status_val.setText(item.status.value)
            self.status_val.setStyleSheet("color: #556270;")

        self.size_val.setText(format_bytes(item.total_size) if item.total_size > 0 else "Unknown")
        if item.total_size > 0:
            self.downloaded_val.setText(
                f"{format_bytes(item.downloaded_size)}  ({pct:.2f} %)"
            )
        else:
            self.downloaded_val.setText(format_bytes(item.downloaded_size))

        self.speed_val.setText(format_speed(item.speed) if item.status == DownloadStatus.DOWNLOADING else "")
        # Make any active speed limiter IMPOSSIBLE to miss (1-click Turn OFF!)
        g_bps = self.manager.global_limiter.rate_bps
        l_kbps = item.speed_limit_kbps if item.speed_limit_enabled else 0
        if g_bps > 0 or l_kbps > 0:
            eff_kbps = int(min(g_bps / 1024.0 if g_bps > 0 else 1e9, l_kbps if l_kbps > 0 else 1e9))
            kind = "Global Limit" if g_bps > 0 else "Speed Limit"
            self.limit_warn_btn.setText(f"⚠ {kind}: {eff_kbps} KB/s (Click to Turn OFF)")
            self.limit_warn_btn.setVisible(True)
        else:
            self.limit_warn_btn.setVisible(False)
        self.eta_val.setText(format_eta(item.eta_seconds) if item.status == DownloadStatus.DOWNLOADING else "")

        if item.resume_capable:
            self.resume_val.setText("Yes")
            self.resume_val.setStyleSheet("color: #1A8718; font-weight: 600;")
        else:
            self.resume_val.setText("No")
            self.resume_val.setStyleSheet("color: #C25E00;")

        # Update glossy overall & iconic multi-segment bar
        self.overall_bar.set_progress(
            pct,
            completed=(item.status == DownloadStatus.COMPLETE),
            rebuilding=(item.status == DownloadStatus.REBUILDING),
        )
        self.segment_bar.set_segments(
            item.segments,
            item.total_size,
            completed=(item.status == DownloadStatus.COMPLETE),
        )

        # Update per-connection table
        segs = list(item.segments)
        if self.conn_table.rowCount() != len(segs):
            self.conn_table.setRowCount(len(segs))
        for row_idx, seg in enumerate(segs):
            c0 = QTableWidgetItem(str(seg.index + 1))
            c0.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            c1 = QTableWidgetItem(format_bytes(seg.downloaded))
            c1.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            info_text = seg.status
            if seg.speed > 0 and not seg.finished and item.status == DownloadStatus.DOWNLOADING:
                info_text = f"{seg.status} ({format_speed(seg.speed)})"
            c2 = QTableWidgetItem(info_text)
            if seg.finished:
                c2.setForeground(QColor("#1A8718"))
            elif "Error" in seg.status:
                c2.setForeground(QColor("#C41E18"))
            elif "Receiving" in seg.status or "Connecting" in seg.status:
                c2.setForeground(QColor("#1261B8"))
            self.conn_table.setItem(row_idx, 0, c0)
            self.conn_table.setItem(row_idx, 1, c1)
            self.conn_table.setItem(row_idx, 2, c2)

        # Update bottom button states
        if item.status in (DownloadStatus.DOWNLOADING, DownloadStatus.CONNECTING):
            self.pause_btn.setText("Pause")
            self.pause_btn.setEnabled(True)
            self.cancel_btn.setText("Cancel")
        elif item.status == DownloadStatus.REBUILDING:
            self.pause_btn.setText("Pause")
            self.pause_btn.setEnabled(False)
            self.cancel_btn.setText("Cancel")
        elif item.status == DownloadStatus.COMPLETE:
            self.pause_btn.setText("Start")
            self.pause_btn.setEnabled(False)
            self.cancel_btn.setText("Close")
            if item.close_dialog_on_done and not self._opened_already_complete:
                self.schedule_auto_close()
        else:
            self.pause_btn.setText("Start")
            self.pause_btn.setEnabled(True)
            self.cancel_btn.setText("Cancel")
