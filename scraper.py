"""
scraper.py - Modulo modulare per lo scraping di metadati e copertine.

Non importa nulla di Qt: viene eseguito nei QThread della UI.
Supporta:
  1. TheGamesDB (API v1, richiede api_key in data/config.json)
  2. ScreenScraper (API v2, richiede credenziali utente in data/config.json)
  3. IGDB (Twitch OAuth + API v4, richiede client_id e client_secret)
  4. Libretro Thumbnails (fallback pubblico HTTP senza chiave API)

Tutti i metadati testuali vengono salvati in SQLite e le immagini vengono
scaricate fisicamente in media/<Console>/boxart/ e media/<Console>/screenshots/
rinominandole esattamente come il file della ROM.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import sqlite3
import threading
import zipfile
import zlib
from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Callable, Optional
from urllib.parse import quote, unquote

import requests

from database import Config, Database, clean_title

USER_AGENT = "EasyLauncher/1.0 (https://github.com/matteo0984/EasyLauncher; retro-frontend)"
TIMEOUT = 12


@dataclass
class ScrapeResult:
    """Metadati e URL media raccolti da uno scraper."""
    source: str = ""
    title: str = ""
    description: str = ""
    genre: str = ""
    release_year: Optional[int] = None
    developer: str = ""
    publisher: str = ""
    players: str = ""
    rating: Optional[float] = None
    boxart_url: str = ""
    screenshot_url: str = ""
    logo_url: str = ""
    extra: dict = field(default_factory=dict)

    def has_text(self) -> bool:
        return bool(self.description or self.genre or self.release_year or self.developer)

    def has_media(self) -> bool:
        return bool(self.boxart_url or self.screenshot_url)

    def merge_missing(self, other: "ScrapeResult") -> None:
        """Integra solo i campi ancora vuoti usando un altro risultato."""
        if not self.title and other.title:
            self.title = other.title
        if not self.description and other.description:
            self.description = other.description
        if not self.genre and other.genre:
            self.genre = other.genre
        if self.release_year is None and other.release_year is not None:
            self.release_year = other.release_year
        if not self.developer and other.developer:
            self.developer = other.developer
        if not self.publisher and other.publisher:
            self.publisher = other.publisher
        if not self.players and other.players:
            self.players = other.players
        if self.rating is None and other.rating is not None:
            self.rating = other.rating
        if not self.boxart_url and other.boxart_url:
            self.boxart_url = other.boxart_url
        if not self.screenshot_url and other.screenshot_url:
            self.screenshot_url = other.screenshot_url
        if not self.logo_url and other.logo_url:
            self.logo_url = other.logo_url


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def _parse_year(value: object) -> Optional[int]:
    if not value:
        return None
    m = re.search(r"(19\d{2}|20\d{2})", str(value))
    return int(m.group(1)) if m else None


_LOCALIZED_PHRASES_TO_EN: tuple[tuple[str, str], ...] = (
    ("rosso fuoco", "firered"),
    ("verde foglia", "leafgreen"),
    ("oro heartgold", "heartgold"),
    ("argento soulsilver", "soulsilver"),
    ("la leggenda di", "the legend of"),
    ("il re leone", "the lion king"),
    ("la sirenetta", "the little mermaid"),
    ("alla ricerca di", "finding"),
    ("rouge feu", "firered"),
    ("vert feuille", "leafgreen"),
    ("le roi lion", "the lion king"),
    ("la petite sirene", "the little mermaid"),
    ("rojo fuego", "firered"),
    ("verde hoja", "leafgreen"),
    ("el rey leon", "the lion king"),
    ("la sirenita", "the little mermaid"),
    ("feuerrot", "firered"),
    ("blattgrun", "leafgreen"),
    ("der konig der lowen", "the lion king"),
)

_LOCALIZED_WORDS_TO_EN: dict[str, str] = {
    "rosso": "red", "rossa": "red", "blu": "blue", "verde": "green",
    "giallo": "yellow", "gialla": "yellow", "oro": "gold", "argento": "silver",
    "cristallo": "crystal", "rubino": "ruby", "zaffiro": "sapphire", "smeraldo": "emerald",
    "diamante": "diamond", "perla": "pearl", "platino": "platinum",
    "nero": "black", "nera": "black", "bianco": "white", "bianca": "white",
    "spada": "sword", "scudo": "shield", "sole": "sun", "luna": "moon",
    "edizione": "version", "versione": "version", "fratelli": "brothers",
    "mondo": "world", "avventura": "adventure", "avventure": "adventures",
    "storia": "story", "cronache": "chronicles", "fuoco": "fire",
    "acqua": "water", "ghiaccio": "ice", "terra": "earth", "cielo": "sky",
    "stella": "star", "stelle": "stars", "re": "king", "regina": "queen",
    "principe": "prince", "principessa": "princess", "drago": "dragon", "draghi": "dragons",
    "cavaliere": "knight", "guerriero": "warrior", "leggenda": "legend",
    "mistero": "mystery", "segreto": "secret", "isola": "island",
    "castello": "castle", "torre": "tower", "foresta": "forest", "tempio": "temple",
    "guerra": "war", "battaglia": "battle", "calcio": "soccer", "campionato": "championship",
    "parte": "part", "capitolo": "chapter",
    "rouge": "red", "bleu": "blue", "bleue": "blue", "vert": "green", "verte": "green",
    "jaune": "yellow", "or": "gold", "argent": "silver", "cristal": "crystal",
    "rubis": "ruby", "saphir": "sapphire", "emeraude": "emerald",
    "diamant": "diamond", "perle": "pearl", "platine": "platinum",
    "noir": "black", "noire": "black", "blanc": "white", "blanche": "white",
    "epee": "sword", "bouclier": "shield", "soleil": "sun", "lune": "moon",
    "legende": "legend", "monde": "world", "aventure": "adventure",
    "rojo": "red", "roja": "red", "azul": "blue", "amarillo": "yellow", "amarilla": "yellow",
    "plata": "silver", "rubi": "ruby", "zafiro": "sapphire", "esmeralda": "emerald",
    "negro": "black", "negra": "black", "blanco": "white", "blanca": "white",
    "espada": "sword", "escudo": "shield", "sol": "sun", "edicion": "version",
    "leyenda": "legend", "mundo": "world", "aventura": "adventure",
    "rot": "red", "rote": "red", "blau": "blue", "blaue": "blue",
    "grun": "green", "grune": "green", "gelb": "yellow", "gelbe": "yellow",
    "silber": "silver", "kristall": "crystal", "rubin": "ruby", "smaragd": "emerald",
    "perl": "pearl", "platin": "platinum", "schwarz": "black", "schwarze": "black",
    "weiss": "white", "weisse": "white", "schwert": "sword", "schild": "shield",
    "sonne": "sun", "mond": "moon", "welt": "world", "abenteuer": "adventure",
}


def _strip_accents(raw: str) -> str:
    import unicodedata
    decomposed = unicodedata.normalize("NFD", raw)
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def _build_title_candidates(cleaned: str) -> list[str]:
    out: list[str] = []
    if cleaned and cleaned.strip():
        out.append(cleaned.strip())
    base = _strip_accents(cleaned).strip()
    if base and base not in out:
        out.append(base)
    translated = base.lower()
    for loc_phrase, en_phrase in _LOCALIZED_PHRASES_TO_EN:
        translated = re.sub(rf"\b{re.escape(loc_phrase)}\b", en_phrase, translated)
    words = [w for w in translated.split() if w]
    en_candidate = " ".join(_LOCALIZED_WORDS_TO_EN.get(w, w) for w in words).strip()
    if en_candidate and en_candidate != base.lower():
        titled = " ".join(w[:1].upper() + w[1:] if w else "" for w in en_candidate.split())
        if titled not in out:
            out.append(titled)
        if "pokemon" in en_candidate and "version" not in en_candidate:
            ver = f"{titled} Version"
            if ver not in out:
                out.append(ver)
    for cand in list(out):
        camel_split = re.sub(r"([a-z])([A-Z])", r"\1 \2", cand)
        if camel_split != cand and camel_split not in out:
            out.append(camel_split)
        for c2 in (cand, camel_split):
            if c2.lower().endswith(" 3d") and len(c2) > 3:
                flipped = f"3D {c2[:-3].strip()}"
                if flipped not in out:
                    out.append(flipped)
        if re.search(r"\bFootball\b", cand, re.I):
            swapped = re.sub(r"\bFootball\b", "Soccer", cand, flags=re.I)
            if swapped not in out:
                out.append(swapped)
        elif re.search(r"\bSoccer\b", cand, re.I):
            swapped = re.sub(r"\bSoccer\b", "Football", cand, flags=re.I)
            if swapped not in out:
                out.append(swapped)
        no_short_year = re.sub(r"\s+'?(?:9[0-9]|0[0-9])\b", "", cand).strip()
        if no_short_year and no_short_year != cand and no_short_year not in out:
            out.append(no_short_year)
        if re.search(r"\bEd$", cand, re.I):
            ed_exp = re.sub(r"\bEd$", "Edition", cand, flags=re.I)
            if ed_exp not in out:
                out.append(ed_exp)
            ed_no_year = re.sub(r"\s+'?(?:9[0-9]|0[0-9])\b", "", ed_exp).strip()
            if ed_no_year and ed_no_year != ed_exp and ed_no_year not in out:
                out.append(ed_no_year)
        no_brand = re.sub(r"^[A-Za-z0-9 .&-]+['’]s\s+", "", cand).strip()
        if no_brand != cand and len(no_brand.split()) >= 2 and no_brand not in out:
            out.append(no_brand)
        ocr_roman = re.sub(r"([a-z]{3,})u'\s*", r"\1 II' ", cand, flags=re.I).strip()
        if ocr_roman != cand and ocr_roman not in out:
            out.append(ocr_roman)
        multi_cart = re.sub(r"\b(\d+)\s*in\s*1(?:\s+vol\.?\s*1)?\b", r"\1", cand, flags=re.I)
        multi_cart = re.sub(r"\s+", " ", multi_cart).strip()
        if multi_cart and multi_cart != cand and multi_cart not in out:
            out.append(multi_cart)
    return out


# --------------------------------------------------------------------------
# Classe base
# --------------------------------------------------------------------------

class BaseScraper(ABC):
    """Interfaccia comune per tutti i provider di metadati."""

    name: str = "base"

    def __init__(self, session: Optional[requests.Session] = None, lang: str = "it"):
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", USER_AGENT)
        self.lang = (lang or "it").lower()

    @abstractmethod
    def is_configured(self) -> bool:
        """True se dispone delle credenziali necessarie (o non ne richiede)."""

    @abstractmethod
    def search(self, title: str, platform_name: str, rom_file: str = "") -> Optional[ScrapeResult]:
        """Cerca un gioco e restituisce il miglior risultato trovato, oppure None."""


# --------------------------------------------------------------------------
# 1. TheGamesDB (API v1)
# --------------------------------------------------------------------------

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
        shot_urls: list[str] = []
        inc = payload.get("include", {}).get("boxart", {})
        base_img = inc.get("base_url", {}).get("original") or inc.get("base_url", {}).get("large") or inc.get("base_url", {}).get("medium") or ""
        for img in inc.get("data", {}).get(gid, []):
            fn = img.get("filename", "")
            if not fn or not base_img:
                continue
            if img.get("type") == "boxart" and img.get("side") == "front" and not box_url:
                box_url = base_img + fn
            elif img.get("type") == "screenshot":
                u = base_img + fn
                if u not in shot_urls:
                    shot_urls.append(u)
        shot_url = shot_urls[0] if shot_urls else ""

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
            extra={"screenshots": shot_urls[:10]},
        )


# --------------------------------------------------------------------------
# 2. ScreenScraper (API v2)
# --------------------------------------------------------------------------

def _compute_rom_hashes(rom_path: str, max_bytes: int = 256 * 1024 * 1024) -> tuple[str, str, int]:
    """Calcola (CRC32_hex, MD5_hex, size_bytes) del file ROM (o della ROM interna se .zip)."""
    if not rom_path or not os.path.isfile(rom_path):
        return "", "", 0
    try:
        if rom_path.lower().endswith(".zip"):
            with zipfile.ZipFile(rom_path, "r") as zf:
                files = [zi for zi in zf.infolist() if not zi.is_dir() and zi.file_size > 0]
                if files:
                    best = max(files, key=lambda zi: zi.file_size)
                    if best.file_size > max_bytes:
                        return "", "", best.file_size
                    crc_hex = f"{best.CRC & 0xFFFFFFFF:08X}"
                    md5 = hashlib.md5()
                    with zf.open(best, "r") as fp:
                        while True:
                            chunk = fp.read(1024 * 1024)
                            if not chunk:
                                break
                            md5.update(chunk)
                    return crc_hex, md5.hexdigest(), best.file_size

        size = os.path.getsize(rom_path)
        if size > max_bytes:
            return "", "", size
        crc = 0
        md5 = hashlib.md5()
        with open(rom_path, "rb") as f:
            while True:
                chunk = f.read(1024 * 1024)
                if not chunk:
                    break
                crc = zlib.crc32(chunk, crc)
                md5.update(chunk)
        return f"{crc & 0xFFFFFFFF:08X}", md5.hexdigest(), size
    except (OSError, zipfile.BadZipFile, RuntimeError):
        return "", "", 0


class ScreenScraper(BaseScraper):
    name = "screenscraper"
    URL = "https://api.screenscraper.fr/api2/jeuInfos.php"

    def __init__(self, user: str, password: str, session: Optional[requests.Session] = None, lang: str = "it"):
        super().__init__(session, lang=lang)
        self.user = user.strip()
        self.password = password.strip()

    def is_configured(self) -> bool:
        return bool(self.user and self.password)

    def search(self, title: str, platform_name: str, rom_file: str = "", rom_path: str = "") -> Optional[ScrapeResult]:
        if not self.is_configured():
            return None
        params = {
            "ssid": self.user,
            "sspassword": self.password,
            "softname": "EasyLauncher",
            "output": "json",
            "romnom": rom_file or f"{title}.zip",
        }
        crc, md5, rom_size = _compute_rom_hashes(rom_path)
        if crc:
            params["crc"] = crc
        if md5:
            params["md5"] = md5
        if rom_size > 0:
            params["romtaille"] = str(rom_size)
        r = self.session.get(self.URL, params=params, timeout=TIMEOUT)
        if r.status_code != 200:
            return None
        jeu = r.json().get("response", {}).get("jeu")
        if not jeu:
            return None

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

        box_candidates: list[dict] = []
        shot_urls: list[str] = []
        for m in jeu.get("medias") or []:
            t = m.get("type", "")
            if t == "box-2D" and m.get("url"):
                box_candidates.append(m)
            elif t in ("ss", "sstitle") and m.get("url"):
                u = m.get("url", "")
                if u and u not in shot_urls:
                    shot_urls.append(u)
        shot_url = shot_urls[0] if shot_urls else ""

        box_url = ""
        for reg in reg_order:
            for m in box_candidates:
                if (m.get("region") or "").lower() == reg:
                    box_url = m["url"]
                    break
            if box_url:
                break
        if not box_url and box_candidates:
            box_url = box_candidates[0]["url"]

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
            extra={"screenshots": shot_urls[:10]},
        )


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
            "cover.image_id,screenshots.image_id; limit 10;"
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
        shots = best.get("screenshots") or []
        shot_urls = [
            f"https://images.igdb.com/igdb/image/upload/t_1080p/{sh['image_id']}.jpg"
            for sh in shots
            if sh.get("image_id")
        ]
        shot_url = shot_urls[0] if shot_urls else ""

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
            extra={"screenshots": shot_urls[:10]},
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
            if not logo_url:
                u = f"{self.BASE}/{repo_q}/Named_Titles/{name_q}.png"
                if self._exists(u):
                    logo_url = u
            if box_url and shot_url and logo_url:
                break

        # Fallback con scrematura per similarità e priorità regione sull'indice Libretro (stile Beacon)
        fuzzy_q = cleaned or clean_title(title) or title
        for fq in _build_title_candidates(fuzzy_q):
            if not box_url:
                box_url = self._find_best_in_index(repo, "Named_Boxarts", fq, regions)
            if not shot_url:
                shot_url = self._find_best_in_index(repo, "Named_Snaps", fq, regions)
            if not logo_url:
                logo_url = self._find_best_in_index(repo, "Named_Titles", fq, regions)
            if box_url and shot_url and logo_url:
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


def _norm_title(text: str) -> str:
    t = re.sub(r"\([^)]*\)|\[[^\]]*\]|\{[^}]*\}", " ", text)
    t = re.sub(r"^(.*?),\s*(the|a|an)\b", r"\2 \1", t.strip(), flags=re.IGNORECASE)
    t = re.sub(r"['’]s\b", "s", _strip_accents(t), flags=re.IGNORECASE)
    t = t.lower()
    t = re.sub(r"\bnibun\s+no\s+ichi\b", "1 2", t)
    t = re.sub(r"\b(\d+)\s*in\s*(\d+)\b", r"\1 in \2", t)
    t = re.sub(r"\bvol\.?\s*(\d+)\b", r"vol \1", t)
    t = re.sub(r"([a-z])\.([a-z])", r"\1\2", t)
    t = re.sub(r"([a-z])-(\d)", r"\1\2", t)
    t = re.sub(r"([a-z]{3,})(\d+)", r"\1 \2", t)
    t = re.sub(r"[^a-z0-9]+", " ", t).strip()
    return t


def _best_title_match(query: str, items: list, title_fn: Callable[[object], str], min_ratio: float = 0.80):
    from difflib import SequenceMatcher

    nq = _norm_title(query)
    if not nq:
        return None
    best_item = None
    best_score = 0.0
    for it in items:
        cand = title_fn(it) or ""
        nc = _norm_title(cand)
        if not nc:
            continue
        if nc == nq:
            return it
        score = SequenceMatcher(None, nq, nc).ratio()
        if score > best_score:
            best_score = score
            best_item = it
    return best_item if best_score >= min_ratio else None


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

        shots = data.get("screenshots") or []
        shot_url = shots[0].get("path_full", "") if shots else (data.get("header_image") or "")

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
            logo_url=data.get("header_image") or "",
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
            logo_url=p.get("coverHorizontal") or "",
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
            logo_url=(it.get("url_image_marquee") or it.get("url_image_title") or "").strip(),
            screenshot_url=(it.get("url_image_ingame") or "").strip(),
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


def _make_profile(
    *,
    title: list[str],
    genre: list[str],
    release_year: list[str],
    developer: list[str],
    publisher: list[str],
    players: list[str],
    description: list[str],
    rating: list[str],
    boxart: list[str],
    logo: list[str],
    screenshot: list[str],
) -> dict[str, dict]:
    return {
        "title": {"enabled": True, "sources": list(title)},
        "genre": {"enabled": True, "sources": list(genre)},
        "release_year": {"enabled": True, "sources": list(release_year)},
        "developer": {"enabled": True, "sources": list(developer)},
        "publisher": {"enabled": True, "sources": list(publisher)},
        "players": {"enabled": True, "sources": list(players)},
        "description": {"enabled": True, "sources": list(description)},
        "rating": {"enabled": True, "sources": list(rating)},
        "boxart": {"enabled": True, "sources": list(boxart)},
        "logo": {"enabled": True, "sources": list(logo)},
        "screenshot": {"enabled": True, "sources": list(screenshot)},
    }


_PROF_GENERIC = _make_profile(
    title=["screenscraper", "igdb", "launchbox", "thegamesdb", "nintendo", "adb", "steam", "gog", "wikipedia", "wikidata"],
    genre=["igdb", "screenscraper", "launchbox", "thegamesdb", "nintendo", "adb", "steam", "gog", "wikidata"],
    release_year=["igdb", "screenscraper", "launchbox", "thegamesdb", "nintendo", "adb", "steam", "gog", "wikidata"],
    developer=["igdb", "screenscraper", "launchbox", "thegamesdb", "adb", "steam", "gog", "wikidata"],
    publisher=["igdb", "screenscraper", "launchbox", "thegamesdb", "nintendo", "adb", "steam", "gog", "wikidata"],
    players=["screenscraper", "launchbox", "thegamesdb", "nintendo", "adb"],
    description=["screenscraper", "igdb", "launchbox", "thegamesdb", "nintendo", "adb", "steam", "gog", "wikipedia", "wikidata"],
    rating=["igdb", "screenscraper"],
    boxart=["libretro", "launchbox", "screenscraper", "thegamesdb", "igdb", "adb"],
    logo=["libretro", "launchbox", "steamgriddb", "screenscraper", "thegamesdb", "igdb", "adb", "steam", "gog", "wikipedia", "wikidata"],
    screenshot=["libretro", "screenscraper", "launchbox", "igdb", "thegamesdb", "adb", "steam", "gog"],
)

_PROF_NINTENDO_MODERN = _make_profile(
    title=["nintendo", "igdb", "launchbox", "thegamesdb", "screenscraper"],
    genre=["nintendo", "igdb", "launchbox", "thegamesdb", "screenscraper"],
    release_year=["nintendo", "igdb", "launchbox", "thegamesdb", "screenscraper"],
    developer=["igdb", "launchbox", "thegamesdb", "screenscraper"],
    publisher=["nintendo", "igdb", "launchbox", "thegamesdb", "screenscraper"],
    players=["nintendo", "launchbox", "thegamesdb", "screenscraper"],
    description=["nintendo", "igdb", "launchbox", "thegamesdb", "screenscraper"],
    rating=["igdb", "screenscraper"],
    boxart=["launchbox", "thegamesdb", "igdb", "screenscraper", "nintendo"],
    logo=["steamgriddb", "launchbox", "igdb", "thegamesdb", "screenscraper"],
    screenshot=["igdb", "launchbox", "thegamesdb", "screenscraper"],
)

_PROF_NINTENDO_DS_WII = _make_profile(
    title=["screenscraper", "nintendo", "launchbox", "igdb", "thegamesdb"],
    genre=["igdb", "nintendo", "launchbox", "screenscraper", "thegamesdb", "libretro", "wikidata"],
    release_year=["nintendo", "igdb", "screenscraper", "launchbox", "thegamesdb", "libretro", "wikidata"],
    developer=["igdb", "screenscraper", "launchbox", "thegamesdb", "libretro", "wikidata"],
    publisher=["nintendo", "igdb", "screenscraper", "launchbox", "thegamesdb", "libretro", "wikidata"],
    players=["nintendo", "screenscraper", "launchbox", "thegamesdb", "libretro"],
    description=["nintendo", "screenscraper", "igdb", "launchbox", "thegamesdb", "wikipedia", "wikidata"],
    rating=["igdb", "screenscraper"],
    boxart=["libretro", "screenscraper", "launchbox", "thegamesdb", "nintendo"],
    logo=["libretro", "launchbox", "screenscraper", "thegamesdb", "steamgriddb", "igdb"],
    screenshot=["libretro", "screenscraper", "launchbox", "igdb", "thegamesdb"],
)

_PROF_NINTENDO_RETRO = _make_profile(
    title=["screenscraper", "launchbox", "igdb", "thegamesdb", "nintendo"],
    genre=["igdb", "screenscraper", "launchbox", "thegamesdb", "nintendo", "libretro", "wikidata"],
    release_year=["igdb", "screenscraper", "launchbox", "thegamesdb", "nintendo", "libretro", "wikidata"],
    developer=["igdb", "screenscraper", "launchbox", "thegamesdb", "libretro", "wikidata"],
    publisher=["igdb", "screenscraper", "launchbox", "thegamesdb", "nintendo", "libretro", "wikidata"],
    players=["screenscraper", "launchbox", "thegamesdb", "nintendo", "libretro"],
    description=["screenscraper", "igdb", "launchbox", "thegamesdb", "nintendo", "wikipedia", "wikidata"],
    rating=["igdb", "screenscraper"],
    boxart=["libretro", "screenscraper", "launchbox", "thegamesdb"],
    logo=["libretro", "launchbox", "screenscraper", "thegamesdb", "steamgriddb", "igdb"],
    screenshot=["libretro", "screenscraper", "launchbox", "igdb", "thegamesdb"],
)

_PROF_CONSOLE_RETRO = _make_profile(
    title=["screenscraper", "launchbox", "igdb", "thegamesdb"],
    genre=["igdb", "screenscraper", "launchbox", "thegamesdb", "libretro", "wikidata"],
    release_year=["igdb", "screenscraper", "launchbox", "thegamesdb", "libretro", "wikidata"],
    developer=["igdb", "screenscraper", "launchbox", "thegamesdb", "libretro", "wikidata"],
    publisher=["igdb", "screenscraper", "launchbox", "thegamesdb", "libretro", "wikidata"],
    players=["screenscraper", "launchbox", "thegamesdb", "libretro"],
    description=["screenscraper", "igdb", "launchbox", "thegamesdb", "wikipedia", "wikidata"],
    rating=["igdb", "screenscraper"],
    boxart=["libretro", "screenscraper", "launchbox", "thegamesdb"],
    logo=["libretro", "launchbox", "screenscraper", "thegamesdb", "steamgriddb", "igdb"],
    screenshot=["libretro", "screenscraper", "launchbox", "igdb", "thegamesdb"],
)

_PROF_CONSOLE_MODERN = _make_profile(
    title=["igdb", "launchbox", "screenscraper", "thegamesdb"],
    genre=["igdb", "launchbox", "screenscraper", "thegamesdb"],
    release_year=["igdb", "launchbox", "screenscraper", "thegamesdb"],
    developer=["igdb", "launchbox", "screenscraper", "thegamesdb"],
    publisher=["igdb", "launchbox", "screenscraper", "thegamesdb"],
    players=["screenscraper", "launchbox", "thegamesdb"],
    description=["igdb", "screenscraper", "launchbox", "thegamesdb"],
    rating=["igdb", "screenscraper"],
    boxart=["launchbox", "screenscraper", "thegamesdb", "libretro", "steamgriddb"],
    logo=["steamgriddb", "launchbox", "igdb", "screenscraper", "thegamesdb"],
    screenshot=["igdb", "launchbox", "screenscraper", "thegamesdb"],
)

_PROF_ARCADE = _make_profile(
    title=["adb", "screenscraper", "launchbox", "igdb", "thegamesdb"],
    genre=["adb", "screenscraper", "launchbox", "igdb", "thegamesdb"],
    release_year=["adb", "screenscraper", "launchbox", "igdb", "thegamesdb"],
    developer=["adb", "screenscraper", "launchbox", "igdb", "thegamesdb"],
    publisher=["adb", "screenscraper", "launchbox", "igdb", "thegamesdb"],
    players=["adb", "screenscraper", "launchbox", "thegamesdb"],
    description=["adb", "screenscraper", "launchbox", "igdb", "thegamesdb"],
    rating=["igdb", "screenscraper"],
    boxart=["libretro", "adb", "launchbox", "screenscraper", "thegamesdb"],
    logo=["libretro", "adb", "launchbox", "screenscraper", "thegamesdb"],
    screenshot=["adb", "libretro", "screenscraper", "launchbox", "igdb", "thegamesdb"],
)

_PROF_PC_DOS = _make_profile(
    title=["gog", "steam", "igdb", "launchbox", "screenscraper", "thegamesdb", "wikipedia", "wikidata"],
    genre=["igdb", "gog", "steam", "launchbox", "screenscraper", "thegamesdb", "wikidata"],
    release_year=["igdb", "gog", "steam", "launchbox", "screenscraper", "thegamesdb", "wikidata"],
    developer=["igdb", "gog", "steam", "launchbox", "screenscraper", "thegamesdb", "wikidata"],
    publisher=["igdb", "gog", "steam", "launchbox", "screenscraper", "thegamesdb", "wikidata"],
    players=["screenscraper", "launchbox", "thegamesdb"],
    description=["gog", "steam", "igdb", "launchbox", "screenscraper", "thegamesdb", "wikipedia", "wikidata"],
    rating=["igdb", "screenscraper"],
    boxart=["libretro", "gog", "launchbox", "steamgriddb", "steam", "screenscraper", "thegamesdb"],
    logo=["steamgriddb", "launchbox", "gog", "steam", "libretro", "igdb", "screenscraper", "thegamesdb"],
    screenshot=["gog", "steam", "libretro", "igdb", "launchbox", "screenscraper", "thegamesdb"],
)

_PROF_RETRO_COMPUTER = _make_profile(
    title=["screenscraper", "launchbox", "igdb", "thegamesdb"],
    genre=["igdb", "screenscraper", "launchbox", "thegamesdb"],
    release_year=["igdb", "screenscraper", "launchbox", "thegamesdb"],
    developer=["igdb", "screenscraper", "launchbox", "thegamesdb"],
    publisher=["igdb", "screenscraper", "launchbox", "thegamesdb"],
    players=["screenscraper", "launchbox", "thegamesdb"],
    description=["screenscraper", "launchbox", "igdb", "thegamesdb"],
    rating=["igdb", "screenscraper"],
    boxart=["libretro", "screenscraper", "launchbox", "thegamesdb"],
    logo=["libretro", "launchbox", "screenscraper", "thegamesdb", "steamgriddb", "igdb"],
    screenshot=["libretro", "screenscraper", "launchbox", "igdb", "thegamesdb"],
)

PLATFORM_DEFAULT_PROFILES: dict[str, dict[str, dict]] = {
    "nintendo switch": _PROF_NINTENDO_MODERN,
    "nintendo wii u": _PROF_NINTENDO_MODERN,
    "nintendo 3ds": _PROF_NINTENDO_MODERN,
    "nintendo ds": _PROF_NINTENDO_DS_WII,
    "nintendo wii": _PROF_NINTENDO_DS_WII,
    "nintendo entertainment system (nes)": _PROF_NINTENDO_RETRO,
    "super nintendo (snes)": _PROF_NINTENDO_RETRO,
    "nintendo 64": _PROF_NINTENDO_RETRO,
    "nintendo gamecube": _PROF_NINTENDO_RETRO,
    "game boy": _PROF_NINTENDO_RETRO,
    "game boy color": _PROF_NINTENDO_RETRO,
    "game boy advance": _PROF_NINTENDO_RETRO,
    "sony playstation": _PROF_CONSOLE_RETRO,
    "sony playstation 2": _PROF_CONSOLE_RETRO,
    "sony psp": _PROF_CONSOLE_RETRO,
    "sony playstation 3": _PROF_CONSOLE_MODERN,
    "sony ps vita": _PROF_CONSOLE_MODERN,
    "sega master system": _PROF_CONSOLE_RETRO,
    "sega mega drive": _PROF_CONSOLE_RETRO,
    "sega cd": _PROF_CONSOLE_RETRO,
    "sega 32x": _PROF_CONSOLE_RETRO,
    "sega saturn": _PROF_CONSOLE_RETRO,
    "sega dreamcast": _PROF_CONSOLE_RETRO,
    "sega game gear": _PROF_CONSOLE_RETRO,
    "microsoft xbox": _PROF_CONSOLE_MODERN,
    "microsoft xbox 360": _PROF_CONSOLE_MODERN,
    "dos": _PROF_PC_DOS,
    "scummvm": _PROF_PC_DOS,
    "arcade (mame)": _PROF_ARCADE,
    "snk neo geo": _PROF_ARCADE,
    "nec pc engine": _PROF_CONSOLE_RETRO,
    "atari 2600": _PROF_RETRO_COMPUTER,
    "atari lynx": _PROF_RETRO_COMPUTER,
    "commodore amiga": _PROF_RETRO_COMPUTER,
    "commodore 64": _PROF_RETRO_COMPUTER,
}


def get_platform_default_fields(platform_name: str) -> dict[str, dict]:
    """Restituisce il profilo metadati ottimale di default per la piattaforma indicata."""
    key = (platform_name or "").lower().strip()
    if key in PLATFORM_DEFAULT_PROFILES:
        return {k: {"enabled": v["enabled"], "sources": list(v["sources"])} for k, v in PLATFORM_DEFAULT_PROFILES[key].items()}
    # Match parziale per nomi personalizzati (es. "GBA", "MAME", "PS2", "DS", "Switch")
    if any(t in key for t in ("mame", "arcade", "neo geo", "neogeo", "fba", "fbneo")):
        prof = _PROF_ARCADE
    elif any(t in key for t in ("switch", "wii u", "wiiu", "3ds")):
        prof = _PROF_NINTENDO_MODERN
    elif "ds" in key or "wii" in key:
        prof = _PROF_NINTENDO_DS_WII
    elif any(t in key for t in ("nes", "snes", "n64", "64", "gamecube", "game boy", "gba", "gbc")):
        prof = _PROF_NINTENDO_RETRO
    elif any(t in key for t in ("ps3", "playstation 3", "vita", "xbox")):
        prof = _PROF_CONSOLE_MODERN
    elif any(t in key for t in ("dos", "scummvm")):
        prof = _PROF_PC_DOS
    elif any(t in key for t in ("amiga", "c64", "commodore", "atari")):
        prof = _PROF_RETRO_COMPUTER
    elif any(t in key for t in ("sega", "mega drive", "genesis", "saturn", "dreamcast", "ps1", "ps2", "psp", "playstation", "pc engine")):
        prof = _PROF_CONSOLE_RETRO
    else:
        prof = _PROF_GENERIC
    return {k: {"enabled": v["enabled"], "sources": list(v["sources"])} for k, v in prof.items()}


# --------------------------------------------------------------------------
# Orchestratore e salvataggio locale
# --------------------------------------------------------------------------

def _resolve_multilang_fallbacks(
    session: requests.Session, title: str, lang: str = "it", platform_hint: str = ""
) -> list[str]:
    """Risolve titoli alternativi tramite Wikipedia (IT/DE/FR/ES <-> EN) senza rinominare le ROM."""
    out: list[str] = []

    def _add(val: str) -> None:
        v = val.strip()
        if v and v not in out:
            out.append(v)

    if " - " in title:
        for part in title.split(" - "):
            if len(part.strip()) >= 4:
                _add(part)
    if title.lower().endswith(" the") and len(title) > 4:
        base_the = title[:-4].strip().rstrip(",")
        if base_the:
            _add(f"{base_the}, The")
            _add(f"The {base_the}")
    no_apos = re.sub(r"(['’])\s+", r"\1", title).strip()
    if no_apos != title:
        _add(no_apos)
    if re.search(r"\bAD&D\b", title, re.I):
        add_exp = re.sub(r"\bAD&D\b", "Advanced Dungeons & Dragons", title, flags=re.I)
        _add(add_exp)
        _add(re.sub(r"Dragon\s+Strike", "DragonStrike", add_exp, flags=re.I))
    if re.search(r"\bT&C\b", title, re.I):
        tc_exp = re.sub(r"\bT&C\b", "Town & Country", title, flags=re.I)
        _add(tc_exp)
        _add(re.sub(r"\bSurf Designs?\b", "Surf Designs - Wood & Water Rage", tc_exp, flags=re.I))
    if re.search(r"\bDai\s+Sakusen\b", title, re.I):
        _add(re.sub(r"\bDai\s+Sakusen\b", "Daisakusen", title, flags=re.I))
    if title.count(".") >= 2:
        dotted = re.sub(r"\s*·.*$", "", title.replace(".", " "))
        dotted = " ".join(dotted.split()).strip()
        if dotted:
            _add(dotted)
    no_scene = re.sub(r"^[A-Za-z0-9]{2,3}-(?=[A-Za-z]{3,})", "", title).strip()
    if no_scene != title and len(no_scene) >= 3:
        _add(no_scene)
    if re.search(r"\b2\s*in\s*1\s+Cart\s+Pack\b", title, re.I):
        _add(re.sub(r"\b2\s*in\s*1\s+Cart\s+Pack\b", "Double Header", title, flags=re.I))

    primary = lang.lower() if lang.lower() in ("it", "de", "fr", "es") else "it"
    langs = list(dict.fromkeys([primary, "it", "de", "fr", "es"]))
    for wlang in langs:
        try:
            r = session.get(
                f"https://{wlang}.wikipedia.org/w/api.php",
                params={
                    "action": "query",
                    "generator": "search",
                    "gsrsearch": title,
                    "gsrlimit": 1,
                    "prop": "langlinks",
                    "lllang": "en",
                    "format": "json",
                },
                timeout=6,
            )
            if r.status_code != 200:
                continue
            pages = r.json().get("query", {}).get("pages", {})
            found_en = False
            for p in pages.values():
                for ll in p.get("langlinks", []):
                    raw_en = re.sub(r"\s*\([^)]*\)\s*$", "", ll.get("*", "")).strip()
                    if raw_en:
                        _add(raw_en)
                        found_en = True
                        if ":" in raw_en and " and " in raw_en:
                            prefix, rest = raw_en.split(":", 1)
                            for sub in rest.split(" and "):
                                if sub.strip():
                                    _add(f"{prefix.strip()}: {sub.strip()}")
                        elif " and " in raw_en and raw_en.lower().startswith("pok"):
                            base, rest = raw_en.split(" ", 1)
                            t_low = title.lower()
                            parts = [f"{base} {sub.strip()}" for sub in rest.split(" and ") if sub.strip()]
                            if "rubino" in t_low or "omega" in t_low:
                                parts = [x for x in parts if "omega" in x.lower() or "ruby" in x.lower()] or parts
                            elif "zaffiro" in t_low or "alpha" in t_low:
                                parts = [x for x in parts if "alpha" in x.lower() or "sapphire" in x.lower()] or parts
                            for x in parts:
                                _add(x)
            if found_en:
                break
        except (requests.RequestException, ValueError):
            continue

    if platform_hint:
        m_par = re.search(r"\(([^)]+)\)", platform_hint)
        hint_tok = m_par.group(1) if m_par else platform_hint
        if hint_tok:
            try:
                rh = session.get(
                    f"https://{primary}.wikipedia.org/w/api.php",
                    params={
                        "action": "query",
                        "generator": "search",
                        "gsrsearch": f"{title} {hint_tok}",
                        "gsrlimit": 2,
                        "prop": "langlinks",
                        "lllang": "en",
                        "format": "json",
                    },
                    timeout=6,
                )
                if rh.status_code == 200:
                    for p in rh.json().get("query", {}).get("pages", {}).values():
                        for ll in p.get("langlinks", []):
                            raw_en = re.sub(r"\s*\([^)]*\)\s*$", "", ll.get("*", "")).strip()
                            if raw_en and not raw_en.lower().startswith(("list of ", "lists of ")):
                                _add(raw_en)
            except (requests.RequestException, ValueError):
                pass

    en_queries = [title]
    if platform_hint:
        m_par = re.search(r"\(([^)]+)\)", platform_hint)
        hint_tok = m_par.group(1) if m_par else platform_hint
        if hint_tok and f"{title} {hint_tok}" not in en_queries:
            en_queries.append(f"{title} {hint_tok}")

    for eq in en_queries:
        try:
            r_en = session.get(
                "https://en.wikipedia.org/w/api.php",
                params={
                    "action": "query",
                    "generator": "search",
                    "gsrsearch": eq,
                    "gsrlimit": 1,
                    "prop": "langlinks",
                    "lllimit": 30,
                    "format": "json",
                },
                timeout=6,
            )
            if r_en.status_code == 200:
                for p in r_en.json().get("query", {}).get("pages", {}).values():
                    p_title = re.sub(r"\s*\([^)]*\)\s*$", "", p.get("title", "")).strip()
                    if (
                        p_title
                        and p_title.lower() != title.lower()
                        and not p_title.lower().startswith(("list of ", "lists of "))
                    ):
                        _add(p_title)
                    for ll in p.get("langlinks", []):
                        if ll.get("lang") in ("it", "de", "fr", "es"):
                            alt = re.sub(r"\s*\([^)]*\)\s*$", "", ll.get("*", "")).strip()
                            if alt:
                                _add(alt)
        except (requests.RequestException, ValueError):
            pass

    return out


class ScraperManager:
    """Esegue gli scraper in cascata, scarica le immagini e aggiorna SQLite."""

    DEFAULT_ORDER = [
        "screenscraper",
        "thegamesdb",
        "igdb",
        "nintendo",
        "launchbox",
        "adb",
        "steamgriddb",
        "steam",
        "gog",
        "wikipedia",
        "wikidata",
        "libretro",
    ]

    def __init__(self, db: Database, config: Config):
        self.db = db
        self.config = config
        self._local = threading.local()
        self._cache_lock = threading.Lock()
        self._db_write_lock = threading.Lock()
        self._mame_dat_map: Optional[dict[str, str]] = None
        self._crc_dat_cache: dict[str, dict[str, str]] = {}
        self._shared_dir_cache: dict[tuple[str, str], list[str]] = {}
        self._shared_dat_only_keys: set[tuple[str, str]] = set()
        self._shared_meta_cache: dict[str, dict[str, dict[str, str]]] = {}

    @property
    def session(self) -> requests.Session:
        s = getattr(self._local, "session", None)
        if s is None:
            s = requests.Session()
            s.headers.setdefault("User-Agent", USER_AGENT)
            self._local.session = s
        return s

    def _resolve_nointro_by_crc(self, platform_name: str, rom_abs: str) -> str:
        if not rom_abs or not os.path.isfile(rom_abs):
            return ""
        repo = LibretroScraper._resolve_repo(platform_name)
        if not repo or repo == "MAME":
            return ""
        if repo not in self._crc_dat_cache:
            with self._cache_lock:
                if repo not in self._crc_dat_cache:
                    crc_map: dict[str, str] = {}
                    repo_q = quote(repo)
                    for kind in ("no-intro", "releaseyear", "developer"):
                        try:
                            r = self.session.get(
                                f"https://raw.githubusercontent.com/libretro/libretro-database/master/metadat/{kind}/{repo_q}.dat",
                                timeout=15,
                            )
                            if not r.ok:
                                continue
                            for m in re.finditer(r"game\s*\((.*?)\r?\n\)", r.text, re.S):
                                blk = m.group(1)
                                cm = re.search(r'(?:comment|name)\s+"([^"]+)"', blk)
                                rm = re.search(r"\bcrc\s+([0-9a-fA-F]{8})\b", blk)
                                if cm and rm:
                                    crc_map.setdefault(rm.group(1).upper(), cm.group(1).strip())
                        except Exception:
                            pass
                    self._crc_dat_cache[repo] = crc_map
        crc_map = self._crc_dat_cache.get(repo, {})
        if not crc_map:
            return ""
        try:
            import zipfile, zlib
            if rom_abs.lower().endswith(".zip"):
                with zipfile.ZipFile(rom_abs, "r") as zf:
                    infos = [i for i in zf.infolist() if not i.is_dir()]
                    if not infos:
                        return ""
                    crc_hex = f"{infos[0].CRC:08X}"
                    if crc_hex in crc_map:
                        return crc_map[crc_hex]
                    if infos[0].file_size <= 16 * 1024 * 1024:
                        data = zf.read(infos[0].filename)
                        if data[:4] == b"NES\x1a" and len(data) > 16:
                            crc_nes = f"{zlib.crc32(data[16:]):08X}"
                            if crc_nes in crc_map:
                                return crc_map[crc_nes]
                        elif len(data) % 1024 == 512 and len(data) > 512:
                            crc_nh = f"{zlib.crc32(data[512:]):08X}"
                            if crc_nh in crc_map:
                                return crc_map[crc_nh]
            elif os.path.getsize(rom_abs) <= 64 * 1024 * 1024:
                with open(rom_abs, "rb") as fh:
                    data = fh.read()
                crc_hex = f"{zlib.crc32(data):08X}"
                if crc_hex in crc_map:
                    return crc_map[crc_hex]
                if len(data) % 1024 == 512:
                    crc_nh = f"{zlib.crc32(data[512:]):08X}"
                    if crc_nh in crc_map:
                        return crc_map[crc_nh]
        except Exception:
            pass
        return ""

    def _resolve_mame_title(self, platform_name: str, rom_file: str, title: str) -> str:
        pname = (platform_name or "").lower()
        if not any(t in pname for t in ("mame", "arcade", "neo geo", "neogeo", "fba", "fbneo")):
            return title
        with self._cache_lock:
            mame_map_ref = self._mame_dat_map
        if mame_map_ref is None:
            mame_map: dict[str, str] = {}
            try:
                r = self.session.get(
                    "https://raw.githubusercontent.com/libretro/libretro-database/master/metadat/mame/MAME.dat",
                    timeout=20,
                )
                if r.ok:
                    in_game = False
                    cur_name = ""
                    cur_rom = ""
                    for raw_line in r.text.splitlines():
                        line = raw_line.strip()
                        if line in ("game (", "game("):
                            in_game = True
                            cur_name = ""
                            cur_rom = ""
                        elif in_game and line == ")":
                            if cur_name and cur_rom and cur_rom not in mame_map:
                                mame_map[cur_rom] = cur_name
                            in_game = False
                        elif in_game:
                            if line.startswith('name "') and line.endswith('"') and len(line) > 7:
                                cur_name = line[6:-1].strip()
                            elif line.startswith("rom (") and not cur_rom:
                                idx = line.find("name ")
                                if idx >= 0:
                                    rest = line[idx + 5:].lstrip()
                                    rname = rest.split(" ", 1)[0].lower()
                                    if rname.endswith(".zip"):
                                        cur_rom = rname[:-4]
            except Exception:
                pass
            with self._cache_lock:
                if self._mame_dat_map is None:
                    self._mame_dat_map = mame_map
                mame_map_ref = self._mame_dat_map
        stem = os.path.splitext(os.path.basename(rom_file or ""))[0].strip().lower()
        if stem and stem in mame_map_ref:
            return mame_map_ref[stem]
        return title

    def _build_registry(self) -> dict[str, BaseScraper]:
        cached_reg = getattr(self._local, "registry", None)
        if cached_reg is not None:
            return cached_reg
        keys = self.config.get("api_keys", {})
        lang = self.config.get("metadata_language", "it")
        ls = LibretroScraper(self.session, lang=lang)
        ls._dir_cache = self._shared_dir_cache
        ls._dat_only_keys = self._shared_dat_only_keys
        ls._meta_cache = self._shared_meta_cache
        ls._meta_lock = self._cache_lock
        lb = LaunchBoxScraper(self.session, lang=lang)
        lb._cache_dir = os.path.join(self.db.root, "data")
        reg = {
            "thegamesdb": TheGamesDBScraper(keys.get("thegamesdb", ""), self.session, lang=lang),
            "screenscraper": ScreenScraper(
                keys.get("screenscraper_user", ""),
                keys.get("screenscraper_password", ""),
                self.session,
                lang=lang,
            ),
            "igdb": IGDBScraper(
                keys.get("igdb_client_id", ""),
                keys.get("igdb_client_secret", ""),
                self.session,
                lang=lang,
            ),
            "launchbox": lb,
            "nintendo": NintendoScraper(self.session, lang=lang),
            "adb": ArcadeDBScraper(self.session, lang=lang),
            "steamgriddb": SteamGridDBScraper(keys.get("steamgriddb", ""), self.session, lang=lang),
            "steam": SteamScraper(self.session, lang=lang),
            "gog": GOGScraper(self.session, lang=lang),
            "wikipedia": WikipediaScraper(self.session, lang=lang),
            "wikidata": WikidataScraper(self.session, lang=lang),
            "libretro": ls,
        }
        self._local.registry = reg
        return reg

    def _build_scrapers(self) -> list[BaseScraper]:
        registry = self._build_registry()
        order = self.config.get("scraper_order", self.DEFAULT_ORDER)
        scrapers: list[BaseScraper] = []
        for name in order:
            sc = registry.get(name)
            if sc and sc.is_configured():
                scrapers.append(sc)
        if not any(isinstance(s, LibretroScraper) for s in scrapers):
            scrapers.append(registry["libretro"])
        return scrapers

    def _download_image(
        self,
        url: str,
        dest_without_ext: str,
        seen_hashes: Optional[set[str]] = None,
    ) -> str:
        """Scarica un'immagine e restituisce il percorso salvato nel DB (relativo)."""
        if not url:
            return ""
        r = self.session.get(url, timeout=TIMEOUT)
        if not r.ok and url.startswith("https://thumbnails.libretro.com/"):
            rel = url[len("https://thumbnails.libretro.com/"):]
            if "/" in rel:
                repo_part, rest = rel.split("/", 1)
                gh_repo = unquote(repo_part).replace(" ", "_").replace("&", "_")
                raw_url = f"https://raw.githubusercontent.com/libretro-thumbnails/{quote(gh_repo, safe='_-')}/master/{rest}"
                r = self.session.get(raw_url, timeout=TIMEOUT)
        r.raise_for_status()
        if not r.content:
            return ""
        def _is_valid_img(b: bytes) -> bool:
            return (
                b[:8] == b"\x89PNG\r\n\x1a\n"
                or b[:2] == b"\xff\xd8"
                or (b[:4] == b"RIFF" and b[8:12] == b"WEBP")
                or b[:4] == b"GIF8"
            )
        if not _is_valid_img(r.content) and len(r.content) < 512:
            # raw.githubusercontent.com restituisce il testo del symlink (es. "Ikari (Japan).png")
            sym_lines = r.content.decode("utf-8", "ignore").strip().splitlines() if r.content else []
            sym = sym_lines[0].strip() if sym_lines else ""
            if sym.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
                base_dir = (raw_url if "raw_url" in locals() else url).rsplit("/", 1)[0]
                sym_name = sym.lstrip("./").rsplit("/", 1)[-1]
                r2 = self.session.get(f"{base_dir}/{quote(sym_name)}", timeout=TIMEOUT)
                if r2.ok and r2.content and _is_valid_img(r2.content):
                    r = r2
        if not _is_valid_img(r.content):
            return ""
        if seen_hashes is not None:
            digest = hashlib.sha256(r.content).hexdigest()
            if digest in seen_hashes:
                return ""
            seen_hashes.add(digest)
        b = r.content
        if b[:2] == b"\xff\xd8":
            ext = ".jpg"
        elif b[:4] == b"RIFF" and b[8:12] == b"WEBP":
            ext = ".webp"
        elif b[:4] == b"GIF8":
            ext = ".gif"
        else:
            ext = ".png"
        dest = os.path.splitext(dest_without_ext)[0] + ext
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "wb") as f:
            f.write(r.content)
        return self.db.store(dest)

    @staticmethod
    def _extract_megadrive_header_title(rom_abs: str) -> str:
        """Estrae il titolo interno (0x120..0x150) dall'header di una ROM Sega Mega Drive."""
        if not rom_abs or not os.path.isfile(rom_abs):
            return ""
        try:
            import zipfile
            hdr = b""
            if rom_abs.lower().endswith(".zip"):
                with zipfile.ZipFile(rom_abs, "r") as zf:
                    infos = [i for i in zf.infolist() if not i.is_dir() and i.file_size <= 16 * 1024 * 1024]
                    if infos:
                        hdr = zf.read(infos[0].filename)[:0x190]
            elif os.path.getsize(rom_abs) <= 16 * 1024 * 1024:
                with open(rom_abs, "rb") as fh:
                    hdr = fh.read(0x190)
            if len(hdr) >= 0x180 and hdr[0x100:0x104] == b"SEGA":
                dom = hdr[0x120:0x150].split(b"\x00", 1)[0].decode("ascii", "ignore").strip()
                dom = re.sub(r"\s+", " ", dom)
                if len(dom) >= 4:
                    return dom
        except Exception:
            pass
        return ""

    def _resolve_field_prefs(self, platform: sqlite3.Row) -> dict:
        """Restituisce le priorita' per campo personalizzate per piattaforma (con fallback al profilo ottimale della piattaforma)."""
        by_plat = self.config.get("metadata_fields_by_platform", {})
        cur: Optional[sqlite3.Row] = platform
        root_name = platform["name"]
        while cur is not None:
            pid_key = str(cur["id"])
            root_name = cur["name"]
            if by_plat and pid_key in by_plat and by_plat[pid_key]:
                saved = {k: dict(v) for k, v in by_plat[pid_key].items()}
                defaults = get_platform_default_fields(root_name)
                for fk, dv in defaults.items():
                    if fk in saved:
                        cur_srcs = list(saved[fk].get("sources") or [])
                        for ds in dv.get("sources", []):
                            if ds not in cur_srcs and ds in ("libretro", "wikipedia", "wikidata"):
                                cur_srcs.append(ds)
                        saved[fk]["sources"] = cur_srcs
                    else:
                        saved[fk] = dict(dv)
                return saved
            parent_id = cur["parent_id"] if "parent_id" in cur.keys() else None
            cur = self.db.get_platform(parent_id) if parent_id else None
        return get_platform_default_fields(root_name)

    def _find_cover_fallbacks(
        self,
        title: str,
        platform_name: str,
        rom_file: str,
        registry: dict[str, BaseScraper],
    ) -> Optional[tuple[str, ScrapeResult]]:
        """Applica i fallback avanzati (NES Conversion, multilingua Wikipedia, spazio collassato, Virtual Console 3DS)."""
        q_base = clean_title(title) or title
        if q_base.lower().startswith("nes conversion - "):
            nes_title = q_base.split(" - ", 1)[1].strip()
            if nes_title:
                for fb_name in ("libretro", "launchbox"):
                    sc_fb = registry.get(fb_name)
                    if not sc_fb:
                        continue
                    try:
                        res_fb = sc_fb.search(nes_title, "Nintendo Entertainment System (NES)")
                    except Exception:
                        continue
                    if res_fb is not None and res_fb.boxart_url:
                        return fb_name, res_fb

        lang = self.config.get("metadata_language", "it")
        extra_queries = _resolve_multilang_fallbacks(self.session, q_base, lang=lang, platform_hint=platform_name)
        if q_base.lower().startswith("sd ") and len(q_base) > 4:
            no_sd = q_base[3:].strip()
            if no_sd and no_sd not in extra_queries:
                extra_queries.insert(0, no_sd)
        m_by = re.match(r"^(.+?)\s+by\s+\S+", q_base, re.I)
        if m_by:
            before_by = m_by.group(1).strip()
            if len(before_by) >= 4 and before_by not in extra_queries:
                extra_queries.insert(0, before_by)
        if "yokho" in q_base.lower():
            extra_queries.insert(0, re.sub(r"\byokho\b", "Yohko", q_base, flags=re.I))
        if "mega drive" in platform_name.lower() or "genesis" in platform_name.lower():
            m_pack = re.match(r"^(\d+)\s+in\s+1\s+cart\s+pack(?:\s+vol\.?\s*(\d+))?$", q_base, re.I)
            if m_pack:
                cnt, vol = m_pack.group(1), m_pack.group(2) or "1"
                if cnt == "3":
                    extra_queries.insert(0, f"Mega Games {'I' if vol == '1' else vol}")
                elif cnt == "4":
                    extra_queries.insert(0, "Classic Collection")
                elif cnt == "6":
                    extra_queries.insert(0, "Mega Games 6" if vol == "1" else f"Mega Games 6 Vol. {vol}")
            _md_aliases = {
                "nobunaga iii": "Nobunaga no Yabou - Bushou Fuuunroku",
                "war history in bahamut": "Bahamut Senki",
                "warehouse boy": "Shove It! ...The Warehouse Game",
                "revenge of fu man chiu from the dead": "Ling Huan Daoshi",
                "sixteen mahjong": "16 Zhang Mahjong",
            }
            if q_base.lower() in _md_aliases:
                extra_queries.insert(0, _md_aliases[q_base.lower()])
        if "nes" in platform_name.lower() or "famicom" in platform_name.lower() or "nintendo entertainment" in platform_name.lower():
            _nes_aliases = {
                "raf world": "Journey to Silius",
                "rough world": "Journey to Silius",
                "jj - tobidase daisakusen part 2": "Tobidase Daisakusen",
            }
            if q_base.lower() in _nes_aliases:
                extra_queries.insert(0, _nes_aliases[q_base.lower()])
        if " " in q_base and q_base.count(" ") == 1:
            collapsed = q_base.replace(" ", "")
            if collapsed not in extra_queries:
                extra_queries.append(collapsed)
        for alt_title in extra_queries:
            for fb_name in ("libretro", "launchbox"):
                sc_fb = registry.get(fb_name)
                if not sc_fb:
                    continue
                try:
                    res_fb = sc_fb.search(alt_title, platform_name)
                except Exception:
                    continue
                if res_fb is not None and res_fb.boxart_url:
                    return fb_name, res_fb

        if ("mega drive" in platform_name.lower() or "genesis" in platform_name.lower()) and re.search(
            r"\b32x\b", f"{q_base} {rom_file}", re.I
        ):
            base32x = re.sub(r"\s+", " ", re.sub(r"\b32x\b", "", q_base, flags=re.I)).strip()
            if base32x:
                for fb_name in ("libretro", "launchbox"):
                    sc_fb = registry.get(fb_name)
                    if not sc_fb:
                        continue
                    try:
                        res_fb = sc_fb.search(base32x, "Sega 32X")
                    except Exception:
                        continue
                    if res_fb is not None and res_fb.boxart_url:
                        return fb_name, res_fb

        if "3ds" in platform_name.lower():
            raw_stem = rom_file or title
            q_low = q_base.lower()
            vc_plat = ""
            if "(GBC)" in raw_stem:
                vc_plat = "Game Boy Color"
            elif (
                "(GBA)" in raw_stem
                or "(Virtual Console)" in raw_stem
                or "wario land 4" in q_low
                or "warioware, inc." in q_low
            ):
                vc_plat = "Game Boy Advance"
            if vc_plat:
                for fb_name in ("libretro", "launchbox"):
                    sc_fb = registry.get(fb_name)
                    if not sc_fb:
                        continue
                    try:
                        res_fb = sc_fb.search(q_base, vc_plat, rom_file)
                    except Exception:
                        continue
                    if res_fb is not None and res_fb.boxart_url:
                        return fb_name, res_fb
        return None

    def scrape_game(
        self,
        game: sqlite3.Row,
        platform: sqlite3.Row,
        overwrite_manual: bool = False,
    ) -> tuple[bool, str]:
        """Scarica metadati e immagini per un singolo gioco.

        Restituisce (trovato, messaggio_stato).
        """
        if game["scraped"] == 2 and not overwrite_manual:
            return False, f"Saltato (modificato a mano): {game['title']}"

        field_prefs = self._resolve_field_prefs(platform)
        registry = self._build_registry()
        rom_abs = self.db.resolve(game["rom_path"]) if game["rom_path"] else ""
        effective_rom_file = game["rom_file"]
        query_title = self._resolve_mame_title(platform["name"], effective_rom_file, game["title"])
        if not game["boxart_path"] and rom_abs:
            crc_name = self._resolve_nointro_by_crc(platform["name"], rom_abs)
            if crc_name:
                effective_rom_file = f"{crc_name}.zip"
                query_title = clean_title(crc_name) or query_title

        if field_prefs:
            # Raccoglie solo gli scraper configurati effettivamente richiesti da almeno un campo abilitato
            needed_sources: list[str] = []
            for fkey, fcfg in field_prefs.items():
                if not fcfg.get("enabled", True):
                    continue
                for sname in fcfg.get("sources", []):
                    if sname not in needed_sources and sname in registry and registry[sname].is_configured():
                        needed_sources.append(sname)

            # Esegui prima le fonti locali/veloci (launchbox XML, libretro DAT/PNG) così da saltare
            # le chiamate HTTP esterne (wikipedia, wikidata, nintendo, ecc.) se tutti i campi sono già coperti.
            _fast_first = [s for s in ("launchbox", "libretro") if s in needed_sources]
            needed_sources = _fast_first + [s for s in needed_sources if s not in _fast_first]

            _attr_map = {"boxart": "boxart_url", "screenshot": "screenshot_url", "logo": "logo_url"}

            def _source_still_needed(sname: str) -> bool:
                for fkey, fcfg in field_prefs.items():
                    if not fcfg.get("enabled", True):
                        continue
                    srcs = fcfg.get("sources") or []
                    if sname not in srcs:
                        continue
                    attr = _attr_map.get(fkey, fkey)
                    idx = srcs.index(sname)
                    already_covered = False
                    for prev_s in srcs[:idx]:
                        prev_res = cache.get(prev_s)
                        if prev_res is not None:
                            val = getattr(prev_res, attr, None)
                            if val is not None and val != "":
                                already_covered = True
                                break
                    if not already_covered:
                        return True
                return False

            cache: dict[str, ScrapeResult] = {}
            sources_used: list[str] = []
            for sname in needed_sources:
                if sname not in ("launchbox", "libretro") and not _source_still_needed(sname):
                    continue
                try:
                    sc_obj = registry[sname]
                    if isinstance(sc_obj, ScreenScraper):
                        res = sc_obj.search(query_title, platform["name"], effective_rom_file, rom_path=rom_abs)
                    else:
                        res = sc_obj.search(query_title, platform["name"], effective_rom_file)
                except Exception:
                    continue
                if res is not None:
                    cache[sname] = res
                    sources_used.append(sname)

            if not any(r.boxart_url for r in cache.values()):
                fb = self._find_cover_fallbacks(query_title, platform["name"], effective_rom_file, registry)
                if fb is not None:
                    fb_name, res_fb = fb
                    if fb_name in cache:
                        cache[fb_name].merge_missing(res_fb)
                    else:
                        cache[fb_name] = res_fb
                    if fb_name not in sources_used:
                        sources_used.append(fb_name)
            if not any(r.boxart_url for r in cache.values()) and (
                "mega drive" in platform["name"].lower() or "genesis" in platform["name"].lower()
            ):
                hdr_title = self._extract_megadrive_header_title(rom_abs)
                if hdr_title and hdr_title.lower() != game["title"].lower():
                    fb_hdr = None
                    for fb_name in ("libretro", "launchbox"):
                        sc_fb = registry.get(fb_name)
                        if not sc_fb:
                            continue
                        try:
                            res_h = sc_fb.search(hdr_title, platform["name"])
                        except Exception:
                            continue
                        if res_h is not None and res_h.boxart_url:
                            fb_hdr = (fb_name, res_h)
                            break
                    if fb_hdr is None:
                        fb_hdr = self._find_cover_fallbacks(hdr_title, platform["name"], "", registry)
                    if fb_hdr is not None:
                        fb_name, res_fb = fb_hdr
                        if fb_name in cache:
                            cache[fb_name].merge_missing(res_fb)
                        else:
                            cache[fb_name] = res_fb
                        if fb_name not in sources_used:
                            sources_used.append(fb_name)

            if not sources_used:
                return False, f"Nessun risultato: {game['title']}"

            def _pick(fkey: str, attr: str):
                fcfg = field_prefs.get(fkey, {})
                if not fcfg.get("enabled", True):
                    return None
                for sname in fcfg.get("sources", []):
                    res = cache.get(sname)
                    if res is None:
                        continue
                    val = getattr(res, attr, None)
                    if val is not None and val != "":
                        return val
                return None

            merged = ScrapeResult(
                title=_pick("title", "title") or "",
                description=_pick("description", "description") or "",
                genre=_pick("genre", "genre") or "",
                release_year=_pick("release_year", "release_year"),
                developer=_pick("developer", "developer") or "",
                publisher=_pick("publisher", "publisher") or "",
                players=_pick("players", "players") or "",
                rating=_pick("rating", "rating"),
                boxart_url=_pick("boxart", "boxart_url") or "",
                screenshot_url=_pick("screenshot", "screenshot_url") or "",
                logo_url=_pick("logo", "logo_url") or "",
            )
            if not merged.boxart_url and query_title != game["title"]:
                fb_orig = self._find_cover_fallbacks(game["title"], platform["name"], game["rom_file"], registry)
                if fb_orig is not None:
                    fb_name, res_fb = fb_orig
                    merged.boxart_url = res_fb.boxart_url
                    if not merged.screenshot_url and res_fb.screenshot_url:
                        merged.screenshot_url = res_fb.screenshot_url
                    if not merged.logo_url and res_fb.logo_url:
                        merged.logo_url = res_fb.logo_url
                    if fb_name not in sources_used:
                        sources_used.append(fb_name)
        else:
            merged = ScrapeResult()
            sources_used = []
            for sc in self._build_scrapers():
                try:
                    if isinstance(sc, ScreenScraper):
                        res = sc.search(game["title"], platform["name"], game["rom_file"], rom_path=rom_abs)
                    else:
                        res = sc.search(game["title"], platform["name"], game["rom_file"])
                except Exception:
                    continue
                if res is None:
                    continue
                sources_used.append(sc.name)
                merged.merge_missing(res)
                if merged.has_text() and merged.has_media():
                    break

            if not merged.boxart_url:
                fb = self._find_cover_fallbacks(game["title"], platform["name"], game["rom_file"], registry)
                if fb is not None:
                    fb_name, res_fb = fb
                    merged.merge_missing(res_fb)
                    if fb_name not in sources_used:
                        sources_used.append(fb_name)

            if not sources_used:
                return False, f"Nessun risultato: {game['title']}"

        updates: dict[str, object] = {"scraped": 1}
        if merged.title and overwrite_manual:
            updates["title"] = merged.title
        if merged.description and (not game["description"] or overwrite_manual):
            updates["description"] = merged.description
        if merged.genre and (not game["genre"] or overwrite_manual):
            updates["genre"] = merged.genre
        if merged.release_year and (not game["release_year"] or overwrite_manual):
            updates["release_year"] = merged.release_year
        if merged.developer and (not game["developer"] or overwrite_manual):
            updates["developer"] = merged.developer
        if merged.publisher and (not game["publisher"] or overwrite_manual):
            updates["publisher"] = merged.publisher
        if merged.players and (not game["players"] or overwrite_manual):
            updates["players"] = merged.players
        if merged.rating is not None and (game["rating"] is None or overwrite_manual):
            updates["rating"] = merged.rating

        media_root = os.path.normpath(os.path.abspath(os.path.join(self.db.root, "media")))

        def _replace_media(kind: str, col: str, url: str) -> None:
            if not url or (game[col] and not overwrite_manual):
                return
            try:
                target = self.db.media_file(platform, kind, game["rom_file"])
                new_stored = self._download_image(url, target)
            except requests.RequestException:
                return
            if not new_stored:
                return
            old_rel = game[col]
            if old_rel and old_rel != new_stored:
                old_abs = os.path.normpath(os.path.abspath(self.db.resolve(old_rel)))
                if os.path.commonpath([old_abs, media_root]) == media_root and os.path.isfile(old_abs):
                    try:
                        os.remove(old_abs)
                    except OSError:
                        pass
            updates[col] = new_stored

        _replace_media("boxart", "boxart_path", merged.boxart_url)
        _replace_media("screenshots", "screenshot_path", merged.screenshot_url)
        _replace_media("logos", "logo_path", merged.logo_url)

        # Scarica eventuali foto gameplay extra (1..3) tutte diverse tra loro e dalla principale
        shot_cfg = field_prefs.get("screenshot", {}) if field_prefs else {}
        extra_target = max(0, min(3, int(shot_cfg.get("extra_count", 0) or 0))) if shot_cfg.get("enabled", True) else 0
        if extra_target > 0 and field_prefs:
            candidate_urls: list[str] = []
            for sname in shot_cfg.get("sources", []):
                res_s = cache.get(sname)
                if res_s is None:
                    continue
                for u in [res_s.screenshot_url] + list((res_s.extra or {}).get("screenshots", []) or []):
                    if u and u != merged.screenshot_url and u not in candidate_urls:
                        candidate_urls.append(u)

            def _file_sha256(rel_path: str) -> str:
                if not rel_path:
                    return ""
                abs_p = self.db.resolve(rel_path)
                if not abs_p or not os.path.isfile(abs_p):
                    return ""
                try:
                    with open(abs_p, "rb") as fh:
                        return hashlib.sha256(fh.read()).hexdigest()
                except OSError:
                    return ""

            seen_hashes: set[str] = set()
            main_rel = str(updates.get("screenshot_path") or game["screenshot_path"] or "")
            h_main = _file_sha256(main_rel)
            if h_main:
                seen_hashes.add(h_main)

            raw_old_extra = game["extra_screenshots"] if "extra_screenshots" in game.keys() else "[]"
            try:
                old_extra_list = json.loads(raw_old_extra) if raw_old_extra else []
            except Exception:
                old_extra_list = []

            extra_stored: list[str] = []
            if not overwrite_manual:
                for rel_p in old_extra_list:
                    h_ex = _file_sha256(rel_p)
                    if h_ex and h_ex not in seen_hashes:
                        seen_hashes.add(h_ex)
                        extra_stored.append(rel_p)
            else:
                for rel_p in old_extra_list:
                    old_abs = os.path.normpath(os.path.abspath(self.db.resolve(rel_p)))
                    if os.path.commonpath([old_abs, media_root]) == media_root and os.path.isfile(old_abs):
                        try:
                            os.remove(old_abs)
                        except OSError:
                            pass

            base_shot_target = os.path.splitext(self.db.media_file(platform, "screenshots", game["rom_file"]))[0]
            slot = 1
            for cand_url in candidate_urls:
                if len(extra_stored) >= extra_target:
                    break
                while os.path.isfile(f"{base_shot_target}_extra_{slot}.png") or os.path.isfile(f"{base_shot_target}_extra_{slot}.jpg"):
                    if overwrite_manual:
                        break
                    slot += 1
                try:
                    stored = self._download_image(cand_url, f"{base_shot_target}_extra_{slot}", seen_hashes=seen_hashes)
                except requests.RequestException:
                    continue
                if stored:
                    extra_stored.append(stored)
                    slot += 1
            if extra_stored != old_extra_list or overwrite_manual:
                updates["extra_screenshots"] = json.dumps(extra_stored[:extra_target])

        has_real_changes = any(k != "scraped" for k in updates)
        if not overwrite_manual and not has_real_changes:
            if not game["scraped"]:
                with self._db_write_lock:
                    self.db.update_game(game["id"], scraped=1)
            return False, f"Nessun nuovo dato: {game['title']}"

        with self._db_write_lock:
            self.db.update_game(game["id"], **updates)
        return True, f"Aggiornato ({', '.join(sources_used)}): {game['title']}"

    def scrape_platform(
        self,
        platform_id: Optional[int],
        only_missing: bool = True,
        on_progress: Optional[Callable[[int, int, str], None]] = None,
        should_stop: Optional[Callable[[], bool]] = None,
    ) -> dict[str, int]:
        """Scraping in batch per una piattaforma (o tutte se platform_id is None)."""
        plat_cache = {p["id"]: p for p in self.db.list_platforms()}
        games = self.db.list_games(platform_id=platform_id)
        if only_missing:
            def _needs_extra(g_row: sqlite3.Row) -> bool:
                pl = plat_cache.get(g_row["platform_id"])
                if pl is None:
                    return False
                fp = self._resolve_field_prefs(pl)
                sc = fp.get("screenshot", {}) if fp else {}
                ex_t = max(0, min(3, int(sc.get("extra_count", 0) or 0))) if sc.get("enabled", True) else 0
                if ex_t <= 0:
                    return False
                raw_ex = g_row["extra_screenshots"] if "extra_screenshots" in g_row.keys() else "[]"
                try:
                    cur_ex = json.loads(raw_ex) if raw_ex else []
                except Exception:
                    cur_ex = []
                return len(cur_ex) < ex_t

            games = [
                g
                for g in games
                if g["scraped"] != 2
                and (
                    not g["description"]
                    or not g["genre"]
                    or not g["release_year"]
                    or not g["developer"]
                    or not g["publisher"]
                    or not g["players"]
                    or not g["boxart_path"]
                    or not g["screenshot_path"]
                    or _needs_extra(g)
                )
            ]

        total = len(games)
        ok_count = 0
        fail_count = 0
        _check_fields = (
            ("boxart", "boxart_path"),
            ("logo", "logo_path"),
            ("screenshot", "screenshot_path"),
            ("description", "description"),
            ("developer", "developer"),
            ("publisher", "publisher"),
            ("release_year", "release_year"),
            ("genre", "genre"),
            ("players", "players"),
        )
        missing_counts: dict[str, int] = {k: 0 for k, _ in _check_fields}
        missing_items: list[dict[str, object]] = []

        # Pre-riscalda indice Libretro, DB locale LaunchBox XML e cache CRC32 una sola volta prima dei worker paralleli
        reg_warm = self._build_registry()
        lb_warm = reg_warm.get("launchbox")
        if isinstance(lb_warm, LaunchBoxScraper):
            lb_warm._ensure_xml_db()
        ls_warm = reg_warm.get("libretro")
        seen_warm_plats: set[str] = set()
        for g in games:
            pl = plat_cache.get(g["platform_id"])
            if pl is None or pl["name"] in seen_warm_plats:
                continue
            seen_warm_plats.add(pl["name"])
            if isinstance(ls_warm, LibretroScraper):
                repo_w = LibretroScraper._resolve_repo(pl["name"])
                if repo_w:
                    for fld in ("Named_Boxarts", "Named_Snaps", "Named_Titles"):
                        ls_warm._list_folder_pngs(repo_w, fld)
                    ls_warm._load_metadat(repo_w)
            if not g["boxart_path"] and g["rom_path"]:
                self._resolve_nointro_by_crc(pl["name"], self.db.resolve(g["rom_path"]))

        def _process_one(g_row: sqlite3.Row, plat_row: sqlite3.Row) -> tuple[bool, str, dict, list[str]]:
            if should_stop and should_stop():
                return False, "", {}, []
            ok, msg = self.scrape_game(g_row, plat_row, overwrite_manual=not only_missing)
            cur_g = self.db.get_game(g_row["id"]) or g_row
            miss_keys = [k for k, col in _check_fields if not cur_g[col]]
            item = {
                "platform": plat_row["name"],
                "title": cur_g["title"],
                "rom_file": cur_g["rom_file"],
                "missing": miss_keys,
            } if miss_keys else {}
            return ok, msg, item, miss_keys

        if total <= 1:
            for idx, g in enumerate(games, start=1):
                if should_stop and should_stop():
                    break
                plat = plat_cache.get(g["platform_id"])
                if plat is None:
                    continue
                ok, msg, item, miss_keys = _process_one(g, plat)
                if ok:
                    ok_count += 1
                else:
                    fail_count += 1
                if miss_keys:
                    for mk in miss_keys:
                        missing_counts[mk] += 1
                    missing_items.append(item)
                if on_progress:
                    on_progress(idx, total, msg)
        else:
            workers = min(6, total)
            with ThreadPoolExecutor(max_workers=workers) as ex:
                futs = []
                for g in games:
                    if should_stop and should_stop():
                        break
                    plat = plat_cache.get(g["platform_id"])
                    if plat is None:
                        continue
                    futs.append(ex.submit(_process_one, g, plat))
                done_idx = 0
                for fut in as_completed(futs):
                    if should_stop and should_stop():
                        for rem_f in futs:
                            rem_f.cancel()
                        break
                    done_idx += 1
                    try:
                        ok, msg, item, miss_keys = fut.result()
                    except Exception as exc:
                        ok, msg, item, miss_keys = False, f"Errore: {exc}", {}, []
                    if ok:
                        ok_count += 1
                    else:
                        fail_count += 1
                    if miss_keys:
                        for mk in miss_keys:
                            missing_counts[mk] += 1
                        missing_items.append(item)
                    if on_progress and msg:
                        on_progress(done_idx, total, msg)

        return {
            "total": total,
            "updated": ok_count,
            "missed": fail_count,
            "missing_counts": missing_counts,
            "missing_items": missing_items,
        }
