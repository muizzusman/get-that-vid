"""User settings: a typed dataclass, loaded leniently and saved atomically.

Rules (sweep_01.md M1.1, fixes audit finding F17):

* A missing file means defaults, silently.
* A corrupt file (bad JSON, not an object) means defaults **with a warning**,
  and the broken file is kept as ``settings.json.corrupt-<timestamp>`` so
  nothing the user had is destroyed.
* A field with a wrong type or out-of-range value falls back to its default
  (with a warning); the other fields still load.
* Keys this version doesn't know (e.g. written by a newer version) are kept
  and written back unchanged.
* Saving writes a temp file in the same folder, flushes it to disk, then
  swaps it in with an atomic rename. A crash mid-save leaves the old file
  intact. Errors are logged and reported, never swallowed silently.
* ``schema_version`` plus a chain of migration functions moves old files
  forward.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import tempfile
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from getthatvid.paths import default_download_dir

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1


class Theme(StrEnum):
    SYSTEM = "system"
    DARK = "dark"
    LIGHT = "light"


class CollisionPolicy(StrEnum):
    """What to do when the output file already exists (used in M1.7)."""

    RENAME = "rename"  # add " (2)", " (3)", ...
    SKIP = "skip"
    OVERWRITE = "overwrite"


class CookieSource(StrEnum):
    NONE = "none"
    FIREFOX = "firefox"
    CHROME = "chrome"
    EDGE = "edge"
    BRAVE = "brave"
    FILE = "file"  # a cookies.txt file, see Settings.cookies_file


class UpdateMode(StrEnum):
    AUTO = "auto"
    NOTIFY = "notify"
    OFF = "off"


class UpdateChannel(StrEnum):
    STABLE = "stable"
    PRERELEASE = "prerelease"


class EngineChannel(StrEnum):
    """Which yt-dlp versions to use (M7.1)."""

    STABLE = "stable"
    NIGHTLY = "nightly"


class LogLevel(StrEnum):
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"


# Inclusive ranges for numeric settings. Every int/float field needs an entry.
PARALLEL_RANGE = (1, 5)
PLAYLIST_DELAY_RANGE = (0.0, 60.0)
NUMERIC_RANGES: dict[str, tuple[float, float]] = {
    "parallel_downloads": PARALLEL_RANGE,
    "playlist_delay_min_s": PLAYLIST_DELAY_RANGE,
    "playlist_delay_max_s": PLAYLIST_DELAY_RANGE,
}


@dataclass
class Settings:
    # Downloads
    download_folder: str = ""  # "" = follow the Windows Downloads folder (D26)
    filename_template: str = "%(title)s [%(id)s]"  # yt-dlp template, no extension (D11)
    collision_policy: CollisionPolicy = CollisionPolicy.RENAME
    parallel_downloads: int = 2
    playlist_delay_enabled: bool = True  # D23
    playlist_delay_min_s: float = 2.0
    playlist_delay_max_s: float = 5.0

    # Appearance and behaviour
    theme: Theme = Theme.SYSTEM
    clipboard_watch: bool = False  # offered in the first-run wizard (M3.7)
    close_to_tray: bool = True
    notifications: bool = True

    # Network
    cookies_source: CookieSource = CookieSource.NONE
    cookies_file: str = ""

    # Privacy: None means "not asked yet" (first-run wizard asks), D16/D22
    crash_reports: bool | None = None

    # Updates (D6)
    ytdlp_auto_update: bool = True
    ytdlp_channel: EngineChannel = EngineChannel.STABLE
    app_update_mode: UpdateMode = UpdateMode.NOTIFY
    update_channel: UpdateChannel = UpdateChannel.STABLE

    # Advanced
    log_level: LogLevel = LogLevel.INFO
    binaries_dir: str = ""  # folder with ffmpeg/ffprobe/deno that wins over bundled ones

    # Keys from the file that this version doesn't know; written back as-is.
    extra: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    def download_dir(self) -> Path:
        """The folder downloads go to, resolving "" to the Downloads folder."""
        return Path(self.download_folder) if self.download_folder else default_download_dir()

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready dict: unknown keys first, then known fields, then version."""
        known = asdict(self)
        known.pop("extra")
        known = {k: (v.value if isinstance(v, StrEnum) else v) for k, v in known.items()}
        return {**self.extra, **known, "schema_version": SCHEMA_VERSION}


_FIELD_NAMES = frozenset(f.name for f in fields(Settings)) - {"extra"}
_DEFAULTS = Settings()


# --------------------------------------------------------------------------- #
#  Migrations
# --------------------------------------------------------------------------- #

# MIGRATIONS[n] turns a version-n dict into a version-(n+1) dict. A file with
# no schema_version is treated as version 1 (the first released format).
MIGRATIONS: dict[int, Callable[[dict[str, Any]], dict[str, Any]]] = {}


def migrate(data: dict[str, Any]) -> dict[str, Any]:
    version = data.get("schema_version", 1)
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        log.warning("Settings file has an invalid schema_version %r; treating it as 1", version)
        version = 1
    if version > SCHEMA_VERSION:
        log.warning(
            "Settings file is from a newer version (schema %d > %d); "
            "loading the settings this version understands",
            version,
            SCHEMA_VERSION,
        )
        return data
    while version < SCHEMA_VERSION:
        data = MIGRATIONS[version](dict(data))
        version += 1
    return data


# --------------------------------------------------------------------------- #
#  Validation
# --------------------------------------------------------------------------- #


def _coerce(name: str, value: Any) -> Any:
    """Return ``value`` converted to the field's type, or raise ValueError."""
    default = getattr(_DEFAULTS, name)

    if isinstance(default, StrEnum):
        return type(default)(value)  # ValueError if not a valid member
    if name == "crash_reports":
        if value is None or isinstance(value, bool):
            return value
        raise ValueError("expected true, false or null")
    if isinstance(default, bool):
        if isinstance(value, bool):
            return value
        raise ValueError("expected true or false")
    if isinstance(default, int | float):
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ValueError("expected a number")
        if isinstance(default, int) and not isinstance(value, int):
            raise ValueError("expected a whole number")
        low, high = NUMERIC_RANGES[name]
        if not low <= value <= high:
            raise ValueError(f"must be between {low:g} and {high:g}")
        return type(default)(value)
    if isinstance(default, str):
        if isinstance(value, str):
            return value
        raise ValueError("expected text")
    raise ValueError(f"no validator for {name}")  # pragma: no cover - programming error


def from_dict(data: dict[str, Any]) -> Settings:
    """Build Settings from a (migrated) dict, keeping valid fields and unknown keys."""
    known: dict[str, Any] = {}
    extra: dict[str, Any] = {}
    for key, value in data.items():
        if key == "schema_version":
            continue
        if key not in _FIELD_NAMES:
            extra[key] = value
            continue
        try:
            known[key] = _coerce(key, value)
        except ValueError as exc:
            log.warning(
                "Ignoring invalid setting %s=%r (%s); using the default %r",
                key,
                value,
                exc,
                getattr(_DEFAULTS, key),
            )

    settings = Settings(**known, extra=extra)
    if settings.playlist_delay_min_s > settings.playlist_delay_max_s:
        log.warning("playlist_delay_min_s is larger than playlist_delay_max_s; swapping them")
        settings.playlist_delay_min_s, settings.playlist_delay_max_s = (
            settings.playlist_delay_max_s,
            settings.playlist_delay_min_s,
        )
    return settings


# --------------------------------------------------------------------------- #
#  Load / save
# --------------------------------------------------------------------------- #


def _quarantine(path: Path) -> None:
    """Keep a corrupt settings file under a new name instead of losing it."""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = path.with_name(f"{path.name}.corrupt-{stamp}")
    try:
        path.replace(backup)
        log.warning("Kept the unreadable settings file as %s", backup)
    except OSError:
        log.warning("Could not keep the unreadable settings file %s", path, exc_info=True)


def load_settings(path: Path) -> Settings:
    """Load settings from ``path``; never raises for a bad or missing file."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return Settings()
    except OSError:
        log.warning("Could not read settings from %s; using defaults", path, exc_info=True)
        return Settings()

    try:
        data = json.loads(text)
        if not isinstance(data, dict):
            raise ValueError(f"expected a JSON object, got {type(data).__name__}")
    except ValueError as exc:  # json.JSONDecodeError is a ValueError
        log.warning("Settings file %s is corrupt (%s); using defaults", path, exc)
        _quarantine(path)
        return Settings()

    return from_dict(migrate(data))


def save_settings(settings: Settings, path: Path) -> bool:
    """Atomically write ``settings`` to ``path``. Returns False (and logs) on failure."""
    tmp_name: str | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(settings.to_dict(), indent=2, ensure_ascii=False) + "\n"
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.stem}-",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_name = tmp.name
            tmp.write(payload)
            tmp.flush()
            os.fsync(tmp.fileno())
        Path(tmp_name).replace(path)
        tmp_name = None
        return True
    except (OSError, TypeError, ValueError):
        log.error("Could not save settings to %s", path, exc_info=True)
        return False
    finally:
        if tmp_name is not None:
            with contextlib.suppress(OSError):
                Path(tmp_name).unlink()
