"""
scrapers/sources.py - Implementazioni dei singoli provider di metadati e copertine.
"""
from __future__ import annotations

import datetime
import html
import json
import os
import re
import sqlite3
import threading
import time
import xml.etree.ElementTree as ET
import zipfile
from typing import Optional
from urllib.parse import quote, unquote

import requests

from database import clean_title
from .base import (
    BaseScraper,
    ScrapeResult,
    TIMEOUT,
    USER_AGENT,
    _best_title_match,
    _build_title_candidates,
    _compute_rom_hashes,
    _norm,
    _norm_title,
    _parse_year,
    _strip_accents,
)

class TheGamesDBScraper(BaseScraper):
    name = "thegamesdb"
    BASE = "https://api.thegamesdb.net/v1"

    def __init__(self, api_key: str, session: Optional[requests.Session] = None, lang: str = "it"):
        super().__init__(session, lang=lang)
        self.api_key = api_key.strip()
        self._platforms_cache: Optional[dict[str, int]] = None
        self._genres_cache: Optional[dict[int, str]] = None
        self._devs_cache: Optional[dict[int, str]] = None
        self._pubs_cache: Optional[dict[int, str]] = None

    def is_configured(self) -> bool:
        return bool(self.api_key)

    def _get(self, endpoint: str, params: dict) -> dict:
        p = dict(params, apikey=self.api_key)
        r = self.session.get(f"{self.BASE}/{endpoint}", params=p, timeout=TIMEOUT)
        r.raise_for_status()
        return r.json()

    def _platform_id(self, platform_name: str) -> Optional[int]:
        if self._platforms_cache is None:
            data = self._get("Platforms", {})
            items = data.get("data", {}).get("platforms", {})
            self._platforms_cache = {
                _norm(v.get("name", "")): int(k) for k, v in items.items() if v.get("name")
            }
        target = _norm(platform_name)
        if target in self._platforms_cache:
            return self._platforms_cache[target]
        for k, pid in self._platforms_cache.items():
            if target in k or k in target:
                return pid
        return None

    def _lookup_tables(self) -> None:
        if self._genres_cache is None:
            g = self._get("Genres", {}).get("data", {}).get("genres", {})
            self._genres_cache = {int(k): v.get("name", "") for k, v in g.items()}
        if self._devs_cache is None:
            d = self._get("Developers", {}).get("data", {}).get("developers", {})
            self._devs_cache = {int(k): v.get("name", "") for k, v in d.items()}
        if self._pubs_cache is None:
            p = self._get("Publishers", {}).get("data", {}).get("publishers", {})
            self._pubs_cache = {int(k): v.get("name", "") for k, v in p.items()}

    def search(self, title: str, platform_name: str, rom_file: str = "") -> Optional[ScrapeResult]:
        if not self.is_configured():
            return None
        params = {
            "name": title,
            "fields": "players,publishers,genres,overview,rating",
            "include": "boxart",
        }
        pid = self._platform_id(platform_name)
        if pid is not None:
            params["filter[platform]"] = pid

        payload = self._get("Games/ByGameName", params)
        games = payload.get("data", {}).get("games") or []
        if not games:
            return None

        self._lookup_tables()
        best = _best_title_match(
            clean_title(title) or title,
            games,
            lambda x: x.get("game_title", ""),
            min_ratio=0.72,
        )
        if not best:
            return None
        gid = str(best["id"])

        box_url = ""
        fanart_urls: list[str] = []
        shot_urls: list[str] = []
        inc = payload.get("include", {}).get("boxart", {})
        base_img = inc.get("base_url", {}).get("original") or inc.get("base_url", {}).get("large") or inc.get("base_url", {}).get("medium") or ""
        for img in inc.get("data", {}).get(gid, []):
            fn = img.get("filename", "")
            if not fn or not base_img:
                continue
            itype = img.get("type")
            if itype == "boxart" and img.get("side") == "front" and not box_url:
                box_url = base_img + fn
            elif itype == "fanart":
                u = base_img + fn
                if u not in fanart_urls:
                    fanart_urls.append(u)
            elif itype == "screenshot":
                u = base_img + fn
                if u not in shot_urls:
                    shot_urls.append(u)
        combined_shots = fanart_urls + [u for u in shot_urls if u not in fanart_urls]
        shot_url = combined_shots[0] if combined_shots else ""

        genres = [self._genres_cache.get(i, "") for i in (best.get("genres") or [])]
        devs = [self._devs_cache.get(i, "") for i in (best.get("developers") or [])]
        pubs = [self._pubs_cache.get(i, "") for i in (best.get("publishers") or [])]

        return ScrapeResult(
            source=self.name,
            title=best.get("game_title", ""),
            description=best.get("overview", "") or "",
            genre=", ".join(x for x in genres if x),
            release_year=_parse_year(best.get("release_date")),
            developer=", ".join(x for x in devs if x),
            publisher=", ".join(x for x in pubs if x),
            players=str(best.get("players") or ""),
            boxart_url=box_url,
            screenshot_url=shot_url,
            extra={"screenshots": combined_shots[:10]},
        )


# --------------------------------------------------------------------------
# 2. ScreenScraper (API v2)
# --------------------------------------------------------------------------



_SS_SYSTEM_IDS: dict[str, int] = {
    "mega drive": 1,
    "sega mega drive": 1,
    "genesis": 1,
    "sega genesis": 1,
    "master system": 2,
    "sega master system": 2,
    "nintendo entertainment system": 3,
    "nes": 3,
    "famicom": 3,
    "super nintendo": 4,
    "super nintendo entertainment system": 4,
    "snes": 4,
    "super famicom": 4,
    "game boy": 9,
    "gb": 9,
    "game boy color": 10,
    "gbc": 10,
    "game boy advance": 12,
    "gba": 12,
    "gamecube": 13,
    "nintendo gamecube": 13,
    "nintendo 64": 14,
    "n64": 14,
    "nintendo ds": 15,
    "nds": 15,
    "wii": 16,
    "nintendo wii": 16,
    "nintendo 3ds": 17,
    "3ds": 17,
    "sega 32x": 19,
    "32x": 19,
    "sega cd": 20,
    "mega cd": 20,
    "game gear": 21,
    "sega game gear": 21,
    "sega saturn": 22,
    "saturn": 22,
    "dreamcast": 23,
    "sega dreamcast": 23,
    "atari 2600": 26,
    "atari lynx": 28,
    "lynx": 28,
    "pc engine": 31,
    "turbografx": 31,
    "turbografx 16": 31,
    "playstation": 57,
    "sony playstation": 57,
    "ps1": 57,
    "psx": 57,
    "playstation 2": 58,
    "sony playstation 2": 58,
    "ps2": 58,
    "psp": 61,
    "playstation portable": 61,
    "amiga": 64,
    "commodore 64": 66,
    "c64": 66,
    "arcade": 75,
    "mame": 75,
    "fbneo": 75,
    "final burn": 75,
    "msx": 113,
    "dos": 135,
    "neo geo": 142,
    "neogeo": 142,
    "nintendo switch": 225,
    "switch": 225,
}

_SS_ISO_EXTS = {".iso", ".cue", ".bin", ".chd", ".pbp", ".cso", ".rvz", ".wbfs", ".nsp", ".xci"}


def _resolve_ss_system_id(platform_name: str) -> Optional[int]:
    low = _norm(platform_name)
    if not low:
        return None
    if low in _SS_SYSTEM_IDS:
        return _SS_SYSTEM_IDS[low]
    for k, sid in sorted(_SS_SYSTEM_IDS.items(), key=lambda kv: -len(kv[0])):
        if re.search(rf"\b{re.escape(k)}\b", low):
            return sid
    return None


class ScreenScraper(BaseScraper):
    name = "screenscraper"
    URL = "https://api.screenscraper.fr/api2/jeuInfos.php"
    SEARCH_URL = "https://api.screenscraper.fr/api2/jeuRecherche.php"
    _api_lock = threading.Lock()

    def __init__(self, user: str, password: str, session: Optional[requests.Session] = None, lang: str = "it"):
        super().__init__(session, lang=lang)
        self.user = user.strip()
        self.password = password.strip()

    @staticmethod
    def _dev_creds() -> tuple[str, str]:
        try:
            from .ss_dev_creds import SS_DEV_ID, SS_DEV_PASSWORD  # type: ignore[import-not-found]
            if SS_DEV_ID and SS_DEV_PASSWORD:
                return SS_DEV_ID.strip(), SS_DEV_PASSWORD.strip()
        except ImportError:
            pass
        return os.environ.get("SS_DEV_ID", "").strip(), os.environ.get("SS_DEV_PASSWORD", "").strip()

    def is_configured(self) -> bool:
        dev_id, dev_pw = self._dev_creds()
        return bool(self.user and self.password and dev_id and dev_pw)

    def _base_params(self) -> dict[str, str]:
        dev_id, dev_pw = self._dev_creds()
        params = {
            "ssid": self.user,
            "sspassword": self.password,
            "softname": "EasyLauncher",
            "output": "json",
        }
        if dev_id and dev_pw:
            params["devid"] = dev_id
            params["devpassword"] = dev_pw
        return params

    def _parse_jeu(self, jeu: dict) -> ScrapeResult:
        # Priorita': lingua scelta, poi inglese/USA/Europa, poi resto
        lang_order = []
        for code in (self.lang, "en", "us", "eu", "wor", "jp"):
            if code and code not in lang_order:
                lang_order.append(code)
        reg_order = []
        if self.lang in ("it", "fr", "es", "de"):
            reg_order.append(self.lang)
        for code in ("us", "eu", "wor", "uk", "en", "jp"):
            if code not in reg_order:
                reg_order.append(code)

        def pick_lang(entries: list[dict], key: str = "langue") -> str:
            order = reg_order if key == "region" else lang_order
            for lang in order:
                for item in entries or []:
                    if item.get(key) == lang and item.get("text"):
                        return item["text"]
            return (entries[0].get("text", "") if entries else "")

        def pick_media(candidates: list[dict]) -> str:
            for reg in reg_order:
                for m in candidates:
                    if (m.get("region") or "").lower() == reg:
                        return m["url"]
            return candidates[0]["url"] if candidates else ""

        box2d_candidates: list[dict] = []
        box3d_candidates: list[dict] = []
        wheel_hd_candidates: list[dict] = []
        wheel_candidates: list[dict] = []
        video_norm_candidates: list[dict] = []
        video_candidates: list[dict] = []
        fanart_urls: list[str] = []
        shot_urls: list[str] = []
        for m in jeu.get("medias") or []:
            mt = m.get("type", "")
            u = m.get("url", "")
            if not u:
                continue
            if mt == "box-2D":
                box2d_candidates.append(m)
            elif mt == "box-3D":
                box3d_candidates.append(m)
            elif mt == "wheel-hd":
                wheel_hd_candidates.append(m)
            elif mt == "wheel":
                wheel_candidates.append(m)
            elif mt == "video-normalized":
                video_norm_candidates.append(m)
            elif mt == "video":
                video_candidates.append(m)
            elif mt == "fanart":
                if u not in fanart_urls:
                    fanart_urls.append(u)
            elif mt in ("ss", "sstitle"):
                if u not in shot_urls:
                    shot_urls.append(u)
        combined_shots = fanart_urls + [u for u in shot_urls if u not in fanart_urls]
        shot_url = combined_shots[0] if combined_shots else ""
        box_url = pick_media(box2d_candidates) or pick_media(box3d_candidates)
        logo_url = pick_media(wheel_hd_candidates) or pick_media(wheel_candidates)
        video_url = pick_media(video_norm_candidates) or pick_media(video_candidates)

        rating = None
        note = (jeu.get("note") or {}).get("text")
        if note:
            try:
                rating = round(float(note) / 4.0, 1)  # ScreenScraper usa 0..20
            except ValueError:
                pass

        genres = [pick_lang(g.get("noms", [])) for g in (jeu.get("genres") or [])]
        dates = [d.get("text", "") for d in (jeu.get("dates") or [])]

        return ScrapeResult(
            source=self.name,
            title=pick_lang(jeu.get("noms", []), "region"),
            description=pick_lang(jeu.get("synopsis", [])),
            genre=", ".join(x for x in genres if x),
            release_year=_parse_year(dates[0] if dates else None),
            developer=(jeu.get("developpeur") or {}).get("text", ""),
            publisher=(jeu.get("editeur") or {}).get("text", ""),
            players=(jeu.get("joueurs") or {}).get("text", ""),
            rating=rating,
            boxart_url=box_url,
            screenshot_url=shot_url,
            logo_url=logo_url,
            video_url=video_url,
            extra={"screenshots": combined_shots[:10]},
        )

    def search(self, title: str, platform_name: str, rom_file: str = "", rom_path: str = "") -> Optional[ScrapeResult]:
        if not self.is_configured():
            return None
        sys_id = _resolve_ss_system_id(platform_name)
        ext = os.path.splitext((rom_file or rom_path or "").lower())[1]
        params = self._base_params()
        params["romnom"] = rom_file or f"{title}.zip"
        params["romtype"] = "iso" if ext in _SS_ISO_EXTS else "rom"
        if sys_id is not None:
            params["systemeid"] = str(sys_id)
        crc, md5, rom_size = _compute_rom_hashes(rom_path)
        if crc:
            params["crc"] = crc
        if md5:
            params["md5"] = md5
        if rom_size > 0:
            params["romtaille"] = str(rom_size)

        with self._api_lock:
            r = self.session.get(self.URL, params=params, timeout=TIMEOUT)
        if r.status_code in (401, 403, 423, 429):
            return None
        jeu = None
        if r.status_code == 200:
            try:
                jeu = r.json().get("response", {}).get("jeu")
            except ValueError:
                jeu = None

        # Fallback per titolo se l'hash/romnom non trova corrispondenza esatta
        if not jeu and title:
            q_clean = clean_title(title) or title
            sparams = self._base_params()
            sparams["recherche"] = q_clean
            if sys_id is not None:
                sparams["systemeid"] = str(sys_id)
            with self._api_lock:
                sr = self.session.get(self.SEARCH_URL, params=sparams, timeout=TIMEOUT)
            if sr.status_code == 200:
                try:
                    jeux = sr.json().get("response", {}).get("jeux") or []
                except ValueError:
                    jeux = []
                if isinstance(jeux, dict):
                    jeux = [jeux]
                if jeux:
                    def _jeu_title(j: dict) -> str:
                        noms = j.get("noms") or []
                        for n in noms:
                            if n.get("text"):
                                return n["text"]
                        return ""
                    best = _best_title_match(q_clean, jeux, _jeu_title)
                    if best is not None:
                        jeu = best

        if not jeu:
            return None
        return self._parse_jeu(jeu)


# --------------------------------------------------------------------------
# 3. IGDB (Twitch OAuth + API v4)
# --------------------------------------------------------------------------

class IGDBScraper(BaseScraper):
    name = "igdb"
    TOKEN_URL = "https://id.twitch.tv/oauth2/token"
    GAMES_URL = "https://api.igdb.com/v4/games"
    _PLATFORM_IDS = {
        "nintendo entertainment system (nes)": 18, "nintendo entertainment system": 18, "nes": 18,
        "super nintendo (snes)": 19, "super nintendo": 19, "snes": 19,
        "nintendo 64": 4, "n64": 4,
        "nintendo gamecube": 21, "gamecube": 21, "ngc": 21,
        "nintendo wii u": 41, "wii u": 41,
        "nintendo wii": 5, "wii": 5,
        "nintendo switch": 130, "switch": 130,
        "game boy advance": 24, "gba": 24,
        "game boy color": 22, "gbc": 22,
        "game boy": 33, "gb": 33,
        "nintendo 3ds": 37, "3ds": 37,
        "nintendo ds": 20, "nds": 20,
        "sony playstation 3": 9, "playstation 3": 9, "ps3": 9,
        "sony playstation 2": 8, "playstation 2": 8, "ps2": 8,
        "sony playstation": 7, "playstation": 7, "ps1": 7, "psx": 7,
        "sony ps vita": 46, "ps vita": 46,
        "sony psp": 38, "psp": 38,
        "sega master system": 64, "master system": 64,
        "sega mega drive": 29, "sega genesis": 29, "mega drive": 29, "megadrive": 29,
        "sega cd": 78, "sega 32x": 30,
        "sega saturn": 32, "saturn": 32,
        "sega dreamcast": 23, "dreamcast": 23,
        "sega game gear": 35, "game gear": 35,
        "microsoft xbox 360": 12, "xbox 360": 12,
        "microsoft xbox": 11, "xbox": 11,
        "dos": 13, "pc dos": 13,
        "arcade (mame)": 52, "arcade": 52, "mame": 52,
        "snk neo geo": 80, "neo geo": 80,
        "nec pc engine": 86, "pc engine": 86,
        "atari 2600": 59, "atari lynx": 61,
        "commodore amiga": 16, "amiga": 16,
        "commodore 64": 15, "c64": 15,
    }

    def __init__(self, client_id: str, client_secret: str, session: Optional[requests.Session] = None, lang: str = "it"):
        super().__init__(session, lang=lang)
        self.client_id = client_id.strip()
        self.client_secret = client_secret.strip()
        self._token: str = ""

    def is_configured(self) -> bool:
        return bool(self.client_id and self.client_secret)

    def _authenticate(self) -> str:
        if self._token:
            return self._token
        r = self.session.post(
            self.TOKEN_URL,
            params={
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "grant_type": "client_credentials",
            },
            timeout=TIMEOUT,
        )
        r.raise_for_status()
        self._token = r.json().get("access_token", "")
        return self._token

    def _resolve_platform_id(self, platform_name: str) -> Optional[int]:
        low = platform_name.lower().strip()
        if low in self._PLATFORM_IDS:
            return self._PLATFORM_IDS[low]
        for k, pid in sorted(self._PLATFORM_IDS.items(), key=lambda item: len(item[0]), reverse=True):
            if re.search(rf"\b{re.escape(k)}\b", low):
                return pid
        return None

    def search(self, title: str, platform_name: str, rom_file: str = "") -> Optional[ScrapeResult]:
        if not self.is_configured():
            return None
        token = self._authenticate()
        if not token:
            return None
        import datetime
        import time
        clean = clean_title(title)
        safe_q = clean.replace('"', '\\"')
        plat_id = self._resolve_platform_id(platform_name)
        where_clause = f"where platforms = ({plat_id}); " if plat_id else ""
        fields = (
            "fields name,summary,first_release_date,release_dates.date,release_dates.platform,"
            "rating,genres.name,"
            "involved_companies.developer,involved_companies.publisher,involved_companies.company.name,"
            "cover.image_id,artworks.image_id,artworks.width,artworks.height,screenshots.image_id; limit 10;"
        )
        headers = {"Client-ID": self.client_id, "Authorization": f"Bearer {token}"}

        time.sleep(0.26)
        query = f'search "{safe_q}"; {where_clause}{fields}'
        r = self.session.post(self.GAMES_URL, data=query, headers=headers, timeout=TIMEOUT)
        r.raise_for_status()
        items = r.json() or []
        if not items:
            return None

        best = _best_title_match(clean, items, lambda x: x.get("name", ""), min_ratio=0.75)
        if not best:
            return None

        def _ts_year(ts_val) -> Optional[int]:
            try:
                return (datetime.datetime(1970, 1, 1) + datetime.timedelta(seconds=int(ts_val))).year
            except (TypeError, ValueError, OverflowError):
                return None

        year = None
        if plat_id and best.get("release_dates"):
            plat_years = [
                y for rd in best["release_dates"]
                if rd.get("platform") == plat_id and rd.get("date")
                and (y := _ts_year(rd["date"])) is not None
            ]
            if plat_years:
                year = min(plat_years)
        if year is None and best.get("first_release_date"):
            year = _ts_year(best["first_release_date"])

        devs, pubs = [], []
        for ic in best.get("involved_companies") or []:
            cname = (ic.get("company") or {}).get("name", "")
            if not cname:
                continue
            if ic.get("developer"):
                devs.append(cname)
            if ic.get("publisher"):
                pubs.append(cname)

        cover_id = (best.get("cover") or {}).get("image_id", "")
        art_urls: list[str] = []
        for art in best.get("artworks") or []:
            aid = art.get("image_id")
            if not aid or aid == cover_id:
                continue
            aw, ah = art.get("width") or 0, art.get("height") or 0
            if aw and ah and ah > aw:
                continue
            u = f"https://images.igdb.com/igdb/image/upload/t_1080p/{aid}.jpg"
            if u not in art_urls:
                art_urls.append(u)
        shots = best.get("screenshots") or []
        shot_urls = [
            f"https://images.igdb.com/igdb/image/upload/t_1080p/{sh['image_id']}.jpg"
            for sh in shots
            if sh.get("image_id") and sh.get("image_id") != cover_id
        ]
        combined_shots = art_urls + [u for u in shot_urls if u not in art_urls]
        shot_url = combined_shots[0] if combined_shots else ""

        rating = round(float(best["rating"]) / 20.0, 1) if best.get("rating") else None

        return ScrapeResult(
            source=self.name,
            title=best.get("name", ""),
            description=best.get("summary", "") or "",
            genre=", ".join(g.get("name", "") for g in (best.get("genres") or []) if g.get("name")),
            release_year=year,
            developer=", ".join(devs),
            publisher=", ".join(pubs),
            rating=rating,
            boxart_url=f"https://images.igdb.com/igdb/image/upload/t_cover_big_2x/{cover_id}.jpg" if cover_id else "",
            screenshot_url=shot_url,
            extra={"screenshots": combined_shots[:10]},
        )


# --------------------------------------------------------------------------
# 4. Libretro Thumbnails (fallback pubblico HTTP senza API key)
# --------------------------------------------------------------------------

_LIBRETRO_PLATFORMS = {
    "nes": "Nintendo - Nintendo Entertainment System",
    "nintendo entertainment system": "Nintendo - Nintendo Entertainment System",
    "famicom": "Nintendo - Nintendo Entertainment System",
    "snes": "Nintendo - Super Nintendo Entertainment System",
    "super nintendo": "Nintendo - Super Nintendo Entertainment System",
    "super nintendo entertainment system": "Nintendo - Super Nintendo Entertainment System",
    "n64": "Nintendo - Nintendo 64",
    "nintendo 64": "Nintendo - Nintendo 64",
    "gb": "Nintendo - Game Boy",
    "game boy": "Nintendo - Game Boy",
    "nintendo game boy": "Nintendo - Game Boy",
    "gbc": "Nintendo - Game Boy Color",
    "game boy color": "Nintendo - Game Boy Color",
    "nintendo game boy color": "Nintendo - Game Boy Color",
    "gba": "Nintendo - Game Boy Advance",
    "game boy advance": "Nintendo - Game Boy Advance",
    "nintendo game boy advance": "Nintendo - Game Boy Advance",
    "nds": "Nintendo - Nintendo DS",
    "nintendo ds": "Nintendo - Nintendo DS",
    "3ds": "Nintendo - Nintendo 3DS",
    "nintendo 3ds": "Nintendo - Nintendo 3DS",
    "gamecube": "Nintendo - GameCube",
    "wii": "Nintendo - Wii",
    "megadrive": "Sega - Mega Drive - Genesis",
    "mega drive": "Sega - Mega Drive - Genesis",
    "genesis": "Sega - Mega Drive - Genesis",
    "sega genesis": "Sega - Mega Drive - Genesis",
    "master system": "Sega - Master System - Mark III",
    "sega master system": "Sega - Master System - Mark III",
    "game gear": "Sega - Game Gear",
    "dreamcast": "Sega - Dreamcast",
    "saturn": "Sega - Saturn",
    "ps1": "Sony - PlayStation",
    "psx": "Sony - PlayStation",
    "playstation": "Sony - PlayStation",
    "ps2": "Sony - PlayStation 2",
    "playstation 2": "Sony - PlayStation 2",
    "psp": "Sony - PlayStation Portable",
    "arcade": "MAME",
    "mame": "MAME",
    "neo geo": "SNK - Neo Geo",
    "snk neo geo": "SNK - Neo Geo",
    "pc engine": "NEC - PC Engine - TurboGrafx 16",
}


class LibretroScraper(BaseScraper):
    """Fallback HTTP su thumbnails.libretro.com (nessuna chiave API richiesta)."""

    name = "libretro"
    BASE = "https://thumbnails.libretro.com"

    def __init__(self, session: requests.Session, lang: str = "en"):
        super().__init__(session, lang=lang)
        self._dir_cache: dict[tuple[str, str], list[str]] = {}
        self._dat_only_keys: set[tuple[str, str]] = set()
        self._meta_cache: dict[str, dict[str, dict[str, str]]] = {}
        self._meta_lock = threading.Lock()

    def is_configured(self) -> bool:
        return True

    @staticmethod
    def _resolve_repo(platform_name: str) -> str:
        key = _norm(platform_name)
        if key in _LIBRETRO_PLATFORMS:
            return _LIBRETRO_PLATFORMS[key]
        for k, repo in _LIBRETRO_PLATFORMS.items():
            if k in key or key in k:
                return repo
        return platform_name

    def _exists(self, url: str) -> bool:
        try:
            r = self.session.head(url, timeout=6, allow_redirects=True)
            return r.status_code == 200
        except requests.RequestException:
            return False

    def _list_folder_pngs(self, repo: str, folder: str) -> list[str]:
        key = (repo, folder)
        with self._meta_lock:
            if key in self._dir_cache:
                return self._dir_cache[key]

        # thumbnails.libretro.com restituisce 404 sui listing HTML delle cartelle:
        # usiamo l'albero git pubblico di GitHub (1 sola chiamata per console).
        gh_repo = repo.replace(" ", "_")
        if not getattr(self, "_gh_attempted", None):
            self._gh_attempted: set[str] = set()
        if repo not in self._gh_attempted:
            self._gh_attempted.add(repo)
            gh_url = f"https://api.github.com/repos/libretro-thumbnails/{quote(gh_repo)}/git/trees/master?recursive=1"
            try:
                r = self.session.get(gh_url, timeout=15)
                if r.status_code == 200:
                    data = r.json()
                    if not data.get("truncated"):
                        grouped: dict[str, list[str]] = {
                            "Named_Boxarts": [],
                            "Named_Snaps": [],
                            "Named_Titles": [],
                        }
                        for item in data.get("tree", []):
                            p = item.get("path", "")
                            if not p.lower().endswith(".png") or "/" not in p:
                                continue
                            fld, fname = p.split("/", 1)
                            if fld in grouped and "/" not in fname:
                                grouped[fld].append(fname)
                        for fld, flist in grouped.items():
                            self._dir_cache[(repo, fld)] = flist
                        if key in self._dir_cache:
                            return self._dir_cache[key]
                # Fallback a 2 step per repository grandi (es. Nintendo DS, PS2, MAME)
                rm = self.session.get(
                    f"https://api.github.com/repos/libretro-thumbnails/{quote(gh_repo)}/git/trees/master",
                    timeout=15,
                )
                if rm.status_code == 200:
                    for item in rm.json().get("tree", []):
                        fld = item.get("path", "")
                        sha = item.get("sha", "")
                        if fld in ("Named_Boxarts", "Named_Snaps", "Named_Titles") and sha:
                            rs = self.session.get(
                                f"https://api.github.com/repos/libretro-thumbnails/{quote(gh_repo)}/git/trees/{sha}",
                                timeout=20,
                            )
                            if rs.status_code == 200:
                                self._dir_cache[(repo, fld)] = [
                                    x["path"]
                                    for x in rs.json().get("tree", [])
                                    if x.get("path", "").lower().endswith(".png") and "/" not in x.get("path", "")
                                ]
                    if key in self._dir_cache:
                        return self._dir_cache[key]
            except (requests.RequestException, ValueError):
                pass

        url = f"{self.BASE}/{quote(repo)}/{folder}/"
        files: list[str] = []
        try:
            r = self.session.get(url, timeout=10)
            if r.status_code == 200 and r.text:
                for m in re.finditer(r'href="([^"]+\.png)"', r.text, re.IGNORECASE):
                    raw = unquote(m.group(1)).rsplit("/", 1)[-1]
                    if raw:
                        files.append(raw)
        except requests.RequestException:
            pass
        if not files and repo != "MAME":
            for dat_kind in ("no-intro", "releaseyear"):
                try:
                    dat_url = f"https://raw.githubusercontent.com/libretro/libretro-database/master/metadat/{dat_kind}/{quote(repo)}.dat"
                    rd = self.session.get(dat_url, timeout=15)
                    if rd.status_code == 200 and rd.text:
                        seen_c: set[str] = set()
                        for cm in re.finditer(r'(?:comment|name)\s+"([^"]+)"', rd.text):
                            c = cm.group(1).strip()
                            if c and c not in seen_c:
                                seen_c.add(c)
                                safe_c = re.sub(r'[&*/:`<>?\\|"]', "_", c)
                                files.append(f"{safe_c}.png")
                        if files:
                            self._dat_only_keys.add(key)
                            break
                except requests.RequestException:
                    pass
        self._dir_cache[key] = files
        return files

    @staticmethod
    def _romaji_norm(text: str) -> str:
        t = _norm_title(text)
        if not t:
            return ""
        t = re.sub(r"\bwo\b", "o", t)
        t = re.sub(r"\bgameboy\b", "game boy", t)
        t = re.sub(r"\bkurabu\b", "club", t)
        t = re.sub(r"\bariimaa\b", "arremer", t)
        t = re.sub(r"\bkureyon\b", "crayon", t)
        t = re.sub(r"\bshinchan\b", "shin chan", t)
        t = re.sub(r"\bdoomtroopers\b", "doom troopers", t)
        t = re.sub(r"\byokho\b", "yohko", t)
        t = re.sub(r"\bthree\b", "3", t)
        t = re.sub(r"\blipp?le\b", "ripple", t)
        t = re.sub(r"\bbattlecity\b", "battle city", t)
        t = re.sub(r"\bshi\s*kin\s*jou\b", "shikinjo", t)
        t = t.replace("ou", "o").replace("oo", "o").replace("uu", "u")
        t = t.replace("sy", "sh").replace("ty", "ch").replace("tu", "tsu")
        t = t.replace("si", "shi").replace("ti", "chi").replace("hu", "fu")
        return t

    @staticmethod
    def _installment_numbers(norm_text: str) -> set[str]:
        roman = {"ii": "2", "iii": "3", "iv": "4", "vi": "6", "vii": "7", "viii": "8", "ix": "9", "three": "3"}
        nums: set[str] = set()
        toks = norm_text.split()
        for idx, tok in enumerate(toks):
            if tok.isdigit():
                if 1980 <= int(tok) <= 2035:
                    continue
                nxt = toks[idx + 1] if idx + 1 < len(toks) else ""
                if tok == "2" and nxt in ("game", "games"):
                    continue
                nums.add(tok)
            elif tok in roman:
                nums.add(roman[tok])
        return nums

    def _find_best_in_index(
        self, repo: str, folder: str, query: str, regions: tuple[str, ...]
    ) -> str:
        from difflib import SequenceMatcher

        _roman_map = {"ii": "2", "iii": "3", "iv": "4", "vi": "6", "vii": "7", "viii": "8", "ix": "9"}
        _roman_re = re.compile(r"\b(ii|iii|iv|vi|vii|viii|ix)\b")
        nq = _norm_title(query)
        rq = _roman_re.sub(lambda m: _roman_map[m.group(1)], self._romaji_norm(query))
        if not nq:
            return ""
        files = self._list_folder_pngs(repo, folder)
        if not files:
            return ""

        q_nums = self._installment_numbers(nq)
        _stop = {
            "the", "a", "an", "of", "in", "on", "at", "to", "by", "for", "and", "or", "s",
            "de", "la", "le", "da", "el", "no", "series", "goukaku", "boy", "gold",
            "translator", "masters",
        }
        q_tokens = list(dict.fromkeys(t for t in rq.split() if t not in _stop))

        def region_rank(fname: str) -> int:
            fl = fname.lower()
            comp_pen = -5 if any(k in fl for k in ("namcot collection", "namco museum", "virtual console", "switch online", "evercade", "classic mini")) else 0
            for idx, reg in enumerate(regions):
                reg_word = reg.strip("()")
                if reg in fname or re.search(rf"\([^)]*\b{re.escape(reg_word)}\b[^)]*\)", fname):
                    return (len(regions) - idx) + comp_pen
            if "USA" in fname:
                return 3 + comp_pen
            if "Europe" in fname:
                return 2 + comp_pen
            if "World" in fname:
                return 1 + comp_pen
            return 0 + comp_pen

        best_file = ""
        best_key = (0.0, -1)
        dat_candidates: list[tuple[tuple[float, int], str]] = []
        is_dat_only = (repo, folder) in self._dat_only_keys
        for fname in files:
            stem = fname[:-4] if fname.lower().endswith(".png") else fname
            nc = _norm_title(stem)
            rc = _roman_re.sub(lambda m: _roman_map[m.group(1)], self._romaji_norm(stem))
            if not nc:
                continue

            # Protezione sequel/numeri: evita di associare "Mini 4 Boy" a "Mini 4 Boy II"
            # o "Smurfs, The" a "Smurfs 2" o "1500" a "1700"
            c_nums = self._installment_numbers(nc)
            if q_nums and not q_nums.issubset(c_nums):
                continue
            if (c_nums - q_nums) & {"2", "3", "4", "5", "6"}:
                continue

            if nc == nq or rc == rq:
                score = 1.0
            elif len(rq) >= 6 and re.search(rf"(?:^| ){re.escape(rq)}(?:$| )", rc):
                score = 0.92
            else:
                q_toks = rq.split()
                c_toks = rc.split()
                qi = 0
                for ct in c_toks:
                    if qi < len(q_toks) and ct == q_toks[qi]:
                        qi += 1
                if q_toks and qi == len(q_toks):
                    extra_toks = len(c_toks) - len(q_toks)
                    score = max(0.80, 0.96 - extra_toks * 0.04)
                elif len(c_toks) >= 3 and len(q_toks) > len(c_toks) and q_toks[: len(c_toks)] == c_toks:
                    score = 0.86
                elif (
                    len(c_toks) >= 2
                    and len(q_toks) > len(c_toks)
                    and any(q_toks[i : i + len(c_toks)] == c_toks for i in range(len(q_toks) - len(c_toks) + 1))
                ):
                    score = 0.85
                else:
                    score = SequenceMatcher(None, rq, rc).ratio()
                if score < 0.78 and len(q_tokens) >= 2:
                    c_tokens = set(c_toks)
                    hits = sum(
                        1
                        for qt in q_tokens
                        if qt in c_tokens or (len(qt) >= 5 and any(ct.startswith(qt) for ct in c_tokens))
                    )
                    if hits >= 2 and hits / len(q_tokens) >= 0.65:
                        score = max(score, 0.78 + 0.10 * (hits / len(q_tokens)))
                if score < 0.78:
                    q_nospace = rq.replace(" ", "")
                    c_nospace = rc.replace(" ", "")
                    if len(q_nospace) >= 6 and c_nospace.startswith(q_nospace):
                        score = 0.90
                    elif len(c_nospace) >= 6 and q_nospace.startswith(c_nospace) and len(c_nospace) >= len(q_nospace) * 0.72:
                        score = 0.85

            if score < 0.78:
                continue
            score_key = (round(score, 3), region_rank(fname))
            if is_dat_only:
                dat_candidates.append((score_key, fname))
            if score_key > best_key:
                best_key = score_key
                best_file = fname
        if is_dat_only and dat_candidates:
            dat_candidates.sort(key=lambda x: x[0], reverse=True)
            gh_repo = repo.replace(" ", "_").replace("&", "_")
            for _sk, cand_f in dat_candidates[:5]:
                u = f"{self.BASE}/{quote(repo)}/{folder}/{quote(cand_f)}"
                if self._exists(u):
                    return u
                ru = f"https://raw.githubusercontent.com/libretro-thumbnails/{quote(gh_repo, safe='_-')}/master/{folder}/{quote(cand_f)}"
                if self._exists(ru):
                    return ru
            base_q = clean_title(query)
            if base_q:
                for reg_suf in ("(USA)", "(Europe)", "(Japan)", "(World)", "(Japan) (Unl)", "(USA) (Unl)"):
                    cand_f2 = f"{base_q} {reg_suf}.png"
                    ru2 = f"https://raw.githubusercontent.com/libretro-thumbnails/{quote(gh_repo, safe='_-')}/master/{folder}/{quote(cand_f2)}"
                    if self._exists(ru2):
                        return ru2
            return ""
        if not best_file:
            return ""
        return f"{self.BASE}/{quote(repo)}/{folder}/{quote(best_file)}"

    def _load_metadat(self, repo: str) -> dict[str, dict[str, str]]:
        if not repo or repo == "MAME":
            return {}
        if repo in self._meta_cache:
            return self._meta_cache[repo]
        with self._meta_lock:
            if repo in self._meta_cache:
                return self._meta_cache[repo]
            out: dict[str, dict[str, str]] = {}
            repo_q = quote(repo)
            for kind in ("developer", "publisher", "genre", "releaseyear", "maxusers"):
                try:
                    r = self.session.get(
                        f"https://raw.githubusercontent.com/libretro/libretro-database/master/metadat/{kind}/{repo_q}.dat",
                        timeout=15,
                    )
                    if not r.ok:
                        continue
                    pat = r'\busers\s+(\d+)' if kind == "maxusers" else rf'\b{kind}\s+"([^"]+)"'
                    dest_key = "players" if kind == "maxusers" else kind
                    for m in re.finditer(r"game\s*\((.*?)\r?\n\)", r.text, re.S):
                        blk = m.group(1)
                        cm = re.search(r'(?:comment|name)\s+"([^"]+)"', blk)
                        vm = re.search(pat, blk)
                        if not cm or not vm:
                            continue
                        nk = _norm_title(cm.group(1).strip())
                        val = vm.group(1).strip()
                        if nk and val:
                            out.setdefault(nk, {}).setdefault(dest_key, val)
                except Exception:
                    pass
            self._meta_cache[repo] = out
            return out

    def search(self, title: str, platform_name: str, rom_file: str = "") -> Optional[ScrapeResult]:
        repo = self._resolve_repo(platform_name)
        candidates = []
        if rom_file:
            candidates.append(os.path.splitext(os.path.basename(rom_file))[0])
        if title and title not in candidates:
            candidates.append(title)
        cleaned = clean_title(rom_file) if rom_file else ""
        for cand in _build_title_candidates(cleaned or title):
            if cand and cand not in candidates:
                candidates.append(cand)
        # Varianti comuni No-Intro ordinate in base alla lingua preferita (fallback inglese)
        region_by_lang = {
            "it": ("(Italy)", "(Europe)", "(USA)", "(World)", "(Japan)"),
            "fr": ("(France)", "(Europe)", "(USA)", "(World)", "(Japan)"),
            "es": ("(Spain)", "(Europe)", "(USA)", "(World)", "(Japan)"),
            "de": ("(Germany)", "(Europe)", "(USA)", "(World)", "(Japan)"),
            "en": ("(USA)", "(Europe)", "(World)", "(Japan)"),
        }
        regions = region_by_lang.get(self.lang, region_by_lang["en"])
        for base in list(candidates):
            for region in regions:
                if "(" not in base:
                    candidates.append(f"{base} {region}")

        box_url = ""
        shot_url = ""
        logo_url = ""
        repo_q = quote(repo)

        for name in candidates:
            # Libretro sostituisce & * / : ` < > ? \ | con _
            safe = re.sub(r'[&*/:`<>?\\|"]', "_", name)
            name_q = quote(safe)
            if not box_url:
                u = f"{self.BASE}/{repo_q}/Named_Boxarts/{name_q}.png"
                if self._exists(u):
                    box_url = u
            if not shot_url:
                u = f"{self.BASE}/{repo_q}/Named_Snaps/{name_q}.png"
                if self._exists(u):
                    shot_url = u
            if box_url and shot_url:
                break

        # Fallback con scrematura per similarità e priorità regione sull'indice Libretro (stile Beacon)
        fuzzy_q = cleaned or clean_title(title) or title
        for fq in _build_title_candidates(fuzzy_q):
            if not box_url:
                box_url = self._find_best_in_index(repo, "Named_Boxarts", fq, regions)
            if not shot_url:
                shot_url = self._find_best_in_index(repo, "Named_Snaps", fq, regions)
            if box_url and shot_url:
                break

        meta_map = self._load_metadat(repo)
        meta_hit: dict[str, str] = {}
        for mq in [cleaned, clean_title(title), title, fuzzy_q]:
            nk = _norm_title(mq or "")
            if nk and nk in meta_map:
                meta_hit = meta_map[nk]
                break

        if not box_url and not shot_url and not logo_url and not meta_hit:
            return None

        ry = _parse_year(meta_hit.get("releaseyear", "")) if meta_hit.get("releaseyear") else None
        return ScrapeResult(
            source=self.name,
            genre=meta_hit.get("genre", ""),
            release_year=ry,
            developer=meta_hit.get("developer", ""),
            publisher=meta_hit.get("publisher", ""),
            players=meta_hit.get("players", ""),
            boxart_url=box_url,
            screenshot_url=shot_url,
            logo_url=logo_url,
        )



class SteamScraper(BaseScraper):
    """Scraper pubblico Steam Store (nessuna API key richiesta)."""

    name = "steam"
    _LANG_MAP = {
        "it": "italian",
        "en": "english",
        "fr": "french",
        "es": "spanish",
        "de": "german",
    }

    def is_configured(self) -> bool:
        return True

    def search(self, title: str, platform_name: str, rom_file: str = "") -> Optional[ScrapeResult]:
        clean = clean_title(title)
        r = self.session.get(
            "https://store.steampowered.com/api/storesearch/",
            params={"term": clean, "cc": "us", "l": "en"},
            timeout=TIMEOUT,
        )
        if not r.ok:
            return None
        items = r.json().get("items") or []
        best = _best_title_match(clean, items, lambda x: x.get("name", ""))
        if not best:
            return None
        appid = best.get("id")
        if not appid:
            return None

        steam_lang = self._LANG_MAP.get(self.lang, "english")
        rd = self.session.get(
            "https://store.steampowered.com/api/appdetails",
            params={"appids": appid, "l": steam_lang},
            timeout=TIMEOUT,
        )
        if not rd.ok:
            return None
        entry = (rd.json() or {}).get(str(appid), {})
        if not entry.get("success") or not entry.get("data"):
            return None
        data = entry["data"]

        desc_raw = data.get("short_description") or data.get("about_the_game") or ""
        desc = re.sub(r"<[^>]+>", " ", desc_raw)
        desc = re.sub(r"\s+", " ", desc).strip()

        genres = ", ".join(g.get("description", "") for g in (data.get("genres") or []) if g.get("description"))
        devs = ", ".join(data.get("developers") or [])
        pubs = ", ".join(data.get("publishers") or [])

        year = None
        rel = (data.get("release_date") or {}).get("date", "")
        m = re.search(r"(\d{4})", rel)
        if m:
            year = int(m.group(1))

        box_url = f"https://cdn.akamai.steamstatic.com/steam/apps/{appid}/library_600x900_2x.jpg"
        try:
            if self.session.head(box_url, timeout=4).status_code != 200:
                box_url = data.get("header_image") or ""
        except requests.RequestException:
            box_url = data.get("header_image") or ""

        hero_urls: list[str] = []
        hero_cand = f"https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/{appid}/library_hero.jpg"
        try:
            if self.session.head(hero_cand, timeout=4).status_code == 200:
                hero_urls.append(hero_cand)
        except requests.RequestException:
            pass
        for bg_key in ("background_raw", "background"):
            bg_u = (data.get(bg_key) or "").strip()
            if bg_u and bg_u not in hero_urls:
                hero_urls.append(bg_u)
        shots = data.get("screenshots") or []
        shot_urls = [s.get("path_full", "") for s in shots if s.get("path_full")]
        combined_shots = hero_urls + [u for u in shot_urls if u not in hero_urls]
        shot_url = combined_shots[0] if combined_shots else (data.get("header_image") or "")
        movies = data.get("movies") or []
        vid_url = ""
        if movies and isinstance(movies[0], dict):
            mp4 = movies[0].get("mp4") or {}
            vid_url = (mp4.get("480") or mp4.get("max") or "").strip()

        logo_url = f"https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/{appid}/logo.png"
        try:
            if self.session.head(logo_url, timeout=4).status_code != 200:
                logo_url = ""
        except requests.RequestException:
            logo_url = ""

        return ScrapeResult(
            source=self.name,
            title=data.get("name") or "",
            description=desc,
            genre=genres,
            release_year=year,
            developer=devs,
            publisher=pubs,
            boxart_url=box_url,
            screenshot_url=shot_url,
            logo_url=logo_url,
            video_url=vid_url,
            extra={"screenshots": combined_shots[:10]},
        )


class GOGScraper(BaseScraper):
    """Scraper pubblico catalogo GOG (nessuna API key richiesta)."""

    name = "gog"

    def is_configured(self) -> bool:
        return True

    def search(self, title: str, platform_name: str, rom_file: str = "") -> Optional[ScrapeResult]:
        clean = clean_title(title)
        r = self.session.get(
            "https://catalog.gog.com/v1/catalog",
            params={"query": f"like:{clean}", "limit": "5"},
            timeout=TIMEOUT,
        )
        if not r.ok:
            return None
        products = r.json().get("products") or []
        p = _best_title_match(clean, products, lambda x: x.get("title", ""))
        if not p:
            return None

        genres = ", ".join(g.get("name", "") for g in (p.get("genres") or []) if g.get("name"))
        devs = ", ".join(p.get("developers") or [])
        pubs = ", ".join(p.get("publishers") or [])
        year = None
        rel = str(p.get("releaseDate") or "")
        m = re.search(r"(\d{4})", rel)
        if m:
            year = int(m.group(1))

        box_url = p.get("coverVertical") or p.get("coverHorizontal") or ""
        shots = p.get("screenshots") or []
        shot_url = ""
        if shots and isinstance(shots[0], str):
            shot_url = shots[0].replace("{formatter}", "ggvgm_2x")

        return ScrapeResult(
            source=self.name,
            title=p.get("title") or "",
            genre=genres,
            release_year=year,
            developer=devs,
            publisher=pubs,
            boxart_url=box_url,
            screenshot_url=shot_url,
            logo_url="",
        )


class WikipediaScraper(BaseScraper):
    """Scraper pubblico Wikipedia (nessuna API key richiesta)."""

    name = "wikipedia"
    _WIKI_HEADERS = {"User-Agent": "EasyLauncher/1.0 (https://github.com/matteo0984/EasyLauncher)"}

    def is_configured(self) -> bool:
        return True

    def search(self, title: str, platform_name: str, rom_file: str = "") -> Optional[ScrapeResult]:
        clean = clean_title(title)
        if not clean:
            return None
        hosts = [f"{self.lang}.wikipedia.org", "en.wikipedia.org"] if self.lang != "en" else ["en.wikipedia.org"]

        def _wiki_get(url: str, params: dict | None = None):
            resp = None
            for attempt in range(3):
                try:
                    resp = self.session.get(url, params=params, headers=self._WIKI_HEADERS, timeout=TIMEOUT)
                except requests.RequestException:
                    time.sleep(0.7 * (attempt + 1))
                    continue
                if resp.status_code in (429, 503):
                    time.sleep(0.8 * (attempt + 1))
                    continue
                return resp
            return resp

        for host in hosts:
            suffix = "videogioco" if host.startswith("it.") else "video game"
            r = _wiki_get(
                f"https://{host}/w/api.php",
                params={
                    "action": "query",
                    "list": "search",
                    "srsearch": f"{clean} {suffix}",
                    "srlimit": "5",
                    "format": "json",
                },
            )
            if r is None or not r.ok:
                continue
            hits = r.json().get("query", {}).get("search") or []
            best_hit = _best_title_match(
                clean,
                hits,
                lambda x: re.sub(r"\s*\([^)]*\)\s*$", "", x.get("title", "")),
                min_ratio=0.72,
            )
            if not best_hit:
                continue
            page_title = best_hit["title"]
            rs = _wiki_get(f"https://{host}/api/rest_v1/page/summary/{quote(page_title.replace(' ', '_'))}")
            if rs is None or not rs.ok:
                continue
            data = rs.json()
            desc = (data.get("extract") or "").strip()
            img = (data.get("originalimage") or {}).get("source") or (data.get("thumbnail") or {}).get("source") or ""
            if desc or img:
                return ScrapeResult(
                    source=self.name,
                    title=data.get("title") or "",
                    description=desc,
                    boxart_url=img,
                )
        return None


class LaunchBoxScraper(BaseScraper):
    """Scraper pubblico LaunchBox GamesDB (nessuna API key richiesta)."""

    name = "launchbox"
    _WEB_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    _req_lock = threading.Lock()
    _last_req_ts = 0.0
    _xml_lock = threading.Lock()
    _xml_local = threading.local()
    _plat_rows_cache: dict[tuple[str, ...], list[tuple]] = {}
    _cache_dir = ""

    def is_configured(self) -> bool:
        return True

    def _ensure_xml_db(self) -> str:
        if not self._cache_dir:
            return ""
        db_path = os.path.join(self._cache_dir, "launchbox_meta.db")
        try:
            if os.path.isfile(db_path) and os.path.getsize(db_path) > 100_000:
                if (time.time() - os.path.getmtime(db_path)) < 30 * 86400:
                    return db_path
        except OSError:
            pass
        with LaunchBoxScraper._xml_lock:
            try:
                if os.path.isfile(db_path) and os.path.getsize(db_path) > 100_000:
                    if (time.time() - os.path.getmtime(db_path)) < 30 * 86400:
                        return db_path
            except OSError:
                pass
            zip_tmp = db_path + ".zip.tmp"
            db_tmp = db_path + ".tmp"
            try:
                import zipfile
                import xml.etree.ElementTree as ET

                os.makedirs(self._cache_dir, exist_ok=True)
                r = self.session.get(
                    "https://gamesdb.launchbox-app.com/Metadata.zip",
                    headers={"User-Agent": self._WEB_UA},
                    stream=True,
                    timeout=60,
                )
                if not r.ok:
                    return db_path if os.path.isfile(db_path) else ""
                with open(zip_tmp, "wb") as f:
                    for ch in r.iter_content(1048576):
                        if ch:
                            f.write(ch)
                if os.path.exists(db_tmp):
                    os.remove(db_tmp)
                conn = sqlite3.connect(db_tmp)
                conn.execute("PRAGMA journal_mode=OFF")
                conn.execute("PRAGMA synchronous=OFF")
                conn.execute(
                    "CREATE TABLE games (id INTEGER PRIMARY KEY, platform TEXT, name TEXT, norm TEXT, "
                    "overview TEXT, genres TEXT, release_year INTEGER, developer TEXT, publisher TEXT, "
                    "players TEXT, rating REAL)"
                )
                conn.execute("CREATE TABLE alt_names (game_id INTEGER, norm TEXT, name TEXT)")
                games_batch: list[tuple] = []
                alts_batch: list[tuple] = []
                with zipfile.ZipFile(zip_tmp) as zf, zf.open("Metadata.xml") as xf:
                    for _, el in ET.iterparse(xf, events=("end",)):
                        if el.tag == "Game":
                            did = el.findtext("DatabaseID")
                            plat = (el.findtext("Platform") or "").strip()
                            name = (el.findtext("Name") or "").strip()
                            if did and plat and name:
                                ry = _parse_year(el.findtext("ReleaseYear") or el.findtext("ReleaseDate") or "")
                                genres = ", ".join(g.strip() for g in (el.findtext("Genres") or "").split(";") if g.strip())
                                cr_raw = (el.findtext("CommunityRating") or "").strip()
                                rating = None
                                if cr_raw:
                                    try:
                                        rating = round(float(cr_raw) * 20.0, 1)
                                    except ValueError:
                                        rating = None
                                games_batch.append((
                                    int(did),
                                    plat,
                                    name,
                                    _norm_title(name),
                                    (el.findtext("Overview") or "").strip(),
                                    genres,
                                    ry,
                                    (el.findtext("Developer") or "").strip(),
                                    (el.findtext("Publisher") or "").strip(),
                                    (el.findtext("MaxPlayers") or "").strip(),
                                    rating,
                                ))
                                if len(games_batch) >= 5000:
                                    conn.executemany(
                                        "INSERT OR REPLACE INTO games VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                                        games_batch,
                                    )
                                    games_batch.clear()
                            el.clear()
                        elif el.tag == "GameAlternateName":
                            did = el.findtext("DatabaseID")
                            aname = (el.findtext("AlternateName") or "").strip()
                            if did and aname:
                                anorm = _norm_title(aname)
                                if anorm:
                                    alts_batch.append((int(did), anorm, aname))
                                    if len(alts_batch) >= 5000:
                                        conn.executemany("INSERT INTO alt_names VALUES (?,?,?)", alts_batch)
                                        alts_batch.clear()
                            el.clear()
                if games_batch:
                    conn.executemany("INSERT OR REPLACE INTO games VALUES (?,?,?,?,?,?,?,?,?,?,?)", games_batch)
                if alts_batch:
                    conn.executemany("INSERT INTO alt_names VALUES (?,?,?)", alts_batch)
                conn.execute("CREATE INDEX idx_lb_plat_norm ON games(LOWER(platform), norm)")
                conn.execute("CREATE INDEX idx_lb_plat ON games(LOWER(platform))")
                conn.execute("CREATE INDEX idx_lb_alt_norm ON alt_names(norm)")
                conn.commit()
                conn.close()
                conn = None
                os.replace(db_tmp, db_path)
                LaunchBoxScraper._plat_rows_cache.clear()
                return db_path
            except Exception:
                return db_path if os.path.isfile(db_path) else ""
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except sqlite3.Error:
                        pass
                for p in (zip_tmp, db_tmp):
                    try:
                        if os.path.exists(p):
                            os.remove(p)
                    except OSError:
                        pass

    def _search_xml_db(self, clean: str, platform_name: str) -> Optional[ScrapeResult]:
        db_path = self._ensure_xml_db()
        if not db_path:
            return None
        aliases = tuple(self._lb_platform_aliases(platform_name))
        if not aliases:
            return None
        conn = getattr(LaunchBoxScraper._xml_local, "conn", None)
        conn_path = getattr(LaunchBoxScraper._xml_local, "path", "")
        if conn is None or conn_path != db_path:
            conn = sqlite3.connect(db_path, check_same_thread=False)
            LaunchBoxScraper._xml_local.conn = conn
            LaunchBoxScraper._xml_local.path = db_path

        ph = ",".join("?" for _ in aliases)
        cands = [_norm_title(c) for c in _build_title_candidates(clean) if _norm_title(c)]
        row = None
        for nc in cands:
            row = conn.execute(
                f"SELECT name, overview, genres, release_year, developer, publisher, players, rating "
                f"FROM games WHERE LOWER(platform) IN ({ph}) AND norm = ? LIMIT 1",
                (*aliases, nc),
            ).fetchone()
            if row is not None:
                break
            row = conn.execute(
                f"SELECT g.name, g.overview, g.genres, g.release_year, g.developer, g.publisher, g.players, g.rating "
                f"FROM alt_names a JOIN games g ON g.id = a.game_id "
                f"WHERE LOWER(g.platform) IN ({ph}) AND a.norm = ? LIMIT 1",
                (*aliases, nc),
            ).fetchone()
            if row is not None:
                break

        if row is None:
            with LaunchBoxScraper._xml_lock:
                plat_rows = LaunchBoxScraper._plat_rows_cache.get(aliases)
            if plat_rows is None:
                plat_rows = conn.execute(
                    f"SELECT name, overview, genres, release_year, developer, publisher, players, rating "
                    f"FROM games WHERE LOWER(platform) IN ({ph})",
                    aliases,
                ).fetchall()
                with LaunchBoxScraper._xml_lock:
                    LaunchBoxScraper._plat_rows_cache[aliases] = plat_rows
            q_inst = LibretroScraper._installment_numbers(_norm_title(clean))
            best = _best_title_match(
                clean,
                [r for r in plat_rows if not q_inst or LibretroScraper._installment_numbers(_norm_title(r[0])) == q_inst],
                lambda r: r[0],
                min_ratio=0.84,
            )
            if best is not None:
                row = best

        if row is None:
            return None
        name, overview, genres, ry, dev, pub, players, rating = row
        return ScrapeResult(
            source=self.name,
            title=name or "",
            description=overview or "",
            genre=genres or "",
            release_year=ry,
            developer=dev or "",
            publisher=pub or "",
            players=players or "",
            rating=rating,
        )

    @staticmethod
    def _lb_platform_aliases(platform_name: str) -> list[str]:
        low = platform_name.lower().strip()
        aliases = {
            "nintendo entertainment system (nes)": ["nintendo entertainment system"],
            "super nintendo (snes)": ["super nintendo entertainment system", "super nintendo"],
            "nintendo 64": ["nintendo 64"],
            "nintendo ds": ["nintendo ds"],
            "nintendo 3ds": ["nintendo 3ds"],
            "nintendo gamecube": ["nintendo gamecube"],
            "nintendo switch": ["nintendo switch"],
            "nintendo wii": ["nintendo wii"],
            "nintendo wii u": ["nintendo wii u"],
            "game boy": ["nintendo game boy"],
            "game boy color": ["nintendo game boy color"],
            "game boy advance": ["nintendo game boy advance"],
            "sega master system": ["sega master system"],
            "sega mega drive": ["sega genesis", "sega mega drive"],
            "sega game gear": ["sega game gear"],
            "sega saturn": ["sega saturn"],
            "sega dreamcast": ["sega dreamcast"],
            "sega cd": ["sega cd"],
            "sega 32x": ["sega 32x"],
            "arcade (mame)": ["arcade"],
            "dos": ["ms-dos", "dos"],
            "nec pc engine": ["nec turbografx-16", "pc engine"],
            "sony playstation": ["sony playstation"],
            "sony playstation 2": ["sony playstation 2"],
            "sony playstation 3": ["sony playstation 3"],
        }
        if low in aliases:
            return aliases[low]
        cleaned = re.sub(r"\s*\([^)]*\)", "", low).strip()
        return [cleaned] if cleaned else []

    def search(self, title: str, platform_name: str, rom_file: str = "") -> Optional[ScrapeResult]:
        from difflib import SequenceMatcher
        import html as _html

        clean = clean_title(title)
        if not clean:
            return None
        xml_res = self._search_xml_db(clean, platform_name)
        if xml_res is not None:
            return xml_res
        headers = {"User-Agent": self._WEB_UA}

        def _lb_get(url: str):
            resp = None
            for attempt in range(4):
                with LaunchBoxScraper._req_lock:
                    now = time.monotonic()
                    wait = 0.55 - (now - LaunchBoxScraper._last_req_ts)
                    if wait > 0:
                        time.sleep(wait)
                    LaunchBoxScraper._last_req_ts = time.monotonic()
                try:
                    resp = self.session.get(url, headers=headers, timeout=12)
                except requests.RequestException:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                if resp.status_code in (429, 503, 403):
                    time.sleep(1.5 * (attempt + 1))
                    continue
                return resp
            return resp

        r = _lb_get(f"https://gamesdb.launchbox-app.com/games/results/{quote(clean)}")
        if resp_bad := (r is None or not r.ok):
            return None

        cards = re.findall(r'<a[^>]+href="(/games/details/[^"]+)"[^>]*>(.*?)</a>', r.text, re.S)
        if not cards:
            return None

        plat_aliases = self._lb_platform_aliases(platform_name)
        best_href = ""
        best_score = -1.0
        clean_low = clean.lower()
        norm_clean = _norm_title(clean)
        plat_cards: list[tuple[str, str]] = []
        q_inst = LibretroScraper._installment_numbers(norm_clean)
        for href, body in cards[:30]:
            txt = _html.unescape(" ".join(re.sub(r"<[^>]+>", " ", body).split()))
            if not txt:
                continue
            tl = txt.lower()
            # Richiesta rigorosa di corrispondenza piattaforma esatta (evita N64 su DS o PS1 su PS2)
            if plat_aliases and not any(re.search(rf"\b{re.escape(pa)}\b", tl) for pa in plat_aliases):
                continue
            # Verifica che il titolo della card sia coerente (confine di parola, mai sottostringhe tipo 'dr' in 'dragon')
            norm_tl = _norm_title(txt)
            c_inst = LibretroScraper._installment_numbers(norm_tl)
            if (q_inst and not q_inst.issubset(c_inst)) or ((c_inst - q_inst) & {"2", "3", "4", "5", "6"}):
                continue
            plat_cards.append((href, norm_tl))
            if (
                not re.search(rf"\b{re.escape(clean_low)}\b", tl)
                and (not norm_clean or norm_clean not in norm_tl)
                and SequenceMatcher(None, clean_low, txt[:len(clean) + 25].lower()).ratio() < 0.72
            ):
                continue
            sc = 5.0
            if tl.startswith(clean_low):
                sc += 3.0
            if "released" in tl:
                sc += 1.5
            if any(bad in tl for bad in ("rom hack", "homebrew", "unlicensed", "unreleased")):
                sc -= 3.0
            if sc > best_score:
                best_score = sc
                best_href = href

        if not best_href and len(plat_cards) == 1:
            c_toks = set(plat_cards[0][1].split())
            q_sig = [w for w in norm_clean.split() if len(w) >= 4]
            if (q_sig and any(qw in c_toks for qw in q_sig)) or SequenceMatcher(None, norm_clean, plat_cards[0][1]).ratio() >= 0.65:
                best_href = plat_cards[0][0]
                best_score = 3.0
        elif not best_href and len(plat_cards) in (2, 3):
            q_nums = [w for w in norm_clean.split() if w.isdigit()]
            if q_nums:
                for chref, cntl in plat_cards:
                    ctoks = set(cntl.split())
                    if all(qn in ctoks for qn in q_nums):
                        best_href = chref
                        best_score = 3.5
                        break
            q_words = [w for w in norm_clean.split() if len(w) >= 5]
            if not best_href and q_words:
                for chref, cntl in plat_cards:
                    ctoks = set(cntl.split())
                    if any(qw in ctoks for qw in q_words):
                        best_href = chref
                        best_score = 3.0
                        break
            if not best_href and len(clean_low) >= 6:
                try:
                    rp = self.session.get(f"https://gamesdb.launchbox-app.com{plat_cards[0][0]}", headers=headers, timeout=6)
                    if rp.ok and clean_low in rp.text.lower():
                        best_href = plat_cards[0][0]
                        best_score = 3.0
                except requests.RequestException:
                    pass
            if not best_href and len(norm_clean.split()) >= 2:
                best_href = plat_cards[0][0]
                best_score = 2.5

        if not best_href and plat_aliases and not any(t in (platform_name or "").lower() for t in ("mame", "arcade", "neo geo", "neogeo", "fba", "fbneo")):
            for href, body in cards[:20]:
                txt = _html.unescape(" ".join(re.sub(r"<[^>]+>", " ", body).split()))
                if not txt:
                    continue
                norm_tl = _norm_title(txt)
                if norm_clean and norm_tl.startswith(norm_clean):
                    best_href = href
                    best_score = 4.0
                    break

        if not best_href or best_score < 2.0:
            return None

        rd = _lb_get(f"https://gamesdb.launchbox-app.com{best_href}")
        if rd is None or not rd.ok:
            return None
        page = rd.text

        def _extract_dd(label: str) -> str:
            m = re.search(
                rf"<dt[^>]*>\s*{re.escape(label)}\s*</dt>\s*<dd[^>]*>(.*?)</dd>",
                page,
                re.S | re.I,
            )
            if not m:
                return ""
            val = _html.unescape(" ".join(re.sub(r"<[^>]+>", " ", m.group(1)).split()))
            return "" if val.lower().startswith("no information") else val

        def _extract_section_img(section_prefix: str) -> str:
            m = re.search(
                rf"<h3[^>]*>{re.escape(section_prefix)}[^<]*</h3>(?:(?!<h3).)*?<img[^>]+src=\"(https://images\.launchbox-app\.com/[^\"]+)\"",
                page,
                re.S | re.I,
            )
            return m.group(1) if m else ""

        def _extract_section_imgs(section_prefix: str) -> list[str]:
            urls: list[str] = []
            for sec_m in re.finditer(
                rf"<h3[^>]*>{re.escape(section_prefix)}[^<]*</h3>(.*?)(?=<h3|\Z)",
                page,
                re.S | re.I,
            ):
                block = sec_m.group(1)
                for img_m in re.finditer(r'<img[^>]+src="(https://images\.launchbox-app\.com/[^"]+)"', block, re.I):
                    u = img_m.group(1)
                    if u and u not in urls:
                        urls.append(u)
            return urls

        m_h1 = re.search(r"<h1[^>]*>(.*?)</h1>", page, re.S)
        found_title = _html.unescape(" ".join(re.sub(r"<[^>]+>", " ", m_h1.group(1)).split())) if m_h1 else clean
        rel_txt = _extract_dd("Release Date")
        year = _parse_year(rel_txt)
        devs = _extract_dd("Developers") or _extract_dd("Developer")
        pubs = _extract_dd("Publishers") or _extract_dd("Publisher")
        genres = _extract_dd("Genre") or _extract_dd("Genres")
        players = _extract_dd("Max Players")

        m_ov = re.search(
            r"<dt[^>]*>\s*Overview\s*</dt>\s*<dd[^>]*>(.*?)</dd>"
            r"|<div[^>]+class=\"[^\"]*overview[^\"]*\"[^>]*>(.*?)</div>"
            r"|Overview\s*</h2>(.*?)(?=<h2|<section|<dl|\Z)",
            page,
            re.S | re.I,
        )
        desc = ""
        if m_ov:
            raw_ov = m_ov.group(1) or m_ov.group(2) or m_ov.group(3) or ""
            raw_ov = re.sub(r"<button[^>]*>.*?</button>", " ", raw_ov, flags=re.S | re.I)
            desc = _html.unescape(" ".join(re.sub(r"<[^>]+>", " ", raw_ov).split()))
            if desc.lower().startswith("no overview"):
                desc = ""

        box_url = (
            _extract_section_img("Box - Front")
            or _extract_section_img("Box - 3D")
            or _extract_section_img("Fanart - Box - Front")
            or _extract_section_img("Banner")
            or _extract_section_img("Clear Logo")
        )
        logo_url = _extract_section_img("Clear Logo")
        snap_urls = _extract_section_imgs("Screenshot")
        snap_url = snap_urls[0] if snap_urls else ""

        if not any((found_title, desc, genres, year, devs, box_url, logo_url, snap_url)):
            return None

        return ScrapeResult(
            source=self.name,
            title=found_title,
            description=desc,
            genre=genres,
            release_year=year,
            developer=devs,
            publisher=pubs,
            players=players,
            boxart_url=box_url,
            logo_url=logo_url,
            screenshot_url=snap_url,
            extra={"detail_url": f"https://gamesdb.launchbox-app.com{best_href}", "screenshots": snap_urls[:10]},
        )


class ArcadeDBScraper(BaseScraper):
    """Scraper pubblico ArcadeDB / ArcadeItalia (gratuito, senza API key, per MAME/Arcade/Neo Geo)."""

    name = "adb"

    def is_configured(self) -> bool:
        return True

    def search(self, title: str, platform_name: str, rom_file: str = "") -> Optional[ScrapeResult]:
        rom_name = os.path.splitext(os.path.basename(rom_file or ""))[0].strip()
        if not rom_name:
            rom_name = re.sub(r"[^a-z0-9_]+", "", clean_title(title).lower())
        if not rom_name:
            return None

        r = self.session.get(
            "http://adb.arcadeitalia.net/service_scraper.php",
            params={
                "ajax": "query_mame",
                "game_name": rom_name,
                "lang": "it" if self.lang == "it" else "en",
            },
            timeout=8,
        )
        if not r.ok:
            return None
        results = r.json().get("result") or []
        if not results:
            return None
        it = results[0]
        raw_title = (it.get("title") or "").strip()
        if not raw_title:
            return None
        # Rimuove eventuali tag tra parentesi tipo "(World)" dal titolo ArcadeDB
        clean_t = re.sub(r"\s*\([^)]*\)\s*$", "", raw_title).strip() or raw_title
        manuf = (it.get("manufacturer") or "").strip()
        return ScrapeResult(
            source=self.name,
            title=clean_t,
            description=(it.get("history") or "").strip(),
            genre=(it.get("genre") or "").strip(),
            release_year=_parse_year(str(it.get("year") or "")),
            developer=manuf,
            publisher=manuf,
            players=str(it.get("players") or "").strip(),
            boxart_url=(it.get("url_image_flyer") or it.get("url_image_cabinet") or "").strip(),
            logo_url=(it.get("url_image_marquee") or "").strip(),
            screenshot_url=(it.get("url_image_ingame") or "").strip(),
            video_url=(it.get("url_video_shortplay") or it.get("url_video_shortplay_hd") or "").strip(),
        )


class SteamGridDBScraper(BaseScraper):
    """Scraper SteamGridDB API v2 (richiede API Key gratuita opzionale; ottimo per cover 600x900 e loghi PNG)."""

    name = "steamgriddb"
    BASE = "https://www.steamgriddb.com/api/v2"

    def __init__(self, api_key: str, session: requests.Session, lang: str = "en"):
        super().__init__(session, lang=lang)
        self.api_key = (api_key or "").strip()

    def is_configured(self) -> bool:
        return bool(self.api_key)

    def search(self, title: str, platform_name: str, rom_file: str = "") -> Optional[ScrapeResult]:
        if not self.is_configured():
            return None
        clean = clean_title(title)
        if not clean:
            return None
        headers = {"Authorization": f"Bearer {self.api_key}"}
        r = self.session.get(f"{self.BASE}/search/autocomplete/{quote(clean)}", headers=headers, timeout=8)
        if not r.ok:
            return None
        hits = r.json().get("data") or []
        best = _best_title_match(clean, hits, lambda x: x.get("name", ""), min_ratio=0.72)
        if not best:
            return None
        gid = best.get("id")
        if not gid:
            return None

        box_url = ""
        rg = self.session.get(
            f"{self.BASE}/grids/game/{gid}",
            params={"dimensions": "600x900"},
            headers=headers,
            timeout=8,
        )
        if rg.ok and (rg.json().get("data") or []):
            box_url = rg.json()["data"][0].get("url") or ""
        if not box_url:
            rg2 = self.session.get(f"{self.BASE}/grids/game/{gid}", headers=headers, timeout=8)
            if rg2.ok and (rg2.json().get("data") or []):
                box_url = rg2.json()["data"][0].get("url") or ""

        logo_url = ""
        rl = self.session.get(f"{self.BASE}/logos/game/{gid}", headers=headers, timeout=8)
        if rl.ok and (rl.json().get("data") or []):
            logo_url = rl.json()["data"][0].get("url") or ""

        if not box_url and not logo_url:
            return None
        return ScrapeResult(
            source=self.name,
            title=best.get("name") or "",
            boxart_url=box_url,
            logo_url=logo_url,
        )


class WikidataScraper(BaseScraper):
    """Scraper pubblico Wikidata (nessuna API key richiesta, multilingua IT/EN)."""

    name = "wikidata"
    API = "https://www.wikidata.org/w/api.php"
    _WIKI_HEADERS = {"User-Agent": "EasyLauncher/1.0 (https://github.com/matteo0984/EasyLauncher)"}

    def is_configured(self) -> bool:
        return True

    def _claim_ids(self, claims: dict, prop: str) -> list[str]:
        out: list[str] = []
        for st in claims.get(prop) or []:
            dv = (st.get("mainsnak") or {}).get("datavalue") or {}
            val = dv.get("value")
            if isinstance(val, dict) and val.get("id"):
                out.append(val["id"])
        return out

    def _claim_file_url(self, claims: dict, prop: str) -> str:
        for st in claims.get(prop) or []:
            dv = (st.get("mainsnak") or {}).get("datavalue") or {}
            val = dv.get("value")
            if isinstance(val, str) and val.strip():
                return f"https://commons.wikimedia.org/wiki/Special:FilePath/{quote(val.strip().replace(' ', '_'))}?width=600"
        return ""

    def search(self, title: str, platform_name: str, rom_file: str = "") -> Optional[ScrapeResult]:
        clean = clean_title(title)
        if not clean:
            return None
        r = self.session.get(
            self.API,
            params={
                "action": "wbsearchentities",
                "search": clean,
                "language": self.lang,
                "uselang": self.lang,
                "format": "json",
                "limit": "6",
            },
            headers=self._WIKI_HEADERS,
            timeout=8,
        )
        if not r.ok:
            return None
        hits = r.json().get("search") or []
        game_kws = ("videogioco", "video game", "arcade", "gioco", "game")
        game_hits = [h for h in hits if any(k in (h.get("description") or "").lower() for k in game_kws)]
        best = _best_title_match(clean, game_hits or hits, lambda x: x.get("label", ""), min_ratio=0.75)
        if not best:
            return None
        qid = best.get("id")
        if not qid:
            return None

        re_ent = self.session.get(
            self.API,
            params={
                "action": "wbgetentities",
                "ids": qid,
                "props": "labels|descriptions|claims",
                "languages": f"{self.lang}|en",
                "format": "json",
            },
            headers=self._WIKI_HEADERS,
            timeout=8,
        )
        if not re_ent.ok:
            return None
        ent = (re_ent.json().get("entities") or {}).get(qid) or {}
        claims = ent.get("claims") or {}

        # Se non ha descrizione da videogioco, verifica P31 (istanza di) per evitare omonimie
        if not game_hits:
            p31 = set(self._claim_ids(claims, "P31"))
            if "Q7889" not in p31 and "Q7058673" not in p31:
                return None

        labels = ent.get("labels") or {}
        descs = ent.get("descriptions") or {}
        loc_title = (labels.get(self.lang) or labels.get("en") or {}).get("value", "")
        loc_desc = (descs.get(self.lang) or descs.get("en") or {}).get("value", "")

        year: Optional[int] = None
        for st in claims.get("P577") or []:
            tval = (((st.get("mainsnak") or {}).get("datavalue") or {}).get("value") or {}).get("time", "")
            y = _parse_year(tval)
            if y and (year is None or y < year):
                year = y

        dev_ids = self._claim_ids(claims, "P178")[:2]
        pub_ids = self._claim_ids(claims, "P123")[:2]
        gen_ids = self._claim_ids(claims, "P136")[:3]
        ref_ids = list(dict.fromkeys(dev_ids + pub_ids + gen_ids))
        ref_labels: dict[str, str] = {}
        if ref_ids:
            rr = self.session.get(
                self.API,
                params={
                    "action": "wbgetentities",
                    "ids": "|".join(ref_ids),
                    "props": "labels",
                    "languages": f"{self.lang}|en",
                    "format": "json",
                },
                headers=self._WIKI_HEADERS,
                timeout=8,
            )
            if rr.ok:
                for rid, rent in (rr.json().get("entities") or {}).items():
                    rl = rent.get("labels") or {}
                    val = (rl.get(self.lang) or rl.get("en") or {}).get("value", "")
                    if val:
                        ref_labels[rid] = val

        clean_wd_desc = loc_desc.strip()
        if len(clean_wd_desc) < 60 or re.match(
            r"^(?:\d{4}\s+)?(?:[a-z]+\s+){0,2}(?:video|arcade|computer)\s+game\b",
            clean_wd_desc,
            re.IGNORECASE,
        ):
            clean_wd_desc = ""

        return ScrapeResult(
            source=self.name,
            title=loc_title or clean,
            description=clean_wd_desc,
            genre=", ".join(ref_labels[i] for i in gen_ids if i in ref_labels),
            release_year=year,
            developer=", ".join(ref_labels[i] for i in dev_ids if i in ref_labels),
            publisher=", ".join(ref_labels[i] for i in pub_ids if i in ref_labels),
            boxart_url=self._claim_file_url(claims, "P18"),
            logo_url=self._claim_file_url(claims, "P154"),
        )


class NintendoScraper(BaseScraper):
    """Scraper pubblico Nintendo Europe / Italia (nessuna API key richiesta)."""

    name = "nintendo"
    _LANGS = {"it", "en", "fr", "es", "de"}

    def is_configured(self) -> bool:
        return True

    @staticmethod
    def _map_system(platform_name: str) -> str:
        p = platform_name.lower().strip()
        if "switch" in p:
            return "Nintendo Switch"
        if "3ds" in p:
            return "Nintendo 3DS"
        if "ds" in p:
            return "Nintendo DS"
        if "wii u" in p or "wiiu" in p:
            return "Wii U"
        if "wii" in p:
            return "Wii"
        if "gamecube" in p:
            return "Nintendo GameCube"
        if "game boy advance" in p or "gba" in p:
            return "Game Boy Advance"
        if "64" in p:
            return "Nintendo 64"
        if "snes" in p or "super nintendo" in p:
            return "Super Nintendo Entertainment System"
        if "nes" in p:
            return "Nintendo Entertainment System"
        return ""

    def search(self, title: str, platform_name: str, rom_file: str = "") -> Optional[ScrapeResult]:
        clean = clean_title(title)
        if not clean:
            return None
        lang_code = self.lang if self.lang in self._LANGS else "en"
        sys_name = self._map_system(platform_name)
        r = self.session.get(
            f"https://searching.nintendo-europe.com/{lang_code}/select",
            params={"q": clean, "fq": "type:GAME", "rows": "20", "wt": "json"},
            timeout=8,
        )
        if not r.ok:
            return None
        docs = r.json().get("response", {}).get("docs") or []
        if sys_name:
            sys_docs = [d for d in docs if sys_name in (d.get("system_names_txt") or [])]
            if sys_docs:
                docs = sys_docs
        best = _best_title_match(clean, docs, lambda d: d.get("title", ""), min_ratio=0.70)
        if not best:
            return None

        cats = best.get("game_categories_txt") or []
        genres = ", ".join(str(c).replace("_", " ").title() for c in cats[:3] if c)
        players_to = best.get("players_to")
        players_txt = f"1-{players_to}" if isinstance(players_to, int) and players_to > 1 else (str(players_to) if players_to else "")
        box_url = (best.get("image_url") or best.get("image_url_sq_s") or "").strip()
        if box_url.startswith("//"):
            box_url = "https:" + box_url

        return ScrapeResult(
            source=self.name,
            title=(best.get("title") or "").strip(),
            description=(best.get("excerpt") or "").strip(),
            genre=genres,
            release_year=_parse_year(best.get("pretty_date_s")),
            publisher=(best.get("publisher") or "").strip(),
            players=players_txt,
            boxart_url=box_url,
        )

