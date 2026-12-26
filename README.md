# Get That Vid

[![CI](https://github.com/muizzusman/get-that-vid/actions/workflows/ci.yml/badge.svg)](https://github.com/muizzusman/get-that-vid/actions/workflows/ci.yml)

A free, open-source Windows app for downloading YouTube videos, Shorts, playlists and audio, built on [yt-dlp](https://github.com/yt-dlp/yt-dlp) and PySide6.

> **Status: being rebuilt.** The work is planned task by task in [sweep_01.md](sweep_01.md). The original Tkinter app ("YT Grabber") is kept for reference in [legacy/](legacy/). A full README with screenshots and install steps arrives with v1 (task M8.1).

## Development setup

Requirements: Windows 10/11 x64, Python 3.14.

```powershell
py -3.14 -m venv .venv
.venv\Scripts\python -m pip install --require-hashes -r requirements\dev.txt
.venv\Scripts\python -m pip install --no-deps -e .
```

Run the app:

```powershell
.venv\Scripts\python -m getthatvid
```

Lint and test:

```powershell
.venv\Scripts\ruff check .
.venv\Scripts\python -m pytest
```

The tests are in `tests/unit` (rules and services), `tests/ui` (Qt, without visible windows) and `tests/integration` (real worker processes and ffmpeg). To save time, run the three folders at once in separate terminals.

Tests that talk to YouTube are skipped by default; CI runs them every night. Run them with:

```powershell
.venv\Scripts\python -m pytest --network
```

YouTube downloads also need **ffmpeg** and **Deno** on `PATH` during development (for example `winget install Gyan.FFmpeg DenoLand.Deno`), or in `packaging\bin` (see [Building the app](#building-the-app)), which is used first. Release builds bundle both.

### Building the app

```powershell
.venv\Scripts\python -m pip install --require-hashes -r requirements\build.txt
.venv\Scripts\python packaging\fetch_binaries.py
.venv\Scripts\python -m PyInstaller --noconfirm packaging\getthatvid.spec
```

`fetch_binaries.py` downloads the pinned ffmpeg and Deno (about 140 MB, once) into `packaging\bin`. The build makes `dist\GetThatVid\GetThatVid.exe`. Test it, with the download workers running from the exe:

```powershell
.venv\Scripts\python -m pytest tests/integration --frozen-exe dist\GetThatVid\GetThatVid.exe
```

Then make the installer, `dist\GetThatVid-Setup-<version>.exe`:

```powershell
.venv\Scripts\python packaging\build_installer.py
```

Its test really installs, upgrades and removes the app for your Windows user, in temporary folders:

```powershell
.venv\Scripts\python -m pytest tests/integration/test_installer.py --installer (Get-Item dist\GetThatVid-Setup-*.exe)
```

Releases are built on GitHub: see [docs/RELEASING.md](docs/RELEASING.md).

### Dependencies

- Dependencies are declared, with lower bounds only, in [pyproject.toml](pyproject.toml).
- Exact, hashed versions live in [requirements/](requirements/):
  - `runtime.txt`: what the app needs to run.
  - `dev.txt`: runtime plus the tools for testing and linting.
  - `build.txt`: runtime plus PyInstaller.
- To regenerate the lock files:

```powershell
.\scripts\lock.ps1            # keep current versions where possible
.\scripts\lock.ps1 -Upgrade   # update everything to the latest versions
```

## License

[GPL-3.0-or-later](LICENSE).
