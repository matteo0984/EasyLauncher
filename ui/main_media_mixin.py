"""
ui/main_media_mixin.py - Gestione anteprima, loghi, screenshot, video e traduzione descrizione.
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



class MainMediaMixin:
    def _show_game(self, game_id: Optional[int]) -> None:
        self.current_game_id = game_id
        if game_id is None:
            self._banner_source = None
            self._banner_crop = False
            self._preview_source = None
            self._preview_shots = []
            self._preview_shot_idx = 0
            self._has_game_video = False
            self._showing_video_tab = False
            self._video_eff_local = ""
            self._video_eff_url = ""
            self._video_eff_mode = "off"
            self.banner_lbl.setPixmap(QPixmap())
            self.banner_lbl.setVisible(False)
            self.preview_lbl.setPixmap(QPixmap())
            self.preview_lbl.setVisible(True)
            self.preview_lbl.setText(t("no_game_selected"))
            self._update_shot_nav()
            self._layout_video_preview()
            self.d_title.setText(t("no_game_title"))
            self.play_btn.setEnabled(False)
            self.fav_btn.setEnabled(False)
            self.edit_btn.setEnabled(False)
            self.folder_btn.setEnabled(False)
            if hasattr(self, "reset_stats_btn"):
                self.reset_stats_btn.setEnabled(False)
            for lbl in self._meta_labels.values():
                lbl.setText("—")
            if hasattr(self, "status_detail_cb"):
                self.status_detail_cb.blockSignals(True)
                self.status_detail_cb.setCurrentIndex(0)
                self.status_detail_cb.setEnabled(False)
                self.status_detail_cb.blockSignals(False)
            if hasattr(self, "disc_row_w"):
                self.disc_row_w.setVisible(False)
                self.disc_cb.clear()
            if hasattr(self, "ra_row_w"):
                self.ra_row_w.setVisible(False)
            if hasattr(self, "ra_val_lbl"):
                self.ra_val_lbl.setText("—")
                self.ra_sync_btn.setEnabled(False)
                self.ra_view_btn.setEnabled(False)
            self._showing_translated = False
            self.translate_btn.setText(t("btn_translate"))
            self.translate_btn.setEnabled(False)
            self.d_desc.setText(t("no_desc"))
            self._has_game_video = False
            self._showing_video_tab = False
            if hasattr(self, "video_preview"):
                self.video_preview.stop_and_hide()
            self._schedule_dynamic_blur("")
            return

        g = self.db.get_game(game_id)
        if g is None:
            self._show_game(None)
            return

        plat = self.db.get_platform(g["platform_id"])
        self.d_title.setText(g["title"])
        self.play_btn.setEnabled(True)
        self.fav_btn.setEnabled(True)
        self.edit_btn.setEnabled(True)
        self.folder_btn.setEnabled(True)
        self.fav_btn.setText(t("btn_fav_remove") if g["favorite"] else t("btn_fav"))

        rating_txt = "—"
        if g["rating"]:
            stars = int(round(float(g["rating"])))
            rating_txt = f"{'★' * stars}{'☆' * (5 - stars)}  ({g['rating']:.1f}/5)"

        self._meta_labels["platform"].setText(plat["name"] if plat else "—")
        self._meta_labels["genre"].setText(g["genre"] or "—")
        self._meta_labels["year"].setText(str(g["release_year"]) if g["release_year"] else "—")
        self._meta_labels["developer"].setText(g["developer"] or "—")
        self._meta_labels["publisher"].setText(g["publisher"] or "—")
        self._meta_labels["players"].setText(g["players"] or "—")
        self._meta_labels["rating"].setText(rating_txt)
        plays_n = int(g["play_count"] or 0)
        self._meta_labels["plays"].setText(str(plays_n))
        pt_sec = int(g["play_time"]) if "play_time" in g.keys() and g["play_time"] else 0
        self._meta_labels["play_time"].setText(self._format_play_time(pt_sec))
        if hasattr(self, "reset_stats_btn"):
            self.reset_stats_btn.setEnabled(plays_n > 0 or pt_sec > 0)
        if hasattr(self, "status_detail_cb"):
            st_val = (g["completion_status"] if "completion_status" in g.keys() else "") or ""
            self.status_detail_cb.blockSignals(True)
            st_idx = self.status_detail_cb.findData(st_val)
            self.status_detail_cb.setCurrentIndex(st_idx if st_idx >= 0 else 0)
            self.status_detail_cb.setEnabled(True)
            self.status_detail_cb.blockSignals(False)
        if hasattr(self, "disc_row_w"):
            try:
                discs = json.loads((g["extra_discs"] if "extra_discs" in g.keys() else "[]") or "[]")
            except (ValueError, TypeError):
                discs = []
            self.disc_cb.clear()
            if len(discs) >= 2:
                for d in discs:
                    self.disc_cb.addItem(d.get("label", "Disc"), d.get("path", ""))
                self.disc_row_w.setVisible(True)
            else:
                self.disc_row_w.setVisible(False)
        if hasattr(self, "ra_val_lbl"):
            ra_id = int(g["ra_game_id"] or 0) if "ra_game_id" in g.keys() and g["ra_game_id"] is not None else 0
            ra_tot = int(g["ra_achievements_total"] or 0) if "ra_achievements_total" in g.keys() else 0
            ra_unl = int(g["ra_achievements_unlocked"] or 0) if "ra_achievements_unlocked" in g.keys() else 0
            ra_compatible = (ra_id > 0) or (ra_tot > 0)
            if hasattr(self, "ra_row_w"):
                self.ra_row_w.setVisible(ra_compatible)
            if ra_tot > 0:
                pct = int(round(100 * ra_unl / ra_tot))
                self.ra_val_lbl.setText(f"🏆 {t('ra_progress', unlocked=ra_unl, total=ra_tot, pct=pct)}")
            else:
                self.ra_val_lbl.setText("—")
            self.ra_sync_btn.setEnabled(ra_compatible)
            self.ra_view_btn.setEnabled(ra_compatible and ra_tot > 0)
        desc_txt = (g["description"] or "").strip()
        self._showing_translated = False
        self.translate_btn.setText(t("btn_translate"))
        self.translate_btn.setEnabled(bool(desc_txt) and not _is_text_in_lang(desc_txt, get_lang()))
        self.d_desc.setText(desc_txt or t("no_desc"))

        # Anteprima HD: preferisce lo screenshot, altrimenti la copertina
        def _load_pix_path(rel_or_abs: str) -> Optional[QPixmap]:
            p = self.db.resolve(rel_or_abs) if rel_or_abs else ""
            if p and os.path.isfile(p):
                cand = QPixmap(p)
                if not cand.isNull():
                    return cand
            return None

        self._banner_source = _load_pix_path(g["logo_path"])
        try:
            ox = float(g["logo_offset_x"]) if ("logo_offset_x" in g.keys() and g["logo_offset_x"] is not None) else 0.5
        except (TypeError, ValueError):
            ox = 0.5
        try:
            oy = float(g["logo_offset_y"]) if ("logo_offset_y" in g.keys() and g["logo_offset_y"] is not None) else 0.0
        except (TypeError, ValueError):
            oy = 0.0
        self._banner_offset = (max(0.0, min(1.0, ox)), max(0.0, min(1.0, oy)))
        self._banner_crop = bool(g["logo_crop"]) if ("logo_crop" in g.keys() and g["logo_crop"] is not None) else False
        shots: list[QPixmap] = []
        main_shot = _load_pix_path(g["screenshot_path"])
        if main_shot is not None:
            shots.append(main_shot)
        raw_extra = g["extra_screenshots"] if "extra_screenshots" in g.keys() else "[]"
        try:
            extra_list = json.loads(raw_extra or "[]")
        except ValueError:
            extra_list = []
        for ep in extra_list:
            px = _load_pix_path(ep)
            if px is not None:
                shots.append(px)
        self._preview_shots = shots
        self._preview_shot_idx = 0
        self._preview_source = shots[0] if shots else None
        vid_local = self.db.resolve(g["video_path"]) if "video_path" in g.keys() and g["video_path"] else ""
        vid_url = (g["video_url"] if "video_url" in g.keys() else "") or ""
        plat_vid_mode = self.db.get_platform_video_mode(g["platform_id"])
        if plat_vid_mode == "off":
            eff_local, eff_url, eff_mode = "", "", "off"
        elif plat_vid_mode == "local":
            eff_local, eff_url, eff_mode = vid_local, "", "local"
        else:
            eff_local, eff_url, eff_mode = "", vid_url, "stream"
        self._has_game_video = eff_mode != "off" and bool((eff_local and os.path.isfile(eff_local)) or eff_url)
        self._showing_video_tab = self._has_game_video and not bool(shots)
        self._video_eff_local = eff_local
        self._video_eff_url = eff_url
        self._video_eff_mode = eff_mode
        self._update_preview_pixmap()
        if hasattr(self, "video_preview"):
            if self._has_game_video:
                self.video_preview.schedule_play(eff_local, eff_url, eff_mode, immediate=not bool(shots))
            else:
                self.video_preview.stop_and_hide()

        # Sfondo sfocato dinamico: preferisce screenshot/fanart, altrimenti copertina
        bg_cand = ""
        for rel_p in (g["screenshot_path"], g["boxart_path"]):
            if rel_p:
                cand_abs = self.db.resolve(rel_p)
                if cand_abs and os.path.isfile(cand_abs):
                    bg_cand = cand_abs
                    break
        self._schedule_dynamic_blur(bg_cand)

    def _toggle_or_translate_desc(self) -> None:
        if self.current_game_id is None:
            return
        gid = self.current_game_id
        if gid in self._translated_cache:
            orig, trans = self._translated_cache[gid]
            if self._showing_translated:
                self.d_desc.setText(orig)
                self._showing_translated = False
                self.translate_btn.setText(t("btn_translate"))
            else:
                self.d_desc.setText(trans)
                self._showing_translated = True
                self.translate_btn.setText(t("btn_original"))
            return
        orig = self.d_desc.text().strip()
        if not orig or orig == t("no_desc"):
            return
        self.translate_btn.setEnabled(False)
        self.translate_btn.setText(t("btn_translating"))
        QThreadPool.globalInstance().start(
            _TranslateTask(gid, orig, self._translate_signals, target_lang=get_lang())
        )

    def _on_desc_translated(self, gid: int, orig: str, trans: str) -> None:
        self._translated_cache[gid] = (orig, trans)
        if gid == self.current_game_id:
            self.d_desc.setText(trans)
            self._showing_translated = True
            self.translate_btn.setText(t("btn_original"))
            self.translate_btn.setEnabled(True)

    def _on_desc_translate_failed(self, gid: int, err: str) -> None:
        if gid == self.current_game_id:
            self.translate_btn.setText(t("btn_translate"))
            self.translate_btn.setEnabled(True)
            self.statusBar().showMessage(t("translate_err", err=err), 5000)

    def _clip_pixmap_rounded(self, pix: QPixmap, radius: int, dpr: float) -> QPixmap:
        if radius <= 0 or pix.isNull():
            return pix
        lw = pix.width() / dpr
        lh = pix.height() / dpr
        r_clip = min(float(radius), lw * 0.45, lh * 0.45)
        out = QPixmap(pix.size())
        out.setDevicePixelRatio(dpr)
        out.fill(Qt.transparent)
        p = QPainter(out)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        clip_path = QPainterPath()
        clip_path.addRoundedRect(QRectF(0, 0, lw, lh), r_clip, r_clip)
        p.setClipPath(clip_path)
        p.drawPixmap(0, 0, pix)
        p.end()
        return out

    def _apply_scaled_pixmap(self, lbl: QLabel, src: QPixmap) -> None:
        avail = lbl.size() - QSize(8, 8)
        if avail.width() < 20 or avail.height() < 20:
            return
        dpr = self.devicePixelRatioF() or 1.0
        target = QSize(int(avail.width() * dpr), int(avail.height() * dpr))
        src_w, src_h = src.width(), src.height()
        mode = Qt.FastTransformation if (src_w <= 320 and src_h <= 240 and target.width() > src_w) else Qt.SmoothTransformation
        scaled = src.scaled(target, Qt.KeepAspectRatio, mode)
        scaled.setDevicePixelRatio(dpr)
        radius = getattr(self, "screenshot_radius", int(self.config.get("screenshot_radius", 6)))
        scaled = self._clip_pixmap_rounded(scaled, radius, dpr)
        lbl.setText("")
        lbl.setPixmap(scaled)

    def _open_corner_radius_dialog(self) -> None:
        from PySide6.QtWidgets import QDialog, QDialogButtonBox, QGridLayout, QSpinBox
        orig_cover = int(self.config.get("cover_radius", 6))
        orig_logo = int(self.config.get("logo_radius", 6))
        orig_shot = int(self.config.get("screenshot_radius", 6))

        dlg = QDialog(self)
        dlg.setWindowTitle(t("corner_dlg_title"))
        dlg.setMinimumWidth(440)
        lay = QVBoxLayout(dlg)
        lay.setSpacing(14)

        grid_lay = QGridLayout()
        grid_lay.setHorizontalSpacing(12)
        grid_lay.setVerticalSpacing(10)
        grid_lay.setColumnStretch(1, 1)

        def _make_row(row_idx: int, label_txt: str, init_val: int):
            lbl = QLabel(label_txt)
            sld = QSlider(Qt.Horizontal)
            sld.setRange(0, 28)
            sld.setValue(init_val)
            spn = QSpinBox()
            spn.setRange(0, 28)
            spn.setSuffix(" px")
            spn.setFixedWidth(74)
            spn.setValue(init_val)
            sld.valueChanged.connect(spn.setValue)
            spn.valueChanged.connect(sld.setValue)
            grid_lay.addWidget(lbl, row_idx, 0)
            grid_lay.addWidget(sld, row_idx, 1)
            grid_lay.addWidget(spn, row_idx, 2)
            return sld

        sld_cover = _make_row(0, t("corner_covers_lbl"), orig_cover)
        sld_logo = _make_row(1, t("corner_logo_lbl"), orig_logo)
        sld_shot = _make_row(2, t("corner_shot_lbl"), orig_shot)
        lay.addLayout(grid_lay)

        def _apply_preview() -> None:
            self.delegate.cover_radius = sld_cover.value()
            self.logo_radius = sld_logo.value()
            self.screenshot_radius = sld_shot.value()
            self.grid.viewport().update()
            self._update_preview_pixmap()

        sld_cover.valueChanged.connect(lambda _v: _apply_preview())
        sld_logo.valueChanged.connect(lambda _v: _apply_preview())
        sld_shot.valueChanged.connect(lambda _v: _apply_preview())

        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        if btns.button(QDialogButtonBox.Ok):
            btns.button(QDialogButtonBox.Ok).setText(t("dlg_btn_ok"))
        if btns.button(QDialogButtonBox.Cancel):
            btns.button(QDialogButtonBox.Cancel).setText(t("dlg_btn_close"))
        reset_btn = btns.addButton(t("corner_reset_btn"), QDialogButtonBox.ResetRole)
        reset_btn.clicked.connect(lambda: (sld_cover.setValue(6), sld_logo.setValue(6), sld_shot.setValue(6)))
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        lay.addWidget(btns)

        if dlg.exec() == QDialog.Accepted:
            self.config.data["cover_radius"] = sld_cover.value()
            self.config.data["logo_radius"] = sld_logo.value()
            self.config.data["screenshot_radius"] = sld_shot.value()
            self.config.save()
        else:
            self.delegate.cover_radius = orig_cover
            self.logo_radius = orig_logo
            self.screenshot_radius = orig_shot
            self.grid.viewport().update()
            self._update_preview_pixmap()

    def _toggle_video_mute(self) -> None:
        if not hasattr(self, "video_preview"):
            return
        self.video_preview.toggle_mute()
        muted = self.video_preview.is_muted()
        self.video_mute_btn.setSymbol("mute" if muted else "unmute")
        self.video_mute_btn.setToolTip(t("video_unmute_tip") if muted else t("video_mute_tip"))

    def _on_video_playing_changed(self, playing: bool) -> None:
        if playing:
            self._showing_video_tab = True
            self.preview_lbl.setPixmap(QPixmap())
            self.preview_lbl.setText("")
            self.preview_lbl.update()
            self._update_shot_nav()
        elif not self._showing_video_tab and self.preview_lbl.isVisible() and self._preview_source is not None and not self._preview_source.isNull():
            self.preview_lbl.setText("")
            self._apply_scaled_pixmap(self.preview_lbl, self._preview_source)
            self._update_shot_nav()

    def _on_video_failed(self) -> None:
        if self._showing_video_tab and self._preview_shots:
            self._select_media_tab(video=False)

    def _select_media_tab(self, video: bool) -> None:
        has_vid = bool(getattr(self, "_has_game_video", False))
        if video and has_vid:
            self._showing_video_tab = True
            self._update_preview_pixmap()
            if hasattr(self, "video_preview"):
                self.video_preview.schedule_play(
                    self._video_eff_local, self._video_eff_url, self._video_eff_mode, immediate=True
                )
        else:
            self._showing_video_tab = False
            if hasattr(self, "video_preview"):
                self.video_preview.stop_and_hide()
            if self._preview_shots:
                self._preview_shot_idx = 0
                self._preview_source = self._preview_shots[0]
            self._update_preview_pixmap()

    def _carousel_total(self) -> int:
        return len(self._preview_shots)

    def _layout_video_preview(self) -> None:
        if not hasattr(self, "video_preview"):
            return
        self.video_preview.setGeometry(self.preview_lbl.rect())

    def _step_preview_shot(self, delta: int) -> None:
        total = len(self._preview_shots)
        if total <= 1:
            return
        self._showing_video_tab = False
        if hasattr(self, "video_preview"):
            self.video_preview.stop_and_hide()
        self._preview_shot_idx = (self._preview_shot_idx + delta) % total
        self._preview_source = self._preview_shots[self._preview_shot_idx]
        self._update_preview_pixmap()

    def _update_shot_nav(self) -> None:
        w, h = self.preview_lbl.width(), self.preview_lbl.height()
        has_game = self.current_game_id is not None
        self.shot_add_btn.setVisible(has_game)
        has_vid = bool(getattr(self, "_has_game_video", False)) and has_game
        n_shots = len(self._preview_shots) if has_game else 0

        if hasattr(self, "media_video_btn"):
            vid_active = has_vid and self._showing_video_tab
            self.media_video_btn.setText(t("mf_video"))
            self.media_video_btn.setIcon(self._play_icon_active if vid_active else self._play_icon_idle)
            self.media_video_btn.setVisible(has_vid)
            self.media_video_btn.setChecked(vid_active)

        if hasattr(self, "media_images_btn"):
            cur_img = (self._preview_shot_idx + 1) if n_shots > 0 else 0
            self.media_images_btn.setText(f"{t('media_images_btn')} {cur_img}/{n_shots}")
            self.media_images_btn.setVisible(n_shots > 0)
            self.media_images_btn.setChecked(n_shots > 0 and (not has_vid or not self._showing_video_tab))

        if hasattr(self, "video_mute_btn"):
            self.video_mute_btn.setVisible(has_vid)
            if has_vid and hasattr(self, "video_preview"):
                muted = self.video_preview.is_muted()
                self.video_mute_btn.setSymbol("mute" if muted else "unmute")
                self.video_mute_btn.setToolTip(t("video_unmute_tip") if muted else t("video_mute_tip"))

        can_scroll = has_game and n_shots > 1 and self.preview_lbl.isVisible()
        self.shot_prev_btn.setVisible(can_scroll)
        self.shot_next_btn.setVisible(can_scroll)
        self._layout_video_preview()

    def _open_extra_screenshots_direct(self) -> None:
        if self.current_game_id is None:
            return
        g = self.db.get_game(self.current_game_id)
        if g is None:
            return
        plat = self.db.get_platform(g["platform_id"])
        plat_name = plat["name"] if plat else ""
        shots_dir = os.path.dirname(self.db.media_file(plat, "screenshots", g["rom_file"], ".png")) if plat else ""
        stem = os.path.splitext(g["rom_file"])[0]
        raw_extra = g["extra_screenshots"] if "extra_screenshots" in g.keys() else "[]"
        try:
            extra_list = json.loads(raw_extra or "[]")
        except ValueError:
            extra_list = []
        initial_shots = [
            self.db.resolve(p) for p in extra_list
            if p and os.path.isfile(self.db.resolve(p))
        ]
        dlg = ExtraScreenshotsDialog(
            self,
            self.db,
            g["id"],
            g["title"],
            plat_name,
            shots_dir,
            stem,
            initial_shots,
        )
        if dlg.exec() != ExtraScreenshotsDialog.Accepted:
            return
        extra_stored: list[str] = []
        if shots_dir:
            os.makedirs(shots_dir, exist_ok=True)
            shots_dir_abs = os.path.abspath(shots_dir)
            for idx, src in enumerate(dlg.shots, start=1):
                if not src or not os.path.isfile(src):
                    continue
                src_abs = os.path.abspath(src)
                try:
                    in_shots_dir = os.path.normcase(os.path.commonpath([src_abs, shots_dir_abs])) == os.path.normcase(shots_dir_abs)
                except ValueError:
                    in_shots_dir = False
                if in_shots_dir:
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
        self.db.update_game(g["id"], extra_screenshots=json.dumps(extra_stored))
        self._show_game(g["id"])

    def _apply_banner_pixmap(self) -> None:
        src = self._banner_source
        if src is None or src.isNull():
            return
        avail = self.banner_lbl.size()
        if avail.width() < 20 or avail.height() < 20:
            return
        dpr = self.devicePixelRatioF() or 1.0
        target = QSize(int(avail.width() * dpr), int(avail.height() * dpr))
        src_w, src_h = src.width(), src.height()
        mode = Qt.FastTransformation if (src_w <= 320 and src_h <= 240 and target.width() > src_w) else Qt.SmoothTransformation
        if getattr(self, "_banner_crop", False):
            oy = getattr(self, "_banner_offset", (0.5, 0.0))[1]
            scaled = src.scaledToWidth(target.width(), mode)
            if scaled.height() > target.height():
                crop_y = max(0, int(round((scaled.height() - target.height()) * oy)))
                out = scaled.copy(0, crop_y, target.width(), target.height())
            else:
                out = scaled
        else:
            out = src.scaled(target, Qt.KeepAspectRatio, mode)
        out.setDevicePixelRatio(dpr)
        logo_r = getattr(self, "logo_radius", int(self.config.get("logo_radius", 6)))
        out = self._clip_pixmap_rounded(out, logo_r, dpr)
        self.banner_lbl.setText("")
        self.banner_lbl.setPixmap(out)

    def _rescale_previews(self) -> None:
        if self.banner_lbl.isVisible() and self._banner_source is not None and not self._banner_source.isNull():
            self._apply_banner_pixmap()
        if self.preview_lbl.isVisible() and not getattr(self, "_showing_video_tab", False) and self._preview_source is not None and not self._preview_source.isNull():
            self._apply_scaled_pixmap(self.preview_lbl, self._preview_source)
        self._update_shot_nav()

    def _update_preview_pixmap(self) -> None:
        has_banner = self._banner_source is not None and not self._banner_source.isNull()
        has_shot = (self._preview_source is not None and not self._preview_source.isNull()) or getattr(
            self, "_has_game_video", False
        )
        visibility_changed = (has_banner != self.banner_lbl.isVisible()) or (has_shot != self.preview_lbl.isVisible())

        if has_banner:
            self.banner_lbl.setVisible(True)
            self._apply_banner_pixmap()
        else:
            self.banner_lbl.setPixmap(QPixmap())
            self.banner_lbl.setVisible(False)

        if getattr(self, "_showing_video_tab", False) and getattr(self, "_has_game_video", False):
            self.preview_lbl.setVisible(True)
            self.preview_lbl.setPixmap(QPixmap())
            self.preview_lbl.setText("")
        elif self._preview_source is not None and not self._preview_source.isNull():
            self.preview_lbl.setVisible(True)
            self.preview_lbl.setText("")
            self._apply_scaled_pixmap(self.preview_lbl, self._preview_source)
        elif has_banner:
            self.preview_lbl.setPixmap(QPixmap())
            self.preview_lbl.setVisible(False)
        else:
            self.preview_lbl.setVisible(True)
            self.preview_lbl.setPixmap(QPixmap())
            if self.current_game_id is not None:
                self.preview_lbl.setText(t("no_img_available"))

        cur_pv = self.preview_splitter.sizes()
        collapsed = len(cur_pv) == 2 and (cur_pv[0] < 30 or cur_pv[1] < 30)
        if has_banner and has_shot and (visibility_changed or collapsed):
            pv_saved = self.config.get("window", {}).get("preview_splitter")
            if isinstance(pv_saved, list) and len(pv_saved) == 2 and int(pv_saved[0]) >= 30 and int(pv_saved[1]) >= 30:
                self.preview_splitter.setSizes([int(x) for x in pv_saved])
            elif self.preview_splitter.height() > 120:
                tot = self.preview_splitter.height()
                self.preview_splitter.setSizes([int(tot * 0.42), int(tot * 0.58)])

        self._update_shot_nav()
        if has_banner or has_shot:
            QTimer.singleShot(0, self._rescale_previews)

