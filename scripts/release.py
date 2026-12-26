"""Steps of the release workflow (.github/workflows/release.yml, M6.4).

python scripts/release.py check-tag v1.0.0-rc1     is it the version in _version.py?
python scripts/release.py notes v1.0.0             draft release notes, on stdout
python scripts/release.py sums dist/a.exe ...      SHA256SUMS lines, on stdout
python scripts/release.py ffmpeg-source <folder>   the source we offer (third_party/NOTICE.md)
"""

from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
import sys
import urllib.request
from collections.abc import Iterable
from pathlib import Path

from getthatvid import APP_NAME, __version__

ROOT = Path(__file__).resolve().parents[1]
FFMPEG_VERSION = "9.1"
FFMPEG_COMMIT = "74e4393595cf2b5857f0da925c4e0dd74ea306e5"

# Conventional commit types; plain titles work too. None = not worth telling users.
SECTIONS = {"feat": "New", "fix": "Fixed", "perf": "Improved"}
_TYPED = re.compile(r"^([a-z]+)(?:\([^)]*\))?!?:\s+(.+)$")
_TASK_ID = re.compile(r"\s*\(M\d+\.\d+\)")


def tag_version(tag: str) -> str:
    """The Python spelling of a tag: ``v1.0.0-rc1`` is version ``1.0.0rc1``."""
    if not re.fullmatch(r"v\d+\.\d+\.\d+(-?(a|b|rc)\d+)?", tag):
        raise SystemExit(f"{tag!r} isn't a release tag like v1.2.3 or v1.2.3-rc1")
    return tag.removeprefix("v").replace("-", "")


def check_tag(tag: str, version: str = __version__) -> str:
    if tag_version(tag) != version:
        raise SystemExit(f"Tag {tag} doesn't match _version.py, which says {version}")
    return version


def group_titles(titles: Iterable[str]) -> dict[str, list[str]]:
    """Commit titles by section, without the plan's task numbers."""
    groups: dict[str, list[str]] = {}
    for title in titles:
        if typed := _TYPED.match(title):
            section, text = SECTIONS.get(typed[1]), typed[2]
        else:
            section, text = "Fixed" if title.lower().startswith("fix ") else "Changed", title
        if section:
            text = _TASK_ID.sub("", text)
            groups.setdefault(section, []).append(text[:1].upper() + text[1:])
    return groups


def notes(tag: str, titles: Iterable[str] | None) -> str:
    """The draft's text. *titles* is None for the first release."""
    if titles is None:
        changes = f"The first release of {APP_NAME}."
    else:
        groups = group_titles(titles)
        changes = "\n\n".join(
            f"### {name}\n\n" + "\n".join(f"- {t}" for t in groups[name])
            for name in ("New", "Improved", "Changed", "Fixed")
            if name in groups
        )
    setup = f"GetThatVid-Setup-{tag_version(tag)}.exe"
    return f"""{changes or "Small internal changes."}

## Install

Download **{setup}** below and run it. It needs 64-bit Windows 10 (1809 or newer) or Windows 11, and no administrator.

Windows may show "Windows protected your PC", because the installer isn't signed. To check your download first, run `Get-FileHash {setup}` in PowerShell and compare the result with `SHA256SUMS`. Then choose **More info** and **Run anyway**.

`ffmpeg-{FFMPEG_VERSION}-source.zip` is the source code of the included FFmpeg. You don't need it to use the app.
"""  # noqa: E501 - each paragraph is one line in Markdown


def _git(*args: str) -> str | None:
    result = subprocess.run(
        ["git", *args], capture_output=True, text=True, encoding="utf-8", cwd=ROOT
    )
    return result.stdout.strip() if result.returncode == 0 else None


def titles_since_last_release(tag: str) -> list[str] | None:
    end = tag if _git("rev-parse", "--verify", "--quiet", f"refs/tags/{tag}") else "HEAD"
    parent = f"{end}^" if end == tag else end
    previous = _git("describe", "--tags", "--abbrev=0", "--match", "v*", parent)
    if previous is None:
        return None
    return (_git("log", "--format=%s", f"{previous}..{end}") or "").splitlines()


def sums(files: Iterable[Path]) -> str:
    """The format of ``sha256sum``, which the app updater reads (M7.2)."""
    lines = []
    for path in files:
        with path.open("rb") as file:
            lines.append(f"{hashlib.file_digest(file, 'sha256').hexdigest()}  {path.name}\n")
    return "".join(lines)


def save_ffmpeg_source(folder: Path) -> Path:
    # The commit ID already fixes the content; GitHub may re-pack the zip at any time.
    url = f"https://github.com/FFmpeg/FFmpeg/archive/{FFMPEG_COMMIT}.zip"
    target = folder / f"ffmpeg-{FFMPEG_VERSION}-source.zip"
    with urllib.request.urlopen(url, timeout=60) as source, target.open("wb") as out:
        shutil.copyfileobj(source, out, 1 << 20)
    return target


def main(argv: list[str]) -> None:
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")  # type: ignore[union-attr]
    match argv:
        case ["check-tag", tag]:
            print(check_tag(tag))
        case ["notes", tag]:
            print(notes(tag, titles_since_last_release(tag)), end="")
        case ["sums", *files] if files:
            print(sums(Path(f) for f in files), end="")
        case ["ffmpeg-source", folder]:
            print(save_ffmpeg_source(Path(folder)))
        case _:
            raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
