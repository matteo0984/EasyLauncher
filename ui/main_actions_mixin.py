"""
ui/main_actions_mixin.py - Azioni utente, avvio giochi, RetroAchievements, scraping e drag-and-drop.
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
)
from dialogs.media_helpers import ask_yes_no
from i18n import LANGUAGES, get_lang, set_lang, t
from launcher import launch_game
from scrapers import RetroAchievementsClient
from ui.theme import _contrast_on_accent, apply_app_theme, apply_window_titlebar, build_qss
from ui.video_preview import VideoPreviewWidget
from ui.widgets import (
    BoxArtDelegate,
    GameListModel,
    PlatformTreeDelegate,
    ROLE_BOXART,
    ROLE_FAVORITE,
    ROLE_GAME_ID,
    ROLE_META,
    ROLE_SECTION,
    ThumbnailCache,
    _BgSectionWidget,
    _CirclePlusButton,
    _FramelessResizeFilter,
    _GripSplitter,
    _PlatformTree,
    _RomDropGrid,
    _TranslateSignals,
    _TranslateTask,
    _UnifiedTitleBar,
    _is_text_in_lang,
    _make_blurred_backdrop,
    _title_section_letter,
    make_star_icon,
    make_white_gamepad_icon,
)



class _RASyncWorker(QThread):
    finished_ra = Signal(int, object, str)

    def __init__(
        self,
        game_id: int,
        username: str,
        api_key: str,
        cache_dir: str,
        platform_name: str,
        title: str,
        rom_abs_path: str,
        known_ra_id: Optional[int],
    ):
        super().__init__()
        self.game_id = game_id
        self.username = username
        self.api_key = api_key
        self.cache_dir = cache_dir
        self.platform_name = platform_name
        self.title = title
        self.rom_abs_path = rom_abs_path
        self.known_ra_id = known_ra_id

    def run(self) -> None:
        try:
            client = RetroAchievementsClient(self.username, self.api_key, cache_dir=self.cache_dir)
            res = client.fetch_game_progress(
                self.platform_name,
                self.title,
                self.rom_abs_path,
                known_ra_id=self.known_ra_id,
            )
            self.finished_ra.emit(self.game_id, res, "")
        except Exception as exc:
            self.finished_ra.emit(self.game_id, None, str(exc))


class MainActionsMixin:
    @staticmethod
    def _format_play_time(seconds: int) -> str:
        if seconds <= 0:
            return "—"
        if seconds < 60:
            return f"{seconds}s"
        if seconds < 3600:
            return f"{seconds // 60}m {seconds % 60:02d}s"
        return f"{seconds // 3600}h {(seconds % 3600) // 60:02d}m"

    def _poll_active_sessions(self) -> None:
        still_running: list[tuple[int, subprocess.Popen, float]] = []
        now = time.monotonic()
        for gid, proc, started in self._active_sessions:
            if proc.poll() is None:
                still_running.append((gid, proc, started))
            else:
                elapsed = max(1, int(now - started))
                self.db.add_play_time(gid, elapsed)
                if gid == self.current_game_id:
                    g = self.db.get_game(gid)
                    pt_sec = int(g["play_time"]) if g and g["play_time"] else elapsed
                    self._meta_labels["play_time"].setText(self._format_play_time(pt_sec))
                    if hasattr(self, "reset_stats_btn"):
                        self.reset_stats_btn.setEnabled(True)
                self.statusBar().showMessage(t("session_ended_status", time=self._format_play_time(elapsed)), 5000)
                bs = getattr(self, "_bigscreen", None)
                if not (bs is not None and bs.isVisible()):
                    self._start_ra_sync(gid, silent=True)
                post_cmd = getattr(self, "_session_post_cmds", {}).pop(id(proc), "")
                if post_cmd:
                    try:
                        subprocess.Popen(
                            post_cmd,
                            shell=True,
                            creationflags=(subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0),
                        )
                    except OSError:
                        pass
        self._active_sessions = still_running
        if not self._active_sessions:
            self._session_timer.stop()

    def _reset_selected_play_stats(self) -> None:
        gid = self.current_game_id
        if gid is None:
            return
        g = self.db.get_game(gid)
        if g is None:
            return
        if not ask_yes_no(
            self,
            t("reset_stats_title"),
            t("reset_stats_msg", title=g["title"]),
            default=QMessageBox.No,
        ):
            return
        self.db.reset_play_stats(gid)
        self._show_game(gid)
        self.statusBar().showMessage(t("reset_stats_done"), 3000)

    def _on_detail_status_changed(self) -> None:
        if self.current_game_id is None:
            return
        val = self.status_detail_cb.currentData() or ""
        self.db.update_game(self.current_game_id, completion_status=val)

    def _sync_selected_ra(self) -> None:
        if self.current_game_id is None:
            return
        self._ra_open_after_sync = None
        self._start_ra_sync(self.current_game_id, silent=False)

    def _start_ra_sync(self, gid: int, silent: bool = False) -> None:
        keys = self.config.get("api_keys", {}) or {}
        ra_user = (keys.get("ra_username") or "").strip()
        ra_key = (keys.get("ra_api_key") or "").strip()
        if not ra_user or not ra_key:
            if not silent:
                QMessageBox.information(self, t("ra_title"), t("ra_not_configured"))
            return
        g = self.db.get_game(gid)
        if g is None:
            return
        plat = self.db.get_platform(g["platform_id"])
        plat_name = plat["name"] if plat else ""
        known_id = g["ra_game_id"] if "ra_game_id" in g.keys() else None
        ra_tot = int(g["ra_achievements_total"] or 0) if "ra_achievements_total" in g.keys() else 0
        if silent and (known_id is None or int(known_id) <= 0) and ra_tot <= 0:
            return
        if self._ra_worker is not None and self._ra_worker.isRunning():
            return
        self._ra_silent = silent
        self.ra_sync_btn.setEnabled(False)
        self._ra_worker = _RASyncWorker(
            gid,
            ra_user,
            ra_key,
            os.path.join(self.db.root, "data"),
            plat_name,
            g["title"],
            self.db.resolve(g["rom_path"]),
            known_id,
        )
        self._ra_worker.finished_ra.connect(self._on_ra_synced)
        self._ra_worker.start()

    def _on_ra_synced(self, gid: int, res: object, err: str) -> None:
        open_gid = getattr(self, "_ra_open_after_sync", None)
        self._ra_open_after_sync = None
        if hasattr(self, "ra_sync_btn"):
            self.ra_sync_btn.setEnabled(self.current_game_id is not None)
        if err:
            if not self._ra_silent:
                QMessageBox.warning(self, t("ra_title"), err)
            return
        if not isinstance(res, dict):
            self.db.update_game(
                gid,
                ra_game_id=0,
                ra_achievements_total=0,
                ra_achievements_unlocked=0,
            )
            if self.current_game_id == gid:
                self._show_game(gid)
            if not self._ra_silent:
                self.statusBar().showMessage(t("ra_not_found"), 4000)
            return
        self._ra_cache[gid] = res
        prev_g = self.db.get_game(gid)
        prev_tot = int(prev_g["ra_achievements_total"] or 0) if prev_g and "ra_achievements_total" in prev_g.keys() else 0
        prev_unl = int(prev_g["ra_achievements_unlocked"] or 0) if prev_g and "ra_achievements_unlocked" in prev_g.keys() else 0
        new_tot = int(res["total"] or 0)
        new_unl = int(res["unlocked"] or 0)
        upd_kwargs = dict(
            ra_game_id=res["ra_game_id"],
            ra_achievements_total=new_tot,
            ra_achievements_unlocked=new_unl,
            ra_last_sync=time.strftime("%Y-%m-%d %H:%M:%S"),
        )
        if new_tot > 0 and new_unl >= new_tot and (prev_unl < new_tot or prev_tot == 0):
            upd_kwargs["completion_status"] = "completed"
        self.db.update_game(gid, **upd_kwargs)
        if self.current_game_id == gid:
            self._show_game(gid)
            if open_gid == gid:
                self._view_selected_ra()

    def _view_selected_ra(self) -> None:
        if self.current_game_id is None:
            return
        gid = self.current_game_id
        cached = self._ra_cache.get(gid)
        if cached is None:
            self._ra_open_after_sync = gid
            self._start_ra_sync(gid, silent=False)
            return
        from dialogs.settings import RetroAchievementsListDialog

        RetroAchievementsListDialog(self, cached, console_mode=False).exec()

    def _launch_selected(self, emulator_override_id: Optional[int] = None, rom_override_path: Optional[str] = None) -> None:
        if isinstance(emulator_override_id, bool):
            emulator_override_id = None
        if self.current_game_id is None:
            return
        gid = self.current_game_id
        if rom_override_path is None and hasattr(self, "disc_row_w") and self.disc_row_w.isVisible():
            rom_override_path = self.disc_cb.currentData() or None
        res = launch_game(self.db, gid, emulator_override_id, rom_override_path=rom_override_path)
        if not res.ok:
            QMessageBox.warning(self, t("launch_failed_title"), res.message)
            return
        if res.process is not None:
            self._active_sessions.append((gid, res.process, time.monotonic()))
            if res.post_launch_cmd:
                if not hasattr(self, "_session_post_cmds"):
                    self._session_post_cmds: dict[int, str] = {}
                self._session_post_cmds[id(res.process)] = res.post_launch_cmd
            if not self._session_timer.isActive():
                self._session_timer.start()
        self.statusBar().showMessage(res.message, 5000)
        self._show_game(gid)
        if hasattr(self, "video_preview"):
            self.video_preview.stop_and_hide()

    def _toggle_favorite(self) -> None:
        if self.current_game_id is None:
            return
        gid = self.current_game_id
        g = self.db.get_game(gid)
        if g is None:
            return
        folders = self.db.list_favorite_folders()
        if not folders:
            if g["favorite"]:
                self.db.remove_game_from_all_favorites(gid)
            else:
                name = ask_new_favorite_folder_name(self)
                if not name:
                    return
                fid = self.db.create_favorite_folder(name)
                self.db.set_game_favorite_folders(gid, [fid])
        else:
            dlg = ChooseFavoriteFolderDialog(self, self.db, gid, g["title"])
            if dlg.exec() != ChooseFavoriteFolderDialog.Accepted:
                return
            self.db.set_game_favorite_folders(gid, dlg.selected_folder_ids)
        if hasattr(self, "fav_tree"):
            self.reload_favorites()
        self.reload_games()

    def _edit_selected(self) -> None:
        if self.current_game_id is None:
            return
        dlg = GameEditDialog(self, self.db, self.current_game_id)
        if dlg.exec() == GameEditDialog.Accepted or getattr(dlg, "metadata_cleared", False):
            self._translated_cache.pop(self.current_game_id, None)
            self.thumb_cache.clear()
            self.reload_games()

    def _hide_selected_game(self) -> None:
        if self.current_game_id is None:
            return
        g = self.db.get_game(self.current_game_id)
        if g:
            self.db.set_game_hidden(self.current_game_id, True)
            self.current_game_id = None
            self.reload_platforms()
            if hasattr(self, "fav_tree"):
                self.reload_favorites()
            self.reload_games()
            QTimer.singleShot(0, self.reload_games)
            self.statusBar().showMessage(t("hidden_game_status", title=g["title"]), 5000)

    def _open_hidden_games(self) -> None:
        dlg = HiddenGamesDialog(self, self.db)
        dlg.exec()
        if dlg.restored_count > 0:
            self.reload_platforms()
            if hasattr(self, "fav_tree"):
                self.reload_favorites()
            self.reload_games()
            QTimer.singleShot(0, self.reload_games)
            self.statusBar().showMessage(t("hidden_restored_status", n=dlg.restored_count), 5000)

    def _remove_selected_game(self) -> None:
        if self.current_game_id is None:
            return
        g = self.db.get_game(self.current_game_id)
        if g and ask_yes_no(
            self, t("del_game_title"), t("del_game_confirm", title=g["title"]), default=QMessageBox.No
        ):
            self.db.delete_games([self.current_game_id])
            self.current_game_id = None
            self.reload_platforms()
            self.reload_games()
            QTimer.singleShot(0, self.reload_games)

    def _open_selected_rom_folder(self) -> None:
        if self.current_game_id is None:
            return
        g = self.db.get_game(self.current_game_id)
        if g:
            self._open_rom_folder(g)

    def _open_rom_folder(self, game: sqlite3.Row) -> None:
        folder = os.path.dirname(self.db.resolve(game["rom_path"]))
        if os.path.isdir(folder):
            os.startfile(folder)

    # ----- Azioni Menu & Piattaforme -----
    def _quick_new_platform(self, parent_id: Optional[int] = None) -> None:
        # I segnali Qt clicked/triggered passano bool (checked=False) come primo argomento
        if isinstance(parent_id, bool):
            parent_id = None
        dlg = PlatformDialog(self, self.db, parent_id=parent_id)
        if dlg.exec() == PlatformDialog.Accepted and dlg.saved_id is not None:
            self.current_platform_id = dlg.saved_id
            plat = self.db.get_platform(dlg.saved_id)
            if plat and plat["rom_dir"]:
                if ask_yes_no(
                    self, t("scan_plat_title"), t("scan_plat_confirm", name=plat["name"])
                ):
                    self.db.scan_platform(dlg.saved_id)
            self.reload_platforms()
            self.reload_games()
            QTimer.singleShot(0, self.reload_games)

    def _edit_platform(self, plat_id: int) -> None:
        plat = self.db.get_platform(plat_id)
        if plat and PlatformDialog(self, self.db, plat).exec() == PlatformDialog.Accepted:
            new_plat = self.db.get_platform(plat_id)
            if new_plat and new_plat["rom_dir"]:
                changed_scan_cfg = (
                    new_plat["rom_dir"] != plat["rom_dir"]
                    or new_plat["extensions"] != plat["extensions"]
                    or new_plat["scan_subdirs"] != plat["scan_subdirs"]
                    or new_plat["keep_structure"] != plat["keep_structure"]
                    or not self.db.list_games(plat_id, include_subplatforms=False)
                )
                if changed_scan_cfg:
                    res = self.db.scan_platform(plat_id)
                    self.statusBar().showMessage(
                        t("plat_scan_delta", name=new_plat["name"], added=res["added"], removed=res["removed"]),
                        5000,
                    )
            self.reload_platforms()
            self.reload_games()
            QTimer.singleShot(0, self.reload_games)

    def _delete_platform(self, plat_id: int) -> None:
        plat = self.db.get_platform(plat_id)
        if plat and ask_yes_no(
            self,
            t("del_plat_title"),
            t("del_plat_confirm", name=plat["name"]),
            default=QMessageBox.No,
        ):
            self.db.delete_platform(plat_id)
            if self.current_platform_id == plat_id:
                self.current_platform_id = None
            self.reload_platforms()
            self.reload_games()
            QTimer.singleShot(0, self.reload_games)

    def _open_platforms(self) -> None:
        dlg = PlatformManagerDialog(self, self.db)
        dlg.platforms_changed.connect(lambda: (self.reload_platforms(), self.reload_games()))
        dlg.exec()
        if dlg.changed:
            self.reload_platforms()
            self.reload_games()
            QTimer.singleShot(0, self.reload_games)

    def _open_emulators(self) -> None:
        EmulatorManagerDialog(self, self.db).exec()

    def _open_retroachievements(self) -> None:
        self.config.load()
        dlg = RetroAchievementsDialog(self, self.db, self.config)
        dlg.exec()
        if dlg.scan_changed and self.current_game_id is not None:
            self._show_game(self.current_game_id)

    def _open_export_android(self) -> None:
        from dialogs.android_export import ExportAndroidDialog

        ExportAndroidDialog(self, self.db).exec()

    def _open_backup_restore(self) -> None:
        dlg = BackupRestoreDialog(self, self.db, self.config)
        dlg.exec()
        if dlg.restored:
            self.thumb_cache.clear()
            self.current_platform_id = self.config.get("last_platform_id")
            lang = self.config.get("ui_language", self.config.get("metadata_language", "en"))
            set_lang(lang)
            for c, act in self._lang_actions.items():
                act.setChecked(c == get_lang())
            self._retranslate_ui()
            self._apply_appearance()
            self._restore_window_state()
            self.reload_platforms()
            self.reload_games()
            QTimer.singleShot(0, self.reload_games)
            self.statusBar().showMessage(t("backup_restored_status"), 5000)


    def _open_batch_scrape(self, plat_id: Optional[int] = None) -> None:
        if isinstance(plat_id, bool):
            plat_id = None
        target = plat_id if isinstance(plat_id, int) else self.current_platform_id
        self.config.load()
        dlg = ScrapeBatchDialog(self, self.db, target, config=self.config, initial_tab=0)

        if self._bg_scrape_worker and self._bg_scrape_worker.isRunning():
            worker = self._bg_scrape_worker
            self._bg_scrape_worker = None
            try:
                worker.progress.disconnect(self._on_bg_scrape_progress)
            except (TypeError, RuntimeError):
                pass
            try:
                worker.completed.disconnect(self._on_bg_scrape_completed)
            except (TypeError, RuntimeError):
                pass
            self.bg_bar_w.setVisible(False)
            self.statusBar().setVisible(False)
            idx, total, msg = self._bg_scrape_last
            dlg.attach_running_worker(worker, idx, total, msg, logs=self._bg_scrape_logs, start_ts=self._bg_scrape_start_ts)

        dlg.exec()
        if getattr(dlg, "continued_in_background", False) and dlg.worker is not None:
            self._bg_scrape_logs = dlg.get_log_lines()
            self._bg_scrape_start_ts = getattr(dlg, "_start_ts", 0.0) or time.monotonic()
            self._attach_bg_scrape(dlg.worker)
        elif dlg.updated_any or (self._bg_scrape_last[0] > 0):
            self._bg_scrape_logs = []
            self.thumb_cache.clear()
            self.reload_games()

    def _attach_bg_scrape(self, worker) -> None:
        self._bg_scrape_worker = worker
        worker.setParent(self)
        worker.progress.connect(self._on_bg_scrape_progress)
        worker.completed.connect(self._on_bg_scrape_completed)
        idx, total, _ = self._bg_scrape_last
        if total > 0:
            self.bg_scrape_pbar.setMaximum(total)
            self.bg_scrape_pbar.setValue(idx)
            self.bg_scrape_lbl.setText(t("bg_scrape_progress", idx=idx, total=total))
        else:
            self.bg_scrape_lbl.setText(t("bg_scrape_starting"))
            self.bg_scrape_pbar.setValue(0)
        self.bg_scrape_stop_btn.setEnabled(True)
        self.bg_bar_w.setVisible(True)
        self.statusBar().setVisible(True)

    def _on_bg_scrape_progress(self, idx: int, total: int, msg: str) -> None:
        self._bg_scrape_last = (idx, total, msg)
        self._bg_scrape_logs.append(ScrapeBatchDialog.format_log_html(idx, total, msg))
        self.bg_scrape_pbar.setMaximum(max(total, 1))
        self.bg_scrape_pbar.setValue(idx)
        eta = ScrapeBatchDialog._format_eta(time.monotonic() - self._bg_scrape_start_ts, idx, total) if self._bg_scrape_start_ts else ""
        self.bg_scrape_lbl.setText(f"{t('bg_scrape_progress', idx=idx, total=total)} ({eta})" if eta else t("bg_scrape_progress", idx=idx, total=total))

    def _stop_bg_scrape(self) -> None:
        if self._bg_scrape_worker and self._bg_scrape_worker.isRunning():
            self._bg_scrape_worker.stop()
            self.bg_scrape_stop_btn.setEnabled(False)
            self.bg_scrape_lbl.setText(t("bg_scrape_stopping"))

    def _on_bg_scrape_completed(self, stats: dict) -> None:
        logs = list(self._bg_scrape_logs)
        idx, total, _ = self._bg_scrape_last
        self._bg_scrape_logs = []
        self._bg_scrape_last = (0, 0, "")
        self.bg_bar_w.setVisible(False)
        self.statusBar().setVisible(False)
        self._bg_scrape_worker = None
        self.thumb_cache.clear()
        self.reload_games()
        self.statusBar().showMessage(
            t("scrape_new_metadata_found", count=int(stats.get("new_metadata", 0) or 0)),
            8000,
        )
        QTimer.singleShot(0, lambda s=dict(stats), i=idx, tot=total, lg=logs: self._show_bg_scrape_summary(s, i, tot, lg))

    def _show_bg_scrape_summary(self, stats: dict, idx: int, total: int, logs: list[str]) -> None:
        if self.isMinimized():
            self.showNormal()
        self.raise_()
        self.activateWindow()
        self.config.load()
        dlg = ScrapeBatchDialog(self, self.db, self.current_platform_id, config=self.config, initial_tab=0)
        dlg.attach_completed_summary(stats, idx=idx, total=total, logs=logs)
        dlg.exec()

    def _open_settings(self) -> None:
        self.config.load()
        dlg = ScrapeBatchDialog(self, self.db, self.current_platform_id, config=self.config, initial_tab=1)
        dlg.exec()
        if dlg.updated_any:
            self.thumb_cache.clear()
            self.reload_games()

    def _scan_platform(self, plat_id: int) -> None:
        res = self.db.scan_platform(plat_id)
        self.reload_platforms()
        self.reload_games()
        self.statusBar().showMessage(
            t("scan_done_status", added=res["added"], removed=res["removed"]), 5000
        )

    def _scan_current_or_all(self) -> None:
        if self.current_platform_id is not None:
            self._scan_platform(self.current_platform_id)
        else:
            self._scan_all_platforms()

    def _open_scan_platforms_dialog(self) -> None:
        from dialogs.platforms import ScanPlatformsDialog
        dlg = ScanPlatformsDialog(self, self.db)
        if dlg.exec() != QDialog.Accepted or not dlg.selected_ids:
            return
        sel_roots = set(dlg.selected_ids)
        all_plats = self.db.list_platforms()
        children_map: dict[int, list[int]] = {}
        for p in all_plats:
            pid_up = p["parent_id"] if "parent_id" in p.keys() else None
            if pid_up:
                children_map.setdefault(int(pid_up), []).append(int(p["id"]))
        to_scan: list[int] = []
        seen: set[int] = set()
        q = list(sel_roots)
        while q:
            cid = q.pop(0)
            if cid in seen:
                continue
            seen.add(cid)
            to_scan.append(cid)
            q.extend(children_map.get(cid, []))
        added, removed = 0, 0
        for pid in to_scan:
            res = self.db.scan_platform(pid)
            added += res["added"]
            removed += res["removed"]
        self.reload_platforms()
        self.reload_games()
        QMessageBox.information(
            self, t("scan_plat_title"), t("scan_all_done", added=added, removed=removed)
        )

    def _scan_all_platforms(self) -> None:
        added, removed = 0, 0
        for p in self.db.list_platforms():
            res = self.db.scan_platform(p["id"])
            added += res["added"]
            removed += res["removed"]
        self.reload_platforms()
        self.reload_games()
        QMessageBox.information(
            self, t("scan_plat_title"), t("scan_all_done", added=added, removed=removed)
        )

    def _add_roms_manually(self) -> None:
        if self.current_platform_id is None:
            QMessageBox.information(
                self, t("select_plat_title"), t("select_plat_first")
            )
            return
        files, _ = QFileDialog.getOpenFileNames(self, t("select_rom_files"), self.db.root)
        if not files:
            return
        added = self.db.add_games(self.current_platform_id, files)
        self.db.link_existing_media(self.current_platform_id)
        self.reload_platforms()
        self.reload_games()
        self.statusBar().showMessage(t("added_games_status", added=added), 4000)

    def _valid_dropped_roms(self, mime_data) -> list[str]:
        if self.current_platform_id is None or mime_data is None or not mime_data.hasUrls():
            return []
        plat = self.db.get_platform(self.current_platform_id)
        if plat is None:
            return []
        exts: set[str] = set()
        for raw_ext in (plat["extensions"] or "").split(","):
            e = raw_ext.strip().lower()
            if e:
                exts.add(e if e.startswith(".") else "." + e)
        valid: list[str] = []
        for url in mime_data.urls():
            if not url.isLocalFile():
                continue
            path = os.path.normpath(url.toLocalFile())
            if not path or not os.path.isfile(path):
                continue
            ext = os.path.splitext(path)[1].lower()
            if not exts or ext in exts:
                valid.append(path)
        return valid

    def _on_roms_dropped(self, files: list[str]) -> None:
        if self.current_platform_id is None or not files:
            return
        plat = self.db.get_platform(self.current_platform_id)
        added = self.db.add_games(self.current_platform_id, files)
        self.db.link_existing_media(self.current_platform_id)
        self.reload_platforms()
        self.reload_games()
        pname = plat["name"] if plat else ""
        self.statusBar().showMessage(t("added_games_to_status", added=added, name=pname), 4000)

    def dragEnterEvent(self, event) -> None:
        if self._valid_dropped_roms(event.mimeData()):
            event.acceptProposedAction()
            self.grid._set_hover(True)
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:
        if self._valid_dropped_roms(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:
        self.grid._set_hover(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:
        self.grid._set_hover(False)
        files = self._valid_dropped_roms(event.mimeData())
        if files:
            self._on_roms_dropped(files)
            event.acceptProposedAction()
        else:
            event.ignore()
