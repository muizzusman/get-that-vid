"""``getthatvid --diagnose``: print versions and paths for bug reports.

No Qt imports: this must work even when the GUI can't start. The installed exe
prints to the console it was started from (console.py); with none, for example
from a shortcut, the report goes to ``logs\\diagnose.txt`` instead.
"""

from __future__ import annotations

import io
import platform
import sys
from importlib import metadata
from typing import TextIO

from getthatvid import APP_NAME, __version__
from getthatvid.config import load_settings
from getthatvid.core import ytdlp_runtime
from getthatvid.core.binaries import Binaries, find_binaries
from getthatvid.paths import app_paths


def _package_version(name: str) -> str:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return "not installed"


def collect(binaries: Binaries | None = None) -> tuple[list[tuple[str, str]], list[str]]:
    """Return (rows of label/value, problems)."""
    paths = app_paths()
    settings = load_settings(paths.settings_file)
    if binaries is None:
        binaries = find_binaries(settings.binaries_dir or None)

    engine = ytdlp_runtime.active()
    source = f"[updated]  {engine.folder}" if engine.updated else "[came with the app]"
    rows = [
        (APP_NAME, __version__),
        ("Python", f"{platform.python_version()} ({sys.executable})"),
        ("Windows", platform.platform()),
        ("yt-dlp", f"{engine.version}  {source}"),
        ("yt-dlp-ejs", engine.ejs),
        ("PySide6", _package_version("PySide6-Essentials")),
        ("App folder", str(paths.root)),
        ("Download folder", str(settings.download_dir())),
    ]
    for tool, binary in zip(("ffmpeg", "ffprobe", "deno"), binaries, strict=True):
        if binary is None:
            rows.append((tool, "NOT FOUND"))
        else:
            version = binary.version or "unknown version"
            rows.append((tool, f"{version}  [{binary.source}]  {binary.path}"))
    return rows, binaries.problems()


def run(out: TextIO | None = None) -> int:
    """Print the report. Returns 0 if everything needed was found, else 1."""
    out = out or sys.stdout
    if out is None:  # the windowed exe, started without a console
        target = app_paths().ensure().logs_dir / "diagnose.txt"
        with target.open("w", encoding="utf-8") as file:
            return _report(file)
    if isinstance(out, io.TextIOWrapper):
        out.reconfigure(errors="replace")  # a redirect may not know every letter in a path
    return _report(out)


def _report(out: TextIO) -> int:
    rows, problems = collect()
    width = max(len(label) for label, _ in rows)
    for label, value in rows:
        print(f"{label:<{width}}  {value}", file=out)
    if problems:
        print("\nProblems:", file=out)
        for problem in problems:
            print(f"  - {problem}", file=out)
        return 1
    print("\nAll required programs found.", file=out)
    return 0
