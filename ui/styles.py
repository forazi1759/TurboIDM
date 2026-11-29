"""Authentic Classic Internet Download Manager (IDM) QSS Stylesheet."""

CLASSIC_IDM_STYLESHEET = """
/* === Global Base (Classic Windows / IDM Aero Aesthetic) === */
QWidget {
    font-family: "Segoe UI", "Tahoma", "DejaVu Sans", Arial, sans-serif;
    font-size: 9pt;
    color: #1A1A1A;
}

QMainWindow, QDialog {
    background-color: #F0F0F0;
}

/* === Classic Menu Bar === */
QMenuBar {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #FFFFFF, stop:0.5 #F3F6FA, stop:1 #E8EEF5);
    border-bottom: 1px solid #C5D2E3;
    padding: 1px 2px;
}

QMenuBar::item {
    background: transparent;
    padding: 4px 9px;
    margin: 1px;
    border-radius: 2px;
}

QMenuBar::item:selected {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #ECF5FE, stop:1 #CFE4FA);
    border: 1px solid #7DA2CE;
}

QMenu {
    background-color: #FFFFFF;
    border: 1px solid #97A5B7;
    padding: 3px 2px;
}

QMenu::item {
    padding: 5px 28px 5px 24px;
    border: 1px solid transparent;
}

QMenu::item:selected {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #ECF5FE, stop:1 #D0E5FA);
    border: 1px solid #7DA2CE;
    border-radius: 2px;
}

QMenu::separator {
    height: 1px;
    background: #D7E0EB;
    margin: 3px 6px;
}

/* === Iconic Classic IDM Silver-Blue Toolbar === */
QToolBar#IdmToolbar {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #FCFDFE, stop:0.48 #EAF1FA, stop:0.52 #DDE7F5, stop:1 #CFDDF0);
    border-bottom: 1px solid #9CB2CE;
    border-top: 1px solid #FFFFFF;
    spacing: 2px;
    padding: 3px 6px;
}

QToolBar#IdmToolbar QToolButton {
    background: transparent;
    border: 1px solid transparent;
    border-radius: 3px;
    padding: 4px 6px 3px 6px;
    min-width: 56px;
    font-size: 8.5pt;
    color: #1B2A3E;
}

QToolBar#IdmToolbar QToolButton:hover {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #F3F9FF, stop:0.5 #DCECFD, stop:1 #C6E0FA);
    border: 1px solid #7DA2CE;
}

QToolBar#IdmToolbar QToolButton:pressed,
QToolBar#IdmToolbar QToolButton:checked {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #C5DFFA, stop:1 #DCECFD);
    border: 1px solid #4A80BF;
}

QToolBar#IdmToolbar QToolButton:disabled {
    color: #8C97A4;
}

QToolBar::separator {
    width: 1px;
    background: #A9BDD6;
    margin: 6px 4px;
}

/* === Splitter === */
QSplitter::handle {
    background-color: #D5E0EE;
    width: 4px;
}

QSplitter::handle:hover {
    background-color: #9EC0E6;
}

/* === Left Categories Tree (Classic Explorer / IDM Style) === */
QTreeWidget#CategoryTree {
    background-color: #FFFFFF;
    border: 1px solid #9FB2C9;
    outline: 0;
    padding: 2px;
}

QTreeWidget#CategoryTree::item {
    height: 22px;
    padding: 1px 4px;
    border: 1px solid transparent;
}

QTreeWidget#CategoryTree::item:hover {
    background-color: #EEF6FF;
    border: 1px solid #C8E0FA;
}

QTreeWidget#CategoryTree::item:selected {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #DCECFD, stop:1 #C2DFFA);
    border: 1px solid #7DA2CE;
    color: #0D2036;
}

/* === Main Download Table === */
QTableWidget#DownloadTable, QTableWidget {
    background-color: #FFFFFF;
    alternate-background-color: #F7FAFE;
    border: 1px solid #9FB2C9;
    gridline-color: #E3EAF3;
    selection-background-color: #CCE4FC;
    selection-color: #0D2036;
    outline: 0;
}

QTableWidget::item {
    padding: 2px 6px;
}

QTableWidget::item:selected {
    background-color: #CCE4FC;
    color: #0D2036;
}

QHeaderView::section {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #FFFFFF, stop:0.5 #EEF3FA, stop:1 #DEE7F3);
    color: #1F2E42;
    padding: 4px 6px;
    border: none;
    border-right: 1px solid #C1CFE0;
    border-bottom: 1px solid #A8BAD0;
    font-weight: 500;
    text-align: left;
}

QHeaderView::section:hover {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #F3F9FF, stop:1 #D3E6FA);
}

/* === Classic Windows Status Bar === */
QStatusBar {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #F4F7FB, stop:1 #E3EAF4);
    border-top: 1px solid #B5C4D8;
    color: #263547;
    font-size: 8.5pt;
}

QStatusBar::item {
    border: 1px solid #C3D0E0;
    border-radius: 2px;
    padding: 1px 6px;
    background: #F7FAFD;
}

/* === Classic Buttons (Windows 7 / IDM 3D Style) === */
QPushButton {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #FCFCFC, stop:0.48 #EFEFEF, stop:0.52 #E4E4E4, stop:1 #DCDCDC);
    border: 1px solid #9E9E9E;
    border-radius: 3px;
    padding: 5px 14px;
    min-height: 18px;
    color: #1A1A1A;
}

QPushButton:hover {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #F1F8FE, stop:0.48 #DEF0FC, stop:0.52 #CAE6FA, stop:1 #B9DDF8);
    border: 1px solid #3C7FB1;
}

QPushButton:pressed {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #C2E0F9, stop:1 #D9EDFC);
    border: 1px solid #2C628B;
}

QPushButton:disabled {
    background: #EFEFEF;
    border: 1px solid #CCCCCC;
    color: #8E8E8E;
}

QPushButton#PrimaryButton {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #69C85E, stop:0.48 #37AD2B, stop:0.52 #289C1E, stop:1 #228B18);
    border: 1px solid #1E7516;
    color: #FFFFFF;
    font-weight: 600;
}

QPushButton#PrimaryButton:hover {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #79D66E, stop:0.48 #44BD37, stop:0.52 #31AD26, stop:1 #2A9C1F);
}

QPushButton#PrimaryButton:disabled,
QPushButton#BlueButton:disabled {
    background: #EAEAEA;
    border: 1px solid #C8C8C8;
    color: #969696;
    font-weight: 500;
}

QPushButton#BrowseButton {
    padding: 4px 6px;
    min-width: 28px;
}

QPushButton#BlueButton {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #65B2F7, stop:0.48 #2D88DF, stop:0.52 #1E77CF, stop:1 #1A69B8);
    border: 1px solid #16599C;
    color: #FFFFFF;
    font-weight: 600;
}

QPushButton#BlueButton:hover {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #7AC0FA, stop:1 #277BD1);
}

/* === Inputs & Combo Boxes === */
QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QTimeEdit, QComboBox {
    background-color: #FFFFFF;
    border: 1px solid #A5B3C4;
    border-radius: 2px;
    padding: 3px 6px;
    selection-background-color: #3399FF;
    selection-color: #FFFFFF;
}

QLineEdit:focus, QPlainTextEdit:focus, QSpinBox:focus, QTimeEdit:focus, QComboBox:focus {
    border: 1px solid #3C7FB1;
}

QLineEdit:read-only {
    background-color: #F4F6F9;
    color: #3A4654;
}

/* === Classic Tabs (Download Progress / Options / Scheduler) === */
QTabWidget::pane {
    border: 1px solid #A8B8CB;
    background-color: #F7F9FC;
    top: -1px;
}

QTabBar::tab {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #F6F8FB, stop:1 #DDE5F0);
    border: 1px solid #A8B8CB;
    border-bottom: none;
    border-top-left-radius: 3px;
    border-top-right-radius: 3px;
    padding: 5px 12px;
    margin-right: 2px;
    color: #2B394A;
}

QTabBar::tab:selected {
    background: #F7F9FC;
    border-bottom: 1px solid #F7F9FC;
    font-weight: 600;
    color: #0D2D52;
}

QTabBar::tab:hover:!selected {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #FFFFFF, stop:1 #E3EEF9);
}

/* === Group Boxes === */
QGroupBox {
    border: 1px solid #BDC9D8;
    border-radius: 3px;
    margin-top: 9px;
    padding-top: 8px;
    background-color: #FBFDFE;
}

QGroupBox::title {
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 4px;
    color: #164C8A;
    font-weight: 600;
}

/* === Classic IDM Banner Header inside Dialogs === */
QFrame#DialogBanner {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 #1D5FA8, stop:0.65 #2B7CD3, stop:1 #4B9BE8);
    border-bottom: 2px solid #164982;
}

QLabel#DialogBannerTitle {
    color: #FFFFFF;
    font-size: 11pt;
    font-weight: 700;
}

QLabel#DialogBannerSubtitle {
    color: #DCEEFF;
    font-size: 8.5pt;
}

/* === Classic Checkboxes & Radio === */
QCheckBox, QRadioButton {
    spacing: 6px;
}

/* === Scrollbars === */
QScrollBar:vertical {
    background: #F0F3F7;
    width: 14px;
    border-left: 1px solid #D4DDE8;
}
QScrollBar::handle:vertical {
    background: #C3D0DF;
    min-height: 24px;
    margin: 2px;
    border-radius: 2px;
}
QScrollBar::handle:vertical:hover {
    background: #9BB3CE;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}
"""
