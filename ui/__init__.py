"""
ui - Componenti grafici e tema modulari dell'interfaccia Desktop di EasyLauncher.
"""
from __future__ import annotations

from .theme import _contrast_on_accent, apply_app_theme, apply_window_titlebar, build_qss
from .widgets import (
    BoxArtDelegate,
    GameListModel,
    PlatformTreeDelegate,
    ROLE_BOXART,
    ROLE_FAVORITE,
    ROLE_GAME_ID,
    ROLE_META,
    ROLE_SECTION,
    ThumbnailCache,
    _BgSectionWidget,
    _CirclePlusButton,
    _FramelessResizeFilter,
    _GripSplitter,
    _PlatformTree,
    _RomDropGrid,
    _TopBarFadeOverlay,
    _TranslateTask,
    _UnifiedTitleBar,
    _is_text_in_lang,
    _make_blurred_backdrop,
    _title_section_letter,
    make_new_folder_icon,
    make_star_icon,
    make_white_gamepad_icon,
)

__all__ = [
    "BoxArtDelegate",
    "GameListModel",
    "PlatformTreeDelegate",
    "ROLE_BOXART",
    "ROLE_FAVORITE",
    "ROLE_GAME_ID",
    "ROLE_META",
    "ROLE_SECTION",
    "ThumbnailCache",
    "apply_app_theme",
    "apply_window_titlebar",
    "build_qss",
    "make_new_folder_icon",
    "make_star_icon",
    "make_white_gamepad_icon",
]
