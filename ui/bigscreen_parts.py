"""
ui/bigscreen_parts.py - Componenti, modelli, delegati, input XInput e dialoghi per BigScreenWindow.
"""
from __future__ import annotations

import ctypes
import json
import math
import os
import random
import time
from typing import Callable, Optional

from PySide6.QtCore import (
    QAbstractListModel,
    QEvent,
    QModelIndex,
    QObject,
    QPointF,
    QRect,
    QSize,
    Qt,
    QThreadPool,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QIcon,
    QImage,
    QKeyEvent,
    QPainter,
    QPen,
    QPixmap,
    QPolygonF,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QColorDialog,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QGraphicsOpacityEffect,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QStyledItemDelegate,
    QStyle,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

from database import Config, Database
from dialogs import ChooseFavoriteFolderDialog
from i18n import get_lang, t
from launcher import LaunchResult, launch_game
from ui.video_preview import VideoPreviewWidget
from ui.widgets import _CirclePlusButton, _TranslateSignals, _TranslateTask, _is_text_in_lang


def _make_abxy_icon(active: str, size: int = 24) -> QIcon:
    """Disegna i 4 tasti a rombo (Y alto, X sx, B dx, A basso) riempiendo di bianco solo quello attivo."""
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)

    cx, cy = size / 2.0, size / 2.0
    offset = size * 0.27
    r = size * 0.175
    positions = {
        "y": (cx, cy - offset),
        "x": (cx - offset, cy),
        "b": (cx + offset, cy),
        "a": (cx, cy + offset),
    }
    act = active.lower()
    for k, (px, py) in positions.items():
        if k == act:
            p.setBrush(QColor("#ffffff"))
            p.setPen(QPen(QColor(16, 20, 30, 180), max(1.0, size * 0.05)))
        else:
            p.setBrush(QColor(22, 27, 38, 220))
            p.setPen(QPen(QColor(195, 205, 220, 190), max(1.0, size * 0.05)))
        p.drawEllipse(QPointF(px, py), r, r)
    p.end()
    return QIcon(pm)


def _build_hints_bar(
    items: list[tuple],
    *,
    framed: bool = True,
    font_size: int = 12,
    icon_size: int = 22,
    bar_color: str = "",
) -> QFrame:
    """Crea una barra di suggerimenti con le icone dei 4 tasti colorate (opzionalmente cliccabili)."""
    bar = QFrame()
    if framed:
        if bar_color and QColor(bar_color).isValid():
            bc = QColor(bar_color)
            bg_css = f"rgba({bc.red()}, {bc.green()}, {bc.blue()}, 215)"
        else:
            bg_css = "rgba(14, 17, 24, 195)"
        bar.setStyleSheet(
            f"QFrame {{ background-color: {bg_css}; "
            "border: 1px solid rgba(255, 255, 255, 20); border-radius: 10px; }"
        )
    else:
        bar.setStyleSheet("QFrame { background: transparent; border: none; }")
    lay = QHBoxLayout(bar)
    lay.setContentsMargins(14 if framed else 4, 6 if framed else 2, 14 if framed else 4, 6 if framed else 2)
    lay.setSpacing(8)
    lay.addStretch(1)
    for idx, entry in enumerate(items):
        btn_key = entry[0]
        text = entry[1]
        cb = entry[2] if len(entry) > 2 else None
        if idx > 0:
            sep = QLabel("•")
            sep.setStyleSheet(f"color: #64748b; font-size: {font_size}px; border: none; background: transparent;")
            lay.addWidget(sep)
        if cb is not None:
            hb = QPushButton(text)
            hb.setFocusPolicy(Qt.NoFocus)
            hb.setCursor(Qt.PointingHandCursor)
            if btn_key:
                hb.setIcon(_make_abxy_icon(btn_key, icon_size))
                hb.setIconSize(QSize(icon_size, icon_size))
            hb.setStyleSheet(
                f"QPushButton {{ color: #cbd5e1; font-size: {font_size}px; font-weight: 600; "
                "border: none; background: transparent; padding: 3px 8px; border-radius: 6px; }} "
                "QPushButton:hover { background-color: rgba(255, 255, 255, 24); color: #ffffff; }"
            )
            hb.clicked.connect(cb)
            lay.addWidget(hb)
        else:
            if btn_key:
                ic_lbl = QLabel()
                ic_lbl.setPixmap(_make_abxy_icon(btn_key, icon_size).pixmap(icon_size, icon_size))
                ic_lbl.setStyleSheet("border: none; background: transparent;")
                lay.addWidget(ic_lbl)
            txt_lbl = QLabel(text)
            txt_lbl.setStyleSheet(
                f"color: #cbd5e1; font-size: {font_size}px; font-weight: 600; border: none; background: transparent;"
            )
            lay.addWidget(txt_lbl)
    lay.addStretch(1)
    return bar


# ---------------------------------------------------------------------------
# XInput Gamepad Poller (Windows, zero dipendenze esterne)
# ---------------------------------------------------------------------------

class _XInputGamepad(ctypes.Structure):
    _fields_ = [
        ("wButtons", ctypes.c_ushort),
        ("bLeftTrigger", ctypes.c_ubyte),
        ("bRightTrigger", ctypes.c_ubyte),
        ("sThumbLX", ctypes.c_short),
        ("sThumbLY", ctypes.c_short),
        ("sThumbRX", ctypes.c_short),
        ("sThumbRY", ctypes.c_short),
    ]


class _XInputState(ctypes.Structure):
    _fields_ = [
        ("dwPacketNumber", ctypes.c_uint32),
        ("Gamepad", _XInputGamepad),
    ]


class XInputPoller(QObject):
    """Legge i controller Xbox/XInput ogni 30ms ed emette eventi di navigazione e tasti."""

    connected_changed = Signal(bool)
    nav = Signal(str)       # "up", "down", "left", "right"
    action = Signal(str)    # "a", "b", "x", "y", "lb", "rb", "start", "back"
    b_hold_changed = Signal(float)

    _DEADZONE = 8500
    _BTN_MAP = (
        (0x1000, "a"),
        (0x2000, "b"),
        (0x4000, "x"),
        (0x8000, "y"),
        (0x0100, "lb"),
        (0x0200, "rb"),
        (0x0010, "start"),
        (0x0020, "back"),
    )
    _DPAD_MAP = (
        (0x0001, "up"),
        (0x0002, "down"),
        (0x0004, "left"),
        (0x0008, "right"),
    )

    def __init__(self, parent: Optional[QObject] = None):
        super().__init__(parent)
        self._xinput = self._load_xinput()
        self._connected = False
        self._prev_buttons = 0
        self._hold_dir: Optional[str] = None
        self._hold_next_at: float = 0.0
        self._paused = False
        self._sync_on_resume = True
        self._b_hold_start: Optional[float] = None
        self._timer = QTimer(self)
        self._timer.setInterval(30)
        self._timer.timeout.connect(self._poll)

    @staticmethod
    def _load_xinput():
        for dll in ("xinput1_4.dll", "xinput1_3.dll", "xinput9_1_0.dll"):
            try:
                lib = ctypes.WinDLL(dll)
                lib.XInputGetState.argtypes = [ctypes.c_uint32, ctypes.POINTER(_XInputState)]
                lib.XInputGetState.restype = ctypes.c_uint32
                return lib
            except OSError:
                continue
        return None

    def start(self) -> None:
        if self._xinput is not None:
            self._timer.start()

    def stop(self) -> None:
        self._timer.stop()

    def set_paused(self, paused: bool) -> None:
        if paused == self._paused:
            return
        self._paused = paused
        if paused:
            self._hold_dir = None
            if self._b_hold_start is not None:
                self._b_hold_start = None
                self.b_hold_changed.emit(0.0)
        else:
            self._sync_on_resume = True

    def _poll(self) -> None:
        if self._xinput is None or self._paused:
            return
        state = _XInputState()
        found = False
        for idx in range(4):
            if self._xinput.XInputGetState(idx, ctypes.byref(state)) == 0:
                found = True
                break
        if found != self._connected:
            self._connected = found
            self.connected_changed.emit(found)
        if not found:
            self._prev_buttons = 0
            self._hold_dir = None
            if self._b_hold_start is not None:
                self._b_hold_start = None
                self.b_hold_changed.emit(0.0)
            return

        gp = state.Gamepad
        btns = int(gp.wButtons)
        if self._sync_on_resume:
            self._prev_buttons = btns
            self._sync_on_resume = False
            self._hold_dir = None
            return
        pressed = btns & ~self._prev_buttons
        self._prev_buttons = btns

        for mask, act in self._BTN_MAP:
            if pressed & mask:
                self.action.emit(act)

        now_b = time.monotonic()
        if btns & 0x2000:
            if self._b_hold_start is None:
                self._b_hold_start = now_b
            self.b_hold_changed.emit(now_b - self._b_hold_start)
        elif self._b_hold_start is not None:
            self._b_hold_start = None
            self.b_hold_changed.emit(0.0)

        cur_dir: Optional[str] = None
        for mask, d in self._DPAD_MAP:
            if btns & mask:
                cur_dir = d
                break
        if cur_dir is None:
            lx, ly = int(gp.sThumbLX), int(gp.sThumbLY)
            if abs(lx) > abs(ly):
                if lx > self._DEADZONE:
                    cur_dir = "right"
                elif lx < -self._DEADZONE:
                    cur_dir = "left"
            else:
                if ly > self._DEADZONE:
                    cur_dir = "up"
                elif ly < -self._DEADZONE:
                    cur_dir = "down"

        now = time.monotonic()
        if cur_dir is None:
            self._hold_dir = None
        elif cur_dir != self._hold_dir:
            self._hold_dir = cur_dir
            self._hold_next_at = now + 0.30
            self.nav.emit(cur_dir)
        elif now >= self._hold_next_at:
            self._hold_next_at = now + 0.105
            self.nav.emit(cur_dir)


# ---------------------------------------------------------------------------
# Delegate Card Piattaforme per Modalita' Schermo Intero
# ---------------------------------------------------------------------------

class _BigPlatformDelegate(QStyledItemDelegate):
    def __init__(self, accent_color: str = "#f58a1f", parent: Optional[QWidget] = None, card_color: str = ""):
        super().__init__(parent)
        self.accent_color = accent_color
        self.card_color = card_color

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        return QSize(250, 220)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)

        rect = option.rect.adjusted(6, 6, -6, -6)
        selected = bool(option.state & QStyle.State_Selected)
        hovered = bool(option.state & QStyle.State_MouseOver)

        has_custom = bool(self.card_color and QColor(self.card_color).isValid())
        base_c = QColor(self.card_color) if has_custom else None

        if selected:
            if base_c is not None:
                c = base_c.lighter(120)
                c.setAlpha(240)
                painter.setBrush(c)
            else:
                painter.setBrush(QColor(34, 41, 58, 225))
            painter.setPen(QPen(QColor(self.accent_color), 2.5))
        elif hovered:
            if base_c is not None:
                c = base_c.lighter(110)
                c.setAlpha(220)
                painter.setBrush(c)
            else:
                painter.setBrush(QColor(28, 33, 46, 200))
            painter.setPen(QPen(QColor(255, 255, 255, 55), 1.5))
        else:
            if base_c is not None:
                c = QColor(base_c)
                c.setAlpha(205)
                painter.setBrush(c)
            else:
                painter.setBrush(QColor(20, 24, 34, 185))
            painter.setPen(QPen(QColor(255, 255, 255, 24), 1))
        painter.drawRoundedRect(rect, 14, 14)

        icon: QIcon = index.data(Qt.DecorationRole)
        icon_rect = QRect(rect.left() + 16, rect.top() + 14, rect.width() - 32, 118)
        if isinstance(icon, QIcon) and not icon.isNull():
            pm = icon.pixmap(QSize(116, 116))
            if not pm.isNull():
                pm = pm.scaled(icon_rect.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation)
                pm.setDevicePixelRatio(1.0)
                lw, lh = pm.width(), pm.height()
                x = icon_rect.left() + int((icon_rect.width() - lw) // 2)
                y = icon_rect.top() + int((icon_rect.height() - lh) // 2)
                painter.drawPixmap(x, y, pm)

        title = str(index.data(Qt.DisplayRole) or "")
        count_txt = str(index.data(Qt.UserRole + 2) or "")

        painter.setPen(QColor("#ffffff") if selected else QColor("#e6e8ee"))
        painter.setFont(QFont("Segoe UI", 12, QFont.Bold))
        t_rect = QRect(rect.left() + 12, rect.top() + 138, rect.width() - 24, 32)
        elided = QFontMetrics(painter.font()).elidedText(title, Qt.ElideRight, t_rect.width())
        painter.drawText(t_rect, Qt.AlignHCenter | Qt.AlignVCenter, elided)

        if count_txt:
            painter.setPen(QColor(self.accent_color) if selected else QColor("#8f99ad"))
            painter.setFont(QFont("Segoe UI", 10, QFont.DemiBold))
            c_rect = QRect(rect.left() + 12, rect.top() + 170, rect.width() - 24, 24)
            painter.drawText(c_rect, Qt.AlignHCenter | Qt.AlignVCenter, count_txt)

        painter.restore()


# ---------------------------------------------------------------------------
# Modello e Delegate misto (Sottocartelle prima in alto a SX + Giochi)
# ---------------------------------------------------------------------------

ROLE_ENTRY_KIND = Qt.UserRole + 10
ROLE_FOLDER_COUNT = Qt.UserRole + 11


class _BigGridModel(QAbstractListModel):
    """Lista mista: prima eventuali sottocartelle della piattaforma, poi i giochi."""

    def __init__(self, db: Database, parent: Optional[QObject] = None):
        super().__init__(parent)
        self.db = db
        self._entries: list[dict] = []
        self._id_to_row: dict[int, int] = {}

    def set_entries(self, entries: list[dict]) -> None:
        self.beginResetModel()
        self._entries = list(entries)
        self._id_to_row = {
            e["game"]["id"]: idx
            for idx, e in enumerate(self._entries)
            if e.get("kind") == "game"
        }
        self.endResetModel()

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._entries)

    def data(self, index: QModelIndex, role: int = Qt.DisplayRole):
        if not index.isValid() or not (0 <= index.row() < len(self._entries)):
            return None
        ent = self._entries[index.row()]
        kind = ent.get("kind")
        if role == ROLE_ENTRY_KIND:
            return kind
        if kind == "folder":
            p = ent["platform"]
            if role == Qt.DisplayRole:
                return p["name"]
            if role == Qt.DecorationRole:
                return ent.get("icon")
            if role == ROLE_FOLDER_COUNT:
                return ent.get("count", 0)
            return None
        g = ent["game"]
        from ui_main import ROLE_BOXART, ROLE_FAVORITE
        if role == Qt.DisplayRole:
            return g["title"]
        if role == ROLE_BOXART:
            return self.db.resolve(g["boxart_path"]) if g["boxart_path"] else ""
        if role == ROLE_FAVORITE:
            return bool(g["favorite"])
        return None

    def entry_at(self, row: int) -> Optional[dict]:
        return self._entries[row] if 0 <= row < len(self._entries) else None

    def game_at(self, row: int):
        ent = self.entry_at(row)
        return ent["game"] if (ent and ent.get("kind") == "game") else None

    def row_of(self, game_id: int) -> Optional[int]:
        return self._id_to_row.get(game_id)


class _BigGridDelegate(QStyledItemDelegate):
    """Disegna sia le sottocartelle (in alto a SX) sia le copertine dei giochi."""

    def __init__(self, box_delegate, accent_color: str = "#f58a1f", parent: Optional[QWidget] = None, card_color: str = ""):
        super().__init__(parent)
        self.box_delegate = box_delegate
        self.accent_color = accent_color
        self.card_color = card_color

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        return self.box_delegate.sizeHint(option, index)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        if index.data(ROLE_ENTRY_KIND) != "folder":
            self.box_delegate.paint(painter, option, index)
            return

        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)

        rect = option.rect.adjusted(1, 1, -1, -1)
        selected = bool(option.state & QStyle.State_Selected)
        hovered = bool(option.state & QStyle.State_MouseOver)

        if selected:
            painter.setBrush(QColor(47, 54, 71, 235))
            painter.setPen(QPen(QColor(self.accent_color), 2.2))
            painter.drawRoundedRect(rect, 8, 8)
        elif hovered:
            painter.setBrush(QColor(35, 39, 51, 215))
            painter.setPen(QPen(QColor(255, 255, 255, 45), 1))
            painter.drawRoundedRect(rect, 8, 8)

        art_rect = QRect(rect.left() + 3, rect.top() + 3, rect.width() - 6, self.box_delegate.art_height - 6)
        if self.card_color and QColor(self.card_color).isValid():
            fc = QColor(self.card_color)
            fc.setAlpha(220)
            painter.setBrush(fc)
        else:
            painter.setBrush(QColor(24, 29, 42, 210))
        painter.setPen(QPen(QColor(self.accent_color if selected else "#343b4d"), 1.2))
        painter.drawRoundedRect(art_rect, 7, 7)

        icon: QIcon = index.data(Qt.DecorationRole)
        if isinstance(icon, QIcon) and not icon.isNull():
            ic_side = max(48, int(min(art_rect.width(), art_rect.height()) * 0.62))
            pm = icon.pixmap(QSize(ic_side, ic_side))
            if not pm.isNull():
                pm = pm.scaled(QSize(ic_side, ic_side), Qt.KeepAspectRatio, Qt.SmoothTransformation)
                pm.setDevicePixelRatio(1.0)
                lw, lh = pm.width(), pm.height()
                x = art_rect.left() + int((art_rect.width() - lw) // 2)
                y = art_rect.top() + int((art_rect.height() - lh) // 2) - 10
                painter.drawPixmap(x, y, pm)

        cnt = int(index.data(ROLE_FOLDER_COUNT) or 0)
        painter.setPen(QColor(self.accent_color) if selected else QColor("#9aa4b8"))
        painter.setFont(QFont("Segoe UI", 10, QFont.DemiBold))
        painter.drawText(art_rect.adjusted(6, 0, -6, -12), Qt.AlignBottom | Qt.AlignHCenter, f"{cnt} giochi")

        painter.setPen(QColor(self.accent_color))
        painter.setFont(QFont("Segoe UI", 11, QFont.Bold))
        painter.drawText(art_rect.adjusted(0, 6, -8, 0), Qt.AlignTop | Qt.AlignRight, "📁")

        title = str(index.data(Qt.DisplayRole) or "")
        text_h = self.box_delegate.title_box_height
        pt = self.box_delegate.title_font_pt
        text_rect = QRect(rect.left() + 4, rect.top() + self.box_delegate.art_height + 3, rect.width() - 8, text_h)
        painter.setPen(QColor("#ffffff") if selected else QColor("#e6e8ee"))
        painter.setFont(QFont("Segoe UI", pt, QFont.DemiBold if selected else QFont.Medium))
        elided = QFontMetrics(painter.font()).elidedText(title, Qt.ElideRight, text_rect.width())
        painter.drawText(text_rect, Qt.AlignHCenter | Qt.AlignTop, elided)

        painter.restore()


# ---------------------------------------------------------------------------
# Tastiera Virtuale per Ricerca col Pad / Tastiera
# ---------------------------------------------------------------------------

class _VirtualKeyboardSearchDialog(QDialog):
    """Campo di ricerca con tastiera virtuale navigabile da Pad (D-Pad/Stick + A/B/X/Y/Start)."""

    _ROWS = [
        ["1", "2", "3", "4", "5", "6", "7", "8", "9", "0"],
        ["Q", "W", "E", "R", "T", "Y", "U", "I", "O", "P"],
        ["A", "S", "D", "F", "G", "H", "J", "K", "L", "-"],
        ["Z", "X", "C", "V", "B", "N", "M", "⌫", "Spazio", "Svuota"],
        ["Annulla (B)", "✓ CERCA (Start)"],
    ]

    def __init__(
        self,
        initial_text: str = "",
        accent_color: str = "#f58a1f",
        include_subfolders: bool = True,
        has_subfolders: bool = True,
        title: str = "Cerca Gioco",
        placeholder: str = "Scrivi con la tastiera o usa il pad...",
        confirm_text: str = "✓ CERCA (Start)",
        show_subfolders_option: bool = True,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self._accent = accent_color
        self.search_text = initial_text
        self.include_subfolders = bool(include_subfolders and has_subfolders)
        self._has_subfolders = bool(has_subfolders)
        self._cur_r = 1
        self._cur_c = 0
        self._btns: list[list[QPushButton]] = []

        self.setWindowTitle(title)
        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.resize(860, 505 if show_subfolders_option else 470)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        card = QFrame()
        card.setStyleSheet(
            f"QFrame {{ background-color: rgba(16, 20, 30, 245); "
            f"border: 2px solid {self._accent}; border-radius: 16px; }}"
        )
        outer.addWidget(card)

        lay = QVBoxLayout(card)
        lay.setContentsMargins(24, 20, 24, 18)
        lay.setSpacing(14)

        hdr_text = t("bs_search_title") if show_subfolders_option else f"📁 {title.upper()}"
        hdr = QLabel(hdr_text)
        hdr.setStyleSheet("font-size: 20px; font-weight: bold; color: #ffffff; border: none; background: transparent;")
        lay.addWidget(hdr)

        self.edit = QLineEdit(initial_text)
        self.edit.setPlaceholderText(placeholder)
        self.edit.setMinimumHeight(48)
        self.edit.setStyleSheet(
            f"QLineEdit {{ background-color: #0e1118; color: #ffffff; border: 1.5px solid #3c4354; "
            f"border-radius: 10px; padding: 8px 14px; font-size: 20px; font-weight: bold; }} "
            f"QLineEdit:focus {{ border-color: {self._accent}; }}"
        )
        lay.addWidget(self.edit)

        self.sub_cb = QCheckBox(t("bs_search_subfolders"))
        self.sub_cb.setFocusPolicy(Qt.NoFocus)
        self.sub_cb.setCursor(Qt.PointingHandCursor if self._has_subfolders else Qt.ArrowCursor)
        self.sub_cb.setChecked(self.include_subfolders)
        self.sub_cb.setEnabled(self._has_subfolders)
        self.sub_cb.setStyleSheet(
            f"QCheckBox {{ color: #eef1f7; font-size: 14px; font-weight: bold; spacing: 8px; background: transparent; border: none; }} "
            f"QCheckBox:disabled {{ color: #4b5263; }} "
            f"QCheckBox::indicator {{ width: 18px; height: 18px; border-radius: 4px; border: 2px solid #7a8499; background-color: #12151c; }} "
            f"QCheckBox::indicator:checked {{ background-color: {self._accent}; border-color: {self._accent}; }} "
            f"QCheckBox::indicator:disabled {{ background-color: #10131a; border-color: #2b303d; }}"
        )
        if not self._has_subfolders:
            eff = QGraphicsOpacityEffect(self.sub_cb)
            eff.setOpacity(0.32)
            self.sub_cb.setGraphicsEffect(eff)
        if not show_subfolders_option:
            self.sub_cb.setVisible(False)
        lay.addWidget(self.sub_cb)

        grid = QGridLayout()
        grid.setSpacing(8)
        for r_idx, row_keys in enumerate(self._ROWS):
            row_btns: list[QPushButton] = []
            if r_idx < 4:
                for c_idx, key_lbl in enumerate(row_keys):
                    btn = QPushButton(key_lbl)
                    btn.setFocusPolicy(Qt.NoFocus)
                    btn.setCursor(Qt.PointingHandCursor)
                    btn.setMinimumHeight(48)
                    btn.clicked.connect(lambda _c=False, k=key_lbl, rr=r_idx, cc=c_idx: self._on_key_clicked(k, rr, cc))
                    grid.addWidget(btn, r_idx, c_idx)
                    row_btns.append(btn)
            else:
                cancel_btn = QPushButton(t("dlg_btn_cancel"))
                cancel_btn.setIcon(_make_abxy_icon("b", 22))
                cancel_btn.setIconSize(QSize(22, 22))
                cancel_btn.setFocusPolicy(Qt.NoFocus)
                cancel_btn.setCursor(Qt.PointingHandCursor)
                cancel_btn.setMinimumHeight(50)
                cancel_btn.clicked.connect(self.reject)
                ok_btn = QPushButton(confirm_text)
                ok_btn.setFocusPolicy(Qt.NoFocus)
                ok_btn.setCursor(Qt.PointingHandCursor)
                ok_btn.setMinimumHeight(50)
                ok_btn.clicked.connect(self._accept_search)
                grid.addWidget(cancel_btn, r_idx, 0, 1, 4)
                grid.addWidget(ok_btn, r_idx, 4, 1, 6)
                row_btns = [cancel_btn, ok_btn]
            self._btns.append(row_btns)
        lay.addLayout(grid)

        hint = _build_hints_bar(
            [
                (None, t("bs_hint_move")),
                ("a", "OK"),
                ("x", "⌫"),
                ("y", "␣"),
                (None, "[Start] OK"),
                ("b", t("dlg_btn_close")),
            ],
            framed=False,
            font_size=12,
            icon_size=20,
        )
        lay.addWidget(hint)

        self._refresh_focus_styles()

        self._poller = XInputPoller(self)
        self._poller.nav.connect(self._on_pad_nav)
        self._poller.action.connect(self._on_pad_action)
        self._poller.start()

    def _refresh_focus_styles(self) -> None:
        for r_idx, row_btns in enumerate(self._btns):
            for c_idx, btn in enumerate(row_btns):
                is_cur = (r_idx == self._cur_r and c_idx == self._cur_c)
                is_ok = (r_idx == 4 and c_idx == 1)
                if is_cur:
                    btn.setStyleSheet(
                        f"QPushButton {{ background-color: {self._accent}; color: #111318; "
                        f"border: 2px solid #ffffff; border-radius: 10px; font-size: 16px; font-weight: 900; }}"
                    )
                elif is_ok:
                    btn.setStyleSheet(
                        f"QPushButton {{ background-color: rgba(40, 48, 66, 230); color: {self._accent}; "
                        f"border: 1.5px solid {self._accent}; border-radius: 10px; font-size: 16px; font-weight: bold; }}"
                    )
                else:
                    btn.setStyleSheet(
                        "QPushButton { background-color: rgba(28, 34, 48, 220); color: #eef1f7; "
                        "border: 1px solid rgba(255, 255, 255, 34); border-radius: 10px; font-size: 15px; font-weight: bold; } "
                        f"QPushButton:hover {{ border-color: {self._accent}; }}"
                    )

    def _on_key_clicked(self, key: str, r_idx: int, c_idx: int) -> None:
        self._cur_r, self._cur_c = r_idx, c_idx
        self._refresh_focus_styles()
        self._press_key(key)

    def _press_key(self, key: str) -> None:
        if key == "⌫":
            self.edit.backspace()
        elif key == "Spazio":
            self.edit.insert(" ")
        elif key == "Svuota":
            self.edit.clear()
        elif key.startswith("Annulla"):
            self.reject()
        elif key.startswith("✓"):
            self._accept_search()
        else:
            self.edit.insert(key.lower())

    def _accept_search(self) -> None:
        self.search_text = self.edit.text().strip()
        self.include_subfolders = self.sub_cb.isChecked() if self._has_subfolders else False
        self.accept()

    def _on_pad_nav(self, direction: str) -> None:
        if direction == "up":
            self._cur_r = (self._cur_r - 1) % len(self._btns)
        elif direction == "down":
            self._cur_r = (self._cur_r + 1) % len(self._btns)
        elif direction == "left":
            self._cur_c = (self._cur_c - 1) % len(self._btns[self._cur_r])
        elif direction == "right":
            self._cur_c = (self._cur_c + 1) % len(self._btns[self._cur_r])
        self._cur_c = min(self._cur_c, len(self._btns[self._cur_r]) - 1)
        self._refresh_focus_styles()

    def _on_pad_action(self, act: str) -> None:
        if act == "a":
            key = self._ROWS[self._cur_r][self._cur_c]
            self._press_key(key)
        elif act == "b":
            self.reject()
        elif act == "x":
            self.edit.backspace()
        elif act == "y":
            self.edit.insert(" ")
        elif act in ("lb", "rb") and self._has_subfolders:
            self.sub_cb.setChecked(not self.sub_cb.isChecked())
        elif act == "start":
            self._accept_search()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        k = event.key()
        if k in (Qt.Key_Return, Qt.Key_Enter):
            self._accept_search()
            return
        if k == Qt.Key_Escape:
            self.reject()
            return
        super().keyPressEvent(event)

    def done(self, r: int) -> None:
        self._poller.stop()
        super().done(r)

    def closeEvent(self, event) -> None:
        self._poller.stop()
        super().closeEvent(event)


class _BigConfirmDialog(QDialog):
    """Finestra di conferma frameless navigabile con Pad (SX/DX, A, B) e Tastiera."""

    def __init__(
        self,
        parent: Optional[QWidget],
        title_text: str,
        body_text: str,
        confirm_label: str = "🗑 Elimina",
        accent_color: str = "#f58a1f",
    ):
        super().__init__(parent)
        self._accent = accent_color
        self._sel = 0  # 0=Annulla, 1=Conferma

        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setModal(True)
        self.resize(560, 250)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        card = QFrame()
        card.setStyleSheet(
            f"QFrame {{ background-color: rgba(16, 20, 30, 250); "
            f"border: 2px solid {accent_color}; border-radius: 16px; }}"
        )
        outer.addWidget(card)

        lay = QVBoxLayout(card)
        lay.setContentsMargins(28, 24, 28, 22)
        lay.setSpacing(14)

        t_lbl = QLabel(title_text)
        t_lbl.setWordWrap(True)
        t_lbl.setStyleSheet("font-size: 20px; font-weight: bold; color: #ffffff; border: none; background: transparent;")
        lay.addWidget(t_lbl)

        b_lbl = QLabel(body_text)
        b_lbl.setWordWrap(True)
        b_lbl.setStyleSheet("font-size: 15px; color: #b5bfd4; border: none; background: transparent;")
        lay.addWidget(b_lbl)

        lay.addStretch(1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(14)
        self.cancel_btn = QPushButton(t("btn_cancel_short"))
        self.cancel_btn.setIcon(_make_abxy_icon("b", 22))
        self.cancel_btn.setIconSize(QSize(22, 22))
        self.cancel_btn.setFocusPolicy(Qt.NoFocus)
        self.cancel_btn.setCursor(Qt.PointingHandCursor)
        self.cancel_btn.clicked.connect(self.reject)

        self.ok_btn = QPushButton(confirm_label)
        self.ok_btn.setIcon(_make_abxy_icon("a", 22))
        self.ok_btn.setIconSize(QSize(22, 22))
        self.ok_btn.setFocusPolicy(Qt.NoFocus)
        self.ok_btn.setCursor(Qt.PointingHandCursor)
        self.ok_btn.clicked.connect(self.accept)

        btn_row.addWidget(self.cancel_btn, 1)
        btn_row.addWidget(self.ok_btn, 1)
        lay.addLayout(btn_row)

        hint = _build_hints_bar(
            [
                (None, "[SX / DX] Scegli"),
                ("a", "Conferma"),
                ("b", "Annulla"),
            ],
            framed=False,
            font_size=12,
            icon_size=20,
        )
        lay.addWidget(hint)

        self._refresh_styles()

        self._poller = XInputPoller(self)
        self._poller.nav.connect(self._on_pad_nav)
        self._poller.action.connect(self._on_pad_action)
        self._poller.start()

    def _refresh_styles(self) -> None:
        self.cancel_btn.setStyleSheet(
            f"QPushButton {{ background-color: rgba(245, 138, 31, 45); color: #ffffff; border: 2px solid {self._accent}; "
            f"border-radius: 10px; padding: 12px 18px; font-size: 15px; font-weight: bold; }}"
            if self._sel == 0 else
            "QPushButton { background-color: #232938; color: #dce2ee; border: 1.5px solid rgba(255,255,255,35); "
            "border-radius: 10px; padding: 12px 18px; font-size: 15px; font-weight: bold; }"
        )
        self.ok_btn.setStyleSheet(
            f"QPushButton {{ background-color: #e05252; color: #ffffff; border: 2px solid {self._accent}; "
            f"border-radius: 10px; padding: 12px 18px; font-size: 15px; font-weight: bold; }}"
            if self._sel == 1 else
            "QPushButton { background-color: rgba(56, 30, 36, 220); color: #f5b5b5; border: 1.5px solid rgba(224,82,82,110); "
            "border-radius: 10px; padding: 12px 18px; font-size: 15px; font-weight: bold; }"
        )

    def _on_pad_nav(self, direction: str) -> None:
        if direction in ("left", "right"):
            self._sel = 1 - self._sel
            self._refresh_styles()

    def _on_pad_action(self, act: str) -> None:
        if act == "a":
            if self._sel == 1:
                self.accept()
            else:
                self.reject()
        elif act == "b":
            self.reject()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        k = event.key()
        if k in (Qt.Key_Left, Qt.Key_Right):
            self._sel = 1 - self._sel
            self._refresh_styles()
            return
        if k in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            if self._sel == 1:
                self.accept()
            else:
                self.reject()
            return
        if k == Qt.Key_Escape:
            self.reject()
            return
        super().keyPressEvent(event)

    def done(self, r: int) -> None:
        self._poller.stop()
        super().done(r)

    def closeEvent(self, event) -> None:
        self._poller.stop()
        super().closeEvent(event)


class _BigFavoriteFolderDialog(QDialog):
    """Dialog cartelle preferiti navigabile con Pad (Su/Giù/SX/DX, A, B, X, Y) e Tastiera."""

    def __init__(
        self,
        parent: Optional[QWidget],
        db: Database,
        game_id: int,
        game_title: str,
        accent_color: str = "#f58a1f",
    ):
        super().__init__(parent)
        self.db = db
        self.game_id = game_id
        self._accent = accent_color
        self._checked_ids: set[int] = db.get_game_favorite_folder_ids(game_id)
        self.selected_folder_ids: list[int] = []
        self._focus_col: int = 0  # 0=spunta cartella, 1=rinomina, 2=elimina
        self._row_widgets: list[tuple[int, str, QFrame, QCheckBox, QPushButton, QPushButton]] = []

        self.setWindowTitle(t("tab_favorites"))
        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setModal(True)
        self.resize(860, 580)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        card = QFrame()
        card.setStyleSheet(
            f"QFrame {{ background-color: rgba(16, 20, 30, 248); "
            f"border: 2px solid {accent_color}; border-radius: 16px; }}"
        )
        outer.addWidget(card)

        lay = QVBoxLayout(card)
        lay.setContentsMargins(26, 22, 26, 20)
        lay.setSpacing(16)

        lbl = QLabel(t("bs_fav_choose", game_title=game_title))
        lbl.setWordWrap(True)
        lbl.setStyleSheet("font-size: 20px; font-weight: bold; color: #ffffff; border: none; background: transparent;")
        lay.addWidget(lbl)

        self.list_w = QListWidget()
        self.list_w.setSelectionMode(QAbstractItemView.SingleSelection)
        self.list_w.setIconSize(QSize(36, 36))
        self.list_w.setStyleSheet(
            "QListWidget { background-color: #191e29; border: 1px solid rgba(255,255,255,30); border-radius: 12px; padding: 8px; outline: 0; }"
            "QListWidget::item { background: transparent; border: none; padding: 3px 0px; }"
            "QListWidget::item:selected { background: transparent; border: none; }"
        )
        self.list_w.currentRowChanged.connect(self._on_row_changed)
        self.list_w.installEventFilter(self)
        lay.addWidget(self.list_w, 1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        btn_css = (
            f"QPushButton {{ background-color: #232938; color: #eef1f7; border: 1.5px solid rgba(255,255,255,38); "
            f"border-radius: 10px; padding: 10px 16px; font-size: 14px; font-weight: bold; }} "
            f"QPushButton:hover {{ border-color: {accent_color}; }}"
        )
        new_btn = QPushButton(t("fav_new_folder"))
        new_btn.setIcon(_make_abxy_icon("y", 22))
        new_btn.setIconSize(QSize(22, 22))
        new_btn.setFocusPolicy(Qt.NoFocus)
        new_btn.setStyleSheet(btn_css)
        new_btn.clicked.connect(self._create_new_folder)
        btn_row.addWidget(new_btn)

        rem_btn = QPushButton(t("bs_fav_remove_all"))
        rem_btn.setIcon(_make_abxy_icon("x", 22))
        rem_btn.setIconSize(QSize(22, 22))
        rem_btn.setFocusPolicy(Qt.NoFocus)
        rem_btn.setStyleSheet(btn_css)
        rem_btn.clicked.connect(self._remove_all)
        btn_row.addWidget(rem_btn)

        btn_row.addStretch(1)
        close_btn = QPushButton(t("dlg_btn_close"))
        close_btn.setIcon(_make_abxy_icon("b", 22))
        close_btn.setIconSize(QSize(22, 22))
        close_btn.setFocusPolicy(Qt.NoFocus)
        close_btn.setStyleSheet(
            f"QPushButton {{ background-color: {accent_color}; color: #10131a; border: none; "
            f"border-radius: 10px; padding: 10px 24px; font-size: 15px; font-weight: bold; }}"
        )
        close_btn.clicked.connect(self._confirm)
        btn_row.addWidget(close_btn)
        lay.addLayout(btn_row)

        hint = _build_hints_bar(
            [
                (None, "[Su / Giù] Cartella"),
                (None, "[DX / SX] Rinomina / Elimina"),
                ("a", "Seleziona"),
                ("y", "Nuova Cartella"),
                ("x", "Rimuovi tutti"),
                ("b", "Chiudi"),
            ],
            framed=False,
            font_size=13,
            icon_size=22,
        )
        lay.addWidget(hint)

        self._reload()

        self._poller = XInputPoller(self)
        self._poller.nav.connect(self._on_pad_nav)
        self._poller.action.connect(self._on_pad_action)
        self._poller.start()

    def _on_folder_toggled(self, fid: int, checked: bool, row_idx: int) -> None:
        if checked:
            self._checked_ids.add(int(fid))
        else:
            self._checked_ids.discard(int(fid))
        self.db.set_game_favorite_folders(self.game_id, sorted(self._checked_ids))
        if self.list_w.currentRow() != row_idx:
            self.list_w.setCurrentRow(row_idx)
        else:
            self._refresh_row_buttons()

    def _on_row_changed(self, _row: int) -> None:
        self._focus_col = 0
        self._refresh_row_buttons()

    def _refresh_row_buttons(self) -> None:
        cur_row = self.list_w.currentRow()
        for r_idx, (_fid, _fname, folder_box, _cb, ren_btn, del_btn) in enumerate(self._row_widgets):
            is_cur = (r_idx == cur_row)
            folder_active = is_cur and self._focus_col == 0
            ren_active = is_cur and self._focus_col == 1
            del_active = is_cur and self._focus_col == 2

            folder_box.setStyleSheet(
                f"QFrame {{ background-color: rgba(245, 138, 31, 40); border: 2px solid {self._accent}; border-radius: 8px; }}"
                if folder_active else
                "QFrame { background: transparent; border: 2px solid transparent; border-radius: 8px; }"
            )
            ren_btn.setStyleSheet(
                f"QPushButton {{ background-color: rgba(245, 138, 31, 55); color: #ffffff; border: 2px solid {self._accent}; "
                f"border-radius: 8px; padding: 8px 14px; font-size: 14px; font-weight: bold; }}"
                if ren_active else
                "QPushButton { background-color: rgba(35, 41, 56, 200); color: #dce2ee; "
                "border: 1px solid rgba(255,255,255,30); border-radius: 8px; padding: 8px 14px; font-size: 14px; font-weight: 600; } "
                f"QPushButton:hover {{ border-color: {self._accent}; }}"
            )
            del_btn.setStyleSheet(
                f"QPushButton {{ background-color: rgba(224, 82, 82, 110); color: #ffffff; border: 2px solid {self._accent}; "
                f"border-radius: 8px; padding: 8px 14px; font-size: 14px; font-weight: bold; }}"
                if del_active else
                "QPushButton { background-color: rgba(56, 30, 36, 200); color: #f5b5b5; "
                "border: 1px solid rgba(224,82,82,90); border-radius: 8px; padding: 8px 14px; font-size: 14px; font-weight: 600; } "
                "QPushButton:hover { border-color: #e05252; }"
            )

    def _reload(self, select_row: int = 0) -> None:
        self.list_w.blockSignals(True)
        self.list_w.clear()
        self._row_widgets.clear()
        cb_css = (
            f"QCheckBox {{ color: #eef1f7; font-size: 18px; font-weight: bold; spacing: 14px; background: transparent; border: none; }}"
            f"QCheckBox::indicator {{ width: 26px; height: 26px; border-radius: 6px; border: 2px solid #7a8499; background-color: #10131a; }}"
            f"QCheckBox::indicator:checked {{ background-color: {self._accent}; border-color: {self._accent}; }}"
        )
        for r_idx, f in enumerate(self.db.list_favorite_folders()):
            fid = int(f["id"])
            fname = str(f["name"])
            it = QListWidgetItem("")
            raw_ic = f["icon_path"] if "icon_path" in f.keys() else ""
            ic_abs = self.db.resolve(raw_ic) if raw_ic else ""
            ic = QIcon(ic_abs) if (ic_abs and os.path.isfile(ic_abs)) else self.style().standardIcon(QStyle.SP_DirIcon)
            it.setData(Qt.UserRole, fid)
            it.setFlags(Qt.ItemIsSelectable | Qt.ItemIsEnabled)
            it.setSizeHint(QSize(0, 62))
            self.list_w.addItem(it)

            row_w = QWidget()
            row_w.setStyleSheet("background: transparent;")
            rw_lay = QHBoxLayout(row_w)
            rw_lay.setContentsMargins(2, 3, 4, 3)
            rw_lay.setSpacing(10)

            folder_box = QFrame()
            fb_lay = QHBoxLayout(folder_box)
            fb_lay.setContentsMargins(14, 6, 14, 6)
            fb_lay.setSpacing(10)
            folder_cb = QCheckBox(fname)
            folder_cb.setIcon(ic)
            folder_cb.setIconSize(QSize(32, 32))
            folder_cb.setFocusPolicy(Qt.NoFocus)
            folder_cb.setStyleSheet(cb_css)
            folder_cb.setChecked(fid in self._checked_ids)
            folder_cb.toggled.connect(lambda chk, f_id=fid, ri=r_idx: self._on_folder_toggled(f_id, chk, ri))
            fb_lay.addWidget(folder_cb, 1)
            rw_lay.addWidget(folder_box, 1)

            ren_btn = QPushButton(t("bs_fav_rename"))
            ren_btn.setFocusPolicy(Qt.NoFocus)
            ren_btn.setCursor(Qt.PointingHandCursor)
            ren_btn.clicked.connect(lambda _c=False, f_id=fid, fn=fname: self._rename_folder(f_id, fn))
            rw_lay.addWidget(ren_btn)

            del_btn = QPushButton(t("bs_fav_delete"))
            del_btn.setFocusPolicy(Qt.NoFocus)
            del_btn.setCursor(Qt.PointingHandCursor)
            del_btn.clicked.connect(lambda _c=False, f_id=fid, fn=fname: self._delete_folder(f_id, fn))
            rw_lay.addWidget(del_btn)

            self.list_w.setItemWidget(it, row_w)
            self._row_widgets.append((fid, fname, folder_box, folder_cb, ren_btn, del_btn))

        self.list_w.blockSignals(False)
        self._focus_col = 0
        if self.list_w.count() > 0:
            self.list_w.setCurrentRow(min(max(0, select_row), self.list_w.count() - 1))
        self._refresh_row_buttons()
        self.list_w.setFocus()

    def _toggle_current_row(self) -> None:
        row = self.list_w.currentRow()
        if not (0 <= row < len(self._row_widgets)):
            return
        folder_cb = self._row_widgets[row][3]
        folder_cb.setChecked(not folder_cb.isChecked())

    def _rename_folder(self, folder_id: int, current_name: str) -> None:
        cur_row = max(0, self.list_w.currentRow())
        self._poller.set_paused(True)
        try:
            vk = _VirtualKeyboardSearchDialog(
                current_name,
                self._accent,
                include_subfolders=False,
                has_subfolders=False,
                title="Rinomina Cartella Preferiti",
                placeholder="Nuovo nome cartella...",
                confirm_text="✓ SALVA (Start)",
                show_subfolders_option=False,
                parent=self,
            )
            if vk.exec() != _VirtualKeyboardSearchDialog.Accepted or not vk.search_text.strip():
                return
            self.db.rename_favorite_folder(folder_id, vk.search_text.strip())
            self._reload(select_row=cur_row)
        finally:
            self._poller.set_paused(False)

    def _delete_folder(self, folder_id: int, folder_name: str = "") -> None:
        cur_row = max(0, self.list_w.currentRow())
        self._poller.set_paused(True)
        try:
            dlg = _BigConfirmDialog(
                self,
                t("fav_delete_folder"),
                t("fav_delete_confirm", name=folder_name),
                confirm_label="🗑 Elimina",
                accent_color=self._accent,
            )
            if dlg.exec() != _BigConfirmDialog.Accepted:
                return
        finally:
            self._poller.set_paused(False)
        self.db.delete_favorite_folder(folder_id)
        self._checked_ids.discard(folder_id)
        self._reload(select_row=cur_row)

    def _create_new_folder(self) -> None:
        self._poller.set_paused(True)
        try:
            vk = _VirtualKeyboardSearchDialog(
                "",
                self._accent,
                include_subfolders=False,
                has_subfolders=False,
                title="Nuova Cartella Preferiti",
                placeholder="Digita il nome della cartella...",
                confirm_text="✓ CREA (Start)",
                show_subfolders_option=False,
                parent=self,
            )
            if vk.exec() != _VirtualKeyboardSearchDialog.Accepted or not vk.search_text.strip():
                return
            fid = self.db.create_favorite_folder(vk.search_text.strip())
            self._checked_ids.add(fid)
            self.db.set_game_favorite_folders(self.game_id, sorted(self._checked_ids))
            self._reload(select_row=self.list_w.count())
        finally:
            self._poller.set_paused(False)

    def _remove_all(self) -> None:
        self._checked_ids.clear()
        self.selected_folder_ids = []
        self.db.set_game_favorite_folders(self.game_id, [])
        self._reload(select_row=max(0, self.list_w.currentRow()))

    def _confirm(self) -> None:
        self.selected_folder_ids = sorted(self._checked_ids)
        self.accept()

    def _activate_focused(self) -> None:
        row = self.list_w.currentRow()
        if not (0 <= row < len(self._row_widgets)):
            return
        fid, fname, _fb, _cb, _ren, _del = self._row_widgets[row]
        if self._focus_col == 0:
            self._toggle_current_row()
        elif self._focus_col == 1:
            self._rename_folder(fid, fname)
        elif self._focus_col == 2:
            self._delete_folder(fid, fname)

    def _on_pad_nav(self, direction: str) -> None:
        cnt = self.list_w.count()
        if cnt <= 0:
            return
        row = self.list_w.currentRow()
        if direction == "up":
            self._focus_col = 0
            self.list_w.setCurrentRow((row - 1) % cnt)
            self._refresh_row_buttons()
        elif direction == "down":
            self._focus_col = 0
            self.list_w.setCurrentRow((row + 1) % cnt)
            self._refresh_row_buttons()
        elif direction == "right":
            self._focus_col = min(2, self._focus_col + 1)
            self._refresh_row_buttons()
        elif direction == "left":
            self._focus_col = max(0, self._focus_col - 1)
            self._refresh_row_buttons()

    def _on_pad_action(self, act: str) -> None:
        if act == "a":
            self._activate_focused()
        elif act == "b":
            self._confirm()
        elif act == "x":
            self._remove_all()
        elif act == "y":
            self._create_new_folder()

    def eventFilter(self, obj, event) -> bool:
        if obj is getattr(self, "detail_photo_lbl", None) and event.type() == QEvent.Resize:
            if hasattr(self, "detail_video"):
                self.detail_video.setGeometry(self.detail_photo_lbl.rect())
            return False
        if obj is self.list_w and event.type() == QEvent.KeyPress:
            k = event.key()
            if k == Qt.Key_Up:
                self._on_pad_nav("up")
                return True
            if k == Qt.Key_Down:
                self._on_pad_nav("down")
                return True
            if k == Qt.Key_Right:
                self._on_pad_nav("right")
                return True
            if k == Qt.Key_Left:
                self._on_pad_nav("left")
                return True
            if k in (Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter):
                self._activate_focused()
                return True
            if k == Qt.Key_Escape:
                self._confirm()
                return True
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        k = event.key()
        if k == Qt.Key_Escape:
            self._confirm()
            return
        super().keyPressEvent(event)

    def done(self, r: int) -> None:
        self._poller.stop()
        super().done(r)

    def closeEvent(self, event) -> None:
        self._poller.stop()
        super().closeEvent(event)


class _ConsoleSettingsMenuDialog(QDialog):
    """Menu impostazioni rapido in Modalita Console navigabile col pad."""

    def __init__(self, accent_color: str = "#f58a1f", parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._accent = accent_color or "#f58a1f"
        self.choice: str = ""
        self._focus_idx: int = 0
        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setModal(True)
        self.setMinimumWidth(420)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        card = QFrame()
        card.setStyleSheet(
            "QFrame { background-color: #141925; border: 2px solid #3c465c; border-radius: 16px; }"
        )
        lay = QVBoxLayout(card)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(12)

        from dialogs.settings import _make_settings_icon
        from ui.widgets import make_gear_icon

        hdr_row = QHBoxLayout()
        hdr_row.setSpacing(10)
        hdr_ico = QLabel()
        hdr_ico.setPixmap(make_gear_icon(self._accent, 22).pixmap(22, 22))
        hdr_ico.setStyleSheet("border: none; background: transparent;")
        hdr = QLabel(t("bs_settings_title"))
        hdr.setStyleSheet("font-size: 20px; font-weight: bold; color: #ffffff; border: none; background: transparent;")
        hdr_row.addWidget(hdr_ico)
        hdr_row.addWidget(hdr, 1)
        lay.addLayout(hdr_row)

        self._make_settings_icon = _make_settings_icon
        self._items: list[tuple[str, QPushButton]] = []
        for cid, label in (
            ("appearance", f" {t('bs_settings_appearance')}"),
            ("exit", t("bs_settings_exit")),
            ("", t("btn_close")),
        ):
            btn = QPushButton(label)
            if cid == "appearance":
                btn.setIconSize(QSize(20, 20))
            btn.setFocusPolicy(Qt.NoFocus)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setMinimumHeight(48)
            btn.clicked.connect(lambda _c=False, c=cid: self._pick(c))
            lay.addWidget(btn)
            self._items.append((cid, btn))

        hint = QLabel(t("bs_settings_hint"))
        hint.setAlignment(Qt.AlignCenter)
        hint.setStyleSheet("font-size: 12px; color: #9aa4b8; border: none; background: transparent; padding-top: 4px;")
        lay.addWidget(hint)
        outer.addWidget(card)

        self._refresh_focus()
        self._poller = XInputPoller(self)
        self._poller.nav.connect(self._on_nav)
        self._poller.action.connect(self._on_action)
        self._poller.start()

    def _refresh_focus(self) -> None:
        for i, (cid, btn) in enumerate(self._items):
            active = i == self._focus_idx
            if cid == "appearance":
                btn.setIcon(QIcon(self._make_settings_icon("palette", "#111318" if active else self._accent, 20)))
            if active:
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: {self._accent}; color: #111318; border: 2px solid #ffffff; "
                    "border-radius: 10px; font-size: 16px; font-weight: bold; padding: 8px 16px; text-align: left; }}"
                )
            else:
                btn.setStyleSheet(
                    "QPushButton { background-color: #1c2231; color: #eef1f7; border: 2px solid #30384b; "
                    "border-radius: 10px; font-size: 16px; font-weight: bold; padding: 8px 16px; text-align: left; } "
                    f"QPushButton:hover {{ border-color: {self._accent}; }}"
                )

    def _pick(self, cid: str) -> None:
        self.choice = cid
        if cid:
            self.accept()
        else:
            self.reject()

    def _on_nav(self, d: str) -> None:
        if d in ("up", "down"):
            self._focus_idx = (self._focus_idx + (-1 if d == "up" else 1)) % len(self._items)
            self._refresh_focus()

    def _on_action(self, act: str) -> None:
        if act == "a":
            self._pick(self._items[self._focus_idx][0])
        elif act in ("b", "back", "start"):
            self.reject()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        k = event.key()
        if k == Qt.Key_Up:
            self._on_nav("up")
        elif k == Qt.Key_Down:
            self._on_nav("down")
        elif k in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self._on_action("a")
        elif k == Qt.Key_Escape:
            self.reject()
        else:
            super().keyPressEvent(event)

    def done(self, r: int) -> None:
        self._poller.stop()
        super().done(r)

    def closeEvent(self, event) -> None:
        self._poller.stop()
        super().closeEvent(event)


class _ConsoleColorPickerDialog(QDialog):
    """Selettore colori completo a griglia navigabile col pad."""

    _PALETTE = (
        "#f58a1f", "#ff6b35", "#ef4444", "#ec4899", "#a855f7", "#6366f1", "#3b82f6", "#06b6d4",
        "#fb923c", "#f97316", "#dc2626", "#db2777", "#9333ea", "#4f46e5", "#2563eb", "#0891b2",
        "#facc15", "#eab308", "#84cc16", "#22c55e", "#10b981", "#14b8a6", "#0ea5e9", "#38bdf8",
        "#78350f", "#7f1d1d", "#701a75", "#4c1d95", "#1e3a8a", "#164e63", "#14532d", "#365314",
        "#ffffff", "#cbd5e1", "#64748b", "#334155", "#1e293b", "#181d29", "#141925", "#0b0e14",
    )

    def __init__(self, initial: QColor, accent_color: str = "#f58a1f", parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._accent = accent_color or "#f58a1f"
        self.selected_color: QColor = initial if initial.isValid() else QColor("#f58a1f")
        self._idx: int = 0
        init_hex = self.selected_color.name().lower()
        for i, h in enumerate(self._PALETTE):
            if h.lower() == init_hex:
                self._idx = i
                break

        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setModal(True)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        card = QFrame()
        card.setStyleSheet("QFrame { background-color: #141925; border: 2px solid #3c465c; border-radius: 16px; }")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(24, 20, 24, 18)
        lay.setSpacing(14)

        top = QHBoxLayout()
        hdr = QLabel(t("app_accent_pick"))
        hdr.setStyleSheet("font-size: 18px; font-weight: bold; color: #ffffff; border: none; background: transparent;")
        self._prev_lbl = QLabel("")
        self._prev_lbl.setFixedSize(90, 28)
        self._prev_lbl.setAlignment(Qt.AlignCenter)
        top.addWidget(hdr)
        top.addStretch(1)
        top.addWidget(self._prev_lbl)
        lay.addLayout(top)

        grid = QGridLayout()
        grid.setSpacing(8)
        self._btns: list[QPushButton] = []
        for i, hex_c in enumerate(self._PALETTE):
            b = QPushButton("")
            b.setFixedSize(46, 36)
            b.setFocusPolicy(Qt.NoFocus)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _c=False, idx=i: self._pick(idx))
            grid.addWidget(b, i // 8, i % 8)
            self._btns.append(b)
        lay.addLayout(grid)

        hint = QLabel(t("bs_settings_hint"))
        hint.setAlignment(Qt.AlignCenter)
        hint.setStyleSheet("font-size: 12px; color: #9aa4b8; border: none; background: transparent;")
        lay.addWidget(hint)
        outer.addWidget(card)

        self._refresh()
        self._poller = XInputPoller(self)
        self._poller.nav.connect(self._on_nav)
        self._poller.action.connect(self._on_action)
        self._poller.start()

    def _refresh(self) -> None:
        cur_hex = self._PALETTE[self._idx]
        self._prev_lbl.setText(cur_hex.upper())
        lum = QColor(cur_hex).lightness()
        fg = "#111318" if lum > 150 else "#ffffff"
        self._prev_lbl.setStyleSheet(
            f"background-color: {cur_hex}; color: {fg}; border: 1px solid #475569; "
            "border-radius: 6px; font-size: 12px; font-weight: bold;"
        )
        for i, b in enumerate(self._btns):
            hc = self._PALETTE[i]
            sel = i == self._idx
            b.setStyleSheet(
                f"QPushButton {{ background-color: {hc}; "
                f"border: {'3px solid #ffffff' if sel else '1px solid #3c465c'}; "
                "border-radius: 8px; outline: none; }}"
            )

    def _pick(self, idx: int) -> None:
        self._idx = idx
        self.selected_color = QColor(self._PALETTE[idx])
        self.accept()

    def _on_nav(self, d: str) -> None:
        cols = 8
        n = len(self._PALETTE)
        if d == "left":
            self._idx = (self._idx - 1) % n
        elif d == "right":
            self._idx = (self._idx + 1) % n
        elif d == "up":
            self._idx = (self._idx - cols) % n
        elif d == "down":
            self._idx = (self._idx + cols) % n
        self._refresh()

    def _on_action(self, act: str) -> None:
        if act == "a":
            self._pick(self._idx)
        elif act in ("b", "back"):
            self.reject()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        k = event.key()
        if k == Qt.Key_Left:
            self._on_nav("left")
        elif k == Qt.Key_Right:
            self._on_nav("right")
        elif k == Qt.Key_Up:
            self._on_nav("up")
        elif k == Qt.Key_Down:
            self._on_nav("down")
        elif k in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self._on_action("a")
        elif k == Qt.Key_Escape:
            self.reject()
        else:
            super().keyPressEvent(event)

    def done(self, r: int) -> None:
        self._poller.stop()
        super().done(r)

    def closeEvent(self, event) -> None:
        self._poller.stop()
        super().closeEvent(event)


class _ConsoleAppearanceDialog(QDialog):
    """Finestra semplificata per l'aspetto della Modalita Console, navigabile col pad."""

    _ACCENT_SWATCHES = ("#f58a1f", "#3b82f6", "#10b981", "#ef4444", "#a855f7", "#ec4899", "#eab308", "#06b6d4")
    _BAR_SWATCHES = ("", "#181d29", "#0f172a", "#1e1b2e", "#162620", "#2a1818", "#27272a")
    _CARD_SWATCHES = ("", "#191d26", "#1e293b", "#261e38", "#182c25", "#2e1c1c", "#27272a")

    def __init__(self, config, parent: Optional[QWidget] = None, on_preview: Optional[Callable[[], None]] = None):
        super().__init__(parent)
        self.config = config
        self._on_preview = on_preview
        self._orig_cfg = {
            k: self.config.data.get(k)
            for k in ("bs_theme", "bs_detail_layout", "bs_accent_color", "bs_bar_color", "bs_card_color")
            if k in self.config.data
        }
        self._removed_keys = [
            k for k in ("bs_theme", "bs_detail_layout", "bs_accent_color", "bs_bar_color", "bs_card_color")
            if k not in self.config.data
        ]
        self._theme = self.config.get("bs_theme", "dark") or "dark"
        self._layout = (self.config.get("bs_detail_layout", "classic") or "classic").strip().lower()
        if self._layout not in ("classic", "hero", "showcase"):
            self._layout = "classic"
        self._accent = (
            self.config.get("bs_accent_color", "")
            or self.config.get("accent_color", "#f58a1f")
            or "#f58a1f"
        )
        self._bar_color = self.config.get("bs_bar_color", "") or ""
        self._card_color = self.config.get("bs_card_color", "") or ""

        self._row_idx: int = 0
        self._col_idx: int = 1  # per la riga pulsanti in basso, default su Salva
        self._swatch_idx: dict[str, int] = {}

        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setModal(True)
        self.setMinimumWidth(760)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        card = QFrame()
        card.setStyleSheet(
            "QFrame { background-color: #141925; border: 2px solid #3c465c; border-radius: 16px; }"
        )
        lay = QVBoxLayout(card)
        lay.setContentsMargins(26, 22, 26, 20)
        lay.setSpacing(14)

        from dialogs.settings import _make_settings_icon

        hdr_row = QHBoxLayout()
        hdr_row.setSpacing(10)
        hdr_ico = QLabel()
        hdr_ico.setPixmap(_make_settings_icon("palette", self._accent, 22))
        hdr_ico.setStyleSheet("border: none; background: transparent;")
        hdr = QLabel(t("bs_settings_appearance"))
        hdr.setStyleSheet("font-size: 21px; font-weight: bold; color: #ffffff; border: none; background: transparent;")
        hdr_row.addWidget(hdr_ico)
        hdr_row.addWidget(hdr, 1)
        lay.addLayout(hdr_row)

        self._row_frames: list[QFrame] = []

        def _make_row(label_txt: str) -> tuple[QFrame, QHBoxLayout]:
            fr = QFrame()
            rl = QHBoxLayout(fr)
            rl.setContentsMargins(14, 10, 14, 10)
            rl.setSpacing(12)
            lb = QLabel(label_txt)
            lb.setMinimumWidth(175)
            lb.setStyleSheet("font-size: 15px; font-weight: bold; color: #eef1f7; border: none; background: transparent;")
            rl.addWidget(lb)
            lay.addWidget(fr)
            self._row_frames.append(fr)
            return fr, rl

        # Riga 0: Tema
        _, r0 = _make_row(t("app_theme_lbl"))
        self._theme_opts = [("dark", t("app_theme_dark")), ("light", t("app_theme_light"))]
        self._theme_prev = QPushButton("◀")
        self._theme_val = QLabel("")
        self._theme_val.setAlignment(Qt.AlignCenter)
        self._theme_val.setStyleSheet("font-size: 15px; font-weight: bold; color: #ffffff; border: none; background: transparent;")
        self._theme_next = QPushButton("▶")
        for b in (self._theme_prev, self._theme_next):
            b.setFixedSize(36, 34)
            b.setFocusPolicy(Qt.NoFocus)
            b.setCursor(Qt.PointingHandCursor)
        self._theme_prev.clicked.connect(lambda: self._cycle_theme(-1))
        self._theme_next.clicked.connect(lambda: self._cycle_theme(+1))
        r0.addWidget(self._theme_prev)
        r0.addWidget(self._theme_val, 1)
        r0.addWidget(self._theme_next)

        # Riga 1: Layout scheda gioco
        _, r1 = _make_row(t("bs_layout_lbl"))
        self._layout_opts = [
            ("classic", t("bs_layout_classic")),
            ("hero", t("bs_layout_hero")),
            ("showcase", t("bs_layout_showcase")),
        ]
        self._layout_prev = QPushButton("◀")
        self._layout_val = QLabel("")
        self._layout_val.setAlignment(Qt.AlignCenter)
        self._layout_val.setStyleSheet("font-size: 15px; font-weight: bold; color: #ffffff; border: none; background: transparent;")
        self._layout_next = QPushButton("▶")
        for b in (self._layout_prev, self._layout_next):
            b.setFixedSize(36, 34)
            b.setFocusPolicy(Qt.NoFocus)
            b.setCursor(Qt.PointingHandCursor)
        self._layout_prev.clicked.connect(lambda: self._cycle_layout(-1))
        self._layout_next.clicked.connect(lambda: self._cycle_layout(+1))
        r1.addWidget(self._layout_prev)
        r1.addWidget(self._layout_val, 1)
        r1.addWidget(self._layout_next)

        # Righe 2..4: Colori interfaccia (swatch selezionabili col pad + pulsante personalizzato)
        self._swatch_btns: dict[str, list[tuple[str, QPushButton]]] = {}
        for key, caption, palette in (
            ("accent", t("app_accent_lbl"), self._ACCENT_SWATCHES),
            ("bar", t("app_menubar_lbl"), self._BAR_SWATCHES),
            ("card", t("app_card_lbl"), self._CARD_SWATCHES),
        ):
            _, rr = _make_row(caption)
            btns: list[tuple[str, QPushButton]] = []
            for idx_s, col in enumerate(palette):
                sb = QPushButton(t("bs_color_theme_default") if not col else "")
                sb.setFixedSize(128 if not col else 36, 36)
                sb.setFocusPolicy(Qt.NoFocus)
                sb.setCursor(Qt.PointingHandCursor)
                sb.clicked.connect(lambda _c=False, k=key, v=col, i=idx_s: self._select_color(k, v, i))
                rr.addWidget(sb)
                btns.append((col, sb))
            cust = QPushButton("🎨")
            cust.setFixedSize(46, 36)
            cust.setFocusPolicy(Qt.NoFocus)
            cust.setCursor(Qt.PointingHandCursor)
            cust.clicked.connect(lambda _c=False, k=key, i=len(btns): self._pick_custom_color(k, i))
            rr.addWidget(cust)
            btns.append(("__custom__", cust))
            rr.addStretch(1)
            self._swatch_btns[key] = btns
            self._swatch_idx[key] = 0

        # Riga 5: Azioni (Ripristina predefiniti, Salva, Chiudi)
        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 6, 0, 0)
        btn_row.setSpacing(12)
        self._reset_btn = QPushButton(t("app_bs_reset"))
        self._save_btn = QPushButton(t("btn_save"))
        self._close_btn = QPushButton(t("btn_close"))
        for b in (self._reset_btn, self._save_btn, self._close_btn):
            b.setFocusPolicy(Qt.NoFocus)
            b.setCursor(Qt.PointingHandCursor)
            b.setMinimumHeight(44)
        self._reset_btn.clicked.connect(self._reset_defaults)
        self._save_btn.clicked.connect(self._save_and_close)
        self._close_btn.clicked.connect(self._cancel_and_restore)
        btn_row.addWidget(self._reset_btn)
        btn_row.addStretch(1)
        btn_row.addWidget(self._save_btn)
        btn_row.addWidget(self._close_btn)
        lay.addLayout(btn_row)
        self._action_btns = [self._reset_btn, self._save_btn, self._close_btn]

        hint = QLabel(t("bs_settings_hint"))
        hint.setAlignment(Qt.AlignCenter)
        hint.setStyleSheet("font-size: 12px; color: #9aa4b8; border: none; background: transparent;")
        lay.addWidget(hint)
        outer.addWidget(card)

        self._sync_swatch_indices()
        self._refresh_ui()

        self._poller = XInputPoller(self)
        self._poller.nav.connect(self._on_nav)
        self._poller.action.connect(self._on_action)
        self._poller.start()

    def _cur_color_for(self, key: str) -> str:
        if key == "accent":
            return self._accent
        if key == "bar":
            return self._bar_color
        return self._card_color

    def _set_color_for(self, key: str, val: str) -> None:
        if key == "accent":
            self._accent = val or "#f58a1f"
        elif key == "bar":
            self._bar_color = val
        else:
            self._card_color = val

    def _sync_swatch_indices(self) -> None:
        for key in ("accent", "bar", "card"):
            cur = self._cur_color_for(key).lower()
            btns = self._swatch_btns[key]
            found = len(btns) - 1
            for i, (val, _b) in enumerate(btns):
                if val != "__custom__" and val.lower() == cur:
                    found = i
                    break
            self._swatch_idx[key] = found

    def _select_color(self, key: str, val: str, idx: int) -> None:
        self._set_color_for(key, val)
        self._swatch_idx[key] = idx
        self._apply_preview()
        self._refresh_ui()

    def _pick_custom_color(self, key: str, idx: int) -> None:
        self._poller.set_paused(True)
        try:
            cur = self._cur_color_for(key)
            init = QColor(cur) if cur and QColor(cur).isValid() else QColor("#181d29")
            dlg = _ConsoleColorPickerDialog(init, self._accent, self)
            if dlg.exec() == _ConsoleColorPickerDialog.Accepted and dlg.selected_color.isValid():
                self._set_color_for(key, dlg.selected_color.name())
                self._swatch_idx[key] = idx
                self._apply_preview()
                self._refresh_ui()
        finally:
            self._poller.set_paused(False)

    def _cycle_theme(self, delta: int) -> None:
        vals = [k for k, _ in self._theme_opts]
        i = vals.index(self._theme) if self._theme in vals else 0
        self._theme = vals[(i + delta) % len(vals)]
        self._apply_preview()
        self._refresh_ui()

    def _cycle_layout(self, delta: int) -> None:
        vals = [k for k, _ in self._layout_opts]
        i = vals.index(self._layout) if self._layout in vals else 0
        self._layout = vals[(i + delta) % len(vals)]
        self._apply_preview()
        self._refresh_ui()

    def _reset_defaults(self) -> None:
        self._theme = "dark"
        self._layout = "classic"
        self._accent = "#f58a1f"
        self._bar_color = ""
        self._card_color = ""
        self._sync_swatch_indices()
        self._apply_preview()
        self._refresh_ui()

    def _apply_preview(self) -> None:
        self.config.data["bs_theme"] = self._theme
        self.config.data["bs_detail_layout"] = self._layout
        self.config.data["bs_accent_color"] = self._accent
        self.config.data["bs_bar_color"] = self._bar_color
        self.config.data["bs_card_color"] = self._card_color
        if callable(self._on_preview):
            self._on_preview()

    def _cancel_and_restore(self) -> None:
        for k in self._removed_keys:
            self.config.data.pop(k, None)
        for k, v in self._orig_cfg.items():
            self.config.data[k] = v
        if callable(self._on_preview):
            self._on_preview()
        self.reject()

    def _save_and_close(self) -> None:
        self.config.data["bs_theme"] = self._theme
        self.config.data["bs_detail_layout"] = self._layout
        self.config.data["bs_accent_color"] = self._accent
        self.config.data["bs_bar_color"] = self._bar_color
        self.config.data["bs_card_color"] = self._card_color
        self.config.save()
        self.accept()

    def _refresh_ui(self) -> None:
        self._theme_val.setText(dict(self._theme_opts).get(self._theme, self._theme))
        self._layout_val.setText(dict(self._layout_opts).get(self._layout, self._layout))
        arrow_css = (
            "QPushButton { background-color: #1c2231; color: #eef1f7; border: 2px solid #30384b; "
            f"border-radius: 8px; font-size: 14px; font-weight: bold; }} QPushButton:hover {{ border-color: {self._accent}; }}"
        )
        for b in (self._theme_prev, self._theme_next, self._layout_prev, self._layout_next):
            b.setStyleSheet(arrow_css)

        for r_i, fr in enumerate(self._row_frames):
            focused = r_i == self._row_idx
            fr.setStyleSheet(
                f"QFrame {{ background-color: {'#1e2536' if focused else '#191f2d'}; "
                f"border: 2px solid {self._accent if focused else '#262e40'}; border-radius: 10px; }}"
            )

        row_keys = {2: "accent", 3: "bar", 4: "card"}
        for r_i, key in row_keys.items():
            cur_val = self._cur_color_for(key).lower()
            cur_idx = self._swatch_idx[key]
            row_focused = self._row_idx == r_i
            for s_i, (val, sb) in enumerate(self._swatch_btns[key]):
                is_sel = (val != "__custom__" and val.lower() == cur_val) or (
                    val == "__custom__" and cur_idx == s_i and bool(cur_val) and all(v.lower() != cur_val for v, _ in self._swatch_btns[key] if v != "__custom__")
                )
                is_pad_cur = row_focused and s_i == cur_idx
                if val and val != "__custom__":
                    bg = val
                    fg = "#eef1f7"
                elif val == "__custom__":
                    bg = "#222938"
                    fg = "#eef1f7"
                elif self._theme == "light":
                    bg = "#cfd6e3" if key == "bar" else "#dfe5ef"
                    fg = "#1a202c"
                else:
                    bg = "#181d29" if key == "bar" else "#1a202c"
                    fg = "#eef1f7"
                border = "#ffffff" if is_pad_cur else (self._accent if is_sel else "#3c465c")
                bw = 3 if (is_pad_cur or is_sel) else 1
                sb.setStyleSheet(
                    f"QPushButton {{ background-color: {bg}; color: {fg}; padding: 0px 8px; outline: none; "
                    f"border: {bw}px solid {border}; border-radius: 8px; font-size: 12.5px; font-weight: bold; }}"
                )

        on_actions = self._row_idx == 5
        for i, b in enumerate(self._action_btns):
            focused = on_actions and i == self._col_idx
            if b is self._save_btn:
                b.setStyleSheet(
                    f"QPushButton {{ background-color: {self._accent}; color: #111318; "
                    f"border: 3px solid {'#ffffff' if focused else 'transparent'}; "
                    "border-radius: 10px; font-size: 15px; font-weight: 900; padding: 8px 22px; }}"
                )
            else:
                b.setStyleSheet(
                    "QPushButton { background-color: #1c2231; color: #eef1f7; "
                    f"border: 2px solid {'#ffffff' if focused else '#3c465c'}; "
                    "border-radius: 10px; font-size: 14px; font-weight: bold; padding: 8px 16px; }}"
                )

    def _on_nav(self, d: str) -> None:
        if d in ("up", "down"):
            self._row_idx = (self._row_idx + (-1 if d == "up" else 1)) % 6
            self._refresh_ui()
        elif d in ("left", "right"):
            delta = -1 if d == "left" else 1
            if self._row_idx == 0:
                self._cycle_theme(delta)
            elif self._row_idx == 1:
                self._cycle_layout(delta)
            elif self._row_idx in (2, 3, 4):
                key = {2: "accent", 3: "bar", 4: "card"}[self._row_idx]
                btns = self._swatch_btns[key]
                ni = (self._swatch_idx[key] + delta) % len(btns)
                val, _ = btns[ni]
                self._swatch_idx[key] = ni
                if val != "__custom__":
                    self._set_color_for(key, val)
                    self._apply_preview()
                self._refresh_ui()
            elif self._row_idx == 5:
                self._col_idx = (self._col_idx + delta) % len(self._action_btns)
                self._refresh_ui()

    def _on_action(self, act: str) -> None:
        if act == "a":
            if self._row_idx == 0:
                self._cycle_theme(1)
            elif self._row_idx == 1:
                self._cycle_layout(1)
            elif self._row_idx in (2, 3, 4):
                key = {2: "accent", 3: "bar", 4: "card"}[self._row_idx]
                si = self._swatch_idx[key]
                val, _ = self._swatch_btns[key][si]
                if val == "__custom__":
                    self._pick_custom_color(key, si)
                else:
                    self._select_color(key, val, si)
            elif self._row_idx == 5:
                self._action_btns[self._col_idx].click()
        elif act in ("b", "back"):
            self._cancel_and_restore()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        k = event.key()
        if k == Qt.Key_Up:
            self._on_nav("up")
        elif k == Qt.Key_Down:
            self._on_nav("down")
        elif k == Qt.Key_Left:
            self._on_nav("left")
        elif k == Qt.Key_Right:
            self._on_nav("right")
        elif k in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self._on_action("a")
        elif k == Qt.Key_Escape:
            self._cancel_and_restore()
        else:
            super().keyPressEvent(event)

    def done(self, r: int) -> None:
        self._poller.stop()
        super().done(r)

    def closeEvent(self, event) -> None:
        self._poller.stop()
        super().closeEvent(event)


