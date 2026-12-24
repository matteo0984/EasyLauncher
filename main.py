"""
main.py - Entry point di EasyLauncher (100% portable).

Alla prima esecuzione crea automaticamente nella cartella radice:
  data/library.db, data/config.json, emulators/, roms/, media/
Applica il tema Dark Mode QSS e avvia MainWindow.
"""
from __future__ import annotations

import ctypes
import os
import sys
import time

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QPalette, QPixmap
from PySide6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget

from database import Config, Database, app_root, ensure_tree
from ui_main import MainWindow, apply_app_theme, apply_window_titlebar
from updater import APP_VERSION


class _DarkTitleBarFilter(QObject):
    def eventFilter(self, obj, event):
        if event.type() in (QEvent.Show, QEvent.WinIdChange) and isinstance(obj, QWidget) and obj.isWindow():
            apply_window_titlebar(obj)
        return super().eventFilter(obj, event)


def main() -> int:
    root = app_root()
    ensure_tree(root)

    db = Database(root)
    config = Config(root)

    if sys.platform == "win32":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("EasyLauncher.Portable.Frontend")
        except Exception:
            pass

    app = QApplication(sys.argv)
    app.setApplicationName("EasyLauncher")
    for icon_name in ("app_icon.ico", "app_icon.png"):
        icon_file = os.path.join(root, "icons", icon_name)
        if os.path.isfile(icon_file):
            app.setWindowIcon(QIcon(icon_file))
            break
    app.setStyle("Fusion")
    apply_app_theme(
        app,
        config.get("theme", "dark"),
        config.get("accent_color", "#f58a1f"),
        divider=config.get("divider_color", ""),
    )

    dark_filter = _DarkTitleBarFilter(app)
    app.installEventFilter(dark_filter)

    splash: QWidget | None = None
    t_splash_start = time.monotonic()
    splash_file = os.path.join(root, "icons", "splash_logo.png")
    if os.path.isfile(splash_file):
        pm = QPixmap(splash_file)
        if not pm.isNull():
            splash = QWidget()
            splash.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
            splash.setStyleSheet("background-color: #202126; border: none; margin: 0px; padding: 0px;")
            sp_lay = QVBoxLayout(splash)
            sp_lay.setContentsMargins(0, 0, 0, 0)
            sp_lay.setSpacing(0)
            logo_lbl = QLabel()
            logo_lbl.setPixmap(pm)
            logo_lbl.setFixedSize(pm.size())
            sub_lbl = QLabel("Your Portable Retro Gaming Hub")
            sub_lbl.setAlignment(Qt.AlignCenter)
            sub_lbl.setStyleSheet(
                "color: #d6dbe6; font-size: 13px; font-weight: 600; "
                "letter-spacing: 1.5px; padding: 2px 12px 4px 12px; background-color: #202126;"
            )
            ver_lbl = QLabel(f"v{APP_VERSION}")
            ver_lbl.setAlignment(Qt.AlignCenter)
            ver_lbl.setStyleSheet(
                "color: #f58a1f; font-size: 12px; font-weight: 700; "
                "letter-spacing: 1px; padding: 0px 12px 14px 12px; background-color: #202126;"
            )
            sp_lay.addWidget(logo_lbl)
            sp_lay.addWidget(sub_lbl)
            sp_lay.addWidget(ver_lbl)
            splash.adjustSize()
            screen = app.primaryScreen()
            if screen is not None:
                geo = screen.availableGeometry()
                splash.move(geo.center() - splash.rect().center())
            splash.show()
            app.processEvents()

    win = MainWindow(db, config)

    if splash is not None:
        elapsed_ms = int((time.monotonic() - t_splash_start) * 1000)
        remaining_ms = max(0, 3000 - elapsed_ms)

        def _finish_splash() -> None:
            splash.close()
            app.processEvents()
            if getattr(win, "_start_maximized", False):
                win.showMaximized()
            else:
                win.show()
            if config.get("start_fullscreen", False):
                QTimer.singleShot(0, win._open_bigscreen)

        QTimer.singleShot(remaining_ms, _finish_splash)
    else:
        if getattr(win, "_start_maximized", False):
            win.showMaximized()
        else:
            win.show()
        if config.get("start_fullscreen", False):
            QTimer.singleShot(0, win._open_bigscreen)

    _shown_excs: set[str] = set()
    _in_excepthook = False

    def _global_excepthook(exc_type, exc_value, exc_tb) -> None:
        nonlocal _in_excepthook
        if _in_excepthook:
            return
        _in_excepthook = True
        try:
            import traceback
            msg = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
            try:
                crash_path = os.path.join(root, "data", "crash.log")
                with open(crash_path, "a", encoding="utf-8") as cf:
                    cf.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n{msg}\n")
            except OSError:
                pass
            key = f"{exc_type.__name__}:{exc_value}"
            if key not in _shown_excs:
                _shown_excs.add(key)
                try:
                    from PySide6.QtWidgets import QMessageBox
                    if QApplication.instance() is not None:
                        QMessageBox.critical(None, "EasyLauncher - Errore", str(exc_value))
                except Exception:
                    pass
            sys.__excepthook__(exc_type, exc_value, exc_tb)
        finally:
            _in_excepthook = False

    sys.excepthook = _global_excepthook

    try:
        return app.exec()
    finally:
        db.close_all()


if __name__ == "__main__":
    sys.exit(main())
