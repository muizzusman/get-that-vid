"""``--check-ytdlp <folder>``: does this yt-dlp work with this app? (M7.1)

The updater runs it in a process of its own before switching to a new version.
It loads the copy in *folder* and sets up a download the way a worker does,
including the private parts of yt-dlp the app relies on. Nothing is downloaded.
The answer is one JSON line, like a worker's events::

    {"event": "checked", "ok": true, "version": "2026.12.12", "ejs": "0.9.0"}
    {"event": "checked", "ok": false, "error": "..."}
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import Any

from getthatvid.core import ytdlp_runtime

VIDEO = "jNQXAC9IVRw"


class CheckFailed(Exception):
    pass


def _need(condition: Any, problem: str) -> None:
    if not condition:
        raise CheckFailed(problem)


def check(folder: Path) -> dict[str, str]:
    """Raises if the yt-dlp in *folder* doesn't work here."""
    from getthatvid.config import load_settings
    from getthatvid.core.binaries import find_binaries
    from getthatvid.paths import app_paths

    ytdlp_runtime.load(folder)

    from yt_dlp.dependencies import yt_dlp_ejs
    from yt_dlp.version import __version__ as version

    _need(yt_dlp_ejs, "yt-dlp doesn't see yt-dlp-ejs")
    from yt_dlp_ejs.yt import solver

    _need(solver.core() and solver.lib(), "the solver scripts are empty")

    settings = load_settings(app_paths().settings_file)
    binaries = find_binaries(settings.binaries_dir or None)
    _check_download_setup(binaries)
    return {"version": version, "ejs": yt_dlp_ejs.version}


def _check_download_setup(binaries: Any) -> None:
    from getthatvid.core.cookies import youtube_dl
    from getthatvid.core.filenames import build_name, validate_template
    from getthatvid.core.jobspec import ClipRange, JobSpec
    from getthatvid.core.postprocess import postprocessors
    from getthatvid.core.selector import build_selection, choose_formats
    from getthatvid.core.worker import EventWriter, WorkerJob, build_ytdlp_options, track_ffmpeg

    class Nowhere:
        def write(self, _text: str) -> None: ...
        def flush(self) -> None: ...

    spec = JobSpec(video_id=VIDEO, title="Check", clip=ClipRange(1, 2))
    _need(validate_template("%(title)s [%(id)s]") is None, "file name templates don't work")
    job = WorkerJob(spec, build_name(spec, Path(tempfile.gettempdir())),
                    ytdlp_options=binaries.ytdlp_options())  # fmt: skip
    track_ffmpeg()
    from yt_dlp.postprocessor.ffmpeg import FFmpegPostProcessor

    # cookies.youtube_dl() sets it, but only on a PC where ffmpeg was found
    _need(hasattr(FFmpegPostProcessor, "_ffmpeg_location"), "the app can't tell it where ffmpeg is")
    with youtube_dl(build_ytdlp_options(job, EventWriter(Nowhere()))) as ydl:  # type: ignore[arg-type]
        for pp, when in postprocessors(spec, ydl):
            ydl.add_post_processor(pp, when=when)
        youtube = ydl.get_info_extractor("Youtube")
        _need(youtube.suitable(spec.url), "it doesn't know YouTube links")
        if binaries.ffmpeg is not None:
            from yt_dlp.downloader.external import FFmpegFD

            _need(FFmpegFD.available(), "it doesn't find the app's ffmpeg")
        if "js_runtimes" in ydl.params and binaries.deno is not None:
            # A version that wants a newer Deno than ours would lose most formats.
            runtime = getattr(ydl, "_js_runtimes", {}).get("deno")
            _need(runtime is None or (runtime.info and runtime.info.supported),
                  f"it needs a newer Deno than {binaries.deno.version}")  # fmt: skip

    formats = [
        {"format_id": "140", "url": "http://127.0.0.1/a", "ext": "m4a", "vcodec": "none",
         "acodec": "mp4a.40.2", "abr": 128, "protocol": "https"},
        {"format_id": "134", "url": "http://127.0.0.1/v", "ext": "mp4", "height": 360,
         "width": 640, "vcodec": "avc1.4d401e", "acodec": "none", "protocol": "https"},
    ]  # fmt: skip
    info = {"_type": "video", "id": VIDEO, "title": "Check", "formats": formats,
            "extractor": "youtube", "extractor_key": "Youtube", "duration": 19}  # fmt: skip
    chosen = choose_formats(info, build_selection(JobSpec(video_id=VIDEO, title="Check")))
    _need([f["format_id"] for f in chosen] == ["134", "140"], "it chooses other formats")


def main(folder: str) -> int:
    out, sys.stdout = sys.stdout, sys.stderr  # stray prints must not mix with the answer
    try:
        answer: dict[str, Any] = {"ok": True, **check(Path(folder))}
    except Exception as exc:
        answer = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    if out is not None:
        out.write(json.dumps({"event": "checked", **answer}) + "\n")
        out.flush()
    return 0 if answer["ok"] else 1
