"""Classic IDM Scheduler & Queue Management Dialog."""

from __future__ import annotations

from PyQt6.QtCore import Qt, QTime
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from core.config import AppConfig
from core.download_manager import DownloadManager
from core.models import DEFAULT_QUEUES, DownloadStatus, QueueSchedule
from core.utils import format_bytes
from ui.icons import get_app_icon


class SchedulerDialog(QDialog):
    """Exact Classic IDM Scheduler dialog with Schedule & Queue Files tabs."""

    def __init__(self, config: AppConfig, manager: DownloadManager, parent=None) -> None:
        super().__init__(parent)
        self.config = config
        self.manager = manager

        self.setWindowTitle("Scheduler")
        self.setWindowIcon(get_app_icon())
        self.setMinimumSize(560, 440)

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        # Top Queue selector (just like IDM left/top queue picker!)
        top_row = QHBoxLayout()
        top_row.addWidget(QLabel("Queue:"))
        self.queue_combo = QComboBox()
        self.queue_combo.addItems(DEFAULT_QUEUES)
        self.queue_combo.setMinimumWidth(220)
        top_row.addWidget(self.queue_combo)
        top_row.addStretch()
        self.queue_status_lbl = QLabel("Idle")
        self.queue_status_lbl.setStyleSheet("color: #2B578C; font-weight: 600;")
        top_row.addWidget(self.queue_status_lbl)
        root.addLayout(top_row)

        # Tabs: Schedule | Files in the queue
        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        # --- TAB 1: Schedule ---
        sched_tab = QWidget()
        s_lay = QVBoxLayout(sched_tab)
        s_lay.setContentsMargins(12, 10, 12, 10)
        s_lay.setSpacing(10)

        time_box = QGroupBox("Download Start / Stop Schedule")
        tb_lay = QVBoxLayout(time_box)
        tb_lay.setSpacing(8)

        start_row = QHBoxLayout()
        self.start_chk = QCheckBox("Start download at:")
        self.start_time = QTimeEdit(QTime(2, 0))
        self.start_time.setDisplayFormat("HH:mm")
        self.daily_chk = QCheckBox("Repeat daily")
        start_row.addWidget(self.start_chk)
        start_row.addWidget(self.start_time)
        start_row.addSpacing(16)
        start_row.addWidget(self.daily_chk)
        start_row.addStretch()
        tb_lay.addLayout(start_row)

        stop_row = QHBoxLayout()
        self.stop_chk = QCheckBox("Stop download at: ")
        self.stop_time = QTimeEdit(QTime(6, 0))
        self.stop_time.setDisplayFormat("HH:mm")
        stop_row.addWidget(self.stop_chk)
        stop_row.addWidget(self.stop_time)
        stop_row.addStretch()
        tb_lay.addLayout(stop_row)

        s_lay.addWidget(time_box)

        # Concurrency & Post-queue actions
        opt_box = QGroupBox("Queue Processing && Completion Actions")
        ob_lay = QVBoxLayout(opt_box)
        ob_lay.setSpacing(8)

        conc_row = QHBoxLayout()
        conc_row.addWidget(QLabel("Download at the same time:"))
        self.max_conc_spin = QSpinBox()
        self.max_conc_spin.setRange(1, 16)
        self.max_conc_spin.setValue(4)
        self.max_conc_spin.setSuffix(" files")
        conc_row.addWidget(self.max_conc_spin)
        conc_row.addStretch()
        ob_lay.addLayout(conc_row)

        self.exit_done_chk = QCheckBox("Exit TurboIDM when queue completes")
        self.shutdown_done_chk = QCheckBox("Turn off computer when queue completes")
        ob_lay.addWidget(self.exit_done_chk)
        ob_lay.addWidget(self.shutdown_done_chk)

        s_lay.addWidget(opt_box)
        s_lay.addStretch()
        self.tabs.addTab(sched_tab, "Schedule")

        # --- TAB 2: Files in the queue ---
        files_tab = QWidget()
        f_lay = QVBoxLayout(files_tab)
        f_lay.setContentsMargins(12, 10, 12, 10)
        f_lay.setSpacing(8)

        f_lay.addWidget(QLabel("Downloads currently assigned to this queue:"))
        self.files_list = QListWidget()
        f_lay.addWidget(self.files_list, 1)

        fl_btns = QHBoxLayout()
        self.remove_q_btn = QPushButton("Remove from Queue")
        self.refresh_q_btn = QPushButton("Refresh")
        fl_btns.addWidget(self.remove_q_btn)
        fl_btns.addStretch()
        fl_btns.addWidget(self.refresh_q_btn)
        f_lay.addLayout(fl_btns)

        self.tabs.addTab(files_tab, "Files in the queue")

        # Bottom IDM Scheduler Buttons: Start Now | Stop | Apply | Close
        btn_row = QHBoxLayout()
        self.start_now_btn = QPushButton("Start Now")
        self.start_now_btn.setObjectName("PrimaryButton")
        self.start_now_btn.setMinimumWidth(95)
        self.stop_now_btn = QPushButton("Stop")
        self.stop_now_btn.setMinimumWidth(80)
        self.apply_btn = QPushButton("Apply")
        self.apply_btn.setObjectName("BlueButton")
        self.apply_btn.setMinimumWidth(85)
        self.close_btn = QPushButton("Close")
        self.close_btn.setMinimumWidth(85)

        btn_row.addWidget(self.start_now_btn)
        btn_row.addWidget(self.stop_now_btn)
        btn_row.addStretch()
        btn_row.addWidget(self.apply_btn)
        btn_row.addWidget(self.close_btn)
        root.addLayout(btn_row)

        # Signals
        self.queue_combo.currentTextChanged.connect(self._load_queue)
        self.start_chk.toggled.connect(self.start_time.setEnabled)
        self.stop_chk.toggled.connect(self.stop_time.setEnabled)
        self.remove_q_btn.clicked.connect(self._remove_selected_from_queue)
        self.refresh_q_btn.clicked.connect(self._refresh_files_list)
        self.start_now_btn.clicked.connect(self._start_queue_now)
        self.stop_now_btn.clicked.connect(self._stop_queue_now)
        self.apply_btn.clicked.connect(self._save_current_schedule)
        self.close_btn.clicked.connect(self.accept)

        self._load_queue(self.queue_combo.currentText())

    def _load_queue(self, queue_name: str) -> None:
        sched = self.config.get_schedule(queue_name)
        self.start_chk.setChecked(sched.start_enabled)
        self.start_time.setEnabled(sched.start_enabled)
        sh, sm = (int(x) for x in sched.start_time.split(":"))
        self.start_time.setTime(QTime(sh, sm))

        self.stop_chk.setChecked(sched.stop_enabled)
        self.stop_time.setEnabled(sched.stop_enabled)
        eh, em = (int(x) for x in sched.stop_time.split(":"))
        self.stop_time.setTime(QTime(eh, em))

        self.daily_chk.setChecked(sched.daily_repeat)
        self.max_conc_spin.setValue(sched.max_concurrent)
        self.exit_done_chk.setChecked(sched.exit_when_done)
        self.shutdown_done_chk.setChecked(sched.shutdown_when_done)

        running = queue_name in self.manager.active_queues
        self.queue_status_lbl.setText("Running" if running else "Idle")
        self.queue_status_lbl.setStyleSheet(
            "color: #1A8718; font-weight: 700;" if running else "color: #526273; font-weight: 600;"
        )
        self._refresh_files_list()

    def _refresh_files_list(self) -> None:
        qname = self.queue_combo.currentText()
        self.files_list.clear()
        for item in self.manager.get_all_items():
            if item.queue_name == qname and item.status != DownloadStatus.COMPLETE:
                text = f"{item.filename}  —  {format_bytes(item.total_size)}  [{item.status_display}]"
                li = QListWidgetItem(text)
                li.setData(Qt.ItemDataRole.UserRole, item.id)
                self.files_list.addItem(li)

    def _remove_selected_from_queue(self) -> None:
        cur = self.files_list.currentItem()
        if not cur:
            return
        did = cur.data(Qt.ItemDataRole.UserRole)
        self.manager.set_item_queue(did, "")
        self._refresh_files_list()

    def _save_current_schedule(self) -> None:
        qname = self.queue_combo.currentText()
        sched = QueueSchedule(
            queue_name=qname,
            max_concurrent=self.max_conc_spin.value(),
            start_enabled=self.start_chk.isChecked(),
            start_time=self.start_time.time().toString("HH:mm"),
            stop_enabled=self.stop_chk.isChecked(),
            stop_time=self.stop_time.time().toString("HH:mm"),
            daily_repeat=self.daily_chk.isChecked(),
            exit_when_done=self.exit_done_chk.isChecked(),
            shutdown_when_done=self.shutdown_done_chk.isChecked(),
        )
        self.config.save_schedule(sched)

    def _start_queue_now(self) -> None:
        self._save_current_schedule()
        qname = self.queue_combo.currentText()
        self.manager.start_queue(qname)
        self._load_queue(qname)

    def _stop_queue_now(self) -> None:
        qname = self.queue_combo.currentText()
        self.manager.stop_queue(qname)
        self._load_queue(qname)
