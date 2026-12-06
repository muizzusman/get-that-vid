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
