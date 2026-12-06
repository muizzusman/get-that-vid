"""Shared test setup."""

import os

import pytest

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


def pytest_collection_modifyitems(config, items):
    if config.getoption("--network"):
        return
    skip = pytest.mark.skip(reason="talks to YouTube; run with --network")
    for item in items:
        if "network" in item.keywords:
            item.add_marker(skip)
