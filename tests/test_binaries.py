"""M1.2: finding ffmpeg, ffprobe and Deno, and handing them to yt-dlp."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from getthatvid.core import binaries as bmod
from getthatvid.core.binaries import (
    Binaries,
    Binary,
    Source,
    Tool,
    find_binaries,
    parse_version,
    probe_version,
)

ALL = (Tool.FFMPEG, Tool.FFPROBE, Tool.DENO)


def make_tools(folder: Path, *tools: Tool) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    for tool in tools:
        (folder / tool.exe_name).write_bytes(b"")
    return folder


@pytest.fixture
def dirs(tmp_path):
    """Three empty folders standing in for override, bundled and PATH."""
    return tmp_path / "override", tmp_path / "bundled", tmp_path / "onpath"


def find(dirs, **kw):
    override, bundled, onpath = dirs
    onpath.mkdir(parents=True, exist_ok=True)
    return find_binaries(override, bundled, path_env=str(onpath), probe_versions=False, **kw)


# --- lookup order -------------------------------------------------------------


def test_override_beats_bundled_beats_path(dirs):
    override, bundled, onpath = dirs
    make_tools(override, Tool.FFMPEG, Tool.FFPROBE)
    make_tools(bundled, *ALL)
    make_tools(onpath, *ALL)

    found = find(dirs)
    assert (found.ffmpeg.source, found.ffmpeg.path.parent) == (Source.OVERRIDE, override)
    assert found.ffprobe.source is Source.OVERRIDE
    assert (found.deno.source, found.deno.path.parent) == (Source.BUNDLED, bundled)


def test_falls_back_to_path(dirs):
    _, _, onpath = dirs
    make_tools(onpath, *ALL)
    found = find(dirs)
    assert all(b.source is Source.PATH for b in found)
    assert found.missing() == []


def test_nothing_found(dirs):
    found = find(dirs)
    assert found.missing() == list(ALL)
    assert found.problems() == [
        "ffmpeg was not found",
        "ffprobe was not found",
        "deno was not found",
    ]
    assert found.ytdlp_options() == {}


def test_empty_override_setting_is_ignored(dirs):
    _, bundled, onpath = dirs
    make_tools(bundled, *ALL)
    onpath.mkdir()
    found = find_binaries("", bundled, path_env=str(onpath), probe_versions=False)
    assert found.ffmpeg.source is Source.BUNDLED


def test_ffprobe_follows_ffmpeg_folder(dirs):
    # ffmpeg only on PATH, but a stray ffprobe in the bundled folder: yt-dlp would
    # look for ffprobe beside ffmpeg, so that's the one we must report.
    _, bundled, onpath = dirs
    make_tools(bundled, Tool.FFPROBE)
    make_tools(onpath, Tool.FFMPEG, Tool.FFPROBE)
    found = find(dirs)
    assert found.ffmpeg.path.parent == onpath
    assert found.ffprobe.path.parent == onpath


def test_ffprobe_searched_separately_when_not_beside_ffmpeg(dirs):
    override, _, onpath = dirs
    make_tools(override, Tool.FFMPEG)
    make_tools(onpath, Tool.FFPROBE)
    found = find(dirs)
    assert found.ffmpeg.source is Source.OVERRIDE
    assert found.ffprobe.source is Source.PATH


def test_a_folder_with_the_tool_name_is_not_a_tool(dirs):
    override, _, _ = dirs
    (override / Tool.FFMPEG.exe_name).mkdir(parents=True)
    assert find(dirs).ffmpeg is None


def test_bundled_dir_in_source_checkout_is_packaging_bin():
    repo_root = Path(__file__).resolve().parents[1]
    assert bmod.bundled_bin_dir() == repo_root / "packaging" / "bin"


def test_bundled_dir_when_frozen(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "GetThatVid.exe"))
    assert bmod.bundled_bin_dir() == tmp_path.resolve() / "bin"


# --- versions -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("tool", "output", "expected"),
    [
        (
            Tool.FFMPEG,
            "ffmpeg version 9.0.2-full_build-www.gyan.dev Copyright (c) 2000-2026",
            "9.0.2-full_build-www.gyan.dev",
        ),
        # git builds report a commit-style version, not a number
        (
            Tool.FFMPEG,
            "ffmpeg version N-127043-g5a54fcf75e-win64-gpl Copyright",
            "N-127043-g5a54fcf75e-win64-gpl",
        ),
        (
            Tool.FFPROBE,
            "ffprobe version 9.0.2-essentials_build Copyright",
            "9.0.2-essentials_build",
        ),
        (Tool.DENO, "deno 2.9.5 (stable, release, x86_64-pc-windows-msvc)\nv8 15.0", "2.9.5"),
        (Tool.DENO, "something unexpected", None),
    ],
)
def test_parse_version(tool, output, expected):
    assert parse_version(tool, output) == expected


def test_probe_version_survives_a_broken_program(tmp_path, caplog):
    def broken(exe, arg):
        raise subprocess.TimeoutExpired(str(exe), 10)

    assert probe_version(Tool.FFMPEG, tmp_path / "ffmpeg.exe", broken) is None
    assert "Could not get the version" in caplog.text


def test_versions_probed_with_runner(dirs):
    _, _, onpath = dirs
    make_tools(onpath, *ALL)
    outputs = {
        "ffmpeg": "ffmpeg version 9.0.2 x",
        "ffprobe": "ffprobe version 9.0.2 x",
        "deno": "deno 2.9.5 (stable)",
    }
    found = find_binaries(
        None,
        dirs[1],
        path_env=str(onpath),
        runner=lambda exe, arg: outputs[exe.stem],
    )
    assert [b.version for b in found] == ["9.0.2", "9.0.2", "2.9.5"]


@pytest.mark.parametrize(
    ("version", "too_old"),
    [("2.2.9", True), ("2.3.0", False), ("2.9.5", False), ("10.0.0", False), (None, False)],
)
def test_old_deno_is_a_problem_and_not_given_to_ytdlp(version, too_old):
    deno = Binary(Tool.DENO, Path("deno.exe"), Source.PATH, version)
    b = Binaries(None, None, deno)
    assert (deno.problem is not None) is too_old
    assert ("js_runtimes" in b.ytdlp_options()) is not too_old


# --- yt-dlp options -----------------------------------------------------------


def test_ytdlp_options_point_at_exact_programs():
    b = Binaries(
        Binary(Tool.FFMPEG, Path(r"C:\app\bin\ffmpeg.exe"), Source.BUNDLED, "9.0.2"),
        Binary(Tool.FFPROBE, Path(r"C:\app\bin\ffprobe.exe"), Source.BUNDLED, "9.0.2"),
        Binary(Tool.DENO, Path(r"C:\app\bin\deno.exe"), Source.BUNDLED, "2.9.5"),
    )
    assert b.ytdlp_options() == {
        "ffmpeg_location": r"C:\app\bin\ffmpeg.exe",
        "js_runtimes": {"deno": {"path": r"C:\app\bin\deno.exe"}},
    }


def test_ytdlp_accepts_the_options():
    """yt-dlp validates js_runtimes in its constructor; make sure ours passes."""
    import yt_dlp

    b = Binaries(
        Binary(Tool.FFMPEG, Path(r"C:\x\ffmpeg.exe"), Source.PATH, "9.0"),
        None,
        Binary(Tool.DENO, Path(r"C:\x\deno.exe"), Source.PATH, "2.9.5"),
    )
    with yt_dlp.YoutubeDL({"quiet": True, **b.ytdlp_options()}) as ydl:
        assert ydl.params["js_runtimes"] == {"deno": {"path": r"C:\x\deno.exe"}}
        assert ydl.params["ffmpeg_location"] == r"C:\x\ffmpeg.exe"


# --- real programs (skipped when not installed) -------------------------------


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not on PATH")
def test_real_ffmpeg_version_is_read(tmp_path):
    found = find_binaries(None, tmp_path / "none")
    assert found.ffmpeg is not None and found.ffmpeg.version


@pytest.mark.skipif(not shutil.which("deno"), reason="deno not on PATH")
def test_real_deno_version_is_read(tmp_path):
    found = find_binaries(None, tmp_path / "none")
    assert found.deno is not None and found.deno.version_tuple is not None
