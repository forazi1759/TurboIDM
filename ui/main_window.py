"""Main Classic Internet Download Manager (IDM) Window."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from PyQt6.QtCore import QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QColor, QKeySequence
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHeaderView,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QSplitter,
    QStatusBar,
    QSystemTrayIcon,
    QTableWidget,
    QTableWidgetItem,
    QToolBar,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core import APP_COPYRIGHT, APP_NAME, APP_PUBLISHER, APP_TITLE, APP_VERSION
from core.browser_bridge import BrowserBridgeServer
from core.config import AppConfig
from core.database import DownloadDatabase
from core.download_manager import DownloadManager
from core.models import CATEGORIES, DEFAULT_QUEUES, DownloadItem, DownloadStatus
from core.scheduler import QueueScheduler
from core.terabox_extractor import extract_terabox_surl, is_hls_like_url, is_terabox_url
from core.utils import (
    format_bytes,
    format_eta,
    format_speed,
    format_timestamp,
    is_valid_url,
    open_file_os,
    open_folder_os,
    sanitize_filename,
)
from core.video_grabber import (
    apply_chrome_streams_to_info,
    fetch_video_info_cached,
    get_cached_video_info,
)
from ui.add_url_dialog import DownloadInfoDialog, EnterUrlDialog
from ui.batch_dialog import BatchDownloadDialog
from ui.complete_dialog import DownloadCompleteDialog
from ui.download_dialog import DownloadProgressDialog
from ui.extension_setup_dialog import ExtensionSetupDialog
from ui.icons import get_app_icon, get_category_icon, get_file_type_icon, get_toolbar_icon
from ui.options_dialog import OptionsDialog
from ui.properties_dialog import PropertiesDialog
from ui.scheduler_dialog import SchedulerDialog
from ui.video_grabber_dialog import VideoGrabberDialog
from ui.window_utils import bring_window_to_front


class MainWindow(QMainWindow):
    """Hubahu Classic Internet Download Manager Main Application Window."""

    # Thread-safe signals for Browser Bridge callbacks
    browser_download_received = pyqtSignal(dict)
    browser_video_received = pyqtSignal(dict)
    browser_video_format_received = pyqtSignal(dict)

    COLUMNS = [
        "File Name",
        "Q",
        "Size",
        "Status",
        "Time left",
        "Transfer rate",
        "Last Try Date",
        "Description",
    ]

    def __init__(
        self,
        config: AppConfig,
        db: DownloadDatabase,
        force_extension_setup: bool = False,
    ) -> None:
        super().__init__()
        self.config = config
        self.db = db
        self._force_extension_setup = force_extension_setup
        self.manager = DownloadManager(config, db, self)
        self.scheduler = QueueScheduler(config, self)

        self._progress_dialogs: Dict[str, DownloadProgressDialog] = {}
        self._row_by_id: Dict[str, int] = {}
        self._current_filter: Tuple[str, str] = ("all", "")  # (scope, value)
        self._last_clipboard_url: str = ""
        self._force_quit: bool = False
        self._bridge: Optional[BrowserBridgeServer] = None

        self.setWindowTitle(APP_TITLE)
        self.setWindowIcon(get_app_icon())
        self.resize(1200, 650)
        self.setMinimumSize(880, 480)

        self._build_menus()
        self._build_toolbar()
        self._build_central_split()
        self._build_status_bar()
        self._build_system_tray()

        # Connect core manager signals
        self.manager.item_added.connect(self._on_item_added)
        self.manager.item_updated.connect(self._on_item_updated)
        self.manager.item_removed.connect(self._on_item_removed)
        self.manager.item_completed.connect(self._on_item_completed)
        self.manager.item_error.connect(self._on_item_error)
        self.manager.global_speed_changed.connect(self._on_global_speed_changed)
        self.manager.queue_finished.connect(self._on_queue_finished)

        # Scheduler triggers
        self.scheduler.queue_start_triggered.connect(self._on_scheduled_queue_start)
        self.scheduler.queue_stop_triggered.connect(self._on_scheduled_queue_stop)

        # Browser extension bridge signals
        self.browser_download_received.connect(self._handle_browser_download)
        self.browser_video_received.connect(self._handle_browser_video)
        self.browser_video_format_received.connect(self._handle_browser_video_format_download)

        # Start browser bridge server
        self._start_or_restart_bridge()

        # Setup clipboard monitor
        cb = QApplication.clipboard()
        if cb:
            cb.dataChanged.connect(self._on_clipboard_changed)

        # Populate table from persisted DB
        self._rebuild_table()
        self._update_status_bar()

        # Periodic light UI refresh for toolbar states
        self._ui_timer = QTimer(self)
        self._ui_timer.setInterval(1000)
        self._ui_timer.timeout.connect(self._update_status_bar)
        self._ui_timer.start()

        # Sync permanent BrowserExtension folder on startup; on first run (or after installer),
        # automatically open the browser with the Extension Add welcome message + setup wizard!
        if os.environ.get("QT_QPA_PLATFORM") != "offscreen":
            from core.extension_installer import sync_browser_extension_files

            try:
                sync_browser_extension_files()
            except Exception:
                pass
            if self._force_extension_setup or not bool(self.config.get("extension_setup_done", False)):
                QTimer.singleShot(700, self._run_first_time_extension_setup)

    # =========================================================================
    # UI Construction
    # =========================================================================

    def _build_menus(self) -> None:
        mb = self.menuBar()

        # --- Tasks ---
        m_tasks = mb.addMenu("&Tasks")
        self._add_action(m_tasks, "Add new download...", self.open_add_url_dialog, "Ctrl+N", "add_url")
        self._add_action(m_tasks, "Add batch download...", self.open_batch_dialog, "Ctrl+B", "batch")
        self._add_action(m_tasks, "Video / Media Grabber...", self.open_video_grabber, "Ctrl+G", "grabber")
        m_tasks.addSeparator()
        self._add_action(m_tasks, "Import URLs from text file...", self._import_urls_txt)
        self._add_action(m_tasks, "Export URLs to text file...", self._export_urls_txt)
        m_tasks.addSeparator()
        self._add_action(m_tasks, "Exit", self._quit_application, "Ctrl+Q")

        # --- File ---
        m_file = mb.addMenu("&File")
        self._add_action(m_file, "Open", self._open_selected_file)
        self._add_action(m_file, "Open Folder", self._open_selected_folder)
        m_file.addSeparator()
        self._add_action(m_file, "Resume Download", self._resume_selected, "Ctrl+R", "resume")
        self._add_action(m_file, "Stop / Pause Download", self._pause_selected, "Ctrl+S", "stop")
        self._add_action(m_file, "Redownload from Start", self._redownload_selected)
        self._add_action(m_file, "Show Progress Dialog", self._show_selected_progress)
        m_file.addSeparator()
        self._add_action(m_file, "Remove", self._delete_selected, "Delete", "delete")
        self._add_action(m_file, "Remove All Completed", self._delete_all_completed, None, "delete_completed")
        m_file.addSeparator()
        self._add_action(m_file, "Properties...", self._show_selected_properties, "Alt+Return")

        # --- Downloads ---
        m_dl = mb.addMenu("&Downloads")
        self._add_action(m_dl, "Resume All", self.manager.resume_all)
        self._add_action(m_dl, "Stop All", self.manager.pause_all, None, "stop_all")
        m_dl.addSeparator()
        self._add_action(m_dl, "Scheduler...", self.open_scheduler_dialog, None, "scheduler")
        self._add_action(m_dl, "Start Main Queue", lambda: self.manager.start_queue("Main Download Queue"), None, "start_queue")
        self._add_action(m_dl, "Stop Main Queue", lambda: self.manager.stop_queue("Main Download Queue"), None, "stop_queue")
        m_dl.addSeparator()

        m_lim = m_dl.addMenu("Speed Limiter")
        self.act_lim_toggle = QAction("Turn On Global Speed Limiter", self)
        self.act_lim_toggle.setCheckable(True)
        self.act_lim_toggle.setChecked(bool(self.config.get("global_speed_limit_enabled", False)))
        self.act_lim_toggle.triggered.connect(self._toggle_global_speed_limiter)
        m_lim.addAction(self.act_lim_toggle)
        self._add_action(m_lim, "Speed Limiter Settings...", self._prompt_global_speed_limit)

        m_dl.addSeparator()
        self._add_action(m_dl, "Options...", self.open_options_dialog, "Ctrl+P", "options")

        # --- View ---
        m_view = mb.addMenu("&View")
        self.act_toggle_cats = QAction("Show Categories Panel", self)
        self.act_toggle_cats.setCheckable(True)
        self.act_toggle_cats.setChecked(True)
        self.act_toggle_cats.triggered.connect(lambda checked: self.cat_tree.setVisible(checked))
        m_view.addAction(self.act_toggle_cats)

        self.act_clip_mon = QAction("Clipboard URL Auto-Capture", self)
        self.act_clip_mon.setCheckable(True)
        self.act_clip_mon.setChecked(bool(self.config.get("clipboard_monitor", True)))
        self.act_clip_mon.triggered.connect(self._toggle_clipboard_monitor)
        m_view.addAction(self.act_clip_mon)

        # --- Help ---
        m_help = mb.addMenu("&Help")
        self._add_action(m_help, "Install Browser Extension...", self.open_extension_setup_dialog)
        self._add_action(m_help, "Browser Integration Options...", lambda: self.open_options_dialog(tab_index=5))
        self._add_action(m_help, "About TurboIDM...", self._show_about)

    def _add_action(
        self, menu: QMenu, text: str, slot, shortcut: Optional[str] = None, icon_key: Optional[str] = None
    ) -> QAction:
        act = QAction(text, self)
        if icon_key:
            act.setIcon(get_toolbar_icon(icon_key))
        if shortcut:
            act.setShortcut(QKeySequence(shortcut))
        act.triggered.connect(slot)
        menu.addAction(act)
        return act

    def _build_toolbar(self) -> None:
        tb = QToolBar("IDM Main Toolbar", self)
        tb.setObjectName("IdmToolbar")
        tb.setMovable(False)
        tb.setIconSize(QSize(32, 32))
        tb.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, tb)

        def _tb_btn(label: str, icon_key: str, slot, tip: str, checkable: bool = False) -> QAction:
            act = QAction(get_toolbar_icon(icon_key), label, self)
            act.setToolTip(tip)
            act.setCheckable(checkable)
            act.triggered.connect(slot)
            tb.addAction(act)
            return act

        self.tb_add = _tb_btn("Add URL", "add_url", self.open_add_url_dialog, "Add new download (Ctrl+N)")
        self.tb_resume = _tb_btn("Resume", "resume", self._resume_selected, "Resume selected download(s)")
        self.tb_stop = _tb_btn("Stop", "stop", self._pause_selected, "Pause / Stop selected download(s)")
        self.tb_stop_all = _tb_btn("Stop All", "stop_all", self.manager.pause_all, "Stop all active downloads")
        self.tb_delete = _tb_btn("Delete", "delete", self._delete_selected, "Delete selected download(s)")
        self.tb_del_done = _tb_btn("Delete\nCompleted", "delete_completed", self._delete_all_completed, "Remove all completed downloads from list")

        tb.addSeparator()

        self.tb_options = _tb_btn("Options", "options", self.open_options_dialog, "Configure TurboIDM settings (Ctrl+P)")
        self.tb_sched = _tb_btn("Scheduler", "scheduler", self.open_scheduler_dialog, "Open Queue Scheduler")
        self.tb_start_q = _tb_btn("Start Queue", "start_queue", self._start_active_queue, "Start Main Download Queue")
        self.tb_stop_q = _tb_btn("Stop Queue", "stop_queue", self._stop_active_queue, "Stop active Download Queue")

        tb.addSeparator()

        self.tb_grabber = _tb_btn("Video\nGrabber", "grabber", self.open_video_grabber, "Download YouTube & streaming videos (Ctrl+G)")
        self.tb_batch = _tb_btn("Batch", "batch", self.open_batch_dialog, "Add batch wildcard or URL list downloads (Ctrl+B)")
        self.tb_limiter = _tb_btn(
            "Speed\nLimiter",
            "speed_limiter",
            self._toggle_global_speed_limiter,
            "Toggle Global Speed Limiter",
            checkable=True,
        )
        self.tb_limiter.setChecked(bool(self.config.get("global_speed_limit_enabled", False)))

    def _build_central_split(self) -> None:
        central = QWidget()
        layout = QVBoxLayout(central)
        layout.setContentsMargins(4, 4, 4, 2)
        layout.setSpacing(0)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        # --- Left Category Tree (Classic IDM Structure) ---
        self.cat_tree = QTreeWidget()
        self.cat_tree.setObjectName("CategoryTree")
        self.cat_tree.setHeaderLabel("Categories")
        self.cat_tree.setIconSize(QSize(18, 18))
        self.cat_tree.setMinimumWidth(180)
        self.cat_tree.setMaximumWidth(300)
        self.cat_tree.setIndentation(16)
        self.cat_tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.cat_tree.customContextMenuRequested.connect(self._on_category_context_menu)

        # All Downloads
        all_root = QTreeWidgetItem(self.cat_tree, ["All Downloads"])
        all_root.setIcon(0, get_category_icon("All"))
        all_root.setData(0, Qt.ItemDataRole.UserRole, ("all", ""))
        for cat in CATEGORIES:
            sub = QTreeWidgetItem(all_root, [cat])
            sub.setIcon(0, get_category_icon(cat))
            sub.setData(0, Qt.ItemDataRole.UserRole, ("all_cat", cat))
        all_root.setExpanded(True)

        # Unfinished
        unf_root = QTreeWidgetItem(self.cat_tree, ["Unfinished"])
        unf_root.setIcon(0, get_category_icon("Unfinished"))
        unf_root.setData(0, Qt.ItemDataRole.UserRole, ("unfinished", ""))
        for cat in CATEGORIES:
            sub = QTreeWidgetItem(unf_root, [cat])
            sub.setIcon(0, get_category_icon(cat))
            sub.setData(0, Qt.ItemDataRole.UserRole, ("unfinished_cat", cat))

        # Finished
        fin_root = QTreeWidgetItem(self.cat_tree, ["Finished"])
        fin_root.setIcon(0, get_category_icon("Finished"))
        fin_root.setData(0, Qt.ItemDataRole.UserRole, ("finished", ""))
        for cat in CATEGORIES:
            sub = QTreeWidgetItem(fin_root, [cat])
            sub.setIcon(0, get_category_icon(cat))
            sub.setData(0, Qt.ItemDataRole.UserRole, ("finished_cat", cat))

        # Queues
        q_root = QTreeWidgetItem(self.cat_tree, ["Queues"])
        q_root.setIcon(0, get_category_icon("Queues"))
        q_root.setData(0, Qt.ItemDataRole.UserRole, ("queues_all", ""))
        for qname in DEFAULT_QUEUES:
            q_sub = QTreeWidgetItem(q_root, [qname])
            q_sub.setIcon(0, get_category_icon("QueueItem"))
            q_sub.setData(0, Qt.ItemDataRole.UserRole, ("queue", qname))
        q_root.setExpanded(True)

        self.cat_tree.setCurrentItem(all_root)
        self.cat_tree.currentItemChanged.connect(self._on_category_selected)
        splitter.addWidget(self.cat_tree)

        # --- Right Download Table (Exact Classic IDM Columns) ---
        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setObjectName("DownloadTable")
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(23)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(True)
        self.table.setSortingEnabled(False)
        self.table.setIconSize(QSize(18, 18))
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._on_table_context_menu)
        self.table.cellDoubleClicked.connect(self._on_table_double_click)
        self.table.itemSelectionChanged.connect(self._update_toolbar_buttons)

        hdr = self.table.horizontalHeader()
        hdr.setHighlightSections(False)
        hdr.setStretchLastSection(True)
        widths = [245, 28, 88, 118, 76, 104, 142, 165]
        for idx, w in enumerate(widths):
            hdr.resizeSection(idx, w)

        splitter.addWidget(self.table)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([218, 970])

        layout.addWidget(splitter, 1)
        self.setCentralWidget(central)

    def _build_status_bar(self) -> None:
        sb = QStatusBar(self)
        self.setStatusBar(sb)

        self.sb_count = QLabel("Downloads: 0")
        self.sb_active = QLabel("Active: 0")
        self.sb_speed = QLabel("Speed: 0 B/sec")
        self.sb_limiter = QLabel("Limiter: OFF")
        self.sb_bridge = QLabel("Browser Bridge: Starting...")
        self.sb_clip = QLabel("Clipboard: ON")

        sb.addWidget(self.sb_count, 1)
        sb.addPermanentWidget(self.sb_active)
        sb.addPermanentWidget(self.sb_speed)
        sb.addPermanentWidget(self.sb_limiter)
        sb.addPermanentWidget(self.sb_bridge)
        sb.addPermanentWidget(self.sb_clip)

    def _build_system_tray(self) -> None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            self.tray_icon = None
            return
        self.tray_icon = QSystemTrayIcon(get_app_icon(), self)
        self.tray_icon.setToolTip(APP_TITLE)
        tray_menu = QMenu(self)
        tray_menu.addAction("Show TurboIDM", self._restore_from_tray)
        tray_menu.addAction("Add URL...", self.open_add_url_dialog)
        tray_menu.addAction("Video Grabber...", self.open_video_grabber)
        tray_menu.addSeparator()
        tray_menu.addAction("Pause All", self.manager.pause_all)
        tray_menu.addAction("Resume All", self.manager.resume_all)
        tray_menu.addSeparator()
        tray_menu.addAction("Exit", self._quit_application)
        self.tray_icon.setContextMenu(tray_menu)
        self.tray_icon.activated.connect(self._on_tray_activated)
        self.tray_icon.show()

    # =========================================================================
    # Browser Bridge & Clipboard Integration
    # =========================================================================

    def _start_or_restart_bridge(self) -> None:
        if self._bridge:
            self._bridge.stop()
            self._bridge = None

        if not self.config.get("browser_bridge_enabled", True):
            self.sb_bridge.setText("Browser Bridge: OFF")
            return

        port = int(self.config.get("browser_bridge_port", 9614))
        self._bridge = BrowserBridgeServer(
            port=port,
            on_download_request=lambda payload: self.browser_download_received.emit(payload),
            on_video_request=lambda payload: self.browser_video_received.emit(payload),
            get_status=lambda: {
                "active": self.manager.get_active_count(),
                "speed": format_speed(self.manager.get_total_speed()),
                "total": len(self.manager.items),
            },
            on_video_formats_query=lambda url, force, payload=None: fetch_video_info_cached(
                url,
                self.config,
                force_refresh=force,
                chrome_streams=(payload or {}).get("chrome_streams") if isinstance(payload, dict) else None,
                chrome_cookies=str((payload or {}).get("chrome_cookies") or "") if isinstance(payload, dict) else "",
                chrome_ua=str((payload or {}).get("chrome_ua") or "") if isinstance(payload, dict) else "",
                sniffed_media=(payload or {}).get("sniffed_media") if isinstance(payload, dict) else None,
                active_title=str((payload or {}).get("active_title") or "") if isinstance(payload, dict) else "",
            ).to_api_dict(),
            on_video_format_download=lambda payload: self.browser_video_format_received.emit(
                payload
            ),
        )
        ok = self._bridge.start()
        if ok:
            self.sb_bridge.setText(f"Browser Bridge: :{port}")
            self.sb_bridge.setStyleSheet("color: #1A7518;")
        else:
            self.sb_bridge.setText(f"Bridge Error (:{port})")
            self.sb_bridge.setStyleSheet("color: #B53B00;")

    def _handle_browser_download(self, payload: dict) -> None:
        url = str(payload.get("url") or "").strip()
        if not is_valid_url(url):
            return
        headers: Dict[str, str] = {}
        if payload.get("referrer"):
            headers["Referer"] = str(payload["referrer"])
        if payload.get("cookies"):
            headers["Cookie"] = str(payload["cookies"])
        if payload.get("userAgent"):
            headers["User-Agent"] = str(payload["userAgent"])

        self._open_download_info(
            url=url,
            headers=headers,
            suggested_filename=str(payload.get("filename") or ""),
            suggested_size=int(payload.get("fileSize") or 0),
            pop_above_browser=True,
        )

    def _handle_browser_video(self, payload: dict) -> None:
        url = str(payload.get("url") or "").strip()
        if not is_valid_url(url):
            return
        self.open_video_grabber(initial_url=url, pop_above_browser=True)

    def _handle_browser_video_format_download(self, payload: dict) -> None:
        """Handle direct format selection from the browser floating IDM dropdown."""
        url = str(payload.get("url") or "").strip()
        if not is_valid_url(url):
            return

        if payload.get("download_all"):
            self.open_video_grabber(initial_url=url, pop_above_browser=True)
            return

        # Direct HTML5 <video src="..."> or Chrome-sniffed MP4/WebM/HLS(.m3u8)/DASH(.mpd) stream
        direct_src = str(payload.get("direct_src_only") or "").strip()
        if direct_src and is_valid_url(direct_src):
            direct_hdrs: Dict[str, str] = {}
            if payload.get("referer"):
                direct_hdrs["Referer"] = str(payload["referer"])
            if payload.get("origin"):
                direct_hdrs["Origin"] = str(payload["origin"])
            if payload.get("chrome_cookies"):
                direct_hdrs["Cookie"] = str(payload["chrome_cookies"])
            if payload.get("chrome_ua"):
                direct_hdrs["User-Agent"] = str(payload["chrome_ua"])

            low_src = direct_src.lower()
            is_playlist_stream = (
                is_hls_like_url(direct_src)
                or ".mpd" in low_src
                or str(payload.get("format_id") or "") == "__stream__"
            )
            if not is_playlist_stream:
                self._open_download_info(
                    url=direct_src,
                    headers=direct_hdrs,
                    suggested_filename=str(payload.get("filename") or ""),
                    suggested_size=int(payload.get("filesize") or 0),
                    pop_above_browser=True,
                )
                return

            # Preserve source page URL for automatic 403/token-expiry recovery inside VideoDownloadWorker!
            src_page = str(payload.get("page_url") or payload.get("url") or "").strip()
            if src_page and src_page != direct_src:
                direct_hdrs["X-TurboIDM-Source-Page"] = src_page

            # Route sniffed HLS (.m3u8) / DASH (.mpd) streams into VideoDownloadWorker
            # so yt-dlp + FFmpeg merges all segments cleanly into a playable MP4!
            title = str(payload.get("title") or "video").strip()
            ext = str(payload.get("ext") or "mp4").strip().lstrip(".") or "mp4"
            suggested_name = sanitize_filename(
                str(payload.get("filename") or f"{title}.{ext}")
            )
            info_dlg = DownloadInfoDialog(
                url=direct_src,
                config=self.config,
                headers=direct_hdrs,
                suggested_filename=suggested_name,
                suggested_size=int(payload.get("filesize") or 0),
                is_video_stream=True,
                yt_format_id="bestvideo+bestaudio/best",
                yt_extract_audio=False,
                video_quality_label=str(payload.get("idm_label") or "HLS/DASH Stream"),
                pop_above_browser=True,
                parent=None,
            )
            if info_dlg.exec() != DownloadInfoDialog.DialogCode.Accepted:
                return
            item = info_dlg.build_download_item()
            start_now = info_dlg.chosen_action == DownloadInfoDialog.ACTION_START_NOW
            added = self.manager.add_download(item, start_now=start_now)
            if start_now and self.config.get("show_progress_dialog", True):
                self.show_progress_dialog(added.id, force_front=True)
            return

        title = str(payload.get("title") or "video").strip()
        ext = str(payload.get("ext") or "mp4").strip().lstrip(".")
        fmt_id = str(payload.get("format_id") or "bestvideo+bestaudio/best")
        is_audio = bool(payload.get("is_audio_only", False))
        filesize = int(payload.get("filesize") or 0)
        idm_label = str(payload.get("idm_label") or "")

        # Reuse cached direct CDN URLs + Chrome-sniffed local-GGC streams for INSTANT 8+ MB/s start!
        direct_v = str(payload.get("direct_url") or "")
        direct_a = str(payload.get("direct_audio_url") or "")
        v_exact = int(payload.get("video_exact_size") or 0)
        a_exact = int(payload.get("audio_exact_size") or 0)
        media_headers: Dict[str, str] = {}
        chrome_streams = payload.get("chrome_streams") if isinstance(payload.get("chrome_streams"), dict) else {}
        chrome_cookies = str(payload.get("chrome_cookies") or "")
        chrome_ua = str(payload.get("chrome_ua") or "")

        cached_info = get_cached_video_info(url)
        if cached_info:
            if chrome_streams or chrome_cookies or chrome_ua:
                apply_chrome_streams_to_info(cached_info, chrome_streams, chrome_cookies, chrome_ua)
            c_fmt = cached_info.find_format(fmt_id)
            if c_fmt:
                direct_v = c_fmt.direct_url or direct_v
                direct_a = c_fmt.direct_audio_url or direct_a
                v_exact = c_fmt.video_exact_size or v_exact
                a_exact = c_fmt.audio_exact_size or a_exact
                if filesize <= 0 and c_fmt.filesize > 0:
                    filesize = c_fmt.filesize
                media_headers = dict(c_fmt.http_headers or {})

        # Preserve Chrome session headers (Cookie, Referer, Origin, UA) for TeraBox & auth-protected streams!
        if is_terabox_url(url) or is_terabox_url(direct_v):
            if chrome_ua:
                media_headers.setdefault("User-Agent", chrome_ua)
            if chrome_cookies:
                media_headers.setdefault("Cookie", chrome_cookies)
            if payload.get("referer"):
                media_headers.setdefault("Referer", str(payload["referer"]))
            if payload.get("origin"):
                media_headers.setdefault("Origin", str(payload["origin"]))
            src_page = str(payload.get("page_url") or url).strip()
            if src_page:
                media_headers.setdefault("X-TurboIDM-Source-Page", src_page)

        # Also check fresh Chrome-sniffed GGC streams directly by itag even if cache missed
        if chrome_streams:
            parts = [p.strip() for p in fmt_id.split("+") if p.strip()]
            v_itag = parts[0] if parts else ""
            a_itag = parts[1] if len(parts) > 1 else ""
            matched_live = False
            if v_itag in chrome_streams and isinstance(chrome_streams[v_itag], dict):
                sn_u = str(chrome_streams[v_itag].get("url") or "")
                sn_c = int(chrome_streams[v_itag].get("clen") or 0)
                if sn_u.startswith("http") and sn_c > 0 and (
                    v_exact <= 0 or abs(v_exact - sn_c) <= max(65536, int(sn_c * 0.02))
                ):
                    direct_v = sn_u
                    v_exact = sn_c
                    matched_live = True
            if a_itag in chrome_streams and isinstance(chrome_streams[a_itag], dict):
                sn_u = str(chrome_streams[a_itag].get("url") or "")
                sn_c = int(chrome_streams[a_itag].get("clen") or 0)
                if sn_u.startswith("http") and sn_c > 0 and (
                    a_exact <= 0 or abs(a_exact - sn_c) <= max(65536, int(sn_c * 0.02))
                ):
                    direct_a = sn_u
                    a_exact = sn_c
                    matched_live = True
            if matched_live:
                if chrome_ua:
                    media_headers["User-Agent"] = chrome_ua
                if chrome_cookies:
                    media_headers["Cookie"] = chrome_cookies
                media_headers.setdefault("Origin", "https://www.youtube.com")
                media_headers.setdefault("Referer", "https://www.youtube.com/")

        suggested_name = sanitize_filename(f"{title}.{ext}")
        category = "Music" if is_audio else "Video"
        exact_total = (
            (v_exact + a_exact)
            if (v_exact > 0 and (not direct_a or a_exact > 0))
            else filesize
        )

        # Classic IDM default: ALWAYS show 'Download File Info' dialog ON TOP of Chrome first!
        # (Optional skip only if user explicitly enabled Skip File Info in Options / Extension popup)
        if "show_file_info" in payload:
            show_info = bool(payload["show_file_info"])
        else:
            show_info = bool(self.config.get("show_video_file_info", True))

        if not show_info:
            save_dir = self.config.get_save_dir_for_category(category)
            item = DownloadItem(
                url=url,
                filename=suggested_name,
                save_dir=save_dir,
                category=category,
                total_size=exact_total,
                resume_capable=True,
                num_connections=int(self.config.get("default_connections", 16)),
                description=idm_label,
                headers=media_headers,
                is_video_stream=True,
                yt_format_id=fmt_id,
                yt_extract_audio=is_audio,
                direct_video_url=direct_v,
                direct_audio_url=direct_a,
                video_exact_size=v_exact,
                audio_exact_size=a_exact,
                show_complete_dialog=bool(self.config.get("show_complete_dialog", True)),
                close_dialog_on_done=bool(self.config.get("auto_close_progress_dialog", True)),
            )
            added = self.manager.add_download(item, start_now=True)
            self.show_progress_dialog(added.id, force_front=True)
            return

        info_dlg = DownloadInfoDialog(
            url=url,
            config=self.config,
            headers=media_headers,
            suggested_filename=suggested_name,
            suggested_size=exact_total,
            is_video_stream=True,
            yt_format_id=fmt_id,
            yt_extract_audio=is_audio,
            video_quality_label=idm_label,
            direct_video_url=direct_v,
            direct_audio_url=direct_a,
            video_exact_size=v_exact,
            audio_exact_size=a_exact,
            pop_above_browser=True,
            parent=None,
        )
        if info_dlg.exec() != DownloadInfoDialog.DialogCode.Accepted:
            return
        item = info_dlg.build_download_item()
        start_now = info_dlg.chosen_action == DownloadInfoDialog.ACTION_START_NOW
        added = self.manager.add_download(item, start_now=start_now)
        if start_now and self.config.get("show_progress_dialog", True):
            self.show_progress_dialog(added.id, force_front=True)

    def _on_clipboard_changed(self) -> None:
        if not self.config.get("clipboard_monitor", True):
            return
        cb = QApplication.clipboard()
        if not cb:
            return
        text = cb.text().strip()
        if not text or text == self._last_clipboard_url or "\n" in text:
            return
        if not is_valid_url(text):
            return

        # Match configured downloadable file extensions
        path_part = text.split("?")[0].split("#")[0].lower()
        exts = self.config.get("clipboard_extensions", [])
        if any(path_part.endswith(f".{e.lstrip('.')}") for e in exts):
            self._last_clipboard_url = text
            self._restore_from_tray()
            self._open_download_info(url=text)

    # =========================================================================
    # Dialog Actions
    # =========================================================================

    def open_add_url_dialog(self) -> None:
        initial = ""
        cb = QApplication.clipboard()
        if cb:
            t = cb.text().strip()
            if is_valid_url(t) and "\n" not in t:
                initial = t

        dlg = EnterUrlDialog(initial_url=initial, parent=self)
        if dlg.exec() != EnterUrlDialog.DialogCode.Accepted:
            return
        data = dlg.get_result()
        self._open_download_info(
            url=data["url"],
            headers=data["headers"],
            auth_user=data["auth_user"],
            auth_pass=data["auth_pass"],
        )

    def _open_download_info(
        self,
        url: str,
        headers: Optional[Dict[str, str]] = None,
        auth_user: str = "",
        auth_pass: str = "",
        suggested_filename: str = "",
        suggested_size: int = 0,
        pop_above_browser: bool = False,
    ) -> None:
        # If user pasted a TeraBox share page URL directly into Add URL, open Video Grabber cleanly
        if is_terabox_url(url) and extract_terabox_surl(url) and not is_hls_like_url(url):
            self.open_video_grabber(initial_url=url, pop_above_browser=pop_above_browser)
            return

        # If URL is an HLS stream (e.g. `.m3u8` or TeraBox `/share/streaming`), route as Video Stream (.mp4)!
        is_hls = is_hls_like_url(url)
        if is_hls:
            base_n = (suggested_filename or "").strip()
            if not base_n or "." not in base_n or base_n.lower().endswith((".m3u8", ".bin")):
                stem = base_n.rsplit(".", 1)[0] if "." in base_n else (base_n or "Video_Stream")
                if stem.lower() in ("streaming", "playlist", "master", "index", "manifest"):
                    stem = "TeraBox_Video" if is_terabox_url(url) else "Video_Stream"
                suggested_filename = sanitize_filename(f"{stem}.mp4")

        info_dlg = DownloadInfoDialog(
            url=url,
            config=self.config,
            headers=headers,
            auth_user=auth_user,
            auth_pass=auth_pass,
            suggested_filename=suggested_filename,
            suggested_size=suggested_size,
            is_video_stream=is_hls,
            video_quality_label="HLS Video Stream" if is_hls else "",
            pop_above_browser=pop_above_browser,
            parent=None if pop_above_browser else self,
        )
        if info_dlg.exec() != DownloadInfoDialog.DialogCode.Accepted:
            return

        item = info_dlg.build_download_item()
        start_now = info_dlg.chosen_action == DownloadInfoDialog.ACTION_START_NOW
        added = self.manager.add_download(item, start_now=start_now)
        if start_now and self.config.get("show_progress_dialog", True):
            self.show_progress_dialog(added.id, force_front=pop_above_browser)

    def open_batch_dialog(self) -> None:
        dlg = BatchDownloadDialog(self.config, parent=self)
        if dlg.exec() != BatchDownloadDialog.DialogCode.Accepted:
            return
        items, start_now = dlg.build_items()
        for it in items:
            self.manager.add_download(it, start_now=start_now)
        QMessageBox.information(
            self,
            "Batch Download Added",
            f"Successfully added {len(items)} download(s).",
        )

    def open_video_grabber(self, initial_url: str = "", pop_above_browser: bool = False) -> None:
        if not initial_url:
            cb = QApplication.clipboard()
            if cb:
                t = cb.text().strip()
                if is_valid_url(t) and "\n" not in t:
                    initial_url = t
        dlg = VideoGrabberDialog(
            self.config,
            initial_url=initial_url,
            parent=None if pop_above_browser else self,
        )
        if pop_above_browser:
            bring_window_to_front(dlg)
        if dlg.exec() != VideoGrabberDialog.DialogCode.Accepted or not dlg.chosen_item:
            return
        added = self.manager.add_download(dlg.chosen_item, start_now=dlg.start_immediately)
        if dlg.start_immediately and self.config.get("show_progress_dialog", True):
            self.show_progress_dialog(added.id, force_front=pop_above_browser)

    def open_scheduler_dialog(self) -> None:
        dlg = SchedulerDialog(self.config, self.manager, parent=self)
        dlg.exec()

    def open_options_dialog(self, tab_index: int = 0) -> None:
        dlg = OptionsDialog(
            self.config,
            bridge_running=bool(self._bridge and self._bridge.running),
            parent=self,
        )
        if 0 <= tab_index < dlg.tabs.count():
            dlg.tabs.setCurrentIndex(tab_index)
        if dlg.exec() == OptionsDialog.DialogCode.Accepted:
            # Apply live config changes
            lim_on = bool(self.config.get("global_speed_limit_enabled", False))
            lim_kbps = int(self.config.get("global_speed_limit_kbps", 1024))
            self.manager.apply_global_speed_limit(lim_on, lim_kbps)
            self.tb_limiter.setChecked(lim_on)
            self.act_lim_toggle.setChecked(lim_on)
            self.act_clip_mon.setChecked(bool(self.config.get("clipboard_monitor", True)))
            self._start_or_restart_bridge()
            self._update_status_bar()

    def show_progress_dialog(self, download_id: str, force_front: bool = True) -> None:
        dlg = self._progress_dialogs.get(download_id)
        if dlg is None:
            dlg = DownloadProgressDialog(download_id, self.manager, parent=None)
            dlg.finished.connect(lambda _=0, did=download_id: self._progress_dialogs.pop(did, None))
            dlg.minimized_to_tray.connect(self._on_progress_minimized_to_tray)
            self._progress_dialogs[download_id] = dlg
        dlg.refresh()
        if force_front:
            bring_window_to_front(dlg)
        else:
            dlg.show()
            dlg.raise_()
            dlg.activateWindow()

    def _on_progress_minimized_to_tray(self, download_id: str) -> None:
        item = self.manager.get_item(download_id)
        if self.tray_icon and item:
            self.tray_icon.showMessage(
                "TurboIDM - Downloading in Background",
                f"{item.filename} ({item.progress_percent:.1f}%)\nClick the tray icon or double-click the item to restore.",
                QSystemTrayIcon.MessageIcon.Information,
                2500,
            )

    # =========================================================================
    # Table Filtering & Live Updates
    # =========================================================================

    def _item_matches_filter(self, item: DownloadItem) -> bool:
        scope, val = self._current_filter
        if scope == "all":
            return True
        if scope == "all_cat":
            return item.category == val
        if scope == "unfinished":
            return item.status != DownloadStatus.COMPLETE
        if scope == "unfinished_cat":
            return item.status != DownloadStatus.COMPLETE and item.category == val
        if scope == "finished":
            return item.status == DownloadStatus.COMPLETE
        if scope == "finished_cat":
            return item.status == DownloadStatus.COMPLETE and item.category == val
        if scope == "queues_all":
            return bool(item.queue_name)
        if scope == "queue":
            return item.queue_name == val
        return True

    def _on_category_selected(self, current: QTreeWidgetItem, previous: QTreeWidgetItem) -> None:
        if not current:
            return
        data = current.data(0, Qt.ItemDataRole.UserRole)
        if data:
            self._current_filter = data
            self._rebuild_table()

    def _rebuild_table(self) -> None:
        selected_ids = set(self._get_selected_ids())
        self.table.setRowCount(0)
        self._row_by_id.clear()

        visible_items = [it for it in self.manager.get_all_items() if self._item_matches_filter(it)]
        self.table.setRowCount(len(visible_items))
        for row, item in enumerate(visible_items):
            self._row_by_id[item.id] = row
            self._populate_row(row, item)
            if item.id in selected_ids:
                self.table.selectRow(row)

        self._update_toolbar_buttons()
        self._update_status_bar()

    def _populate_row(self, row: int, item: DownloadItem) -> None:
        # 0: File Name + Icon
        c_name = QTableWidgetItem(get_file_type_icon(item.category, 24), item.filename)
        c_name.setData(Qt.ItemDataRole.UserRole, item.id)
        c_name.setToolTip(f"{item.full_path}\n{item.url}")

        # 1: Queue code
        c_q = QTableWidgetItem(item.queue_code)
        c_q.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

        # 2: Size
        size_str = format_bytes(item.total_size) if item.total_size > 0 else (
            format_bytes(item.downloaded_size) if item.downloaded_size > 0 else "Unknown"
        )
        c_size = QTableWidgetItem(size_str)
        c_size.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        # 3: Status
        c_status = QTableWidgetItem(item.status_display)
        if item.status == DownloadStatus.COMPLETE:
            c_status.setForeground(QColor("#1A8718"))
        elif item.status in (DownloadStatus.DOWNLOADING, DownloadStatus.CONNECTING):
            c_status.setForeground(QColor("#1261B8"))
        elif item.status == DownloadStatus.REBUILDING:
            c_status.setForeground(QColor("#B86B00"))
        elif item.status == DownloadStatus.ERROR:
            c_status.setForeground(QColor("#C41E18"))
        elif item.status == DownloadStatus.QUEUED:
            c_status.setForeground(QColor("#4850B5"))
        else:
            c_status.setForeground(QColor("#526170"))

        # 4: Time left
        eta_str = format_eta(item.eta_seconds) if item.status == DownloadStatus.DOWNLOADING else ""
        c_eta = QTableWidgetItem(eta_str)

        # 5: Transfer rate
        spd_str = format_speed(item.speed) if item.status == DownloadStatus.DOWNLOADING else ""
        c_spd = QTableWidgetItem(spd_str)
        c_spd.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        # 6: Last Try Date
        c_date = QTableWidgetItem(format_timestamp(item.last_try_at))

        # 7: Description
        c_desc = QTableWidgetItem(item.description or item.url)

        cells = [c_name, c_q, c_size, c_status, c_eta, c_spd, c_date, c_desc]
        for col, cell in enumerate(cells):
            self.table.setItem(row, col, cell)

    def _on_item_added(self, download_id: str) -> None:
        self._rebuild_table()

    def _on_item_removed(self, download_id: str) -> None:
        dlg = self._progress_dialogs.pop(download_id, None)
        if dlg:
            dlg.close()
        self._rebuild_table()

    def _on_item_updated(self, download_id: str) -> None:
        item = self.manager.get_item(download_id)
        if not item:
            return
        row = self._row_by_id.get(download_id)
        if row is not None and row < self.table.rowCount():
            self._populate_row(row, item)
        elif self._item_matches_filter(item):
            self._rebuild_table()

        dlg = self._progress_dialogs.get(download_id)
        if dlg:
            dlg.refresh()

    def _on_item_completed(self, download_id: str) -> None:
        item = self.manager.get_item(download_id)
        if not item:
            return
        self._rebuild_table()

        dlg = self._progress_dialogs.get(download_id)
        if dlg:
            dlg.refresh()
            if item.close_dialog_on_done:
                dlg.schedule_auto_close()

        if self.tray_icon:
            self.tray_icon.showMessage(
                "Download Complete - TurboIDM",
                f"{item.filename} ({format_bytes(item.total_size)})",
                QSystemTrayIcon.MessageIcon.Information,
                4000,
            )

        if item.open_file_on_done:
            open_file_os(item.full_path)
        elif item.open_folder_on_done:
            open_folder_os(item.full_path)
        elif item.show_complete_dialog:
            cdlg = DownloadCompleteDialog(item, parent=self)
            cdlg.show()

    def _on_item_error(self, download_id: str, error_msg: str) -> None:
        self._on_item_updated(download_id)

    def _on_global_speed_changed(self, total_bps: float, active_count: int) -> None:
        self.sb_active.setText(f"Active: {active_count}")
        self.sb_speed.setText(f"Speed: {format_speed(total_bps)}")

    def _on_scheduled_queue_start(self, queue_name: str) -> None:
        self.manager.start_queue(queue_name)

    def _on_scheduled_queue_stop(self, queue_name: str) -> None:
        self.manager.stop_queue(queue_name)

    def _on_queue_finished(self, queue_name: str) -> None:
        sched = self.config.get_schedule(queue_name)
        if self.tray_icon:
            self.tray_icon.showMessage(
                "Queue Finished - TurboIDM",
                f"All downloads in '{queue_name}' have completed.",
                QSystemTrayIcon.MessageIcon.Information,
                4000,
            )
        if sched.shutdown_when_done:
            QueueScheduler.execute_system_shutdown()
        elif sched.exit_when_done:
            self._quit_application()

    # =========================================================================
    # Selection, Toolbar, Context Menus
    # =========================================================================

    def _get_selected_ids(self) -> List[str]:
        rows = sorted({idx.row() for idx in self.table.selectedIndexes()})
        ids: List[str] = []
        for r in rows:
            cell = self.table.item(r, 0)
            if cell:
                did = cell.data(Qt.ItemDataRole.UserRole)
                if did:
                    ids.append(did)
        return ids

    def _update_toolbar_buttons(self) -> None:
        has_sel = bool(self._get_selected_ids())
        self.tb_resume.setEnabled(has_sel)
        self.tb_stop.setEnabled(has_sel)
        self.tb_delete.setEnabled(has_sel)

    def _update_status_bar(self) -> None:
        total = len(self.manager.items)
        shown = self.table.rowCount()
        self.sb_count.setText(f"Showing {shown} of {total} downloads")
        self.sb_active.setText(f"Active: {self.manager.get_active_count()}")
        self.sb_speed.setText(f"Speed: {format_speed(self.manager.get_total_speed())}")

        if self.config.get("global_speed_limit_enabled", False):
            kbps = int(self.config.get("global_speed_limit_kbps", 1024))
            self.sb_limiter.setText(f"Limiter: {kbps} KB/s")
            self.sb_limiter.setStyleSheet("color: #C41E18; font-weight: 600;")
        else:
            self.sb_limiter.setText("Limiter: OFF")
            self.sb_limiter.setStyleSheet("")

        clip_on = bool(self.config.get("clipboard_monitor", True))
        self.sb_clip.setText("Clipboard: ON" if clip_on else "Clipboard: OFF")

    def _resume_selected(self) -> None:
        for did in self._get_selected_ids():
            item = self.manager.get_item(did)
            if item and item.status != DownloadStatus.COMPLETE:
                self.manager.start_download(did)
                if self.config.get("show_progress_dialog", True):
                    self.show_progress_dialog(did)

    def _pause_selected(self) -> None:
        for did in self._get_selected_ids():
            self.manager.pause_download(did)

    def _redownload_selected(self) -> None:
        ids = self._get_selected_ids()
        if not ids:
            return
        reply = QMessageBox.question(
            self,
            "Redownload from Start",
            f"Restart {len(ids)} selected download(s) from the beginning?",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        for did in ids:
            self.manager.redownload(did)
            if self.config.get("show_progress_dialog", True):
                self.show_progress_dialog(did)

    def _delete_selected(self, delete_disk: bool = False) -> None:
        ids = self._get_selected_ids()
        if not ids:
            return
        msg = (
            f"Delete {len(ids)} selected download(s) AND permanently remove files from disk?"
            if delete_disk
            else f"Remove {len(ids)} selected download(s) from the list?"
        )
        reply = QMessageBox.question(self, "Confirm Delete", msg)
        if reply != QMessageBox.StandardButton.Yes:
            return
        for did in ids:
            self.manager.remove_download(did, delete_file=delete_disk)

    def _delete_all_completed(self) -> None:
        reply = QMessageBox.question(
            self,
            "Delete Completed",
            "Remove all completed downloads from the list?\n(Downloaded files on disk will NOT be deleted.)",
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.manager.remove_completed()

    def _open_selected_file(self) -> None:
        ids = self._get_selected_ids()
        if not ids:
            return
        item = self.manager.get_item(ids[0])
        if item:
            if not open_file_os(item.full_path):
                QMessageBox.warning(self, "File Not Found", f"File does not exist:\n{item.full_path}")

    def _open_selected_folder(self) -> None:
        ids = self._get_selected_ids()
        if not ids:
            return
        item = self.manager.get_item(ids[0])
        if item:
            open_folder_os(item.full_path)

    def _show_selected_progress(self) -> None:
        ids = self._get_selected_ids()
        if ids:
            self.show_progress_dialog(ids[0])

    def _show_selected_properties(self) -> None:
        ids = self._get_selected_ids()
        if not ids:
            return
        item = self.manager.get_item(ids[0])
        if item:
            dlg = PropertiesDialog(item, on_save=self.manager.db.upsert, parent=self)
            if dlg.exec() == PropertiesDialog.DialogCode.Accepted:
                self._rebuild_table()

    def _on_table_double_click(self, row: int, col: int) -> None:
        cell = self.table.item(row, 0)
        if not cell:
            return
        did = cell.data(Qt.ItemDataRole.UserRole)
        item = self.manager.get_item(did)
        if not item:
            return
        if item.status == DownloadStatus.COMPLETE:
            open_file_os(item.full_path)
        elif item.status in (DownloadStatus.DOWNLOADING, DownloadStatus.CONNECTING, DownloadStatus.REBUILDING):
            self.show_progress_dialog(did)
        else:
            self.manager.start_download(did)
            self.show_progress_dialog(did)

    def _on_table_context_menu(self, pos) -> None:
        ids = self._get_selected_ids()
        if not ids:
            return
        item = self.manager.get_item(ids[0])
        if not item:
            return

        menu = QMenu(self)
        if item.status == DownloadStatus.COMPLETE:
            menu.addAction("Open", self._open_selected_file)
            menu.addAction("Open Folder", self._open_selected_folder)
            menu.addSeparator()
        else:
            menu.addAction(get_toolbar_icon("resume"), "Resume Download", self._resume_selected)
            menu.addAction(
                "Force Start Now (Bypass Queue Limit)",
                lambda: [self.manager.start_download(i, force=True) for i in ids],
            )
            menu.addAction(get_toolbar_icon("stop"), "Stop / Pause Download", self._pause_selected)
            menu.addAction("Show Progress Dialog", self._show_selected_progress)
            menu.addAction("Open Folder", self._open_selected_folder)
            menu.addSeparator()

        menu.addAction("Redownload from Start", self._redownload_selected)

        q_menu = menu.addMenu("Move to Queue")
        for qname in DEFAULT_QUEUES:
            q_menu.addAction(
                qname,
                lambda _=False, q=qname: [self.manager.set_item_queue(i, q) for i in ids],
            )
        q_menu.addSeparator()
        q_menu.addAction(
            "Remove from Queue",
            lambda: [self.manager.set_item_queue(i, "") for i in ids],
        )

        menu.addAction("Copy URL", lambda: QApplication.clipboard().setText(item.url))
        menu.addSeparator()
        menu.addAction(get_toolbar_icon("delete"), "Remove from List", lambda: self._delete_selected(False))
        menu.addAction("Delete File from Disk", lambda: self._delete_selected(True))
        menu.addSeparator()
        menu.addAction("Properties...", self._show_selected_properties)
        menu.exec(self.table.viewport().mapToGlobal(pos))

    def _on_category_context_menu(self, pos) -> None:
        node = self.cat_tree.itemAt(pos)
        if not node:
            return
        data = node.data(0, Qt.ItemDataRole.UserRole)
        if not data:
            return
        scope, val = data
        if scope == "queue":
            menu = QMenu(self)
            menu.addAction(get_toolbar_icon("start_queue"), f"Start '{val}'", lambda: self.manager.start_queue(val))
            menu.addAction(get_toolbar_icon("stop_queue"), f"Stop '{val}'", lambda: self.manager.stop_queue(val))
            menu.addAction(get_toolbar_icon("scheduler"), "Edit Schedule...", self.open_scheduler_dialog)
            menu.exec(self.cat_tree.viewport().mapToGlobal(pos))

    def _start_active_queue(self) -> None:
        scope, val = self._current_filter
        qname = val if scope == "queue" else "Main Download Queue"
        self.manager.start_queue(qname)

    def _stop_active_queue(self) -> None:
        scope, val = self._current_filter
        qname = val if scope == "queue" else "Main Download Queue"
        self.manager.stop_queue(qname)

    def _toggle_global_speed_limiter(self, checked: bool) -> None:
        kbps = int(self.config.get("global_speed_limit_kbps", 1024))
        self.manager.apply_global_speed_limit(checked, kbps)
        self.tb_limiter.setChecked(checked)
        self.act_lim_toggle.setChecked(checked)
        self._update_status_bar()

    def _prompt_global_speed_limit(self) -> None:
        cur = int(self.config.get("global_speed_limit_kbps", 1024))
        val, ok = QInputDialog.getInt(
            self,
            "Global Speed Limiter",
            "Maximum combined download speed (KB/sec):",
            cur,
            10,
            1000000,
            50,
        )
        if ok:
            self.manager.apply_global_speed_limit(True, val)
            self.tb_limiter.setChecked(True)
            self.act_lim_toggle.setChecked(True)
            self._update_status_bar()

    def _toggle_clipboard_monitor(self, checked: bool) -> None:
        self.config.set("clipboard_monitor", checked)
        self.config.save()
        self._update_status_bar()

    def _import_urls_txt(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Import URLs from Text File", "", "Text Files (*.txt);;All Files (*)"
        )
        if not path:
            return
        with open(path, "r", encoding="utf-8", errors="ignore") as fh:
            urls = [line.strip() for line in fh if is_valid_url(line.strip())]
        for u in urls:
            fname = os.path.basename(u.split("?")[0]) or "imported_file.bin"
            cat = self.config.detect_category(fname)
            self.manager.add_download(
                DownloadItem(
                    url=u,
                    filename=fname,
                    save_dir=self.config.get_save_dir_for_category(cat),
                    category=cat,
                    num_connections=int(self.config.get("default_connections", 16)),
                    queue_name="Main Download Queue",
                ),
                start_now=False,
            )
        QMessageBox.information(self, "Import Complete", f"Imported {len(urls)} URL(s) into Main Download Queue.")

    def _export_urls_txt(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Export URLs to Text File", "downloads_urls.txt", "Text Files (*.txt)"
        )
        if not path:
            return
        items = self.manager.get_all_items()
        with open(path, "w", encoding="utf-8") as fh:
            for it in items:
                fh.write(it.url + "\n")
        QMessageBox.information(self, "Export Complete", f"Exported {len(items)} URL(s) to {path}.")

    def _run_first_time_extension_setup(self) -> None:
        """Triggered automatically right after installation / on first launch."""
        from core.extension_installer import launch_browser_extension_setup

        port = int(self.config.get("browser_bridge_port", 9614))
        _ok, ext_dir, _browser = launch_browser_extension_setup(port=port, open_folder=False)
        cb = QApplication.clipboard()
        if cb:
            cb.setText(str(ext_dir))
        self.open_extension_setup_dialog()

    def open_extension_setup_dialog(self) -> None:
        dlg = ExtensionSetupDialog(self.config, parent=self)
        dlg.exec()

    def _show_about(self) -> None:
        QMessageBox.about(
            self,
            f"About {APP_NAME}",
            f"<h3>{APP_TITLE}</h3>"
            f"<p>Version {APP_VERSION} &nbsp;|&nbsp; Publisher: <b>{APP_PUBLISHER}</b></p>"
            f"<p style='color:#4E6075;'>{APP_COPYRIGHT}</p>"
            "<p>A Classic Internet Download Manager (IDM) desktop clone built with Python &amp; PyQt6.</p>"
            "<ul>"
            "<li>Up to 32-part dynamic multi-segment HTTP/HTTPS acceleration</li>"
            "<li>Byte-accurate Pause &amp; Resume persisted across restarts</li>"
            "<li>Live Global &amp; Per-Download Token-Bucket Speed Limiter</li>"
            "<li>Queue Scheduler, Wildcard Batch Grabber &amp; Video Grabber (yt-dlp)</li>"
            "<li>Chrome / Edge / Brave Browser Integration Extension</li>"
            "</ul>",
        )

    # =========================================================================
    # Tray & Lifecycle
    # =========================================================================

    def _on_tray_activated(self, reason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            # If any active download progress window was minimized to tray, bring it back first!
            hidden_active = [
                dlg
                for did, dlg in self._progress_dialogs.items()
                if not dlg.isVisible()
                and (it := self.manager.get_item(did)) is not None
                and it.status in (
                    DownloadStatus.DOWNLOADING,
                    DownloadStatus.CONNECTING,
                    DownloadStatus.REBUILDING,
                )
            ]
            if hidden_active:
                for dlg in hidden_active:
                    bring_window_to_front(dlg)
                return
            self._restore_from_tray()

    def _restore_from_tray(self) -> None:
        bring_window_to_front(self)

    def _quit_application(self) -> None:
        self._force_quit = True
        self.close()

    def closeEvent(self, event) -> None:
        if (
            not self._force_quit
            and self.tray_icon
            and self.config.get("minimize_to_tray", True)
        ):
            self.hide()
            self.tray_icon.showMessage(
                APP_NAME,
                "TurboIDM is still running in the system tray for browser & clipboard capture.",
                QSystemTrayIcon.MessageIcon.Information,
                2500,
            )
            event.ignore()
            return

        # Clean shutdown
        if self._bridge:
            self._bridge.stop()
        for dlg in list(self._progress_dialogs.values()):
            dlg.close()
        self.manager.shutdown()
        if self.tray_icon:
            self.tray_icon.hide()
        event.accept()
        QApplication.quit()
