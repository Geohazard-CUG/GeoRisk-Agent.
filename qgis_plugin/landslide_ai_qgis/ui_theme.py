from __future__ import annotations


WORKBENCH_STYLE = """
QMainWindow, QDialog {
    background: #f5f7fb;
    color: #1e293b;
    font-family: "等线", "DengXian", "Noto Sans SC", "Microsoft YaHei UI";
    font-size: 14px;
    font-weight: 400;
}
QWidget {
    font-family: "等线", "DengXian", "Noto Sans SC", "Microsoft YaHei UI";
    font-size: 14px;
    font-weight: 400;
}
QWidget#LandslideCard {
    background: #ffffff;
    border: none;
    border-radius: 0;
}
QToolButton#HeaderMenuButton {
    font-family: "等线", "DengXian", "Noto Sans SC";
    font-size: 14px;
    font-weight: 400;
    padding: 6px 10px;
    border: 1px solid #dbe3ef;
    border-radius: 6px;
    background: #ffffff;
}
QToolButton#HeaderMenuButton:hover {
    background: #eff6ff;
    border-color: #2563eb;
    color: #1d4ed8;
}
QTextBrowser#ChatLog {
    font-family: "等线", "DengXian", "Noto Sans SC";
    border: none;
    background: #ffffff;
    padding: 8px;
}
QLineEdit#ChatInput,
QLineEdit,
QComboBox,
QSpinBox,
QDoubleSpinBox {
    font-family: "等线", "DengXian", "Noto Sans SC";
    font-size: 14px;
    font-weight: 400;
    border: 1px solid #dbe3ef;
    border-radius: 6px;
    padding: 7px;
    background: #ffffff;
    color: #1e293b;
}
QLineEdit:focus,
QComboBox:focus,
QSpinBox:focus,
QDoubleSpinBox:focus {
    border-color: #2563eb;
}
QPushButton {
    font-family: "等线", "DengXian", "Noto Sans SC";
    font-size: 14px;
    font-weight: 400;
    border: 1px solid #dbe3ef;
    border-radius: 6px;
    padding: 7px 14px;
    background: #ffffff;
    color: #334155;
}
QPushButton:hover {
    border-color: #2563eb;
    color: #1d4ed8;
    background: #eff6ff;
}
QPushButton#SendButton,
QDialogButtonBox QPushButton {
    border-color: #2563eb;
    background: #2563eb;
    color: #ffffff;
    font-weight: 400;
    padding: 7px 18px;
}
QPushButton#SendButton:hover,
QDialogButtonBox QPushButton:hover {
    background: #1d4ed8;
    border-color: #1d4ed8;
}
QTabWidget::pane {
    border: 1px solid #e5eaf2;
    background: #ffffff;
}
QTabBar::tab {
    font-family: "等线", "DengXian", "Noto Sans SC";
    font-size: 14px;
    font-weight: 400;
    background: transparent;
    color: #64748b;
    padding: 10px 17px;
    min-width: 112px;
    min-height: 24px;
    font-size: 14px;
    border: none;
    border-bottom: 2px solid transparent;
}
QTabBar::tab:selected {
    color: #2563eb;
    border-bottom: 2px solid #2563eb;
    font-weight: 400;
}
QGroupBox {
    font-family: "等线", "DengXian", "Noto Sans SC";
    font-size: 14px;
    font-weight: 400;
    border: 1px solid #e5eaf2;
    border-radius: 7px;
    margin-top: 10px;
    padding-top: 7px;
    background: #ffffff;
    font-weight: 400;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 4px;
    color: #334155;
    background: #ffffff;
}
QMenu {
    font-family: "等线", "DengXian", "Noto Sans SC";
    font-size: 14px;
    font-weight: 400;
    background: #ffffff;
    border: 1px solid #dbe3ef;
    padding: 5px;
}
QMenu::item {
    border-radius: 5px;
    padding: 6px 24px 6px 10px;
}
QMenu::item:selected {
    background: #eff6ff;
    color: #1d4ed8;
}
QLabel {
    font-family: "等线", "DengXian", "Noto Sans SC";
    font-size: 14px;
    font-weight: 400;
    color: #334155;
}
QScrollArea {
    border: none;
    background: #ffffff;
}
QScrollBar:vertical {
    width: 8px;
    background: transparent;
}
QScrollBar::handle:vertical {
    background: #cbd5e1;
    border-radius: 4px;
    min-height: 24px;
}
"""
