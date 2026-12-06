"""
dialogs/image_picker.py - Ricerca immagini online e anteprima a griglia.
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
import shutil
import sqlite3
import time
from typing import Optional

import requests
from PySide6.QtCore import QObject, QRect, QRunnable, QSize, Qt, QThread, QThreadPool, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QImage, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGraphicsOpacityEffect,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizeGrip,
    QSizePolicy,
    QSlider,
    QStyle,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from database import (
    Config,
    Database,
    IMAGE_EXTS,
    create_backup,
    inspect_backup,
    restore_backup,
    safe_name,
)
from i18n import get_lang, t
from scraper import ScraperManager

_WEB_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


class _ImageSearchWorker(QThread):
    """Cerca immagini reali da fonti aperte/pubbliche (Libretro, Steam, Wikipedia/Wikimedia, API opzionali)."""

    results_ready = Signal(int, list)  # (generation, [url, ...])
    failed = Signal(int, str)

    def __init__(
        self,
        query: str,
        platform_name: str,
        card_offset: int,
        generation: int,
        search_mode: str = "game",
        db_root: str = "",
        kind: str = "boxart",
    ):
        super().__init__()
        self.query = query
        self.platform_name = platform_name.lower().strip()
        self.card_offset = card_offset
        self.generation = generation
        self.search_mode = search_mode
        self.db_root = db_root
        self.kind = kind

    def run(self) -> None:
        try:
            from urllib.parse import quote
            from scraper import LibretroScraper, TheGamesDBScraper, IGDBScraper
            from database import Config

            s = requests.Session()
            s.headers.update({"User-Agent": "EasyLauncher/1.0 (portable-retro-frontend)"})
            if self.search_mode == "logo":
                import re as _re
                _stop = {"logo", "logos", "wordmark", "icon", "png", "svg", "clearlogo", "banner", "transparent", "vector"}
                _raw_words = _re.findall(r"[A-Za-z0-9]+", self.query)
                core_words = [w for w in _raw_words if w.lower() not in _stop] or _raw_words
                core_query = " ".join(core_words)
                core_alnum = "".join(w.lower() for w in core_words)
                _bad_terms = (
                    "commons-logo", "wikimedia", "wikipedia", "wikidata", "wikiquote",
                    "edit-clear", "mesen", "emulator", "logopedia", "infowhite",
                    "collection charles cros", "promotional demo", "from ", "border",
                )

                def _is_coherent_logo(title: str) -> bool:
                    tl = title.lower()
                    if tl.endswith((".jpg", ".jpeg", ".gif")):
                        return False
                    if any(b in tl for b in _bad_terms):
                        return False
                    alnum = _re.sub(r"[^a-z0-9]+", "", tl.removeprefix("file:"))
                    return all(w.lower() in alnum for w in core_words)

                def _score_logo(title: str) -> int:
                    tl = title.lower().removeprefix("file:")
                    alnum = _re.sub(r"[^a-z0-9]+", "", tl)
                    sc = 0
                    if alnum.startswith(core_alnum):
                        sc += 12
                    if tl.endswith(".svg"):
                        sc += 6
                    elif tl.endswith(".png"):
                        sc += 4
                    if "logo" in tl or "wordmark" in tl:
                        sc += 5
                    if " - " in tl or " for " in tl:
                        sc -= 6
                    return sc

                scored_urls: list[tuple[int, str]] = []
                seen_logo_urls: set[str] = set()

                def _push_logo(title: str, u: str, bonus: int = 0) -> None:
                    base_u = u.split("?")[0] if u else ""
                    if u and base_u not in seen_logo_urls:
                        seen_logo_urls.add(base_u)
                        scored_urls.append((_score_logo(title) + bonus, u))

                # 1. Pagina Wikipedia della console (en.wikipedia.org, inclusi loghi locali)
                if self.card_offset == 0 and (core_query or self.platform_name):
                    wiki_title = core_query or self.platform_name
                    try:
                        wr = s.get(
                            "https://en.wikipedia.org/w/api.php",
                            params={
                                "action": "query",
                                "titles": wiki_title,
                                "redirects": "1",
                                "prop": "images",
                                "imlimit": "25",
                                "format": "json",
                            },
                            timeout=8,
                        )
                        if wr.ok:
                            wpages = list((wr.json().get("query", {}).get("pages") or {}).values())
                            titles = [
                                im["title"]
                                for wp in wpages
                                for im in (wp.get("images") or [])
                                if ("logo" in im.get("title", "").lower() or "wordmark" in im.get("title", "").lower())
                                and not any(bad in im.get("title", "").lower() for bad in _bad_terms)
                            ]
                            if titles:
                                for api_base in ("https://en.wikipedia.org/w/api.php", "https://commons.wikimedia.org/w/api.php"):
                                    ir = s.get(
                                        api_base,
                                        params={
                                            "action": "query",
                                            "titles": "|".join(titles[:12]),
                                            "prop": "imageinfo",
                                            "iiprop": "url",
                                            "iiurlwidth": "500",
                                            "format": "json",
                                        },
                                        timeout=8,
                                    )
                                    if ir.ok:
                                        for p in (ir.json().get("query", {}).get("pages") or {}).values():
                                            ii = (p.get("imageinfo") or [{}])[0]
                                            u = ii.get("thumburl") or ii.get("url") or ""
                                            if u:
                                                _push_logo(p.get("title", ""), u, bonus=10)
                    except Exception:
                        pass

                # 2. Logopedia (logos.fandom.com — archivio completo di loghi console e varianti ufficiali)
                if core_query:
                    if self.card_offset == 0:
                        try:
                            lp = s.get(
                                "https://logos.fandom.com/api.php",
                                params={
                                    "action": "query",
                                    "titles": core_query,
                                    "redirects": "1",
                                    "prop": "images",
                                    "imlimit": "30",
                                    "format": "json",
                                },
                                timeout=8,
                            )
                            if lp.ok:
                                lpages = list((lp.json().get("query", {}).get("pages") or {}).values())
                                ltitles = [
                                    im["title"]
                                    for wp in lpages
                                    for im in (wp.get("images") or [])
                                    if _is_coherent_logo(im.get("title", ""))
                                ]
                                if ltitles:
                                    li = s.get(
                                        "https://logos.fandom.com/api.php",
                                        params={
                                            "action": "query",
                                            "titles": "|".join(ltitles[:20]),
                                            "prop": "imageinfo",
                                            "iiprop": "url",
                                            "iiurlwidth": "500",
                                            "format": "json",
                                        },
                                        timeout=8,
                                    )
                                    if li.ok:
                                        for p in (li.json().get("query", {}).get("pages") or {}).values():
                                            ii = (p.get("imageinfo") or [{}])[0]
                                            u = ii.get("thumburl") or ii.get("url") or ""
                                            if u:
                                                _push_logo(p.get("title", ""), u, bonus=8)
                        except Exception:
                            pass

                    try:
                        ls = s.get(
                            "https://logos.fandom.com/api.php",
                            params={
                                "action": "query",
                                "generator": "search",
                                "gsrsearch": core_query,
                                "gsrnamespace": "6",
                                "gsrlimit": "25",
                                "gsroffset": str(self.card_offset * 6),
                                "prop": "imageinfo",
                                "iiprop": "url|mime",
                                "iiurlwidth": "500",
                                "format": "json",
                            },
                            timeout=10,
                        )
                        if ls.ok:
                            for p in (ls.json().get("query", {}).get("pages") or {}).values():
                                t = p.get("title", "")
                                if not _is_coherent_logo(t):
                                    continue
                                ii = (p.get("imageinfo") or [{}])[0]
                                u = ii.get("thumburl") or ii.get("url") or ""
                                if u:
                                    _push_logo(t, u, bonus=4)
                    except Exception:
                        pass

                # 3. Wikimedia Commons (solo intitle: sui termini della piattaforma, mai ricerca generica rumorosa)
                if core_words:
                    q_intitle = " ".join(f"intitle:{w}" for w in core_words)
                    if self.card_offset == 0:
                        q_intitle += " intitle:logo"
                    try:
                        r = s.get(
                            "https://commons.wikimedia.org/w/api.php",
                            params={
                                "action": "query",
                                "generator": "search",
                                "gsrsearch": q_intitle,
                                "gsrnamespace": "6",
                                "gsrlimit": "20",
                                "gsroffset": str(max(0, self.card_offset - 3) * 6),
                                "prop": "imageinfo",
                                "iiprop": "url|mime",
                                "iiurlwidth": "500",
                                "format": "json",
                            },
                            timeout=10,
                        )
                        if r.ok:
                            for p in (r.json().get("query", {}).get("pages") or {}).values():
                                t = p.get("title", "")
                                if not _is_coherent_logo(t):
                                    continue
                                ii = (p.get("imageinfo") or [{}])[0]
                                u = ii.get("thumburl") or ii.get("url") or ""
                                if u:
                                    _push_logo(t, u, bonus=6)
                    except Exception:
                        pass

                scored_urls.sort(key=lambda item: item[0], reverse=True)
                self.results_ready.emit(self.generation, [u for _, u in scored_urls])
                return

            # search_mode == "game": fonti coerenti per videogiochi
            urls: list[str] = []
            seen_urls: set[str] = set()

            def _add_url(u: str) -> None:
                if u and u not in seen_urls:
                    seen_urls.add(u)
                    urls.append(u)

            if self.card_offset == 0:
                # 1. Libretro Thumbnails (open source, nessuna API key, con supporto articoli No-Intro)
                repo = LibretroScraper._resolve_repo(self.platform_name)
                if repo:
                    safe_q = self.query.replace("&", "_").strip()
                    variants = [safe_q]
                    for art in ("A ", "An ", "The "):
                        if safe_q.lower().startswith(art.lower()):
                            variants.append(f"{safe_q[len(art):]}, {safe_q[:len(art) - 1]}")
                    candidates: list[str] = []
                    for v in variants:
                        for reg in (" (USA)", " (Europe)", " (World)", " (Japan)", " (Italy)", " (USA, Europe)", ""):
                            candidates.append(f"{v}{reg}")

                    folder_order = {
                        "boxart": ("Named_Boxarts", "Named_Snaps", "Named_Titles"),
                        "screenshots": ("Named_Snaps", "Named_Titles", "Named_Boxarts"),
                        "logos": ("Named_Titles", "Named_Boxarts", "Named_Snaps"),
                    }.get(self.kind, ("Named_Boxarts", "Named_Snaps", "Named_Titles"))

                    for folder in folder_order:
                        for cand in candidates:
                            u = f"{LibretroScraper.BASE}/{quote(repo)}/{folder}/{quote(cand)}.png"
                            try:
                                hr = s.head(u, timeout=4)
                                if hr.status_code == 200:
                                    _add_url(u)
                                    break
                            except Exception:
                                pass

                # 2. Scraper configurati tramite ScraperManager (tutti i provider pertinenti, incluso LaunchBox/Nintendo/ADB)
                if self.db_root:
                    db_tmp: Optional[Database] = None
                    try:
                        db_tmp = Database(self.db_root)
                        cfg = Config(self.db_root)
                        mgr = ScraperManager(db_tmp, cfg)
                        registry = mgr._build_registry()
                        q_norm = re.sub(r"\s*-\s*", "-", self.query).strip()
                        q_norm = re.sub(r"(\d+)-in\s+(\d+)", r"\1-in-\2", q_norm, flags=re.I)
                        for sname in ("launchbox", "igdb", "nintendo", "adb", "thegamesdb", "screenscraper", "steamgriddb", "gog"):
                            sc = registry.get(sname)
                            if sc is None or not sc.is_configured():
                                continue
                            try:
                                res = sc.search(q_norm, self.platform_name)
                            except Exception:
                                res = None
                            if not res:
                                continue
                            if self.kind == "screenshots":
                                ordered = tuple(res.extra.get("screenshots") or []) + (res.screenshot_url, res.boxart_url, res.logo_url)
                            elif self.kind == "logos":
                                ordered = (res.logo_url, res.boxart_url, res.screenshot_url)
                            else:
                                ordered = (res.boxart_url, res.screenshot_url, res.logo_url)
                            for u in ordered:
                                _add_url(u)
                    except Exception:
                        pass
                    finally:
                        if db_tmp is not None:
                            db_tmp.close()

                # 2b. Galleria multipla da LaunchBox (estrae tutte le immagini della sezione richiesta)
                try:
                    from scraper import LaunchBoxScraper
                    q_norm = re.sub(r"\s*-\s*", "-", self.query).strip()
                    lb = LaunchBoxScraper(s, "it")
                    res_lb = lb.search(q_norm, self.platform_name)
                    if res_lb and res_lb.extra.get("detail_url"):
                        rd = s.get(res_lb.extra["detail_url"], headers={"User-Agent": lb._WEB_UA}, timeout=8)
                        if rd.ok:
                            sec_kw = {"screenshots": "Screenshot", "logos": "Clear Logo", "boxart": "Box -"}.get(self.kind, "Screenshot")
                            for sec_m in re.finditer(rf"<h3[^>]*>{re.escape(sec_kw)}[^<]*</h3>(.*?)(?=<h3|</section|$)", rd.text, re.S | re.I):
                                for img_u in re.findall(r'<img[^>]+src="(https://images\.launchbox-app\.com/[^"]+)"', sec_m.group(1)):
                                    _add_url(img_u)
                except Exception:
                    pass

                # 3. Steam Store public API (solo se il titolo corrisponde bene)
                try:
                    sr = s.get(
                        "https://store.steampowered.com/api/storesearch/",
                        params={"term": self.query, "cc": "us", "l": "en"},
                        timeout=6,
                    )
                    if sr.ok:
                        q_words = {w.lower() for w in re.findall(r"[a-z0-9]+", self.query) if len(w) > 2}
                        for item in (sr.json().get("items") or [])[:4]:
                            iname = (item.get("name") or "").lower()
                            if q_words and not all(w in iname for w in q_words):
                                continue
                            appid = item.get("id")
                            if not appid:
                                continue
                            if self.kind == "screenshots":
                                try:
                                    ap = s.get(
                                        "https://store.steampowered.com/api/appdetails",
                                        params={"appids": appid, "l": "en"},
                                        timeout=6,
                                    )
                                    if ap.ok:
                                        adata = ((ap.json() or {}).get(str(appid), {}) or {}).get("data") or {}
                                        for sh in (adata.get("screenshots") or [])[:8]:
                                            _add_url(sh.get("path_full") or "")
                                except Exception:
                                    pass
                            for path in (
                                f"https://cdn.akamai.steamstatic.com/steam/apps/{appid}/library_600x900_2x.jpg",
                                f"https://cdn.akamai.steamstatic.com/steam/apps/{appid}/header.jpg",
                            ):
                                try:
                                    hr = s.head(path, timeout=3)
                                    if hr.status_code == 200:
                                        _add_url(path)
                                except Exception:
                                    pass
                except Exception:
                    pass

                # 4. Wikipedia (solo pagine effettivamente di videogiochi, mai film/libri/foto generiche)
                try:
                    wiki_queries = [f"{self.query} {self.platform_name} video game", f"{self.query} video game"]
                    chosen_title = ""
                    for wq in wiki_queries:
                        ws = s.get(
                            "https://en.wikipedia.org/w/api.php",
                            params={
                                "action": "query",
                                "list": "search",
                                "srsearch": wq,
                                "srlimit": "5",
                                "format": "json",
                            },
                            timeout=8,
                        )
                        if not ws.ok:
                            continue
                        q_tokens = [w.lower() for w in re.findall(r"[a-z0-9]+", self.query) if len(w) > 2]
                        for hit in (ws.json().get("query", {}).get("search") or []):
                            htitle = hit.get("title", "")
                            ht_low = htitle.lower()
                            snip = re.sub(r"<[^>]+>", "", hit.get("snippet", "")).lower()
                            if any(bad in ht_low for bad in ("(film)", "(movie)", "(short story)", "(novel)", "(album)", "(song)")):
                                continue
                            if q_tokens and not all(tok in ht_low for tok in q_tokens):
                                continue
                            if "video game" in ht_low or "video game" in snip or (self.platform_name and self.platform_name in snip):
                                chosen_title = htitle
                                break
                        if chosen_title:
                            break
                    if chosen_title:
                        wi = s.get(
                            "https://en.wikipedia.org/w/api.php",
                            params={
                                "action": "query",
                                "titles": chosen_title,
                                "prop": "pageimages|images",
                                "pithumbsize": "1200",
                                "imlimit": "15",
                                "format": "json",
                            },
                            timeout=8,
                        )
                        if wi.ok:
                            wpages = list((wi.json().get("query", {}).get("pages") or {}).values())
                            im_titles: list[str] = []
                            for wp in wpages:
                                thumb = (wp.get("thumbnail") or {}).get("source")
                                if thumb:
                                    _add_url(thumb)
                                for im in (wp.get("images") or []):
                                    t = im.get("title", "")
                                    tl = t.lower()
                                    if any(
                                        bad in tl
                                        for bad in (
                                            "commons-logo",
                                            "wikimedia",
                                            "wikipedia",
                                            "wikidata",
                                            "wikiquote",
                                            "edit-clear",
                                            "padlock",
                                            "question_book",
                                            "ambox",
                                            "flag_of_",
                                            "nuvola_",
                                            "crystal_clear",
                                        )
                                    ):
                                        continue
                                    if tl.endswith((".png", ".jpg", ".jpeg", ".webp")):
                                        im_titles.append(t)
                            if im_titles:
                                ir = s.get(
                                    "https://en.wikipedia.org/w/api.php",
                                    params={
                                        "action": "query",
                                        "titles": "|".join(im_titles[:10]),
                                        "prop": "imageinfo",
                                        "iiprop": "url",
                                        "iiurlwidth": "1200",
                                        "format": "json",
                                    },
                                    timeout=8,
                                )
                                if ir.ok:
                                    for p in (ir.json().get("query", {}).get("pages") or {}).values():
                                        ii = (p.get("imageinfo") or [{}])[0]
                                        _add_url(ii.get("url") or ii.get("thumburl") or "")
                except Exception:
                    pass

            # 5. Internet Archive (risultati aggiuntivi anche su "Carica altro")
            if self.card_offset > 0 or len(urls) < 6:
                try:
                    q_ia = re.sub(r"[^A-Za-z0-9 ]+", " ", self.query).strip()
                    page_num = (self.card_offset // 3) + 1
                    ar = s.get(
                        "https://archive.org/advancedsearch.php",
                        params={
                            "q": f'title:("{q_ia}") AND mediatype:(software OR image)',
                            "fl[]": "identifier,title",
                            "rows": "10",
                            "page": str(page_num),
                            "output": "json",
                        },
                        timeout=8,
                    )
                    if ar.ok:
                        for doc in (ar.json().get("response", {}).get("docs") or []):
                            ident = doc.get("identifier") or ""
                            if ident:
                                _add_url(f"https://archive.org/services/img/{ident}")
                except Exception:
                    pass

            self.results_ready.emit(self.generation, urls)
        except Exception as exc:
            self.failed.emit(self.generation, str(exc))


class _ThumbSignals(QObject):
    ready = Signal(int, int, QImage, bytes, str, int, int)  # gen, row, img, raw_bytes, ext, w, h
    failed = Signal(int, int)  # gen, row


class _ImageFetchTask(QRunnable):
    def __init__(self, generation: int, row: int, murl: str, turl: str, signals: _ThumbSignals):
        super().__init__()
        self.generation = generation
        self.row = row
        self.murl = murl
        self.turl = turl
        self.signals = signals

    def run(self) -> None:
        import time
        raw = b""
        ext = ".png"
        for url in (self.murl, self.turl):
            if not url:
                continue
            try:
                ua = "EasyLauncher/1.0 (https://github.com/EasyLauncher; portable-retro-frontend)" if "wikimedia.org" in url else _WEB_UA
                req_headers = {
                    "User-Agent": ua,
                    "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
                }
                if "wikia.nocookie.net" in url or "fandom.com" in url:
                    req_headers["Referer"] = "https://logos.fandom.com/"
                r = requests.get(url, headers=req_headers, timeout=6)
                if r.status_code == 429:
                    time.sleep(1.2)
                    clean_url = url.split("?")[0] if "utm_source=" in url else url
                    req_headers["User-Agent"] = _WEB_UA
                    r = requests.get(clean_url, headers=req_headers, timeout=6)
                if r.status_code != 200 or not r.content:
                    continue
                img = QImage.fromData(r.content)
                if img.isNull():
                    continue
                ctype = (r.headers.get("Content-Type") or "").lower()
                if "jpeg" in ctype or url.lower().endswith((".jpg", ".jpeg")):
                    ext = ".jpg"
                elif "webp" in ctype or url.lower().endswith(".webp"):
                    ext = ".webp"
                elif "gif" in ctype or url.lower().endswith(".gif"):
                    ext = ".gif"
                else:
                    ext = ".png"
                raw = r.content
                w, h = img.width(), img.height()
                scaled = img.scaled(210, 175, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                self.signals.ready.emit(self.generation, self.row, scaled, raw, ext, w, h)
                return
            except Exception:
                continue
        self.signals.failed.emit(self.generation, self.row)


class _ImageTile(QFrame):
    """Singola cella cliccabile della griglia immagini stile Playnite."""

    clicked = Signal(int)
    double_clicked = Signal(int)

    def __init__(self, idx: int, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.idx = idx
        self.setFixedSize(228, 212)
        self.setCursor(Qt.PointingHandCursor)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(4)
        self.img_lbl = QLabel("Caricamento…")
        self.img_lbl.setAlignment(Qt.AlignCenter)
        self.img_lbl.setFixedSize(214, 174)
        self.img_lbl.setStyleSheet("background-color: #14161b; border-radius: 4px;")
        self.res_lbl = QLabel("")
        self.res_lbl.setAlignment(Qt.AlignCenter)
        self.res_lbl.setObjectName("MutedHint")
        lay.addWidget(self.img_lbl)
        lay.addWidget(self.res_lbl)
        self.set_selected(False)

    def set_selected(self, selected: bool) -> None:
        if selected:
            self.setStyleSheet("QFrame { background-color: #2f3647; border: 2px solid #f58a1f; border-radius: 6px; }")
        else:
            self.setStyleSheet("QFrame { background-color: #1b1e25; border: 1px solid #232733; border-radius: 6px; } QFrame:hover { border-color: #4a5468; }")

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self.clicked.emit(self.idx)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self.double_clicked.emit(self.idx)
        super().mouseDoubleClickEvent(event)


class WebImagePickerDialog(QDialog):
    """Finestra stile Playnite: griglia pulita a 3 colonne di immagini reali con risoluzione."""

    def __init__(
        self,
        parent: QWidget,
        db: Database,
        game_id: int,
        kind: str,
        initial_query: str,
        platform_name: str = "",
        search_mode: str = "game",
        custom_dest: Optional[tuple[str, str]] = None,
    ):
        super().__init__(parent)
        self.db = db
        self.game_id = game_id
        self.kind = kind  # "boxart", "screenshots", "logos"
        self.platform_name = platform_name
        self.search_mode = search_mode
        self.custom_dest = custom_dest
        self.saved_path: str = ""
        self._generation = 0
        self._card_offset = 0
        self._seen_urls: set[str] = set()
        self._worker: Optional[_ImageSearchWorker] = None
        self._pool = QThreadPool.globalInstance()
        self._signals = _ThumbSignals()
        self._signals.ready.connect(self._on_image_fetched)
        self._signals.failed.connect(self._on_image_failed)
        self._downloaded: dict[int, tuple[bytes, str]] = {}
        self._tiles: list[_ImageTile] = []
        self._selected_idx: Optional[int] = None

        label_kind = {
            "boxart": "Copertina (Box Art)",
            "screenshots": "Screenshot",
            "logos": "Logo Piattaforma" if search_mode == "logo" else "Logo / Locandina",
        }.get(kind, kind)
        self.setWindowTitle(f"Cerca Immagini Web — {label_kind}")
        self.resize(780, 620)

        lay = QVBoxLayout(self)
        lay.setSpacing(8)

        # Griglia immagini a 3 colonne dentro QScrollArea (ogni cella cliccabile al 100%)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("QScrollArea { background-color: #14161b; border: 1px solid #232733; }")
        self._grid_container = QWidget()
        self._grid_lay = QGridLayout(self._grid_container)
        self._grid_lay.setContentsMargins(10, 10, 10, 10)
        self._grid_lay.setSpacing(10)
        self._grid_lay.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        scroll.setWidget(self._grid_container)
        lay.addWidget(scroll, 1)

        # Pulsante Carica altro centrato
        more_row = QHBoxLayout()
        more_row.addStretch(1)
        self.more_btn = QPushButton("Carica altro")
        self.more_btn.setMinimumWidth(180)
        self.more_btn.clicked.connect(self._load_more)
        self.status_lbl = QLabel("")
        self.status_lbl.setObjectName("MutedHint")
        more_row.addWidget(self.more_btn)
        more_row.addStretch(1)
        lay.addLayout(more_row)
        lay.addWidget(self.status_lbl)

        # Barra inferiore stile Playnite: Cerca | [query] | Seleziona | Cancella
        bot = QHBoxLayout()
        self.search_btn = QPushButton("Cerca")
        self.search_btn.clicked.connect(self._new_search)
        self.query_ed = QLineEdit(initial_query)
        self.query_ed.returnPressed.connect(self._new_search)

        self.select_btn = QPushButton("Seleziona")
        self.select_btn.setObjectName("AccentButton")
        self.select_btn.setEnabled(False)
        self.select_btn.clicked.connect(self._confirm_selected)

        cancel_btn = QPushButton("Cancella")
        cancel_btn.clicked.connect(self.reject)

        ext_btn = QPushButton("Google Browser")
        ext_btn.setToolTip("Apri la ricerca su Google Immagini nel tuo browser")
        ext_btn.clicked.connect(self._open_google_browser)

        bot.addWidget(self.search_btn)
        bot.addWidget(self.query_ed, 1)
        bot.addWidget(self.select_btn)
        bot.addWidget(ext_btn)
        bot.addWidget(cancel_btn)
        lay.addLayout(bot)

        self._new_search()

    def _open_google_browser(self) -> None:
        from urllib.parse import quote_plus
        q = self.query_ed.text().strip()
        if q:
            QDesktopServices.openUrl(QUrl(f"https://www.google.com/search?tbm=isch&q={quote_plus(q + ' ' + self.platform_name)}"))

    def _new_search(self) -> None:
        self._generation += 1
        self._card_offset = 0
        self._seen_urls.clear()
        self._downloaded.clear()
        self._selected_idx = None
        for t in self._tiles:
            self._grid_lay.removeWidget(t)
            t.deleteLater()
        self._tiles.clear()
        self.select_btn.setEnabled(False)
        self._fetch_page()

    def _load_more(self) -> None:
        self._fetch_page()

    def _fetch_page(self) -> None:
        q = self.query_ed.text().strip()
        if not q:
            return
        self.more_btn.setEnabled(False)
        self.search_btn.setEnabled(False)
        self.status_lbl.setText("Ricerca immagini in corso…")
        gen = self._generation
        prev_w = getattr(self, "_worker", None)
        if prev_w is not None and prev_w.isRunning():
            try:
                prev_w.results_ready.disconnect(self._on_results)
                prev_w.failed.disconnect(self._on_failed)
            except (RuntimeError, TypeError):
                pass
            prev_w.wait(1000)
        self._worker = _ImageSearchWorker(
            q,
            self.platform_name,
            self._card_offset,
            gen,
            search_mode=self.search_mode,
            db_root=self.db.root,
            kind=self.kind,
        )
        self._worker.results_ready.connect(self._on_results)
        self._worker.failed.connect(self._on_failed)
        self._worker.start()

    def _on_results(self, gen: int, urls: list[str]) -> None:
        if gen != self._generation:
            return
        self._card_offset += 3
        new_urls = [u for u in urls if u not in self._seen_urls]
        for u in new_urls:
            self._seen_urls.add(u)

        self.search_btn.setEnabled(True)
        self.more_btn.setEnabled(bool(new_urls))

        if not new_urls and not self._tiles:
            self.status_lbl.setText("Nessuna immagine trovata. Prova a scrivere solo il nome del gioco.")
            return

        for u in new_urls:
            idx = len(self._tiles)
            tile = _ImageTile(idx, self._grid_container)
            tile.clicked.connect(self._select_tile)
            tile.double_clicked.connect(self._on_tile_double_click)
            self._tiles.append(tile)
            self._grid_lay.addWidget(tile, idx // 3, idx % 3)
            self._pool.start(_ImageFetchTask(gen, idx, u, "", self._signals))

        self.status_lbl.setText(f"{len(self._tiles)} immagini trovate — clicca per selezionare.")

    def _on_failed(self, gen: int, err: str) -> None:
        if gen != self._generation:
            return
        self.more_btn.setEnabled(True)
        self.search_btn.setEnabled(True)
        self.status_lbl.setText(f"Errore ricerca: {err}")

    def _on_image_fetched(self, gen: int, idx: int, img: QImage, raw: bytes, ext: str, w: int, h: int) -> None:
        if gen != self._generation or idx >= len(self._tiles):
            return
        tile = self._tiles[idx]
        tile.img_lbl.setText("")
        tile.img_lbl.setPixmap(QPixmap.fromImage(img))
        tile.res_lbl.setText(f"{w}x{h}px")
        self._downloaded[idx] = (raw, ext)
        if self._selected_idx == idx:
            self.select_btn.setEnabled(True)

    def _on_image_failed(self, gen: int, idx: int) -> None:
        if gen != self._generation or idx >= len(self._tiles):
            return
        self._tiles[idx].hide()
        pos = 0
        for t in self._tiles:
            self._grid_lay.removeWidget(t)
            if not t.isHidden():
                self._grid_lay.addWidget(t, pos // 3, pos % 3)
                pos += 1
        if self._selected_idx == idx:
            self._selected_idx = None
            self.select_btn.setEnabled(False)
        self.status_lbl.setText(f"{pos} immagini disponibili — clicca per selezionare." if pos else "Nessuna immagine caricabile.")

    def _select_tile(self, idx: int) -> None:
        if self._selected_idx is not None and self._selected_idx < len(self._tiles):
            self._tiles[self._selected_idx].set_selected(False)
        self._selected_idx = idx
        if idx < len(self._tiles):
            self._tiles[idx].set_selected(True)
        self.select_btn.setEnabled(idx in self._downloaded)

    def _on_tile_double_click(self, idx: int) -> None:
        self._select_tile(idx)
        self._confirm_selected()

    def _confirm_selected(self) -> None:
        idx = self._selected_idx
        if idx is None or idx not in self._downloaded:
            return
        raw, ext = self._downloaded[idx]
        if self.custom_dest is not None:
            dest_dir, stem = self.custom_dest
            dest = os.path.join(dest_dir, stem + ext)
        else:
            g = self.db.get_game(self.game_id)
            if g is None:
                return
            plat = self.db.get_platform(g["platform_id"])
            if plat is None:
                return
            dest = self.db.media_file(plat, self.kind, g["rom_file"], ext)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "wb") as f:
            f.write(raw)
        self.saved_path = dest
        self.accept()

    def done(self, r: int) -> None:
        w = getattr(self, "worker", None)
        if w is not None and w.isRunning():
            w.wait(2000)
        super().done(r)

