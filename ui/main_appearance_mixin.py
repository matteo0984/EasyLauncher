"""
ui/main_appearance_mixin.py - Tema dinamico, blur, layout, guida, info e modalita' console.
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

from bigscreen import BigScreenWindow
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



class MainAppearanceMixin:
    def _toggle_dynamic_blur(self, checked: bool) -> None:
        self.config.data["bg_dynamic_blur"] = bool(checked)
        self.config.save()
        if checked:
            self._refresh_dynamic_blur()
        else:
            self._dynamic_bg_pixmap = None
            self._apply_appearance()

    def _schedule_dynamic_blur(self, path: str) -> None:
        self._dynamic_bg_path = path or ""
        if not self.config.get("bg_dynamic_blur", True):
            if self._dynamic_bg_pixmap is not None:
                self._dynamic_bg_pixmap = None
                self._apply_appearance()
            return
        if not self._dynamic_bg_path:
            self._dynamic_blur_timer.stop()
            if self._dynamic_bg_pixmap is not None:
                self._dynamic_bg_pixmap = None
                self._apply_appearance()
            return
        # Se gia' in cache, applica subito senza attesa
        radius = int(self.config.get("bg_dynamic_blur_radius", 36) or 36)
        key = (self._dynamic_bg_path, radius)
        if key in self._dynamic_blur_cache:
            self._dynamic_blur_timer.stop()
            self._dynamic_blur_cache.move_to_end(key)
            self._dynamic_bg_pixmap = self._dynamic_blur_cache[key]
            self._dynamic_bg_radius = radius
            self._apply_appearance()
            return
        self._dynamic_blur_timer.start()

    def _refresh_dynamic_blur(self) -> None:
        if not self.config.get("bg_dynamic_blur", True) or not self._dynamic_bg_path:
            self._dynamic_bg_pixmap = None
            self._apply_appearance()
            return
        radius = int(self.config.get("bg_dynamic_blur_radius", 36) or 36)
        key = (self._dynamic_bg_path, radius)
        pm = self._dynamic_blur_cache.get(key)
        if pm is None:
            pm = _make_blurred_backdrop(self._dynamic_bg_path, radius)
            if pm is not None:
                self._dynamic_blur_cache[key] = pm
                if len(self._dynamic_blur_cache) > 32:
                    self._dynamic_blur_cache.popitem(last=False)
        else:
            self._dynamic_blur_cache.move_to_end(key)
        self._dynamic_bg_pixmap = pm
        self._dynamic_bg_radius = radius
        self._apply_appearance()

    def _apply_dynamic_blur_live(self, recompute_blur: bool = True) -> None:
        """Aggiornamento leggero in tempo reale per gli slider di sfocatura e intensita'."""
        if not self.config.get("bg_dynamic_blur", True):
            return
        dyn_l = bool(self.config.get("bg_dynamic_left", False))
        dyn_c = bool(self.config.get("bg_dynamic_center", True))
        dyn_r = bool(self.config.get("bg_dynamic_right", True))
        if not (dyn_l or dyn_c or dyn_r):
            return
        had_dyn = self._dynamic_bg_pixmap is not None
        radius = int(self.config.get("bg_dynamic_blur_radius", 36) or 36)
        if recompute_blur and self._dynamic_bg_path and (
            self._dynamic_bg_pixmap is None or self._dynamic_bg_radius != radius
        ):
            key = (self._dynamic_bg_path, radius)
            pm = self._dynamic_blur_cache.get(key)
            if pm is None:
                pm = _make_blurred_backdrop(self._dynamic_bg_path, radius)
                if pm is not None:
                    self._dynamic_blur_cache[key] = pm
                    if len(self._dynamic_blur_cache) > 32:
                        self._dynamic_blur_cache.popitem(last=False)
            else:
                self._dynamic_blur_cache.move_to_end(key)
            self._dynamic_bg_pixmap = pm
            self._dynamic_bg_radius = radius

        dyn_pm = self._dynamic_bg_pixmap
        if dyn_pm is None:
            if had_dyn:
                self._apply_appearance()
            return
        if not had_dyn:
            self._apply_appearance()
            return
        dyn_int = max(10, min(80, int(self.config.get("bg_dynamic_blur_intensity", 50) or 50)))
        dyn_scrim = int(round(235 - dyn_int * 2.0))
        for w, enabled in (
            (getattr(self, "left_w", None), dyn_l),
            (getattr(self, "center_w", None), dyn_c),
            (getattr(self, "right_w", None), dyn_r),
        ):
            if w is not None and enabled:
                w.update_dynamic_live(dyn_pm, dyn_scrim)

    def _apply_appearance(self) -> None:
        theme = self.config.get("theme", "dark")
        accent = self.config.get("accent_color", "#f58a1f")
        divider = self.config.get("divider_color", "") or ""
        div_transp = bool(self.config.get("divider_transparent", False))
        eff_divider = "transparent" if div_transp else divider
        menubar_col = self.config.get("menubar_color", "") or ""
        card_col = self.config.get("card_color", "") or ""
        light = theme == "light"
        ac = QColor(accent)
        if not ac.isValid():
            ac = QColor("#f58a1f")
        acc = ac.name()
        on_acc = _contrast_on_accent(acc)

        apply_app_theme(QApplication.instance(), theme, acc, divider=eff_divider)
        hw = 0 if (div_transp and bool(self.config.get("lock_layout", True))) else 3
        for sp in (
            getattr(self, "main_splitter", None),
            getattr(self, "right_splitter", None),
            getattr(self, "preview_splitter", None),
        ):
            if sp is not None:
                sp.setHandleWidth(hw)

        if hasattr(self, "tree_delegate"):
            self.tree_delegate.light_theme = light
            self.tree_delegate.accent_color = acc
        self.delegate.light_theme = light
        self.delegate.accent_color = acc
        self.delegate.card_color = card_col
        self.grid.accent_color = acc
        if hasattr(self, "grid_zoom_track"):
            self.grid_zoom_track.setAccentColor(acc)
        if hasattr(self, "zoom_slider") and hasattr(self.zoom_slider, "setAccentColor"):
            self.zoom_slider.setAccentColor(acc)

        if hasattr(self, "bg_scrape_lbl"):
            self.bg_scrape_lbl.setStyleSheet(f"color: {acc};")

        nav_css = (
            f"QPushButton {{ background-color: rgba(18, 21, 28, 185); color: #eef1f7; "
            f"border: 1px solid #3c4354; border-radius: 14px; font-weight: bold; padding: 0px; }} "
            f"QPushButton:hover {{ background-color: rgba({ac.red()}, {ac.green()}, {ac.blue()}, 220); color: {on_acc}; border-color: {acc}; }}"
        )
        if hasattr(self, "shot_prev_btn"):
            self.shot_prev_btn.setStyleSheet(nav_css)
        if hasattr(self, "shot_next_btn"):
            self.shot_next_btn.setStyleSheet(nav_css)
        if hasattr(self, "shot_add_btn"):
            self.shot_add_btn.accent_color = acc
            self.shot_add_btn.update()

        unified = bool(self.config.get("bg_unified_enabled", False))
        dyn_blur = (not unified) and bool(self.config.get("bg_dynamic_blur", True))
        dyn_l = dyn_blur and bool(self.config.get("bg_dynamic_left", False))
        dyn_c = dyn_blur and bool(self.config.get("bg_dynamic_center", True))
        dyn_r = dyn_blur and bool(self.config.get("bg_dynamic_right", True))
        any_dyn = dyn_l or dyn_c or dyn_r
        radius = int(self.config.get("bg_dynamic_blur_radius", 36) or 36)
        if any_dyn and self._dynamic_bg_path and (self._dynamic_bg_pixmap is None or self._dynamic_bg_radius != radius):
            key = (self._dynamic_bg_path, radius)
            pm = self._dynamic_blur_cache.get(key)
            if pm is None:
                pm = _make_blurred_backdrop(self._dynamic_bg_path, radius)
                if pm is not None:
                    self._dynamic_blur_cache[key] = pm
                    if len(self._dynamic_blur_cache) > 32:
                        self._dynamic_blur_cache.popitem(last=False)
            self._dynamic_bg_pixmap = pm
            self._dynamic_bg_radius = radius
        dyn_pm = self._dynamic_bg_pixmap if any_dyn else None
        dyn_int = max(10, min(80, int(self.config.get("bg_dynamic_blur_intensity", 50) or 50)))
        dyn_scrim = int(round(235 - dyn_int * 2.0))
        splitter_w = self.main_splitter if hasattr(self, "main_splitter") else None
        canvas_w = splitter_w if ((unified and not any_dyn) or dyn_pm is not None) else None
        if any_dyn:
            bg_left = "" if dyn_l else self.db.resolve(self.config.get("bg_left", ""))
            bg_center = "" if dyn_c else self.db.resolve(self.config.get("bg_center", ""))
            bg_right = "" if dyn_r else self.db.resolve(self.config.get("bg_right", ""))
            col_left = "" if dyn_l else (self.config.get("bg_color_left", "") or "")
            col_center = "" if dyn_c else (self.config.get("bg_color_center", "") or "")
            col_right = "" if dyn_r else (self.config.get("bg_color_right", "") or "")
            pm_left = dyn_pm if dyn_l else None
            pm_center = dyn_pm if dyn_c else None
            pm_right = dyn_pm if dyn_r else None
            scrim_left = (dyn_scrim if dyn_pm is not None else None) if dyn_l else None
            scrim_center = (dyn_scrim if dyn_pm is not None else None) if dyn_c else None
            scrim_right = (dyn_scrim if dyn_pm is not None else None) if dyn_r else None
        elif unified:
            u_img = self.db.resolve(self.config.get("bg_unified", ""))
            u_col = self.config.get("bg_color_unified", "") or ""
            bg_left = bg_center = bg_right = u_img
            col_left = col_center = col_right = u_col
            pm_left = pm_center = pm_right = None
            scrim_left = scrim_center = scrim_right = None
        else:
            bg_left = self.db.resolve(self.config.get("bg_left", ""))
            bg_center = self.db.resolve(self.config.get("bg_center", ""))
            bg_right = self.db.resolve(self.config.get("bg_right", ""))
            col_left = self.config.get("bg_color_left", "") or ""
            col_center = self.config.get("bg_color_center", "") or ""
            col_right = self.config.get("bg_color_right", "") or ""
            pm_left = pm_center = pm_right = None
            scrim_left = scrim_center = scrim_right = None

        bar_bg = "#e9edf3" if light else "#181b22"
        bar_border = divider if (divider and QColor(divider).isValid()) else ("#c8d0de" if light else "#232733")
        prev_bg = "#e9edf3" if light else "#101217"

        if hasattr(self, "_title_bar"):
            self._title_bar.apply_theme(
                light,
                border_col="transparent" if div_transp else (bar_border if (divider and QColor(divider).isValid()) else ""),
                bg_col=menubar_col,
                accent_col=acc,
            )

        def _sync_scroll_bg(w: QWidget, transparent: bool) -> None:
            for sb_fn in ("verticalScrollBar", "horizontalScrollBar"):
                sb = getattr(w, sb_fn, None)
                if callable(sb):
                    bar = sb()
                    if bar is not None:
                        bar.setAutoFillBackground(False)
                        p = bar.parentWidget()
                        if p is not None and p is not w:
                            p.setAutoFillBackground(False)
                            p.setStyleSheet("background: transparent;" if transparent else "")

        if hasattr(self, "left_w"):
            self.left_w.set_background(
                bg_left, light, apply_scrim=True, solid_color=col_left,
                canvas_widget=canvas_w, pixmap=pm_left, scrim_alpha=scrim_left,
            )
            if light:
                tab_unsel = "background-color: rgba(15, 23, 42, 12); border: 1px solid rgba(15, 23, 42, 24); color: #64748b;"
                tab_hov = "background-color: rgba(15, 23, 42, 20); border: 1px solid rgba(15, 23, 42, 42); color: #1e293b;"
                tab_press = f"background-color: rgba({ac.red()}, {ac.green()}, {ac.blue()}, 45); border: 1.5px solid {acc}; color: #0f172a; padding-top: 7px; padding-bottom: 5px;"
                tab_sel = f"background-color: rgba(255, 255, 255, 215); border: 1.5px solid {acc}; color: #0f172a;"
            else:
                tab_unsel = "background-color: rgba(15, 18, 26, 150); border: 1px solid rgba(255, 255, 255, 22); color: #8c96ab;"
                tab_hov = "background-color: rgba(28, 33, 46, 190); border: 1px solid rgba(255, 255, 255, 45); color: #dce2ee;"
                tab_press = f"background-color: rgba({ac.red()}, {ac.green()}, {ac.blue()}, 75); border: 1.5px solid {acc}; color: #ffffff; padding-top: 7px; padding-bottom: 5px;"
                tab_sel = f"background-color: rgba(28, 33, 46, 210); border: 1.5px solid {acc}; color: #ffffff;"
            left_tab_css = (
                "QWidget#LeftPlatPage, QWidget#LeftFavPage, QStackedWidget#LeftStack { background: transparent; border: none; } "
                f"QPushButton#LeftTabBtn {{ {tab_unsel} border-radius: 14px; font-size: 12.5px; font-weight: bold; padding: 6px 14px; }} "
                f"QPushButton#LeftTabBtn:hover {{ {tab_hov} }} "
                f"QPushButton#LeftTabBtn:checked {{ {tab_sel} }} "
                f"QPushButton#LeftTabBtn:pressed {{ {tab_press} }}"
            )
            if self.left_w.has_background():
                self.left_w.setStyleSheet(left_tab_css)
                self.tree.setAttribute(Qt.WA_StyledBackground, False)
                self.tree.viewport().setAutoFillBackground(False)
                self.tree.setStyleSheet("QTreeWidget { background: transparent; border: none; }")
                self.tree.viewport().setStyleSheet("background: transparent;")
                self.fav_tree.setAttribute(Qt.WA_StyledBackground, False)
                self.fav_tree.viewport().setAutoFillBackground(False)
                self.fav_tree.setStyleSheet("QTreeWidget { background: transparent; border: none; }")
                self.fav_tree.viewport().setStyleSheet("background: transparent;")
                _sync_scroll_bg(self.tree, True)
                _sync_scroll_bg(self.fav_tree, True)
            else:
                self.left_w.setStyleSheet(f"QWidget#LeftPanel {{ background-color: {'#ffffff' if light else '#181b22'}; }} {left_tab_css}")
                self.tree.setAttribute(Qt.WA_StyledBackground, True)
                self.tree.viewport().setAutoFillBackground(True)
                self.fav_tree.setAttribute(Qt.WA_StyledBackground, True)
                self.fav_tree.viewport().setAutoFillBackground(True)
                self.tree.setStyleSheet("")
                self.tree.viewport().setStyleSheet("")
                self.fav_tree.setStyleSheet("")
                self.fav_tree.viewport().setStyleSheet("")
                _sync_scroll_bg(self.tree, False)
                _sync_scroll_bg(self.fav_tree, False)

        if hasattr(self, "center_w"):
            self.center_w.set_background(
                bg_center, light, apply_scrim=True, solid_color=col_center,
                canvas_widget=canvas_w, pixmap=pm_center, scrim_alpha=scrim_center,
            )
            self.header_bar.setStyleSheet(
                "QWidget#CenterHeaderBar, QWidget#CenterHeaderBar QLabel { background-color: transparent; }"
            )
            if self.center_w.has_background():
                self.center_w.setStyleSheet("")
                self.grid.setStyleSheet("QListView#RomDropGrid { background-color: transparent; border: none; }")
                self.grid.viewport().setStyleSheet("background-color: transparent;")
                _sync_scroll_bg(self.grid, True)
            else:
                self.center_w.setStyleSheet(f"background-color: {'#ffffff' if light else '#181b22'};")
                self.grid.setStyleSheet("")
                self.grid.viewport().setStyleSheet("")
                _sync_scroll_bg(self.grid, False)

        if hasattr(self, "right_w"):
            self.right_w.set_background(
                bg_right, light, apply_scrim=True, solid_color=col_right,
                canvas_widget=canvas_w, pixmap=pm_right, scrim_alpha=scrim_right,
            )
            acc_hover = ac.lighter(112).name()
            acc_pressed = ac.darker(118).name()
            acc_edge = ac.lighter(125).name()
            play_css = (
                f"QPushButton#PlayButton {{ background-color: {acc}; color: {on_acc}; border: 1px solid {acc_edge}; border-radius: 7px; font-size: 12pt; font-weight: bold; padding: 11px 16px; }} "
                f"QPushButton#PlayButton:hover {{ background-color: {acc_hover}; border-color: {acc_edge}; }} "
                f"QPushButton#PlayButton:pressed {{ background-color: {acc_pressed}; border-color: {acc}; padding-top: 12px; padding-bottom: 10px; }} "
                f"QPushButton#PlayButton:disabled {{ background-color: rgba({ac.red()}, {ac.green()}, {ac.blue()}, 85); color: rgba(28, 16, 0, 110); border: 1px solid rgba({ac.red()}, {ac.green()}, {ac.blue()}, 60); }} "
            )
            act_btn_css = (
                f"QPushButton#DetailActionBtn {{ background-color: rgba(255, 255, 255, 210); color: #0f172a; border: 1px solid rgba(15, 23, 42, 34); border-radius: 6px; padding: 5px 10px; }} "
                "QPushButton#DetailActionBtn:hover { background-color: #ffffff; color: #0f172a; } "
                f"QPushButton#DetailActionBtn:pressed {{ background-color: rgba({ac.red()}, {ac.green()}, {ac.blue()}, 45); border: 1.5px solid {acc}; color: #0f172a; padding-top: 6px; padding-bottom: 4px; }} "
                "QPushButton#DetailActionBtn:disabled { background-color: rgba(241, 245, 249, 150); color: rgba(26, 29, 36, 95); border: 1px solid rgba(15, 23, 42, 18); } "
            ) if light else (
                f"QPushButton#DetailActionBtn {{ background-color: rgba(28, 33, 46, 195); color: #eef1f7; border: 1px solid rgba(255, 255, 255, 36); border-radius: 6px; padding: 5px 10px; }} "
                "QPushButton#DetailActionBtn:hover { background-color: rgba(48, 56, 76, 235); color: #ffffff; } "
                f"QPushButton#DetailActionBtn:pressed {{ background-color: rgba({ac.red()}, {ac.green()}, {ac.blue()}, 75); border: 1.5px solid {acc}; color: #ffffff; padding-top: 6px; padding-bottom: 4px; }} "
                "QPushButton#DetailActionBtn:disabled { background-color: rgba(20, 24, 34, 130); color: rgba(230, 232, 238, 85); border: 1px solid rgba(255, 255, 255, 16); } "
            )
            card_css = play_css + act_btn_css + (
                "QLabel#DetailGameTitle { font-size: 19px; font-weight: bold; color: #0f172a; background: transparent; } "
                "QWidget#DetailTabPage { background: transparent; } "
                "QStackedWidget#DetailStack { border: none; background: transparent; } "
                f"QPushButton#DetailTabBtn {{ background: transparent; color: #64748b; font-size: 12.5px; font-weight: bold; padding: 6px 14px; border: none; border-bottom: 2px solid transparent; border-radius: 0px; }} "
                "QPushButton#DetailTabBtn:hover { color: #0f172a; } "
                f"QPushButton#DetailTabBtn:checked {{ color: #0f172a; border-bottom: 2px solid {acc}; }} "
                "QFrame#DetailCard { background-color: rgba(255, 255, 255, 195); border: 1px solid rgba(15, 23, 42, 26); border-radius: 8px; } "
                "QFrame#DetailStatBox { background-color: rgba(15, 23, 42, 10); border: 1px solid rgba(15, 23, 42, 18); border-radius: 6px; } "
                "QFrame#DetailMetaRow { background: transparent; border: none; border-bottom: 1px solid rgba(15, 23, 42, 18); } "
                "QFrame#DetailMetaRowLast { background: transparent; border: none; } "
                "QLabel#DetailCardHdr { font-size: 11px; font-weight: bold; letter-spacing: 0.8px; color: #475569; background: transparent; } "
                "QLabel#DetailMetaKey { font-size: 13px; color: #64748b; background: transparent; } "
                "QLabel#DetailMetaVal { font-size: 13px; font-weight: 600; color: #0f172a; background: transparent; } "
                "QLabel#DetailStatVal { font-size: 13.5px; font-weight: bold; color: #0f172a; background: transparent; } "
                "QLabel#DetailDescText { font-size: 13px; color: #1e293b; background: transparent; }"
            ) if light else (
                "QLabel#DetailGameTitle { font-size: 19px; font-weight: bold; color: #ffffff; background: transparent; } "
                "QWidget#DetailTabPage { background: transparent; } "
                "QStackedWidget#DetailStack { border: none; background: transparent; } "
                f"QPushButton#DetailTabBtn {{ background: transparent; color: #8c96ab; font-size: 12.5px; font-weight: bold; padding: 6px 14px; border: none; border-bottom: 2px solid transparent; border-radius: 0px; }} "
                "QPushButton#DetailTabBtn:hover { color: #ffffff; } "
                f"QPushButton#DetailTabBtn:checked {{ color: #ffffff; border-bottom: 2px solid {acc}; }} "
                "QFrame#DetailCard { background-color: rgba(28, 33, 46, 175); border: 1px solid rgba(255, 255, 255, 24); border-radius: 8px; } "
                "QFrame#DetailStatBox { background-color: rgba(15, 18, 26, 150); border: 1px solid rgba(255, 255, 255, 18); border-radius: 6px; } "
                "QFrame#DetailMetaRow { background: transparent; border: none; border-bottom: 1px solid rgba(255, 255, 255, 16); } "
                "QFrame#DetailMetaRowLast { background: transparent; border: none; } "
                "QLabel#DetailCardHdr { font-size: 11px; font-weight: bold; letter-spacing: 0.8px; color: #9aa4b8; background: transparent; } "
                "QLabel#DetailMetaKey { font-size: 13px; color: #8f99ad; background: transparent; } "
                "QLabel#DetailMetaVal { font-size: 13px; font-weight: 600; color: #f3f5fa; background: transparent; } "
                "QLabel#DetailStatVal { font-size: 13.5px; font-weight: bold; color: #ffffff; background: transparent; } "
                "QLabel#DetailDescText { font-size: 13px; color: #dce2ee; background: transparent; }"
            )
            if self.right_w.has_background():
                self.right_splitter.setStyleSheet("QSplitter#RightSplitter { background-color: transparent; }")
                self.preview_box.setStyleSheet("QWidget#PreviewBox, QWidget#PreviewBox QLabel { background-color: transparent; }")
                self.preview_splitter.setStyleSheet("background-color: transparent;")
                self.banner_lbl.setStyleSheet("background-color: transparent;")
                self.preview_lbl.setStyleSheet("background-color: transparent;")
                self.scroll_area.setAutoFillBackground(False)
                self.scroll_area.viewport().setAutoFillBackground(False)
                self.detail_inner.setAutoFillBackground(False)
                self.detail_stack.setAutoFillBackground(False)
                self.scroll_area.setStyleSheet("QScrollArea { background-color: transparent; border: none; }")
                self.scroll_area.viewport().setObjectName("DetailScrollViewport")
                self.scroll_area.viewport().setStyleSheet("QWidget#DetailScrollViewport { background-color: transparent; }")
                self.detail_inner.setStyleSheet(f"QWidget#DetailInner {{ background-color: transparent; }} {card_css}")
                _sync_scroll_bg(self.scroll_area, True)
            else:
                self.scroll_area.setAutoFillBackground(True)
                self.scroll_area.viewport().setAutoFillBackground(True)
                self.detail_inner.setAutoFillBackground(False)
                self.right_splitter.setStyleSheet("")
                self.preview_box.setStyleSheet(f"QWidget#PreviewBox {{ background-color: {prev_bg}; }}")
                self.preview_splitter.setStyleSheet("")
                self.banner_lbl.setStyleSheet("")
                self.preview_lbl.setStyleSheet("")
                self.scroll_area.setStyleSheet("")
                self.scroll_area.viewport().setStyleSheet("")
                self.detail_inner.setStyleSheet(card_css)
                _sync_scroll_bg(self.scroll_area, False)

        self.tree.viewport().update()
        self.grid.viewport().update()
        if hasattr(self, "fav_tree") and self.fav_tree.topLevelItemCount() > 0:
            self.fav_tree.topLevelItem(0).setIcon(0, make_star_icon(acc))

    def _on_right_splitter_moved(self, _pos: int, _index: int) -> None:
        win_cfg = self.config.data.setdefault("window", {})
        win_cfg["right_splitter"] = self.right_splitter.sizes()
        self.config.save()
        self._update_preview_pixmap()

    def _on_detail_tab_changed(self, idx: int) -> None:
        for i in range(self.detail_stack.count()):
            w = self.detail_stack.widget(i)
            if w is not None:
                w.setSizePolicy(
                    QSizePolicy.Preferred,
                    QSizePolicy.Preferred if i == idx else QSizePolicy.Ignored,
                )
        self.detail_stack.adjustSize()
        if hasattr(self, "scroll_area"):
            self.scroll_area.setVerticalScrollBarPolicy(
                Qt.ScrollBarAlwaysOff if idx == 1 else Qt.ScrollBarAsNeeded
            )

    def _apply_layout_lock(self) -> None:
        locked = bool(self.config.get("lock_layout", True))
        for sp in (
            getattr(self, "main_splitter", None),
            getattr(self, "right_splitter", None),
            getattr(self, "preview_splitter", None),
        ):
            if sp is None:
                continue
            cur = Qt.ArrowCursor if locked else (Qt.SplitHCursor if sp.orientation() == Qt.Horizontal else Qt.SplitVCursor)
            for i in range(1, sp.count()):
                h = sp.handle(i)
                if h is not None:
                    h.setEnabled(not locked)
                    h.setCursor(cur)

    def _reset_layout_defaults(self) -> None:
        def_main = [302, 1120, 498]
        def_right = [520, 462]
        def_pv = [195, 325]
        self.main_splitter.setSizes(def_main)
        self.right_splitter.setSizes(def_right)
        self.preview_splitter.setSizes(def_pv)
        win_cfg = self.config.data.setdefault("window", {})
        win_cfg["splitter"] = def_main
        win_cfg["right_splitter"] = def_right
        win_cfg["preview_splitter"] = def_pv
        self.config.data["lock_layout"] = True
        self.config.save()
        self._apply_layout_lock()
        self.grid._update_center_margins()
        self.grid.doItemsLayout()
        self._update_preview_pixmap()
        self._sync_topbar_zoom_align()

    def _open_lock_layout(self) -> None:
        dlg = getattr(self, "_lock_dlg", None)
        if dlg is not None and dlg.isVisible():
            dlg.raise_()
            dlg.activateWindow()
            return
        dlg = LayoutLockDialog(
            self,
            self.config,
            on_apply=self._apply_layout_lock,
            on_reset=self._reset_layout_defaults,
        )
        dlg.finished.connect(lambda _r=0: setattr(self, "_lock_dlg", None))
        self._lock_dlg = dlg
        dlg.show()

    def _open_appearance(self) -> None:
        dlg = AppearanceDialog(
            self, self.db, self.config,
            on_apply=self._apply_appearance,
            on_blur_live=self._apply_dynamic_blur_live,
        )
        dlg.exec()
        self._apply_appearance()

    def _open_user_guide(self) -> None:
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        lang = get_lang()
        candidates = [f"manual_{lang}.html"] if lang != "it" else []
        candidates.append("manual.html")
        base_dirs = [
            os.path.join(self.db.root, "docs"),
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "docs"),
        ]
        for bdir in base_dirs:
            for name in candidates:
                fp = os.path.join(bdir, name)
                if os.path.isfile(fp):
                    QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.abspath(fp)))
                    return
        QMessageBox.information(self, t("menu_info"), t("manual_not_found"))

    def _open_github(self) -> None:
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        QDesktopServices.openUrl(QUrl("https://github.com/matteo0984/EasyLauncher"))

    def _open_about_dialog(self) -> None:
        from PySide6.QtWidgets import QDialog
        dlg = QDialog(self)
        dlg.setWindowTitle(t("about_title"))
        dlg.setFixedWidth(360)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(24, 24, 24, 20)
        lay.setSpacing(10)

        logo_lbl = QLabel()
        logo_lbl.setAlignment(Qt.AlignCenter)
        icon_path = os.path.join(self.db.root, "icons", "app_icon.png")
        if not os.path.isfile(icon_path):
            icon_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icons", "app_icon.png")
        if os.path.isfile(icon_path):
            pm = QPixmap(icon_path).scaled(96, 96, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            logo_lbl.setPixmap(pm)
        lay.addWidget(logo_lbl)

        title_lbl = QLabel("EasyLauncher")
        title_lbl.setAlignment(Qt.AlignCenter)
        title_lbl.setStyleSheet("font-size: 20px; font-weight: 700;")
        lay.addWidget(title_lbl)

        from updater import APP_VERSION
        acc = self.config.get("accent_color", "#f58a1f") or "#f58a1f"
        ver_lbl = QLabel(t("about_version", ver=APP_VERSION))
        ver_lbl.setAlignment(Qt.AlignCenter)
        ver_lbl.setStyleSheet(f"font-size: 14px; font-weight: 700; color: {acc};")
        lay.addWidget(ver_lbl)

        sub_lbl = QLabel(t("about_subtitle"))
        sub_lbl.setAlignment(Qt.AlignCenter)
        sub_lbl.setObjectName("MutedHint")
        sub_lbl.setWordWrap(True)
        lay.addWidget(sub_lbl)

        lay.addSpacing(8)
        upd_btn = QPushButton(t("act_check_updates"))
        upd_btn.setMinimumHeight(34)
        upd_btn.setCursor(Qt.PointingHandCursor)
        upd_btn.clicked.connect(lambda: (dlg.accept(), self._check_updates_interactive()))
        lay.addWidget(upd_btn)

        close_btn = QPushButton(t("dlg_btn_close"))
        close_btn.setMinimumHeight(34)
        close_btn.setCursor(Qt.PointingHandCursor)
        close_btn.clicked.connect(dlg.accept)
        lay.addWidget(close_btn)

        dlg.exec()

    def _toggle_start_fullscreen(self, checked: bool) -> None:
        self.config.data["start_fullscreen"] = bool(checked)
        self.config.save()

    def _on_bigscreen_game_launched(self, gid: int, proc) -> None:
        if proc is not None:
            self._active_sessions.append((gid, proc, time.monotonic()))
            if not self._session_timer.isActive():
                self._session_timer.start()

    def _open_bigscreen(self) -> None:
        if getattr(self, "_bigscreen_win", None) is not None:
            self._bigscreen_win.raise_()
            self._bigscreen_win.activateWindow()
            return
        if hasattr(self, "video_preview"):
            self.video_preview.pause_for_focus()
        from bigscreen import BigScreenWindow

        win = BigScreenWindow(
            self.db,
            self.config,
            GameListModel(self.db),
            self.thumb_cache,
            _make_blurred_backdrop,
            on_game_launched=self._on_bigscreen_game_launched,
        )
        self._bigscreen_win = win
        if hasattr(win, "detail_video") and hasattr(self, "video_preview"):
            win.detail_video.playing_changed.connect(
                lambda playing: self.video_preview.stop_and_hide() if playing else None
            )

        def _on_closed() -> None:
            self._bigscreen_win = None
            self.reload_favorites()
            self.reload_games()
            if hasattr(self, "video_preview") and self.isActiveWindow():
                self.video_preview.resume_from_focus()

        win.destroyed.connect(_on_closed)
        win.showFullScreen()

