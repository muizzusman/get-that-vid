"""M6.1: the exe's icon and version details, and printing from a windowed exe."""

import importlib.util
import struct
import sys
from pathlib import Path

import pytest

from getthatvid import console, diagnose
from getthatvid.__main__ import main
from getthatvid.core.binaries import Binaries

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def resources():
    spec = importlib.util.spec_from_file_location("resources", ROOT / "packaging" / "resources.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        ("0.1.0.dev0", (0, 1, 0, 0)),
        ("1.0.0rc1", (1, 0, 0, 0)),
        ("1.2", (1, 2, 0, 0)),
        ("1.2.3.4", (1, 2, 3, 4)),
    ],
)
def test_version_tuple(resources, version, expected):
    assert resources.version_tuple(version) == expected


def test_version_tuple_rejects_text(resources):
    with pytest.raises(ValueError, match="version"):
        resources.version_tuple("dev")


def test_icon_has_every_size(resources, tmp_path):
    from PySide6.QtGui import QImage

    svg = ROOT / "src" / "getthatvid" / "ui" / "assets" / "app-icon.svg"
    data = resources.write_icon(svg, tmp_path / "new" / "app.ico").read_bytes()
    assert struct.unpack_from("<HHH", data) == (0, 1, len(resources.ICON_SIZES))
    end = 6 + 16 * len(resources.ICON_SIZES)
    for i, size in enumerate(resources.ICON_SIZES):
        width, height, _, _, _, bits, length, offset = struct.unpack_from(
            "<BBBBHHII", data, 6 + 16 * i
        )
        assert (width or 256, height or 256, bits) == (size, size, 32)
        assert offset == end
        end += length
        # A one-image .ico of this entry must decode, with a see-through corner.
        entry = struct.pack("<HHH", 0, 1, 1) + struct.pack(
            "<BBBBHHII", width, height, 0, 0, 1, 32, length, 22
        )
        image = QImage.fromData(entry + data[offset : offset + length], "ICO")
        assert (image.width(), image.height()) == (size, size)
        assert image.pixelColor(0, 0).alpha() < 128
        if size >= 32:  # smaller ones are too blurred to sample; same code draws them
            # Right way up: teal badge above the arrow, then the arrow's white shaft.
            assert image.pixelColor(size // 2, size // 10).lightness() < 150
            assert image.pixelColor(size // 2, size * 3 // 10).lightness() > 200
    assert end == len(data)


def test_diagnose_without_a_console_writes_a_file(monkeypatch, isolated_app_home):
    monkeypatch.setattr(diagnose, "find_binaries", lambda *a, **k: Binaries(None, None, None))
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(console, "attach", lambda: False)
    assert main(["--diagnose"]) == 1
    text = (isolated_app_home / "logs" / "diagnose.txt").read_text("utf-8")
    assert "ffmpeg was not found" in text


def test_the_window_never_borrows_a_console(monkeypatch):
    import getthatvid.app

    attached = []
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(console, "attach", lambda: attached.append(1))
    monkeypatch.setattr(getthatvid.app, "run_gui", lambda initial_url=None: 0)
    assert main(["https://youtu.be/dQw4w9WgXcQ"]) == 0
    assert not attached


def test_attach_does_nothing_when_output_works():
    assert console.attach() is True
