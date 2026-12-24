"""
bigscreen.py - Modalita' Schermo Intero semplificata stile Console / Pad (XInput + Tastiera).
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
    QEasingCurve,
    QEvent,
    QModelIndex,
    QObject,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    QSize,
    Qt,
    QThreadPool,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QIcon,
    QImage,
    QKeyEvent,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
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
from ui.widgets import _CirclePlusButton, _TranslateSignals, _TranslateTask, _is_text_in_lang, make_gear_icon


from ui.bigscreen_parts import (
    XInputPoller,
    _BigConfirmDialog,
    _BigFavoriteFolderDialog,
    _BigGridDelegate,
    _BigGridModel,
    _BigPlatformDelegate,
    _ConsoleAppearanceDialog,
    _ConsoleSettingsMenuDialog,
    _VirtualKeyboardSearchDialog,
    _build_hints_bar,
    _make_abxy_icon,
)

# ---------------------------------------------------------------------------
# Finestra Schermo Intero Semplificata (Pad / Tastiera)
# ---------------------------------------------------------------------------

class _ConsoleZoomTrack(QWidget):
    """Barra zoom stile EasyLauncher Android con cursore circolare e numero colonne al centro."""

    colsChanged = Signal(int)

    def __init__(self, accent_color: str = "#f58a1f", parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._accent = accent_color or "#f58a1f"
        self._cols = 8
        self._min_cols = 3
        self._max_cols = 12
        self.setFixedSize(124, 28)
        self.setCursor(Qt.PointingHandCursor)

    def setState(self, cols: int, min_cols: int, max_cols: int) -> None:
        self._cols = cols
        self._min_cols = min_cols
        self._max_cols = max(min_cols, max_cols)
        self.update()

    def _emit_from_x(self, x_px: float) -> None:
        w = max(1.0, float(self.width()))
        frac = max(0.0, min(1.0, x_px / w))
        span = max(1, self._max_cols - self._min_cols)
        target = max(self._min_cols, min(self._max_cols, round(self._max_cols - frac * span)))
        if target != self._cols:
            self.colsChanged.emit(int(target))

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self._emit_from_x(float(event.position().x()))
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if event.buttons() & Qt.LeftButton:
            self._emit_from_x(float(event.position().x()))
        super().mouseMoveEvent(event)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        w = float(self.width())
        h = float(self.height())
        thumb_d = 24.0
        track_h = 4.0
        y_tr = (h - track_h) / 2.0
        span = max(1, self._max_cols - self._min_cols)
        frac = max(0.0, min(1.0, float(self._max_cols - self._cols) / float(span)))
        max_offset = max(0.0, w - thumb_d)
        thumb_x = max_offset * frac

        # Traccia di sfondo
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#5c667e"))
        p.drawRoundedRect(QRectF(0.0, y_tr, w, track_h), 2.0, 2.0)

        # Riempimento attivo
        fill_col = QColor(self._accent)
        fill_col.setAlpha(190)
        p.setBrush(fill_col)
        fill_w = max(thumb_d * 0.5, thumb_x + thumb_d * 0.5)
        p.drawRoundedRect(QRectF(0.0, y_tr, min(w, fill_w), track_h), 2.0, 2.0)

        # Cursore circolare con numero al centro (stile Android)
        thumb_y = (h - thumb_d) / 2.0
        p.setBrush(QColor(self._accent))
        p.setPen(QPen(QColor("#FFD8A8"), 1.2))
        p.drawEllipse(QRectF(thumb_x, thumb_y, thumb_d, thumb_d))

        f = p.font()
        f.setPointSizeF(9.5)
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor("#0A0D14"))
        p.drawText(QRectF(thumb_x, thumb_y, thumb_d, thumb_d), Qt.AlignCenter, str(self._cols))
        p.end()


class _PageTransitionOverlay(QWidget):
    """Overlay leggero che anima in slide+fade la pagina uscente senza appesantire le liste."""

    def __init__(self, parent: QWidget, old_pm: QPixmap, direction: int = 1):
        super().__init__(parent)
        self._old_pm = old_pm
        self._direction = 1 if direction >= 0 else -1
        self._progress = 0.0
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(240)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        self._anim.valueChanged.connect(self._on_val)
        self._anim.finished.connect(self._on_done)

    def _on_val(self, val) -> None:
        self._progress = float(val)
        self.update()

    def _on_done(self) -> None:
        self.hide()
        self.deleteLater()

    def start(self) -> None:
        if self._anim.state() != QVariantAnimation.Running:
            self._anim.start()

    def stop_now(self) -> None:
        if self._anim.state() == QVariantAnimation.Running:
            self._anim.stop()
        self._on_done()

    def paintEvent(self, _event) -> None:
        if self._old_pm.isNull():
            return
        p = QPainter(self)
        p.setOpacity(max(0.0, 1.0 - self._progress))
        dx = -44.0 * self._direction * self._progress
        p.drawPixmap(QPointF(dx, 0.0), self._old_pm)
        p.end()


class _MediaDotButton(QPushButton):
    """Puntino cliccabile e navigabile da controller per selezionare foto o video."""

    def __init__(self, accent_color: str = "#f58a1f", parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._accent = accent_color or "#f58a1f"
        self.setCheckable(True)
        self.setFocusPolicy(Qt.NoFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(26, 26)
        self.setStyleSheet("background: transparent; border: none;")

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        cx = self.width() / 2.0
        cy = self.height() / 2.0
        active = self.isChecked()
        nav = bool(self.property("navActive"))
        if nav:
            p.setPen(QPen(QColor("#ffffff"), 2.2))
            p.setBrush(QColor(self._accent))
            p.drawEllipse(QPointF(cx, cy), 8.0, 8.0)
        elif active:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(self._accent))
            p.drawEllipse(QPointF(cx, cy), 6.5, 6.5)
        else:
            p.setPen(QPen(QColor(255, 255, 255, 80), 1.2))
            p.setBrush(QColor("#5c667e"))
            p.drawEllipse(QPointF(cx, cy), 5.5, 5.5)
        p.end()


class _HeroBannerFrame(QFrame):
    """Banner Hero superiore in stile Playnite con sfumatura verso il basso."""

    def __init__(self, full_bleed: bool = False, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._full_bleed = bool(full_bleed)
        self._hero_pm: Optional[QPixmap] = None
        self._cache_key = None
        self._cache_pm: Optional[QPixmap] = None
        self.setStyleSheet("background: transparent; border: none;")

    def set_pixmap(self, pm: Optional[QPixmap]) -> None:
        self._hero_pm = pm if (pm is not None and not pm.isNull()) else None
        self._cache_key = None
        self.update()

    def paintEvent(self, event) -> None:
        w, h = self.width(), self.height()
        if w <= 2 or h <= 2:
            return
        pm_id = id(self._hero_pm) if self._hero_pm is not None else 0
        key = (w, h, pm_id)
        if self._cache_pm is None or self._cache_key != key:
            out = QPixmap(w, h)
            out.fill(Qt.transparent)
            p = QPainter(out)
            p.setRenderHint(QPainter.Antialiasing, True)
            p.setRenderHint(QPainter.SmoothPixmapTransform, True)

            path = QPainterPath()
            r = 14.0
            if self._full_bleed:
                path.addRoundedRect(QRectF(0.0, 0.0, float(w), float(h)), r, r)
            else:
                path.moveTo(0, h)
                path.lineTo(0, r)
                path.quadTo(0, 0, r, 0)
                path.lineTo(w - r, 0)
                path.quadTo(w, 0, w, r)
                path.lineTo(w, h)
                path.closeSubpath()
            p.setClipPath(path)

            if self._hero_pm is not None:
                scaled = self._hero_pm.scaled(w, h, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
                sx = max(0, (scaled.width() - w) // 2)
                sy = max(0, int((scaled.height() - h) * (0.22 if self._full_bleed else 0.28)))
                p.drawPixmap(0, 0, scaled, sx, sy, w, h)

                vg = QLinearGradient(0, 0, 0, h)
                if self._full_bleed:
                    vg.setColorAt(0.0, QColor(12, 16, 24, 15))
                    vg.setColorAt(0.36, QColor(12, 16, 24, 65))
                    vg.setColorAt(0.58, QColor(12, 16, 24, 185))
                    vg.setColorAt(1.0, QColor(12, 16, 24, 238))
                else:
                    vg.setColorAt(0.0, QColor(14, 18, 28, 15))
                    vg.setColorAt(0.48, QColor(14, 18, 28, 85))
                    vg.setColorAt(0.84, QColor(14, 18, 28, 145))
                    vg.setColorAt(1.0, QColor(14, 18, 28, 165))
                p.fillRect(0, 0, w, h, vg)

                hg = QLinearGradient(0, 0, w * 0.62, 0)
                hg.setColorAt(0.0, QColor(14, 18, 28, 155 if self._full_bleed else 165))
                hg.setColorAt(0.55, QColor(14, 18, 28, 65 if self._full_bleed else 75))
                hg.setColorAt(1.0, QColor(14, 18, 28, 0))
                p.fillRect(0, 0, w, h, hg)
            else:
                bg = QLinearGradient(0, 0, 0, h)
                bg.setColorAt(0.0, QColor(24, 30, 46, 150))
                bg.setColorAt(1.0, QColor(14, 18, 28, 185 if self._full_bleed else 165))
                p.fillRect(0, 0, w, h, bg)

            p.end()
            self._cache_pm = out
            self._cache_key = key

        wp = QPainter(self)
        wp.drawPixmap(0, 0, self._cache_pm)
        wp.end()


class BigScreenWindow(QWidget):
    """Modalita' Console a schermo intero per scegliere piattaforme e giochi col pad."""

    def __init__(
        self,
        db: Database,
        config: Config,
        game_model,
        thumb_cache,
        blur_fn: Callable[[str, int], Optional[QPixmap]],
        on_game_launched: Optional[Callable[[int, object], None]] = None,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self.db = db
        self.config = config
        self.game_model = _BigGridModel(self.db, self)
        self.thumb_cache = thumb_cache
        self._blur_fn = blur_fn
        self._on_game_launched = on_game_launched

        self._bs_theme = self.config.get("bs_theme", "dark") or "dark"
        self._bs_detail_layout = (self.config.get("bs_detail_layout", "classic") or "classic").strip().lower()
        if self._bs_detail_layout not in ("classic", "hero", "showcase"):
            self._bs_detail_layout = "classic"
        self._accent = (
            self.config.get("bs_accent_color", "")
            or self.config.get("accent_color", "#f58a1f")
            or "#f58a1f"
        )
        self._bs_dyn_blur = bool(self.config.get("bs_bg_dynamic_blur", True))
        self._bs_blur_radius = max(8, min(80, int(self.config.get("bs_bg_dynamic_blur_radius", 38) or 38)))
        self._bs_blur_intensity = max(10, min(80, int(self.config.get("bs_bg_dynamic_blur_intensity", 35) or 35)))
        raw_bs_img = self.config.get("bs_bg_image", "") or ""
        self._bs_bg_image = self.db.resolve(raw_bs_img) if raw_bs_img else ""
        self._bs_bg_color = self.config.get("bs_bg_color", "") or ""
        self._bs_bar_color = self.config.get("bs_bar_color", "") or ""
        self._bs_card_color = self.config.get("bs_card_color", "") or ""
        if not QColor(self._accent).isValid():
            self._accent = "#f58a1f"

        self._bg_pixmap: Optional[QPixmap] = None
        self._bg_cache: dict[str, QPixmap] = {}
        self._plat_bg_cache: dict[tuple[Optional[int], bool], str] = {}
        self._platforms: list[dict] = []  # {"id": Optional[int], "fav": bool, "name": str, "count": int, "icon": QIcon}
        self._cur_plat_idx: int = 0
        self._cur_section_id: Optional[int] = None
        self._cur_section_title: str = ""
        self._cur_section_fav: bool = False
        self._search_query: str = ""
        self._search_include_subfolders: bool = False
        self._folder_history: list[tuple[Optional[int], str, bool]] = []
        self._last_folder_open_ts: float = 0.0
        self._detail_game_id: Optional[int] = None
        self._detail_logo_pm: Optional[QPixmap] = None
        self._detail_photos: list[QPixmap] = []
        self._detail_photo_idx: int = 0
        self._detail_has_video: bool = False
        self._detail_vid_local: str = ""
        self._detail_vid_url: str = ""
        self._detail_vid_mode: str = "off"
        self._detail_nav_btn: Optional[QPushButton] = None
        self._plat_settings_focused: bool = False
        self._translated_cache: dict[int, tuple[str, str]] = {}
        self._showing_translated: bool = False
        self._translate_signals = _TranslateSignals()
        self._translate_signals.done.connect(self._on_desc_translated)
        self._translate_signals.failed.connect(self._on_desc_translate_failed)
        self._ra_worker = None
        self._active_ra_dlg = None
        self._ra_silent: bool = False
        self._ra_cache: dict[int, dict] = {}
        self._active_procs: list[tuple[int, object]] = []
        saved_cols = self.config.get("bigscreen_cols", 8)
        self._grid_cols: int = int(saved_cols) if isinstance(saved_cols, int) and saved_cols >= 3 else 8

        self.setWindowTitle(t("bs_title"))
        self.setWindowFlags(Qt.Window | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_DeleteOnClose, True)

        self._build_ui()
        self.thumb_cache.signals.loaded.connect(self._on_thumb_loaded)
        self._load_platforms()

        self._poller = XInputPoller(self)
        self._poller.connected_changed.connect(self._on_pad_status)
        self._poller.nav.connect(self._on_pad_nav)
        self._poller.action.connect(self._on_pad_action)
        self._poller.b_hold_changed.connect(self._on_b_hold_changed)
        self._poller.start()
        self._cursor_hidden = False
        self._ignore_mouse_until: float = 0.0
        self._cursor_hide_timer = QTimer(self)
        self._cursor_hide_timer.setSingleShot(True)
        self._cursor_hide_timer.setInterval(2500)
        self._cursor_hide_timer.timeout.connect(self._hide_cursor_for_pad)
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
        QTimer.singleShot(2500, self._hide_cursor_for_pad)

        self._clock_timer = QTimer(self)
        self._clock_timer.setInterval(1000)
        self._clock_timer.timeout.connect(self._update_clock_and_procs)
        self._clock_timer.start()
        self._update_clock_and_procs()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(36, 26, 36, 22)
        root.setSpacing(16)

        # Barra superiore
        top = QHBoxLayout()
        top.setSpacing(14)
        is_light = self._bs_theme == "light"
        hdr_fg = "#181d29" if is_light else "#ffffff"
        sub_fg = "#2b3344" if is_light else "#b5bfd4"
        self.left_title_lbl = QLabel(t("bs_platforms_hdr"))
        self.left_title_lbl.setStyleSheet(
            f"font-size: 26px; font-weight: bold; color: {hdr_fg}; background: transparent;"
        )
        self.left_sub_lbl = QLabel("")
        self.left_sub_lbl.setStyleSheet(f"font-size: 14px; color: {sub_fg}; background: transparent;")
        top_pill_bg = self._bs_bar_color if (self._bs_bar_color and QColor(self._bs_bar_color).isValid()) else "#181d29"
        top_pill_border = "#5c667e"
        top_btn_css = (
            f"QPushButton {{ background-color: {top_pill_bg}; color: #ffffff; "
            f"border: 3px solid {top_pill_border}; border-radius: 12px; "
            f"padding: 0px 16px; font-size: 14px; font-weight: bold; }} "
            f"QPushButton:hover {{ border-color: {self._accent}; background-color: #282f41; }}"
        )

        self._top_pill_bg = top_pill_bg
        self._top_pill_border = top_pill_border
        self.settings_btn = QPushButton("")
        self.settings_btn.setIcon(make_gear_icon("#ffffff", 22))
        self.settings_btn.setIconSize(QSize(22, 22))
        self.settings_btn.setFocusPolicy(Qt.NoFocus)
        self.settings_btn.setCursor(Qt.PointingHandCursor)
        self.settings_btn.setFixedSize(42, 42)
        self.settings_btn.setToolTip(t("bs_settings_tip"))
        self.settings_btn.clicked.connect(self._open_console_settings_menu)
        self._set_settings_btn_focused(False)

        top.addWidget(self.left_title_lbl)
        top.addWidget(self.left_sub_lbl)
        self.plat_logo_lbl = QLabel("")
        self.plat_logo_lbl.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.plat_logo_lbl.setStyleSheet("background: transparent;")
        self.plat_logo_lbl.setVisible(False)
        top.addWidget(self.plat_logo_lbl)
        top.addStretch(1)

        self.header_lbl = QLabel("")
        self.header_lbl.setStyleSheet(
            f"font-size: 26px; font-weight: bold; color: {hdr_fg}; background: transparent;"
        )
        self.header_lbl.setVisible(False)
        self.sub_lbl = QLabel("")
        self.sub_lbl.setStyleSheet(f"font-size: 14px; color: {sub_fg}; background: transparent;")
        self.sub_lbl.setVisible(False)
        top.addWidget(self.header_lbl)
        top.addWidget(self.sub_lbl)

        self.zoom_pill = QFrame()
        self.zoom_pill.setFixedHeight(42)
        self.zoom_pill.setStyleSheet(
            f"QFrame {{ background-color: {top_pill_bg}; "
            f"border: 3px solid {top_pill_border}; border-radius: 21px; }}"
        )
        zp_lay = QHBoxLayout(self.zoom_pill)
        zp_lay.setContentsMargins(10, 0, 10, 0)
        zp_lay.setSpacing(6)
        self.zoom_l1_btn = QPushButton("L1")
        self.zoom_l1_btn.setCursor(Qt.PointingHandCursor)
        self.zoom_l1_btn.setFixedSize(28, 28)
        self.zoom_l1_btn.clicked.connect(lambda: self._zoom_grid(+1))
        self.zoom_track = _ConsoleZoomTrack(self._accent, self.zoom_pill)
        self.zoom_track.colsChanged.connect(self._set_grid_cols)
        self.zoom_r1_btn = QPushButton("R1")
        self.zoom_r1_btn.setCursor(Qt.PointingHandCursor)
        self.zoom_r1_btn.setFixedSize(28, 28)
        self.zoom_r1_btn.clicked.connect(lambda: self._zoom_grid(-1))
        zp_lay.addWidget(self.zoom_l1_btn)
        zp_lay.addWidget(self.zoom_track)
        zp_lay.addWidget(self.zoom_r1_btn)
        self.zoom_pill.setVisible(False)
        top.addWidget(self.zoom_pill)

        pad_pill = QFrame()
        pad_pill.setFixedHeight(42)
        pad_pill.setStyleSheet(
            f"QFrame {{ background-color: {top_pill_bg}; "
            f"border: 3px solid {top_pill_border}; border-radius: 12px; }}"
        )
        pp_lay = QHBoxLayout(pad_pill)
        pp_lay.setContentsMargins(14, 0, 16, 0)
        pp_lay.setSpacing(9)
        self.pad_icon_lbl = QLabel("⌨")
        self.pad_icon_lbl.setStyleSheet("color: #ffffff; font-size: 16px; border: none; background: transparent;")
        self.pad_lbl = QLabel(t("bs_pad_ready"))
        self.pad_lbl.setStyleSheet("color: #ffffff; font-size: 14px; font-weight: bold; border: none; background: transparent;")
        pp_lay.addWidget(self.pad_icon_lbl)
        pp_lay.addWidget(self.pad_lbl)
        top.addWidget(self.settings_btn)
        top.addWidget(pad_pill)

        self.clock_lbl = QLabel("")
        self.clock_lbl.setStyleSheet(
            f"font-size: 18px; font-weight: bold; color: {'#181d29' if is_light else '#eef1f7'}; background: transparent;"
        )
        top.addWidget(self.clock_lbl)
        root.addLayout(top)

        # Area centrale a 2 pagine: Piattaforme (0) / Giochi (1)
        self.stack = QStackedWidget()
        self.stack.setStyleSheet("background: transparent; border: none;")

        self.plat_list = QListWidget()
        self.plat_list.setViewMode(QListView.IconMode)
        self.plat_list.setResizeMode(QListView.Adjust)
        self.plat_list.setMovement(QListView.Static)
        self.plat_list.setWrapping(True)
        self.plat_list.setSpacing(14)
        self.plat_list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.plat_list.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.plat_list.setFrameShape(QFrame.NoFrame)
        self.plat_list.setStyleSheet("QListWidget { background: transparent; border: none; outline: 0; }")
        self.plat_list.viewport().setAutoFillBackground(False)
        self.plat_list.viewport().setStyleSheet("background: transparent;")
        self.plat_delegate = _BigPlatformDelegate(self._accent, self.plat_list, card_color=self._bs_card_color)
        self.plat_list.setItemDelegate(self.plat_delegate)
        self.plat_list.itemActivated.connect(lambda _it: self._enter_selected_platform())
        self.plat_list.itemClicked.connect(lambda _it: self._enter_selected_platform())
        self.plat_list.currentRowChanged.connect(self._on_platform_row_changed)
        self.stack.addWidget(self.plat_list)

        # Pagina Giochi
        games_page = QWidget()
        games_page.setStyleSheet("background: transparent;")
        gp_lay = QVBoxLayout(games_page)
        gp_lay.setContentsMargins(0, 0, 0, 0)
        gp_lay.setSpacing(12)

        from ui_main import BoxArtDelegate

        self.game_grid = QListView()
        self.game_grid.setModel(self.game_model)
        self.game_grid.setViewMode(QListView.IconMode)
        self.game_grid.setResizeMode(QListView.Adjust)
        self.game_grid.setMovement(QListView.Static)
        self.game_grid.setUniformItemSizes(True)
        self.game_grid.setSpacing(16)
        self.game_grid.setSelectionMode(QAbstractItemView.SingleSelection)
        self.game_grid.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.game_grid.setFrameShape(QFrame.NoFrame)
        self.game_grid.setStyleSheet("QListView { background: transparent; border: none; outline: 0; }")
        self.game_grid.viewport().setAutoFillBackground(False)
        self.game_grid.viewport().setStyleSheet("background: transparent;")
        self.game_delegate = BoxArtDelegate(self.thumb_cache, self.game_grid)
        self.game_delegate.cell_width = 210
        self.game_delegate.accent_color = self._accent
        self.game_delegate.card_color = self._bs_card_color
        self.game_delegate.light_theme = False
        self.game_delegate.scale_title = True
        self.grid_delegate = _BigGridDelegate(self.game_delegate, self._accent, self.game_grid, card_color=self._bs_card_color)
        self.game_grid.setItemDelegate(self.grid_delegate)
        self.game_grid.selectionModel().currentChanged.connect(self._on_game_changed)
        self.game_grid.doubleClicked.connect(lambda _idx: self._activate_current_grid_item())
        gp_lay.addWidget(self.game_grid, 1)

        # Barra dettagli gioco selezionato
        self.info_bar = QFrame()
        if self._bs_bar_color and QColor(self._bs_bar_color).isValid():
            _bc = QColor(self._bs_bar_color)
            _ib_bg = f"rgba({_bc.red()}, {_bc.green()}, {_bc.blue()}, 220)"
        else:
            _ib_bg = "rgba(18, 22, 32, 205)"
        self.info_bar.setStyleSheet(
            f"QFrame {{ background-color: {_ib_bg}; "
            "border: 1px solid rgba(255, 255, 255, 28); border-radius: 12px; }"
        )
        ib_lay = QHBoxLayout(self.info_bar)
        ib_lay.setContentsMargins(18, 10, 18, 10)
        ib_lay.setSpacing(16)
        self.game_title_lbl = QLabel("—")
        self.game_title_lbl.setStyleSheet("font-size: 19px; font-weight: bold; color: #ffffff; border: none; background: transparent;")
        self.game_meta_lbl = QLabel("")
        self.game_meta_lbl.setStyleSheet("font-size: 13px; color: #b5bfd4; border: none; background: transparent;")
        ib_lay.addWidget(self.game_title_lbl)
        ib_lay.addWidget(self.game_meta_lbl, 1)

        self.launch_btn = QPushButton(t("bs_btn_select_game"))
        self.launch_btn.setIcon(_make_abxy_icon("a", 22))
        self.launch_btn.setIconSize(QSize(22, 22))
        self.launch_btn.setFocusPolicy(Qt.NoFocus)
        self.launch_btn.setCursor(Qt.PointingHandCursor)
        self.launch_btn.setStyleSheet(
            f"QPushButton {{ background-color: {self._accent}; color: #111318; "
            "border: none; border-radius: 8px; padding: 8px 18px; font-size: 14px; font-weight: bold; }}"
        )
        self.launch_btn.clicked.connect(self._activate_current_grid_item)
        ib_lay.addWidget(self.launch_btn)
        gp_lay.addWidget(self.info_bar)

        self.stack.addWidget(games_page)

        # Pagina 2: Schermata Dettaglio Gioco (layout 'classic', 'hero' o 'showcase')
        is_showcase = self._bs_detail_layout == "showcase"
        is_hero = self._bs_detail_layout == "hero"
        is_hero_like = is_hero or is_showcase
        detail_page = QWidget()
        detail_page.setStyleSheet("background: transparent;")

        self.detail_logo_lbl = QLabel("")
        self.detail_logo_lbl.setStyleSheet("background: transparent; border: none; color: #8f99ad; font-size: 14px;")
        if is_showcase:
            self.detail_logo_lbl.setAlignment(Qt.AlignLeft | Qt.AlignTop)
            self.detail_logo_lbl.setMaximumHeight(105)
        elif is_hero:
            self.detail_logo_lbl.setAlignment(Qt.AlignLeft | Qt.AlignBottom)
            self.detail_logo_lbl.setMaximumHeight(92)
        else:
            self.detail_logo_lbl.setAlignment(Qt.AlignCenter)
            self.detail_logo_lbl.setMinimumHeight(130)

        self.detail_title_lbl = QLabel("—")
        self.detail_title_lbl.setWordWrap(True)
        if is_hero_like:
            self.detail_title_lbl.setMaximumWidth(620)
            self.detail_title_lbl.setStyleSheet(
                f"font-size: {30 if is_showcase else 28}px; font-weight: bold; color: #ffffff; border: none; background: transparent;"
            )
        else:
            self.detail_title_lbl.setStyleSheet("font-size: 26px; font-weight: bold; color: #ffffff; border: none; background: transparent;")

        self.detail_meta_lbl = QLabel("")
        self.detail_meta_lbl.setWordWrap(True)
        self.detail_meta_lbl.setStyleSheet("font-size: 14px; font-weight: 600; color: #ff6b6b; border: none; background: transparent;")
        self.detail_meta_lbl.setVisible(False)

        self.detail_play_btn = QPushButton(t("bs_btn_play"))
        self.detail_play_btn.setFocusPolicy(Qt.NoFocus)
        self.detail_play_btn.setCursor(Qt.PointingHandCursor)
        self.detail_play_btn.setMinimumHeight(58 if is_hero_like else 74)
        if is_hero_like:
            self.detail_play_btn.setMinimumWidth(240)
        self.detail_play_btn.setStyleSheet(
            f"QPushButton {{ background-color: {self._accent}; color: #111318; "
            f"border: 3px solid transparent; border-radius: {12 if is_hero_like else 14}px; "
            f"font-size: {22 if is_hero_like else 24}px; font-weight: 900; letter-spacing: 1px; outline: none; }} "
            "QPushButton:hover { background-color: #ff9f3f; } "
            'QPushButton[navActive="true"] { border: 3px solid #ffffff; } '
            "QPushButton:pressed { padding-top: 4px; }"
        )
        self.detail_play_btn.clicked.connect(self._launch_current_game)

        self.detail_fav_btn = QPushButton(f"☆  {t('bs_hint_fav')}")
        self.detail_fav_btn.setFocusPolicy(Qt.NoFocus)
        self.detail_fav_btn.setCursor(Qt.PointingHandCursor)
        self.detail_fav_btn.setMinimumHeight(58 if is_hero_like else 74)
        self.detail_fav_btn.setFixedWidth(185)
        self.detail_fav_btn.clicked.connect(self._toggle_current_favorite)
        self._sync_detail_fav_btn(False)

        play_fav_row = QHBoxLayout()
        play_fav_row.setContentsMargins(0, 4 if is_hero_like else 0, 0, 0)
        play_fav_row.setSpacing(12)
        play_fav_row.addWidget(self.detail_play_btn, 0 if is_hero_like else 1)
        play_fav_row.addWidget(self.detail_fav_btn, 0)
        if is_hero_like:
            play_fav_row.addStretch(1)

        self.detail_cover_lbl = QLabel()
        self.detail_cover_lbl.setFixedSize(*(185, 230) if is_hero_like else (270, 315))
        self.detail_cover_lbl.setAlignment(Qt.AlignCenter)
        self.detail_cover_lbl.setStyleSheet("background: transparent; border: none; padding: 0px;")
        self._detail_cover_pm: Optional[QPixmap] = None

        # Scheda metadati testuali completi + stato + statistiche + RetroAchievements
        meta_card = QFrame()
        if is_showcase:
            meta_card.setStyleSheet("QFrame { background: transparent; border: none; }")
        else:
            meta_card.setStyleSheet(
                f"QFrame {{ background-color: rgba(255, 255, 255, {8 if is_hero else 10}); "
                f"border: 1px solid rgba(255, 255, 255, {20 if is_hero else 22}); border-radius: 10px; }}"
            )
        mc_lay = QVBoxLayout(meta_card)
        if is_showcase:
            mc_lay.setContentsMargins(0, 4, 4, 4)
        else:
            mc_lay.setContentsMargins(16 if is_hero else 14, 12 if is_hero else 10, 16 if is_hero else 14, 12 if is_hero else 10)
        mc_lay.setSpacing(8)

        meta_grid = QGridLayout()
        meta_grid.setContentsMargins(0, 0, 0, 0)
        meta_grid.setHorizontalSpacing(18)
        meta_grid.setVerticalSpacing(3 if is_showcase else 5)
        meta_grid.setColumnStretch(0, 1)
        if not is_showcase:
            meta_grid.setColumnStretch(1, 1)

        self._detail_meta_vals: dict[str, QLabel] = {}
        if is_showcase:
            meta_items = (
                ("platform", t("lbl_platform"), 0, 0),
                ("genre", t("lbl_genre"), 1, 0),
                ("year", t("lbl_year"), 2, 0),
                ("players", t("lbl_players"), 3, 0),
                ("developer", t("lbl_developer"), 4, 0),
                ("publisher", t("lbl_publisher"), 5, 0),
                ("rating", t("lbl_rating"), 6, 0),
                ("status", t("lbl_status"), 7, 0),
            )
        else:
            meta_items = (
                ("platform", t("lbl_platform"), 0, 0),
                ("genre", t("lbl_genre"), 1, 0),
                ("year", t("lbl_year"), 2, 0),
                ("players", t("lbl_players"), 3, 0),
                ("developer", t("lbl_developer"), 0, 1),
                ("publisher", t("lbl_publisher"), 1, 1),
                ("rating", t("lbl_rating"), 2, 1),
                ("status", t("lbl_status"), 3, 1),
            )
        for key, cap, r, c in meta_items:
            cell = QWidget()
            cell.setStyleSheet("background: transparent; border: none;")
            cl = QHBoxLayout(cell)
            cl.setContentsMargins(0, 1, 0, 1)
            cl.setSpacing(10 if is_showcase else 8)
            k_lbl = QLabel(cap.rstrip(":："))
            if is_showcase:
                k_lbl.setMinimumWidth(115)
            k_lbl.setStyleSheet(
                f"font-size: {15.5 if is_showcase else (16 if is_hero else 14.5)}px; font-weight: 600; color: #9aa4b8; border: none; background: transparent;"
            )
            v_lbl = QLabel("—")
            if key == "rating":
                v_lbl.setTextFormat(Qt.RichText)
            v_lbl.setAlignment((Qt.AlignLeft if is_showcase else Qt.AlignRight) | Qt.AlignVCenter)
            v_lbl.setWordWrap(True)
            v_lbl.setStyleSheet(
                f"font-size: {15.5 if is_showcase else (16.5 if is_hero else 15)}px; font-weight: bold; color: #eef1f7; border: none; background: transparent;"
            )
            cl.addWidget(k_lbl, 0, Qt.AlignTop)
            cl.addWidget(v_lbl, 1, Qt.AlignTop)
            meta_grid.addWidget(cell, r, c)
            self._detail_meta_vals[key] = v_lbl
        mc_lay.addLayout(meta_grid)

        stats_row = QHBoxLayout()
        stats_row.setContentsMargins(0, 2, 0, 0)
        stats_row.setSpacing(8)
        for s_key, s_cap in (
            ("plays", t("lbl_plays")),
            ("play_time", t("lbl_playtime")),
        ):
            s_box = QFrame()
            if is_showcase:
                s_box.setStyleSheet("QFrame { background: transparent; border: none; }")
            else:
                s_box.setStyleSheet(
                    "QFrame { background-color: rgba(16, 20, 30, 160); "
                    "border: 1px solid rgba(255, 255, 255, 18); border-radius: 8px; }"
                )
            sl = QHBoxLayout(s_box)
            sl.setContentsMargins(0 if is_showcase else 10, 4 if is_showcase else 5, 4 if is_showcase else 10, 4 if is_showcase else 5)
            sl.setSpacing(6)
            sk = QLabel(s_cap.rstrip(":："))
            sk.setStyleSheet(
                f"font-size: {15 if is_hero_like else 14}px; font-weight: 600; color: #9aa4b8; border: none; background: transparent;"
            )
            sv = QLabel("—")
            sv.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            sv.setStyleSheet(
                f"font-size: {16 if is_hero_like else 15}px; font-weight: bold; color: {self._accent}; border: none; background: transparent;"
            )
            sl.addWidget(sk)
            sl.addStretch(1)
            sl.addWidget(sv)
            stats_row.addWidget(s_box, 1)
            self._detail_meta_vals[s_key] = sv
        pill_btn_ss = (
            "QPushButton { background-color: #181d2a; color: #eef1f7; "
            "border: 2px solid #475569; border-radius: 8px; "
            "padding: 3px 13px; font-size: 14px; font-weight: bold; outline: none; } "
            f"QPushButton:hover:enabled {{ border: 2px solid {self._accent}; color: #ffffff; }} "
            'QPushButton[navActive="true"]:enabled { border: 2px solid #ffffff; } '
            "QPushButton:disabled { background-color: #131722; color: #566074; "
            "border: 2px solid #2b3344; }"
        )
        self.detail_reset_stats_btn = QPushButton(t("btn_reset"))
        self.detail_reset_stats_btn.setFocusPolicy(Qt.NoFocus)
        self.detail_reset_stats_btn.setFixedHeight(34)
        self.detail_reset_stats_btn.setStyleSheet(pill_btn_ss)
        self.detail_reset_stats_btn.setEnabled(False)
        self.detail_reset_stats_btn.clicked.connect(self._reset_detail_play_stats)
        stats_row.addWidget(self.detail_reset_stats_btn, 0, Qt.AlignVCenter)
        mc_lay.addLayout(stats_row)

        ra_box = QFrame()
        if is_showcase:
            ra_box.setStyleSheet("QFrame { background: transparent; border: none; }")
        else:
            ra_box.setStyleSheet(
                "QFrame { background-color: rgba(16, 20, 30, 160); "
                "border: 1px solid rgba(255, 255, 255, 18); border-radius: 8px; }"
            )
        ra_lay = QHBoxLayout(ra_box)
        ra_lay.setContentsMargins(0 if is_showcase else 10, 4 if is_showcase else 5, 0 if is_showcase else 10, 4 if is_showcase else 5)
        ra_lay.setSpacing(8)
        ra_sk = QLabel(t("ra_title"))
        ra_sk.setStyleSheet(
            f"font-size: {15 if is_hero_like else 14}px; font-weight: 600; color: #9aa4b8; border: none; background: transparent;"
        )
        ra_sv = QLabel("—")
        ra_sv.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        ra_sv.setStyleSheet(
            f"font-size: {16 if is_hero_like else 15}px; font-weight: bold; color: {self._accent}; border: none; background: transparent;"
        )
        self._detail_meta_vals["ra"] = ra_sv

        self.detail_ra_sync_btn = QPushButton(t("ra_sync"))
        self.detail_ra_sync_btn.setFocusPolicy(Qt.NoFocus)
        self.detail_ra_sync_btn.setCursor(Qt.PointingHandCursor)
        self.detail_ra_sync_btn.setFixedHeight(34)
        self.detail_ra_sync_btn.setStyleSheet(pill_btn_ss)
        self.detail_ra_sync_btn.clicked.connect(self._sync_detail_ra)

        self.detail_ra_view_btn = QPushButton(t("ra_view"))
        self.detail_ra_view_btn.setFocusPolicy(Qt.NoFocus)
        self.detail_ra_view_btn.setFixedHeight(34)
        self.detail_ra_view_btn.setStyleSheet(pill_btn_ss)
        self.detail_ra_view_btn.setEnabled(False)
        self.detail_ra_view_btn.clicked.connect(self._view_detail_ra)

        ra_lay.addWidget(ra_sk)
        ra_lay.addStretch(1)
        ra_lay.addWidget(ra_sv)
        ra_lay.addWidget(self.detail_ra_sync_btn)
        ra_lay.addWidget(self.detail_ra_view_btn)
        self.detail_ra_box = ra_box
        mc_lay.addWidget(ra_box)
        desc_hdr_row = QHBoxLayout()
        desc_hdr_row.setContentsMargins(0, 0, 0, 0)
        desc_hdr_row.setSpacing(8)
        desc_hdr = QLabel(t("bs_desc_hdr"))
        desc_hdr.setStyleSheet("font-size: 14px; font-weight: bold; letter-spacing: 1px; color: #9aa4b8; border: none; background: transparent;")
        self.detail_translate_btn = QPushButton(t("btn_translate"))
        self.detail_translate_btn.setFocusPolicy(Qt.NoFocus)
        self.detail_translate_btn.setFixedHeight(34)
        self.detail_translate_btn.setStyleSheet(pill_btn_ss)
        self.detail_translate_btn.setEnabled(False)
        self.detail_translate_btn.clicked.connect(self._toggle_or_translate_desc)
        desc_hdr_row.addWidget(desc_hdr)
        desc_hdr_row.addStretch(1)
        desc_hdr_row.addWidget(self.detail_translate_btn)

        self.detail_desc_scroll = QScrollArea()
        self.detail_desc_scroll.setWidgetResizable(True)
        self.detail_desc_scroll.setFocusPolicy(Qt.NoFocus)
        self.detail_desc_scroll.setFrameShape(QFrame.NoFrame)
        self.detail_desc_scroll.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; border: none; }")
        self.detail_desc_lbl = QLabel("")
        self.detail_desc_lbl.setWordWrap(True)
        self.detail_desc_lbl.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.detail_desc_lbl.setStyleSheet(
            "font-size: 19px; line-height: 1.5; color: #e2e8f0; border: none; background: transparent;"
        )
        self.detail_desc_scroll.setWidget(self.detail_desc_lbl)

        self.detail_photo_frame = QFrame()
        if is_showcase:
            self.detail_photo_frame.setStyleSheet(
                "QFrame { background-color: rgba(12, 16, 24, 120); "
                "border: 1px solid rgba(255, 255, 255, 24); border-radius: 10px; }"
            )
        elif is_hero:
            self.detail_photo_frame.setStyleSheet(
                "QFrame { background-color: rgba(255, 255, 255, 6); "
                "border: 1px solid rgba(255, 255, 255, 20); border-radius: 10px; }"
            )
        else:
            self.detail_photo_frame.setStyleSheet(
                "QFrame { background-color: rgba(14, 18, 28, 195); "
                "border: 1px solid rgba(255, 255, 255, 30); border-radius: 14px; }"
            )
        dpf_lay = QVBoxLayout(self.detail_photo_frame)
        dpf_lay.setContentsMargins(6 if is_hero_like else 28, 6 if is_hero_like else 22, 6 if is_hero_like else 28, 6 if is_hero_like else 16)
        self.detail_photo_lbl = QLabel(t("bs_no_gameplay"))
        self.detail_photo_lbl.setAlignment(Qt.AlignCenter)
        self.detail_photo_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.detail_photo_lbl.setMinimumHeight(210 if is_hero_like else 180)
        self.detail_photo_lbl.setStyleSheet("background: transparent; border: none; color: #8f99ad; font-size: 14px;")
        self.detail_photo_lbl.installEventFilter(self)
        self.detail_video = VideoPreviewWidget(self.detail_photo_lbl, debounce_ms=3000, show_overlay_mute=False)
        self.detail_video.playing_changed.connect(self._on_detail_video_playing_changed)
        self.detail_video.failed.connect(self._on_detail_video_failed)
        self._detail_showing_video = False
        dpf_lay.addWidget(self.detail_photo_lbl, 1)

        nav_wrap = QWidget()
        nav_wrap.setFixedHeight(60)
        nav_wrap.setStyleSheet("background: transparent; border: none;")
        nav_row = QHBoxLayout(nav_wrap)
        nav_row.setContentsMargins(4, 2, 4, 2)
        nav_row.setSpacing(20)
        _media_tab_css = (
            "QPushButton { background-color: #181b23; color: #eef1f7; "
            "border: 1.5px solid #3c4354; border-radius: 9px; font-size: 12px; font-weight: 600; padding: 0px 12px; } "
            f"QPushButton:hover {{ border: 1.5px solid {self._accent}; }} "
            f"QPushButton:checked {{ background-color: rgba(245, 138, 31, 0.22); color: {self._accent}; border: 1.5px solid {self._accent}; }} "
            f'QPushButton[navActive="true"] {{ background-color: {self._accent}; color: #111318; border: 2px solid #ffffff; }}'
        )

        def _make_detail_play_icon(color_hex: str) -> QIcon:
            pm = QPixmap(14, 14)
            pm.fill(Qt.transparent)
            p = QPainter(pm)
            p.setRenderHint(QPainter.Antialiasing, True)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(color_hex))
            p.drawPolygon([QPointF(3.0, 1.8), QPointF(12.2, 7.0), QPointF(3.0, 12.2)])
            p.end()
            return QIcon(pm)

        self._detail_play_icon_idle = _make_detail_play_icon("#eef1f7")
        self._detail_play_icon_active = _make_detail_play_icon(self._accent)
        self._detail_play_icon_dark = _make_detail_play_icon("#111318")

        self._detail_img_col_w = QWidget()
        self._detail_img_col_w.setStyleSheet("background: transparent; border: none;")
        img_col_lay = QVBoxLayout(self._detail_img_col_w)
        img_col_lay.setContentsMargins(0, 0, 0, 0)
        img_col_lay.setSpacing(4)

        self.detail_images_btn = QPushButton(t("media_images_btn"))
        self.detail_images_btn.setFixedHeight(24)
        self.detail_images_btn.setCheckable(True)
        self.detail_images_btn.setFocusPolicy(Qt.NoFocus)
        self.detail_images_btn.setCursor(Qt.PointingHandCursor)
        self.detail_images_btn.setStyleSheet(_media_tab_css)
        self.detail_images_btn.clicked.connect(lambda: self._select_detail_media_tab(video=False))
        self.detail_images_btn.setVisible(False)
        img_col_lay.addWidget(self.detail_images_btn, 0, Qt.AlignHCenter)

        self._detail_img_dots_w = QWidget()
        self._detail_img_dots_w.setStyleSheet("background: transparent; border: none;")
        self._detail_img_dots_lay = QHBoxLayout(self._detail_img_dots_w)
        self._detail_img_dots_lay.setContentsMargins(0, 0, 0, 0)
        self._detail_img_dots_lay.setSpacing(4)
        self._detail_img_dot_btns: list[_MediaDotButton] = []
        img_col_lay.addWidget(self._detail_img_dots_w, 0, Qt.AlignHCenter)
        self._detail_img_col_w.setVisible(False)

        self._detail_vid_col_w = QWidget()
        self._detail_vid_col_w.setStyleSheet("background: transparent; border: none;")
        vid_col_lay = QVBoxLayout(self._detail_vid_col_w)
        vid_col_lay.setContentsMargins(0, 0, 0, 0)
        vid_col_lay.setSpacing(4)

        self.detail_video_btn = QPushButton(t("mf_video"))
        self.detail_video_btn.setFixedHeight(24)
        self.detail_video_btn.setIcon(self._detail_play_icon_idle)
        self.detail_video_btn.setIconSize(QSize(12, 12))
        self.detail_video_btn.setCheckable(True)
        self.detail_video_btn.setFocusPolicy(Qt.NoFocus)
        self.detail_video_btn.setCursor(Qt.PointingHandCursor)
        self.detail_video_btn.setStyleSheet(_media_tab_css)
        self.detail_video_btn.clicked.connect(lambda: self._select_detail_media_tab(video=True))
        self.detail_video_btn.setVisible(False)
        vid_col_lay.addWidget(self.detail_video_btn, 0, Qt.AlignHCenter)

        self.detail_video_dot_btn = _MediaDotButton(self._accent, self._detail_vid_col_w)
        self.detail_video_dot_btn.clicked.connect(lambda: self._select_detail_media_tab(video=True))
        self.detail_video_dot_btn.setVisible(False)
        vid_col_lay.addWidget(self.detail_video_dot_btn, 0, Qt.AlignHCenter)
        self._detail_vid_col_w.setVisible(False)

        self._detail_mute_col_w = QWidget()
        self._detail_mute_col_w.setStyleSheet("background: transparent; border: none;")
        mute_col_lay = QVBoxLayout(self._detail_mute_col_w)
        mute_col_lay.setContentsMargins(6, 0, 0, 0)
        mute_col_lay.setSpacing(4)
        mute_spacer = QWidget()
        mute_spacer.setFixedHeight(24)
        mute_spacer.setStyleSheet("background: transparent; border: none;")
        mute_col_lay.addWidget(mute_spacer)
        self.detail_mute_btn = _CirclePlusButton(self.detail_photo_frame, symbol="mute", size=26)
        self.detail_mute_btn.accent_color = self._accent
        self.detail_mute_btn.setToolTip(t("video_unmute_tip"))
        self.detail_mute_btn.clicked.connect(self._toggle_detail_mute)
        self.detail_mute_btn.setVisible(False)
        mute_col_lay.addWidget(self.detail_mute_btn, 0, Qt.AlignHCenter)
        self._detail_mute_col_w.setVisible(False)

        nav_row.addStretch(1)
        nav_row.addWidget(self._detail_img_col_w, 0, Qt.AlignTop)
        nav_row.addWidget(self._detail_vid_col_w, 0, Qt.AlignTop)
        nav_row.addWidget(self._detail_mute_col_w, 0, Qt.AlignTop)
        nav_row.addStretch(1)
        dpf_lay.addWidget(nav_wrap)

        if is_showcase:
            self.detail_logo_frame = None
            det_outer = QVBoxLayout(detail_page)
            det_outer.setContentsMargins(8, 8, 8, 8)
            det_outer.setSpacing(0)

            self.detail_hero_box = _HeroBannerFrame(full_bleed=True)
            sc_lay = QVBoxLayout(self.detail_hero_box)
            sc_lay.setContentsMargins(30, 20, 30, 22)
            sc_lay.setSpacing(14)

            top_sc = QHBoxLayout()
            top_sc.setContentsMargins(0, 0, 0, 0)
            top_sc.setSpacing(20)
            hero_left = QVBoxLayout()
            hero_left.setContentsMargins(0, 0, 0, 0)
            hero_left.setSpacing(10)
            hero_left.addWidget(self.detail_logo_lbl, 0, Qt.AlignLeft | Qt.AlignTop)
            hero_left.addStretch(1)
            hero_left.addWidget(self.detail_title_lbl)
            hero_left.addWidget(self.detail_meta_lbl)
            hero_left.addLayout(play_fav_row)
            top_sc.addLayout(hero_left, 0)
            top_sc.addStretch(1)
            top_sc.addWidget(self.detail_cover_lbl, 0, Qt.AlignRight | Qt.AlignBottom)
            sc_lay.addLayout(top_sc, 44)

            bot_sc = QHBoxLayout()
            bot_sc.setContentsMargins(0, 0, 0, 0)
            bot_sc.setSpacing(24)

            meta_card.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
            sc_left = QVBoxLayout()
            sc_left.setContentsMargins(0, 0, 0, 0)
            sc_left.setSpacing(6)
            sc_left.addWidget(meta_card, 0, Qt.AlignTop)
            sc_left.addStretch(1)
            bot_sc.addLayout(sc_left, 26)

            sc_mid = QVBoxLayout()
            sc_mid.setContentsMargins(0, 0, 0, 0)
            sc_mid.setSpacing(8)
            sc_mid.addLayout(desc_hdr_row)
            sc_mid.addWidget(self.detail_desc_scroll, 1)
            bot_sc.addLayout(sc_mid, 32)

            bot_sc.addWidget(self.detail_photo_frame, 42)

            sc_lay.addLayout(bot_sc, 56)
            det_outer.addWidget(self.detail_hero_box, 1)
        elif is_hero:
            self.detail_logo_frame = None
            det_outer = QVBoxLayout(detail_page)
            det_outer.setContentsMargins(8, 8, 8, 8)
            det_outer.setSpacing(0)

            detail_card = QFrame()
            detail_card.setStyleSheet(
                "QFrame { background-color: rgba(14, 18, 28, 165); "
                "border: 1px solid rgba(255, 255, 255, 28); border-radius: 14px; }"
            )
            det_vlay = QVBoxLayout(detail_card)
            det_vlay.setContentsMargins(0, 0, 0, 0)
            det_vlay.setSpacing(0)

            self.detail_hero_box = _HeroBannerFrame()
            self.detail_hero_box.setMinimumHeight(255)
            self.detail_hero_box.setMaximumHeight(300)
            hero_lay = QHBoxLayout(self.detail_hero_box)
            hero_lay.setContentsMargins(30, 16, 30, 16)
            hero_lay.setSpacing(20)

            hero_left = QVBoxLayout()
            hero_left.setContentsMargins(0, 0, 0, 0)
            hero_left.setSpacing(10)
            hero_left.addStretch(1)
            hero_left.addWidget(self.detail_logo_lbl)
            hero_left.addWidget(self.detail_title_lbl)
            hero_left.addWidget(self.detail_meta_lbl)
            hero_left.addLayout(play_fav_row)
            hero_lay.addLayout(hero_left, 0)
            hero_lay.addStretch(1)
            hero_lay.addWidget(self.detail_cover_lbl, 0, Qt.AlignRight | Qt.AlignBottom)
            det_vlay.addWidget(self.detail_hero_box)

            det_bottom = QWidget()
            det_bottom.setStyleSheet("background: transparent; border: none;")
            det_lay = QHBoxLayout(det_bottom)
            det_lay.setContentsMargins(28, 12, 22, 18)
            det_lay.setSpacing(22)

            meta_card.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
            det_left_col = QVBoxLayout()
            det_left_col.setContentsMargins(0, 0, 0, 0)
            det_left_col.setSpacing(10)
            det_left_col.addWidget(meta_card, 0, Qt.AlignTop)
            det_left_col.addLayout(desc_hdr_row)
            det_left_col.addWidget(self.detail_desc_scroll, 1)
            det_lay.addLayout(det_left_col, 47)

            det_lay.addWidget(self.detail_photo_frame, 53)

            det_vlay.addWidget(det_bottom, 1)
            det_outer.addWidget(detail_card, 1)
        else:
            self.detail_hero_box = None
            det_lay = QHBoxLayout(detail_page)
            det_lay.setContentsMargins(8, 8, 8, 8)
            det_lay.setSpacing(26)

            det_left = QFrame()
            det_left.setStyleSheet(
                "QFrame { background-color: rgba(16, 20, 30, 195); "
                "border: 1px solid rgba(255, 255, 255, 28); border-radius: 14px; }"
            )
            dl_lay = QVBoxLayout(det_left)
            dl_lay.setContentsMargins(26, 22, 26, 22)
            dl_lay.setSpacing(14)

            top_row = QHBoxLayout()
            top_row.setContentsMargins(0, 0, 0, 0)
            top_row.setSpacing(20)
            top_row.addWidget(self.detail_cover_lbl, 0, Qt.AlignTop)

            top_info_col = QVBoxLayout()
            top_info_col.setContentsMargins(0, 0, 0, 0)
            top_info_col.setSpacing(10)
            top_info_col.addWidget(self.detail_title_lbl)
            top_info_col.addWidget(self.detail_meta_lbl)
            top_info_col.addWidget(meta_card)
            top_row.addLayout(top_info_col, 1)
            dl_lay.addLayout(top_row)

            desc_div = QFrame()
            desc_div.setFixedHeight(1)
            desc_div.setStyleSheet(
                "background: qlineargradient(x1:0, y1:0, x2:1, y2:0, "
                "stop:0 rgba(255,255,255,0), stop:0.15 rgba(255,255,255,35), "
                "stop:0.85 rgba(255,255,255,35), stop:1 rgba(255,255,255,0)); border: none;"
            )
            dl_lay.addWidget(desc_div)
            dl_lay.addLayout(desc_hdr_row)
            dl_lay.addWidget(self.detail_desc_scroll, 1)
            dl_lay.addLayout(play_fav_row)
            det_lay.addWidget(det_left, 58)

            det_right = QWidget()
            det_right.setStyleSheet("background: transparent;")
            dr_lay = QVBoxLayout(det_right)
            dr_lay.setContentsMargins(0, 0, 0, 0)
            dr_lay.setSpacing(16)

            self.detail_logo_frame = QFrame()
            self.detail_logo_frame.setStyleSheet(
                "QFrame { background-color: rgba(14, 18, 28, 185); "
                "border: 1px solid rgba(255, 255, 255, 28); border-radius: 14px; }"
            )
            dlf_lay = QVBoxLayout(self.detail_logo_frame)
            dlf_lay.setContentsMargins(28, 22, 28, 22)
            dlf_lay.addWidget(self.detail_logo_lbl, 1)
            dr_lay.addWidget(self.detail_logo_frame, 36)
            dr_lay.addWidget(self.detail_photo_frame, 62)
            det_lay.addWidget(det_right, 46)

        self.stack.addWidget(detail_page)

        root.addWidget(self.stack, 1)

        # Barra legende comandi Pad / Tastiera / Mouse in basso (distinta tra schermata principale e sezioni)
        self.hints_main_lbl = _build_hints_bar(
            [
                (None, t("bs_hint_move"), None),
                ("a", t("bs_hint_select_play"), lambda: self._on_pad_action("a")),
                ("b", t("bs_hint_hold_exit"), self.close),
                ("y", t("bs_hint_search"), lambda: self._on_pad_action("y")),
                (None, t("bs_settings_tip"), self._open_console_settings_menu),
            ],
            framed=True,
            font_size=15,
            icon_size=28,
            bar_color=self._bs_bar_color,
        )
        self.hints_lbl = _build_hints_bar(
            [
                (None, t("bs_hint_move"), None),
                ("a", t("bs_hint_select_play"), lambda: self._on_pad_action("a")),
                ("b", t("bs_hint_back_exit"), lambda: self._on_pad_action("b")),
                ("y", t("bs_hint_search"), lambda: self._on_pad_action("y")),
                ("x", t("bs_hint_fav"), lambda: self._on_pad_action("x")),
                (None, "L1/R1 Zoom", None),
                (None, t("bs_settings_tip"), self._open_console_settings_menu),
            ],
            framed=True,
            font_size=15,
            icon_size=28,
            bar_color=self._bs_bar_color,
        )
        self.hints_lbl.setVisible(False)
        self.hints_detail_lbl = _build_hints_bar(
            [
                (None, t("bs_hint_move"), None),
                ("a", t("bs_hint_select_play"), lambda: self._on_pad_action("a")),
                ("b", t("bs_hint_back_exit"), lambda: self._on_pad_action("b")),
                ("y", t("bs_hint_video_audio"), lambda: self._on_pad_action("y")),
                ("x", t("bs_hint_fav"), lambda: self._on_pad_action("x")),
                (None, t("bs_settings_tip"), self._open_console_settings_menu),
            ],
            framed=True,
            font_size=15,
            icon_size=28,
            bar_color=self._bs_bar_color,
        )
        self.hints_detail_lbl.setVisible(False)
        root.addWidget(self.hints_main_lbl)
        root.addWidget(self.hints_lbl)
        root.addWidget(self.hints_detail_lbl)

        def _on_stack_page_changed(idx: int) -> None:
            self.zoom_pill.setVisible(idx == 1)
            self.hints_main_lbl.setVisible(idx == 0)
            self.hints_lbl.setVisible(idx == 1)
            self.hints_detail_lbl.setVisible(idx == 2)

        self.stack.currentChanged.connect(_on_stack_page_changed)

    def _switch_stack_page(self, idx: int, direction: int = 1) -> None:
        if self.stack.currentIndex() == idx:
            return
        prev_ov = getattr(self, "_page_overlay", None)
        if prev_ov is not None:
            try:
                prev_ov.stop_now()
            except Exception:
                pass
            self._page_overlay = None

        old_w = self.stack.currentWidget()
        old_pm: Optional[QPixmap] = None
        if old_w is not None and self.stack.isVisible() and old_w.width() > 0 and old_w.height() > 0:
            old_pm = old_w.grab()

        self.stack.setCurrentIndex(idx)

        if old_pm is not None and not old_pm.isNull():
            ov = _PageTransitionOverlay(self.stack, old_pm, direction=direction)
            ov.setGeometry(self.stack.rect())
            ov.show()
            ov.raise_()
            self._page_overlay = ov
            QTimer.singleShot(0, ov.start)

    def _load_platforms(self) -> None:
        self._platforms.clear()
        self._plat_bg_cache.clear()
        self.plat_list.clear()

        total_games = len(self.db.list_games(None, include_subplatforms=True))
        fav_games = len(self.db.list_games(None, favorites_only=True))

        all_icon_path = os.path.join(self.db.root, "icons", "all_platforms.png")
        if not os.path.isfile(all_icon_path):
            all_icon_path = os.path.join(self.db.root, "icons", "app_icon.png")
        all_icon = QIcon(all_icon_path) if os.path.isfile(all_icon_path) else self.style().standardIcon(QStyle.SP_ComputerIcon)

        from ui_main import make_star_icon

        fav_icon = make_star_icon(self._accent)

        entries = [
            {"id": None, "fav": False, "name": t("all_platforms"), "count": total_games, "icon": all_icon},
            {"id": None, "fav": True, "name": t("tab_favorites"), "count": fav_games, "icon": fav_icon},
        ]
        for p in self.db.list_platforms(root_only=True):
            ic_path = self.db.resolve(p["icon_path"])
            ic = QIcon(ic_path) if ic_path else self.style().standardIcon(QStyle.SP_DirIcon)
            cnt = len(self.db.list_games(p["id"], include_subplatforms=True))
            entries.append({"id": p["id"], "fav": False, "name": p["name"], "count": cnt, "icon": ic})

        self._platforms = entries
        for ent in entries:
            it = QListWidgetItem(ent["icon"], ent["name"])
            it.setData(Qt.UserRole + 2, t("bs_games_count", n=ent["count"]))
            self.plat_list.addItem(it)

        if self._platforms:
            self.plat_list.setCurrentRow(0)
        self.left_title_lbl.setText(t("bs_platforms_hdr"))
        self.left_sub_lbl.setText(f"({t('bs_sections_count', n=len(self._platforms))})")
        self.left_title_lbl.setVisible(True)
        self.left_sub_lbl.setVisible(True)
        self.plat_logo_lbl.clear()
        self.plat_logo_lbl.setVisible(False)
        self.header_lbl.setVisible(False)
        self.sub_lbl.setVisible(False)
        self._switch_stack_page(0, direction=-1)
        self.plat_list.setFocus()
        self._on_platform_row_changed(self.plat_list.currentRow())

    def _pick_bg_for_platform(self, platform_id: Optional[int], fav: bool = False) -> str:
        key = (platform_id, bool(fav))
        if key in self._plat_bg_cache:
            return self._plat_bg_cache[key]
        rows = self.db.list_games(platform_id, favorites_only=fav, include_subplatforms=True)
        shots: list[str] = []
        boxes: list[str] = []
        sample_pool = rows if len(rows) <= 120 else random.sample(rows, 120)
        for g in sample_pool:
            s_rel = g["screenshot_path"]
            if s_rel:
                cand = self.db.resolve(s_rel)
                if cand and os.path.isfile(cand):
                    shots.append(cand)
                    continue
            b_rel = g["boxart_path"]
            if b_rel:
                cand = self.db.resolve(b_rel)
                if cand and os.path.isfile(cand):
                    boxes.append(cand)
        chosen = random.choice(shots) if shots else (random.choice(boxes) if boxes else "")
        self._plat_bg_cache[key] = chosen
        return chosen

    def _on_platform_row_changed(self, row: int) -> None:
        if self.stack.currentIndex() != 0:
            return
        if not (0 <= row < len(self._platforms)):
            self._set_dynamic_bg("")
            return
        ent = self._platforms[row]
        self._set_dynamic_bg(self._pick_bg_for_platform(ent["id"], fav=bool(ent.get("fav"))))

    def _load_platform_logo(self, platform_id: Optional[int]) -> Optional[QPixmap]:
        if platform_id is None:
            return None
        raw_logo = ""
        cur_p = self.db.get_platform(platform_id)
        seen_pids: set[int] = set()
        while cur_p is not None and cur_p["id"] not in seen_pids:
            seen_pids.add(cur_p["id"])
            if "logo_path" in cur_p.keys() and cur_p["logo_path"]:
                raw_logo = cur_p["logo_path"]
                break
            pid_up = cur_p["parent_id"] if "parent_id" in cur_p.keys() else None
            cur_p = self.db.get_platform(pid_up) if pid_up else None
        if not raw_logo:
            return None
        lp = self.db.resolve(raw_logo)
        if not lp or not os.path.isfile(lp):
            return None
        im = QImage(lp)
        if im.isNull():
            return None
        if max(im.width(), im.height()) > 600:
            im = im.scaled(600, 600, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        im = im.convertToFormat(QImage.Format_ARGB32)
        w, h = im.width(), im.height()
        buf = memoryview(im.bits())
        min_x, min_y, max_x, max_y = w, h, -1, -1
        try:
            for y in range(h):
                row_off = y * w * 4
                for x in range(w):
                    if buf[row_off + x * 4 + 3] > 8:
                        if x < min_x:
                            min_x = x
                        if x > max_x:
                            max_x = x
                        if y < min_y:
                            min_y = y
                        if y > max_y:
                            max_y = y
        finally:
            buf.release()
        if max_x >= min_x and max_y >= min_y:
            im = im.copy(min_x, min_y, max_x - min_x + 1, max_y - min_y + 1)
        return QPixmap.fromImage(im).scaled(260, 42, Qt.KeepAspectRatio, Qt.SmoothTransformation)

    def _enter_selected_platform(self) -> None:
        row = self.plat_list.currentRow()
        if row < 0 or row >= len(self._platforms):
            return
        self._open_platform_index(row)

    def _open_platform_index(self, idx: int) -> None:
        if not self._platforms:
            return
        idx = idx % len(self._platforms)
        self._cur_plat_idx = idx
        self._search_query = ""
        self._folder_history.clear()
        ent = self._platforms[idx]
        self.plat_list.setCurrentRow(idx)
        self._load_section(ent["id"], ent["name"], fav=bool(ent["fav"]))

    def _load_section(self, platform_id: Optional[int], title: str, fav: bool = False) -> None:
        self._cur_section_id = platform_id
        self._cur_section_title = title
        self._cur_section_fav = fav
        q = self._search_query.strip()

        entries: list[dict] = []
        if fav:
            if platform_id is not None:
                games = self.db.list_games(None, search=q, favorite_folder_id=platform_id, order="title")
                for g in games:
                    entries.append({"kind": "game", "game": g})
            elif not q:
                fav_folders = self.db.list_favorite_folders()
                if fav_folders:
                    for ff in fav_folders:
                        raw_ic = ff["icon_path"] if "icon_path" in ff.keys() else ""
                        ic_abs = self.db.resolve(raw_ic) if raw_ic else ""
                        if ic_abs and os.path.isfile(ic_abs):
                            ff_ic = QIcon(ic_abs)
                        else:
                            ff_ic = self.style().standardIcon(QStyle.SP_DirIcon)
                        entries.append({
                            "kind": "folder",
                            "platform": {"id": ff["id"], "name": ff["name"]},
                            "fav_folder": True,
                            "icon": ff_ic,
                            "count": ff["game_count"],
                        })
                else:
                    games = self.db.list_games(None, favorites_only=True, order="title")
                    for g in games:
                        entries.append({"kind": "game", "game": g})
            else:
                games = self.db.list_games(None, search=q, favorites_only=True, order="title")
                for g in games:
                    entries.append({"kind": "game", "game": g})
        elif platform_id is None:
            games = self.db.list_games(None, search=q, order="title", include_subplatforms=True)
            for g in games:
                entries.append({"kind": "game", "game": g})
        else:
            if not q:
                all_plats = self.db.list_platforms()
                sub_plats = [p for p in all_plats if p["parent_id"] == platform_id]
                for sp in sub_plats:
                    ic_path = self.db.resolve(sp["icon_path"])
                    ic = QIcon(ic_path) if ic_path else self.style().standardIcon(QStyle.SP_DirIcon)
                    cnt = len(self.db.list_games(sp["id"], include_subplatforms=True))
                    entries.append({"kind": "folder", "platform": sp, "icon": ic, "count": cnt})
                direct_games = self.db.list_games(platform_id, order="title", include_subplatforms=False)
            else:
                inc_sub = self._search_include_subfolders
                direct_games = self.db.list_games(platform_id, search=q, order="title", include_subplatforms=inc_sub)
            for g in direct_games:
                entries.append({"kind": "game", "game": g})

        self.game_model.set_entries(entries)

        self.left_title_lbl.setVisible(False)
        self.left_sub_lbl.setVisible(False)
        if fav:
            from ui_main import make_star_icon

            logo_pm = make_star_icon(self._accent).pixmap(54, 54)
        elif platform_id is None:
            all_ic = os.path.join(self.db.root, "icons", "all_platforms.png")
            if not os.path.isfile(all_ic):
                all_ic = os.path.join(self.db.root, "icons", "app_icon.png")
            logo_pm = None
            if os.path.isfile(all_ic):
                pm = QPixmap(all_ic)
                if not pm.isNull():
                    logo_pm = pm.scaled(58, 58, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        else:
            logo_pm = self._load_platform_logo(platform_id)
        if logo_pm is not None:
            self.plat_logo_lbl.setPixmap(logo_pm)
            self.plat_logo_lbl.setVisible(True)
        else:
            self.plat_logo_lbl.clear()
            self.plat_logo_lbl.setVisible(False)

        self.header_lbl.setText(title.upper())
        self.header_lbl.setVisible(True)
        n_folders = sum(1 for e in entries if e["kind"] == "folder")
        n_games = len(entries) - n_folders
        q_note = t("bs_filter_note", q=q) if q else ""
        if n_folders:
            self.sub_lbl.setText(t("bs_folders_games_count", folders=n_folders, games=n_games, q_note=q_note))
        else:
            self.sub_lbl.setText(t("bs_games_only_count", games=n_games, q_note=q_note))
        self.sub_lbl.setVisible(True)
        self._switch_stack_page(1, direction=1)
        self._fit_grid_columns()
        QTimer.singleShot(0, self._fit_grid_columns)
        self.game_grid.setFocus()
        if entries:
            first = self.game_model.index(0, 0)
            self.game_grid.setCurrentIndex(first)
            self.game_grid.scrollTo(first)
            self._update_selected_game_ui(0)
        else:
            self.game_title_lbl.setText(t("bs_no_content"))
            self.game_meta_lbl.setText("")
            self._set_dynamic_bg("")

    def _back_to_platforms(self) -> None:
        self._search_query = ""
        self._folder_history.clear()
        self.left_title_lbl.setText(t("bs_platforms_hdr"))
        self.left_sub_lbl.setText(f"({t('bs_sections_count', n=len(self._platforms))})")
        self.left_title_lbl.setVisible(True)
        self.left_sub_lbl.setVisible(True)
        self.plat_logo_lbl.clear()
        self.plat_logo_lbl.setVisible(False)
        self.header_lbl.setVisible(False)
        self.sub_lbl.setVisible(False)
        self._switch_stack_page(0, direction=-1)
        self.plat_list.setFocus()
        self._on_platform_row_changed(self.plat_list.currentRow())

    def _on_game_changed(self, current: QModelIndex, _prev: QModelIndex) -> None:
        if current.isValid():
            self._update_selected_game_ui(current.row())

    def _update_selected_game_ui(self, row: int) -> None:
        ent = self.game_model.entry_at(row)
        if ent is None:
            return
        if ent["kind"] == "folder":
            sp = ent["platform"]
            cnt = ent.get("count", 0)
            self.game_title_lbl.setText(f"📁 {sp['name']}")
            kind_lbl = t("bs_fav_folder_kind") if ent.get("fav_folder") else t("bs_subfolder_kind")
            self.game_meta_lbl.setText(t("bs_folder_meta", kind=kind_lbl, cnt=cnt))
            self.launch_btn.setText(t("bs_open_folder"))
            self._set_dynamic_bg("")
            return

        g = ent["game"]
        self.launch_btn.setText(t("bs_btn_select_game"))
        fav_star = "★ " if g["favorite"] else ""
        self.game_title_lbl.setText(f"{fav_star}{g['title']}")
        plat = self.db.get_platform(g["platform_id"])
        parts = [p for p in (
            plat["name"] if plat else "",
            str(g["release_year"]) if g["release_year"] else "",
            g["genre"] or "",
        ) if p]
        self.game_meta_lbl.setText("  •  ".join(parts))

        bg_path = ""
        for rel in (g["screenshot_path"], g["boxart_path"]):
            if rel:
                cand = self.db.resolve(rel)
                if cand:
                    bg_path = cand
                    break
        self._set_dynamic_bg(bg_path)

    def _activate_current_grid_item(self) -> None:
        if time.monotonic() - self._last_folder_open_ts < 0.25:
            return
        idx = self.game_grid.currentIndex()
        if not idx.isValid():
            return
        ent = self.game_model.entry_at(idx.row())
        if ent is None:
            return
        if ent["kind"] == "folder":
            self._last_folder_open_ts = time.monotonic()
            sp = ent["platform"]
            self._folder_history.append((self._cur_section_id, self._cur_section_title, self._cur_section_fav))
            self._load_section(sp["id"], sp["name"], fav=bool(ent.get("fav_folder")))
        else:
            self._open_game_detail(ent["game"])

    def _fit_grid_columns(self) -> None:
        if not hasattr(self, "game_grid") or not hasattr(self, "game_delegate"):
            return
        vm = self.game_grid.viewportMargins()
        vw = self.game_grid.viewport().width() + vm.left() + vm.right() - 4
        if vw < 240:
            return
        spacing = 14
        min_cols = 3
        max_cols = min(10, max(min_cols, (vw + spacing) // (110 + spacing)))
        cols = max(min_cols, min(max_cols, self._grid_cols or 8))
        avail_per_col = (vw - spacing * (cols + 1)) // cols
        cell_w = max(95, avail_per_col - 8)
        rem = max(0, vw - (spacing * (cols + 1) + (cell_w + 8) * cols))
        pad_l = rem // 2
        self.game_grid.setViewportMargins(pad_l, 0, rem - pad_l, 0)
        if self.game_grid.spacing() != spacing:
            self.game_grid.setSpacing(spacing)
        if self.game_delegate.cell_width != cell_w:
            self.game_delegate.cell_width = cell_w
            self.game_grid.setUniformItemSizes(False)
            self.game_grid.doItemsLayout()
            self.game_grid.setUniformItemSizes(True)
            self.game_grid.viewport().update()
        if hasattr(self, "zoom_track"):
            self.zoom_track.setState(cols, min_cols, max_cols)
            l1_col = self._accent if cols < max_cols else "#6f7a90"
            r1_col = self._accent if cols > min_cols else "#6f7a90"
            for btn, col in ((self.zoom_l1_btn, l1_col), (self.zoom_r1_btn, r1_col)):
                btn.setStyleSheet(
                    f"QPushButton {{ background: transparent; border: none; border-radius: 14px; "
                    f"color: {col}; font-size: 12px; font-weight: 800; padding: 0px; }} "
                    f"QPushButton:hover {{ background-color: rgba(255, 255, 255, 0.08); }}"
                )

    def _set_grid_cols(self, target_cols: int) -> None:
        cur = self._grid_cols if self._grid_cols is not None else 8
        self._zoom_grid(target_cols - cur)

    def _zoom_grid(self, delta_cols: int) -> None:
        if not hasattr(self, "game_grid"):
            return
        vm = self.game_grid.viewportMargins()
        vw = self.game_grid.viewport().width() + vm.left() + vm.right() - 4
        if vw < 240:
            return
        spacing = 14
        min_cols = 3
        max_cols = min(10, max(min_cols, (vw + spacing) // (110 + spacing)))
        cur = self._grid_cols if self._grid_cols is not None else 8
        nxt = max(min_cols, min(max_cols, cur + delta_cols))
        if nxt != cur:
            self._grid_cols = nxt
            self.config.data["bigscreen_cols"] = nxt
            self.config.save()
            self._fit_grid_columns()
            idx = self.game_grid.currentIndex()
            if idx.isValid():
                self.game_grid.scrollTo(idx)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        QTimer.singleShot(0, self._fit_grid_columns)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit_grid_columns()
        if self.stack.currentIndex() == 2:
            self._update_detail_photo()

    @staticmethod
    def _round_pixmap(
        pm: QPixmap,
        radius: float = 8.0,
        border_color: Optional[QColor] = None,
    ) -> QPixmap:
        if pm.isNull():
            return pm
        out = QPixmap(pm.size())
        out.fill(Qt.transparent)
        p = QPainter(out)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        rect = QRectF(0.0, 0.0, float(pm.width()), float(pm.height()))
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)
        p.setClipPath(path)
        p.drawPixmap(0, 0, pm)
        if border_color is not None:
            p.setClipping(False)
            p.setPen(QPen(border_color, 1.2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(rect.adjusted(0.6, 0.6, -0.6, -0.6), radius, radius)
        p.end()
        return out

    def _sync_detail_fav_btn(self, is_fav: bool) -> None:
        if is_fav:
            self.detail_fav_btn.setText(f"★  {t('bs_hint_fav')}")
            self.detail_fav_btn.setStyleSheet(
                f"QPushButton {{ background-color: #2d2314; color: {self._accent}; "
                f"border: 2px solid {self._accent}; border-radius: 14px; font-size: 18px; font-weight: 800; outline: none; }} "
                "QPushButton:hover { background-color: #3d2f1a; } "
                'QPushButton[navActive="true"] { border: 3px solid #ffffff; } '
                "QPushButton:pressed { padding-top: 4px; }"
            )
        else:
            self.detail_fav_btn.setText(f"☆  {t('bs_hint_fav')}")
            self.detail_fav_btn.setStyleSheet(
                "QPushButton { background-color: #181d2a; color: #eef1f7; "
                "border: 1px solid #475569; border-radius: 14px; font-size: 18px; font-weight: 800; outline: none; } "
                f"QPushButton:hover {{ background-color: #222938; border: 1px solid {self._accent}; }} "
                'QPushButton[navActive="true"] { border: 3px solid #ffffff; } '
                "QPushButton:pressed { padding-top: 4px; }"
            )

    @staticmethod
    def _format_play_time(seconds: int) -> str:
        if seconds <= 0:
            return "—"
        if seconds < 60:
            return f"{seconds}s"
        if seconds < 3600:
            return f"{seconds // 60}m {seconds % 60:02d}s"
        return f"{seconds // 3600}h {(seconds % 3600) // 60:02d}m"

    def _open_game_detail(self, g) -> None:
        self._detail_game_id = int(g["id"])
        fresh = self.db.get_game(self._detail_game_id)
        if fresh is not None:
            g = fresh
        fav_star = "★ " if g["favorite"] else ""
        self.detail_title_lbl.setText(f"{fav_star}{g['title']}")
        self._sync_detail_fav_btn(bool(g["favorite"]))
        self.detail_meta_lbl.setText("")
        self.detail_meta_lbl.setVisible(False)
        plat = self.db.get_platform(g["platform_id"])

        rating_txt = "—"
        if g["rating"]:
            stars = int(round(float(g["rating"])))
            rating_txt = (
                f"<span style='color:#f5a623;'>{'★' * stars}</span>"
                f"<span style='color:#6b7489;'>{'☆' * (5 - stars)}</span>"
                f" ({g['rating']:.1f}/5)"
            )

        status_map = {
            "": t("status_none"),
            "backlog": t("status_backlog"),
            "playing": t("status_playing"),
            "completed": t("status_completed"),
            "dropped": t("status_dropped"),
        }
        st_code = (g["completion_status"] if "completion_status" in g.keys() else "") or ""
        st_txt = status_map.get(st_code, t("status_none"))

        pt_sec = int(g["play_time"]) if "play_time" in g.keys() and g["play_time"] else 0
        ra_id = int(g["ra_game_id"] or 0) if "ra_game_id" in g.keys() and g["ra_game_id"] is not None else 0
        ra_tot = int(g["ra_achievements_total"] or 0) if "ra_achievements_total" in g.keys() else 0
        ra_unl = int(g["ra_achievements_unlocked"] or 0) if "ra_achievements_unlocked" in g.keys() else 0
        ra_compatible = (ra_id > 0) or (ra_tot > 0)
        if ra_tot > 0:
            pct = int(round(100 * ra_unl / ra_tot))
            ra_txt = f"🏆 {t('ra_progress', unlocked=ra_unl, total=ra_tot, pct=pct)}"
        else:
            ra_txt = "—"

        self._detail_meta_vals["platform"].setText(plat["name"] if plat else "—")
        self._detail_meta_vals["genre"].setText(g["genre"] or "—")
        self._detail_meta_vals["year"].setText(str(g["release_year"]) if g["release_year"] else "—")
        self._detail_meta_vals["players"].setText(g["players"] or "—")
        self._detail_meta_vals["developer"].setText(g["developer"] or "—")
        self._detail_meta_vals["publisher"].setText(g["publisher"] or "—")
        self._detail_meta_vals["rating"].setText(rating_txt)
        self._detail_meta_vals["status"].setText(st_txt)
        plays_n = int(g["play_count"] or 0)
        self._detail_meta_vals["plays"].setText(str(plays_n))
        self._detail_meta_vals["play_time"].setText(self._format_play_time(pt_sec))
        has_stats = plays_n > 0 or pt_sec > 0
        self.detail_reset_stats_btn.setEnabled(has_stats)
        self.detail_reset_stats_btn.setCursor(Qt.PointingHandCursor if has_stats else Qt.ArrowCursor)
        self._detail_meta_vals["ra"].setText(ra_txt)
        desc = (g["description"] or "").strip()
        self._showing_translated = False
        self.detail_translate_btn.setText(t("btn_translate"))
        can_trans = bool(desc) and not _is_text_in_lang(desc, get_lang())
        self.detail_translate_btn.setEnabled(can_trans)
        self.detail_translate_btn.setCursor(Qt.PointingHandCursor if can_trans else Qt.ArrowCursor)
        self.detail_ra_box.setVisible(ra_compatible)
        self.detail_ra_sync_btn.setEnabled(ra_compatible)
        self.detail_ra_sync_btn.setCursor(Qt.PointingHandCursor if ra_compatible else Qt.ArrowCursor)
        self.detail_ra_view_btn.setEnabled(ra_compatible and ra_tot > 0)
        self.detail_ra_view_btn.setCursor(Qt.PointingHandCursor if (ra_compatible and ra_tot > 0) else Qt.ArrowCursor)
        self.detail_desc_lbl.setText(desc or t("no_desc"))
        self.detail_desc_scroll.verticalScrollBar().setValue(0)
        self._set_detail_nav_btn(self.detail_play_btn)

        # Copertina grande in alto a sinistra (boxart_path)
        self._detail_cover_pm = None
        if g["boxart_path"]:
            cp = self.db.resolve(g["boxart_path"])
            if cp and os.path.isfile(cp):
                cpm = QPixmap(cp)
                if not cpm.isNull():
                    self._detail_cover_pm = cpm
        self.detail_cover_lbl.setVisible(self._detail_cover_pm is not None)

        # Logo in alto a sinistra nell'Hero (solo logo_path)
        self._detail_logo_pm = None
        if g["logo_path"]:
            p = self.db.resolve(g["logo_path"])
            if p and os.path.isfile(p):
                pm = QPixmap(p)
                if not pm.isNull():
                    self._detail_logo_pm = pm
        if self.detail_logo_frame is not None:
            self.detail_logo_frame.setVisible(self._detail_logo_pm is not None)
        else:
            self.detail_logo_lbl.setVisible(self._detail_logo_pm is not None)

        # Foto/artwork promozionali scorribili (screenshot_path + extra_screenshots)
        photos: list[QPixmap] = []
        raw_extra = g["extra_screenshots"] if "extra_screenshots" in g.keys() else "[]"
        try:
            extra_list = json.loads(raw_extra or "[]")
        except ValueError:
            extra_list = []
        for rel in [g["screenshot_path"], *extra_list]:
            if rel:
                p = self.db.resolve(rel)
                if p and os.path.isfile(p):
                    pm = QPixmap(p)
                    if not pm.isNull():
                        photos.append(pm)
        if not photos and self._detail_logo_pm is not None:
            photos.append(self._detail_logo_pm)
        self._detail_photos = photos
        self._detail_photo_idx = 0
        self._rebuild_detail_media_dots(len(photos))
        if self.detail_hero_box is not None:
            self.detail_hero_box.set_pixmap(photos[0] if photos else None)
        vid_local = self.db.resolve(g["video_path"]) if "video_path" in g.keys() and g["video_path"] else ""
        vid_url = (g["video_url"] if "video_url" in g.keys() else "") or ""
        plat_vid_mode = self.db.get_platform_video_mode(g["platform_id"])
        if plat_vid_mode == "off":
            eff_local, eff_url, eff_mode = "", "", "off"
        elif plat_vid_mode == "local":
            eff_local, eff_url, eff_mode = vid_local, "", "local"
        else:
            eff_local, eff_url, eff_mode = "", vid_url, "stream"
        self._detail_has_video = eff_mode != "off" and bool((eff_local and os.path.isfile(eff_local)) or eff_url)
        self._detail_vid_local = eff_local
        self._detail_vid_url = eff_url
        self._detail_vid_mode = eff_mode
        self._detail_showing_video = self._detail_has_video and len(self._detail_photos) == 0
        self.detail_video.stop_and_hide()
        self._switch_stack_page(2, direction=1)
        QTimer.singleShot(0, self._update_detail_photo)
        if self._detail_has_video:
            self.detail_video.schedule_play(
                eff_local, eff_url, eff_mode, immediate=(len(self._detail_photos) == 0)
            )

    def _rebuild_detail_media_dots(self, count: int) -> None:
        for b in self._detail_img_dot_btns:
            self._detail_img_dots_lay.removeWidget(b)
            b.deleteLater()
        self._detail_img_dot_btns.clear()
        for i in range(max(0, count)):
            dot = _MediaDotButton(self._accent, self._detail_img_dots_w)
            dot.clicked.connect(lambda _c=False, idx=i: self._select_detail_photo(idx))
            self._detail_img_dots_lay.addWidget(dot)
            self._detail_img_dot_btns.append(dot)

    def _detail_nav_rows(self) -> list[list[QPushButton]]:
        rows: list[list[QPushButton]] = [[self.settings_btn]]
        ra_row = [b for b in (self.detail_ra_sync_btn, self.detail_ra_view_btn) if b.isEnabled()]
        if self._bs_detail_layout in ("hero", "showcase"):
            rows.append([self.detail_play_btn, self.detail_fav_btn])
            if self.detail_reset_stats_btn.isEnabled():
                rows.append([self.detail_reset_stats_btn])
            if ra_row:
                rows.append(ra_row)
            if self.detail_translate_btn.isEnabled():
                rows.append([self.detail_translate_btn])
        else:
            if self.detail_reset_stats_btn.isEnabled():
                rows.append([self.detail_reset_stats_btn])
            if ra_row:
                rows.append(ra_row)
            if self.detail_translate_btn.isEnabled():
                rows.append([self.detail_translate_btn])
            rows.append([self.detail_play_btn, self.detail_fav_btn])
        media_dots = [
            b
            for b in (*self._detail_img_dot_btns, self.detail_video_dot_btn, self.detail_mute_btn)
            if b.isVisible() and b.isEnabled()
        ]
        if media_dots:
            rows.append(media_dots)
        return rows

    def _set_detail_nav_btn(self, btn: Optional[QPushButton]) -> None:
        self._detail_nav_btn = btn
        all_btns = (
            self.settings_btn,
            self.detail_reset_stats_btn,
            self.detail_ra_sync_btn,
            self.detail_ra_view_btn,
            self.detail_translate_btn,
            self.detail_play_btn,
            self.detail_fav_btn,
            *self._detail_img_dot_btns,
            self.detail_video_dot_btn,
            self.detail_mute_btn,
        )
        for b in all_btns:
            b.setProperty("navActive", b is btn)
            b.style().unpolish(b)
            b.style().polish(b)
            b.update()
        vid_active = bool(self._detail_has_video) and self._detail_showing_video
        self.detail_video_btn.setIcon(self._detail_play_icon_active if vid_active else self._detail_play_icon_idle)

    def _move_detail_nav(self, direction: str) -> None:
        rows = self._detail_nav_rows()
        if not rows:
            return
        cur_btn = self._detail_nav_btn
        r_idx, c_idx = 0, 0
        found = False
        for ri, row in enumerate(rows):
            for ci, b in enumerate(row):
                if b is cur_btn:
                    r_idx, c_idx = ri, ci
                    found = True
                    break
            if found:
                break
        if not found:
            self._set_detail_nav_btn(self.detail_play_btn)
            return

        layout = self._bs_detail_layout
        media_set = {*self._detail_img_dot_btns, self.detail_video_dot_btn, self.detail_mute_btn}
        media_dots_row = next((r for r in rows if r and r[0] in media_set), [])
        media_first = media_dots_row[0] if media_dots_row else None
        ra_row = [b for b in (self.detail_ra_sync_btn, self.detail_ra_view_btn) if b.isEnabled()]
        has_trans = self.detail_translate_btn.isEnabled()

        if direction in ("left", "right"):
            row = rows[r_idx]
            if row and row[0] in media_set:
                if direction == "left":
                    if c_idx > 0:
                        self._set_detail_nav_btn(row[c_idx - 1])
                    elif layout in ("hero", "showcase") and has_trans:
                        self._set_detail_nav_btn(self.detail_translate_btn)
                    elif layout == "hero" and ra_row:
                        self._set_detail_nav_btn(ra_row[-1])
                    else:
                        self._set_detail_nav_btn(self.detail_fav_btn)
                elif c_idx < len(row) - 1:
                    self._set_detail_nav_btn(row[c_idx + 1])
                return

            if direction == "right":
                if c_idx < len(row) - 1:
                    self._set_detail_nav_btn(row[c_idx + 1])
                elif cur_btn is self.detail_fav_btn:
                    if layout == "hero":
                        if ra_row:
                            self._set_detail_nav_btn(ra_row[0])
                        elif has_trans:
                            self._set_detail_nav_btn(self.detail_translate_btn)
                        elif media_first is not None:
                            self._set_detail_nav_btn(media_first)
                    elif layout == "showcase":
                        if has_trans:
                            self._set_detail_nav_btn(self.detail_translate_btn)
                        elif media_first is not None:
                            self._set_detail_nav_btn(media_first)
                    elif media_first is not None:
                        self._set_detail_nav_btn(media_first)
                elif cur_btn in (self.detail_ra_sync_btn, self.detail_ra_view_btn, self.detail_reset_stats_btn):
                    if layout in ("hero", "showcase") and has_trans:
                        self._set_detail_nav_btn(self.detail_translate_btn)
                    elif media_first is not None:
                        self._set_detail_nav_btn(media_first)
                elif cur_btn is self.detail_translate_btn and media_first is not None:
                    self._set_detail_nav_btn(media_first)
                elif r_idx < len(rows) - 1 and media_first is not None:
                    self._set_detail_nav_btn(media_first)
                return

            # direction == "left"
            if c_idx > 0:
                self._set_detail_nav_btn(row[c_idx - 1])
            elif cur_btn in (self.detail_ra_sync_btn, self.detail_reset_stats_btn) and layout in ("hero", "showcase"):
                self._set_detail_nav_btn(self.detail_fav_btn)
            elif cur_btn is self.detail_translate_btn:
                if layout == "showcase":
                    self._set_detail_nav_btn(self.detail_fav_btn)
                elif layout == "hero":
                    self._set_detail_nav_btn(ra_row[-1] if ra_row else self.detail_fav_btn)
            return

        if direction == "up":
            if layout == "classic" and cur_btn in media_set:
                if self.detail_translate_btn.isEnabled():
                    self._set_detail_nav_btn(self.detail_translate_btn)
                elif self.detail_ra_view_btn.isEnabled():
                    self._set_detail_nav_btn(self.detail_ra_view_btn)
                elif self.detail_ra_sync_btn.isEnabled():
                    self._set_detail_nav_btn(self.detail_ra_sync_btn)
                elif self.detail_reset_stats_btn.isEnabled():
                    self._set_detail_nav_btn(self.detail_reset_stats_btn)
                else:
                    self._set_detail_nav_btn(self.settings_btn)
                return
            if cur_btn is self.detail_translate_btn and layout == "showcase":
                self._set_detail_nav_btn(self.settings_btn)
            elif r_idx > 0:
                nr = r_idx - 1
                nc = min(c_idx, len(rows[nr]) - 1)
                self._set_detail_nav_btn(rows[nr][nc])
            else:
                sb = self.detail_desc_scroll.verticalScrollBar()
                sb.setValue(sb.value() - 64)
        elif direction == "down":
            if cur_btn in media_set:
                return
            if layout == "classic" and cur_btn in (self.detail_play_btn, self.detail_fav_btn):
                return
            if cur_btn is self.detail_translate_btn and layout == "showcase" and media_first is not None:
                self._set_detail_nav_btn(media_first)
            elif r_idx < len(rows) - 1:
                nr = r_idx + 1
                if rows[nr] == ra_row:
                    self._set_detail_nav_btn(rows[nr][0])
                else:
                    nc = min(c_idx, len(rows[nr]) - 1)
                    self._set_detail_nav_btn(rows[nr][nc])
            else:
                sb = self.detail_desc_scroll.verticalScrollBar()
                sb.setValue(sb.value() + 64)

    def _reset_detail_play_stats(self) -> None:
        gid = self._detail_game_id
        if gid is None:
            return
        g = self.db.get_game(gid)
        if g is None:
            return
        dlg = _BigConfirmDialog(
            t("reset_stats_title"),
            t("reset_stats_msg", title=g["title"]),
            accent=self._accent,
            poller=self._poller,
            parent=self,
        )
        if dlg.exec() != QDialog.Accepted:
            return
        self.db.reset_play_stats(gid)
        self._detail_meta_vals["plays"].setText("0")
        self._detail_meta_vals["play_time"].setText("—")
        self.detail_reset_stats_btn.setEnabled(False)
        self.detail_reset_stats_btn.setCursor(Qt.ArrowCursor)
        self._set_detail_nav_btn(self.detail_play_btn)

    def _toggle_or_translate_desc(self) -> None:
        gid = self._detail_game_id
        if gid is None:
            return
        if gid in self._translated_cache:
            orig, trans = self._translated_cache[gid]
            if self._showing_translated:
                self.detail_desc_lbl.setText(orig)
                self._showing_translated = False
                self.detail_translate_btn.setText(t("btn_translate"))
            else:
                self.detail_desc_lbl.setText(trans)
                self._showing_translated = True
                self.detail_translate_btn.setText(t("btn_original"))
            return
        orig = self.detail_desc_lbl.text().strip()
        if not orig or orig == t("no_desc"):
            return
        self.detail_translate_btn.setEnabled(False)
        self.detail_translate_btn.setCursor(Qt.ArrowCursor)
        self.detail_translate_btn.setText(t("btn_translating"))
        QThreadPool.globalInstance().start(
            _TranslateTask(gid, orig, self._translate_signals, target_lang=get_lang())
        )

    def _on_desc_translated(self, gid: int, orig: str, trans: str) -> None:
        self._translated_cache[gid] = (orig, trans)
        if gid == self._detail_game_id:
            self.detail_desc_lbl.setText(trans)
            self._showing_translated = True
            self.detail_translate_btn.setText(t("btn_original"))
            self.detail_translate_btn.setEnabled(True)
            self.detail_translate_btn.setCursor(Qt.PointingHandCursor)

    def _on_desc_translate_failed(self, gid: int, err: str) -> None:
        if gid == self._detail_game_id:
            self.detail_translate_btn.setText(t("btn_translate"))
            self.detail_translate_btn.setEnabled(True)
            self.detail_translate_btn.setCursor(Qt.PointingHandCursor)
            self.detail_meta_lbl.setText(t("translate_err", err=err))
            self.detail_meta_lbl.setVisible(True)

    def _sync_detail_ra(self) -> None:
        if self._detail_game_id is not None:
            self._ra_open_after_sync = None
            self._start_detail_ra_sync(self._detail_game_id, silent=False)

    def _auto_sync_ra_after_play(self, gid: int) -> None:
        g = self.db.get_game(gid)
        if g is None:
            return
        ra_id = int(g["ra_game_id"] or 0) if "ra_game_id" in g.keys() and g["ra_game_id"] is not None else 0
        ra_tot = int(g["ra_achievements_total"] or 0) if "ra_achievements_total" in g.keys() else 0
        if ra_id <= 0 and ra_tot <= 0:
            return
        self._start_detail_ra_sync(gid, silent=True)

    def _refresh_detail_play_stats(self, gid: int) -> None:
        if self.stack.currentIndex() != 2 or self._detail_game_id != gid:
            return
        g = self.db.get_game(gid)
        if g is None:
            return
        plays_n = int(g["play_count"] or 0)
        pt_sec = int(g["play_time"]) if "play_time" in g.keys() and g["play_time"] else 0
        self._detail_meta_vals["plays"].setText(str(plays_n))
        self._detail_meta_vals["play_time"].setText(self._format_play_time(pt_sec))
        has_stats = plays_n > 0 or pt_sec > 0
        self.detail_reset_stats_btn.setEnabled(has_stats)
        self.detail_reset_stats_btn.setCursor(Qt.PointingHandCursor if has_stats else Qt.ArrowCursor)

    def _start_detail_ra_sync(self, gid: int, silent: bool = False) -> None:
        keys = self.config.get("api_keys", {}) or {}
        ra_user = (keys.get("ra_username") or "").strip()
        ra_key = (keys.get("ra_api_key") or "").strip()
        if not ra_user or not ra_key:
            if not silent:
                self._poller.set_paused(True)
                try:
                    QMessageBox.information(self, t("ra_title"), t("ra_not_configured"))
                finally:
                    self._poller.set_paused(False)
            return
        g = self.db.get_game(gid)
        if g is None:
            return
        if self._ra_worker is not None and self._ra_worker.isRunning():
            return
        from ui_main import _RASyncWorker

        plat = self.db.get_platform(g["platform_id"])
        plat_name = plat["name"] if plat else ""
        known_id = g["ra_game_id"] if "ra_game_id" in g.keys() else None
        self._ra_silent = silent
        if self._detail_game_id == gid:
            self.detail_ra_sync_btn.setEnabled(False)
            self.detail_ra_sync_btn.setCursor(Qt.ArrowCursor)
        self._ra_worker = _RASyncWorker(
            gid,
            ra_user,
            ra_key,
            os.path.join(self.db.root, "data"),
            plat_name,
            g["title"],
            self.db.resolve(g["rom_path"]),
            known_id,
        )
        self._ra_worker.finished_ra.connect(self._on_ra_synced)
        self._ra_worker.start()

    def _on_ra_synced(self, gid: int, res: object, err: str) -> None:
        open_gid = getattr(self, "_ra_open_after_sync", None)
        self._ra_open_after_sync = None
        if self._detail_game_id == gid:
            self.detail_ra_sync_btn.setEnabled(True)
            self.detail_ra_sync_btn.setCursor(Qt.PointingHandCursor)
        if err:
            if not self._ra_silent and self._detail_game_id == gid:
                self.detail_meta_lbl.setText(err)
                self.detail_meta_lbl.setVisible(True)
            return
        if not isinstance(res, dict):
            self.db.update_game(
                gid,
                ra_game_id=0,
                ra_achievements_total=0,
                ra_achievements_unlocked=0,
            )
            if self._detail_game_id == gid:
                self.detail_ra_box.setVisible(False)
                self.detail_ra_sync_btn.setEnabled(False)
                self.detail_ra_view_btn.setEnabled(False)
                if not self._ra_silent:
                    self.detail_meta_lbl.setText(t("ra_not_found"))
                    self.detail_meta_lbl.setVisible(True)
            return
        self._ra_cache[gid] = res
        prev_g = self.db.get_game(gid)
        prev_tot = int(prev_g["ra_achievements_total"] or 0) if prev_g and "ra_achievements_total" in prev_g.keys() else 0
        prev_unl = int(prev_g["ra_achievements_unlocked"] or 0) if prev_g and "ra_achievements_unlocked" in prev_g.keys() else 0
        new_tot = int(res["total"] or 0)
        new_unl = int(res["unlocked"] or 0)
        upd_kwargs = dict(
            ra_game_id=res["ra_game_id"],
            ra_achievements_total=new_tot,
            ra_achievements_unlocked=new_unl,
            ra_last_sync=time.strftime("%Y-%m-%d %H:%M:%S"),
        )
        if new_tot > 0 and new_unl >= new_tot and (prev_unl < new_tot or prev_tot == 0):
            upd_kwargs["completion_status"] = "completed"
        self.db.update_game(gid, **upd_kwargs)
        if self._detail_game_id == gid:
            tot = int(res.get("total", 0) or 0)
            unl = int(res.get("unlocked", 0) or 0)
            self.detail_ra_box.setVisible(True)
            if tot > 0:
                pct = int(round(100 * unl / tot))
                self._detail_meta_vals["ra"].setText(f"🏆 {t('ra_progress', unlocked=unl, total=tot, pct=pct)}")
            else:
                self._detail_meta_vals["ra"].setText("—")
            self.detail_ra_view_btn.setEnabled(tot > 0)
            self.detail_ra_view_btn.setCursor(Qt.PointingHandCursor if tot > 0 else Qt.ArrowCursor)
            if open_gid == gid and tot > 0:
                self._view_detail_ra()

    def _view_detail_ra(self) -> None:
        gid = self._detail_game_id
        if gid is None:
            return
        cached = self._ra_cache.get(gid)
        if cached is None:
            self._ra_open_after_sync = gid
            self._start_detail_ra_sync(gid, silent=False)
            return
        from dialogs.settings import RetroAchievementsListDialog

        self._poller.set_paused(True)
        dlg = RetroAchievementsListDialog(self, cached, console_mode=True)
        self._active_ra_dlg = dlg
        try:
            dlg.exec()
        finally:
            self._active_ra_dlg = None
            self._poller.set_paused(False)

    def _toggle_detail_mute(self) -> None:
        self.detail_video.toggle_mute()
        muted = self.detail_video.is_muted()
        self.detail_mute_btn.setSymbol("mute" if muted else "unmute")
        self.detail_mute_btn.setToolTip(t("video_unmute_tip") if muted else t("video_mute_tip"))

    def _on_detail_video_playing_changed(self, playing: bool) -> None:
        if playing:
            self._detail_showing_video = True
            self.detail_photo_lbl.setPixmap(QPixmap())
            self.detail_photo_lbl.setText("")
            self._update_detail_photo()
        elif not self._detail_showing_video:
            self._update_detail_photo()

    def _on_detail_video_failed(self) -> None:
        if self._detail_showing_video and self._detail_photos:
            self._select_detail_media_tab(video=False)

    def _select_detail_media_tab(self, video: bool) -> None:
        if video and self._detail_has_video:
            self._detail_showing_video = True
            self._update_detail_photo()
            self.detail_video.schedule_play(
                self._detail_vid_local, self._detail_vid_url, self._detail_vid_mode, immediate=True
            )
        else:
            self._detail_showing_video = False
            self.detail_video.stop_and_hide()
            self._update_detail_photo()

    def _select_detail_photo(self, idx: int) -> None:
        n = len(self._detail_photos)
        if n <= 0:
            return
        self._detail_showing_video = False
        self.detail_video.stop_and_hide()
        self._detail_photo_idx = max(0, min(idx, n - 1))
        self._update_detail_photo()

    def _step_detail_photo(self, delta: int) -> None:
        n = len(self._detail_photos)
        if n <= 1:
            return
        self._detail_showing_video = False
        self.detail_video.stop_and_hide()
        self._detail_photo_idx = (self._detail_photo_idx + delta) % n
        self._update_detail_photo()

    def _update_detail_photo(self) -> None:
        self.detail_video.setGeometry(self.detail_photo_lbl.rect())
        cov_sz = (185, 230) if self._bs_detail_layout == "hero" else (270, 315)
        if self._detail_cover_pm is not None and not self._detail_cover_pm.isNull():
            scaled_cov = self._detail_cover_pm.scaled(*cov_sz, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            self.detail_cover_lbl.setFixedSize(scaled_cov.size())
            self.detail_cover_lbl.setPixmap(self._round_pixmap(scaled_cov, 8.0, QColor(255, 255, 255, 50)))
        else:
            self.detail_cover_lbl.setPixmap(QPixmap())
        if self._detail_logo_pm is not None and not self._detail_logo_pm.isNull():
            if self._bs_detail_layout in ("hero", "showcase"):
                self.detail_logo_lbl.setPixmap(self._detail_logo_pm.scaled(360, 92, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            else:
                lsz = self.detail_logo_lbl.size()
                if lsz.width() > 20 and lsz.height() > 20:
                    self.detail_logo_lbl.setPixmap(self._detail_logo_pm.scaled(lsz, Qt.KeepAspectRatio, Qt.SmoothTransformation))
                else:
                    self.detail_logo_lbl.setPixmap(self._detail_logo_pm)
        else:
            self.detail_logo_lbl.setPixmap(QPixmap())
            self.detail_logo_lbl.setText("")

        has_vid = bool(self._detail_has_video)
        n = len(self._detail_photos)
        vid_active = has_vid and self._detail_showing_video

        self._detail_img_col_w.setVisible(n > 0)
        self.detail_images_btn.setText(t("media_images_btn"))
        self.detail_images_btn.setVisible(n > 0)
        self.detail_images_btn.setChecked(n > 0 and not vid_active)

        shot_idx = max(0, min(self._detail_photo_idx, n - 1)) if n > 0 else 0
        for i, dot in enumerate(self._detail_img_dot_btns):
            dot.setVisible(n > 0)
            dot.setChecked(not vid_active and i == shot_idx)

        self._detail_vid_col_w.setVisible(has_vid)
        self._detail_mute_col_w.setVisible(has_vid)
        self.detail_video_btn.setText(t("mf_video"))
        if self._detail_nav_btn is self.detail_video_btn:
            self.detail_video_btn.setIcon(self._detail_play_icon_dark)
        else:
            self.detail_video_btn.setIcon(self._detail_play_icon_active if vid_active else self._detail_play_icon_idle)
        self.detail_video_btn.setVisible(has_vid)
        self.detail_video_btn.setChecked(vid_active)
        self.detail_video_dot_btn.setVisible(has_vid)
        self.detail_video_dot_btn.setChecked(vid_active)

        muted = self.detail_video.is_muted()
        self.detail_mute_btn.setSymbol("mute" if muted else "unmute")
        self.detail_mute_btn.setToolTip(t("video_unmute_tip") if muted else t("video_mute_tip"))
        self.detail_mute_btn.setVisible(has_vid)

        if vid_active:
            self.detail_photo_lbl.setPixmap(QPixmap())
            self.detail_photo_lbl.setText("")
            return
        if n == 0:
            self.detail_photo_lbl.setPixmap(QPixmap())
            self.detail_photo_lbl.setText("" if has_vid else t("bs_no_photos"))
            return
        shot_idx = max(0, min(self._detail_photo_idx, n - 1))
        pm = self._detail_photos[shot_idx]
        sz = self.detail_photo_lbl.size()
        if sz.width() > 20 and sz.height() > 20:
            scaled = pm.scaled(sz, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            self.detail_photo_lbl.setPixmap(self._round_pixmap(scaled, 8.0, QColor(255, 255, 255, 40)))
        else:
            self.detail_photo_lbl.setPixmap(self._round_pixmap(pm, 8.0, QColor(255, 255, 255, 40)))

    def _open_search_keyboard(self) -> None:
        if self.stack.currentIndex() == 0:
            return
        if self._cur_section_fav or self._cur_section_id is None:
            has_sub = False
        else:
            all_plats = self.db.list_platforms()
            has_sub = any(p["parent_id"] == self._cur_section_id for p in all_plats)
        self._poller.set_paused(True)
        try:
            dlg = _VirtualKeyboardSearchDialog(
                self._search_query,
                self._accent,
                include_subfolders=self._search_include_subfolders,
                has_subfolders=has_sub,
                parent=self,
            )
            if dlg.exec() != _VirtualKeyboardSearchDialog.Accepted:
                return
            self._search_query = dlg.search_text
            if has_sub:
                self._search_include_subfolders = dlg.include_subfolders
        finally:
            self._poller.set_paused(False)
        if self.stack.currentIndex() == 0:
            self._cur_plat_idx = 0
            self._folder_history.clear()
            self._load_section(None, "Tutte le Piattaforme", fav=False)
        else:
            self._load_section(self._cur_section_id, self._cur_section_title, fav=self._cur_section_fav)

    def _back_from_detail(self) -> None:
        self.detail_video.stop_and_hide()
        self._switch_stack_page(1, direction=-1)
        self.game_grid.setFocus()
        QTimer.singleShot(0, self._fit_grid_columns)

    def _set_dynamic_bg(self, path: str) -> None:
        if not self._bs_dyn_blur:
            if self._bs_bg_image and os.path.isfile(self._bs_bg_image):
                pm = self._bg_cache.get(f"static::{self._bs_bg_image}")
                if pm is None:
                    pm = QPixmap(self._bs_bg_image)
                    if not pm.isNull():
                        self._bg_cache[f"static::{self._bs_bg_image}"] = pm
                self._bg_pixmap = pm if (pm is not None and not pm.isNull()) else None
            else:
                self._bg_pixmap = None
            self.update()
            return
        if not path:
            self._bg_pixmap = None
            self.update()
            return
        cache_key = f"{path}::{self._bs_blur_radius}"
        pm = self._bg_cache.get(cache_key)
        if pm is None:
            pm = self._blur_fn(path, self._bs_blur_radius)
            if pm is not None:
                if len(self._bg_cache) > 32:
                    self._bg_cache.pop(next(iter(self._bg_cache)))
                self._bg_cache[cache_key] = pm
        self._bg_pixmap = pm
        self.update()

    def _launch_current_game(self) -> None:
        gid: Optional[int] = None
        if self.stack.currentIndex() == 2 and self._detail_game_id is not None:
            gid = self._detail_game_id
        else:
            idx = self.game_grid.currentIndex()
            if idx.isValid():
                g = self.game_model.game_at(idx.row())
                if g is not None:
                    gid = g["id"]
        if gid is None:
            return
        res: LaunchResult = launch_game(self.db, gid)
        if not res.ok:
            if self.stack.currentIndex() == 2:
                self.detail_meta_lbl.setText(t("bs_launch_err", msg=res.message))
                self.detail_meta_lbl.setVisible(True)
            else:
                self.game_meta_lbl.setText(t("bs_launch_err", msg=res.message))
            return
        if res.process is not None:
            self.detail_video.stop_and_hide()
            self._active_procs.append((gid, res.process))
            self._poller.set_paused(True)
            if callable(self._on_game_launched):
                self._on_game_launched(gid, res.process)

    def _toggle_current_favorite(self) -> None:
        gid: Optional[int] = None
        if self.stack.currentIndex() == 2 and self._detail_game_id is not None:
            gid = self._detail_game_id
        else:
            idx = self.game_grid.currentIndex()
            if idx.isValid():
                g0 = self.game_model.game_at(idx.row())
                if g0 is not None:
                    gid = g0["id"]
        if gid is None:
            return
        g = self.db.get_game(gid)
        if g is None:
            return
        folders = self.db.list_favorite_folders()
        self._poller.set_paused(True)
        try:
            if not folders:
                if g["favorite"]:
                    self.db.remove_game_from_all_favorites(gid)
                else:
                    vk = _VirtualKeyboardSearchDialog(
                        "",
                        self._accent,
                        include_subfolders=False,
                        has_subfolders=False,
                        title=t("fav_new_folder"),
                        placeholder="Digita il nome della cartella...",
                        confirm_text="✓ CREA (Start)",
                        show_subfolders_option=False,
                        parent=self,
                    )
                    if vk.exec() != _VirtualKeyboardSearchDialog.Accepted or not vk.search_text.strip():
                        return
                    fid = self.db.create_favorite_folder(vk.search_text.strip())
                    self.db.set_game_favorite_folders(gid, [fid])
            else:
                dlg = _BigFavoriteFolderDialog(self, self.db, gid, g["title"], accent_color=self._accent)
                dlg.exec()
        finally:
            self._poller.set_paused(False)
        in_detail = self.stack.currentIndex() == 2
        self._load_section(self._cur_section_id, self._cur_section_title, fav=self._cur_section_fav)
        row = self.game_model.row_of(gid)
        if row is not None:
            mi = self.game_model.index(row, 0)
            self.game_grid.setCurrentIndex(mi)
            self._update_selected_game_ui(row)
        if in_detail:
            g_upd = self.db.get_game(gid)
            if g_upd is not None:
                self._open_game_detail(g_upd)

    def _on_pad_status(self, connected: bool) -> None:
        if connected:
            from ui_main import make_white_gamepad_icon

            self.pad_icon_lbl.setPixmap(make_white_gamepad_icon(26).pixmap(26, 26))
            self.pad_lbl.setText(t("bs_pad_connected"))
        else:
            self.pad_icon_lbl.setPixmap(QPixmap())
            self.pad_icon_lbl.setText("⌨")
            self.pad_lbl.setText(t("bs_pad_ready"))

    def _set_settings_btn_focused(self, focused: bool) -> None:
        self._plat_settings_focused = bool(focused)
        bg = self._accent if focused else self._top_pill_bg
        bd = "#ffffff" if focused else self._top_pill_border
        self.settings_btn.setStyleSheet(
            f"QPushButton {{ background-color: {bg}; color: #ffffff; "
            f"border: 3px solid {bd}; border-radius: 12px; outline: none; }} "
            f"QPushButton:hover {{ border-color: {self._accent}; background-color: #282f41; }} "
            f'QPushButton[navActive="true"] {{ background-color: {self._accent}; border: 3px solid #ffffff; }}'
        )

    def _hide_cursor_for_pad(self) -> None:
        if not self._cursor_hidden and self.isVisible():
            self._ignore_mouse_until = time.monotonic() + 0.15
            QApplication.setOverrideCursor(Qt.BlankCursor)
            self._cursor_hidden = True
        if not self._active_procs:
            self._poller.set_paused(False)

    def _show_cursor_on_mouse(self) -> None:
        if self._cursor_hidden:
            QApplication.restoreOverrideCursor()
            self._cursor_hidden = False
        self._cursor_hide_timer.start()

    def eventFilter(self, obj, event) -> bool:
        if event is not None:
            et = event.type()
            if et == QEvent.MouseMove:
                if time.monotonic() >= self._ignore_mouse_until:
                    self._show_cursor_on_mouse()
            elif et in (QEvent.MouseButtonPress, QEvent.Wheel):
                self._show_cursor_on_mouse()
        return super().eventFilter(obj, event)

    def _on_pad_nav(self, direction: str) -> None:
        self._hide_cursor_for_pad()
        if self._active_ra_dlg is not None and self._active_ra_dlg.isVisible():
            self._active_ra_dlg.handle_pad_action(direction)
            return
        cur = self.stack.currentIndex()
        if cur == 0:
            if self._plat_settings_focused:
                if direction == "down":
                    self._set_settings_btn_focused(False)
                return
            prev_row = self.plat_list.currentRow()
            self._move_view_selection(self.plat_list, direction)
            if direction == "up" and self.plat_list.currentRow() == prev_row:
                self._set_settings_btn_focused(True)
        elif cur == 1:
            self._move_view_selection(self.game_grid, direction)
        elif cur == 2:
            self._move_detail_nav(direction)

    @staticmethod
    def _move_view_selection(view: QAbstractItemView, direction: str) -> None:
        key_map = {
            "up": Qt.Key_Up,
            "down": Qt.Key_Down,
            "left": Qt.Key_Left,
            "right": Qt.Key_Right,
        }
        k = key_map.get(direction)
        if k is None:
            return
        ev = QKeyEvent(QKeyEvent.KeyPress, k, Qt.NoModifier)
        QApplication.sendEvent(view, ev)
        cur = view.currentIndex()
        if cur.isValid():
            view.scrollTo(cur)

    def _on_b_hold_changed(self, secs: float) -> None:
        if self.stack.currentIndex() != 0 or secs <= 0.0:
            self.pad_lbl.setText(t("bs_pad_connected") if getattr(self, "_pad_connected", False) else t("bs_pad_ready"))
            return
        if secs >= 3.0:
            self.close()
            return
        rem = max(0.1, 3.0 - secs)
        self.pad_lbl.setText(t("bs_exiting_in", secs=rem))

    def _open_console_settings_menu(self) -> None:
        self._poller.set_paused(True)
        choice = ""
        try:
            menu = _ConsoleSettingsMenuDialog(self._accent, self)
            if menu.exec() == _ConsoleSettingsMenuDialog.Accepted:
                choice = menu.choice
        finally:
            self._poller.set_paused(False)
        if choice == "exit":
            self.close()
        elif choice == "appearance":
            self._poller.set_paused(True)
            try:
                dlg = _ConsoleAppearanceDialog(self.config, self, on_preview=self._reload_console_appearance)
                dlg.exec()
            finally:
                self._poller.set_paused(False)

    def _reload_console_appearance(self) -> None:
        cur_idx = self.stack.currentIndex()
        cur_plat_row = self.plat_list.currentRow()
        sec_id = self._cur_section_id
        sec_title = self._cur_section_title
        sec_fav = self._cur_section_fav
        det_gid = self._detail_game_id

        self._bs_theme = self.config.get("bs_theme", "dark") or "dark"
        self._bs_detail_layout = (self.config.get("bs_detail_layout", "classic") or "classic").strip().lower()
        if self._bs_detail_layout not in ("classic", "hero", "showcase"):
            self._bs_detail_layout = "classic"
        self._accent = (
            self.config.get("bs_accent_color", "")
            or self.config.get("accent_color", "#f58a1f")
            or "#f58a1f"
        )
        if not QColor(self._accent).isValid():
            self._accent = "#f58a1f"
        self._bs_bar_color = self.config.get("bs_bar_color", "") or ""
        self._bs_card_color = self.config.get("bs_card_color", "") or ""

        self.detail_video.stop_and_hide()
        old_lay = self.layout()
        if old_lay is not None:
            while old_lay.count():
                item = old_lay.takeAt(0)
                w = item.widget()
                if w is not None:
                    w.setParent(None)
                    w.deleteLater()
                elif item.layout() is not None:
                    def _clear_sub(sub_l):
                        while sub_l.count():
                            si = sub_l.takeAt(0)
                            if si.widget() is not None:
                                si.widget().setParent(None)
                                si.widget().deleteLater()
                            elif si.layout() is not None:
                                _clear_sub(si.layout())
                    _clear_sub(item.layout())
            QWidget().setLayout(old_lay)

        self._build_ui()
        self._load_platforms()
        if 0 <= cur_plat_row < self.plat_list.count():
            self.plat_list.setCurrentRow(cur_plat_row)
        if cur_idx >= 1 and (sec_id is not None or sec_fav):
            self._load_section(sec_id, sec_title, fav=sec_fav)
        if cur_idx == 2 and det_gid:
            g = self.db.get_game(det_gid)
            if g is not None:
                self._open_game_detail(g)
        self._update_clock_and_procs()

    def _on_pad_action(self, act: str) -> None:
        self._hide_cursor_for_pad()
        if self._active_ra_dlg is not None and self._active_ra_dlg.isVisible():
            self._active_ra_dlg.handle_pad_action(act)
            return
        if act in ("back", "start"):
            self._open_console_settings_menu()
            return
        cur = self.stack.currentIndex()
        if act == "a":
            if cur == 0:
                if self._plat_settings_focused:
                    self._set_settings_btn_focused(False)
                    self._open_console_settings_menu()
                else:
                    self._enter_selected_platform()
            elif cur == 1:
                self._activate_current_grid_item()
            elif cur == 2:
                btn = self._detail_nav_btn
                if btn is not None and btn.isEnabled():
                    btn.click()
                else:
                    self._launch_current_game()
        elif act == "b":
            if cur == 2:
                self._back_from_detail()
            elif cur == 1:
                if self._folder_history:
                    self._search_query = ""
                    prev_id, prev_title, prev_fav = self._folder_history.pop()
                    self._load_section(prev_id, prev_title, fav=prev_fav)
                else:
                    self._back_to_platforms()
            else:
                # Su schermata principale (Piattaforme) serve tenere premuto B per 3s per uscire
                pass
        elif act == "lb":
            if cur == 1:
                self._zoom_grid(1)
            elif cur == 2:
                self._step_detail_photo(-1)
        elif act == "rb":
            if cur == 1:
                self._zoom_grid(-1)
            elif cur == 2:
                self._step_detail_photo(1)
        elif act == "x":
            if cur in (1, 2):
                self._toggle_current_favorite()
        elif act == "y":
            if cur == 2:
                if self._detail_has_video:
                    self._toggle_detail_mute()
            else:
                self._open_search_keyboard()

    def _update_clock_and_procs(self) -> None:
        self.clock_lbl.setText(time.strftime("%H:%M"))
        alive: list[tuple[int, object]] = []
        finished_gids: list[int] = []
        for gid, proc in self._active_procs:
            if proc.poll() is None:
                alive.append((gid, proc))
            else:
                finished_gids.append(gid)
        self._active_procs = alive
        ra_dlg_active = self._active_ra_dlg is not None and self._active_ra_dlg.isVisible()
        app_active = QApplication.activeWindow() is not None
        self._poller.set_paused(bool(alive) or ra_dlg_active or not app_active)
        for fgid in finished_gids:
            QTimer.singleShot(400, lambda g_id=fgid: self._refresh_detail_play_stats(g_id))
            QTimer.singleShot(1000, lambda g_id=fgid: self._auto_sync_ra_after_play(g_id))

    def keyPressEvent(self, event: QKeyEvent) -> None:
        k = event.key()
        if k == Qt.Key_F11:
            self.close()
            return
        if k in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self._on_pad_action("a")
            return
        if k == Qt.Key_Escape:
            if self.stack.currentIndex() == 0:
                self.close()
            else:
                self._on_pad_action("b")
            return
        if k == Qt.Key_Backspace:
            self._on_pad_action("b")
            return
        if k in (Qt.Key_Q, Qt.Key_PageUp):
            self._on_pad_action("lb")
            return
        if k in (Qt.Key_E, Qt.Key_PageDown):
            self._on_pad_action("rb")
            return
        if k == Qt.Key_Slash or (k == Qt.Key_F and (event.modifiers() & Qt.ControlModifier)):
            self._open_search_keyboard()
            return
        if k == Qt.Key_F:
            self._on_pad_action("x")
            return
        if k == Qt.Key_R and self.stack.currentIndex() == 1:
            entries = getattr(self.game_model, "_entries", [])
            game_rows = [i for i, e in enumerate(entries) if e.get("kind") == "game"]
            if game_rows:
                row = random.choice(game_rows)
                self.game_view.setCurrentIndex(self.game_model.index(row, 0))
            return
        arrow_map = {Qt.Key_Up: "up", Qt.Key_Down: "down", Qt.Key_Left: "left", Qt.Key_Right: "right"}
        if k in arrow_map and self.stack.currentIndex() == 2:
            self._on_pad_nav(arrow_map[k])
            return
        wasd = {Qt.Key_W: "up", Qt.Key_S: "down", Qt.Key_A: "left", Qt.Key_D: "right"}
        if k in wasd:
            self._on_pad_nav(wasd[k])
            return
        super().keyPressEvent(event)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        base_col = (
            QColor(self._bs_bg_color)
            if (self._bs_bg_color and QColor(self._bs_bg_color).isValid())
            else (QColor("#8e97a8") if self._bs_theme == "light" else QColor("#10131a"))
        )
        painter.fillRect(self.rect(), base_col)
        if self._bg_pixmap is not None and not self._bg_pixmap.isNull():
            painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
            scaled = self._bg_pixmap.scaled(
                self.size(), Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation
            )
            x = (self.width() - scaled.width()) // 2
            y = (self.height() - scaled.height()) // 2
            painter.drawPixmap(x, y, scaled)
            if self._bs_dyn_blur:
                scrim_alpha = max(30, min(225, int(round(235 - self._bs_blur_intensity * 2.0))))
            else:
                scrim_alpha = 95
            scrim_col = QColor(142, 151, 168, scrim_alpha) if self._bs_theme == "light" else QColor(12, 15, 22, scrim_alpha)
            painter.fillRect(self.rect(), scrim_col)
        painter.end()

    def _on_thumb_loaded(self, abs_path: str, width: int, image: QImage) -> None:
        self.thumb_cache.store(abs_path, width, image)
        self.game_grid.viewport().update()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.ActivationChange, QEvent.WindowStateChange) and hasattr(self, "detail_video"):
            if not self.isActiveWindow() or self.isMinimized():
                self.detail_video.pause_for_focus()
            else:
                self.detail_video.resume_from_focus()

    def closeEvent(self, event) -> None:
        if hasattr(self, "detail_video"):
            self.detail_video.stop_and_hide()
        try:
            self.thumb_cache.signals.loaded.disconnect(self._on_thumb_loaded)
        except (TypeError, RuntimeError):
            pass
        self._cursor_hide_timer.stop()
        if self._cursor_hidden:
            QApplication.restoreOverrideCursor()
            self._cursor_hidden = False
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        self._poller.stop()
        self._clock_timer.stop()
        super().closeEvent(event)
