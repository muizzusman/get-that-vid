"""Record a trimmed yt-dlp info dict as a test fixture.

Usage (from the repo root):

    .venv\\Scripts\\python scripts\\record_fixture.py <youtube-url> <name>

Writes tests/fixtures/info/<name>.json. Only the fields the app reads are
kept (no signed URLs, no thumbnails list, no HTTP headers), so fixtures stay
small, stable and free of anything session-specific.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from getthatvid.core.binaries import find_binaries  # noqa: E402
from getthatvid.core.probe import probe_video  # noqa: E402

TOP_KEYS = (
    "id", "title", "webpage_url", "original_url", "channel", "channel_id", "uploader",
    "duration", "upload_date", "view_count", "live_status", "availability", "age_limit",
    "is_live", "was_live", "language", "width", "height", "fps", "aspect_ratio",
    "dynamic_range", "vcodec", "acodec", "format_id", "ext",
)  # fmt: skip
FORMAT_KEYS = (
    "format_id", "format_note", "ext", "protocol", "vcodec", "acodec", "width", "height",
    "fps", "dynamic_range", "tbr", "vbr", "abr", "asr", "audio_channels", "filesize",
    "filesize_approx", "language", "language_preference", "quality", "source_preference",
    "has_drm", "container", "video_ext", "audio_ext", "aspect_ratio", "format",
)  # fmt: skip


def trim_subs(subs: dict) -> dict:
    return {
        lang: [{k: t[k] for k in ("ext", "name") if k in t} for t in tracks]
        for lang, tracks in (subs or {}).items()
    }


def trim(info: dict) -> dict:
    out = {k: info[k] for k in TOP_KEYS if k in info}
    out["formats"] = [
        {k: f[k] for k in FORMAT_KEYS if k in f and f[k] is not None}
        for f in info.get("formats") or []
    ]
    out["subtitles"] = trim_subs(info.get("subtitles"))
    out["automatic_captions"] = trim_subs(info.get("automatic_captions"))
    out["chapters"] = [
        {k: c[k] for k in ("start_time", "end_time", "title") if k in c}
        for c in info.get("chapters") or []
    ]
    return out


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    url, name = sys.argv[1], sys.argv[2]
    info = probe_video(url, base_opts=find_binaries(probe_versions=False).ytdlp_options())
    target = ROOT / "tests" / "fixtures" / "info" / f"{name}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    data = trim(info.raw)
    data["_source_url"] = url
    target.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    subs, auto = len(data["subtitles"]), len(data["automatic_captions"])
    print(f"{target.relative_to(ROOT)}: {len(data['formats'])} formats, {subs} subs, {auto} auto")
    return 0


if __name__ == "__main__":
    sys.exit(main())
