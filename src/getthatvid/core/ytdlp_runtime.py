"""Which yt-dlp this process uses: an updated copy, or the one built into the app (M7.1).

services/ytdlp_updater.py puts newer versions in the app's data folder::

    runtime\\yt-dlp\\state.json          what to use, see ``State``
    runtime\\yt-dlp\\2026.12.12\\         yt_dlp, the yt_dlp_ejs it needs, installed.json

``activate()`` puts the chosen folder first on ``sys.path``, before anything
imports yt-dlp. Every process does this for itself: the app, each worker and
``--diagnose``. A copy that is damaged, older than the built-in one, or not yet
checked with this version of the app is passed over: first for the version
before it, then for the built-in one. So a bad update can't stop the app or a
download.

The app itself can switch while it runs: ``activate()`` then waits until nothing
is using yt-dlp and drops the loaded modules. That is why every use in the
app's process is wrapped in ``in_use()``, and why modules the app loads must
import yt_dlp inside functions, never at the top.

No Qt here.
"""

from __future__ import annotations

import contextlib
import importlib
import json
import logging
import os
import re
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field, fields
from importlib import metadata
from pathlib import Path
from typing import Any

from getthatvid import __version__
from getthatvid.paths import app_paths

log = logging.getLogger(__name__)

MANIFEST = "installed.json"  # written last, so a folder without it is unfinished
PACKAGES = ("yt_dlp", "yt_dlp_ejs")
# yt-dlp changes these when it loads, and a second copy can't change them again:
# urllib3 then fails on every request, and yt-dlp falls back to a lesser client.
# So each copy gets its own.
_PATCHED_PACKAGES = ("requests", "urllib3", "websockets")
# Our modules that import yt_dlp at the top. Only workers load them; if that
# changes, a switch has to drop them too.
_BOUND_MODULES = ("getthatvid.core.postprocess", "getthatvid.core.subtitles")

# --- versions ------------------------------------------------------------------------

_VERSION_RE = re.compile(r"(\d+(?:\.\d+)*)(?:\.dev(\d+))?")


def version_key(version: str) -> tuple[Any, ...]:
    """Sorts versions: ``2026.12.12`` < ``2026.12.12.232840.dev0`` (a nightly) <
    ``2026.12.13``. Raises ValueError for anything else."""
    match = _VERSION_RE.fullmatch(version)
    if match is None:
        raise ValueError(f"Not a yt-dlp version: {version!r}")
    numbers = [int(n) for n in match[1].split(".")]
    while numbers and numbers[-1] == 0:
        numbers.pop()
    return (tuple(numbers), match[2] is None, int(match[2] or 0))


def is_nightly(version: str) -> bool:
    return ".dev" in version


# --- what is installed -----------------------------------------------------------------


def engine_root() -> Path:
    return app_paths().runtime_dir / "yt-dlp"


@dataclass
class State:
    current: str | None = None
    previous: str | None = None  # used when the current one is damaged, and to go back to
    checked_at: float = 0.0  # when PyPI last answered
    checked_channel: str = ""
    app: str = ""  # the app version that did that check
    skipped: dict[str, str] = field(default_factory=dict)  # version -> why it isn't used


def _retry_locked[T](action: Any, tries: int = 10) -> T:
    """Another process may have the file open for a moment (Windows)."""
    for attempt in range(tries):
        try:
            return action()
        except PermissionError:
            if attempt == tries - 1:
                raise
            time.sleep(0.05)
    raise AssertionError  # pragma: no cover


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(_retry_locked(lambda: path.read_text("utf-8")))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        log.warning("Couldn't read %s: %s", path, exc)
        return {}
    return data if isinstance(data, dict) else {}


def _version_or_none(value: Any) -> str | None:
    """Versions become folder names, so nothing else may get through."""
    return value if isinstance(value, str) and _VERSION_RE.fullmatch(value) else None


def load_state(root: Path) -> State:
    data = _read_json(root / "state.json")
    state = State()
    for f in fields(State):
        value = data.get(f.name)
        if f.name in ("current", "previous"):
            setattr(state, f.name, _version_or_none(value))
        elif f.name == "checked_at":
            if isinstance(value, int | float) and not isinstance(value, bool):
                state.checked_at = float(value)
        elif isinstance(value, type(getattr(state, f.name))):
            setattr(state, f.name, value)
    return state


def write_json(path: Path, data: dict[str, Any]) -> None:
    """Atomic: a reader sees the old file or the new one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        _retry_locked(lambda: temp.replace(path))
    finally:
        with contextlib.suppress(OSError):
            temp.unlink(missing_ok=True)


def save_state(root: Path, state: State) -> None:
    write_json(root / "state.json", asdict(state))


def _sizes(folder: Path) -> dict[str, int]:
    """Every file under *folder* with its size. ``scandir`` gives both at once,
    which matters: this runs at the start of every download."""
    found: dict[str, int] = {}
    pending = [(str(folder), "")]
    while pending:
        path, prefix = pending.pop()
        with os.scandir(path) as entries:
            for entry in entries:
                if entry.is_dir():
                    if entry.name != "__pycache__":
                        pending.append((entry.path, f"{prefix}{entry.name}/"))
                else:
                    found[prefix + entry.name] = entry.stat().st_size
    return found


def write_manifest(folder: Path, version: str, ejs: str) -> None:
    """Everything is unpacked. Not usable yet: ``mark_checked()`` comes after the check."""
    files = _sizes(folder)
    files.pop(MANIFEST, None)
    write_json(folder / MANIFEST, {"version": version, "ejs": ejs, "app": "", "files": files})


def mark_checked(folder: Path) -> None:
    """It works with this version of the app."""
    write_json(folder / MANIFEST, _read_json(folder / MANIFEST) | {"app": __version__})


def damage(folder: Path) -> str | None:
    """What is wrong with the files in *folder*, or None."""
    manifest = _read_json(folder / MANIFEST)
    if not manifest:
        return "it isn't completely installed"
    expected = manifest.get("files")
    if not isinstance(expected, dict) or not expected:
        return "its list of files is damaged"
    try:
        found = _sizes(folder)
    except OSError as exc:
        return str(exc)
    if bad := [name for name, size in expected.items() if found.get(name) != size]:
        return f"{len(bad)} files are missing or changed, such as {bad[0]}"
    return None


def problem_with(folder: Path) -> str | None:
    """Why the copy in *folder* can't be used, or None."""
    if problem := damage(folder):
        return problem
    if _read_json(folder / MANIFEST).get("app") != __version__:
        return "it hasn't been checked with this version of the app"
    return None


# --- which one is in use ------------------------------------------------------------------


@dataclass(frozen=True)
class Engine:
    version: str
    ejs: str
    folder: Path | None = None  # None: the one built into the app

    @property
    def updated(self) -> bool:
        return self.folder is not None


def _package_version(name: str) -> str:
    """The version that came with the app, whatever is first on ``sys.path`` now."""
    root = str(_folder) if _folder is not None else None
    for dist in metadata.distributions(name=name, path=[p for p in sys.path if p != root]):
        return dist.version
    return "not installed"


_folder: Path | None = None
_active: Engine | None = None
_idle = threading.Condition()  # held during a switch, and to count the users
_users = 0


def built_in() -> Engine:
    return Engine(_package_version("yt-dlp"), _package_version("yt-dlp-ejs"))


def active() -> Engine:
    """What this process uses."""
    global _active
    with _idle:
        if _active is None:
            _active = built_in()
        return _active


@contextlib.contextmanager
def in_use() -> Iterator[None]:
    """Around any use of yt-dlp in the app's process: no switch happens meanwhile."""
    global _users
    with _idle:
        _users += 1
    try:
        yield
    finally:
        with _idle:
            _users -= 1
            _idle.notify_all()


def _forget_modules() -> None:
    if not any(name.partition(".")[0] in PACKAGES for name in sys.modules):
        return
    ours = {*PACKAGES, *_PATCHED_PACKAGES, "yt_dlp_plugins"}
    for name in list(sys.modules):
        if name.partition(".")[0] in ours or name in _BOUND_MODULES:
            del sys.modules[name]
    # yt-dlp's plugin finders stay behind otherwise, tied to the old copy
    sys.meta_path[:] = [
        finder
        for finder in sys.meta_path
        if type(finder).__module__.partition(".")[0] not in PACKAGES
    ]
    importlib.invalidate_caches()


def _use(folder: Path | None) -> None:
    """Make ``import yt_dlp`` load the copy in *folder* (None: the built-in one)."""
    global _folder, _active
    if _folder is not None:
        sys.path[:] = [p for p in sys.path if p != str(_folder)]
    if folder is not None:
        sys.path.insert(0, str(folder))
        # The built app doesn't cache compiled code, which would make every
        # download start slower. Only yt-dlp is loaded from source there.
        sys.dont_write_bytecode = False
    _folder, _active = folder, None
    _forget_modules()


def load(folder: Path) -> Engine:
    """Use the copy in *folder* and import it, or raise and leave the built-in one."""
    global _active
    try:
        _use(folder)
        for name in PACKAGES:
            module = importlib.import_module(name)
            if not Path(module.__file__ or "").is_relative_to(folder):
                raise ImportError(f"{name} was loaded from {module.__file__}, not {folder}")
        manifest = _read_json(folder / MANIFEST)
        from yt_dlp.version import __version__ as found

        _active = Engine(manifest.get("version") or found, manifest.get("ejs") or "?", folder)
        return _active
    except BaseException:
        _use(None)
        raise


def activate(root: Path | None = None, cancel: threading.Event | None = None) -> Engine:
    """Use the newest good copy. In a running app this waits until yt-dlp is
    idle; with *cancel* set it gives up and changes nothing. Never raises for a
    bad copy."""
    root = engine_root() if root is None else root
    with _idle:
        while _users:
            if cancel is not None and cancel.is_set():
                return active()
            _idle.wait(0.2)
        try:
            return _activate(root)
        except Exception:  # updates must never stop the app from starting
            log.exception("Couldn't look for an updated yt-dlp; using the built-in one")
            if _folder is not None:
                _use(None)
            return active()


def _activate(root: Path) -> Engine:
    state = load_state(root)
    own = version_key(built_in().version)
    for version in (state.current, state.previous):
        if version is None or version_key(version) <= own:
            continue
        folder = root / version
        if folder == _folder:
            return active()
        if problem := problem_with(folder):
            log.warning("Not using yt-dlp %s: %s", version, problem)
            continue
        try:
            return load(folder)
        except Exception as exc:
            log.warning("Not using yt-dlp %s: it doesn't load (%r)", version, exc)
    if _folder is not None:
        _use(None)
    return active()
