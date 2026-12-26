# PyInstaller recipe for the one-folder Windows build (sweep_01.md M6.1).
#
#     .venv\Scripts\python packaging\fetch_binaries.py
#     .venv\Scripts\python -m PyInstaller --noconfirm packaging\getthatvid.spec
#
# The result is dist\GetThatVid\GetThatVid.exe with its files in _internal\.
# Beside the exe go bin\ (ffmpeg and Deno, where core/binaries.py looks) and
# licenses\ (M6.2).
#
# One folder, not one file (F21): it starts faster, and self-extracting exes
# are what antivirus programs like least. UPX stays off for the same reason.

import importlib.util
import re
import shutil
import sys
from importlib import metadata
from pathlib import Path, PurePath

from PyInstaller.utils.hooks import collect_submodules, copy_metadata

ROOT = Path(SPECPATH).parent
PACKAGE = ROOT / "src" / "getthatvid"
sys.path[:0] = [SPECPATH, str(ROOT / "src")]

import fetch_binaries
from resources import version_info, write_icon

from getthatvid import APP_ID, APP_NAME, __version__
from getthatvid.buildcheck import stdlib_modules

if not fetch_binaries.up_to_date(fetch_binaries.PINNED, fetch_binaries.BIN):
    raise SystemExit("ffmpeg and Deno are missing or old. Run: python packaging/fetch_binaries.py")

# The Qt libraries and plugins the app uses. PyInstaller collects every plugin of
# QtGui and QtNetwork, and those pull in QML, Quick and PDF. Anything not named
# here is left out, so a new Qt feature may need a line here; the frozen tests
# (tests/integration/test_frozen.py) check that these are enough.
QT_LIBRARIES = {"Qt6Core", "Qt6Gui", "Qt6Network", "Qt6Svg", "Qt6Widgets"}
QT_PLUGINS = {
    "iconengines/qsvgicon",  # the app icon
    "imageformats/qjpeg",  # thumbnails
    "imageformats/qsvg",  # checkmarks and arrows in the theme
    "imageformats/qwebp",  # thumbnails
    "platforms/qwindows",
    "tls/qschannelbackend",  # https, for thumbnails
}
# Software OpenGL and the shader compiler: only for Quick and OpenGL widgets.
UNUSED_LIBRARIES = {"opengl32sw", "d3dcompiler_47"}
# PyInstaller also takes DLLs from any program on the build PC's PATH, such as
# Git's OpenSSL. Only Python's and its packages' own are shipped, so every PC
# builds the same app. The rest is part of Windows 10 and 11 (the C runtime).
TRUSTED_FOLDERS = [Path(p).resolve() for p in (sys.prefix, sys.base_prefix)]


def wanted(name: str) -> bool:
    path = PurePath(name)
    if path.stem.lower() in UNUSED_LIBRARIES:
        return False
    if "sboms" in path.parts:
        return False  # 2 MB of package metadata nobody reads at run time
    if path.parts[0] != "PySide6":
        return True
    if "translations" in path.parts:
        return False  # the app is in English only
    if "plugins" in path.parts:
        return f"{path.parent.name}/{path.stem}" in QT_PLUGINS
    return not path.stem.startswith("Qt6") or path.stem in QT_LIBRARIES


def ours(source: str) -> bool:
    path = Path(source).resolve()
    return any(path.is_relative_to(folder) for folder in TRUSTED_FOLDERS)


# An updated yt-dlp (M7.1) may import modules that the one in this build doesn't, so
# the whole standard library and all of yt-dlp's helper packages go in.
def not_a_test(name: str) -> bool:
    return not {"test", "tests", "SelfTest"} & set(name.split("."))


def with_submodules(name: str) -> list[str]:
    spec = importlib.util.find_spec(name)
    is_package = bool(spec and spec.submodule_search_locations)
    return [name, *(collect_submodules(name, filter=not_a_test) if is_package else [])]


YTDLP_HELPERS = ["Cryptodome", "brotli", "certifi", "mutagen", "requests", "urllib3", "websockets"]
YTDLP_MAY_IMPORT = [
    module
    for name in [*stdlib_modules(), *YTDLP_HELPERS]
    if name != "__main__"
    for module in with_submodules(name)
]

a = Analysis(
    [str(Path(SPECPATH) / "entry.py")],
    pathex=[str(ROOT / "src")],
    datas=[
        (str(PACKAGE / "ui" / "assets" / "*.svg"), "getthatvid/ui/assets"),
        # --diagnose and bug reports read these versions
        *copy_metadata("yt-dlp"),
        *copy_metadata("yt-dlp-ejs"),
        *copy_metadata("PySide6-Essentials"),
    ],
    hiddenimports=YTDLP_MAY_IMPORT,
    # Dev tools that optional imports would otherwise drag in from the venv.
    excludes=["tkinter", "pytest", "_pytest", "hypothesis", "pygments", "pip", "setuptools"],
)
a.binaries = [entry for entry in a.binaries if wanted(entry[0]) and ours(entry[1])]
a.datas = [entry for entry in a.datas if wanted(entry[0])]

exe = EXE(
    PYZ(a.pure),
    a.scripts,
    exclude_binaries=True,
    name=APP_ID,
    console=False,
    upx=False,
    icon=str(write_icon(PACKAGE / "ui" / "assets" / "app-icon.svg", Path(workpath) / "app.ico")),
    version=version_info(__version__, name=APP_NAME, exe_name=f"{APP_ID}.exe"),
)
COLLECT(exe, a.binaries, a.datas, name=APP_ID, upx=False)


# PyInstaller can only put files in _internal\, so these are copied afterwards.
def copy_programs(target: Path) -> None:
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir()
    for file in fetch_binaries.BIN.iterdir():
        if file.suffix in {".exe", ".dll"}:
            shutil.copy2(file, target)


def copy_licenses(target: Path) -> None:
    shutil.rmtree(target, ignore_errors=True)
    shutil.copytree(ROOT / "third_party", target)
    shutil.copy2(ROOT / "LICENSE", target / f"{APP_ID}-LICENSE.txt")
    shutil.copy2(Path(sys.base_prefix) / "LICENSE.txt", target / "Python-LICENSE.txt")
    for file in fetch_binaries.BIN.glob("*.txt"):
        shutil.copy2(file, target)
    locked = (ROOT / "requirements" / "runtime.txt").read_text("utf-8")
    for package in re.findall(r"^([\w.-]+)==", locked, re.MULTILINE):
        if package in {"pyside6-essentials", "shiboken6"}:
            continue  # used under the LGPL (third_party); they only carry the commercial text
        texts = [
            f for f in metadata.files(package) or [] if re.match("licen[sc]e|copying", f.name, re.I)
        ]
        if not texts:
            raise SystemExit(f"No licence text found for {package}")
        for text in texts:
            shutil.copy2(text.locate(), target / f"{package}-{text.name}")


copy_programs(Path(DISTPATH) / APP_ID / "bin")
copy_licenses(Path(DISTPATH) / APP_ID / "licenses")
