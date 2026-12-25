"""M4.2: subtitles end to end.

Rules (mode, language tags, file names, trimming cues to a clip) are unit
tests. The end-to-end tests run the worker in-process against the local
"YouTube" in localyt.py, which serves WebVTT tracks, and check the result with
ffprobe or by reading the saved files.
"""

import io
import json
import subprocess
from pathlib import Path

import pytest

import getthatvid.core.subtitles as subtitles
from getthatvid.core.filenames import MAX_PATH, build_name
from getthatvid.core.jobspec import (
    AudioOutput,
    ClipRange,
    Container,
    DownloadMode,
    JobSpec,
    SubtitleFormat,
)
from getthatvid.core.postprocess import postprocessors
from getthatvid.core.subtitles import clip_vtt, iso639_2, pick_subtitles, subtitle_mode
from getthatvid.core.worker import EventWriter, WorkerJob, run_job
from localyt import BINS, FFMPEG, VID, make_info, needs_ffmpeg

FFPROBE = str(BINS.ffprobe.path) if BINS.ffprobe else None


def spec(**choices) -> JobSpec:
    choices.setdefault("embed_thumbnail", False)
    return JobSpec(video_id=VID, title="Local test", **choices)


# --- rules --------------------------------------------------------------------------


def test_mode():
    assert subtitle_mode(spec()) is None
    assert subtitle_mode(spec(subtitles=("manual:en",))) == "embed"
    assert subtitle_mode(spec(subtitles=("manual:en",), embed_subtitles=False)) == "files"
    # Audio files can't carry subtitles: they're saved as files instead of failing.
    audio = spec(subtitles=("manual:en",), mode=DownloadMode.AUDIO_ONLY)
    assert subtitle_mode(audio) == "files"


def test_audio_only_with_embed_is_not_a_problem():
    from getthatvid.core.options import build_options

    info = make_info("http://x", {"a.m4a": b"", "v.mp4": b""}, subtitles={"en": "en.vtt"})
    s = spec(subtitles=("manual:en",), mode=DownloadMode.AUDIO_ONLY)
    assert s.problems(build_options(info)) == []


def test_subtitles_step_runs_after_conversion_and_before_tags():
    keys = [pp.pp_key() for pp, _ in postprocessors(spec(subtitles=("manual:en",)), None)]
    assert keys == ["EnsureOutput", "Subtitles", "FileTags"]
    assert "Subtitles" not in [pp.pp_key() for pp, _ in postprocessors(spec(), None)]


@pytest.mark.parametrize(
    ("code", "tag"),
    [("en", "eng"), ("en-orig", "eng"), ("pt-BR", "por"), ("zh-Hans", "zho"), ("fil", "fil"),
     ("de-DE", "deu"), ("xx", "und"), ("", "und")],
)  # fmt: skip
def test_iso639_2(code, tag):
    assert iso639_2(code) == tag


def _info(manual=(), auto=(), language="en"):
    def entry(lang):
        return [{"ext": "srv3", "url": f"u/{lang}.srv3"}, {"ext": "vtt", "url": f"u/{lang}.vtt"}]

    return {
        "language": language,
        "subtitles": {lang: entry(lang) for lang in manual},
        "automatic_captions": {lang: entry(lang) for lang in auto},
    }


def test_pick_gives_unique_file_names_and_titles():
    info = _info(manual=("en", "fr"), auto=("en-orig", "fr", "de"))
    picked, missing = pick_subtitles(info, ["manual:en", "auto:en-orig", "translated:fr",
                                            "translated:de", "manual:es"])  # fmt: skip
    assert missing == ["manual:es"]
    assert [(p.file_lang, p.language, p.title) for p in picked] == [
        ("en", "eng", "English"),
        ("en-auto", "eng", "English (auto-generated)"),
        ("fr-auto", "fra", "French (auto-translated)"),  # a manual "fr" exists
        ("de", "deu", "German (auto-translated)"),
    ]
    assert picked[0].url == "u/en.vtt"  # always the WebVTT version


def test_pick_skips_tracks_without_webvtt():
    info = {"subtitles": {"en": [{"ext": "srv3", "url": "u"}]}}
    assert pick_subtitles(info, ["manual:en"]) == ([], ["manual:en"])


VTT = """WEBVTT
Kind: captions
Language: en

NOTE a comment

00:00:00.500 --> 00:00:01.500 align:start
first

00:00:02.000 --> 00:00:03.000
second <00:00:02.500><c>word</c>

01:00.000 --> 01:01.000
much later
"""


def test_clip_vtt_cuts_and_shifts():
    out = clip_vtt(VTT, ClipRange(1.0, 2.5))
    assert out.startswith("WEBVTT\nKind: captions")
    assert "NOTE" not in out and "much later" not in out
    assert "00:00:00.000 --> 00:00:00.500 align:start\nfirst" in out  # cut at the clip start
    assert "00:00:01.000 --> 00:00:01.500\nsecond <c>word</c>" in out  # cut at the end
    assert clip_vtt(VTT, ClipRange(59.5, 60.5)).count("-->") == 1
    assert clip_vtt(VTT, ClipRange(10, 20)).strip() == "WEBVTT\nKind: captions\nLanguage: en"


# --- end to end ---------------------------------------------------------------------

pytestmark = pytest.mark.skipif(FFPROBE is None, reason="ffprobe not found")


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch):
    monkeypatch.setattr(subtitles, "_FETCH_BACKOFF_S", (0.0, 0.0))


def probe_subs(path: Path) -> list[tuple[str, str, str]]:
    assert FFPROBE is not None
    out = subprocess.run(
        [FFPROBE, "-v", "error", "-print_format", "json", "-show_streams", str(path)],
        capture_output=True, text=True, encoding="utf-8", check=True,
    ).stdout  # fmt: skip
    return [
        (s["codec_name"], s.get("tags", {}).get("language"), s.get("tags", {}).get("title")
         or s.get("tags", {}).get("handler_name"))
        for s in json.loads(out)["streams"] if s["codec_type"] == "subtitle"
    ]  # fmt: skip


def run(s: JobSpec, folder: Path, info: dict) -> list[dict]:
    job = WorkerJob(
        s, build_name(s, folder, max_path=MAX_PATH), ytdlp_options={"ffmpeg_location": FFMPEG},
        info=info,
    )  # fmt: skip
    buf = io.StringIO()
    code = run_job(job, EventWriter(buf))
    events = [json.loads(line) for line in buf.getvalue().splitlines()]
    assert code == 0, events
    return events


def warnings(events: list[dict]) -> list[str]:
    return [e["message"] for e in events if e["event"] == "log"]


def leftovers(folder: Path) -> list[str]:
    return [p.name for p in folder.iterdir() if "__sub__" in p.name or ".temp." in p.name]


TWO = {"subtitles": {"en": "en.vtt"}, "captions": {"fr": "fr.vtt"}}
TWO_KEYS = ("manual:en", "translated:fr")


@needs_ffmpeg
@pytest.mark.parametrize(
    ("container", "codec"),
    [(Container.AUTO, "mov_text"), (Container.MKV, "subrip"), (Container.WEBM, "webvtt")],
)
def test_embed_in_each_container(server, media, tmp_path, container, codec):
    events = run(spec(subtitles=TWO_KEYS, container=container), tmp_path,
                 make_info(server, media, **TWO))  # fmt: skip
    out = Path(events[-1]["files"][0])
    assert probe_subs(out) == [
        (codec, "eng", "English"),
        (codec, "fra", "French (auto-translated)"),
    ]
    assert leftovers(tmp_path) == [] and len(events[-1]["files"]) == 1
    assert not list(tmp_path.glob("*.vtt")) and not list(tmp_path.glob("*.srt"))
    assert "embedding" in [e.get("phase") for e in events]


@needs_ffmpeg
@pytest.mark.parametrize("fmt", [SubtitleFormat.SRT, SubtitleFormat.VTT])
def test_separate_files(server, media, tmp_path, fmt):
    s = spec(subtitles=TWO_KEYS, embed_subtitles=False, subtitle_format=fmt)
    events = run(s, tmp_path, make_info(server, media, **TWO))
    assert probe_subs(Path(events[-1]["files"][0])) == []
    en = tmp_path / f"Local test [{VID}].en.{fmt.value}"
    fr = tmp_path / f"Local test [{VID}].fr.{fmt.value}"
    assert "two" in en.read_text(encoding="utf-8") and "deux" in fr.read_text(encoding="utf-8")
    assert [Path(f) for f in events[-1]["files"][1:]] == [en.resolve(), fr.resolve()]
    if fmt is SubtitleFormat.SRT:
        assert "00:00:01,200 --> 00:00:01,800" in en.read_text(encoding="utf-8")
    assert leftovers(tmp_path) == []


@needs_ffmpeg
def test_audio_only_saves_files_even_with_embed_on(server, media, tmp_path):
    s = spec(subtitles=("manual:en",), mode=DownloadMode.AUDIO_ONLY,
             audio_output=AudioOutput.MP3, embed_subtitles=True)  # fmt: skip
    events = run(s, tmp_path, make_info(server, media, video=False, subtitles={"en": "en.vtt"}))
    assert Path(events[-1]["files"][0]).suffix == ".mp3"
    srt = tmp_path / f"Local test [{VID}].en.srt"
    assert srt.exists() and events[-1]["files"][1:] == [str(srt.resolve())]
    assert leftovers(tmp_path) == []


@needs_ffmpeg
def test_clip_gets_trimmed_subtitles(server, media, tmp_path):
    s = spec(subtitles=("manual:en",), embed_subtitles=False, clip=ClipRange(1.0, 2.0))
    events = run(s, tmp_path, make_info(server, media, subtitles={"en": "en.vtt"}))
    srt = next(tmp_path.glob("*.en.srt")).read_text(encoding="utf-8")
    assert "one" not in srt
    assert "00:00:00,200 --> 00:00:00,800\ntwo" in srt
    assert leftovers(tmp_path) == []
    assert events[-1]["event"] == "done"


@needs_ffmpeg
def test_missing_subtitle_is_a_warning_and_the_rest_still_embed(server, media, tmp_path):
    info = make_info(server, media, subtitles={"en": "en.vtt", "de": "gone.vtt"})
    events = run(spec(subtitles=("manual:en", "manual:de", "manual:es")), tmp_path, info)
    assert probe_subs(Path(events[-1]["files"][0])) == [("mov_text", "eng", "English")]
    w = warnings(events)
    assert any("German subtitles couldn't be downloaded" in m for m in w), w
    assert any("manual:es" in m for m in w), w
    assert leftovers(tmp_path) == []
