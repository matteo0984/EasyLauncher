"""
scrapers/base.py - Modelli dati, classe base e helper di normalizzazione/matching titoli.
"""
from __future__ import annotations

import hashlib
import os
import re
import unicodedata
import zipfile
import zlib
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Callable, Optional

import requests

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
    video_url: str = ""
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
        if not self.video_url and other.video_url:
            self.video_url = other.video_url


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


