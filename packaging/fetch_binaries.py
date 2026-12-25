"""Download the ffmpeg and Deno that ship with the app into packaging/bin (M6.2).

    .venv\\Scripts\\python packaging\\fetch_binaries.py

Versions are pinned here together with their SHA-256, and a file that doesn't
match is never unpacked. Running it again does nothing until a pin changes.
A source checkout then uses these programs too (core/binaries.py).

To update one: change its version, URL and SHA-256 (GitHub shows the checksum
next to each release file), run this, then run the integration tests. For
ffmpeg, also update the source links in third_party/NOTICE.md.

ffmpeg is Gyan's "full shared" GPL build: ffmpeg and ffprobe share their
libraries, which halves the size, and it has every encoder in core/output.py.
Its versioned releases stay online, unlike daily builds.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
import tempfile
import time
import urllib.request
import zipfile
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "packaging" / "bin"
DOWNLOADS = ROOT / "build" / "downloads"
MANIFEST = "manifest.json"
ATTEMPTS = 3


@dataclass(frozen=True)
class Download:
    name: str
    version: str
    url: str
    sha256: str
    files: tuple[str, ...] = ()  # patterns inside the zip
    rename: tuple[tuple[str, str], ...] = ()

    def target(self, member: str) -> str | None:
        """The file name *member* gets in bin/, or None to leave it out."""
        path = PurePosixPath(member)
        if member.endswith("/") or not any(path.full_match(p) for p in self.files):
            return None
        return dict(self.rename).get(path.name, path.name)


PINNED = (
    Download(
        "ffmpeg",
        "9.1",
        "https://github.com/GyanD/codexffmpeg/releases/download/9.1/ffmpeg-9.1-full_build-shared.zip",
        "d010a19b78d5eae62dca8d4c7f195acd56dae8ed6fb85f72821edd9437da2898",
        ("*/bin/ffmpeg.exe", "*/bin/ffprobe.exe", "*/bin/*.dll", "*/LICENSE", "*/README.txt"),
        # README.txt lists the exact source version of ffmpeg and every library in it.
        (("LICENSE", "ffmpeg-LICENSE.txt"), ("README.txt", "ffmpeg-README.txt")),
    ),
    Download(
        "deno",
        "2.9.10",
        "https://github.com/denoland/deno/releases/download/v2.9.10/deno-x86_64-pc-windows-msvc.zip",
        "a450f28de01bcad49005eb4a1963883e871c19a0a1f642292882e5d079f3482d",
        ("deno.exe",),
    ),
)


def _sha256(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def download(item: Download, folder: Path) -> Path:
    """The verified file, from *folder* if it is already there."""
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{item.name}-{item.version}{PurePosixPath(item.url).suffix}"
    if target.is_file() and _sha256(target) == item.sha256:
        return target
    part = target.with_suffix(".part")
    for attempt in range(1, ATTEMPTS + 1):
        try:
            with urllib.request.urlopen(item.url, timeout=60) as source, part.open("wb") as out:
                shutil.copyfileobj(source, out, 1 << 20)
            break
        except OSError:
            if attempt == ATTEMPTS:
                raise
            time.sleep(2 * attempt)
    found = _sha256(part)
    if found != item.sha256:
        part.unlink()
        raise ValueError(
            f"{item.name} {item.version}: wrong SHA-256\n"
            f"  expected {item.sha256}\n  got      {found}"
        )
    return part.replace(target)


def _read_manifest(folder: Path) -> dict:
    try:
        return json.loads((folder / MANIFEST).read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def up_to_date(items: Sequence[Download], folder: Path) -> bool:
    manifest = _read_manifest(folder)
    return manifest.get("sources") == {i.name: i.sha256 for i in items} and all(
        (folder / name).is_file() and (folder / name).stat().st_size == size
        for name, size in manifest["files"].items()
    )


def fetch(
    items: Sequence[Download] = PINNED, folder: Path = BIN, downloads: Path = DOWNLOADS
) -> bool:
    """Fill *folder*. Returns False if it already had everything."""
    if up_to_date(items, folder):
        return False
    with ThreadPoolExecutor() as pool:
        archives = list(zip(items, pool.map(lambda i: download(i, downloads), items), strict=True))
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder.parent) as temp:
        for item, archive in archives:
            count = 0
            with zipfile.ZipFile(archive) as zf:
                for member in zf.namelist():
                    if name := item.target(member):
                        with zf.open(member) as source, (Path(temp) / name).open("wb") as out:
                            shutil.copyfileobj(source, out, 1 << 20)
                        count += 1
            if count < len(item.files):
                raise ValueError(f"{item.name} {item.version}: the zip's layout has changed")
        # Only files an earlier run put there are removed.
        for name in _read_manifest(folder).get("files", {}):
            (folder / name).unlink(missing_ok=True)
        files = {}
        for path in sorted(Path(temp).iterdir()):
            files[path.name] = path.stat().st_size
            path.replace(folder / path.name)
    manifest = {"sources": {i.name: i.sha256 for i in items}, "files": files}
    (folder / MANIFEST).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return True


if __name__ == "__main__":
    changed = fetch()
    versions = ", ".join(f"{i.name} {i.version}" for i in PINNED)
    print(f"{'Fetched' if changed else 'Already up to date:'} {versions}")
    sys.exit(0)
