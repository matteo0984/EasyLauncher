import json
import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from bigscreen import BigScreenWindow
from database import Config, Database
from ui.widgets import GameListModel, _CirclePlusButton, _make_blurred_backdrop
from ui_main import MainWindow


def _get_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _make_png(path: str, w: int = 32, h: int = 32) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    img = QImage(w, h, QImage.Format_ARGB32)
    img.fill(0xFF336699)
    img.save(path, "PNG")


class TestUiRegression(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = _get_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self.db = Database(self.root)
        self.cfg = Config(self.root)
        rom_dir = os.path.join(self.root, "roms", "gb")
        os.makedirs(rom_dir, exist_ok=True)
        self.rom_path = os.path.join(rom_dir, "TestGame.gb")
        with open(self.rom_path, "wb") as f:
            f.write(b"GBROM")

        self.pid = self.db.add_platform("Game Boy", "", rom_dir, ".gb")
        self.db.add_games(self.pid, [self.rom_path])
        self.gid = self.db.list_games(self.pid)[0]["id"]

        plat = self.db.get_platform(self.pid)
        shot1 = self.db.media_file(plat, "screenshots", "TestGame.gb", ".png")
        shot2 = os.path.join(os.path.dirname(shot1), "TestGame_extra1.png")
        vid = self.db.media_file(plat, "videos", "TestGame.gb", ".mp4")
        _make_png(shot1)
        _make_png(shot2)
        os.makedirs(os.path.dirname(vid), exist_ok=True)
        with open(vid, "wb") as f:
            f.write(b"")  # file exists for media detection; offscreen doesn't need real frames

        self.db._conn().execute(
            "UPDATE platforms SET video_mode='local' WHERE id=?",
            (self.pid,),
        )
        self.db._conn().execute(
            "UPDATE games SET screenshot_path=?, extra_screenshots=?, video_path=?, play_count=2, play_time=95 WHERE id=?",
            (self.db.store(shot1), json.dumps([self.db.store(shot2)]), self.db.store(vid), self.gid),
        )
        self.db._conn().commit()

    def tearDown(self):
        self.db.close_all()
        self._tmp.cleanup()

    def test_circle_button_nav_active_and_symbols(self):
        btn = _CirclePlusButton(symbol="mute", size=28)
        self.assertEqual(btn.width(), 28)
        self.assertEqual(btn.height(), 28)
        btn.setProperty("navActive", True)
        btn.setSymbol("unmute")
        btn.repaint()

    def test_bigscreen_media_controls_layout_and_pad_nav(self):
        main_win = MainWindow(self.db, self.cfg)
        win = BigScreenWindow(
            self.db,
            self.cfg,
            GameListModel(self.db),
            main_win.thumb_cache,
            _make_blurred_backdrop,
        )
        try:
            win.resize(1280, 720)
            win.show()
            win._open_game_detail(self.db.get_game(self.gid))
            self.app.processEvents()

            # Video debounce must be 3000 ms
            self.assertEqual(win.detail_video._debounce.interval(), 3000)

            # Equal heights and no clipping inside nav_wrap
            self.assertEqual(win.detail_video_btn.height(), 28)
            self.assertEqual(win.detail_images_btn.height(), 28)
            self.assertEqual(win.detail_mute_btn.height(), 28)
            self.assertEqual(win.detail_prev_btn.height(), 28)
            self.assertEqual(win.detail_next_btn.height(), 28)
            self.assertGreaterEqual(win.detail_video_btn.parentWidget().height(), 36)

            # Visibility with 1 video + 2 screenshots
            self.assertTrue(win.detail_video_btn.isVisible())
            self.assertTrue(win.detail_mute_btn.isVisible())
            self.assertTrue(win.detail_prev_btn.isVisible())
            self.assertTrue(win.detail_images_btn.isVisible())
            self.assertTrue(win.detail_next_btn.isVisible())

            self.assertTrue(win.detail_reset_stats_btn.isEnabled())
            self.assertIn([win.detail_reset_stats_btn], win._detail_nav_rows())

            # Pad navigation: GIOCA -> Left stays on GIOCA; Right moves to Preferito -> media_row[0]
            self.assertIs(win._detail_nav_btn, win.detail_play_btn)
            idx_before = win._detail_photo_idx
            win._move_detail_nav("left")
            self.assertEqual(win._detail_photo_idx, idx_before)
            self.assertIs(win._detail_nav_btn, win.detail_play_btn)

            win._move_detail_nav("right")
            self.assertIs(win._detail_nav_btn, win.detail_fav_btn)
            win._move_detail_nav("right")
            self.assertIs(win._detail_nav_btn, win.detail_video_btn)

            # Left from leftmost media button returns to Preferito
            win._move_detail_nav("left")
            self.assertIs(win._detail_nav_btn, win.detail_fav_btn)

            # Right across media_row moves across buttons without scrolling photos
            win._move_detail_nav("right")
            self.assertIs(win._detail_nav_btn, win.detail_video_btn)
            win._move_detail_nav("right")
            self.assertIs(win._detail_nav_btn, win.detail_mute_btn)
            win._move_detail_nav("right")
            self.assertIs(win._detail_nav_btn, win.detail_prev_btn)
            win._move_detail_nav("right")
            self.assertIs(win._detail_nav_btn, win.detail_images_btn)
            win._move_detail_nav("right")
            self.assertIs(win._detail_nav_btn, win.detail_next_btn)
            self.assertEqual(win._detail_photo_idx, idx_before)
        finally:
            win.close()
            main_win.close()

    def test_mainwindow_media_controls_smoke(self):
        win = MainWindow(self.db, self.cfg)
        try:
            win.resize(1280, 720)
            win.show()
            win._show_game(self.gid)
            self.app.processEvents()
            self.assertEqual(win.video_preview._debounce.interval(), 3000)
            self.assertEqual(win.media_video_btn.height(), win.media_images_btn.height())
            self.assertTrue(win.media_video_btn.isVisible())
            self.assertTrue(win.media_images_btn.isVisible())
            self.assertTrue(win.video_mute_btn.isVisible())
            self.assertTrue(win.shot_prev_btn.isVisible())
            self.assertTrue(win.shot_next_btn.isVisible())
        finally:
            win.close()


if __name__ == "__main__":
    unittest.main()
