"""
dialogs/settings.py - Impostazioni, backup/ripristino, aspetto, blocco layout e preferiti.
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
from PySide6.QtCore import QByteArray, QObject, QPointF, QRect, QRectF, QRunnable, QSize, Qt, QThread, QThreadPool, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QImage, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer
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
from ui.widgets import InfoBanner, make_console_mode_icon, make_new_folder_icon

from .media_helpers import _password_row, ask_yes_no, attach_unsaved_guard, make_trash_icon
from .scraper_dialogs import MetadataSettingsWidget


class SettingsDialog(QDialog):
    """Finestra autonoma (mantenuta per compatibilità; usa MetadataSettingsWidget)."""

    def __init__(self, parent: QWidget, config: Config):
        super().__init__(parent)
        self.setWindowTitle(t("meta_tab_settings"))
        self.resize(920, 720)
        lay = QVBoxLayout(self)
        self.widget = MetadataSettingsWidget(config, self, standalone=True)
        lay.addWidget(self.widget, 1)
        btns = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        ra_save_btn = btns.button(QDialogButtonBox.Save)
        if ra_save_btn is not None:
            ra_save_btn.setText(t("dlg_btn_save"))
            ra_save_btn.setObjectName("AccentButton")
        if btns.button(QDialogButtonBox.Cancel):
            btns.button(QDialogButtonBox.Cancel).setText(t("dlg_btn_close"))
        btns.accepted.connect(self._save)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

        init_ra = (self.ra_user_ed.text(), self.ra_key_ed.text())

        def _upd_ra_save() -> None:
            if ra_save_btn is not None:
                ra_save_btn.setEnabled((self.ra_user_ed.text(), self.ra_key_ed.text()) != init_ra)

        self.ra_user_ed.textChanged.connect(lambda _t: _upd_ra_save())
        self.ra_key_ed.textChanged.connect(lambda _t: _upd_ra_save())
        _upd_ra_save()
        attach_unsaved_guard(
            self,
            lambda: (self.ra_user_ed.text(), self.ra_key_ed.text()) != init_ra,
            self._save,
        )

    def _save(self) -> None:
        self.widget.save_to_config()
        self.accept()


class _BackupRestoreWorker(QThread):
    progress = Signal(int, int, str)
    done_ok = Signal(dict)
    done_err = Signal(str)

    def __init__(self, mode: str, db: Database, zip_path: str):
        super().__init__()
        self.mode = mode  # "backup" | "restore"
        self.db = db
        self.zip_path = zip_path

    def run(self) -> None:
        try:
            if self.mode == "backup":
                res = create_backup(
                    self.db,
                    self.zip_path,
                    progress_cb=lambda d, t, m: self.progress.emit(d, t, m),
                )
            else:
                res = restore_backup(
                    self.db.root,
                    self.zip_path,
                    progress_cb=lambda d, t, m: self.progress.emit(d, t, m),
                )
            self.done_ok.emit(res)
        except Exception as exc:
            self.done_err.emit(str(exc))


class BackupRestoreDialog(QDialog):
    """Finestra per creare un backup completo portabile (.zip) e ripristinarlo su una nuova versione."""

    def __init__(self, parent: QWidget, db: Database, config: Config):
        super().__init__(parent)
        self.db = db
        self.config = config
        self.restored = False
        self._worker: Optional[_BackupRestoreWorker] = None

        self.setWindowTitle(t("backup_title"))
        self.resize(560, 360)

        lay = QVBoxLayout(self)
        lay.setSpacing(12)

        title = QLabel(t("backup_heading"))
        title.setStyleSheet("font-size: 13pt; font-weight: bold; color: #f58a1f;")
        lay.addWidget(title)

        info = InfoBanner(t("backup_info"))
        lay.addWidget(info)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        self.backup_btn = QPushButton(t("backup_btn_create"))
        self.backup_btn.setObjectName("AccentButton")
        self.backup_btn.setMinimumHeight(38)
        self.backup_btn.clicked.connect(self._start_backup)

        self.restore_btn = QPushButton(t("backup_btn_restore"))
        self.restore_btn.setMinimumHeight(38)
        self.restore_btn.clicked.connect(self._start_restore)

        btn_row.addWidget(self.backup_btn, 1)
        btn_row.addWidget(self.restore_btn, 1)
        lay.addLayout(btn_row)

        self.pbar = QProgressBar()
        self.pbar.setValue(0)
        self.pbar.setVisible(False)
        lay.addWidget(self.pbar)

        self.status_lbl = QLabel("")
        self.status_lbl.setObjectName("MutedHint")
        self.status_lbl.setWordWrap(True)
        lay.addWidget(self.status_lbl)

        lay.addStretch(1)

        btns = QDialogButtonBox(QDialogButtonBox.Close)
        self.close_btn = btns.button(QDialogButtonBox.Close)
        if self.close_btn is not None:
            self.close_btn.setText(t("dlg_btn_close"))
        btns.rejected.connect(self.accept)
        lay.addWidget(btns)

    def _set_busy(self, busy: bool) -> None:
        self.backup_btn.setEnabled(not busy)
        self.restore_btn.setEnabled(not busy)
        self.close_btn.setEnabled(not busy)
        self.pbar.setVisible(busy)

    def reject(self) -> None:
        w = getattr(self, "_worker", None)
        if w is not None and w.isRunning():
            return
        super().reject()

    def closeEvent(self, event) -> None:
        w = getattr(self, "_worker", None)
        if w is not None and w.isRunning():
            event.ignore()
            return
        super().closeEvent(event)

    def _start_backup(self) -> None:
        import datetime

        default_name = f"EasyLauncher_Backup_{datetime.datetime.now():%Y%m%d_%H%M%S}.zip"
        default_path = os.path.join(self.db.root, default_name)
        zip_path, _ = QFileDialog.getSaveFileName(
            self,
            t("bk_save_dlg_title"),
            default_path,
            t("bk_zip_filter"),
        )
        if not zip_path:
            return
        if not zip_path.lower().endswith(".zip"):
            zip_path += ".zip"

        self.config.save()
        self._set_busy(True)
        self.pbar.setRange(0, 0)
        self.status_lbl.setText(t("bk_creating"))

        self._worker = _BackupRestoreWorker("backup", self.db, zip_path)
        self._worker.progress.connect(self._on_progress)
        self._worker.done_ok.connect(lambda res: self._on_backup_ok(res, zip_path))
        self._worker.done_err.connect(self._on_error)
        self._worker.start()

    def _start_restore(self) -> None:
        zip_path, _ = QFileDialog.getOpenFileName(
            self,
            t("bk_open_dlg_title"),
            self.db.root,
            t("bk_zip_filter"),
        )
        if not zip_path:
            return
        try:
            manifest = inspect_backup(zip_path)
        except Exception as exc:
            QMessageBox.warning(self, t("bk_invalid_title"), t("bk_invalid_msg", err=exc))
            return

        created = manifest.get("created_at", "") or t("bk_unknown_date")
        msg = t(
            "bk_confirm_msg",
            created=created,
            platforms=manifest.get("platforms", "?"),
            games=manifest.get("games", "?"),
            favorites=manifest.get("favorites", "?"),
            emulators=manifest.get("emulators", "?"),
            files=manifest.get("files", "?"),
        )
        if not ask_yes_no(self, t("bk_confirm_title"), msg, default=QMessageBox.No):
            return

        # Chiude tutte le connessioni DB prima di sostituire i file
        self.db.close_all()
        self._set_busy(True)
        self.pbar.setRange(0, 0)
        self.status_lbl.setText(t("bk_restoring"))

        self._worker = _BackupRestoreWorker("restore", self.db, zip_path)
        self._worker.progress.connect(self._on_progress)
        self._worker.done_ok.connect(self._on_restore_ok)
        self._worker.done_err.connect(self._on_error)
        self._worker.start()

    def _on_progress(self, done: int, total: int, msg: str) -> None:
        self.pbar.setRange(0, max(total, 1))
        self.pbar.setValue(min(done, max(total, 1)))
        self.status_lbl.setText(f"[{done}/{total}] {msg}")

    def _on_backup_ok(self, res: dict, zip_path: str) -> None:
        self._set_busy(False)
        size_mb = os.path.getsize(zip_path) / (1024 * 1024) if os.path.isfile(zip_path) else 0.0
        summary = t(
            "bk_done_summary",
            size_mb=size_mb,
            name=os.path.basename(zip_path),
            platforms=res.get("platforms", 0),
            games=res.get("games", 0),
            favorites=res.get("favorites", 0),
            files=res.get("files", 0),
        )
        self.status_lbl.setText(summary)
        QMessageBox.information(self, t("bk_done_title"), t("bk_done_path", summary=summary, path=zip_path))

    def _on_restore_ok(self, res: dict) -> None:
        # Riapre e migra il DB ripristinato e ricarica la configurazione
        try:
            self.db._migrate()
            self.config.load()
        except Exception as exc:
            self._on_error(t("bk_reopen_err", err=exc))
            return

        self.restored = True
        self._set_busy(False)
        summary = t(
            "bk_restore_summary",
            platforms=res.get("platforms", "?"),
            games=res.get("games", "?"),
            favorites=res.get("favorites", "?"),
        )
        self.status_lbl.setText(summary)
        QMessageBox.information(self, t("bk_restore_done_title"), summary)

    def _on_error(self, err: str) -> None:
        try:
            self.db._migrate()
        except Exception:
            pass
        self._set_busy(False)
        self.status_lbl.setText(t("bk_err_prefix", err=err))
        QMessageBox.critical(self, t("bk_err_title"), err)


class AppearanceDialog(QDialog):
    """Finestra per personalizzare profili, tema (scuro/bianco), colore selezione, sfondi e linee divisorie."""

    _DEFAULT_APPEARANCE = {
        "theme": "dark",
        "accent_color": "#f58a1f",
        "divider_color": "#1a4b25",
        "divider_transparent": True,
        "menubar_color": "",
        "card_color": "",
        "bg_unified_enabled": False,
        "bg_unified": "",
        "bg_color_unified": "",
        "bg_dynamic_blur": True,
        "bg_dynamic_left": True,
        "bg_dynamic_center": True,
        "bg_dynamic_right": True,
        "bg_dynamic_blur_radius": 38,
        "bg_dynamic_blur_intensity": 43,
        "bg_left": "",
        "bg_center": "",
        "bg_right": "",
        "bg_color_left": "",
        "bg_color_center": "",
        "bg_color_right": "",
        "bs_theme": "dark",
        "bs_detail_layout": "classic",
        "bs_accent_color": "#f58a1f",
        "bs_bar_color": "",
        "bs_card_color": "",
        "bs_bg_dynamic_blur": True,
        "bs_bg_dynamic_blur_radius": 38,
        "bs_bg_dynamic_blur_intensity": 35,
        "bs_bg_image": "",
        "bs_bg_color": "",
    }

    def __init__(self, parent: QWidget, db: Database, config: Config, on_apply=None, on_blur_live=None):
        super().__init__(parent)
        self.db = db
        self.config = config
        self._on_apply = on_apply
        self._on_blur_live = on_blur_live
        self._closing_confirmed = False
        self._blur_live_timer = QTimer(self)
        self._blur_live_timer.setSingleShot(True)
        self._blur_live_timer.setInterval(35)
        self._blur_live_timer.timeout.connect(self._run_blur_live)
        self._blur_save_timer = QTimer(self)
        self._blur_save_timer.setSingleShot(True)
        self._blur_save_timer.setInterval(220)
        self._blur_save_timer.timeout.connect(self._emit_apply)

        self.setWindowTitle(t("app_title"))
        self.resize(700, 660)
        self.setMinimumSize(640, 580)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(10)
        norm_lay = lay

        def _make_sec_card(title_text: str = "") -> tuple[QFrame, QVBoxLayout, Optional[QLabel]]:
            card = QFrame()
            card.setObjectName("AppSectionCard")
            c_lay = QVBoxLayout(card)
            c_lay.setContentsMargins(14, 10, 14, 12)
            c_lay.setSpacing(8)
            ttl = None
            if title_text:
                ttl = QLabel(title_text)
                ttl.setObjectName("AppSectionTitle")
                c_lay.addWidget(ttl)
            return card, c_lay, ttl

        # 1) Sezione Profilo e Tema
        self.top_frame, top_lay, _ = _make_sec_card()
        prof_row = QHBoxLayout()
        prof_lbl = QLabel(t("app_profile_lbl"))
        prof_lbl.setStyleSheet("font-weight: bold;")
        self.profile_cb = QComboBox()
        self.profile_cb.currentIndexChanged.connect(self._on_profile_changed)
        prof_row.addWidget(prof_lbl)
        prof_row.addWidget(self.profile_cb, 1)
        top_lay.addLayout(prof_row)

        theme_row = QHBoxLayout()
        theme_lbl = QLabel(t("app_theme_lbl"))
        theme_lbl.setStyleSheet("font-weight: bold;")
        self.theme_cb = QComboBox()
        self.theme_cb.addItem(t("app_theme_dark"), "dark")
        self.theme_cb.addItem(t("app_theme_light"), "light")
        cur_theme = self.config.get("theme", "dark")
        idx = self.theme_cb.findData(cur_theme)
        if idx >= 0:
            self.theme_cb.setCurrentIndex(idx)
        self.theme_cb.currentIndexChanged.connect(self._on_theme_changed)
        theme_row.addWidget(theme_lbl)
        theme_row.addWidget(self.theme_cb, 1)
        top_lay.addLayout(theme_row)
        norm_lay.addWidget(self.top_frame)

        # 2) Sezione Sfondo (Sfondo sfocato dinamico in alto + sfondi statici/uniformato sotto)
        self.bg_frame, bg_card_lay, self._bg_title_lbl = _make_sec_card(t("app_bg_group"))
        bg_grid = QGridLayout()
        bg_grid.setContentsMargins(0, 0, 0, 0)
        bg_grid.setVerticalSpacing(7)
        bg_grid.setHorizontalSpacing(8)
        self._bg_labels: dict[str, tuple[QFrame, QLabel]] = {}
        self._bg_clear_btns: dict[str, QPushButton] = {}
        self._unified_controls: list[QWidget] = []
        self._per_section_widgets: list[QWidget] = []
        self._per_section_rows: dict[str, list[QWidget]] = {}

        def _make_val_cell() -> tuple[QWidget, QFrame, QLabel]:
            box = QWidget()
            hl = QHBoxLayout(box)
            hl.setContentsMargins(0, 0, 0, 0)
            hl.setSpacing(8)
            sw = QFrame()
            sw.setFixedSize(16, 16)
            sw.setVisible(False)
            lb = QLabel("")
            lb.setObjectName("MutedHint")
            hl.addWidget(sw)
            hl.addWidget(lb, 1)
            box.setMinimumWidth(160)
            return box, sw, lb

        # Sfondo sfocato dinamico IN ALTO
        dyn_hdr = QWidget()
        dyn_hdr_hl = QHBoxLayout(dyn_hdr)
        dyn_hdr_hl.setContentsMargins(0, 0, 0, 0)
        dyn_hdr_hl.setSpacing(12)
        self.dyn_blur_cb = QCheckBox(t("app_bg_dynamic_blur"))
        self.dyn_blur_cb.setStyleSheet("font-weight: bold;")
        self.dyn_blur_cb.setChecked(bool(self.config.get("bg_dynamic_blur", True)))
        self.dyn_blur_cb.toggled.connect(self._on_dyn_blur_toggled)
        self.dyn_left_cb = QCheckBox(t("app_bg_dyn_left"))
        self.dyn_left_cb.setChecked(bool(self.config.get("bg_dynamic_left", False)))
        self.dyn_left_cb.toggled.connect(lambda c: self._on_dyn_section_toggled("bg_dynamic_left", c))
        self.dyn_center_cb = QCheckBox(t("app_bg_dyn_center"))
        self.dyn_center_cb.setChecked(bool(self.config.get("bg_dynamic_center", True)))
        self.dyn_center_cb.toggled.connect(lambda c: self._on_dyn_section_toggled("bg_dynamic_center", c))
        self.dyn_right_cb = QCheckBox(t("app_bg_dyn_right"))
        self.dyn_right_cb.setChecked(bool(self.config.get("bg_dynamic_right", True)))
        self.dyn_right_cb.toggled.connect(lambda c: self._on_dyn_section_toggled("bg_dynamic_right", c))
        dyn_hdr_hl.addWidget(self.dyn_blur_cb)
        dyn_hdr_hl.addWidget(self.dyn_left_cb)
        dyn_hdr_hl.addWidget(self.dyn_center_cb)
        dyn_hdr_hl.addWidget(self.dyn_right_cb)
        dyn_hdr_hl.addStretch(1)
        bg_grid.addWidget(dyn_hdr, 0, 0, 1, 5)
        self._dyn_section_cbs = [self.dyn_left_cb, self.dyn_center_cb, self.dyn_right_cb]

        dyn_row = QWidget()
        dyn_hl = QHBoxLayout(dyn_row)
        dyn_hl.setContentsMargins(20, 0, 0, 0)
        dyn_hl.setSpacing(10)
        self._dyn_blur_lbl = QLabel(t("app_bg_blur_radius"))
        self._dyn_blur_slider = QSlider(Qt.Horizontal)
        self._dyn_blur_slider.setRange(8, 80)
        self._dyn_blur_slider.setValue(int(self.config.get("bg_dynamic_blur_radius", 36) or 36))
        self._dyn_blur_slider.valueChanged.connect(self._on_blur_radius_changed)
        self._dyn_blur_slider.sliderReleased.connect(self._on_blur_slider_released)
        self._dyn_blur_val = QLabel(f"{self._dyn_blur_slider.value()} px")
        self._dyn_blur_val.setMinimumWidth(42)

        self._dyn_int_lbl = QLabel(t("app_bg_blur_intensity"))
        self._dyn_int_slider = QSlider(Qt.Horizontal)
        self._dyn_int_slider.setRange(10, 80)
        self._dyn_int_slider.setValue(int(self.config.get("bg_dynamic_blur_intensity", 50) or 50))
        self._dyn_int_slider.valueChanged.connect(self._on_blur_intensity_changed)
        self._dyn_int_slider.sliderReleased.connect(self._on_blur_slider_released)
        self._dyn_int_val = QLabel(f"{self._dyn_int_slider.value()}%")
        self._dyn_int_val.setMinimumWidth(36)

        dyn_hl.addWidget(self._dyn_blur_lbl)
        dyn_hl.addWidget(self._dyn_blur_slider, 1)
        dyn_hl.addWidget(self._dyn_blur_val)
        dyn_hl.addSpacing(8)
        dyn_hl.addWidget(self._dyn_int_lbl)
        dyn_hl.addWidget(self._dyn_int_slider, 1)
        dyn_hl.addWidget(self._dyn_int_val)
        bg_grid.addWidget(dyn_row, 1, 0, 1, 5)
        self._dyn_blur_controls = [
            self._dyn_blur_lbl, self._dyn_blur_slider, self._dyn_blur_val,
            self._dyn_int_lbl, self._dyn_int_slider, self._dyn_int_val,
        ]

        # Linea divisoria leggera tra sfocatura dinamica e sfondi statici
        self._bg_sep = QFrame()
        self._bg_sep.setFixedHeight(1)
        bg_grid.addWidget(self._bg_sep, 2, 0, 1, 5)

        sections = (
            ("bg_left", "bg_color_left", t("app_bg_left")),
            ("bg_center", "bg_color_center", t("app_bg_center")),
            ("bg_right", "bg_color_right", t("app_bg_right")),
        )
        for offset_idx, (img_key, col_key, caption) in enumerate(sections):
            row_idx = offset_idx + 3
            lbl = QLabel(caption)
            lbl.setStyleSheet("font-weight: bold;")
            val_box, sw, path_lbl = _make_val_cell()
            color_btn = QPushButton(t("app_bg_color_btn"))
            color_btn.clicked.connect(lambda _c=False, ik=img_key, ck=col_key: self._pick_bg_color(ik, ck))
            browse_btn = QPushButton(t("btn_browse"))
            browse_btn.clicked.connect(lambda _c=False, ik=img_key, ck=col_key: self._browse_bg(ik, ck))
            clear_btn = QPushButton("")
            clear_btn.setIcon(make_trash_icon(16))
            clear_btn.setIconSize(QSize(16, 16))
            clear_btn.setToolTip(t("app_bg_clear"))
            clear_btn.setFixedWidth(36)
            clear_btn.clicked.connect(lambda _c=False, ik=img_key, ck=col_key: self._clear_bg(ik, ck))

            bg_grid.addWidget(lbl, row_idx, 0)
            bg_grid.addWidget(val_box, row_idx, 1)
            bg_grid.addWidget(color_btn, row_idx, 2)
            bg_grid.addWidget(browse_btn, row_idx, 3)
            bg_grid.addWidget(clear_btn, row_idx, 4)
            self._bg_labels[img_key] = (sw, path_lbl)
            self._bg_clear_btns[img_key] = clear_btn
            row_ws = [lbl, val_box, color_btn, browse_btn, clear_btn]
            self._per_section_widgets.extend(row_ws)
            self._per_section_rows[img_key] = row_ws

        self.unified_cb = QCheckBox(t("app_bg_unified"))
        self.unified_cb.setStyleSheet("font-weight: bold;")
        self.unified_cb.setChecked(bool(self.config.get("bg_unified_enabled", False)))
        self.unified_cb.toggled.connect(self._on_unified_toggled)
        u_box, u_sw, u_path_lbl = _make_val_cell()
        u_color_btn = QPushButton(t("app_bg_color_btn"))
        u_color_btn.clicked.connect(lambda _c=False: self._pick_bg_color("bg_unified", "bg_color_unified"))
        u_browse_btn = QPushButton(t("btn_browse"))
        u_browse_btn.clicked.connect(lambda _c=False: self._browse_bg("bg_unified", "bg_color_unified"))
        u_clear_btn = QPushButton("")
        u_clear_btn.setIcon(make_trash_icon(16))
        u_clear_btn.setIconSize(QSize(16, 16))
        u_clear_btn.setToolTip(t("app_bg_clear"))
        u_clear_btn.setFixedWidth(36)
        u_clear_btn.clicked.connect(lambda _c=False: self._clear_bg("bg_unified", "bg_color_unified"))
        bg_grid.addWidget(self.unified_cb, 6, 0)
        bg_grid.addWidget(u_box, 6, 1)
        bg_grid.addWidget(u_color_btn, 6, 2)
        bg_grid.addWidget(u_browse_btn, 6, 3)
        bg_grid.addWidget(u_clear_btn, 6, 4)
        self._bg_labels["bg_unified"] = (u_sw, u_path_lbl)
        self._bg_clear_btns["bg_unified"] = u_clear_btn
        self._unified_controls.extend([u_box, u_color_btn, u_browse_btn, u_clear_btn])

        bg_grid.setColumnStretch(1, 1)
        bg_card_lay.addLayout(bg_grid)
        norm_lay.addWidget(self.bg_frame)

        # 3) Sezione Colori selezione e barre/schede
        self.colors_frame, colors_card_lay, self._colors_title_lbl = _make_sec_card(t("app_colors_group"))
        line_grid = QGridLayout()
        line_grid.setContentsMargins(0, 0, 0, 0)
        line_grid.setVerticalSpacing(7)
        line_grid.setHorizontalSpacing(8)
        self._line_labels: dict[str, tuple[QFrame, QLabel]] = {}
        self._line_clear_btns: dict[str, QPushButton] = {}
        self._divider_row_widgets: list[QWidget] = []
        for row_idx, (key, caption) in enumerate((
            ("accent_color", t("app_accent_lbl")),
            ("divider_color", t("app_divider_lbl")),
            ("menubar_color", t("app_menubar_lbl")),
            ("card_color", t("app_card_lbl")),
        )):
            lbl = QLabel(caption)
            lbl.setStyleSheet("font-weight: bold;")
            val_box, sw, val_lbl = _make_val_cell()
            pick_btn = QPushButton(t("app_bg_color_btn"))
            pick_btn.clicked.connect(
                (lambda _c=False: self._choose_custom_color())
                if key == "accent_color"
                else (lambda _c=False, k=key: self._pick_line_color(k))
            )
            clear_btn = QPushButton("")
            clear_btn.setIcon(make_trash_icon(16))
            clear_btn.setIconSize(QSize(16, 16))
            clear_btn.setToolTip(t("app_bg_clear"))
            clear_btn.setFixedWidth(36)
            clear_btn.clicked.connect(
                (lambda _c=False: self._set_accent("#f58a1f"))
                if key == "accent_color"
                else (lambda _c=False, k=key: self._clear_line_color(k))
            )
            line_grid.addWidget(lbl, row_idx, 0)
            line_grid.addWidget(val_box, row_idx, 1)
            line_grid.addWidget(pick_btn, row_idx, 2)
            line_grid.addWidget(clear_btn, row_idx, 3)
            if key == "divider_color":
                self.divider_transp_cb = QCheckBox(t("app_divider_transparent"))
                self.divider_transp_cb.setChecked(bool(self.config.get("divider_transparent", False)))
                self.divider_transp_cb.toggled.connect(self._on_divider_transp_toggled)
                line_grid.addWidget(self.divider_transp_cb, row_idx, 4)
                self._divider_row_widgets.extend([lbl, val_box, pick_btn, clear_btn])
            self._line_labels[key] = (sw, val_lbl)
            self._line_clear_btns[key] = clear_btn
        line_grid.setColumnStretch(1, 1)
        colors_card_lay.addLayout(line_grid)
        norm_lay.addWidget(self.colors_frame)
        norm_lay.addStretch(1)

        # 4) Azioni profilo + Chiudi
        bottom = QHBoxLayout()
        self.save_profile_btn = QPushButton(t("app_profile_save"))
        self.save_profile_btn.setObjectName("AccentButton")
        self.save_profile_btn.clicked.connect(self._save_current_profile)
        self.save_as_profile_btn = QPushButton(t("app_profile_save_as"))
        self.save_as_profile_btn.setObjectName("AccentButton")
        self.save_as_profile_btn.clicked.connect(self._save_profile_as)
        self.del_profile_btn = QPushButton(t("app_profile_delete"))
        self.del_profile_btn.clicked.connect(self._delete_current_profile)
        bottom.addStretch(1)
        bottom.addWidget(self.del_profile_btn)
        bottom.addWidget(self.save_as_profile_btn)
        bottom.addWidget(self.save_profile_btn)
        close_btn = QPushButton(t("dlg_btn_close"))
        close_btn.clicked.connect(self.accept)
        bottom.addWidget(close_btn)
        lay.addLayout(bottom)

        self._populate_profiles()
        self._refresh_controls()

    @staticmethod
    def _set_trash_enabled(btn: QPushButton, enabled: bool) -> None:
        btn.setEnabled(enabled)
        eff = btn.graphicsEffect()
        if not isinstance(eff, QGraphicsOpacityEffect):
            eff = QGraphicsOpacityEffect(btn)
            btn.setGraphicsEffect(eff)
        eff.setOpacity(1.0 if enabled else 0.28)

    def _has_unsaved_profile_changes(self, prof_id: str) -> bool:
        if not prof_id or prof_id == "__default__":
            for k, default_v in self._DEFAULT_APPEARANCE.items():
                if self.config.get(k, default_v) != default_v:
                    return True
            return False
        profiles = self.config.get("appearance_profiles") or {}
        snap = profiles.get(prof_id) if isinstance(profiles, dict) else None
        if not isinstance(snap, dict):
            return True
        for k, default_v in self._DEFAULT_APPEARANCE.items():
            if self.config.get(k, default_v) != snap.get(k, default_v):
                return True
        return False

    def _refresh_controls(self) -> None:
        if hasattr(self, "profile_cb"):
            cur_prof = self.config.get("active_appearance_profile", "__default__") or "__default__"
            for cb in (self.profile_cb, getattr(self, "bs_profile_cb", None)):
                if cb is None:
                    continue
                p_idx = cb.findData(cur_prof)
                if p_idx < 0:
                    p_idx = 0
                if cb.currentIndex() != p_idx:
                    cb.blockSignals(True)
                    cb.setCurrentIndex(p_idx)
                    cb.blockSignals(False)
            active_prof = self.profile_cb.currentData() or "__default__"
            is_def = active_prof == "__default__"
            self.save_profile_btn.setEnabled((not is_def) and self._has_unsaved_profile_changes(active_prof))
            self.del_profile_btn.setEnabled(not is_def)

        cur_theme = self.config.get("theme", "dark")
        t_idx = self.theme_cb.findData(cur_theme)
        if t_idx >= 0 and self.theme_cb.currentIndex() != t_idx:
            self.theme_cb.blockSignals(True)
            self.theme_cb.setCurrentIndex(t_idx)
            self.theme_cb.blockSignals(False)

        acc = self.config.get("accent_color", "#f58a1f") or "#f58a1f"
        if not QColor(acc).isValid():
            acc = "#f58a1f"
        if hasattr(self, "bg_frame"):
            dis_bg = "#e5e8ef" if cur_theme == "light" else "#12151c"
            dis_fg = "#9ca3af" if cur_theme == "light" else "#4b5263"
            dis_bd = "#d1d5db" if cur_theme == "light" else "#1e222e"
            sec_bg = "#f1f4f9" if cur_theme == "light" else "#191d26"
            sec_bd = "#d5dce6" if cur_theme == "light" else "#2b313e"
            sep_col = "#d9e0ea" if cur_theme == "light" else "#282e3b"
            sec_css = (
                f"QFrame#AppSectionCard {{ background-color: {sec_bg}; border: 1px solid {sec_bd}; border-radius: 10px; }}"
            )
            self.setStyleSheet(
                f"QPushButton:disabled {{ background-color: {dis_bg}; color: {dis_fg}; border-color: {dis_bd}; }} "
                f"QLabel:disabled, QCheckBox:disabled {{ color: {dis_fg}; }} "
                f"QCheckBox::indicator:disabled {{ background-color: {dis_bg}; border-color: {dis_bd}; }}"
            )
            for frm in (self.top_frame, self.bg_frame, self.colors_frame):
                frm.setStyleSheet(sec_css)
            for lbl in (
                getattr(self, "_bg_title_lbl", None),
                getattr(self, "_colors_title_lbl", None),
                getattr(self, "_bs_bg_title_lbl", None),
                getattr(self, "_bs_colors_title_lbl", None),
            ):
                if lbl is not None:
                    lbl.setStyleSheet(
                        f"font-size: 13px; font-weight: 700; color: {acc}; background: transparent;"
                    )
            if getattr(self, "_bg_sep", None) is not None:
                self._bg_sep.setStyleSheet(f"background-color: {sep_col}; border: none;")

        unified = bool(self.config.get("bg_unified_enabled", False))
        dyn_blur = bool(self.config.get("bg_dynamic_blur", True))
        eff_dyn_blur = dyn_blur and (not unified)
        dyn_l = eff_dyn_blur and bool(self.config.get("bg_dynamic_left", False))
        dyn_c = eff_dyn_blur and bool(self.config.get("bg_dynamic_center", True))
        dyn_r = eff_dyn_blur and bool(self.config.get("bg_dynamic_right", True))
        any_dyn = dyn_l or dyn_c or dyn_r
        dyn_sec_map = {"bg_left": dyn_l, "bg_center": dyn_c, "bg_right": dyn_r}

        if hasattr(self, "unified_cb"):
            self.unified_cb.blockSignals(True)
            self.unified_cb.setChecked(unified)
            self._set_trash_enabled(self.unified_cb, True)
            self.unified_cb.blockSignals(False)
        for w in self._unified_controls:
            self._set_trash_enabled(w, unified)
        for ik, row_ws in self._per_section_rows.items():
            row_on = (not unified) and (not dyn_sec_map[ik])
            for w in row_ws:
                self._set_trash_enabled(w, row_on)

        if hasattr(self, "dyn_blur_cb"):
            if eff_dyn_blur and not any_dyn:
                self.config.data["bg_dynamic_center"] = True
                dyn_c = True
                any_dyn = True
                dyn_sec_map["bg_center"] = True
                for w in self._per_section_rows.get("bg_center", []):
                    self._set_trash_enabled(w, False)
            self.dyn_blur_cb.blockSignals(True)
            self.dyn_blur_cb.setChecked(dyn_blur)
            self._set_trash_enabled(self.dyn_blur_cb, not unified)
            self.dyn_blur_cb.blockSignals(False)
            for cb, key in (
                (self.dyn_left_cb, "bg_dynamic_left"),
                (self.dyn_center_cb, "bg_dynamic_center"),
                (self.dyn_right_cb, "bg_dynamic_right"),
            ):
                cb.blockSignals(True)
                cb.setChecked(bool(self.config.get(key, key != "bg_dynamic_left")))
                cb.blockSignals(False)
                self._set_trash_enabled(cb, eff_dyn_blur)
            rad = int(self.config.get("bg_dynamic_blur_radius", 36) or 36)
            inten = int(self.config.get("bg_dynamic_blur_intensity", 50) or 50)
            self._dyn_blur_slider.blockSignals(True)
            self._dyn_blur_slider.setValue(rad)
            self._dyn_blur_slider.blockSignals(False)
            self._dyn_blur_val.setText(f"{rad} px")
            self._dyn_int_slider.blockSignals(True)
            self._dyn_int_slider.setValue(inten)
            self._dyn_int_slider.blockSignals(False)
            self._dyn_int_val.setText(f"{inten}%")
            for w in self._dyn_blur_controls:
                self._set_trash_enabled(w, any_dyn)

        col_keys = {
            "bg_unified": "bg_color_unified",
            "bg_left": "bg_color_left",
            "bg_center": "bg_color_center",
            "bg_right": "bg_color_right",
            "bs_bg_image": "bs_bg_color",
        }
        text_fg = "#1a1d24" if cur_theme == "light" else "#eef1f7"
        sw_border = "#6b7280" if cur_theme == "light" else "#8892a4"
        for key, (sw, lbl) in self._bg_labels.items():
            val = self.config.get(key, "") or ""
            col = self.config.get(col_keys[key], "") or ""
            if val:
                sw.setVisible(False)
                lbl.setText(os.path.basename(val))
                lbl.setStyleSheet("" if not lbl.isEnabled() else f"color: {text_fg};")
            elif col:
                sw.setVisible(True)
                sw.setStyleSheet(
                    f"background-color: {col}; border: 1px solid {sw_border}; border-radius: 3px;"
                )
                lbl.setText(col.upper())
                lbl.setStyleSheet("" if not lbl.isEnabled() else f"color: {text_fg}; font-weight: bold;")
            else:
                sw.setVisible(False)
                lbl.setText(t("app_bg_none"))
                lbl.setStyleSheet("")
            if key in self._bg_clear_btns:
                if key == "bs_bg_image":
                    bs_dyn = bool(self.config.get("bs_bg_dynamic_blur", True))
                    row_enabled = not bs_dyn
                elif key == "bg_unified":
                    row_enabled = (not any_dyn) and unified
                else:
                    row_enabled = (not dyn_sec_map[key]) and (any_dyn or (not unified))
                self._set_trash_enabled(self._bg_clear_btns[key], row_enabled and bool(val or col))

        if hasattr(self, "bs_theme_cb"):
            cur_bs_theme = self.config.get("bs_theme", "dark") or "dark"
            bt_idx = self.bs_theme_cb.findData(cur_bs_theme)
            if bt_idx >= 0 and self.bs_theme_cb.currentIndex() != bt_idx:
                self.bs_theme_cb.blockSignals(True)
                self.bs_theme_cb.setCurrentIndex(bt_idx)
                self.bs_theme_cb.blockSignals(False)
            if hasattr(self, "bs_layout_cb"):
                cur_bs_layout = self.config.get("bs_detail_layout", "classic") or "classic"
                bl_idx = self.bs_layout_cb.findData(cur_bs_layout)
                if bl_idx >= 0 and self.bs_layout_cb.currentIndex() != bl_idx:
                    self.bs_layout_cb.blockSignals(True)
                    self.bs_layout_cb.setCurrentIndex(bl_idx)
                    self.bs_layout_cb.blockSignals(False)
            bs_dyn = bool(self.config.get("bs_bg_dynamic_blur", True))
            self.bs_dyn_blur_cb.blockSignals(True)
            self.bs_dyn_blur_cb.setChecked(bs_dyn)
            self.bs_dyn_blur_cb.blockSignals(False)
            bs_rad = int(self.config.get("bs_bg_dynamic_blur_radius", 38) or 38)
            bs_int = int(self.config.get("bs_bg_dynamic_blur_intensity", 35) or 35)
            self._bs_blur_slider.blockSignals(True)
            self._bs_blur_slider.setValue(bs_rad)
            self._bs_blur_slider.blockSignals(False)
            self._bs_blur_val.setText(f"{bs_rad} px")
            self._bs_int_slider.blockSignals(True)
            self._bs_int_slider.setValue(bs_int)
            self._bs_int_slider.blockSignals(False)
            self._bs_int_val.setText(f"{bs_int}%")
            for w in self._bs_dyn_controls:
                self._set_trash_enabled(w, bs_dyn)
            for w in self._bs_static_controls:
                if w is not self._bg_clear_btns.get("bs_bg_image"):
                    self._set_trash_enabled(w, not bs_dyn)

        div_transp = bool(self.config.get("divider_transparent", False))
        if hasattr(self, "divider_transp_cb"):
            self.divider_transp_cb.blockSignals(True)
            self.divider_transp_cb.setChecked(div_transp)
            self.divider_transp_cb.blockSignals(False)
        for w in getattr(self, "_divider_row_widgets", []):
            self._set_trash_enabled(w, not div_transp)

        for key, (sw, lbl) in self._line_labels.items():
            col = self.config.get(key, "") or ""
            if col and QColor(col).isValid():
                sw.setVisible(True)
                sw.setStyleSheet(
                    f"background-color: {col}; border: 1px solid {sw_border}; border-radius: 3px;"
                )
                lbl.setText(col.upper())
                lbl.setStyleSheet(f"color: {text_fg}; font-weight: bold;")
            else:
                sw.setVisible(False)
                lbl.setText(t("app_default_lbl"))
                lbl.setStyleSheet("")
            if key in self._line_clear_btns:
                is_custom = (col.lower() != "#f58a1f") if key in ("accent_color", "bs_accent_color") else bool(col and QColor(col).isValid())
                btn_on = (not div_transp and is_custom) if key == "divider_color" else is_custom
                self._set_trash_enabled(self._line_clear_btns[key], btn_on)

    def _emit_apply(self) -> None:
        self.config.save()
        if callable(self._on_apply):
            self._on_apply()
        self._refresh_controls()

    def _on_bs_theme_changed(self, idx: int) -> None:
        theme = self.bs_theme_cb.itemData(idx) or "dark"
        self.config.data["bs_theme"] = theme
        self._emit_apply()

    def _on_bs_layout_changed(self, idx: int) -> None:
        layout = self.bs_layout_cb.itemData(idx) or "classic"
        self.config.data["bs_detail_layout"] = layout
        self._emit_apply()

    def _on_bs_dyn_blur_toggled(self, checked: bool) -> None:
        self.config.data["bs_bg_dynamic_blur"] = bool(checked)
        self._emit_apply()

    def _on_bs_blur_radius_changed(self, val: int) -> None:
        self.config.data["bs_bg_dynamic_blur_radius"] = int(val)
        self._bs_blur_val.setText(f"{int(val)} px")
        self._blur_save_timer.start()

    def _on_bs_blur_intensity_changed(self, val: int) -> None:
        self.config.data["bs_bg_dynamic_blur_intensity"] = int(val)
        self._bs_int_val.setText(f"{int(val)}%")
        self._blur_save_timer.start()

    def _pick_bs_color(self, key: str) -> None:
        cur = self.config.get(key, "") or ("#f58a1f" if key == "bs_accent_color" else "#181d29")
        col = QColorDialog.getColor(QColor(cur) if QColor(cur).isValid() else QColor("#f58a1f"), self, t("app_pick_color"))
        if col.isValid():
            self.config.data[key] = col.name()
            self._emit_apply()

    def _clear_bs_color(self, key: str) -> None:
        self.config.data[key] = "#f58a1f" if key == "bs_accent_color" else ""
        self._emit_apply()

    def _reset_bs_defaults(self) -> None:
        for k in (
            "bs_theme",
            "bs_accent_color",
            "bs_bar_color",
            "bs_card_color",
            "bs_bg_dynamic_blur",
            "bs_bg_dynamic_blur_radius",
            "bs_bg_dynamic_blur_intensity",
            "bs_bg_image",
            "bs_bg_color",
        ):
            self.config.data[k] = self._DEFAULT_APPEARANCE[k]
        self._emit_apply()

    def _on_unified_toggled(self, checked: bool) -> None:
        self.config.data["bg_unified_enabled"] = bool(checked)
        self._emit_apply()

    def _on_dyn_blur_toggled(self, checked: bool) -> None:
        self.config.data["bg_dynamic_blur"] = bool(checked)
        if checked and not any(
            bool(self.config.get(k, k != "bg_dynamic_left"))
            for k in ("bg_dynamic_left", "bg_dynamic_center", "bg_dynamic_right")
        ):
            self.config.data["bg_dynamic_center"] = True
        self._emit_apply()

    def _on_dyn_section_toggled(self, key: str, checked: bool) -> None:
        if not checked and bool(self.config.get("bg_dynamic_blur", True)):
            others = [k for k in ("bg_dynamic_left", "bg_dynamic_center", "bg_dynamic_right") if k != key]
            if not any(bool(self.config.get(k, k != "bg_dynamic_left")) for k in others):
                cb_map = {
                    "bg_dynamic_left": self.dyn_left_cb,
                    "bg_dynamic_center": self.dyn_center_cb,
                    "bg_dynamic_right": self.dyn_right_cb,
                }
                cb = cb_map.get(key)
                if cb is not None:
                    cb.blockSignals(True)
                    cb.setChecked(True)
                    cb.blockSignals(False)
                self.config.data[key] = True
                return
        self.config.data[key] = bool(checked)
        self._emit_apply()

    def _on_divider_transp_toggled(self, checked: bool) -> None:
        self.config.data["divider_transparent"] = bool(checked)
        self._emit_apply()

    def _run_blur_live(self) -> None:
        if callable(self._on_blur_live):
            self._on_blur_live(True)
        elif callable(self._on_apply):
            self._on_apply()

    def _on_blur_slider_released(self) -> None:
        self._blur_live_timer.stop()
        self._blur_save_timer.stop()
        self._emit_apply()

    def _on_blur_radius_changed(self, value: int) -> None:
        self.config.data["bg_dynamic_blur_radius"] = int(value)
        self._dyn_blur_val.setText(f"{int(value)} px")
        self._blur_live_timer.start()
        if not self._dyn_blur_slider.isSliderDown():
            self._blur_save_timer.start()

    def _on_blur_intensity_changed(self, value: int) -> None:
        self.config.data["bg_dynamic_blur_intensity"] = int(value)
        self._dyn_int_val.setText(f"{int(value)}%")
        if callable(self._on_blur_live):
            self._on_blur_live(False)
        if not self._dyn_int_slider.isSliderDown():
            self._blur_save_timer.start()

    def _on_theme_changed(self) -> None:
        self.config.data["theme"] = self.theme_cb.currentData() or "dark"
        self._emit_apply()

    def _set_accent(self, hex_color: str) -> None:
        self.config.data["accent_color"] = hex_color
        self._emit_apply()

    def _choose_custom_color(self) -> None:
        cur = QColor(self.config.get("accent_color", "#f58a1f"))
        chosen = QColorDialog.getColor(cur, self, t("app_accent_lbl"))
        if chosen.isValid():
            self._set_accent(chosen.name())

    def _delete_bg_file(self, img_key: str) -> None:
        """Elimina da media/ui_bg la copia locale dello sfondo (esclusi i file nei profili salvati)."""
        rel = (self.config.get(img_key, "") or "").replace("\\", "/").lstrip("/")
        if not rel.startswith("media/ui_bg/") or rel.startswith("media/ui_bg/profiles/"):
            return
        ui_bg_dir = os.path.abspath(os.path.join(self.db.root, "media", "ui_bg"))
        full_path = os.path.abspath(self.db.resolve(rel))
        if full_path.startswith(ui_bg_dir + os.sep) and os.path.isfile(full_path):
            try:
                os.remove(full_path)
            except OSError:
                pass

    def _pick_bg_color(self, img_key: str, col_key: str) -> None:
        cur = QColor(self.config.get(col_key, "") or ("#f3f5f8" if self.config.get("theme") == "light" else "#181b22"))
        chosen = QColorDialog.getColor(cur, self, t("app_bg_section"))
        if chosen.isValid():
            self._delete_bg_file(img_key)
            self.config.data[img_key] = ""
            self.config.data[col_key] = chosen.name()
            self._emit_apply()

    def _browse_bg(self, img_key: str, col_key: str) -> None:
        img_filter = "Images (*.png *.jpg *.jpeg *.webp *.bmp)"
        fp, _ = QFileDialog.getOpenFileName(self, t("app_bg_section"), self.db.root, img_filter)
        if not fp or not os.path.isfile(fp):
            return
        bg_dir = os.path.join(self.db.root, "media", "ui_bg")
        os.makedirs(bg_dir, exist_ok=True)
        ext = os.path.splitext(fp)[1].lower() or ".png"
        dest_name = f"{img_key}{ext}"
        dest_path = os.path.join(bg_dir, dest_name)
        if os.path.abspath(fp) != os.path.abspath(dest_path):
            self._delete_bg_file(img_key)
            shutil.copy2(fp, dest_path)
        self.config.data[img_key] = f"media/ui_bg/{dest_name}"
        self.config.data[col_key] = ""
        self._emit_apply()

    def _clear_bg(self, img_key: str, col_key: str) -> None:
        self._delete_bg_file(img_key)
        self.config.data[img_key] = ""
        self.config.data[col_key] = ""
        self._emit_apply()

    def _pick_line_color(self, key: str) -> None:
        cur = QColor(self.config.get(key, "") or ("#b4becf" if self.config.get("theme") == "light" else "#363c4b"))
        chosen = QColorDialog.getColor(cur, self, t("app_title"))
        if chosen.isValid():
            self.config.data[key] = chosen.name()
            self._emit_apply()

    def _clear_line_color(self, key: str) -> None:
        self.config.data[key] = ""
        self._emit_apply()

    def _populate_profiles(self) -> None:
        profiles = self.config.get("appearance_profiles") or {}
        cur_prof = self.config.get("active_appearance_profile", "__default__") or "__default__"
        for cb in (self.profile_cb, getattr(self, "bs_profile_cb", None)):
            if cb is None:
                continue
            cb.blockSignals(True)
            cb.clear()
            cb.addItem(t("app_profile_default"), "__default__")
            if isinstance(profiles, dict):
                for pname in sorted(profiles.keys(), key=str.casefold):
                    cb.addItem(pname, pname)
            idx = cb.findData(cur_prof)
            cb.setCurrentIndex(idx if idx >= 0 else 0)
            cb.blockSignals(False)

    def _on_profile_changed(self, source_cb: Optional[QComboBox] = None) -> None:
        cb = source_cb if isinstance(source_cb, QComboBox) else self.profile_cb
        prof_id = cb.currentData() or "__default__"
        self.config.data["active_appearance_profile"] = prof_id
        for ik in ("bg_unified", "bg_left", "bg_center", "bg_right"):
            self._delete_bg_file(ik)
        if prof_id == "__default__":
            for k, v in self._DEFAULT_APPEARANCE.items():
                self.config.data[k] = v
        else:
            profiles = self.config.get("appearance_profiles") or {}
            snap = profiles.get(prof_id) if isinstance(profiles, dict) else None
            if isinstance(snap, dict):
                for k, default_v in self._DEFAULT_APPEARANCE.items():
                    self.config.data[k] = snap.get(k, default_v)
        self._emit_apply()

    def _profile_slug(self, name: str) -> str:
        clean = re.sub(r"[^a-zA-Z0-9_-]+", "_", name.strip()).strip("_") or "profile"
        digest = hashlib.sha1(name.encode("utf-8")).hexdigest()[:6]
        return f"{clean}_{digest}"

    def _save_profile_snapshot(self, name: str) -> None:
        slug = self._profile_slug(name)
        prof_dir = os.path.join(self.db.root, "media", "ui_bg", "profiles", slug)
        snap: dict = {}
        for k, default_v in self._DEFAULT_APPEARANCE.items():
            snap[k] = self.config.get(k, default_v)
        for ik in ("bg_unified", "bg_left", "bg_center", "bg_right"):
            rel = snap.get(ik, "") or ""
            src = self.db.resolve(rel) if rel else ""
            if src and os.path.isfile(src):
                os.makedirs(prof_dir, exist_ok=True)
                ext = os.path.splitext(src)[1].lower() or ".png"
                dest_name = f"{ik}{ext}"
                dest_path = os.path.join(prof_dir, dest_name)
                for old_f in os.listdir(prof_dir):
                    if old_f.startswith(f"{ik}.") and old_f != dest_name:
                        try:
                            os.remove(os.path.join(prof_dir, old_f))
                        except OSError:
                            pass
                if os.path.abspath(src) != os.path.abspath(dest_path):
                    shutil.copy2(src, dest_path)
                snap[ik] = f"media/ui_bg/profiles/{slug}/{dest_name}"
                self.config.data[ik] = snap[ik]
            else:
                snap[ik] = ""
                if os.path.isdir(prof_dir):
                    for old_f in os.listdir(prof_dir):
                        if old_f.startswith(f"{ik}."):
                            try:
                                os.remove(os.path.join(prof_dir, old_f))
                            except OSError:
                                pass
        profiles = dict(self.config.get("appearance_profiles") or {})
        profiles[name] = snap
        self.config.data["appearance_profiles"] = profiles
        self.config.data["active_appearance_profile"] = name
        self.config.save()
        self._populate_profiles()
        self._refresh_controls()

    def _save_current_profile(self) -> None:
        prof_id = self.profile_cb.currentData() or "__default__"
        if prof_id == "__default__":
            return
        self._save_profile_snapshot(prof_id)
        QMessageBox.information(self, t("app_title"), t("app_profile_saved", name=prof_id))

    def _save_profile_as(self) -> None:
        cur = self.profile_cb.currentData() or "__default__"
        initial = "" if cur == "__default__" else cur
        name, ok = QInputDialog.getText(self, t("app_profile_save_as"), t("app_profile_name_prompt"), text=initial)
        if not ok:
            return
        name = name.strip()
        if not name or name == "__default__" or name.casefold() == t("app_profile_default").casefold():
            return
        self._save_profile_snapshot(name)
        QMessageBox.information(self, t("app_title"), t("app_profile_saved", name=name))

    def _delete_current_profile(self) -> None:
        prof_id = self.profile_cb.currentData() or "__default__"
        if prof_id == "__default__":
            return
        if not ask_yes_no(
            self,
            t("app_profile_delete"),
            t("app_profile_delete_confirm", name=prof_id),
            default=QMessageBox.No,
        ):
            return
        profiles = dict(self.config.get("appearance_profiles") or {})
        profiles.pop(prof_id, None)
        self.config.data["appearance_profiles"] = profiles
        prof_dir = os.path.join(self.db.root, "media", "ui_bg", "profiles", self._profile_slug(prof_id))
        if os.path.isdir(prof_dir):
            shutil.rmtree(prof_dir, ignore_errors=True)
        self.config.data["active_appearance_profile"] = "__default__"
        for k, v in self._DEFAULT_APPEARANCE.items():
            self.config.data[k] = v
        self._populate_profiles()
        self._emit_apply()

    def _revert_to_profile(self, prof_id: str) -> None:
        for ik in ("bg_unified", "bg_left", "bg_center", "bg_right"):
            self._delete_bg_file(ik)
        if not prof_id or prof_id == "__default__":
            self.config.data["active_appearance_profile"] = "__default__"
            for k, v in self._DEFAULT_APPEARANCE.items():
                self.config.data[k] = v
        else:
            profiles = self.config.get("appearance_profiles") or {}
            snap = profiles.get(prof_id) if isinstance(profiles, dict) else None
            self.config.data["active_appearance_profile"] = prof_id
            if isinstance(snap, dict):
                for k, default_v in self._DEFAULT_APPEARANCE.items():
                    self.config.data[k] = snap.get(k, default_v)
        self.config.save()
        if callable(self._on_apply):
            self._on_apply()

    def _confirm_before_close(self) -> bool:
        if self._closing_confirmed:
            return True
        prof_id = self.profile_cb.currentData() or "__default__"
        if not self._has_unsaved_profile_changes(prof_id):
            self._closing_confirmed = True
            return True
        dlg = QDialog(self)
        dlg.setWindowTitle(t("app_title"))
        vlay = QVBoxLayout(dlg)
        vlay.setSpacing(14)
        msg_lbl = QLabel(t("app_unsaved_close_msg"))
        vlay.addWidget(msg_lbl)
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        save_btn = QPushButton(t("app_profile_save"))
        save_as_btn = QPushButton(t("app_profile_save_as"))
        dont_save_btn = QPushButton(t("app_profile_dont_save"))
        save_btn.setEnabled(prof_id != "__default__")
        if prof_id == "__default__":
            save_as_btn.setObjectName("AccentButton")
        else:
            save_btn.setObjectName("AccentButton")
        choice = {"val": None}
        save_btn.clicked.connect(lambda _c=False: (choice.__setitem__("val", "save"), dlg.accept()))
        save_as_btn.clicked.connect(lambda _c=False: (choice.__setitem__("val", "save_as"), dlg.accept()))
        dont_save_btn.clicked.connect(lambda _c=False: (choice.__setitem__("val", "dont_save"), dlg.accept()))
        btn_row.addWidget(save_btn)
        btn_row.addWidget(save_as_btn)
        btn_row.addWidget(dont_save_btn)
        vlay.addLayout(btn_row)
        dlg.exec()

        res = choice["val"]
        if res == "save" and prof_id != "__default__":
            self._save_profile_snapshot(prof_id)
            self._closing_confirmed = True
            return True
        if res == "save_as":
            initial = "" if prof_id == "__default__" else prof_id
            name, ok = QInputDialog.getText(self, t("app_profile_save_as"), t("app_profile_name_prompt"), text=initial)
            if not ok:
                return False
            name = name.strip()
            if not name or name == "__default__" or name.casefold() == t("app_profile_default").casefold():
                return False
            self._save_profile_snapshot(name)
            self._closing_confirmed = True
            return True
        if res == "dont_save":
            self._revert_to_profile(prof_id)
            self._closing_confirmed = True
            return True
        return False

    def accept(self) -> None:
        if not self._confirm_before_close():
            return
        super().accept()

    def reject(self) -> None:
        if not self._confirm_before_close():
            return
        super().reject()

    def closeEvent(self, event) -> None:
        if not self._confirm_before_close():
            event.ignore()
            return
        super().closeEvent(event)

    def _reset_defaults(self) -> None:
        for ik in ("bg_unified", "bg_left", "bg_center", "bg_right"):
            self._delete_bg_file(ik)
        self.config.data["active_appearance_profile"] = "__default__"
        for k, v in self._DEFAULT_APPEARANCE.items():
            self.config.data[k] = v
        self._populate_profiles()
        self._emit_apply()
        QMessageBox.information(self, t("app_title"), t("app_reset_status"))


class LayoutLockDialog(QDialog):
    """Finestra non-modale per bloccare/sbloccare il ridimensionamento dei pannelli e ripristinare le dimensioni di default."""

    def __init__(self, parent: QWidget, config: Config, on_apply=None, on_reset=None):
        super().__init__(parent)
        self.config = config
        self._on_apply = on_apply
        self._on_reset = on_reset

        self.setWindowTitle(t("lock_dlg_title"))
        self.setModal(False)
        self.resize(450, 215)

        lay = QVBoxLayout(self)
        lay.setSpacing(12)

        intro_lbl = QLabel(t("lock_intro_msg"))
        intro_lbl.setWordWrap(True)
        lay.addWidget(intro_lbl)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        self.lock_btn = QPushButton(t("lock_btn_lock"))
        self.lock_btn.setMinimumHeight(38)
        self.lock_btn.clicked.connect(lambda _c=False: self._set_locked(True))
        self.unlock_btn = QPushButton(t("lock_btn_unlock"))
        self.unlock_btn.setMinimumHeight(38)
        self.unlock_btn.clicked.connect(lambda _c=False: self._set_locked(False))
        btn_row.addWidget(self.lock_btn, 1)
        btn_row.addWidget(self.unlock_btn, 1)
        lay.addLayout(btn_row)

        self.hint_lbl = QLabel("")
        self.hint_lbl.setObjectName("MutedHint")
        self.hint_lbl.setWordWrap(True)
        lay.addWidget(self.hint_lbl)

        lay.addStretch(1)

        bottom = QHBoxLayout()
        self.reset_btn = QPushButton(t("lock_reset_btn"))
        self.reset_btn.clicked.connect(self._do_reset)
        bottom.addWidget(self.reset_btn)
        bottom.addStretch(1)
        close_btn = QPushButton(t("dlg_btn_close"))
        close_btn.clicked.connect(self.accept)
        bottom.addWidget(close_btn)
        lay.addLayout(bottom)

        self._sync_btn_ui()

    def _sync_btn_ui(self) -> None:
        locked = bool(self.config.get("lock_layout", True))
        self.lock_btn.setObjectName("AccentButton" if locked else "")
        self.unlock_btn.setObjectName("" if locked else "AccentButton")
        for b in (self.lock_btn, self.unlock_btn):
            b.style().unpolish(b)
            b.style().polish(b)
            b.update()
        self.hint_lbl.setText(t("lock_hint_on") if locked else t("lock_hint_off"))

    def _set_locked(self, locked: bool) -> None:
        self.config.data["lock_layout"] = bool(locked)
        self.config.save()
        self._sync_btn_ui()
        if callable(self._on_apply):
            self._on_apply()

    def _do_reset(self) -> None:
        if callable(self._on_reset):
            self._on_reset()
        self._set_locked(True)


class CreateFavoriteFolderDialog(QDialog):
    """Finestra compatta per creare una nuova cartella preferiti (stile Android)."""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.folder_name = ""
        self.setWindowTitle(t("fav_new_folder"))
        self.setMinimumWidth(340)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 14)
        lay.setSpacing(14)

        self.name_ed = QLineEdit()
        self.name_ed.setPlaceholderText(t("fav_folder_name_ph"))
        self.name_ed.setMinimumHeight(38)
        lay.addWidget(self.name_ed)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        cancel_btn = QPushButton(t("dlg_btn_cancel"))
        cancel_btn.clicked.connect(self.reject)
        self.create_btn = QPushButton(t("fav_btn_create"))
        self.create_btn.setObjectName("AccentButton")
        self.create_btn.setEnabled(False)
        self.create_btn.clicked.connect(self.accept)
        self.name_ed.textChanged.connect(lambda txt: self.create_btn.setEnabled(bool(txt.strip())))
        self.name_ed.returnPressed.connect(lambda: self.accept() if self.name_ed.text().strip() else None)
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(self.create_btn)
        lay.addLayout(btn_row)

    def accept(self) -> None:
        clean = self.name_ed.text().strip()
        if not clean:
            return
        self.folder_name = clean
        super().accept()


def ask_new_favorite_folder_name(parent: Optional[QWidget] = None) -> Optional[str]:
    dlg = CreateFavoriteFolderDialog(parent)
    if dlg.exec() == QDialog.Accepted and dlg.folder_name:
        return dlg.folder_name
    return None


class ChooseFavoriteFolderDialog(QDialog):
    """Finestra con spunte per inserire un gioco in una o più cartelle preferiti o rimuoverlo da tutte."""

    def __init__(self, parent: QWidget, db: Database, game_id: int, game_title: str):
        super().__init__(parent)
        self.db = db
        self.game_id = game_id
        self.selected_folder_ids: list[int] = []
        self._checked_ids: set[int] = db.get_game_favorite_folder_ids(game_id)
        self._initial_ids: set[int] = set(self._checked_ids)

        self.setWindowTitle(t("fav_choose_folder_title"))
        self.resize(430, 320)

        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        lbl = QLabel(t("fav_choose_folder_msg", title=game_title))
        lbl.setWordWrap(True)
        lay.addWidget(lbl)

        self.list_w = QListWidget()
        self.list_w.setSelectionMode(QListWidget.NoSelection)
        self.list_w.setFocusPolicy(Qt.NoFocus)
        cfg = Config(self.db.root)
        acc = cfg.get("accent_color", "#f58a1f") or "#f58a1f"
        is_light = cfg.get("theme", "dark") == "light"
        ind_bg = "#ffffff" if is_light else "#1a1e28"
        ind_bd = "#94a3b8" if is_light else "#7a8499"
        row_fg = "#0f172a" if is_light else "#eef1f7"
        row_hov = "rgba(15, 23, 42, 14)" if is_light else "rgba(255, 255, 255, 14)"
        self.list_w.setStyleSheet(
            f"QListWidget::item {{ padding: 6px 8px; color: {row_fg}; border-radius: 6px; }} "
            f"QListWidget::item:hover {{ background-color: {row_hov}; }} "
            f"QListWidget::item:selected {{ background-color: transparent; color: {row_fg}; }} "
            "QListWidget::indicator { width: 18px; height: 18px; border-radius: 4px; "
            f"border: 2px solid {ind_bd}; background-color: {ind_bg}; }} "
            f"QListWidget::indicator:hover {{ border-color: {acc}; }} "
            f"QListWidget::indicator:checked {{ background-color: {acc}; border-color: {acc}; }}"
        )
        self.list_w.itemChanged.connect(self._on_item_changed)
        lay.addWidget(self.list_w, 1)

        bottom = QHBoxLayout()
        new_btn = QPushButton(t("fav_new_folder"))
        new_btn.setIcon(make_new_folder_icon(acc, 16))
        new_btn.setIconSize(QSize(16, 16))
        new_btn.clicked.connect(self._create_new_folder)
        bottom.addWidget(new_btn)

        if self._checked_ids:
            rem_btn = QPushButton(t("fav_remove_all"))
            rem_btn.clicked.connect(self._remove_all)
            bottom.addWidget(rem_btn)

        bottom.addStretch(1)
        self.save_btn = QPushButton(t("dlg_btn_save"))
        self.save_btn.setObjectName("AccentButton")
        self.save_btn.setEnabled(False)
        self.save_btn.clicked.connect(self.accept)
        close_btn = QPushButton(t("dlg_btn_close"))
        close_btn.clicked.connect(self.reject)
        bottom.addWidget(self.save_btn)
        bottom.addWidget(close_btn)
        lay.addLayout(bottom)

        attach_unsaved_guard(self, lambda: self._checked_ids != self._initial_ids, self.accept)
        self._reload()

    def _sync_save_state(self) -> None:
        if hasattr(self, "save_btn"):
            self.save_btn.setEnabled(self._checked_ids != self._initial_ids)

    def _on_item_changed(self, item: QListWidgetItem) -> None:
        fid = item.data(Qt.UserRole)
        if fid is None:
            return
        if item.checkState() == Qt.Checked:
            self._checked_ids.add(int(fid))
        else:
            self._checked_ids.discard(int(fid))
        self._sync_save_state()

    def _reload(self) -> None:
        self.list_w.blockSignals(True)
        self.list_w.clear()
        for f in self.db.list_favorite_folders():
            fid = int(f["id"])
            it = QListWidgetItem(f["name"])
            raw_ic = f["icon_path"] if "icon_path" in f.keys() else ""
            ic_abs = self.db.resolve(raw_ic) if raw_ic else ""
            if ic_abs and os.path.isfile(ic_abs):
                it.setIcon(QIcon(ic_abs))
            else:
                it.setIcon(self.style().standardIcon(QStyle.SP_DirIcon))
            it.setData(Qt.UserRole, fid)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked if fid in self._checked_ids else Qt.Unchecked)
            self.list_w.addItem(it)
        self.list_w.blockSignals(False)

    def _create_new_folder(self) -> None:
        name = ask_new_favorite_folder_name(self)
        if not name:
            return
        fid = self.db.create_favorite_folder(name)
        self._checked_ids.add(fid)
        self._reload()
        self._sync_save_state()

    def _remove_all(self) -> None:
        self._checked_ids.clear()
        self.selected_folder_ids = []
        super().accept()

    def accept(self) -> None:
        self.selected_folder_ids = sorted(self._checked_ids)
        super().accept()


class _RAScanWorker(QThread):
    """Worker in background per scansionare i giochi compatibili con RetroAchievements."""

    progress = Signal(int, int, str)
    finished_scan = Signal(object, bool, str)

    def __init__(
        self,
        username: str,
        api_key: str,
        cache_dir: str,
        plat_batches: list[tuple[str, list[tuple[int, str, str]]]],
    ):
        super().__init__()
        self.username = username
        self.api_key = api_key
        self.cache_dir = cache_dir
        self.plat_batches = plat_batches
        self._cancelled = False

    def request_cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        results: list[tuple[int, int, int, int]] = []
        try:
            from scrapers.retroachievements import RetroAchievementsClient, resolve_ra_console_id

            client = RetroAchievementsClient(self.username, self.api_key, cache_dir=self.cache_dir)
            user_progress = client.get_user_completion_progress()
            total = sum(len(items) for _, items in self.plat_batches)
            done = 0
            console_lists: dict[int, list[dict]] = {}
            for plat_name, items in self.plat_batches:
                cid = resolve_ra_console_id(plat_name)
                ra_games: list[dict] = []
                if cid is not None:
                    if cid not in console_lists:
                        console_lists[cid] = client._get_console_game_list(cid, force_refresh=True)
                    ra_games = console_lists[cid]
                for gid, title, rom_abs in items:
                    if self._cancelled:
                        self.finished_scan.emit(results, True, "")
                        return
                    info = client.find_game_info_in_list(ra_games, title, rom_abs) if ra_games else None
                    if info is not None and info[0] > 0:
                        ra_id, list_tot = info
                        u_unl, u_tot = user_progress.get(ra_id, (0, 0))
                        ach_tot = max(list_tot, u_tot)
                        ach_unl = min(u_unl, ach_tot) if ach_tot > 0 else 0
                        results.append((gid, ra_id, ach_tot, ach_unl))
                    else:
                        results.append((gid, 0, 0, 0))
                    done += 1
                    if done % 10 == 0 or done == total:
                        self.progress.emit(done, total, plat_name)
            self.finished_scan.emit(results, False, "")
        except Exception as exc:
            self.finished_scan.emit(results, False, str(exc))


class RetroAchievementsDialog(QDialog):
    """Finestra dedicata a Trofei / RetroAchievements (Username, Web API Key, scansione e riepilogo)."""

    def __init__(self, parent: QWidget, db: Database, config: Config):
        super().__init__(parent)
        self.db = db
        self.config = config
        self.scan_changed = False
        self._scan_worker: Optional[_RAScanWorker] = None
        self.setWindowTitle(t("ra_title"))
        self.resize(580, 670)
        self.setMinimumSize(520, 560)

        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        intro = QLabel(t("ra_dlg_desc"))
        intro.setWordWrap(True)
        lay.addWidget(intro)

        info_banner = InfoBanner(t("ra_dlg_info"))
        lay.addWidget(info_banner)

        emu_banner = InfoBanner(t("ra_emu_hint"))
        lay.addWidget(emu_banner)

        keys = config.get("api_keys", {}) or {}
        form = QFormLayout()
        form.setVerticalSpacing(8)
        self.ra_user_ed = QLineEdit(keys.get("ra_username", ""))
        self.ra_user_ed.setPlaceholderText(t("ra_user_ph"))
        self.ra_key_ed = QLineEdit(keys.get("ra_api_key", ""))
        self.ra_key_ed.setPlaceholderText(t("ra_key_ph"))
        form.addRow(t("ra_user_lbl"), self.ra_user_ed)
        form.addRow("Web API Key:", _password_row(self, self.ra_key_ed))
        lay.addLayout(form)

        # Riepilogo giochi sincronizzati in libreria
        self.stats_lbl = QLabel("")
        self.stats_lbl.setObjectName("MutedHint")
        lay.addWidget(self.stats_lbl)
        self._refresh_stats_lbl()

        # Sezione scansione giochi compatibili per piattaforma
        scan_box = QGroupBox(t("ra_scan_title"))
        scan_lay = QVBoxLayout(scan_box)
        scan_lay.setSpacing(8)
        top_scan_row = QHBoxLayout()
        self.ra_sel_all_btn = QPushButton(t("ra_select_all"))
        self.ra_sel_none_btn = QPushButton(t("ra_select_none"))
        self.ra_scan_btn = QPushButton(t("ra_scan_btn"))
        self.ra_scan_btn.setObjectName("AccentButton")
        self.ra_sel_all_btn.clicked.connect(lambda: self._set_all_plats_checked(True))
        self.ra_sel_none_btn.clicked.connect(lambda: self._set_all_plats_checked(False))
        self.ra_scan_btn.clicked.connect(self._toggle_scan)
        top_scan_row.addWidget(self.ra_sel_all_btn)
        top_scan_row.addWidget(self.ra_sel_none_btn)
        top_scan_row.addStretch(1)
        top_scan_row.addWidget(self.ra_scan_btn)
        scan_lay.addLayout(top_scan_row)

        scroll_qss = (
            "QScrollArea { border: 1px solid rgba(255, 255, 255, 0.12); "
            "border-radius: 8px; background-color: rgba(17, 19, 24, 0.55); }"
        )
        chk_qss = (
            "QCheckBox { padding: 4px 6px; spacing: 8px; font-size: 13px; border-radius: 4px; }"
            "QCheckBox:hover { background-color: rgba(255, 255, 255, 0.06); }"
        )

        all_plats = self.db.list_platforms(root_only=False)
        parent_map: dict[int, Optional[int]] = {
            int(p["id"]): (int(p["parent_id"]) if p["parent_id"] is not None else None)
            for p in all_plats
        }

        def _root_of(pid: int) -> int:
            cur = pid
            seen: set[int] = set()
            while parent_map.get(cur) is not None and cur not in seen:
                seen.add(cur)
                cur = parent_map[cur]  # type: ignore[assignment]
            return cur

        self._root_of = _root_of
        root_plats = [p for p in all_plats if p["parent_id"] is None]
        plat_counts: dict[int, int] = {int(p["id"]): 0 for p in root_plats}
        for r in self.db._conn().execute(
            "SELECT platform_id FROM games WHERE COALESCE(hidden, 0) = 0"
        ).fetchall():
            rpid = _root_of(int(r["platform_id"]))
            if rpid in plat_counts:
                plat_counts[rpid] += 1

        self.ra_plat_scroll = QScrollArea()
        self.ra_plat_scroll.setWidgetResizable(True)
        self.ra_plat_scroll.setStyleSheet(scroll_qss)
        self.ra_plat_scroll.setMinimumHeight(140)
        plat_container = QWidget()
        plat_container.setStyleSheet("background: transparent;")
        plat_list_lay = QVBoxLayout(plat_container)
        plat_list_lay.setContentsMargins(6, 6, 6, 6)
        plat_list_lay.setSpacing(2)
        self._plat_checks: list[tuple[int, str, QCheckBox]] = []
        for p in root_plats:
            pid = int(p["id"])
            pname = str(p["name"])
            cnt = plat_counts.get(pid, 0)
            cb = QCheckBox(f"{pname} ({cnt})")
            cb.setChecked(True)
            cb.setStyleSheet(chk_qss)
            cb.stateChanged.connect(lambda _s: self._update_scan_btn_state())
            plat_list_lay.addWidget(cb)
            self._plat_checks.append((pid, pname, cb))
        plat_list_lay.addStretch(1)
        self.ra_plat_scroll.setWidget(plat_container)
        scan_lay.addWidget(self.ra_plat_scroll, 1)
        self._update_scan_btn_state()

        self.ra_scan_pbar = QProgressBar()
        self.ra_scan_pbar.setVisible(False)
        scan_lay.addWidget(self.ra_scan_pbar)

        self.ra_scan_status_lbl = QLabel("")
        self.ra_scan_status_lbl.setObjectName("MutedHint")
        self.ra_scan_status_lbl.setWordWrap(True)
        scan_lay.addWidget(self.ra_scan_status_lbl)
        lay.addWidget(scan_box, 1)

        btns = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        ra_save_btn = btns.button(QDialogButtonBox.Save)
        if ra_save_btn is not None:
            ra_save_btn.setText(t("dlg_btn_save"))
            ra_save_btn.setObjectName("AccentButton")
        if btns.button(QDialogButtonBox.Cancel):
            btns.button(QDialogButtonBox.Cancel).setText(t("dlg_btn_close"))
        btns.accepted.connect(self._save)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

        init_ra = (self.ra_user_ed.text(), self.ra_key_ed.text())

        def _upd_ra_save() -> None:
            if ra_save_btn is not None:
                ra_save_btn.setEnabled((self.ra_user_ed.text(), self.ra_key_ed.text()) != init_ra)

        self.ra_user_ed.textChanged.connect(lambda _t: _upd_ra_save())
        self.ra_key_ed.textChanged.connect(lambda _t: _upd_ra_save())
        _upd_ra_save()
        attach_unsaved_guard(
            self,
            lambda: (self.ra_user_ed.text(), self.ra_key_ed.text()) != init_ra,
            self._save,
        )

    def _refresh_stats_lbl(self) -> None:
        row_stats = self.db._conn().execute(
            "SELECT COUNT(*), COALESCE(SUM(ra_achievements_unlocked), 0), COALESCE(SUM(ra_achievements_total), 0) "
            "FROM games WHERE ra_achievements_total > 0"
        ).fetchone()
        synced_games = int(row_stats[0] or 0) if row_stats else 0
        sum_unl = int(row_stats[1] or 0) if row_stats else 0
        sum_tot = int(row_stats[2] or 0) if row_stats else 0
        self.stats_lbl.setText(t("ra_stats_summary", synced=synced_games, unlocked=sum_unl, total=sum_tot))

    def _update_scan_btn_state(self) -> None:
        if self._scan_worker is not None and self._scan_worker.isRunning():
            return
        self.ra_scan_btn.setEnabled(any(cb.isChecked() for _, _, cb in self._plat_checks))

    def _set_all_plats_checked(self, checked: bool) -> None:
        for _pid, _pname, cb in self._plat_checks:
            cb.blockSignals(True)
            cb.setChecked(checked)
            cb.blockSignals(False)
        self._update_scan_btn_state()

    def _toggle_scan(self) -> None:
        if self._scan_worker is not None and self._scan_worker.isRunning():
            self._scan_worker.request_cancel()
            self.ra_scan_btn.setEnabled(False)
            return
        ra_user = self.ra_user_ed.text().strip()
        ra_key = self.ra_key_ed.text().strip()
        if not ra_user or not ra_key:
            QMessageBox.information(self, t("ra_title"), t("ra_not_configured"))
            return
        selected_roots: dict[int, str] = {
            pid: pname for pid, pname, cb in self._plat_checks if cb.isChecked()
        }
        if not selected_roots:
            return
        grouped: dict[int, list[tuple[int, str, str]]] = {pid: [] for pid in selected_roots}
        for r in self.db._conn().execute(
            "SELECT id, platform_id, title, rom_path FROM games WHERE COALESCE(hidden, 0) = 0"
        ).fetchall():
            rpid = self._root_of(int(r["platform_id"]))
            if rpid in grouped:
                grouped[rpid].append((int(r["id"]), str(r["title"]), self.db.resolve(str(r["rom_path"]))))
        plat_batches: list[tuple[str, list[tuple[int, str, str]]]] = [
            (selected_roots[pid], items) for pid, items in grouped.items() if items
        ]
        if not plat_batches:
            return

        total = sum(len(items) for _, items in plat_batches)
        self.ra_scan_pbar.setRange(0, max(1, total))
        self.ra_scan_pbar.setValue(0)
        self.ra_scan_pbar.setVisible(True)
        self.ra_scan_status_lbl.setText(t("ra_scan_progress", done=0, total=total, plat=plat_batches[0][0]))
        self.ra_sel_all_btn.setEnabled(False)
        self.ra_sel_none_btn.setEnabled(False)
        self.ra_plat_scroll.setEnabled(False)
        self.ra_scan_btn.setText(t("ra_scan_cancel"))

        self._scan_worker = _RAScanWorker(
            ra_user,
            ra_key,
            os.path.join(self.db.root, "data"),
            plat_batches,
        )
        self._scan_worker.progress.connect(self._on_scan_progress)
        self._scan_worker.finished_scan.connect(self._on_scan_finished)
        self._scan_worker.start()

    def _on_scan_progress(self, done: int, total: int, plat_name: str) -> None:
        self.ra_scan_pbar.setValue(done)
        self.ra_scan_status_lbl.setText(t("ra_scan_progress", done=done, total=total, plat=plat_name))

    def _on_scan_finished(self, results: object, cancelled: bool, err: str) -> None:
        self.ra_sel_all_btn.setEnabled(True)
        self.ra_sel_none_btn.setEnabled(True)
        self.ra_plat_scroll.setEnabled(True)
        self.ra_scan_btn.setText(t("ra_scan_btn"))
        self.ra_scan_pbar.setVisible(False)
        self._update_scan_btn_state()

        rows = results if isinstance(results, list) else []
        found = sum(1 for r in rows if r[1] > 0)
        if rows:
            now_str = time.strftime("%Y-%m-%d %H:%M:%S")
            conn = self.db._conn()
            with conn:
                for gid, ra_id, ach_tot, ach_unl in rows:
                    if ra_id > 0:
                        prev_row = conn.execute(
                            "SELECT ra_achievements_total, ra_achievements_unlocked FROM games WHERE id = ?",
                            (gid,),
                        ).fetchone()
                        prev_tot = int(prev_row[0] or 0) if prev_row else 0
                        prev_unl = int(prev_row[1] or 0) if prev_row else 0
                        if ach_tot > 0 and ach_unl >= ach_tot and (prev_unl < ach_tot or prev_tot == 0):
                            conn.execute(
                                "UPDATE games SET ra_game_id = ?, ra_achievements_total = ?, "
                                "ra_achievements_unlocked = ?, ra_last_sync = ?, completion_status = 'completed' WHERE id = ?",
                                (ra_id, ach_tot, ach_unl, now_str, gid),
                            )
                        else:
                            conn.execute(
                                "UPDATE games SET ra_game_id = ?, ra_achievements_total = ?, "
                                "ra_achievements_unlocked = ?, ra_last_sync = ? WHERE id = ?",
                                (ra_id, ach_tot, ach_unl, now_str, gid),
                            )
                    else:
                        conn.execute(
                            "UPDATE games SET ra_game_id = 0, ra_achievements_total = 0, ra_achievements_unlocked = 0 WHERE id = ?",
                            (gid,),
                        )
            self.scan_changed = True
            self._refresh_stats_lbl()

        if err:
            self.ra_scan_status_lbl.setText(t("ra_scan_err", err=err))
        elif cancelled:
            self.ra_scan_status_lbl.setText(
                t("ra_scan_cancelled", done=len(rows), total=self.ra_scan_pbar.maximum(), found=found)
            )
        else:
            self.ra_scan_status_lbl.setText(t("ra_scan_done", found=found, total=len(rows)))

    def reject(self) -> None:
        if self._scan_worker is not None and self._scan_worker.isRunning():
            self._scan_worker.request_cancel()
            self._scan_worker.wait(1500)
        super().reject()

    def _save(self) -> None:
        if self._scan_worker is not None and self._scan_worker.isRunning():
            self._scan_worker.request_cancel()
            self._scan_worker.wait(1500)
        api_keys = dict(self.config.get("api_keys", {}) or {})
        api_keys["ra_username"] = self.ra_user_ed.text().strip()
        api_keys["ra_api_key"] = self.ra_key_ed.text().strip()
        self.config.data["api_keys"] = api_keys
        self.config.save()
        self.accept()


class RetroAchievementsListDialog(QDialog):
    """Finestra elenco obiettivi RetroAchievements con card leggibili e navigazione pad."""

    def __init__(self, parent: QWidget, cached: dict, console_mode: bool = False):
        super().__init__(parent)
        self._cached = cached
        self._console_mode = console_mode
        self._est_w = 700 if console_mode else 600
        self._is_translating = False
        self._showing_translated = False
        self._translate_btn: QPushButton | None = None
        self._ach_rows: list[tuple[QLabel, str, QLabel | None, str, QFrame, QListWidgetItem]] = []

        from ui.widgets import _RaBatchTranslateSignals

        self._ra_translate_signals = _RaBatchTranslateSignals(self)
        self._ra_translate_signals.done.connect(self._on_ra_translated)
        self._ra_translate_signals.failed.connect(self._on_ra_translate_failed)

        self.setWindowTitle(f"{t('ra_title')} - {cached.get('title', '')}")
        if console_mode:
            self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
        self.resize(780 if console_mode else 680, 620 if console_mode else 540)
        self.setMinimumSize(540, 420)
        dlg_border = "border: 1px solid rgba(255,255,255,35); border-radius: 12px;" if console_mode else ""
        self.setStyleSheet(
            f"QDialog {{ background-color: #111622; color: #eef1f7; {dlg_border} }}"
            "QListWidget { background-color: #0c1018; border: 1px solid rgba(255,255,255,22); "
            "border-radius: 10px; padding: 6px; outline: none; }"
            "QListWidget::item { background: transparent; border: none; padding: 2px 4px; }"
            "QListWidget::item:selected { background: transparent; border: none; }"
        )

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(12)

        tot = int(cached.get("total", 0) or 0)
        unl = int(cached.get("unlocked", 0) or 0)
        pct = int(round(100 * unl / tot)) if tot else 0

        hdr_row = QHBoxLayout()
        hdr_row.setSpacing(10)
        title_lbl = QLabel(f"🏆  {cached.get('title', t('ra_title'))}")
        title_lbl.setStyleSheet(
            f"font-size: {18 if console_mode else 16}px; font-weight: bold; color: #f5f7fb; background: transparent;"
        )
        title_lbl.setWordWrap(True)
        prog_lbl = QLabel(t("ra_progress", unlocked=unl, total=tot, pct=pct))
        prog_lbl.setStyleSheet(
            f"font-size: {16 if console_mode else 14}px; font-weight: bold; "
            f"color: {'#4caf50' if tot > 0 and unl >= tot else '#f58a1f'}; background: transparent;"
        )
        hdr_row.addWidget(title_lbl, 1)
        hdr_row.addWidget(prog_lbl, 0, Qt.AlignRight | Qt.AlignVCenter)
        lay.addLayout(hdr_row)

        pbar = QProgressBar()
        pbar.setRange(0, max(1, tot))
        pbar.setValue(min(unl, max(1, tot)) if tot > 0 else 0)
        pbar.setTextVisible(False)
        pbar.setFixedHeight(8)
        pbar.setStyleSheet(
            "QProgressBar { background-color: #1e2536; border: none; border-radius: 4px; }"
            f"QProgressBar::chunk {{ background-color: {'#4caf50' if tot > 0 and unl >= tot else '#f58a1f'}; border-radius: 4px; }}"
        )
        lay.addWidget(pbar)

        self.lw = QListWidget(self)
        self.lw.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.lw.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.lw.setSpacing(3)
        self._cards: list[tuple[QFrame, bool]] = []

        est_w = (700 if console_mode else 600)
        for a in cached.get("achievements", []):
            is_unl = bool(a.get("unlocked"))
            pts = int(a.get("points", 0) or 0)
            date_str = str(a.get("date_earned") or "").strip()

            card = QFrame()
            c_lay = QHBoxLayout(card)
            c_lay.setContentsMargins(12, 10, 12, 10)
            c_lay.setSpacing(12)

            badge = QLabel("✅" if is_unl else "🔒")
            badge.setFixedSize(36, 36)
            badge.setAlignment(Qt.AlignCenter)
            badge.setStyleSheet(
                "font-size: 18px; border-radius: 8px; border: none; "
                f"background-color: {'rgba(76, 175, 80, 0.20)' if is_unl else 'rgba(255, 255, 255, 0.06)'};"
            )
            c_lay.addWidget(badge, 0, Qt.AlignTop)

            txt_col = QVBoxLayout()
            txt_col.setContentsMargins(0, 0, 0, 0)
            txt_col.setSpacing(3)
            t_lbl = QLabel(str(a.get("title", "")))
            t_lbl.setWordWrap(True)
            t_lbl.setStyleSheet(
                f"font-size: {15 if console_mode else 14}px; font-weight: bold; "
                f"color: {'#ffffff' if is_unl else '#e2e8f4'}; border: none; background: transparent;"
            )
            txt_col.addWidget(t_lbl)

            d_lbl: QLabel | None = None
            desc_txt = str(a.get("description", "") or "").strip()
            if desc_txt:
                d_lbl = QLabel(desc_txt)
                d_lbl.setWordWrap(True)
                d_lbl.setStyleSheet(
                    f"font-size: {13 if console_mode else 12}px; "
                    f"color: {'#b8d8be' if is_unl else '#99a5bd'}; border: none; background: transparent;"
                )
                txt_col.addWidget(d_lbl)

            if is_unl and date_str:
                dt_lbl = QLabel(f"✓ {date_str}")
                dt_lbl.setStyleSheet("font-size: 11px; color: #74d17c; border: none; background: transparent;")
                txt_col.addWidget(dt_lbl)

            c_lay.addLayout(txt_col, 1)

            pts_lbl = QLabel(f"{pts} pt")
            pts_lbl.setAlignment(Qt.AlignCenter)
            pts_lbl.setMinimumWidth(54)
            pts_lbl.setStyleSheet(
                "font-size: 12px; font-weight: bold; padding: 4px 10px; border-radius: 10px; "
                f"color: {'#f58a1f' if is_unl else '#9aa6bd'}; "
                f"background-color: {'rgba(245, 138, 31, 0.16)' if is_unl else 'rgba(255, 255, 255, 0.06)'}; "
                f"border: 1px solid {'rgba(245, 138, 31, 0.45)' if is_unl else 'rgba(255, 255, 255, 0.12)'};"
            )
            c_lay.addWidget(pts_lbl, 0, Qt.AlignVCenter)

            self._cards.append((card, is_unl))
            self._apply_card_style(card, is_unl, selected=False)
            h_hint = max(66, card.heightForWidth(est_w) if card.hasHeightForWidth() else card.sizeHint().height())
            it = QListWidgetItem(self.lw)
            it.setSizeHint(QSize(0, h_hint + 4))
            self.lw.addItem(it)
            self.lw.setItemWidget(it, card)
            self._ach_rows.append((t_lbl, str(a.get("title", "")), d_lbl, desc_txt, card, it))

        self.lw.currentRowChanged.connect(self._on_row_changed)
        lay.addWidget(self.lw, 1)

        cur_lang = get_lang()
        can_translate = (cur_lang != "en") and bool(self._ach_rows)
        cached_tr = (cached.get("_translations") or {}).get(cur_lang)
        if can_translate and cached_tr and cached.get("_ra_show_translated"):
            self._showing_translated = True
            self._apply_texts(cached_tr)

        btn_label = t("btn_original") if self._showing_translated else t("btn_translate")

        if console_mode:
            from ui.bigscreen_parts import _build_hints_bar

            hint_items = [(None, t("bs_ra_scroll_hint"), None)]
            if can_translate:
                hint_items.append(("y", btn_label, self._toggle_or_translate))
            hint_items.append(("b", t("dlg_btn_close"), self.reject))
            hints_w = _build_hints_bar(
                hint_items,
                framed=False,
                font_size=15,
                icon_size=28,
            )
            if can_translate:
                hint_btns = hints_w.findChildren(QPushButton)
                if hint_btns:
                    self._translate_btn = hint_btns[0]
            lay.addWidget(hints_w)
        else:
            bottom = QHBoxLayout()
            if can_translate:
                tr_btn = QPushButton(btn_label)
                tr_btn.setCursor(Qt.PointingHandCursor)
                tr_btn.setStyleSheet(
                    "QPushButton { background-color: #202738; color: #eef1f7; border: 1px solid rgba(245, 138, 31, 0.55); "
                    "border-radius: 8px; padding: 8px 16px; font-weight: bold; }"
                    "QPushButton:hover { background-color: #2a3348; }"
                    "QPushButton:disabled { color: #7c879d; border-color: rgba(255,255,255,25); }"
                )
                tr_btn.clicked.connect(self._toggle_or_translate)
                bottom.addWidget(tr_btn)
                self._translate_btn = tr_btn
            bottom.addStretch(1)
            close_btn = QPushButton(t("dlg_btn_close"))
            close_btn.setCursor(Qt.PointingHandCursor)
            close_btn.setStyleSheet(
                "QPushButton { background-color: #202738; color: #eef1f7; border: 1px solid rgba(255,255,255,35); "
                "border-radius: 8px; padding: 8px 20px; font-weight: bold; }"
                "QPushButton:hover { background-color: #2a3348; }"
            )
            close_btn.clicked.connect(self.reject)
            bottom.addWidget(close_btn)
            lay.addLayout(bottom)

        if self.lw.count() > 0:
            self.lw.setCurrentRow(0)

        self._dlg_poller = None
        if console_mode:
            from ui.bigscreen_parts import XInputPoller

            self.lw.setFocusPolicy(Qt.NoFocus)
            self._dlg_poller = XInputPoller(self)
            self._dlg_poller.nav.connect(self.handle_pad_action)
            self._dlg_poller.action.connect(self.handle_pad_action)
            self._dlg_poller.start()

    def done(self, r: int) -> None:
        if getattr(self, "_dlg_poller", None) is not None:
            self._dlg_poller.stop()
        super().done(r)

    @staticmethod
    def _apply_card_style(card: QFrame, is_unl: bool, selected: bool) -> None:
        if selected:
            bg = "rgba(38, 42, 52, 0.96)" if not is_unl else "rgba(28, 56, 38, 0.96)"
            border = "2px solid #f58a1f"
        else:
            bg = "rgba(22, 46, 32, 0.85)" if is_unl else "rgba(22, 28, 40, 0.90)"
            border = "1px solid rgba(76, 175, 80, 0.40)" if is_unl else "1px solid rgba(255, 255, 255, 0.10)"
        card.setStyleSheet(f"QFrame {{ background-color: {bg}; border: {border}; border-radius: 8px; }}")

    def _on_row_changed(self, row: int) -> None:
        for idx, (card, is_unl) in enumerate(self._cards):
            self._apply_card_style(card, is_unl, selected=(idx == row))

    def keyPressEvent(self, event) -> None:
        k = event.key()
        if k == Qt.Key_Up:
            self.handle_pad_action("up")
            return
        if k == Qt.Key_Down:
            self.handle_pad_action("down")
            return
        if k == Qt.Key_T:
            self._toggle_or_translate()
            return
        if k in (Qt.Key_Escape, Qt.Key_Backspace):
            self.reject()
            return
        super().keyPressEvent(event)

    def handle_pad_action(self, act: str) -> None:
        if act in ("b", "back", "start"):
            self.reject()
            return
        if act == "y":
            self._toggle_or_translate()
            return
        cnt = self.lw.count()
        if cnt <= 0:
            return
        cur = max(0, self.lw.currentRow())
        if act == "up":
            self.lw.setCurrentRow(max(0, cur - 1))
        elif act == "down":
            self.lw.setCurrentRow(min(cnt - 1, cur + 1))

    def _apply_texts(self, pairs: list[tuple[str, str]] | None) -> None:
        for idx, (t_lbl, orig_t, d_lbl, orig_d, card, it) in enumerate(self._ach_rows):
            if pairs is not None and idx < len(pairs):
                tr_t, tr_d = pairs[idx]
                t_lbl.setText(tr_t or orig_t)
                if d_lbl is not None:
                    d_lbl.setText(tr_d or orig_d)
            else:
                t_lbl.setText(orig_t)
                if d_lbl is not None:
                    d_lbl.setText(orig_d)
            h_hint = max(66, card.heightForWidth(self._est_w) if card.hasHeightForWidth() else card.sizeHint().height())
            it.setSizeHint(QSize(0, h_hint + 4))

    def _toggle_or_translate(self) -> None:
        if self._is_translating or not self._ach_rows:
            return
        lang = get_lang()
        if lang == "en":
            return
        translations = self._cached.setdefault("_translations", {})
        if lang in translations:
            self._showing_translated = not self._showing_translated
            self._cached["_ra_show_translated"] = self._showing_translated
            self._apply_texts(translations[lang] if self._showing_translated else None)
            if self._translate_btn is not None:
                self._translate_btn.setText(t("btn_original") if self._showing_translated else t("btn_translate"))
            return

        from ui.widgets import _RaBatchTranslateTask

        self._is_translating = True
        if self._translate_btn is not None:
            self._translate_btn.setEnabled(False)
            self._translate_btn.setText(t("btn_translating"))
        orig_pairs = [(orig_t, orig_d) for (_, orig_t, _, orig_d, _, _) in self._ach_rows]
        QThreadPool.globalInstance().start(
            _RaBatchTranslateTask(orig_pairs, self._ra_translate_signals, target_lang=lang)
        )

    def _on_ra_translated(self, lang: str, pairs: list) -> None:
        self._is_translating = False
        self._cached.setdefault("_translations", {})[lang] = pairs
        self._showing_translated = True
        self._cached["_ra_show_translated"] = True
        self._apply_texts(pairs)
        if self._translate_btn is not None:
            self._translate_btn.setEnabled(True)
            self._translate_btn.setText(t("btn_original"))

    def _on_ra_translate_failed(self, _err: str) -> None:
        self._is_translating = False
        if self._translate_btn is not None:
            self._translate_btn.setEnabled(True)
            self._translate_btn.setText(t("btn_translate"))


class HiddenGamesDialog(QDialog):
    """Elenco dei giochi nascosti dalla libreria con ripristino singolo o totale."""

    def __init__(self, parent: QWidget, db: Database):
        super().__init__(parent)
        self.db = db
        self.restored_count = 0
        self.setWindowTitle(t("hidden_dlg_title"))
        self.resize(620, 440)

        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        self.count_lbl = QLabel("")
        self.count_lbl.setObjectName("MutedHint")
        lay.addWidget(self.count_lbl)

        self.list_w = QListWidget()
        self.list_w.setSelectionMode(QListWidget.ExtendedSelection)
        self.list_w.itemSelectionChanged.connect(self._sync_buttons)
        self.list_w.itemDoubleClicked.connect(lambda _it: self._restore_selected())
        lay.addWidget(self.list_w, 1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.restore_sel_btn = QPushButton(t("hidden_restore_btn"))
        self.restore_sel_btn.setObjectName("AccentButton")
        self.restore_sel_btn.clicked.connect(self._restore_selected)
        self.restore_all_btn = QPushButton(t("hidden_restore_all_btn"))
        self.restore_all_btn.clicked.connect(self._restore_all)
        close_btn = QPushButton(t("dlg_btn_close"))
        close_btn.clicked.connect(self.accept)
        btn_row.addWidget(self.restore_sel_btn)
        btn_row.addWidget(self.restore_all_btn)
        btn_row.addStretch(1)
        btn_row.addWidget(close_btn)
        lay.addLayout(btn_row)

        self._reload()

    def _reload(self) -> None:
        self.list_w.clear()
        rows = self.db.list_hidden_games()
        for r in rows:
            pname = r["platform_name"] or ""
            rom_f = r["rom_file"] or ""
            label = f"{r['title']}  —  {pname} ({rom_f})" if pname else f"{r['title']} ({rom_f})"
            it = QListWidgetItem(label)
            it.setData(Qt.UserRole, int(r["id"]))
            self.list_w.addItem(it)
        self.count_lbl.setText(t("hidden_dlg_count", n=len(rows)) if rows else t("hidden_dlg_empty"))
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        has_rows = self.list_w.count() > 0
        has_sel = len(self.list_w.selectedItems()) > 0
        self.restore_sel_btn.setEnabled(has_sel)
        self.restore_all_btn.setEnabled(has_rows)

    def _restore_selected(self) -> None:
        ids = [int(it.data(Qt.UserRole)) for it in self.list_w.selectedItems()]
        if not ids:
            return
        self.restored_count += self.db.restore_hidden_games(ids)
        self._reload()

    def _restore_all(self) -> None:
        ids = [int(self.list_w.item(i).data(Qt.UserRole)) for i in range(self.list_w.count())]
        if not ids:
            return
        self.restored_count += self.db.restore_hidden_games(ids)
        self._reload()


_MATERIAL_ICON_SVGS: dict[str, str] = {
    "new_platform": '<path d="M20 6h-8l-2-2H4c-1.11 0-1.99.89-1.99 2L2 18c0 1.11.89 2 2 2h16c1.11 0 2-.89 2-2V8c0-1.11-.89-2-2-2zm-1 8h-3v3h-2v-3h-3v-2h3V9h2v3h3v2z"/>',
    "refresh": '<path d="M17.65 6.35A7.958 7.958 0 0 0 12 4c-4.42 0-7.99 3.58-7.99 8s3.57 8 7.99 8c3.73 0 6.84-2.55 7.73-6h-2.08A5.99 5.99 0 0 1 12 18c-3.31 0-6-2.69-6-6s2.69-6 6-6c1.66 0 3.14.69 4.22 1.78L13 11h7V4l-2.35 2.35z"/>',
    "gamepad": '<path d="m21.58 16.09-1.09-7.66A3.996 3.996 0 0 0 16.53 5H7.47C5.48 5 3.79 6.46 3.51 8.43l-1.09 7.66a2.545 2.545 0 0 0 4.32 2.16L9 16h6l2.25 2.25c.48.48 1.13.75 1.8.75 1.56 0 2.75-1.37 2.53-2.91zM11 11H9v2H8v-2H6v-1h2V8h1v2h2v1zm4-1c-.55 0-1-.45-1-1s.45-1 1-1 1 .45 1 1-.45 1-1 1zm2 3c-.55 0-1-.45-1-1s.45-1 1-1 1 .45 1 1-.45 1-1 1z"/>',
    "photo_library": '<path d="M21 19V5c0-1.1-.9-2-2-2H5c-1.1 0-2 .9-2 2v14c0 1.1.9 2 2 2h14c1.1 0 2-.9 2-2zM8.5 13.5l2.5 3.01L14.5 12l4.5 6H5l3.5-4.5z"/>',
    "trophy": '<path d="M19 5h-2V3H7v2H5c-1.1 0-2 .9-2 2v1c0 2.55 1.92 4.63 4.39 4.94A5.01 5.01 0 0 0 11 15.9V19H7v2h10v-2h-4v-3.1a5.01 5.01 0 0 0 3.61-2.96C19.08 12.63 21 10.55 21 8V7c0-1.1-.9-2-2-2zM5 8V7h2v3.82C5.84 10.4 5 9.3 5 8zm14 0c0 1.3-.84 2.4-2 2.82V7h2v1z"/>',
    "visibility": '<path d="M12 4.5C7 4.5 2.73 7.61 1 12c1.73 4.39 6 7.5 11 7.5s9.27-3.11 11-7.5c-1.73-4.39-6-7.5-11-7.5zM12 17c-2.76 0-5-2.24-5-5s2.24-5 5-5 5 2.24 5 5-2.24 5-5 5zm0-8c-1.66 0-3 1.34-3 3s1.34 3 3 3 3-1.34 3-3-1.34-3-3-3z"/>',
    "backup": '<path d="M17 3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14c1.1 0 2-.9 2-2V7l-4-4zm-5 16c-1.66 0-3-1.34-3-3s1.34-3 3-3 3 1.34 3 3-1.34 3-3 3zm3-10H5V5h10v4z"/>',
    "tv_console": '<path d="M21 3H3c-1.1 0-2 .9-2 2v12c0 1.1.9 2 2 2h5v2h8v-2h5c1.1 0 1.99-.9 1.99-2L23 5c0-1.1-.9-2-2-2zm0 14H3V5h18v12z"/>',
    "interface": '<path fill-rule="evenodd" d="M3 3v8h8V3H3zm6 6H5V5h4v4zm-6 4v8h8v-8H3zm6 6H5v-4h4v4zm4-16v8h8V3h-8zm6 6h-4V5h4v4zm-6 4v8h8v-8h-8zm6 6h-4v-4h4v4z"/>',
    "palette": '<path d="M12 2C6.49 2 2 6.49 2 12s4.49 10 10 10a2.5 2.5 0 0 0 2.5-2.5c0-.61-.23-1.2-.64-1.67a.528.528 0 0 1-.13-.33c0-.28.22-.5.5-.5H16c3.31 0 6-2.69 6-6 0-4.96-4.49-9-10-9zm5.5 11c-.83 0-1.5-.67-1.5-1.5s.67-1.5 1.5-1.5 1.5.67 1.5 1.5-.67 1.5-1.5 1.5zm-3-4c-.83 0-1.5-.67-1.5-1.5S13.67 6 14.5 6s1.5.67 1.5 1.5S15.33 9 14.5 9zM5 11.5c0-.83.67-1.5 1.5-1.5s1.5.67 1.5 1.5S7.33 13 6.5 13 5 12.33 5 11.5zm6-4c0 .83-.67 1.5-1.5 1.5S8 8.33 8 7.5 8.67 6 9.5 6s1.5.67 1.5 1.5z"/>',
    "rounded_corner": '<path d="M19 19h2v2h-2v-2zm0-2h2v-2h-2v2zM3 13h2v-2H3v2zm0 4h2v-2H3v2zm0-8h2V7H3v2zm0-4h2V3H3v2zm4 0h2V3H7v2zm8 16h2v-2h-2v2zm-4 0h2v-2h-2v2zm4 0h2v-2h-2v2zm-8 0h2v-2H7v2zm-4 0h2v-2H3v2zM21 8c0-2.76-2.24-5-5-5h-5v2h5c1.65 0 3 1.35 3 3v5h2V8z"/>',
    "lock": '<path d="M18 8h-1V6c0-2.76-2.24-5-5-5S7 3.24 7 6v2H6c-1.1 0-2 .9-2 2v10c0 1.1.9 2 2 2h12c1.1 0 2-.9 2-2V10c0-1.1-.9-2-2-2zm-6 9c-1.1 0-2-.9-2-2s.9-2 2-2 2 .9 2 2-.9 2-2 2zm3.1-9H8.9V6c0-1.71 1.39-3.1 3.1-3.1 1.71 0 3.1 1.39 3.1 3.1v2z"/>',
    "language": '<path d="M11.99 2C6.47 2 2 6.48 2 12s4.47 10 9.99 10C17.52 22 22 17.52 22 12S17.52 2 11.99 2zm6.93 6h-2.95a15.65 15.65 0 0 0-1.38-3.56A8.03 8.03 0 0 1 18.92 8zM12 4.04c.83 1.2 1.48 2.53 1.91 3.96h-3.82c.43-1.43 1.08-2.76 1.91-3.96zM4.26 14C4.1 13.36 4 12.69 4 12s.1-1.36.26-2h3.38c-.08.66-.14 1.32-.14 2 0 .68.06 1.34.14 2H4.26zm.82 2h2.95c.32 1.25.78 2.45 1.38 3.56A7.987 7.987 0 0 1 5.08 16zm2.95-8H5.08a7.987 7.987 0 0 1 4.33-3.56A15.65 15.65 0 0 0 8.03 8zM12 19.96c-.83-1.2-1.48-2.53-1.91-3.96h3.82c-.43 1.43-1.08 2.76-1.91 3.96zM14.34 14H9.66c-.09-.66-.16-1.32-.16-2 0-.68.07-1.35.16-2h4.68c.09.65.16 1.32.16 2 0 .68-.07 1.34-.16 2zm.25 5.56c.6-1.11 1.06-2.31 1.38-3.56h2.95a8.03 8.03 0 0 1-4.33 3.56zM16.36 14c.08-.66.14-1.32.14-2 0-.68-.06-1.34-.14-2h3.38c.16.64.26 1.31.26 2s-.1 1.36-.26 2h-3.38z"/>',
    "info": '<path d="M12 2C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.48 10-10S17.52 2 12 2zm1 15h-2v-6h2v6zm0-8h-2V7h2v2z"/>',
    "guide": '<path d="M21 5c-1.11-.35-2.33-.5-3.5-.5-1.95 0-4.05.4-5.5 1.5-1.45-1.1-3.55-1.5-5.5-1.5S2.45 4.9 1 6v14.65c0 .25.25.5.5.5.1 0 .15-.05.25-.05C3.1 20.45 5.05 20 6.5 20c1.95 0 4.05.4 5.5 1.5 1.35-.85 3.8-1.5 5.5-1.5 1.65 0 3.35.3 4.75 1.05.1.05.15.05.25.05.25 0 .5-.25.5-.5V6c-.6-.45-1.25-.75-2-1zm0 13.5c-1.1-.35-2.3-.5-3.5-.5-1.7 0-4.15.65-5.5 1.5V8c1.35-.85 3.8-1.5 5.5-1.5 1.2 0 2.4.15 3.5.5v11.5z"/><path d="M17.5 10.5c.88 0 1.73.09 2.5.26V9.24c-.79-.15-1.64-.24-2.5-.24-1.7 0-3.24.29-4.5.83v1.66c1.13-.64 2.7-.99 4.5-.99zM13 12.49v1.66c1.13-.64 2.7-.99 4.5-.99.88 0 1.73.09 2.5.26V11.9c-.79-.15-1.64-.24-2.5-.24-1.7 0-3.24.3-4.5.83zm4.5 1.84c-1.7 0-3.24.29-4.5.83v1.66c1.13-.64 2.7-.99 4.5-.99.88 0 1.73.09 2.5.26v-1.52c-.79-.16-1.64-.24-2.5-.24z"/>',
    "link": '<path d="M3.9 12c0-1.71 1.39-3.1 3.1-3.1h4V7H7c-2.76 0-5 2.24-5 5s2.24 5 5 5h4v-1.9H7c-1.71 0-3.1-1.39-3.1-3.1zM8 13h8v-2H8v2zm9-6h-4v1.9h4c1.71 0 3.1 1.39 3.1 3.1s-1.39 3.1-3.1 3.1h-4V17h4c2.76 0 5-2.24 5-5s-2.24-5-5-5z"/>',
    "power": '<path d="M13 3h-2v10h2V3zm4.83 2.17-1.42 1.42A6.92 6.92 0 0 1 19 12c0 3.87-3.13 7-7 7A6.995 6.995 0 0 1 7.58 6.58L6.17 5.17A8.932 8.932 0 0 0 3 12c0 4.97 4.03 9 9 9s9-4.03 9-9c0-2.74-1.23-5.18-3.17-6.83z"/>',
}


def _make_settings_icon(kind: str, color: str, size: int = 24) -> QPixmap:
    """Renderizza le icone Material Filled ufficiali identiche a EasyLauncher Android."""
    scale = 2
    px_size = size * scale
    pm = QPixmap(px_size, px_size)
    pm.fill(Qt.transparent)
    inner = _MATERIAL_ICON_SVGS.get(kind, _MATERIAL_ICON_SVGS["info"])
    svg_xml = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="{color}">{inner}</svg>'
    renderer = QSvgRenderer(QByteArray(svg_xml.encode("utf-8")))
    p = QPainter(pm)
    renderer.render(p, QRectF(0, 0, px_size, px_size))
    p.end()
    pm.setDevicePixelRatio(scale)
    return pm


class SettingsMenuDialog(QDialog):
    """Menu impostazioni a griglia in stile EasyLauncher Android (raccoglie File, Strumenti, Interfaccia e Info)."""

    def __init__(self, main_win):
        super().__init__(main_win)
        self._mw = main_win
        from i18n import LANGUAGES, get_lang

        self._LANGUAGES = LANGUAGES
        self._get_lang = get_lang

        is_light = main_win.config.get("theme", "dark") == "light"
        acc = main_win.config.get("accent_color", "#f58a1f") or "#f58a1f"
        bg_surface = "#f4f6fa" if is_light else "#181c24"
        bg_card = "#ffffff" if is_light else "#222834"
        bg_card_hov = "#eef2f8" if is_light else "#2a3140"
        fg_primary = "#1a1d24" if is_light else "#eef1f7"
        fg_secondary = "#5a6475" if is_light else "#9aa4b8"
        border_col = "rgba(0,0,0,0.08)" if is_light else "rgba(255,255,255,0.08)"

        self.setWindowTitle(t("settings_menu_title"))
        self.setMinimumSize(740, 620)
        self.resize(800, 680)
        self.setStyleSheet(f"QDialog {{ background-color: {bg_surface}; color: {fg_primary}; }}")

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(12)

        hdr = QHBoxLayout()
        hdr.setSpacing(10)
        from ui.widgets import make_gear_icon
        gear_lbl = QLabel()
        gear_lbl.setPixmap(make_gear_icon(acc, 24).pixmap(24, 24))
        hdr.addWidget(gear_lbl)
        title_lbl = QLabel(t("settings_menu_title"))
        title_lbl.setStyleSheet(f"font-size: 18px; font-weight: bold; color: {fg_primary};")
        hdr.addWidget(title_lbl, 1)
        root.addLayout(hdr)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        body = QWidget()
        body.setStyleSheet("background: transparent;")
        sections_lay = QVBoxLayout(body)
        sections_lay.setContentsMargins(0, 0, 4, 0)
        sections_lay.setSpacing(10)

        sec_bg = "#e8ecf3" if is_light else "#13171f"
        sec_bd = "#cfd6e3" if is_light else "#2b313e"
        sec_css = f"QFrame#SettingsGroupCard {{ background-color: {sec_bg}; border: 1px solid {sec_bd}; border-radius: 12px; }}"

        def _make_group(sec_title: str = "") -> QGridLayout:
            frm = QFrame()
            frm.setObjectName("SettingsGroupCard")
            frm.setStyleSheet(sec_css)
            wrap = QVBoxLayout(frm)
            wrap.setContentsMargins(10, 8, 10, 10)
            wrap.setSpacing(8)
            if sec_title:
                st = QLabel(sec_title)
                st.setStyleSheet(f"font-size: 12.5px; font-weight: 700; color: {acc}; background: transparent;")
                wrap.addWidget(st)
            g = QGridLayout()
            g.setContentsMargins(0, 0, 0, 0)
            g.setHorizontalSpacing(8)
            g.setVerticalSpacing(8)
            g.setColumnStretch(0, 1)
            g.setColumnStretch(1, 1)
            wrap.addLayout(g)
            sections_lay.addWidget(frm)
            return g

        card_css = (
            f"QPushButton {{ background-color: {bg_card}; border: 1px solid {border_col}; "
            f"border-radius: 10px; text-align: left; padding: 0px; }} "
            f"QPushButton:hover {{ background-color: {bg_card_hov}; }}"
        )

        def add_card(target_grid: QGridLayout, row: int, col: int, icon_kind: str, title: str, subtitle: str, callback) -> QLabel:
            btn = QPushButton()
            btn.setCursor(Qt.PointingHandCursor)
            btn.setStyleSheet(card_css)
            btn.setMinimumHeight(62)
            blay = QHBoxLayout(btn)
            blay.setContentsMargins(10, 8, 10, 8)
            blay.setSpacing(12)

            ico = QLabel()
            if icon_kind == "android_export":
                from .media_helpers import make_android_export_icon

                ico.setFixedSize(48, 24)
                ico.setAlignment(Qt.AlignCenter)
                ico.setPixmap(make_android_export_icon(22).pixmap(48, 22))
            else:
                ico.setFixedSize(28, 28)
                ico.setAlignment(Qt.AlignCenter)
                ico.setPixmap(_make_settings_icon(icon_kind, acc, 22))
            ico.setStyleSheet("background: transparent; border: none;")
            ico.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            blay.addWidget(ico)

            tcol = QVBoxLayout()
            tcol.setContentsMargins(0, 0, 0, 0)
            tcol.setSpacing(2)
            t_lbl = QLabel(title.replace("&", ""))
            t_lbl.setStyleSheet(f"font-size: 13.5px; font-weight: bold; color: {fg_primary}; background: transparent; border: none;")
            t_lbl.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            s_lbl = QLabel(subtitle)
            s_lbl.setStyleSheet(f"font-size: 11px; color: {fg_secondary}; background: transparent; border: none;")
            s_lbl.setWordWrap(True)
            s_lbl.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            tcol.addWidget(t_lbl)
            tcol.addWidget(s_lbl)
            blay.addLayout(tcol, 1)

            btn.clicked.connect(callback)
            target_grid.addWidget(btn, row, col)
            return s_lbl

        def run_and_close(fn):
            self.accept()
            QTimer.singleShot(0, fn)

        def toggle_fullscreen():
            new_val = not bool(main_win.config.get("start_fullscreen", False))
            if hasattr(main_win, "start_fullscreen_cb"):
                main_win.start_fullscreen_cb.setChecked(new_val)
            else:
                main_win._toggle_start_fullscreen(new_val)
            fs_sub_lbl.setText(t("set_fullscreen_on") if new_val else t("set_fullscreen_off"))

        def pick_language():
            dlg = QDialog(self)
            dlg.setWindowTitle(t("menu_select_language"))
            dlg.setMinimumWidth(300)
            dlg.setStyleSheet(f"QDialog {{ background-color: {bg_surface}; color: {fg_primary}; }}")
            dl = QVBoxLayout(dlg)
            dl.setSpacing(8)
            cur = self._get_lang()
            for code, label in self._LANGUAGES:
                b = QPushButton(f"{'✓ ' if code == cur else ''}{label}")
                b.setCursor(Qt.PointingHandCursor)
                b.setStyleSheet(
                    f"QPushButton {{ background-color: {bg_card}; color: {acc if code == cur else fg_primary}; "
                    f"border: 1px solid {acc if code == cur else border_col}; border-radius: 10px; padding: 9px 12px; font-weight: {'bold' if code == cur else 'normal'}; text-align: left; }} "
                    f"QPushButton:hover {{ background-color: {bg_card_hov}; }}"
                )
                b.clicked.connect(
                    lambda _=False, c=code: (
                        dlg.accept(),
                        main_win._set_ui_language(c),
                        self.accept(),
                        QTimer.singleShot(0, main_win._open_settings_menu),
                    )
                )
                dl.addWidget(b)
            lfoot = QHBoxLayout()
            lfoot.addStretch(1)
            lclose = QPushButton(t("btn_close"))
            lclose.setCursor(Qt.PointingHandCursor)
            lclose.clicked.connect(dlg.reject)
            lfoot.addWidget(lclose)
            dl.addLayout(lfoot)
            dlg.exec()

        def open_sub_menu(header_icon: str, header_title: str, items: list[tuple[str, str, str, object]]) -> None:
            dlg = QDialog(self)
            dlg.setWindowTitle(header_title.replace("&", ""))
            dlg.setMinimumWidth(440)
            dlg.setStyleSheet(f"QDialog {{ background-color: {bg_surface}; color: {fg_primary}; }}")
            dl = QVBoxLayout(dlg)
            dl.setContentsMargins(18, 16, 18, 14)
            dl.setSpacing(8)

            ihdr = QHBoxLayout()
            ihdr.setSpacing(8)
            i_ico = QLabel()
            i_ico.setFixedSize(24, 24)
            i_ico.setAlignment(Qt.AlignCenter)
            i_ico.setPixmap(_make_settings_icon(header_icon, acc, 22))
            i_ico.setStyleSheet("background: transparent;")
            i_lbl = QLabel(header_title.replace("&", ""))
            i_lbl.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
            i_lbl.setStyleSheet(f"font-size: 17px; font-weight: bold; color: {fg_primary}; background: transparent;")
            ihdr.addWidget(i_ico)
            ihdr.addWidget(i_lbl, 1)
            dl.addLayout(ihdr)

            for icon_kind, title, subtitle, fn in items:
                b = QPushButton()
                b.setCursor(Qt.PointingHandCursor)
                b.setStyleSheet(card_css)
                b.setMinimumHeight(58)
                bl = QHBoxLayout(b)
                bl.setContentsMargins(10, 8, 10, 8)
                bl.setSpacing(12)
                ico = QLabel()
                ico.setFixedSize(28, 28)
                ico.setAlignment(Qt.AlignCenter)
                ico.setPixmap(_make_settings_icon(icon_kind, acc, 22))
                ico.setStyleSheet("background: transparent; border: none;")
                ico.setAttribute(Qt.WA_TransparentForMouseEvents, True)
                bl.addWidget(ico)
                tc = QVBoxLayout()
                tc.setContentsMargins(0, 0, 0, 0)
                tc.setSpacing(2)
                tl = QLabel(title.replace("&", ""))
                tl.setStyleSheet(f"font-size: 13.5px; font-weight: bold; color: {fg_primary}; background: transparent; border: none;")
                tl.setAttribute(Qt.WA_TransparentForMouseEvents, True)
                sl = QLabel(subtitle)
                sl.setStyleSheet(f"font-size: 11px; color: {fg_secondary}; background: transparent; border: none;")
                sl.setWordWrap(True)
                sl.setAttribute(Qt.WA_TransparentForMouseEvents, True)
                tc.addWidget(tl)
                tc.addWidget(sl)
                bl.addLayout(tc, 1)
                b.clicked.connect(lambda _=False, f=fn: (dlg.accept(), f()))
                dl.addWidget(b)

            dl.addStretch(1)
            ifoot = QHBoxLayout()
            ifoot.addStretch(1)
            iclose = QPushButton(t("btn_close"))
            iclose.setCursor(Qt.PointingHandCursor)
            iclose.clicked.connect(dlg.accept)
            ifoot.addWidget(iclose)
            dl.addLayout(ifoot)
            dlg.adjustSize()
            dlg.exec()

        def open_info_menu():
            open_sub_menu(
                "info",
                t("menu_info"),
                [
                    ("guide", t("act_guide"), t("set_guide_sub"), lambda: run_and_close(main_win._open_user_guide)),
                    ("refresh", t("act_check_updates"), t("set_updates_sub"), lambda: run_and_close(main_win._check_updates_interactive)),
                    ("info", t("act_version"), t("set_version_sub"), lambda: run_and_close(main_win._open_about_dialog)),
                    ("link", "GitHub", t("set_github_sub"), lambda: run_and_close(main_win._open_github)),
                ],
            )

        def open_interface_menu():
            def _clean_iface(s: str) -> str:
                return s.replace("🎨 ", "").replace("🎨", "").rstrip(".… ").strip()

            open_sub_menu(
                "interface",
                t("menu_interface"),
                [
                    ("palette", _clean_iface(t("act_appearance")), t("set_appearance_sub"), lambda: run_and_close(main_win._open_appearance)),
                    ("rounded_corner", _clean_iface(t("act_corner_radius")), t("set_corner_sub"), lambda: run_and_close(main_win._open_corner_radius_dialog)),
                    ("lock", _clean_iface(t("act_lock_layout")), t("set_lock_sub"), lambda: run_and_close(main_win._open_lock_layout)),
                ],
            )

        cur_lang_name = dict(self._LANGUAGES).get(self._get_lang(), self._get_lang().upper())
        is_fs = bool(main_win.config.get("start_fullscreen", False))

        g1 = _make_group(t("set_sec_platforms"))
        add_card(g1, 0, 0, "new_platform", t("act_new_plat"), t("set_new_plat_sub"), lambda: run_and_close(main_win._quick_new_platform))
        add_card(g1, 0, 1, "refresh", t("act_scan_all"), t("set_scan_all_sub"), lambda: run_and_close(main_win._open_scan_platforms_dialog))
        add_card(g1, 1, 0, "photo_library", t("act_scrape"), t("set_scrape_sub"), lambda: run_and_close(main_win._open_batch_scrape))
        add_card(g1, 1, 1, "gamepad", t("act_plats"), t("set_plats_sub"), lambda: run_and_close(main_win._open_platforms))

        g2 = _make_group(t("set_sec_options"))
        add_card(g2, 0, 0, "trophy", t("act_trophies").replace("🏆 ", ""), t("set_trophies_sub"), lambda: run_and_close(main_win._open_retroachievements))
        add_card(g2, 0, 1, "visibility", t("act_hidden_games").replace("👁 ", "").replace("👁️ ", ""), t("set_hidden_sub"), lambda: run_and_close(main_win._open_hidden_games))
        add_card(g2, 1, 0, "interface", t("menu_interface"), t("set_interface_sub"), open_interface_menu)
        add_card(g2, 1, 1, "language", t("menu_select_language"), f"{cur_lang_name} — {t('set_lang_sub')}", pick_language)
        add_card(g2, 2, 0, "info", t("menu_info"), t("set_info_sub"), open_info_menu)
        add_card(g2, 2, 1, "backup", t("act_backup"), t("set_backup_sub"), lambda: run_and_close(main_win._open_backup_restore))
        add_card(g2, 3, 0, "android_export", t("exp_and_title"), t("exp_and_plats_lbl"), lambda: run_and_close(main_win._open_export_android))

        bottom_cards = QHBoxLayout()
        bottom_cards.setContentsMargins(0, 2, 0, 0)
        bottom_cards.setSpacing(10)

        # Card Modalità Console (F11) con spunta integrata "Avvia in Modalità Console"
        bs_card = QPushButton()
        bs_card.setCursor(Qt.PointingHandCursor)
        bs_card.setStyleSheet(card_css)
        bs_card.setMinimumHeight(80)
        bs_lay = QHBoxLayout(bs_card)
        bs_lay.setContentsMargins(12, 8, 12, 8)
        bs_lay.setSpacing(12)
        bs_ico = QLabel()
        bs_ico.setFixedSize(28, 28)
        bs_ico.setAlignment(Qt.AlignCenter)
        bs_ico.setPixmap(make_console_mode_icon(acc, 24).pixmap(24, 24))
        bs_ico.setStyleSheet("background: transparent; border: none;")
        bs_ico.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        bs_lay.addWidget(bs_ico)
        bs_col = QVBoxLayout()
        bs_col.setContentsMargins(0, 0, 0, 0)
        bs_col.setSpacing(3)
        bs_title = QLabel(t("act_bigscreen_menu").replace("&", ""))
        bs_title.setStyleSheet(f"font-size: 13.5px; font-weight: bold; color: {fg_primary}; background: transparent; border: none;")
        bs_title.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        bs_sub = QLabel(t("set_bigscreen_sub"))
        bs_sub.setStyleSheet(f"font-size: 11px; color: {fg_secondary}; background: transparent; border: none;")
        bs_sub.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        fs_cb = QCheckBox(t("act_start_fullscreen"))
        fs_cb.setCursor(Qt.PointingHandCursor)
        fs_cb.setChecked(is_fs)
        fs_cb.setStyleSheet(
            f"QCheckBox {{ color: {fg_primary}; font-size: 11.5px; spacing: 6px; background: transparent; border: none; padding-top: 2px; }} "
            f"QCheckBox::indicator {{ width: 14px; height: 14px; border-radius: 3px; border: 1.5px solid #94a3b8; background-color: {'#ffffff' if is_light else '#141822'}; }} "
            f"QCheckBox::indicator:hover {{ border-color: {acc}; }} "
            f"QCheckBox::indicator:checked {{ background-color: {acc}; border-color: {acc}; }}"
        )
        fs_cb.toggled.connect(
            lambda checked: (
                main_win.start_fullscreen_cb.setChecked(checked)
                if hasattr(main_win, "start_fullscreen_cb")
                else main_win._toggle_start_fullscreen(checked)
            )
        )
        bs_col.addWidget(bs_title)
        bs_col.addWidget(bs_sub)
        bs_col.addWidget(fs_cb)
        bs_lay.addLayout(bs_col, 1)
        bs_card.clicked.connect(lambda: run_and_close(main_win._open_bigscreen))
        bottom_cards.addWidget(bs_card, 1)

        # Card Esci da EasyLauncher (in rosso, affiancata a Modalità Console)
        quit_card = QPushButton()
        quit_card.setCursor(Qt.PointingHandCursor)
        quit_card.setMinimumHeight(80)
        quit_card.setStyleSheet(
            "QPushButton { background-color: rgba(239, 83, 80, 0.08); border: 1px solid rgba(239, 83, 80, 0.35); "
            "border-radius: 12px; text-align: left; padding: 0px; } "
            "QPushButton:hover { background-color: rgba(239, 83, 80, 0.17); border: 1px solid #ef5350; }"
        )
        qlay = QHBoxLayout(quit_card)
        qlay.setContentsMargins(12, 8, 12, 8)
        qlay.setSpacing(12)
        q_ico = QLabel()
        q_ico.setFixedSize(28, 28)
        q_ico.setAlignment(Qt.AlignCenter)
        q_ico.setPixmap(_make_settings_icon("power", "#ef5350", 22))
        q_ico.setStyleSheet("background: transparent; border: none;")
        q_ico.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        qlay.addWidget(q_ico)
        qcol = QVBoxLayout()
        qcol.setContentsMargins(0, 0, 0, 0)
        qcol.setSpacing(2)
        q_title = QLabel(t("set_quit_title"))
        q_title.setStyleSheet("font-size: 13.5px; font-weight: bold; color: #ef5350; background: transparent; border: none;")
        q_title.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        q_sub = QLabel(t("set_quit_sub"))
        q_sub.setStyleSheet(f"font-size: 11px; color: {fg_secondary}; background: transparent; border: none;")
        q_sub.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        qcol.addWidget(q_title)
        qcol.addWidget(q_sub)
        qlay.addLayout(qcol, 1)
        quit_card.clicked.connect(lambda: (self.accept(), main_win.close()))
        bottom_cards.addWidget(quit_card, 1)
        sections_lay.addLayout(bottom_cards)
        sections_lay.addStretch(1)

        scroll.setWidget(body)
        root.addWidget(scroll, 1)

        footer = QHBoxLayout()
        footer.addStretch(1)

        close_btn = QPushButton(t("btn_close"))
        close_btn.setCursor(Qt.PointingHandCursor)
        close_btn.clicked.connect(self.accept)
        footer.addWidget(close_btn)
        root.addLayout(footer)

        body.adjustSize()
        ideal_h = body.sizeHint().height() + 116
        avail_h = 900
        try:
            scr = self.screen() or main_win.screen()
            if scr is not None:
                avail_h = max(620, scr.availableGeometry().height() - 48)
        except Exception:
            pass
        self.resize(800, min(max(620, ideal_h), avail_h))
