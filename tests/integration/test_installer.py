"""M6.3: the real installer. Skipped unless given one:

    pytest tests/integration/test_installer.py --installer dist\\GetThatVid-Setup-<version>.exe

It installs for the current user into a temp folder, with the app's data in
another one, and removes everything again. It refuses to run where Get That Vid
is already installed.
"""

import os
import subprocess
import time
import winreg
from pathlib import Path

import pytest

from getthatvid import APP_NAME, __version__
from test_frozen import _start

UNINSTALL_KEY = (
    r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
    r"\{6B0E2F0C-6E0B-4C57-9C0E-2D1B7C7F5A43}_is1"
)
LINK_KEY = r"Software\Classes\getthatvid"
SILENT = ("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART")
START_MENU = Path(os.environ["APPDATA"], "Microsoft/Windows/Start Menu/Programs")
SHORTCUT = START_MENU / f"{APP_NAME}.lnk"


def registry(key: str, name: str = "") -> str | None:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as handle:
            return winreg.QueryValueEx(handle, name)[0]
    except FileNotFoundError:
        return None


def starts(home: Path) -> int:
    return sum(p.read_text("utf-8").count(" starting ") for p in (home / "logs").glob("*.log"))


def uninstall(app: Path, *args: str) -> None:
    subprocess.run([str(app / "unins000.exe"), *SILENT, *args], check=True, timeout=120)
    deadline = time.monotonic() + 60  # a copy of it in the temp folder does the work
    while app.exists() or registry(UNINSTALL_KEY, "DisplayVersion"):
        assert time.monotonic() < deadline, f"left behind: {list(app.rglob('*'))[:20]}"
        time.sleep(0.2)


@pytest.fixture
def setup(request, tmp_path, monkeypatch, isolated_app_home):
    given = request.config.getoption("--installer")
    if given is None:
        pytest.skip("needs a built installer; pass --installer")
    if registry(UNINSTALL_KEY, "DisplayVersion"):
        pytest.skip(f"{APP_NAME} is installed here; uninstall it first")
    monkeypatch.delenv("QT_QPA_PLATFORM", raising=False)
    app = tmp_path / "Programs" / APP_NAME

    def install(*args: str) -> Path:
        log = tmp_path / "setup.log"
        result = subprocess.run(
            [str(Path(given).resolve()), *SILENT, f"/DIR={app}", f"/LOG={log}", *args], timeout=300
        )
        assert result.returncode == 0, log.read_text("utf-8", errors="replace")[-3000:]
        return app

    yield install
    if (app / "unins000.exe").exists():  # a failed test
        subprocess.run([str(app / "GetThatVid.exe"), "--quit"], timeout=60)
        uninstall(app)


def test_install_upgrade_and_uninstall(setup, isolated_app_home):
    # A first install: no extras unless chosen
    app = setup()
    exe = app / "GetThatVid.exe"
    assert exe.is_file() and (app / "bin" / "ffmpeg.exe").is_file()
    assert (app / "licenses" / "NOTICE.md").is_file()
    assert SHORTCUT.is_file()
    assert registry(UNINSTALL_KEY, "DisplayVersion") == __version__
    assert registry(LINK_KEY) is None
    assert subprocess.run([str(exe), "--diagnose"], capture_output=True).returncode == 0

    # An upgrade while the app is running: it is closed, old files go, data stays
    isolated_app_home.mkdir(parents=True, exist_ok=True)
    settings = isolated_app_home / "settings.json"
    settings.write_text('{"crash_reports": false, "close_to_tray": true}', "utf-8")
    old = app / "_internal" / "from_an_old_version.dll"
    old.write_text("x")
    running = _start(exe)
    setup("/TASKS=linkhandler", "/RELAUNCH=1")
    assert running.wait(1) == 0, "it was killed instead of asked to quit"
    assert not old.exists() and settings.is_file()
    command = registry(LINK_KEY + r"\shell\open\command")
    assert command == f'"{exe}" --open-link "%1"'

    # The updater's switch started it again
    deadline = time.monotonic() + 60
    while starts(isolated_app_home) < 2:
        assert time.monotonic() < deadline, "the app wasn't started again"
        time.sleep(0.2)

    # Uninstalling closes it too, and keeps the user's data unless told otherwise
    uninstall(app)
    assert not SHORTCUT.exists() and registry(LINK_KEY) is None
    assert settings.is_file() and (isolated_app_home / "getthatvid.db").is_file()


def test_uninstall_can_delete_the_data(setup, isolated_app_home):
    app = setup()
    video = isolated_app_home / "my downloads" / "video.txt"
    video.parent.mkdir(parents=True)
    video.write_text("mine")
    for name in ("settings.json", "getthatvid.db", "getthatvid.db-wal", "logs/app.log"):
        path = isolated_app_home / name
        path.parent.mkdir(exist_ok=True)
        path.write_text("x")
    uninstall(app, "/DELETEDATA=1")
    assert [p.name for p in isolated_app_home.iterdir()] == ["my downloads"]
    assert video.read_text() == "mine"
