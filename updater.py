"""
updater.py - Controllo e installazione automatica degli aggiornamenti da GitHub Releases (EasyLauncher Windows Portable).
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import zipfile
from typing import Optional

import requests
from PySide6.QtCore import Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from i18n import t

APP_VERSION = "1.6"
GITHUB_LATEST_API = "https://api.github.com/repos/matteo0984/EasyLauncher/releases/latest"
GITHUB_RELEASES_URL = "https://github.com/matteo0984/EasyLauncher/releases"


def parse_version(ver: str) -> tuple[int, ...]:
    nums = re.findall(r"\d+", str(ver or ""))
    return tuple(int(n) for n in nums) if nums else (0,)


def is_newer_version(remote_ver: str, current_ver: str = APP_VERSION) -> bool:
    r = parse_version(remote_ver)
    c = parse_version(current_ver)
    n = max(len(r), len(c))
    r_pad = r + (0,) * (n - len(r))
    c_pad = c + (0,) * (n - len(c))
    return r_pad > c_pad


def check_for_updates(timeout: int = 8) -> Optional[dict]:
    """Interroga GitHub Releases e restituisce i dettagli dell'aggiornamento se disponibile."""
    resp = requests.get(
        GITHUB_LATEST_API,
        headers={"Accept": "application/vnd.github+json", "User-Agent": "EasyLauncher-Updater"},
        timeout=timeout,
    )
    if resp.status_code != 200:
        return None
    data = resp.json()
    tag = str(data.get("tag_name") or "").strip()
    clean_ver = tag.lstrip("vV").strip()
    if not clean_ver or not is_newer_version(clean_ver, APP_VERSION):
        return None
    dl_url = ""
    dl_size = 0
    for asset in data.get("assets") or []:
        name = str(asset.get("name") or "").lower()
        if name.endswith(".zip"):
            dl_url = str(asset.get("browser_download_url") or "")
            dl_size = int(asset.get("size") or 0)
            break
    return {
        "version": clean_ver,
        "tag": tag,
        "notes": str(data.get("body") or "").strip(),
        "download_url": dl_url,
        "html_url": str(data.get("html_url") or GITHUB_RELEASES_URL),
        "size": dl_size,
    }


class UpdateCheckWorker(QThread):
    finished_check = Signal(object, str)  # info dict or None, error msg

    def run(self) -> None:
        try:
            info = check_for_updates()
            self.finished_check.emit(info, "")
        except Exception as exc:
            self.finished_check.emit(None, str(exc))


class UpdateDownloadWorker(QThread):
    progress = Signal(int, int)  # done, total
    finished_dl = Signal(str, str)  # zip_path, error

    def __init__(self, url: str, dest_zip: str):
        super().__init__()
        self.url = url
        self.dest_zip = dest_zip
        self._cancelled = False

    def request_cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        try:
            os.makedirs(os.path.dirname(self.dest_zip), exist_ok=True)
            with requests.get(
                self.url,
                stream=True,
                headers={"User-Agent": "EasyLauncher-Updater"},
                timeout=30,
            ) as r:
                r.raise_for_status()
                total = int(r.headers.get("content-length") or 0)
                done = 0
                with open(self.dest_zip, "wb") as f:
                    for chunk in r.iter_content(chunk_size=128 * 1024):
                        if self._cancelled:
                            raise RuntimeError("cancelled")
                        if not chunk:
                            continue
                        f.write(chunk)
                        done += len(chunk)
                        self.progress.emit(done, total)
            self.finished_dl.emit(self.dest_zip, "")
        except Exception as exc:
            try:
                if os.path.isfile(self.dest_zip):
                    os.remove(self.dest_zip)
            except OSError:
                pass
            self.finished_dl.emit("", str(exc))


def apply_portable_update(app_root: str, zip_path: str) -> tuple[bool, str]:
    """Estrae lo ZIP in una cartella temporanea e avvia uno script per sostituire solo i file del programma."""
    tmp_root = os.path.join(app_root, "_update_tmp")
    extract_dir = os.path.join(tmp_root, "extracted")
    if os.path.isdir(extract_dir):
        shutil.rmtree(extract_dir, ignore_errors=True)
    os.makedirs(extract_dir, exist_ok=True)

    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(extract_dir)

    # Se lo ZIP contiene un'unica cartella radice (es. EasyLauncher/), entra dentro
    entries = os.listdir(extract_dir)
    src_dir = extract_dir
    if len(entries) == 1:
        cand = os.path.join(extract_dir, entries[0])
        if os.path.isdir(cand):
            src_dir = cand

    exe_path = os.path.join(app_root, "EasyLauncher.exe")
    if not os.path.isfile(exe_path):
        return False, "not_frozen"

    bat_path = os.path.join(tmp_root, "_apply_update.bat")
    bat_content = (
        "@echo off\r\n"
        "timeout /t 2 /nobreak >nul\r\n"
        f'robocopy "{src_dir}" "{app_root}" /E /XD data roms emulators media _update_tmp /NFL /NDL /NJH /NJS /NC /NS >nul\r\n'
        f'start "" "{exe_path}"\r\n'
        f'rmdir /s /q "{tmp_root}" >nul 2>&1\r\n'
    )
    with open(bat_path, "w", encoding="utf-8") as bf:
        bf.write(bat_content)

    flags = 0
    if sys.platform == "win32":
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    subprocess.Popen(["cmd", "/c", bat_path], creationflags=flags, close_fds=True)
    return True, ""


class UpdateDialog(QDialog):
    """Finestra di aggiornamento automatico da GitHub Releases."""

    def __init__(self, parent: QWidget, app_root: str, info: dict):
        super().__init__(parent)
        self.app_root = app_root
        self.info = info
        self._dl_worker: Optional[UpdateDownloadWorker] = None
        self.setWindowTitle(t("upd_title"))
        self.resize(480, 340)
        self.setMinimumWidth(420)

        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        hdr = QLabel(f"<b>{t('upd_avail_hdr', new=info['version'], cur=APP_VERSION)}</b>")
        hdr.setStyleSheet("font-size: 14px;")
        lay.addWidget(hdr)

        notes_box = QTextEdit()
        notes_box.setReadOnly(True)
        notes_box.setPlainText(info.get("notes") or t("upd_no_notes"))
        lay.addWidget(notes_box, 1)

        self.pbar = QProgressBar()
        self.pbar.setVisible(False)
        lay.addWidget(self.pbar)

        self.status_lbl = QLabel("")
        self.status_lbl.setObjectName("MutedHint")
        self.status_lbl.setWordWrap(True)
        lay.addWidget(self.status_lbl)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self.install_btn = QPushButton(t("upd_install_btn"))
        self.install_btn.setObjectName("AccentButton")
        self.install_btn.clicked.connect(self._start_update)
        self.close_btn = QPushButton(t("dlg_btn_close"))
        self.close_btn.clicked.connect(self.reject)
        btn_row.addWidget(self.install_btn)
        btn_row.addWidget(self.close_btn)
        lay.addLayout(btn_row)

    def _start_update(self) -> None:
        url = self.info.get("download_url") or ""
        if not url or not getattr(sys, "frozen", False):
            QDesktopServices.openUrl(QUrl(self.info.get("html_url") or GITHUB_RELEASES_URL))
            self.accept()
            return

        dest_zip = os.path.join(self.app_root, "_update_tmp", "update.zip")
        self.install_btn.setEnabled(False)
        self.pbar.setVisible(True)
        self.pbar.setRange(0, max(1, int(self.info.get("size") or 0)))
        self.pbar.setValue(0)
        self.status_lbl.setText(t("upd_downloading"))

        self._dl_worker = UpdateDownloadWorker(url, dest_zip)
        self._dl_worker.progress.connect(self._on_progress)
        self._dl_worker.finished_dl.connect(self._on_downloaded)
        self._dl_worker.start()

    def _on_progress(self, done: int, total: int) -> None:
        if total > 0:
            self.pbar.setRange(0, total)
            self.pbar.setValue(done)
            mb_d = done / (1024 * 1024)
            mb_t = total / (1024 * 1024)
            self.status_lbl.setText(f"{t('upd_downloading')} ({mb_d:.1f} / {mb_t:.1f} MB)")
        else:
            self.pbar.setRange(0, 0)

    def _on_downloaded(self, zip_path: str, err: str) -> None:
        if err or not zip_path:
            self.pbar.setVisible(False)
            self.install_btn.setEnabled(True)
            if err != "cancelled":
                self.status_lbl.setText(t("upd_err", err=err))
                QMessageBox.warning(self, t("upd_title"), t("upd_err", err=err))
            return
        self.status_lbl.setText(t("upd_applying"))
        try:
            ok, reason = apply_portable_update(self.app_root, zip_path)
            if not ok:
                QDesktopServices.openUrl(QUrl(self.info.get("html_url") or GITHUB_RELEASES_URL))
                self.accept()
                return
            self.accept()
            QApplication.quit()
        except Exception as exc:
            self.install_btn.setEnabled(True)
            self.status_lbl.setText(t("upd_err", err=str(exc)))
            QMessageBox.warning(self, t("upd_title"), t("upd_err", err=str(exc)))

    def reject(self) -> None:
        if self._dl_worker is not None and self._dl_worker.isRunning():
            self._dl_worker.request_cancel()
            self._dl_worker.wait(1500)
        super().reject()
