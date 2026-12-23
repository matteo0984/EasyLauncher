<div align="center">
  <img src="icons/app_icon.png" alt="EasyLauncher Logo" width="112" />
  <h1>EasyLauncher</h1>
  <p><em><strong>Your Portable Retro Gaming Hub</strong></em></p>
  <p><strong>Frontend Open Source, 100% Portable e Intuitivo per Emulatori e Collezioni Retro</strong></p>
  <p>
    <a href="https://github.com/matteo0984/EasyLauncher/releases/latest">
      <img src="https://img.shields.io/badge/Download-v1.6%20Portable%20(.exe)-f58a1f?style=for-the-badge&logo=windows" alt="Download v1.6 Portable" />
    </a>
    <img src="https://img.shields.io/badge/Licenza-MIT%20Open%20Source-3fb950?style=for-the-badge" alt="MIT License" />
    <img src="https://img.shields.io/badge/Piattaforma-Windows%2010%2F11%20(64--bit)-0078d4?style=for-the-badge" alt="Windows" />
    <img src="https://img.shields.io/badge/Lingue-EN%20%7C%20IT%20%7C%20FR%20%7C%20ES%20%7C%20DE-6e7681?style=for-the-badge" alt="5 Lingue" />
    <a href="https://github.com/matteo0984/EasyLauncher-Android">
      <img src="https://img.shields.io/badge/Android-EasyLauncher--Android-3ddc84?style=for-the-badge&logo=android" alt="EasyLauncher Android" />
    </a>
  </p>
  <p><a href="README.md">🇬🇧 English</a> · <strong>🇮🇹 Italiano</strong></p>
</div>

---

> 📱 **Cerchi la versione per Android?** Scopri **[EasyLauncher-Android](https://github.com/matteo0984/EasyLauncher-Android)** (frontend nativo in Kotlin / Jetpack Compose per dispositivi Android).

---

## Cos'è EasyLauncher?

**EasyLauncher** è un frontend desktop **open source** (rilasciato sotto licenza [MIT](LICENSE)) progettato con un obiettivo preciso: **unire semplicità immediata e massima versatilità**.  
Che tu voglia organizzare una piccola cartella di giochi preferiti o migliaia di ROM multi-piattaforma, puoi configurare tutto in pochi clic senza scrivere file INI o script complicati — e portare l'intera libreria sempre con te su chiavetta USB o hard disk esterno.

<div align="center">
  <img src="docs/guide_images/guide_main_grid.png" alt="EasyLauncher Vista Copertine" width="88%" />
</div>

---

## Punti di Forza e Peculiarità

- **Windows come Hub Centrale → Esportazione Selettiva su Android:** organizza, scarica i metadati e traduci tutta la tua collezione **una sola volta su PC**, poi usa **Esporta per EasyLauncher Android** per esportare in un unico file ZIP solo le piattaforme o i singoli giochi che vuoi portare con te. Su **[EasyLauncher-Android](https://github.com/matteo0984/EasyLauncher-Android)** trovi già tutto pronto senza dover riconfigurare o riscaricare i metadati dei singoli giochi su Android.
- **Modalità Console (`F11`) e Griglia Dinamica `L1 / R1` (`9 → 2` colonne):** interfaccia a schermo intero navigabile al 100% con **controller Xbox/XInput**, layout Classico / Hero / Vetrina e **ridimensionamento dinamico della griglia con `L1 / R1`** (disponibile anche come barra a step `9 → 2` nella vista Copertine desktop), così si adatta in un attimo a qualsiasi TV, monitor o handheld rendendo superflue altre viste poco pratiche.
- **Semplicità Estrema (Zero Mille Parametri da Configurare):** scegli il nome della console e la cartella delle ROM — **estensioni dei file, icone, profili ottimali dello scraper e raggruppamento Multi-Disco (`Disc 1 / Disc 2`, `CD`, `Side`) funzionano automaticamente**.
- **100% Portable (Zero Installazione):** tutto vive nella cartella del programma (`data/`, `roms/`, `emulators/`, `media/`). Nessuna chiave nel registro di sistema, facile da copiare su chiavetta USB o spostare su un altro PC.
- **Doppia Vista — ⊞ Copertine e ☰ Lista a 3 Colonne:** alterna in un clic tra la griglia copertine (con zoom a step `9 → 2`) e la vista lista a **3 colonne** raggruppata per lettera iniziale con **barra alfabetica rapida (`# A–Z`)**, **filtri compatti**, **Gioco Casuale** e zoom fluido dedicato.
- **Scansione Avanzata Copertine &amp; Hashing CRC32/MD5:** funziona subito anche senza API Key (*Libretro*, *LaunchBox*, *ArcadeDB*, *Nintendo EU*, *Steam*, *GOG*, *Wikipedia*, *Wikidata*) e con account gratuito opzionale usa **ScreenScraper.fr** tramite **CRC32 + MD5 + dimensione file** e **RetroAchievements** (sync automatico + lista trofei), oltre a *IGDB*, *TheGamesDB* e *SteamGridDB*.
- **Priorità Fonti per Piattaforma, Multi-Disco e Multi-Emulatore:** personalizza l'ordine delle fonti per ogni campo metadati, unisci automaticamente i giochi multi-disco e abbina più emulatori per piattaforma.
- **Personalizzazione Profonda e 5 Lingue:** Tema Scuro / Chiaro, sfondi dinamici, colore d'accento, **English / Italiano / Français / Español / Deutsch** e **Backup &amp; Ripristino** in un clic.

<div align="center">
  <img src="docs/guide_images/guide_main_list.png" alt="Vista Lista a 3 Colonne" width="48%" />
  <img src="docs/guide_images/guide_bigscreen.png" alt="Modalità Console con Griglia Dinamica L1/R1" width="48%" />
</div>
<div align="center" style="margin-top: 8px;">
  <img src="docs/guide_images/guide_android_export.png" alt="Esportazione Selettiva per EasyLauncher Android" width="60%" />
</div>

---

## Scaricare il Programma Già Compilato (Windows)

Non vuoi installare Python? Scarica la versione già pronta all'uso:

1. Vai nella sezione **[Releases](https://github.com/matteo0984/EasyLauncher/releases)** di questa pagina GitHub.
2. Scarica l'archivio **`EasyLauncher-v1.6-win64-portable.zip`**.
3. Estrai la cartella dove preferisci (anche su una chiavetta USB).
4. Avvia **`EasyLauncher.exe`**.

> **Nota:** All'interno dell'app troverai il manuale illustrato completo in **Info → Guida…** (`docs/manual.html`).

---

## Avviare dai Sorgenti o Compilare

### Requisiti
- **Python 3.11+** (Windows 10/11)

### Esecuzione da codice sorgente
```bash
git clone https://github.com/matteo0984/EasyLauncher.git
cd EasyLauncher
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python main.py
```

### Compilazione eseguibile portable (`.exe`)
Puoi usare direttamente lo script [`build.bat`](build.bat) oppure:
```bash
pyinstaller --noconfirm --onedir --windowed --icon=icons\app_icon.ico --name EasyLauncher main.py
```

---

## Struttura del Progetto

| File / Cartella | Descrizione |
| :--- | :--- |
| `main.py` | Entry point dell'applicazione |
| `ui_main.py` | Interfaccia principale a 3 colonne, vista Lista/Copertine, menu e temi |
| `bigscreen.py` | Modalità Schermo Intero con supporto nativo XInput / Controller, tastiera e mouse |
| `dialogs/` | Finestre modulari di gestione Piattaforme, Emulatori, Scraping, Aspetto e Backup |
| `scrapers/` e `scraper.py` | Motore di scraping multi-fonte, hashing CRC32/MD5, RetroAchievements e media SHA-256 |
| `ui/` e `ui_main.py` | Interfaccia principale a 3 colonne, vista Lista/Copertine, menu e temi |
| `database.py` | Gestione SQLite (`library.db`) e configurazione JSON (`config.json`) |
| `launcher.py` | Avvio emulatori e tracciamento tempo di gioco |
| `i18n.py` | Traduzioni complete in 5 lingue (`en`, `it`, `fr`, `es`, `de`) |
| `docs/` | Manuale completo illustrato (`manual.html`) e guide API |
| `icons/` | Icona app e set icone piattaforme |

---

## Licenza e Dichiarazioni Open Source

- **Codice sorgente EasyLauncher:** rilasciato sotto licenza **[MIT License](LICENSE)**.
- **Dichiarazioni di terze parti e icone:** consulta **[THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)** per l'elenco completo delle librerie open source utilizzate (PySide6/Qt 6, Requests, PyInstaller, ecc.), delle fonti metadati e delle attribuzioni per le icone.
- **Disclaimer:** tutti i titoli, le copertine e i loghi mostrati negli screenshot appartengono ai rispettivi proprietari e sono usati a solo scopo dimostrativo dell'interfaccia. Il repository non include ROM, BIOS né file di gioco protetti da copyright.
