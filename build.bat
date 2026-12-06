@echo off
REM Builds YT Grabber into a single standalone Windows .exe
REM Run this on a Windows machine with Python 3.9+ installed.
REM Prefers the project's .venv when present so the exact pinned
REM dependencies are what get packaged.

setlocal
cd /d "%~dp0"

set "PIP=pip"
set "PYI=pyinstaller"
if exist ".venv\Scripts\pip.exe" set "PIP=.venv\Scripts\pip.exe"
if exist ".venv\Scripts\pyinstaller.exe" set "PYI=.venv\Scripts\pyinstaller.exe"

echo Installing dependencies...
"%PIP%" install -r requirements.txt

echo.
echo Building executable with PyInstaller...
"%PYI%" --noconfirm --onefile --windowed --name "YT Grabber" legacy/app_tk.py

echo.
echo Done. Find your app at: dist\YT Grabber.exe
echo Remember to also copy ffmpeg.exe next to it (see README.md).
pause
