"""
dialogs/android_export.py - Esportazione selettiva di giochi e metadati per EasyLauncher Android.
"""
from __future__ import annotations

import json
import os
import re
import time
import zipfile
from typing import Optional

from PySide6.QtCore import QRect, QSize, Qt, QThread, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QStyle,
    QStyledItemDelegate,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from database import Database, safe_name
from i18n import t
from ui.widgets import InfoBanner
from .media_helpers import make_android_export_icon

_PRECOMPRESSED_EXTS = {
    ".zip", ".7z", ".rar", ".chd", ".gz", ".xz", ".zst",
    ".mp4", ".mkv", ".webm", ".avi",
    ".png", ".jpg", ".jpeg", ".webp", ".gif",
}


def _zip_compression_for(path: str) -> int:
    ext = os.path.splitext(path)[1].lower()
    return zipfile.ZIP_STORED if ext in _PRECOMPRESSED_EXTS else zipfile.ZIP_DEFLATED


def _fmt_size(num_bytes: int) -> str:
    val = float(max(0, num_bytes))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024.0 or unit == "TB":
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return "0 B"


def _companion_rom_files(rom_abs: str) -> list[str]:
    """Restituisce eventuali file secondari referenziati da .cue / .m3u / .gdi."""
    out: list[str] = []
    if not rom_abs or not os.path.isfile(rom_abs):
        return out
    ext = os.path.splitext(rom_abs)[1].lower()
    base_dir = os.path.dirname(rom_abs)
    if ext not in (".cue", ".m3u", ".gdi"):
        return out
    try:
        with open(rom_abs, encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                s = line.strip()
                if not s or s.startswith("#"):
                    continue
                if ext == ".cue":
                    m = re.match(r'^FILE\s+"([^"]+)"', s, re.IGNORECASE)
                    if not m:
                        m = re.match(r"^FILE\s+(\S+)", s, re.IGNORECASE)
                    if m:
                        cand = os.path.join(base_dir, m.group(1))
                        if os.path.isfile(cand) and cand not in out:
                            out.append(cand)
                elif ext == ".m3u":
                    cand = os.path.join(base_dir, s)
                    if os.path.isfile(cand) and cand not in out:
                        out.append(cand)
                elif ext == ".gdi":
                    m = re.search(r'"([^"]+)"', s)
                    if m:
                        cand = os.path.join(base_dir, m.group(1))
                        if os.path.isfile(cand) and cand not in out:
                            out.append(cand)
    except OSError:
        pass
    return out


class _AndroidExportWorker(QThread):
    progress = Signal(int, int, str)
    finished_export = Signal(int, bool, str)  # exported_games, cancelled, err

    def __init__(
        self,
        zip_path: str,
        plat_batches: list[dict],
        bios_files: list[str],
        include_videos: bool,
    ):
        super().__init__()
        self.zip_path = zip_path
        self.plat_batches = plat_batches
        self.bios_files = bios_files
        self.include_videos = include_videos
        self._cancelled = False

    def request_cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        exported = 0
        root_prefix = "EasyLauncher Backup Android"
        try:
            total = sum(len(b["games"]) for b in self.plat_batches)
            done = 0
            manifest = {
                "format": "easylauncher-android-export",
                "version": 1,
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "platforms": [b["name"] for b in self.plat_batches],
            }
            with zipfile.ZipFile(
                self.zip_path,
                "w",
                compression=zipfile.ZIP_DEFLATED,
                compresslevel=1,
                allowZip64=True,
            ) as zf:
                zf.writestr(
                    f"{root_prefix}/manifest.json",
                    json.dumps(manifest, ensure_ascii=False, indent=2),
                )
                for batch in self.plat_batches:
                    plat_name = batch["name"]
                    plat_dir = f"{root_prefix}/{safe_name(plat_name)}"
                    written_arcnames: set[str] = set()

                    def _add_file(abs_p: str, arc_rel: str) -> str:
                        arc = f"{plat_dir}/{arc_rel}"
                        if abs_p and os.path.isfile(abs_p) and arc not in written_arcnames:
                            zf.write(abs_p, arc, compress_type=_zip_compression_for(abs_p))
                            written_arcnames.add(arc)
                        return arc_rel

                    for bf in self.bios_files:
                        if self._cancelled:
                            self.finished_export.emit(exported, True, "")
                            return
                        if bf and os.path.isfile(bf):
                            _add_file(bf, f"bios/{os.path.basename(bf)}")

                    games_meta: list[dict] = []
                    for g in batch["games"]:
                        if self._cancelled:
                            self.finished_export.emit(exported, True, "")
                            return
                        sub = (g.get("subfolder") or "").strip("/\\")
                        rom_abs = g.get("rom_abs") or ""
                        rom_rel = ""
                        if rom_abs and os.path.isfile(rom_abs):
                            sub_prefix = f"roms/{sub}" if sub else "roms"
                            rom_rel = _add_file(rom_abs, f"{sub_prefix}/{os.path.basename(rom_abs)}")
                            for comp in _companion_rom_files(rom_abs):
                                _add_file(comp, f"{sub_prefix}/{os.path.basename(comp)}")

                        extra_discs_out: list[dict] = []
                        for d in g.get("extra_discs") or []:
                            dp = d.get("abs_path") or ""
                            if dp and os.path.isfile(dp):
                                sub_prefix = f"roms/{sub}" if sub else "roms"
                                d_rel = _add_file(dp, f"{sub_prefix}/{os.path.basename(dp)}")
                                for comp in _companion_rom_files(dp):
                                    _add_file(comp, f"{sub_prefix}/{os.path.basename(comp)}")
                                extra_discs_out.append({"label": d.get("label", "Disc"), "rom_rel": d_rel})

                        cover_rel = ""
                        if g.get("cover_abs") and os.path.isfile(g["cover_abs"]):
                            cover_rel = _add_file(
                                g["cover_abs"], f"media/covers/{os.path.basename(g['cover_abs'])}"
                            )
                        logo_rel = ""
                        if g.get("logo_abs") and os.path.isfile(g["logo_abs"]):
                            logo_rel = _add_file(
                                g["logo_abs"], f"media/logos/{os.path.basename(g['logo_abs'])}"
                            )
                        shot_rel = ""
                        if g.get("shot_abs") and os.path.isfile(g["shot_abs"]):
                            shot_rel = _add_file(
                                g["shot_abs"], f"media/screenshots/{os.path.basename(g['shot_abs'])}"
                            )
                        extra_shots_rel: list[str] = []
                        for es in g.get("extra_shots_abs") or []:
                            if es and os.path.isfile(es):
                                extra_shots_rel.append(
                                    _add_file(es, f"media/screenshots/{os.path.basename(es)}")
                                )
                        video_rel = ""
                        if self.include_videos and g.get("video_abs") and os.path.isfile(g["video_abs"]):
                            video_rel = _add_file(
                                g["video_abs"], f"media/videos/{os.path.basename(g['video_abs'])}"
                            )

                        games_meta.append(
                            {
                                "title": g["title"],
                                "subfolder": sub,
                                "rom_rel": rom_rel,
                                "extra_discs": extra_discs_out,
                                "release_year": g.get("release_year"),
                                "genre": g.get("genre") or "",
                                "developer": g.get("developer") or "",
                                "publisher": g.get("publisher") or "",
                                "players": g.get("players") or "",
                                "rating": g.get("rating"),
                                "description": g.get("description") or "",
                                "completion_status": g.get("completion_status") or "",
                                "favorite": bool(g.get("favorite")),
                                "favorite_folders": g.get("favorite_folders") or [],
                                "play_count": int(g.get("play_count") or 0),
                                "play_time": int(g.get("play_time") or 0),
                                "ra_game_id": g.get("ra_game_id"),
                                "ra_achievements_total": int(g.get("ra_achievements_total") or 0),
                                "ra_achievements_unlocked": int(g.get("ra_achievements_unlocked") or 0),
                                "video_url": g.get("video_url") or "",
                                "logo_crop": bool(g.get("logo_crop")),
                                "hidden": bool(g.get("hidden")),
                                "cover_rel": cover_rel,
                                "logo_rel": logo_rel,
                                "screenshot_rel": shot_rel,
                                "extra_screenshots_rel": extra_shots_rel,
                                "video_rel": video_rel,
                            }
                        )
                        exported += 1
                        done += 1
                        if done % 5 == 0 or done == total:
                            self.progress.emit(done, total, plat_name)

                    plat_meta = {
                        "platform": {
                            "name": plat_name,
                            "sort_order": int(batch.get("sort_order") or 0),
                        },
                        "games": games_meta,
                    }
                    zf.writestr(
                        f"{plat_dir}/metadata.json",
                        json.dumps(plat_meta, ensure_ascii=False, indent=2),
                    )
            self.finished_export.emit(exported, False, "")
        except Exception as exc:
            try:
                if os.path.isfile(self.zip_path):
                    os.remove(self.zip_path)
            except OSError:
                pass
            self.finished_export.emit(exported, False, str(exc))


class _ThumbLoader(QThread):
    """Carica le copertine in background per la lista di selezione giochi."""

    loaded = Signal(int, QImage)

    def __init__(self, items: list[tuple[int, str]], target_size: QSize):
        super().__init__()
        self._items = items
        self._size = target_size
        self._stop = False

    def request_stop(self) -> None:
        self._stop = True

    def run(self) -> None:
        for row, path in self._items:
            if self._stop:
                return
            if not path or not os.path.isfile(path):
                continue
            img = QImage(path)
            if img.isNull():
                continue
            scaled = img.scaled(self._size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            self.loaded.emit(row, scaled)


_ROLE_GID = Qt.UserRole
_ROLE_LOWER = Qt.UserRole + 1
_ROLE_IS_HEADER = Qt.UserRole + 2
_ROLE_CHECKED = Qt.UserRole + 3
_CARD_W = 228
_CARD_H = 74


class _PickerItemDelegate(QStyledItemDelegate):
    """Disegna intestazioni alfabetiche a tutta larghezza e schede gioco multi-colonna."""

    def paint(self, painter: QPainter, option, index) -> None:
        is_hdr = bool(index.data(_ROLE_IS_HEADER))
        r = option.rect
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)

        if is_hdr:
            painter.setBrush(QColor(245, 138, 31, 28))
            painter.setPen(Qt.NoPen)
            painter.drawRoundedRect(r.adjusted(2, 2, -2, -2), 6, 6)
            f = QFont(option.font)
            f.setBold(True)
            f.setPointSize(11)
            painter.setFont(f)
            painter.setPen(QColor("#f58a1f"))
            painter.drawText(r.adjusted(12, 0, -8, 0), Qt.AlignVCenter | Qt.AlignLeft, str(index.data(Qt.DisplayRole) or ""))
            painter.restore()
            return

        checked = bool(index.data(_ROLE_CHECKED))
        hovered = bool(option.state & QStyle.State_MouseOver)

        card_r = r.adjusted(2, 2, -2, -2)
        if checked:
            bg = QColor(245, 138, 31, 26)
            bd = QColor(245, 138, 31, 140)
        elif hovered:
            bg = QColor(255, 255, 255, 18)
            bd = QColor(255, 255, 255, 45)
        else:
            bg = QColor(28, 32, 42, 190)
            bd = QColor(255, 255, 255, 22)

        painter.setBrush(bg)
        painter.setPen(QPen(bd, 1))
        painter.drawRoundedRect(card_r, 8, 8)

        # Checkbox a sinistra
        cb_size = 16
        cb_x = card_r.left() + 8
        cb_y = card_r.center().y() - cb_size // 2
        cb_r = QRect(cb_x, cb_y, cb_size, cb_size)
        if checked:
            painter.setBrush(QColor("#f58a1f"))
            painter.setPen(QPen(QColor("#f58a1f"), 1.5))
            painter.drawRoundedRect(cb_r, 3, 3)
            painter.setPen(QPen(QColor("#111622"), 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.drawLine(cb_x + 3, cb_y + 8, cb_x + 7, cb_y + 12)
            painter.drawLine(cb_x + 7, cb_y + 12, cb_x + 13, cb_y + 4)
        else:
            painter.setBrush(QColor(17, 20, 28))
            painter.setPen(QPen(QColor(148, 163, 184), 1.4))
            painter.drawRoundedRect(cb_r, 3, 3)

        # Copertina accanto alla spunta
        thumb_x = cb_r.right() + 7
        thumb_w, thumb_h = 46, 60
        thumb_y = card_r.center().y() - thumb_h // 2
        ico = index.data(Qt.DecorationRole)
        if isinstance(ico, QIcon) and not ico.isNull():
            pm = ico.pixmap(thumb_w, thumb_h)
            px = thumb_x + (thumb_w - pm.width()) // 2
            py = thumb_y + (thumb_h - pm.height()) // 2
            painter.drawPixmap(px, py, pm)

        # Titolo completo con word-wrap
        text_x = thumb_x + thumb_w + 8
        text_r = QRect(text_x, card_r.top() + 4, card_r.right() - text_x - 6, card_r.height() - 8)
        f = QFont(option.font)
        f.setPointSize(9)
        painter.setFont(f)
        painter.setPen(QColor("#eef1f7"))
        painter.drawText(text_r, Qt.AlignVCenter | Qt.AlignLeft | Qt.TextWordWrap, str(index.data(Qt.DisplayRole) or ""))

        painter.restore()

    def sizeHint(self, option, index):
        sh = index.data(Qt.SizeHintRole)
        if isinstance(sh, QSize) and sh.width() > 0 and sh.height() > 0:
            return sh
        return QSize(_CARD_W, _CARD_H)


class _AndroidGamePickerDialog(QDialog):
    """Elenco alfabetico stile lista desktop (copertina + titolo completo) per selezionare i singoli giochi."""

    def __init__(
        self,
        parent: QWidget,
        plat_name: str,
        games: list[tuple[int, str, str]],
        selected_ids: Optional[set[int]],
    ):
        super().__init__(parent)
        self._games = games
        self._thumb_size = QSize(46, 60)
        self._loader: Optional[_ThumbLoader] = None
        self._header_by_letter: dict[str, QListWidgetItem] = {}
        self._bucket_items: dict[str, list[QListWidgetItem]] = {}
        self._game_items: list[QListWidgetItem] = []

        self.setWindowTitle(t("exp_and_pick_games_title", plat=plat_name))
        self.setWindowIcon(make_android_export_icon(24))
        target_w, target_h = 1440, 740
        try:
            scr = (parent.screen() if parent is not None else None) or self.screen()
            if scr is not None:
                ag = scr.availableGeometry()
                target_w = min(target_w, max(720, ag.width() - 60))
                target_h = min(target_h, max(520, ag.height() - 60))
        except Exception:
            pass
        self.resize(target_w, target_h)
        self.setMinimumSize(540, 460)

        lay = QVBoxLayout(self)
        lay.setSpacing(8)

        top_row = QHBoxLayout()
        top_row.setSpacing(8)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText(t("exp_and_pick_search"))
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._apply_filter)
        self.btn_all = QPushButton(t("ra_select_all"))
        self.btn_none = QPushButton(t("ra_select_none"))
        self.btn_all.clicked.connect(lambda: self._set_visible_checked(True))
        self.btn_none.clicked.connect(lambda: self._set_visible_checked(False))
        self.count_lbl = QLabel("")
        self.count_lbl.setObjectName("MutedHint")
        top_row.addWidget(self.search_edit, 1)
        top_row.addWidget(self.btn_all)
        top_row.addWidget(self.btn_none)
        top_row.addWidget(self.count_lbl)
        lay.addLayout(top_row)

        # Barra alfabetica rapida (# A-Z) come nella modalità lista desktop
        alpha_row = QHBoxLayout()
        alpha_row.setSpacing(2)
        alpha_row.setContentsMargins(0, 0, 0, 0)
        self._alpha_btns: dict[str, QToolButton] = {}
        for ch in ["#"] + [chr(c) for c in range(ord("A"), ord("Z") + 1)]:
            b = QToolButton()
            b.setText(ch)
            b.setFixedSize(22, 22)
            b.setCursor(Qt.PointingHandCursor)
            b.setStyleSheet(
                "QToolButton { border: none; border-radius: 4px; font-size: 11px; font-weight: bold; } "
                "QToolButton:hover:enabled { background-color: rgba(245, 138, 31, 0.25); color: #f58a1f; } "
                "QToolButton:disabled { color: rgba(148, 163, 184, 0.35); }"
            )
            b.clicked.connect(lambda _c=False, l=ch: self._jump_to_letter(l))
            alpha_row.addWidget(b)
            self._alpha_btns[ch] = b
        alpha_row.addStretch(1)
        lay.addLayout(alpha_row)

        self.list_w = QListWidget()
        self.list_w.setViewMode(QListWidget.IconMode)
        self.list_w.setFlow(QListWidget.LeftToRight)
        self.list_w.setWrapping(True)
        self.list_w.setResizeMode(QListWidget.Adjust)
        self.list_w.setMovement(QListWidget.Static)
        self.list_w.setUniformItemSizes(False)
        self.list_w.setSpacing(4)
        self.list_w.setSelectionMode(QAbstractItemView.NoSelection)
        self.list_w.setMouseTracking(True)
        self.list_w.setItemDelegate(_PickerItemDelegate(self.list_w))
        self.list_w.setStyleSheet(
            "QListWidget { border: 1px solid rgba(255, 255, 255, 0.12); border-radius: 8px; "
            "background-color: rgba(17, 19, 24, 0.6); padding: 6px; }"
        )
        self.list_w.itemClicked.connect(self._on_item_clicked)
        lay.addWidget(self.list_w, 1)

        # Placeholder copertina per allineamento immediato
        ph_pm = QPixmap(self._thumb_size)
        ph_pm.fill(Qt.transparent)
        p = QPainter(ph_pm)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setBrush(QColor(40, 46, 60))
        p.setPen(QColor(70, 80, 100))
        p.drawRoundedRect(1, 1, self._thumb_size.width() - 2, self._thumb_size.height() - 2, 4, 4)
        p.end()
        ph_icon = QIcon(ph_pm)

        # Raggruppa per lettera iniziale (#, A..Z)
        buckets: dict[str, list[tuple[int, str, str]]] = {}
        for gid, title, cover_abs in games:
            first = title.strip()[:1].upper()
            letter = first if ("A" <= first <= "Z") else "#"
            buckets.setdefault(letter, []).append((gid, title, cover_abs))

        ordered_letters = [l for l in ["#"] + [chr(c) for c in range(ord("A"), ord("Z") + 1)] if l in buckets]
        hdr_w = max(480, target_w - 60)

        thumb_jobs: list[tuple[int, str]] = []
        for letter in ordered_letters:
            hdr = QListWidgetItem(letter)
            hdr.setFlags(Qt.ItemIsEnabled)
            hdr.setData(_ROLE_IS_HEADER, True)
            hdr.setSizeHint(QSize(hdr_w, 30))
            self.list_w.addItem(hdr)
            self._header_by_letter[letter] = hdr
            self._bucket_items[letter] = []

            for gid, title, cover_abs in buckets[letter]:
                it = QListWidgetItem(ph_icon, title)
                it.setFlags(Qt.ItemIsEnabled)
                it.setData(_ROLE_GID, gid)
                it.setData(_ROLE_LOWER, title.lower())
                it.setData(_ROLE_IS_HEADER, False)
                it.setData(_ROLE_CHECKED, bool(selected_ids is None or gid in selected_ids))
                it.setToolTip(title)
                it.setSizeHint(QSize(_CARD_W, _CARD_H))
                row_idx = self.list_w.count()
                self.list_w.addItem(it)
                self._bucket_items[letter].append(it)
                self._game_items.append(it)
                if cover_abs:
                    thumb_jobs.append((row_idx, cover_abs))

        for ch, btn in self._alpha_btns.items():
            btn.setEnabled(ch in self._header_by_letter)

        self._update_count()

        foot = QHBoxLayout()
        foot.addStretch(1)
        ok_btn = QPushButton(t("exp_and_pick_confirm"))
        ok_btn.setObjectName("AccentButton")
        ok_btn.clicked.connect(self.accept)
        cancel_btn = QPushButton(t("dlg_btn_close"))
        cancel_btn.clicked.connect(self.reject)
        foot.addWidget(ok_btn)
        foot.addWidget(cancel_btn)
        lay.addLayout(foot)

        if thumb_jobs:
            self._loader = _ThumbLoader(thumb_jobs, self._thumb_size)
            self._loader.loaded.connect(self._on_thumb_loaded)
            self._loader.start()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._sync_header_widths()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._sync_header_widths()

    def _sync_header_widths(self) -> None:
        vw = max(240, self.list_w.viewport().width() - 18)
        for hdr in self._header_by_letter.values():
            hdr.setSizeHint(QSize(vw, 30))
        self.list_w.doItemsLayout()

    def _on_item_clicked(self, item: QListWidgetItem) -> None:
        if item.data(_ROLE_IS_HEADER):
            return
        cur = bool(item.data(_ROLE_CHECKED))
        item.setData(_ROLE_CHECKED, not cur)
        self.list_w.viewport().update()
        self._update_count()

    def _on_thumb_loaded(self, row_idx: int, img: QImage) -> None:
        it = self.list_w.item(row_idx)
        if it is not None:
            it.setIcon(QIcon(QPixmap.fromImage(img)))

    def _jump_to_letter(self, letter: str) -> None:
        hdr = self._header_by_letter.get(letter)
        if hdr is not None and not hdr.isHidden():
            self.list_w.scrollToItem(hdr, QAbstractItemView.PositionAtTop)

    def _apply_filter(self, text: str) -> None:
        q = text.strip().lower()
        for letter, items in self._bucket_items.items():
            any_vis = False
            for it in items:
                match = (not q) or (q in (it.data(_ROLE_LOWER) or ""))
                it.setHidden(not match)
                if match:
                    any_vis = True
            hdr = self._header_by_letter[letter]
            hdr.setHidden(not any_vis)
            self._alpha_btns[letter].setEnabled(any_vis)
        self.list_w.doItemsLayout()

    def _set_visible_checked(self, checked: bool) -> None:
        for it in self._game_items:
            if not it.isHidden():
                it.setData(_ROLE_CHECKED, bool(checked))
        self.list_w.viewport().update()
        self._update_count()

    def _update_count(self) -> None:
        sel = sum(1 for it in self._game_items if it.data(_ROLE_CHECKED))
        self.count_lbl.setText(t("exp_and_pick_count", sel=sel, total=len(self._game_items)))

    def selected_game_ids(self) -> set[int]:
        return {int(it.data(_ROLE_GID)) for it in self._game_items if it.data(_ROLE_CHECKED)}

    def _stop_loader(self) -> None:
        if self._loader is not None and self._loader.isRunning():
            self._loader.request_stop()
            self._loader.wait(1000)

    def accept(self) -> None:
        self._stop_loader()
        super().accept()

    def reject(self) -> None:
        self._stop_loader()
        super().reject()


class ExportAndroidDialog(QDialog):
    """Finestra per esportare selettivamente piattaforme, ROM e metadati verso EasyLauncher Android."""

    def __init__(self, parent: QWidget, db: Database):
        super().__init__(parent)
        self.db = db
        self._worker: Optional[_AndroidExportWorker] = None
        self._bios_files: list[str] = []
        self._selected_game_ids_by_plat: dict[int, set[int]] = {}
        self.setWindowTitle(t("exp_and_title"))
        self.setWindowIcon(make_android_export_icon(24))
        self.resize(620, 690)
        self.setMinimumSize(540, 560)

        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        hdr_row = QHBoxLayout()
        hdr_row.setSpacing(10)
        ico_lbl = QLabel()
        ico_lbl.setPixmap(make_android_export_icon(24).pixmap(52, 24))
        title_lbl = QLabel(f"<b>{t('exp_and_title')}</b>")
        title_lbl.setStyleSheet("font-size: 15px;")
        hdr_row.addWidget(ico_lbl)
        hdr_row.addWidget(title_lbl, 1)
        lay.addLayout(hdr_row)

        lay.addWidget(InfoBanner(t("exp_and_emu_hint")))
        lay.addWidget(InfoBanner(t("exp_and_existing_hint")))

        # Mappa gerarchica piattaforme -> root
        all_plats = self.db.list_platforms(root_only=False)
        self._plat_by_id = {int(p["id"]): p for p in all_plats}
        self._root_plats = [p for p in all_plats if p["parent_id"] is None]

        def _chain_to_root(pid: int) -> tuple[int, str]:
            parts: list[str] = []
            cur = pid
            seen: set[int] = set()
            while cur in self._plat_by_id and cur not in seen:
                seen.add(cur)
                p = self._plat_by_id[cur]
                par = p["parent_id"]
                if par is None:
                    return int(p["id"]), "/".join(safe_name(x) for x in parts)
                parts.insert(0, str(p["name"]))
                cur = int(par)
            return pid, ""

        self._chain_to_root = _chain_to_root

        # Carica mappa cartelle preferiti per gioco
        fav_rows = self.db._conn().execute(
            "SELECT fi.game_id, ff.name "
            "FROM favorite_items fi JOIN favorite_folders ff ON ff.id = fi.folder_id"
        ).fetchall()
        self._fav_map: dict[int, list[dict]] = {}
        for r in fav_rows:
            self._fav_map.setdefault(int(r["game_id"]), []).append(
                {"name": str(r["name"]), "color": "#f58a1f"}
            )

        self._all_games = self.db._conn().execute("SELECT * FROM games ORDER BY title COLLATE NOCASE").fetchall()

        plat_box = QGroupBox(t("exp_and_plats_lbl"))
        plat_lay = QVBoxLayout(plat_box)
        plat_lay.setSpacing(8)

        top_row = QHBoxLayout()
        self.sel_all_btn = QPushButton(t("ra_select_all"))
        self.sel_none_btn = QPushButton(t("ra_select_none"))
        self.sel_all_btn.clicked.connect(lambda: self._set_all_checked(True))
        self.sel_none_btn.clicked.connect(lambda: self._set_all_checked(False))
        top_row.addWidget(self.sel_all_btn)
        top_row.addWidget(self.sel_none_btn)
        top_row.addStretch(1)
        plat_lay.addLayout(top_row)

        scroll_qss = (
            "QScrollArea { border: 1px solid rgba(255, 255, 255, 0.12); "
            "border-radius: 8px; background-color: rgba(17, 19, 24, 0.55); }"
        )
        chk_qss = (
            "QCheckBox { padding: 4px 6px; spacing: 8px; font-size: 13px; border-radius: 4px; }"
            "QCheckBox:hover { background-color: rgba(255, 255, 255, 0.06); }"
        )
        self.plat_scroll = QScrollArea()
        self.plat_scroll.setWidgetResizable(True)
        self.plat_scroll.setStyleSheet(scroll_qss)
        self.plat_scroll.setMinimumHeight(150)
        container = QWidget()
        container.setStyleSheet("background: transparent;")
        c_lay = QVBoxLayout(container)
        c_lay.setContentsMargins(6, 6, 6, 6)
        c_lay.setSpacing(2)

        counts: dict[int, int] = {int(p["id"]): 0 for p in self._root_plats}
        for g in self._all_games:
            if int(g["hidden"] or 0):
                continue
            rpid, _ = _chain_to_root(int(g["platform_id"]))
            if rpid in counts:
                counts[rpid] += 1

        self._plat_checks: list[tuple[int, str, QCheckBox, QPushButton]] = []
        for p in self._root_plats:
            pid = int(p["id"])
            pname = str(p["name"])
            row_w = QWidget()
            row_w.setStyleSheet("background: transparent;")
            row_lay = QHBoxLayout(row_w)
            row_lay.setContentsMargins(2, 1, 2, 1)
            row_lay.setSpacing(8)
            cb = QCheckBox(f"{pname} ({counts.get(pid, 0)})")
            cb.setChecked(False)
            cb.setStyleSheet(chk_qss)
            pick_btn = QPushButton(t("exp_and_pick_games_btn"))
            pick_btn.setVisible(False)
            pick_btn.setCursor(Qt.PointingHandCursor)
            pick_btn.clicked.connect(lambda _c=False, p_id=pid, p_name=pname: self._open_game_picker(p_id, p_name))
            cb.stateChanged.connect(lambda _s, p_id=pid, b=pick_btn, c=cb: self._on_plat_toggled(p_id, c, b))
            row_lay.addWidget(cb, 1)
            row_lay.addWidget(pick_btn)
            c_lay.addWidget(row_w)
            self._plat_checks.append((pid, pname, cb, pick_btn))
        c_lay.addStretch(1)
        self.plat_scroll.setWidget(container)
        plat_lay.addWidget(self.plat_scroll, 1)
        lay.addWidget(plat_box, 1)

        # Opzioni aggiuntive
        self.inc_videos_chk = QCheckBox(t("exp_and_inc_videos"))
        self.inc_videos_chk.stateChanged.connect(lambda _s: self._update_estimate())
        self.inc_hidden_chk = QCheckBox(t("exp_and_inc_hidden"))
        self.inc_hidden_chk.stateChanged.connect(lambda _s: self._on_hidden_toggled())
        lay.addWidget(self.inc_videos_chk)
        lay.addWidget(self.inc_hidden_chk)

        bios_row = QHBoxLayout()
        self.bios_btn = QPushButton(t("exp_and_bios_btn"))
        self.bios_btn.clicked.connect(self._pick_bios)
        self.bios_clear_btn = QPushButton(t("exp_and_bios_clear"))
        self.bios_clear_btn.setEnabled(False)
        self.bios_clear_btn.clicked.connect(self._clear_bios)
        self.bios_lbl = QLabel(t("exp_and_bios_none"))
        self.bios_lbl.setObjectName("MutedHint")
        bios_row.addWidget(self.bios_btn)
        bios_row.addWidget(self.bios_clear_btn)
        bios_row.addWidget(self.bios_lbl, 1)
        lay.addLayout(bios_row)

        self.est_lbl = QLabel("")
        self.est_lbl.setObjectName("MutedHint")
        lay.addWidget(self.est_lbl)

        self.pbar = QProgressBar()
        self.pbar.setVisible(False)
        lay.addWidget(self.pbar)

        self.status_lbl = QLabel("")
        self.status_lbl.setObjectName("MutedHint")
        self.status_lbl.setWordWrap(True)
        lay.addWidget(self.status_lbl)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self.export_btn = QPushButton(t("exp_and_btn"))
        self.export_btn.setObjectName("AccentButton")
        self.export_btn.clicked.connect(self._start_or_cancel)
        self.close_btn = QPushButton(t("dlg_btn_close"))
        self.close_btn.clicked.connect(self.reject)
        btn_row.addWidget(self.export_btn)
        btn_row.addWidget(self.close_btn)
        lay.addLayout(btn_row)

        self._update_estimate()

    def _set_all_checked(self, checked: bool) -> None:
        for _pid, _pname, cb, pick_btn in self._plat_checks:
            cb.blockSignals(True)
            cb.setChecked(checked)
            cb.blockSignals(False)
            pick_btn.setVisible(checked)
        self._update_estimate()

    def _on_plat_toggled(self, _pid: int, cb: QCheckBox, pick_btn: QPushButton) -> None:
        pick_btn.setVisible(cb.isChecked())
        self._update_estimate()

    def _on_hidden_toggled(self) -> None:
        self._refresh_platform_labels()
        self._update_estimate()

    def _games_for_platform(self, pid: int) -> list[tuple[int, str, str]]:
        inc_hidden = self.inc_hidden_chk.isChecked()
        res: list[tuple[int, str, str]] = []
        for g in self._all_games:
            if int(g["hidden"] or 0) and not inc_hidden:
                continue
            rpid, _ = self._chain_to_root(int(g["platform_id"]))
            if rpid == pid:
                cover_abs = self.db.resolve(str(g["boxart_path"] or ""))
                res.append((int(g["id"]), str(g["title"]), cover_abs))
        return res

    def _refresh_platform_labels(self) -> None:
        inc_hidden = self.inc_hidden_chk.isChecked()
        totals: dict[int, int] = {int(p["id"]): 0 for p in self._root_plats}
        selected_counts: dict[int, int] = {int(p["id"]): 0 for p in self._root_plats}
        for g in self._all_games:
            if int(g["hidden"] or 0) and not inc_hidden:
                continue
            rpid, _ = self._chain_to_root(int(g["platform_id"]))
            if rpid in totals:
                totals[rpid] += 1
                sel_set = self._selected_game_ids_by_plat.get(rpid)
                if sel_set is None or int(g["id"]) in sel_set:
                    selected_counts[rpid] += 1
        for pid, pname, cb, _btn in self._plat_checks:
            tot = totals.get(pid, 0)
            if pid in self._selected_game_ids_by_plat:
                cb.setText(f"{pname} ({selected_counts.get(pid, 0)}/{tot})")
            else:
                cb.setText(f"{pname} ({tot})")

    def _open_game_picker(self, pid: int, pname: str) -> None:
        plat_games = self._games_for_platform(pid)
        cur_sel = self._selected_game_ids_by_plat.get(pid)
        dlg = _AndroidGamePickerDialog(self, pname, plat_games, cur_sel)
        if dlg.exec() == QDialog.Accepted:
            chosen = dlg.selected_game_ids()
            all_ids = {gid for gid, _t, _c in plat_games}
            if chosen == all_ids:
                self._selected_game_ids_by_plat.pop(pid, None)
            else:
                self._selected_game_ids_by_plat[pid] = chosen
            self._refresh_platform_labels()
            self._update_estimate()

    def _pick_bios(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(self, t("exp_and_bios_btn"), "", "Tutti (*.*)")
        if files:
            merged = list(dict.fromkeys(self._bios_files + files))
            self._bios_files = merged
            self.bios_clear_btn.setEnabled(True)
            self.bios_lbl.setText(t("exp_and_bios_count", n=len(self._bios_files)))
            self._update_estimate()

    def _clear_bios(self) -> None:
        self._bios_files = []
        self.bios_clear_btn.setEnabled(False)
        self.bios_lbl.setText(t("exp_and_bios_none"))
        self._update_estimate()

    def _collect_batches(self) -> tuple[list[dict], int, int]:
        selected = {pid: pname for pid, pname, cb, _btn in self._plat_checks if cb.isChecked()}
        if not selected:
            return [], 0, 0
        inc_hidden = self.inc_hidden_chk.isChecked()
        inc_videos = self.inc_videos_chk.isChecked()
        grouped: dict[int, list[dict]] = {pid: [] for pid in selected}
        total_bytes = sum(os.path.getsize(f) for f in self._bios_files if os.path.isfile(f)) * len(selected)
        total_games = 0

        for g in self._all_games:
            is_hid = bool(int(g["hidden"] or 0))
            if is_hid and not inc_hidden:
                continue
            rpid, sub_rel = self._chain_to_root(int(g["platform_id"]))
            if rpid not in grouped:
                continue
            sel_set = self._selected_game_ids_by_plat.get(rpid)
            if sel_set is not None and int(g["id"]) not in sel_set:
                continue

            rom_abs = self.db.resolve(str(g["rom_path"] or ""))
            if rom_abs and os.path.isfile(rom_abs):
                total_bytes += os.path.getsize(rom_abs)
                for comp in _companion_rom_files(rom_abs):
                    total_bytes += os.path.getsize(comp)

            extra_discs_abs: list[dict] = []
            try:
                discs_raw = json.loads((g["extra_discs"] if "extra_discs" in g.keys() else "[]") or "[]")
            except (ValueError, TypeError):
                discs_raw = []
            for d in discs_raw:
                dp = self.db.resolve(str(d.get("path") or ""))
                if dp and os.path.isfile(dp):
                    total_bytes += os.path.getsize(dp)
                    for comp in _companion_rom_files(dp):
                        total_bytes += os.path.getsize(comp)
                    extra_discs_abs.append({"label": d.get("label", "Disc"), "abs_path": dp})

            cover_abs = self.db.resolve(str(g["boxart_path"] or ""))
            logo_abs = self.db.resolve(str(g["logo_path"] or ""))
            shot_abs = self.db.resolve(str(g["screenshot_path"] or ""))
            for mp in (cover_abs, logo_abs, shot_abs):
                if mp and os.path.isfile(mp):
                    total_bytes += os.path.getsize(mp)

            extra_shots_abs: list[str] = []
            try:
                es_raw = json.loads((g["extra_screenshots"] if "extra_screenshots" in g.keys() else "[]") or "[]")
            except (ValueError, TypeError):
                es_raw = []
            for esp in es_raw:
                ep = self.db.resolve(str(esp or ""))
                if ep and os.path.isfile(ep):
                    total_bytes += os.path.getsize(ep)
                    extra_shots_abs.append(ep)

            video_abs = self.db.resolve(str(g["video_path"] or "")) if "video_path" in g.keys() else ""
            if inc_videos and video_abs and os.path.isfile(video_abs):
                total_bytes += os.path.getsize(video_abs)

            grouped[rpid].append(
                {
                    "title": str(g["title"]),
                    "subfolder": sub_rel,
                    "rom_abs": rom_abs,
                    "extra_discs": extra_discs_abs,
                    "release_year": g["release_year"],
                    "genre": g["genre"],
                    "developer": g["developer"],
                    "publisher": g["publisher"],
                    "players": g["players"],
                    "rating": g["rating"],
                    "description": g["description"],
                    "completion_status": g["completion_status"] if "completion_status" in g.keys() else "",
                    "favorite": bool(g["favorite"]),
                    "favorite_folders": self._fav_map.get(int(g["id"]), []),
                    "play_count": g["play_count"],
                    "play_time": g["play_time"] if "play_time" in g.keys() else 0,
                    "ra_game_id": g["ra_game_id"] if "ra_game_id" in g.keys() else None,
                    "ra_achievements_total": g["ra_achievements_total"] if "ra_achievements_total" in g.keys() else 0,
                    "ra_achievements_unlocked": g["ra_achievements_unlocked"] if "ra_achievements_unlocked" in g.keys() else 0,
                    "video_url": g["video_url"] if "video_url" in g.keys() else "",
                    "logo_crop": bool(g["logo_crop"]) if "logo_crop" in g.keys() else False,
                    "hidden": is_hid,
                    "cover_abs": cover_abs,
                    "logo_abs": logo_abs,
                    "shot_abs": shot_abs,
                    "extra_shots_abs": extra_shots_abs,
                    "video_abs": video_abs,
                }
            )
            total_games += 1

        batches = []
        for pid, pname, cb, _btn in self._plat_checks:
            if cb.isChecked() and grouped.get(pid):
                p_row = self._plat_by_id[pid]
                batches.append(
                    {
                        "name": pname,
                        "sort_order": p_row["sort_order"] if "sort_order" in p_row.keys() else 0,
                        "games": grouped[pid],
                    }
                )
        return batches, total_games, total_bytes

    def _update_estimate(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        batches, total_games, total_bytes = self._collect_batches()
        self.est_lbl.setText(t("exp_and_est", size=_fmt_size(total_bytes), games=total_games))
        self.export_btn.setEnabled(bool(batches) and total_games > 0)

    def _start_or_cancel(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.request_cancel()
            self.export_btn.setEnabled(False)
            return
        batches, total_games, _ = self._collect_batches()
        if not batches or total_games <= 0:
            return
        default_name = f"EasyLauncher_Android_{time.strftime('%Y%m%d_%H%M')}.zip"
        zip_path, _ = QFileDialog.getSaveFileName(
            self,
            t("exp_and_save_title"),
            default_name,
            "ZIP (*.zip)",
        )
        if not zip_path:
            return
        if not zip_path.lower().endswith(".zip"):
            zip_path += ".zip"

        self.pbar.setRange(0, max(1, total_games))
        self.pbar.setValue(0)
        self.pbar.setVisible(True)
        self.status_lbl.setText(t("exp_and_progress", done=0, total=total_games, plat=batches[0]["name"]))
        self.sel_all_btn.setEnabled(False)
        self.sel_none_btn.setEnabled(False)
        self.plat_scroll.setEnabled(False)
        self.inc_videos_chk.setEnabled(False)
        self.inc_hidden_chk.setEnabled(False)
        self.bios_btn.setEnabled(False)
        self.bios_clear_btn.setEnabled(False)
        self.export_btn.setText(t("exp_and_cancel"))

        self._worker = _AndroidExportWorker(
            zip_path,
            batches,
            list(self._bios_files),
            self.inc_videos_chk.isChecked(),
        )
        self._worker.progress.connect(self._on_progress)
        self._worker.finished_export.connect(lambda exp, canc, err: self._on_finished(exp, canc, err, zip_path))
        self._worker.start()

    def _on_progress(self, done: int, total: int, plat_name: str) -> None:
        self.pbar.setValue(done)
        self.status_lbl.setText(t("exp_and_progress", done=done, total=total, plat=plat_name))

    def _on_finished(self, exported: int, cancelled: bool, err: str, zip_path: str) -> None:
        self.sel_all_btn.setEnabled(True)
        self.sel_none_btn.setEnabled(True)
        self.plat_scroll.setEnabled(True)
        self.inc_videos_chk.setEnabled(True)
        self.inc_hidden_chk.setEnabled(True)
        self.bios_btn.setEnabled(True)
        self.bios_clear_btn.setEnabled(bool(self._bios_files))
        self.export_btn.setText(t("exp_and_btn"))
        self.pbar.setVisible(False)
        self._update_estimate()

        if err:
            self.status_lbl.setText(t("exp_and_err", err=err))
            QMessageBox.warning(self, t("exp_and_title"), t("exp_and_err", err=err))
        elif cancelled:
            self.status_lbl.setText(t("exp_and_cancelled"))
        else:
            msg = t("exp_and_done", games=exported, path=zip_path)
            self.status_lbl.setText(msg.replace("\n", " "))
            QMessageBox.information(self, t("exp_and_title"), msg)

    def reject(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.request_cancel()
            self._worker.wait(2000)
        super().reject()
