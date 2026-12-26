"""Downloads newer versions of yt-dlp (M7.1).

``Updater.update()`` asks PyPI for the newest yt-dlp in the chosen channel (its
nightly builds are pre-releases there), downloads the wheel and the exact
yt-dlp-ejs that version asks for, compares their SHA-256 with PyPI's, and
unpacks both into ``runtime\\yt-dlp\\<version>``. It is only used after
core/ytdlp_check.py has passed in a separate process, started the same way as a
download worker. Until then nothing changes, so any failure leaves the app with
what it had.

A version that fails the check, or that the user went back from, is remembered
and not tried again until "Check now", a newer yt-dlp or a newer app.

Runs on a background thread. No Qt here.
"""

from __future__ import annotations

import functools
import hashlib
import io
import json
import logging
import re
import shutil
import ssl
import sys
import threading
import time
import urllib.request
import zipfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from getthatvid import APP_ID, __version__
from getthatvid.config import EngineChannel
from getthatvid.core import worker_client, ytdlp_runtime
from getthatvid.core.ytdlp_runtime import is_nightly, version_key

log = logging.getLogger(__name__)

PYPI = "https://pypi.org/simple/"
CHECK_EVERY_S = 24 * 60 * 60
TIMEOUT_S = 30  # for each network wait
HEALTH_TIMEOUT_S = 180  # a slow PC with a busy virus scanner
MAX_DOWNLOAD = 64 * 1024 * 1024  # yt-dlp's wheel is about 3 MB
MAX_UNPACKED = 256 * 1024 * 1024


class Cancelled(Exception):
    pass


class HealthTimeout(Exception):
    """The check didn't finish. That says nothing about the version."""


# --- PyPI ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Wheel:
    version: str
    url: str
    sha256: str


_WHEEL_RE = re.compile(r"[\w.]+-(?P<version>[^-]+)-py3-none-any\.whl")


def _python_fits(requires: str | None) -> bool:
    """Only ``>=`` matters: it's how yt-dlp drops old Pythons. The health check
    catches anything else."""
    for minimum in re.findall(r">=\s*(\d+(?:\.\d+)*)", requires or ""):
        if sys.version_info[:3] < tuple(int(n) for n in minimum.split(".")):
            return False
    return True


def wheels(index: dict[str, Any]) -> list[Wheel]:
    """The usable wheels in a PyPI index page (its JSON form), oldest first."""
    found = []
    for file in index.get("files", []):
        match = _WHEEL_RE.fullmatch(file.get("filename", ""))
        sha256 = (file.get("hashes") or {}).get("sha256")
        if not match or not sha256 or file.get("yanked"):
            continue
        if not _python_fits(file.get("requires-python")):
            continue
        try:
            version_key(match["version"])
        except ValueError:
            continue
        found.append(Wheel(match["version"], file["url"], sha256))
    return sorted(found, key=lambda w: version_key(w.version))


def newest(found: Iterable[Wheel], channel: EngineChannel) -> Wheel | None:
    usable = [w for w in found if channel is EngineChannel.NIGHTLY or not is_nightly(w.version)]
    return usable[-1] if usable else None


@functools.cache
def _tls() -> ssl.SSLContext:
    """Windows' certificates (a company's own may be there) plus certifi's: a
    new PC has few, since Windows only fetches the others for its own programs."""
    import certifi

    context = ssl.create_default_context()
    context.load_verify_locations(certifi.where())
    return context


# --- unpacking ------------------------------------------------------------------------


def _wanted(name: str) -> bool:
    top, _, rest = name.partition("/")
    if not rest or name.endswith("/"):
        return False
    if "\\" in name or ":" in name or ".." in name.split("/"):
        raise ValueError(f"Unsafe name in the download: {name!r}")
    return top in ytdlp_runtime.PACKAGES or top.endswith(".dist-info")


def unpack(wheel: bytes, folder: Path) -> None:
    with zipfile.ZipFile(io.BytesIO(wheel)) as archive:
        members = [m for m in archive.infolist() if _wanted(m.filename)]
        if sum(m.file_size for m in members) > MAX_UNPACKED:
            raise ValueError("The download is far larger than expected")
        for member in members:
            target = folder / member.filename
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(archive.read(member))


def pinned_ejs(wheel: bytes) -> str | None:
    """The yt-dlp-ejs version this yt-dlp needs. It refuses any other."""
    with zipfile.ZipFile(io.BytesIO(wheel)) as archive:
        for name in archive.namelist():
            if re.fullmatch(r"[^/]+\.dist-info/METADATA", name):
                text = archive.read(name).decode("utf-8", errors="replace")
                match = re.search(r"^Requires-Dist: yt-dlp-ejs\s*==\s*([\w.]+)", text, re.MULTILINE)
                return match[1] if match else None
    return None


# --- the health check -------------------------------------------------------------------


def health_check(folder: Path, cancel: threading.Event) -> str | None:
    """Run core/ytdlp_check.py on *folder* in its own process. Returns what is
    wrong, or None."""
    command = worker_client.app_command("--check-ytdlp", str(folder))
    answer: dict[str, Any] | None = None
    timed_out = threading.Event()
    done = threading.Event()
    with worker_client.WorkerProcess(folder, command) as process:

        def watch() -> None:
            deadline = time.monotonic() + HEALTH_TIMEOUT_S
            while not done.wait(0.2):
                if time.monotonic() > deadline:
                    timed_out.set()
                if timed_out.is_set() or cancel.is_set():
                    process.kill()
                    return

        watcher = threading.Thread(target=watch, name="ytdlp-check", daemon=True)
        watcher.start()
        try:
            for event in process.events():
                if event["event"] == "checked":
                    answer = event
            code = process.wait()
        finally:
            done.set()
            watcher.join()
    if answer is not None:
        return None if answer.get("ok") else str(answer.get("error") or "unknown problem")
    if cancel.is_set():
        raise Cancelled
    if timed_out.is_set():
        raise HealthTimeout(f"The check took longer than {HEALTH_TIMEOUT_S} seconds")
    tail = " | ".join(process.stderr_tail[-3:])
    return f"the check stopped with code {code}: {tail}"


# --- updating ---------------------------------------------------------------------------


class Outcome(StrEnum):
    UPDATED = "updated"  # a different version will be used from now on
    CURRENT = "current"  # nothing newer
    REJECTED = "rejected"  # there is a newer one, but it doesn't work with this app
    FAILED = "failed"  # couldn't check or download
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class Result:
    outcome: Outcome
    version: str = ""  # the version this is about
    detail: str = ""  # for the log


HealthCheck = Callable[[Path, threading.Event], str | None]


class Updater:
    def __init__(
        self,
        root: Path,
        *,
        index_url: str = PYPI,
        check: HealthCheck = health_check,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.root = root
        self.index_url = index_url
        self._check = check
        self._clock = clock
        self._one_at_a_time = threading.Lock()
        self._tidied = False

    # --- when ---

    def due(self, channel: EngineChannel) -> bool:
        """At most once a day, and right after the app or the channel changed."""
        state = ytdlp_runtime.load_state(self.root)
        if state.app != __version__ or state.checked_channel != channel:
            return True
        age = self._clock() - state.checked_at
        return not 0 <= age < CHECK_EVERY_S  # negative: the PC's clock was wrong

    # --- what ---

    def update(
        self, channel: EngineChannel, cancel: threading.Event | None = None, *, manual: bool = False
    ) -> Result:
        """Look for a newer version and install it. Never raises. *manual* also
        tries versions that were set aside."""
        cancel = cancel or threading.Event()
        with self._one_at_a_time:
            self._tidy()
            try:
                result = self._update(channel, cancel, manual)
            except Cancelled:
                result = Result(Outcome.CANCELLED)
            except Exception as exc:  # no network, disk full, a changed PyPI...
                log.debug("Couldn't update yt-dlp", exc_info=True)
                result = Result(Outcome.FAILED, detail=str(exc) or type(exc).__name__)
        log.info("yt-dlp update: %s %s %s", result.outcome, result.version, result.detail)
        return result

    def _update(self, channel: EngineChannel, cancel: threading.Event, manual: bool) -> Result:
        target = newest(wheels(self._index("yt-dlp", cancel)), channel)
        state = ytdlp_runtime.load_state(self.root)
        if state.app != __version__:
            state.skipped = {}  # a new version of the app may work with them
        state.app, state.checked_channel = __version__, str(channel)
        state.checked_at = self._clock()
        ytdlp_runtime.save_state(self.root, state)
        if target is None:
            raise ValueError("PyPI lists no usable version")

        now = ytdlp_runtime.active()
        new, old = version_key(target.version), version_key(now.version)
        back_to_stable = channel is EngineChannel.STABLE and is_nightly(now.version)
        if new == old or (new < old and not back_to_stable):
            return Result(Outcome.CURRENT, now.version)
        if target.version in state.skipped and not manual:
            why = f"{target.version} is set aside: {state.skipped[target.version]}"
            return Result(Outcome.CURRENT, now.version, why)
        built_in = ytdlp_runtime.built_in().version
        if new <= version_key(built_in):  # from a nightly back to the app's own copy
            self._switch(state, None, now)
            return Result(Outcome.UPDATED, built_in)

        folder = self.root / target.version
        if ytdlp_runtime.damage(folder):  # missing, or left unfinished
            self._install(target, folder, cancel)
        if problem := self._check(folder, cancel):
            state.skipped[target.version] = problem
            ytdlp_runtime.save_state(self.root, state)
            return Result(Outcome.REJECTED, target.version, problem)
        ytdlp_runtime.mark_checked(folder)
        state.skipped.pop(target.version, None)
        self._switch(state, target.version, now)
        return Result(Outcome.UPDATED, target.version)

    def _switch(
        self, state: ytdlp_runtime.State, version: str | None, now: ytdlp_runtime.Engine
    ) -> None:
        """New workers use *version* from here on; the app itself switches with
        ``ytdlp_runtime.activate()``."""
        if version is None:
            state.previous = None
        elif now.updated and now.version != version:
            state.previous = now.version
        elif state.previous == version:
            state.previous = None
        state.current = version
        ytdlp_runtime.save_state(self.root, state)

    def _install(self, target: Wheel, folder: Path, cancel: threading.Event) -> None:
        """Download and unpack into *folder*. The manifest comes last."""
        engine = self._download(target, cancel)
        found = wheels(self._index("yt-dlp-ejs", cancel))
        if wanted := pinned_ejs(engine):
            found = [w for w in found if version_key(w.version) == version_key(wanted)]
        solver = newest(found, EngineChannel.STABLE)
        if solver is None:
            raise ValueError(f"PyPI has no yt-dlp-ejs {wanted or ''} for yt-dlp {target.version}")
        scripts = self._download(solver, cancel)
        if folder.exists():
            shutil.rmtree(folder)
        for wheel in (engine, scripts):
            if cancel.is_set():
                raise Cancelled
            unpack(wheel, folder)
        ytdlp_runtime.write_manifest(folder, target.version, solver.version)

    # --- the network ---

    def _get(self, url: str, cancel: threading.Event, accept: str = "*/*") -> bytes:
        self._must_be_safe(url)
        request = urllib.request.Request(
            url, headers={"Accept": accept, "User-Agent": f"{APP_ID}/{__version__}"}
        )
        data = bytearray()
        with urllib.request.urlopen(request, timeout=TIMEOUT_S, context=_tls()) as response:
            self._must_be_safe(response.url)
            while chunk := response.read(1 << 16):
                if cancel.is_set():
                    raise Cancelled
                data += chunk
                if len(data) > MAX_DOWNLOAD:
                    raise ValueError(f"{url} is far larger than expected")
        return bytes(data)

    def _must_be_safe(self, url: str) -> None:
        if not url.startswith(("https://", self.index_url)):
            raise ValueError(f"Not a secure address: {url}")

    def _index(self, name: str, cancel: threading.Event) -> dict[str, Any]:
        page = self._get(f"{self.index_url}{name}/", cancel, "application/vnd.pypi.simple.v1+json")
        return json.loads(page)

    def _download(self, wheel: Wheel, cancel: threading.Event) -> bytes:
        data = self._get(wheel.url, cancel)
        found = hashlib.sha256(data).hexdigest()
        if found != wheel.sha256.lower():
            raise ValueError(f"{wheel.url}: wrong SHA-256, expected {wheel.sha256} but got {found}")
        return data

    # --- going back, and tidying up ---

    def previous_version(self) -> str | None:
        """What ``go_back()`` would switch to, or None on the app's own copy."""
        if not ytdlp_runtime.active().updated:
            return None
        state = ytdlp_runtime.load_state(self.root)
        built_in = ytdlp_runtime.built_in().version
        if state.previous and version_key(state.previous) > version_key(built_in):
            return state.previous
        return built_in

    def go_back(self) -> None:
        """Use the version before this one, and don't install this one again by itself."""
        with self._one_at_a_time:
            state = ytdlp_runtime.load_state(self.root)
            if state.current:
                state.skipped[state.current] = "you went back to an older version"
            state.current, state.previous = state.previous, None
            ytdlp_runtime.save_state(self.root, state)

    def _tidy(self) -> None:
        """Delete versions no longer needed. Only before the first update of a
        session: after one, a worker or the app itself may still be loading
        parts of a version that is neither current nor previous any more."""
        if self._tidied:
            return
        self._tidied = True
        state = ytdlp_runtime.load_state(self.root)
        keep = {state.current, state.previous}
        try:
            folders = [f for f in self.root.iterdir() if f.is_dir() and f.name not in keep]
        except OSError:
            return
        for folder in folders:
            try:
                version_key(folder.name)
            except ValueError:
                continue  # not ours
            shutil.rmtree(folder, ignore_errors=True)
