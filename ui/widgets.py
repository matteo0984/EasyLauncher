"""
ui/widgets.py - Modelli, delegate, cache miniature e widget personalizzati della UI principale.
"""
from __future__ import annotations

import math
import os
import re
import sqlite3
from collections import OrderedDict
from typing import Optional

import requests
from PySide6.QtCore import (
    QAbstractListModel,
    QEvent,
    QModelIndex,
    QObject,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QRunnable,
    QSize,
    Qt,
    QThreadPool,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QIcon,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
    QPolygon,
    QPolygonF,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFrame,
    QGraphicsBlurEffect,
    QGraphicsPixmapItem,
    QGraphicsScene,
    QHBoxLayout,
    QLabel,
    QListView,
    QMainWindow,
    QMenu,
    QMenuBar,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QSplitterHandle,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTreeWidget,
    QTreeWidgetItem,
    QWidget,
)

from database import Database
from i18n import t


class _ImageSignals(QObject):
    loaded = Signal(str, int, QImage)


class _ImageLoadTask(QRunnable):
    """Carica e ridimensiona una copertina su un thread del QThreadPool."""

    def __init__(self, path: str, width: int, height: int, signals: _ImageSignals):
        super().__init__()
        self.path = path
        self.width = width
        self.height = height
        self.signals = signals

    def run(self) -> None:
        scaled = QImage()
        try:
            img = QImage(self.path)
            if not img.isNull() and self.width > 0 and self.height > 0:
                # Sovracampionamento 2x per schermi HiDPI / scaling Windows nitido
                scaled = img.scaled(self.width * 2, self.height * 2, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        except Exception:
            scaled = QImage()
        self.signals.loaded.emit(self.path, self.width, scaled)


class ThumbnailCache:
    """Cache LRU in memoria + lazy loading asincrono tramite QThreadPool dedicato."""

    def __init__(self, max_items: int = 600):
        self.max_items = max_items
        self._cache: OrderedDict[tuple[str, int], QPixmap] = OrderedDict()
        self._pending: set[tuple[str, int]] = set()
        self.pool = QThreadPool()
        self.pool.setMaxThreadCount(4)
        self.signals = _ImageSignals()

    def clear(self) -> None:
        self.pool.clear()
        self._cache.clear()
        self._pending.clear()

    def get_or_request(self, abs_path: str, width: int, height: int) -> Optional[QPixmap]:
        if not abs_path or width <= 0 or height <= 0 or not os.path.isfile(abs_path):
            return None
        key = (abs_path, width)
        pix = self._cache.get(key)
        if pix is not None:
            self._cache.move_to_end(key)
            return pix
        if key not in self._pending:
            self._pending.add(key)
            self.pool.start(_ImageLoadTask(abs_path, width, height, self.signals))
        return None

    def store(self, abs_path: str, width: int, image: QImage) -> None:
        key = (abs_path, width)
        self._pending.discard(key)
        if image.isNull():
            return
        if len(self._cache) >= self.max_items:
            self._cache.popitem(last=False)
        pix = QPixmap.fromImage(image)
        pix.setDevicePixelRatio(2.0)
        self._cache[key] = pix


# --------------------------------------------------------------------------
# Modello e Delegate per QListView (griglia copertine ad alte prestazioni)
# --------------------------------------------------------------------------

ROLE_GAME_ID = Qt.UserRole + 1
ROLE_BOXART = Qt.UserRole + 2
ROLE_FAVORITE = Qt.UserRole + 3
ROLE_META = Qt.UserRole + 4
ROLE_SECTION = Qt.UserRole + 5


def _title_section_letter(title: str) -> str:
    import unicodedata
    s = (title or "").strip()
    if not s:
        return "#"
    ch = unicodedata.normalize("NFKD", s[0])
    base = ch[0] if ch else s[0]
    return base.upper() if base.isalpha() else "#"


class GameListModel(QAbstractListModel):
    def __init__(self, db: Database):
        super().__init__()
        self.db = db
        self.games: list[sqlite3.Row] = []
        self._entries: list[tuple[bool, object]] = []
        self._id_to_row: dict[int, int] = {}
        self._section_to_row: dict[str, int] = {}
        self._group_by_letter: bool = False

    def _rebuild_entries(self) -> None:
        self._entries = []
        self._id_to_row = {}
        self._section_to_row = {}
        if self._group_by_letter:
            last_letter = None
            for g in self.games:
                letter = _title_section_letter(g["title"])
                if letter != last_letter:
                    self._section_to_row[letter] = len(self._entries)
                    self._entries.append((True, letter))
                    last_letter = letter
                self._id_to_row[g["id"]] = len(self._entries)
                self._entries.append((False, g))
        else:
            for g in self.games:
                self._id_to_row[g["id"]] = len(self._entries)
                self._entries.append((False, g))

    def set_group_by_letter(self, enabled: bool) -> None:
        if self._group_by_letter == enabled:
            return
        self.beginResetModel()
        self._group_by_letter = enabled
        self._rebuild_entries()
        self.endResetModel()

    def set_games(self, games: list[sqlite3.Row]) -> None:
        self.beginResetModel()
        self.games = games
        self._rebuild_entries()
        self.endResetModel()

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._entries)

    def flags(self, index: QModelIndex) -> Qt.ItemFlags:
        if not index.isValid():
            return Qt.NoItemFlags
        is_hdr, _ = self._entries[index.row()]
        if is_hdr:
            return Qt.NoItemFlags
        return super().flags(index)

    def data(self, index: QModelIndex, role: int = Qt.DisplayRole):
        if not index.isValid():
            return None
        is_hdr, item = self._entries[index.row()]
        if is_hdr:
            if role in (ROLE_SECTION, Qt.DisplayRole):
                return item
            return None
        g = item
        if role == Qt.DisplayRole:
            return g["title"]
        if role == ROLE_GAME_ID:
            return g["id"]
        if role == ROLE_BOXART:
            return self.db.resolve(g["boxart_path"]) if g["boxart_path"] else ""
        if role == ROLE_FAVORITE:
            return bool(g["favorite"])
        if role == ROLE_META:
            parts = [
                str(g["release_year"]) if g["release_year"] else "",
                str(g["genre"] or ""),
                str(g["developer"] or ""),
            ]
            return "  •  ".join(p for p in parts if p)
        return None

    def game_at(self, row: int) -> Optional[sqlite3.Row]:
        if 0 <= row < len(self._entries):
            is_hdr, item = self._entries[row]
            return None if is_hdr else item
        return None

    def row_of(self, game_id: int) -> Optional[int]:
        return self._id_to_row.get(game_id)

    def row_of_section(self, letter: str) -> Optional[int]:
        return self._section_to_row.get(letter)

    def available_sections(self) -> set[str]:
        return set(self._section_to_row.keys())


def make_star_icon(accent_color: str = "#f58a1f", size: int = 96) -> QIcon:
    """Genera l'icona stella per la cartella Tutti i Preferiti."""
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    pts = []
    cx, cy = size * 0.5, size * 0.52
    r_out, r_in = size * 0.415, size * 0.175
    for i in range(10):
        ang = math.radians(-90 + i * 36)
        r = r_out if i % 2 == 0 else r_in
        pts.append(QPointF(cx + r * math.cos(ang), cy + r * math.sin(ang)))
    ac = QColor(accent_color)
    if not ac.isValid():
        ac = QColor("#f58a1f")
    p.setBrush(ac)
    p.setPen(QPen(QColor("#ffffff"), max(1.5, size * 0.022)))
    p.drawPolygon(QPolygonF(pts))
    p.end()
    return QIcon(pm)


def make_white_gamepad_icon(size: int = 24) -> QIcon:
    """Genera un'icona pad bianca vettoriale nitida e HiDPI a qualsiasi dimensione."""
    icon = QIcon()
    for scale in (1, 2, 3, 4):
        px = size * scale
        pm = QPixmap(px, px)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        s = px / 24.0
        p.setBrush(QColor("#ffffff"))
        p.setPen(Qt.NoPen)

        # Corpo e impugnature ergonomiche arrotondate
        body = QPainterPath()
        body.addRoundedRect(QRectF(4.2 * s, 5.5 * s, 15.6 * s, 9.2 * s), 4.2 * s, 4.2 * s)
        left_grip = QPainterPath()
        left_grip.addEllipse(QRectF(1.6 * s, 8.2 * s, 6.8 * s, 10.2 * s))
        right_grip = QPainterPath()
        right_grip.addEllipse(QRectF(15.6 * s, 8.2 * s, 6.8 * s, 10.2 * s))
        p.drawPath(body.united(left_grip).united(right_grip))

        # D-pad e tasti frontali nitidi
        p.setBrush(QColor("#191e29"))
        p.drawRoundedRect(QRectF(5.5 * s, 9.3 * s, 4.6 * s, 1.6 * s), 0.5 * s, 0.5 * s)
        p.drawRoundedRect(QRectF(7.0 * s, 7.8 * s, 1.6 * s, 4.6 * s), 0.5 * s, 0.5 * s)
        p.drawEllipse(QRectF(15.2 * s, 7.7 * s, 1.7 * s, 1.7 * s))
        p.drawEllipse(QRectF(17.1 * s, 9.5 * s, 1.7 * s, 1.7 * s))
        p.drawEllipse(QRectF(15.2 * s, 11.3 * s, 1.7 * s, 1.7 * s))
        p.drawEllipse(QRectF(13.3 * s, 9.5 * s, 1.7 * s, 1.7 * s))
        p.end()
        pm.setDevicePixelRatio(float(scale))
        icon.addPixmap(pm)
    return icon


def make_console_mode_icon(accent_color: str = "#f58a1f", size: int = 24) -> QIcon:
    """Icona accattivante per Modalita Console (schermo TV + gamepad) condivisa tra Home e Impostazioni."""
    from PySide6.QtCore import QByteArray
    from PySide6.QtSvg import QSvgRenderer

    icon = QIcon()
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24">'
        f'<rect x="1.8" y="3.2" width="20.4" height="14.2" rx="2.6" fill="#181d28" stroke="{accent_color}" stroke-width="2"/>'
        f'<path d="M8.5 20.5h7M12 17.4v3.1" stroke="{accent_color}" stroke-width="2" stroke-linecap="round"/>'
        f'<path d="M7.6 8.3h8.8a2.3 2.3 0 0 1 2.2 1.8l.7 2.8a1.4 1.4 0 0 1-2.4 1.2l-1.4-1.4h-7l-1.4 1.4a1.4 1.4 0 0 1-2.4-1.2l.7-2.8a2.3 2.3 0 0 1 2.2-1.8z" fill="#ffffff"/>'
        f'<path d="M8.8 9.6v2.4M7.6 10.8h2.4" stroke="#181d28" stroke-width="1.2" stroke-linecap="round"/>'
        f'<circle cx="15.1" cy="10.2" r="0.75" fill="{accent_color}"/>'
        f'<circle cx="16.4" cy="11.4" r="0.75" fill="{accent_color}"/>'
        f'</svg>'
    ).encode("utf-8")
    renderer = QSvgRenderer(QByteArray(svg))
    for scale in (1, 2, 3, 4):
        px = size * scale
        pm = QPixmap(px, px)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing, True)
        renderer.render(p)
        p.end()
        pm.setDevicePixelRatio(float(scale))
        icon.addPixmap(pm)
    return icon


def make_gear_icon(color: str = "#f58a1f", size: int = 22) -> QIcon:
    """Genera un'icona ingranaggio vettoriale nitida e HiDPI."""
    icon = QIcon()
    col = QColor(color)
    if not col.isValid():
        col = QColor("#f58a1f")
    for scale in (1, 2, 3, 4):
        px = size * scale
        pm = QPixmap(px, px)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing, True)
        cx, cy = px * 0.5, px * 0.5
        r_outer = px * 0.43
        r_inner = px * 0.30
        pts = []
        teeth = 8
        for i in range(teeth * 2):
            ang_c = math.radians(i * (360.0 / (teeth * 2)))
            half_w = math.radians(8.5)
            r = r_outer if i % 2 == 0 else r_inner
            pts.append(QPointF(cx + r * math.cos(ang_c - half_w), cy + r * math.sin(ang_c - half_w)))
            pts.append(QPointF(cx + r * math.cos(ang_c + half_w), cy + r * math.sin(ang_c + half_w)))
        gear_path = QPainterPath()
        gear_path.addPolygon(QPolygonF(pts))
        gear_path.closeSubpath()
        hole = QPainterPath()
        r_hole = px * 0.145
        hole.addEllipse(QPointF(cx, cy), r_hole, r_hole)
        p.setPen(Qt.NoPen)
        p.setBrush(col)
        p.drawPath(gear_path.subtracted(hole))
        p.end()
        pm.setDevicePixelRatio(float(scale))
        icon.addPixmap(pm)
    return icon


def make_new_folder_icon(color: str = "#f58a1f", size: int = 18) -> QIcon:
    """Genera l'icona Material CreateNewFolder identica alla versione Android (HiDPI)."""
    icon = QIcon()
    col = QColor(color)
    if not col.isValid():
        col = QColor("#f58a1f")
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
        f'<path fill="{col.name()}" d="M20,6h-8l-2,-2H4C2.89,4 2.01,4.89 2.01,6L2,18c0,1.11 0.89,2 2,2h16'
        'c1.11,0 2,-0.89 2,-2V8C22,6.89 21.11,6 20,6z M19,14h-3v3h-2v-3h-3v-2h3V9h2v3h3V14z"/>'
        '</svg>'
    ).encode("utf-8")
    renderer = QSvgRenderer(svg)
    for scale in (1, 2, 3):
        px = size * scale
        pm = QPixmap(px, px)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing, True)
        renderer.render(p, QRectF(0, 0, float(px), float(px)))
        p.end()
        pm.setDevicePixelRatio(float(scale))
        icon.addPixmap(pm)
    return icon


def make_info_icon_pixmap(size: int = 16, color: str = "#f58a1f") -> QPixmap:
    """Genera un'icona informazione circolare 'i' nitida e HiDPI."""
    col = QColor(color)
    if not col.isValid():
        col = QColor("#f58a1f")
    scale = 2
    px = size * scale
    pm = QPixmap(px, px)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    fill_col = QColor(col.red(), col.green(), col.blue(), 28)
    pen = QPen(col)
    pen.setWidthF(1.5 * scale)
    p.setPen(pen)
    p.setBrush(fill_col)
    margin = 1.5 * scale
    p.drawEllipse(QRectF(margin, margin, px - 2 * margin, px - 2 * margin))
    p.setPen(Qt.NoPen)
    p.setBrush(col)
    cx = px * 0.5
    dot_r = 1.15 * scale
    p.drawEllipse(QPointF(cx, px * 0.30), dot_r, dot_r)
    stem_w = 2.0 * scale
    stem_h = px * 0.32
    p.drawRoundedRect(QRectF(cx - stem_w * 0.5, px * 0.43, stem_w, stem_h), 1.0 * scale, 1.0 * scale)
    p.end()
    pm.setDevicePixelRatio(float(scale))
    return pm


class InfoBanner(QFrame):
    """Riquadro informativo con sfondo dedicato e icona 'i' in alto a sinistra."""

    def __init__(
        self,
        text: str = "",
        action_btn: Optional[QPushButton] = None,
        font_size: str = "11.5px",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("InfoBannerCard")
        self.setStyleSheet(
            "QFrame#InfoBannerCard { background: #171b24; border: 1px solid #262c3a; border-radius: 8px; }"
        )
        hl = QHBoxLayout(self)
        hl.setContentsMargins(12, 8, 12, 8)
        hl.setSpacing(10)

        icon_lbl = QLabel()
        icon_lbl.setPixmap(make_info_icon_pixmap(16, "#f58a1f"))
        icon_lbl.setFixedSize(16, 18)
        icon_lbl.setAlignment(Qt.AlignTop | Qt.AlignHCenter)
        icon_lbl.setStyleSheet("border: none; background: transparent; padding-top: 1px;")
        hl.addWidget(icon_lbl, 0, Qt.AlignTop)

        self.label = QLabel(text)
        self.label.setObjectName("MutedHint")
        self.label.setStyleSheet(
            f"color: #f58a1f; font-size: {font_size}; border: none; background: transparent;"
        )
        self.label.setWordWrap(True)
        self.label.setOpenExternalLinks(True)
        hl.addWidget(self.label, 1)

        if action_btn is not None:
            hl.addWidget(action_btn, 0, Qt.AlignVCenter)

    def setText(self, text: str) -> None:
        self.label.setText(text)

    def text(self) -> str:
        return self.label.text()

    def setWordWrap(self, on: bool) -> None:
        self.label.setWordWrap(on)


class _GripSplitterHandle(QSplitterHandle):
    """Maniglia splitter pulita senza puntini."""

    def paintEvent(self, event) -> None:
        super().paintEvent(event)


class _GripSplitter(QSplitter):
    def __init__(self, orientation: Qt.Orientation, parent: Optional[QWidget] = None):
        super().__init__(orientation, parent)
        self.setHandleWidth(3)

    def createHandle(self) -> QSplitterHandle:
        return _GripSplitterHandle(self.orientation(), self)


class PlatformTreeDelegate(QStyledItemDelegate):
    """Disegna la pillola di selezione stile LaunchBox senza oscurare icona o testo."""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.light_theme = False
        self.accent_color = "#f58a1f"

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        opt = QStyleOptionViewItem(option)
        opt.font.setBold(True)
        return super().sizeHint(opt, index)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        selected = bool(option.state & QStyle.State_Selected)
        hovered = bool(option.state & QStyle.State_MouseOver)

        if selected or hovered:
            painter.save()
            painter.setRenderHint(QPainter.Antialiasing)
            pill = option.rect.adjusted(4, 2, -6, -2)
            if self.light_theme:
                painter.setBrush(QColor("#d5dde9") if selected else QColor("#e6ebf3"))
            else:
                painter.setBrush(QColor("#2c3342") if selected else QColor("#222733"))
            painter.setPen(QPen(QColor(self.accent_color), 1.5) if selected else Qt.NoPen)
            painter.drawRoundedRect(pill, 12, 12)
            painter.restore()

        # Rimuove State_Selected e State_HasFocus per impedire al tema Fusion di coprire icona/testo
        opt = QStyleOptionViewItem(option)
        opt.state &= ~(QStyle.State_Selected | QStyle.State_HasFocus)
        opt.font.setBold(True)
        if self.light_theme:
            opt.palette.setColor(opt.palette.ColorRole.Text, QColor("#11141a" if selected else "#1e2430"))
        else:
            opt.palette.setColor(opt.palette.ColorRole.Text, QColor("#ffffff" if selected else "#eef1f7"))
        super().paint(painter, opt, index)


def _make_blurred_backdrop(path: str, radius: int) -> Optional[QPixmap]:
    """Genera uno sfondo sfocato stile LaunchBox/Playnite da copertina o screenshot."""
    if not path or not os.path.isfile(path):
        return None
    img = QImage(path)
    if img.isNull():
        return None
    # Scala verso il basso per velocita' (<3 ms) e sfocatura uniforme senza artefatti
    if img.width() < img.height():
        img = img.scaledToWidth(280, Qt.SmoothTransformation)
    else:
        img = img.scaledToHeight(280, Qt.SmoothTransformation)
    w, h = img.width(), img.height()
    if w < 16 or h < 16:
        return None
    scene = QGraphicsScene()
    item = QGraphicsPixmapItem(QPixmap.fromImage(img))
    blur = QGraphicsBlurEffect()
    blur.setBlurRadius(float(max(4, min(90, radius))))
    blur.setBlurHints(QGraphicsBlurEffect.PerformanceHint)
    item.setGraphicsEffect(blur)
    scene.addItem(item)
    # Ritaglia il bordo sfocato esterno cosi' non compaiono aloni scuri ai margini
    pad = min(w // 6, h // 6, max(8, int(radius * 0.45)))
    out_w = max(8, w - 2 * pad)
    out_h = max(8, h - 2 * pad)
    out = QPixmap(out_w, out_h)
    out.fill(Qt.transparent)
    painter = QPainter(out)
    painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
    scene.render(painter, QRectF(0, 0, out_w, out_h), QRectF(pad, pad, out_w, out_h))
    painter.end()
    return out


class _BgSectionWidget(QWidget):
    """Contenitore di sezione (Sinistra/Centro/Destra) con supporto sfondo immagine o tinta unita."""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_StyledBackground, True)
        self._bg_pixmap: Optional[QPixmap] = None
        self._bg_color: Optional[QColor] = None
        self._light_theme: bool = False
        self._apply_scrim: bool = True
        self._scrim_alpha: Optional[int] = None
        self._canvas_widget: Optional[QWidget] = None

    def set_background(
        self,
        path: str,
        light_theme: bool,
        apply_scrim: bool = True,
        solid_color: str = "",
        canvas_widget: Optional[QWidget] = None,
        pixmap: Optional[QPixmap] = None,
        scrim_alpha: Optional[int] = None,
    ) -> None:
        self._light_theme = light_theme
        self._apply_scrim = apply_scrim
        self._scrim_alpha = scrim_alpha
        self._canvas_widget = canvas_widget
        if pixmap is not None and not pixmap.isNull():
            self._bg_pixmap = pixmap
            self._bg_color = None
        elif path and os.path.isfile(path):
            pm = QPixmap(path)
            self._bg_pixmap = pm if not pm.isNull() else None
            self._bg_color = None
        elif solid_color and QColor(solid_color).isValid():
            self._bg_pixmap = None
            self._bg_color = QColor(solid_color)
        else:
            self._bg_pixmap = None
            self._bg_color = None
        self.update()

    def has_background(self) -> bool:
        return self._bg_pixmap is not None or self._bg_color is not None

    def update_dynamic_live(self, pixmap: Optional[QPixmap], scrim_alpha: int) -> None:
        """Aggiorna al volo sfondo sfocato e opacita' senza ricostruire i fogli di stile."""
        self._bg_pixmap = pixmap
        self._bg_color = None
        self._scrim_alpha = scrim_alpha
        self.update()

    def paintEvent(self, event) -> None:
        if self._bg_pixmap is None and self._bg_color is None:
            super().paintEvent(event)
            return
        painter = QPainter(self)
        if self._bg_pixmap is not None:
            painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
            if self._canvas_widget is not None and self._canvas_widget.width() > 0 and self._canvas_widget.height() > 0:
                canvas_size = self._canvas_widget.size()
                offset = self.mapTo(self._canvas_widget, QPoint(0, 0))
            else:
                canvas_size = self.size()
                offset = QPoint(0, 0)
            scaled = self._bg_pixmap.scaled(
                canvas_size, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation
            )
            x = (canvas_size.width() - scaled.width()) // 2 - offset.x()
            y = (canvas_size.height() - scaled.height()) // 2 - offset.y()
            painter.drawPixmap(x, y, scaled)
            if self._apply_scrim:
                alpha = self._scrim_alpha if self._scrim_alpha is not None else (170 if self._light_theme else 155)
                scrim = QColor(248, 249, 252, alpha) if self._light_theme else QColor(16, 18, 23, alpha)
                painter.fillRect(self.rect(), scrim)
        elif self._bg_color is not None:
            painter.fillRect(self.rect(), self._bg_color)
        painter.end()


class _CirclePlusButton(QPushButton):
    """Pulsante circolare trasparente disegnato con QPainter: simbolo perfettamente centrato e bordo liscio."""

    def __init__(self, parent: Optional[QWidget] = None, symbol: str = "+", size: int = 30):
        super().__init__("", parent)
        self.accent_color = "#f58a1f"
        self._symbol = symbol
        self.setFixedSize(size, size)
        self.setFocusPolicy(Qt.NoFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.setFlat(True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)

    def setSymbol(self, symbol: str) -> None:
        if self._symbol != symbol:
            self._symbol = symbol
            self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        hovered = self.underMouse()
        pressed = self.isDown()
        nav_active = bool(self.property("navActive"))
        ac = QColor(self.accent_color)
        if pressed:
            painter.setBrush(QColor(ac.red(), ac.green(), ac.blue(), 195))
            pen_col = ac
            pen_w = 1.6
        elif nav_active:
            painter.setBrush(QColor(ac.red(), ac.green(), ac.blue(), 210))
            pen_col = QColor("#ffffff")
            pen_w = 2.0
        elif hovered:
            painter.setBrush(QColor(ac.red(), ac.green(), ac.blue(), 135))
            pen_col = ac
            pen_w = 1.6
        else:
            painter.setBrush(QColor(18, 21, 28, 195) if self._symbol != "+" else Qt.NoBrush)
            pen_col = QColor(255, 255, 255, 210)
            pen_w = 1.6
        painter.setPen(QPen(pen_col, pen_w))
        painter.drawEllipse(r)

        cx = self.width() / 2.0
        cy = self.height() / 2.0
        if self._symbol in ("left", "right"):
            dx = -1.0 if self._symbol == "left" else 1.0
            tri = QPolygonF([
                QPointF(cx + dx * 3.8, cy),
                QPointF(cx - dx * 2.6, cy - 4.4),
                QPointF(cx - dx * 2.6, cy + 4.4),
            ])
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#ffffff"))
            painter.drawPolygon(tri)
        elif self._symbol in ("mute", "unmute"):
            # Altoparlante vettoriale nitido centrato
            speaker = QPolygonF([
                QPointF(cx - 5.2, cy - 2.0),
                QPointF(cx - 2.6, cy - 2.0),
                QPointF(cx + 0.6, cy - 4.8),
                QPointF(cx + 0.6, cy + 4.8),
                QPointF(cx - 2.6, cy + 2.0),
                QPointF(cx - 5.2, cy + 2.0),
            ])
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#ffffff"))
            painter.drawPolygon(speaker)
            wave_pen = QPen(QColor("#ffffff"), 1.6, Qt.SolidLine, Qt.RoundCap)
            painter.setPen(wave_pen)
            painter.setBrush(Qt.NoBrush)
            if self._symbol == "mute":
                painter.drawLine(QPointF(cx + 2.4, cy - 2.6), QPointF(cx + 6.0, cy + 2.6))
                painter.drawLine(QPointF(cx + 6.0, cy - 2.6), QPointF(cx + 2.4, cy + 2.6))
            else:
                painter.drawArc(QRectF(cx + 0.4, cy - 3.0, 3.8, 6.0), -55 * 16, 110 * 16)
                painter.drawArc(QRectF(cx + 0.2, cy - 5.2, 6.4, 10.4), -55 * 16, 110 * 16)
        else:
            arm = 5.5
            plus_pen = QPen(QColor("#ffffff"), 2.2, Qt.SolidLine, Qt.RoundCap)
            painter.setPen(plus_pen)
            painter.drawLine(QRectF(cx - arm, cy, arm * 2.0, 0).topLeft(), QRectF(cx + arm, cy, 0, 0).topLeft())
            painter.drawLine(QRectF(cx, cy - arm, 0, arm * 2.0).topLeft(), QRectF(cx, cy + arm, 0, 0).topLeft())
        painter.end()


class _PlatformTree(QTreeWidget):
    """Albero piattaforme con frecce espandi/comprimi e riordinamento drag-and-drop."""

    platforms_reordered = Signal(list)  # [(platform_id, sort_order), ...]

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.show_drag_hint = True
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setDragDropMode(QAbstractItemView.InternalMove)
        self.setDefaultDropAction(Qt.MoveAction)

    def set_drag_reorder_enabled(self, enabled: bool) -> None:
        self.show_drag_hint = bool(enabled)
        self.setDragEnabled(bool(enabled))
        self.setAcceptDrops(bool(enabled))
        self.setDropIndicatorShown(bool(enabled))
        self.viewport().update()

    def _is_valid_drop(self, pos: QPoint) -> bool:
        dragged = self.currentItem()
        if dragged is None or dragged.data(0, Qt.UserRole) is None:
            return False
        ind = self.dropIndicatorPosition()
        if ind not in (QAbstractItemView.AboveItem, QAbstractItemView.BelowItem):
            return False
        target = self.itemAt(pos)
        if target is None:
            return False
        if dragged.parent() is None:
            if target.parent() is not None:
                return False
            if target.data(0, Qt.UserRole) is None and ind == QAbstractItemView.AboveItem:
                return False
            return True
        return target.parent() is dragged.parent()

    def dragMoveEvent(self, event) -> None:
        super().dragMoveEvent(event)
        if self._is_valid_drop(event.position().toPoint()):
            event.accept()
        else:
            event.ignore()

    def dropEvent(self, event) -> None:
        if not self._is_valid_drop(event.position().toPoint()):
            event.ignore()
            return
        dragged = self.currentItem()
        was_expanded = dragged.isExpanded() if dragged is not None else True
        super().dropEvent(event)
        if dragged is not None and dragged.childCount() > 0:
            dragged.setExpanded(was_expanded)

        order: list[tuple[int, int]] = []

        def _collect_children(parent: Optional[QTreeWidgetItem]) -> None:
            count = self.topLevelItemCount() if parent is None else parent.childCount()
            idx = 1
            for i in range(count):
                it = self.topLevelItem(i) if parent is None else parent.child(i)
                pid = it.data(0, Qt.UserRole)
                if pid is not None:
                    order.append((int(pid), idx))
                    idx += 1
                if it.childCount() > 0:
                    _collect_children(it)

        _collect_children(None)
        self.platforms_reordered.emit(order)

    def drawBranches(self, painter: QPainter, rect: QRect, index: QModelIndex) -> None:
        if not self.model() or not self.model().hasChildren(index):
            return
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        cx = rect.center().x()
        cy = rect.center().y()
        painter.setBrush(QColor("#d5dce8"))
        painter.setPen(Qt.NoPen)
        if self.isExpanded(index):
            poly = QPolygon([QPoint(cx - 7, cy - 4), QPoint(cx + 7, cy - 4), QPoint(cx, cy + 5)])
        else:
            poly = QPolygon([QPoint(cx - 4, cy - 7), QPoint(cx + 6, cy), QPoint(cx - 4, cy + 7)])
        painter.drawPolygon(poly)
        painter.restore()

    def _last_item_bottom(self) -> int:
        n = self.topLevelItemCount()
        if n == 0:
            return 0
        it = self.topLevelItem(n - 1)
        while it is not None and it.isExpanded() and it.childCount() > 0:
            it = it.child(it.childCount() - 1)
        if it is None:
            return 0
        r = self.visualItemRect(it)
        return r.bottom() if r.isValid() else 0

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if not getattr(self, "show_drag_hint", True):
            return
        last_b = self._last_item_bottom()
        vp = self.viewport()
        vh = vp.height()
        vw = vp.width()
        if vw > 120 and vh - last_b > 56:
            p = QPainter(vp)
            p.setRenderHint(QPainter.Antialiasing)
            is_light = self.palette().color(QPalette.WindowText).lightness() < 128
            p.setPen(QColor(15, 23, 42, 90) if is_light else QColor(255, 255, 255, 72))
            f = QFont("Segoe UI", 10)
            f.setItalic(True)
            p.setFont(f)
            y_top = max(last_b + 20, int(vh * 0.42))
            if y_top + 44 > vh:
                y_top = last_b + 12
            rect = QRect(14, y_top, vw - 28, min(64, vh - y_top - 8))
            p.drawText(
                rect,
                Qt.AlignHCenter | Qt.AlignTop | Qt.TextWordWrap,
                t("tree_drag_hint"),
            )
            p.end()


class _RomDropGrid(QListView):
    """Griglia giochi che accetta il drag-and-drop di file ROM coerenti con la piattaforma."""

    def __init__(self, validator, on_drop, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._validator = validator
        self._on_drop = on_drop
        self.setObjectName("RomDropGrid")
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)
        self._cur_h_margins: tuple[int, int] = (0, 0)

    def _update_center_margins(self) -> None:
        d = self.itemDelegate()
        base_w = max(0, self.width() - 2 * self.frameWidth())
        if getattr(d, "list_mode", False):
            sp = 6
            sb = self.verticalScrollBar()
            sb_w = sb.width() if (sb is not None and sb.isVisible()) else 14
            avail_w = max(240, base_w - sb_w - 4)
            cols = 3
            while cols > 1 and (avail_w - (cols + 1) * sp) // cols < 160:
                cols -= 1
            col_w = max(140, (avail_w - (cols + 1) * sp) // cols)
            d.list_col_width = col_w
            d.list_full_width = max(col_w, avail_w - 2 * sp - 2)
            if self.spacing() != sp:
                self.setSpacing(sp)
            target = (2, 2)
            if target != self._cur_h_margins:
                self._cur_h_margins = target
                self.setViewportMargins(2, 4, 2, 4)
            return
        min_sp = 10
        sb = self.verticalScrollBar()
        sb_w = max(12, sb.sizeHint().width()) if sb is not None else 14
        avail_w = max(0, base_w - sb_w)
        cols_target = int(getattr(d, "grid_cols_target", 0) or 0)
        if cols_target >= 2 and avail_w > 120:
            item_w = max(72, (avail_w - (cols_target + 1) * min_sp) // cols_target)
            d.cell_width = max(64, item_w - 8)
        else:
            item_w = (d.cell_width + 8) if hasattr(d, "cell_width") else 168
        if avail_w <= item_w + 2 * min_sp:
            sp = min_sp
            target = (0, 0)
        else:
            cols = max(1, (avail_w - min_sp) // (item_w + min_sp))
            sp = max(min_sp, min(24, (avail_w - cols * item_w) // (cols + 1)))
            used_w = cols * item_w + (cols + 1) * sp
            extra = max(0, avail_w - used_w)
            left_pad = extra // 2
            right_pad = max(0, extra - left_pad - 2)
            target = (left_pad, right_pad)
        if self.spacing() != sp:
            self.setSpacing(sp)
        if target != self._cur_h_margins:
            self._cur_h_margins = target
            self.setViewportMargins(target[0], 0, target[1], 0)

    def resizeEvent(self, event) -> None:
        self._update_center_margins()
        super().resizeEvent(event)

    def _set_hover(self, active: bool) -> None:
        acc = getattr(self, "accent_color", "#f58a1f")
        self.setStyleSheet(f"QListView#RomDropGrid {{ border: 2px dashed {acc}; }}" if active else "")

    def dragEnterEvent(self, event) -> None:
        if self._validator(event.mimeData()):
            event.acceptProposedAction()
            self._set_hover(True)
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:
        if self._validator(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:
        self._set_hover(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:
        self._set_hover(False)
        files = self._validator(event.mimeData())
        if files:
            self._on_drop(files)
            event.acceptProposedAction()
        else:
            event.ignore()


class BoxArtDelegate(QStyledItemDelegate):
    """Disegna ogni cella: box art centrata nel rettangolo, stellina preferito e titolo sotto."""

    def __init__(self, cache: ThumbnailCache, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.cache = cache
        self.cell_width = 160
        self.accent_color = "#f58a1f"
        self.light_theme = False
        self.card_color = ""
        self.list_mode = False
        self.list_col_width = 280
        self.list_full_width = 600
        self.cover_radius = 6
        self.scale_title = False

    @property
    def title_font_pt(self) -> int:
        if not self.scale_title:
            return 11
        return max(9, min(18, round(11 * (self.cell_width / 215.0))))

    @property
    def title_box_height(self) -> int:
        if not self.scale_title:
            return 34
        return max(34, int(self.title_font_pt * 2.8))

    @property
    def art_height(self) -> int:
        return int(self.cell_width * 1.32)

    @property
    def list_thumb_size(self) -> tuple[int, int]:
        h = max(34, int(self.cell_width * 0.30))
        w = max(28, int(h * 0.82))
        return w, h

    @property
    def list_row_height(self) -> int:
        return self.list_thumb_size[1] + 12

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        if self.list_mode:
            if index.data(ROLE_SECTION):
                return QSize(max(240, self.list_full_width), 30)
            return QSize(max(160, self.list_col_width), self.list_row_height)
        return QSize(self.cell_width + 8, self.art_height + self.title_box_height + 8)

    def _paint_list_header(self, painter: QPainter, option: QStyleOptionViewItem, letter: str) -> None:
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        rect: QRect = option.rect.adjusted(2, 4, -2, -2)
        f = QFont(option.font)
        f.setPointSize(12)
        f.setBold(True)
        painter.setFont(f)
        painter.setPen(QColor(self.accent_color))
        fm = QFontMetrics(f)
        lbl_w = max(22, fm.horizontalAdvance(letter) + 8)
        painter.drawText(QRect(rect.left() + 4, rect.top(), lbl_w, rect.height()), Qt.AlignLeft | Qt.AlignVCenter, letter)
        line_y = rect.center().y()
        line_x1 = rect.left() + lbl_w + 8
        line_x2 = rect.right() - 4
        if line_x2 > line_x1:
            line_col = QColor("#cbd5e1" if self.light_theme else "#2d3446")
            painter.setPen(QPen(line_col, 1))
            painter.drawLine(line_x1, line_y, line_x2, line_y)
        painter.restore()

    def _paint_list_row(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)

        rect: QRect = option.rect.adjusted(2, 1, -2, -1)
        selected = bool(option.state & QStyle.State_Selected)
        hovered = bool(option.state & QStyle.State_MouseOver)

        if selected:
            painter.setBrush(QColor("#d5dde9" if self.light_theme else "#2f3647"))
            painter.setPen(QPen(QColor(self.accent_color), 2))
            painter.drawRoundedRect(rect, 7, 7)
        elif hovered:
            painter.setBrush(QColor("#e6ebf3" if self.light_theme else "#232733"))
            painter.setPen(Qt.NoPen)
            painter.drawRoundedRect(rect, 7, 7)
        else:
            painter.setBrush(QColor("#f4f6fa" if self.light_theme else "#1a1e28"))
            painter.setPen(QPen(QColor("#dde3ee" if self.light_theme else "#262b38"), 1))
            painter.drawRoundedRect(rect, 7, 7)

        tw, th = self.list_thumb_size
        thumb_rect = QRect(rect.left() + 8, rect.top() + (rect.height() - th) // 2, tw, th)
        box_path: str = index.data(ROLE_BOXART) or ""
        title: str = index.data(Qt.DisplayRole) or ""
        meta: str = index.data(ROLE_META) or ""
        fav: bool = bool(index.data(ROLE_FAVORITE))

        pix = self.cache.get_or_request(box_path, thumb_rect.width(), thumb_rect.height())
        if pix is not None and not pix.isNull():
            dpr = pix.devicePixelRatio() or 1.0
            lw = pix.width() / dpr
            lh = pix.height() / dpr
            px = thumb_rect.left() + int((thumb_rect.width() - lw) // 2)
            py = thumb_rect.top() + int((thumb_rect.height() - lh) // 2)
            if self.cover_radius > 0:
                r_clip = min(float(self.cover_radius), lw * 0.45, lh * 0.45)
                clip_path = QPainterPath()
                clip_path.addRoundedRect(QRectF(px, py, lw, lh), r_clip, r_clip)
                painter.save()
                painter.setClipPath(clip_path)
                painter.drawPixmap(px, py, pix)
                painter.restore()
            else:
                painter.drawPixmap(px, py, pix)
        else:
            r_ph = max(2, min(self.cover_radius, 12)) if self.cover_radius > 0 else 0
            painter.setBrush(QColor("#e2e8f0" if self.light_theme else "#252b39"))
            painter.setPen(QPen(QColor("#cbd5e1" if self.light_theme else "#343c4e"), 1))
            painter.drawRoundedRect(thumb_rect, r_ph, r_ph)

        star_space = 28 if fav else 10
        text_left = thumb_rect.right() + 12
        text_w = max(40, rect.right() - text_left - star_space)

        title_col = QColor("#11141a" if selected else "#1a1d24") if self.light_theme else QColor("#ffffff" if selected else "#eef1f7")
        painter.setPen(title_col)
        f_title = QFont(option.font)
        f_title.setPointSize(10)
        f_title.setBold(True)
        painter.setFont(f_title)
        fm_t = QFontMetrics(f_title)
        if meta:
            block_top = rect.top() + max(4, (rect.height() - 40) // 2)
            t_rect = QRect(text_left, block_top, text_w, 22)
            painter.drawText(t_rect, Qt.AlignLeft | Qt.AlignVCenter, fm_t.elidedText(title, Qt.ElideRight, text_w))
            f_meta = QFont(option.font)
            f_meta.setPointSize(9)
            painter.setFont(f_meta)
            fm_m = QFontMetrics(f_meta)
            painter.setPen(QColor("#64748b" if self.light_theme else "#94a3b8"))
            m_rect = QRect(text_left, block_top + 22, text_w, 18)
            painter.drawText(m_rect, Qt.AlignLeft | Qt.AlignVCenter, fm_m.elidedText(meta, Qt.ElideRight, text_w))
        else:
            t_rect = QRect(text_left, rect.top() + 4, text_w, rect.height() - 8)
            painter.drawText(t_rect, Qt.AlignLeft | Qt.AlignVCenter, fm_t.elidedText(title, Qt.ElideRight, text_w))

        if fav:
            painter.setPen(QColor(self.accent_color))
            f_star = QFont(option.font)
            f_star.setPointSize(13)
            painter.setFont(f_star)
            painter.drawText(QRect(rect.right() - 28, rect.top(), 22, rect.height()), Qt.AlignCenter, "★")

        painter.restore()

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        if self.list_mode:
            sec = index.data(ROLE_SECTION)
            if sec:
                self._paint_list_header(painter, option, str(sec))
                return
            self._paint_list_row(painter, option, index)
            return
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)

        rect: QRect = option.rect.adjusted(1, 1, -1, -1)
        selected = bool(option.state & QStyle.State_Selected)
        hovered = bool(option.state & QStyle.State_MouseOver)

        if selected:
            painter.setBrush(QColor("#d5dde9" if self.light_theme else "#2f3647"))
            painter.setPen(QPen(QColor(self.accent_color), 2))
            painter.drawRoundedRect(rect, 7, 7)
        elif hovered:
            painter.setBrush(QColor("#e6ebf3" if self.light_theme else "#232733"))
            painter.setPen(Qt.NoPen)
            painter.drawRoundedRect(rect, 7, 7)

        art_rect = QRect(rect.left() + 3, rect.top() + 3, rect.width() - 6, self.art_height - 6)
        box_path: str = index.data(ROLE_BOXART) or ""
        title: str = index.data(Qt.DisplayRole) or ""
        fav: bool = bool(index.data(ROLE_FAVORITE))

        pix = self.cache.get_or_request(box_path, art_rect.width(), art_rect.height())
        if pix is not None and not pix.isNull():
            dpr = pix.devicePixelRatio() or 1.0
            lw = pix.width() / dpr
            lh = pix.height() / dpr
            x = art_rect.left() + int((art_rect.width() - lw) // 2)
            y = art_rect.top() + int((art_rect.height() - lh) // 2)
            if self.cover_radius > 0:
                r_clip = min(float(self.cover_radius), lw * 0.45, lh * 0.45)
                clip_path = QPainterPath()
                clip_path.addRoundedRect(QRectF(x, y, lw, lh), r_clip, r_clip)
                painter.save()
                painter.setClipPath(clip_path)
                painter.drawPixmap(x, y, pix)
                painter.restore()
            else:
                painter.drawPixmap(x, y, pix)
        else:
            card_bg = QColor(self.card_color) if (self.card_color and QColor(self.card_color).isValid()) else QColor("#e7ebf2" if self.light_theme else "#202430")
            painter.setBrush(card_bg)
            painter.setPen(QPen(QColor("#c8d0de" if self.light_theme else "#2c313e"), 1))
            r_ph = max(0, min(self.cover_radius, 24))
            painter.drawRoundedRect(art_rect, r_ph, r_ph)
            painter.setPen(QColor("#5b6475" if self.light_theme else "#8b92a3"))
            painter.drawText(art_rect.adjusted(8, 8, -8, -8), Qt.AlignCenter | Qt.TextWordWrap, title)

        text_rect = QRect(rect.left() + 4, rect.top() + self.art_height + 3, rect.width() - 8, self.title_box_height)
        title_col = QColor("#11141a" if selected else "#1a1d24") if self.light_theme else QColor("#ffffff" if selected else "#e6e8ee")
        title_font = QFont("Segoe UI", self.title_font_pt, QFont.DemiBold if selected else QFont.Medium)
        painter.setFont(title_font)
        fm = QFontMetrics(title_font)
        if fav:
            star_txt = "★ "
            star_w = fm.horizontalAdvance(star_txt)
            elided = fm.elidedText(title, Qt.ElideRight, max(20, text_rect.width() - star_w))
            total_w = star_w + fm.horizontalAdvance(elided)
            start_x = text_rect.left() + max(0, (text_rect.width() - total_w) // 2)
            painter.setPen(QColor(self.accent_color))
            painter.drawText(QRect(start_x, text_rect.top(), star_w, text_rect.height()), Qt.AlignLeft | Qt.AlignTop, star_txt)
            painter.setPen(title_col)
            painter.drawText(QRect(start_x + star_w, text_rect.top(), text_rect.right() - (start_x + star_w) + 1, text_rect.height()), Qt.AlignLeft | Qt.AlignTop, elided)
        else:
            painter.setPen(title_col)
            elided = fm.elidedText(title, Qt.ElideRight, text_rect.width())
            painter.drawText(text_rect, Qt.AlignHCenter | Qt.AlignTop, elided)

        painter.restore()


# --------------------------------------------------------------------------
# Finestra Principale
# --------------------------------------------------------------------------

_LANG_STOPWORDS: dict[str, set[str]] = {
    "it": {
        "il", "lo", "la", "le", "gli", "i", "di", "del", "della", "delle", "degli", "dei",
        "al", "alla", "alle", "agli", "ai", "dal", "dalla", "dalle", "dagli", "dai",
        "che", "per", "con", "una", "uno", "un", "nel", "nella", "nelle", "negli", "nei",
        "sul", "sulla", "sulle", "sugli", "sui", "tra", "fra", "suo", "sua", "suoi", "sue",
        "tuo", "tua", "tuoi", "tue", "questo", "questa", "questi", "queste", "tutti", "tutte",
        "sono", "più", "anche", "gioco", "giocatore", "livelli", "mondo", "può", "puoi",
        "sarà", "dovrai", "oppure", "dove", "come", "quando", "nuova", "nuovo", "nuovi",
    },
    "en": {
        "the", "and", "of", "to", "in", "is", "you", "that", "with", "for", "are", "this",
        "from", "your", "his", "her", "their", "its", "on", "at", "by", "an", "as", "into",
        "all", "new", "where", "when", "have", "has", "was", "were", "game", "player",
        "players", "world", "levels", "must", "can", "will", "play",
    },
    "fr": {
        "le", "la", "les", "de", "des", "du", "un", "une", "et", "est", "dans", "pour",
        "avec", "qui", "que", "sur", "vous", "votre", "vos", "au", "aux", "ce", "cette",
        "ces", "son", "sa", "ses", "tous", "toutes", "nouveau", "nouvelle", "où", "comme",
        "jeu", "joueur", "joueurs", "monde", "niveaux", "sont", "plus", "peut", "pouvez",
    },
    "es": {
        "el", "la", "los", "las", "de", "del", "al", "un", "una", "unos", "unas", "y",
        "es", "son", "en", "para", "con", "que", "por", "su", "sus", "tu", "tus", "este",
        "esta", "estos", "estas", "todos", "todas", "sobre", "entre", "nuevo", "nueva",
        "donde", "como", "cuando", "juego", "jugador", "jugadores", "mundo", "niveles", "más", "puede",
    },
    "de": {
        "der", "die", "das", "und", "in", "im", "zu", "zum", "zur", "den", "von", "vom",
        "mit", "ist", "sind", "ein", "eine", "einem", "einen", "einer", "eines", "auf",
        "für", "des", "dem", "sich", "als", "auch", "bei", "nach", "über", "alle", "neue",
        "neuen", "deine", "seine", "spiel", "spieler", "welt", "level", "man", "kann", "wird",
    },
}


def _is_text_in_lang(text: str, target_lang: str) -> bool:
    t_lang = (target_lang or "en").lower().split("-")[0]
    if t_lang not in _LANG_STOPWORDS:
        return False
    tokens = re.findall(r"[a-zàáâäèéêëìíîïòóôöùúûüñß]+", (text or "").lower())
    if len(tokens) < 3:
        return False
    scores = {code: sum(1 for tok in tokens if tok in words) for code, words in _LANG_STOPWORDS.items()}
    best_code = max(scores, key=lambda c: scores[c])
    best_score = scores[best_code]
    min_hits = 1 if len(tokens) < 8 else 2
    if best_code != t_lang or best_score < min_hits:
        return False
    second_best = max((v for k, v in scores.items() if k != best_code), default=0)
    return best_score > second_best


class _TranslateSignals(QObject):
    done = Signal(int, str, str)  # game_id, orig, translated
    failed = Signal(int, str)     # game_id, error


class _TranslateTask(QRunnable):
    """Traduce la descrizione di un gioco nella lingua selezionata tramite Google Traduttore."""

    def __init__(self, game_id: int, text: str, signals: _TranslateSignals, target_lang: str = "it"):
        super().__init__()
        self.game_id = game_id
        self.text = text
        self.signals = signals
        self.target_lang = target_lang or "it"

    def run(self) -> None:
        import re
        import requests

        translated = ""
        last_err = ""
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        }

        # 1. Endpoint primario (clients5 dict-chrome-ex, supporta testi lunghi via POST)
        try:
            r = requests.post(
                "https://clients5.google.com/translate_a/t",
                params={"client": "dict-chrome-ex", "sl": "auto", "tl": self.target_lang},
                data={"q": self.text},
                headers=headers,
                timeout=10,
            )
            r.raise_for_status()
            data = r.json()
            if isinstance(data, list):
                parts = []
                for item in data:
                    if isinstance(item, str):
                        parts.append(item)
                    elif isinstance(item, list) and item and isinstance(item[0], str):
                        parts.append(item[0])
                translated = " ".join(p.strip() for p in parts if p.strip()).strip()
            elif isinstance(data, dict) and data.get("sentences"):
                translated = "".join(s.get("trans", "") for s in data["sentences"]).strip()
        except Exception as exc:
            last_err = str(exc)

        # 2. Fallback automatico su MyMemory (a blocchi <= 450 caratteri)
        if not translated:
            try:
                chunks: list[str] = []
                cur = ""
                for sent in re.split(r"(?<=[.!?])\s+", self.text.strip()):
                    if len(cur) + len(sent) + 1 <= 450:
                        cur = f"{cur} {sent}".strip() if cur else sent
                    else:
                        if cur:
                            chunks.append(cur)
                        while len(sent) > 450:
                            cut = sent.rfind(" ", 0, 450)
                            if cut <= 0:
                                cut = 450
                            chunks.append(sent[:cut].strip())
                            sent = sent[cut:].strip()
                        cur = sent
                if cur:
                    chunks.append(cur)

                out_parts: list[str] = []
                for ch in chunks:
                    rm = requests.get(
                        "https://api.mymemory.translated.net/get",
                        params={"q": ch, "langpair": f"en|{self.target_lang}"},
                        headers=headers,
                        timeout=10,
                    )
                    rm.raise_for_status()
                    t_part = ((rm.json().get("responseData") or {}).get("translatedText") or "").strip()
                    if t_part:
                        out_parts.append(t_part)
                translated = " ".join(out_parts).strip()
            except Exception as exc:
                last_err = str(exc)

        if translated:
            self.signals.done.emit(self.game_id, self.text, translated)
        else:
            self.signals.failed.emit(self.game_id, last_err or "Risposta vuota")


class _RaBatchTranslateSignals(QObject):
    done = Signal(str, list)   # target_lang, list[(title, desc)]
    failed = Signal(str)       # error


class _RaBatchTranslateTask(QRunnable):
    """Traduce in batch titoli e descrizioni dei trofei RetroAchievements."""

    def __init__(self, items: list[tuple[str, str]], signals: _RaBatchTranslateSignals, target_lang: str = "it"):
        super().__init__()
        self.items = list(items)
        self.signals = signals
        self.target_lang = target_lang or "it"

    @staticmethod
    def _single_translate(text: str, target_lang: str, headers: dict, requests_mod) -> str:
        r = requests_mod.post(
            "https://clients5.google.com/translate_a/t",
            params={"client": "dict-chrome-ex", "sl": "auto", "tl": target_lang},
            data={"q": text},
            headers=headers,
            timeout=10,
        )
        r.raise_for_status()
        data = r.json()
        if isinstance(data, list):
            parts = []
            for item in data:
                if isinstance(item, str):
                    parts.append(item)
                elif isinstance(item, list) and item and isinstance(item[0], str):
                    parts.append(item[0])
            return " ".join(p.strip() for p in parts if p.strip()).strip()
        if isinstance(data, dict) and data.get("sentences"):
            return "".join(s.get("trans", "") for s in data["sentences"]).strip()
        return ""

    def run(self) -> None:
        import requests

        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        }
        flat_refs: list[tuple[int, int]] = []
        flat_texts: list[str] = []
        for idx, (title, desc) in enumerate(self.items):
            t_clean = " ".join((title or "").split())
            d_clean = " ".join((desc or "").split())
            if t_clean:
                flat_refs.append((idx, 0))
                flat_texts.append(t_clean)
            if d_clean:
                flat_refs.append((idx, 1))
                flat_texts.append(d_clean)

        if not flat_texts:
            self.signals.done.emit(self.target_lang, list(self.items))
            return

        # Raggruppa in batch da max 20 righe / ~1800 caratteri per ridurre le chiamate HTTP
        batches: list[list[str]] = []
        cur_batch: list[str] = []
        cur_len = 0
        for txt in flat_texts:
            if cur_batch and (len(cur_batch) >= 20 or cur_len + len(txt) + 1 > 1800):
                batches.append(cur_batch)
                cur_batch = []
                cur_len = 0
            cur_batch.append(txt)
            cur_len += len(txt) + 1
        if cur_batch:
            batches.append(cur_batch)

        translated_flat: list[str] = []
        last_err = ""
        for batch in batches:
            batch_out: list[str] | None = None
            try:
                r = requests.post(
                    "https://translate.googleapis.com/translate_a/single",
                    params={"client": "gtx", "sl": "auto", "tl": self.target_lang, "dt": "t"},
                    data={"q": "\n".join(batch)},
                    headers=headers,
                    timeout=12,
                )
                r.raise_for_status()
                arr = r.json()
                sentences = arr[0] if isinstance(arr, list) and arr else None
                if isinstance(sentences, list):
                    joined = "".join(
                        seg[0] for seg in sentences if isinstance(seg, list) and seg and isinstance(seg[0], str)
                    )
                    lines = [ln.strip() for ln in joined.split("\n")]
                    if len(lines) == len(batch) and all(lines):
                        batch_out = lines
            except Exception as exc:
                last_err = str(exc)

            if batch_out is None:
                batch_out = []
                for orig_line in batch:
                    try:
                        tr = self._single_translate(orig_line, self.target_lang, headers, requests)
                        batch_out.append(tr or orig_line)
                    except Exception as exc:
                        last_err = str(exc)
                        batch_out.append(orig_line)

            translated_flat.extend(batch_out)

        if len(translated_flat) != len(flat_texts):
            self.signals.failed.emit(last_err or "Translation error")
            return

        out_pairs: list[list[str]] = [[t or "", d or ""] for t, d in self.items]
        changed = False
        for (item_idx, field_idx), tr_val, orig_val in zip(flat_refs, translated_flat, flat_texts):
            if tr_val and tr_val != orig_val:
                changed = True
            out_pairs[item_idx][field_idx] = tr_val or orig_val

        if not changed and last_err:
            self.signals.failed.emit(last_err)
            return

        self.signals.done.emit(self.target_lang, [(p[0], p[1]) for p in out_pairs])


class _TopBarFadeOverlay(QWidget):
    """Leggera dissolvenza verticale tra la barra superiore e lo sfondo sottostante."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._color = QColor("#1b1e25")
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.setFixedHeight(14)

    def set_color(self, color: QColor | str) -> None:
        col = QColor(color)
        if col.isValid():
            self._color = col
            self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        c = self._color
        grad = QLinearGradient(0, 0, 0, self.height())
        grad.setColorAt(0.0, QColor(c.red(), c.green(), c.blue(), 220))
        grad.setColorAt(0.45, QColor(c.red(), c.green(), c.blue(), 95))
        grad.setColorAt(1.0, QColor(c.red(), c.green(), c.blue(), 0))
        p.fillRect(self.rect(), grad)
        p.end()


class _UnifiedTitleBar(QFrame):
    """Barra superiore unificata: icona + menu File/Strumenti/Interfaccia + controlli finestra."""

    def __init__(self, win: QMainWindow, root_dir: str):
        super().__init__(win)
        self._win = win
        self._fade_overlay: Optional[_TopBarFadeOverlay] = None
        self._last_bg = "#1b1e25"
        self.setObjectName("UnifiedTitleBar")
        self.setFixedHeight(50)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 0, 4, 0)
        lay.setSpacing(4)

        self.icon_lbl = QLabel()
        self.icon_lbl.setFixedSize(32, 32)
        self.icon_lbl.setStyleSheet("background: transparent; border: none;")
        icon_p = os.path.join(root_dir, "icons", "app_icon.png")
        if os.path.isfile(icon_p):
            dpr = max(float(win.devicePixelRatioF() or 1.0), 2.0)
            px_sz = round(32 * dpr)
            pm = QPixmap(icon_p).scaled(px_sz, px_sz, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            pm.setDevicePixelRatio(dpr)
            self.icon_lbl.setPixmap(pm)
        lay.addWidget(self.icon_lbl, 0, Qt.AlignVCenter)

        self.menu_bar = QMenuBar(self)
        self.menu_bar.setVisible(False)
        self.menu_bar.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        self.menu_bar.setStyleSheet(
            "QMenuBar { background: transparent; border: none; border-bottom: none; padding: 0px; }"
        )
        lay.addWidget(self.menu_bar, 0, Qt.AlignVCenter)

        self.settings_btn = QPushButton()
        self.settings_btn.setFixedSize(34, 34)
        self.settings_btn.setIcon(make_gear_icon("#f58a1f", 20))
        self.settings_btn.setIconSize(QSize(20, 20))
        self.settings_btn.setCursor(Qt.PointingHandCursor)
        self.settings_btn.setFocusPolicy(Qt.NoFocus)
        lay.addWidget(self.settings_btn, 0, Qt.AlignVCenter)

        self._tools_slot = QHBoxLayout()
        self._tools_slot.setContentsMargins(4, 0, 0, 0)
        self._tools_slot.setSpacing(4)
        lay.addLayout(self._tools_slot)

        self._drag_spacer = QWidget(self)
        self._drag_spacer.setStyleSheet("background: transparent; border: none;")
        self._drag_spacer.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        lay.addWidget(self._drag_spacer, 1)

        self._zoom_slot = QHBoxLayout()
        self._zoom_slot.setContentsMargins(0, 0, 0, 0)
        self._zoom_slot.setSpacing(4)
        lay.addLayout(self._zoom_slot)

        self._right_spacer = QWidget(self)
        self._right_spacer.setStyleSheet("background: transparent; border: none;")
        self._right_spacer.setFixedWidth(0)
        self._right_spacer.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)
        lay.addWidget(self._right_spacer)

        self.min_btn = QPushButton("─")
        self.max_btn = QPushButton("□")
        self.close_btn = QPushButton("✕")
        for btn in (self.min_btn, self.max_btn, self.close_btn):
            btn.setFixedSize(38, 50)
            btn.setFocusPolicy(Qt.NoFocus)
            lay.addWidget(btn)

        self.min_btn.clicked.connect(self._win.showMinimized)
        self.max_btn.clicked.connect(self._toggle_max)
        self.close_btn.clicked.connect(self._win.close)
        self.apply_theme(False)

    def _toggle_max(self) -> None:
        if self._win.isMaximized():
            self._win.showNormal()
        else:
            self._win.showMaximized()
        self.sync_max_icon()

    def sync_max_icon(self) -> None:
        self.max_btn.setText("❐" if self._win.isMaximized() else "□")

    def apply_theme(self, light: bool, border_col: str = "", bg_col: str = "", accent_col: str = "#f58a1f") -> None:
        bg = bg_col if (bg_col and QColor(bg_col).isValid()) else ("#e9edf3" if light else "#1b1e25")
        if bg_col and QColor(bg_col).isValid():
            lum = 0.299 * QColor(bg).red() + 0.587 * QColor(bg).green() + 0.114 * QColor(bg).blue()
            fg = "#1a1d24" if lum > 140 else "#d8dce6"
            hov = QColor(bg).darker(112).name() if lum > 140 else QColor(bg).lighter(125).name()
        else:
            fg = "#1a1d24" if light else "#d8dce6"
            hov = "#d4dae6" if light else "#2f3647"
        self._last_bg = bg
        self.setStyleSheet(
            f"QFrame#UnifiedTitleBar {{ background-color: {bg}; border: none; }}"
        )
        if getattr(self, "_fade_overlay", None) is not None:
            self._fade_overlay.set_color(bg)
        self.menu_bar.setStyleSheet(
            f"QMenuBar {{ background: transparent; border: none; border-bottom: none; padding: 0px; color: {fg}; }} "
            f"QMenuBar::item {{ color: {fg}; }} "
            f"QMenuBar::item:selected {{ background-color: {hov}; color: {fg}; }}"
        )
        btn_css = (
            f"QPushButton {{ background: transparent; border: none; border-radius: 7px; margin: 7px 2px; color: {fg}; font-size: 11pt; padding: 0px; }} "
            f"QPushButton:hover {{ background-color: {hov}; }}"
        )
        self.min_btn.setStyleSheet(btn_css)
        self.max_btn.setStyleSheet(btn_css)
        self.close_btn.setStyleSheet(
            f"QPushButton {{ background: transparent; border: none; border-radius: 7px; margin: 7px 2px; color: {fg}; font-size: 11pt; padding: 0px; }} "
            "QPushButton:hover { background-color: #e81123; color: #ffffff; }"
        )
        if hasattr(self, "settings_btn"):
            ac = accent_col if (accent_col and QColor(accent_col).isValid()) else "#f58a1f"
            self.settings_btn.setIcon(make_gear_icon(ac, 20))
            self.settings_btn.setStyleSheet(
                "QPushButton { background: transparent; border: none; border-radius: 8px; padding: 0px; } "
                f"QPushButton:hover {{ background-color: {hov}; }}"
            )

    def attach_fade_overlay(self, overlay: _TopBarFadeOverlay) -> None:
        self._fade_overlay = overlay
        bg = getattr(self, "_last_bg", None)
        if bg:
            overlay.set_color(bg)

    def set_right_align_width(self, right_col_width: int) -> None:
        # 3 pulsanti finestra da 44px = 132px
        w = max(0, int(right_col_width) - 132)
        self._right_spacer.setFixedWidth(w)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            child = self.childAt(event.position().toPoint())
            if child in (None, self._drag_spacer, self._right_spacer, self.icon_lbl):
                wh = self._win.windowHandle()
                if wh is not None:
                    wh.startSystemMove()
                    event.accept()
                    return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            child = self.childAt(event.position().toPoint())
            if child in (None, self._drag_spacer, self._right_spacer, self.icon_lbl):
                self._toggle_max()
                event.accept()
                return
        super().mouseDoubleClickEvent(event)


class _FramelessResizeFilter(QObject):
    """Abilita il ridimensionamento sui bordi della finestra principale frameless."""

    MARGIN = 5

    def __init__(self, win: QMainWindow):
        super().__init__(win)
        self._win = win

    def _edges_at(self, global_pos: QPoint) -> Qt.Edges:
        if self._win.isMaximized():
            return Qt.Edges()
        r = self._win.frameGeometry()
        m = self.MARGIN
        edges = Qt.Edges()
        if abs(global_pos.x() - r.left()) <= m:
            edges |= Qt.LeftEdge
        elif abs(global_pos.x() - r.right()) <= m:
            edges |= Qt.RightEdge
        if abs(global_pos.y() - r.top()) <= m:
            edges |= Qt.TopEdge
        elif abs(global_pos.y() - r.bottom()) <= m:
            edges |= Qt.BottomEdge
        return edges

    def eventFilter(self, obj, event) -> bool:
        if not self._win.isVisible() or self._win.isMinimized():
            return False
        t = event.type()
        if t in (QEvent.MouseMove, QEvent.MouseButtonPress) and isinstance(obj, QWidget):
            if obj.window() is not self._win:
                return False
            gpos = event.globalPosition().toPoint()
            edges = self._edges_at(gpos)
            if t == QEvent.MouseMove:
                if edges in (Qt.LeftEdge | Qt.TopEdge, Qt.RightEdge | Qt.BottomEdge):
                    self._win.setCursor(Qt.SizeFDiagCursor)
                elif edges in (Qt.RightEdge | Qt.TopEdge, Qt.LeftEdge | Qt.BottomEdge):
                    self._win.setCursor(Qt.SizeBDiagCursor)
                elif edges in (Qt.LeftEdge, Qt.RightEdge):
                    self._win.setCursor(Qt.SizeHorCursor)
                elif edges in (Qt.TopEdge, Qt.BottomEdge):
                    self._win.setCursor(Qt.SizeVerCursor)
                else:
                    self._win.unsetCursor()
            elif t == QEvent.MouseButtonPress and event.button() == Qt.LeftButton and edges:
                wh = self._win.windowHandle()
                if wh is not None:
                    wh.startSystemResize(edges)
                    return True
        return False


def _paint_zoom_track(widget: QWidget, accent: str, frac: float, label: str = "") -> None:
    p = QPainter(widget)
    p.setRenderHint(QPainter.Antialiasing, True)
    w = float(widget.width())
    h = float(widget.height())
    thumb_d = 22.0
    track_h = 4.0
    y_tr = (h - track_h) / 2.0
    frac = max(0.0, min(1.0, frac))
    max_offset = max(0.0, w - thumb_d)
    thumb_x = max_offset * frac

    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#5c667e"))
    p.drawRoundedRect(QRectF(0.0, y_tr, w, track_h), 2.0, 2.0)

    fill_col = QColor(accent)
    fill_col.setAlpha(190)
    p.setBrush(fill_col)
    fill_w = max(thumb_d * 0.5, thumb_x + thumb_d * 0.5)
    p.drawRoundedRect(QRectF(0.0, y_tr, min(w, fill_w), track_h), 2.0, 2.0)

    thumb_y = (h - thumb_d) / 2.0
    p.setBrush(QColor(accent))
    p.setPen(QPen(QColor("#FFD8A8"), 1.2))
    p.drawEllipse(QRectF(thumb_x, thumb_y, thumb_d, thumb_d))

    if label:
        f = p.font()
        f.setPointSizeF(9.0)
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor("#0A0D14"))
        p.drawText(QRectF(thumb_x, thumb_y, thumb_d, thumb_d), Qt.AlignCenter, label)
    p.end()


class StepZoomTrack(QWidget):
    """Barra zoom a step con cursore circolare e numero colonne al centro (9 -> 2)."""

    colsChanged = Signal(int)
    released = Signal()

    def __init__(self, accent_color: str = "#f58a1f", parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._accent = accent_color or "#f58a1f"
        self._cols = 5
        self._min_cols = 2
        self._max_cols = 9
        self.setFixedSize(112, 26)
        self.setCursor(Qt.PointingHandCursor)

    def setAccentColor(self, accent_color: str) -> None:
        self._accent = accent_color or "#f58a1f"
        self.update()

    def setState(self, cols: int, min_cols: int = 2, max_cols: int = 9) -> None:
        self._min_cols = min_cols
        self._max_cols = max(min_cols, max_cols)
        self._cols = max(self._min_cols, min(self._max_cols, int(cols)))
        self.update()

    def _emit_from_x(self, x_px: float) -> None:
        w = max(1.0, float(self.width()))
        frac = max(0.0, min(1.0, x_px / w))
        span = max(1, self._max_cols - self._min_cols)
        target = max(self._min_cols, min(self._max_cols, round(self._max_cols - frac * span)))
        if target != self._cols:
            self._cols = int(target)
            self.update()
            self.colsChanged.emit(int(target))

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self._emit_from_x(float(event.position().x()))
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if event.buttons() & Qt.LeftButton:
            self._emit_from_x(float(event.position().x()))
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self.released.emit()
        super().mouseReleaseEvent(event)

    def paintEvent(self, _event) -> None:
        span = max(1, self._max_cols - self._min_cols)
        frac = float(self._max_cols - self._cols) / float(span)
        _paint_zoom_track(self, self._accent, frac, str(self._cols))


class FluidZoomTrack(QWidget):
    """Barra zoom fluida con lo stesso design di StepZoomTrack ma senza numero sul cursore."""

    valueChanged = Signal(int)
    released = Signal()

    def __init__(self, min_val: int = 100, max_val: int = 360, accent_color: str = "#f58a1f", parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._accent = accent_color or "#f58a1f"
        self._min = min_val
        self._max = max(min_val + 1, max_val)
        self._val = min_val
        self.setFixedSize(112, 26)
        self.setCursor(Qt.PointingHandCursor)

    def setAccentColor(self, accent_color: str) -> None:
        self._accent = accent_color or "#f58a1f"
        self.update()

    def value(self) -> int:
        return self._val

    def setValue(self, val: int) -> None:
        clamped = max(self._min, min(self._max, int(val)))
        if clamped != self._val:
            self._val = clamped
            self.update()
            if not self.signalsBlocked():
                self.valueChanged.emit(clamped)

    def _emit_from_x(self, x_px: float) -> None:
        w = max(1.0, float(self.width()))
        frac = max(0.0, min(1.0, x_px / w))
        target = max(self._min, min(self._max, round(self._min + frac * (self._max - self._min))))
        if target != self._val:
            self._val = int(target)
            self.update()
            self.valueChanged.emit(int(target))

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self._emit_from_x(float(event.position().x()))
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if event.buttons() & Qt.LeftButton:
            self._emit_from_x(float(event.position().x()))
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self.released.emit()
        super().mouseReleaseEvent(event)

    def paintEvent(self, _event) -> None:
        frac = float(self._val - self._min) / float(max(1, self._max - self._min))
        _paint_zoom_track(self, self._accent, frac, "")


