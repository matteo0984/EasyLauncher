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
from scraper import ScraperManager

from .media_helpers import _browse_row


class EmulatorEditDialog(QDialog):
    def __init__(self, parent: QWidget, db: Database, emu: Optional[sqlite3.Row] = None):
        super().__init__(parent)
        self.db = db
        self.emu = emu
        self.saved_id: Optional[int] = None
        self.setWindowTitle("Modifica Emulatore" if emu else "Nuovo Emulatore")
        self.setMinimumWidth(520)

        lay = QVBoxLayout(self)
        form = QFormLayout()

        self.name_ed = QLineEdit(emu["name"] if emu else "")
        exe_init = db.resolve(emu["exe_path"]) if emu else ""
        exe_row, self.exe_ed = _browse_row(
            self, exe_init, file_filter="Eseguibili (*.exe *.bat *.cmd);;Tutti (*.*)"
        )
        self.args_ed = QLineEdit(emu["args"] if emu else '"{rom_path}"')
        wd_init = db.resolve(emu["work_dir"]) if (emu and emu["work_dir"]) else ""
        wd_row, self.wd_ed = _browse_row(self, wd_init, choose_dir=True)

        hint = QLabel(
            'Segnaposto supportati negli argomenti: {rom_path}, {rom_dir}, {rom_name}, {rom_stem}.\n'
            'Esempio RetroArch: -L cores/snes9x_libretro.dll "{rom_path}"'
        )
        hint.setObjectName("MutedHint")
        hint.setWordWrap(True)

        form.addRow("Nome Emulatore:", self.name_ed)
        form.addRow("Eseguibile (.exe):", exe_row)
        form.addRow("Parametri comando:", self.args_ed)
        form.addRow("Cartella lavoro (opz.):", wd_row)
        form.addRow("", hint)
        lay.addLayout(form)

        btns = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        btns.accepted.connect(self._save)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)
        self.name_ed.setFocus()

    def _save(self) -> None:
        name = self.name_ed.text().strip()
        exe = self.exe_ed.text().strip()
        if not name or not exe:
            QMessageBox.warning(self, "Dati mancanti", "Nome ed eseguibile sono obbligatori.")
            return
        args = self.args_ed.text().strip()
        wd = self.wd_ed.text().strip()
        if self.emu is None:
            self.saved_id = self.db.add_emulator(name, exe, args, wd)
        else:
            self.db.update_emulator(self.emu["id"], name, exe, args, wd)
            self.saved_id = self.emu["id"]
        self.accept()


class EmulatorManagerDialog(QDialog):
    def __init__(self, parent: QWidget, db: Database):
        super().__init__(parent)
        self.db = db
        self.setWindowTitle("Gestisci Emulatori")
        self.resize(620, 380)

        lay = QHBoxLayout(self)
        self.list_w = QListWidget()
        self.list_w.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list_w.customContextMenuRequested.connect(self._on_context_menu)
        self.list_w.itemDoubleClicked.connect(lambda _: self._edit())
        lay.addWidget(self.list_w, 1)

        col = QVBoxLayout()
        for label, slot in (("Nuovo…", self._new), ("Modifica…", self._edit), ("Elimina", self._delete)):
            b = QPushButton(label)
            b.clicked.connect(slot)
            col.addWidget(b)
        col.addStretch(1)
        close_b = QPushButton("Chiudi")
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
        if emu and QMessageBox.question(self, "Elimina emulatore", f"Eliminare '{emu['name']}'?") == QMessageBox.Yes:
            self.db.delete_emulator(eid)
            self._reload()

    def _on_context_menu(self, pos) -> None:
        item = self.list_w.itemAt(pos)
        if item is None:
            return
        self.list_w.setCurrentItem(item)
        menu = QMenu(self)
        menu.addAction("Modifica Emulatore…", self._edit)
        menu.addSeparator()
        menu.addAction("Elimina Emulatore", self._delete)
        menu.exec(self.list_w.viewport().mapToGlobal(pos))


