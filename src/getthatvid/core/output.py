""" "Plays everywhere" output rules (D7), as pure functions.

What the finished file should be, decided from the JobSpec, and what ffmpeg
has to do to get there, decided from the streams ffprobe reports:

* **No codec chosen:** the video stream is never re-encoded. YouTube offers
  H.264 up to 1080p (the selector prefers it) and VP9/AV1 above, all of which
  go into MP4. Audio that MP4 players can't handle (Opus) becomes AAC, which
  is quick.
* **Codec chosen in Advanced:** the video is re-encoded only if it isn't that
  codec already, with a hardware encoder when one works (see postprocess.py).
* Every stream is kept (``-map 0``): all audio tracks, subtitles, chapters,
  metadata and cover art. Subtitles are converted to the text format the
  container supports.

The yt-dlp side (running ffmpeg, probing encoders) lives in postprocess.py.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from getthatvid.core.jobspec import AudioOutput, CodecChoice, Container, DownloadMode, JobSpec
from getthatvid.core.options import AudioCodec, VideoCodec, audio_codec, video_codec

_CODEC_FOR_CHOICE = {
    CodecChoice.H264: VideoCodec.H264,
    CodecChoice.HEVC: VideoCodec.HEVC,
    CodecChoice.VP9: VideoCodec.VP9,
    CodecChoice.AV1: VideoCodec.AV1,
}

# What each container can hold without conversion (ffprobe codec names).
VIDEO_OK: dict[str, frozenset[str]] = {
    "mp4": frozenset({"h264", "hevc", "vp9", "av1"}),
    "webm": frozenset({"vp8", "vp9", "av1"}),
    "mkv": frozenset(),  # empty = anything
}
AUDIO_OK: dict[str, frozenset[str]] = {
    # Opus and FLAC are legal in MP4 but many Windows/TV players won't play them.
    "mp4": frozenset({"aac", "mp3", "ac3", "eac3", "alac"}),
    "webm": frozenset({"opus", "vorbis"}),
    "mkv": frozenset(),
}
SUBTITLE_CODEC = {"mp4": "mov_text", "webm": "webvtt", "mkv": None}  # None = copy
_TEXT_SUBTITLES = frozenset({"mov_text", "webvtt", "subrip", "srt", "ass", "ssa", "text"})
_CONTAINER_OF_EXT = {"mp4": "mp4", "m4v": "mp4", "mov": "mp4", "webm": "webm", "mkv": "mkv"}

CODEC_LABEL = {
    VideoCodec.H264: "H.264",
    VideoCodec.HEVC: "HEVC",
    VideoCodec.VP9: "VP9",
    VideoCodec.AV1: "AV1",
    VideoCodec.OTHER: "video",
}
AUDIO_LABEL = {
    AudioCodec.AAC: "AAC",
    AudioCodec.OPUS: "Opus",
    AudioCodec.VORBIS: "Vorbis",
    AudioCodec.MP3: "MP3",
    AudioCodec.AC3: "AC-3",
    AudioCodec.EAC3: "E-AC-3",
    AudioCodec.FLAC: "FLAC",
}


# --- encoders ----------------------------------------------------------------------


@dataclass(frozen=True)
class Encoder:
    name: str
    args: tuple[str, ...] = ()
    hardware: bool = False
    label: str = ""

    @property
    def description(self) -> str:
        return self.label or self.name


def _hw(name: str, label: str, *args: str) -> Encoder:
    return Encoder(name, args, hardware=True, label=label)


# Tried in order; the first one that works on this PC is used. Quality settings
# aim for "looks like the source" rather than small files.
VIDEO_ENCODERS: dict[VideoCodec, tuple[Encoder, ...]] = {
    VideoCodec.H264: (
        _hw("h264_nvenc", "NVIDIA GPU", "-preset", "p5", "-rc", "vbr", "-cq", "23", "-b:v", "0",
            "-pix_fmt", "yuv420p"),
        _hw("h264_qsv", "Intel GPU", "-preset", "medium", "-global_quality", "23",
            "-pix_fmt", "nv12"),
        _hw("h264_amf", "AMD GPU", "-quality", "balanced", "-rc", "cqp", "-qp_i", "22",
            "-qp_p", "22", "-pix_fmt", "nv12"),
        Encoder("libx264", ("-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p")),
    ),
    VideoCodec.HEVC: (
        _hw("hevc_nvenc", "NVIDIA GPU", "-preset", "p5", "-rc", "vbr", "-cq", "25", "-b:v", "0"),
        _hw("hevc_qsv", "Intel GPU", "-preset", "medium", "-global_quality", "25"),
        _hw("hevc_amf", "AMD GPU", "-quality", "balanced", "-rc", "cqp", "-qp_i", "24",
            "-qp_p", "24"),
        Encoder("libx265", ("-preset", "medium", "-crf", "24")),
    ),
    VideoCodec.VP9: (
        _hw("vp9_qsv", "Intel GPU", "-global_quality", "30"),
        Encoder("libvpx-vp9", ("-crf", "31", "-b:v", "0", "-row-mt", "1", "-deadline", "good",
                               "-cpu-used", "4")),
    ),
    VideoCodec.AV1: (
        _hw("av1_nvenc", "NVIDIA GPU", "-preset", "p5", "-rc", "vbr", "-cq", "30", "-b:v", "0"),
        _hw("av1_qsv", "Intel GPU", "-preset", "medium", "-global_quality", "30"),
        _hw("av1_amf", "AMD GPU", "-quality", "balanced"),
        Encoder("libsvtav1", ("-crf", "32", "-preset", "8")),
        Encoder("libaom-av1", ("-crf", "32", "-cpu-used", "6", "-row-mt", "1")),
    ),
}  # fmt: skip


def pick_encoder(codec: VideoCodec, works: Callable[[Encoder], bool]) -> Encoder:
    """The first encoder for *codec* that *works*; the last (software) one otherwise."""
    candidates = VIDEO_ENCODERS[codec]
    return next((e for e in candidates if works(e)), candidates[-1])


# --- what the finished file should be -----------------------------------------------


def target_container(spec: JobSpec) -> str | None:
    """ "mp4", "mkv" or "webm" for video jobs; None for audio-only (see audio_postprocessor)."""
    if spec.mode is DownloadMode.AUDIO_ONLY:
        return None
    return "mp4" if spec.container is Container.AUTO else spec.container.value


def required_video_codec(spec: JobSpec) -> VideoCodec | None:
    """The codec the user forced, or None to keep whatever YouTube sent."""
    return _CODEC_FOR_CHOICE.get(spec.codec)


def merge_format(spec: JobSpec) -> str | None:
    """yt-dlp's ``merge_output_format``. WebM merges into MKV first, because the
    merger fails outright on a stream WebM can't hold; the conversion step then
    makes the WebM."""
    container = target_container(spec)
    return "mkv" if container == "webm" else container


_AUDIO_EXTRACT = {
    AudioOutput.ORIGINAL: ("best", None),  # no re-encode, just a proper .m4a/.opus file
    AudioOutput.M4A: ("m4a", None),  # AAC sources are copied
    AudioOutput.MP3: ("mp3", "0"),  # LAME V0, the best VBR setting
    AudioOutput.OPUS: ("opus", None),
    AudioOutput.WAV: ("wav", None),
    AudioOutput.FLAC: ("flac", None),
}


def audio_postprocessor(spec: JobSpec) -> dict[str, Any] | None:
    """yt-dlp's FFmpegExtractAudio settings for audio-only jobs."""
    if spec.mode is not DownloadMode.AUDIO_ONLY:
        return None
    codec, quality = _AUDIO_EXTRACT[spec.audio_output]
    pp: dict[str, Any] = {"key": "FFmpegExtractAudio", "preferredcodec": codec}
    if quality is not None:
        pp["preferredquality"] = quality
    return pp


# --- extras: cover art, tags and chapters (M4.1) --------------------------------------

# Files yt-dlp's EmbedThumbnailPP can put a cover image in. WebM can't hold an
# attachment and WAV has no picture tag, so those just go without.
_NO_COVER_AUDIO = frozenset({AudioOutput.WAV})
_NO_COVER_CONTAINERS = frozenset({"webm"})


def can_embed_thumbnail(spec: JobSpec) -> bool:
    """Whether the finished file can carry a cover image at all."""
    if spec.mode is DownloadMode.AUDIO_ONLY:
        return spec.audio_output not in _NO_COVER_AUDIO
    return target_container(spec) not in _NO_COVER_CONTAINERS


@dataclass(frozen=True)
class EmbedPlan:
    thumbnail: bool
    metadata: bool
    chapters: bool

    @property
    def tags(self) -> bool:
        """FFmpegMetadataPP is needed (it writes both tags and chapters)."""
        return self.metadata or self.chapters


def embed_plan(spec: JobSpec) -> EmbedPlan:
    """What actually gets embedded: the job's choices, minus what the file can't hold."""
    return EmbedPlan(
        thumbnail=spec.embed_thumbnail and can_embed_thumbnail(spec),
        metadata=spec.embed_metadata,
        chapters=spec.embed_chapters,
    )


# --- turning streams into an ffmpeg command ----------------------------------------


@dataclass(frozen=True)
class ConversionPlan:
    container: str
    args: tuple[str, ...]  # ffmpeg output options, between "-i <src>" and "<dst>"
    remux: bool  # container changes
    video_encoder: Encoder | None = None  # set when the video is re-encoded
    audio_converted: tuple[int, ...] = ()  # stream indexes re-encoded to AAC/Opus
    dropped: tuple[int, ...] = ()  # streams the container can't hold
    notes: tuple[str, ...] = field(default=())

    @property
    def needed(self) -> bool:
        return self.remux or bool(self.video_encoder or self.audio_converted or self.dropped)


def container_of(ext: str | None) -> str | None:
    return _CONTAINER_OF_EXT.get((ext or "").lower().lstrip("."))


def _ok(table: Mapping[str, frozenset[str]], container: str, codec: str) -> bool:
    allowed = table[container]
    return not allowed or codec in allowed


def _audio_encoder(container: str, channels: int) -> tuple[str, ...]:
    if container == "webm":
        # libopus only takes 8/12/16/24/48 kHz; YouTube's AAC is 44.1 kHz.
        return ("libopus", "-b:{i}", "320k" if channels > 2 else "160k", "-ar:{i}", "48000")
    return ("aac", "-b:{i}", "384k" if channels > 2 else "192k")


def _scoped(args: Sequence[str], index: int) -> list[str]:
    """Pin encoder options to one output stream: ``-cq 23`` -> ``-cq:0 23``.

    Unscoped, generic options such as ``-global_quality`` also reach the audio
    encoder, and libopus refuses to open with them.
    """
    return [f"{a.split(':')[0]}:{index}" if a.startswith("-") else a for a in args]


def plan_conversion(
    streams: Sequence[Mapping[str, Any]],
    source_ext: str | None,
    container: str,
    want: VideoCodec | None,
    encoder_for: Callable[[VideoCodec], Encoder],
) -> ConversionPlan:
    """What ffmpeg must do to turn a file with *streams* into *container*.

    *streams* is ffprobe's ``streams`` list. *encoder_for* is only called when
    the video really needs re-encoding (probing hardware takes a moment).
    """
    args: list[str] = ["-map", "0", "-dn", "-ignore_unknown", "-c", "copy"]
    per_stream: list[str] = []
    drop: list[int] = []
    converted: list[int] = []
    notes: list[str] = []
    encoder: Encoder | None = None
    out = 0  # output index (input index minus dropped streams before it)

    for s in streams:
        i = int(s.get("index", out + len(drop)))
        kind = s.get("codec_type")
        name = str(s.get("codec_name") or "").lower()
        cover = bool((s.get("disposition") or {}).get("attached_pic"))

        if kind == "video" and cover:
            if container == "webm":  # WebM has no cover art
                drop.append(i)
                continue
        elif kind == "video":
            target = want
            if target is None and not _ok(VIDEO_OK, container, name):
                target = VideoCodec.VP9  # only reachable for WebM
            if target is not None and video_codec(name) is not target:
                encoder = encoder or encoder_for(target)
                per_stream += [f"-c:{out}", encoder.name, *_scoped(encoder.args, out)]
                notes.append(f"video {name} -> {encoder.name}")
            if container == "mp4" and (target or video_codec(name)) is VideoCodec.HEVC:
                per_stream += [f"-tag:{out}", "hvc1"]  # Apple players need this tag
        elif kind == "audio":
            if not _ok(AUDIO_OK, container, name):
                enc = _audio_encoder(container, int(s.get("channels") or 2))
                per_stream += [f"-c:{out}", *(a.format(i=out) for a in enc)]
                converted.append(i)
                notes.append(f"audio {name} -> {enc[0]}")
        elif kind == "subtitle":
            sub = SUBTITLE_CODEC[container]
            if sub and name != sub:
                if name not in _TEXT_SUBTITLES:  # bitmap subtitles can't become text
                    drop.append(i)
                    continue
                per_stream += [f"-c:{out}", sub]
        elif kind == "attachment" and container != "mkv":  # e.g. fonts; MKV only
            drop.append(i)
            continue
        elif kind not in ("video", "audio", "subtitle", "attachment"):
            continue  # data streams: removed by -dn and not counted
        out += 1

    for i in drop:
        args += ["-map", f"-0:{i}"]
    args += ["-map_metadata", "0", "-map_chapters", "0", *per_stream]
    if container == "mp4":
        args += ["-movflags", "+faststart"]
    return ConversionPlan(
        container=container,
        args=tuple(args),
        remux=container_of(source_ext) != container,
        video_encoder=encoder,
        audio_converted=tuple(converted),
        dropped=tuple(drop),
        notes=tuple(notes),
    )


# --- the one-line summary ----------------------------------------------------------


def _first(formats: Iterable[Mapping[str, Any]], key: str) -> Mapping[str, Any] | None:
    return next((f for f in formats if str(f.get(key) or "none") != "none"), None)


def describe(
    spec: JobSpec,
    chosen: Sequence[Mapping[str, Any]],
    encoder: Encoder | None = None,
) -> str:
    """One line for the UI, e.g. ``"1080p · H.264 · MP4 · no re-encode"``.

    *chosen* is the format dict(s) yt-dlp picked (selector.choose_formats);
    *encoder* is the encoder a re-encode would use, if known.
    """
    vfmt, afmt = _first(chosen, "vcodec"), _first(chosen, "acodec")
    if spec.mode is DownloadMode.AUDIO_ONLY:
        src = audio_codec(afmt.get("acodec")) if afmt else AudioCodec.OTHER
        src_label = AUDIO_LABEL.get(src, "audio")
        abr = afmt.get("abr") if afmt else None
        head = f"Audio · {src_label}" + (f" {round(abr)} kbps" if abr else "")
        out = spec.audio_output
        if out is AudioOutput.ORIGINAL or (out is AudioOutput.M4A and src is AudioCodec.AAC):
            return f"{head} · no re-encode"
        return f"{head} → {out.value.upper()}"

    container = target_container(spec) or "mp4"
    parts: list[str] = []
    steps: list[str] = []
    if vfmt:
        w, h = vfmt.get("width"), vfmt.get("height")
        res = min(w, h) if w and h else h
        if res:
            parts.append(f"{res}p")
        src = video_codec(vfmt.get("vcodec"))
        want = required_video_codec(spec)
        if want is None and not _ok(VIDEO_OK, container, src.value):
            want = VideoCodec.VP9
        if want is not None and want is not src:
            parts.append(f"{CODEC_LABEL[src]} → {CODEC_LABEL[want]}")
            where = f" on {encoder.description}" if encoder and encoder.hardware else ""
            steps.append(f"re-encode{where} (slow)")
        else:
            parts.append(CODEC_LABEL[src])
            if vfmt.get("dynamic_range") not in (None, "SDR"):
                parts.append(str(vfmt["dynamic_range"]))
    parts.append(container.upper())
    if afmt and spec.mode is DownloadMode.VIDEO:
        acodec = audio_codec(afmt.get("acodec"))
        if not _ok(AUDIO_OK, container, acodec.value):
            steps.append(f"audio → {'Opus' if container == 'webm' else 'AAC'}")
    parts.append(", ".join(steps) if steps else "no re-encode")
    return " · ".join(parts)
