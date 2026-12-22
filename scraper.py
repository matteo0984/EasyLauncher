"""
scraper.py - Orchestrazione multi-sorgente dello scraping (ScraperManager).

I singoli provider sono definiti in scrapers/ (base.py e sources.py) e vengono
riesportati qui per piena compatibilita' con gli import esistenti.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Callable, Optional
from urllib.parse import quote, unquote

import requests

from database import Config, Database, clean_title
from i18n import t
from scrapers import (
    ArcadeDBScraper,
    BaseScraper,
    GOGScraper,
    IGDBScraper,
    LaunchBoxScraper,
    LibretroScraper,
    NintendoScraper,
    ScrapeResult,
    ScreenScraper,
    SteamGridDBScraper,
    SteamScraper,
    TIMEOUT,
    TheGamesDBScraper,
    USER_AGENT,
    WikidataScraper,
    WikipediaScraper,
    _best_title_match,
    _build_title_candidates,
    _compute_rom_hashes,
    _norm,
    _norm_title,
    _parse_year,
    _resolve_multilang_fallbacks,
    _strip_accents,
    get_platform_default_fields,
)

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

    def _download_video(self, url: str, dest_without_ext: str, max_bytes: int = 30 * 1024 * 1024) -> str:
        """Scarica un video MP4 in streaming (max 30 MB) e restituisce il percorso salvato nel DB."""
        if not url:
            return ""
        os.makedirs(os.path.dirname(dest_without_ext), exist_ok=True)
        out_path = f"{dest_without_ext}.mp4"
        tmp_path = f"{out_path}.tmp"
        total = 0
        try:
            with self.session.get(url, stream=True, timeout=max(TIMEOUT, 25)) as r:
                r.raise_for_status()
                ctype = (r.headers.get("Content-Type") or "").lower()
                if ctype.startswith("text/") or "html" in ctype:
                    return ""
                with open(tmp_path, "wb") as fh:
                    for chunk in r.iter_content(chunk_size=128 * 1024):
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > max_bytes:
                            raise ValueError("Video troppo grande")
                        fh.write(chunk)
            if total < 4096:
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
                return ""
            os.replace(tmp_path, out_path)
            return self.db.store(out_path)
        except Exception:
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except OSError:
                pass
            return ""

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

    def _resolve_video_mode(self, platform: sqlite3.Row, field_prefs: Optional[dict] = None) -> str:
        """Determina la modalita' video effettiva per la piattaforma ('stream', 'download', 'off')."""
        fp = field_prefs if field_prefs is not None else self._resolve_field_prefs(platform)
        vid_cfg = (fp or {}).get("video", {})
        if isinstance(vid_cfg, dict) and vid_cfg:
            if not vid_cfg.get("enabled", True):
                return "off"
            m = str(vid_cfg.get("mode") or "").lower()
            if m in ("stream", "download", "both"):
                return m
        pvm = self.db.get_platform_video_mode(platform["id"]) if hasattr(self.db, "get_platform_video_mode") else "stream"
        if pvm == "local":
            return "download"
        if pvm == "off":
            return "off"
        return str(self.config.get("video_mode", "stream") or "stream").lower()

    def scrape_game(
        self,
        game: sqlite3.Row,
        platform: sqlite3.Row,
        overwrite_manual: bool = False,
        respect_manual: bool = True,
    ) -> tuple[bool, str]:
        """Scarica metadati e immagini per un singolo gioco.

        Restituisce (trovato, messaggio_stato).
        """
        if respect_manual and game["scraped"] == 2 and not overwrite_manual:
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

            _attr_map = {"boxart": "boxart_url", "screenshot": "screenshot_url", "logo": "logo_url", "video": "video_url"}
            video_mode = self._resolve_video_mode(platform, field_prefs)
            need_video = video_mode in ("stream", "download", "both") and (
                overwrite_manual
                or not (game["video_url"] if "video_url" in game.keys() else "")
                or (video_mode in ("download", "both") and not game["video_path"])
            )

            def _source_still_needed(sname: str) -> bool:
                if need_video and sname in ("screenscraper", "adb", "steam"):
                    if not any(getattr(r, "video_url", "") for r in cache.values()):
                        return True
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
                return False, t("scr_no_result", title=game["title"])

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

            picked_video = ""
            vid_cfg = field_prefs.get("video", {})
            if vid_cfg.get("enabled", True) and str(self.config.get("video_mode", "stream") or "stream").lower() != "off":
                for sname in vid_cfg.get("sources", ["screenscraper", "adb", "steam"]):
                    r_vid = cache.get(sname)
                    if r_vid is not None and getattr(r_vid, "video_url", ""):
                        picked_video = r_vid.video_url
                        break
                if not picked_video:
                    for r_vid in cache.values():
                        if getattr(r_vid, "video_url", ""):
                            picked_video = r_vid.video_url
                            break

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
                video_url=picked_video,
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
                return False, t("scr_no_result", title=game["title"])

        updates: dict[str, object] = {"scraped": 1}
        if merged.title and (overwrite_manual or game["scraped"] == 0):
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

        def _replace_media(kind: str, col: str, url: str, seen_hashes: Optional[set[str]] = None) -> None:
            if not url or (game[col] and not overwrite_manual):
                return
            try:
                target = self.db.media_file(platform, kind, game["rom_file"])
                new_stored = self._download_image(url, target, seen_hashes=seen_hashes)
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
        box_rel = str(updates.get("boxart_path") or game["boxart_path"] or "")
        box_sha = _file_sha256(box_rel)
        shot_seen = {box_sha} if box_sha else None
        _replace_media("screenshots", "screenshot_path", merged.screenshot_url, seen_hashes=shot_seen)
        _replace_media("logos", "logo_path", merged.logo_url)

        video_mode = self._resolve_video_mode(platform, field_prefs)
        cur_vid_url = (game["video_url"] if "video_url" in game.keys() else "") or ""
        vid_src_url = merged.video_url or cur_vid_url
        if video_mode != "off" and vid_src_url:
            if merged.video_url and (not cur_vid_url or overwrite_manual):
                updates["video_url"] = merged.video_url
            if video_mode in ("download", "both") and (not game["video_path"] or overwrite_manual):
                try:
                    v_target = self.db.media_file(platform, "videos", game["rom_file"])
                    v_stored = self._download_video(vid_src_url, v_target)
                    if v_stored:
                        updates["video_path"] = v_stored
                except Exception:
                    pass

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

            seen_hashes: set[str] = set()
            if box_sha:
                seen_hashes.add(box_sha)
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
            return False, t("scr_no_new_data", title=game["title"])

        with self._db_write_lock:
            self.db.update_game(game["id"], **updates)
        return True, t("scr_updated_msg", sources=", ".join(sources_used), title=game["title"])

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
        if platform_id is not None and platform_id in plat_cache:
            video_mode = self._resolve_video_mode(plat_cache[platform_id])
        else:
            video_mode = str(self.config.get("video_mode", "stream") or "stream").lower()

        def _game_video_mode(g_row: sqlite3.Row) -> str:
            pl = plat_cache.get(g_row["platform_id"])
            return self._resolve_video_mode(pl) if pl is not None else video_mode

        def _has_video_for_mode(g_row: sqlite3.Row) -> bool:
            vm = _game_video_mode(g_row)
            has_u = bool((g_row["video_url"] if "video_url" in g_row.keys() else "") or "")
            has_p = bool((g_row["video_path"] if "video_path" in g_row.keys() else "") or "")
            if vm == "stream":
                return has_u
            if vm == "download":
                return has_p
            if vm == "both":
                return has_u and has_p
            return True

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
                    g["scraped"] == 0
                    or not g["description"]
                    or not g["genre"]
                    or not g["release_year"]
                    or not g["developer"]
                    or not g["publisher"]
                    or not g["players"]
                    or g["rating"] is None
                    or not g["boxart_path"]
                    or not g["logo_path"]
                    or not g["screenshot_path"]
                    or _needs_extra(g)
                    or not _has_video_for_mode(g)
                )
            ]

        total = len(games)
        ok_count = 0
        fail_count = 0
        new_meta_count = 0
        video_found = 0
        video_missing = 0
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
        missing_counts["video_link"] = 0
        missing_counts["video_downloaded"] = 0
        missing_items: list[dict[str, object]] = []

        # Pre-riscalda indice Libretro, DB locale LaunchBox XML e cache CRC32 una sola volta prima dei worker paralleli
        if total > 0 and on_progress:
            on_progress(0, 0, t("scr_prep_count", total=total))
        reg_warm = self._build_registry()
        lb_warm = reg_warm.get("launchbox")
        if isinstance(lb_warm, LaunchBoxScraper) and total > 0:
            if on_progress:
                on_progress(0, 0, t("scr_prep_launchbox"))
            lb_warm._ensure_xml_db()
        ls_warm = reg_warm.get("libretro")
        seen_warm_plats: set[str] = set()
        if total > 0 and on_progress and isinstance(ls_warm, LibretroScraper):
            on_progress(0, 0, t("scr_prep_libretro"))
        for g in games:
            if should_stop and should_stop():
                break
            pl = plat_cache.get(g["platform_id"])
            if pl is None or pl["name"] in seen_warm_plats:
                continue
            seen_warm_plats.add(pl["name"])
            if isinstance(ls_warm, LibretroScraper):
                repo_w = LibretroScraper._resolve_repo(pl["name"])
                if repo_w:
                    for fld in ("Named_Boxarts", "Named_Snaps", "Named_Titles"):
                        if should_stop and should_stop():
                            break
                        ls_warm._list_folder_pngs(repo_w, fld)
                    if not (should_stop and should_stop()):
                        ls_warm._load_metadat(repo_w)
            if not g["boxart_path"] and g["rom_path"]:
                self._resolve_nointro_by_crc(pl["name"], self.db.resolve(g["rom_path"]))
        if total > 0 and on_progress and not (should_stop and should_stop()):
            on_progress(0, total, t("scr_prep_ready", total=total))

        def _count_extra_shots(g_obj: sqlite3.Row) -> int:
            raw = g_obj["extra_screenshots"] if "extra_screenshots" in g_obj.keys() else "[]"
            try:
                lst = json.loads(raw) if raw else []
                return len(lst) if isinstance(lst, list) else 0
            except Exception:
                return 0

        def _process_one(g_row: sqlite3.Row, plat_row: sqlite3.Row) -> tuple[bool, str, dict, list[str], bool, bool, int]:
            if should_stop and should_stop():
                return False, "", {}, [], False, False, 0
            had_vid_before = _has_video_for_mode(g_row)
            extra_before = _count_extra_shots(g_row)
            ok, _msg = self.scrape_game(g_row, plat_row, overwrite_manual=not only_missing)
            cur_g = self.db.get_game(g_row["id"]) or g_row
            g_vm = _game_video_mode(cur_g)
            has_vid_after = _has_video_for_mode(cur_g)
            vid_new = (not had_vid_before) and has_vid_after
            vid_miss = (g_vm != "off") and (not has_vid_after)
            extra_after = _count_extra_shots(cur_g)
            shot_count = (1 if cur_g["screenshot_path"] else 0) + extra_after

            g_new_meta = 0
            for _fk, col in _check_fields:
                if not g_row[col] and cur_g[col]:
                    g_new_meta += 1
            if (g_row["rating"] is None) and (cur_g["rating"] is not None):
                g_new_meta += 1
            if extra_after > extra_before:
                g_new_meta += (extra_after - extra_before)
            if vid_new:
                g_new_meta += 1

            has_vid_link = bool((cur_g["video_url"] if "video_url" in cur_g.keys() else "") or "")
            has_vid_file = bool((cur_g["video_path"] if "video_path" in cur_g.keys() else "") or "")
            payload = {
                "title": cur_g["title"] or g_row["title"],
                "boxart": bool(cur_g["boxart_path"]),
                "logo": bool(cur_g["logo_path"]),
                "screenshots": shot_count,
                "video_mode": g_vm,
                "video": has_vid_after,
                "video_link": has_vid_link,
                "video_downloaded": has_vid_file,
                "release_year": bool(cur_g["release_year"]),
                "developer": bool(cur_g["developer"]),
                "publisher": bool(cur_g["publisher"]),
                "genre": bool(cur_g["genre"]),
                "players": bool(cur_g["players"]),
                "description": bool(cur_g["description"]),
            }
            msg = "LOGJSON:" + json.dumps(payload, ensure_ascii=False)

            miss_keys = [k for k, col in _check_fields if not cur_g[col]]
            if g_vm != "off":
                ins_at = 3 if len(miss_keys) >= 3 else len(miss_keys)
                if g_vm in ("download", "both") and not has_vid_file:
                    miss_keys.insert(ins_at, "video_downloaded")
                if g_vm in ("stream", "both") and not has_vid_link:
                    miss_keys.insert(ins_at, "video_link")
            item = {
                "platform": plat_row["name"],
                "title": cur_g["title"],
                "rom_file": cur_g["rom_file"],
                "missing": miss_keys,
            } if miss_keys else {}
            return ok, msg, item, miss_keys, vid_new, vid_miss, g_new_meta

        if total <= 1:
            for idx, g in enumerate(games, start=1):
                if should_stop and should_stop():
                    break
                plat = plat_cache.get(g["platform_id"])
                if plat is None:
                    continue
                ok, msg, item, miss_keys, vid_new, vid_miss, g_new_meta = _process_one(g, plat)
                new_meta_count += g_new_meta
                if ok:
                    ok_count += 1
                else:
                    fail_count += 1
                if vid_new:
                    video_found += 1
                if vid_miss:
                    video_missing += 1
                if miss_keys:
                    for mk in miss_keys:
                        missing_counts[mk] += 1
                    missing_items.append(item)
                if on_progress:
                    on_progress(idx, total, msg)
        else:
            workers = min(6, total)
            ex = ThreadPoolExecutor(max_workers=workers)
            stopped = False
            try:
                futs = []
                for g in games:
                    if should_stop and should_stop():
                        stopped = True
                        break
                    plat = plat_cache.get(g["platform_id"])
                    if plat is None:
                        continue
                    futs.append(ex.submit(_process_one, g, plat))
                done_idx = 0
                for fut in as_completed(futs):
                    if should_stop and should_stop():
                        stopped = True
                        for rem_f in futs:
                            rem_f.cancel()
                        break
                    done_idx += 1
                    try:
                        ok, msg, item, miss_keys, vid_new, vid_miss, g_new_meta = fut.result()
                    except Exception as exc:
                        ok, msg, item, miss_keys, vid_new, vid_miss, g_new_meta = False, t("scr_err_msg", err=exc), {}, [], False, False, 0
                    new_meta_count += g_new_meta
                    if ok:
                        ok_count += 1
                    else:
                        fail_count += 1
                    if vid_new:
                        video_found += 1
                    if vid_miss:
                        video_missing += 1
                    if miss_keys:
                        for mk in miss_keys:
                            missing_counts[mk] += 1
                        missing_items.append(item)
                    if on_progress and msg:
                        on_progress(done_idx, total, msg)
            finally:
                ex.shutdown(wait=not stopped, cancel_futures=stopped)

        return {
            "total": total,
            "updated": ok_count,
            "missed": fail_count,
            "new_metadata": new_meta_count,
            "video_mode": video_mode,
            "video_found": video_found,
            "video_missing": video_missing,
            "missing_counts": missing_counts,
            "missing_items": missing_items,
        }
