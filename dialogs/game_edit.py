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
from ui.widgets import InfoBanner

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
    make_trash_icon,
)
from .scraper_dialogs import MetadataSettingsWidget, ScrapeBatchDialog, SingleScrapeWorker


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
        _btn_dis_css = "QPushButton:disabled { background-color: #13161c; color: #475569; border: 1px solid #202530; }"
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

        self.drop_hint_lbl = InfoBanner(t("ge_drop_hint_extra"))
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
            btns.button(QDialogButtonBox.Cancel).setText(t("dlg_btn_close"))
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
        self.setMinimumSize(940, 700)
        self.resize(1020, 780)

        lay = QVBoxLayout(self)

        main_tabs = QTabWidget()
        lay.addWidget(main_tabs, 1)

        meta_tab = QWidget()
        meta_lay = QVBoxLayout(meta_tab)
        meta_lay.setContentsMargins(6, 8, 6, 6)
        meta_lay.setSpacing(8)
        tabs = QTabWidget()
        meta_lay.addWidget(tabs, 1)
        main_tabs.addTab(meta_tab, t("tab_metadata"))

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

        # --- Tab Media (3 pulsanti dedicati: Cover, Logo, Screenshot) ---
        media_tab = QWidget()
        media_tab_lay = QVBoxLayout(media_tab)
        media_tab_lay.setContentsMargins(6, 10, 6, 10)
        media_tab_lay.setSpacing(12)

        self._media_cards_bin = QWidget(self)
        self._media_cards_bin.setVisible(False)
        _bin_lay = QVBoxLayout(self._media_cards_bin)

        self._close_browser_btns: list[QPushButton] = []
        self._drop_hints: list[QLabel] = []
        self._subdlg_top_bars: list[QWidget] = []
        self._active_media_subdlg: QDialog | None = None

        img_filter = f"Immagini ({' '.join('*' + e for e in IMAGE_EXTS)});;Tutti (*.*)"
        self._media_slots: list[tuple[QLineEdit, QLabel, QLabel, QSize]] = []
        self._google_btns: list[QPushButton] = []
        _btn_dis_css = "QPushButton:disabled { background-color: #13161c; color: #475569; border: 1px solid #202530; }"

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
            del_btn = QPushButton("")
            del_btn.setIcon(make_trash_icon(16))
            del_btn.setIconSize(QSize(16, 16))
            del_btn.setFixedWidth(34)
            del_btn.setStyleSheet("padding: 5px; " + _btn_dis_css)
            del_btn.setEnabled(False)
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
                parent_w = self._active_media_subdlg or self
                path, _ = QFileDialog.getOpenFileName(
                    parent_w, t("ge_select_slot_title", slot=title_txt), start_dir, img_filter
                )
                if path:
                    ed.setText(path)

            browse_btn.clicked.connect(_browse)
            web_btn.clicked.connect(lambda: self._pick_from_google(kind, ed))
            del_btn.clicked.connect(lambda: self._clear_single_image(col, title_txt, ed))

            def _on_ed_changed() -> None:
                del_btn.setEnabled(bool(ed.text().strip()))
                if kind == "logos" and not getattr(self, "_loading_fields", False):
                    prev_lbl.setOffsets(0.5, 0.5)
                self._refresh_media_preview(ed, dim_lbl, prev_lbl, preview_size)
                self._sync_photo_summaries()

            ed.textChanged.connect(_on_ed_changed)

            self._media_slots.append((ed, dim_lbl, prev_lbl, preview_size))
            return card, ed

        self._box_card, self.box_ed = _make_media_card(
            t("mf_boxart"), "boxart", "boxart_path", QSize(360, 380)
        )
        self._logo_card, self.logo_ed = _make_media_card(
            t("mf_logo"), "logos", "logo_path", QSize(380, 180)
        )
        self.logo_crop_chk = QCheckBox(t("ge_logo_crop_chk"))
        self.logo_crop_chk.setCursor(Qt.PointingHandCursor)
        self.logo_crop_chk.setStyleSheet("QCheckBox { font-size: 11.5px; color: #c8cfd8; }")

        def _on_logo_crop_toggled(checked: bool) -> None:
            if hasattr(self, "logo_prev") and hasattr(self.logo_prev, "setCropMode"):
                self.logo_prev.setCropMode(checked)
            self._update_dirty_state()

        self.logo_crop_chk.toggled.connect(_on_logo_crop_toggled)
        self._logo_card.layout().addWidget(self.logo_crop_chk)

        _bin_lay.addWidget(self._box_card)
        _bin_lay.addWidget(self._logo_card)

        self.shot_ed = QLineEdit(self._media_cards_bin)
        self.shot_ed.setVisible(False)
        self.shot_ed.textChanged.connect(lambda _: self._sync_photo_summaries())
        self._extra_shots: list[str] = []

        def _on_browser_state(is_open: bool) -> None:
            for b in self._google_btns:
                try:
                    b.setEnabled(not is_open)
                except RuntimeError:
                    pass
            for w in self._subdlg_top_bars:
                try:
                    w.setVisible(is_open)
                except RuntimeError:
                    pass
            for b in self._close_browser_btns:
                try:
                    b.setEnabled(is_open)
                except RuntimeError:
                    pass
            for h in self._drop_hints:
                try:
                    h.setVisible(is_open)
                except RuntimeError:
                    pass

        self._browser_state_cb = _on_browser_state

        def _make_photo_section_btn(
            title_txt: str,
            btn_txt: str,
            on_click,
            min_prev_size: QSize,
            thumb_count: int = 1,
        ) -> tuple[QFrame, list[_ScaledPreviewLabel], QLabel]:
            card = QFrame()
            card.setObjectName("MediaSectionRow")
            card.setStyleSheet(
                "QFrame#MediaSectionRow { background: #191d26; border: 1px solid #2b313e; border-radius: 10px; }"
            )
            col = QVBoxLayout(card)
            col.setContentsMargins(12, 10, 12, 12)
            col.setSpacing(8)

            hdr_row = QHBoxLayout()
            hdr_row.setSpacing(8)
            info_col = QVBoxLayout()
            info_col.setSpacing(2)
            lbl_title = QLabel(title_txt)
            lbl_title.setStyleSheet("font-size: 13.5px; font-weight: bold; color: #e8ecf4; border: none; background: transparent;")
            lbl_status = QLabel(t("ge_no_img"))
            lbl_status.setObjectName("MutedHint")
            lbl_status.setStyleSheet("font-size: 11.5px; color: #8c95a6; border: none; background: transparent;")
            info_col.addWidget(lbl_title)
            info_col.addWidget(lbl_status)
            hdr_row.addLayout(info_col, 1)

            open_btn = QPushButton(btn_txt)
            open_btn.setCursor(Qt.PointingHandCursor)
            open_btn.setStyleSheet(
                "QPushButton { background: #262c3a; border: 1px solid #3a4254; border-radius: 8px; "
                "padding: 6px 12px; font-weight: bold; color: #e8ecf4; }"
                "QPushButton:hover { background: #2f3748; }"
            )
            open_btn.clicked.connect(on_click)
            hdr_row.addWidget(open_btn)
            col.addLayout(hdr_row)

            thumbs: list[_ScaledPreviewLabel] = []
            thumbs_row = QHBoxLayout()
            thumbs_row.setContentsMargins(0, 0, 0, 0)
            thumbs_row.setSpacing(8)
            for _ in range(thumb_count):
                thumb = _ScaledPreviewLabel("🖼")
                thumb.setMinimumSize(min_prev_size)
                thumb.setAlignment(Qt.AlignCenter)
                thumb.setStyleSheet(
                    "background: #12151c; border: 1px dashed #2b313e; border-radius: 8px; color: #6c7486; font-size: 18px;"
                )
                thumbs.append(thumb)
                thumbs_row.addWidget(thumb, 1)
            col.addLayout(thumbs_row, 1)
            return card, thumbs, lbl_status

        box_sec, _box_thumbs, self._box_status_lbl = _make_photo_section_btn(
            t("mf_boxart"), t("ge_manage_cover"), lambda: self._open_single_media_dialog(t("mf_boxart"), self._box_card), QSize(230, 260)
        )
        self._box_thumb_lbl = _box_thumbs[0]
        logo_sec, _logo_thumbs, self._logo_status_lbl = _make_photo_section_btn(
            t("mf_logo"), t("ge_manage_logo"), lambda: self._open_single_media_dialog(t("mf_logo"), self._logo_card), QSize(320, 220)
        )
        self._logo_thumb_lbl = _logo_thumbs[0]
        shot_sec, self._shot_thumb_lbls, self._shot_status_lbl = _make_photo_section_btn(
            t("mf_screenshot"), t("ge_manage_shots"), self._open_screenshots_dialog, QSize(260, 240), thumb_count=3
        )

        media_grid = QGridLayout()
        media_grid.setContentsMargins(0, 0, 0, 0)
        media_grid.setSpacing(12)
        media_grid.setColumnStretch(0, 1)
        media_grid.setColumnStretch(1, 1)
        media_grid.setRowStretch(0, 1)
        media_grid.setRowStretch(1, 1)
        media_grid.addWidget(box_sec, 0, 0)
        media_grid.addWidget(logo_sec, 0, 1)
        media_grid.addWidget(shot_sec, 1, 0, 1, 2)
        media_tab_lay.addLayout(media_grid, 1)
        tabs.addTab(media_tab, t("tab_photos"))

        # --- Tab Video ---
        video_tab = QWidget()
        vid_lay = QVBoxLayout(video_tab)
        vid_lay.setSpacing(10)

        vid_grid = QGridLayout()
        vid_grid.setContentsMargins(0, 0, 0, 0)
        vid_grid.setHorizontalSpacing(12)
        vid_grid.setVerticalSpacing(10)
        vid_grid.setColumnStretch(0, 1)
        vid_grid.setColumnStretch(1, 1)
        vid_grid.setRowStretch(0, 0)
        vid_grid.setRowStretch(1, 1)

        link_grp = QGroupBox(t("vid_link_grp"))
        link_vlay = QVBoxLayout(link_grp)
        link_vlay.setSpacing(8)
        self.vid_url_ed = QLineEdit()
        self.vid_url_ed.setPlaceholderText("https://...")
        link_vlay.addWidget(self.vid_url_ed)
        link_btns = QHBoxLayout()
        link_btns.setSpacing(8)
        self.vid_url_preview_btn = QPushButton("▶ " + t("vid_preview_btn"))
        self.vid_url_preview_btn.clicked.connect(lambda: self._preview_video_source(self.vid_url_ed.text().strip(), is_local=False))
        self.vid_url_clear_btn = QPushButton(t("vid_clear_link"))
        self.vid_url_clear_btn.clicked.connect(lambda: self.vid_url_ed.clear())
        link_btns.addWidget(self.vid_url_preview_btn)
        link_btns.addWidget(self.vid_url_clear_btn)
        link_btns.addStretch(1)
        link_vlay.addLayout(link_btns)
        link_vlay.addStretch(1)

        loc_grp = QGroupBox(t("vid_local_grp"))
        loc_vlay = QVBoxLayout(loc_grp)
        loc_vlay.setSpacing(8)
        self.vid_path_ed = QLineEdit()
        self.vid_path_ed.setPlaceholderText(t("vid_local_ph"))
        loc_vlay.addWidget(self.vid_path_ed)
        loc_btns = QHBoxLayout()
        loc_btns.setSpacing(8)
        self.vid_browse_btn = QPushButton(t("vid_browse"))
        self.vid_browse_btn.clicked.connect(self._browse_local_video)
        self.vid_local_preview_btn = QPushButton("▶ " + t("vid_preview_btn"))
        self.vid_local_preview_btn.clicked.connect(lambda: self._preview_video_source(self.vid_path_ed.text().strip(), is_local=True))
        self.vid_delete_btn = QPushButton(t("vid_delete_btn"))
        self.vid_delete_btn.clicked.connect(self._delete_downloaded_video)
        loc_btns.addWidget(self.vid_browse_btn)
        loc_btns.addWidget(self.vid_local_preview_btn)
        loc_btns.addWidget(self.vid_delete_btn)
        loc_btns.addStretch(1)
        loc_vlay.addLayout(loc_btns)
        self.vid_status_lbl = QLabel("")
        self.vid_status_lbl.setObjectName("MutedHint")
        self.vid_status_lbl.setWordWrap(True)
        loc_vlay.addWidget(self.vid_status_lbl)

        vid_grid.addWidget(link_grp, 0, 0)
        vid_grid.addWidget(loc_grp, 0, 1)

        def _make_vid_preview_slot(title_txt: str) -> dict:
            grp = QGroupBox(title_txt)
            vlay = QVBoxLayout(grp)
            vlay.setSpacing(6)
            ctrl = QHBoxLayout()
            ctrl.setSpacing(8)
            lbl = QLabel("")
            lbl.setObjectName("MutedHint")
            mute_btn = QPushButton("🔇")
            mute_btn.setFixedSize(34, 28)
            stop_btn = QPushButton("■ " + t("vid_stop_btn"))
            stop_btn.setMinimumHeight(28)
            ctrl.addWidget(lbl, 1)
            ctrl.addWidget(mute_btn)
            ctrl.addWidget(stop_btn)
            vlay.addLayout(ctrl)

            player = None
            audio = None
            widget = None
            try:
                from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
                from PySide6.QtMultimediaWidgets import QVideoWidget

                widget = QVideoWidget(grp)
                widget.setMinimumHeight(185)
                widget.setStyleSheet("background-color: #0d0f14; border-radius: 6px;")
                widget.setAspectRatioMode(Qt.KeepAspectRatio)
                vlay.addWidget(widget, 1)

                audio = QAudioOutput(self)
                audio.setMuted(True)
                audio.setVolume(0.6)
                player = QMediaPlayer(self)
                player.setAudioOutput(audio)
                player.setVideoOutput(widget)
                player.errorOccurred.connect(
                    lambda _err, msg, _l=lbl: _l.setText(f"⚠ {msg or 'Impossibile riprodurre il video'}")
                )
                player.mediaStatusChanged.connect(lambda st, _l=lbl: self._on_vid_status_changed(st, _l))
            except Exception:
                pass

            slot = {
                "grp": grp,
                "lbl": lbl,
                "mute_btn": mute_btn,
                "stop_btn": stop_btn,
                "player": player,
                "audio": audio,
                "widget": widget,
            }
            mute_btn.clicked.connect(lambda: self._toggle_preview_mute(slot))
            stop_btn.clicked.connect(lambda: self._stop_video_preview(slot))
            return slot

        self._vid_link_slot = _make_vid_preview_slot(t("vid_link_grp"))
        self._vid_local_slot = _make_vid_preview_slot(t("vid_local_grp"))
        vid_grid.addWidget(self._vid_link_slot["grp"], 1, 0)
        vid_grid.addWidget(self._vid_local_slot["grp"], 1, 1)
        vid_lay.addLayout(vid_grid, 1)

        self.vid_edit_plat_btn = QPushButton(t("vid_mismatch_edit_plat_btn"))
        self.vid_edit_plat_btn.clicked.connect(self._open_edit_platform)
        vid_lay.addWidget(InfoBanner(t("vid_tab_hint"), action_btn=self.vid_edit_plat_btn))

        self.vid_adv_meta_btn = QPushButton(t("vid_adv_meta_btn"))
        self.vid_adv_meta_btn.clicked.connect(self._open_metadata_settings)
        vid_lay.addWidget(InfoBanner(t("vid_tab_auto_hint"), action_btn=self.vid_adv_meta_btn))

        self.vid_url_ed.textChanged.connect(lambda _t: self._sync_video_tab_state())
        self.vid_path_ed.textChanged.connect(lambda _t: self._sync_video_tab_state())
        self._delete_local_video = False
        tabs.addTab(video_tab, t("tab_video"))

        # Tab Override Emulatore
        emu_tab = QWidget()
        emu_lay = QVBoxLayout(emu_tab)
        emu_lay.setSpacing(10)
        emu_lay.addWidget(InfoBanner(t("ge_emu_override_hint")))
        self.emu_override_table = QTableWidget(0, 2)
        self.emu_override_table.setHorizontalHeaderLabels([t("ge_emu_col_use"), t("ge_emu_col_name")])
        self.emu_override_table.setSelectionMode(QTableWidget.NoSelection)
        self.emu_override_table.setFocusPolicy(Qt.NoFocus)
        self.emu_override_table.setEditTriggers(QTableWidget.NoEditTriggers)
        emu_hdr = self.emu_override_table.horizontalHeader()
        emu_hdr.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        emu_hdr.setSectionResizeMode(1, QHeaderView.Stretch)
        self.emu_override_table.verticalHeader().setVisible(False)
        emu_lay.addWidget(self.emu_override_table, 1)
        self.emu_none_lbl = QLabel(t("ge_emu_none_assigned"))
        self.emu_none_lbl.setObjectName("MutedHint")
        self.emu_none_lbl.setVisible(False)
        emu_lay.addWidget(self.emu_none_lbl)
        self._emu_override_radios: list[QRadioButton] = []
        self._emu_platform_default_id: Optional[int] = None
        main_tabs.addTab(emu_tab, t("tab_emu_override"))

        # Barra inferiore Metadati con pulsante Scraper singolo e commento
        scrape_bar = QHBoxLayout()
        self.scrape_btn = QPushButton(t("ge_btn_scrape"))
        self.scrape_btn.setObjectName("AccentButton")
        self.scrape_btn.clicked.connect(self._scrape_now)
        self.scrape_status = QLabel("")
        self.scrape_status.setObjectName("MutedHint")
        scrape_bar.addWidget(self.scrape_btn)
        scrape_bar.addWidget(self.scrape_status, 1)
        meta_lay.addLayout(scrape_bar)
        meta_lay.addWidget(InfoBanner(t("ge_scrape_hint"), font_size="11px"))

        btn_bar = QHBoxLayout()
        btn_bar.addStretch(1)
        self._saved_any = False
        self._saved_snapshot: Optional[tuple] = None
        self.save_btn = QPushButton(t("btn_save"))
        self.save_btn.setObjectName("AccentButton")
        self.save_btn.setEnabled(False)
        self.save_btn.clicked.connect(self._save)
        self.close_btn = QPushButton(t("btn_close"))
        self.close_btn.clicked.connect(self._on_close)
        btn_bar.addWidget(self.save_btn)
        btn_bar.addWidget(self.close_btn)
        lay.addLayout(btn_bar)

        def _on_tab_changed() -> None:
            in_photos = (main_tabs.currentWidget() is meta_tab) and (tabs.currentWidget() is media_tab)
            self.save_btn.setVisible(not in_photos)

        main_tabs.currentChanged.connect(lambda _i: _on_tab_changed())
        tabs.currentChanged.connect(lambda _i: _on_tab_changed())
        _on_tab_changed()
        self.title_ed.setFocus()

        self._load_fields()
        self._saved_snapshot = self._snapshot_fields()
        self._update_dirty_state()
        self._attach_unsaved_guard(
            self,
            lambda: self._saved_snapshot is not None and self._snapshot_fields() != self._saved_snapshot,
            lambda: (self._save(), self.accept()),
        )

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
        ][:2]
        self._sync_photo_summaries()
        self._update_dirty_state()
        self.desc_ed.setPlainText(g["description"])

        self._delete_local_video = False
        vid_local = self.db.resolve(g["video_path"]) if ("video_path" in g.keys() and g["video_path"]) else ""
        has_local_file = bool(vid_local and os.path.isfile(vid_local))
        vid_url = (g["video_url"] if "video_url" in g.keys() else "") or ""
        self.vid_url_ed.setText(vid_url)
        self.vid_path_ed.setText(vid_local if has_local_file else "")
        self._sync_video_tab_state()
        self._load_emu_override_tab(g)

    def _load_emu_override_tab(self, g: sqlite3.Row) -> None:
        self.emu_override_table.setRowCount(0)
        self._emu_override_radios = []
        self._emu_platform_default_id = None
        emus = self.db.effective_platform_emulators(g["platform_id"])
        has_emus = len(emus) > 0
        self.emu_override_table.setVisible(has_emus)
        self.emu_none_lbl.setVisible(not has_emus)
        if not has_emus:
            return
        self._emu_platform_default_id = int(emus[0]["id"])
        game_emu_id = int(g["emulator_id"]) if g["emulator_id"] else None
        valid_ids = {int(e["id"]) for e in emus}
        target_eid = game_emu_id if (game_emu_id in valid_ids) else self._emu_platform_default_id
        for row_idx, e in enumerate(emus):
            eid = int(e["id"])
            self.emu_override_table.insertRow(row_idx)
            rb = QRadioButton()
            rb.setCursor(Qt.PointingHandCursor)
            rb.setChecked(eid == target_eid)
            self._emu_override_radios.append(rb)
            rb.toggled.connect(lambda checked, btn=rb: self._on_emu_override_toggled(btn, checked))
            rb_wrap = QWidget()
            rl = QHBoxLayout(rb_wrap)
            rl.setAlignment(Qt.AlignCenter)
            rl.setContentsMargins(0, 0, 0, 0)
            rl.addWidget(rb)
            label = (
                t("ge_emu_platform_default_tag", name=e["name"])
                if eid == self._emu_platform_default_id
                else e["name"]
            )
            name_it = QTableWidgetItem(label)
            name_it.setFlags(name_it.flags() & ~Qt.ItemIsEditable & ~Qt.ItemIsSelectable)
            name_it.setData(Qt.UserRole, eid)
            self.emu_override_table.setCellWidget(row_idx, 0, rb_wrap)
            self.emu_override_table.setItem(row_idx, 1, name_it)

    def _on_emu_override_toggled(self, active_rb: QRadioButton, checked: bool) -> None:
        if not checked:
            return
        for rb in self._emu_override_radios:
            if rb is not active_rb and rb.isChecked():
                rb.blockSignals(True)
                rb.setChecked(False)
                rb.blockSignals(False)
        self._update_dirty_state()

    def _selected_override_emu_id(self) -> Optional[int]:
        for r in range(self.emu_override_table.rowCount()):
            rad_w = self.emu_override_table.cellWidget(r, 0)
            rad = rad_w.findChild(QRadioButton) if rad_w is not None else None
            if rad is not None and rad.isChecked():
                it = self.emu_override_table.item(r, 1)
                if it is not None:
                    eid = int(it.data(Qt.UserRole))
                    return None if eid == self._emu_platform_default_id else eid
        return None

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
            self._selected_override_emu_id(),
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

    def _on_vid_status_changed(self, status, lbl: Optional[QLabel] = None) -> None:
        if lbl is None:
            return
        try:
            from PySide6.QtMultimedia import QMediaPlayer

            if status == QMediaPlayer.LoadingMedia or status == QMediaPlayer.BufferingMedia:
                lbl.setText(t("ge_vid_loading"))
            elif status == QMediaPlayer.InvalidMedia:
                lbl.setText(t("ge_vid_err"))
        except Exception:
            pass

    def _preview_video_source(self, src: str, is_local: bool) -> None:
        slot = self._vid_local_slot if is_local else self._vid_link_slot
        player = slot.get("player")
        lbl = slot.get("lbl")
        if player is None or not src:
            return
        qurl = QUrl.fromLocalFile(src) if is_local else QUrl(src)
        if not qurl.isValid():
            return
        player.stop()
        player.setSource(qurl)
        player.play()
        if lbl is not None:
            lbl.setText(os.path.basename(src) if is_local else src)

    def _stop_video_preview(self, slot: Optional[dict] = None) -> None:
        slots = [slot] if slot is not None else [
            getattr(self, "_vid_link_slot", None),
            getattr(self, "_vid_local_slot", None),
        ]
        for s in slots:
            if not s:
                continue
            player = s.get("player")
            if player is not None:
                try:
                    player.stop()
                    player.setSource(QUrl())
                except Exception:
                    pass
            lbl = s.get("lbl")
            if lbl is not None:
                lbl.setText("")

    def _toggle_preview_mute(self, slot: dict) -> None:
        audio = slot.get("audio")
        btn = slot.get("mute_btn")
        if audio is None or btn is None:
            return
        muted = not audio.isMuted()
        audio.setMuted(muted)
        btn.setText("🔇" if muted else "🔊")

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

    def _sync_photo_summaries(self) -> None:
        def _upd(ed: QLineEdit, thumb: _ScaledPreviewLabel, status: QLabel) -> None:
            p = ed.text().strip()
            if p and os.path.isfile(p):
                pix = QPixmap(p)
                if not pix.isNull():
                    thumb.setPreviewPixmap(pix)
                    status.setText(f"{pix.width()}×{pix.height()} px")
                    return
            thumb.setPreviewPixmap(None)
            status.setText(t("ge_no_img"))

        if hasattr(self, "_box_thumb_lbl"):
            _upd(self.box_ed, self._box_thumb_lbl, self._box_status_lbl)
        if hasattr(self, "_logo_thumb_lbl"):
            _upd(self.logo_ed, self._logo_thumb_lbl, self._logo_status_lbl)
        if hasattr(self, "_shot_thumb_lbls"):
            shots = []
            if self.shot_ed.text().strip() and os.path.isfile(self.shot_ed.text().strip()):
                shots.append(self.shot_ed.text().strip())
            for ep in self._extra_shots:
                if ep and os.path.isfile(ep) and len(shots) < 3:
                    shots.append(ep)
            for idx, lbl in enumerate(self._shot_thumb_lbls):
                if idx < len(shots):
                    pix = QPixmap(shots[idx])
                    lbl.setPreviewPixmap(pix if not pix.isNull() else None)
                else:
                    lbl.setPreviewPixmap(None)
            self._shot_status_lbl.setText(
                t("ge_shots_count", n=len(shots)) if shots else t("ge_no_shots")
            )

    def _make_subdlg_top_bar(self, dlg: QDialog) -> QWidget:
        top_w = QWidget(dlg)
        top_lay = QHBoxLayout(top_w)
        top_lay.setContentsMargins(0, 0, 0, 0)
        top_lay.setSpacing(10)
        dlg._browser_state_cb = self._browser_state_cb  # type: ignore[attr-defined]
        close_browser_btn = QPushButton(t("btn_close_browser"))
        close_browser_btn.setObjectName("AccentButton")
        close_browser_btn.setEnabled(False)
        close_browser_btn.setToolTip(t("ge_close_browser_photos_tip"))
        close_browser_btn.clicked.connect(lambda: _close_side_by_side_browser(dlg))
        drop_hint = InfoBanner(t("ge_drop_hint_extra"))
        drop_hint.setVisible(False)
        top_lay.addWidget(close_browser_btn)
        top_lay.addWidget(drop_hint, 1)
        top_w.setVisible(False)
        self._subdlg_top_bars.append(top_w)
        self._close_browser_btns.append(close_browser_btn)
        self._drop_hints.append(drop_hint)
        return top_w

    def _attach_unsaved_guard(self, dlg: QDialog, is_dirty_fn, on_save_fn) -> None:
        orig_reject = dlg.reject

        def _guarded_reject() -> None:
            if is_dirty_fn():
                box = QMessageBox(dlg)
                box.setIcon(QMessageBox.Question)
                box.setWindowTitle(t("ge_unsaved_title"))
                box.setText(t("ge_unsaved_msg"))
                box.setStandardButtons(QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel)
                box.setDefaultButton(QMessageBox.Yes)
                box.setButtonText(QMessageBox.Yes, t("btn_yes"))
                box.setButtonText(QMessageBox.No, t("btn_no"))
                box.setButtonText(QMessageBox.Cancel, t("btn_cancel_short"))
                ans = box.exec()
                if ans == QMessageBox.Cancel:
                    return
                if ans == QMessageBox.Yes:
                    on_save_fn()
                    return
            orig_reject()

        dlg.reject = _guarded_reject  # type: ignore[method-assign]

    def _open_single_media_dialog(self, title_txt: str, card: QFrame) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle(title_txt)
        dlg.setMinimumSize(520, 560)
        dlg.resize(560, 600)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(14, 14, 14, 14)
        lay.setSpacing(10)

        top_w = self._make_subdlg_top_bar(dlg)
        lay.addWidget(top_w)
        lay.addWidget(card, 1)

        is_logo = card is self._logo_card
        prev_path = self.logo_ed.text() if is_logo else self.box_ed.text()
        prev_ox = float(self.logo_prev.offset_x) if (is_logo and hasattr(self, "logo_prev")) else 0.5
        prev_oy = float(self.logo_prev.offset_y) if (is_logo and hasattr(self, "logo_prev")) else 0.0
        prev_crop = bool(self.logo_crop_chk.isChecked()) if (is_logo and hasattr(self, "logo_crop_chk")) else False
        col_name = "logo_path" if is_logo else "boxart_path"

        def _is_dirty() -> bool:
            if is_logo:
                cur_ox = float(self.logo_prev.offset_x) if hasattr(self, "logo_prev") else 0.5
                cur_oy = float(self.logo_prev.offset_y) if hasattr(self, "logo_prev") else 0.0
                cur_crop = bool(self.logo_crop_chk.isChecked()) if hasattr(self, "logo_crop_chk") else False
                return (
                    self.logo_ed.text() != prev_path
                    or round(cur_ox, 4) != round(prev_ox, 4)
                    or round(cur_oy, 4) != round(prev_oy, 4)
                    or cur_crop != prev_crop
                )
            return self.box_ed.text() != prev_path

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        sub_save_btn = QPushButton(t("btn_save"))
        sub_save_btn.setObjectName("AccentButton")
        sub_save_btn.setEnabled(False)

        def _refresh_sub_save() -> None:
            sub_save_btn.setEnabled(_is_dirty())

        if is_logo:
            self.logo_ed.textChanged.connect(_refresh_sub_save)
            if hasattr(self, "logo_prev") and hasattr(self.logo_prev, "offsets_changed"):
                self.logo_prev.offsets_changed.connect(_refresh_sub_save)
            if hasattr(self, "logo_crop_chk"):
                self.logo_crop_chk.toggled.connect(_refresh_sub_save)
        else:
            self.box_ed.textChanged.connect(_refresh_sub_save)

        def _on_sub_save() -> None:
            self._save()
            dlg.accept()

        sub_save_btn.clicked.connect(_on_sub_save)
        close_btn = QPushButton(t("btn_close"))
        close_btn.clicked.connect(dlg.reject)
        btn_row.addWidget(sub_save_btn)
        btn_row.addWidget(close_btn)
        lay.addLayout(btn_row)

        self._attach_unsaved_guard(dlg, _is_dirty, _on_sub_save)

        prev_sub = self._active_media_subdlg
        self._active_media_subdlg = dlg
        try:
            res = dlg.exec()
            if res != QDialog.Accepted:
                g_cur = self.db.get_game(self.game_id)
                cur_db_val = (g_cur[col_name] or "") if g_cur is not None else ""
                restore_path = prev_path if (cur_db_val or not prev_path or os.path.isfile(prev_path)) else ""
                if not cur_db_val and prev_path:
                    # L'immagine e' stata eliminata definitivamente col cestino: non ripristinare
                    restore_path = ""
                self._loading_fields = True
                try:
                    if is_logo:
                        self.logo_ed.setText(restore_path)
                        if hasattr(self, "logo_prev"):
                            self.logo_prev.setOffsets(prev_ox, prev_oy)
                        if hasattr(self, "logo_crop_chk"):
                            self.logo_crop_chk.setChecked(prev_crop)
                    else:
                        self.box_ed.setText(restore_path)
                finally:
                    self._loading_fields = False
        finally:
            try:
                if is_logo:
                    self.logo_ed.textChanged.disconnect(_refresh_sub_save)
                    if hasattr(self, "logo_prev") and hasattr(self.logo_prev, "offsets_changed"):
                        self.logo_prev.offsets_changed.disconnect(_refresh_sub_save)
                    if hasattr(self, "logo_crop_chk"):
                        self.logo_crop_chk.toggled.disconnect(_refresh_sub_save)
                else:
                    self.box_ed.textChanged.disconnect(_refresh_sub_save)
            except (TypeError, RuntimeError):
                pass
            _close_side_by_side_browser(dlg)
            self._active_media_subdlg = prev_sub
            self._media_cards_bin.layout().addWidget(card)
            self._subdlg_top_bars = [w for w in self._subdlg_top_bars if w is not top_w]
            self._close_browser_btns = [b for b in self._close_browser_btns if b.parent() is not top_w]
            self._drop_hints = [h for h in self._drop_hints if h.parent() is not top_w]
            self._sync_photo_summaries()
            self._update_dirty_state()

    def _open_screenshots_dialog(self) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle(t("mf_screenshot"))
        dlg.setMinimumSize(860, 520)
        dlg.resize(980, 540)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(14, 14, 14, 14)
        lay.setSpacing(10)

        top_w = self._make_subdlg_top_bar(dlg)
        lay.addWidget(top_w)

        slots_lay = QHBoxLayout()
        slots_lay.setContentsMargins(0, 0, 0, 0)
        slots_lay.setSpacing(12)
        lay.addLayout(slots_lay, 1)

        img_filter = f"Immagini ({' '.join('*' + e for e in IMAGE_EXTS)});;Tutti (*.*)"
        _btn_dis_css = "QPushButton:disabled { background-color: #13161c; color: #475569; border: 1px solid #202530; }"

        current_shots: list[str] = []
        if self.shot_ed.text().strip():
            current_shots.append(self.shot_ed.text().strip())
        for ep in self._extra_shots:
            if ep and len(current_shots) < 3:
                current_shots.append(ep)

        slot_editors: list[QLineEdit] = []
        local_google_btns: list[QPushButton] = []

        def _sync_shots_back() -> None:
            vals = [ed.text().strip() for ed in slot_editors if ed.text().strip()][:3]
            self.shot_ed.setText(vals[0] if vals else "")
            self._extra_shots = vals[1:3]
            self._sync_photo_summaries()
            self._update_dirty_state()

        prev_state = {"shot": self.shot_ed.text(), "extra": list(self._extra_shots)}

        def _is_shots_dirty() -> bool:
            return self.shot_ed.text() != prev_state["shot"] or list(self._extra_shots) != prev_state["extra"]

        def _refresh_shots_save() -> None:
            sub_save_btn.setEnabled(_is_shots_dirty())

        def _clear_shot_slot(ed: QLineEdit, slot_title: str) -> None:
            cur_path = ed.text().strip()
            if not cur_path:
                return
            g = self.db.get_game(self.game_id)
            if g is None:
                return
            box = QMessageBox(dlg)
            box.setIcon(QMessageBox.Warning)
            box.setWindowTitle(t("ge_del_img_title"))
            box.setText(t("ge_del_img_msg", slot=slot_title, title=g["title"]))
            box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
            box.setDefaultButton(QMessageBox.No)
            box.setButtonText(QMessageBox.Yes, t("btn_yes"))
            box.setButtonText(QMessageBox.No, t("btn_no"))
            if box.exec() != QMessageBox.Yes:
                return

            was_sub_dirty = _is_shots_dirty()
            was_main_dirty = hasattr(self, "save_btn") and self.save_btn.isEnabled()

            media_root = os.path.normpath(os.path.abspath(os.path.join(self.db.root, "media")))
            cur_norm = os.path.normpath(os.path.abspath(cur_path))
            try:
                if os.path.commonpath([cur_norm, media_root]) == media_root and os.path.isfile(cur_norm):
                    os.remove(cur_norm)
            except (ValueError, OSError):
                pass

            ed.clear()
            _sync_shots_back()

            def _stored_if_in_media(p: str) -> str:
                if not p:
                    return ""
                pn = os.path.normpath(os.path.abspath(p))
                try:
                    if os.path.commonpath([pn, media_root]) == media_root:
                        return self.db.store(pn)
                except ValueError:
                    pass
                return ""

            new_main_stored = _stored_if_in_media(self.shot_ed.text().strip())
            new_extra_stored = [s for s in (_stored_if_in_media(x) for x in self._extra_shots) if s]
            self.db.update_game(
                self.game_id,
                screenshot_path=new_main_stored,
                extra_screenshots=json.dumps(new_extra_stored),
            )

            if not was_sub_dirty:
                prev_state["shot"] = self.shot_ed.text()
                prev_state["extra"] = list(self._extra_shots)
            if not was_main_dirty and self._saved_snapshot is not None:
                self._saved_snapshot = self._snapshot_fields()

            self.metadata_cleared = True
            self.scrape_status.setText(t("ge_img_deleted", slot=slot_title))
            _refresh_shots_save()
            self._update_dirty_state()

        def _build_slot(idx: int) -> None:
            slot_title = t("ge_shot_slot_n", n=idx + 1)
            _norm_css = "QFrame#MediaCard { background: #191d26; border: 1px solid #2b313e; border-radius: 8px; }"
            _hover_css = "QFrame#MediaCard { background: #212632; border: 2px dashed #f58a1f; border-radius: 8px; }"
            card = _DropImageCard(normal_style=_norm_css, hover_style=_hover_css)
            card.setObjectName("MediaCard")
            card.setToolTip(t("ge_slot_drop_tip", slot=slot_title))
            c_lay = QVBoxLayout(card)
            c_lay.setContentsMargins(10, 10, 10, 10)
            c_lay.setSpacing(6)

            hdr = QLabel(slot_title)
            hdr.setStyleSheet("font-weight: bold; font-size: 13px; color: #e8ecf4; border: none; background: transparent;")
            c_lay.addWidget(hdr)

            ed = QLineEdit()
            ed.setVisible(False)
            card.image_dropped.connect(ed.setText)

            btn_row = QHBoxLayout()
            btn_row.setSpacing(6)
            browse_btn = QPushButton(t("btn_browse"))
            browse_btn.setToolTip(t("ge_slot_browse_tip", slot=slot_title))
            web_btn = QPushButton(t("btn_google"))
            web_btn.setStyleSheet(_btn_dis_css)
            web_btn.setToolTip(t("ge_slot_google_tip", slot=slot_title))
            self._google_btns.append(web_btn)
            local_google_btns.append(web_btn)
            del_btn = QPushButton("")
            del_btn.setIcon(make_trash_icon(16))
            del_btn.setIconSize(QSize(16, 16))
            del_btn.setFixedWidth(34)
            del_btn.setStyleSheet("padding: 5px; " + _btn_dis_css)
            del_btn.setEnabled(False)
            del_btn.setToolTip(t("ge_slot_del_tip", slot=slot_title))
            btn_row.addWidget(browse_btn)
            btn_row.addWidget(web_btn)
            btn_row.addWidget(del_btn)
            btn_row.addStretch(1)
            c_lay.addLayout(btn_row)

            dim_lbl = QLabel(t("ge_no_img"))
            dim_lbl.setObjectName("MutedHint")
            dim_lbl.setStyleSheet("border: none; background: transparent; font-size: 11px;")
            c_lay.addWidget(dim_lbl)

            prev_lbl = _ScaledPreviewLabel(t("ge_drag_img_placeholder"))
            prev_lbl.setMinimumHeight(220)
            prev_lbl.setStyleSheet(
                "background: #12151c; border: 1px dashed #2b313e; border-radius: 6px; color: #6c7486;"
            )
            c_lay.addWidget(prev_lbl, 1)

            def _browse() -> None:
                start_dir = os.path.dirname(ed.text()) if ed.text() and os.path.isfile(ed.text()) else ""
                path, _ = QFileDialog.getOpenFileName(
                    dlg, t("ge_select_slot_title", slot=slot_title), start_dir, img_filter
                )
                if path:
                    ed.setText(path)

            browse_btn.clicked.connect(_browse)
            web_btn.clicked.connect(lambda: self._pick_from_google("screenshots", ed))
            del_btn.clicked.connect(lambda: _clear_shot_slot(ed, slot_title))
            ed.textChanged.connect(lambda: (
                del_btn.setEnabled(bool(ed.text().strip())),
                self._refresh_media_preview(ed, dim_lbl, prev_lbl, QSize(300, 260)),
                _sync_shots_back(),
            ))

            slot_editors.append(ed)
            slots_lay.addWidget(card, 1)

        for i in range(3):
            _build_slot(i)
            if i < len(current_shots):
                slot_editors[i].setText(current_shots[i])

        footer_row = QHBoxLayout()
        footer_row.addStretch(1)
        sub_save_btn = QPushButton(t("btn_save"))
        sub_save_btn.setObjectName("AccentButton")
        sub_save_btn.setEnabled(False)

        def _on_shots_save() -> None:
            _sync_shots_back()
            self._save()
            dlg.accept()

        sub_save_btn.clicked.connect(_on_shots_save)
        close_btn = QPushButton(t("btn_close"))
        close_btn.clicked.connect(dlg.reject)
        footer_row.addWidget(sub_save_btn)
        footer_row.addWidget(close_btn)
        lay.addLayout(footer_row)

        for ed in slot_editors:
            ed.textChanged.connect(_refresh_shots_save)

        self._attach_unsaved_guard(dlg, _is_shots_dirty, _on_shots_save)

        prev_sub = self._active_media_subdlg
        self._active_media_subdlg = dlg
        try:
            res = dlg.exec()
            if res != QDialog.Accepted:
                self.shot_ed.setText(prev_state["shot"])
                self._extra_shots = list(prev_state["extra"])
        finally:
            _close_side_by_side_browser(dlg)
            self._active_media_subdlg = prev_sub
            self._google_btns = [b for b in self._google_btns if b not in local_google_btns]
            self._subdlg_top_bars = [w for w in self._subdlg_top_bars if w is not top_w]
            self._close_browser_btns = [b for b in self._close_browser_btns if b.parent() is not top_w]
            self._drop_hints = [h for h in self._drop_hints if h.parent() is not top_w]
            self._sync_photo_summaries()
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
        for h in self._drop_hints:
            try:
                h.setText(t("ge_drop_hint_slot"))
            except RuntimeError:
                pass
        _open_browser_side_by_side(
            self._active_media_subdlg or self,
            f"{title} {plat_name} {suffix}".strip(),
        )

    def _open_metadata_settings(self) -> None:
        g = self.db.get_game(self.game_id)
        plat_id = g["platform_id"] if g else None
        if plat_id is not None:
            cur_p = self.db.get_platform(plat_id)
            while cur_p is not None and ("parent_id" in cur_p.keys()) and cur_p["parent_id"]:
                cur_p = self.db.get_platform(cur_p["parent_id"])
            if cur_p is not None:
                plat_id = cur_p["id"]
        meta_w = MetadataSettingsWidget(Config(self.db.root), self, db=self.db, default_platform_id=plat_id)
        meta_w.setVisible(False)
        try:
            meta_w.open_advanced_dialog()
        finally:
            meta_w.deleteLater()

    def _scrape_now(self) -> None:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle(t("ge_scrape_choice_title"))
        box.setText(t("ge_scrape_choice_msg"))
        btn_missing = box.addButton(t("ge_scrape_only_missing"), QMessageBox.AcceptRole)
        btn_overwrite = box.addButton(t("ge_scrape_overwrite_all"), QMessageBox.YesRole)
        btn_cancel = box.addButton(t("btn_cancel_short"), QMessageBox.RejectRole)
        box.setDefaultButton(btn_missing)
        box.exec()
        clicked = box.clickedButton()
        if clicked is None or clicked is btn_cancel:
            return
        overwrite_all = clicked is btn_overwrite

        self.scrape_btn.setEnabled(False)
        self.scrape_status.setText(t("ge_scraping"))
        self.worker = SingleScrapeWorker(self.db.root, self.game_id, overwrite_manual=overwrite_all)
        self.worker.finished_scrape.connect(self._on_scraped)
        self.worker.start()

    def _on_scraped(self, ok: bool, msg: str) -> None:
        self.scrape_btn.setEnabled(True)
        self.scrape_status.setText(msg)
        if ok:
            was_dirty = self._saved_snapshot is not None and self._snapshot_fields() != self._saved_snapshot
            self._load_fields()
            if not was_dirty:
                self._saved_snapshot = self._snapshot_fields()
            self._saved_any = True
            self._update_dirty_state()

    def _clear_single_image(self, col: str, label: str, target_ed: QLineEdit) -> None:
        g = self.db.get_game(self.game_id)
        if g is None:
            return
        if not target_ed.text().strip() and not g[col]:
            return
        box = QMessageBox(self._active_media_subdlg or self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle(t("ge_del_img_title"))
        box.setText(t("ge_del_img_msg", slot=label, title=g["title"]))
        box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
        box.setDefaultButton(QMessageBox.No)
        box.setButtonText(QMessageBox.Yes, t("btn_yes"))
        box.setButtonText(QMessageBox.No, t("btn_no"))
        if box.exec() != QMessageBox.Yes:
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
            emulator_id=self._selected_override_emu_id(),
            scraped=2,
        )
        self._saved_any = True
        self._delete_local_video = False
        self._loading_fields = True
        try:
            if box_stored:
                self.box_ed.setText(self.db.resolve(box_stored))
            if logo_stored:
                self.logo_ed.setText(self.db.resolve(logo_stored))
            if shot_stored:
                self.shot_ed.setText(self.db.resolve(shot_stored))
            if vid_stored:
                self.vid_path_ed.setText(self.db.resolve(vid_stored))
        finally:
            self._loading_fields = False
        self._saved_snapshot = self._snapshot_fields()
        self._update_dirty_state()

    def done(self, r: int) -> None:
        self._stop_video_preview()
        w = getattr(self, "worker", None)
        if w is not None and w.isRunning():
            w.wait(2000)
        super().done(r)


