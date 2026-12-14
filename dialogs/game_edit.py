"""
dialogs/game_edit.py - Modifica manuale metadati gioco e screenshot extra.
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
import shutil
import sqlite3
import time
from typing import Optional

import requests
from PySide6.QtCore import QObject, QRect, QRunnable, QSize, Qt, QThread, QThreadPool, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QImage, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGraphicsOpacityEffect,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizeGrip,
    QSizePolicy,
    QSlider,
    QStyle,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from database import (
    Config,
    Database,
    IMAGE_EXTS,
    create_backup,
    inspect_backup,
    restore_backup,
    safe_name,
)
from i18n import get_lang, t
from scraper import ScraperManager

from .image_picker import WebImagePickerDialog
from .media_helpers import (
    _BannerPositionPreview,
    _DropImageCard,
    _ScaledPreviewLabel,
    _browse_row,
    _close_side_by_side_browser,
    _extract_dropped_image,
    _has_droppable_image,
    _open_browser_side_by_side,
)
from .scraper_dialogs import ScrapeBatchDialog, SingleScrapeWorker


class ExtraScreenshotsDialog(QDialog):
    """Finestra dedicata per aggiungere (da PC o Web), vedere in anteprima ed eliminare singolarmente foto gameplay extra."""

    def __init__(
        self,
        parent: QWidget,
        db: Database,
        game_id: int,
        game_title: str,
        platform_name: str,
        shots_dir: str,
        rom_stem: str,
        initial_shots: list[str],
    ):
        super().__init__(parent)
        self.db = db
        self.game_id = game_id
        self.game_title = game_title
        self.platform_name = platform_name
        self.shots_dir = shots_dir
        self.rom_stem = rom_stem
        self.shots: list[str] = [p for p in initial_shots if p and os.path.isfile(p)]

        self.setWindowTitle(t("ge_extra_photos_title"))
        self.resize(720, 520)
        self.setAcceptDrops(True)

        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        top = QHBoxLayout()
        top.setSpacing(8)
        self.pc_btn = QPushButton(t("ge_btn_add_pc"))
        self.pc_btn.setToolTip(t("ge_btn_add_pc_tip"))
        self.pc_btn.clicked.connect(self._add_from_pc)
        _btn_dis_css = "QPushButton:disabled { background-color: #1a1d24; color: #5c6375; border: 1px solid #2b303c; }"
        self.web_btn = QPushButton(t("btn_google"))
        self.web_btn.setStyleSheet(_btn_dis_css)
        self.web_btn.setToolTip(t("ge_google_photos_tip"))
        self.web_btn.clicked.connect(self._add_from_web)
        self.close_browser_btn = QPushButton(t("btn_close_browser"))
        self.close_browser_btn.setStyleSheet(_btn_dis_css)
        self.close_browser_btn.setEnabled(False)
        self.close_browser_btn.setToolTip(t("ge_close_browser_photos_tip"))
        self.close_browser_btn.clicked.connect(lambda: _close_side_by_side_browser(self))

        def _on_extra_browser_state(is_open: bool) -> None:
            self.web_btn.setEnabled(not is_open)
            self.close_browser_btn.setEnabled(is_open)

        self._browser_state_cb = _on_extra_browser_state
        self.count_lbl = QLabel("")
        self.count_lbl.setObjectName("MutedHint")
        top.addWidget(self.pc_btn)
        top.addWidget(self.web_btn)
        top.addWidget(self.close_browser_btn)
        top.addStretch(1)
        top.addWidget(self.count_lbl)
        lay.addLayout(top)

        self.drop_hint_lbl = QLabel(t("ge_drop_hint_extra"))
        self.drop_hint_lbl.setStyleSheet("color: #f58a1f; font-size: 11.5px; padding: 2px 4px;")
        lay.addWidget(self.drop_hint_lbl)

        self._scroll_norm_css = "QScrollArea { background-color: #14161b; border: 1px solid #232733; border-radius: 6px; }"
        self._scroll_hover_css = "QScrollArea { background-color: #212632; border: 2px dashed #f58a1f; border-radius: 6px; }"
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet(self._scroll_norm_css)
        self._scroll = scroll
        self._grid_host = QWidget()
        self._grid = QGridLayout(self._grid_host)
        self._grid.setContentsMargins(10, 10, 10, 10)
        self._grid.setSpacing(10)
        self._grid.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        scroll.setWidget(self._grid_host)
        lay.addWidget(scroll, 1)

        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        if btns.button(QDialogButtonBox.Ok):
            btns.button(QDialogButtonBox.Ok).setText(t("dlg_btn_ok"))
        if btns.button(QDialogButtonBox.Cancel):
            btns.button(QDialogButtonBox.Cancel).setText(t("dlg_btn_cancel"))
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

        self._rebuild_grid()

    def _rebuild_grid(self) -> None:
        while self._grid.count():
            it = self._grid.takeAt(0)
            w = it.widget()
            if w is not None:
                w.deleteLater()

        n = len(self.shots)
        self.count_lbl.setText(t("ge_extra_count", n=n) if n else t("ge_no_extra_photos"))
        if not self.shots:
            empty = QLabel(t("ge_extra_empty_hint"))
            empty.setAlignment(Qt.AlignCenter)
            empty.setObjectName("MutedHint")
            empty.setMinimumHeight(180)
            self._grid.addWidget(empty, 0, 0)
            return

        for idx, path in enumerate(self.shots):
            card = QFrame()
            card.setStyleSheet(
                "QFrame { background-color: #1b1e25; border: 1px solid #2b303c; border-radius: 6px; }"
            )
            card.setFixedSize(216, 178)
            cl = QVBoxLayout(card)
            cl.setContentsMargins(8, 8, 8, 8)
            cl.setSpacing(5)

            prev = _ScaledPreviewLabel(t("ge_invalid_img"))
            prev.setFixedSize(198, 120)
            prev.setStyleSheet(
                "background: #12151c; border: 1px dashed #2b313e; border-radius: 4px; color: #6c7486;"
            )
            pm = QPixmap(path)
            if not pm.isNull():
                prev.setPreviewPixmap(pm)
                dim_txt = f"{pm.width()}×{pm.height()} px"
            else:
                dim_txt = t("ge_invalid_short")
            prev.setToolTip(path)
            cl.addWidget(prev)

            bot = QHBoxLayout()
            bot.setContentsMargins(0, 0, 0, 0)
            bot.setSpacing(6)
            dim_lbl = QLabel(dim_txt)
            dim_lbl.setObjectName("MutedHint")
            dim_lbl.setStyleSheet("border: none; background: transparent; font-size: 11px;")
            del_b = QPushButton(t("ge_btn_del_photo"))
            del_b.setToolTip(t("ge_btn_del_photo_tip"))
            del_b.setStyleSheet("padding: 3px 8px;")
            del_b.clicked.connect(lambda _=False, i=idx: self._remove_at(i))
            bot.addWidget(dim_lbl, 1)
            bot.addWidget(del_b)
            cl.addLayout(bot)

            self._grid.addWidget(card, idx // 3, idx % 3)

    def _remove_at(self, idx: int) -> None:
        if 0 <= idx < len(self.shots):
            self.shots.pop(idx)
            self._rebuild_grid()

    def _add_from_pc(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            t("ge_select_gameplay_photos"),
            "",
            t("img_files_filter"),
        )
        added = False
        for p in paths:
            if p and os.path.isfile(p) and p not in self.shots:
                self.shots.append(p)
                added = True
        if added:
            self._rebuild_grid()

    def _add_from_web(self) -> None:
        self.drop_hint_lbl.setText(t("ge_drop_hint_google"))
        q = f"{self.game_title} {self.platform_name} screenshot gameplay".strip()
        _open_browser_side_by_side(self, q)

    def dragEnterEvent(self, event) -> None:
        if _has_droppable_image(event.mimeData()):
            event.acceptProposedAction()
            self._scroll.setStyleSheet(self._scroll_hover_css)
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:
        self._scroll.setStyleSheet(self._scroll_norm_css)
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:
        self._scroll.setStyleSheet(self._scroll_norm_css)
        path = _extract_dropped_image(event.mimeData())
        if path and path not in self.shots:
            self.shots.append(path)
            self._rebuild_grid()
            event.acceptProposedAction()
        else:
            event.ignore()


class GameEditDialog(QDialog):
    def __init__(self, parent: QWidget, db: Database, game_id: int):
        super().__init__(parent)
        self.db = db
        self.game_id = game_id
        self.worker: Optional[SingleScrapeWorker] = None
        self.metadata_cleared = False
        self.setWindowTitle(t("ge_title"))
        self.resize(760, 740)

        lay = QVBoxLayout(self)

        # Barra superiore con pulsante Scraper singolo
        top_bar = QHBoxLayout()
        self.scrape_btn = QPushButton(t("ge_btn_scrape"))
        self.scrape_btn.setObjectName("AccentButton")
        self.scrape_btn.clicked.connect(self._scrape_now)
        self.scrape_status = QLabel("")
        self.scrape_status.setObjectName("MutedHint")
        top_bar.addWidget(self.scrape_btn)
        top_bar.addWidget(self.scrape_status, 1)
        lay.addLayout(top_bar)
        scrape_hint_lbl = QLabel(t("ge_scrape_hint"))
        scrape_hint_lbl.setObjectName("MutedHint")
        scrape_hint_lbl.setWordWrap(True)
        scrape_hint_lbl.setStyleSheet("font-size: 11px; color: #9ba2b2; margin-bottom: 2px;")
        lay.addWidget(scrape_hint_lbl)

        tabs = QTabWidget()
        lay.addWidget(tabs, 1)

        # --- Tab Generale ---
        gen_tab = QWidget()
        form = QFormLayout(gen_tab)
        self.title_ed = QLineEdit()
        self.plat_ed = QLineEdit()
        self.plat_ed.setReadOnly(True)
        self.plat_ed.setStyleSheet("color: #9ba2b2;")
        self.year_ed = QLineEdit()
        self.genre_ed = QLineEdit()
        self.dev_ed = QLineEdit()
        self.pub_ed = QLineEdit()
        self.players_ed = QLineEdit()
        self.rating_sp = QDoubleSpinBox()
        self.rating_sp.setRange(0.0, 5.0)
        self.rating_sp.setSingleStep(0.5)
        self.status_cb = QComboBox()
        for code, lbl_key in (
            ("", "status_none"),
            ("backlog", "status_backlog"),
            ("playing", "status_playing"),
            ("completed", "status_completed"),
            ("dropped", "status_dropped"),
        ):
            self.status_cb.addItem(t(lbl_key), code)
        self.desc_ed = QPlainTextEdit()
        self.desc_ed.setMinimumHeight(140)

        form.addRow(t("ge_lbl_title"), self.title_ed)
        form.addRow(t("ge_lbl_plat_sub"), self.plat_ed)
        form.addRow(t("ge_lbl_year"), self.year_ed)
        form.addRow(t("lbl_genre"), self.genre_ed)
        form.addRow(t("lbl_developer"), self.dev_ed)
        form.addRow(t("lbl_publisher"), self.pub_ed)
        form.addRow(t("lbl_players"), self.players_ed)
        form.addRow(t("ge_lbl_rating"), self.rating_sp)
        form.addRow(t("lbl_status") + ":", self.status_cb)
        form.addRow(t("ge_lbl_desc"), self.desc_ed)
        tabs.addTab(gen_tab, t("tab_general"))

        # --- Tab Media (anteprima stile Playnite) ---
        media_tab = QWidget()
        media_grid = QGridLayout(media_tab)
        media_grid.setSpacing(14)
        media_grid.setColumnStretch(0, 1)
        media_grid.setColumnStretch(1, 1)
        media_grid.setRowStretch(0, 0)
        media_grid.setRowStretch(1, 1)
        media_grid.setRowStretch(2, 1)

        img_filter = f"Immagini ({' '.join('*' + e for e in IMAGE_EXTS)});;Tutti (*.*)"
        self._media_slots: list[tuple[QLineEdit, QLabel, QLabel, QSize]] = []
        self._google_btns: list[QPushButton] = []
        _btn_dis_css = "QPushButton:disabled { background-color: #1a1d24; color: #5c6375; border: 1px solid #2b303c; }"

        def _make_media_card(
            title_txt: str,
            kind: str,
            col: str,
            preview_size: QSize,
        ) -> tuple[QFrame, QLineEdit]:
            _norm_css = (
                "QFrame#MediaCard { background: #191d26; border: 1px solid #2b313e; border-radius: 8px; }"
            )
            _hover_css = (
                "QFrame#MediaCard { background: #212632; border: 2px dashed #f58a1f; border-radius: 8px; }"
            )
            card = _DropImageCard(normal_style=_norm_css, hover_style=_hover_css)
            card.setObjectName("MediaCard")
            card.setToolTip(t("ge_slot_drop_tip", slot=title_txt))
            c_lay = QVBoxLayout(card)
            c_lay.setContentsMargins(10, 10, 10, 10)
            c_lay.setSpacing(6)

            hdr = QLabel(title_txt)
            hdr.setStyleSheet("font-weight: bold; border: none; background: transparent;")
            c_lay.addWidget(hdr)

            ed = QLineEdit()
            ed.setVisible(False)
            card.image_dropped.connect(ed.setText)

            btn_row = QHBoxLayout()
            btn_row.setSpacing(6)
            browse_btn = QPushButton(t("btn_browse"))
            browse_btn.setToolTip(t("ge_slot_browse_tip", slot=title_txt))
            web_btn = QPushButton(t("btn_google"))
            web_btn.setStyleSheet(_btn_dis_css)
            web_btn.setToolTip(t("ge_slot_google_tip", slot=title_txt))
            self._google_btns.append(web_btn)
            del_btn = QPushButton("🗑")
            del_btn.setFixedWidth(34)
            del_btn.setStyleSheet("padding: 5px;")
            del_btn.setToolTip(t("ge_slot_del_tip", slot=title_txt))

            btn_row.addWidget(browse_btn)
            btn_row.addWidget(web_btn)
            btn_row.addWidget(del_btn)
            btn_row.addStretch(1)
            c_lay.addLayout(btn_row)

            dim_lbl = QLabel(t("ge_no_img"))
            dim_lbl.setObjectName("MutedHint")
            dim_lbl.setStyleSheet("border: none; background: transparent; font-size: 11px;")
            c_lay.addWidget(dim_lbl)

            prev_lbl = (
                _BannerPositionPreview(t("ge_drag_img_placeholder"))
                if kind == "logos"
                else _ScaledPreviewLabel(t("ge_drag_img_placeholder"))
            )
            if kind == "logos":
                self.logo_prev = prev_lbl
            prev_lbl.setStyleSheet(
                "background: #12151c; border: 1px dashed #2b313e; border-radius: 6px; color: #6c7486;"
            )
            c_lay.addWidget(prev_lbl, 1)

            def _browse() -> None:
                start_dir = os.path.dirname(ed.text()) if ed.text() and os.path.isfile(ed.text()) else ""
                path, _ = QFileDialog.getOpenFileName(
                    self, t("ge_select_slot_title", slot=title_txt), start_dir, img_filter
                )
                if path:
                    ed.setText(path)

            browse_btn.clicked.connect(_browse)
            web_btn.clicked.connect(lambda: self._pick_from_google(kind, ed))
            del_btn.clicked.connect(lambda: self._clear_single_image(col, title_txt, ed))
            def _on_ed_changed() -> None:
                if kind == "logos" and not getattr(self, "_loading_fields", False):
                    prev_lbl.setOffsets(0.5, 0.5)
                self._refresh_media_preview(ed, dim_lbl, prev_lbl, preview_size)

            ed.textChanged.connect(_on_ed_changed)

            self._media_slots.append((ed, dim_lbl, prev_lbl, preview_size))
            return card, ed

        box_card, self.box_ed = _make_media_card(
            t("mf_boxart"), "boxart", "boxart_path", QSize(240, 290)
        )
        logo_card, self.logo_ed = _make_media_card(
            t("mf_logo"), "logos", "logo_path", QSize(260, 120)
        )
        self.logo_crop_chk = QCheckBox(t("ge_logo_crop_chk"))
        self.logo_crop_chk.setCursor(Qt.PointingHandCursor)
        self.logo_crop_chk.setStyleSheet("QCheckBox { font-size: 11.5px; color: #c8cfd8; }")
        def _on_logo_crop_toggled(checked: bool) -> None:
            if hasattr(self, "logo_prev") and hasattr(self.logo_prev, "setCropMode"):
                self.logo_prev.setCropMode(checked)
            self._update_dirty_state()
        self.logo_crop_chk.toggled.connect(_on_logo_crop_toggled)
        logo_card.layout().addWidget(self.logo_crop_chk)
        shot_card, self.shot_ed = _make_media_card(
            t("mf_screenshot"), "screenshots", "screenshot_path", QSize(260, 150)
        )
        self._extra_shots: list[str] = []
        extra_row = QHBoxLayout()
        extra_row.setContentsMargins(0, 2, 0, 0)
        extra_row.setSpacing(6)
        self.add_extra_shot_btn = QPushButton(t("ge_btn_extra_photos"))
        self.add_extra_shot_btn.setToolTip(t("ge_btn_extra_photos_tip"))
        self.clear_extra_shot_btn = QPushButton(t("ge_btn_clear_extra"))
        self.clear_extra_shot_btn.setToolTip(t("ge_btn_clear_extra_tip"))
        self.clear_extra_shot_btn.setEnabled(False)
        self.extra_shots_lbl = QLabel(t("ge_no_extra_photos"))
        self.extra_shots_lbl.setObjectName("MutedHint")
        self.extra_shots_lbl.setStyleSheet("border: none; background: transparent; font-size: 11px;")
        self.add_extra_shot_btn.clicked.connect(self._add_extra_screenshots)
        self.clear_extra_shot_btn.clicked.connect(self._clear_extra_screenshots)
        extra_row.addWidget(self.add_extra_shot_btn)
        extra_row.addWidget(self.extra_shots_lbl, 1)
        extra_row.addWidget(self.clear_extra_shot_btn)
        shot_card.layout().addLayout(extra_row)

        media_top_w = QWidget()
        media_top_lay = QHBoxLayout(media_top_w)
        media_top_lay.setContentsMargins(0, 0, 0, 0)
        media_top_lay.setSpacing(10)
        self.media_close_browser_btn = QPushButton(t("btn_close_browser"))
        self.media_close_browser_btn.setStyleSheet(_btn_dis_css)
        self.media_close_browser_btn.setEnabled(False)
        self.media_close_browser_btn.setToolTip(t("ge_close_browser_photos_tip"))
        self.media_close_browser_btn.clicked.connect(lambda: _close_side_by_side_browser(self))

        def _on_browser_state(is_open: bool) -> None:
            for b in self._google_btns:
                b.setEnabled(not is_open)
            self.media_close_browser_btn.setEnabled(is_open)

        self._browser_state_cb = _on_browser_state
        self.media_drop_hint = QLabel(t("ge_drop_hint_extra"))
        self.media_drop_hint.setStyleSheet("color: #f58a1f; font-size: 11.5px; padding: 2px 4px;")
        self.media_drop_hint.setWordWrap(True)
        media_top_lay.addWidget(self.media_close_browser_btn)
        media_top_lay.addWidget(self.media_drop_hint, 1)
        media_grid.addWidget(media_top_w, 0, 0, 1, 2)
        media_grid.addWidget(box_card, 1, 0, 2, 1)
        media_grid.addWidget(logo_card, 1, 1)
        media_grid.addWidget(shot_card, 2, 1)
        media_grid.setRowStretch(1, 3)
        media_grid.setRowStretch(2, 2)
        tabs.addTab(media_tab, t("tab_photos"))

        # --- Tab Video ---
        video_tab = QWidget()
        vid_lay = QVBoxLayout(video_tab)
        vid_lay.setSpacing(12)

        link_grp = QGroupBox(t("vid_link_grp"))
        link_lay = QHBoxLayout(link_grp)
        link_lay.setSpacing(8)
        self.vid_url_ed = QLineEdit()
        self.vid_url_ed.setPlaceholderText("https://...")
        self.vid_url_preview_btn = QPushButton("▶ " + t("vid_preview_btn"))
        self.vid_url_preview_btn.clicked.connect(lambda: self._preview_video_source(self.vid_url_ed.text().strip(), is_local=False))
        self.vid_url_clear_btn = QPushButton(t("vid_clear_link"))
        self.vid_url_clear_btn.clicked.connect(lambda: self.vid_url_ed.clear())
        link_lay.addWidget(self.vid_url_ed, 1)
        link_lay.addWidget(self.vid_url_preview_btn)
        link_lay.addWidget(self.vid_url_clear_btn)
        vid_lay.addWidget(link_grp)

        loc_grp = QGroupBox(t("vid_local_grp"))
        loc_vlay = QVBoxLayout(loc_grp)
        loc_vlay.setSpacing(8)
        loc_row = QHBoxLayout()
        loc_row.setSpacing(8)
        self.vid_path_ed = QLineEdit()
        self.vid_path_ed.setPlaceholderText(t("vid_local_ph"))
        self.vid_browse_btn = QPushButton(t("vid_browse"))
        self.vid_browse_btn.clicked.connect(self._browse_local_video)
        self.vid_local_preview_btn = QPushButton("▶ " + t("vid_preview_btn"))
        self.vid_local_preview_btn.clicked.connect(lambda: self._preview_video_source(self.vid_path_ed.text().strip(), is_local=True))
        self.vid_delete_btn = QPushButton(t("vid_delete_btn"))
        self.vid_delete_btn.clicked.connect(self._delete_downloaded_video)
        loc_row.addWidget(self.vid_path_ed, 1)
        loc_row.addWidget(self.vid_browse_btn)
        loc_row.addWidget(self.vid_local_preview_btn)
        loc_row.addWidget(self.vid_delete_btn)
        loc_vlay.addLayout(loc_row)
        self.vid_status_lbl = QLabel("")
        self.vid_status_lbl.setObjectName("MutedHint")
        self.vid_status_lbl.setWordWrap(True)
        loc_vlay.addWidget(self.vid_status_lbl)
        vid_lay.addWidget(loc_grp)

        hint_row = QHBoxLayout()
        hint_row.setSpacing(10)
        vid_hint = QLabel(t("vid_tab_hint"))
        vid_hint.setObjectName("MutedHint")
        vid_hint.setStyleSheet("color: #f58a1f; font-size: 11.5px;")
        vid_hint.setWordWrap(True)
        self.vid_edit_plat_btn = QPushButton(t("vid_mismatch_edit_plat_btn"))
        self.vid_edit_plat_btn.clicked.connect(self._open_edit_platform)
        hint_row.addWidget(vid_hint, 1)
        hint_row.addWidget(self.vid_edit_plat_btn, 0, Qt.AlignVCenter)
        vid_lay.addLayout(hint_row)

        prev_grp = QGroupBox(t("vid_preview_btn"))
        prev_vlay = QVBoxLayout(prev_grp)
        prev_vlay.setSpacing(6)
        prev_ctrl = QHBoxLayout()
        prev_ctrl.setSpacing(8)
        self.vid_prev_lbl = QLabel("")
        self.vid_prev_lbl.setObjectName("MutedHint")
        self.vid_mute_btn = QPushButton("🔇")
        self.vid_mute_btn.setFixedSize(34, 28)
        self.vid_mute_btn.clicked.connect(self._toggle_preview_mute)
        self.vid_stop_btn = QPushButton("■ " + t("vid_stop_btn"))
        self.vid_stop_btn.setMinimumHeight(28)
        self.vid_stop_btn.clicked.connect(self._stop_video_preview)
        prev_ctrl.addWidget(self.vid_prev_lbl, 1)
        prev_ctrl.addWidget(self.vid_mute_btn)
        prev_ctrl.addWidget(self.vid_stop_btn)
        prev_vlay.addLayout(prev_ctrl)

        self._vid_player = None
        self._vid_audio = None
        self._vid_widget = None
        try:
            from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
            from PySide6.QtMultimediaWidgets import QVideoWidget

            self._vid_widget = QVideoWidget(prev_grp)
            self._vid_widget.setMinimumHeight(175)
            self._vid_widget.setStyleSheet("background-color: #0d0f14; border-radius: 6px;")
            self._vid_widget.setAspectRatioMode(Qt.KeepAspectRatio)
            prev_vlay.addWidget(self._vid_widget, 1)

            self._vid_audio = QAudioOutput(self)
            self._vid_audio.setMuted(True)
            self._vid_audio.setVolume(0.6)
            self._vid_player = QMediaPlayer(self)
            self._vid_player.setAudioOutput(self._vid_audio)
            self._vid_player.setVideoOutput(self._vid_widget)
            self._vid_player.errorOccurred.connect(
                lambda _err, msg: self.vid_prev_lbl.setText(f"⚠ {msg or 'Impossibile riprodurre il video'}")
            )
            self._vid_player.mediaStatusChanged.connect(self._on_vid_status_changed)
        except Exception:
            pass
        vid_lay.addWidget(prev_grp, 1)

        self.vid_url_ed.textChanged.connect(lambda _t: self._sync_video_tab_state())
        self.vid_path_ed.textChanged.connect(lambda _t: self._sync_video_tab_state())
        self._delete_local_video = False
        tabs.addTab(video_tab, t("tab_video"))

        btn_bar = QHBoxLayout()
        btn_bar.addStretch(1)
        self._saved_any = False
        self._saved_snapshot: Optional[tuple] = None
        self.save_btn = QPushButton(t("btn_save"))
        self.save_btn.setObjectName("AccentButton")
        self.save_btn.setStyleSheet(
            "QPushButton#AccentButton:disabled { background-color: #1f232c; color: #5c6375; border: 1px solid #2b303c; }"
        )
        self.save_btn.setEnabled(False)
        self.save_btn.clicked.connect(self._save)
        self.close_btn = QPushButton(t("btn_close"))
        self.close_btn.clicked.connect(self._on_close)
        btn_bar.addWidget(self.save_btn)
        btn_bar.addWidget(self.close_btn)
        lay.addLayout(btn_bar)
        self.title_ed.setFocus()

        self._load_fields()
        self._saved_snapshot = self._snapshot_fields()
        self._update_dirty_state()

        for ed in (
            self.title_ed, self.year_ed, self.genre_ed, self.dev_ed,
            self.pub_ed, self.players_ed, self.box_ed, self.logo_ed,
            self.shot_ed, self.vid_url_ed, self.vid_path_ed,
        ):
            ed.textChanged.connect(self._update_dirty_state)
        self.rating_sp.valueChanged.connect(lambda _v: self._update_dirty_state())
        self.status_cb.currentIndexChanged.connect(lambda _i: self._update_dirty_state())
        self.desc_ed.textChanged.connect(self._update_dirty_state)
        if hasattr(self, "logo_prev") and hasattr(self.logo_prev, "offsets_changed"):
            self.logo_prev.offsets_changed.connect(self._update_dirty_state)

    def _refresh_media_preview(
        self, ed: QLineEdit, dim_lbl: QLabel, prev_lbl: _ScaledPreviewLabel, box_size: QSize
    ) -> None:
        path = ed.text().strip()
        if path and os.path.isfile(path):
            pm = QPixmap(path)
            if not pm.isNull():
                dim_lbl.setText(f"{pm.width()}×{pm.height()} px")
                prev_lbl.setPreviewPixmap(pm)
                prev_lbl.setToolTip(path)
                return
        prev_lbl.setPreviewPixmap(None)
        prev_lbl.setToolTip("")
        dim_lbl.setText(t("ge_no_img"))

    def _load_fields(self) -> None:
        g = self.db.get_game(self.game_id)
        if g is None:
            return
        
        # Mostra il percorso gerarchico della piattaforma in sola lettura
        chain: list[str] = []
        cur_p = self.db.get_platform(g["platform_id"])
        while cur_p is not None:
            chain.insert(0, cur_p["name"])
            pid_parent = cur_p["parent_id"] if "parent_id" in cur_p.keys() else None
            cur_p = self.db.get_platform(pid_parent) if pid_parent else None
        self.plat_ed.setText("  ›  ".join(chain) if chain else "—")

        self.title_ed.setText(g["title"])
        self.year_ed.setText(str(g["release_year"]) if g["release_year"] else "")
        self.genre_ed.setText(g["genre"])
        self.dev_ed.setText(g["developer"])
        self.pub_ed.setText(g["publisher"])
        self.players_ed.setText(g["players"])
        self.rating_sp.setValue(float(g["rating"] or 0.0))
        st_val = (g["completion_status"] if "completion_status" in g.keys() else "") or ""
        st_idx = self.status_cb.findData(st_val)
        self.status_cb.setCurrentIndex(st_idx if st_idx >= 0 else 0)
        self._loading_fields = True
        try:
            box_resolved = self.db.resolve(g["boxart_path"]) if g["boxart_path"] else ""
            logo_resolved = self.db.resolve(g["logo_path"]) if g["logo_path"] else ""
            self.box_ed.setText(box_resolved)
            if hasattr(self, "logo_prev"):
                ox = float(g["logo_offset_x"]) if ("logo_offset_x" in g.keys() and g["logo_offset_x"] is not None) else 0.5
                oy = float(g["logo_offset_y"]) if ("logo_offset_y" in g.keys() and g["logo_offset_y"] is not None) else 0.0
                self.logo_prev.setOffsets(ox, oy)
            crop_on = bool(g["logo_crop"]) if ("logo_crop" in g.keys() and g["logo_crop"] is not None) else False
            if hasattr(self, "logo_crop_chk"):
                self.logo_crop_chk.blockSignals(True)
                self.logo_crop_chk.setChecked(crop_on)
                self.logo_crop_chk.blockSignals(False)
            if hasattr(self, "logo_prev") and hasattr(self.logo_prev, "setCropMode"):
                self.logo_prev.setCropMode(crop_on)
            self.logo_ed.setText(logo_resolved)
            self.shot_ed.setText(self.db.resolve(g["screenshot_path"]) if g["screenshot_path"] else "")
        finally:
            self._loading_fields = False
        raw_extra = g["extra_screenshots"] if "extra_screenshots" in g.keys() else "[]"
        try:
            extra_list = json.loads(raw_extra or "[]")
        except ValueError:
            extra_list = []
        self._extra_shots = [
            self.db.resolve(p) for p in extra_list if p and os.path.isfile(self.db.resolve(p))
        ]
        self._refresh_extra_shots_label()
        self._update_dirty_state()
        self.desc_ed.setPlainText(g["description"])

        self._delete_local_video = False
        vid_local = self.db.resolve(g["video_path"]) if ("video_path" in g.keys() and g["video_path"]) else ""
        has_local_file = bool(vid_local and os.path.isfile(vid_local))
        vid_url = (g["video_url"] if "video_url" in g.keys() else "") or ""
        self.vid_url_ed.setText(vid_url)
        self.vid_path_ed.setText(vid_local if has_local_file else "")
        self._sync_video_tab_state()

    def _snapshot_fields(self) -> tuple:
        return (
            self.title_ed.text(),
            self.year_ed.text(),
            self.genre_ed.text(),
            self.dev_ed.text(),
            self.pub_ed.text(),
            self.players_ed.text(),
            round(float(self.rating_sp.value()), 2),
            self.status_cb.currentData() or "",
            self.desc_ed.toPlainText(),
            self.box_ed.text(),
            self.logo_ed.text(),
            self.shot_ed.text(),
            tuple(self._extra_shots),
            round(float(self.logo_prev.offset_x), 4) if hasattr(self, "logo_prev") else 0.5,
            round(float(self.logo_prev.offset_y), 4) if hasattr(self, "logo_prev") else 0.0,
            bool(self.logo_crop_chk.isChecked()) if hasattr(self, "logo_crop_chk") else False,
            self.vid_url_ed.text(),
            self.vid_path_ed.text(),
            bool(self._delete_local_video),
        )

    def _update_dirty_state(self) -> None:
        if hasattr(self, "save_btn") and self._saved_snapshot is not None:
            self.save_btn.setEnabled(self._snapshot_fields() != self._saved_snapshot)

    def _on_close(self) -> None:
        if self._saved_any:
            self.accept()
        else:
            self.reject()

    def reject(self) -> None:
        if getattr(self, "_saved_any", False):
            self.accept()
            return
        super().reject()

    def _sync_video_tab_state(self) -> None:
        cur_url = self.vid_url_ed.text().strip()
        self.vid_url_preview_btn.setEnabled(bool(cur_url))
        self.vid_url_clear_btn.setEnabled(bool(cur_url))
        cur_path = self.vid_path_ed.text().strip()
        has_file = bool(cur_path and os.path.isfile(cur_path))
        self.vid_local_preview_btn.setEnabled(has_file)
        self.vid_delete_btn.setEnabled(bool(cur_path))
        if has_file:
            sz_mb = os.path.getsize(cur_path) / (1024 * 1024)
            self.vid_status_lbl.setText(t("vid_status_present", name=os.path.basename(cur_path), mb=sz_mb))
        elif cur_path:
            self.vid_status_lbl.setText(t("vid_status_missing_disk"))
        else:
            self.vid_status_lbl.setText(t("vid_status_none"))
        self._update_dirty_state()

    def _open_edit_platform(self) -> None:
        g = self.db.get_game(self.game_id)
        if g is None:
            return
        cur_p = self.db.get_platform(g["platform_id"])
        while cur_p is not None and ("parent_id" in cur_p.keys()) and cur_p["parent_id"]:
            cur_p = self.db.get_platform(cur_p["parent_id"])
        if cur_p is None:
            return
        from dialogs.platforms import PlatformDialog

        pdlg = PlatformDialog(self, self.db, plat=cur_p)
        if pdlg.exec() == QDialog.Accepted:
            self._saved_any = True

    def _on_vid_status_changed(self, status) -> None:
        try:
            from PySide6.QtMultimedia import QMediaPlayer

            if status == QMediaPlayer.LoadingMedia or status == QMediaPlayer.BufferingMedia:
                self.vid_prev_lbl.setText(t("ge_vid_loading"))
            elif status == QMediaPlayer.InvalidMedia:
                self.vid_prev_lbl.setText(t("ge_vid_err"))
        except Exception:
            pass

    def _preview_video_source(self, src: str, is_local: bool) -> None:
        if self._vid_player is None or not src:
            return
        qurl = QUrl.fromLocalFile(src) if is_local else QUrl(src)
        if not qurl.isValid():
            return
        self._vid_player.stop()
        self._vid_player.setSource(qurl)
        self._vid_player.play()
        self.vid_prev_lbl.setText(os.path.basename(src) if is_local else src)

    def _stop_video_preview(self) -> None:
        if self._vid_player is not None:
            try:
                self._vid_player.stop()
                self._vid_player.setSource(QUrl())
            except Exception:
                pass
        if hasattr(self, "vid_prev_lbl"):
            self.vid_prev_lbl.setText("")

    def _toggle_preview_mute(self) -> None:
        if self._vid_audio is None:
            return
        muted = not self._vid_audio.isMuted()
        self._vid_audio.setMuted(muted)
        self.vid_mute_btn.setText("🔇" if muted else "🔊")

    def _browse_local_video(self) -> None:
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            t("vid_browse"),
            self.vid_path_ed.text().strip() or self.db.root,
            t("ge_vid_file_filter"),
        )
        if not chosen:
            return
        self._delete_local_video = False
        self.vid_path_ed.setText(chosen)
        self._sync_video_tab_state()

    def _delete_downloaded_video(self) -> None:
        self._delete_local_video = True
        self.vid_path_ed.clear()
        self._sync_video_tab_state()

    def _refresh_extra_shots_label(self) -> None:
        n = len(self._extra_shots)
        self.extra_shots_lbl.setText(f"+{n} foto extra" if n else "Nessuna foto extra")
        self.clear_extra_shot_btn.setEnabled(n > 0)

    def _add_extra_screenshots(self) -> None:
        g = self.db.get_game(self.game_id)
        if g is None:
            return
        plat = self.db.get_platform(g["platform_id"])
        plat_cur = plat
        while plat_cur is not None and plat_cur["parent_id"]:
            parent_p = self.db.get_platform(plat_cur["parent_id"])
            if parent_p is None:
                break
            plat_cur = parent_p
        plat_name = plat_cur["name"] if plat_cur else (plat["name"] if plat else "")
        shots_dir = os.path.dirname(self.db.media_file(plat, "screenshots", g["rom_file"], ".png")) if plat else ""
        rom_stem = os.path.splitext(g["rom_file"])[0]
        dlg = ExtraScreenshotsDialog(
            self,
            self.db,
            self.game_id,
            self.title_ed.text().strip() or g["title"],
            plat_name,
            shots_dir,
            rom_stem,
            self._extra_shots,
        )
        if dlg.exec() == QDialog.Accepted:
            self._extra_shots = list(dlg.shots)
            self._refresh_extra_shots_label()
        self._update_dirty_state()

    def _clear_extra_screenshots(self) -> None:
        self._extra_shots.clear()
        self._refresh_extra_shots_label()
        self._update_dirty_state()

    def _pick_from_google(self, kind: str, target_ed: QLineEdit) -> None:
        title = self.title_ed.text().strip()
        g = self.db.get_game(self.game_id)
        if g is None:
            return
        plat = self.db.get_platform(g["platform_id"])
        if plat is None:
            return
        while plat is not None and plat["parent_id"]:
            parent_p = self.db.get_platform(plat["parent_id"])
            if parent_p is None:
                break
            plat = parent_p
        plat_name = plat["name"] if plat else ""
        suffix = {
            "boxart": "cover",
            "logos": "logo",
            "screenshots": "game play",
        }.get(kind, "")
        self.media_drop_hint.setText(t("ge_drop_hint_slot"))
        _open_browser_side_by_side(self, f"{title} {plat_name} {suffix}".strip())

    def _open_metadata_settings(self) -> None:
        g = self.db.get_game(self.game_id)
        plat_id = g["platform_id"] if g else None
        dlg = ScrapeBatchDialog(self, self.db, plat_id, config=Config(self.db.root), initial_tab=1)
        dlg.exec()

    def _scrape_now(self) -> None:
        self.scrape_btn.setEnabled(False)
        self.scrape_status.setText(t("ge_scraping"))
        self.worker = SingleScrapeWorker(self.db.root, self.game_id)
        self.worker.finished_scrape.connect(self._on_scraped)
        self.worker.start()

    def _on_scraped(self, ok: bool, msg: str) -> None:
        self.scrape_btn.setEnabled(True)
        self.scrape_status.setText(msg)
        if ok:
            self._load_fields()

    def _clear_single_image(self, col: str, label: str, target_ed: QLineEdit) -> None:
        g = self.db.get_game(self.game_id)
        if g is None:
            return
        if not target_ed.text().strip() and not g[col]:
            return
        reply = QMessageBox.warning(
            self,
            t("ge_del_img_title"),
            t("ge_del_img_msg", slot=label, title=g["title"]),
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return
        self.db.clear_game_image(self.game_id, col)
        target_ed.clear()
        self.metadata_cleared = True
        self.scrape_status.setText(t("ge_img_deleted", slot=label))

    def _copy_if_needed(self, plat: sqlite3.Row, kind: str, rom_file: str, chosen: str, current_stored: str) -> str:
        chosen = chosen.strip()
        if not chosen:
            return ""
        cur_abs = self.db.resolve(current_stored) if current_stored else ""
        if cur_abs and os.path.abspath(chosen) == os.path.abspath(cur_abs):
            return current_stored
        if not os.path.isfile(chosen):
            return current_stored
        ext = os.path.splitext(chosen)[1].lower() or ".png"
        dest = self.db.media_file(plat, kind, rom_file, ext)
        if os.path.abspath(chosen) != os.path.abspath(dest):
            shutil.copy2(chosen, dest)
        return self.db.store(dest)

    def _save(self) -> None:
        title = self.title_ed.text().strip()
        if not title:
            QMessageBox.warning(self, t("ge_missing_title_hdr"), t("ge_missing_title_msg"))
            return
        year_txt = self.year_ed.text().strip()
        year = int(year_txt) if year_txt.isdigit() else None

        g = self.db.get_game(self.game_id)
        if g is None:
            return
        plat = self.db.get_platform(g["platform_id"])
        if plat is None:
            return
        box_stored = self._copy_if_needed(plat, "boxart", g["rom_file"], self.box_ed.text(), g["boxart_path"])
        logo_stored = self._copy_if_needed(plat, "logos", g["rom_file"], self.logo_ed.text(), g["logo_path"])
        shot_stored = self._copy_if_needed(plat, "screenshots", g["rom_file"], self.shot_ed.text(), g["screenshot_path"])

        extra_stored: list[str] = []
        shots_dir = os.path.dirname(self.db.media_file(plat, "screenshots", g["rom_file"], ".png"))
        stem = os.path.splitext(g["rom_file"])[0]
        os.makedirs(shots_dir, exist_ok=True)
        for idx, src in enumerate(self._extra_shots, start=1):
            if not src or not os.path.isfile(src):
                continue
            src_abs = os.path.abspath(src)
            try:
                in_shots = os.path.normcase(os.path.commonpath([src_abs, os.path.abspath(shots_dir)])) == os.path.normcase(os.path.abspath(shots_dir))
            except ValueError:
                in_shots = False
            if in_shots:
                extra_stored.append(self.db.store(src_abs))
                continue
            ext = os.path.splitext(src)[1].lower() or ".png"
            dst = os.path.join(shots_dir, f"{stem}_extra_{idx}{ext}")
            n_try = idx
            while os.path.exists(dst) and os.path.abspath(dst) != src_abs:
                n_try += 1
                dst = os.path.join(shots_dir, f"{stem}_extra_{n_try}{ext}")
            shutil.copy2(src_abs, dst)
            extra_stored.append(self.db.store(dst))

        vid_stored = ""
        chosen_vid = self.vid_path_ed.text().strip()
        old_vid_rel = (g["video_path"] if "video_path" in g.keys() else "") or ""
        old_vid_abs = self.db.resolve(old_vid_rel) if old_vid_rel else ""
        if not self._delete_local_video and chosen_vid and os.path.isfile(chosen_vid):
            if old_vid_abs and os.path.abspath(chosen_vid) == os.path.abspath(old_vid_abs):
                vid_stored = old_vid_rel
            else:
                v_ext = os.path.splitext(chosen_vid)[1].lower() or ".mp4"
                v_dest = self.db.media_file(plat, "videos", g["rom_file"], v_ext)
                if os.path.abspath(chosen_vid) != os.path.abspath(v_dest):
                    shutil.copy2(chosen_vid, v_dest)
                vid_stored = self.db.store(v_dest)
        if old_vid_abs and (not vid_stored or self.db.resolve(vid_stored) != old_vid_abs):
            media_root = os.path.normpath(os.path.abspath(os.path.join(self.db.root, "media")))
            old_norm = os.path.normpath(os.path.abspath(old_vid_abs))
            try:
                if os.path.commonpath([old_norm, media_root]) == media_root and os.path.isfile(old_norm):
                    os.remove(old_norm)
            except (ValueError, OSError):
                pass
        new_vid_url = self.vid_url_ed.text().strip()

        self.db.update_game(
            self.game_id,
            title=title,
            release_year=year,
            genre=self.genre_ed.text().strip(),
            developer=self.dev_ed.text().strip(),
            publisher=self.pub_ed.text().strip(),
            players=self.players_ed.text().strip(),
            rating=self.rating_sp.value() if self.rating_sp.value() > 0 else None,
            completion_status=self.status_cb.currentData() or "",
            boxart_path=box_stored,
            logo_path=logo_stored,
            logo_offset_x=self.logo_prev.offset_x if (logo_stored and hasattr(self, "logo_prev")) else 0.5,
            logo_offset_y=self.logo_prev.offset_y if (logo_stored and hasattr(self, "logo_prev")) else 0.0,
            logo_crop=(1 if (logo_stored and hasattr(self, "logo_crop_chk") and self.logo_crop_chk.isChecked()) else 0),
            screenshot_path=shot_stored,
            extra_screenshots=json.dumps(extra_stored),
            video_path=vid_stored,
            video_url=new_vid_url,
            description=self.desc_ed.toPlainText().strip(),
            scraped=2,
        )
        self._saved_any = True
        self._delete_local_video = False
        if vid_stored:
            self.vid_path_ed.setText(self.db.resolve(vid_stored))
        self._saved_snapshot = self._snapshot_fields()
        self._update_dirty_state()

    def done(self, r: int) -> None:
        self._stop_video_preview()
        w = getattr(self, "worker", None)
        if w is not None and w.isRunning():
            w.wait(2000)
        super().done(r)


