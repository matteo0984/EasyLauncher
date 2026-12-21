"""
ui/theme.py - Generazione QSS dinamico e barra titolo scura Windows per EasyLauncher.
"""
from __future__ import annotations

import ctypes
import os
import sys
from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QWidget

from database import app_root

# --------------------------------------------------------------------------
# Tema Dinamico QSS (Scuro / Bianco + colore linee/accento personalizzabile)
# --------------------------------------------------------------------------

def _contrast_on_accent(hex_color: str) -> str:
    c = QColor(hex_color)
    if not c.isValid():
        return "#1c1000"
    lum = 0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue()
    return "#14161b" if lum > 140 else "#ffffff"


def build_qss(
    theme: str = "dark",
    accent: str = "#f58a1f",
    divider: str = "",
    scrollbar: str = "",
) -> str:
    ac = QColor(accent)
    if not ac.isValid():
        ac = QColor("#f58a1f")
    acc = ac.name()
    acc_hover = ac.lighter(118).name()
    acc_r, acc_g, acc_b = ac.red(), ac.green(), ac.blue()
    on_acc = _contrast_on_accent(acc)

    if theme == "light":
        bg_main = "#f3f5f8"
        bg_panel = "#ffffff"
        bg_bar = "#e9edf3"
        bg_input = "#ffffff"
        bg_btn = "#e3e7ef"
        bg_btn_hover = "#d4dae6"
        bg_hover_menu = "#e4e9f2"
        bg_splitter = "#dce1ea"
        border = "#c8d0de"
        border_dark = "#b8c2d2"
        border_handle = "#b4becf"
        text_main = "#1a1d24"
        text_title = "#11141a"
        text_muted = "#5b6475"
        text_disabled = "rgba(26, 29, 36, 95)"
        bg_disabled = "rgba(210, 216, 228, 120)"
        bg_status = "#e4e8f0"
        scroll_handle = "#b2bac9"
        tab_unselected = "#e4e8f0"
        tab_selected = "#ffffff"
        chk_border = "#8a94a6"
    else:
        bg_main = "#14161b"
        bg_panel = "#181b22"
        bg_bar = "#1b1e25"
        bg_input = "#0f1116"
        bg_btn = "#232733"
        bg_btn_hover = "#2f3647"
        bg_hover_menu = "#2f3647"
        bg_splitter = "#1f2430"
        border = "#2c313e"
        border_dark = "#0b0c0f"
        border_handle = "#2d3342"
        text_main = "#e6e8ee"
        text_title = "#ffffff"
        text_muted = "#8b92a3"
        text_disabled = "rgba(230, 232, 238, 85)"
        bg_disabled = "rgba(35, 39, 51, 95)"
        bg_status = "#0e1014"
        scroll_handle = "#363c4b"
        tab_unselected = "#1b1e25"
        tab_selected = "#232733"
        chk_border = "#4a5468"

    border_input = border
    div_transp = divider == "transparent"
    div_c = QColor(divider) if (divider and not div_transp) else QColor()
    if div_transp:
        bg_splitter = "transparent"
        border_handle = "transparent"
    elif div_c.isValid():
        bg_splitter = div_c.name()
        border_handle = div_c.name()
        border = div_c.name()

    scroll_handle = acc
    scroll_hover = acc_hover

    arrow_name = "arrow_down_dark.png" if theme == "light" else "arrow_down_light.png"
    arrow_url = ""
    for base in (app_root(), os.path.dirname(os.path.abspath(__file__))):
        cand = os.path.join(base, "icons", arrow_name)
        if os.path.isfile(cand):
            arrow_url = cand.replace("\\", "/")
            break
    arrow_rule = (
        f'QComboBox::down-arrow {{ image: url("{arrow_url}"); width: 12px; height: 12px; }}'
        if arrow_url
        else ""
    )

    return f"""
QMainWindow, QDialog, QWidget {{
    background-color: {bg_main};
    color: {text_main};
    font-family: "Segoe UI", sans-serif;
    font-size: 10pt;
}}
QMenuBar {{
    background-color: {bg_bar};
    border-bottom: 1px solid {border_dark};
    padding: 2px 6px;
}}
QMenuBar::item {{
    padding: 5px 10px;
    border-radius: 4px;
    background: transparent;
}}
QMenuBar::item:selected {{
    background-color: {bg_hover_menu};
    color: {text_title};
}}
QMenu {{
    background-color: {bg_bar};
    border: 1px solid {border};
    padding: 4px;
}}
QMenu::item {{
    padding: 6px 22px;
    border-radius: 4px;
}}
QMenu::item:selected {{
    background-color: {acc};
    color: {on_acc};
}}
QMenu::separator {{
    height: 1px;
    background-color: {border};
    margin: 5px 10px;
}}
QSplitter::handle {{
    background-color: {bg_splitter};
    border: none;
}}
QSplitter::handle:horizontal {{
    width: 3px;
    border: none;
}}
QSplitter::handle:vertical {{
    height: 3px;
    border: none;
}}
QSplitter::handle:hover {{
    background-color: {acc};
    border: none;
}}
QTreeWidget, QListView, QListWidget, QTableWidget, QPlainTextEdit {{
    background-color: {bg_panel};
    border: 1px solid {border};
    outline: 0;
}}
QTreeWidget, QListView#RomDropGrid {{
    border: none;
}}
QTreeWidget {{
    show-decoration-selected: 0;
}}
QTreeWidget::branch, QTreeWidget::branch:selected, QTreeWidget::branch:hover {{
    background-color: transparent;
}}
QTreeWidget::item {{
    padding: 5px 8px;
    border: none;
}}
QTreeWidget::item:hover,
QTreeWidget::item:selected,
QTreeWidget::item:selected:!active {{
    background-color: transparent;
    border: none;
    color: {text_title};
}}
QLineEdit, QComboBox, QDoubleSpinBox {{
    background-color: {bg_input};
    border: 1px solid {border_input};
    border-radius: 5px;
    padding: 5px 8px;
    selection-background-color: {acc};
    selection-color: {on_acc};
}}
QComboBox {{
    padding-right: 26px;
}}
QComboBox::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: top right;
    border: none;
    width: 24px;
    background: transparent;
}}
{arrow_rule}
QLineEdit:focus, QComboBox:focus, QDoubleSpinBox:focus {{
    border-color: {acc};
}}
QComboBox QAbstractItemView {{
    background-color: {bg_panel};
    border: 1px solid {border_input};
    border-radius: 6px;
    padding: 3px;
    selection-background-color: {acc};
    selection-color: {on_acc};
    outline: 0;
}}
QPushButton {{
    background-color: {bg_btn};
    border: 1px solid {border_input};
    border-radius: 5px;
    padding: 6px 12px;
    color: {text_main};
}}
QPushButton:hover {{
    background-color: {bg_btn_hover};
}}
QPushButton:disabled {{
    background-color: #13161c;
    border-color: #202530;
    color: #475569;
}}
QPushButton#AccentButton, QPushButton#PlayButton {{
    background-color: {acc};
    color: {on_acc};
    border: none;
    font-weight: bold;
}}
QPushButton#AccentButton:hover, QPushButton#PlayButton:hover {{
    background-color: {acc_hover};
}}
QPushButton#AccentButton:disabled {{
    background-color: {bg_input};
    color: {text_disabled};
    border: 1px solid {border};
}}
QPushButton#PlayButton:disabled {{
    background-color: rgba({acc_r}, {acc_g}, {acc_b}, 85);
    color: rgba(28, 16, 0, 110);
}}
QPushButton#PlayButton {{
    font-size: 12pt;
    padding: 11px 16px;
    border-radius: 7px;
}}
QLabel#MutedHint {{
    color: {text_muted};
    font-size: 9pt;
    background-color: transparent;
}}
QLabel#HeaderTitle {{
    font-size: 14pt;
    font-weight: 600;
    color: {text_title};
    background-color: transparent;
}}
QScrollArea {{
    border: none;
    background-color: transparent;
}}
QStatusBar {{
    background-color: {bg_status};
    color: {text_muted};
    border-top: 1px solid {border};
}}
QSlider:horizontal {{
    min-height: 22px;
}}
QSlider::groove:horizontal {{
    height: 6px;
    background: rgba(148, 163, 184, 0.42);
    border: 1px solid rgba(255, 255, 255, 0.18);
    border-radius: 3px;
}}
QSlider::sub-page:horizontal {{
    background: {acc};
    border: 1px solid {acc};
    border-radius: 3px;
}}
QSlider::handle:horizontal {{
    background: {acc};
    border: 1.5px solid #ffffff;
    width: 12px;
    height: 12px;
    margin: -5px 0;
    border-radius: 7px;
}}
QProgressBar {{
    background-color: {bg_input};
    border: 1px solid {border};
    border-radius: 5px;
    text-align: center;
    height: 18px;
}}
QProgressBar::chunk {{
    background-color: {acc};
    border-radius: 4px;
}}
QAbstractScrollArea > QWidget {{
    background: transparent;
}}
QScrollBar:vertical {{
    background: transparent;
    width: 10px;
}}
QScrollBar::handle:vertical {{
    background: {scroll_handle};
    border-radius: 5px;
    min-height: 24px;
}}
QScrollBar::handle:vertical:hover {{
    background: {scroll_hover};
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0px;
}}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    background: transparent;
}}
QScrollBar:horizontal {{
    background: transparent;
    height: 10px;
}}
QScrollBar::handle:horizontal {{
    background: {scroll_handle};
    border-radius: 5px;
    min-width: 24px;
}}
QScrollBar::handle:horizontal:hover {{
    background: {scroll_hover};
}}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
    width: 0px;
}}
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
    background: transparent;
}}
QCheckBox::indicator, QRadioButton::indicator {{
    width: 18px;
    height: 18px;
    border: 1px solid {chk_border};
    background-color: {bg_input};
}}
QCheckBox::indicator {{
    border-radius: 4px;
}}
QRadioButton::indicator {{
    border-radius: 9px;
}}
QCheckBox::indicator:hover, QRadioButton::indicator:hover {{
    border-color: {acc};
}}
QCheckBox::indicator:checked {{
    background-color: {acc};
    border-color: {acc};
    image: url("");
}}
QRadioButton::indicator:checked {{
    background-color: {acc};
    border-color: {acc};
}}
QTabWidget::pane {{
    border: 1px solid {border};
    background-color: {bg_main};
    border-radius: 4px;
}}
QTabBar::tab {{
    background-color: {tab_unselected};
    color: {text_muted};
    padding: 8px 16px;
    border: 1px solid {border};
    border-bottom: none;
    border-top-left-radius: 5px;
    border-top-right-radius: 5px;
    margin-right: 3px;
}}
QTabBar::tab:selected {{
    background-color: {tab_selected};
    color: {text_title};
    border-top: 2px solid {acc};
}}
QTabBar::tab:hover:!selected {{
    background-color: {bg_btn_hover};
    color: {text_main};
}}
"""


def apply_window_titlebar(widget: QWidget, theme: Optional[str] = None) -> None:
    """Applica la barra del titolo nativa Windows 10/11 (scura o chiara) in tinta col tema."""
    if sys.platform != "win32":
        return
    flags = widget.windowFlags()
    if (flags & Qt.Popup) == Qt.Popup:
        try:
            hwnd = int(widget.winId())
            if hwnd:
                corner = ctypes.c_int(2)
                ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(corner), ctypes.sizeof(corner))
        except Exception:
            pass
        return
    if flags & Qt.FramelessWindowHint:
        return
    try:
        hwnd = int(widget.winId())
        if not hwnd:
            return
        if theme is None:
            app = QApplication.instance()
            theme = str(app.property("ui_theme") or "dark") if app is not None else "dark"
        is_light = theme == "light"
        dwm = ctypes.windll.dwmapi
        dark = ctypes.c_int(0 if is_light else 1)
        dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark))
        dwm.DwmSetWindowAttribute(hwnd, 19, ctypes.byref(dark), ctypes.sizeof(dark))
        if is_light:
            # #ffffff -> COLORREF 0x00FFFFFF, #1a1d24 -> COLORREF 0x00241D1A
            caption_col = ctypes.c_int(0x00FFFFFF)
            text_col = ctypes.c_int(0x00241D1A)
        else:
            # #1b1e25 -> COLORREF 0x00251E1B, #e6e8ee -> COLORREF 0x00EEE8E6
            caption_col = ctypes.c_int(0x00251E1B)
            text_col = ctypes.c_int(0x00EEE8E6)
        dwm.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(caption_col), ctypes.sizeof(caption_col))
        dwm.DwmSetWindowAttribute(hwnd, 36, ctypes.byref(text_col), ctypes.sizeof(text_col))
    except Exception:
        pass


def apply_app_theme(
    app: Optional[QApplication],
    theme: str = "dark",
    accent: str = "#f58a1f",
    divider: str = "",
    scrollbar: str = "",
) -> None:
    if app is None:
        return
    t_norm = "light" if theme == "light" else "dark"
    ac = QColor(accent)
    if not ac.isValid():
        ac = QColor("#f58a1f")
    app.setProperty("ui_theme", t_norm)
    app.setProperty("ui_accent", ac.name())
    pal = app.palette()
    if t_norm == "light":
        pal.setColor(QPalette.Window, QColor("#f3f5f8"))
        pal.setColor(QPalette.WindowText, QColor("#1a1d24"))
        pal.setColor(QPalette.Base, QColor("#ffffff"))
        pal.setColor(QPalette.AlternateBase, QColor("#e9edf3"))
        pal.setColor(QPalette.Text, QColor("#1a1d24"))
        pal.setColor(QPalette.Button, QColor("#e3e7ef"))
        pal.setColor(QPalette.ButtonText, QColor("#1a1d24"))
    else:
        pal.setColor(QPalette.Window, QColor("#181b22"))
        pal.setColor(QPalette.WindowText, QColor("#e6e8ee"))
        pal.setColor(QPalette.Base, QColor("#181b22"))
        pal.setColor(QPalette.AlternateBase, QColor("#1b1e25"))
        pal.setColor(QPalette.Text, QColor("#e6e8ee"))
        pal.setColor(QPalette.Button, QColor("#232733"))
        pal.setColor(QPalette.ButtonText, QColor("#e6e8ee"))
    pal.setColor(QPalette.Highlight, ac)
    pal.setColor(QPalette.HighlightedText, QColor(_contrast_on_accent(ac.name())))
    app.setPalette(pal)
    app.setStyleSheet(build_qss(t_norm, ac.name(), divider=divider, scrollbar=scrollbar))
    for w in app.topLevelWidgets():
        if w.isWindow() and w.isVisible():
            apply_window_titlebar(w, t_norm)


DARK_QSS = build_qss("dark", "#f58a1f")


# --------------------------------------------------------------------------
# Caricamento asincrono e cache LRU miniature (QThreadPool)
# --------------------------------------------------------------------------
