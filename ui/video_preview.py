"""
ui/video_preview.py - Widget leggero per anteprima video gameplay (Streaming URL o MP4 locale) con debounce e fallback.
"""
from __future__ import annotations

import os
from typing import Optional

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtWidgets import QPushButton, QVBoxLayout, QWidget

from i18n import t


class VideoPreviewWidget(QWidget):
    """Overlay video con debounce 650ms, muto di default, loop infinito e fallback immediato allo screenshot."""

    def __init__(self, parent: Optional[QWidget] = None, debounce_ms: int = 650, show_overlay_mute: bool = True):
        super().__init__(parent)
        self.setAttribute(Qt.WA_StyledBackground, False)
        self._muted = True
        self._show_overlay_mute = show_overlay_mute
        self._pending_url: Optional[QUrl] = None
        self._player = None
        self._audio = None
        self._video_w = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        try:
            from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
            from PySide6.QtMultimediaWidgets import QVideoWidget

            self._video_w = QVideoWidget(self)
            self._video_w.setAspectRatioMode(Qt.KeepAspectRatio)
            lay.addWidget(self._video_w, 1)

            self._audio = QAudioOutput(self)
            self._audio.setMuted(True)
            self._audio.setVolume(0.6)

            self._player = QMediaPlayer(self)
            self._player.setAudioOutput(self._audio)
            self._player.setVideoOutput(self._video_w)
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
            "QPushButton:hover { border-color: #f58a1f; }"
        )
        self._mute_btn.clicked.connect(self.toggle_mute)
        self._mute_btn.setVisible(self._show_overlay_mute)

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(max(150, debounce_ms))
        self._debounce.timeout.connect(self._start_pending)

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
        qurl: Optional[QUrl] = None
        if local_path and os.path.isfile(local_path):
            qurl = QUrl.fromLocalFile(local_path)
        elif stream_url:
            qurl = QUrl(stream_url)
        if qurl is None or not qurl.isValid():
            return
        self._pending_url = qurl
        if immediate:
            self._start_pending()
        else:
            self._debounce.start()

    def _start_pending(self) -> None:
        if self._player is None or self._pending_url is None:
            return
        self._player.setSource(self._pending_url)
        self._player.play()

    def _on_state_changed(self, state) -> None:
        try:
            from PySide6.QtMultimedia import QMediaPlayer

            if state == QMediaPlayer.PlayingState:
                self.setVisible(True)
                self.raise_()
                if self._show_overlay_mute:
                    self._mute_btn.raise_()
        except Exception:
            pass

    def _on_error(self, *_args) -> None:
        self.stop_and_hide()

    def stop_and_hide(self) -> None:
        self._debounce.stop()
        self._pending_url = None
        if self._player is not None:
            try:
                self._player.stop()
                self._player.setSource(QUrl())
            except Exception:
                pass
        self.setVisible(False)
