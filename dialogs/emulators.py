"""
dialogs/emulators.py - Finestre di gestione e modifica emulatori.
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
from launcher import detect_emulator_preset
from scraper import ScraperManager
from ui.widgets import InfoBanner

from .media_helpers import (
    _browse_row,
    all_retroarch_core_options,
    ask_yes_no,
    attach_unsaved_guard,
    extract_retroarch_core_from_args,
)


class EmulatorEditDialog(QDialog):
    def __init__(self, parent: QWidget, db: Database, emu: Optional[sqlite3.Row] = None):
        super().__init__(parent)
        self.db = db
        self.emu = emu
        self.saved_id: Optional[int] = None
        self.setWindowTitle(t("emu_edit_title") if emu else t("emu_new_title"))
        self.setMinimumWidth(520)

        lay = QVBoxLayout(self)
        form = QFormLayout()

        exe_init = db.resolve(emu["exe_path"]) if emu else ""
        exe_row, self.exe_ed = _browse_row(
            self, exe_init, file_filter=t("emu_exe_filter")
        )
        self.args_ed = QLineEdit(emu["args"] if emu else '"{rom_path}"')
        wd_init = db.resolve(emu["work_dir"]) if (emu and emu["work_dir"]) else ""
        wd_row, self.wd_ed = _browse_row(self, wd_init, choose_dir=True)

        self.use_ra_chk = QCheckBox(t("plat_use_retroarch_core"))
        self.ra_core_lbl = QLabel(t("emu_retroarch_core_lbl"))
        self.ra_core_cb = QComboBox()
        init_has_ra = (
            "retroarch" in exe_init.lower()
            or bool(extract_retroarch_core_from_args(self.args_ed.text()))
        )
        self.use_ra_chk.setChecked(init_has_ra)
        self.ra_core_cb.setEnabled(init_has_ra)
        self.ra_core_lbl.setVisible(init_has_ra)
        self.ra_core_cb.setVisible(init_has_ra)

        form.addRow(t("emu_exe_lbl"), exe_row)
        form.addRow("", self.use_ra_chk)
        form.addRow(self.ra_core_lbl, self.ra_core_cb)
        lay.addLayout(form)

        lay.addSpacing(6)
        sep = QFrame()
        sep.setFixedHeight(1)
        sep.setStyleSheet("background-color: #2b313e; border: none;")
        lay.addWidget(sep)

        self.adv_chk = QCheckBox(t("emu_advanced_section"))
        self.adv_chk.setStyleSheet("font-weight: 700; color: #f58a1f; margin-top: 2px;")
        self.adv_chk.setChecked(False)
        lay.addWidget(self.adv_chk)

        self.adv_box = QWidget()
        adv_box_lay = QVBoxLayout(self.adv_box)
        adv_box_lay.setContentsMargins(0, 4, 0, 0)
        adv_box_lay.setSpacing(8)
        self._last_auto_args = '"{rom_path}"'
        self._detected_preset_args = ""
        self.apply_preset_btn = QPushButton(t("emu_apply_preset_btn"))
        self.apply_preset_btn.clicked.connect(lambda: self.args_ed.setText(self._detected_preset_args) if self._detected_preset_args else None)
        self.preset_banner = InfoBanner("", action_btn=self.apply_preset_btn)
        self.preset_banner.setVisible(False)
        adv_box_lay.addWidget(self.preset_banner)

        adv_form = QFormLayout()
        adv_form.setContentsMargins(0, 0, 0, 0)
        self.hide_console_chk = QCheckBox(t("emu_hide_console"))
        self.hide_console_chk.setChecked(bool(emu["hide_console"]) if (emu and "hide_console" in emu.keys()) else False)
        adv_form.addRow("", self.hide_console_chk)
        adv_form.addRow("", InfoBanner(t("emu_hide_console_hint")))

        pre_init = (emu["pre_launch_cmd"] if (emu and "pre_launch_cmd" in emu.keys()) else "") or ""
        post_init = (emu["post_launch_cmd"] if (emu and "post_launch_cmd" in emu.keys()) else "") or ""
        pre_row, self.pre_cmd_ed = _browse_row(self, pre_init)
        post_row, self.post_cmd_ed = _browse_row(self, post_init)
        self.pre_cmd_ed.setPlaceholderText(t("emu_cmd_placeholder"))
        self.post_cmd_ed.setPlaceholderText(t("emu_cmd_placeholder"))
        adv_form.addRow(t("emu_pre_cmd_lbl"), pre_row)
        adv_form.addRow(t("emu_post_cmd_lbl"), post_row)

        self.wd_lbl = QLabel(t("emu_workdir_lbl"))
        adv_form.addRow(self.wd_lbl, wd_row)
        self.wd_lbl.setVisible(not init_has_ra)
        wd_row.setVisible(not init_has_ra)
        adv_form.addRow(t("emu_args_lbl"), self.args_ed)

        adv_box_lay.addLayout(adv_form)
        adv_box_lay.addWidget(InfoBanner(t("emu_placeholders_help")))
        self.adv_box.setVisible(False)
        lay.addWidget(self.adv_box)

        def _on_adv_toggled(checked: bool) -> None:
            self.adv_box.setVisible(checked)
            self.adjustSize()

        self.adv_chk.toggled.connect(_on_adv_toggled)

        def _populate_emu_ra_cores() -> None:
            cur_dll = self.ra_core_cb.currentData() or extract_retroarch_core_from_args(self.args_ed.text())
            self.ra_core_cb.blockSignals(True)
            self.ra_core_cb.clear()
            self.ra_core_cb.addItem(t("plat_retroarch_core_none"), "")
            for label, dll in all_retroarch_core_options(self.exe_ed.text()):
                self.ra_core_cb.addItem(label, dll)
            if cur_dll:
                idx = self.ra_core_cb.findData(cur_dll)
                if idx >= 0:
                    self.ra_core_cb.setCurrentIndex(idx)
            self.ra_core_cb.blockSignals(False)

        def _on_use_ra_toggled(checked: bool) -> None:
            self.ra_core_cb.setEnabled(checked)
            self.ra_core_lbl.setVisible(checked)
            self.ra_core_cb.setVisible(checked)
            self.wd_lbl.setVisible(not checked)
            wd_row.setVisible(not checked)
            if not checked and extract_retroarch_core_from_args(self.args_ed.text()):
                self.args_ed.setText('"{rom_path}"')
            self.adjustSize()

        def _on_emu_ra_core_picked() -> None:
            dll = self.ra_core_cb.currentData() or ""
            if dll and self.use_ra_chk.isChecked():
                self.args_ed.setText(f'-L "cores\\{dll}" "{{rom_path}}"')

        def _sync_detected_preset(auto_apply: bool = False) -> None:
            preset = detect_emulator_preset(self.exe_ed.text())
            if preset is None:
                self._detected_preset_args = ""
                self.preset_banner.setVisible(False)
                return
            self._detected_preset_args = preset["args"]
            self.preset_banner.setText(
                t("emu_preset_detected", name=preset["label"], args=preset["args"])
            )
            self.preset_banner.setVisible(True)
            if auto_apply and not self.use_ra_chk.isChecked():
                cur_args = self.args_ed.text().strip()
                if not cur_args or cur_args in ('"{rom_path}"', self._last_auto_args):
                    self.args_ed.setText(preset["args"])
                    self._last_auto_args = preset["args"]

        self.use_ra_chk.toggled.connect(_on_use_ra_toggled)
        self.exe_ed.textChanged.connect(lambda _t: (_populate_emu_ra_cores(), _sync_detected_preset(auto_apply=True)))
        self.ra_core_cb.currentIndexChanged.connect(lambda _i: _on_emu_ra_core_picked())
        _populate_emu_ra_cores()
        _sync_detected_preset(auto_apply=(self.emu is None))

        btns = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        emu_save_btn = btns.button(QDialogButtonBox.Save)
        if emu_save_btn is not None:
            emu_save_btn.setText(t("dlg_btn_save"))
            emu_save_btn.setObjectName("AccentButton")
        if btns.button(QDialogButtonBox.Cancel):
            btns.button(QDialogButtonBox.Cancel).setText(t("dlg_btn_close"))
        btns.accepted.connect(self._save)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

        init_emu = (
            self.exe_ed.text(),
            self.args_ed.text(),
            self.wd_ed.text(),
            self.use_ra_chk.isChecked(),
            self.ra_core_cb.currentData() or "",
            self.hide_console_chk.isChecked(),
            self.pre_cmd_ed.text(),
            self.post_cmd_ed.text(),
        )

        def _upd_emu_save() -> None:
            if emu_save_btn is None:
                return
            cur = (
                self.exe_ed.text(),
                self.args_ed.text(),
                self.wd_ed.text(),
                self.use_ra_chk.isChecked(),
                self.ra_core_cb.currentData() or "",
                self.hide_console_chk.isChecked(),
                self.pre_cmd_ed.text(),
                self.post_cmd_ed.text(),
            )
            valid = bool(self.exe_ed.text().strip())
            changed = (cur != init_emu) if self.emu is not None else True
            emu_save_btn.setEnabled(valid and changed)

        for ed in (self.exe_ed, self.args_ed, self.wd_ed, self.pre_cmd_ed, self.post_cmd_ed):
            ed.textChanged.connect(lambda _t: _upd_emu_save())
        self.use_ra_chk.toggled.connect(lambda _c: _upd_emu_save())
        self.hide_console_chk.toggled.connect(lambda _c: _upd_emu_save())
        self.ra_core_cb.currentIndexChanged.connect(lambda _i: _upd_emu_save())
        _upd_emu_save()
        attach_unsaved_guard(
            self,
            lambda: emu_save_btn is not None and emu_save_btn.isEnabled(),
            self._save,
        )
        if self.emu is None:
            self.exe_ed.setFocus()
        else:
            self.exe_ed.deselect()
            close_btn = btns.button(QDialogButtonBox.Cancel)
            if close_btn is not None:
                close_btn.setFocus()

    def _derived_name(self) -> str:
        exe = self.exe_ed.text().strip()
        stem = os.path.splitext(os.path.basename(exe))[0].strip()
        if not stem:
            return ""
        dll = (self.ra_core_cb.currentData() or "") if self.use_ra_chk.isChecked() else ""
        if dll:
            return f"{stem} ({self.ra_core_cb.currentText()})"
        return stem

    def _save(self) -> None:
        exe = self.exe_ed.text().strip()
        name = self._derived_name()
        if not name or not exe:
            QMessageBox.warning(self, t("emu_missing_data_title"), t("emu_missing_data_msg"))
            return
        args = self.args_ed.text().strip()
        wd = self.wd_ed.text().strip()
        hide_con = 1 if self.hide_console_chk.isChecked() else 0
        pre_cmd = self.pre_cmd_ed.text().strip()
        post_cmd = self.post_cmd_ed.text().strip()
        if self.emu is None:
            self.saved_id = self.db.add_emulator(
                name, exe, args, wd,
                hide_console=hide_con,
                pre_launch_cmd=pre_cmd,
                post_launch_cmd=post_cmd,
            )
        else:
            self.db.update_emulator(
                self.emu["id"], name, exe, args, wd,
                hide_console=hide_con,
                pre_launch_cmd=pre_cmd,
                post_launch_cmd=post_cmd,
            )
            self.saved_id = self.emu["id"]
        self.accept()


class EmulatorManagerDialog(QDialog):
    def __init__(self, parent: QWidget, db: Database):
        super().__init__(parent)
        self.db = db
        self.setWindowTitle(t("emu_mgr_title"))
        self.resize(620, 380)

        lay = QHBoxLayout(self)
        self.list_w = QListWidget()
        self.list_w.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list_w.customContextMenuRequested.connect(self._on_context_menu)
        self.list_w.itemDoubleClicked.connect(lambda _: self._edit())
        lay.addWidget(self.list_w, 1)

        col = QVBoxLayout()
        for label, slot in ((t("emu_new_btn"), self._new), (t("plat_ctx_edit"), self._edit), (t("plat_ctx_del"), self._delete)):
            b = QPushButton(label)
            b.clicked.connect(slot)
            col.addWidget(b)
        col.addStretch(1)
        close_b = QPushButton(t("dlg_btn_close"))
        close_b.clicked.connect(self.accept)
        col.addWidget(close_b)
        lay.addLayout(col)

        self._reload()

    def _reload(self) -> None:
        self.list_w.clear()
        for e in self.db.list_emulators():
            it = QListWidgetItem(f"{e['name']}   —   {e['exe_path']}")
            it.setData(Qt.UserRole, e["id"])
            self.list_w.addItem(it)

    def _selected_id(self) -> Optional[int]:
        it = self.list_w.currentItem()
        return it.data(Qt.UserRole) if it else None

    def _new(self) -> None:
        dlg = EmulatorEditDialog(self, self.db)
        if dlg.exec() == QDialog.Accepted:
            self._reload()

    def _edit(self) -> None:
        eid = self._selected_id()
        if eid is None:
            return
        emu = self.db.get_emulator(eid)
        if emu and EmulatorEditDialog(self, self.db, emu).exec() == QDialog.Accepted:
            self._reload()

    def _delete(self) -> None:
        eid = self._selected_id()
        if eid is None:
            return
        emu = self.db.get_emulator(eid)
        if emu and ask_yes_no(self, t("emu_del_title"), t("emu_del_confirm", name=emu["name"]), default=QMessageBox.No):
            self.db.delete_emulator(eid)
            self._reload()

    def _on_context_menu(self, pos) -> None:
        item = self.list_w.itemAt(pos)
        if item is None:
            return
        self.list_w.setCurrentItem(item)
        menu = QMenu(self)
        menu.addAction(t("emu_edit_action"), self._edit)
        menu.addSeparator()
        menu.addAction(t("emu_del_action"), self._delete)
        menu.exec(self.list_w.viewport().mapToGlobal(pos))


