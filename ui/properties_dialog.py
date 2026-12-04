"""Classic IDM File Properties & SHA-256 Checksum Verifier dialog."""

from __future__ import annotations

import os

from PyQt6.QtCore import QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
)

from core.models import DownloadItem
from core.utils import compute_sha256, format_bytes, format_timestamp, open_folder_os
from ui.icons import get_app_icon, get_file_type_icon


class _HashWorker(QThread):
    done = pyqtSignal(str)

    def __init__(self, filepath: str) -> None:
        super().__init__()
        self.filepath = filepath

    def run(self) -> None:
        try:
            self.done.emit(compute_sha256(self.filepath))
        except Exception as exc:
            self.done.emit(f"Error: {exc}")


class PropertiesDialog(QDialog):
    """Displays and edits metadata + verifies SHA-256 hash of a DownloadItem."""

    def __init__(self, item: DownloadItem, on_save=None, parent=None) -> None:
        super().__init__(parent)
        self.item = item
        self.on_save = on_save
        self._hash_worker = None

        self.setWindowTitle(f"Properties - {item.filename}")
        self.setWindowIcon(get_app_icon())
        self.setMinimumWidth(540)

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(10)

        # Header with file icon
        top = QHBoxLayout()
        ic = QLabel()
        ic.setPixmap(get_file_type_icon(item.category, 48).pixmap(42, 42))
        top.addWidget(ic)
        title_lbl = QLabel(f"<b>{item.filename}</b><br><span style='color:#4A5C6E'>{item.category} • {format_bytes(item.total_size)}</span>")
        top.addWidget(title_lbl, 1)
        root.addLayout(top)

        form = QFormLayout()
        form.setSpacing(7)

        self.url_edit = QLineEdit(item.url)
        self.path_edit = QLineEdit(item.full_path)
        self.path_edit.setReadOnly(True)
        self.desc_edit = QLineEdit(item.description)

        form.addRow("Address:", self.url_edit)
        form.addRow("Save to:", self.path_edit)
        form.addRow("Status:", QLabel(item.status_display))
        form.addRow("Size:", QLabel(f"{format_bytes(item.downloaded_size)} / {format_bytes(item.total_size)}"))
        form.addRow("Resume capable:", QLabel("Yes" if item.resume_capable else "No"))
        form.addRow("Connections:", QLabel(str(item.num_connections)))
        form.addRow("Queue:", QLabel(item.queue_name or "(None)"))
        form.addRow("Last Try Date:", QLabel(format_timestamp(item.last_try_at)))
        form.addRow("Description:", self.desc_edit)
        root.addLayout(form)

        # SHA-256 Checksum Verifier Group
        hash_box = QGroupBox("File Integrity (SHA-256 Checksum)")
        h_lay = QVBoxLayout(hash_box)
        h_row = QHBoxLayout()
        self.hash_edit = QLineEdit(item.checksum_sha256)
        self.hash_edit.setReadOnly(True)
        self.hash_edit.setPlaceholderText("Click 'Calculate SHA-256' to verify file integrity")
        self.calc_btn = QPushButton("Calculate SHA-256")
        self.calc_btn.setEnabled(os.path.isfile(item.full_path))
        h_row.addWidget(self.hash_edit)
        h_row.addWidget(self.calc_btn)
        h_lay.addLayout(h_row)
        root.addWidget(hash_box)

        # Buttons
        btn_row = QHBoxLayout()
        open_folder_btn = QPushButton("Open Folder")
        open_folder_btn.clicked.connect(lambda: open_folder_os(item.full_path))
        ok_btn = QPushButton("OK")
        ok_btn.setObjectName("BlueButton")
        ok_btn.setDefault(True)
        cancel_btn = QPushButton("Cancel")
        btn_row.addWidget(open_folder_btn)
        btn_row.addStretch()
        btn_row.addWidget(ok_btn)
        btn_row.addWidget(cancel_btn)
        root.addLayout(btn_row)

        self.calc_btn.clicked.connect(self._compute_hash)
        ok_btn.clicked.connect(self._save_and_close)
        cancel_btn.clicked.connect(self.reject)

    def _compute_hash(self) -> None:
        self.calc_btn.setEnabled(False)
        self.hash_edit.setText("Computing SHA-256...")
        self._hash_worker = _HashWorker(self.item.full_path)
        self._hash_worker.done.connect(self._on_hash_done)
        self._hash_worker.start()

    def _on_hash_done(self, digest: str) -> None:
        self.hash_edit.setText(digest)
        self.calc_btn.setEnabled(True)
        if not digest.startswith("Error:"):
            self.item.checksum_sha256 = digest
            if self.on_save:
                self.on_save(self.item)

    def _save_and_close(self) -> None:
        self.item.url = self.url_edit.text().strip() or self.item.url
        self.item.description = self.desc_edit.text().strip()
        if self.on_save:
            self.on_save(self.item)
        self.accept()
