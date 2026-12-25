"""M1.1: settings load leniently, keep unknown keys, and save atomically."""

import json
import logging
from pathlib import Path

import pytest

from getthatvid import config
from getthatvid.config import (
    SCHEMA_VERSION,
    CookieSource,
    Settings,
    Theme,
    load_settings,
    save_settings,
)


@pytest.fixture
def settings_file(tmp_path) -> Path:
    return tmp_path / "settings.json"


def write_json(path: Path, data) -> None:
    path.write_text(json.dumps(data), encoding="utf-8")


# --- defaults and round trip ------------------------------------------------


def test_missing_file_gives_defaults_without_warning(settings_file, caplog):
    assert load_settings(settings_file) == Settings()
    assert caplog.records == []


def test_defaults_match_decisions():
    s = Settings()
    assert s.download_folder == ""  # follow the Windows Downloads folder (D26)
    assert s.filename_template == "%(title)s [%(id)s]"  # D11
    assert s.parallel_downloads == 2
    assert (s.playlist_delay_enabled, s.playlist_delay_min_s, s.playlist_delay_max_s) == (
        True,
        2.0,
        5.0,
    )  # D23
    assert s.crash_reports is None  # not asked yet
    assert s.theme is Theme.SYSTEM


def test_round_trip(settings_file):
    s = Settings(
        download_folder=r"E:\Videos",
        theme=Theme.DARK,
        parallel_downloads=4,
        cookies_source=CookieSource.FIREFOX,
        crash_reports=True,
        playlist_delay_min_s=1.5,
    )
    assert save_settings(s, settings_file)
    assert load_settings(settings_file) == s


def test_saved_file_is_readable_json_with_version(settings_file):
    save_settings(Settings(theme=Theme.LIGHT), settings_file)
    data = json.loads(settings_file.read_text(encoding="utf-8"))
    assert data["schema_version"] == SCHEMA_VERSION
    assert data["theme"] == "light"  # enums stored as plain strings


def test_download_dir_follows_downloads_when_empty(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "default_download_dir", lambda: tmp_path / "DL")
    assert Settings().download_dir() == tmp_path / "DL"
    assert Settings(download_folder=r"E:\V").download_dir() == Path(r"E:\V")


# --- corrupt and invalid input ----------------------------------------------


@pytest.mark.parametrize("content", ["{not json", "[1, 2, 3]", '"just a string"', ""])
def test_corrupt_file_falls_back_with_warning_and_is_kept(settings_file, caplog, content):
    settings_file.write_text(content, encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        assert load_settings(settings_file) == Settings()
    assert "corrupt" in caplog.text
    backups = list(settings_file.parent.glob("settings.json.corrupt-*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == content


@pytest.mark.parametrize(
    ("key", "bad_value"),
    [
        ("theme", "purple"),
        ("parallel_downloads", 0),
        ("parallel_downloads", 99),
        ("parallel_downloads", 2.5),
        ("parallel_downloads", True),  # bool is not a number here
        ("playlist_delay_max_s", -1),
        ("playlist_delay_max_s", "5"),
        ("close_to_tray", "yes"),
        ("close_to_tray", 1),
        ("crash_reports", "maybe"),
        ("download_folder", 42),
    ],
)
def test_invalid_field_uses_default_and_keeps_others(settings_file, caplog, key, bad_value):
    write_json(settings_file, {key: bad_value, "notifications": False})
    s = load_settings(settings_file)
    assert getattr(s, key) == getattr(Settings(), key)
    assert s.notifications is False  # the valid field still loaded
    assert f"Ignoring invalid setting {key}" in caplog.text


def test_int_accepted_for_float_field(settings_file):
    write_json(settings_file, {"playlist_delay_min_s": 1, "playlist_delay_max_s": 3})
    s = load_settings(settings_file)
    assert (s.playlist_delay_min_s, s.playlist_delay_max_s) == (1.0, 3.0)
    assert isinstance(s.playlist_delay_min_s, float)


def test_delay_min_greater_than_max_is_swapped(settings_file, caplog):
    write_json(settings_file, {"playlist_delay_min_s": 9, "playlist_delay_max_s": 3})
    s = load_settings(settings_file)
    assert (s.playlist_delay_min_s, s.playlist_delay_max_s) == (3.0, 9.0)
    assert "swapping" in caplog.text


# --- unknown keys and versions ----------------------------------------------


def test_unknown_keys_are_kept_on_save(settings_file):
    write_json(settings_file, {"theme": "dark", "future_feature": {"a": 1}, "zzz": [1]})
    s = load_settings(settings_file)
    assert s.extra == {"future_feature": {"a": 1}, "zzz": [1]}
    s.parallel_downloads = 3
    save_settings(s, settings_file)
    data = json.loads(settings_file.read_text(encoding="utf-8"))
    assert data["future_feature"] == {"a": 1}
    assert data["zzz"] == [1]
    assert data["parallel_downloads"] == 3
    assert data["theme"] == "dark"


def test_newer_schema_loads_known_fields_with_warning(settings_file, caplog):
    write_json(settings_file, {"schema_version": SCHEMA_VERSION + 5, "theme": "dark"})
    s = load_settings(settings_file)
    assert s.theme is Theme.DARK
    assert "newer version" in caplog.text


def test_migrations_run_in_order(settings_file, monkeypatch):
    calls = []

    def v1_to_v2(d):
        calls.append(1)
        d["theme"] = d.pop("colour_scheme")
        return d

    def v2_to_v3(d):
        calls.append(2)
        d["parallel_downloads"] = d.pop("threads")
        return d

    monkeypatch.setattr(config, "SCHEMA_VERSION", 3)
    monkeypatch.setattr(config, "MIGRATIONS", {1: v1_to_v2, 2: v2_to_v3})
    write_json(settings_file, {"schema_version": 1, "colour_scheme": "light", "threads": 4})
    s = load_settings(settings_file)
    assert calls == [1, 2]
    assert s.theme is Theme.LIGHT
    assert s.parallel_downloads == 4


# --- atomic save --------------------------------------------------------------


def test_interrupted_save_leaves_old_file_intact(settings_file, monkeypatch, caplog):
    save_settings(Settings(theme=Theme.DARK), settings_file)
    original = settings_file.read_bytes()

    def crash_on_replace(self, target):
        raise OSError("power cut")

    monkeypatch.setattr(Path, "replace", crash_on_replace)
    assert save_settings(Settings(theme=Theme.LIGHT), settings_file) is False
    monkeypatch.undo()

    assert settings_file.read_bytes() == original
    assert "Could not save settings" in caplog.text
    assert list(settings_file.parent.glob("*.tmp")) == []  # temp file cleaned up


def test_failed_write_leaves_old_file_intact(settings_file, monkeypatch):
    save_settings(Settings(theme=Theme.DARK), settings_file)
    original = settings_file.read_bytes()

    def bad_fsync(fd):
        raise OSError("disk full")

    monkeypatch.setattr(config.os, "fsync", bad_fsync)
    assert save_settings(Settings(theme=Theme.LIGHT), settings_file) is False
    assert settings_file.read_bytes() == original
    assert list(settings_file.parent.glob("*.tmp")) == []


def test_save_creates_missing_folder(tmp_path):
    target = tmp_path / "new" / "deeper" / "settings.json"
    assert save_settings(Settings(), target)
    assert target.exists()
