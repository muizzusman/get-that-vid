"""M1.1: app folders and the Downloads folder."""

from pathlib import Path

import platformdirs

from getthatvid import paths


def test_env_var_overrides_root(isolated_app_home):
    assert paths.app_paths().root == isolated_app_home.resolve()


def test_explicit_root_wins_over_env(tmp_path):
    assert paths.app_paths(tmp_path / "x").root == (tmp_path / "x").resolve()


def test_default_root_is_local_appdata_getthatvid(monkeypatch):
    monkeypatch.delenv("GETTHATVID_HOME")
    root = paths.app_paths().root
    assert root.name == "GetThatVid"
    assert "Roaming" not in root.parts  # local, not roaming, app data


def test_layout_and_ensure(tmp_path):
    p = paths.app_paths(tmp_path / "home")
    assert not p.root.exists()  # app_paths() never creates anything
    assert p.ensure() is p
    assert p.logs_dir.is_dir() and p.runtime_dir.is_dir()
    assert p.settings_file == p.root / "settings.json"
    assert p.db_file == p.root / "getthatvid.db"
    p.ensure()  # idempotent


def test_default_download_dir_uses_known_folder(monkeypatch):
    monkeypatch.setattr(platformdirs, "user_downloads_dir", lambda: r"D:\Moved\Downloads")
    assert paths.default_download_dir() == Path(r"D:\Moved\Downloads")


def test_default_download_dir_falls_back_when_lookup_fails(monkeypatch, caplog):
    def boom():
        raise OSError("shell unavailable")

    monkeypatch.setattr(platformdirs, "user_downloads_dir", boom)
    assert paths.default_download_dir() == Path.home() / "Downloads"
    assert "Downloads folder" in caplog.text
