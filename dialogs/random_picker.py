"""
dialogs/random_picker.py - Finestra di selezione casuale gioco per piattaforme e generi.
"""
from __future__ import annotations

import random
import re
from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from database import Database
from i18n import t


class RandomGameDialog(QDialog):
    """Finestra modale per scegliere piattaforme e generi e lanciare la selezione casuale."""

    def __init__(self, parent: QWidget, db: Database):
        super().__init__(parent)
        self.db = db
        self.chosen_game_id: Optional[int] = None
        self.chosen_platform_id: Optional[int] = None
        self._updating_lists = False
        self._plat_checks: list[tuple[int, QCheckBox]] = []
        self._genre_checks: list[tuple[str, QCheckBox]] = []

        self.setWindowTitle(t("random_dlg_title"))
        self.resize(740, 540)
        self.setMinimumSize(600, 440)

        # Carica mappa piattaforme -> root_id e tutti i giochi non nascosti in una sola query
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

        self._root_platforms = [p for p in all_plats if p["parent_id"] is None]
        self._plat_counts: dict[int, int] = {int(p["id"]): 0 for p in self._root_platforms}
        # Lista tuple: (game_id, actual_platform_id, root_platform_id, frozenset_of_genres)
        self._games_cache: list[tuple[int, int, int, frozenset[str]]] = []

        rows = self.db._conn().execute(
            "SELECT id, platform_id, genre FROM games WHERE COALESCE(hidden, 0) = 0"
        ).fetchall()
        for r in rows:
            gid = int(r["id"])
            pid = int(r["platform_id"])
            rpid = _root_of(pid)
            raw_g = (r["genre"] or "").strip()
            g_set = frozenset(
                part.strip() for part in re.split(r"[,;/]", raw_g) if part.strip()
            ) if raw_g else frozenset()
            self._games_cache.append((gid, pid, rpid, g_set))
            if rpid in self._plat_counts:
                self._plat_counts[rpid] += 1

        root_lay = QVBoxLayout(self)
        root_lay.setContentsMargins(16, 16, 16, 16)
        root_lay.setSpacing(12)

        cols = QHBoxLayout()
        cols.setSpacing(14)

        scroll_qss = (
            "QScrollArea { border: 1px solid rgba(255, 255, 255, 0.12); "
            "border-radius: 8px; background-color: rgba(17, 19, 24, 0.55); }"
        )
        chk_qss = (
            "QCheckBox { padding: 4px 6px; spacing: 8px; font-size: 13px; border-radius: 4px; }"
            "QCheckBox:hover { background-color: rgba(255, 255, 255, 0.06); }"
        )
        self._chk_qss = chk_qss

        # --- Colonna Sinistra: Piattaforme ---
        plat_col = QVBoxLayout()
        plat_col.setSpacing(6)
        plat_hdr = QHBoxLayout()
        plat_lbl = QLabel(t("random_dlg_platforms"))
        plat_lbl.setStyleSheet("font-weight: 700; font-size: 13px;")
        plat_hdr.addWidget(plat_lbl)
        plat_hdr.addStretch(1)
        btn_plat_all = QPushButton(t("random_select_all"))
        btn_plat_all.setCursor(Qt.PointingHandCursor)
        btn_plat_all.setStyleSheet("QPushButton { padding: 3px 10px; font-size: 12px; }")
        btn_plat_all.clicked.connect(lambda: self._set_all_platforms(True))
        btn_plat_none = QPushButton(t("random_select_none"))
        btn_plat_none.setCursor(Qt.PointingHandCursor)
        btn_plat_none.setStyleSheet("QPushButton { padding: 3px 10px; font-size: 12px; }")
        btn_plat_none.clicked.connect(lambda: self._set_all_platforms(False))
        plat_hdr.addWidget(btn_plat_all)
        plat_hdr.addWidget(btn_plat_none)
        plat_col.addLayout(plat_hdr)

        plat_scroll = QScrollArea()
        plat_scroll.setWidgetResizable(True)
        plat_scroll.setFrameShape(QFrame.NoFrame)
        plat_scroll.setStyleSheet(scroll_qss)
        plat_container = QWidget()
        plat_container.setStyleSheet("background: transparent;")
        plat_list_lay = QVBoxLayout(plat_container)
        plat_list_lay.setContentsMargins(6, 6, 6, 6)
        plat_list_lay.setSpacing(2)

        for p in self._root_platforms:
            pid = int(p["id"])
            cnt = self._plat_counts.get(pid, 0)
            cb = QCheckBox(f"{p['name']} ({cnt})")
            cb.setChecked(True)
            cb.setCursor(Qt.PointingHandCursor)
            cb.setStyleSheet(chk_qss)
            cb.toggled.connect(self._on_platforms_changed)
            plat_list_lay.addWidget(cb)
            self._plat_checks.append((pid, cb))
        plat_list_lay.addStretch(1)

        plat_scroll.setWidget(plat_container)
        plat_col.addWidget(plat_scroll, 1)
        cols.addLayout(plat_col, 1)

        # --- Colonna Destra: Generi ---
        genre_col = QVBoxLayout()
        genre_col.setSpacing(6)
        genre_hdr = QHBoxLayout()
        genre_lbl = QLabel(t("random_dlg_genres"))
        genre_lbl.setStyleSheet("font-weight: 700; font-size: 13px;")
        genre_hdr.addWidget(genre_lbl)
        genre_hdr.addStretch(1)
        btn_gen_all = QPushButton(t("random_select_all_m"))
        btn_gen_all.setCursor(Qt.PointingHandCursor)
        btn_gen_all.setStyleSheet("QPushButton { padding: 3px 10px; font-size: 12px; }")
        btn_gen_all.clicked.connect(lambda: self._set_all_genres(True))
        btn_gen_none = QPushButton(t("random_select_none_m"))
        btn_gen_none.setCursor(Qt.PointingHandCursor)
        btn_gen_none.setStyleSheet("QPushButton { padding: 3px 10px; font-size: 12px; }")
        btn_gen_none.clicked.connect(lambda: self._set_all_genres(False))
        genre_hdr.addWidget(btn_gen_all)
        genre_hdr.addWidget(btn_gen_none)
        genre_col.addLayout(genre_hdr)

        genre_scroll = QScrollArea()
        genre_scroll.setWidgetResizable(True)
        genre_scroll.setFrameShape(QFrame.NoFrame)
        genre_scroll.setStyleSheet(scroll_qss)
        self._genre_container = QWidget()
        self._genre_container.setStyleSheet("background: transparent;")
        self._genre_lay = QVBoxLayout(self._genre_container)
        self._genre_lay.setContentsMargins(6, 6, 6, 6)
        self._genre_lay.setSpacing(2)
        self._genre_lay.addStretch(1)

        genre_scroll.setWidget(self._genre_container)
        genre_col.addWidget(genre_scroll, 1)
        cols.addLayout(genre_col, 1)

        root_lay.addLayout(cols, 1)

        # --- Contatore giochi disponibili ---
        self.count_lbl = QLabel("")
        self.count_lbl.setAlignment(Qt.AlignCenter)
        self.count_lbl.setStyleSheet("color: #c8cfd8; font-size: 13px; font-weight: 600;")
        root_lay.addWidget(self.count_lbl)

        # --- Grande pulsante Dado + Chiudi ---
        bot_lay = QHBoxLayout()
        bot_lay.setSpacing(10)

        self.roll_btn = QPushButton(f"🎲  {t('random_dlg_roll')}")
        self.roll_btn.setCursor(Qt.PointingHandCursor)
        self.roll_btn.setMinimumHeight(52)
        self.roll_btn.setStyleSheet(
            "QPushButton { background-color: #f58a1f; color: #111318; "
            "font-size: 16px; font-weight: 700; border-radius: 10px; padding: 8px 20px; border: none; }"
            "QPushButton:hover { background-color: #ff9c38; }"
            "QPushButton:pressed { background-color: #d97614; }"
            "QPushButton:disabled { background-color: #3a3f4b; color: #7a828e; }"
        )
        self.roll_btn.clicked.connect(self._on_roll)
        bot_lay.addWidget(self.roll_btn, 1)

        close_btn = QPushButton(t("btn_close"))
        close_btn.setCursor(Qt.PointingHandCursor)
        close_btn.setMinimumHeight(52)
        close_btn.setMinimumWidth(100)
        close_btn.clicked.connect(self.reject)
        bot_lay.addWidget(close_btn)

        root_lay.addLayout(bot_lay)

        self._rebuild_genres(initial=True)

    def _selected_platform_ids(self) -> set[int]:
        return {pid for pid, cb in self._plat_checks if cb.isChecked()}

    def _selected_genres(self) -> tuple[set[str], bool]:
        """Ritorna (generi selezionati, all_checked)."""
        sel = {g for g, cb in self._genre_checks if cb.isChecked()}
        total = len(self._genre_checks)
        return sel, (total == 0 or len(sel) == total)

    def _set_all_platforms(self, checked: bool) -> None:
        self._updating_lists = True
        for _pid, cb in self._plat_checks:
            cb.setChecked(checked)
        self._updating_lists = False
        self._rebuild_genres(initial=False)

    def _set_all_genres(self, checked: bool) -> None:
        self._updating_lists = True
        for _g, cb in self._genre_checks:
            cb.setChecked(checked)
        self._updating_lists = False
        self._update_matching_count()

    def _on_platforms_changed(self, _checked: bool) -> None:
        if self._updating_lists:
            return
        self._rebuild_genres(initial=False)

    def _rebuild_genres(self, initial: bool = False) -> None:
        prev_checked, prev_all = self._selected_genres() if not initial else (set(), True)
        sel_pids = self._selected_platform_ids()

        genres_set: set[str] = set()
        for _gid, _pid, rpid, g_set in self._games_cache:
            if rpid in sel_pids:
                genres_set.update(g_set)
        sorted_genres = sorted(genres_set, key=lambda s: s.lower())

        self._updating_lists = True
        while self._genre_lay.count():
            item = self._genre_lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._genre_checks.clear()

        for g in sorted_genres:
            cb = QCheckBox(g)
            cb.setCursor(Qt.PointingHandCursor)
            cb.setStyleSheet(self._chk_qss)
            is_chk = True if (initial or prev_all or g in prev_checked) else False
            cb.setChecked(is_chk)
            cb.toggled.connect(self._update_matching_count)
            self._genre_lay.addWidget(cb)
            self._genre_checks.append((g, cb))
        self._genre_lay.addStretch(1)
        self._updating_lists = False
        self._update_matching_count()

    def _matching_games(self) -> list[tuple[int, int]]:
        sel_pids = self._selected_platform_ids()
        if not sel_pids:
            return []
        sel_genres, all_genres = self._selected_genres()
        if not all_genres and not sel_genres:
            return []
        matches: list[tuple[int, int]] = []
        for gid, pid, rpid, g_set in self._games_cache:
            if rpid not in sel_pids:
                continue
            if all_genres or (g_set & sel_genres):
                matches.append((gid, pid))
        return matches

    def _update_matching_count(self) -> None:
        if self._updating_lists:
            return
        n = len(self._matching_games())
        if n > 0:
            self.count_lbl.setText(t("random_dlg_count", n=n))
            self.count_lbl.setStyleSheet("color: #c8cfd8; font-size: 13px; font-weight: 600;")
            self.roll_btn.setEnabled(True)
        else:
            self.count_lbl.setText(t("random_dlg_empty"))
            self.count_lbl.setStyleSheet("color: #e06c75; font-size: 13px; font-weight: 600;")
            self.roll_btn.setEnabled(False)

    def _on_roll(self) -> None:
        matches = self._matching_games()
        if not matches:
            return
        gid, pid = random.choice(matches)
        self.chosen_game_id = gid
        self.chosen_platform_id = pid
        self.accept()
