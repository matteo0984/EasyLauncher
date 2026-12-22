"""
ui/video_preview.py - Widget leggero per anteprima video gameplay (Streaming URL o MP4 locale) con debounce, sfondo trasparente e fallback.
"""
from __future__ import annotations

import hashlib
import os
import tempfile
import threading
from typing import Optional

import requests
from PySide6.QtCore import QRectF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QImage, QPainter, QPainterPath
from PySide6.QtWidgets import QPushButton, QVBoxLayout, QWidget

from i18n import t

_STREAM_CACHE_DIR = os.path.join(tempfile.gettempdir(), "easylauncher_stream_cache")
_STREAM_CACHE_MAX_FILES = 15
_STREAM_CACHE_LOCK = threading.Lock()


def _prune_stream_cache() -> None:
    try:
        files = [
            os.path.join(_STREAM_CACHE_DIR, fn)
            for fn in os.listdir(_STREAM_CACHE_DIR)
            if fn.endswith(".mp4")
        ]
        if len(files) <= _STREAM_CACHE_MAX_FILES:
            return
        files.sort(key=lambda p: os.path.getmtime(p))
        for old in files[: len(files) - _STREAM_CACHE_MAX_FILES]:
            try:
                os.remove(old)
            except OSError:
                pass
    except OSError:
        pass


class _VideoCanvas(QWidget):
    """Canvas trasparente che disegna il frame video mantenendo le proporzioni senza barre nere."""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_StyledBackground, False)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._frame_img: QImage = QImage()

    def set_frame(self, frame) -> None:
        if frame is not None and frame.isValid():
            img = frame.toImage()
            if not img.isNull():
                self._frame_img = img
                self.update()

    def clear_frame(self) -> None:
        if not self._frame_img.isNull():
            self._frame_img = QImage()
            self.update()

    def paintEvent(self, _event) -> None:
        if self._frame_img.isNull():
            return
        w, h = self.width(), self.height()
        if w <= 2 or h <= 2:
            return
        iw, ih = self._frame_img.width(), self._frame_img.height()
        if iw <= 0 or ih <= 0:
            return
        scale = min(w / iw, h / ih)
        dw = iw * scale
        dh = ih * scale
        dx = (w - dw) * 0.5
        dy = (h - dh) * 0.5
        target = QRectF(dx, dy, dw, dh)

        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        path = QPainterPath()
        path.addRoundedRect(target, 6.0, 6.0)
        painter.setClipPath(path)
        painter.drawImage(target, self._frame_img)
        painter.end()


class VideoPreviewWidget(QWidget):
    """Overlay video con debounce 650ms, sfondo trasparente senza barre nere, muto di default e loop infinito."""

    _stream_ready = Signal(int, str)
    playing_changed = Signal(bool)
    failed = Signal()

    def __init__(self, parent: Optional[QWidget] = None, debounce_ms: int = 650, show_overlay_mute: bool = True):
        super().__init__(parent)
        self.setAttribute(Qt.WA_StyledBackground, False)
        self._muted = True
        self._show_overlay_mute = show_overlay_mute
        self._pending_url: Optional[QUrl] = None
        self._pending_stream_url: str = ""
        self._ready_to_play: bool = False
        self._paused_by_focus: bool = False
        self._paused_pending_start: bool = False
        self._prefetched_path: str = ""
        self._req_id: int = 0
        self._player = None
        self._audio = None
        self._sink = None
        self._video_w: Optional[_VideoCanvas] = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        try:
            from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoSink

            self._video_w = _VideoCanvas(self)
            lay.addWidget(self._video_w, 1)

            self._audio = QAudioOutput(self)
            self._audio.setMuted(True)
            self._audio.setVolume(0.6)

            self._sink = QVideoSink(self)
            self._sink.videoFrameChanged.connect(self._on_video_frame)

            self._player = QMediaPlayer(self)
            self._player.setAudioOutput(self._audio)
            self._player.setVideoSink(self._sink)
            self._player.setLoops(QMediaPlayer.Infinite)
            self._player.playbackStateChanged.connect(self._on_state_changed)
            self._player.errorOccurred.connect(self._on_error)
        except Exception:
            self._player = None

        self._mute_btn = QPushButton("🔇", self)
        self._mute_btn.setFixedSize(30, 30)
        self._mute_btn.setFocusPolicy(Qt.NoFocus)
        self._mute_btn.setCursor(Qt.PointingHandCursor)
        self._mute_btn.setToolTip(t("video_unmute_tip"))
        self._mute_btn.setStyleSheet(
            "QPushButton { background-color: rgba(16, 20, 30, 195); color: #eef1f7; "
            "border: 1px solid rgba(255, 255, 255, 45); border-radius: 15px; font-size: 13px; } "
            "QPushButton:hover { background-color: rgba(42, 50, 68, 220); }"
        )
        self._mute_btn.clicked.connect(self.toggle_mute)
        self._mute_btn.setVisible(self._show_overlay_mute)

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(max(150, debounce_ms))
        self._debounce.timeout.connect(self._start_pending)

        self._stream_ready.connect(self._on_stream_ready)
        self.setVisible(False)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._show_overlay_mute:
            self._mute_btn.move(max(6, self.width() - self._mute_btn.width() - 8), max(6, self.height() - self._mute_btn.height() - 8))
            self._mute_btn.raise_()

    def is_muted(self) -> bool:
        return self._muted

    def toggle_mute(self) -> None:
        self._muted = not self._muted
        if self._audio is not None:
            self._audio.setMuted(self._muted)
        self._mute_btn.setText("🔇" if self._muted else "🔊")
        self._mute_btn.setToolTip(t("video_unmute_tip") if self._muted else t("video_mute_tip"))

    def schedule_play(self, local_path: str, stream_url: str, mode: str, immediate: bool = False) -> None:
        self.stop_and_hide()
        if self._player is None or (mode or "stream").lower() == "off":
            return
        self._req_id += 1
        if local_path and os.path.isfile(local_path):
            qurl = QUrl.fromLocalFile(local_path)
            if qurl.isValid():
                self._pending_url = qurl
        elif stream_url:
            if stream_url.startswith(("http://", "https://")):
                self._pending_stream_url = stream_url
            else:
                qurl = QUrl(stream_url)
                if qurl.isValid():
                    self._pending_url = qurl
        if self._pending_url is None and not self._pending_stream_url:
            return
        if immediate:
            self._ready_to_play = True
            self._start_pending()
        else:
            self._ready_to_play = False
            if self._pending_stream_url:
                self._prefetch_stream()
            self._debounce.start()

    def _prefetch_stream(self) -> None:
        url = self._pending_stream_url
        if not url:
            return
        req_id = self._req_id
        key = hashlib.sha1(url.encode("utf-8")).hexdigest()
        os.makedirs(_STREAM_CACHE_DIR, exist_ok=True)
        cached_path = os.path.join(_STREAM_CACHE_DIR, f"{key}.mp4")
        if os.path.isfile(cached_path) and os.path.getsize(cached_path) > 1024:
            self._prefetched_path = cached_path
            return

        def _fetch() -> None:
            tmp_part = cached_path + f".{req_id}.part"
            emitted_ok = False
            try:
                with requests.get(
                    url,
                    stream=True,
                    timeout=15,
                    headers={"User-Agent": "EasyLauncher/1.0"},
                ) as resp:
                    if resp.status_code != 200:
                        return
                    ctype = (resp.headers.get("Content-Type") or "").lower()
                    if "text/html" in ctype or "application/json" in ctype:
                        return
                    total = 0
                    with open(tmp_part, "wb") as f:
                        for chunk in resp.iter_content(chunk_size=65536):
                            if req_id != self._req_id:
                                return
                            if not chunk:
                                continue
                            total += len(chunk)
                            if total > 30 * 1024 * 1024:
                                return
                            f.write(chunk)
                if total < 1024 or req_id != self._req_id:
                    return
                with _STREAM_CACHE_LOCK:
                    os.replace(tmp_part, cached_path)
                    _prune_stream_cache()
                emitted_ok = True
                self._stream_ready.emit(req_id, cached_path)
            except Exception:
                pass
            finally:
                if os.path.isfile(tmp_part):
                    try:
                        os.remove(tmp_part)
                    except OSError:
                        pass
                if not emitted_ok and req_id == self._req_id:
                    self._stream_ready.emit(req_id, "")

        threading.Thread(target=_fetch, daemon=True).start()

    def _start_pending(self) -> None:
        self._ready_to_play = True
        if self._player is None:
            return
        if self._pending_url is not None:
            self._player.setSource(self._pending_url)
            self._player.play()
            return
        if self._prefetched_path and os.path.isfile(self._prefetched_path):
            self._play_local_file(self._prefetched_path)
            return
        url = self._pending_stream_url
        if not url:
            return
        key = hashlib.sha1(url.encode("utf-8")).hexdigest()
        cached_path = os.path.join(_STREAM_CACHE_DIR, f"{key}.mp4")
        if os.path.isfile(cached_path) and os.path.getsize(cached_path) > 1024:
            self._play_local_file(cached_path)
            return
        self._prefetch_stream()

    def _play_local_file(self, local_path: str) -> None:
        if self._player is None or not local_path or not os.path.isfile(local_path):
            self.failed.emit()
            return
        qurl = QUrl.fromLocalFile(local_path)
        if qurl.isValid():
            self._player.setSource(qurl)
            self._player.play()
        else:
            self.failed.emit()

    def _on_stream_ready(self, req_id: int, local_path: str) -> None:
        if req_id != self._req_id or self._player is None:
            return
        if not local_path or not os.path.isfile(local_path):
            if self._ready_to_play:
                self.failed.emit()
            return
        self._prefetched_path = local_path
        if self._ready_to_play:
            self._play_local_file(local_path)

    def _on_video_frame(self, frame) -> None:
        if not self._ready_to_play or self._video_w is None:
            return
        self._video_w.set_frame(frame)

    def _on_state_changed(self, state) -> None:
        try:
            from PySide6.QtMultimedia import QMediaPlayer

            if state == QMediaPlayer.PlayingState:
                self.setVisible(True)
                self.raise_()
                if self._show_overlay_mute:
                    self._mute_btn.raise_()
                self.playing_changed.emit(True)
        except Exception:
            pass

    def _on_error(self, *_args) -> None:
        self.stop_and_hide()
        self.failed.emit()

    def pause_for_focus(self) -> None:
        if self._debounce.isActive():
            self._debounce.stop()
            self._paused_pending_start = True
        if self._player is not None:
            try:
                from PySide6.QtMultimedia import QMediaPlayer

                if self._player.playbackState() == QMediaPlayer.PlayingState:
                    self._player.pause()
                    self._paused_by_focus = True
            except Exception:
                pass

    def resume_from_focus(self) -> None:
        if self._paused_by_focus and self._player is not None:
            self._paused_by_focus = False
            try:
                self._player.play()
            except Exception:
                pass
        elif self._paused_pending_start:
            self._paused_pending_start = False
            if self._pending_url is not None or self._pending_stream_url:
                self._debounce.start()

    def stop_and_hide(self) -> None:
        self._req_id += 1
        self._debounce.stop()
        self._ready_to_play = False
        self._paused_by_focus = False
        self._paused_pending_start = False
        self._prefetched_path = ""
        self._pending_url = None
        self._pending_stream_url = ""
        if self._player is not None:
            try:
                self._player.stop()
                self._player.setSource(QUrl())
            except Exception:
                pass
        if self._video_w is not None:
            self._video_w.clear_frame()
        self.setVisible(False)
        self.playing_changed.emit(False)
