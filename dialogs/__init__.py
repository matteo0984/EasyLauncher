"""
dialogs - Pacchetto modulare delle finestre modali di EasyLauncher (PySide6).
"""
from __future__ import annotations

from .emulators import EmulatorEditDialog, EmulatorManagerDialog
from .game_edit import ExtraScreenshotsDialog, GameEditDialog
from .image_picker import WebImagePickerDialog
from .platforms import PlatformDialog, PlatformManagerDialog
from .random_picker import RandomGameDialog
from .scraper_dialogs import (
    BatchScrapeWorker,
    MetadataSettingsWidget,
    ScrapeBatchDialog,
    SingleScrapeWorker,
)
from .settings import (
    AppearanceDialog,
    BackupRestoreDialog,
    ChooseFavoriteFolderDialog,
    ask_new_favorite_folder_name,
    HiddenGamesDialog,
    LayoutLockDialog,
    RetroAchievementsDialog,
    SettingsDialog,
    SettingsMenuDialog,
)

__all__ = [
    "AppearanceDialog",
    "BackupRestoreDialog",
    "BatchScrapeWorker",
    "ChooseFavoriteFolderDialog",
    "ask_new_favorite_folder_name",
    "EmulatorEditDialog",
    "EmulatorManagerDialog",
    "ExtraScreenshotsDialog",
    "GameEditDialog",
    "HiddenGamesDialog",
    "LayoutLockDialog",
    "MetadataSettingsWidget",
    "PlatformDialog",
    "PlatformManagerDialog",
    "RandomGameDialog",
    "RetroAchievementsDialog",
    "ScrapeBatchDialog",
    "SettingsDialog",
    "SettingsMenuDialog",
    "SingleScrapeWorker",
    "WebImagePickerDialog",
]
