"""M1.2: ``getthatvid --diagnose``."""

import io
import subprocess
import sys
from pathlib import Path

from getthatvid import diagnose
from getthatvid.core.binaries import Binaries, Binary, Source, Tool


def all_found() -> Binaries:
    return Binaries(
        Binary(Tool.FFMPEG, Path(r"C:\b\ffmpeg.exe"), Source.BUNDLED, "9.0.2"),
        Binary(Tool.FFPROBE, Path(r"C:\b\ffprobe.exe"), Source.BUNDLED, "9.0.2"),
        Binary(Tool.DENO, Path(r"C:\b\deno.exe"), Source.BUNDLED, "2.9.5"),
    )


def test_report_lists_versions_and_exits_zero(monkeypatch):
    monkeypatch.setattr(diagnose, "find_binaries", lambda *a, **k: all_found())
    out = io.StringIO()
    assert diagnose.run(out) == 0
    text = out.getvalue()
    for expected in ("Get That Vid", "yt-dlp", "yt-dlp-ejs", "9.0.2", "2.9.5", "[bundled]"):
        assert expected in text
    assert "All required programs found." in text


def test_report_flags_missing_and_exits_one(monkeypatch):
    monkeypatch.setattr(diagnose, "find_binaries", lambda *a, **k: Binaries(None, None, None))
    out = io.StringIO()
    assert diagnose.run(out) == 1
    assert "ffmpeg was not found" in out.getvalue()
    assert "NOT FOUND" in out.getvalue()


def test_report_uses_binaries_dir_setting(monkeypatch, isolated_app_home):
    from getthatvid.config import Settings, save_settings
    from getthatvid.paths import app_paths

    save_settings(Settings(binaries_dir=r"D:\tools"), app_paths().settings_file)
    seen = {}

    def fake_find(override_dir=None, *a, **k):
        seen["override"] = override_dir
        return all_found()

    monkeypatch.setattr(diagnose, "find_binaries", fake_find)
    diagnose.run(io.StringIO())
    assert seen["override"] == r"D:\tools"


def test_diagnose_cli_does_not_import_qt():
    code = (
        "import sys\n"
        "from getthatvid.__main__ import main\n"
        "main(['--diagnose'])\n"
        "assert 'PySide6.QtWidgets' not in sys.modules, 'Qt was imported for --diagnose'\n"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "ffmpeg" in result.stdout
