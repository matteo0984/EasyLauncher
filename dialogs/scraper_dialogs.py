"""
dialogs/scraper_dialogs.py - Worker QThread e finestre per lo scraping batch e impostazioni metadati.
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

from .media_helpers import _password_row


class SingleScrapeWorker(QThread):
    finished_scrape = Signal(bool, str)

    def __init__(self, root: str, game_id: int):
        super().__init__()
        self.root = root
        self.game_id = game_id

    def run(self) -> None:
        db = Database(self.root)
        cfg = Config(self.root)
        try:
            game = db.get_game(self.game_id)
            if game is None:
                self.finished_scrape.emit(False, t("sc_game_not_found"))
                return
            plat = db.get_platform(game["platform_id"])
            if plat is None:
                self.finished_scrape.emit(False, t("sc_plat_not_found"))
                return
            mgr = ScraperManager(db, cfg)
            ok, msg = mgr.scrape_game(game, plat, overwrite_manual=True)
            self.finished_scrape.emit(ok, msg)
        finally:
            db.close()


class BatchScrapeWorker(QThread):
    progress = Signal(int, int, str)
    completed = Signal(dict)

    def __init__(self, root: str, platform_id: Optional[int], only_missing: bool):
        super().__init__()
        self.root = root
        self.platform_id = platform_id
        self.only_missing = only_missing
        self._stop = False

    def stop(self) -> None:
        self._stop = True

    def run(self) -> None:
        db = Database(self.root)
        cfg = Config(self.root)
        try:
            mgr = ScraperManager(db, cfg)
            stats = mgr.scrape_platform(
                self.platform_id,
                only_missing=self.only_missing,
                on_progress=lambda i, t, m: self.progress.emit(i, t, m),
                should_stop=lambda: self._stop,
            )
            self.completed.emit(stats)
        except Exception as exc:
            self.progress.emit(0, 0, t("sc_scan_err", err=exc))
            self.completed.emit({"updated": 0, "skipped": 0, "failed": 0})
        finally:
            db.close()




_ALL_SOURCES: list[tuple[str, str]] = [
    ("igdb", "IGDB"),
    ("nintendo", "Nintendo EU"),
    ("launchbox", "LaunchBox GamesDB"),
    ("adb", "ArcadeDB"),
    ("steamgriddb", "SteamGridDB"),
    ("steam", "Steam Store"),
    ("gog", "GOG"),
    ("wikipedia", "Wikipedia"),
    ("wikidata", "Wikidata"),
    ("screenscraper", "ScreenScraper.fr"),
    ("thegamesdb", "TheGamesDB"),
    ("libretro", "Libretro Thumbnails"),
]
_SOURCE_NAME_MAP: dict[str, str] = dict(_ALL_SOURCES)

_METADATA_FIELDS: list[tuple[str, str, list[str]]] = [
    ("title", "mf_title", ["screenscraper", "igdb", "nintendo", "launchbox", "adb", "thegamesdb", "steam", "gog", "wikipedia", "wikidata"]),
    ("genre", "mf_genre", ["igdb", "nintendo", "launchbox", "adb", "screenscraper", "thegamesdb", "steam", "gog", "wikidata"]),
    ("release_year", "mf_release_year", ["igdb", "nintendo", "launchbox", "adb", "screenscraper", "thegamesdb", "steam", "gog", "wikidata"]),
    ("developer", "mf_developer", ["igdb", "launchbox", "adb", "screenscraper", "thegamesdb", "steam", "gog", "wikidata"]),
    ("publisher", "mf_publisher", ["igdb", "nintendo", "launchbox", "adb", "screenscraper", "thegamesdb", "steam", "gog", "wikidata"]),
    ("players", "mf_players", ["screenscraper", "nintendo", "launchbox", "adb", "thegamesdb"]),
    ("description", "mf_description", ["screenscraper", "nintendo", "igdb", "launchbox", "adb", "thegamesdb", "steam", "wikipedia", "wikidata"]),
    ("rating", "mf_rating", ["igdb", "screenscraper"]),
    ("boxart", "mf_boxart", ["libretro", "nintendo", "launchbox", "steamgriddb", "adb", "screenscraper", "thegamesdb", "igdb", "steam", "gog", "wikipedia", "wikidata"]),
    ("logo", "mf_logo", ["libretro", "launchbox", "steamgriddb", "adb", "screenscraper", "steam", "gog", "thegamesdb", "igdb", "wikipedia", "wikidata"]),
    ("screenshot", "mf_screenshot", ["libretro", "launchbox", "adb", "screenscraper", "igdb", "thegamesdb", "steam", "gog"]),
    ("video", "mf_video", ["screenscraper", "adb", "steam"]),
]


class _SourceMultiCombo(QPushButton):
    """Pulsante stile Playnite che apre un popup con checkbox e priorita' ▲/▼ per le fonti."""

    changed = Signal()

    def __init__(self, active_sources: list[str], parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._order: list[str] = list(active_sources)
        for sid, _ in _ALL_SOURCES:
            if sid not in self._order:
                self._order.append(sid)
        self._enabled: set[str] = set(active_sources)
        self._popup: Optional[QFrame] = None
        self._list_w: Optional[QListWidget] = None

        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumWidth(240)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setStyleSheet(
            "QPushButton { text-align: left; padding: 5px 10px; background-color: #16181e; "
            "border: 1px solid #353b4a; border-radius: 4px; color: #e6e8ee; } "
            "QPushButton:hover { border-color: #f58a1f; }"
        )
        self.clicked.connect(self._open_popup)
        self._full_text = ""
        self._refresh_text()

    def _refresh_text(self) -> None:
        names = [_SOURCE_NAME_MAP[s] for s in self._order if s in self._enabled and s in _SOURCE_NAME_MAP]
        self._full_text = ", ".join(names) if names else t("sc_no_source_selected")
        self.setToolTip(self._full_text)
        self._apply_elide()

    def _apply_elide(self) -> None:
        avail = max(self.width() - 28, 220)
        elided = self.fontMetrics().elidedText(self._full_text, Qt.ElideRight, avail)
        self.setText(f"{elided}   ▾")

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._apply_elide()

    def selected_sources(self) -> list[str]:
        return [s for s in self._order if s in self._enabled]

    def set_sources(self, sources: list[str]) -> None:
        valid = [s for s in sources if s in _SOURCE_NAME_MAP]
        self._enabled = set(valid)
        new_order = list(valid)
        for sid, _ in _ALL_SOURCES:
            if sid not in new_order:
                new_order.append(sid)
        self._order = new_order
        self._refresh_text()

    def _open_popup(self) -> None:
        if self._popup and self._popup.isVisible():
            self._popup.close()
            return

        pop = QFrame(self, Qt.Popup)
        pop.setStyleSheet(
            "QFrame { background-color: #1b1e25; border: 1px solid #f58a1f; border-radius: 5px; }"
        )
        lay = QHBoxLayout(pop)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(6)

        lw = QListWidget(pop)
        lw.setFixedWidth(220)
        lw.setFixedHeight(min(300, 24 * len(self._order) + 12))
        for sid in self._order:
            it = QListWidgetItem(_SOURCE_NAME_MAP.get(sid, sid))
            it.setData(Qt.UserRole, sid)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked if sid in self._enabled else Qt.Unchecked)
            lw.addItem(it)

        def sync_from_list() -> None:
            self._order = [lw.item(i).data(Qt.UserRole) for i in range(lw.count())]
            self._enabled = {
                lw.item(i).data(Qt.UserRole)
                for i in range(lw.count())
                if lw.item(i).checkState() == Qt.Checked
            }
            self._refresh_text()
            self.changed.emit()

        lw.itemChanged.connect(lambda _: sync_from_list())
        lay.addWidget(lw)

        btns = QVBoxLayout()
        btns.setSpacing(4)
        up_b = QPushButton("▲", pop)
        dn_b = QPushButton("▼", pop)
        up_b.setFixedSize(28, 28)
        dn_b.setFixedSize(28, 28)

        def move_item(delta: int) -> None:
            r = lw.currentRow()
            if r < 0:
                return
            t = r + delta
            if not (0 <= t < lw.count()):
                return
            it = lw.takeItem(r)
            lw.insertItem(t, it)
            lw.setCurrentRow(t)
            sync_from_list()

        up_b.clicked.connect(lambda: move_item(-1))
        dn_b.clicked.connect(lambda: move_item(1))
        btns.addWidget(up_b)
        btns.addWidget(dn_b)
        btns.addStretch(1)
        lay.addLayout(btns)

        self._popup = pop
        self._list_w = lw
        pos = self.mapToGlobal(self.rect().bottomLeft())
        pop.move(pos)
        pop.show()


class SelectiveMetadataClearDialog(QDialog):
    """Finestra separata per cancellare selettivamente singoli metadati o media per piattaforma."""

    def __init__(
        self,
        parent: QWidget,
        db: Database,
        default_platform_id: Optional[int] = None,
    ):
        super().__init__(parent)
        self.db = db
        self.cleared_any = False
        self.setWindowTitle(t("sel_clear_title"))
        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setWindowModality(Qt.WindowModal)
        self.setMinimumWidth(620)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)
        card = QFrame(self)
        card.setObjectName("FramelessCard")
        card.setStyleSheet(
            "QFrame#FramelessCard { background-color: #16181e; border: 1px solid #353b4a; border-radius: 9px; }"
        )
        outer.addWidget(card)

        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        hdr = QLabel(f"<b>{html.escape(t('sel_clear_title'))}</b>")
        hdr.setStyleSheet("font-size: 13pt; color: #f3f4f6;")
        lay.addWidget(hdr)

        hint_lbl = QLabel(t("sel_clear_hint"))
        hint_lbl.setObjectName("MutedHint")
        hint_lbl.setWordWrap(True)
        lay.addWidget(hint_lbl)

        plat_row = QHBoxLayout()
        plat_row.setSpacing(10)
        plat_row.addWidget(QLabel(t("sc_plat_lbl")))
        self.plat_cb = QComboBox()
        self.plat_cb.setMinimumWidth(240)
        self.plat_cb.addItem(t("all_platforms"), None)
        all_plats = self.db.list_platforms()
        plat_by_id = {int(p["id"]): p for p in all_plats}
        for p in all_plats:
            if "parent_id" in p.keys() and p["parent_id"]:
                continue
            self.plat_cb.addItem(p["name"], int(p["id"]))
        if default_platform_id is not None:
            root_sel = default_platform_id
            while root_sel in plat_by_id and ("parent_id" in plat_by_id[root_sel].keys()) and plat_by_id[root_sel]["parent_id"]:
                root_sel = int(plat_by_id[root_sel]["parent_id"])
            idx = self.plat_cb.findData(root_sel)
            if idx >= 0:
                self.plat_cb.setCurrentIndex(idx)
        plat_row.addWidget(self.plat_cb, 1)
        lay.addLayout(plat_row)

        sel_row = QHBoxLayout()
        sel_row.setSpacing(8)
        btn_all = QPushButton(t("sc_select_all"))
        btn_none = QPushButton(t("sc_deselect_all"))
        sel_row.addWidget(btn_all)
        sel_row.addWidget(btn_none)
        sel_row.addStretch(1)
        lay.addLayout(sel_row)

        grid_box = QFrame()
        grid_box.setStyleSheet("QFrame { background-color: #1b1e25; border: 1px solid #2b303c; border-radius: 6px; }")
        grid = QGridLayout(grid_box)
        grid.setContentsMargins(12, 10, 12, 10)
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(8)

        field_specs = [
            ("title", t("mf_title")),
            ("genre", t("mf_genre")),
            ("release_year", t("mf_release_year")),
            ("developer", t("mf_developer")),
            ("publisher", t("mf_publisher")),
            ("players", t("mf_players")),
            ("rating", t("mf_rating")),
            ("description", t("mf_description")),
            ("boxart", t("mf_boxart")),
            ("logo", t("mf_logo")),
            ("screenshot", t("mf_screenshot")),
            ("extra_screenshots", t("sel_clear_extra_shots")),
            ("video_path", t("log_video_downloaded")),
            ("video_url", t("log_video_link")),
        ]
        self._checks: list[tuple[str, str, QCheckBox]] = []
        for idx, (fkey, flabel) in enumerate(field_specs):
            cb = QCheckBox(flabel)
            cb.setStyleSheet("QCheckBox { background: transparent; border: none; }")
            cb.stateChanged.connect(self._sync_exec_btn)
            self._checks.append((fkey, flabel, cb))
            grid.addWidget(cb, idx // 2, idx % 2)
        lay.addWidget(grid_box)

        btn_all.clicked.connect(lambda: [cb.setChecked(True) for _, _, cb in self._checks])
        btn_none.clicked.connect(lambda: [cb.setChecked(False) for _, _, cb in self._checks])

        bot = QHBoxLayout()
        bot.addStretch(1)
        self.exec_btn = QPushButton(t("sel_clear_exec_btn"))
        self.exec_btn.setObjectName("AccentButton")
        self.exec_btn.setStyleSheet(
            "QPushButton#AccentButton:disabled { background-color: #1f232c; color: #5c6375; border: 1px solid #2b303c; }"
        )
        self.exec_btn.setEnabled(False)
        self.exec_btn.clicked.connect(self._execute_clear)
        close_btn = QPushButton(t("btn_close"))
        close_btn.clicked.connect(self.accept)
        bot.addWidget(self.exec_btn)
        bot.addWidget(close_btn)
        lay.addLayout(bot)

    def _sync_exec_btn(self) -> None:
        self.exec_btn.setEnabled(any(cb.isChecked() for _, _, cb in self._checks))

    def _execute_clear(self) -> None:
        chosen = [(fk, lbl) for fk, lbl, cb in self._checks if cb.isChecked()]
        if not chosen:
            return
        pid = self.plat_cb.currentData()
        plat_name = self.plat_cb.currentText()
        games_cnt = len(self.db.list_games(platform_id=pid, include_subplatforms=True, include_hidden=True))
        fields_txt = "\n• ".join(lbl for _, lbl in chosen)
        mb = QMessageBox(self)
        mb.setIcon(QMessageBox.Warning)
        mb.setWindowTitle(t("sel_clear_confirm_title"))
        mb.setText(t("sel_clear_confirm_msg", plat=plat_name, games=games_cnt, fields=fields_txt))
        yes_b = mb.addButton(t("btn_yes"), QMessageBox.YesRole)
        no_b = mb.addButton(t("btn_no"), QMessageBox.NoRole)
        mb.setDefaultButton(no_b)
        mb.exec()
        if mb.clickedButton() is not yes_b:
            return
        cleared = self.db.clear_platform_metadata_selective(pid, [fk for fk, _ in chosen])
        self.cleared_any = True
        QMessageBox.information(self, t("sel_clear_title"), t("sel_clear_done_msg", count=cleared))


class MetadataSettingsWidget(QWidget):
    def __init__(
        self,
        config: Config,
        parent: Optional[QWidget] = None,
        standalone: bool = False,
        db: Optional[Database] = None,
        default_platform_id: Optional[int] = None,
    ):
        super().__init__(parent)
        self.config = config
        self._db = db

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(8)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.NoFrame)
        content = QWidget()
        lay = QVBoxLayout(content)
        lay.setSpacing(8)
        lay.setContentsMargins(4, 4, 8, 4)
        scroll.setWidget(content)
        outer.addWidget(scroll, 1)

        keys = config.get("api_keys", {})
        saved_fields = config.get("metadata_fields", {})

        def _open_url(url: str) -> None:
            if not QDesktopServices.openUrl(QUrl(url)):
                import webbrowser
                webbrowser.open(url)

        def make_hint(html_txt: str) -> QLabel:
            lbl = QLabel(html_txt)
            lbl.setObjectName("MutedHint")
            lbl.setWordWrap(True)
            lbl.setTextFormat(Qt.RichText)
            lbl.setTextInteractionFlags(Qt.TextBrowserInteraction)
            lbl.setOpenExternalLinks(False)
            lbl.linkActivated.connect(_open_url)
            lbl.setContentsMargins(0, 2, 0, 4)
            return lbl

        def make_section_title(text: str) -> QLabel:
            lbl = QLabel(text)
            lbl.setStyleSheet("font-size: 10.5pt; font-weight: bold; color: #f58a1f; margin-top: 6px;")
            return lbl

        # --- 1. Lingua preferita ---
        lang_row = QHBoxLayout()
        lang_lbl = make_section_title(t("meta_lang_lbl"))
        self.lang_cb = QComboBox()
        for label, code in (
            ("Italiano", "it"),
            ("English", "en"),
            ("Français", "fr"),
            ("Español", "es"),
            ("Deutsch", "de"),
        ):
            self.lang_cb.addItem(label, code)
        cur_lang = config.get("metadata_language", get_lang())
        l_idx = self.lang_cb.findData(cur_lang)
        if l_idx >= 0:
            self.lang_cb.setCurrentIndex(l_idx)
        lang_hint = make_hint(t("meta_lang_hint"))
        lang_row.addWidget(lang_lbl)
        lang_row.addWidget(self.lang_cb)
        lang_row.addStretch(1)
        lay.addLayout(lang_row)
        lay.addWidget(lang_hint)

        # --- 2. Account / Chiavi API (opzionali, finestra separata) ---
        api_hdr_row = QHBoxLayout()
        api_hdr_row.setSpacing(10)
        self.api_toggle_btn = QPushButton(t("api_keys_btn"))
        self.api_toggle_btn.setCursor(Qt.PointingHandCursor)
        self.api_toggle_btn.setToolTip(t("api_keys_hint"))
        api_hdr_hint = make_hint(t("api_keys_hint"))
        api_hdr_row.addWidget(self.api_toggle_btn)
        api_hdr_row.addWidget(api_hdr_hint, 1)
        lay.addLayout(api_hdr_row)

        self.api_section = QWidget()
        api_lay = QVBoxLayout(self.api_section)
        api_lay.setContentsMargins(0, 4, 0, 4)
        api_lay.setSpacing(6)
        api_lay.addWidget(make_section_title("Account & Chiavi API (opzionali)"))
        api_lay.addWidget(
            make_hint(
                '<b>Nintendo EU</b>, <b>LaunchBox GamesDB</b>, <b>ArcadeDB</b>, <b>Wikidata</b>, <b>Steam Store</b>, <b>GOG</b>, <b>Wikipedia</b> e <b>Libretro Thumbnails</b> '
                'funzionano subito senza alcuna chiave API. '
                'Inserisci qui sotto le credenziali opzionali per <b>IGDB</b>, <b>ScreenScraper.fr</b>, <b>TheGamesDB</b> e <b>SteamGridDB</b>.'
            )
        )

        # IGDB
        igdb_lbl = QLabel("<b>IGDB</b>  <span style='color:#9ba2b2;'>(Twitch Developer)</span>")
        api_lay.addWidget(igdb_lbl)
        form3 = QFormLayout()
        form3.setVerticalSpacing(4)
        form3.setContentsMargins(0, 0, 0, 0)
        self.igdb_id_ed = QLineEdit(keys.get("igdb_client_id", ""))
        self.igdb_sec_ed = QLineEdit(keys.get("igdb_client_secret", ""))
        form3.addRow("Client ID:", self.igdb_id_ed)
        form3.addRow("Client Secret:", _password_row(self, self.igdb_sec_ed))
        api_lay.addLayout(form3)

        igdb_guide_row = QHBoxLayout()
        igdb_guide_row.setContentsMargins(0, 2, 0, 4)
        igdb_guide_row.setSpacing(8)
        self.igdb_guide_btn = QPushButton(t("meta_guide_btn"))
        self.igdb_guide_btn.setToolTip(t("meta_guide_tip"))
        self.igdb_guide_btn.setStyleSheet("padding: 4px 12px;")

        def _open_igdb_guide() -> None:
            lang = get_lang()
            candidates = [f"igdb_guide_{lang}.html"] if lang != "it" else []
            candidates.append("igdb_guide.html")
            for base in (self.config.root, os.path.dirname(os.path.abspath(__file__))):
                for fname in candidates:
                    gp = os.path.join(base, "docs", fname)
                    if os.path.isfile(gp):
                        if not QDesktopServices.openUrl(QUrl.fromLocalFile(gp)):
                            import webbrowser
                            webbrowser.open(f"file:///{gp.replace(os.sep, '/')}")
                        return
            QMessageBox.information(self, t("meta_guide_btn"), t("sc_guide_not_found"))

        self.igdb_guide_btn.clicked.connect(_open_igdb_guide)
        igdb_guide_hint = QLabel(t("meta_guide_hint"))
        igdb_guide_hint.setObjectName("MutedHint")
        igdb_guide_row.addWidget(self.igdb_guide_btn)
        igdb_guide_row.addWidget(igdb_guide_hint)
        igdb_guide_row.addStretch(1)
        api_lay.addLayout(igdb_guide_row)

        # ScreenScraper
        ss_lbl = QLabel(f"<b>ScreenScraper.fr</b>  <span style='color:#9ba2b2;'>{t('sc_ss_sub')}</span>")
        api_lay.addWidget(ss_lbl)
        form2 = QFormLayout()
        form2.setVerticalSpacing(4)
        form2.setContentsMargins(0, 0, 0, 0)
        self.ss_user_ed = QLineEdit(keys.get("screenscraper_user", ""))
        self.ss_pass_ed = QLineEdit(keys.get("screenscraper_password", ""))
        form2.addRow(t("sc_user_lbl"), self.ss_user_ed)
        form2.addRow(t("sc_pass_lbl"), _password_row(self, self.ss_pass_ed))
        api_lay.addLayout(form2)
        api_lay.addWidget(make_hint(t("sc_ss_hint")))

        # TheGamesDB
        tgdb_lbl = QLabel("<b>TheGamesDB</b>")
        api_lay.addWidget(tgdb_lbl)
        form1 = QFormLayout()
        form1.setVerticalSpacing(4)
        form1.setContentsMargins(0, 0, 0, 0)
        self.tgdb_ed = QLineEdit(keys.get("thegamesdb", ""))
        form1.addRow("API Key:", self.tgdb_ed)
        api_lay.addLayout(form1)
        api_lay.addWidget(make_hint(t("sc_tgdb_hint")))

        # SteamGridDB
        sgdb_lbl = QLabel(f"<b>SteamGridDB</b>  <span style='color:#9ba2b2;'>{t('sc_sgdb_sub')}</span>")
        api_lay.addWidget(sgdb_lbl)
        form4 = QFormLayout()
        form4.setVerticalSpacing(4)
        form4.setContentsMargins(0, 0, 0, 0)
        self.sgdb_key_ed = QLineEdit(keys.get("steamgriddb", ""))
        form4.addRow("API Key:", _password_row(self, self.sgdb_key_ed))
        api_lay.addLayout(form4)
        api_lay.addWidget(make_hint(t("sc_sgdb_hint")))

        class _ConfirmSubDialog(QDialog):
            def __init__(sub_self, parent_w, check_fn):
                super().__init__(parent_w)
                sub_self._check_fn = check_fn

            def reject(sub_self) -> None:
                if sub_self._check_fn():
                    super().reject()

        self._api_dlg = _ConfirmSubDialog(self.window(), lambda: self._confirm_close_subdialog())
        self._api_dlg.setWindowTitle(t("api_keys_title"))
        self._api_dlg.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
        self._api_dlg.setAttribute(Qt.WA_TranslucentBackground, True)
        self._api_dlg.setWindowModality(Qt.WindowModal)
        self._api_dlg.setMinimumWidth(740)
        api_outer = QVBoxLayout(self._api_dlg)
        api_outer.setContentsMargins(0, 0, 0, 0)
        api_card = QFrame(self._api_dlg)
        api_card.setObjectName("FramelessCard")
        api_card.setStyleSheet(
            "QFrame#FramelessCard { background-color: #16181e; border: 1px solid #353b4a; border-radius: 9px; }"
        )
        api_outer.addWidget(api_card)
        api_dlg_lay = QVBoxLayout(api_card)
        api_dlg_lay.setContentsMargins(16, 14, 16, 14)
        api_dlg_lay.setSpacing(10)
        api_dlg_lay.addWidget(self.api_section, 1)
        api_btn_row = QHBoxLayout()
        api_btn_row.addStretch(1)
        self._api_save_btn = QPushButton(t("btn_save"))
        self._api_save_btn.setObjectName("AccentButton")
        self._api_save_btn.setStyleSheet(
            "QPushButton#AccentButton:disabled { background-color: #1f232c; color: #5c6375; border: 1px solid #2b303c; }"
        )
        self._api_save_btn.setEnabled(False)
        self._api_save_btn.clicked.connect(self.save_to_config)
        api_close_btn = QPushButton(t("btn_close"))
        api_close_btn.clicked.connect(self._api_dlg.reject)
        api_btn_row.addWidget(self._api_save_btn)
        api_btn_row.addWidget(api_close_btn)
        api_dlg_lay.addLayout(api_btn_row)

        def _open_api_dialog() -> None:
            self._update_dirty_state()
            self._api_dlg.adjustSize()
            scr = self.window().screen() or self.screen()
            if scr is not None:
                ag = scr.availableGeometry()
                self._api_dlg.resize(
                    min(max(740, self._api_dlg.sizeHint().width()), ag.width() - 60),
                    min(self._api_dlg.sizeHint().height(), ag.height() - 60),
                )
            self._api_dlg.exec()

        self.api_toggle_btn.clicked.connect(_open_api_dialog)

        # --- 3. Matrice Fonti Metadati per Campo (finestra separata) ---
        adv_hdr_row = QHBoxLayout()
        adv_hdr_row.setSpacing(10)
        self.adv_toggle_btn = QPushButton(t("adv_settings_btn"))
        self.adv_toggle_btn.setCursor(Qt.PointingHandCursor)
        self.adv_toggle_btn.setToolTip(t("adv_settings_hint"))
        adv_hdr_hint = make_hint(t("adv_settings_hint"))
        adv_hdr_row.addWidget(self.adv_toggle_btn)
        adv_hdr_row.addWidget(adv_hdr_hint, 1)
        lay.addLayout(adv_hdr_row)

        self.adv_section = QWidget()
        adv_lay = QVBoxLayout(self.adv_section)
        adv_lay.setContentsMargins(0, 4, 0, 4)
        adv_lay.setSpacing(8)
        adv_lay.addWidget(make_section_title(t("meta_sources_title")))

        self._global_draft: dict = json.loads(json.dumps(saved_fields)) if saved_fields else {}
        raw_by_plat = config.get("metadata_fields_by_platform", {}) or {}
        self._per_plat_draft: dict[str, dict] = json.loads(json.dumps(raw_by_plat))

        scope_row = QHBoxLayout()
        scope_row.setSpacing(10)
        scope_lbl = QLabel(t("sc_plat_lbl"))
        self.plat_scope_cb = QComboBox()
        self.plat_scope_cb.setMinimumWidth(180)
        self.plat_scope_cb.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)

        db_tmp: Optional[Database] = None
        try:
            db_ref = self._db
            if db_ref is None and getattr(self.config, "root", ""):
                db_tmp = Database(self.config.root)
                db_ref = db_tmp
            if db_ref is not None:
                for p in db_ref.list_platforms():
                    if "parent_id" in p.keys() and p["parent_id"]:
                        continue
                    self.plat_scope_cb.addItem(p["name"], str(p["id"]))
                if default_platform_id is not None:
                    root_pid = default_platform_id
                    seen_pids: set[int] = set()
                    while root_pid not in seen_pids:
                        seen_pids.add(root_pid)
                        cur_p = db_ref.get_platform(root_pid)
                        if cur_p and "parent_id" in cur_p.keys() and cur_p["parent_id"]:
                            root_pid = int(cur_p["parent_id"])
                        else:
                            break
                    p_idx = self.plat_scope_cb.findData(str(root_pid))
                    if p_idx >= 0:
                        self.plat_scope_cb.setCurrentIndex(p_idx)
        finally:
            if db_tmp is not None:
                db_tmp.close()

        self.plat_scope_cb.setEnabled(self.plat_scope_cb.count() > 0)
        scope_row.addWidget(scope_lbl)
        scope_row.addWidget(self.plat_scope_cb, 1)
        adv_lay.addLayout(scope_row)

        self._active_plat_key = str(self.plat_scope_cb.currentData() or "")
        from scraper import get_platform_default_fields
        for i in range(self.plat_scope_cb.count()):
            pkey = str(self.plat_scope_cb.itemData(i) or "")
            pname = self.plat_scope_cb.itemText(i)
            if pkey and not self._per_plat_draft.get(pkey):
                self._per_plat_draft[pkey] = get_platform_default_fields(pname)

        ctrl_row = QHBoxLayout()
        ctrl_row.setSpacing(6)
        self.global_src_cb = _SourceMultiCombo(["libretro", "igdb", "screenscraper"], self)
        apply_all_btn = QPushButton(t("sc_apply"))
        ctrl_row.addWidget(self.global_src_cb, 1)
        ctrl_row.addWidget(apply_all_btn)
        adv_lay.addLayout(ctrl_row)

        ctrl_row2 = QHBoxLayout()
        ctrl_row2.setSpacing(6)
        select_all_btn = QPushButton(t("sc_select_all"))
        deselect_all_btn = QPushButton(t("sc_deselect_all"))
        self.reset_defaults_btn = QPushButton(t("sc_reset_order"))
        self.reset_defaults_btn.setToolTip(t("sc_reset_order_tip"))
        ctrl_row2.addWidget(select_all_btn)
        ctrl_row2.addWidget(deselect_all_btn)
        ctrl_row2.addWidget(self.reset_defaults_btn)
        ctrl_row2.addStretch(1)
        adv_lay.addLayout(ctrl_row2)

        matrix_frame = QFrame()
        matrix_frame.setStyleSheet(
            "QFrame#MatrixBox { background-color: #1b1e25; border: 1px solid #2b303c; border-radius: 6px; }"
        )
        matrix_frame.setObjectName("MatrixBox")
        matrix_lay = QGridLayout(matrix_frame)
        matrix_lay.setContentsMargins(12, 10, 12, 10)
        matrix_lay.setVerticalSpacing(6)
        matrix_lay.setHorizontalSpacing(10)

        self._field_controls: dict[str, tuple[QCheckBox, _SourceMultiCombo]] = {}
        self.extra_shots_cb = QComboBox(matrix_frame)
        self.extra_shots_cb.addItem(t("meta_extra_shots_0"), 0)
        for n_ex in (1, 2, 3):
            self.extra_shots_cb.addItem(t("meta_extra_shots_n", n=n_ex), n_ex)
        self.extra_shots_cb.setToolTip(t("meta_extra_shots_tip"))
        self.extra_shots_cb.setMinimumWidth(96)

        self.video_mode_cb = QComboBox(matrix_frame)
        self.video_mode_cb.addItem(t("meta_video_stream"), "stream")
        self.video_mode_cb.addItem(t("meta_video_download"), "download")
        self.video_mode_cb.addItem(t("meta_video_both"), "both")
        self.video_mode_cb.setMinimumWidth(175)
        self.video_mode_cb.setToolTip(t("meta_video_hint"))
        cur_vm = str(config.get("video_mode", "stream") or "stream").lower()

        def _default_video_for_plat_key(pkey: str) -> tuple[bool, str]:
            if self._db is not None and pkey.isdigit():
                pvm = self._db.get_platform_video_mode(int(pkey))
                if pvm == "local":
                    return True, "download"
                if pvm == "off":
                    return False, "stream"
                return True, "stream"
            return (cur_vm != "off"), (cur_vm if cur_vm in ("stream", "download", "both") else "stream")

        active_fields = (
            self._per_plat_draft.get(self._active_plat_key, self._global_draft)
            if self._active_plat_key
            else self._global_draft
        )
        for row_idx, (fkey, flabel, default_srcs) in enumerate(_METADATA_FIELDS):
            f_cfg = active_fields.get(fkey, {})
            if fkey == "video" and not f_cfg:
                enabled, default_vm_val = _default_video_for_plat_key(self._active_plat_key)
            else:
                enabled = f_cfg.get("enabled", False if (fkey == "video" and cur_vm == "off") else True)
                _, default_vm_val = _default_video_for_plat_key(self._active_plat_key)
            active_srcs = f_cfg.get("sources", default_srcs)

            lbl = QLabel(t(flabel))
            lbl.setMinimumWidth(160)
            chk = QCheckBox()
            chk.setChecked(bool(enabled))
            src_combo = _SourceMultiCombo(active_srcs, matrix_frame)

            matrix_lay.addWidget(lbl, row_idx, 0)
            matrix_lay.addWidget(chk, row_idx, 1)
            if fkey == "screenshot":
                ex_val = max(0, min(3, int(f_cfg.get("extra_count", 0) or 0)))
                ex_idx = self.extra_shots_cb.findData(ex_val)
                self.extra_shots_cb.setCurrentIndex(ex_idx if ex_idx >= 0 else 0)
                shot_wrap = QWidget(matrix_frame)
                shot_lay = QHBoxLayout(shot_wrap)
                shot_lay.setContentsMargins(0, 0, 0, 0)
                shot_lay.setSpacing(6)
                shot_lay.addWidget(src_combo, 1)
                shot_lay.addWidget(self.extra_shots_cb, 0)
                matrix_lay.addWidget(shot_wrap, row_idx, 2)
            elif fkey == "video":
                vm_val = str(f_cfg.get("mode") or default_vm_val).lower()
                vm_idx = self.video_mode_cb.findData(vm_val)
                self.video_mode_cb.setCurrentIndex(vm_idx if vm_idx >= 0 else 0)
                src_combo.setEnabled(bool(enabled))
                self.video_mode_cb.setEnabled(bool(enabled))
                vid_wrap = QWidget(matrix_frame)
                vid_wrap_lay = QHBoxLayout(vid_wrap)
                vid_wrap_lay.setContentsMargins(0, 0, 0, 0)
                vid_wrap_lay.setSpacing(6)
                vid_wrap_lay.addWidget(src_combo, 1)
                vid_wrap_lay.addWidget(self.video_mode_cb, 0)
                matrix_lay.addWidget(vid_wrap, row_idx, 2)
            else:
                matrix_lay.addWidget(src_combo, row_idx, 2)
            self._field_controls[fkey] = (chk, src_combo)

        matrix_lay.setColumnStretch(2, 1)
        adv_lay.addWidget(matrix_frame)
        self.video_account_warn = make_hint(t("meta_video_account_warn"))
        self.video_account_warn.setStyleSheet("color: #f58a1f; font-size: 11px;")
        vid_chk_ctrl, vid_src_ctrl = self._field_controls["video"]
        self.video_account_warn.setVisible(vid_chk_ctrl.isChecked())

        def _on_video_chk_toggled(checked: bool) -> None:
            vid_src_ctrl.setEnabled(checked)
            self.video_mode_cb.setEnabled(checked)
            self.video_account_warn.setVisible(checked)

        vid_chk_ctrl.toggled.connect(_on_video_chk_toggled)
        adv_lay.addWidget(self.video_account_warn)

        self._adv_dlg = _ConfirmSubDialog(self.window(), lambda: self._confirm_close_subdialog())
        self._adv_dlg.setWindowTitle(t("adv_settings_title"))
        self._adv_dlg.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
        self._adv_dlg.setAttribute(Qt.WA_TranslucentBackground, True)
        self._adv_dlg.setWindowModality(Qt.WindowModal)
        self._adv_dlg.setMinimumWidth(1000)
        adv_outer = QVBoxLayout(self._adv_dlg)
        adv_outer.setContentsMargins(0, 0, 0, 0)
        adv_card = QFrame(self._adv_dlg)
        adv_card.setObjectName("FramelessCard")
        adv_card.setStyleSheet(
            "QFrame#FramelessCard { background-color: #16181e; border: 1px solid #353b4a; border-radius: 9px; }"
        )
        adv_outer.addWidget(adv_card)
        adv_dlg_lay = QVBoxLayout(adv_card)
        adv_dlg_lay.setContentsMargins(16, 14, 16, 14)
        adv_dlg_lay.setSpacing(10)
        adv_dlg_lay.addWidget(self.adv_section, 1)
        adv_btn_row = QHBoxLayout()
        adv_btn_row.addStretch(1)
        self._adv_save_btn = QPushButton(t("btn_save"))
        self._adv_save_btn.setObjectName("AccentButton")
        self._adv_save_btn.setStyleSheet(
            "QPushButton#AccentButton:disabled { background-color: #1f232c; color: #5c6375; border: 1px solid #2b303c; }"
        )
        self._adv_save_btn.setEnabled(False)
        self._adv_save_btn.clicked.connect(self.save_to_config)
        adv_close_btn = QPushButton(t("btn_close"))
        adv_close_btn.clicked.connect(self._adv_dlg.reject)
        adv_btn_row.addWidget(self._adv_save_btn)
        adv_btn_row.addWidget(adv_close_btn)
        adv_dlg_lay.addLayout(adv_btn_row)

        def _open_adv_dialog() -> None:
            self._update_dirty_state()
            self._adv_dlg.adjustSize()
            scr = self.window().screen() or self.screen()
            if scr is not None:
                ag = scr.availableGeometry()
                self._adv_dlg.resize(
                    min(max(1000, self._adv_dlg.sizeHint().width()), ag.width() - 60),
                    min(self._adv_dlg.sizeHint().height(), ag.height() - 60),
                )
            self._adv_dlg.exec()

        self.adv_toggle_btn.clicked.connect(_open_adv_dialog)

        def _snapshot_matrix() -> None:
            snap = self._collect_matrix_dict()
            if self._active_plat_key:
                self._per_plat_draft[self._active_plat_key] = snap
            else:
                self._global_draft = snap

        def _apply_matrix_from(src_dict: dict, pkey: str = "") -> None:
            for fkey, _flabel, default_srcs in _METADATA_FIELDS:
                chk, combo = self._field_controls[fkey]
                f_cfg = src_dict.get(fkey, {})
                if fkey == "video" and not f_cfg:
                    def_en, def_mode = _default_video_for_plat_key(pkey)
                    chk.setChecked(def_en)
                    vm_idx = self.video_mode_cb.findData(def_mode)
                    if vm_idx >= 0:
                        self.video_mode_cb.setCurrentIndex(vm_idx)
                else:
                    chk.setChecked(bool(f_cfg.get("enabled", True)))
                    if fkey == "video" and f_cfg.get("mode") in ("stream", "download", "both"):
                        vm_idx = self.video_mode_cb.findData(f_cfg.get("mode"))
                        if vm_idx >= 0:
                            self.video_mode_cb.setCurrentIndex(vm_idx)
                combo.set_sources(f_cfg.get("sources", default_srcs))
                if fkey == "screenshot":
                    ex_val = max(0, min(3, int(f_cfg.get("extra_count", 0) or 0)))
                    ex_idx = self.extra_shots_cb.findData(ex_val)
                    self.extra_shots_cb.setCurrentIndex(ex_idx if ex_idx >= 0 else 0)

        def _on_scope_changed() -> None:
            _snapshot_matrix()
            self._active_plat_key = str(self.plat_scope_cb.currentData() or "")
            if self._active_plat_key:
                _apply_matrix_from(self._per_plat_draft.get(self._active_plat_key, self._global_draft), self._active_plat_key)
            else:
                _apply_matrix_from(self._global_draft, "")

        self.plat_scope_cb.currentIndexChanged.connect(lambda _idx: _on_scope_changed())

        def on_apply_all() -> None:
            srcs = self.global_src_cb.selected_sources()
            for _, combo in self._field_controls.values():
                combo.set_sources(srcs)

        def on_reset_defaults() -> None:
            plat_name = self.plat_scope_cb.currentText()
            plat_defaults = get_platform_default_fields(plat_name)
            for fkey, _flabel, default_srcs in _METADATA_FIELDS:
                chk, combo = self._field_controls[fkey]
                f_def = plat_defaults.get(fkey, {})
                chk.setChecked(bool(f_def.get("enabled", True)))
                combo.set_sources(f_def.get("sources", default_srcs))

        apply_all_btn.clicked.connect(on_apply_all)
        select_all_btn.clicked.connect(lambda: [c.setChecked(True) for c, _ in self._field_controls.values()])
        deselect_all_btn.clicked.connect(lambda: [c.setChecked(False) for c, _ in self._field_controls.values()])
        self.reset_defaults_btn.clicked.connect(on_reset_defaults)

        # --- 4. Cancellazione selettiva metadati/media per piattaforma ---
        sel_hdr_row = QHBoxLayout()
        sel_hdr_row.setSpacing(10)
        self.sel_clear_btn = QPushButton(t("sel_clear_btn"))
        self.sel_clear_btn.setCursor(Qt.PointingHandCursor)
        self.sel_clear_btn.setToolTip(t("sel_clear_hint"))
        sel_hdr_hint = make_hint(t("sel_clear_hint"))
        sel_hdr_row.addWidget(self.sel_clear_btn)
        sel_hdr_row.addWidget(sel_hdr_hint, 1)
        lay.addLayout(sel_hdr_row)

        def _open_selective_clear() -> None:
            db_ref = self._db
            db_tmp_local: Optional[Database] = None
            try:
                if db_ref is None and getattr(self.config, "root", ""):
                    db_tmp_local = Database(self.config.root)
                    db_ref = db_tmp_local
                if db_ref is None:
                    return
                cur_pkey = str(self.plat_scope_cb.currentData() or "")
                def_pid = int(cur_pkey) if cur_pkey.isdigit() else None
                dlg = SelectiveMetadataClearDialog(self, db_ref, default_platform_id=def_pid)
                dlg.exec()
                if dlg.cleared_any:
                    p_dlg = self.window()
                    if hasattr(p_dlg, "updated_any"):
                        p_dlg.updated_any = True
            finally:
                if db_tmp_local is not None:
                    db_tmp_local.close()

        self.sel_clear_btn.clicked.connect(_open_selective_clear)
        lay.addStretch(1)

        # Barra inferiore fissa (nessun tasto Salva inline: la lingua si salva subito e le finestre separate hanno il proprio Salva)
        bottom = QHBoxLayout()
        note = QLabel(t("sc_saved_hint"))
        note.setObjectName("MutedHint")
        bottom.addWidget(note, 1)
        self.save_btn: Optional[QPushButton] = None
        self._saved_timer = QTimer(self)
        self._saved_timer.setSingleShot(True)
        if not standalone:
            self.saved_lbl = QLabel("")
            self.saved_lbl.setStyleSheet("color: #f58a1f; font-weight: bold;")
            self._saved_timer.timeout.connect(lambda: self.saved_lbl.setText(""))
            bottom.addWidget(self.saved_lbl)
        outer.addLayout(bottom)

        self._saved_snapshot: dict = self._build_payload()
        self._update_dirty_state()

        # Salvataggio automatico quando si cambia lingua, rilevamento modifiche per il resto
        self._apply_matrix_from_fn = _apply_matrix_from
        self.lang_cb.currentIndexChanged.connect(lambda _i: self._on_lang_changed())
        self.plat_scope_cb.currentIndexChanged.connect(lambda _i: self._update_dirty_state())
        for chk, combo in self._field_controls.values():
            chk.stateChanged.connect(self._update_dirty_state)
            combo.changed.connect(self._update_dirty_state)
        self.extra_shots_cb.currentIndexChanged.connect(lambda _i: self._update_dirty_state())
        self.video_mode_cb.currentIndexChanged.connect(lambda _i: self._update_dirty_state())
        self.video_mode_cb.activated.connect(self._warn_if_platform_video_mismatch)
        apply_all_btn.clicked.connect(self._update_dirty_state)
        select_all_btn.clicked.connect(self._update_dirty_state)
        deselect_all_btn.clicked.connect(self._update_dirty_state)
        self.reset_defaults_btn.clicked.connect(self._update_dirty_state)
        for ed in (self.igdb_id_ed, self.igdb_sec_ed, self.ss_user_ed, self.ss_pass_ed, self.tgdb_ed, self.sgdb_key_ed):
            ed.textChanged.connect(self._update_dirty_state)

    def _collect_matrix_dict(self) -> dict:
        out: dict = {}
        for fkey, (chk, combo) in self._field_controls.items():
            entry: dict = {
                "enabled": chk.isChecked(),
                "sources": combo.selected_sources(),
            }
            if fkey == "screenshot":
                entry["extra_count"] = max(0, min(3, int(self.extra_shots_cb.currentData() or 0)))
            elif fkey == "video":
                entry["mode"] = self.video_mode_cb.currentData() or "stream"
            out[fkey] = entry
        return out

    def _open_edit_platform(self, plat_id: int) -> None:
        if self._db is None:
            return
        plat_row = self._db.get_platform(plat_id)
        if plat_row is None:
            return
        from dialogs.platforms import PlatformDialog

        pdlg = PlatformDialog(self, self._db, plat=plat_row)
        pdlg.exec()

    def _warn_if_platform_video_mismatch(self) -> None:
        if self._db is None or not self._field_controls["video"][0].isChecked():
            return
        pkey = str(self.plat_scope_cb.currentData() or "")
        if not pkey or not pkey.isdigit():
            return
        pid_int = int(pkey)
        plat_vm = self._db.get_platform_video_mode(pid_int)
        scr_vm = self.video_mode_cb.currentData() or "stream"
        msg_txt = ""
        if scr_vm in ("download", "both") and plat_vm == "stream":
            msg_txt = t("vid_mismatch_dl_msg")
        elif scr_vm in ("stream", "both") and plat_vm == "local":
            msg_txt = t("vid_mismatch_st_msg")
        if not msg_txt:
            return
        mb = QMessageBox(self)
        mb.setIcon(QMessageBox.Information)
        mb.setWindowTitle(t("vid_mismatch_title"))
        mb.setText(msg_txt)
        edit_btn = mb.addButton(t("vid_mismatch_edit_plat_btn"), QMessageBox.ActionRole)
        mb.addButton(QMessageBox.Ok)
        mb.setDefaultButton(QMessageBox.Ok)
        mb.exec()
        if mb.clickedButton() is edit_btn:
            self._open_edit_platform(pid_int)

    def _build_payload(self) -> dict:
        global_draft = json.loads(json.dumps(self._global_draft))
        per_plat_draft = json.loads(json.dumps(self._per_plat_draft))
        current_snap = self._collect_matrix_dict()
        key = str(self.plat_scope_cb.currentData() or self._active_plat_key)
        if key:
            per_plat_draft[key] = current_snap
        else:
            global_draft = current_snap
        cur_keys = self.config.get("api_keys", {}) or {}
        return {
            "api_keys": {
                "thegamesdb": self.tgdb_ed.text().strip(),
                "screenscraper_user": self.ss_user_ed.text().strip(),
                "screenscraper_password": self.ss_pass_ed.text().strip(),
                "igdb_client_id": self.igdb_id_ed.text().strip(),
                "igdb_client_secret": self.igdb_sec_ed.text().strip(),
                "steamgriddb": self.sgdb_key_ed.text().strip(),
                "ra_username": cur_keys.get("ra_username", ""),
                "ra_api_key": cur_keys.get("ra_api_key", ""),
            },
            "metadata_scope": "per_platform",
            "metadata_fields": global_draft,
            "metadata_fields_by_platform": per_plat_draft,
            "metadata_language": self.lang_cb.currentData() or "it",
            "video_mode": (self.video_mode_cb.currentData() or "stream") if self._field_controls["video"][0].isChecked() else "off",
        }

    def _on_lang_changed(self) -> None:
        self.save_to_config()
        if hasattr(self, "saved_lbl"):
            self.saved_lbl.setText(t("meta_saved_msg"))
            self._saved_timer.start(2000)

    def _restore_from_snapshot(self) -> None:
        snap = self._saved_snapshot
        k = snap.get("api_keys", {}) or {}
        self.tgdb_ed.setText(k.get("thegamesdb", ""))
        self.ss_user_ed.setText(k.get("screenscraper_user", ""))
        self.ss_pass_ed.setText(k.get("screenscraper_password", ""))
        self.igdb_id_ed.setText(k.get("igdb_client_id", ""))
        self.igdb_sec_ed.setText(k.get("igdb_client_secret", ""))
        self.sgdb_key_ed.setText(k.get("steamgriddb", ""))
        self._global_draft = json.loads(json.dumps(snap.get("metadata_fields", {}) or {}))
        self._per_plat_draft = json.loads(json.dumps(snap.get("metadata_fields_by_platform", {}) or {}))
        pkey = str(self.plat_scope_cb.currentData() or self._active_plat_key or "")
        src = self._per_plat_draft.get(pkey, self._global_draft) if pkey else self._global_draft
        self._apply_matrix_from_fn(src, pkey)
        self._update_dirty_state()

    def _confirm_close_subdialog(self) -> bool:
        if self._build_payload() == self._saved_snapshot:
            return True
        mb = QMessageBox(self.window())
        mb.setIcon(QMessageBox.Question)
        mb.setWindowTitle(t("unsaved_changes_title"))
        mb.setText(t("unsaved_changes_msg"))
        save_b = mb.addButton(t("btn_save"), QMessageBox.AcceptRole)
        disc_b = mb.addButton(t("btn_discard"), QMessageBox.DestructiveRole)
        mb.addButton(t("btn_cancel_short"), QMessageBox.RejectRole)
        mb.setDefaultButton(save_b)
        mb.exec()
        clicked = mb.clickedButton()
        if clicked is save_b:
            self.save_to_config()
            return True
        if clicked is disc_b:
            self._restore_from_snapshot()
            return True
        return False

    def _update_dirty_state(self) -> None:
        dirty = self._build_payload() != self._saved_snapshot
        if self.save_btn is not None:
            self.save_btn.setEnabled(dirty)
        if hasattr(self, "_api_save_btn") and self._api_save_btn is not None:
            self._api_save_btn.setEnabled(dirty)
        if hasattr(self, "_adv_save_btn") and self._adv_save_btn is not None:
            self._adv_save_btn.setEnabled(dirty)

    def save_to_config(self) -> None:
        payload = self._build_payload()
        self._global_draft = json.loads(json.dumps(payload["metadata_fields"]))
        self._per_plat_draft = json.loads(json.dumps(payload["metadata_fields_by_platform"]))
        for k, v in payload.items():
            self.config.data[k] = v
        self.config.save()
        self._saved_snapshot = json.loads(json.dumps(payload))
        self._update_dirty_state()

    def _save_inline(self) -> None:
        self.save_to_config()
        if hasattr(self, "saved_lbl"):
            self.saved_lbl.setText(t("sc_saved_toast"))
            self._saved_timer.start(1000)


# --------------------------------------------------------------------------
# Scraping Batch + Tab Impostazione Metadati
# --------------------------------------------------------------------------

class ScrapeBatchDialog(QDialog):
    def __init__(
        self,
        parent: QWidget,
        db: Database,
        default_platform_id: Optional[int] = None,
        config: Optional[Config] = None,
        initial_tab: int = 0,
    ):
        super().__init__(parent)
        self.db = db
        self.config = config or Config(db.root)
        self.config.load()
        self.worker: Optional[BatchScrapeWorker] = None
        self.updated_any = False
        self.continued_in_background = False
        self._missing_report: Optional[dict] = None
        self._start_ts: float = 0.0
        self.setWindowTitle(t("sc_dlg_title"))
        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setMouseTracking(True)
        self.setMinimumSize(720, 520)
        scr = self.screen()
        if scr is not None:
            ag = scr.availableGeometry()
            self.resize(min(1260, max(760, ag.width() - 80)), min(820, max(540, ag.height() - 80)))
        else:
            self.resize(1260, 820)
        self._drag_pos = None

        outer_lay = QVBoxLayout(self)
        outer_lay.setContentsMargins(5, 5, 5, 5)
        self._card = QFrame(self)
        self._card.setObjectName("FramelessCard")
        self._card.setMouseTracking(True)
        self._card.installEventFilter(self)
        self._card.setStyleSheet(
            "QFrame#FramelessCard { background-color: #16181e; border: 1px solid #353b4a; border-radius: 9px; }"
        )
        outer_lay.addWidget(self._card)

        root_lay = QVBoxLayout(self._card)
        root_lay.setContentsMargins(12, 12, 12, 12)
        self.tabs = QTabWidget()
        self._max_btn = QPushButton("□")
        self._max_btn.setFixedSize(26, 22)
        self._max_btn.setCursor(Qt.PointingHandCursor)
        self._max_btn.setToolTip(t("sc_maximize_tip"))
        self._max_btn.setStyleSheet(
            "QPushButton { background: transparent; border: 1px solid #353b4a; border-radius: 4px; color: #c7cdd9; font-size: 12px; padding: 0; }"
            "QPushButton:hover { background: #262b38; color: #ffffff; }"
        )
        self._max_btn.clicked.connect(self._toggle_maximize)
        self.tabs.setCornerWidget(self._max_btn, Qt.TopRightCorner)
        root_lay.addWidget(self.tabs, 1)

        # --- Tab 1: Scarica Metadati ---
        tab_dl = QWidget()
        lay = QVBoxLayout(tab_dl)
        form = QFormLayout()

        self.plat_cb = QComboBox()
        self.plat_cb.addItem(t("all_platforms"), None)
        all_plats = db.list_platforms()
        plat_by_id = {p["id"]: p for p in all_plats}
        children_map: dict[int, list[int]] = {}
        for p in all_plats:
            pid_up = p["parent_id"] if "parent_id" in p.keys() else None
            if pid_up:
                children_map.setdefault(pid_up, []).append(p["id"])

        def _family_count(root_id: int) -> int:
            tot = 0
            q = [root_id]
            seen: set[int] = set()
            while q:
                cid = q.pop(0)
                if cid in seen or cid not in plat_by_id:
                    continue
                seen.add(cid)
                tot += int(plat_by_id[cid]["game_count"] or 0)
                q.extend(children_map.get(cid, []))
            return tot

        for p in all_plats:
            if "parent_id" in p.keys() and p["parent_id"]:
                continue
            self.plat_cb.addItem(f"{p['name']} ({_family_count(p['id'])})", p["id"])
        if default_platform_id is not None:
            root_sel = default_platform_id
            while root_sel in plat_by_id and ("parent_id" in plat_by_id[root_sel].keys()) and plat_by_id[root_sel]["parent_id"]:
                root_sel = plat_by_id[root_sel]["parent_id"]
            idx = self.plat_cb.findData(root_sel)
            if idx >= 0:
                self.plat_cb.setCurrentIndex(idx)

        only_row = QWidget()
        only_lay = QHBoxLayout(only_row)
        only_lay.setContentsMargins(0, 0, 0, 0)
        only_lay.setSpacing(8)
        self.only_missing_chk = QCheckBox(t("sc_only_missing"))
        self.only_missing_chk.setChecked(True)
        self.only_missing_chk.setStyleSheet(
            "QCheckBox:disabled { color: #4b5162; } "
            "QCheckBox::indicator:disabled { background-color: #191c24; border: 1px solid #2b303c; }"
        )
        only_hint = QLabel(t("sc_only_missing_note"))
        only_hint.setObjectName("MutedHint")
        only_hint.setStyleSheet("QLabel:disabled { color: #3f4554; }")
        only_hint.setWordWrap(True)
        only_lay.addWidget(self.only_missing_chk)
        only_lay.addWidget(only_hint, 1)

        self.clear_before_chk = QCheckBox(t("sc_wipe_before"))
        self.clear_before_chk.setChecked(False)
        self.clear_before_chk.toggled.connect(
            lambda checked: (
                self.only_missing_chk.setEnabled(not checked),
                only_hint.setEnabled(not checked),
            )
        )

        form.addRow(t("sc_plat_lbl"), self.plat_cb)
        form.addRow("", only_row)
        form.addRow("", self.clear_before_chk)
        lay.addLayout(form)

        self.pbar = QProgressBar()
        self.pbar.setValue(0)
        lay.addWidget(self.pbar)
        self.eta_lbl = QLabel("")
        self.eta_lbl.setStyleSheet("color: #9aa4b8; font-size: 12px;")
        lay.addWidget(self.eta_lbl)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setStyleSheet("font-size: 12px;")
        self._log_html_lines: list[str] = []
        lay.addWidget(self.log, 1)

        btns = QHBoxLayout()
        self.start_btn = QPushButton(t("sc_start_dl"))
        self.start_btn.setObjectName("AccentButton")
        self.start_btn.clicked.connect(self._start)
        self.stop_btn = QPushButton(t("sc_stop_dl"))
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self._stop)
        self.export_btn = QPushButton(t("scrape_export_missing_btn"))
        self.export_btn.setEnabled(False)
        self.export_btn.setVisible(False)
        self.export_btn.clicked.connect(self._export_missing_report)
        btns.addWidget(self.start_btn)
        btns.addWidget(self.stop_btn)
        btns.addWidget(self.export_btn)
        btns.addStretch(1)
        lay.addLayout(btns)

        self.tabs.addTab(tab_dl, t("meta_tab_dl"))

        # --- Tab 2: Impostazioni Metadati ---
        self.settings_w = MetadataSettingsWidget(
            self.config,
            self,
            standalone=False,
            db=self.db,
            default_platform_id=default_platform_id,
        )
        self.tabs.addTab(self.settings_w, t("meta_tab_settings"))
        self.tabs.setCurrentIndex(initial_tab)

        def _sync_settings_plat() -> None:
            pid_sel = self.plat_cb.currentData()
            target_key = str(pid_sel) if pid_sel is not None else ""
            s_idx = self.settings_w.plat_scope_cb.findData(target_key)
            if s_idx >= 0 and self.settings_w.plat_scope_cb.currentIndex() != s_idx:
                self.settings_w.plat_scope_cb.setCurrentIndex(s_idx)

        self.plat_cb.currentIndexChanged.connect(lambda _i: _sync_settings_plat())

        bottom_bar = QHBoxLayout()
        bottom_bar.addStretch(1)
        self.bg_btn = QPushButton(t("sc_bg_btn"))
        self.bg_btn.setEnabled(False)
        self.bg_btn.clicked.connect(self._continue_in_background)
        self.close_btn = QPushButton(t("dlg_btn_close"))
        self.close_btn.clicked.connect(self.accept)
        bottom_bar.addWidget(self.bg_btn)
        bottom_bar.addWidget(self.close_btn)
        bottom_bar.addWidget(QSizeGrip(self), 0, Qt.AlignBottom | Qt.AlignRight)
        root_lay.addLayout(bottom_bar)

    def get_log_lines(self) -> list[str]:
        return list(self._log_html_lines)

    @staticmethod
    def format_log_html(idx: int, total: int, msg: str) -> str:
        prefix_num = f'<span style="color:#9aa4b8;">[{idx}/{total}]</span>'
        if msg.startswith("LOGJSON:"):
            try:
                data = json.loads(msg[8:])
            except Exception:
                data = None
            if isinstance(data, dict):
                title = html.escape(str(data.get("title") or ""))
                shots = int(data.get("screenshots", 0) or 0)
                v_mode = str(data.get("video_mode") or "off")
                items: list[tuple[str, bool]] = [
                    (t("mf_boxart"), bool(data.get("boxart"))),
                    (t("mf_logo"), bool(data.get("logo"))),
                    (f"{t('mf_screenshot')} ({shots})", shots > 0),
                ]
                if v_mode != "off":
                    has_vlink = bool(data.get("video_link")) if "video_link" in data else (v_mode == "stream" and bool(data.get("video")))
                    has_vdl = bool(data.get("video_downloaded")) if "video_downloaded" in data else (v_mode == "download" and bool(data.get("video")))
                    items.append((t("log_video_link"), has_vlink))
                    items.append((t("log_video_downloaded"), has_vdl))
                items.extend([
                    (t("mf_release_year"), bool(data.get("release_year"))),
                    (t("mf_developer"), bool(data.get("developer"))),
                    (t("mf_publisher"), bool(data.get("publisher"))),
                    (t("mf_genre"), bool(data.get("genre"))),
                    (t("mf_players"), bool(data.get("players"))),
                    (t("mf_description"), bool(data.get("description"))),
                ])
                parts = [
                    f'<span style="color:{"#4ade80" if ok else "#ffffff"};">{html.escape(lbl)}</span>'
                    for lbl, ok in items
                ]
                sep = '<span style="color:#6b7280;">, </span>'
                return (
                    f'{prefix_num} <span style="color:#f3f4f6;font-weight:600;">{title}</span>'
                    f'<span style="color:#9aa4b8;">:</span> {sep.join(parts)}'
                )
        return f'{prefix_num} {html.escape(msg)}'

    @staticmethod
    def _format_eta(elapsed_s: float, done: int, total: int) -> str:
        if done < 3 or total <= done or elapsed_s <= 0:
            return ""
        rem = int((elapsed_s / done) * (total - done))
        if rem >= 3600:
            return f"~{rem // 3600}h {(rem % 3600) // 60}m"
        if rem >= 60:
            return f"~{rem // 60}m {rem % 60}s"
        return f"~{max(1, rem)}s"

    def attach_running_worker(
        self,
        worker: BatchScrapeWorker,
        idx: int = 0,
        total: int = 0,
        last_msg: str = "",
        logs: Optional[list[str]] = None,
        start_ts: float = 0.0,
    ) -> None:
        """Riaggancia un download già avviato in background per seguirlo nella finestra."""
        self.worker = worker
        self.continued_in_background = False
        self._start_ts = start_ts or time.monotonic()
        self.start_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.bg_btn.setEnabled(True)
        self.close_btn.setEnabled(False)
        if total > 0:
            self.pbar.setMaximum(total)
            self.pbar.setValue(idx)
            eta = self._format_eta(time.monotonic() - self._start_ts, idx, total)
            self.eta_lbl.setText(f"{idx} / {total}  •  {t('scrape_eta', eta=eta)}" if eta else f"{idx} / {total}")
        if logs:
            self.log.clear()
            self._log_html_lines = list(logs)
            self.log.appendHtml("<br>".join(logs))
            sb = self.log.verticalScrollBar()
            if sb is not None:
                sb.setValue(sb.maximum())
        elif last_msg:
            line_html = self.format_log_html(idx, total, last_msg)
            self._log_html_lines.append(line_html)
            self.log.appendHtml(line_html)
        worker.progress.connect(self._on_progress)
        worker.completed.connect(self._on_completed)

    def _toggle_maximize(self) -> None:
        if self.isMaximized():
            self.showNormal()
            self._max_btn.setText("□")
        else:
            self.showMaximized()
            self._max_btn.setText("❐")

    def eventFilter(self, obj, event) -> bool:
        if obj is getattr(self, "_card", None):
            et = event.type()
            if et == event.Type.MouseMove:
                gpos = event.globalPosition().toPoint()
                lpos = self.mapFromGlobal(gpos)
                edges = self._hit_edges(lpos)
                self._apply_edge_cursor(edges)
            elif et == event.Type.MouseButtonPress and event.button() == Qt.LeftButton:
                gpos = event.globalPosition().toPoint()
                lpos = self.mapFromGlobal(gpos)
                edges = self._hit_edges(lpos)
                wh = self.windowHandle()
                if edges and wh and wh.startSystemResize(edges):
                    return True
        return super().eventFilter(obj, event)

    def _apply_edge_cursor(self, edges: Qt.Edges) -> None:
        if edges in (Qt.LeftEdge | Qt.TopEdge, Qt.RightEdge | Qt.BottomEdge):
            self.setCursor(Qt.SizeFDiagCursor)
        elif edges in (Qt.RightEdge | Qt.TopEdge, Qt.LeftEdge | Qt.BottomEdge):
            self.setCursor(Qt.SizeBDiagCursor)
        elif edges & (Qt.LeftEdge | Qt.RightEdge):
            self.setCursor(Qt.SizeHorCursor)
        elif edges & (Qt.TopEdge | Qt.BottomEdge):
            self.setCursor(Qt.SizeVerCursor)
        else:
            self.unsetCursor()

    def _hit_edges(self, pos) -> Qt.Edges:
        m = 10
        edges = Qt.Edges()
        if pos.x() <= m:
            edges |= Qt.LeftEdge
        elif pos.x() >= self.width() - m:
            edges |= Qt.RightEdge
        if pos.y() <= m:
            edges |= Qt.TopEdge
        elif pos.y() >= self.height() - m:
            edges |= Qt.BottomEdge
        return edges

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            pos = event.position().toPoint()
            edges = self._hit_edges(pos)
            wh = self.windowHandle()
            if edges and wh and wh.startSystemResize(edges):
                event.accept()
                return
            if wh and wh.startSystemMove():
                event.accept()
                return
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._drag_pos is not None and (event.buttons() & Qt.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()
            return
        edges = self._hit_edges(event.position().toPoint())
        self._apply_edge_cursor(edges)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._drag_pos = None
        super().mouseReleaseEvent(event)

    def reject(self) -> None:
        # Impedisce chiusura accidentale con Esc mentre il download è in corso
        if self.worker and self.worker.isRunning():
            return
        super().reject()

    def _start(self) -> None:
        pid = self.plat_cb.currentData()
        if self.clear_before_chk.isChecked():
            mb = QMessageBox(self)
            mb.setIcon(QMessageBox.Warning)
            mb.setWindowTitle(t("scrape_clear_confirm_title"))
            mb.setText(t("scrape_clear_confirm_msg"))
            yes_btn = mb.addButton(t("btn_yes"), QMessageBox.YesRole)
            no_btn = mb.addButton(t("btn_no"), QMessageBox.NoRole)
            mb.setDefaultButton(no_btn)
            mb.exec()
            if mb.clickedButton() is not yes_btn:
                return
            cleared = self.db.clear_platform_metadata(pid)
            self.updated_any = True
            self.log.clear()
            self._log_html_lines.clear()
            self.log.appendPlainText(t("sc_cleared_start", cleared=cleared))
        else:
            self.log.clear()
            self._log_html_lines.clear()

        # Salva automaticamente eventuali modifiche fatte nella tab Impostazione Metadati prima di avviare
        self.settings_w.save_to_config()
        scr_vm = str(self.config.get("video_mode", "stream") or "stream").lower()
        if scr_vm in ("stream", "download", "both"):
            check_pids = [pid] if pid is not None else [p["id"] for p in self.db.list_platforms() if not p["parent_id"]]
            mismatched_pid: Optional[int] = None
            confirm_txt = ""
            if scr_vm in ("download", "both"):
                for p_id in check_pids:
                    if self.db.get_platform_video_mode(p_id) == "stream":
                        mismatched_pid = p_id
                        confirm_txt = t("vid_mismatch_dl_confirm")
                        break
            if not confirm_txt and scr_vm in ("stream", "both"):
                for p_id in check_pids:
                    if self.db.get_platform_video_mode(p_id) == "local":
                        mismatched_pid = p_id
                        confirm_txt = t("vid_mismatch_st_confirm")
                        break
            if confirm_txt and mismatched_pid is not None:
                mb = QMessageBox(self)
                mb.setIcon(QMessageBox.Question)
                mb.setWindowTitle(t("vid_mismatch_confirm_title"))
                mb.setText(confirm_txt)
                yes_btn = mb.addButton(t("btn_yes"), QMessageBox.YesRole)
                edit_btn = mb.addButton(t("vid_mismatch_edit_plat_btn"), QMessageBox.ActionRole)
                no_btn = mb.addButton(t("btn_no"), QMessageBox.NoRole)
                mb.setDefaultButton(yes_btn)
                mb.exec()
                clicked = mb.clickedButton()
                if clicked is edit_btn:
                    plat_row = self.db.get_platform(mismatched_pid)
                    if plat_row is not None:
                        from dialogs.platforms import PlatformDialog

                        pdlg = PlatformDialog(self, self.db, plat=plat_row)
                        pdlg.exec()
                    return
                if clicked is not yes_btn:
                    return
        self._missing_report = None
        self.export_btn.setEnabled(False)
        self.export_btn.setVisible(False)
        self._start_ts = time.monotonic()
        self.eta_lbl.setText(t("sc_init_log"))
        self.pbar.setRange(0, 0)
        init_html = f'<span style="color:#9aa4b8;">{html.escape(t("sc_init_log"))}</span>'
        self._log_html_lines.append(init_html)
        self.log.appendHtml(init_html)
        self.start_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.bg_btn.setEnabled(True)
        self.close_btn.setEnabled(False)

        self.worker = BatchScrapeWorker(self.db.root, pid, self.only_missing_chk.isChecked())
        self.worker.progress.connect(self._on_progress)
        self.worker.completed.connect(self._on_completed)
        self.worker.start()

    def _continue_in_background(self) -> None:
        if not self.worker or not self.worker.isRunning():
            self.accept()
            return
        try:
            self.worker.progress.disconnect(self._on_progress)
        except (TypeError, RuntimeError):
            pass
        try:
            self.worker.completed.disconnect(self._on_completed)
        except (TypeError, RuntimeError):
            pass
        self.continued_in_background = True
        self.accept()

    def _stop(self) -> None:
        if self.worker:
            self.worker.stop()
            self.stop_btn.setEnabled(False)
            self.log.appendPlainText(t("sc_stop_requested"))

    def _on_progress(self, idx: int, total: int, msg: str) -> None:
        if total <= 0:
            self.pbar.setRange(0, 0)
            self.eta_lbl.setText(msg)
            line_html = f'<span style="color:#9aa4b8;">{html.escape(msg)}</span>'
            self._log_html_lines.append(line_html)
            self.log.appendHtml(line_html)
            return
        self.pbar.setRange(0, total)
        self.pbar.setValue(idx)
        eta = self._format_eta(time.monotonic() - self._start_ts, idx, total) if self._start_ts else ""
        self.eta_lbl.setText(f"{idx} / {total}  •  {t('scrape_eta', eta=eta)}" if eta else f"{idx} / {total}")
        if idx == 0:
            line_html = f'<span style="color:#f58a1f;">{html.escape(msg)}</span>'
        else:
            line_html = self.format_log_html(idx, total, msg)
        self._log_html_lines.append(line_html)
        self.log.appendHtml(line_html)

    def _on_completed(self, stats: dict) -> None:
        if self.pbar.maximum() == 0:
            self.pbar.setRange(0, 1)
            self.pbar.setValue(1)
        self.start_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        self.bg_btn.setEnabled(False)
        self.close_btn.setEnabled(True)
        self.eta_lbl.setText("")
        if stats.get("updated", 0) > 0 or stats.get("new_metadata", 0) > 0:
            self.updated_any = True
        new_cnt = int(stats.get("new_metadata", 0) or 0)
        summary_line = f'<br><span style="color:#4ade80;font-weight:600;">{html.escape(t("scrape_new_metadata_found", count=new_cnt))}</span>'
        self._log_html_lines.append(summary_line)
        self.log.appendHtml(summary_line)

        m_counts = stats.get("missing_counts") or {}
        m_items = stats.get("missing_items") or []
        if m_items:
            self._missing_report = {"counts": m_counts, "items": m_items}
            self.export_btn.setVisible(True)
            self.export_btn.setEnabled(True)
            hdr_html = f'<br><span style="color:#e5e7eb;font-weight:600;">{html.escape(t("scrape_summary_header"))}</span>'
            self._log_html_lines.append(hdr_html)
            self.log.appendHtml(hdr_html)
            for fk in ("boxart", "logo", "screenshot", "video_link", "video_downloaded", "description", "developer", "publisher", "release_year", "genre", "players"):
                cnt = int(m_counts.get(fk, 0) or 0)
                if cnt > 0:
                    ln = f'<span style="color:#d1d5db;">  • {html.escape(self._missing_field_label(fk))}: {cnt}</span>'
                    self._log_html_lines.append(ln)
                    self.log.appendHtml(ln)
        else:
            self._missing_report = None
            self.export_btn.setVisible(False)
            self.export_btn.setEnabled(False)
            ok_html = f'<br><span style="color:#4ade80;">{html.escape(t("scrape_summary_all_ok"))}</span>'
            self._log_html_lines.append(ok_html)
            self.log.appendHtml(ok_html)

    @staticmethod
    def _missing_field_label(fk: str) -> str:
        if fk == "video_link":
            return t("log_video_link")
        if fk == "video_downloaded":
            return t("log_video_downloaded")
        return t(f"mf_{fk}")

    def _export_missing_report(self) -> None:
        if not self._missing_report:
            return
        path, _ = QFileDialog.getSaveFileName(
            self,
            t("scrape_export_missing_btn"),
            "missing_metadata_report.txt",
            "Text files (*.txt);;CSV files (*.csv)",
        )
        if not path:
            return
        counts = self._missing_report.get("counts") or {}
        items = self._missing_report.get("items") or []
        field_order = ("boxart", "logo", "screenshot", "video_link", "video_downloaded", "description", "developer", "publisher", "release_year", "genre", "players")
        try:
            if path.lower().endswith(".csv"):
                import csv
                with open(path, "w", newline="", encoding="utf-8-sig") as fh:
                    w = csv.writer(fh)
                    w.writerow([t("sc_csv_platform"), t("sc_csv_title"), "ROM", t("sc_csv_missing")])
                    for it in items:
                        miss_lbls = ", ".join(self._missing_field_label(k) for k in it.get("missing", []))
                        w.writerow([it.get("platform", ""), it.get("title", ""), it.get("rom_file", ""), miss_lbls])
            else:
                lines = [t("scrape_summary_header"), ""]
                for fk in field_order:
                    cnt = int(counts.get(fk, 0) or 0)
                    if cnt > 0:
                        lines.append(f"- {self._missing_field_label(fk)}: {cnt}")
                lines.extend(["", t("sc_report_games_hdr", count=len(items)), ""])
                for it in items:
                    miss_lbls = ", ".join(self._missing_field_label(k) for k in it.get("missing", []))
                    lines.append(f"[{it.get('platform', '')}] {it.get('title', '')} ({it.get('rom_file', '')}) -> {miss_lbls}")
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write("\n".join(lines))
        except OSError as exc:
            QMessageBox.warning(self, t("scrape_export_missing_btn"), str(exc))
            return
        QMessageBox.information(self, t("scrape_export_missing_btn"), t("scrape_export_saved", path=path))

    def done(self, r: int) -> None:
        if not self.continued_in_background:
            self._missing_report = None
            self._log_html_lines.clear()
            self.log.clear()
        super().done(r)


