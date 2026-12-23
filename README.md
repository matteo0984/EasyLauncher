<div align="center">
  <img src="icons/app_icon.png" alt="EasyLauncher Logo" width="112" />
  <h1>EasyLauncher</h1>
  <p><em><strong>Your Portable Retro Gaming Hub</strong></em></p>
  <p><strong>Open Source, 100% Portable &amp; Effortless Retro Game &amp; Emulator Frontend for Windows</strong></p>
  <p>
    <a href="https://github.com/matteo0984/EasyLauncher/releases/latest">
      <img src="https://img.shields.io/badge/Download-v1.6%20Portable%20(.exe)-f58a1f?style=for-the-badge&logo=windows" alt="Download v1.6 Portable" />
    </a>
    <img src="https://img.shields.io/badge/License-MIT%20Open%20Source-3fb950?style=for-the-badge" alt="MIT License" />
    <img src="https://img.shields.io/badge/Platform-Windows%2010%2F11%20(64--bit)-0078d4?style=for-the-badge" alt="Windows" />
    <img src="https://img.shields.io/badge/Languages-EN%20%7C%20IT%20%7C%20FR%20%7C%20ES%20%7C%20DE-6e7681?style=for-the-badge" alt="5 Languages" />
    <a href="https://github.com/matteo0984/EasyLauncher-Android">
      <img src="https://img.shields.io/badge/Android-EasyLauncher--Android-3ddc84?style=for-the-badge&logo=android" alt="EasyLauncher Android" />
    </a>
  </p>
  <p><strong>English</strong> · <a href="README_IT.md">🇮🇹 Italiano</a></p>
</div>

---

> 📱 **Looking for the Android version?** Check out **[EasyLauncher-Android](https://github.com/matteo0984/EasyLauncher-Android)** (native Kotlin / Jetpack Compose frontend for Android devices).

---

## What is EasyLauncher?

**EasyLauncher** is a **free, open-source** desktop frontend ([MIT License](LICENSE)) designed around two core ideas: **instant simplicity and total versatility**.  
Whether you want to organize a small folder of favorite classics or thousands of multi-console ROMs, you can set everything up in just a few clicks without editing INI files or writing scripts — and carry your entire library anywhere on a USB drive or external SSD.

<div align="center">
  <img src="docs/guide_images/guide_main_grid.png" alt="EasyLauncher Cover Grid View" width="88%" />
</div>

---

## Key Features &amp; Strengths

- **Windows as Your Central Hub → Selective Sync to Android:** Configure, scrape, translate, and organize your entire ROM library **once on PC**, then use **Export for EasyLauncher Android** to export only the platforms or individual games you want into a single ZIP. On **[EasyLauncher-Android](https://github.com/matteo0984/EasyLauncher-Android)** everything arrives ready to play — **no need to re-configure or re-scrape individual games on Android**.
- **Console Mode (`F11`) &amp; Dynamic `L1 / R1` Grid (`9 → 2` Columns):** Switch to fullscreen Console Mode with full **Xbox/XInput controller** navigation, Classic / Hero / Showcase layouts, and **instant dynamic grid resizing via `L1 / R1`** (also available as a stepped `9 → 2` column bar in Desktop Cover View) — adapting cleanly to any TV, monitor, or handheld without needing impractical extra views.
- **Zero-Friction Simplicity (No 1,000 Settings to Tweak):** Pick a console name and point to your ROM folder — **file extensions, platform icons, optimal per-platform scraper profiles, and Multi-Disc grouping (`Disc 1 / Disc 2`, `CD`, `Side`) work automatically**.
- **100% Portable (No Installation):** Everything lives inside a single folder (`data/`, `roms/`, `emulators/`, `media/`). Zero Windows Registry clutter; copy it to a USB stick or another PC anytime.
- **Dual View — ⊞ Covers &amp; ☰ 3-Column List:** Switch in one click between the Cover Grid (with stepped `9 → 2` column zoom) and a **3-column List View** grouped alphabetically with a quick-jump **`# A–Z` alphabet bar**, compact **Genre / Year / Status filters**, **Random Game**, and fluid list zoom.
- **Advanced Multi-Source Scraping &amp; CRC32/MD5 Hashing:** Works right away without API keys (*Libretro*, *LaunchBox*, *ArcadeDB*, *Nintendo EU*, *Steam*, *GOG*, *Wikipedia*, *Wikidata*) to fetch titles, descriptions, genres, release years, boxart, logos, and **1–3 distinct extra gameplay screenshots** (deduplicated via SHA-256). With optional free credentials, **ScreenScraper.fr** uses exact **CRC32 + MD5 + file size** ROM hashing (with title fallback) and **RetroAchievements** matches by **MD5** — plus optional *IGDB*, *TheGamesDB*, and *SteamGridDB*.
- **Granular Per-Platform Source Priority &amp; Multi-Disc / Multi-Emulator:** Customize source priority per metadata field, merge multi-disc ROMs automatically into one entry with a **Disc selector**, and pair multiple emulators per platform.
- **Deep Visual Customization &amp; 5 Built-in Languages:** Dark &amp; Light themes, dynamic blurred backdrops, custom accent colors, **English / Italiano / Français / Español / Deutsch**, and one-click **Backup &amp; Restore**.

<div align="center">
  <img src="docs/guide_images/guide_main_list.png" alt="3-Column List View" width="48%" />
  <img src="docs/guide_images/guide_bigscreen.png" alt="Console Mode with L1/R1 Dynamic Grid" width="48%" />
</div>
<div align="center" style="margin-top: 8px;">
  <img src="docs/guide_images/guide_android_export.png" alt="Selective Export for EasyLauncher Android" width="60%" />
</div>

---

## Download Pre-Built App (Windows Portable)

Don't want to install Python? Grab the ready-to-run build:

1. Go to the **[Releases](https://github.com/matteo0984/EasyLauncher/releases)** page.
2. Download **`EasyLauncher-v1.6-win64-portable.zip`**.
3. Extract the folder anywhere (including a USB drive).
4. Run **`EasyLauncher.exe`**.

> **Tip:** Inside the app, open **Info → User Guide…** (`docs/manual.html`) for the full illustrated manual.

---

## Run from Source or Build

### Requirements
- **Python 3.11+** (Windows 10/11)

### Run from source
```bash
git clone https://github.com/matteo0984/EasyLauncher.git
cd EasyLauncher
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python main.py
```

### Build portable `.exe`
Run [`build.bat`](build.bat) or:
```bash
pyinstaller --noconfirm --onedir --windowed --icon=icons\app_icon.ico --name EasyLauncher main.py
```

---

## Project Structure

| File / Folder | Description |
| :--- | :--- |
| `main.py` | Application entry point |
| `ui_main.py` | 3-column main window, List/Cover views, menus, and themes |
| `bigscreen.py` | Fullscreen mode with native XInput / Gamepad, keyboard &amp; mouse navigation |
| `dialogs/` | Modular Platform, Emulator, Scraper, Appearance, and Backup dialogs |
| `scrapers/` &amp; `scraper.py` | Multi-source scraper engine, CRC32/MD5 hashing, RetroAchievements &amp; SHA-256 media |
| `ui/` &amp; `ui_main.py` | 3-column main window, List/Cover views, menus, and themes |
| `database.py` | SQLite (`library.db`) and JSON config (`config.json`) layer |
| `launcher.py` | Emulator launching &amp; playtime tracking |
| `i18n.py` | Full 5-language localization (`en`, `it`, `fr`, `es`, `de`) |
| `docs/` | Illustrated manual (`manual.html`) and API setup guides |
| `icons/` | App icon and platform icons |

---

## License &amp; Open Source Notices

- **EasyLauncher Source Code:** Released under the **[MIT License](LICENSE)**.
- **Third-Party Libraries &amp; Icon Attributions:** See **[THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)** for full open-source notices (PySide6/Qt 6, Requests, PyInstaller, metadata sources, and platform icon attributions).
- **Disclaimer:** All game titles, box art, and logos shown in screenshots belong to their respective owners and are used solely to demonstrate the frontend UI. This repository does not include any ROMs, BIOS, or copyrighted game files.
