"""Shared test setup."""

import os
import threading
from http.server import ThreadingHTTPServer

import pytest

from localyt import FFMPEG, Media, make_media

# Run Qt without a visible window so tests work in CI and don't flash windows.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(autouse=True)
def isolated_app_home(tmp_path, monkeypatch):
    """Point the app's data folder at a temp dir so no test touches the real
    %LOCALAPPDATA%\\GetThatVid."""
    home = tmp_path / "app-home"
    monkeypatch.setenv("GETTHATVID_HOME", str(home))
    return home


def pytest_addoption(parser):
    parser.addoption(
        "--network",
        action="store_true",
        default=False,
        help="also run tests marked 'network' (they talk to YouTube)",
    )
    parser.addoption(
        "--frozen-exe",
        metavar="EXE",
        help="run the integration tests' workers from this built exe, and test_frozen.py",
    )
    parser.addoption(
        "--installer",
        metavar="EXE",
        help="run test_installer.py: installs, upgrades and removes the app for this user",
    )


def pytest_collection_modifyitems(config, items):
    if config.getoption("--network"):
        return
    skip = pytest.mark.skip(reason="talks to YouTube; run with --network")
    for item in items:
        if "network" in item.keywords:
            item.add_marker(skip)


# --- a local "YouTube" (tests/localyt.py) ---------------------------------------------


@pytest.fixture(scope="session")
def media(tmp_path_factory):
    """Generated media files: v.mp4 (2 s video), a.m4a (2 s audio), big.m4a (~2.4 MB)."""
    if FFMPEG is None:
        pytest.skip("ffmpeg not found")
    return make_media(tmp_path_factory.mktemp("media"))


@pytest.fixture
def server(media):
    """Base URL of a local server for *media*; throttle with ``Media.delay``."""
    Media.files = {f"/{k}": v for k, v in media.items()}
    Media.delay = 0.0
    Media.ranges = []
    Media.cookies = []
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Media)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()
