"""Classic IDM 'Download Complete' popup dialog."""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
)

from core.models import DownloadItem
from core.utils import format_bytes, open_file_os, open_folder_os
from ui.icons import get_app_icon, get_file_type_icon


class DownloadCompleteDialog(QDialog):
    """Exact replica of Classic IDM's Download Complete popup."""

    def __init__(self, item: DownloadItem, parent=None) -> None:
        super().__init__(parent)
        self.item = item
        self.setWindowTitle("Download complete")
        self.setWindowIcon(get_app_icon())
        self.setMinimumWidth(520)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 12)
        root.setSpacing(10)

        # Classic green-blue banner
        banner = QFrame()
        banner.setStyleSheet(
            "QFrame { background: qlineargradient(x1:0, y1:0, x2:1, y2:0, "
            "stop:0 #1B7A23, stop:1 #34A83B); border-bottom: 2px solid #145C1A; }"
        )
        b_lay = QHBoxLayout(banner)
        b_lay.setContentsMargins(14, 10, 14, 10)
        icon_lbl = QLabel()
        icon_lbl.setPixmap(get_file_type_icon(item.category, 48).pixmap(40, 40))
        icon_lbl.setStyleSheet("border: none; background: transparent;")
        b_lay.addWidget(icon_lbl)

        txt_col = QVBoxLayout()
        t_lbl = QLabel("Download Complete!")
        t_lbl.setStyleSheet("color: #FFFFFF; font-size: 11pt; font-weight: 700; background: transparent;")
        s_lbl = QLabel(f"{item.filename}  ({format_bytes(item.total_size)})")
        s_lbl.setStyleSheet("color: #E2FFE5; font-size: 8.5pt; background: transparent;")
        txt_col.addWidget(t_lbl)
        txt_col.addWidget(s_lbl)
        b_lay.addLayout(txt_col)
        b_lay.addStretch()
        root.addWidget(banner)

        # Details
        form = QFormLayout()
        form.setContentsMargins(14, 4, 14, 4)
        form.setSpacing(8)

        url_edit = QLineEdit(item.url)
        url_edit.setReadOnly(True)
        path_edit = QLineEdit(item.full_path)
        path_edit.setReadOnly(True)

        form.addRow("Address:", url_edit)
        form.addRow("Saved as:", path_edit)
        form.addRow("File size:", QLabel(format_bytes(item.total_size)))
        root.addLayout(form)

        # Classic buttons: Open | Open Folder | Close
        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(14, 6, 14, 0)
        open_btn = QPushButton("Open")
        open_btn.setObjectName("PrimaryButton")
        open_btn.setMinimumWidth(95)
        folder_btn = QPushButton("Open Folder")
        folder_btn.setMinimumWidth(110)
        close_btn = QPushButton("Close")
        close_btn.setDefault(True)
        close_btn.setMinimumWidth(90)

        btn_row.addWidget(open_btn)
        btn_row.addWidget(folder_btn)
        btn_row.addStretch()
        btn_row.addWidget(close_btn)
        root.addLayout(btn_row)

        open_btn.clicked.connect(self._open_file)
        folder_btn.clicked.connect(self._open_folder)
        close_btn.clicked.connect(self.accept)

    def _open_file(self) -> None:
        open_file_os(self.item.full_path)
        self.accept()

    def _open_folder(self) -> None:
        open_folder_os(self.item.full_path)
        self.accept()
