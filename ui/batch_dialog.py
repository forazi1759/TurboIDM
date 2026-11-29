"""Classic IDM Add Batch Download dialog (Wildcard * expansion & multi-URL list)."""

from __future__ import annotations

import os
from typing import List

from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from core.config import AppConfig
from core.models import DEFAULT_QUEUES, DownloadItem
from core.utils import is_valid_url, sanitize_filename
from ui.icons import get_app_icon


class BatchDownloadDialog(QDialog):
    """Exact Classic IDM Batch Download Grabber (numbers/letters wildcard + URL list)."""

    def __init__(self, config: AppConfig, parent=None) -> None:
        super().__init__(parent)
        self.config = config
        self.generated_urls: List[str] = []

        self.setWindowTitle("Add batch download")
        self.setWindowIcon(get_app_icon())
        self.setMinimumSize(590, 470)

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        # --- TAB 1: Wildcard Pattern (Classic IDM signature!) ---
        wild_tab = QWidget()
        w_lay = QVBoxLayout(wild_tab)
        w_lay.setContentsMargins(10, 10, 10, 10)
        w_lay.setSpacing(8)

        w_lay.addWidget(
            QLabel("Use asterisk (*) as wildcard in URL (e.g., https://example.com/img_*.jpg):")
        )
        self.pattern_edit = QLineEdit()
        self.pattern_edit.setPlaceholderText("https://example.com/archive/part_*.zip")
        w_lay.addWidget(self.pattern_edit)

        rep_box = QGroupBox("Replace asterisk with:")
        rb_lay = QVBoxLayout(rep_box)

        num_row = QHBoxLayout()
        self.num_radio = QRadioButton("Numbers")
        self.num_radio.setChecked(True)
        self.num_from = QSpinBox()
        self.num_from.setRange(0, 99999)
        self.num_from.setValue(1)
        self.num_to = QSpinBox()
        self.num_to.setRange(0, 99999)
        self.num_to.setValue(10)
        self.pad_spin = QSpinBox()
        self.pad_spin.setRange(1, 6)
        self.pad_spin.setValue(2)
        num_row.addWidget(self.num_radio)
        num_row.addWidget(QLabel("From:"))
        num_row.addWidget(self.num_from)
        num_row.addWidget(QLabel("To:"))
        num_row.addWidget(self.num_to)
        num_row.addWidget(QLabel("Wildcard size:"))
        num_row.addWidget(self.pad_spin)
        num_row.addStretch()
        rb_lay.addLayout(num_row)

        let_row = QHBoxLayout()
        self.let_radio = QRadioButton("Letters  ")
        self.let_from = QLineEdit("a")
        self.let_from.setMaxLength(1)
        self.let_from.setMaximumWidth(40)
        self.let_to = QLineEdit("z")
        self.let_to.setMaxLength(1)
        self.let_to.setMaximumWidth(40)
        let_row.addWidget(self.let_radio)
        let_row.addWidget(QLabel("From:"))
        let_row.addWidget(self.let_from)
        let_row.addWidget(QLabel("To:"))
        let_row.addWidget(self.let_to)
        let_row.addStretch()
        rb_lay.addLayout(let_row)

        w_lay.addWidget(rep_box)

        prev_box = QGroupBox("Preview of Generated Addresses")
        pv_lay = QVBoxLayout(prev_box)
        self.preview_lbl = QLabel("Enter a URL containing '*' to preview expanded links.")
        self.preview_lbl.setStyleSheet("color: #2B4B72; font-family: Consolas, monospace; font-size: 8.5pt;")
        self.preview_lbl.setWordWrap(True)
        pv_lay.addWidget(self.preview_lbl)
        w_lay.addWidget(prev_box)
        w_lay.addStretch()

        self.tabs.addTab(wild_tab, "Wildcard Batch (*)")

        # --- TAB 2: URL List / Import from Text File ---
        list_tab = QWidget()
        l_lay = QVBoxLayout(list_tab)
        l_lay.setContentsMargins(10, 10, 10, 10)
        l_lay.setSpacing(6)

        hdr = QHBoxLayout()
        hdr.addWidget(QLabel("Paste one download URL per line:"))
        hdr.addStretch()
        import_btn = QPushButton("Load from .txt file...")
        import_btn.clicked.connect(self._load_txt)
        hdr.addWidget(import_btn)
        l_lay.addLayout(hdr)

        self.url_list_edit = QPlainTextEdit()
        self.url_list_edit.setPlaceholderText(
            "https://example.com/file1.zip\nhttps://example.com/file2.zip\n..."
        )
        l_lay.addWidget(self.url_list_edit, 1)
        self.tabs.addTab(list_tab, "URL List / Text Import")

        # Common Save / Queue Options
        dest_form = QFormLayout()
        save_row = QHBoxLayout()
        self.save_dir_edit = QLineEdit(config.get("default_save_dir", ""))
        browse_btn = QPushButton("Browse...")
        browse_btn.clicked.connect(self._browse_dir)
        save_row.addWidget(self.save_dir_edit)
        save_row.addWidget(browse_btn)
        dest_form.addRow("Save all to folder:", save_row)

        q_row = QHBoxLayout()
        self.queue_combo = QComboBox()
        self.queue_combo.addItems(DEFAULT_QUEUES)
        self.queue_combo.addItem("(Start Immediately)", "")
        q_row.addWidget(self.queue_combo)
        q_row.addStretch()
        dest_form.addRow("Target Queue:", q_row)
        root.addLayout(dest_form)

        # Buttons
        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self.ok_btn = QPushButton("Add Batch")
        self.ok_btn.setObjectName("PrimaryButton")
        self.ok_btn.setDefault(True)
        self.ok_btn.setMinimumWidth(110)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.setMinimumWidth(85)
        btn_row.addWidget(self.ok_btn)
        btn_row.addWidget(cancel_btn)
        root.addLayout(btn_row)

        # Live preview wiring
        for sig in (
            self.pattern_edit.textChanged,
            self.num_from.valueChanged,
            self.num_to.valueChanged,
            self.pad_spin.valueChanged,
            self.let_from.textChanged,
            self.let_to.textChanged,
            self.num_radio.toggled,
        ):
            sig.connect(self._update_preview)

        self.ok_btn.clicked.connect(self._on_accept)
        cancel_btn.clicked.connect(self.reject)

    def _expand_wildcard(self) -> List[str]:
        pat = self.pattern_edit.text().strip()
        if "*" not in pat:
            return []
        urls: List[str] = []
        if self.num_radio.isChecked():
            a, b = self.num_from.value(), self.num_to.value()
            pad = self.pad_spin.value()
            step = 1 if b >= a else -1
            count = 0
            for n in range(a, b + step, step):
                token = str(n).zfill(pad)
                urls.append(pat.replace("*", token, 1))
                count += 1
                if count >= 2000:
                    break
        else:
            ca = (self.let_from.text() or "a")[0]
            cb = (self.let_to.text() or "z")[0]
            oa, ob = ord(ca), ord(cb)
            step = 1 if ob >= oa else -1
            for code in range(oa, ob + step, step):
                urls.append(pat.replace("*", chr(code), 1))
        return urls

    def _update_preview(self) -> None:
        urls = self._expand_wildcard()
        if not urls:
            self.preview_lbl.setText("Enter a URL containing '*' to preview expanded links.")
            return
        lines = [f"First:  {urls[0]}"]
        if len(urls) > 1:
            lines.append(f"Second: {urls[1]}")
        if len(urls) > 2:
            lines.append(f"Last:   {urls[-1]}")
        lines.append(f"\nTotal files to add: {len(urls)}")
        self.preview_lbl.setText("\n".join(lines))

    def _load_txt(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Import URLs from Text File", "", "Text Files (*.txt);;All Files (*)"
        )
        if path:
            with open(path, "r", encoding="utf-8", errors="ignore") as fh:
                self.url_list_edit.setPlainText(fh.read())

    def _browse_dir(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Choose Save Folder", self.save_dir_edit.text())
        if d:
            self.save_dir_edit.setText(d)

    def _on_accept(self) -> None:
        if self.tabs.currentIndex() == 0:
            urls = [u for u in self._expand_wildcard() if is_valid_url(u)]
        else:
            raw_lines = self.url_list_edit.toPlainText().splitlines()
            urls = [u.strip() for u in raw_lines if is_valid_url(u.strip())]

        if not urls:
            QMessageBox.warning(
                self,
                "No Valid URLs",
                "Please enter valid HTTP/HTTPS addresses (or a wildcard URL containing '*').",
            )
            return
        self.generated_urls = urls
        self.accept()

    def build_items(self) -> tuple[List[DownloadItem], bool]:
        save_dir = self.save_dir_edit.text().strip() or self.config.get("default_save_dir", "")
        queue_name = self.queue_combo.currentData()
        if queue_name is None:
            queue_name = self.queue_combo.currentText()
        start_immediately = queue_name == ""
        items: List[DownloadItem] = []
        for url in self.generated_urls:
            fname = sanitize_filename(os.path.basename(url.split("?")[0]) or "batch_file.bin")
            cat = self.config.detect_category(fname)
            items.append(
                DownloadItem(
                    url=url,
                    filename=fname,
                    save_dir=save_dir,
                    category=cat,
                    num_connections=int(self.config.get("default_connections", 16)),
                    queue_name=queue_name,
                    description="Added via Batch Download",
                    show_complete_dialog=bool(self.config.get("show_complete_dialog", True)),
                    close_dialog_on_done=bool(self.config.get("auto_close_progress_dialog", True)),
                )
            )
        return items, start_immediately
