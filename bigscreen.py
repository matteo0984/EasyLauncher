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


from ui.bigscreen_parts import (
    XInputPoller,
    _BigConfirmDialog,
    _BigFavoriteFolderDialog,
    _BigGridDelegate,
    _BigGridModel,
    _BigPlatformDelegate,
    _VirtualKeyboardSearchDialog,
    _build_hints_bar,
    _make_abxy_icon,
)

# ---------------------------------------------------------------------------
# Finestra Schermo Intero Semplificata (Pad / Tastiera)
# ---------------------------------------------------------------------------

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

        self._accent = self.config.get("accent_color", "#f58a1f") or "#f58a1f"
        if not QColor(self._accent).isValid():
            self._accent = "#f58a1f"

        self._bg_pixmap: Optional[QPixmap] = None
        self._bg_cache: dict[str, QPixmap] = {}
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
        self._translated_cache: dict[int, tuple[str, str]] = {}
        self._showing_translated: bool = False
        self._translate_signals = _TranslateSignals()
        self._translate_signals.done.connect(self._on_desc_translated)
        self._translate_signals.failed.connect(self._on_desc_translate_failed)
        self._ra_worker = None
        self._ra_cache: dict[int, dict] = {}
        self._active_procs: list = []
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
        self.left_title_lbl = QLabel(t("bs_platforms_hdr"))
        self.left_title_lbl.setStyleSheet(
            "font-size: 26px; font-weight: bold; color: #ffffff; background: transparent;"
        )
        self.left_sub_lbl = QLabel("")
        self.left_sub_lbl.setStyleSheet("font-size: 14px; color: #b5bfd4; background: transparent;")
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
            "font-size: 26px; font-weight: bold; color: #ffffff; background: transparent;"
        )
        self.header_lbl.setVisible(False)
        self.sub_lbl = QLabel("")
        self.sub_lbl.setStyleSheet("font-size: 14px; color: #b5bfd4; background: transparent;")
        self.sub_lbl.setVisible(False)
        top.addWidget(self.header_lbl)
        top.addWidget(self.sub_lbl)

        top_pill_bg = "#181d29"
        top_pill_border = "#5c667e"
        top_btn_css = (
            f"QPushButton {{ background-color: {top_pill_bg}; color: #ffffff; "
            f"border: 3px solid {top_pill_border}; border-radius: 12px; "
            f"padding: 0px 16px; font-size: 14px; font-weight: bold; }} "
            f"QPushButton:hover {{ border-color: {self._accent}; background-color: #282f41; }}"
        )

        self.zoom_pill = QFrame()
        self.zoom_pill.setFixedHeight(42)
        self.zoom_pill.setStyleSheet(
            f"QFrame {{ background-color: {top_pill_bg}; "
            f"border: 3px solid {top_pill_border}; border-radius: 12px; }}"
        )
        zp_lay = QHBoxLayout(self.zoom_pill)
        zp_lay.setContentsMargins(12, 0, 12, 0)
        zp_lay.setSpacing(8)
        zoom_lbl = QLabel(t("bs_zoom"))
        zoom_lbl.setStyleSheet("color: #b5bfd4; font-size: 13px; font-weight: bold; border: none; background: transparent;")
        self.zoom_bar = QProgressBar()
        self.zoom_bar.setRange(0, 100)
        self.zoom_bar.setValue(50)
        self.zoom_bar.setTextVisible(False)
        self.zoom_bar.setFixedSize(96, 10)
        self.zoom_bar.setStyleSheet(
            "QProgressBar { background-color: #252b3b; border: none; border-radius: 5px; } "
            f"QProgressBar::chunk {{ background-color: {self._accent}; border-radius: 5px; }}"
        )
        self.zoom_val_lbl = QLabel("8")
        self.zoom_val_lbl.setFixedWidth(28)
        self.zoom_val_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.zoom_val_lbl.setStyleSheet("color: #ffffff; font-size: 13px; font-weight: bold; border: none; background: transparent;")
        zp_lay.addWidget(zoom_lbl)
        zp_lay.addWidget(self.zoom_bar)
        zp_lay.addWidget(self.zoom_val_lbl)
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
        top.addWidget(pad_pill)

        self.clock_lbl = QLabel("")
        self.clock_lbl.setStyleSheet("font-size: 18px; font-weight: bold; color: #eef1f7; background: transparent;")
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
        self.plat_delegate = _BigPlatformDelegate(self._accent, self.plat_list)
        self.plat_list.setItemDelegate(self.plat_delegate)
        self.plat_list.itemActivated.connect(lambda _it: self._enter_selected_platform())
        self.plat_list.itemClicked.connect(lambda _it: self._enter_selected_platform())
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
        self.game_delegate.light_theme = False
        self.game_delegate.scale_title = True
        self.grid_delegate = _BigGridDelegate(self.game_delegate, self._accent, self.game_grid)
        self.game_grid.setItemDelegate(self.grid_delegate)
        self.game_grid.selectionModel().currentChanged.connect(self._on_game_changed)
        self.game_grid.doubleClicked.connect(lambda _idx: self._activate_current_grid_item())
        gp_lay.addWidget(self.game_grid, 1)

        # Barra dettagli gioco selezionato
        self.info_bar = QFrame()
        self.info_bar.setStyleSheet(
            "QFrame { background-color: rgba(18, 22, 32, 205); "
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

        # Pagina 2: Schermata Dettaglio Gioco (SX: titolo, descrizione + pulsante gigante GIOCA; DX: logo in alto + gameplay sotto)
        detail_page = QWidget()
        detail_page.setStyleSheet("background: transparent;")
        det_lay = QHBoxLayout(detail_page)
        det_lay.setContentsMargins(8, 8, 8, 8)
        det_lay.setSpacing(26)

        # Colonna Sinistra: Titolo, Metadati, Descrizione e Pulsante gigante GIOCA
        det_left = QFrame()
        det_left.setStyleSheet(
            "QFrame { background-color: rgba(16, 20, 30, 195); "
            "border: 1px solid rgba(255, 255, 255, 28); border-radius: 14px; }"
        )
        dl_lay = QVBoxLayout(det_left)
        dl_lay.setContentsMargins(26, 22, 26, 22)
        dl_lay.setSpacing(14)

        self.detail_title_lbl = QLabel("—")
        self.detail_title_lbl.setWordWrap(True)
        self.detail_title_lbl.setStyleSheet("font-size: 28px; font-weight: bold; color: #ffffff; border: none; background: transparent;")
        dl_lay.addWidget(self.detail_title_lbl)

        self.detail_meta_lbl = QLabel("")
        self.detail_meta_lbl.setWordWrap(True)
        self.detail_meta_lbl.setStyleSheet(f"font-size: 14px; font-weight: 600; color: #ff6b6b; border: none; background: transparent;")
        self.detail_meta_lbl.setVisible(False)
        dl_lay.addWidget(self.detail_meta_lbl)

        # Scheda metadati testuali completi + stato + statistiche + RetroAchievements
        meta_card = QFrame()
        meta_card.setStyleSheet(
            "QFrame { background-color: rgba(255, 255, 255, 10); "
            "border: 1px solid rgba(255, 255, 255, 22); border-radius: 10px; }"
        )
        mc_lay = QVBoxLayout(meta_card)
        mc_lay.setContentsMargins(14, 10, 14, 10)
        mc_lay.setSpacing(8)

        meta_grid = QGridLayout()
        meta_grid.setContentsMargins(0, 0, 0, 0)
        meta_grid.setHorizontalSpacing(18)
        meta_grid.setVerticalSpacing(5)
        meta_grid.setColumnStretch(0, 1)
        meta_grid.setColumnStretch(1, 1)

        self._detail_meta_vals: dict[str, QLabel] = {}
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
            cl.setSpacing(8)
            k_lbl = QLabel(cap.rstrip(":："))
            k_lbl.setStyleSheet("font-size: 12.5px; font-weight: 600; color: #9aa4b8; border: none; background: transparent;")
            v_lbl = QLabel("—")
            v_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            v_lbl.setWordWrap(True)
            v_lbl.setStyleSheet("font-size: 13px; font-weight: bold; color: #eef1f7; border: none; background: transparent;")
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
            s_box.setStyleSheet(
                "QFrame { background-color: rgba(16, 20, 30, 160); "
                "border: 1px solid rgba(255, 255, 255, 18); border-radius: 8px; }"
            )
            sl = QHBoxLayout(s_box)
            sl.setContentsMargins(10, 5, 10, 5)
            sl.setSpacing(6)
            sk = QLabel(s_cap.rstrip(":："))
            sk.setStyleSheet("font-size: 12px; font-weight: 600; color: #9aa4b8; border: none; background: transparent;")
            sv = QLabel("—")
            sv.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            sv.setStyleSheet(f"font-size: 13px; font-weight: bold; color: {self._accent}; border: none; background: transparent;")
            sl.addWidget(sk)
            sl.addStretch(1)
            sl.addWidget(sv)
            stats_row.addWidget(s_box, 1)
            self._detail_meta_vals[s_key] = sv
        pill_btn_ss = (
            "QPushButton { background-color: #181d2a; color: #eef1f7; "
            "border: 1px solid #475569; border-radius: 7px; "
            "padding: 3px 11px; font-size: 12px; font-weight: bold; outline: none; } "
            f"QPushButton:hover:enabled {{ border: 1px solid {self._accent}; color: #ffffff; }} "
            'QPushButton[navActive="true"]:enabled { border: 2px solid #ffffff; } '
            "QPushButton:disabled { background-color: #131722; color: #566074; "
            "border: 1px solid #2b3344; }"
        )
        self.detail_reset_stats_btn = QPushButton(t("btn_reset"))
        self.detail_reset_stats_btn.setFocusPolicy(Qt.NoFocus)
        self.detail_reset_stats_btn.setFixedHeight(26)
        self.detail_reset_stats_btn.setStyleSheet(pill_btn_ss)
        self.detail_reset_stats_btn.setEnabled(False)
        self.detail_reset_stats_btn.clicked.connect(self._reset_detail_play_stats)
        stats_row.addWidget(self.detail_reset_stats_btn, 0, Qt.AlignVCenter)
        mc_lay.addLayout(stats_row)

        ra_box = QFrame()
        ra_box.setStyleSheet(
            "QFrame { background-color: rgba(16, 20, 30, 160); "
            "border: 1px solid rgba(255, 255, 255, 18); border-radius: 8px; }"
        )
        ra_lay = QHBoxLayout(ra_box)
        ra_lay.setContentsMargins(10, 5, 10, 5)
        ra_lay.setSpacing(8)
        ra_sk = QLabel(t("ra_title"))
        ra_sk.setStyleSheet("font-size: 12px; font-weight: 600; color: #9aa4b8; border: none; background: transparent;")
        ra_sv = QLabel("—")
        ra_sv.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        ra_sv.setStyleSheet(f"font-size: 13px; font-weight: bold; color: {self._accent}; border: none; background: transparent;")
        self._detail_meta_vals["ra"] = ra_sv

        self.detail_ra_sync_btn = QPushButton(t("ra_sync"))
        self.detail_ra_sync_btn.setFocusPolicy(Qt.NoFocus)
        self.detail_ra_sync_btn.setCursor(Qt.PointingHandCursor)
        self.detail_ra_sync_btn.setFixedHeight(26)
        self.detail_ra_sync_btn.setStyleSheet(pill_btn_ss)
        self.detail_ra_sync_btn.clicked.connect(self._sync_detail_ra)

        self.detail_ra_view_btn = QPushButton(t("ra_view"))
        self.detail_ra_view_btn.setFocusPolicy(Qt.NoFocus)
        self.detail_ra_view_btn.setFixedHeight(26)
        self.detail_ra_view_btn.setStyleSheet(pill_btn_ss)
        self.detail_ra_view_btn.setEnabled(False)
        self.detail_ra_view_btn.clicked.connect(self._view_detail_ra)

        ra_lay.addWidget(ra_sk)
        ra_lay.addStretch(1)
        ra_lay.addWidget(ra_sv)
        ra_lay.addWidget(self.detail_ra_sync_btn)
        ra_lay.addWidget(self.detail_ra_view_btn)
        mc_lay.addWidget(ra_box)
        dl_lay.addWidget(meta_card)

        desc_hdr_row = QHBoxLayout()
        desc_hdr_row.setContentsMargins(0, 0, 0, 0)
        desc_hdr_row.setSpacing(8)
        desc_hdr = QLabel(t("bs_desc_hdr"))
        desc_hdr.setStyleSheet("font-size: 12px; font-weight: bold; letter-spacing: 1px; color: #9aa4b8; border: none; background: transparent;")
        self.detail_translate_btn = QPushButton(t("btn_translate"))
        self.detail_translate_btn.setFocusPolicy(Qt.NoFocus)
        self.detail_translate_btn.setFixedHeight(28)
        self.detail_translate_btn.setStyleSheet(pill_btn_ss)
        self.detail_translate_btn.setEnabled(False)
        self.detail_translate_btn.clicked.connect(self._toggle_or_translate_desc)
        desc_hdr_row.addWidget(desc_hdr)
        desc_hdr_row.addStretch(1)
        desc_hdr_row.addWidget(self.detail_translate_btn)
        dl_lay.addLayout(desc_hdr_row)

        self.detail_desc_scroll = QScrollArea()
        self.detail_desc_scroll.setWidgetResizable(True)
        self.detail_desc_scroll.setFrameShape(QFrame.NoFrame)
        self.detail_desc_scroll.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; border: none; }")
        self.detail_desc_lbl = QLabel("")
        self.detail_desc_lbl.setWordWrap(True)
        self.detail_desc_lbl.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.detail_desc_lbl.setStyleSheet("font-size: 16px; line-height: 1.5; color: #e2e8f0; border: none; background: transparent;")
        self.detail_desc_scroll.setWidget(self.detail_desc_lbl)
        dl_lay.addWidget(self.detail_desc_scroll, 1)

        self.detail_play_btn = QPushButton(t("bs_btn_play"))
        self.detail_play_btn.setFocusPolicy(Qt.NoFocus)
        self.detail_play_btn.setCursor(Qt.PointingHandCursor)
        self.detail_play_btn.setMinimumHeight(74)
        self.detail_play_btn.setStyleSheet(
            f"QPushButton {{ background-color: {self._accent}; color: #111318; "
            "border: 3px solid transparent; border-radius: 14px; font-size: 24px; font-weight: 900; letter-spacing: 1px; } "
            "QPushButton:hover { background-color: #ff9f3f; } "
            'QPushButton[navActive="true"] { border: 3px solid #ffffff; } '
            "QPushButton:pressed { padding-top: 4px; }"
        )
        self.detail_play_btn.clicked.connect(self._launch_current_game)
        dl_lay.addWidget(self.detail_play_btn)

        det_lay.addWidget(det_left, 54)

        # Colonna Destra: Logo in alto + Foto Gameplay scorribili sotto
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
        dlf_lay.setContentsMargins(12, 12, 12, 12)
        self.detail_logo_lbl = QLabel("")
        self.detail_logo_lbl.setAlignment(Qt.AlignCenter)
        self.detail_logo_lbl.setMinimumHeight(140)
        self.detail_logo_lbl.setStyleSheet("background: transparent; border: none; color: #8f99ad; font-size: 14px;")
        dlf_lay.addWidget(self.detail_logo_lbl, 1)
        dr_lay.addWidget(self.detail_logo_frame, 38)

        self.detail_photo_frame = QFrame()
        self.detail_photo_frame.setStyleSheet(
            "QFrame { background-color: rgba(14, 18, 28, 195); "
            "border: 1px solid rgba(255, 255, 255, 30); border-radius: 14px; }"
        )
        dpf_lay = QVBoxLayout(self.detail_photo_frame)
        dpf_lay.setContentsMargins(10, 10, 10, 10)
        self.detail_photo_lbl = QLabel(t("bs_no_gameplay"))
        self.detail_photo_lbl.setAlignment(Qt.AlignCenter)
        self.detail_photo_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.detail_photo_lbl.setMinimumHeight(180)
        self.detail_photo_lbl.setStyleSheet("background: transparent; border: none; color: #8f99ad; font-size: 14px;")
        self.detail_photo_lbl.installEventFilter(self)
        self.detail_video = VideoPreviewWidget(self.detail_photo_lbl, debounce_ms=3000, show_overlay_mute=False)
        self.detail_video.playing_changed.connect(self._on_detail_video_playing_changed)
        self.detail_video.failed.connect(self._on_detail_video_failed)
        self._detail_showing_video = False
        dpf_lay.addWidget(self.detail_photo_lbl, 1)

        nav_wrap = QWidget()
        nav_wrap.setFixedHeight(38)
        nav_wrap.setStyleSheet("background: transparent; border: none;")
        nav_row = QHBoxLayout(nav_wrap)
        nav_row.setContentsMargins(4, 5, 4, 5)
        nav_row.setSpacing(8)
        _media_tab_css = (
            "QPushButton { background-color: #181b23; color: #eef1f7; "
            "border: 2px solid #3c4354; border-radius: 10px; font-size: 12px; font-weight: 600; padding: 0px 12px; } "
            f"QPushButton:hover {{ border: 2px solid {self._accent}; }} "
            f"QPushButton:checked {{ background-color: rgba(245, 138, 31, 0.22); color: {self._accent}; border: 2px solid {self._accent}; }} "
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

        self.detail_video_btn = QPushButton(t("mf_video"))
        self.detail_video_btn.setFixedHeight(28)
        self.detail_video_btn.setIcon(self._detail_play_icon_idle)
        self.detail_video_btn.setIconSize(QSize(13, 13))
        self.detail_video_btn.setCheckable(True)
        self.detail_video_btn.setFocusPolicy(Qt.NoFocus)
        self.detail_video_btn.setCursor(Qt.PointingHandCursor)
        self.detail_video_btn.setStyleSheet(_media_tab_css)
        self.detail_video_btn.clicked.connect(lambda: self._select_detail_media_tab(video=True))
        self.detail_video_btn.setVisible(False)

        self.detail_mute_btn = _CirclePlusButton(self.detail_photo_frame, symbol="mute", size=28)
        self.detail_mute_btn.accent_color = self._accent
        self.detail_mute_btn.setToolTip(t("video_unmute_tip"))
        self.detail_mute_btn.clicked.connect(self._toggle_detail_mute)
        self.detail_mute_btn.setVisible(False)

        self.detail_prev_btn = _CirclePlusButton(self.detail_photo_frame, symbol="left", size=28)
        self.detail_prev_btn.accent_color = self._accent
        self.detail_prev_btn.clicked.connect(lambda: self._step_detail_photo(-1))
        self.detail_prev_btn.setVisible(False)

        self.detail_images_btn = QPushButton(t("media_images_btn"))
        self.detail_images_btn.setFixedHeight(28)
        self.detail_images_btn.setCheckable(True)
        self.detail_images_btn.setFocusPolicy(Qt.NoFocus)
        self.detail_images_btn.setCursor(Qt.PointingHandCursor)
        self.detail_images_btn.setStyleSheet(_media_tab_css)
        self.detail_images_btn.clicked.connect(lambda: self._select_detail_media_tab(video=False))
        self.detail_images_btn.setVisible(False)

        self.detail_next_btn = _CirclePlusButton(self.detail_photo_frame, symbol="right", size=28)
        self.detail_next_btn.accent_color = self._accent
        self.detail_next_btn.clicked.connect(lambda: self._step_detail_photo(1))
        self.detail_next_btn.setVisible(False)

        nav_row.addStretch(1)
        nav_row.addWidget(self.detail_video_btn, 0, Qt.AlignVCenter)
        nav_row.addWidget(self.detail_mute_btn, 0, Qt.AlignVCenter)
        nav_row.addWidget(self.detail_prev_btn, 0, Qt.AlignVCenter)
        nav_row.addWidget(self.detail_images_btn, 0, Qt.AlignVCenter)
        nav_row.addWidget(self.detail_next_btn, 0, Qt.AlignVCenter)
        nav_row.addStretch(1)
        dpf_lay.addWidget(nav_wrap)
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
            ],
            framed=True,
            font_size=15,
            icon_size=28,
        )
        self.hints_lbl = _build_hints_bar(
            [
                (None, t("bs_hint_move"), None),
                ("a", t("bs_hint_select_play"), lambda: self._on_pad_action("a")),
                ("b", t("bs_hint_back_exit"), lambda: self._on_pad_action("b")),
                ("y", t("bs_hint_search"), lambda: self._on_pad_action("y")),
                ("x", t("bs_hint_fav"), lambda: self._on_pad_action("x")),
                (None, "LB/RB Zoom", None),
            ],
            framed=True,
            font_size=15,
            icon_size=28,
        )
        self.hints_lbl.setVisible(False)
        root.addWidget(self.hints_main_lbl)
        root.addWidget(self.hints_lbl)

        def _on_stack_page_changed(idx: int) -> None:
            self.zoom_pill.setVisible(idx == 1)
            self.hints_main_lbl.setVisible(idx == 0)
            self.hints_lbl.setVisible(idx != 0)

        self.stack.currentChanged.connect(_on_stack_page_changed)

    def _load_platforms(self) -> None:
        self._platforms.clear()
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
        self.stack.setCurrentIndex(0)
        self.plat_list.setFocus()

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
        self.stack.setCurrentIndex(1)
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
        self.stack.setCurrentIndex(0)
        self.plat_list.setFocus()
        self._set_dynamic_bg("")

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
        vw = self.game_grid.viewport().width() - 4
        if vw < 240:
            return
        spacing = 14
        min_cols = 3
        max_cols = max(min_cols, (vw + spacing) // (110 + spacing))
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
        if hasattr(self, "zoom_bar") and hasattr(self, "zoom_val_lbl"):
            span = max(1, max_cols - min_cols)
            pct = round((max_cols - cols) * 100 / span)
            self.zoom_bar.setValue(pct)
            self.zoom_val_lbl.setText(str(cols))

    def _zoom_grid(self, delta_cols: int) -> None:
        if not hasattr(self, "game_grid"):
            return
        vw = self.game_grid.viewport().width() - 4
        if vw < 240:
            return
        spacing = 14
        min_cols = 3
        max_cols = max(min_cols, (vw + spacing) // (110 + spacing))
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
        self.detail_meta_lbl.setText("")
        self.detail_meta_lbl.setVisible(False)
        plat = self.db.get_platform(g["platform_id"])

        rating_txt = "—"
        if g["rating"]:
            stars = int(round(float(g["rating"])))
            rating_txt = f"{'★' * stars}{'☆' * (5 - stars)} ({g['rating']:.1f}/5)"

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
        ra_tot = int(g["ra_achievements_total"] or 0) if "ra_achievements_total" in g.keys() else 0
        ra_unl = int(g["ra_achievements_unlocked"] or 0) if "ra_achievements_unlocked" in g.keys() else 0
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
        self.detail_ra_sync_btn.setEnabled(True)
        self.detail_ra_sync_btn.setCursor(Qt.PointingHandCursor)
        self.detail_ra_view_btn.setEnabled(ra_tot > 0)
        self.detail_ra_view_btn.setCursor(Qt.PointingHandCursor if ra_tot > 0 else Qt.ArrowCursor)
        self.detail_desc_lbl.setText(desc or t("no_desc"))
        self.detail_desc_scroll.verticalScrollBar().setValue(0)
        self._set_detail_nav_btn(self.detail_play_btn)

        # Logo in alto a destra (logo_path, fallback boxart_path)
        self._detail_logo_pm = None
        for rel in (g["logo_path"], g["boxart_path"]):
            if rel:
                p = self.db.resolve(rel)
                if p and os.path.isfile(p):
                    pm = QPixmap(p)
                    if not pm.isNull():
                        self._detail_logo_pm = pm
                        break

        # Foto gameplay scorribili sotto (screenshot_path + extra_screenshots)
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
        self.stack.setCurrentIndex(2)
        QTimer.singleShot(0, self._update_detail_photo)
        if self._detail_has_video:
            self.detail_video.schedule_play(
                eff_local, eff_url, eff_mode, immediate=(len(self._detail_photos) == 0)
            )

    def _detail_nav_rows(self) -> list[list[QPushButton]]:
        rows: list[list[QPushButton]] = []
        if self.detail_reset_stats_btn.isEnabled():
            rows.append([self.detail_reset_stats_btn])
        ra_row = [b for b in (self.detail_ra_sync_btn, self.detail_ra_view_btn) if b.isEnabled()]
        if ra_row:
            rows.append(ra_row)
        if self.detail_translate_btn.isEnabled():
            rows.append([self.detail_translate_btn])
        rows.append([self.detail_play_btn])
        media_row = [
            b for b in (
                self.detail_video_btn,
                self.detail_mute_btn,
                self.detail_prev_btn,
                self.detail_images_btn,
                self.detail_next_btn,
            )
            if b.isVisible() and b.isEnabled()
        ]
        if media_row:
            rows.append(media_row)
        return rows

    def _set_detail_nav_btn(self, btn: Optional[QPushButton]) -> None:
        self._detail_nav_btn = btn
        all_btns = (
            self.detail_reset_stats_btn,
            self.detail_ra_sync_btn,
            self.detail_ra_view_btn,
            self.detail_translate_btn,
            self.detail_play_btn,
            self.detail_video_btn,
            self.detail_mute_btn,
            self.detail_prev_btn,
            self.detail_images_btn,
            self.detail_next_btn,
        )
        for b in all_btns:
            b.setProperty("navActive", b is btn)
            b.style().unpolish(b)
            b.style().polish(b)
            b.update()
        vid_active = bool(self._detail_has_video) and self._detail_showing_video
        if btn is self.detail_video_btn:
            self.detail_video_btn.setIcon(self._detail_play_icon_dark)
        else:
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

        if direction in ("left", "right"):
            row = rows[r_idx]
            is_media_row = bool(row) and row[0] in (
                self.detail_video_btn,
                self.detail_mute_btn,
                self.detail_prev_btn,
                self.detail_images_btn,
                self.detail_next_btn,
            )
            if is_media_row:
                if direction == "left":
                    if c_idx > 0:
                        self._set_detail_nav_btn(row[c_idx - 1])
                    else:
                        self._set_detail_nav_btn(self.detail_play_btn)
                elif c_idx < len(row) - 1:
                    self._set_detail_nav_btn(row[c_idx + 1])
            elif len(row) > 1:
                nc = (c_idx + (-1 if direction == "left" else 1)) % len(row)
                self._set_detail_nav_btn(row[nc])
            elif direction == "right" and r_idx < len(rows) - 1:
                # Da GIOCA / Traduci (colonna sinistra) salta alla barra media (colonna destra)
                self._set_detail_nav_btn(rows[-1][0])
            return

        if direction == "up":
            if r_idx > 0:
                nr = r_idx - 1
                nc = min(c_idx, len(rows[nr]) - 1)
                self._set_detail_nav_btn(rows[nr][nc])
            else:
                sb = self.detail_desc_scroll.verticalScrollBar()
                sb.setValue(sb.value() - 64)
        elif direction == "down":
            if r_idx < len(rows) - 1:
                nr = r_idx + 1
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
        gid = self._detail_game_id
        if gid is None:
            return
        keys = self.config.get("api_keys", {}) or {}
        ra_user = (keys.get("ra_username") or "").strip()
        ra_key = (keys.get("ra_api_key") or "").strip()
        if not ra_user or not ra_key:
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
        self.detail_ra_sync_btn.setEnabled(True)
        self.detail_ra_sync_btn.setCursor(Qt.PointingHandCursor)
        if err:
            self.detail_meta_lbl.setText(err)
            self.detail_meta_lbl.setVisible(True)
            return
        if not isinstance(res, dict):
            self.detail_meta_lbl.setText(t("ra_not_found"))
            self.detail_meta_lbl.setVisible(True)
            return
        self._ra_cache[gid] = res
        self.db.update_game(
            gid,
            ra_game_id=res["ra_game_id"],
            ra_achievements_total=res["total"],
            ra_achievements_unlocked=res["unlocked"],
            ra_last_sync=time.strftime("%Y-%m-%d %H:%M:%S"),
        )
        if self._detail_game_id == gid:
            tot = int(res.get("total", 0) or 0)
            unl = int(res.get("unlocked", 0) or 0)
            if tot > 0:
                pct = int(round(100 * unl / tot))
                self._detail_meta_vals["ra"].setText(f"🏆 {t('ra_progress', unlocked=unl, total=tot, pct=pct)}")
            else:
                self._detail_meta_vals["ra"].setText("—")
            self.detail_ra_view_btn.setEnabled(tot > 0)
            self.detail_ra_view_btn.setCursor(Qt.PointingHandCursor if tot > 0 else Qt.ArrowCursor)

    def _view_detail_ra(self) -> None:
        gid = self._detail_game_id
        if gid is None:
            return
        cached = self._ra_cache.get(gid)
        if cached is None:
            self._sync_detail_ra()
            return
        self._poller.set_paused(True)
        try:
            dlg = QDialog(self)
            dlg.setWindowTitle(f"{t('ra_title')} - {cached.get('title', '')}")
            dlg.resize(620, 480)
            dlg.setStyleSheet(
                "QDialog { background-color: #141822; color: #eef1f7; } "
                "QLabel { color: #eef1f7; font-size: 14px; } "
                "QListWidget { background-color: #0e121b; color: #eef1f7; border: 1px solid rgba(255,255,255,28); border-radius: 8px; padding: 6px; font-size: 13px; } "
                "QListWidget::item { padding: 6px; border-bottom: 1px solid rgba(255,255,255,14); } "
                "QPushButton { background-color: #202738; color: #eef1f7; border: 1px solid rgba(255,255,255,35); border-radius: 8px; padding: 8px 18px; font-weight: bold; }"
            )
            lay = QVBoxLayout(dlg)
            tot = cached.get("total", 0)
            unl = cached.get("unlocked", 0)
            pct = int(round(100 * unl / tot)) if tot else 0
            lay.addWidget(QLabel(f"<b>{t('ra_progress', unlocked=unl, total=tot, pct=pct)}</b>"))
            lw = QListWidget(dlg)
            for a in cached.get("achievements", []):
                mark = "✅" if a.get("unlocked") else "🔒"
                pts = a.get("points", 0)
                lw.addItem(QListWidgetItem(f"{mark} {a.get('title', '')} ({pts} pt) — {a.get('description', '')}"))
            lay.addWidget(lw, 1)
            btns = QDialogButtonBox(QDialogButtonBox.Close)
            btns.rejected.connect(dlg.reject)
            btns.accepted.connect(dlg.accept)
            lay.addWidget(btns)
            dlg.exec()
        finally:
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
        if self._detail_logo_pm is not None and not self._detail_logo_pm.isNull():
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

        self.detail_video_btn.setText(t("mf_video"))
        if self._detail_nav_btn is self.detail_video_btn:
            self.detail_video_btn.setIcon(self._detail_play_icon_dark)
        else:
            self.detail_video_btn.setIcon(self._detail_play_icon_active if vid_active else self._detail_play_icon_idle)
        self.detail_video_btn.setVisible(has_vid)
        self.detail_video_btn.setChecked(vid_active)

        cur_img = (self._detail_photo_idx + 1) if n > 0 else 0
        self.detail_images_btn.setText(f"{t('media_images_btn')} {cur_img}/{n}")
        self.detail_images_btn.setVisible(n > 0)
        self.detail_images_btn.setChecked(n > 0 and not vid_active)

        muted = self.detail_video.is_muted()
        self.detail_mute_btn.setSymbol("mute" if muted else "unmute")
        self.detail_mute_btn.setToolTip(t("video_unmute_tip") if muted else t("video_mute_tip"))
        self.detail_mute_btn.setVisible(has_vid)

        multi = n > 1
        self.detail_prev_btn.setVisible(multi)
        self.detail_next_btn.setVisible(multi)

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
            self.detail_photo_lbl.setPixmap(scaled)
        else:
            self.detail_photo_lbl.setPixmap(pm)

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
        self.stack.setCurrentIndex(1)
        self.game_grid.setFocus()

    def _set_dynamic_bg(self, path: str) -> None:
        if not path:
            self._bg_pixmap = None
            self.update()
            return
        pm = self._bg_cache.get(path)
        if pm is None:
            pm = self._blur_fn(path, 38)
            if pm is not None:
                if len(self._bg_cache) > 32:
                    self._bg_cache.pop(next(iter(self._bg_cache)))
                self._bg_cache[path] = pm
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
            self._active_procs.append(res.process)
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

    def _on_pad_nav(self, direction: str) -> None:
        cur = self.stack.currentIndex()
        if cur == 0:
            self._move_view_selection(self.plat_list, direction)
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

    def _on_pad_action(self, act: str) -> None:
        if act in ("start", "back"):
            self.close()
            return
        cur = self.stack.currentIndex()
        if act == "a":
            if cur == 0:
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
            self._open_search_keyboard()

    def _update_clock_and_procs(self) -> None:
        self.clock_lbl.setText(time.strftime("%H:%M"))
        alive = [p for p in self._active_procs if p.poll() is None]
        self._active_procs = alive
        self._poller.set_paused(bool(alive) or not self.isActiveWindow())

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
        painter.fillRect(self.rect(), QColor("#10131a"))
        if self._bg_pixmap is not None and not self._bg_pixmap.isNull():
            painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
            scaled = self._bg_pixmap.scaled(
                self.size(), Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation
            )
            x = (self.width() - scaled.width()) // 2
            y = (self.height() - scaled.height()) // 2
            painter.drawPixmap(x, y, scaled)
            painter.fillRect(self.rect(), QColor(12, 15, 22, 165))
        painter.end()

    def _on_thumb_loaded(self, abs_path: str, width: int, image: QImage) -> None:
        self.thumb_cache.store(abs_path, width, image)
        self.game_grid.viewport().update()

    def closeEvent(self, event) -> None:
        try:
            self.thumb_cache.signals.loaded.disconnect(self._on_thumb_loaded)
        except (TypeError, RuntimeError):
            pass
        self._poller.stop()
        self._clock_timer.stop()
        super().closeEvent(event)
