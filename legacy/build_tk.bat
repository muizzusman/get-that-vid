@echo off
REM Builds the LEGACY Tkinter "YT Grabber" into a single .exe (reference only).
REM The new app's build lives in packaging/ (sweep_01.md M6).

setlocal
cd /d "%~dp0"

set "PY=python"
if exist "..\.venv\Scripts\python.exe" set "PY=..\.venv\Scripts\python.exe"

echo Installing build dependencies...
"%PY%" -m pip install "yt-dlp[default]" pyinstaller

echo.
echo Building executable with PyInstaller...
"%PY%" -m PyInstaller --noconfirm --onefile --windowed --name "YT Grabber" app_tk.py

echo.
echo Done. Find it at: legacy\dist\YT Grabber.exe
pause
