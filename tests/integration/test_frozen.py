"""M6.1: the built exe. Skipped unless given one:

    pytest tests/integration --frozen-exe dist\\GetThatVid\\GetThatVid.exe

The same option makes the other tests in this folder run their workers from it.
"""

import ctypes
import json
import os
import re
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

import pytest

from getthatvid import APP_NAME, __version__
from getthatvid.buildcheck import stdlib_modules
from getthatvid.core import worker_client
from getthatvid.core.output import VIDEO_ENCODERS

TIMEOUT = 60


@pytest.fixture(autouse=True)
def exe(frozen_exe, monkeypatch) -> Path:
    if frozen_exe is None:
        pytest.skip("needs a built app; pass --frozen-exe")
    monkeypatch.delenv("QT_QPA_PLATFORM", raising=False)  # use the plugin that ships
    return frozen_exe


def run(*args, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(a) for a in args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=TIMEOUT,
        **kw,
    )


def test_workers_use_the_exe(exe):
    assert worker_client.worker_command(Path("j.json")) == [str(exe), "--worker", "j.json"]


def test_nothing_needed_was_trimmed(exe):
    result = run(exe, "--check-build")
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["platform"] == "windows"
    assert {"jpg", "jpeg", "png", "svg", "webp"} <= set(report["image_formats"])
    assert report["https"] and report["icon"] and report["certificates"]
    assert report["solver_scripts"], "yt-dlp-ejs scripts are missing (F01)"
    assert report["missing_modules"] == []
    assert report["stdlib"] == stdlib_modules()  # an updated yt-dlp may need any (M7.1)
    source = Path(__file__).parents[2] / "src" / "getthatvid" / "ui" / "assets"
    assert report["theme_images"] == sorted(p.name for p in source.glob("*.svg"))


def test_unused_qt_is_left_out(exe):
    names = {p.stem for p in exe.parent.rglob("*.dll")}
    assert not names & {"Qt6Quick", "Qt6Qml", "Qt6Pdf", "Qt6VirtualKeyboard", "opengl32sw"}


def test_version_details(exe):
    script = "(Get-Item -LiteralPath $args[0]).VersionInfo | ConvertTo-Json"
    result = run("powershell", "-NoProfile", "-Command", f"& {{ {script} }} '{exe}'")
    info = json.loads(result.stdout)
    assert info["ProductName"] == info["FileDescription"] == APP_NAME
    assert info["ProductVersion"] == info["FileVersion"] == __version__
    assert info["OriginalFilename"] == exe.name


def test_ffmpeg_has_every_encoder_the_app_may_pick(exe):
    listed = run(exe.parent / "bin" / "ffmpeg.exe", "-hide_banner", "-encoders").stdout
    known = set(re.findall(r"^ [VA]\S{5} (\S+)", listed, re.MULTILINE))
    video = {e.name for encoders in VIDEO_ENCODERS.values() for e in encoders}
    assert video | {"aac", "libmp3lame", "libopus"} <= known


def test_licenses_are_included(exe):
    folder = exe.parent / "licenses"
    names = {p.name for p in folder.iterdir()}
    assert {"NOTICE.md", "GetThatVid-LICENSE.txt", "Python-LICENSE.txt", "LGPL-3.0.txt",
            "ffmpeg-LICENSE.txt", "ffmpeg-README.txt", "deno-LICENSE.txt",
            "yt-dlp-LICENSE"} <= names  # fmt: skip
    # The source links in the notice are for the ffmpeg that is really inside.
    commit = re.search(r"FFmpeg/commit/(\w+)", (folder / "ffmpeg-README.txt").read_text("utf-8"))
    assert commit and commit.group() in (folder / "NOTICE.md").read_text("utf-8")


def test_everything_is_found_on_a_pc_with_nothing_installed(exe):
    windows = Path(os.environ["SYSTEMROOT"])
    env = {**os.environ, "PATH": f"{windows / 'System32'};{windows}"}
    result = run(exe, "--diagnose", env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.count("[bundled]") == 3
    assert "unknown version" not in result.stdout


def test_diagnose_can_be_piped(exe):
    result = run(exe, "--diagnose")
    assert result.returncode == 0, result.stderr
    assert __version__ in result.stdout and "yt-dlp-ejs" in result.stdout
    assert "not installed" not in result.stdout  # package versions were shipped too


# CREATE_NO_WINDOW gives the process a real console that is just never shown.
_READ_CONSOLE = """
import ctypes, subprocess, sys
from ctypes import wintypes
subprocess.call({command!r})
k32 = ctypes.WinDLL("kernel32")
k32.CreateFileW.restype = wintypes.HANDLE
out = k32.CreateFileW("CONOUT$", 0xC0000000, 3, None, 3, 0, None)
text = ctypes.create_unicode_buffer(4001)
k32.ReadConsoleOutputCharacterW(
    wintypes.HANDLE(out), text, 4000, wintypes.DWORD(0), ctypes.byref(wintypes.DWORD())
)
sys.stdout.write(text.value)
"""


def test_text_goes_to_the_console_it_was_started_from(exe):
    result = subprocess.run(
        [sys.executable, "-c", _READ_CONSOLE.format(command=[str(exe), "--version"])],
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    assert f"{APP_NAME} {__version__}" in result.stdout, result.stderr


def test_diagnose_without_a_console_writes_a_file(exe, isolated_app_home):
    code = f"import subprocess; subprocess.call({[str(exe), '--diagnose']!r})"
    # Not the venv's python.exe: that is a launcher, and Windows gives the real
    # Python it starts a new console.
    python = getattr(sys, "_base_executable", sys.executable)
    subprocess.run(
        [python, "-c", code],
        timeout=TIMEOUT,
        check=True,
        creationflags=subprocess.DETACHED_PROCESS,
    )
    report = (isolated_app_home / "logs" / "diagnose.txt").read_text("utf-8")
    assert __version__ in report and "ffmpeg" in report


def _window_titles(pid: int) -> list[str]:
    user32 = ctypes.WinDLL("user32")
    titles = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(hwnd, _):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(owner))
        if owner.value == pid and user32.IsWindowVisible(wintypes.HWND(hwnd)):
            text = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(wintypes.HWND(hwnd), text, 256)
            titles.append(text.value)
        return True

    user32.EnumWindows(visit, 0)
    return titles


def test_window_opens_without_errors(exe, isolated_app_home):
    app = subprocess.Popen([str(exe)])
    try:
        deadline = time.monotonic() + TIMEOUT
        while not any(APP_NAME in t for t in _window_titles(app.pid)):
            assert app.poll() is None, "the app closed by itself"
            assert time.monotonic() < deadline, "no window appeared"
            time.sleep(0.2)
        time.sleep(1)  # let late warnings arrive
        assert app.poll() is None
    finally:
        app.kill()
        app.wait(10)
    log = "".join(p.read_text("utf-8") for p in (isolated_app_home / "logs").glob("*.log"))
    assert "starting" in log and "frozen" in log
    assert not [line for line in log.splitlines() if "ERROR" in line or "CRITICAL" in line]


def _start(exe: Path) -> subprocess.Popen:
    app = subprocess.Popen([str(exe)])
    deadline = time.monotonic() + TIMEOUT
    while not _window_titles(app.pid):
        assert app.poll() is None and time.monotonic() < deadline
        time.sleep(0.2)
    return app


@pytest.mark.parametrize("welcome", [True, False], ids=["welcome dialog", "main window"])
def test_quit_closes_the_running_copy(exe, isolated_app_home, welcome):
    settings = isolated_app_home / "settings.json"
    if not welcome:
        isolated_app_home.mkdir(parents=True, exist_ok=True)
        settings.write_text('{"crash_reports": false, "close_to_tray": true}', "utf-8")
    app = _start(exe)
    try:
        assert run(exe, "--quit").returncode == 0
        assert app.wait(1) == 0  # --quit returns only once it has ended
        if welcome:  # nothing was answered, so it asks again next time
            assert (
                not settings.exists() or json.loads(settings.read_text())["crash_reports"] is None
            )
    finally:
        app.kill()


def test_quit_with_nothing_running(exe):
    assert run(exe, "--quit").returncode == 0
