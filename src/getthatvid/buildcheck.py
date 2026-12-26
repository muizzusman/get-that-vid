"""``--check-build``: does this build contain everything the app needs? (M6.1)

The build leaves out the parts of Qt the app doesn't use
(``packaging/getthatvid.spec``). A part left out by mistake fails quietly: a
missing thumbnail or icon, not an error. This prints what works as JSON, for
the frozen tests to compare. It needs no network and shows no window.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import sys
from typing import Any

# Loaded only when needed, so a build without them would still start.
LAZY_MODULES = ("brotli", "Cryptodome.Cipher.AES", "mutagen.mp4", "sentry_sdk", "sqlite3",
                "websockets.sync.client")  # fmt: skip


def _missing_modules() -> list[str]:
    missing = []
    for name in LAZY_MODULES:
        try:
            importlib.import_module(name)
        except ImportError as exc:
            missing.append(f"{name}: {exc}")
    return missing


# Not in the build: test suites, tkinter, and tools for developers.
STDLIB_NOT_SHIPPED = frozenset(
    {"_tkinter", "antigravity", "ensurepip", "idlelib", "test", "this", "tkinter", "turtle",
     "turtledemo", "venv"}
)  # fmt: skip


def stdlib_modules() -> list[str]:
    """The top-level standard library modules this Python has, except the above.
    A newer yt-dlp may import any of them, so the build ships them all (M7.1)."""
    names = sys.stdlib_module_names - STDLIB_NOT_SHIPPED
    return sorted(n for n in names if n == "__main__" or importlib.util.find_spec(n) is not None)


def _solver_scripts() -> bool:
    """yt-dlp-ejs: the scripts Deno runs for YouTube (F01)."""
    try:
        from yt_dlp_ejs.yt import solver

        return bool(solver.core() and solver.lib())
    except (ImportError, OSError):
        return False


def _can_report_crashes() -> bool:
    """Whether the build has a usable Sentry address (M5.2). Sends nothing."""
    from sentry_sdk.utils import BadDsn, Dsn

    from getthatvid.services.telemetry import build_dsn

    try:
        return bool(Dsn(build_dsn()).project_id)
    except BadDsn:
        return False


def collect() -> dict[str, Any]:
    import certifi
    from PySide6.QtGui import QImageReader
    from PySide6.QtNetwork import QSslSocket

    from getthatvid.app import create_app
    from getthatvid.ui.theme import ASSETS
    from getthatvid.ui.tray import app_icon

    app = create_app(["getthatvid"])
    formats = QImageReader.supportedImageFormats()
    return {
        "platform": app.platformName(),
        "image_formats": sorted(bytes(f.data()).decode() for f in formats),
        "https": QSslSocket.supportsSsl(),
        "icon": not app_icon().pixmap(32, 32).isNull(),
        "theme_images": sorted(p.name for p in ASSETS.glob("*.svg")),
        "certificates": bool(certifi.contents()),
        "solver_scripts": _solver_scripts(),
        "missing_modules": _missing_modules(),
        "stdlib": stdlib_modules(),
        "crash_reports": _can_report_crashes(),
    }


def run() -> int:
    print(json.dumps(collect(), indent=2))
    return 0
