"""
ui_main.py - Finestra principale di EasyLauncher (PySide6 / Qt6).

Il tema dinamico e i widget riutilizzabili sono definiti in ui/ (theme.py e widgets.py)
e riesportati qui per piena compatibilita' con gli import esistenti.
"""
from __future__ import annotations

import ctypes
import json
import os
import random
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from collections import OrderedDict
from typing import Optional

from PySide6.QtCore import QEvent, QModelIndex, QPointF, QRectF, QSize, Qt, QThread, QThreadPool, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QIcon, QImage, QKeySequence, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMenuBar,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSplitter,
    QStackedWidget,
    QStatusBar,
    QStyle,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from bigscreen import BigScreenWindow
from database import Config, Database, app_root
from dialogs import (
    AppearanceDialog,
    BackupRestoreDialog,
    ChooseFavoriteFolderDialog,
    ask_new_favorite_folder_name,
    EmulatorManagerDialog,
    ExtraScreenshotsDialog,
    GameEditDialog,
    HiddenGamesDialog,
    LayoutLockDialog,
    PlatformDialog,
    PlatformManagerDialog,
    RandomGameDialog,
    RetroAchievementsDialog,
    ScrapeBatchDialog,
    SettingsMenuDialog,
)
from dialogs.media_helpers import ask_yes_no, make_android_export_icon
from i18n import LANGUAGES, get_lang, set_lang, t
from launcher import launch_game
from scrapers import RetroAchievementsClient
from ui.theme import _contrast_on_accent, apply_app_theme, apply_window_titlebar, build_qss
from ui.video_preview import VideoPreviewWidget
from ui.widgets import (
    BoxArtDelegate,
    FluidZoomTrack,
    GameListModel,
    PlatformTreeDelegate,
    ROLE_BOXART,
    ROLE_FAVORITE,
    ROLE_GAME_ID,
    ROLE_META,
    ROLE_SECTION,
    StepZoomTrack,
    ThumbnailCache,
    _BgSectionWidget,
    _CirclePlusButton,
    _FramelessResizeFilter,
    _GripSplitter,
    _PlatformTree,
    _RomDropGrid,
    _TopBarFadeOverlay,
    _TranslateSignals,
    _TranslateTask,
    _UnifiedTitleBar,
    _is_text_in_lang,
    _make_blurred_backdrop,
    _title_section_letter,
    make_new_folder_icon,
    make_star_icon,
    make_console_mode_icon,
    make_white_gamepad_icon,
)


from ui.main_actions_mixin import MainActionsMixin, _RASyncWorker
from ui.main_appearance_mixin import MainAppearanceMixin
from ui.main_media_mixin import MainMediaMixin




class MainWindow(MainMediaMixin, MainActionsMixin, MainAppearanceMixin, QMainWindow):
    def __init__(self, db: Database, config: Config):
        super().__init__()
        self.db = db
        self.config = config
        self._ra_cache: dict[int, dict] = {}
        self._ra_worker: Optional[_RASyncWorker] = None
        self._ra_silent: bool = False
        self._filter_genre: str = ""
        self._filter_year: Optional[int] = None
        self._filter_status: str = "__all__"
        self._filter_genres_avail: list[str] = []
        self._filter_years_avail: list[int] = []
        set_lang(self.config.get("ui_language", self.config.get("metadata_language", "en")))
        self.setProperty("app_root", db.root)
        self.setWindowTitle("EasyLauncher")
        self.setWindowFlags(
            Qt.Window | Qt.FramelessWindowHint | Qt.WindowMinMaxButtonsHint | Qt.WindowSystemMenuHint
        )

        self.current_platform_id: Optional[int] = None
        self.current_game_id: Optional[int] = None
        self._banner_source: Optional[QPixmap] = None
        self._banner_crop: bool = False
        self._preview_source: Optional[QPixmap] = None
        self._preview_shots: list[QPixmap] = []
        self._preview_shot_idx: int = 0
        self._dynamic_bg_path: str = ""
        self._dynamic_bg_radius: int = 0
        self._dynamic_bg_pixmap: Optional[QPixmap] = None
        self._dynamic_blur_cache: OrderedDict[tuple[str, int], QPixmap] = OrderedDict()
        self._dynamic_blur_timer = QTimer(self)
        self._dynamic_blur_timer.setSingleShot(True)
        self._dynamic_blur_timer.setInterval(45)
        self._dynamic_blur_timer.timeout.connect(self._refresh_dynamic_blur)
        self._bg_scrape_worker = None
        self._bg_scrape_last: tuple[int, int, str] = (0, 0, "")
        self._bg_scrape_logs: list[str] = []
        self._bg_scrape_start_ts: float = 0.0

        self.thumb_cache = ThumbnailCache(max_items=2400)
        self.thumb_cache.signals.loaded.connect(self._on_thumb_loaded)
        self._header_logo_cache: dict[str, Optional[QPixmap]] = {}
        self._thumb_repaint_timer = QTimer(self)
        self._thumb_repaint_timer.setSingleShot(True)
        self._thumb_repaint_timer.setInterval(25)
        self._thumb_repaint_timer.timeout.connect(lambda: self.grid.viewport().update())
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(140)
        self._search_timer.timeout.connect(self.reload_games)

        self.model = GameListModel(self.db)
        self.delegate = BoxArtDelegate(self.thumb_cache, self)
        self._translate_signals = _TranslateSignals()
        self._translate_signals.done.connect(self._on_desc_translated)
        self._translate_signals.failed.connect(self._on_desc_translate_failed)
        self._translated_cache: dict[int, tuple[str, str]] = {}
        self._showing_translated = False
        self._active_sessions: list[tuple[int, subprocess.Popen, float]] = []
        self._session_timer = QTimer(self)
        self._session_timer.setInterval(1000)
        self._session_timer.timeout.connect(self._poll_active_sessions)

        self._build_menu()
        self._build_ui()
        self._restore_window_state()
        self._apply_appearance()

        self.reload_platforms()
        self.reload_games()

        app = QApplication.instance()
        if app is not None:
            self._resize_filter = _FramelessResizeFilter(self)
            app.installEventFilter(self._resize_filter)
        QTimer.singleShot(3000, self._check_updates_silent)

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.WindowStateChange and hasattr(self, "_title_bar"):
            self._title_bar.sync_max_icon()
        if event.type() in (QEvent.ActivationChange, QEvent.WindowStateChange) and hasattr(self, "video_preview"):
            if not self.isActiveWindow() or self.isMinimized() or getattr(self, "_bigscreen_win", None) is not None:
                self.video_preview.pause_for_focus()
            else:
                self.video_preview.resume_from_focus()

    # ----- Menu superiore -----
    def _build_menu(self) -> None:
        self._title_bar = _UnifiedTitleBar(self, self.db.root)
        self._title_bar.settings_btn.setToolTip(t("settings_menu_tip"))
        self._title_bar.settings_btn.clicked.connect(self._open_settings_menu)
        mb = self._title_bar.menu_bar

        self.file_m = mb.addMenu(t("menu_file"))
        self.act_new_plat = QAction(t("act_new_plat"), self)
        self.act_new_plat.triggered.connect(self._quick_new_platform)
        self.act_scan_all = QAction(t("act_scan_all"), self)
        self.act_scan_all.triggered.connect(self._scan_all_platforms)
        self.act_quit = QAction(t("act_quit"), self, shortcut=QKeySequence.Quit)
        self.act_quit.triggered.connect(self.close)
        self.file_m.addActions([self.act_new_plat, self.act_scan_all])
        self.file_m.addSeparator()
        acc = self.config.get("accent_color", "#f58a1f") or "#f58a1f"
        self.act_bigscreen = QWidgetAction(self)
        self.act_bigscreen.setShortcut(QKeySequence("F11"))
        self.act_bigscreen.triggered.connect(self._open_bigscreen)
        bs_btn = QPushButton(t("act_bigscreen_menu"))
        self._bs_menu_btn = bs_btn
        bs_btn.setIcon(make_console_mode_icon(acc, 20))
        bs_btn.setIconSize(QSize(20, 20))
        bs_btn.setCursor(Qt.PointingHandCursor)
        bs_btn.setStyleSheet(
            "QPushButton { text-align: left; color: #eef1f7; font-size: 13px; "
            "background: transparent; border: none; border-radius: 4px; padding: 6px 14px 6px 10px; } "
            f"QPushButton:hover {{ background-color: {acc}; color: #10131a; }}"
        )
        bs_btn.clicked.connect(lambda: (self.file_m.close(), self._open_bigscreen()))
        self.act_bigscreen.setDefaultWidget(bs_btn)
        self.file_m.addAction(self.act_bigscreen)

        self.act_start_fullscreen = QWidgetAction(self)
        sf_wrap = QWidget()
        sf_wrap.setStyleSheet(
            "QWidget { background: transparent; border-radius: 4px; } "
            "QWidget:hover { background-color: rgba(245, 138, 31, 45); }"
        )
        sf_lay = QHBoxLayout(sf_wrap)
        sf_lay.setContentsMargins(13, 6, 14, 6)
        sf_lay.setSpacing(8)
        self.start_fullscreen_cb = QCheckBox(t("act_start_fullscreen"))
        self.start_fullscreen_cb.setCursor(Qt.PointingHandCursor)
        self.start_fullscreen_cb.setChecked(bool(self.config.get("start_fullscreen", False)))
        self.start_fullscreen_cb.setStyleSheet(
            "QCheckBox { color: #eef1f7; font-size: 13px; spacing: 11px; background: transparent; } "
            "QCheckBox::indicator { width: 14px; height: 14px; border-radius: 3px; "
            "border: 2px solid #94a3b8; background-color: #141822; } "
            f"QCheckBox::indicator:hover {{ border-color: {acc}; }} "
            f"QCheckBox::indicator:checked {{ background-color: {acc}; border-color: {acc}; }}"
        )
        self.start_fullscreen_cb.toggled.connect(self._toggle_start_fullscreen)
        sf_lay.addWidget(self.start_fullscreen_cb)
        self.act_start_fullscreen.setDefaultWidget(sf_wrap)
        self.file_m.addAction(self.act_start_fullscreen)
        self.file_m.addSeparator()
        self.file_m.addAction(self.act_quit)

        self.tools_m = mb.addMenu(t("menu_tools"))
        self.act_plats = QAction(t("act_plats"), self)
        self.act_plats.triggered.connect(self._open_platforms)
        self.act_scrape = QAction(t("act_scrape"), self)
        self.act_scrape.triggered.connect(self._open_batch_scrape)
        self.act_trophies = QAction(t("act_trophies"), self)
        self.act_trophies.triggered.connect(self._open_retroachievements)
        self.act_hidden_games = QAction(t("act_hidden_games"), self)
        self.act_hidden_games.triggered.connect(self._open_hidden_games)
        self.act_backup = QAction(t("act_backup"), self)
        self.act_backup.triggered.connect(self._open_backup_restore)
        self.act_export_android = QAction(make_android_export_icon(18), t("act_export_android"), self)
        self.act_export_android.triggered.connect(self._open_export_android)
        self.tools_m.addActions([self.act_plats, self.act_scrape, self.act_trophies, self.act_hidden_games])
        self.tools_m.addSeparator()
        self.tools_m.addAction(self.act_backup)
        self.tools_m.addAction(self.act_export_android)

        self.iface_m = mb.addMenu(t("menu_interface"))
        self.lang_m = self.iface_m.addMenu(t("menu_select_language"))
        self._lang_actions: dict[str, QAction] = {}
        cur_lang = get_lang()
        for code, label in LANGUAGES:
            act = QAction(label, self, checkable=True)
            act.setChecked(code == cur_lang)
            act.triggered.connect(lambda _chk=False, c=code: self._set_ui_language(c))
            self.lang_m.addAction(act)
            self._lang_actions[code] = act
        self.iface_m.addSeparator()
        self.act_appearance = QAction(t("act_appearance"), self)
        self.act_appearance.triggered.connect(self._open_appearance)
        self.iface_m.addAction(self.act_appearance)
        self.act_corner_radius = QAction(t("act_corner_radius"), self)
        self.act_corner_radius.triggered.connect(self._open_corner_radius_dialog)
        self.iface_m.addAction(self.act_corner_radius)
        self.act_lock_layout = QAction(t("act_lock_layout"), self)
        self.act_lock_layout.triggered.connect(self._open_lock_layout)
        self.iface_m.addAction(self.act_lock_layout)

        self.info_m = mb.addMenu(t("menu_info"))
        self.act_guide = QAction(t("act_guide"), self)
        self.act_guide.triggered.connect(self._open_user_guide)
        self.info_m.addAction(self.act_guide)
        self.act_version = QAction(t("act_version"), self)
        self.act_version.triggered.connect(self._open_about_dialog)
        self.info_m.addAction(self.act_version)
        self.act_check_updates = QAction(t("act_check_updates"), self)
        self.act_check_updates.triggered.connect(self._check_updates_interactive)
        self.info_m.addAction(self.act_check_updates)

        self.act_github = QAction("GitHub", self)
        self.act_github.setToolTip("https://github.com/matteo0984/EasyLauncher")
        self.act_github.triggered.connect(self._open_github)
        self.info_m.addAction(self.act_github)
        self.addActions([self.act_bigscreen, self.act_quit])

    def _check_updates_silent(self) -> None:
        self._start_update_check(interactive=False)

    def _check_updates_interactive(self) -> None:
        self._start_update_check(interactive=True)

    def _start_update_check(self, interactive: bool) -> None:
        from updater import UpdateCheckWorker

        w = getattr(self, "_upd_check_worker", None)
        if w is not None and w.isRunning():
            return
        self._upd_check_worker = UpdateCheckWorker(self)
        self._upd_check_worker.finished_check.connect(
            lambda info, err: self._on_update_checked(info, err, interactive)
        )
        self._upd_check_worker.start()

    def _on_update_checked(self, info, err: str, interactive: bool) -> None:
        from updater import APP_VERSION, UpdateDialog

        if err:
            if interactive:
                QMessageBox.warning(self, t("upd_title"), t("upd_err", err=err))
            return
        if info:
            UpdateDialog(self, self.db.root, info).exec()
        elif interactive:
            QMessageBox.information(self, t("upd_title"), t("upd_up_to_date", ver=APP_VERSION))

    def _open_settings_menu(self) -> None:
        SettingsMenuDialog(self).exec()

    def _set_ui_language(self, lang: str) -> None:
        code = set_lang(lang)
        self.config.data["ui_language"] = code
        self.config.data["metadata_language"] = code
        self.config.save()
        self._translated_cache.clear()
        self._showing_translated = False
        for c, act in self._lang_actions.items():
            act.setChecked(c == code)
        self._retranslate_ui()
        self.reload_platforms()
        self.reload_games()
        lang_name = dict(LANGUAGES).get(code, code.upper())
        self.statusBar().showMessage(t("lang_changed_status", name=lang_name), 4000)

    def _retranslate_ui(self) -> None:
        self.file_m.setTitle(t("menu_file"))
        self.act_new_plat.setText(t("act_new_plat"))
        self.act_scan_all.setText(t("act_scan_all"))
        self.act_quit.setText(t("act_quit"))

        self.tools_m.setTitle(t("menu_tools"))
        self.act_plats.setText(t("act_plats"))
        self.act_scrape.setText(t("act_scrape"))
        self.act_trophies.setText(t("act_trophies"))
        if hasattr(self, "act_hidden_games"):
            self.act_hidden_games.setText(t("act_hidden_games"))
        self.act_backup.setText(t("act_backup"))
        if hasattr(self, "act_export_android"):
            self.act_export_android.setText(t("act_export_android"))

        self.iface_m.setTitle(t("menu_interface"))
        self.lang_m.setTitle(t("menu_select_language"))
        if hasattr(self, "act_appearance"):
            self.act_appearance.setText(t("act_appearance"))
        if hasattr(self, "act_corner_radius"):
            self.act_corner_radius.setText(t("act_corner_radius"))
        if hasattr(self, "act_lock_layout"):
            self.act_lock_layout.setText(t("act_lock_layout"))
        if hasattr(self, "info_m"):
            self.info_m.setTitle(t("menu_info"))
        if hasattr(self, "act_guide"):
            self.act_guide.setText(t("act_guide"))
        if hasattr(self, "act_version"):
            self.act_version.setText(t("act_version"))
        if hasattr(self, "_bs_menu_btn"):
            self._bs_menu_btn.setText(t("act_bigscreen_menu"))
        if hasattr(self, "start_fullscreen_cb"):
            self.start_fullscreen_cb.setText(t("act_start_fullscreen"))
        if hasattr(self, "_title_bar") and hasattr(self._title_bar, "settings_btn"):
            self._title_bar.settings_btn.setToolTip(t("settings_menu_tip"))
        if hasattr(self, "bigscreen_btn"):
            self.bigscreen_btn.setText(t("bigscreen_btn_text"))
            self.bigscreen_btn.setToolTip(t("bigscreen_btn_tip"))
        if hasattr(self, "list_view_btn"):
            self.list_view_btn.setText(t("view_list_btn"))
            self.list_view_btn.setToolTip(t("view_list_tip"))
        if hasattr(self, "grid_view_btn"):
            self.grid_view_btn.setText(t("view_grid_btn"))
            self.grid_view_btn.setToolTip(t("view_grid_tip"))
        if hasattr(self, "plat_sort_alpha_btn"):
            self.plat_sort_alpha_btn.setText(t("plat_sort_alpha"))
        if hasattr(self, "plat_sort_custom_btn"):
            self.plat_sort_custom_btn.setText(t("plat_sort_custom"))

        if hasattr(self, "search_ed"):
            self.search_ed.setPlaceholderText(t("search_placeholder"))
        if hasattr(self, "fav_filter"):
            self.fav_filter.setText(t("fav_only"))
        if hasattr(self, "sort_cb"):
            prefix = t("sort_label")
            self.sort_cb.setItemText(0, f"{prefix} {t('sort_title')}")
            self.sort_cb.setItemText(1, f"{prefix} {t('sort_year')}")
            self.sort_cb.setItemText(2, f"{prefix} {t('lbl_developer').rstrip(':：')}")
            self.sort_cb.setItemText(3, f"{prefix} {t('sort_played')}")
            self.sort_cb.setItemText(4, f"{prefix} {t('sort_added')}")
        if hasattr(self, "filter_btn"):
            self._update_filter_btn_label()
        if hasattr(self, "random_btn"):
            self.random_btn.setText(t("btn_random_game"))
            self.random_btn.setToolTip(t("btn_random_tip"))
        if hasattr(self, "status_detail_lbl"):
            self.status_detail_lbl.setText(t("lbl_status"))
        if hasattr(self, "status_detail_cb") and self.status_detail_cb.count() >= 5:
            for idx_s, sk in enumerate(("status_none", "status_backlog", "status_playing", "status_completed", "status_dropped")):
                self.status_detail_cb.setItemText(idx_s, t(sk))
        if hasattr(self, "disc_key_lbl"):
            self.disc_key_lbl.setText(t("multidisc_label"))
        if hasattr(self, "ra_key_lbl"):
            self.ra_key_lbl.setText(t("ra_title"))
        if hasattr(self, "ra_sync_btn"):
            self.ra_sync_btn.setText(t("ra_sync"))
        if hasattr(self, "ra_view_btn"):
            self.ra_view_btn.setText(t("ra_view"))
        if hasattr(self, "btn_new_plat"):
            self.btn_new_plat.setToolTip(t("btn_new_plat_tip"))
        if hasattr(self, "btn_scan"):
            self.btn_scan.setText(t("btn_sync"))
            self.btn_scan.setToolTip(t("btn_sync_tip"))
        if hasattr(self, "zoom_lbl"):
            self.zoom_lbl.setText(t("zoom_label"))
        if hasattr(self, "play_btn"):
            self.play_btn.setText(t("btn_play"))
        if hasattr(self, "fav_btn"):
            if self.current_game_id is not None:
                cur_g = self.db.get_game(self.current_game_id)
                self.fav_btn.setText(t("btn_fav_remove") if (cur_g and cur_g["favorite"]) else t("btn_fav"))
            else:
                self.fav_btn.setText(t("btn_fav"))
        if hasattr(self, "edit_btn"):
            self.edit_btn.setText(t("btn_edit_meta"))
        if hasattr(self, "folder_btn"):
            self.folder_btn.setToolTip(t("btn_open_folder_tip"))
        if hasattr(self, "shot_add_btn"):
            self.shot_add_btn.setToolTip(t("shot_add_tip"))
            self._update_shot_nav()
        if hasattr(self, "bg_scrape_details_btn"):
            self.bg_scrape_details_btn.setText(t("bg_scrape_details"))
        if hasattr(self, "bg_scrape_stop_btn"):
            self.bg_scrape_stop_btn.setText(t("bg_scrape_stop"))
        if hasattr(self, "center_title_lbl") and self.current_platform_id is None and getattr(self, "left_stack", None) and self.left_stack.currentIndex() == 0:
            self.center_title_lbl.setText(t("all_platforms"))
        if self.current_game_id is None:
            if hasattr(self, "preview_lbl"):
                self.preview_lbl.setText(t("no_game_title"))
            if hasattr(self, "d_title"):
                self.d_title.setText(t("no_game_selected"))
        if hasattr(self, "_meta_key_labels"):
            key_map = {
                "platform": "lbl_platform",
                "genre": "lbl_genre",
                "year": "lbl_year",
                "developer": "lbl_developer",
                "publisher": "lbl_publisher",
                "players": "lbl_players",
                "rating": "lbl_rating",
                "plays": "lbl_plays",
                "play_time": "lbl_playtime",
            }
            for k, lbl in self._meta_key_labels.items():
                if k in key_map:
                    txt = t(key_map[k])
                    lbl.setText(txt.rstrip(":：") if k in ("plays", "play_time") else txt)
        if hasattr(self, "reset_stats_btn"):
            self.reset_stats_btn.setText(t("btn_reset"))
            self.reset_stats_btn.setToolTip(t("reset_stats_title"))
        if hasattr(self, "left_tab_plat_btn"):
            self.left_tab_plat_btn.setText(t("tab_platforms"))
        if hasattr(self, "left_tab_fav_btn"):
            self.left_tab_fav_btn.setText(f"{t('tab_favorites')} ★")
        if hasattr(self, "fav_new_btn"):
            self.fav_new_btn.setText(t("fav_new_folder"))
        if hasattr(self, "fav_tree"):
            self.reload_favorites()
        if hasattr(self, "detail_tab_details_btn"):
            self.detail_tab_details_btn.setText(t("lbl_details_hdr").title())
        if hasattr(self, "detail_tab_desc_btn"):
            self.detail_tab_desc_btn.setText(t("lbl_desc"))
        if hasattr(self, "desc_hdr"):
            self.desc_hdr.setText(t("lbl_desc").upper())
        if hasattr(self, "translate_btn"):
            self.translate_btn.setText(t("btn_original") if self._showing_translated else t("btn_translate"))
            self.translate_btn.setToolTip(t("btn_translate_tip"))
            if not self._showing_translated and hasattr(self, "d_desc"):
                cur_desc = self.d_desc.text().strip()
                has_real = bool(cur_desc) and cur_desc != t("no_desc")
                self.translate_btn.setEnabled(has_real and not _is_text_in_lang(cur_desc, get_lang()))
        self.statusBar().showMessage(t("portable_status", root=self.db.root))

    # ----- Costruzione interfaccia a 3 colonne -----
    def _build_ui(self) -> None:
        root_w = QWidget()
        self.setCentralWidget(root_w)
        root_lay = QVBoxLayout(root_w)
        root_lay.setContentsMargins(0, 0, 0, 0)
        root_lay.setSpacing(0)
        root_lay.addWidget(self._title_bar)

        # Popola ricerca, ordinamento e zoom nella barra superiore unificata
        self.search_ed = QLineEdit()
        self.search_ed.setPlaceholderText(t("search_placeholder"))
        self.search_ed.setClearButtonEnabled(True)
        self.search_ed.setFixedHeight(32)
        self.search_ed.setMinimumWidth(210)
        self.search_ed.setMaximumWidth(320)
        self.search_ed.textChanged.connect(lambda _: self._search_timer.start())
        self._title_bar._tools_slot.addWidget(self.search_ed)

        self.sort_cb = QComboBox()
        self.sort_cb.setFixedHeight(32)
        self.sort_cb.setStyleSheet("QComboBox { min-width: 0px; padding: 2px 10px 2px 8px; }")
        self.sort_cb.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.sort_cb.addItem(f"{t('sort_label')} {t('sort_title')}", "title")
        self.sort_cb.addItem(f"{t('sort_label')} {t('sort_year')}", "year")
        self.sort_cb.addItem(f"{t('sort_label')} {t('lbl_developer').rstrip(':：')}", "developer")
        self.sort_cb.addItem(f"{t('sort_label')} {t('sort_played')}", "played")
        self.sort_cb.addItem(f"{t('sort_label')} {t('sort_added')}", "added")
        self.sort_cb.currentIndexChanged.connect(lambda _: self.reload_games())
        self._title_bar._tools_slot.addWidget(self.sort_cb)

        self.filter_btn = QPushButton(t("filter_btn"))
        self.filter_btn.setFixedHeight(32)
        self.filter_btn.setStyleSheet("QPushButton { min-width: 0px; padding: 2px 10px; }")
        self.filter_btn.setCursor(Qt.PointingHandCursor)
        self.filter_menu = QMenu(self)
        self.filter_menu.aboutToShow.connect(self._rebuild_filter_menu)
        self.filter_btn.setMenu(self.filter_menu)
        self._title_bar._tools_slot.addWidget(self.filter_btn)

        self.count_lbl = QLabel(t("games_count", n=0))
        self.count_lbl.setObjectName("MutedHint")
        self.count_lbl.setStyleSheet("background: transparent; padding-left: 4px;")
        self.count_lbl.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        self._title_bar._tools_slot.addWidget(self.count_lbl)

        self.zoom_lbl = QLabel(t("zoom_label"))
        self.zoom_lbl.setStyleSheet("background: transparent;")
        self._title_bar._zoom_slot.addWidget(self.zoom_lbl)
        self.zoom_slider = FluidZoomTrack(100, 360, self.config.get("accent_color", "#f58a1f"), self._title_bar)
        self.zoom_slider.valueChanged.connect(self._on_zoom_changed)
        self.zoom_slider.released.connect(self._save_zoom)
        self._title_bar._zoom_slot.addWidget(self.zoom_slider)
        self.grid_zoom_track = StepZoomTrack(self.config.get("accent_color", "#f58a1f"), self._title_bar)
        self.grid_zoom_track.colsChanged.connect(self._on_grid_cols_changed)
        self.grid_zoom_track.released.connect(self._save_zoom)
        self._title_bar._zoom_slot.addWidget(self.grid_zoom_track)

        view_btn_qss = (
            "QPushButton { min-width: 0px; padding: 2px 8px; font-size: 12px; font-weight: 600; "
            "border-radius: 6px; border: 1px solid rgba(255, 255, 255, 0.16); }"
            "QPushButton:hover { border: 1px solid rgba(255, 255, 255, 0.35); }"
            "QPushButton:checked { border: 2px solid #f58a1f; "
            "background-color: rgba(245, 138, 31, 0.14); }"
        )
        self.list_view_btn = QPushButton(t("view_list_btn"))
        self.list_view_btn.setCheckable(True)
        self.list_view_btn.setFixedHeight(28)
        self.list_view_btn.setCursor(Qt.PointingHandCursor)
        self.list_view_btn.setToolTip(t("view_list_tip"))
        self.list_view_btn.setStyleSheet(view_btn_qss)
        self.list_view_btn.clicked.connect(lambda: self._set_view_mode("list"))

        self.grid_view_btn = QPushButton(t("view_grid_btn"))
        self.grid_view_btn.setCheckable(True)
        self.grid_view_btn.setFixedHeight(28)
        self.grid_view_btn.setCursor(Qt.PointingHandCursor)
        self.grid_view_btn.setToolTip(t("view_grid_tip"))
        self.grid_view_btn.setStyleSheet(view_btn_qss)
        self.grid_view_btn.clicked.connect(lambda: self._set_view_mode("grid"))

        self._title_bar._zoom_slot.addSpacing(8)
        self._title_bar._zoom_slot.addWidget(self.list_view_btn)
        self._title_bar._zoom_slot.addSpacing(4)
        self._title_bar._zoom_slot.addWidget(self.grid_view_btn)

        self.bigscreen_btn = QPushButton(t("bigscreen_btn_text"))
        acc_home = self.config.get("accent_color", "#f58a1f") or "#f58a1f"
        self.bigscreen_btn.setIcon(make_console_mode_icon(acc_home, 20))
        self.bigscreen_btn.setIconSize(QSize(20, 20))
        self.bigscreen_btn.setFixedHeight(28)
        self.bigscreen_btn.setCursor(Qt.PointingHandCursor)
        self.bigscreen_btn.setToolTip(t("bigscreen_btn_tip"))
        self.bigscreen_btn.setStyleSheet("QPushButton { min-width: 0px; padding: 2px 8px; }")
        self.bigscreen_btn.clicked.connect(self._open_bigscreen)
        self._title_bar._zoom_slot.addSpacing(4)
        self._title_bar._zoom_slot.addWidget(self.bigscreen_btn)

        self.random_btn = QPushButton(t("btn_random_game"))
        self.random_btn.setFixedHeight(28)
        self.random_btn.setStyleSheet("QPushButton { min-width: 0px; padding: 2px 8px; }")
        self.random_btn.setToolTip(t("btn_random_tip"))
        self.random_btn.setCursor(Qt.PointingHandCursor)
        self.random_btn.clicked.connect(self._pick_random_game)
        self._title_bar._zoom_slot.addSpacing(4)
        self._title_bar._zoom_slot.addWidget(self.random_btn)

        # Splitter orizzontale a 3 colonne
        self.main_splitter = _GripSplitter(Qt.Horizontal)

        # 1) Colonna Sinistra: Schede Piattaforme / Preferiti
        self.current_fav_folder_id: Optional[int] = None
        self.left_w = _BgSectionWidget()
        self.left_w.setObjectName("LeftPanel")
        left_lay = QVBoxLayout(self.left_w)
        left_lay.setContentsMargins(0, 8, 0, 0)
        left_lay.setSpacing(6)

        left_tab_row = QHBoxLayout()
        left_tab_row.setContentsMargins(8, 2, 8, 2)
        left_tab_row.setSpacing(8)
        self.left_tab_plat_btn = QPushButton(t("tab_platforms"))
        self.left_tab_plat_btn.setObjectName("LeftTabBtn")
        self.left_tab_plat_btn.setCheckable(True)
        self.left_tab_plat_btn.setChecked(True)
        self.left_tab_plat_btn.setCursor(Qt.PointingHandCursor)
        self.left_tab_fav_btn = QPushButton(f"{t('tab_favorites')} ★")
        self.left_tab_fav_btn.setObjectName("LeftTabBtn")
        self.left_tab_fav_btn.setCheckable(True)
        self.left_tab_fav_btn.setCursor(Qt.PointingHandCursor)
        self._left_tab_group = QButtonGroup(self)
        self._left_tab_group.setExclusive(True)
        self._left_tab_group.addButton(self.left_tab_plat_btn, 0)
        self._left_tab_group.addButton(self.left_tab_fav_btn, 1)
        left_tab_row.addWidget(self.left_tab_plat_btn, 1)
        left_tab_row.addWidget(self.left_tab_fav_btn, 1)
        left_lay.addLayout(left_tab_row)

        self.left_stack = QStackedWidget()
        self.left_stack.setObjectName("LeftStack")
        self.left_stack.setAutoFillBackground(False)

        self.tree = _PlatformTree()
        self.tree.setHeaderHidden(True)
        self.tree.setIndentation(26)
        self.tree.setExpandsOnDoubleClick(True)
        self.tree.setIconSize(QSize(36, 36))
        self.tree_delegate = PlatformTreeDelegate(self.tree)
        self.tree.setItemDelegate(self.tree_delegate)
        self.tree.setMouseTracking(True)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.currentItemChanged.connect(self._on_tree_selected)
        self.tree.customContextMenuRequested.connect(self._on_tree_context)
        self.tree.platforms_reordered.connect(self._on_platforms_reordered)

        plat_page = QWidget()
        plat_page.setObjectName("LeftPlatPage")
        plat_lay = QVBoxLayout(plat_page)
        plat_lay.setContentsMargins(0, 0, 0, 0)
        plat_lay.setSpacing(4)
        plat_lay.addWidget(self.tree, 1)

        plat_sort_row = QHBoxLayout()
        plat_sort_row.setContentsMargins(8, 2, 8, 8)
        plat_sort_row.setSpacing(6)
        sort_btn_qss = (
            "QPushButton { padding: 4px 6px; font-size: 11px; font-weight: 600; "
            "border-radius: 6px; border: 1px solid rgba(255, 255, 255, 0.16); }"
            "QPushButton:hover { border: 1px solid rgba(255, 255, 255, 0.35); }"
            "QPushButton:checked { border: 2px solid #f58a1f; "
            "background-color: rgba(245, 138, 31, 0.14); }"
        )
        self.plat_sort_alpha_btn = QPushButton(t("plat_sort_alpha"))
        self.plat_sort_alpha_btn.setCheckable(True)
        self.plat_sort_alpha_btn.setCursor(Qt.PointingHandCursor)
        self.plat_sort_alpha_btn.setStyleSheet(sort_btn_qss)
        self.plat_sort_custom_btn = QPushButton(t("plat_sort_custom"))
        self.plat_sort_custom_btn.setCheckable(True)
        self.plat_sort_custom_btn.setCursor(Qt.PointingHandCursor)
        self.plat_sort_custom_btn.setStyleSheet(sort_btn_qss)
        self._plat_sort_group = QButtonGroup(self)
        self._plat_sort_group.setExclusive(True)
        self._plat_sort_group.addButton(self.plat_sort_alpha_btn, 0)
        self._plat_sort_group.addButton(self.plat_sort_custom_btn, 1)
        self.plat_sort_alpha_btn.clicked.connect(lambda: self._set_platform_sort_mode("alpha"))
        self.plat_sort_custom_btn.clicked.connect(lambda: self._set_platform_sort_mode("custom"))
        plat_sort_row.addWidget(self.plat_sort_alpha_btn, 1)
        plat_sort_row.addWidget(self.plat_sort_custom_btn, 1)
        plat_lay.addLayout(plat_sort_row)

        self.left_stack.addWidget(plat_page)
        self._sync_platform_sort_ui()

        fav_page = QWidget()
        fav_page.setObjectName("LeftFavPage")
        fav_lay = QVBoxLayout(fav_page)
        fav_lay.setContentsMargins(6, 8, 6, 4)
        fav_lay.setSpacing(6)
        self.fav_new_btn = QPushButton(t("fav_new_folder"))
        self.fav_new_btn.setIcon(make_new_folder_icon("#f58a1f", 16))
        self.fav_new_btn.setIconSize(QSize(16, 16))
        self.fav_new_btn.setStyleSheet("padding: 5px 8px;")
        self.fav_new_btn.clicked.connect(self._create_favorite_folder)
        fav_lay.addWidget(self.fav_new_btn)

        self.fav_tree = QTreeWidget()
        self.fav_tree.setHeaderHidden(True)
        self.fav_tree.setIndentation(16)
        self.fav_tree.setIconSize(QSize(36, 36))
        self.fav_tree.setItemDelegate(self.tree_delegate)
        self.fav_tree.setMouseTracking(True)
        self.fav_tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.fav_tree.currentItemChanged.connect(self._on_fav_tree_selected)
        self.fav_tree.customContextMenuRequested.connect(self._on_fav_tree_context)
        fav_lay.addWidget(self.fav_tree, 1)
        self.left_stack.addWidget(fav_page)

        def _on_left_tab_clicked(idx: int) -> None:
            self.left_stack.setCurrentIndex(idx)
            self.reload_games()

        self._left_tab_group.idClicked.connect(_on_left_tab_clicked)
        left_lay.addWidget(self.left_stack, 1)
        self.main_splitter.addWidget(self.left_w)

        # 2) Colonna Centrale: Griglia Copertine + barra inferiore con Zoom
        self.center_w = _BgSectionWidget()
        center_lay = QVBoxLayout(self.center_w)
        center_lay.setContentsMargins(0, 0, 0, 0)
        center_lay.setSpacing(0)

        self.header_bar = QWidget()
        self.header_bar.setObjectName("CenterHeaderBar")
        header_lay = QHBoxLayout(self.header_bar)
        header_lay.setContentsMargins(12, 8, 12, 6)
        header_lay.setSpacing(12)
        self.center_header = QLabel("")
        self.center_header.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.center_header.setVisible(False)
        self.center_title_lbl = QLabel(t("all_platforms"))
        self.center_title_lbl.setObjectName("HeaderTitle")
        self.center_title_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        header_lay.addWidget(self.center_header, 0, Qt.AlignLeft | Qt.AlignVCenter)
        header_lay.addStretch(1)
        header_lay.addWidget(self.center_title_lbl, 0, Qt.AlignRight | Qt.AlignVCenter)
        center_lay.addWidget(self.header_bar)

        self.alpha_bar = QWidget()
        self.alpha_bar.setObjectName("AlphaBar")
        self.alpha_bar.setStyleSheet("QWidget#AlphaBar { background: transparent; }")
        alpha_wrap_lay = QHBoxLayout(self.alpha_bar)
        alpha_wrap_lay.setContentsMargins(8, 2, 8, 4)
        alpha_wrap_lay.setSpacing(0)

        alpha_pill = QFrame()
        alpha_pill.setObjectName("AlphaPill")
        alpha_pill.setAttribute(Qt.WA_StyledBackground, True)
        alpha_pill.setStyleSheet(
            "QFrame#AlphaPill { background-color: #1e2330; "
            "border: 1px solid #2d3446; border-radius: 8px; }"
        )
        alpha_lay = QHBoxLayout(alpha_pill)
        alpha_lay.setContentsMargins(6, 3, 6, 3)
        alpha_lay.setSpacing(3)
        self._alpha_buttons: dict[str, QPushButton] = {}
        alpha_btn_qss = (
            "QPushButton { padding: 0px; font-size: 14px; font-weight: 700; "
            "border-radius: 5px; border: 1px solid transparent; background: transparent; }"
            "QPushButton:hover:enabled { background-color: rgba(255, 255, 255, 0.14); color: #ffffff; }"
            "QPushButton:pressed:enabled { background-color: rgba(245, 138, 31, 0.30); }"
            "QPushButton:disabled { color: rgba(148, 163, 184, 0.28); }"
        )
        for ch in ["#"] + [chr(c) for c in range(ord("A"), ord("Z") + 1)]:
            btn = QPushButton(ch)
            btn.setFixedHeight(28)
            btn.setMinimumWidth(20)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setStyleSheet(alpha_btn_qss)
            btn.clicked.connect(lambda _checked=False, letter=ch: self._jump_to_letter(letter))
            alpha_lay.addWidget(btn, 1)
            self._alpha_buttons[ch] = btn
        alpha_wrap_lay.addWidget(alpha_pill)
        center_lay.addWidget(self.alpha_bar)

        self.setAcceptDrops(True)
        self.grid = _RomDropGrid(self._valid_dropped_roms, self._on_roms_dropped)
        self.grid.setViewMode(QListView.IconMode)
        self.grid.setResizeMode(QListView.Adjust)
        self.grid.setMovement(QListView.Static)
        self.grid.setUniformItemSizes(True)
        self.grid.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.grid.verticalScrollBar().setSingleStep(36)
        self.grid.setSpacing(6)
        self.grid.setMouseTracking(True)
        self.grid.setSelectionMode(QAbstractItemView.SingleSelection)
        self.grid.setContextMenuPolicy(Qt.CustomContextMenu)
        self.grid.setModel(self.model)
        self.grid.setItemDelegate(self.delegate)
        self.grid.selectionModel().currentChanged.connect(self._on_grid_selected)
        self.grid.doubleClicked.connect(lambda _: self._launch_selected())
        self.grid.activated.connect(lambda _: self._launch_selected())
        self.grid.customContextMenuRequested.connect(self._on_grid_context)
        center_lay.addWidget(self.grid, 1)
        self._set_view_mode(self.config.get("view_mode", "list"))

        self.main_splitter.addWidget(self.center_w)

        # 3) Colonna Destra: Splitter verticale (Locandina/Logo + Gameplay sopra, Dettagli scorrevoli sotto)
        self.right_w = _BgSectionWidget()
        right_lay = QVBoxLayout(self.right_w)
        right_lay.setContentsMargins(0, 0, 0, 0)
        right_lay.setSpacing(0)
        self.right_splitter = _GripSplitter(Qt.Vertical)
        self.right_splitter.setObjectName("RightSplitter")
        right_lay.addWidget(self.right_splitter)

        self.preview_box = QWidget()
        self.preview_box.setObjectName("PreviewBox")
        self.preview_box.setStyleSheet("QWidget#PreviewBox { background-color: #101217; }")
        pv_lay = QVBoxLayout(self.preview_box)
        pv_lay.setContentsMargins(8, 8, 8, 8)
        pv_lay.setSpacing(0)

        self.preview_splitter = _GripSplitter(Qt.Vertical)
        self.banner_lbl = QLabel("")
        self.banner_lbl.setAlignment(Qt.AlignTop | Qt.AlignHCenter)
        self.banner_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.banner_lbl.setMinimumHeight(60)
        self.banner_lbl.setVisible(False)
        self.preview_splitter.addWidget(self.banner_lbl)

        self.preview_lbl = QLabel(t("no_game_title"))
        self.preview_lbl.setAlignment(Qt.AlignCenter)
        self.preview_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.preview_lbl.setMinimumHeight(80)
        self.preview_splitter.addWidget(self.preview_lbl)

        _nav_css = (
            "QPushButton { min-width: 26px; max-width: 26px; min-height: 26px; max-height: 26px; "
            "background-color: rgba(18, 21, 28, 210); color: #eef1f7; "
            "border: 1px solid #3c4354; border-radius: 13px; font-weight: bold; padding: 0px; } "
            "QPushButton:hover { background-color: rgba(245, 138, 31, 220); color: #111318; border-color: #f58a1f; }"
        )
        self.shot_prev_btn = _CirclePlusButton(self.preview_box, symbol="left", size=26)
        self.shot_prev_btn.clicked.connect(lambda: self._step_preview_shot(-1))
        self.shot_prev_btn.setVisible(False)

        self.shot_next_btn = _CirclePlusButton(self.preview_box, symbol="right", size=26)
        self.shot_next_btn.clicked.connect(lambda: self._step_preview_shot(1))
        self.shot_next_btn.setVisible(False)

        _media_tab_css = (
            "QPushButton { min-height: 26px; max-height: 26px; background-color: #181b23; color: #eef1f7; "
            "border: 1px solid #3c4354; border-radius: 9px; font-size: 11px; font-weight: 600; padding: 0px 10px; } "
            "QPushButton:hover { background-color: rgba(255, 255, 255, 0.14); } "
            "QPushButton:checked { background-color: rgba(245, 138, 31, 0.22); color: #f58a1f; border: 1.5px solid #f58a1f; }"
        )

        def _make_play_icon(color_hex: str) -> QIcon:
            pm = QPixmap(14, 14)
            pm.fill(Qt.transparent)
            p = QPainter(pm)
            p.setRenderHint(QPainter.Antialiasing, True)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(color_hex))
            p.drawPolygon([QPointF(3.0, 1.8), QPointF(12.2, 7.0), QPointF(3.0, 12.2)])
            p.end()
            return QIcon(pm)

        self._play_icon_idle = _make_play_icon("#eef1f7")
        self._play_icon_active = _make_play_icon("#f58a1f")

        self.media_video_btn = QPushButton(t("mf_video"))
        self.media_video_btn.setFixedHeight(26)
        self.media_video_btn.setIcon(self._play_icon_idle)
        self.media_video_btn.setIconSize(QSize(13, 13))
        self.media_video_btn.setCheckable(True)
        self.media_video_btn.setFocusPolicy(Qt.NoFocus)
        self.media_video_btn.setCursor(Qt.PointingHandCursor)
        self.media_video_btn.setStyleSheet(_media_tab_css)
        self.media_video_btn.clicked.connect(lambda: self._select_media_tab(video=True))
        self.media_video_btn.setVisible(False)

        self.media_images_btn = QPushButton(t("media_images_btn"))
        self.media_images_btn.setFixedHeight(26)
        self.media_images_btn.setCheckable(True)
        self.media_images_btn.setFocusPolicy(Qt.NoFocus)
        self.media_images_btn.setCursor(Qt.PointingHandCursor)
        self.media_images_btn.setStyleSheet(_media_tab_css)
        self.media_images_btn.clicked.connect(lambda: self._select_media_tab(video=False))
        self.media_images_btn.setVisible(False)

        self.video_mute_btn = _CirclePlusButton(self.preview_box, symbol="mute", size=26)
        self.video_mute_btn.setToolTip(t("video_unmute_tip"))
        self.video_mute_btn.clicked.connect(self._toggle_video_mute)
        self.video_mute_btn.setVisible(False)

        self.shot_add_btn = _CirclePlusButton(self.preview_box)
        self.shot_add_btn.setToolTip(t("shot_add_tip"))
        self.shot_add_btn.clicked.connect(self._open_extra_screenshots_direct)
        self.shot_add_btn.setVisible(False)
        self.video_preview = VideoPreviewWidget(self.preview_lbl, debounce_ms=3000, show_overlay_mute=False)
        self.video_preview.playing_changed.connect(self._on_video_playing_changed)
        self.video_preview.failed.connect(self._on_video_failed)
        self._has_game_video = False
        self._showing_video_tab = False
        self._video_eff_local = ""
        self._video_eff_url = ""
        self._video_eff_mode = "off"

        self.preview_splitter.setStretchFactor(0, 2)
        self.preview_splitter.setStretchFactor(1, 3)
        self.preview_splitter.setSizes([140, 220])
        self.preview_splitter.splitterMoved.connect(self._on_preview_splitter_moved)
        pv_lay.addWidget(self.preview_splitter, 1)

        media_bar = QHBoxLayout()
        media_bar.setContentsMargins(2, 6, 2, 0)
        media_bar.setSpacing(6)
        media_bar.addWidget(self.media_video_btn, 0, Qt.AlignVCenter)
        media_bar.addWidget(self.video_mute_btn, 0, Qt.AlignVCenter)
        media_bar.addWidget(self.shot_prev_btn, 0, Qt.AlignVCenter)
        media_bar.addWidget(self.media_images_btn, 0, Qt.AlignVCenter)
        media_bar.addWidget(self.shot_next_btn, 0, Qt.AlignVCenter)
        media_bar.addStretch(1)
        media_bar.addWidget(self.shot_add_btn, 0, Qt.AlignVCenter)
        pv_lay.addLayout(media_bar)

        self.right_splitter.addWidget(self.preview_box)

        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.detail_inner = QWidget()
        self.detail_inner.setObjectName("DetailInner")
        dl = QVBoxLayout(self.detail_inner)
        dl.setContentsMargins(10, 5, 10, 5)
        dl.setSpacing(4)

        self.d_title = QLabel(t("no_game_selected"))
        self.d_title.setObjectName("DetailGameTitle")
        self.d_title.setWordWrap(True)
        dl.addWidget(self.d_title)

        self.play_btn = QPushButton(t("btn_play"))
        self.play_btn.setObjectName("PlayButton")
        self.play_btn.setMinimumHeight(36)
        self.play_btn.setEnabled(False)
        self.play_btn.clicked.connect(self._launch_selected)
        dl.addWidget(self.play_btn)

        action_row = QHBoxLayout()
        action_row.setSpacing(6)
        self.fav_btn = QPushButton(t("btn_fav"))
        self.fav_btn.setObjectName("DetailActionBtn")
        self.fav_btn.setEnabled(False)
        self.fav_btn.clicked.connect(self._toggle_favorite)
        self.edit_btn = QPushButton(t("btn_edit_meta"))
        self.edit_btn.setObjectName("DetailActionBtn")
        self.edit_btn.setEnabled(False)
        self.edit_btn.clicked.connect(self._edit_selected)
        self.folder_btn = QPushButton()
        self.folder_btn.setObjectName("DetailActionBtn")
        self.folder_btn.setIcon(self.style().standardIcon(QStyle.SP_DirOpenIcon))
        self.folder_btn.setFixedWidth(36)
        self.folder_btn.setToolTip(t("btn_open_folder_tip"))
        self.folder_btn.setEnabled(False)
        self.folder_btn.clicked.connect(self._open_selected_rom_folder)
        action_row.addWidget(self.fav_btn, 1)
        action_row.addWidget(self.edit_btn, 1)
        action_row.addWidget(self.folder_btn)
        dl.addLayout(action_row)

        self._meta_labels: dict[str, QLabel] = {}
        self._meta_key_labels: dict[str, QLabel] = {}

        tab_bar_row = QHBoxLayout()
        tab_bar_row.setContentsMargins(0, 2, 0, 0)
        tab_bar_row.setSpacing(4)
        self.detail_tab_details_btn = QPushButton(t("lbl_details_hdr").title())
        self.detail_tab_details_btn.setObjectName("DetailTabBtn")
        self.detail_tab_details_btn.setCheckable(True)
        self.detail_tab_details_btn.setChecked(True)
        self.detail_tab_details_btn.setCursor(Qt.PointingHandCursor)
        self.detail_tab_desc_btn = QPushButton(t("lbl_desc"))
        self.detail_tab_desc_btn.setObjectName("DetailTabBtn")
        self.detail_tab_desc_btn.setCheckable(True)
        self.detail_tab_desc_btn.setCursor(Qt.PointingHandCursor)
        self._detail_tab_group = QButtonGroup(self)
        self._detail_tab_group.setExclusive(True)
        self._detail_tab_group.addButton(self.detail_tab_details_btn, 0)
        self._detail_tab_group.addButton(self.detail_tab_desc_btn, 1)
        tab_bar_row.addWidget(self.detail_tab_details_btn)
        tab_bar_row.addWidget(self.detail_tab_desc_btn)
        tab_bar_row.addStretch(1)
        dl.addLayout(tab_bar_row)

        self.detail_stack = QStackedWidget()
        self.detail_stack.setObjectName("DetailStack")
        self.detail_stack.setAutoFillBackground(False)
        self._detail_tab_group.idClicked.connect(self.detail_stack.setCurrentIndex)
        self.detail_stack.currentChanged.connect(self._on_detail_tab_changed)

        # Tab 1: Metadati + Statistiche + Stato + RetroAchievements
        tab_details = QWidget()
        tab_details.setObjectName("DetailTabPage")
        td_lay = QVBoxLayout(tab_details)
        td_lay.setContentsMargins(0, 4, 0, 0)
        td_lay.setSpacing(4)

        self.meta_card = QFrame()
        self.meta_card.setObjectName("DetailCard")
        meta_lay = QVBoxLayout(self.meta_card)
        meta_lay.setContentsMargins(10, 4, 10, 4)
        meta_lay.setSpacing(0)
        meta_fields = (
            ("platform", t("lbl_platform")),
            ("genre", t("lbl_genre")),
            ("year", t("lbl_year")),
            ("developer", t("lbl_developer")),
            ("publisher", t("lbl_publisher")),
            ("players", t("lbl_players")),
            ("rating", t("lbl_rating")),
        )
        for row_idx, (key, caption) in enumerate(meta_fields):
            row_f = QFrame()
            row_f.setObjectName("DetailMetaRowLast" if row_idx == len(meta_fields) - 1 else "DetailMetaRow")
            rl = QHBoxLayout(row_f)
            rl.setContentsMargins(0, 2, 0, 2)
            rl.setSpacing(8)
            k_lbl = QLabel(caption)
            k_lbl.setObjectName("DetailMetaKey")
            v_lbl = QLabel("—")
            v_lbl.setObjectName("DetailMetaVal")
            v_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            v_lbl.setWordWrap(True)
            rl.addWidget(k_lbl, 0, Qt.AlignTop)
            rl.addWidget(v_lbl, 1, Qt.AlignTop)
            meta_lay.addWidget(row_f)
            self._meta_labels[key] = v_lbl
            self._meta_key_labels[key] = k_lbl
        td_lay.addWidget(self.meta_card)

        # Scheda unica: Partite + Tempo di gioco + Stato + Multi-disco + RetroAchievements
        self.extra_info_card = QFrame()
        self.extra_info_card.setObjectName("DetailCard")
        extra_lay = QVBoxLayout(self.extra_info_card)
        extra_lay.setContentsMargins(10, 5, 10, 5)
        extra_lay.setSpacing(4)

        stats_cols = QHBoxLayout()
        stats_cols.setContentsMargins(0, 0, 0, 0)
        stats_cols.setSpacing(6)
        for s_key, s_cap in (("plays", t("lbl_plays")), ("play_time", t("lbl_playtime"))):
            box = QFrame()
            box.setObjectName("DetailStatBox")
            bl = QHBoxLayout(box)
            bl.setContentsMargins(6, 2, 6, 2)
            bl.setSpacing(4)
            k_lbl = QLabel(s_cap.rstrip(":："))
            k_lbl.setObjectName("DetailMetaKey")
            v_lbl = QLabel("—")
            v_lbl.setObjectName("DetailStatVal")
            v_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            bl.addWidget(k_lbl)
            bl.addStretch(1)
            bl.addWidget(v_lbl)
            stats_cols.addWidget(box, 1)
            self._meta_key_labels[s_key] = k_lbl
            self._meta_labels[s_key] = v_lbl
        self.reset_stats_btn = QPushButton(t("btn_reset"))
        self.reset_stats_btn.setFixedHeight(22)
        self.reset_stats_btn.setEnabled(False)
        self.reset_stats_btn.setCursor(Qt.PointingHandCursor)
        self.reset_stats_btn.setToolTip(t("reset_stats_title"))
        self.reset_stats_btn.setStyleSheet("QPushButton { font-size: 11px; padding: 0px 8px; min-height: 22px; max-height: 22px; }")
        self.reset_stats_btn.clicked.connect(self._reset_selected_play_stats)
        stats_cols.addWidget(self.reset_stats_btn, 0, Qt.AlignVCenter)
        extra_lay.addLayout(stats_cols)

        st_row = QHBoxLayout()
        st_row.setSpacing(6)
        self.status_detail_lbl = QLabel(t("lbl_status"))
        self.status_detail_lbl.setObjectName("DetailMetaKey")
        self.status_detail_cb = QComboBox()
        self.status_detail_cb.setFixedHeight(24)
        self.status_detail_cb.setStyleSheet("QComboBox { min-width: 0px; padding: 1px 6px; }")
        for code, lbl_k in (
            ("", "status_none"),
            ("backlog", "status_backlog"),
            ("playing", "status_playing"),
            ("completed", "status_completed"),
            ("dropped", "status_dropped"),
        ):
            self.status_detail_cb.addItem(t(lbl_k), code)
        self.status_detail_cb.setEnabled(False)
        self.status_detail_cb.currentIndexChanged.connect(self._on_detail_status_changed)
        st_row.addWidget(self.status_detail_lbl)
        st_row.addStretch(1)
        st_row.addWidget(self.status_detail_cb)
        extra_lay.addLayout(st_row)

        self.disc_row_w = QWidget()
        disc_row = QHBoxLayout(self.disc_row_w)
        disc_row.setContentsMargins(0, 0, 0, 0)
        disc_row.setSpacing(6)
        self.disc_key_lbl = QLabel(t("multidisc_label"))
        self.disc_key_lbl.setObjectName("DetailMetaKey")
        self.disc_cb = QComboBox()
        self.disc_launch_btn = QPushButton("▶")
        self.disc_launch_btn.setObjectName("DetailActionBtn")
        self.disc_launch_btn.setFixedWidth(34)
        self.disc_launch_btn.clicked.connect(
            lambda: self._launch_selected(rom_override_path=self.disc_cb.currentData())
        )
        disc_row.addWidget(self.disc_key_lbl)
        disc_row.addStretch(1)
        disc_row.addWidget(self.disc_cb)
        disc_row.addWidget(self.disc_launch_btn)
        self.disc_row_w.setVisible(False)
        extra_lay.addWidget(self.disc_row_w)

        self.ra_row_w = QWidget()
        ra_row = QHBoxLayout(self.ra_row_w)
        ra_row.setContentsMargins(0, 0, 0, 0)
        ra_row.setSpacing(6)
        self.ra_key_lbl = QLabel(t("ra_title"))
        self.ra_key_lbl.setObjectName("DetailMetaKey")
        self.ra_val_lbl = QLabel("—")
        self.ra_val_lbl.setObjectName("DetailMetaVal")
        self.ra_sync_btn = QPushButton(t("ra_sync"))
        self.ra_sync_btn.setObjectName("DetailActionBtn")
        self.ra_sync_btn.setFixedHeight(24)
        self.ra_sync_btn.setStyleSheet("QPushButton { min-width: 0px; padding: 1px 8px; }")
        self.ra_sync_btn.setEnabled(False)
        self.ra_sync_btn.clicked.connect(self._sync_selected_ra)
        self.ra_view_btn = QPushButton(t("ra_view"))
        self.ra_view_btn.setObjectName("DetailActionBtn")
        self.ra_view_btn.setFixedHeight(24)
        self.ra_view_btn.setStyleSheet("QPushButton { min-width: 0px; padding: 1px 8px; }")
        self.ra_view_btn.setEnabled(False)
        self.ra_view_btn.clicked.connect(self._view_selected_ra)
        ra_row.addWidget(self.ra_key_lbl)
        ra_row.addStretch(1)
        ra_row.addWidget(self.ra_val_lbl)
        ra_row.addWidget(self.ra_sync_btn)
        ra_row.addWidget(self.ra_view_btn)
        self.ra_row_w.setVisible(False)
        extra_lay.addWidget(self.ra_row_w)

        td_lay.addWidget(self.extra_info_card)
        td_lay.addStretch(1)
        self.detail_stack.addWidget(tab_details)

        # Tab 2: Descrizione / Trama completa
        tab_desc = QWidget()
        tab_desc.setObjectName("DetailTabPage")
        tdesc_lay = QVBoxLayout(tab_desc)
        tdesc_lay.setContentsMargins(0, 6, 0, 0)
        tdesc_lay.setSpacing(0)

        self.desc_card = QFrame()
        self.desc_card.setObjectName("DetailCard")
        desc_lay = QVBoxLayout(self.desc_card)
        desc_lay.setContentsMargins(10, 8, 10, 8)
        desc_lay.setSpacing(6)
        desc_row = QHBoxLayout()
        self.desc_hdr = QLabel(t("lbl_desc").upper())
        self.desc_hdr.setObjectName("DetailCardHdr")
        self.translate_btn = QPushButton(t("btn_translate"))
        self.translate_btn.setToolTip(t("btn_translate_tip"))
        self.translate_btn.setStyleSheet(
            "QPushButton { padding: 3px 8px; font-size: 11px; }"
            "QPushButton:disabled { color: #777777; border: 1px solid #444444; background: transparent; }"
        )
        self.translate_btn.setEnabled(False)
        self.translate_btn.clicked.connect(self._toggle_or_translate_desc)
        desc_row.addWidget(self.desc_hdr)
        desc_row.addStretch(1)
        desc_row.addWidget(self.translate_btn)
        desc_lay.addLayout(desc_row)

        desc_scroll = QScrollArea()
        desc_scroll.setWidgetResizable(True)
        desc_scroll.setFrameShape(QFrame.NoFrame)
        desc_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        desc_scroll.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; border: none; }")
        self.d_desc = QLabel(t("no_desc"))
        self.d_desc.setObjectName("DetailDescText")
        self.d_desc.setWordWrap(True)
        self.d_desc.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.d_desc.setTextInteractionFlags(Qt.TextSelectableByMouse)
        desc_scroll.setWidget(self.d_desc)
        desc_lay.addWidget(desc_scroll, 1)
        tdesc_lay.addWidget(self.desc_card, 1)
        self.detail_stack.addWidget(tab_desc)

        dl.addWidget(self.detail_stack, 1)

        self.scroll_area.setWidget(self.detail_inner)
        self._on_detail_tab_changed(self.detail_stack.currentIndex())
        self.right_splitter.addWidget(self.scroll_area)
        self.right_splitter.setSizes([310, 470])
        self.right_splitter.splitterMoved.connect(self._on_right_splitter_moved)

        self.left_w.setMinimumWidth(180)
        self.right_w.setMinimumWidth(260)
        self.main_splitter.addWidget(self.right_w)
        self.main_splitter.setChildrenCollapsible(False)
        self.main_splitter.setStretchFactor(0, 0)
        self.main_splitter.setStretchFactor(1, 1)
        self.main_splitter.setStretchFactor(2, 0)
        self.main_splitter.splitterMoved.connect(self._on_splitter_moved)

        root_lay.addWidget(self.main_splitter, 1)
        self._topbar_fade = _TopBarFadeOverlay(root_w)
        self._title_bar.attach_fade_overlay(self._topbar_fade)
        self._topbar_fade.raise_()

        sb = QStatusBar()
        sb.setMinimumHeight(30)
        self.setStatusBar(sb)
        sb.showMessage(t("portable_status", root=self.db.root))
        self._retranslate_ui()

        self.bg_bar_w = QWidget()
        bg_lay = QHBoxLayout(self.bg_bar_w)
        bg_lay.setContentsMargins(4, 2, 8, 2)
        bg_lay.setSpacing(8)

        self.bg_scrape_lbl = QLabel("")
        self.bg_scrape_lbl.setStyleSheet("color: #f58a1f;")
        self.bg_scrape_pbar = QProgressBar()
        self.bg_scrape_pbar.setFixedWidth(180)
        self.bg_scrape_pbar.setFixedHeight(16)
        self.bg_scrape_pbar.setTextVisible(True)
        self.bg_scrape_details_btn = QPushButton(t("bg_scrape_details"))
        self.bg_scrape_details_btn.setFixedSize(78, 22)
        self.bg_scrape_details_btn.setStyleSheet("padding: 2px 8px; font-size: 9pt;")
        self.bg_scrape_details_btn.clicked.connect(lambda: self._open_batch_scrape())

        self.bg_scrape_stop_btn = QPushButton(t("bg_scrape_stop"))
        self.bg_scrape_stop_btn.setFixedSize(90, 22)
        self.bg_scrape_stop_btn.setStyleSheet("padding: 2px 8px; font-size: 9pt;")
        self.bg_scrape_stop_btn.clicked.connect(self._stop_bg_scrape)

        bg_lay.addWidget(self.bg_scrape_lbl, 0, Qt.AlignVCenter)
        bg_lay.addWidget(self.bg_scrape_pbar, 0, Qt.AlignVCenter)
        bg_lay.addWidget(self.bg_scrape_details_btn, 0, Qt.AlignVCenter)
        bg_lay.addWidget(self.bg_scrape_stop_btn, 0, Qt.AlignVCenter)
        self.bg_bar_w.setVisible(False)
        sb.addPermanentWidget(self.bg_bar_w)
        sb.setVisible(False)

    # ----- Stato finestra & Config -----
    def _restore_window_state(self) -> None:
        win = self.config.get("window", {})
        w = int(win.get("width", 1380))
        h = int(win.get("height", 840))
        screen = QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            w = min(max(w, 900), avail.width())
            h = min(max(h, 600), avail.height())
        self.resize(w, h)
        wx = win.get("x")
        wy = win.get("y")
        if isinstance(wx, int) and isinstance(wy, int):
            if screen is not None:
                avail = screen.availableGeometry()
                wx = max(avail.left(), min(wx, avail.right() - min(w, 200)))
                wy = max(avail.top(), min(wy, avail.bottom() - min(h, 120)))
            self.move(wx, wy)
        self._start_maximized = bool(win.get("maximized", True))
        sizes = win.get("splitter")
        if isinstance(sizes, list) and len(sizes) == 3 and int(sizes[0]) >= 180 and int(sizes[1]) >= 280 and int(sizes[2]) >= 260:
            self.main_splitter.setSizes([int(x) for x in sizes])
        else:
            self.main_splitter.setSizes([302, 1120, 498])

        r_sizes = win.get("right_splitter")
        if isinstance(r_sizes, list) and len(r_sizes) == 2 and int(r_sizes[0]) >= 120 and int(r_sizes[1]) >= 150:
            self.right_splitter.setSizes([int(x) for x in r_sizes])
        else:
            self.right_splitter.setSizes([520, 462])

        pv_sizes = win.get("preview_splitter")
        if isinstance(pv_sizes, list) and len(pv_sizes) == 2 and int(pv_sizes[0]) >= 30 and int(pv_sizes[1]) >= 30:
            self.preview_splitter.setSizes([int(x) for x in pv_sizes])
        else:
            self.preview_splitter.setSizes([195, 325])

        if self.delegate.list_mode:
            zoom = int(self.config.get("list_zoom", 207))
            self.zoom_slider.blockSignals(True)
            self.zoom_slider.setValue(zoom)
            self.zoom_slider.blockSignals(False)
            self.delegate.grid_cols_target = 0
            self.delegate.cell_width = zoom
        else:
            cols = max(2, min(9, int(self.config.get("grid_cols", 5))))
            self.grid_zoom_track.setState(cols, 2, 9)
            self.delegate.grid_cols_target = cols
        self.delegate.cover_radius = int(self.config.get("cover_radius", 6))
        self.logo_radius = int(self.config.get("logo_radius", 6))
        self.screenshot_radius = int(self.config.get("screenshot_radius", 6))
        self._apply_layout_lock()

    def _on_preview_splitter_moved(self, _pos: int, _index: int) -> None:
        if self.banner_lbl.isVisible() and self.preview_lbl.isVisible():
            sizes = self.preview_splitter.sizes()
            if len(sizes) == 2 and sizes[0] >= 30 and sizes[1] >= 30:
                win_cfg = self.config.data.setdefault("window", {})
                win_cfg["preview_splitter"] = sizes
                self.config.save()
        self._update_preview_pixmap()

    def _save_zoom(self) -> None:
        if self.delegate.list_mode:
            self.config.data["list_zoom"] = self.zoom_slider.value()
        else:
            self.config.data["grid_cols"] = self.grid_zoom_track._cols
        self.config.save()

    def _sync_topbar_zoom_align(self) -> None:
        if hasattr(self, "_title_bar") and hasattr(self, "right_w"):
            self._title_bar.set_right_align_width(self.right_w.width())
        if hasattr(self, "_topbar_fade") and hasattr(self, "_title_bar") and self.centralWidget():
            self._topbar_fade.setGeometry(
                0,
                self._title_bar.height(),
                self.centralWidget().width(),
                self._topbar_fade.height(),
            )
            self._topbar_fade.raise_()

    def _on_splitter_moved(self, _pos: int, _index: int) -> None:
        sizes = self.main_splitter.sizes()
        if len(sizes) == 3 and sizes[0] >= 180 and sizes[1] >= 280 and sizes[2] >= 260:
            win_cfg = self.config.data.setdefault("window", {})
            win_cfg["splitter"] = sizes
            self.config.save()
        self._update_preview_pixmap()
        self._sync_topbar_zoom_align()

    def closeEvent(self, event) -> None:
        if self._session_timer.isActive():
            self._session_timer.stop()
        if self._active_sessions:
            now = time.monotonic()
            for gid, _proc, started in self._active_sessions:
                self.db.add_play_time(gid, max(1, int(now - started)))
            self._active_sessions.clear()
        if self._bg_scrape_worker and self._bg_scrape_worker.isRunning():
            self._bg_scrape_worker.stop()
            self._bg_scrape_worker.wait(3000)
        if getattr(self, "_ra_worker", None) and self._ra_worker.isRunning():
            self._ra_worker.wait(2000)
        if getattr(self, "_bigscreen_win", None) is not None:
            try:
                self._bigscreen_win.close()
            except Exception:
                pass
        if getattr(self, "delegate", None) is not None and self.delegate.list_mode:
            self.config.data["list_zoom"] = self.zoom_slider.value()
        else:
            self.config.data["grid_cols"] = self.grid_zoom_track._cols
        self.config.data["last_platform_id"] = self.current_platform_id
        prev_pv = (self.config.get("window") or {}).get("preview_splitter")
        cur_pv = self.preview_splitter.sizes()
        if self.banner_lbl.isVisible() and self.preview_lbl.isVisible() and len(cur_pv) == 2 and cur_pv[0] >= 30 and cur_pv[1] >= 30:
            save_pv = cur_pv
        elif isinstance(prev_pv, list) and len(prev_pv) == 2 and int(prev_pv[0]) >= 30 and int(prev_pv[1]) >= 30:
            save_pv = [int(x) for x in prev_pv]
        else:
            save_pv = [195, 325]
        is_max = self.isMaximized()
        geom = self.normalGeometry() if is_max else self.geometry()
        if not geom.isValid() or geom.width() < 400 or geom.height() < 300:
            geom = self.geometry()
        prev_main = (self.config.get("window") or {}).get("splitter")
        cur_main = self.main_splitter.sizes()
        if len(cur_main) == 3 and cur_main[0] >= 180 and cur_main[1] >= 280 and cur_main[2] >= 260:
            save_main = cur_main
        elif isinstance(prev_main, list) and len(prev_main) == 3 and int(prev_main[0]) >= 180 and int(prev_main[1]) >= 280 and int(prev_main[2]) >= 260:
            save_main = [int(x) for x in prev_main]
        else:
            save_main = [302, 1120, 498]
        prev_right = (self.config.get("window") or {}).get("right_splitter")
        cur_right = self.right_splitter.sizes()
        if len(cur_right) == 2 and cur_right[0] >= 120 and cur_right[1] >= 150:
            save_right = cur_right
        elif isinstance(prev_right, list) and len(prev_right) == 2 and int(prev_right[0]) >= 120 and int(prev_right[1]) >= 150:
            save_right = [int(x) for x in prev_right]
        else:
            save_right = [520, 462]
        self.config.data["window"] = {
            "x": geom.x(),
            "y": geom.y(),
            "width": geom.width(),
            "height": geom.height(),
            "maximized": is_max,
            "splitter": save_main,
            "right_splitter": save_right,
            "preview_splitter": save_pv,
        }
        self.config.save()
        self.db.close()
        app = QApplication.instance()
        if app is not None and hasattr(self, "_resize_filter"):
            app.removeEventFilter(self._resize_filter)
        super().closeEvent(event)

    # ----- Albero Piattaforme -----
    def _sync_platform_sort_ui(self) -> None:
        is_alpha = (self.config.get("platform_sort_mode", "custom") == "alpha")
        self.plat_sort_alpha_btn.setChecked(is_alpha)
        self.plat_sort_custom_btn.setChecked(not is_alpha)
        self.tree.set_drag_reorder_enabled(not is_alpha)

    def _set_platform_sort_mode(self, mode: str) -> None:
        norm = "alpha" if mode == "alpha" else "custom"
        if self.config.get("platform_sort_mode", "custom") != norm:
            self.config.data["platform_sort_mode"] = norm
            self.config.save()
        self._sync_platform_sort_ui()
        self.reload_platforms()

    def reload_platforms(self) -> None:
        alpha_mode = (self.config.get("platform_sort_mode", "custom") == "alpha")
        expanded_pids: set[int] = set()
        if self.tree.topLevelItemCount() > 0:
            def _collect_expanded(it: QTreeWidgetItem) -> None:
                pid_val = it.data(0, Qt.UserRole)
                if pid_val is not None and it.childCount() > 0 and it.isExpanded():
                    expanded_pids.add(pid_val)
                for i in range(it.childCount()):
                    _collect_expanded(it.child(i))
            for i in range(self.tree.topLevelItemCount()):
                _collect_expanded(self.tree.topLevelItem(i))

        self.tree.blockSignals(True)
        self.tree.clear()

        all_item = QTreeWidgetItem(self.tree, [t("all_platforms")])
        all_item.setData(0, Qt.UserRole, None)
        all_item.setFlags((all_item.flags() & ~Qt.ItemIsDragEnabled) | Qt.ItemIsDropEnabled)
        all_icon = os.path.join(self.db.root, "icons", "all_platforms.png")
        if not os.path.isfile(all_icon):
            all_icon = os.path.join(self.db.root, "icons", "app_icon.png")
        if os.path.isfile(all_icon):
            all_item.setIcon(0, QIcon(all_icon))
        else:
            all_item.setIcon(0, self.style().standardIcon(QStyle.SP_DirHomeIcon))

        selected_item = all_item

        def build_branch(
            parent_item: Optional[QTreeWidgetItem],
            parent_id: Optional[int],
            parent_icon_path: str = "",
        ) -> None:
            nonlocal selected_item
            if parent_id is None:
                plats = self.db.list_platforms(root_only=True)
            else:
                plats = self.db.list_subplatforms(parent_id)
            if alpha_mode:
                plats = sorted(plats, key=lambda r: (r["name"] or "").casefold())

            for p in plats:
                label = p["name"]

                child = QTreeWidgetItem(parent_item if parent_item is not None else self.tree, [label])
                child.setData(0, Qt.UserRole, p["id"])
                raw_icon = p["icon_path"] or parent_icon_path
                icon_abs = self.db.resolve(raw_icon) if raw_icon else ""
                if icon_abs and os.path.isfile(icon_abs):
                    child.setIcon(0, QIcon(icon_abs))
                else:
                    child.setIcon(0, self.style().standardIcon(QStyle.SP_DirIcon))

                if self.current_platform_id == p["id"]:
                    selected_item = child

                child.setExpanded(p["id"] in expanded_pids)
                build_branch(child, p["id"], raw_icon)

        build_branch(None, None)

        if self.current_platform_id is not None and selected_item is all_item:
            self.current_platform_id = None

        self.tree.setCurrentItem(selected_item)
        self.tree.blockSignals(False)
        if hasattr(self, "fav_tree"):
            self.reload_favorites()

    def reload_favorites(self) -> None:
        self.fav_tree.blockSignals(True)
        self.fav_tree.clear()
        all_fav = QTreeWidgetItem(self.fav_tree, [t("fav_all")])
        all_fav.setData(0, Qt.UserRole, None)
        acc = self.config.get("accent_color", "#f58a1f") or "#f58a1f"
        all_fav.setIcon(0, make_star_icon(acc))
        selected_item = all_fav
        for f in self.db.list_favorite_folders():
            it = QTreeWidgetItem(self.fav_tree, [f["name"]])
            it.setData(0, Qt.UserRole, int(f["id"]))
            raw_ic = f["icon_path"] if "icon_path" in f.keys() else ""
            ic_abs = self.db.resolve(raw_ic) if raw_ic else ""
            if ic_abs and os.path.isfile(ic_abs):
                it.setIcon(0, QIcon(ic_abs))
            else:
                it.setIcon(0, self.style().standardIcon(QStyle.SP_DirIcon))
            if self.current_fav_folder_id == int(f["id"]):
                selected_item = it
        if self.current_fav_folder_id is not None and selected_item is all_fav:
            self.current_fav_folder_id = None
        self.fav_tree.setCurrentItem(selected_item)
        self.fav_tree.blockSignals(False)

    def _on_fav_tree_selected(self, current: Optional[QTreeWidgetItem], _prev: Optional[QTreeWidgetItem]) -> None:
        if current is None:
            return
        self.current_fav_folder_id = current.data(0, Qt.UserRole)
        if self.left_stack.currentIndex() == 1:
            self.reload_games()

    def _on_fav_tree_context(self, pos) -> None:
        item = self.fav_tree.itemAt(pos)
        if item is None:
            return
        fid = item.data(0, Qt.UserRole)
        if fid is None:
            return
        menu = QMenu(self)
        menu.addAction(t("fav_change_icon"), lambda: self._change_favorite_folder_icon(int(fid)))
        menu.addAction(t("fav_rename_folder"), lambda: self._rename_favorite_folder(int(fid)))
        menu.addAction(t("fav_delete_folder"), lambda: self._delete_favorite_folder(int(fid)))
        menu.exec(self.fav_tree.viewport().mapToGlobal(pos))

    def _change_favorite_folder_icon(self, folder_id: int) -> None:
        icons_dir = os.path.join(self.db.root, "icons")
        start_dir = icons_dir if os.path.isdir(icons_dir) else self.db.root
        fp, _ = QFileDialog.getOpenFileName(
            self, t("fav_change_icon"), start_dir, t("img_files_filter")
        )
        if not fp or not os.path.isfile(fp):
            return
        root_abs = os.path.abspath(self.db.root)
        fp_abs = os.path.abspath(fp)
        try:
            inside = os.path.commonpath([root_abs, fp_abs]) == root_abs
        except ValueError:
            inside = False
        if inside:
            stored = self.db.store(fp_abs)
        else:
            os.makedirs(icons_dir, exist_ok=True)
            base_name = os.path.basename(fp_abs)
            dest = os.path.join(icons_dir, base_name)
            if os.path.exists(dest):
                stem, ext = os.path.splitext(base_name)
                dest = os.path.join(icons_dir, f"fav_{folder_id}_{stem}{ext or '.png'}")
            shutil.copy2(fp_abs, dest)
            stored = self.db.store(dest)
        self.db.update_favorite_folder_icon(folder_id, stored)
        self.reload_favorites()

    def _create_favorite_folder(self) -> Optional[int]:
        name = ask_new_favorite_folder_name(self)
        if not name:
            return None
        fid = self.db.create_favorite_folder(name)
        self.current_fav_folder_id = fid
        self.reload_favorites()
        if self.left_stack.currentIndex() == 1:
            self.reload_games()
        return fid

    def _rename_favorite_folder(self, folder_id: int) -> None:
        f = self.db.get_favorite_folder(folder_id)
        if f is None:
            return
        name, ok = QInputDialog.getText(self, t("fav_rename_folder"), t("fav_folder_prompt"), text=f["name"])
        if not ok or not name.strip():
            return
        self.db.rename_favorite_folder(folder_id, name.strip())
        self.reload_favorites()
        if self.left_stack.currentIndex() == 1:
            self.reload_games()

    def _delete_favorite_folder(self, folder_id: int) -> None:
        f = self.db.get_favorite_folder(folder_id)
        if f is None:
            return
        if ask_yes_no(self, t("fav_delete_folder"), t("fav_delete_confirm", name=f["name"]), default=QMessageBox.No):
            self.db.delete_favorite_folder(folder_id)
            if self.current_fav_folder_id == folder_id:
                self.current_fav_folder_id = None
            self.reload_favorites()
            self.reload_games()

    def _on_platforms_reordered(self, order: list) -> None:
        if order:
            self.db.reorder_platforms(order)

    def _on_tree_selected(self, current: Optional[QTreeWidgetItem], _prev: Optional[QTreeWidgetItem]) -> None:
        if current is None:
            return
        self.current_platform_id = current.data(0, Qt.UserRole)
        self.reload_games()

    def _on_tree_context(self, pos) -> None:
        item = self.tree.itemAt(pos)
        if item is not None:
            self.tree.setCurrentItem(item)
        pid = item.data(0, Qt.UserRole) if item else None

        menu = QMenu(self)
        if pid is not None:
            plat = self.db.get_platform(pid)
            menu.addAction(t("ctx_new_sub"), lambda: self._quick_new_platform(parent_id=pid))
            menu.addSeparator()
            label_edit = t("ctx_edit_sub") if (plat and plat["parent_id"]) else t("ctx_edit_plat")
            label_del = t("ctx_del_sub") if (plat and plat["parent_id"]) else t("ctx_del_plat")
            menu.addAction(label_edit, lambda: self._edit_platform(pid))
            menu.addAction(t("ctx_scan_rom"), lambda: self._scan_platform(pid))
            menu.addAction(t("ctx_scrape"), lambda: self._open_batch_scrape(pid))
            menu.addSeparator()
            menu.addAction(label_del, lambda: self._delete_platform(pid))
        else:
            menu.addAction(t("ctx_new_plat"), self._quick_new_platform)
        menu.exec(self.tree.viewport().mapToGlobal(pos))

    def _update_filter_btn_label(self) -> None:
        if not hasattr(self, "filter_btn"):
            return
        active = int(bool(self._filter_genre)) + int(self._filter_year is not None) + int(self._filter_status != "__all__")
        self.filter_btn.setText(f"{t('filter_btn')} ({active})" if active else t("filter_btn"))

    def _set_filter_values(self, genre: Optional[str] = ..., year: Optional[int] = ..., status: Optional[str] = ...) -> None:
        if genre is not ...:
            self._filter_genre = genre or ""
        if year is not ...:
            self._filter_year = year
        if status is not ...:
            self._filter_status = status if status is not None else "__all__"
        self._update_filter_btn_label()
        self.reload_games()

    def _reset_filters(self) -> None:
        self._filter_genre = ""
        self._filter_year = None
        self._filter_status = "__all__"
        self._update_filter_btn_label()
        self.reload_games()

    def _rebuild_filter_menu(self) -> None:
        m = self.filter_menu
        m.clear()

        # Genere
        genre_sub = m.addMenu(t("lbl_genre").rstrip(":："))
        act_g_all = genre_sub.addAction(t("filter_genre_all"))
        act_g_all.setCheckable(True)
        act_g_all.setChecked(not self._filter_genre)
        act_g_all.triggered.connect(lambda _chk=False: self._set_filter_values(genre=""))
        if self._filter_genres_avail:
            genre_sub.addSeparator()
        for g_name in self._filter_genres_avail:
            act = genre_sub.addAction(g_name)
            act.setCheckable(True)
            act.setChecked(self._filter_genre == g_name)
            act.triggered.connect(lambda _chk=False, gn=g_name: self._set_filter_values(genre=gn))

        # Anno
        year_sub = m.addMenu(t("lbl_year").rstrip(":："))
        act_y_all = year_sub.addAction(t("filter_year_all"))
        act_y_all.setCheckable(True)
        act_y_all.setChecked(self._filter_year is None)
        act_y_all.triggered.connect(lambda _chk=False: self._set_filter_values(year=None))
        if self._filter_years_avail:
            year_sub.addSeparator()
        for yr in self._filter_years_avail:
            act = year_sub.addAction(str(yr))
            act.setCheckable(True)
            act.setChecked(self._filter_year == yr)
            act.triggered.connect(lambda _chk=False, yv=yr: self._set_filter_values(year=yv))

        # Stato
        status_sub = m.addMenu(t("lbl_status"))
        for code, lbl_k in (
            ("__all__", "filter_status_all"),
            ("backlog", "status_backlog"),
            ("playing", "status_playing"),
            ("completed", "status_completed"),
            ("dropped", "status_dropped"),
        ):
            act = status_sub.addAction(t(lbl_k))
            act.setCheckable(True)
            act.setChecked(self._filter_status == code)
            act.triggered.connect(lambda _chk=False, sc=code: self._set_filter_values(status=sc))

        m.addSeparator()
        has_any = bool(self._filter_genre or self._filter_year is not None or self._filter_status != "__all__")
        act_reset = m.addAction(t("filter_reset"))
        act_reset.setEnabled(has_any)
        act_reset.triggered.connect(lambda _chk=False: self._reset_filters())

    def _refresh_filter_combos(self, in_fav_tab: bool) -> None:
        opts = self.db.list_filter_options(
            platform_id=None if in_fav_tab else self.current_platform_id,
            favorites_only=(in_fav_tab and self.current_fav_folder_id is None),
            favorite_folder_id=self.current_fav_folder_id if in_fav_tab else None,
            include_subplatforms=False,
        )
        self._filter_genres_avail = opts["genres"]
        self._filter_years_avail = opts["years"]
        if self._filter_genre and self._filter_genre not in self._filter_genres_avail:
            self._filter_genre = ""
        if self._filter_year is not None and self._filter_year not in self._filter_years_avail:
            self._filter_year = None
        self._update_filter_btn_label()

    def _find_tree_item_by_pid(self, pid: Optional[int]) -> Optional[QTreeWidgetItem]:
        def _walk(item: QTreeWidgetItem) -> Optional[QTreeWidgetItem]:
            if item.data(0, Qt.UserRole) == pid:
                return item
            for i in range(item.childCount()):
                found = _walk(item.child(i))
                if found is not None:
                    return found
            return None

        for i in range(self.tree.topLevelItemCount()):
            found = _walk(self.tree.topLevelItem(i))
            if found is not None:
                return found
        return None

    def _pick_random_game(self) -> None:
        dlg = RandomGameDialog(self, self.db)
        if dlg.exec() != QDialog.Accepted or dlg.chosen_game_id is None:
            return
        gid = dlg.chosen_game_id
        pid = dlg.chosen_platform_id

        def _find_row() -> Optional[int]:
            for r in range(self.model.rowCount()):
                if self.model.index(r, 0).data(ROLE_GAME_ID) == gid:
                    return r
            return None

        row = _find_row()
        if row is None:
            if hasattr(self, "left_stack") and self.left_stack.currentIndex() != 0:
                if hasattr(self, "_left_tab_group"):
                    btn0 = self._left_tab_group.button(0)
                    if btn0 is not None:
                        btn0.setChecked(True)
                self.left_stack.setCurrentIndex(0)
            if hasattr(self, "search_ed") and self.search_ed.text():
                self.search_ed.blockSignals(True)
                self.search_ed.clear()
                self.search_ed.blockSignals(False)
            self._filter_genre = ""
            self._filter_year = None
            self._filter_status = "__all__"
            self._update_filter_btn_label()
            tree_item = self._find_tree_item_by_pid(pid)
            if tree_item is not None:
                self.tree.setCurrentItem(tree_item)
            else:
                self.current_platform_id = pid
                self.reload_games()
            row = _find_row()

        if row is None:
            self.statusBar().showMessage(t("random_game_empty"), 3000)
            return
        idx = self.model.index(row, 0)
        self.grid.setCurrentIndex(idx)
        self.grid.scrollTo(idx)
        self._show_game(gid)

    # ----- Griglia Giochi -----
    def reload_games(self) -> None:
        in_fav_tab = hasattr(self, "left_stack") and self.left_stack.currentIndex() == 1
        self._refresh_filter_combos(in_fav_tab)
        f_genre = self._filter_genre
        f_year = self._filter_year
        f_status = self._filter_status
        if in_fav_tab:
            games = self.db.list_games(
                platform_id=None,
                search=self.search_ed.text(),
                favorites_only=(self.current_fav_folder_id is None),
                favorite_folder_id=self.current_fav_folder_id,
                order=self.sort_cb.currentData() or "title",
                genre=f_genre or "",
                year=f_year,
                status=f_status,
            )
        else:
            games = self.db.list_games(
                platform_id=self.current_platform_id,
                search=self.search_ed.text(),
                favorites_only=False,
                order=self.sort_cb.currentData() or "title",
                include_subplatforms=False,
                genre=f_genre or "",
                year=f_year,
                status=f_status,
            )
        self.model.set_games(games)
        self._update_alpha_bar()

        logo_pix: Optional[QPixmap] = None
        if in_fav_tab:
            if self.current_fav_folder_id is None:
                plat_title = t("fav_all")
            else:
                f = self.db.get_favorite_folder(self.current_fav_folder_id)
                plat_title = f["name"] if f else t("fav_all")
        elif self.current_platform_id is None:
            plat_title = t("all_platforms")
        else:
            p = self.db.get_platform(self.current_platform_id)
            plat_title = p["name"] if p else "Piattaforma"
            raw_logo = ""
            cur_p = p
            seen_pids: set[int] = set()
            while cur_p is not None and cur_p["id"] not in seen_pids:
                seen_pids.add(cur_p["id"])
                if "logo_path" in cur_p.keys() and cur_p["logo_path"]:
                    raw_logo = cur_p["logo_path"]
                    break
                pid_up = cur_p["parent_id"] if "parent_id" in cur_p.keys() else None
                cur_p = self.db.get_platform(pid_up) if pid_up else None
            if raw_logo:
                lp = self.db.resolve(raw_logo)
                if lp in self._header_logo_cache:
                    logo_pix = self._header_logo_cache[lp]
                elif lp and os.path.isfile(lp):
                    im = QImage(lp)
                    if not im.isNull():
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
                        logo_pix = QPixmap.fromImage(im).scaled(
                            420, 56, Qt.KeepAspectRatio, Qt.SmoothTransformation
                        )
                    self._header_logo_cache[lp] = logo_pix
        self.center_title_lbl.setText(plat_title)
        if logo_pix is not None:
            self.center_header.clear()
            self.center_header.setMinimumHeight(56)
            self.center_header.setPixmap(logo_pix)
            self.center_header.setVisible(True)
        else:
            self.center_header.clear()
            self.center_header.setMinimumHeight(0)
            self.center_header.setVisible(False)
        self.center_header.adjustSize()
        self.center_header.updateGeometry()
        self.center_header.repaint()
        self.count_lbl.setText(t("games_count", n=len(games)))
        QTimer.singleShot(0, self.grid._update_center_margins)

        # Ripristina selezione se ancora presente, altrimenti azzera pannello dettagli
        if self.current_game_id is not None:
            row = self.model.row_of(self.current_game_id)
            if row is not None:
                idx = self.model.index(row, 0)
                self.grid.setCurrentIndex(idx)
                self._show_game(self.current_game_id)
                return
        self._show_game(None)

    def _on_zoom_changed(self, value: int) -> None:
        self.delegate.grid_cols_target = 0
        self.delegate.cell_width = value
        self.config.data["list_zoom"] = value
        self.thumb_cache.clear()
        self.grid._update_center_margins()
        self.grid.doItemsLayout()

    def _on_grid_cols_changed(self, cols: int) -> None:
        cols = max(2, min(9, int(cols)))
        self.delegate.grid_cols_target = cols
        self.config.data["grid_cols"] = cols
        self.thumb_cache.clear()
        self.grid._update_center_margins()
        self.grid.doItemsLayout()

    def _jump_to_letter(self, letter: str) -> None:
        row = self.model.row_of_section(letter)
        if row is not None:
            idx = self.model.index(row, 0)
            self.grid.scrollTo(idx, QAbstractItemView.PositionAtTop)

    def _update_alpha_bar(self) -> None:
        if not hasattr(self, "_alpha_buttons"):
            return
        avail = self.model.available_sections()
        for ch, btn in self._alpha_buttons.items():
            btn.setEnabled(ch in avail)

    def _set_view_mode(self, mode: str) -> None:
        is_list = (mode == "list")
        sel_id = self.current_game_id
        self.delegate.list_mode = is_list
        if is_list:
            zoom = int(self.config.get("list_zoom", 191))
            self.zoom_slider.blockSignals(True)
            self.zoom_slider.setValue(zoom)
            self.zoom_slider.blockSignals(False)
            self.delegate.grid_cols_target = 0
            self.delegate.cell_width = zoom
        else:
            cols = max(2, min(9, int(self.config.get("grid_cols", 5))))
            self.grid_zoom_track.setState(cols, 2, 9)
            self.delegate.grid_cols_target = cols
        self.thumb_cache.clear()
        self.grid.setViewMode(QListView.IconMode)
        self.grid.setUniformItemSizes(not is_list)
        self.grid.setWordWrap(not is_list)
        self.zoom_lbl.setVisible(True)
        self.zoom_slider.setVisible(is_list)
        self.grid_zoom_track.setVisible(not is_list)
        self.alpha_bar.setVisible(is_list)
        self.list_view_btn.setChecked(is_list)
        self.grid_view_btn.setChecked(not is_list)
        self.model.set_group_by_letter(is_list)
        self._update_alpha_bar()
        if sel_id is not None:
            row = self.model.row_of(sel_id)
            if row is not None:
                self.grid.setCurrentIndex(self.model.index(row, 0))
        self.grid._update_center_margins()
        self.grid.doItemsLayout()
        self.grid.viewport().update()
        if self.config.get("view_mode") != ("list" if is_list else "grid"):
            self.config.data["view_mode"] = "list" if is_list else "grid"
            self.config.save()

    def _on_thumb_loaded(self, abs_path: str, width: int, image: QImage) -> None:
        self.thumb_cache.store(abs_path, width, image)
        if not self._thumb_repaint_timer.isActive():
            self._thumb_repaint_timer.start()

    def _on_grid_selected(self, current: QModelIndex, _prev: QModelIndex) -> None:
        gid = current.data(ROLE_GAME_ID) if current.isValid() else None
        self._show_game(gid)

    def _on_grid_context(self, pos) -> None:
        idx = self.grid.indexAt(pos)
        if not idx.isValid():
            return
        self.grid.setCurrentIndex(idx)
        gid = idx.data(ROLE_GAME_ID)
        game = self.db.get_game(gid)
        if game is None:
            return

        menu = QMenu(self)
        menu.addAction(f"▶  {t('ctx_play')}", self._launch_selected)

        emus = self.db.effective_platform_emulators(game["platform_id"])
        if len(emus) > 1:
            sub = menu.addMenu(t("ctx_play_with"))
            for e in emus:
                sub.addAction(e["name"], lambda _chk=False, eid=e["id"]: self._launch_selected(eid))

        try:
            discs_ctx = json.loads((game["extra_discs"] if "extra_discs" in game.keys() else "[]") or "[]")
        except (ValueError, TypeError):
            discs_ctx = []
        if len(discs_ctx) >= 2:
            disc_menu = menu.addMenu(f"💿 {t('multidisc_label')}")
            for d in discs_ctx:
                lbl = d.get("label", "Disc")
                dpath = d.get("path", "")
                if dpath:
                    disc_menu.addAction(
                        t("multidisc_launch", label=lbl),
                        lambda _chk=False, rp=dpath: self._launch_selected(rom_override_path=rp),
                    )

        menu.addSeparator()
        menu.addAction(t("ctx_edit_game"), self._edit_selected)
        
        menu.addAction(
            t("ctx_fav_remove") if game["favorite"] else t("ctx_fav_add"),
            self._toggle_favorite,
        )
        menu.addAction(t("ctx_open_rom_dir"), lambda: self._open_rom_folder(game))
        menu.addSeparator()
        menu.addAction(t("ctx_hide_game"), self._hide_selected_game)
        menu.exec(self.grid.viewport().mapToGlobal(pos))

    # ----- Pannello Dettagli (Colonna Destra) -----

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_preview_pixmap()
        QTimer.singleShot(0, self._sync_topbar_zoom_align)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        QTimer.singleShot(0, self._sync_topbar_zoom_align)

