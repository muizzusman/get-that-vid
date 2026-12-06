"""M1.7: filenames are unique per clip and per video, Windows-safe, and fit."""

from pathlib import Path

import pytest
import yt_dlp

from getthatvid.config import CollisionPolicy
from getthatvid.core.filenames import (
    DEFAULT_TEMPLATE,
    MAX_PATH,
    PRESET_TEMPLATES,
    FilenameError,
    Preset,
    build_name,
    clip_suffix,
    expected_ext,
    preview,
    resolve_collision,
    safe_component,
    validate_template,
)
from getthatvid.core.jobspec import AudioOutput, ClipRange, Container, DownloadMode, JobSpec
from getthatvid.core.models import PlaylistEntry

A, B = "aaaaaaaaaaa", "bbbbbbbbbbb"


def spec(vid=A, title="Same Title", **kw) -> JobSpec:
    return JobSpec(video_id=vid, title=title, **kw)


def name_of(s: JobSpec, folder: Path, **kw) -> str:
    return build_name(s, folder, max_path=MAX_PATH, **kw).path().name


# --- Done-when cases --------------------------------------------------------------


def test_two_clips_of_one_video_get_two_files(tmp_path):
    a = name_of(spec(clip=ClipRange(83, 130)), tmp_path)
    b = name_of(spec(clip=ClipRange(130, 200.5)), tmp_path)
    assert a == "Same Title [aaaaaaaaaaa] [01m23s-02m10s].mp4"
    assert b == "Same Title [aaaaaaaaaaa] [02m10s-03m21s].mp4"
    assert name_of(spec(), tmp_path) not in (a, b)  # and the full video is a third


def test_two_videos_with_the_same_title_get_two_files(tmp_path):
    assert name_of(spec(A), tmp_path) != name_of(spec(B), tmp_path)


def test_same_title_without_id_template_gets_numbered(tmp_path):
    first = build_name(spec(A), tmp_path, template="%(title)s", max_path=MAX_PATH)
    first.path().write_bytes(b"")
    second = resolve_collision(
        build_name(spec(B), tmp_path, template="%(title)s", max_path=MAX_PATH),
        CollisionPolicy.RENAME,
    )
    assert second.path().name == "Same Title (2).mp4"


def test_300_character_title_is_truncated_safely(tmp_path):
    title = "Ünïcödé " + "x" * 292
    name = build_name(spec(title=title, clip=ClipRange(0, 60)), tmp_path, max_path=MAX_PATH)
    path = name.path()
    assert len(str(path)) <= MAX_PATH - 20  # room left for .part/.temp and " (2)"
    assert path.name.endswith(" [aaaaaaaaaaa] [00m00s-01m00s].mp4")  # id and clip kept
    assert "…" in path.name
    path.write_bytes(b"ok")  # really creatable on this filesystem
    assert path.read_bytes() == b"ok"


def test_long_title_with_long_paths_still_respects_255_per_part(tmp_path):
    name = build_name(spec(title="y" * 400), tmp_path, max_path=32_000)
    assert len(name.path().name) <= 255
    assert name.path().name.endswith(" [aaaaaaaaaaa].mp4")


def test_folder_too_deep_is_a_clear_error():
    deep = Path("C:/" + "/".join(["d" * 50] * 5))
    with pytest.raises(FilenameError, match="too long"):
        build_name(spec(), deep, max_path=MAX_PATH)


# --- presets and templates ----------------------------------------------------------


@pytest.mark.parametrize(
    ("preset", "expected"),
    [
        (Preset.TITLE_ID, "My Video： Part 1⧸2 [dQw4w9WgXcQ].mp4"),
        (Preset.TITLE, "My Video： Part 1⧸2.mp4"),
        (Preset.CHANNEL_TITLE_ID, "Some Channel - My Video： Part 1⧸2 [dQw4w9WgXcQ].mp4"),
        (Preset.DATE_TITLE, "2024-01-31 - My Video： Part 1⧸2.mp4"),
        (Preset.PLAYLIST, "Favourites/07 - My Video： Part 1⧸2.mp4"),
    ],
)
def test_preset_previews(preset, expected):
    assert preview(PRESET_TEMPLATES[preset]) == expected


def test_settings_default_matches():
    from getthatvid.config import Settings

    assert Settings().filename_template == DEFAULT_TEMPLATE


def test_playlist_template_for_playlist_entry(tmp_path):
    entry = PlaylistEntry(index=3, id=A, title="Third", url="u")
    job = JobSpec.for_entry(entry, playlist_id="PLx", playlist_title="My: List")
    name = build_name(job, tmp_path, template=PRESET_TEMPLATES[Preset.PLAYLIST], max_path=MAX_PATH)
    assert name.relative == ("My： List", "03 - Third")
    assert name.path() == tmp_path / "My： List" / "03 - Third.mp4"


def test_playlist_template_on_single_video_falls_back(tmp_path):
    n = name_of(spec(), tmp_path, template=PRESET_TEMPLATES[Preset.PLAYLIST])
    assert n == "Same Title [aaaaaaaaaaa].mp4"


def test_job_template_overrides_settings(tmp_path):
    assert name_of(spec(filename="%(id)s"), tmp_path, template="%(title)s") == f"{A}.mp4"


def test_missing_fields_leave_no_junk(tmp_path):
    # No channel or date known (e.g. a playlist entry before probing).
    assert name_of(spec(), tmp_path, template="%(channel)s - %(title)s") == "Same Title.mp4"
    assert name_of(spec(), tmp_path, template="%(upload_date)s - %(title)s [%(nope)s]") == (
        "Same Title.mp4"
    )


@pytest.mark.parametrize(
    ("template", "problem"),
    [
        ("%(title)s [%(id)s]", None),
        ("", "empty"),
        ("%(title)s.%(ext)s", "extension"),
        ("C:/Videos/%(title)s", "full path"),
        ("../%(title)s", "outside"),
        ("%(title", "Invalid template"),
    ],
)
def test_validate_template(template, problem):
    result = validate_template(template)
    if problem is None:
        assert result is None
    else:
        assert problem in result


# --- Windows safety ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "safe"),
    [
        ("CON", "_CON"),
        ("nul.txt", "_nul.txt"),
        ("COM1", "_COM1"),
        ("Console", "Console"),
        ("ends with dots...", "ends with dots"),
        ("  spaces  ", "spaces"),
        ("tab\there", "tabhere"),
        ("...", "_"),
    ],
)
def test_safe_component(raw, safe):
    assert safe_component(raw) == safe


def test_forbidden_characters_become_lookalikes(tmp_path):
    n = name_of(spec(title='a<b>c:d"e/f\\g|h?i*j'), tmp_path)
    assert not set('<>:"/\\|?*') & set(n.removesuffix(".mp4"))
    (tmp_path / n).write_bytes(b"")


def test_reserved_title_is_fixed(tmp_path):
    assert name_of(spec(title="CON"), tmp_path, template="%(title)s") == "_CON.mp4"


# --- clips, extensions -------------------------------------------------------------


@pytest.mark.parametrize(
    ("start", "end", "suffix"),
    [
        (83, 130, " [01m23s-02m10s]"),
        (1.2, 1.8, " [00m01s-00m02s]"),
        (3599, 3725, " [59m59s-1h02m05s]"),
    ],
)
def test_clip_suffix(start, end, suffix):
    assert clip_suffix(ClipRange(start, end)) == suffix
    assert clip_suffix(None) == ""


def test_expected_ext():
    assert expected_ext(spec()) == "mp4"
    assert expected_ext(spec(container=Container.MKV)) == "mkv"
    assert expected_ext(spec(mode=DownloadMode.AUDIO_ONLY, audio_output=AudioOutput.MP3)) == "mp3"
    assert expected_ext(spec(mode=DownloadMode.AUDIO_ONLY)) is None


# --- collisions ----------------------------------------------------------------------


def test_collision_policies(tmp_path):
    name = build_name(spec(), tmp_path, max_path=MAX_PATH)
    assert resolve_collision(name, CollisionPolicy.SKIP) is name  # nothing there yet
    name.path().write_bytes(b"")
    assert resolve_collision(name, CollisionPolicy.SKIP) is None
    assert resolve_collision(name, CollisionPolicy.OVERWRITE) is name
    renamed = resolve_collision(name, CollisionPolicy.RENAME)
    assert renamed.path().name == "Same Title [aaaaaaaaaaa] (2).mp4"
    renamed.path().write_bytes(b"")
    assert resolve_collision(name, CollisionPolicy.RENAME).path().name.endswith(" (3).mp4")


def test_paths_reserved_by_queued_jobs_count_as_taken(tmp_path):
    name = build_name(spec(), tmp_path, max_path=MAX_PATH)
    other = resolve_collision(name, CollisionPolicy.RENAME, taken={name.path()})
    assert other.path().name.endswith(" (2).mp4")


def test_audio_original_checks_every_likely_extension(tmp_path):
    name = build_name(spec(mode=DownloadMode.AUDIO_ONLY), tmp_path, max_path=MAX_PATH)
    assert name.ext is None
    (tmp_path / "Same Title [aaaaaaaaaaa].opus").write_bytes(b"")
    assert resolve_collision(name, CollisionPolicy.SKIP) is None


# --- yt-dlp writes exactly this name -----------------------------------------------


def test_ytdlp_uses_the_literal_name(tmp_path):
    title = "100% real: {braces} %(id)s"
    name = build_name(spec(title=title), tmp_path, max_path=MAX_PATH)
    opts = {"quiet": True, **name.ytdlp_options()}
    info = {"id": A, "title": "ignored", "ext": "mp4"}
    with yt_dlp.YoutubeDL(opts) as ydl:
        assert Path(ydl.prepare_filename(info)) == name.path()
    assert "%(id)s" in name.path().name  # the title's own text, not expanded


def test_ytdlp_options_overwrite_flag(tmp_path):
    name = build_name(spec(), tmp_path, max_path=MAX_PATH)
    assert name.ytdlp_options(CollisionPolicy.OVERWRITE)["overwrites"] is True
    assert name.ytdlp_options()["overwrites"] is False
