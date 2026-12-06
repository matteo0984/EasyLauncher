"""
scrapers/retroachievements.py - Client leggero per RetroAchievements Web API.

Supporta:
  * Mappatura automatica delle piattaforme EasyLauncher -> ConsoleID RetroAchievements
  * Cache locale su file (data/ra_console_<cid>.json, valida 7 giorni) per associare ROM MD5 / titolo -> GameID
  * Fetch degli obiettivi sbloccati per l'utente (API_GetGameInfoAndUserProgress.php)
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from typing import Optional

import requests

from .base import TIMEOUT, USER_AGENT, _best_title_match, _norm, _norm_title

RA_API_BASE = "https://retroachievements.org/API"

_RA_CONSOLE_IDS: dict[str, int] = {
    "mega drive": 1,
    "genesis": 1,
    "sega genesis": 1,
    "sega mega drive": 1,
    "nintendo 64": 2,
    "n64": 2,
    "super nintendo": 3,
    "snes": 3,
    "super famicom": 3,
    "super nintendo entertainment system": 3,
    "game boy": 4,
    "gb": 4,
    "game boy advance": 5,
    "gba": 5,
    "game boy color": 6,
    "gbc": 6,
    "nintendo entertainment system": 7,
    "nes": 7,
    "famicom": 7,
    "pc engine": 8,
    "turbografx": 8,
    "sega cd": 9,
    "mega cd": 9,
    "sega 32x": 10,
    "32x": 10,
    "master system": 11,
    "sega master system": 11,
    "playstation": 12,
    "ps1": 12,
    "psx": 12,
    "sony playstation": 12,
    "atari lynx": 13,
    "lynx": 13,
    "game gear": 15,
    "sega game gear": 15,
    "nintendo ds": 18,
    "nds": 18,
    "playstation 2": 21,
    "ps2": 21,
    "sony playstation 2": 21,
    "atari 2600": 25,
    "arcade": 27,
    "mame": 27,
    "fbneo": 27,
    "final burn": 27,
    "neo geo": 27,
    "neogeo": 27,
    "msx": 29,
    "sega saturn": 39,
    "saturn": 39,
    "dreamcast": 40,
    "sega dreamcast": 40,
    "psp": 41,
    "playstation portable": 41,
    "wonderswan": 53,
}


def resolve_ra_console_id(platform_name: str) -> Optional[int]:
    key = _norm(platform_name)
    if key in _RA_CONSOLE_IDS:
        return _RA_CONSOLE_IDS[key]
    for k, cid in _RA_CONSOLE_IDS.items():
        if k in key or key in k:
            return cid
    return None


def _file_md5(path: str) -> str:
    if not path or not os.path.isfile(path):
        return ""
    try:
        if os.path.getsize(path) > 64 * 1024 * 1024:
            return ""
        h = hashlib.md5()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest().lower()
    except OSError:
        return ""


class RetroAchievementsClient:
    """Client sincrono (usato da worker QThread) per RetroAchievements."""

    def __init__(self, username: str, api_key: str, cache_dir: str = "", session: Optional[requests.Session] = None):
        self.username = (username or "").strip()
        self.api_key = (api_key or "").strip()
        self.cache_dir = cache_dir
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", USER_AGENT)

    def is_configured(self) -> bool:
        return bool(self.username and self.api_key)

    def _get_console_game_list(self, console_id: int) -> list[dict]:
        cache_file = os.path.join(self.cache_dir, f"ra_console_{console_id}.json") if self.cache_dir else ""
        if cache_file and os.path.isfile(cache_file):
            try:
                if (time.time() - os.path.getmtime(cache_file)) < 7 * 86400:
                    with open(cache_file, encoding="utf-8") as fh:
                        data = json.load(fh)
                    if isinstance(data, list):
                        return data
            except (OSError, ValueError):
                pass
        r = self.session.get(
            f"{RA_API_BASE}/API_GetGameList.php",
            params={"i": console_id, "h": 1, "f": 1, "y": self.api_key},
            timeout=TIMEOUT,
        )
        r.raise_for_status()
        data = r.json()
        if not isinstance(data, list):
            return []
        if cache_file:
            try:
                os.makedirs(self.cache_dir, exist_ok=True)
                with open(cache_file, "w", encoding="utf-8") as fh:
                    json.dump(data, fh, ensure_ascii=False)
            except OSError:
                pass
        return data

    def find_game_id(self, platform_name: str, title: str, rom_abs_path: str = "") -> Optional[int]:
        cid = resolve_ra_console_id(platform_name)
        if cid is None:
            return None
        games = self._get_console_game_list(cid)
        if not games:
            return None
        md5 = _file_md5(rom_abs_path)
        if md5:
            for g in games:
                hashes = g.get("Hashes") or []
                if any(str(h).lower() == md5 for h in hashes):
                    return int(g["ID"])
        best = _best_title_match(title, games, lambda g: g.get("Title", ""), min_ratio=0.80)
        if best and best.get("ID"):
            return int(best["ID"])
        return None

    def fetch_game_progress(
        self,
        platform_name: str,
        title: str,
        rom_abs_path: str = "",
        known_ra_id: Optional[int] = None,
    ) -> Optional[dict]:
        if not self.is_configured():
            return None
        ra_id = known_ra_id or self.find_game_id(platform_name, title, rom_abs_path)
        if not ra_id:
            return None
        r = self.session.get(
            f"{RA_API_BASE}/API_GetGameInfoAndUserProgress.php",
            params={"u": self.username, "y": self.api_key, "g": int(ra_id)},
            timeout=TIMEOUT,
        )
        r.raise_for_status()
        data = r.json()
        if not isinstance(data, dict):
            return None
        ach_raw = data.get("Achievements") or {}
        achievements: list[dict] = []
        if isinstance(ach_raw, dict):
            for _aid, item in ach_raw.items():
                if not isinstance(item, dict):
                    continue
                achievements.append({
                    "id": int(item.get("ID", 0) or 0),
                    "title": str(item.get("Title", "")),
                    "description": str(item.get("Description", "")),
                    "points": int(item.get("Points", 0) or 0),
                    "unlocked": bool(item.get("DateEarned") or item.get("DateEarnedHardcore")),
                    "date_earned": str(item.get("DateEarnedHardcore") or item.get("DateEarned") or ""),
                    "order": int(item.get("DisplayOrder", 0) or 0),
                })
        achievements.sort(key=lambda a: (not a["unlocked"], a["order"], a["id"]))
        total = int(data.get("NumAchievements") or len(achievements) or 0)
        unlocked = int(data.get("NumAwardedToUser") or sum(1 for a in achievements if a["unlocked"]))
        return {
            "ra_game_id": int(ra_id),
            "title": str(data.get("Title") or title),
            "total": total,
            "unlocked": unlocked,
            "achievements": achievements,
        }
