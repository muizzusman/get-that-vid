"""Find the external programs the app needs: ffmpeg, ffprobe and Deno.

Lookup order for each program (sweep_01.md M1.2, fixes audit finding F01):

1. **Override folder**: the ``binaries_dir`` setting (Advanced), if set.
2. **Bundled folder**: ``bin\\`` next to the frozen exe; in a source checkout,
   ``packaging\\bin\\`` (filled by the packaging script in M6.2).
3. **PATH**.

The override comes first because it is an explicit choice by the user or
developer. ffprobe is taken from ffmpeg's folder when it is there, because
yt-dlp, given an ffmpeg path, looks for ffprobe beside it.

The result is always passed to yt-dlp explicitly (``ytdlp_options()``):
yt-dlp's own lookup only checks PATH, so without this a bundled ffmpeg or
Deno would be silently ignored.

This module has no Qt imports.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

# yt-dlp refuses older Deno versions for YouTube's JavaScript challenges
# (yt_dlp.utils._jsruntime.DenoJsRuntime.MIN_SUPPORTED_VERSION).
DENO_MIN_VERSION = (2, 3, 0)

VERSION_TIMEOUT_S = 10


class Tool(StrEnum):
    FFMPEG = "ffmpeg"
    FFPROBE = "ffprobe"
    DENO = "deno"

    @property
    def exe_name(self) -> str:
        return f"{self.value}.exe" if sys.platform == "win32" else self.value


class Source(StrEnum):
    OVERRIDE = "override"
    BUNDLED = "bundled"
    PATH = "PATH"


@dataclass(frozen=True)
class Binary:
    tool: Tool
    path: Path
    source: Source
    version: str | None = None  # None = not probed, or the program didn't answer

    @property
    def version_tuple(self) -> tuple[int, ...] | None:
        if not self.version:
            return None
        match = re.match(r"(\d+(?:\.\d+)*)", self.version)
        return tuple(int(p) for p in match.group(1).split(".")) if match else None

    @property
    def problem(self) -> str | None:
        """Why this binary can't be used, or None if it's fine."""
        if self.tool is Tool.DENO:
            vt = self.version_tuple
            if vt is not None and vt < DENO_MIN_VERSION:
                need = ".".join(map(str, DENO_MIN_VERSION))
                return f"Deno {self.version} is too old; yt-dlp needs {need} or newer"
        return None


@dataclass(frozen=True)
class Binaries:
    ffmpeg: Binary | None
    ffprobe: Binary | None
    deno: Binary | None

    def __iter__(self):
        return iter((self.ffmpeg, self.ffprobe, self.deno))

    def get(self, tool: Tool) -> Binary | None:
        return {Tool.FFMPEG: self.ffmpeg, Tool.FFPROBE: self.ffprobe, Tool.DENO: self.deno}[tool]

    def missing(self) -> list[Tool]:
        return [tool for tool in Tool if self.get(tool) is None]

    def problems(self) -> list[str]:
        """Human-readable reasons the app can't work fully; empty means all good."""
        found = [f"{tool.value} was not found" for tool in self.missing()]
        return found + [b.problem for b in self if b is not None and b.problem]

    def ytdlp_options(self) -> dict[str, Any]:
        """Options that point yt-dlp at exactly these programs."""
        opts: dict[str, Any] = {}
        if self.ffmpeg is not None:
            opts["ffmpeg_location"] = str(self.ffmpeg.path)
        if self.deno is not None and self.deno.problem is None:
            opts["js_runtimes"] = {"deno": {"path": str(self.deno.path)}}
        return opts


# --------------------------------------------------------------------------- #
#  Folders
# --------------------------------------------------------------------------- #


def bundled_bin_dir() -> Path:
    """Where the installer puts the programs (``bin\\`` beside the exe), or
    ``packaging\\bin\\`` when running from a source checkout."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "bin"
    # src/getthatvid/core/binaries.py -> repo root is three levels above the package
    return Path(__file__).resolve().parents[3] / "packaging" / "bin"


def _candidates(override_dir: Path | None, bundled_dir: Path | None) -> list[tuple[Path, Source]]:
    folders: list[tuple[Path, Source]] = []
    if override_dir is not None:
        folders.append((override_dir, Source.OVERRIDE))
    if bundled_dir is not None:
        folders.append((bundled_dir, Source.BUNDLED))
    return folders


def _find_in_folder(tool: Tool, folder: Path) -> Path | None:
    exe = folder / tool.exe_name
    return exe if exe.is_file() else None


def _find(
    tool: Tool,
    folders: Sequence[tuple[Path, Source]],
    path_env: str | None,
) -> tuple[Path, Source] | None:
    for folder, source in folders:
        if found := _find_in_folder(tool, folder):
            return found, source
    if on_path := shutil.which(tool.value, path=path_env):
        return Path(on_path), Source.PATH
    return None


# --------------------------------------------------------------------------- #
#  Versions
# --------------------------------------------------------------------------- #

_VERSION_PATTERNS = {
    Tool.FFMPEG: re.compile(r"^ffmpeg version (\S+)", re.MULTILINE),
    Tool.FFPROBE: re.compile(r"^ffprobe version (\S+)", re.MULTILINE),
    Tool.DENO: re.compile(r"^deno (\S+)", re.MULTILINE),
}
_VERSION_ARGS = {Tool.FFMPEG: "-version", Tool.FFPROBE: "-version", Tool.DENO: "--version"}


def parse_version(tool: Tool, output: str) -> str | None:
    match = _VERSION_PATTERNS[tool].search(output)
    return match.group(1) if match else None


def _run_version(exe: Path, arg: str) -> str:
    result = subprocess.run(
        [str(exe), arg],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=VERSION_TIMEOUT_S,
        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        check=False,
    )
    return result.stdout or result.stderr


VersionRunner = Callable[[Path, str], str]


def probe_version(tool: Tool, exe: Path, runner: VersionRunner = _run_version) -> str | None:
    try:
        return parse_version(tool, runner(exe, _VERSION_ARGS[tool]))
    except (OSError, subprocess.SubprocessError):
        log.warning("Could not get the version of %s", exe, exc_info=True)
        return None


# --------------------------------------------------------------------------- #
#  Public entry point
# --------------------------------------------------------------------------- #


def find_binaries(
    override_dir: Path | str | None = None,
    bundled_dir: Path | None = None,
    *,
    path_env: str | None = None,
    probe_versions: bool = True,
    runner: VersionRunner = _run_version,
) -> Binaries:
    """Locate ffmpeg, ffprobe and Deno.

    ``bundled_dir`` defaults to ``bundled_bin_dir()``; ``path_env`` defaults to
    the ``PATH`` environment variable. Set ``probe_versions=False`` to skip
    running the programs (fast, for tests or a quick existence check).
    """
    override = Path(override_dir) if override_dir else None
    bundled = bundled_dir if bundled_dir is not None else bundled_bin_dir()
    path_env = path_env if path_env is not None else os.environ.get("PATH", "")
    folders = _candidates(override, bundled)

    def make(tool: Tool, hit: tuple[Path, Source] | None) -> Binary | None:
        if hit is None:
            return None
        path, source = hit
        version = probe_version(tool, path, runner) if probe_versions else None
        return Binary(tool, path, source, version)

    ffmpeg_hit = _find(Tool.FFMPEG, folders, path_env)
    # Prefer the ffprobe that sits next to the chosen ffmpeg (yt-dlp looks there).
    ffprobe_hit = None
    if ffmpeg_hit is not None and (beside := _find_in_folder(Tool.FFPROBE, ffmpeg_hit[0].parent)):
        ffprobe_hit = (beside, ffmpeg_hit[1])
    if ffprobe_hit is None:
        ffprobe_hit = _find(Tool.FFPROBE, folders, path_env)

    binaries = Binaries(
        ffmpeg=make(Tool.FFMPEG, ffmpeg_hit),
        ffprobe=make(Tool.FFPROBE, ffprobe_hit),
        deno=make(Tool.DENO, _find(Tool.DENO, folders, path_env)),
    )
    for problem in binaries.problems():
        log.warning(problem)
    return binaries
