import os
import tempfile
import unittest

import i18n
from database import Database
from scrapers.base import (
    _best_title_match,
    _build_title_candidates,
    _compute_rom_hashes,
    _norm_title,
    _parse_year,
)


class TestI18nParity(unittest.TestCase):
    def test_all_five_languages_have_identical_keys_and_nonempty_values(self):
        expected_langs = {"it", "en", "fr", "es", "de"}
        self.assertEqual(set(i18n.TRANSLATIONS.keys()), expected_langs)
        base_keys = set(i18n.TRANSLATIONS["en"].keys())
        self.assertGreater(len(base_keys), 100)
        for lang in expected_langs:
            lang_map = i18n.TRANSLATIONS[lang]
            self.assertEqual(set(lang_map.keys()), base_keys, f"Key mismatch in language '{lang}'")
            for k, v in lang_map.items():
                self.assertIsInstance(v, str, f"{lang}.{k} is not str")
                self.assertTrue(v.strip(), f"{lang}.{k} is empty")


class TestDatabaseCore(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self.db = Database(self.root)

    def tearDown(self):
        self.db.close_all()
        self._tmp.cleanup()

    def test_hidden_game_stays_hidden_across_rescan(self):
        rom_dir = os.path.join(self.root, "roms", "gb")
        os.makedirs(rom_dir, exist_ok=True)
        rom1 = os.path.join(rom_dir, "Tetris (World).gb")
        rom2 = os.path.join(rom_dir, "Super Mario Land (World).gb")
        with open(rom1, "wb") as f:
            f.write(b"ROM1")
        with open(rom2, "wb") as f:
            f.write(b"ROM2")

        pid = self.db.add_platform("Game Boy", "", rom_dir, ".gb")
        self.db.add_games(pid, [rom1, rom2])
        games = self.db.list_games(pid)
        self.assertEqual(len(games), 2)

        hidden_id = games[0]["id"]
        self.db.set_game_hidden(hidden_id, True)
        self.assertEqual(len(self.db.list_games(pid)), 1)
        self.assertEqual(len(self.db.list_hidden_games()), 1)

        # Rescan must NOT restore the hidden game
        res = self.db.scan_platform(pid)
        self.assertEqual(res["added"], 0)
        self.assertEqual(len(self.db.list_games(pid)), 1)

        # Unhiding restores it
        self.db.set_game_hidden(hidden_id, False)
        self.assertEqual(len(self.db.list_games(pid)), 2)
        self.assertEqual(len(self.db.list_hidden_games()), 0)

    def test_selective_metadata_clear(self):
        rom_dir = os.path.join(self.root, "roms", "nes")
        os.makedirs(rom_dir, exist_ok=True)
        rom1 = os.path.join(rom_dir, "Contra (USA).nes")
        with open(rom1, "wb") as f:
            f.write(b"NESROM")

        pid = self.db.add_platform("NES", "", rom_dir, ".nes")
        self.db.add_games(pid, [rom1])
        g = self.db.list_games(pid)[0]
        self.db._conn().execute(
            "UPDATE games SET title=?, genre=?, release_year=?, developer=?, video_url=? WHERE id=?",
            ("Contra Custom", "Action", 1988, "Konami", "https://example.com/v.mp4", g["id"]),
        )
        self.db._conn().commit()

        self.db.clear_platform_metadata_selective(pid, ["title", "video_url"])
        g2 = self.db.get_game(g["id"])
        self.assertEqual(g2["title"], "Contra")
        self.assertEqual(g2["video_url"], "")
        self.assertEqual(g2["genre"], "Action")
        self.assertEqual(g2["release_year"], 1988)

    def test_play_stats_increment_and_reset(self):
        rom_dir = os.path.join(self.root, "roms", "gb")
        os.makedirs(rom_dir, exist_ok=True)
        rom1 = os.path.join(rom_dir, "Tetris.gb")
        with open(rom1, "wb") as f:
            f.write(b"GB")
        pid = self.db.add_platform("GB", "", rom_dir, ".gb")
        self.db.add_games(pid, [rom1])
        gid = self.db.list_games(pid)[0]["id"]

        self.db.record_play(gid)
        self.db.add_play_time(gid, 125)
        g1 = self.db.get_game(gid)
        self.assertEqual(g1["play_count"], 1)
        self.assertEqual(g1["play_time"], 125)

        self.db.reset_play_stats(gid)
        g2 = self.db.get_game(gid)
        self.assertEqual(g2["play_count"], 0)
        self.assertEqual(g2["play_time"], 0)
        self.assertIsNone(g2["last_played"])


class TestScraperHelpers(unittest.TestCase):
    def test_title_candidates_and_matching(self):
        self.assertEqual(_parse_year("1994-05-12"), 1994)
        self.assertIsNone(_parse_year("invalid"))
        cands = _build_title_candidates("Super Mario World (USA) [!].sfc")
        self.assertTrue(any("Super Mario World" in c for c in cands))
        self.assertEqual(_norm_title("The Legend of Zelda: A Link to the Past"), "the legend of zelda a link to the past")
        items = [{"name": "Tetris"}, {"name": "Super Mario Land"}, {"name": "Metroid II"}]
        match = _best_title_match("Super Mario Land", items, lambda x: x["name"])
        self.assertIsNotNone(match)
        self.assertEqual(match["name"], "Super Mario Land")

    def test_rom_hashes(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "test.bin")
            with open(p, "wb") as f:
                f.write(b"123456789")
            crc, md5, sz = _compute_rom_hashes(p)
            self.assertEqual(crc, "CBF43926")
            self.assertEqual(sz, 9)
            self.assertEqual(len(md5), 32)


if __name__ == "__main__":
    unittest.main()
