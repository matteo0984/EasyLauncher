"""
scrapers - Pacchetto modulare con tutti i provider di scraping per EasyLauncher.
"""
from __future__ import annotations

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
    _resolve_multilang_fallbacks,
    _strip_accents,
    get_platform_default_fields,
)
from .retroachievements import RetroAchievementsClient, resolve_ra_console_id
from .sources import (
    ArcadeDBScraper,
    GOGScraper,
    IGDBScraper,
    LaunchBoxScraper,
    LibretroScraper,
    NintendoScraper,
    ScreenScraper,
    SteamGridDBScraper,
    SteamScraper,
    TheGamesDBScraper,
    WikidataScraper,
    WikipediaScraper,
)

__all__ = [
    "ArcadeDBScraper",
    "BaseScraper",
    "GOGScraper",
    "IGDBScraper",
    "LaunchBoxScraper",
    "LibretroScraper",
    "NintendoScraper",
    "ScrapeResult",
    "ScreenScraper",
    "SteamGridDBScraper",
    "SteamScraper",
    "TIMEOUT",
    "TheGamesDBScraper",
    "USER_AGENT",
    "WikidataScraper",
    "WikipediaScraper",
    "get_platform_default_fields",
]
