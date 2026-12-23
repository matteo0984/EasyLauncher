"""
dialogs/platforms.py - Configurazione e gestione piattaforme e sotto-sezioni.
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
from PySide6.QtGui import QColor, QDesktopServices, QFont, QIcon, QImage, QPainter, QPainterPath, QPalette, QPixmap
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
    QStyledItemDelegate,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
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

from .emulators import EmulatorEditDialog
from .image_picker import WebImagePickerDialog
from .media_helpers import (
    _DropImageCard,
    ask_yes_no,
    attach_unsaved_guard,
    make_edit_icon,
    make_trash_icon,
    _ScaledPreviewLabel,
    _browse_row,
    _close_side_by_side_browser,
    _find_orig_logo,
    _looks_like_white_bg_logo,
    _open_browser_side_by_side,
    _strip_white_bg_logo,
    _trim_transparent_margins,
    all_retroarch_core_options,
    extract_retroarch_core_from_args,
)


def _build_profile(text_srcs: list[str], media_srcs: list[str], rating_srcs: list[str]) -> dict[str, dict]:
    return {
        "title": {"enabled": True, "sources": list(text_srcs)},
        "genre": {"enabled": True, "sources": list(text_srcs)},
        "release_year": {"enabled": True, "sources": list(text_srcs)},
        "developer": {"enabled": True, "sources": list(text_srcs)},
        "publisher": {"enabled": True, "sources": list(text_srcs)},
        "players": {"enabled": True, "sources": [s for s in text_srcs if s in ("screenscraper", "thegamesdb")] or list(text_srcs)},
        "description": {"enabled": True, "sources": list(text_srcs)},
        "rating": {"enabled": True, "sources": list(rating_srcs)},
        "boxart": {"enabled": True, "sources": list(media_srcs)},
        "logo": {"enabled": True, "sources": list(media_srcs)},
        "screenshot": {"enabled": True, "sources": list(media_srcs)},
    }


_PROFILE_TEMPLATES: dict[str, dict[str, dict]] = {
    "retro_console": _build_profile(
        ["screenscraper", "igdb", "thegamesdb", "wikipedia"],
        ["libretro", "screenscraper", "igdb", "thegamesdb", "wikipedia"],
        ["igdb", "screenscraper"],
    ),
    "modern_console": _build_profile(
        ["igdb", "thegamesdb", "screenscraper", "steam", "wikipedia"],
        ["igdb", "thegamesdb", "screenscraper", "steam", "wikipedia"],
        ["igdb", "screenscraper"],
    ),
    "arcade": _build_profile(
        ["screenscraper", "igdb", "thegamesdb", "wikipedia"],
        ["screenscraper", "libretro", "igdb", "thegamesdb", "wikipedia"],
        ["igdb", "screenscraper"],
    ),
    "pc_dos": _build_profile(
        ["gog", "steam", "igdb", "screenscraper", "wikipedia"],
        ["gog", "steam", "igdb", "screenscraper", "wikipedia"],
        ["igdb", "steam", "gog"],
    ),
    "retro_computer": _build_profile(
        ["screenscraper", "thegamesdb", "igdb", "wikipedia"],
        ["screenscraper", "libretro", "thegamesdb", "igdb", "wikipedia"],
        ["igdb", "screenscraper"],
    ),
}

# (Nome piattaforma, file in icons/, estensioni tipiche, profilo metadati)
_PLATFORM_PRESETS: list[tuple[str, str, str, str]] = [
    ("Nintendo Entertainment System (NES)", "Nintendo Entertainment System.png", ".nes, .fds, .zip, .7z", "retro_console"),
    ("Super Nintendo (SNES)", "Super Nintendo Entertainment System.png", ".sfc, .smc, .zip, .7z", "retro_console"),
    ("Nintendo 64", "Nintendo 64.png", ".z64, .n64, .v64, .zip, .7z", "retro_console"),
    ("Nintendo GameCube", "Nintendo GameCube.png", ".iso, .gcm, .rvz, .gcz, .ciso", "retro_console"),
    ("Nintendo Wii", "Nintendo Wii.png", ".wbfs, .iso, .rvz, .wad", "retro_console"),
    ("Nintendo Wii U", "Nintendo Wii U.png", ".wud, .wux, .rpx, .wua", "modern_console"),
    ("Nintendo Switch", "Nintendo Switch.png", ".nsp, .xci, .nsz", "modern_console"),
    ("Game Boy", "Nintendo Game Boy.png", ".gb, .zip, .7z", "retro_console"),
    ("Game Boy Color", "Nintendo Game Boy Color.png", ".gbc, .zip, .7z", "retro_console"),
    ("Game Boy Advance", "Nintendo Game Boy Advance.png", ".gba, .zip, .7z", "retro_console"),
    ("Nintendo DS", "Nintendo DS.png", ".nds, .dsi, .zip, .7z", "retro_console"),
    ("Nintendo 3DS", "Nintendo 3DS.png", ".3ds, .cia, .cxi", "retro_console"),
    ("Sony PlayStation", "Sony Playstation.png", ".chd, .cue, .bin, .pbp, .iso", "retro_console"),
    ("Sony PlayStation 2", "Sony Playstation 2.png", ".iso, .chd, .cso, .gz", "retro_console"),
    ("Sony PlayStation 3", "Sony Playstation 3.png", ".iso, .pkg, .bin", "modern_console"),
    ("Sony PSP", "Sony PSP.png", ".iso, .cso, .pbp, .chd", "retro_console"),
    ("Sony PS Vita", "Sony PS Vita.png", ".vpk, .zip", "modern_console"),
    ("Sega Master System", "Sega Master System.png", ".sms, .zip, .7z", "retro_console"),
    ("Sega Mega Drive", "Sega Mega Drive.png", ".md, .gen, .bin, .zip, .7z", "retro_console"),
    ("Sega CD", "Sega CD.png", ".chd, .cue, .iso", "retro_console"),
    ("Sega 32X", "Sega 32X.png", ".32x, .bin, .zip", "retro_console"),
    ("Sega Saturn", "Sega Saturn.png", ".chd, .cue, .iso", "retro_console"),
    ("Sega Dreamcast", "Sega Dreamcast.png", ".chd, .cdi, .gdi", "retro_console"),
    ("Sega Game Gear", "Sega Game Gear.png", ".gg, .zip, .7z", "retro_console"),
    ("Microsoft Xbox", "Microsoft Xbox.png", ".iso, .xiso", "modern_console"),
    ("Microsoft Xbox 360", "Microsoft Xbox 360.png", ".iso, .xex, .god", "modern_console"),
    ("DOS", "DOS.png", ".exe, .bat, .com, .conf, .zip", "pc_dos"),
    ("ScummVM", "ScummVM.png", ".scummvm, .zip", "pc_dos"),
    ("Arcade (MAME)", "Arcade - MAME.png", ".zip, .7z, .chd", "arcade"),
    ("SNK Neo Geo", "SNK Neo Geo.png", ".zip, .7z", "arcade"),
    ("NEC PC Engine", "NEC PC Engine.png", ".pce, .chd, .cue, .zip", "arcade"),
    ("Atari 2600", "Atari 2600.png", ".a26, .bin, .zip", "retro_computer"),
    ("Atari Lynx", "Atari Lynx.png", ".lnx, .zip", "retro_computer"),
    ("Commodore Amiga", "Commodore Amiga.png", ".adf, .lha, .hdf, .ipf, .zip", "retro_computer"),
    ("Commodore 64", "Commodore 64.png", ".d64, .t64, .prg, .crt, .zip", "retro_computer"),
]




class PlatformDialog(QDialog):
    def __init__(self, parent: QWidget, db: Database, plat: Optional[sqlite3.Row] = None, parent_id: Optional[int] = None):
        super().__init__(parent)
        self.db = db
        self.plat = plat
        self.parent_id = parent_id if plat is None else (plat["parent_id"] if "parent_id" in plat.keys() else None)
        self.saved_id: Optional[int] = None
        
        parent_plat = self.db.get_platform(self.parent_id) if self.parent_id else None
        if plat:
            title = t("plat_edit_sub_title", name=parent_plat["name"]) if parent_plat else t("plat_edit_title")
        else:
            title = t("plat_new_sub_title", name=parent_plat["name"]) if parent_plat else t("plat_new_title")
        self.setWindowTitle(title)
        self.resize(1060, 690)
        self.setMinimumSize(940, 620)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(10)

        # Toggle in alto: Preconfigurata / Personalizzata (Custom) solo per Nuova Piattaforma
        self._mode_preset_btn: Optional[QPushButton] = None
        self._mode_custom_btn: Optional[QPushButton] = None
        if plat is None and parent_plat is None:
            mode_row = QHBoxLayout()
            mode_row.setContentsMargins(0, 0, 0, 2)
            mode_row.setSpacing(8)
            _mode_css = (
                "QPushButton { background-color: #191d26; color: #9ba2b2; border: 1px solid #2b313e; "
                "border-radius: 16px; padding: 6px 16px; font-size: 12.5px; font-weight: 600; }"
                "QPushButton:hover { border-color: #4a5368; color: #e2e8f0; }"
                "QPushButton:checked { background-color: #29221a; color: #f58a1f; border: 1px solid #f58a1f; }"
            )
            self._mode_preset_btn = QPushButton(t("plat_mode_preset"))
            self._mode_preset_btn.setCheckable(True)
            self._mode_preset_btn.setChecked(True)
            self._mode_preset_btn.setCursor(Qt.PointingHandCursor)
            self._mode_preset_btn.setStyleSheet(_mode_css)

            self._mode_custom_btn = QPushButton(t("plat_mode_custom"))
            self._mode_custom_btn.setCheckable(True)
            self._mode_custom_btn.setChecked(False)
            self._mode_custom_btn.setCursor(Qt.PointingHandCursor)
            self._mode_custom_btn.setStyleSheet(_mode_css)

            self._mode_preset_btn.clicked.connect(lambda: self._set_creation_mode(True))
            self._mode_custom_btn.clicked.connect(lambda: self._set_creation_mode(False))
            mode_row.addWidget(self._mode_preset_btn)
            mode_row.addWidget(self._mode_custom_btn)
            mode_row.addStretch(1)
            lay.addLayout(mode_row)

        cols_lay = QHBoxLayout()
        cols_lay.setContentsMargins(0, 0, 0, 0)
        cols_lay.setSpacing(12)
        left_col = QVBoxLayout()
        left_col.setContentsMargins(0, 0, 0, 0)
        left_col.setSpacing(10)
        right_col = QVBoxLayout()
        right_col.setContentsMargins(0, 0, 0, 0)
        right_col.setSpacing(10)
        cols_lay.addLayout(left_col, 1)
        cols_lay.addLayout(right_col, 1)
        lay.addLayout(cols_lay, 1)

        _sec_css = (
            "QFrame#PlatSectionCard { background-color: #191d26; border: 1px solid #2b313e; border-radius: 10px; }"
        )

        def _make_section(sec_title: str, target_col: QVBoxLayout, stretch: int = 0) -> tuple[QFrame, QVBoxLayout, QLabel]:
            card = QFrame()
            card.setObjectName("PlatSectionCard")
            card.setStyleSheet(_sec_css)
            c_lay = QVBoxLayout(card)
            c_lay.setContentsMargins(12, 8, 12, 10)
            c_lay.setSpacing(6)
            ttl = QLabel(sec_title)
            ttl.setStyleSheet("font-size: 13px; font-weight: 700; color: #f58a1f; background: transparent;")
            c_lay.addWidget(ttl)
            target_col.addWidget(card, stretch)
            return card, c_lay, ttl

        name_label = t("plat_sub_name_lbl") if parent_plat else t("plat_name_lbl")
        self.name_ed = QLineEdit(plat["name"] if plat else "")

        img_filter = t("img_files_filter")
        logo_init = db.resolve(plat["logo_path"]) if (plat and "logo_path" in plat.keys() and plat["logo_path"]) else ""
        logo_row, self.logo_ed = _browse_row(self, logo_init, file_filter=img_filter)
        _btn_dis_css = "QPushButton:disabled { background-color: #1a1d24; color: #5c6375; border: 1px solid #2b303c; }"
        self.logo_web_btn = QPushButton(t("btn_google"))
        self.logo_web_btn.setStyleSheet(_btn_dis_css)
        self.logo_web_btn.setToolTip(t("plat_logo_google_tip"))
        self.logo_web_btn.clicked.connect(self._pick_logo_web)
        self.logo_close_browser_btn = QPushButton(t("btn_close_browser"))
        self.logo_close_browser_btn.setObjectName("AccentButton")
        self.logo_close_browser_btn.setEnabled(False)
        self.logo_close_browser_btn.setVisible(False)
        self.logo_close_browser_btn.setToolTip(t("plat_logo_close_browser_tip"))
        self.logo_close_browser_btn.clicked.connect(lambda: _close_side_by_side_browser(self))

        self._logo_browser_open: bool = False

        def _on_logo_browser_state(is_open: bool) -> None:
            self._logo_browser_open = bool(is_open)
            self.logo_web_btn.setEnabled(not is_open)
            self.logo_close_browser_btn.setEnabled(is_open)
            self.logo_close_browser_btn.setVisible(is_open)
            if hasattr(self, "logo_preview"):
                if is_open:
                    self.logo_preview.setStyleSheet(
                        "background: rgba(245, 138, 31, 0.10); border: 2px dashed #f58a1f; "
                        "border-radius: 6px; color: #f58a1f; font-weight: bold;"
                    )
                    self.logo_preview.setPlaceholder(t("plat_logo_drop_here"))
                else:
                    self.logo_preview.setStyleSheet(
                        "background: #12151c; border: 1px dashed #2b313e; border-radius: 6px; color: #6c7486;"
                    )
                    self.logo_preview.setPlaceholder(t("plat_no_logo_preview"))

        orig_init = _find_orig_logo(logo_init)
        if orig_init:
            self._logo_raw_path: str = orig_init
            self._logo_has_white_bg: bool = True
        elif logo_init and _looks_like_white_bg_logo(logo_init):
            self._logo_raw_path = ""
            self._logo_has_white_bg = True
        else:
            self._logo_raw_path = logo_init
            self._logo_has_white_bg = False
        self._applying_white_bg: bool = False
        self._browser_state_cb = _on_logo_browser_state
        self.logo_del_btn = QPushButton("")
        self.logo_del_btn.setIcon(make_trash_icon(16))
        self.logo_del_btn.setIconSize(QSize(16, 16))
        self.logo_del_btn.setFixedWidth(34)
        self.logo_del_btn.setStyleSheet("padding: 5px; QPushButton:disabled { background-color: #13161c; color: #475569; border: 1px solid #202530; }")
        self.logo_del_btn.setToolTip(t("plat_logo_remove_tip"))
        self.logo_del_btn.setEnabled(bool(logo_init))
        self.logo_del_btn.clicked.connect(self._clear_logo)
        logo_btns_w = QWidget()
        logo_btns_lay = QHBoxLayout(logo_btns_w)
        logo_btns_lay.setContentsMargins(0, 0, 0, 0)
        logo_btns_lay.setSpacing(6)
        logo_btns_lay.addWidget(self.logo_web_btn)
        logo_btns_lay.addWidget(self.logo_close_browser_btn)
        logo_btns_lay.addWidget(self.logo_del_btn)
        logo_btns_lay.addStretch(1)

        icon_init = db.resolve(plat["icon_path"]) if (plat and plat["icon_path"]) else ""
        icons_dir = os.path.join(db.root, "icons")
        icon_row, self.icon_ed = _browse_row(
            self, icon_init, file_filter=t("img_files_filter"),
            default_dir=icons_dir, prefer_default=True,
        )
        rom_init = db.resolve(plat["rom_dir"]) if (plat and plat["rom_dir"]) else ""
        rom_row, self.rom_ed = _browse_row(self, rom_init, choose_dir=True)

        pkeys = plat.keys() if plat else ()
        scan_sub_init = bool(plat["scan_subdirs"]) if (plat and "scan_subdirs" in pkeys) else True
        keep_str_init = bool(plat["keep_structure"]) if (plat and "keep_structure" in pkeys) else False

        scan_opts_w = QWidget()
        scan_opts_lay = QHBoxLayout(scan_opts_w)
        scan_opts_lay.setContentsMargins(0, 0, 0, 0)
        scan_opts_lay.setSpacing(14)
        self.scan_subdirs_chk = QCheckBox(t("plat_scan_subfolders"))
        self.scan_subdirs_chk.setChecked(scan_sub_init)
        self.keep_structure_chk = QCheckBox(t("plat_keep_structure"))
        self.keep_structure_chk.setChecked(scan_sub_init and keep_str_init)
        self.keep_structure_chk.setEnabled(scan_sub_init)

        def _on_scan_subdirs_toggled(checked: bool) -> None:
            self.keep_structure_chk.setEnabled(checked)
            if not checked:
                self.keep_structure_chk.setChecked(False)

        self.scan_subdirs_chk.toggled.connect(_on_scan_subdirs_toggled)
        scan_opts_lay.addWidget(self.scan_subdirs_chk)
        scan_opts_lay.addWidget(self.keep_structure_chk)
        scan_opts_lay.addStretch(1)

        self.ext_ed = QLineEdit(plat["extensions"] if plat else ".zip, .7z")

        self._preset_lbl: Optional[QLabel] = None
        self.preset_cb: Optional[QComboBox] = None
        if plat is None and parent_plat is None:
            self._preset_lbl = QLabel(t("plat_device_lbl"))
            self.preset_cb = QComboBox()
            self.preset_cb.addItem(t("plat_choose_preset"), None)
            icons_root = os.path.join(db.root, "icons")
            for p_name, p_icon, p_exts, p_prof in sorted(_PLATFORM_PRESETS, key=lambda x: x[0].lower()):
                icon_file = os.path.join(icons_root, p_icon)
                ic = QIcon(icon_file) if os.path.isfile(icon_file) else QIcon()
                self.preset_cb.addItem(ic, p_name, (p_name, p_icon, p_exts, p_prof))
            self.preset_cb.currentIndexChanged.connect(self._on_preset_selected)

        # --- Colonna Sinistra 1: Piattaforma ---
        _, sec_plat_lay, _ = _make_section(t("plat_sec_platform"), left_col)
        plat_form = QFormLayout()
        plat_form.setContentsMargins(0, 0, 0, 0)
        plat_form.setSpacing(6)
        if self.preset_cb is not None and self._preset_lbl is not None:
            plat_form.addRow(self._preset_lbl, self.preset_cb)

        plat_form.addRow(name_label, self.name_ed)
        plat_form.addRow(t("plat_icon_lbl"), icon_row)
        icon_credit = QLabel(t("plat_icon_credit"))
        icon_credit.setObjectName("MutedHint")
        icon_credit.setStyleSheet("font-size: 10.5px; color: #7e8699;")
        icon_credit.setOpenExternalLinks(True)
        plat_form.addRow("", icon_credit)
        plat_form.addRow(t("plat_exts_lbl"), self.ext_ed)
        sec_plat_lay.addLayout(plat_form)

        # --- Colonna Sinistra 2: Cartella ROM ---
        _, sec_rom_lay, _ = _make_section(t("plat_sec_rom_dir"), left_col)
        rom_form = QFormLayout()
        rom_form.setContentsMargins(0, 0, 0, 0)
        rom_form.setSpacing(6)
        rom_form.addRow(t("plat_rom_dir_lbl"), rom_row)
        rom_form.addRow("", scan_opts_w)
        sec_rom_lay.addLayout(rom_form)
        sec_rom_lay.addWidget(InfoBanner(t("plat_rom_portable_hint"), font_size="11px"))

        # --- Colonna Sinistra 3: Logo (opzionale) ---
        _, sec_logo_lay, _ = _make_section(t("plat_sec_logo"), left_col)
        logo_form = QFormLayout()
        logo_form.setContentsMargins(0, 0, 0, 0)
        logo_form.setSpacing(6)
        logo_form.addRow(t("plat_logo_lbl"), logo_row)
        logo_form.addRow("", logo_btns_w)

        _logo_norm_css = (
            "QFrame#LogoDropCard { background: transparent; border: 1px solid transparent; border-radius: 8px; }"
        )
        _logo_hover_css = (
            "QFrame#LogoDropCard { background: #212632; border: 2px dashed #f58a1f; border-radius: 8px; }"
        )
        logo_prev_wrap = _DropImageCard(normal_style=_logo_norm_css, hover_style=_logo_hover_css)
        logo_prev_wrap.setObjectName("LogoDropCard")
        logo_prev_wrap.setToolTip(t("plat_logo_drop_tip"))
        logo_prev_wrap.image_dropped.connect(self.logo_ed.setText)
        logo_prev_wrap.setFixedHeight(96)
        lp_lay = QVBoxLayout(logo_prev_wrap)
        lp_lay.setContentsMargins(6, 4, 6, 4)
        lp_lay.setSpacing(2)
        self.logo_dim_lbl = QLabel(t("plat_no_logo"))
        self.logo_dim_lbl.setObjectName("MutedHint")
        self.logo_dim_lbl.setStyleSheet("font-size: 11px;")
        self.logo_preview = _ScaledPreviewLabel(t("plat_no_logo_preview"))
        self.logo_preview.setMinimumWidth(180)
        self.logo_preview.setFixedHeight(68)
        self.logo_preview.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.logo_preview.setStyleSheet(
            "background: #12151c; border: 1px dashed #2b313e; border-radius: 6px; color: #6c7486;"
        )
        lp_lay.addWidget(self.logo_dim_lbl)
        preview_row = QHBoxLayout()
        preview_row.setContentsMargins(0, 0, 0, 0)
        preview_row.setSpacing(8)
        preview_row.addWidget(self.logo_preview, 1)
        self.white_bg_btn = QPushButton(t("plat_white_bg"))
        self.white_bg_btn.setToolTip(t("plat_white_bg_tip"))
        self.white_bg_btn.setEnabled(False)
        self.white_bg_btn.clicked.connect(self._apply_white_logo_bg)
        preview_row.addWidget(self.white_bg_btn, 0, Qt.AlignVCenter)
        lp_lay.addLayout(preview_row)
        self.logo_ed.textChanged.connect(self._on_logo_text_changed)
        self._refresh_logo_preview()
        logo_form.addRow(t("plat_logo_preview_lbl"), logo_prev_wrap)
        sec_logo_lay.addLayout(logo_form)

        # --- Colonna Sinistra 4: Preferenza Metadati Video ---
        _, sec_vid_lay, _ = _make_section(t("plat_sec_video"), left_col)
        vid_form = QFormLayout()
        vid_form.setContentsMargins(0, 0, 0, 0)
        vid_form.setSpacing(6)

        self.video_mode_cb = QComboBox()
        for lbl, code in (
            (t("plat_video_stream"), "stream"),
            (t("plat_video_local"), "local"),
            (t("plat_video_off"), "off"),
        ):
            self.video_mode_cb.addItem(lbl, code)
        if self.plat is not None and "video_mode" in self.plat.keys():
            cur_vm = (self.plat["video_mode"] or "stream").lower()
        elif self.parent_id is not None:
            cur_vm = self.db.get_platform_video_mode(self.parent_id)
        else:
            cur_vm = "stream"
        vm_idx = self.video_mode_cb.findData(cur_vm)
        self.video_mode_cb.setCurrentIndex(vm_idx if vm_idx >= 0 else 0)
        if self.parent_id is not None:
            self.video_mode_cb.setEnabled(False)
            self.video_mode_cb.setToolTip(t("plat_video_inherited"))
        vid_form.addRow(t("plat_video_lbl"), self.video_mode_cb)
        sec_vid_lay.addLayout(vid_form)
        left_col.addStretch(1)

        # --- Colonna Destra: Emulatore ---
        _, sec_emu_lay, sec_emu_ttl = _make_section(t("plat_sec_emulator"), right_col, stretch=1)
        sec_emu_ttl.setVisible(False)
        hdr = QHBoxLayout()
        emu_hdr_lbl = QLabel(t("plat_sec_emulator"))
        emu_hdr_lbl.setStyleSheet("font-size: 13px; font-weight: 700; color: #f58a1f; background: transparent;")
        hdr.addWidget(emu_hdr_lbl)
        add_emu_btn = QPushButton(t("plat_new_emu_btn"))
        add_emu_btn.clicked.connect(self._quick_new_emulator)
        hdr.addStretch(1)
        hdr.addWidget(add_emu_btn)
        sec_emu_lay.addLayout(hdr)

        emu_sub_lbl = QLabel(t("plat_emus_lbl"))
        emu_sub_lbl.setStyleSheet("font-size: 11.5px; color: #c7cdd9; background: transparent;")
        sec_emu_lay.addWidget(emu_sub_lbl)

        sec_emu_lay.addWidget(InfoBanner(t("plat_emu_priority_hint"), font_size="11px"))

        self.emu_table = QTableWidget(0, 4)
        self.emu_table.setHorizontalHeaderLabels([t("plat_tbl_default"), t("plat_tbl_emu"), "", ""])
        self.emu_table.setSelectionMode(QTableWidget.NoSelection)
        self.emu_table.setFocusPolicy(Qt.NoFocus)
        tbl_hdr = self.emu_table.horizontalHeader()
        tbl_hdr.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        tbl_hdr.setSectionResizeMode(1, QHeaderView.Stretch)
        tbl_hdr.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        tbl_hdr.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.emu_table.verticalHeader().setVisible(False)
        self.emu_table.setMinimumHeight(140)
        self.emu_table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.emu_table.customContextMenuRequested.connect(self._on_emu_table_context)
        sec_emu_lay.addWidget(self.emu_table, 1)

        self._emu_overrides: dict[int, str] = {}
        self._emu_exe_paths: dict[int, str] = {}
        self._populate_emulators()

        btns = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        self._save_btn = btns.button(QDialogButtonBox.Save)
        if self._save_btn is not None:
            self._save_btn.setText(t("dlg_btn_save"))
            self._save_btn.setObjectName("AccentButton")
        if btns.button(QDialogButtonBox.Cancel):
            btns.button(QDialogButtonBox.Cancel).setText(t("dlg_btn_close"))
        btns.accepted.connect(self._save)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)
        self._init_plat_snapshot = self._plat_snapshot() if self.plat is not None else None
        self.name_ed.textChanged.connect(lambda _t: self._update_save_enabled())
        self.icon_ed.textChanged.connect(lambda _t: self._update_save_enabled())
        self.ext_ed.textChanged.connect(lambda _t: self._update_save_enabled())
        self.rom_ed.textChanged.connect(lambda _t: self._update_save_enabled())
        self.logo_ed.textChanged.connect(lambda _t: self._update_save_enabled())
        self.scan_subdirs_chk.toggled.connect(lambda _c: self._update_save_enabled())
        self.keep_structure_chk.toggled.connect(lambda _c: self._update_save_enabled())
        self.video_mode_cb.currentIndexChanged.connect(lambda _i: self._update_save_enabled())
        self._update_save_enabled()
        attach_unsaved_guard(
            self,
            lambda: self._save_btn is not None and self._save_btn.isEnabled(),
            self._save,
        )
        self.name_ed.setFocus()

    def _current_table_eids(self) -> set[int]:
        eids: set[int] = set()
        for r in range(self.emu_table.rowCount()):
            it = self.emu_table.item(r, 1)
            if it is not None:
                eids.add(int(it.data(Qt.UserRole)))
        return eids

    def _append_emulator_row(self, e: sqlite3.Row, is_default: bool, override: str = "") -> None:
        eid = int(e["id"])
        if eid in self._current_table_eids():
            return
        row_idx = self.emu_table.rowCount()
        self.emu_table.insertRow(row_idx)
        self._emu_overrides[eid] = override or ""
        self._emu_exe_paths[eid] = self.db.resolve(e["exe_path"]) or ""

        rb = QRadioButton()
        rb.setCursor(Qt.PointingHandCursor)
        rb.setChecked(is_default or row_idx == 0 and not any(r.isChecked() for r in self._radios))
        self._radios.append(rb)
        rb.toggled.connect(lambda checked, btn=rb: (self._on_radio_btn(btn, checked), self._update_save_enabled()))
        rb_wrap = QWidget()
        rl = QHBoxLayout(rb_wrap)
        rl.setAlignment(Qt.AlignCenter)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.addWidget(rb)

        name_it = QTableWidgetItem(e["name"])
        name_it.setFlags(name_it.flags() & ~Qt.ItemIsEditable & ~Qt.ItemIsSelectable)
        name_it.setData(Qt.UserRole, eid)

        edit_btn = QPushButton()
        edit_btn.setIcon(make_edit_icon(15))
        edit_btn.setIconSize(QSize(15, 15))
        edit_btn.setFixedSize(28, 26)
        edit_btn.setCursor(Qt.PointingHandCursor)
        edit_btn.setStyleSheet(
            "QPushButton { background: transparent; border: none; border-radius: 5px; } "
            "QPushButton:hover { background-color: rgba(245, 138, 31, 0.18); }"
        )
        edit_btn.clicked.connect(lambda _c=False, target_eid=eid: self._edit_emulator_by_id(target_eid))
        edit_wrap = QWidget()
        edl = QHBoxLayout(edit_wrap)
        edl.setAlignment(Qt.AlignCenter)
        edl.setContentsMargins(0, 0, 0, 0)
        edl.addWidget(edit_btn)

        rem_btn = QPushButton()
        rem_btn.setIcon(make_trash_icon(15))
        rem_btn.setIconSize(QSize(15, 15))
        rem_btn.setFixedSize(28, 26)
        rem_btn.setCursor(Qt.PointingHandCursor)
        rem_btn.setStyleSheet(
            "QPushButton { background: transparent; border: none; border-radius: 5px; } "
            "QPushButton:hover { background-color: rgba(239, 68, 68, 0.18); }"
        )
        rem_btn.clicked.connect(lambda _c=False, target_eid=eid: self._remove_emulator_row(target_eid))
        rem_wrap = QWidget()
        rml = QHBoxLayout(rem_wrap)
        rml.setAlignment(Qt.AlignCenter)
        rml.setContentsMargins(0, 0, 0, 0)
        rml.addWidget(rem_btn)

        self.emu_table.setCellWidget(row_idx, 0, rb_wrap)
        self.emu_table.setItem(row_idx, 1, name_it)
        self.emu_table.setCellWidget(row_idx, 2, edit_wrap)
        self.emu_table.setCellWidget(row_idx, 3, rem_wrap)

    def _remove_emulator_row(self, eid: int, confirm: bool = True) -> None:
        for r in range(self.emu_table.rowCount()):
            it = self.emu_table.item(r, 1)
            if it is not None and int(it.data(Qt.UserRole)) == eid:
                if confirm and not ask_yes_no(
                    self,
                    t("emu_del_title"),
                    t("emu_del_confirm", name=it.text()),
                    default=QMessageBox.No,
                ):
                    return
                rad_w = self.emu_table.cellWidget(r, 0)
                rb = rad_w.findChild(QRadioButton) if rad_w is not None else None
                was_def = bool(rb and rb.isChecked())
                if rb in self._radios:
                    self._radios.remove(rb)
                self.emu_table.removeRow(r)
                self._emu_overrides.pop(eid, None)
                self._emu_exe_paths.pop(eid, None)
                if was_def and self._radios:
                    self._radios[0].setChecked(True)
                if self.plat is not None:
                    cur_snap = self._plat_snapshot()
                    self.db.set_platform_emulators(self.plat["id"], cur_snap[-1])
                    if getattr(self, "_init_plat_snapshot", None) is not None:
                        self._init_plat_snapshot = self._init_plat_snapshot[:-1] + (cur_snap[-1],)
                self._update_save_enabled()
                break

    def _populate_emulators(self) -> None:
        self.emu_table.setRowCount(0)
        self._radios: list[QRadioButton] = []
        self._emu_overrides.clear()
        self._emu_exe_paths.clear()
        if self.plat is not None:
            for e in self.db.platform_emulators(self.plat["id"]):
                self._append_emulator_row(
                    e,
                    is_default=bool(e["is_default"]),
                    override=(e["args_override"] or ""),
                )

    def _on_radio_btn(self, active_rb: QRadioButton, checked: bool) -> None:
        if not checked:
            return
        for rb in self._radios:
            if rb is not active_rb and rb.isChecked():
                rb.blockSignals(True)
                rb.setChecked(False)
                rb.blockSignals(False)

    def _on_emu_table_context(self, pos) -> None:
        row = self.emu_table.rowAt(pos.y())
        if row < 0:
            return
        item = self.emu_table.item(row, 1)
        if not item:
            return
        eid = item.data(Qt.UserRole)
        emu = self.db.get_emulator(eid)
        if not emu:
            return

        menu = QMenu(self)
        menu.addAction(t("plat_edit_emu_action", name=emu["name"]), lambda: self._edit_emulator_by_id(eid))
        menu.addSeparator()
        menu.addAction(t("plat_del_emu_action", name=emu["name"]), lambda: self._delete_emulator_by_id(eid))
        menu.exec(self.emu_table.viewport().mapToGlobal(pos))

    def _edit_emulator_by_id(self, eid: int) -> None:
        emu = self.db.get_emulator(eid)
        if emu and EmulatorEditDialog(self, self.db, emu).exec() == QDialog.Accepted:
            upd = self.db.get_emulator(eid)
            if upd is not None:
                self._emu_exe_paths[int(eid)] = self.db.resolve(upd["exe_path"]) or ""
                for r in range(self.emu_table.rowCount()):
                    it = self.emu_table.item(r, 1)
                    if it is not None and int(it.data(Qt.UserRole)) == int(eid):
                        it.setText(upd["name"])
                        break
                self._update_save_enabled()

    def _delete_emulator_by_id(self, eid: int) -> None:
        emu = self.db.get_emulator(eid)
        if emu and ask_yes_no(self, t("emu_del_title"), t("emu_del_confirm", name=emu["name"]), default=QMessageBox.No):
            self.db.delete_emulator(eid)
            self._remove_emulator_row(int(eid), confirm=False)

    def _on_logo_text_changed(self) -> None:
        if not self._applying_white_bg:
            p = self.logo_ed.text().strip()
            if p and _looks_like_white_bg_logo(p):
                self._logo_raw_path = ""
                self._logo_has_white_bg = True
            else:
                self._logo_raw_path = p
                self._logo_has_white_bg = False
        self._refresh_logo_preview()

    def _clear_logo(self) -> None:
        if not ask_yes_no(
            self,
            t("plat_logo_del_title"),
            t("plat_logo_del_confirm"),
            default=QMessageBox.No,
        ):
            return
        dirs_to_clean: set[str] = set()
        plat_name = self.name_ed.text().strip()
        if plat_name:
            dirs_to_clean.add(os.path.join(self.db.root, "media", safe_name(plat_name), "logos"))
        if self.plat and "logo_path" in self.plat.keys() and self.plat["logo_path"]:
            resolved = self.db.resolve(self.plat["logo_path"])
            if resolved:
                dirs_to_clean.add(os.path.dirname(resolved))
        for cur in (self.logo_ed.text().strip(), self._logo_raw_path):
            if cur and os.path.basename(cur).startswith("_platform_logo"):
                dirs_to_clean.add(os.path.dirname(cur))
        for d in dirs_to_clean:
            if not d or not os.path.isdir(d):
                continue
            for fn in os.listdir(d):
                if fn.startswith("_platform_logo"):
                    try:
                        os.remove(os.path.join(d, fn))
                    except OSError:
                        pass
        if self.plat is not None:
            self.db._conn().execute("UPDATE platforms SET logo_path='' WHERE id=?", (self.plat["id"],))
            self.db._conn().commit()
        self._logo_raw_path = ""
        self._logo_has_white_bg = False
        self.logo_ed.clear()

    def _refresh_logo_preview(self) -> None:
        path = self.logo_ed.text().strip()
        if hasattr(self, "logo_del_btn"):
            self.logo_del_btn.setEnabled(bool(path))
        if hasattr(self, "white_bg_btn"):
            if self._logo_has_white_bg:
                self.white_bg_btn.setText(t("plat_white_bg_remove"))
                self.white_bg_btn.setToolTip(t("plat_white_bg_remove_tip"))
            else:
                self.white_bg_btn.setText(t("plat_white_bg"))
                self.white_bg_btn.setToolTip(t("plat_white_bg_tip"))
        if path and os.path.isfile(path):
            im = QImage(path)
            if not im.isNull():
                orig_w, orig_h = im.width(), im.height()
                if max(orig_w, orig_h) > 600:
                    im = im.scaled(600, 600, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                im = _trim_transparent_margins(im)
                pm = QPixmap.fromImage(im)
                self.logo_dim_lbl.setText(f"{orig_w}×{orig_h} px")
                self.logo_preview.setPreviewPixmap(pm)
                self.logo_preview.setToolTip(path)
                if hasattr(self, "white_bg_btn"):
                    self.white_bg_btn.setEnabled(True)
                return
        self.logo_preview.setPreviewPixmap(None)
        self.logo_preview.setToolTip("")
        self.logo_dim_lbl.setText(t("plat_no_logo"))
        if hasattr(self, "white_bg_btn"):
            self.white_bg_btn.setEnabled(False)

    def _apply_white_logo_bg(self) -> None:
        if self._logo_has_white_bg:
            cur_path = self.logo_ed.text().strip()
            raw_path = self._logo_raw_path
            if not raw_path or not os.path.isfile(raw_path):
                plat_name = self.name_ed.text().strip()
                if plat_name:
                    dest_dir = os.path.join(self.db.root, "media", safe_name(plat_name), "logos")
                    os.makedirs(dest_dir, exist_ok=True)
                    nobg_path = os.path.join(dest_dir, "_platform_logo_nobg.png")
                else:
                    nobg_path = os.path.splitext(cur_path)[0] + "_nobg.png"
                if _strip_white_bg_logo(cur_path, nobg_path):
                    raw_path = nobg_path
                    self._logo_raw_path = nobg_path
                else:
                    return
            self._logo_has_white_bg = False
            self._applying_white_bg = True
            try:
                if raw_path and os.path.abspath(raw_path) != os.path.abspath(cur_path):
                    self.logo_ed.setText(raw_path)
                else:
                    self._refresh_logo_preview()
            finally:
                self._applying_white_bg = False
            return

        path = self._logo_raw_path or self.logo_ed.text().strip()
        if not path or not os.path.isfile(path):
            return
        img = QImage(path)
        if img.isNull():
            return
        if max(img.width(), img.height()) > 1000:
            img = img.scaled(1000, 1000, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        img = _trim_transparent_margins(img)
        pad_x = max(8, img.width() // 45)
        pad_y = max(4, img.height() // 25)
        out_w = img.width() + 2 * pad_x
        out_h = img.height() + 2 * pad_y
        canvas = QImage(out_w, out_h, QImage.Format_ARGB32)
        canvas.fill(Qt.transparent)
        p = QPainter(canvas)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        radius = min(10, max(4, min(out_w, out_h) // 8))
        bg_path = QPainterPath()
        bg_path.addRoundedRect(0, 0, out_w, out_h, radius, radius)
        p.fillPath(bg_path, QColor("#ffffff"))
        p.drawImage(pad_x, pad_y, img)
        p.end()

        plat_name = self.name_ed.text().strip()
        if plat_name:
            dest_dir = os.path.join(self.db.root, "media", safe_name(plat_name), "logos")
            os.makedirs(dest_dir, exist_ok=True)
            out_path = os.path.join(dest_dir, "_platform_logo_whitebg.png")
        else:
            out_path = os.path.splitext(path)[0] + "_whitebg.png"

        if canvas.save(out_path, "PNG"):
            self._logo_has_white_bg = True
            self._applying_white_bg = True
            try:
                if os.path.abspath(out_path) == os.path.abspath(self.logo_ed.text().strip()):
                    self._refresh_logo_preview()
                else:
                    self.logo_ed.setText(out_path)
            finally:
                self._applying_white_bg = False

    def _plat_snapshot(self) -> tuple:
        emu_rows: list[tuple[int, bool, str]] = []
        for r in range(self.emu_table.rowCount()):
            rad_w = self.emu_table.cellWidget(r, 0)
            rad = rad_w.findChild(QRadioButton) if rad_w is not None else None
            it = self.emu_table.item(r, 1)
            eid = int(it.data(Qt.UserRole)) if it is not None else -1
            emu_rows.append((
                eid,
                bool(rad is not None and rad.isChecked()),
                self._emu_overrides.get(eid, ""),
            ))
        return (
            self.name_ed.text(),
            self.icon_ed.text(),
            self.ext_ed.text(),
            self.rom_ed.text(),
            self.logo_ed.text(),
            bool(self.scan_subdirs_chk.isChecked()),
            bool(self.keep_structure_chk.isChecked()),
            self.video_mode_cb.currentData(),
            tuple(emu_rows),
        )

    def _update_save_enabled(self) -> None:
        if not hasattr(self, "_save_btn") or self._save_btn is None:
            return
        if self.plat is None and self._mode_preset_btn is not None and self._mode_preset_btn.isChecked():
            has_preset = bool(self.preset_cb is not None and self.preset_cb.currentData() is not None)
            self._save_btn.setEnabled(has_preset and bool(self.name_ed.text().strip()))
        elif self.plat is not None and getattr(self, "_init_plat_snapshot", None) is not None:
            self._save_btn.setEnabled(
                bool(self.name_ed.text().strip()) and self._plat_snapshot() != self._init_plat_snapshot
            )
        else:
            self._save_btn.setEnabled(bool(self.name_ed.text().strip()))

    def _set_creation_mode(self, is_preset: bool) -> None:
        if self._mode_preset_btn is not None:
            self._mode_preset_btn.setChecked(is_preset)
        if self._mode_custom_btn is not None:
            self._mode_custom_btn.setChecked(not is_preset)
        if self._preset_lbl is not None:
            self._preset_lbl.setVisible(is_preset)
        if self.preset_cb is not None:
            self.preset_cb.setVisible(is_preset)
            if not is_preset:
                self.preset_cb.setCurrentIndex(0)
                self.name_ed.setFocus()
        self._update_save_enabled()

    def _on_preset_selected(self) -> None:
        if self.preset_cb is None:
            return
        data = self.preset_cb.currentData()
        if not data:
            self._update_save_enabled()
            return
        p_name, p_icon, p_exts, _p_prof = data
        self.name_ed.setText(p_name)
        icon_file = os.path.join(self.db.root, "icons", p_icon)
        if os.path.isfile(icon_file):
            self.icon_ed.setText(icon_file)
        self.ext_ed.setText(p_exts)
        if not self.logo_ed.text().strip():
            self._refresh_logo_preview()
        self._update_save_enabled()

    def _pick_logo_web(self) -> None:
        name = self.name_ed.text().strip()
        if not name:
            QMessageBox.information(self, t("plat_missing_name_title"), t("plat_missing_name_search"))
            self.name_ed.setFocus()
            return
        self.logo_dim_lbl.setText(t("plat_google_logo_hint"))
        _open_browser_side_by_side(self, f"{name} console logo transparent")

    def _quick_new_emulator(self) -> None:
        dlg = EmulatorEditDialog(self, self.db)
        if dlg.exec() == QDialog.Accepted and dlg.saved_id is not None:
            e = self.db.get_emulator(dlg.saved_id)
            if e is not None:
                self._append_emulator_row(e, is_default=(self.emu_table.rowCount() == 0), override="")
                self._update_save_enabled()

    def _save(self) -> None:
        name = self.name_ed.text().strip()
        if not name:
            QMessageBox.warning(self, t("plat_missing_name_title"), t("plat_missing_name_msg"))
            return

        icon_raw = self.icon_ed.text().strip()
        logo_raw = self.logo_ed.text().strip()
        rom_dir = self.rom_ed.text().strip()
        exts = self.ext_ed.text().strip()

        # Copia icona e logo in media/<Console>/logos/ se scelti dall'esterno
        media_logos = os.path.join(self.db.root, "media", safe_name(name), "logos")
        icon_final = icon_raw
        if icon_raw and os.path.isfile(icon_raw):
            os.makedirs(media_logos, exist_ok=True)
            ext = os.path.splitext(icon_raw)[1].lower()
            dst = os.path.join(media_logos, f"_platform_icon{ext}")
            if os.path.abspath(icon_raw) != os.path.abspath(dst):
                shutil.copy2(icon_raw, dst)
            icon_final = dst

        logo_final = logo_raw
        if logo_raw and os.path.isfile(logo_raw):
            os.makedirs(media_logos, exist_ok=True)
            dst_orig_kept = ""
            # Salva prima l'originale, prima che dst_logo sovrascriva _platform_logo.*
            if self._logo_has_white_bg and self._logo_raw_path and os.path.isfile(self._logo_raw_path):
                orig_ext = os.path.splitext(self._logo_raw_path)[1].lower() or ".png"
                dst_orig = os.path.join(media_logos, f"_platform_logo_orig{orig_ext}")
                if os.path.abspath(self._logo_raw_path) != os.path.abspath(dst_orig):
                    shutil.copy2(self._logo_raw_path, dst_orig)
                dst_orig_kept = os.path.abspath(dst_orig)
            ext = os.path.splitext(logo_raw)[1].lower()
            dst_logo = os.path.join(media_logos, f"_platform_logo{ext}")
            if os.path.abspath(logo_raw) != os.path.abspath(dst_logo):
                shutil.copy2(logo_raw, dst_logo)
            logo_final = dst_logo
            # Solo dopo aver copiato dst_logo si possono rimuovere eventuali _platform_logo_orig o temporanei
            for old_ext in IMAGE_EXTS:
                old_orig = os.path.join(media_logos, f"_platform_logo_orig{old_ext}")
                if os.path.isfile(old_orig) and os.path.abspath(old_orig) != dst_orig_kept:
                    try:
                        os.remove(old_orig)
                    except OSError:
                        pass
            for tmp_name in ("_platform_logo_whitebg.png", "_platform_logo_nobg.png"):
                tmp_p = os.path.join(media_logos, tmp_name)
                if os.path.isfile(tmp_p):
                    try:
                        os.remove(tmp_p)
                    except OSError:
                        pass
        elif os.path.isdir(media_logos):
            for old_ext in IMAGE_EXTS:
                old_orig = os.path.join(media_logos, f"_platform_logo_orig{old_ext}")
                if os.path.isfile(old_orig):
                    try:
                        os.remove(old_orig)
                    except OSError:
                        pass

        scan_sub = 1 if self.scan_subdirs_chk.isChecked() else 0
        keep_str = 1 if (scan_sub and self.keep_structure_chk.isChecked()) else 0
        vid_mode = self.video_mode_cb.currentData() or "stream"

        try:
            if self.plat is None:
                pid = self.db.add_platform(
                    name,
                    icon_final,
                    rom_dir,
                    exts,
                    parent_id=self.parent_id,
                    logo_path=logo_final,
                    scan_subdirs=scan_sub,
                    keep_structure=keep_str,
                    video_mode=vid_mode,
                )
                if self.parent_id is None:
                    from scraper import get_platform_default_fields
                    prof_name = name
                    if self.preset_cb is not None and self.preset_cb.isVisible() and self.preset_cb.currentData():
                        prof_name = self.preset_cb.currentData()[0]
                    prof = get_platform_default_fields(prof_name)
                    prof["video"] = {
                        "enabled": vid_mode != "off",
                        "sources": ["screenscraper", "adb", "steam"],
                        "mode": "download" if vid_mode == "local" else "stream",
                    }
                    cfg = Config(self.db.root)
                    cfg.data.setdefault("metadata_fields_by_platform", {})[str(pid)] = prof
                    cfg.data["metadata_scope"] = "per_platform"
                    cfg.save()
            else:
                pid = self.plat["id"]
                self.db.update_platform(
                    pid,
                    name,
                    icon_final,
                    rom_dir,
                    exts,
                    parent_id=self.parent_id,
                    logo_path=logo_final,
                    scan_subdirs=scan_sub,
                    keep_structure=keep_str,
                    video_mode=vid_mode,
                )
        except sqlite3.IntegrityError as exc:
            if "UNIQUE" in str(exc).upper():
                QMessageBox.warning(self, t("plat_dup_title"), t("plat_dup_msg", name=name))
            else:
                QMessageBox.warning(self, t("plat_db_err_title"), t("plat_db_err_msg", err=exc))
            return

        links: list[tuple[int, bool, str]] = []
        for row_idx in range(self.emu_table.rowCount()):
            rad_w = self.emu_table.cellWidget(row_idx, 0)
            rb = rad_w.findChild(QRadioButton) if rad_w is not None else None
            it = self.emu_table.item(row_idx, 1)
            if it is not None:
                eid = int(it.data(Qt.UserRole))
                override = self._emu_overrides.get(eid, "").strip()
                links.append((eid, bool(rb and rb.isChecked()), override))
        self.db.set_platform_emulators(pid, links)

        self.saved_id = pid
        self.accept()


class _TreePillDelegate(QStyledItemDelegate):
    """Disegna la pillola arancione arrotondata su entrambi i lati senza sbavature nell'area ramo."""

    def paint(self, painter: QPainter, option, index) -> None:
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = option.rect.adjusted(2, 2, -4, -2)
        is_sel = bool(option.state & QStyle.State_Selected)
        is_hov = bool(option.state & QStyle.State_MouseOver)
        if is_sel:
            painter.setBrush(QColor("#f58a1f"))
            painter.setPen(Qt.NoPen)
            painter.drawRoundedRect(rect, 6, 6)
        elif is_hov:
            painter.setBrush(QColor(245, 138, 31, 45))
            painter.setPen(Qt.NoPen)
            painter.drawRoundedRect(rect, 6, 6)
        text_rect = rect.adjusted(10, 0, -8, 0)
        painter.setPen(QColor("#111318") if is_sel else QColor("#e2e8f0"))
        font = QFont(option.font)
        font.setBold(is_sel)
        painter.setFont(font)
        txt = index.data(Qt.DisplayRole) or ""
        elided = painter.fontMetrics().elidedText(txt, Qt.ElideRight, max(10, text_rect.width()))
        painter.drawText(text_rect, Qt.AlignVCenter | Qt.AlignLeft, elided)
        painter.restore()

    def sizeHint(self, option, index) -> QSize:
        sz = super().sizeHint(option, index)
        return QSize(sz.width(), max(sz.height(), 32))


class PlatformManagerDialog(QDialog):
    platforms_changed = Signal()

    def __init__(self, parent: QWidget, db: Database):
        super().__init__(parent)
        self.db = db
        self.changed = False
        self.setWindowTitle(t("act_plats"))
        self.resize(760, 500)
        self.setMinimumWidth(680)

        lay = QVBoxLayout(self)
        lay.setSpacing(10)
        self.tree_w = QTreeWidget()
        self.tree_w.setHeaderHidden(True)
        self.tree_w.setIndentation(20)
        self.tree_w.setAnimated(True)
        self.tree_w.setExpandsOnDoubleClick(False)
        self.tree_w.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.tree_w.setItemDelegate(_TreePillDelegate(self.tree_w))
        pal = self.tree_w.palette()
        pal.setColor(QPalette.Highlight, Qt.transparent)
        pal.setColor(QPalette.HighlightedText, QColor("#111318"))
        self.tree_w.setPalette(pal)
        self.tree_w.setStyleSheet(
            "QTreeWidget { background-color: #16181e; border: 1px solid #2b303c; border-radius: 6px; "
            "outline: none; padding: 4px; show-decoration-selected: 0; } "
            "QTreeWidget::branch, QTreeWidget::branch:selected, QTreeWidget::branch:hover, "
            "QTreeWidget::branch:open, QTreeWidget::branch:closed, QTreeWidget::branch:has-children { "
            "background-color: transparent; } "
            "QTreeWidget::item, QTreeWidget::item:hover, QTreeWidget::item:selected, QTreeWidget::item:selected:!active { "
            "background-color: transparent; border: none; }"
        )
        self.tree_w.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree_w.customContextMenuRequested.connect(self._on_context_menu)
        self.tree_w.itemDoubleClicked.connect(lambda _it, _col: self._edit())
        self.tree_w.currentItemChanged.connect(lambda _cur, _prev: self._sync_action_buttons())
        self.list_w = self.tree_w
        lay.addWidget(self.tree_w, 1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch(1)
        _btn_dis_css = "QPushButton:disabled { background-color: #1a1d24; color: #5c6375; border: 1px solid #2b303c; }"

        self.edit_btn = QPushButton(t("plat_edit_plat_btn"))
        self.edit_btn.setStyleSheet(_btn_dis_css)
        self.edit_btn.clicked.connect(self._edit)
        self.del_btn = QPushButton(t("plat_del_plat_btn"))
        self.del_btn.setStyleSheet(_btn_dis_css)
        self.del_btn.clicked.connect(self._delete)
        close_b = QPushButton(t("dlg_btn_close"))
        close_b.clicked.connect(self.accept)
        btn_row.addWidget(self.edit_btn)
        btn_row.addWidget(self.del_btn)
        btn_row.addWidget(close_b)
        lay.addLayout(btn_row)

        self._reload()

    def _sync_action_buttons(self) -> None:
        has_sel = self._selected_id() is not None
        self.edit_btn.setEnabled(has_sel)
        self.del_btn.setEnabled(has_sel)

    def _reload(self) -> None:
        prev_selected_id = self._selected_id()
        expanded_ids: set[int] = set()
        def _collect_expanded(it: QTreeWidgetItem) -> None:
            if it.isExpanded():
                pid = it.data(0, Qt.UserRole)
                if pid is not None:
                    expanded_ids.add(int(pid))
            for idx in range(it.childCount()):
                _collect_expanded(it.child(idx))

        for i in range(self.tree_w.topLevelItemCount()):
            _collect_expanded(self.tree_w.topLevelItem(i))

        self.tree_w.clear()
        all_plats = self.db.list_platforms()
        by_id = {int(p["id"]): p for p in all_plats}
        children: dict[Optional[int], list] = {}
        for p in all_plats:
            par = p["parent_id"] if "parent_id" in p.keys() and p["parent_id"] else None
            if par is not None and int(par) not in by_id:
                par = None
            children.setdefault(int(par) if par is not None else None, []).append(p)

        def _family_count(pid: int, seen: set[int]) -> int:
            if pid in seen:
                return 0
            seen.add(pid)
            p_row = by_id.get(pid)
            tot = int(p_row["game_count"] or 0) if p_row is not None else 0
            for ch in children.get(pid, []):
                tot += _family_count(int(ch["id"]), seen)
            return tot

        def _make_item(p) -> QTreeWidgetItem:
            pid = int(p["id"])
            emus = self.db.platform_emulators(pid)
            emu_lbl = emus[0]["name"] if emus else t("plat_no_emu")
            sub_rows = children.get(pid, [])
            cnt = _family_count(pid, set()) if sub_rows else int(p["game_count"] or 0)
            sub_txt = t("plat_subfolders_count", n=len(sub_rows)) if sub_rows else ""
            it = QTreeWidgetItem([t("plat_tree_item", name=p["name"], cnt=cnt, sub_txt=sub_txt, emu=emu_lbl)])
            it.setData(0, Qt.UserRole, pid)
            for ch in sub_rows:
                it.addChild(_make_item(ch))
            return it

        for root_p in children.get(None, []):
            top_it = _make_item(root_p)
            self.tree_w.addTopLevelItem(top_it)
            if int(root_p["id"]) in expanded_ids:
                top_it.setExpanded(True)

        def _restore_children(it: QTreeWidgetItem) -> None:
            for idx in range(it.childCount()):
                ch = it.child(idx)
                cid = ch.data(0, Qt.UserRole)
                if cid is not None and int(cid) in expanded_ids:
                    ch.setExpanded(True)
                _restore_children(ch)

        for i in range(self.tree_w.topLevelItemCount()):
            _restore_children(self.tree_w.topLevelItem(i))

        target_item: Optional[QTreeWidgetItem] = None
        if prev_selected_id is not None:
            def _find_item(it: QTreeWidgetItem) -> Optional[QTreeWidgetItem]:
                if it.data(0, Qt.UserRole) == prev_selected_id:
                    return it
                for idx in range(it.childCount()):
                    found = _find_item(it.child(idx))
                    if found is not None:
                        return found
                return None

            for i in range(self.tree_w.topLevelItemCount()):
                target_item = _find_item(self.tree_w.topLevelItem(i))
                if target_item is not None:
                    break
        if target_item is None and self.tree_w.topLevelItemCount() > 0:
            target_item = self.tree_w.topLevelItem(0)
        if target_item is not None:
            self.tree_w.setCurrentItem(target_item)
        self._sync_action_buttons()

    def _selected_id(self) -> Optional[int]:
        it = self.tree_w.currentItem()
        return it.data(0, Qt.UserRole) if it else None

    def _new(self) -> None:
        dlg = PlatformDialog(self, self.db)
        if dlg.exec() == QDialog.Accepted:
            if dlg.saved_id is not None:
                plat = self.db.get_platform(dlg.saved_id)
                if plat and plat["rom_dir"]:
                    self.db.scan_platform(dlg.saved_id)
            self.changed = True
            self._reload()
            self.platforms_changed.emit()

    def _edit(self) -> None:
        pid = self._selected_id()
        if pid is None:
            return
        plat = self.db.get_platform(pid)
        if plat and PlatformDialog(self, self.db, plat).exec() == QDialog.Accepted:
            new_plat = self.db.get_platform(pid)
            if new_plat and new_plat["rom_dir"]:
                changed_scan_cfg = (
                    new_plat["rom_dir"] != plat["rom_dir"]
                    or new_plat["extensions"] != plat["extensions"]
                    or new_plat["scan_subdirs"] != plat["scan_subdirs"]
                    or new_plat["keep_structure"] != plat["keep_structure"]
                    or not self.db.list_games(pid, include_subplatforms=False)
                )
                if changed_scan_cfg:
                    self.db.scan_platform(pid)
            self.changed = True
            self._reload()
            self.platforms_changed.emit()

    def _scan_all(self) -> None:
        added, removed = 0, 0
        for p in self.db.list_platforms():
            res = self.db.scan_platform(p["id"])
            added += res["added"]
            removed += res["removed"]
        self.changed = True
        self._reload()
        self.platforms_changed.emit()
        QMessageBox.information(
            self, t("plat_scan_done_title"), t("scan_all_done", added=added, removed=removed)
        )

    def _scan(self) -> None:
        pid = self._selected_id()
        if pid is None:
            return
        res = self.db.scan_platform(pid)
        self.changed = True
        self._reload()
        QMessageBox.information(
            self, t("plat_scan_done_title"), t("plat_scan_done_msg", added=res["added"], removed=res["removed"])
        )

    def _delete(self) -> None:
        pid = self._selected_id()
        if pid is None:
            return
        plat = self.db.get_platform(pid)
        if plat and ask_yes_no(
            self,
            t("del_plat_title"),
            t("del_plat_confirm", name=plat["name"]),
            default=QMessageBox.No,
        ):
            self.db.delete_platform(pid)
            self.changed = True
            self._reload()
            self.platforms_changed.emit()

    def _on_context_menu(self, pos) -> None:
        it = self.tree_w.itemAt(pos)
        if it is None:
            return
        self.tree_w.setCurrentItem(it)
        menu = QMenu(self)
        menu.addAction(t("plat_ctx_edit"), self._edit)
        menu.addAction(t("plat_ctx_scan"), self._scan)
        menu.addSeparator()
        menu.addAction(t("plat_ctx_del"), self._delete)
        menu.exec(self.tree_w.viewport().mapToGlobal(pos))


class ScanPlatformsDialog(QDialog):
    """Finestra per scegliere quali piattaforme scansionare (o Tutte di default)."""

    def __init__(self, parent: QWidget, db: Database):
        super().__init__(parent)
        self.db = db
        self.selected_ids: list[int] = []
        self.setWindowTitle(t("act_scan_all"))
        self.resize(460, 500)
        self.setMinimumSize(400, 380)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        hint = InfoBanner(t("scan_select_hint"))
        lay.addWidget(hint)

        card = QFrame()
        card.setObjectName("ScanPlatsCard")
        card.setStyleSheet(
            "QFrame#ScanPlatsCard { background-color: #191d26; border: 1px solid #2b313e; border-radius: 10px; }"
        )
        card_lay = QVBoxLayout(card)
        card_lay.setContentsMargins(12, 10, 12, 10)
        card_lay.setSpacing(6)

        self._all_chk = QCheckBox(t("all_platforms"))
        self._all_chk.setCursor(Qt.PointingHandCursor)
        self._all_chk.setStyleSheet("font-weight: bold; font-size: 13px; color: #f58a1f;")
        self._all_chk.setChecked(True)
        card_lay.addWidget(self._all_chk)

        sep = QFrame()
        sep.setFixedHeight(1)
        sep.setStyleSheet("background-color: #2b313e; border: none;")
        card_lay.addWidget(sep)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        body = QWidget()
        body.setStyleSheet("background: transparent;")
        body_lay = QVBoxLayout(body)
        body_lay.setContentsMargins(2, 2, 4, 2)
        body_lay.setSpacing(6)

        self._plat_chks: list[tuple[int, QCheckBox]] = []
        all_plats = db.list_platforms()
        for p in all_plats:
            if "parent_id" in p.keys() and p["parent_id"]:
                continue
            chk = QCheckBox(p["name"])
            chk.setCursor(Qt.PointingHandCursor)
            chk.setChecked(True)
            if p["icon_path"]:
                icon_abs = db.resolve(p["icon_path"])
                if icon_abs and os.path.isfile(icon_abs):
                    chk.setIcon(QIcon(icon_abs))
            body_lay.addWidget(chk)
            self._plat_chks.append((int(p["id"]), chk))
        body_lay.addStretch(1)
        scroll.setWidget(body)
        card_lay.addWidget(scroll, 1)
        lay.addWidget(card, 1)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self._run_btn = QPushButton(t("scan_btn_run"))
        self._run_btn.setObjectName("AccentButton")
        self._run_btn.setCursor(Qt.PointingHandCursor)
        self._run_btn.clicked.connect(self._accept_selection)
        cancel_btn = QPushButton(t("dlg_btn_close"))
        cancel_btn.setCursor(Qt.PointingHandCursor)
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(self._run_btn)
        btn_row.addWidget(cancel_btn)
        lay.addLayout(btn_row)

        def _sync_run_btn() -> None:
            self._run_btn.setEnabled(any(c.isChecked() for _, c in self._plat_chks))

        def _on_all_toggled(checked: bool) -> None:
            for _, c in self._plat_chks:
                c.blockSignals(True)
                c.setChecked(checked)
                c.blockSignals(False)
            _sync_run_btn()

        def _on_one_toggled(_checked: bool) -> None:
            all_on = bool(self._plat_chks) and all(c.isChecked() for _, c in self._plat_chks)
            self._all_chk.blockSignals(True)
            self._all_chk.setChecked(all_on)
            self._all_chk.blockSignals(False)
            _sync_run_btn()

        self._all_chk.toggled.connect(_on_all_toggled)
        for _, c in self._plat_chks:
            c.toggled.connect(_on_one_toggled)
        _sync_run_btn()

    def _accept_selection(self) -> None:
        self.selected_ids = [pid for pid, chk in self._plat_chks if chk.isChecked()]
        self.accept()


# --------------------------------------------------------------------------
# Selezione immagine dal web stile Playnite (griglia pulita con risoluzioni)
# --------------------------------------------------------------------------

