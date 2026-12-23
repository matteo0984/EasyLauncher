"""
dialogs/media_helpers.py - Helper grafici per drag-and-drop immagini, anteprime e browser laterale.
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
    QMessageBox,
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
from i18n import get_lang, t, t
from scraper import ScraperManager


def _browse_row(parent: QWidget, initial: str, choose_dir: bool = False,
                file_filter: str = "Tutti i file (*.*)", default_dir: str = "",
                prefer_default: bool = False) -> tuple[QWidget, QLineEdit]:
    """Riga con QLineEdit + pulsante Sfoglia..."""
    box = QWidget(parent)
    lay = QHBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(6)
    edit = QLineEdit(initial, box)
    btn = QPushButton(t("mh_browse"), box)

    def pick() -> None:
        cur = edit.text().strip()
        if prefer_default and default_dir and os.path.isdir(default_dir):
            start = default_dir
        elif cur:
            start = cur
        elif default_dir and os.path.isdir(default_dir):
            start = default_dir
        else:
            start = parent.window().property("app_root") or ""
        if choose_dir:
            res = QFileDialog.getExistingDirectory(parent, t("mh_select_folder"), start)
        else:
            res, _ = QFileDialog.getOpenFileName(parent, t("mh_select_file"), start, file_filter)
        if res:
            edit.setText(os.path.normpath(res))

    btn.clicked.connect(pick)
    lay.addWidget(edit, 1)
    lay.addWidget(btn)
    return box, edit


def ask_yes_no(
    parent: Optional[QWidget],
    title: str,
    text: str,
    default: QMessageBox.StandardButton = QMessageBox.Yes,
) -> bool:
    """Mostra una richiesta Sì/No con i pulsanti tradotti nella lingua corrente."""
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Question)
    box.setWindowTitle(title)
    box.setText(text)
    box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
    box.setDefaultButton(default)
    box.setButtonText(QMessageBox.Yes, t("btn_yes"))
    box.setButtonText(QMessageBox.No, t("btn_no"))
    return box.exec() == QMessageBox.Yes


def attach_unsaved_guard(dlg: QDialog, is_dirty_fn, on_save_fn) -> None:
    """Chiede conferma di salvataggio prima di chiudere un QDialog con modifiche non salvate."""
    orig_reject = dlg.reject

    def _guarded_reject() -> None:
        if is_dirty_fn():
            box = QMessageBox(dlg)
            box.setIcon(QMessageBox.Question)
            box.setWindowTitle(t("ge_unsaved_title"))
            box.setText(t("ge_unsaved_msg"))
            box.setStandardButtons(QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel)
            box.setDefaultButton(QMessageBox.Yes)
            box.setButtonText(QMessageBox.Yes, t("btn_yes"))
            box.setButtonText(QMessageBox.No, t("btn_no"))
            box.setButtonText(QMessageBox.Cancel, t("btn_cancel_short"))
            ans = box.exec()
            if ans == QMessageBox.Cancel:
                return
            if ans == QMessageBox.Yes:
                on_save_fn()
                return
        orig_reject()

    dlg.reject = _guarded_reject  # type: ignore[method-assign]


def make_trash_icon(size: int = 16) -> QIcon:
    """Icona cestino SVG vettoriale con stato normale e disabilitato."""
    from PySide6.QtCore import QByteArray
    from PySide6.QtSvg import QSvgRenderer

    def _render(color: str) -> QPixmap:
        svg = (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" '
            f'fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
            '<polyline points="3 6 5 6 21 6"/>'
            '<path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/>'
            '<line x1="10" y1="11" x2="10" y2="17"/>'
            '<line x1="14" y1="11" x2="14" y2="17"/>'
            '</svg>'
        ).encode("utf-8")
        pm = QPixmap(size, size)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        QSvgRenderer(QByteArray(svg)).render(p)
        p.end()
        return pm

    ico = QIcon()
    ico.addPixmap(_render("#cbd5e1"), QIcon.Normal)
    ico.addPixmap(_render("#475569"), QIcon.Disabled)
    return ico


def make_android_export_icon(size: int = 20) -> QIcon:
    """Icona esportazione: schermo PC con simbolo Windows -> freccia -> robottino verde Android."""
    from PySide6.QtCore import QByteArray, QRectF
    from PySide6.QtSvg import QSvgRenderer

    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="44" height="20" viewBox="0 0 44 20">'
        # Schermo PC a sinistra con simbolo Windows al centro
        '<rect x="1" y="2" width="16" height="12" rx="1.8" fill="#1e293b" stroke="#94a3b8" stroke-width="1.3"/>'
        '<rect x="7" y="14.2" width="4" height="2.2" fill="#94a3b8"/>'
        '<rect x="4.8" y="16.5" width="8.4" height="1.5" rx="0.7" fill="#94a3b8"/>'
        '<rect x="5.3" y="4.5" width="3.3" height="3.1" fill="#00a4ef"/>'
        '<rect x="9.4" y="4.5" width="3.3" height="3.1" fill="#00a4ef"/>'
        '<rect x="5.3" y="8.4" width="3.3" height="3.1" fill="#00a4ef"/>'
        '<rect x="9.4" y="8.4" width="3.3" height="3.1" fill="#00a4ef"/>'
        # Freccia arancione verso destra (indica Android)
        '<line x1="19" y1="10" x2="25.5" y2="10" stroke="#f58a1f" stroke-width="1.8" stroke-linecap="round"/>'
        '<polyline points="23.2,7.2 26.2,10 23.2,12.8" fill="none" stroke="#f58a1f" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>'
        # Robottino verde Android a destra
        '<path d="M30.2 7.8a5.4 5.4 0 0 1 10.8 0v0.5H30.2z" fill="#3ddc84"/>'
        '<line x1="32.4" y1="3.4" x2="33.7" y2="5.6" stroke="#3ddc84" stroke-width="1.4" stroke-linecap="round"/>'
        '<line x1="38.8" y1="3.4" x2="37.5" y2="5.6" stroke="#3ddc84" stroke-width="1.4" stroke-linecap="round"/>'
        '<circle cx="33.5" cy="6.4" r="0.85" fill="#111622"/>'
        '<circle cx="37.7" cy="6.4" r="0.85" fill="#111622"/>'
        '<rect x="30.2" y="9.3" width="10.8" height="7.2" rx="1.5" fill="#3ddc84"/>'
        '<rect x="27.9" y="9.5" width="1.7" height="5.2" rx="0.85" fill="#3ddc84"/>'
        '<rect x="41.6" y="9.5" width="1.7" height="5.2" rx="0.85" fill="#3ddc84"/>'
        '</svg>'
    ).encode("utf-8")

    total_w = max(36, int(round(size * 2.2)))
    pm = QPixmap(total_w, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    QSvgRenderer(QByteArray(svg)).render(p, QRectF(0, 0, total_w, size))
    p.end()
    return QIcon(pm)


def make_edit_icon(size: int = 16) -> QIcon:
    """Icona matita (modifica) SVG vettoriale con stato normale e disabilitato."""
    from PySide6.QtCore import QByteArray
    from PySide6.QtSvg import QSvgRenderer

    def _render(color: str) -> QPixmap:
        svg = (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" '
            f'fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
            '<path d="M12 20h9"/>'
            '<path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4Z"/>'
            '</svg>'
        ).encode("utf-8")
        pm = QPixmap(size, size)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        QSvgRenderer(QByteArray(svg)).render(p)
        p.end()
        return pm

    ico = QIcon()
    ico.addPixmap(_render("#cbd5e1"), QIcon.Normal)
    ico.addPixmap(_render("#475569"), QIcon.Disabled)
    return ico


def _make_eye_icon(crossed: bool = False, color: str = "#cbd5e1", size: int = 16) -> QIcon:
    from PySide6.QtCore import QByteArray
    from PySide6.QtSvg import QSvgRenderer

    paths = (
        '<path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94"/>'
        '<path d="M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19"/>'
        '<path d="M14.12 14.12a3 3 0 1 1-4.24-4.24"/>'
        '<line x1="1" y1="1" x2="23" y2="23"/>'
        if crossed
        else '<path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/>'
        '<circle cx="12" cy="12" r="3"/>'
    )
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" '
        f'fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
        f"{paths}</svg>"
    ).encode("utf-8")
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    QSvgRenderer(QByteArray(svg)).render(p)
    p.end()
    return QIcon(pm)


def _password_row(parent: QWidget, edit: QLineEdit) -> QWidget:
    """Avvolge un QLineEdit segreto con il pulsante mostra/nascondi."""
    edit.setEchoMode(QLineEdit.Password)
    box = QWidget(parent)
    lay = QHBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(6)
    eye_icon_open = _make_eye_icon(crossed=False, color="#cbd5e1", size=16)
    eye_icon_closed = _make_eye_icon(crossed=True, color="#f58a1f", size=16)
    eye_btn = QPushButton("", box)
    eye_btn.setIcon(eye_icon_open)
    eye_btn.setIconSize(QSize(16, 16))
    eye_btn.setCheckable(True)
    eye_btn.setFixedSize(32, 28)
    eye_btn.setCursor(Qt.PointingHandCursor)
    eye_btn.setStyleSheet("QPushButton { min-width: 0px; padding: 0px; }")
    eye_btn.setToolTip(t("mh_show_hide"))

    def _on_eye_toggled(checked: bool) -> None:
        edit.setEchoMode(QLineEdit.Normal if checked else QLineEdit.Password)
        eye_btn.setIcon(eye_icon_closed if checked else eye_icon_open)

    eye_btn.toggled.connect(_on_eye_toggled)
    lay.addWidget(edit, 1)
    lay.addWidget(eye_btn)
    return box


def _has_droppable_image(mime) -> bool:
    if mime is None:
        return False
    if mime.hasImage() or mime.hasUrls() or mime.hasHtml():
        return True
    if mime.hasText() and mime.text().strip().startswith(("http://", "https://", "data:image/")):
        return True
    return False


def _save_drop_bytes(raw: bytes, ext: str = ".png") -> str:
    import tempfile
    import uuid
    img = QImage.fromData(raw)
    if img.isNull():
        return ""
    if ext not in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"):
        ext = ".png"
    out = os.path.join(tempfile.gettempdir(), f"easylauncher_drop_{uuid.uuid4().hex[:10]}{ext}")
    with open(out, "wb") as f:
        f.write(raw)
    return out


def _extract_dropped_image(mime) -> str:
    """Estrae un'immagine da QMimeData (Chrome HTML/URL, file locale, data URI o QImage) e restituisce un percorso su disco."""
    import base64
    import hashlib
    import html as _html
    import tempfile
    import uuid
    from urllib.parse import parse_qs, urlparse

    if mime is None:
        return ""

    candidates: list[str] = []
    if mime.hasUrls():
        for u in mime.urls():
            if u.isLocalFile():
                lp = u.toLocalFile()
                if lp and os.path.isfile(lp) and not QImage(lp).isNull():
                    return lp
            s = u.toString()
            if s:
                if "imgurl=" in s:
                    qs = parse_qs(urlparse(s).query)
                    for iu in qs.get("imgurl", []):
                        if iu:
                            candidates.append(iu)
                candidates.append(s)

    if mime.hasHtml():
        raw_html = _html.unescape(mime.html())
        for m in re.finditer(r'<img[^>]+src=["\']([^"\']+)["\']', raw_html, re.I):
            src = m.group(1).strip()
            if src:
                candidates.append(src)

    if mime.hasText():
        txt = mime.text().strip()
        if txt.startswith(("http://", "https://", "data:image/")):
            candidates.append(txt)

    # Priorità a URL http/https reali rispetto a data:image thumbnail
    http_cands = [c for c in candidates if c.startswith(("http://", "https://")) and "google.com/imgres" not in c]
    data_cands = [c for c in candidates if c.startswith("data:image/")]

    for url in http_cands:
        try:
            r = requests.get(
                url,
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                    "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
                },
                timeout=8,
            )
            if r.ok and r.content:
                ctype = (r.headers.get("Content-Type") or "").lower()
                ext = ".jpg" if "jpeg" in ctype or url.lower().endswith((".jpg", ".jpeg")) else (
                    ".webp" if "webp" in ctype or url.lower().endswith(".webp") else ".png"
                )
                saved = _save_drop_bytes(r.content, ext)
                if saved:
                    return saved
        except Exception:
            continue

    for d_uri in data_cands:
        try:
            header, b64 = d_uri.split(",", 1)
            raw = base64.b64decode(b64)
            ext = ".jpg" if "jpeg" in header.lower() else (".webp" if "webp" in header.lower() else ".png")
            saved = _save_drop_bytes(raw, ext)
            if saved:
                return saved
        except Exception:
            continue

    if mime.hasImage():
        try:
            img = QImage(mime.imageData())
            if not img.isNull():
                out = os.path.join(tempfile.gettempdir(), f"easylauncher_drop_{uuid.uuid4().hex[:10]}.png")
                if img.save(out, "PNG"):
                    return out
        except Exception:
            pass

    return ""


class _DropImageCard(QFrame):
    """QFrame che accetta drag-and-drop di immagini da Chrome o dal file system."""

    image_dropped = Signal(str)

    def __init__(self, parent: Optional[QWidget] = None, normal_style: str = "", hover_style: str = ""):
        super().__init__(parent)
        self._normal_style = normal_style
        self._hover_style = hover_style
        self.setAcceptDrops(True)
        if normal_style:
            self.setStyleSheet(normal_style)

    def dragEnterEvent(self, event) -> None:
        if _has_droppable_image(event.mimeData()):
            event.acceptProposedAction()
            if self._hover_style:
                self.setStyleSheet(self._hover_style)
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:
        if self._normal_style:
            self.setStyleSheet(self._normal_style)
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:
        if self._normal_style:
            self.setStyleSheet(self._normal_style)
        path = _extract_dropped_image(event.mimeData())
        if path:
            self.image_dropped.emit(path)
            event.acceptProposedAction()
        else:
            event.ignore()


def _close_side_by_side_browser(dialog: QWidget) -> None:
    """Chiude solo le finestre browser aperte da questo dialog e ripristina la geometria originale."""
    watch_t = getattr(dialog, "_browser_watch_timer", None)
    if watch_t is not None:
        try:
            watch_t.stop()
        except Exception:
            pass
    hwnds = getattr(dialog, "_opened_browser_hwnds", None)
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            user32 = ctypes.windll.user32
            if hwnds:
                for hwnd in list(hwnds):
                    if user32.IsWindow(hwnd):
                        user32.SetWindowPos(wintypes.HWND(hwnd), wintypes.HWND(-2), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)
                        user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
                hwnds.clear()
            if dialog.winId():
                user32.SetWindowPos(wintypes.HWND(int(dialog.winId())), wintypes.HWND(-2), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)
        except Exception:
            pass
    pre_geom = getattr(dialog, "_pre_browser_geom", None)
    if pre_geom is not None:
        try:
            dialog.setGeometry(pre_geom)
        except Exception:
            pass
        dialog._pre_browser_geom = None
    cb = getattr(dialog, "_browser_state_cb", None)
    if callable(cb):
        try:
            cb(False)
        except Exception:
            pass


def _open_browser_side_by_side(dialog: QWidget, query: str) -> None:
    """Apre Google Immagini nel browser predefinito (Chrome/Edge/Firefox/Brave/Opera) affiancato a sinistra e sposta EasyLauncher a destra."""
    import shlex
    import subprocess
    from urllib.parse import quote_plus
    from PySide6.QtWidgets import QApplication

    url = f"https://www.google.com/search?tbm=isch&q={quote_plus(query.strip())}"
    screen = QApplication.screenAt(dialog.frameGeometry().center()) or QApplication.primaryScreen()
    avail = screen.availableGeometry() if screen else None

    if not getattr(dialog, "_browser_cleanup_hooked", False) and hasattr(dialog, "finished"):
        dialog._browser_cleanup_hooked = True
        dialog.finished.connect(lambda _res: _close_side_by_side_browser(dialog))

    cb = getattr(dialog, "_browser_state_cb", None)
    if callable(cb):
        try:
            cb(True)
        except Exception:
            pass

    if avail is not None:
        if getattr(dialog, "_pre_browser_geom", None) is None:
            dialog._pre_browser_geom = dialog.geometry()
        half_w = avail.width() // 2
        frame_top = max(30, dialog.geometry().y() - dialog.frameGeometry().y())
        frame_side = max(0, dialog.geometry().x() - dialog.frameGeometry().x())
        right_x = avail.x() + half_w + frame_side
        right_y = avail.y() + frame_top
        right_w = max(480, avail.width() - half_w - 2 * frame_side)
        right_h = max(480, avail.height() - frame_top - frame_side)
        dialog.setGeometry(right_x, right_y, right_w, right_h)
        if os.name == "nt":
            try:
                import ctypes
                from ctypes import wintypes
                ctypes.windll.user32.SetWindowPos(wintypes.HWND(int(dialog.winId())), wintypes.HWND(-1), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)
            except Exception:
                pass

    before_hwnds: set[int] = set()
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            user32 = ctypes.windll.user32

            @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
            def _snap_before_cb(hwnd, _lp):
                if user32.IsWindowVisible(hwnd):
                    cls = ctypes.create_unicode_buffer(128)
                    user32.GetClassNameW(hwnd, cls, 128)
                    if cls.value in ("Chrome_WidgetWin_1", "MozillaWindowClass"):
                        before_hwnds.add(int(hwnd))
                return True

            user32.EnumWindows(_snap_before_cb, 0)
        except Exception:
            pass

    browser_exe = ""
    if os.name == "nt":
        try:
            import winreg
            prog_id = ""
            for reg_sub in (
                r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoiceLatest\ProgId",
                r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice",
                r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\http\UserChoiceLatest\ProgId",
                r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\http\UserChoice",
            ):
                try:
                    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, reg_sub) as k:
                        prog_id, _ = winreg.QueryValueEx(k, "ProgId")
                        if prog_id:
                            break
                except OSError:
                    continue
            if prog_id:
                with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, rf"{prog_id}\shell\open\command") as ck:
                    cmd_str, _ = winreg.QueryValueEx(ck, "")
                parts = shlex.split(cmd_str, posix=False)
                if parts:
                    cand = parts[0].strip('"')
                    if os.path.isfile(cand):
                        browser_exe = cand
        except Exception:
            pass

    if not browser_exe:
        for cand in (
            shutil.which("chrome"),
            shutil.which("firefox"),
            shutil.which("msedge"),
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
            r"C:\Program Files\Mozilla Firefox\firefox.exe",
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        ):
            if cand and os.path.isfile(cand):
                browser_exe = cand
                break

    dpr = float(screen.devicePixelRatio()) if screen else 1.0
    lx_dip = avail.x() if avail is not None else 0
    ly_dip = avail.y() if avail is not None else 0
    lw_dip = max(480, avail.width() // 2) if avail is not None else 700
    lh_dip = avail.height() if avail is not None else 700

    lx = int(round(lx_dip * dpr)) - 7
    ly = int(round(ly_dip * dpr))
    lw = int(round(lw_dip * dpr)) + 14
    lh = int(round(lh_dip * dpr)) + 7

    target_exe_name = os.path.basename(browser_exe).lower() if browser_exe else ""
    is_firefox = any(f in target_exe_name for f in ("firefox", "librewolf", "waterfox"))
    if browser_exe:
        args = [browser_exe, "-new-window" if is_firefox else "--new-window"]
        if not is_firefox and avail is not None:
            args.extend([f"--window-position={lx_dip},{ly_dip}", f"--window-size={lw_dip},{lh_dip}"])
        args.append(url)
        try:
            subprocess.Popen(args)
        except Exception:
            QDesktopServices.openUrl(QUrl(url))
    else:
        QDesktopServices.openUrl(QUrl(url))

    if avail is not None and os.name == "nt":
        def _snap_browser_left() -> None:
            try:
                import ctypes
                from ctypes import wintypes

                user32 = ctypes.windll.user32
                kernel32 = ctypes.windll.kernel32
                own_hwnd = int(dialog.winId())
                found: list[int] = []

                @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
                def _enum_cb(hwnd, _lp):
                    if hwnd == own_hwnd or not user32.IsWindowVisible(hwnd):
                        return True
                    cls = ctypes.create_unicode_buffer(128)
                    user32.GetClassNameW(hwnd, cls, 128)
                    if cls.value not in ("Chrome_WidgetWin_1", "MozillaWindowClass"):
                        return True
                    length = user32.GetWindowTextLengthW(hwnd)
                    if length <= 0:
                        return True
                    title_buf = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(hwnd, title_buf, length + 1)
                    title_low = title_buf.value.lower()
                    # Verifica che appartenga davvero al browser (esclude Electron/Antigravity/altre app)
                    pid = wintypes.DWORD(0)
                    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                    proc_name = ""
                    h_proc = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
                    if h_proc:
                        try:
                            p_buf = ctypes.create_unicode_buffer(512)
                            sz = wintypes.DWORD(512)
                            if kernel32.QueryFullProcessImageNameW(h_proc, 0, p_buf, ctypes.byref(sz)):
                                proc_name = os.path.basename(p_buf.value).lower()
                        finally:
                            kernel32.CloseHandle(h_proc)
                    if target_exe_name and proc_name != target_exe_name:
                        return True
                    if not target_exe_name and not any(
                        b in proc_name for b in ("chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "vivaldi.exe")
                    ):
                        return True
                    is_new = int(hwnd) not in before_hwnds
                    if is_new and "google" in title_low:
                        found.insert(0, hwnd)
                        return False
                    if is_new or "google" in title_low or not found:
                        found.append(hwnd)
                    return True

                user32.EnumWindows(_enum_cb, 0)
                if found:
                    target = found[0]
                    opened = getattr(dialog, "_opened_browser_hwnds", None)
                    if opened is None:
                        opened = []
                        dialog._opened_browser_hwnds = opened
                    if int(target) not in opened:
                        opened.append(int(target))
                    user32.ShowWindow(target, 9)  # SW_RESTORE
                    user32.SetWindowPos(wintypes.HWND(int(target)), wintypes.HWND(-1), lx, ly, lw, lh, 0x0040)
            except Exception:
                pass

        QTimer.singleShot(650, _snap_browser_left)
        QTimer.singleShot(1400, _snap_browser_left)

        def _check_browser_alive() -> None:
            hwnds = getattr(dialog, "_opened_browser_hwnds", None)
            if not hwnds:
                return
            try:
                import ctypes
                user32 = ctypes.windll.user32
                if not any(user32.IsWindow(h) and user32.IsWindowVisible(h) for h in hwnds):
                    _close_side_by_side_browser(dialog)
            except Exception:
                pass

        watch_t = getattr(dialog, "_browser_watch_timer", None)
        if watch_t is None:
            watch_t = QTimer(dialog)
            watch_t.setInterval(800)
            watch_t.timeout.connect(_check_browser_alive)
            dialog._browser_watch_timer = watch_t
        QTimer.singleShot(1800, watch_t.start)



def _find_orig_logo(logo_path: str) -> str:
    if not logo_path or not os.path.isfile(logo_path):
        return ""
    folder = os.path.dirname(logo_path)
    for ext in IMAGE_EXTS:
        cand = os.path.join(folder, f"_platform_logo_orig{ext}")
        if os.path.isfile(cand) and not _looks_like_white_bg_logo(cand):
            return cand
    return ""


def _looks_like_white_bg_logo(path: str) -> bool:
    if not path or not os.path.isfile(path):
        return False
    img = QImage(path)
    if img.isNull() or img.width() < 8 or img.height() < 8:
        return False
    if img.width() > 256 or img.height() > 256:
        img = img.scaled(256, 256, Qt.KeepAspectRatio, Qt.FastTransformation)
    img = img.convertToFormat(QImage.Format_ARGB32)
    w, h = img.width(), img.height()
    # Controlla i punti medi dei 4 lati (funziona sia su rettangolo pieno che arrotondato)
    samples = [
        (w // 2, min(2, h - 1)),
        (w // 2, max(0, h - 3)),
        (min(2, w - 1), h // 2),
        (max(0, w - 3), h // 2),
    ]
    for x, y in samples:
        c = img.pixelColor(x, y)
        if c.alpha() < 240 or c.red() < 242 or c.green() < 242 or c.blue() < 242:
            return False
    return True


def _strip_white_bg_logo(src_path: str, out_path: str) -> bool:
    from collections import deque

    img = QImage(src_path)
    if img.isNull():
        return False
    if max(img.width(), img.height()) > 1000:
        img = img.scaled(1000, 1000, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    img = img.convertToFormat(QImage.Format_ARGB32)
    w, h = img.width(), img.height()
    buf = memoryview(img.bits())

    def _is_removable(idx: int) -> bool:
        b = buf[idx]
        g = buf[idx + 1]
        r = buf[idx + 2]
        a = buf[idx + 3]
        return a < 16 or (r >= 240 and g >= 240 and b >= 240)

    visited = bytearray(w * h)
    q: deque[tuple[int, int]] = deque()
    for x in range(w):
        for y in (0, h - 1):
            p = y * w + x
            if not visited[p] and _is_removable(p * 4):
                visited[p] = 1
                q.append((x, y))
    for y in range(1, h - 1):
        for x in (0, w - 1):
            p = y * w + x
            if not visited[p] and _is_removable(p * 4):
                visited[p] = 1
                q.append((x, y))

    while q:
        cx, cy = q.popleft()
        idx = (cy * w + cx) * 4
        buf[idx + 3] = 0
        if cx > 0:
            np = cy * w + (cx - 1)
            if not visited[np] and _is_removable(np * 4):
                visited[np] = 1
                q.append((cx - 1, cy))
        if cx + 1 < w:
            np = cy * w + (cx + 1)
            if not visited[np] and _is_removable(np * 4):
                visited[np] = 1
                q.append((cx + 1, cy))
        if cy > 0:
            np = (cy - 1) * w + cx
            if not visited[np] and _is_removable(np * 4):
                visited[np] = 1
                q.append((cx, cy - 1))
        if cy + 1 < h:
            np = (cy + 1) * w + cx
            if not visited[np] and _is_removable(np * 4):
                visited[np] = 1
                q.append((cx, cy + 1))

    buf.release()
    img = _trim_transparent_margins(img)
    return img.save(out_path, "PNG")


def _trim_transparent_margins(img: QImage) -> QImage:
    if img.isNull():
        return img
    img = img.convertToFormat(QImage.Format_ARGB32)
    w, h = img.width(), img.height()
    buf = memoryview(img.bits())
    min_x, min_y, max_x, max_y = w, h, -1, -1
    try:
        for y in range(h):
            row_off = y * w * 4
            for x in range(w):
                if buf[row_off + x * 4 + 3] > 8:
                    if x < min_x:
                        min_x = x
                    if x > max_x:
                        max_x = x
                    if y < min_y:
                        min_y = y
                    if y > max_y:
                        max_y = y
    finally:
        buf.release()
    if max_x >= min_x and max_y >= min_y:
        return img.copy(min_x, min_y, max_x - min_x + 1, max_y - min_y + 1)
    return img




class _ScaledPreviewLabel(QLabel):
    """QLabel che ridimensiona sempre l'anteprima intera adattandosi allo spazio disponibile senza tagli."""

    def __init__(self, placeholder: str = "Nessuna anteprima", parent: Optional[QWidget] = None):
        super().__init__(placeholder, parent)
        self._placeholder = placeholder
        self._orig_pixmap: Optional[QPixmap] = None
        self.setAlignment(Qt.AlignCenter)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.setMinimumSize(120, 80)

    def setPlaceholder(self, text: str) -> None:
        self._placeholder = text
        if self._orig_pixmap is None:
            self.setText(text)
            self.update()

    def setPreviewPixmap(self, pm: Optional[QPixmap]) -> None:
        self._orig_pixmap = pm if (pm is not None and not pm.isNull()) else None
        self.setText("" if self._orig_pixmap is not None else self._placeholder)
        self.update()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self._orig_pixmap is None:
            return
        r = self.contentsRect()
        avail_w = max(1, r.width() - 8)
        avail_h = max(1, r.height() - 8)
        scaled = self._orig_pixmap.scaled(avail_w, avail_h, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        x = r.x() + (r.width() - scaled.width()) // 2
        y = r.y() + (r.height() - scaled.height()) // 2
        painter = QPainter(self)
        painter.drawPixmap(x, y, scaled)


class _BannerPositionPreview(QLabel):
    """Anteprima Logo / Locandina che riempie il riquadro e permette di trascinare l'immagine per scegliere la porzione."""

    offsets_changed = Signal()

    def __init__(self, placeholder: str = "Trascina qui l'immagine\n(da Chrome o dal PC)", parent: Optional[QWidget] = None):
        super().__init__(placeholder, parent)
        self._placeholder = placeholder
        self._orig_pixmap: Optional[QPixmap] = None
        self.offset_x: float = 0.5
        self.offset_y: float = 0.0
        self._crop_mode: bool = False
        self._dragging: bool = False
        self._last_pos = None
        self.setAlignment(Qt.AlignCenter)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.setMinimumSize(120, 145)

    def setOffsets(self, ox: float, oy: float) -> None:
        self.offset_x = max(0.0, min(1.0, float(ox)))
        self.offset_y = max(0.0, min(1.0, float(oy)))
        self.update()

    def setCropMode(self, crop: bool) -> None:
        self._crop_mode = bool(crop)
        self._update_cursor()
        self.update()

    def setPlaceholder(self, text: str) -> None:
        self._placeholder = text
        if self._orig_pixmap is None:
            self.setText(text)
            self.update()

    def setPreviewPixmap(self, pm: Optional[QPixmap]) -> None:
        self._orig_pixmap = pm if (pm is not None and not pm.isNull()) else None
        self.setText("" if self._orig_pixmap is not None else self._placeholder)
        self._update_cursor()
        self.update()

    def _scaled_and_frame(self) -> tuple[Optional[QPixmap], QRect]:
        r = self.contentsRect().adjusted(3, 3, -3, -3)
        if self._orig_pixmap is None or r.width() <= 4 or r.height() <= 4:
            return None, r
        if self._crop_mode:
            scaled = self._orig_pixmap.scaledToWidth(r.width(), Qt.SmoothTransformation)
        else:
            scaled = self._orig_pixmap.scaled(r.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation)
        return scaled, r

    def _update_cursor(self) -> None:
        scaled, r = self._scaled_and_frame()
        can_pan = self._crop_mode and scaled is not None and scaled.height() > r.height() + 1
        self.setCursor(Qt.OpenHandCursor if can_pan else Qt.ArrowCursor)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_cursor()

    def mousePressEvent(self, event) -> None:
        if self._crop_mode and event.button() == Qt.LeftButton and self._orig_pixmap is not None:
            scaled, r = self._scaled_and_frame()
            if scaled is not None and scaled.height() > r.height() + 1:
                self._dragging = True
                self._last_pos = event.position()
                self.setCursor(Qt.ClosedHandCursor)
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._dragging and self._last_pos is not None:
            scaled, r = self._scaled_and_frame()
            if scaled is not None:
                cur = event.position()
                dy = cur.y() - self._last_pos.y()
                self._last_pos = cur
                max_y = max(0, scaled.height() - r.height())
                if max_y > 0:
                    self.offset_y = max(0.0, min(1.0, self.offset_y - dy / max_y))
                    self.offsets_changed.emit()
                self.update()
                event.accept()
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._dragging and event.button() == Qt.LeftButton:
            self._dragging = False
            self._last_pos = None
            self._update_cursor()
            self.offsets_changed.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        scaled, r = self._scaled_and_frame()
        if scaled is None:
            return
        painter = QPainter(self)
        if self._crop_mode and scaled.height() > r.height() + 1:
            crop_y = max(0, int(round((scaled.height() - r.height()) * self.offset_y)))
            painter.drawPixmap(r.x(), r.y(), scaled, 0, crop_y, r.width(), r.height())
            painter.setPen(QColor(255, 255, 255, 190))
            painter.fillRect(r.x(), r.bottom() - 18, r.width(), 19, QColor(12, 14, 20, 155))
            painter.drawText(r.adjusted(4, r.height() - 18, -4, 0), Qt.AlignCenter, t("ge_logo_drag_hint"))
        else:
            x = r.x() + (r.width() - scaled.width()) // 2
            y = r.y() + (r.height() - scaled.height()) // 2
            painter.drawPixmap(x, y, scaled)
        painter.end()


KNOWN_RETROARCH_CORES: list[tuple[str, str]] = [
    ("FCEUmm (NES)", "fceumm_libretro.dll"),
    ("Nestopia UE (NES)", "nestopia_libretro.dll"),
    ("Snes9x (SNES)", "snes9x_libretro.dll"),
    ("bsnes (SNES)", "bsnes_libretro.dll"),
    ("Gambatte (GB / GBC)", "gambatte_libretro.dll"),
    ("SameBoy (GB / GBC)", "sameboy_libretro.dll"),
    ("mGBA (GBA / GB / GBC)", "mgba_libretro.dll"),
    ("Mupen64Plus-Next (N64)", "mupen64plus_next_libretro.dll"),
    ("ParaLLEl N64 (N64)", "parallel_n64_libretro.dll"),
    ("melonDS (NDS)", "melonds_libretro.dll"),
    ("DeSmuME (NDS)", "desmume_libretro.dll"),
    ("Citra (3DS)", "citra_libretro.dll"),
    ("Dolphin (GameCube / Wii)", "dolphin_libretro.dll"),
    ("PCSX ReARMed (PS1)", "pcsx_rearmed_libretro.dll"),
    ("SwanStation (PS1)", "swanstation_libretro.dll"),
    ("Beetle PSX HW (PS1)", "mednafen_psx_hw_libretro.dll"),
    ("PCSX2 / LRPS2 (PS2)", "pcsx2_libretro.dll"),
    ("PPSSPP (PSP)", "ppsspp_libretro.dll"),
    ("Genesis Plus GX (SMS / MD / GG / SCD)", "genesis_plus_gx_libretro.dll"),
    ("PicoDrive (32X / MD / SMS)", "picodrive_libretro.dll"),
    ("Kronos / Yabause (Saturn)", "yabause_libretro.dll"),
    ("Flycast (Dreamcast / Naomi)", "flycast_libretro.dll"),
    ("FinalBurn Neo (Arcade / Neo Geo)", "fbneo_libretro.dll"),
    ("MAME 2003-Plus (Arcade)", "mame2003_plus_libretro.dll"),
    ("MAME 2003 (Arcade)", "mame2003_libretro.dll"),
    ("MAME Current (Arcade)", "mame_libretro.dll"),
    ("Beetle PCE (PC Engine)", "mednafen_pce_libretro.dll"),
    ("Stella (Atari 2600)", "stella_libretro.dll"),
    ("Handy (Atari Lynx)", "handy_libretro.dll"),
    ("PUAE (Commodore Amiga)", "puae_libretro.dll"),
    ("VICE x64 (Commodore 64)", "vice_x64_libretro.dll"),
    ("DOSBox Pure (DOS)", "dosbox_pure_libretro.dll"),
    ("ScummVM", "scummvm_libretro.dll"),
]


def find_retroarch_cores(exe_path: str) -> list[str]:
    """Restituisce i nomi dei file .dll trovati nella cartella cores accanto a retroarch.exe."""
    p = (exe_path or "").strip()
    if not p:
        return []
    base_dir = os.path.dirname(p)
    if not base_dir:
        return []
    cores_dir = os.path.join(base_dir, "cores")
    if not os.path.isdir(cores_dir):
        return []
    try:
        files = [
            f for f in os.listdir(cores_dir)
            if f.lower().endswith(".dll") and os.path.isfile(os.path.join(cores_dir, f))
        ]
        return sorted(files, key=lambda x: x.lower())
    except OSError:
        return []


def format_retroarch_core_label(dll_name: str) -> str:
    """Formatta es. 'snes9x_libretro.dll' -> 'Snes9x (SNES)' o nome leggibile."""
    for label, known_dll in KNOWN_RETROARCH_CORES:
        if known_dll.lower() == dll_name.lower():
            return label
    clean = re.sub(r"_libretro\.dll$", "", dll_name, flags=re.IGNORECASE)
    clean = re.sub(r"\.dll$", "", clean, flags=re.IGNORECASE)
    return f"{clean} ({dll_name})" if clean and clean.lower() != dll_name.lower() else dll_name


def all_retroarch_core_options(exe_path: str = "") -> list[tuple[str, str]]:
    """Restituisce (label, dll) combinando i core presenti su disco e tutti i preset noti."""
    installed = find_retroarch_cores(exe_path)
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for dll in installed:
        low = dll.lower()
        if low not in seen:
            seen.add(low)
            out.append((format_retroarch_core_label(dll), dll))
    for label, dll in KNOWN_RETROARCH_CORES:
        low = dll.lower()
        if low not in seen:
            seen.add(low)
            out.append((label, dll))
    return out


def extract_retroarch_core_from_args(args: str) -> str:
    """Estrae il nome del file .dll da argomenti tipo -L \"cores\\xxx.dll\"."""
    if not args:
        return ""
    m = re.search(r'-L\s+"?([^"\s]*?([^\\/\s"]+\.dll))"?', args, flags=re.IGNORECASE)
    return m.group(2) if m else ""


