# M3U Playlist Generator

Desktop tool built with **PySide6 (Qt 6 + FFmpeg multimedia)** to turn copied Reddit posts, Base64 text, `paste.sh` links, or `#EXTM3U` text into verified `.m3u` playlists (with optional built-in preview player and TiviMate-compatible output).

## Quick Start (English Edition — Generate `.m3u` file)

### Option 1: Windows Executable (no Python required)
Download `M3U_Playlist_Generator.zip` from the [**Releases**](https://github.com/maximapomada/rm3u/releases) page, extract it, and run `M3U_Playlist_Generator.exe`.

### Option 2: Run from Source (Python 3.10+)
```bash
pip install -r requirements.txt
python app_en.py
```

## Workflow
1. **Paste**: Paste copied content from Reddit (`Ctrl+A` -> `Ctrl+C`), raw Base64, a `paste.sh` URL, or `#EXTM3U` text.
2. **Process & view lists**: Extracts posts, decodes Base64, and lists all `paste.sh` links with timestamps.
3. **Check list**: Decrypts the selected paste, checks active accounts/streams, and loads all channels with group filtering and search.
4. **Generate M3U**: Saves a clean `.m3u` file ready for TiviMate or your IPTV player.

---

## Versión en español (con subida por ADB a TiviMate)

```bash
pip install -r requirements.txt
python app.py
```

- En Windows con entorno `.venv` local puedes usar `run_app.bat` (español + ADB) o `run_app_en.bat` (inglés, generar `.m3u`).

## Run Tests
```bash
python -m unittest discover -s tests -v
```
