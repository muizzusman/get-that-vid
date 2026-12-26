"""Output filenames (D11, fixes F03 and F04).

The name is decided *before* the download, from the probed info, so the app
knows the exact path for collision handling, history and "open file":

1. The template (a preset or the user's own yt-dlp template) is rendered by
   yt-dlp, which swaps characters Windows forbids for look-alikes
   (``A/B: C?`` -> ``A⧸B： C？``).
2. Clips get a time-range suffix, ``Title [id] [01m23s-02m10s]``, so two clips
   of one video never share a name (F03). The default template contains the
   video ID, so two videos with the same title don't either (F04).
3. Each path part is made Windows-safe (reserved names like ``CON``, trailing
   dots and spaces) and the longest text field is shortened until the whole
   path fits, keeping the ID and clip suffix intact.
4. The collision policy then picks the final path (``Name (2).mp4``), skips,
   or overwrites.

yt-dlp then receives the result as a literal ``outtmpl`` (``%`` escaped).
"""

from __future__ import annotations

import math
import re
import sys
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PureWindowsPath
from typing import Any

from getthatvid.config import CollisionPolicy
from getthatvid.core import ytdlp_runtime
from getthatvid.core.jobspec import AudioOutput, ClipRange, DownloadMode, JobSpec
from getthatvid.core.output import target_container


class Preset(StrEnum):
    TITLE_ID = "title_id"
    TITLE = "title"
    CHANNEL_TITLE_ID = "channel_title_id"
    DATE_TITLE = "date_title"
    PLAYLIST = "playlist"


PRESET_TEMPLATES: dict[Preset, str] = {
    Preset.TITLE_ID: "%(title)s [%(id)s]",
    Preset.TITLE: "%(title)s",
    Preset.CHANNEL_TITLE_ID: "%(channel)s - %(title)s [%(id)s]",
    Preset.DATE_TITLE: "%(upload_date>%Y-%m-%d)s - %(title)s",
    Preset.PLAYLIST: "%(playlist_title)s/%(playlist_index)02d - %(title)s",
}
PRESET_LABELS: dict[Preset, str] = {
    Preset.TITLE_ID: "Title [id]",
    Preset.TITLE: "Title",
    Preset.CHANNEL_TITLE_ID: "Channel - Title [id]",
    Preset.DATE_TITLE: "Date - Title",
    Preset.PLAYLIST: "Playlist/NN - Title",
}
DEFAULT_TEMPLATE = PRESET_TEMPLATES[Preset.TITLE_ID]

# Shown in the settings dialog's live preview.
SAMPLE_INFO: dict[str, Any] = {
    "id": "dQw4w9WgXcQ",
    "title": "My Video: Part 1/2",
    "channel": "Some Channel",
    "uploader": "Some Channel",
    "upload_date": "20240131",
    "duration": 212,
    "playlist_title": "Favourites",
    "playlist_index": 7,
    "ext": "mp4",
}

_RESERVED = re.compile(r"^(CON|PRN|AUX|NUL|COM[0-9¹²³]|LPT[0-9¹²³])(\..*)?$", re.IGNORECASE)
_CONTROL = re.compile(r"[\x00-\x1f]")
_EMPTY_BRACKETS = re.compile(r"\s*(\[\s*\]|\(\s*\))")
_SHRINKABLE = ("title", "playlist_title", "channel", "uploader")

COMPONENT_MAX = 255  # NTFS limit per path part (UTF-16 units)
# Room for what yt-dlp and the app add to a name while working:
# ".f137.webm.part", ".temp.mp4", ".__conv__.mp4", " (12)".
WORK_RESERVE = 24
MAX_PATH = 260  # classic Windows limit, unless long paths are enabled
MIN_STEM = 16  # below this, the folder is too deep to make a sensible name


class FilenameError(ValueError):
    """The template is invalid, or the folder leaves no room for a name."""


def long_paths_enabled() -> bool:
    """Windows' "Enable Win32 long paths" (LongPathsEnabled) setting."""
    if sys.platform != "win32":
        return True
    import winreg

    try:
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\FileSystem"
        ) as key:
            return winreg.QueryValueEx(key, "LongPathsEnabled")[0] == 1
    except OSError:
        return False


# --- pieces --------------------------------------------------------------------------


def _clock(seconds: float) -> str:
    s = int(seconds)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}h{m:02d}m{sec:02d}s" if h else f"{m:02d}m{sec:02d}s"


def clip_suffix(clip: ClipRange | None) -> str:
    """``" [01m23s-02m10s]"``; the end is rounded up so 1.2-1.8 isn't "01s-01s"."""
    if clip is None:
        return ""
    return f" [{_clock(math.floor(clip.start))}-{_clock(math.ceil(clip.end))}]"


def safe_component(name: str) -> str:
    """One path part made legal on Windows (yt-dlp already replaced ``<>:"/\\|?*``)."""
    name = _CONTROL.sub("", name).strip()
    name = name.rstrip(". ")  # Windows silently drops these, breaking the path
    if _RESERVED.match(name):
        name = f"_{name}"
    return name or "_"


def expected_ext(spec: JobSpec) -> str | None:
    """The final extension, or None when it depends on what YouTube sends."""
    if spec.mode is not DownloadMode.AUDIO_ONLY:
        return target_container(spec)
    return {
        AudioOutput.ORIGINAL: None,  # .m4a or .opus
        AudioOutput.M4A: "m4a",
        AudioOutput.MP3: "mp3",
        AudioOutput.OPUS: "opus",
        AudioOutput.WAV: "wav",
        AudioOutput.FLAC: "flac",
    }[spec.audio_output]


_ORIGINAL_AUDIO_EXTS = ("m4a", "opus", "webm", "ogg", "mp3")


# --- rendering -----------------------------------------------------------------------


def validate_template(template: str) -> str | None:
    """A plain-language problem with *template*, or None if it's usable."""
    if not template.strip():
        return "The filename template is empty."
    if "%(ext)s" in template:
        return "Leave out the extension; the app adds it."
    if PureWindowsPath(template).is_absolute() or template.startswith(("/", "\\")):
        return "Use a name, not a full path. The folder is set separately."
    if ".." in re.split(r"[\\/]", template):
        return "The template can't point outside the download folder."
    with ytdlp_runtime.in_use():
        import yt_dlp

        err = yt_dlp.YoutubeDL.validate_outtmpl(template)
    return f"Invalid template: {err}" if err else None


def _render(template: str, info: Mapping[str, Any]) -> str:
    with ytdlp_runtime.in_use():
        import yt_dlp

        with yt_dlp.YoutubeDL({"quiet": True, "outtmpl_na_placeholder": ""}) as ydl:
            return ydl.evaluate_outtmpl(template, dict(info), sanitize=True)


def _tidy(parts: list[str]) -> list[str]:
    """Clean up what empty fields leave behind ("NA" is disabled): ``" - Title"``,
    ``"Title []"``, empty folders."""
    out = []
    for p in parts:
        p = _EMPTY_BRACKETS.sub("", p)
        p = re.sub(r"^\s*[-–_.]\s+", "", p)  # leading " - " from an empty first field
        p = re.sub(r"\s+[-–_]\s*$", "", p)  # trailing " - "
        p = re.sub(r"\s{2,}", " ", p).strip()
        if p:
            out.append(p)
    return out


def template_for(spec: JobSpec, template: str) -> str:
    """The template to use for this job: the job's own one wins; a playlist
    template on a single video falls back to the default."""
    chosen = spec.filename or template or DEFAULT_TEMPLATE
    if not spec.from_playlist and "playlist" in chosen:
        return DEFAULT_TEMPLATE
    return chosen


def info_for(spec: JobSpec, info: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The fields templates use: the probed info, with the JobSpec's own values
    (they reflect what the user saw and chose) taking precedence."""
    merged: dict[str, Any] = dict(info or {})
    merged["id"] = spec.video_id
    if spec.title:
        merged["title"] = spec.title
    if spec.playlist_title is not None:
        merged["playlist_title"] = spec.playlist_title
    if spec.playlist_index is not None:
        merged["playlist_index"] = spec.playlist_index
    if spec.playlist_id is not None:
        merged["playlist_id"] = spec.playlist_id
    return merged


@dataclass(frozen=True)
class OutputName:
    folder: Path
    relative: tuple[str, ...]  # parts under the folder; the last one is the stem
    ext: str | None

    @property
    def stem_path(self) -> Path:
        return self.folder.joinpath(*self.relative)

    def path(self, ext: str | None = None) -> Path:
        e = ext or self.ext
        return self.stem_path.with_name(f"{self.relative[-1]}.{e}") if e else self.stem_path

    def ytdlp_options(self, policy: CollisionPolicy = CollisionPolicy.RENAME) -> dict[str, Any]:
        """``paths``/``outtmpl`` that make yt-dlp write exactly this name."""
        rel = "/".join(p.replace("%", "%%") for p in self.relative)
        return {
            "paths": {"home": str(self.folder)},
            "outtmpl": {"default": f"{rel}.%(ext)s"},
            "overwrites": policy is CollisionPolicy.OVERWRITE,
        }


def build_name(
    spec: JobSpec,
    folder: Path,
    *,
    template: str = DEFAULT_TEMPLATE,
    info: Mapping[str, Any] | None = None,
    max_path: int | None = None,
) -> OutputName:
    """The output name for *spec* inside *folder* (no collision handling yet)."""
    tmpl = template_for(spec, template)
    if problem := validate_template(tmpl):
        raise FilenameError(problem)
    fields = info_for(spec, info)
    ext = expected_ext(spec)
    limit = max_path or (32_000 if long_paths_enabled() else MAX_PATH)
    suffix = clip_suffix(spec.clip)
    ext_len = len(ext or "opus") + 1

    for _ in range(50):
        parts = [safe_component(p) for p in _tidy(re.split(r"[\\/]", _render(tmpl, fields)))]
        if not parts:
            parts = [safe_component(spec.video_id)]
        parts[-1] = safe_component(parts[-1] + suffix)

        too_long_part = max(len(p) for p in parts) - (COMPONENT_MAX - WORK_RESERVE - ext_len)
        full = len(str(folder)) + sum(len(p) + 1 for p in parts) + ext_len + WORK_RESERVE
        overflow = max(too_long_part, full - (limit - 1))
        if overflow <= 0:
            return OutputName(folder, tuple(parts), ext)

        field = max(
            (f for f in _SHRINKABLE if isinstance(fields.get(f), str) and fields[f]),
            key=lambda f: len(fields[f]),
            default=None,
        )
        if field is None or len(fields[field]) <= MIN_STEM:
            break
        keep = max(MIN_STEM, len(fields[field]) - overflow - 1)
        fields[field] = fields[field][:keep].rstrip() + "…"

    raise FilenameError(
        f"The download folder path is too long to fit a filename ({len(str(folder))} "
        "characters). Pick a shorter folder, or enable long paths in Windows."
    )


def preview(template: str, info: Mapping[str, Any] | None = None) -> str:
    """The live preview in settings: ``"My Video： Part 1⧸2 [dQw4w9WgXcQ].mp4"``."""
    spec = JobSpec(
        video_id=SAMPLE_INFO["id"],
        title=str((info or SAMPLE_INFO).get("title") or SAMPLE_INFO["title"]),
        playlist_id="PLsample" if "playlist" in template else None,
        playlist_title=SAMPLE_INFO["playlist_title"] if "playlist" in template else None,
        playlist_index=SAMPLE_INFO["playlist_index"] if "playlist" in template else None,
    )
    name = build_name(spec, Path("C:/"), template=template, info=info or SAMPLE_INFO)
    return "/".join(name.relative) + f".{name.ext}"


# --- collisions ----------------------------------------------------------------------


def _exists(name: OutputName, stem: str, taken: Collection[Path]) -> bool:
    exts = (name.ext,) if name.ext else _ORIGINAL_AUDIO_EXTS
    base = name.stem_path.parent
    for e in exts:
        candidate = base / f"{stem}.{e}"
        if candidate.exists() or candidate in taken:
            return True
    return False


def resolve_collision(
    name: OutputName,
    policy: CollisionPolicy,
    taken: Collection[Path] = (),
) -> OutputName | None:
    """Apply the collision policy. None means "skip this job".

    *taken* holds paths reserved by queued or running jobs that don't exist on
    disk yet, so two parallel downloads never pick the same name.
    """
    stem = name.relative[-1]
    if not _exists(name, stem, taken):
        return name
    if policy is CollisionPolicy.SKIP:
        return None
    if policy is CollisionPolicy.OVERWRITE:
        return name
    for n in range(2, 10_000):
        candidate = f"{stem} ({n})"
        if not _exists(name, candidate, taken):
            return OutputName(name.folder, (*name.relative[:-1], candidate), name.ext)
    raise FilenameError(f"Too many files named {stem!r}")
