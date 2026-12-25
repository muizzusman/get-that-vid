"""M6.2: downloading the pinned ffmpeg and Deno."""

import hashlib
import importlib.util
import re
import sys
import zipfile
from dataclasses import replace
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def fb():
    path = ROOT / "packaging" / "fetch_binaries.py"
    spec = importlib.util.spec_from_file_location("fetch_binaries", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up
    spec.loader.exec_module(module)
    yield module
    del sys.modules[spec.name]


@pytest.fixture
def item(fb, tmp_path):
    """A pretend release, served from a file:// address."""

    def make(version="1", **files) -> object:
        zip_path = tmp_path / f"release-{version}.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            for name, text in (files or {"tool.exe": "exe", "a.dll": "dll"}).items():
                zf.writestr(f"tool-{version}/bin/{name}", text)
            zf.writestr(f"tool-{version}/LICENSE", "licence")
            zf.writestr(f"tool-{version}/doc/manual.html", "not needed")
        digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
        rename = (("LICENSE", "tool-LICENSE.txt"),)
        files_wanted = ("*/bin/*", "*/LICENSE")
        return fb.Download("tool", version, zip_path.as_uri(), digest, files_wanted, rename)

    return make


def names(folder: Path) -> set[str]:
    return {p.name for p in folder.iterdir()}


def test_only_the_wanted_files_are_unpacked(fb, item, tmp_path):
    out = tmp_path / "bin"
    assert fb.fetch([item()], out, tmp_path / "dl") is True
    assert names(out) == {"tool.exe", "a.dll", "tool-LICENSE.txt", "manifest.json"}
    assert (out / "tool.exe").read_text() == "exe"


def test_a_second_run_downloads_nothing(fb, item, tmp_path, monkeypatch):
    out, release = tmp_path / "bin", item()
    fb.fetch([release], out, tmp_path / "dl")
    monkeypatch.setattr(fb, "download", lambda *a: pytest.fail("downloaded again"))
    assert fb.fetch([release], out, tmp_path / "dl") is False


def test_a_deleted_file_comes_back(fb, item, tmp_path):
    out, release = tmp_path / "bin", item()
    fb.fetch([release], out, tmp_path / "dl")
    (out / "a.dll").unlink()
    assert fb.fetch([release], out, tmp_path / "dl") is True
    assert (out / "a.dll").is_file()


def test_a_wrong_checksum_changes_nothing(fb, item, tmp_path):
    out = tmp_path / "bin"
    fb.fetch([item()], out, tmp_path / "dl")
    before = {p.name: p.read_bytes() for p in out.iterdir()}
    bad = replace(item(version="2"), sha256="0" * 64)
    with pytest.raises(ValueError, match="wrong SHA-256"):
        fb.fetch([bad], out, tmp_path / "dl")
    assert {p.name: p.read_bytes() for p in out.iterdir()} == before
    assert not list((tmp_path / "dl").glob("tool-2*"))


def test_a_new_version_removes_the_old_ones_files_only(fb, item, tmp_path):
    out = tmp_path / "bin"
    fb.fetch([item()], out, tmp_path / "dl")
    (out / "mine.txt").write_text("not from here")
    fb.fetch([item("2", **{"tool.exe": "new", "b.dll": "dll"})], out, tmp_path / "dl")
    assert names(out) == {"tool.exe", "b.dll", "tool-LICENSE.txt", "manifest.json", "mine.txt"}
    assert (out / "tool.exe").read_text() == "new"


def test_a_changed_zip_layout_is_an_error(fb, item, tmp_path):
    release = replace(item(), files=("*/program/*.exe", "*/LICENSE"))
    with pytest.raises(ValueError, match="layout"):
        fb.fetch([release], tmp_path / "bin", tmp_path / "dl")


def test_pins_are_exact_and_named_in_the_notice(fb):
    notice = (ROOT / "third_party" / "NOTICE.md").read_text("utf-8")
    for pin in fb.PINNED:
        assert pin.url.startswith("https://github.com/") and pin.version in pin.url
        assert re.fullmatch(r"[0-9a-f]{64}", pin.sha256)
        assert re.search(rf"{pin.name} {re.escape(pin.version)}\b", notice, re.IGNORECASE)
