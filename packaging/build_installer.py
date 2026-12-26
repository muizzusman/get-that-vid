"""Pack dist\\GetThatVid into dist\\GetThatVid-Setup-<version>.exe (M6.3).

    .venv\\Scripts\\python packaging\\build_installer.py

Run PyInstaller first (getthatvid.spec). Inno Setup is downloaded once, pinned
by SHA-256 like ffmpeg, and unpacked into build\\tools in its portable mode, so
nothing is installed on this PC.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from fetch_binaries import DOWNLOADS, ROOT, Download, download
from resources import version_tuple

from getthatvid import APP_ID, __version__

INNO = Download(
    "innosetup",
    "6.7.4",
    "https://github.com/jrsoftware/issrc/releases/download/is-6_7_4/innosetup-6.7.4.exe",
    "a549929319f9120716677c685535ca4671e4b937b5fdc87e2585f32d8eb30e8c",
)
DIST = ROOT / "dist"


def inno_compiler() -> Path:
    folder = ROOT / "build" / "tools" / f"innosetup-{INNO.version}"
    compiler = folder / "ISCC.exe"
    if not compiler.is_file():
        setup = download(INNO, DOWNLOADS)
        options = ["/PORTABLE=1", "/CURRENTUSER", "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"]
        subprocess.run([str(setup), *options, f"/DIR={folder}"], check=True, timeout=300)
    return compiler


def build() -> Path:
    source = DIST / APP_ID
    if not (source / f"{APP_ID}.exe").is_file():
        raise SystemExit(f"{source} is missing. Run PyInstaller first (packaging/getthatvid.spec)")
    defines = {
        "AppVersion": __version__,
        "NumericVersion": ".".join(map(str, version_tuple(__version__))),
        "SourceDir": source,
        "OutputDir": DIST,
        "IconFile": ROOT / "build" / "getthatvid" / "app.ico",  # made by the spec
    }
    script = ROOT / "packaging" / "getthatvid.iss"
    options = [f"/D{name}={value}" for name, value in defines.items()]
    subprocess.run([str(inno_compiler()), "/Qp", *options, str(script)], check=True)
    return DIST / f"{APP_ID}-Setup-{__version__}.exe"


if __name__ == "__main__":
    setup = build()
    print(f"{setup} ({setup.stat().st_size / 1e6:.0f} MB)")
