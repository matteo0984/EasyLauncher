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
from PySide6.QtCore import QObject, QPointF, QRect, QRectF, QRunnable, QSize, Qt, QThread, QThreadPool, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QImage, QPainter, QPainterPath, QPen, QPixmap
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

from .media_helpers import _password_row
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
        if btns.button(QDialogButtonBox.Save):
            btns.button(QDialogButtonBox.Save).setText(t("dlg_btn_save"))
        if btns.button(QDialogButtonBox.Cancel):
            btns.button(QDialogButtonBox.Cancel).setText(t("dlg_btn_cancel"))
        btns.accepted.connect(self._save)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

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

        info = QLabel(t("backup_info"))
        info.setWordWrap(True)
        info.setObjectName("MutedHint")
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
        if QMessageBox.question(self, t("bk_confirm_title"), msg) != QMessageBox.Yes:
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
        self.resize(640, 470)

        lay = QVBoxLayout(self)
        lay.setSpacing(14)

        # 0) Profilo salvato (Profilo Default non modificabile)
        prof_row = QHBoxLayout()
        prof_lbl = QLabel(t("app_profile_lbl"))
        prof_lbl.setStyleSheet("font-weight: bold;")
        self.profile_cb = QComboBox()
        self.profile_cb.currentIndexChanged.connect(self._on_profile_changed)
        prof_row.addWidget(prof_lbl)
        prof_row.addWidget(self.profile_cb, 1)
        lay.addLayout(prof_row)

        # 1) Tema (Scuro / Bianco)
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
        lay.addLayout(theme_row)

        # 2) Colore/Sfondo unificato + per le 3 sezioni (cornice dinamica con accent_color)
        self.bg_frame = QGroupBox(t("app_bg_group"))
        self.bg_frame.setObjectName("BgGroupBox")
        bg_grid = QGridLayout(self.bg_frame)
        bg_grid.setContentsMargins(10, 12, 10, 10)
        bg_grid.setVerticalSpacing(8)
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

        sections = (
            ("bg_left", "bg_color_left", t("app_bg_left")),
            ("bg_center", "bg_color_center", t("app_bg_center")),
            ("bg_right", "bg_color_right", t("app_bg_right")),
        )
        for row_idx, (img_key, col_key, caption) in enumerate(sections):
            lbl = QLabel(caption)
            lbl.setStyleSheet("font-weight: bold;")
            val_box, sw, path_lbl = _make_val_cell()
            color_btn = QPushButton(t("app_bg_color_btn"))
            color_btn.clicked.connect(lambda _c=False, ik=img_key, ck=col_key: self._pick_bg_color(ik, ck))
            browse_btn = QPushButton(t("btn_browse"))
            browse_btn.clicked.connect(lambda _c=False, ik=img_key, ck=col_key: self._browse_bg(ik, ck))
            clear_btn = QPushButton("🗑")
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
        u_clear_btn = QPushButton("🗑")
        u_clear_btn.setToolTip(t("app_bg_clear"))
        u_clear_btn.setFixedWidth(36)
        u_clear_btn.clicked.connect(lambda _c=False: self._clear_bg("bg_unified", "bg_color_unified"))
        bg_grid.addWidget(self.unified_cb, 3, 0)
        bg_grid.addWidget(u_box, 3, 1)
        bg_grid.addWidget(u_color_btn, 3, 2)
        bg_grid.addWidget(u_browse_btn, 3, 3)
        bg_grid.addWidget(u_clear_btn, 3, 4)
        self._bg_labels["bg_unified"] = (u_sw, u_path_lbl)
        self._bg_clear_btns["bg_unified"] = u_clear_btn
        self._unified_controls.extend([u_box, u_color_btn, u_browse_btn, u_clear_btn])

        # Sfondo sfocato dinamico (LaunchBox / Playnite) + scelta sezioni SX / Centrale / DX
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
        bg_grid.addWidget(dyn_hdr, 4, 0, 1, 5)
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
        bg_grid.addWidget(dyn_row, 5, 0, 1, 5)
        self._dyn_blur_controls = [
            self._dyn_blur_lbl, self._dyn_blur_slider, self._dyn_blur_val,
            self._dyn_int_lbl, self._dyn_int_slider, self._dyn_int_val,
        ]

        bg_grid.setColumnStretch(1, 1)
        lay.addWidget(self.bg_frame)

        # 3) Colore selezione e linee divisorie (righe uniformi)
        line_grid = QGridLayout()
        line_grid.setVerticalSpacing(8)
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
            clear_btn = QPushButton("🗑")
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
        lay.addLayout(line_grid)

        lay.addStretch(1)

        # 4) Azioni profilo + Chiudi
        bottom = QHBoxLayout()
        self.save_profile_btn = QPushButton(t("app_profile_save"))
        self.save_profile_btn.clicked.connect(self._save_current_profile)
        self.save_as_profile_btn = QPushButton(t("app_profile_save_as"))
        self.save_as_profile_btn.clicked.connect(self._save_profile_as)
        self.del_profile_btn = QPushButton(t("app_profile_delete"))
        self.del_profile_btn.clicked.connect(self._delete_current_profile)
        bottom.addWidget(self.save_profile_btn)
        bottom.addWidget(self.save_as_profile_btn)
        bottom.addWidget(self.del_profile_btn)
        bottom.addStretch(1)
        close_btn = QPushButton(t("dlg_btn_close"))
        close_btn.setObjectName("AccentButton")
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
            p_idx = self.profile_cb.findData(cur_prof)
            if p_idx < 0:
                p_idx = 0
            if self.profile_cb.currentIndex() != p_idx:
                self.profile_cb.blockSignals(True)
                self.profile_cb.setCurrentIndex(p_idx)
                self.profile_cb.blockSignals(False)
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
            self.setStyleSheet(
                f"QPushButton:disabled {{ background-color: {dis_bg}; color: {dis_fg}; border-color: {dis_bd}; }} "
                f"QLabel:disabled, QCheckBox:disabled {{ color: {dis_fg}; }} "
                f"QCheckBox::indicator:disabled {{ background-color: {dis_bg}; border-color: {dis_bd}; }}"
            )
            self.bg_frame.setStyleSheet(
                f"QGroupBox#BgGroupBox {{"
                f" border: 1px solid {acc};"
                f" border-radius: 6px;"
                f" margin-top: 10px;"
                f" padding-top: 8px;"
                f" background-color: transparent;"
                f"}}"
                f"QGroupBox#BgGroupBox::title {{"
                f" subcontrol-origin: margin;"
                f" subcontrol-position: top left;"
                f" left: 10px;"
                f" padding: 0 6px;"
                f" color: {acc};"
                f" font-weight: bold;"
                f"}}"
            )

        unified = bool(self.config.get("bg_unified_enabled", False))
        dyn_blur = bool(self.config.get("bg_dynamic_blur", True))
        dyn_l = dyn_blur and bool(self.config.get("bg_dynamic_left", False))
        dyn_c = dyn_blur and bool(self.config.get("bg_dynamic_center", True))
        dyn_r = dyn_blur and bool(self.config.get("bg_dynamic_right", True))
        any_dyn = dyn_l or dyn_c or dyn_r
        dyn_sec_map = {"bg_left": dyn_l, "bg_center": dyn_c, "bg_right": dyn_r}

        if hasattr(self, "unified_cb"):
            self.unified_cb.blockSignals(True)
            self.unified_cb.setChecked(unified)
            self._set_trash_enabled(self.unified_cb, not any_dyn)
            self.unified_cb.blockSignals(False)
        for w in self._unified_controls:
            self._set_trash_enabled(w, (not any_dyn) and unified)
        for ik, row_ws in self._per_section_rows.items():
            row_on = (not dyn_sec_map[ik]) and (any_dyn or (not unified))
            for w in row_ws:
                self._set_trash_enabled(w, row_on)

        if hasattr(self, "dyn_blur_cb"):
            self.dyn_blur_cb.blockSignals(True)
            self.dyn_blur_cb.setChecked(dyn_blur)
            self.dyn_blur_cb.blockSignals(False)
            for cb, key in (
                (self.dyn_left_cb, "bg_dynamic_left"),
                (self.dyn_center_cb, "bg_dynamic_center"),
                (self.dyn_right_cb, "bg_dynamic_right"),
            ):
                cb.blockSignals(True)
                cb.setChecked(bool(self.config.get(key, key != "bg_dynamic_left")))
                cb.blockSignals(False)
                self._set_trash_enabled(cb, dyn_blur)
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
                if key == "bg_unified":
                    row_enabled = (not any_dyn) and unified
                else:
                    row_enabled = (not dyn_sec_map[key]) and (any_dyn or (not unified))
                self._set_trash_enabled(self._bg_clear_btns[key], row_enabled and bool(val or col))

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
                is_custom = (col.lower() != "#f58a1f") if key == "accent_color" else bool(col and QColor(col).isValid())
                btn_on = (not div_transp and is_custom) if key == "divider_color" else is_custom
                self._set_trash_enabled(self._line_clear_btns[key], btn_on)

    def _emit_apply(self) -> None:
        self.config.save()
        if callable(self._on_apply):
            self._on_apply()
        self._refresh_controls()

    def _on_unified_toggled(self, checked: bool) -> None:
        self.config.data["bg_unified_enabled"] = bool(checked)
        self._emit_apply()

    def _on_dyn_blur_toggled(self, checked: bool) -> None:
        self.config.data["bg_dynamic_blur"] = bool(checked)
        self._emit_apply()

    def _on_dyn_section_toggled(self, key: str, checked: bool) -> None:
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
        self.profile_cb.blockSignals(True)
        self.profile_cb.clear()
        self.profile_cb.addItem(t("app_profile_default"), "__default__")
        profiles = self.config.get("appearance_profiles") or {}
        if isinstance(profiles, dict):
            for pname in sorted(profiles.keys(), key=str.casefold):
                self.profile_cb.addItem(pname, pname)
        cur_prof = self.config.get("active_appearance_profile", "__default__") or "__default__"
        idx = self.profile_cb.findData(cur_prof)
        self.profile_cb.setCurrentIndex(idx if idx >= 0 else 0)
        self.profile_cb.blockSignals(False)

    def _on_profile_changed(self) -> None:
        prof_id = self.profile_cb.currentData() or "__default__"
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
        ans = QMessageBox.question(
            self,
            t("app_profile_delete"),
            t("app_profile_delete_confirm", name=prof_id),
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if ans != QMessageBox.Yes:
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


class ChooseFavoriteFolderDialog(QDialog):
    """Finestra con spunte per inserire un gioco in una o più cartelle preferiti o rimuoverlo da tutte."""

    def __init__(self, parent: QWidget, db: Database, game_id: int, game_title: str):
        super().__init__(parent)
        self.db = db
        self.game_id = game_id
        self.selected_folder_ids: list[int] = []
        self._checked_ids: set[int] = db.get_game_favorite_folder_ids(game_id)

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
        new_btn.clicked.connect(self._create_new_folder)
        bottom.addWidget(new_btn)

        if self._checked_ids:
            rem_btn = QPushButton(t("fav_remove_all"))
            rem_btn.clicked.connect(self._remove_all)
            bottom.addWidget(rem_btn)

        bottom.addStretch(1)
        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        bottom.addWidget(btns)
        lay.addLayout(bottom)

        self._reload()

    def _on_item_changed(self, item: QListWidgetItem) -> None:
        fid = item.data(Qt.UserRole)
        if fid is None:
            return
        if item.checkState() == Qt.Checked:
            self._checked_ids.add(int(fid))
        else:
            self._checked_ids.discard(int(fid))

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
        name, ok = QInputDialog.getText(self, t("fav_new_folder"), t("fav_folder_prompt"))
        if not ok or not name.strip():
            return
        fid = self.db.create_favorite_folder(name.strip())
        self._checked_ids.add(fid)
        self._reload()

    def _remove_all(self) -> None:
        self._checked_ids.clear()
        self.selected_folder_ids = []
        super().accept()

    def accept(self) -> None:
        self.selected_folder_ids = sorted(self._checked_ids)
        super().accept()


class RetroAchievementsDialog(QDialog):
    """Finestra dedicata a Trofei / RetroAchievements (Username, Web API Key e riepilogo libreria)."""

    def __init__(self, parent: QWidget, db: Database, config: Config):
        super().__init__(parent)
        self.db = db
        self.config = config
        self.setWindowTitle(t("ra_title"))
        self.resize(520, 320)

        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        intro = QLabel(t("ra_dlg_desc"))
        intro.setWordWrap(True)
        lay.addWidget(intro)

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

        hint = QLabel(t("ra_key_hint"))
        hint.setOpenExternalLinks(True)
        hint.setObjectName("MutedHint")
        lay.addWidget(hint)

        # Riepilogo giochi sincronizzati in libreria
        row_stats = self.db._conn().execute(
            "SELECT COUNT(*), COALESCE(SUM(ra_achievements_unlocked), 0), COALESCE(SUM(ra_achievements_total), 0) "
            "FROM games WHERE ra_achievements_total > 0"
        ).fetchone()
        synced_games = int(row_stats[0] or 0) if row_stats else 0
        sum_unl = int(row_stats[1] or 0) if row_stats else 0
        sum_tot = int(row_stats[2] or 0) if row_stats else 0
        stats_lbl = QLabel(t("ra_stats_summary", synced=synced_games, unlocked=sum_unl, total=sum_tot))
        stats_lbl.setObjectName("MutedHint")
        lay.addWidget(stats_lbl)
        lay.addStretch(1)

        btns = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        if btns.button(QDialogButtonBox.Save):
            btns.button(QDialogButtonBox.Save).setText(t("dlg_btn_save"))
        if btns.button(QDialogButtonBox.Cancel):
            btns.button(QDialogButtonBox.Cancel).setText(t("dlg_btn_cancel"))
        btns.accepted.connect(self._save)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

    def _save(self) -> None:
        api_keys = dict(self.config.get("api_keys", {}) or {})
        api_keys["ra_username"] = self.ra_user_ed.text().strip()
        api_keys["ra_api_key"] = self.ra_key_ed.text().strip()
        self.config.data["api_keys"] = api_keys
        self.config.save()
        self.accept()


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


def _make_settings_icon(kind: str, color: str, size: int = 24) -> QPixmap:
    """Disegna icone vettoriali uniformate in stile EasyLauncher Android."""
    scale = 2
    px_size = size * scale
    pm = QPixmap(px_size, px_size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.scale(px_size / 24.0, px_size / 24.0)

    col = QColor(color)
    pen = QPen(col, 1.9, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)

    if kind == "new_platform":
        path = QPainterPath()
        path.moveTo(3, 6)
        path.lineTo(9.5, 6)
        path.lineTo(11.5, 8)
        path.lineTo(21, 8)
        path.lineTo(21, 19)
        path.lineTo(3, 19)
        path.closeSubpath()
        p.drawPath(path)
        p.drawLine(QPointF(12, 11), QPointF(12, 16))
        p.drawLine(QPointF(9.5, 13.5), QPointF(14.5, 13.5))
    elif kind == "refresh":
        p.drawArc(QRectF(4.5, 4.5, 15, 15), 40 * 16, 285 * 16)
        arr = QPainterPath()
        arr.moveTo(19.5, 4.5)
        arr.lineTo(19.5, 9.5)
        arr.lineTo(14.5, 9.5)
        p.drawPath(arr)
    elif kind == "gamepad":
        p.drawRoundedRect(QRectF(2.5, 6.5, 19, 11), 4.5, 4.5)
        p.drawLine(QPointF(6.5, 12), QPointF(10.5, 12))
        p.drawLine(QPointF(8.5, 10), QPointF(8.5, 14))
        p.setBrush(col)
        p.setPen(Qt.NoPen)
        p.drawEllipse(QPointF(15.2, 10.7), 1.15, 1.15)
        p.drawEllipse(QPointF(17.5, 13.0), 1.15, 1.15)
    elif kind == "photo_library":
        p.drawRoundedRect(QRectF(3, 4.5, 18, 15), 2.5, 2.5)
        p.setBrush(col)
        p.setPen(Qt.NoPen)
        p.drawEllipse(QPointF(8.2, 9.2), 1.5, 1.5)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        mt = QPainterPath()
        mt.moveTo(4.5, 17.5)
        mt.lineTo(9.5, 12.5)
        mt.lineTo(13, 15.8)
        mt.lineTo(16, 12.2)
        mt.lineTo(19.5, 17.5)
        p.drawPath(mt)
    elif kind == "trophy":
        cup = QPainterPath()
        cup.moveTo(7, 4.5)
        cup.lineTo(17, 4.5)
        cup.lineTo(16.2, 11.5)
        cup.quadTo(12, 15.5, 7.8, 11.5)
        cup.closeSubpath()
        p.drawPath(cup)
        p.drawArc(QRectF(3.5, 5.5, 3.5, 5), 90 * 16, 180 * 16)
        p.drawArc(QRectF(17, 5.5, 3.5, 5), -90 * 16, 180 * 16)
        p.drawLine(QPointF(12, 14), QPointF(12, 18.5))
        p.drawLine(QPointF(8, 19), QPointF(16, 19))
    elif kind == "visibility":
        eye = QPainterPath()
        eye.moveTo(2.5, 12)
        eye.quadTo(12, 4.5, 21.5, 12)
        eye.quadTo(12, 19.5, 2.5, 12)
        p.drawPath(eye)
        p.drawEllipse(QPointF(12, 12), 2.8, 2.8)
    elif kind == "backup":
        p.drawRoundedRect(QRectF(4, 4, 16, 16), 2.2, 2.2)
        p.drawRect(QRectF(7.5, 4, 9, 5.5))
        p.drawRect(QRectF(7, 13, 10, 7))
    elif kind == "tv_console":
        p.drawRoundedRect(QRectF(3, 4.5, 18, 12.5), 2.2, 2.2)
        p.drawLine(QPointF(12, 17), QPointF(12, 19.5))
        p.drawLine(QPointF(8, 19.5), QPointF(16, 19.5))
    elif kind == "interface":
        p.drawRoundedRect(QRectF(3.5, 4, 17, 16), 2.5, 2.5)
        p.drawLine(QPointF(3.5, 9), QPointF(20.5, 9))
        p.drawLine(QPointF(9.5, 9), QPointF(9.5, 20))
    elif kind == "palette":
        p.drawArc(QRectF(3.5, 3.5, 17, 17), -15 * 16, 285 * 16)
        pal = QPainterPath()
        pal.moveTo(19.8, 14)
        pal.quadTo(16, 14, 15.5, 16.5)
        pal.quadTo(15, 19.5, 12, 20.3)
        p.drawPath(pal)
        p.setBrush(col)
        p.setPen(Qt.NoPen)
        for dx, dy in ((8.5, 8.5), (12.5, 7.5), (16, 9.5), (7.5, 13)):
            p.drawEllipse(QPointF(dx, dy), 1.25, 1.25)
    elif kind == "rounded_corner":
        p.drawRoundedRect(QRectF(4.5, 4.5, 15, 15), 5.0, 5.0)
        p.drawRoundedRect(QRectF(8.5, 8.5, 7, 7), 2.0, 2.0)
    elif kind == "lock":
        p.drawRoundedRect(QRectF(5, 10.5, 14, 9.5), 2.2, 2.2)
        p.drawArc(QRectF(8, 4.5, 8, 10), 0, 180 * 16)
        p.setBrush(col)
        p.setPen(Qt.NoPen)
        p.drawEllipse(QPointF(12, 15), 1.3, 1.3)
    elif kind == "language":
        p.drawEllipse(QPointF(12, 12), 8.5, 8.5)
        p.drawEllipse(QPointF(12, 12), 3.8, 8.5)
        p.drawLine(QPointF(3.8, 12), QPointF(20.2, 12))
        p.drawLine(QPointF(5.3, 7.5), QPointF(18.7, 7.5))
        p.drawLine(QPointF(5.3, 16.5), QPointF(18.7, 16.5))
    elif kind == "guide":
        bk = QPainterPath()
        bk.moveTo(12, 6.5)
        bk.quadTo(7.5, 5, 3.5, 6.5)
        bk.lineTo(3.5, 18.5)
        bk.quadTo(7.5, 17, 12, 18.5)
        bk.quadTo(16.5, 17, 20.5, 18.5)
        bk.lineTo(20.5, 6.5)
        bk.quadTo(16.5, 5, 12, 6.5)
        bk.lineTo(12, 18.5)
        p.drawPath(bk)
    elif kind == "link":
        p.drawRoundedRect(QRectF(3.5, 9, 8.5, 6), 3, 3)
        p.drawRoundedRect(QRectF(12, 9, 8.5, 6), 3, 3)
        p.drawLine(QPointF(9.5, 12), QPointF(14.5, 12))
    else:  # "info"
        p.drawEllipse(QPointF(12, 12), 8.5, 8.5)
        p.drawLine(QPointF(12, 11), QPointF(12, 16))
        p.setBrush(col)
        p.setPen(Qt.NoPen)
        p.drawEllipse(QPointF(12, 8), 1.15, 1.15)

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
        self.setMinimumSize(720, 520)
        self.resize(780, 565)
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
        grid = QGridLayout(body)
        grid.setContentsMargins(0, 0, 4, 0)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(10)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)

        card_css = (
            f"QPushButton {{ background-color: {bg_card}; border: 1px solid {border_col}; "
            f"border-radius: 12px; text-align: left; padding: 0px; }} "
            f"QPushButton:hover {{ background-color: {bg_card_hov}; border: 1px solid {acc}; }}"
        )

        def add_card(row: int, col: int, icon_kind: str, title: str, subtitle: str, callback) -> QLabel:
            btn = QPushButton()
            btn.setCursor(Qt.PointingHandCursor)
            btn.setStyleSheet(card_css)
            btn.setMinimumHeight(62)
            blay = QHBoxLayout(btn)
            blay.setContentsMargins(10, 8, 10, 8)
            blay.setSpacing(12)

            ico = QLabel()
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
            grid.addWidget(btn, row, col)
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
                    f"QPushButton:hover {{ border-color: {acc}; background-color: {bg_card_hov}; }}"
                )
                b.clicked.connect(lambda _=False, c=code: (dlg.accept(), self.accept(), main_win._set_ui_language(c)))
                dl.addWidget(b)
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
            iclose.setStyleSheet(
                f"QPushButton {{ background-color: {acc}; color: #10131a; border: none; "
                f"border-radius: 8px; padding: 7px 18px; font-weight: bold; }} "
                f"QPushButton:hover {{ background-color: {QColor(acc).lighter(112).name()}; }}"
            )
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
                    ("info", t("act_version"), t("set_version_sub"), lambda: run_and_close(main_win._open_about_dialog)),
                    ("link", "GitHub", t("set_github_sub"), lambda: run_and_close(main_win._open_github)),
                ],
            )

        def open_interface_menu():
            open_sub_menu(
                "interface",
                t("menu_interface"),
                [
                    ("palette", t("act_appearance"), t("set_appearance_sub"), lambda: run_and_close(main_win._open_appearance)),
                    ("rounded_corner", t("act_corner_radius"), t("set_corner_sub"), lambda: run_and_close(main_win._open_corner_radius_dialog)),
                    ("lock", t("act_lock_layout"), t("set_lock_sub"), lambda: run_and_close(main_win._open_lock_layout)),
                ],
            )

        cur_lang_name = dict(self._LANGUAGES).get(self._get_lang(), self._get_lang().upper())
        is_fs = bool(main_win.config.get("start_fullscreen", False))

        add_card(0, 0, "new_platform", t("act_new_plat"), t("set_new_plat_sub"), lambda: run_and_close(main_win._quick_new_platform))
        add_card(0, 1, "refresh", t("act_scan_all"), t("set_scan_all_sub"), lambda: run_and_close(main_win._scan_all_platforms))
        add_card(1, 0, "gamepad", t("act_plats"), t("set_plats_sub"), lambda: run_and_close(main_win._open_platforms))
        add_card(1, 1, "photo_library", t("act_scrape"), t("set_scrape_sub"), lambda: run_and_close(main_win._open_batch_scrape))
        add_card(2, 0, "trophy", t("act_trophies"), t("set_trophies_sub"), lambda: run_and_close(main_win._open_retroachievements))
        add_card(2, 1, "visibility", t("act_hidden_games"), t("set_hidden_sub"), lambda: run_and_close(main_win._open_hidden_games))
        add_card(3, 0, "backup", t("act_backup"), t("set_backup_sub"), lambda: run_and_close(main_win._open_backup_restore))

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
        bs_ico.setPixmap(_make_settings_icon("tv_console", acc, 22))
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
        grid.addWidget(bs_card, 3, 1)

        add_card(4, 0, "interface", t("menu_interface"), t("set_interface_sub"), open_interface_menu)
        add_card(4, 1, "language", t("menu_select_language"), f"{cur_lang_name} — {t('set_lang_sub')}", pick_language)
        add_card(5, 0, "info", t("menu_info"), t("set_info_sub"), open_info_menu)
        grid.setRowStretch(6, 1)

        scroll.setWidget(body)
        root.addWidget(scroll, 1)

        footer = QHBoxLayout()
        quit_btn = QPushButton(t("act_quit").replace("&", ""))
        quit_btn.setCursor(Qt.PointingHandCursor)
        quit_btn.setStyleSheet(
            f"QPushButton {{ background: transparent; color: #ef5350; border: 1px solid rgba(239,83,80,0.45); "
            f"border-radius: 8px; padding: 6px 14px; font-weight: bold; }} "
            f"QPushButton:hover {{ background-color: rgba(239,83,80,0.15); }}"
        )
        quit_btn.clicked.connect(lambda: (self.accept(), main_win.close()))
        footer.addWidget(quit_btn)
        footer.addStretch(1)

        close_btn = QPushButton(t("btn_close"))
        close_btn.setCursor(Qt.PointingHandCursor)
        close_btn.setStyleSheet(
            f"QPushButton {{ background-color: {acc}; color: #10131a; border: none; "
            f"border-radius: 8px; padding: 7px 18px; font-weight: bold; }} "
            f"QPushButton:hover {{ background-color: {QColor(acc).lighter(112).name()}; }}"
        )
        close_btn.clicked.connect(self.accept)
        footer.addWidget(close_btn)
        root.addLayout(footer)
