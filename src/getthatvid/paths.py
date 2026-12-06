"""Where the app keeps its files.

Everything lives under one per-user folder, ``%LOCALAPPDATA%\\GetThatVid``::

    settings.json      user settings (see config.py)
    getthatvid.db      queue + history (M2.1)
    logs\\              rotating log files (M5.1)
    runtime\\           self-updated yt-dlp (M7.1)

Nothing is ever written next to the executable: under ``Program Files`` that
folder isn't writable (audit finding F17).

Set the ``GETTHATVID_HOME`` environment variable to use a different root,
e.g. for tests or to keep a development profile separate.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path

import platformdirs

from getthatvid import APP_ID

log = logging.getLogger(__name__)

HOME_ENV_VAR = "GETTHATVID_HOME"


@dataclass(frozen=True)
class AppPaths:
    """The app's folders and files, all under ``root``."""

    root: Path

    @property
    def settings_file(self) -> Path:
        return self.root / "settings.json"

    @property
    def db_file(self) -> Path:
        return self.root / "getthatvid.db"

    @property
    def logs_dir(self) -> Path:
        return self.root / "logs"

    @property
    def runtime_dir(self) -> Path:
        return self.root / "runtime"

    def ensure(self) -> AppPaths:
        """Create the folders if they don't exist yet. Returns ``self``."""
        for folder in (self.root, self.logs_dir, self.runtime_dir):
            folder.mkdir(parents=True, exist_ok=True)
        return self


def app_paths(root: Path | str | None = None) -> AppPaths:
    """The app's folders: ``root`` if given, else ``GETTHATVID_HOME``, else
    ``%LOCALAPPDATA%\\GetThatVid``. Folders are not created; call ``ensure()``."""
    if root is None:
        root = os.environ.get(HOME_ENV_VAR) or platformdirs.user_data_dir(
            APP_ID, appauthor=False, roaming=False
        )
    return AppPaths(Path(root).expanduser().resolve())


def default_download_dir() -> Path:
    """The user's Downloads folder.

    On Windows platformdirs asks the shell (``SHGetKnownFolderPath`` with
    ``FOLDERID_Downloads``), so a Downloads folder the user moved to another
    drive is found correctly. ``~\\Downloads`` is only a last resort.
    """
    try:
        found = platformdirs.user_downloads_dir()
        if found:
            return Path(found)
    except Exception:  # shell lookups can fail on unusual setups
        log.warning("Could not look up the Downloads folder; using ~/Downloads", exc_info=True)
    return Path.home() / "Downloads"
