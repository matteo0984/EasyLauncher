<div align="center">
  <img src="icons/app_icon.png" alt="EasyLauncher Logo" width="112" />
  <h1>EasyLauncher</h1>
  <p><em><strong>Your Portable Retro Gaming Hub</strong></em></p>
  <p><strong>Frontend Open Source, 100% Portable e Intuitivo per Emulatori e Collezioni Retro</strong></p>
  <p>
    <a href="https://github.com/matteo0984/EasyLauncher/releases/latest">
      <img src="https://img.shields.io/badge/Download-v1.0%20Portable%20(.exe)-f58a1f?style=for-the-badge&logo=windows" alt="Download v1.0 Portable" />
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

- **Semplicità Estrema (Zero Mille Parametri da Configurare):** scegli il nome della console e la cartella delle ROM — **estensioni dei file, icone, profili ottimali dello scraper per ogni piattaforma e raggruppamento Multi-Disco (`Disc 1 / Disc 2`, `CD`, `Side`) funzionano automaticamente**. Le chiavi API opzionali e le impostazioni avanzate restano chiuse di default per non confondere chi inizia.
- **100% Portable (Zero Installazione):** tutto vive nella cartella del programma (`data/`, `roms/`, `emulators/`, `media/`). Nessuna chiave nel registro di sistema, facile da copiare su chiavetta USB o spostare su un altro PC.
- **Doppia Vista — ⊞ Copertine e ☰ Lista a 3 Colonne:** alterna in un clic tra la griglia copertine e una vista lista a **3 colonne** raggruppata per lettera iniziale con **barra alfabetica rapida (`# A–Z`)**, **filtri compatti** (Genere, Anno, Stato), **Gioco Casuale** e zoom indipendente per ciascuna vista.
- **Scansione Avanzata Copertine &amp; Hashing CRC32/MD5:** funziona subito anche senza API Key (*Libretro*, *LaunchBox*, *ArcadeDB*, *Nintendo EU*, *Steam*, *GOG*, *Wikipedia*, *Wikidata*) per scaricare titoli, descrizioni, generi, anni, copertine, loghi e **1–3 screenshot extra tutti diversi** (deduplicazione con hash SHA-256). Con account gratuito opzionale, **ScreenScraper.fr** riconosce esattamente le ROM tramite **CRC32 + MD5 + dimensione file** (con fallback per titolo) e **RetroAchievements** abbina via **MD5** — oltre a *IGDB*, *TheGamesDB* e *SteamGridDB*.
- **Priorità Fonti Personalizzata per Ogni Piattaforma (Utenti Avanzati):** aprendo **Impostazioni avanzate per piattaforma**, puoi scegliere l'ordine di priorità delle fonti per ogni singolo campo (Titolo, Genere, Anno, Sviluppatore, Editore, Giocatori, Descrizione, Valutazione, Copertina, Logo, Screenshot) in modo indipendente su ciascuna console, più **traduzione istantanea delle trame** nella lingua del programma.
- **Multi-Disco Automatico e Gestione Unificata Piattaforme/Emulatori:** unisce automaticamente i giochi multi-disco nella stessa cartella in un'unica voce con **selettore Disco** nei dettagli, e permette di abbinare più emulatori per piattaforma (predefinito per l'avvio rapido, gli altri accessibili con **tasto destro sul gioco → Avvia con…**).
- **RetroAchievements, Statistiche e Schermo Intero (`F11`):** traccia **partite giocate, tempo di gioco, stato di completamento** e obiettivi **RetroAchievements** (sync automatico all'uscita + lista trofei). In **Modalità Schermo Intero (`F11`)** navighi con **controller Xbox/XInput**, tastiera o mouse, con tastiera virtuale, metadati completi, trofei e traduzione descrizione.
- **Personalizzazione Profonda e 5 Lingue:** Tema Scuro / Chiaro, profili aspetto salvabili, sfondi sfocati dinamici, colore d'accento, angoli arrotondati indipendenti, pannelli bloccabili, **English / Italiano / Français / Español / Deutsch** e **Backup &amp; Ripristino** in un clic.

<div align="center">
  <img src="docs/guide_images/guide_main_list.png" alt="Vista Lista a 3 Colonne" width="48%" />
  <img src="docs/guide_images/guide_bigscreen.png" alt="Modalità Schermo Intero Pad" width="48%" />
</div>

---

## Scaricare il Programma Già Compilato (Windows)

Non vuoi installare Python? Scarica la versione già pronta all'uso:

1. Vai nella sezione **[Releases](https://github.com/matteo0984/EasyLauncher/releases)** di questa pagina GitHub.
2. Scarica l'archivio **`EasyLauncher-v1.0-win64-portable.zip`**.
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
