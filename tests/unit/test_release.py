"""M6.4: the release workflow's own script."""

import hashlib
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def release():
    spec = importlib.util.spec_from_file_location("release", ROOT / "scripts" / "release.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("tag", "version"),
    [("v1.0.0", "1.0.0"), ("v1.0.0-rc1", "1.0.0rc1"), ("v0.9.1b2", "0.9.1b2")],
)
def test_matching_tags(release, tag, version):
    assert release.check_tag(tag, version) == version


@pytest.mark.parametrize("tag", ["v1.0.1", "1.0.0", "v1.0", "v1.0.0-rc1", "v1.0.0.dev0", "vnext"])
def test_other_tags_stop_the_release(release, tag):
    with pytest.raises(SystemExit):
        release.check_tag(tag, "1.0.0")


def test_titles_are_grouped_for_users(release):
    groups = release.group_titles(
        [
            "Add the installer (M6.3) (#37)",
            "Fix clips without ffmpeg (#36)",
            "feat(queue): pause all downloads",
            "fix!: keep subtitles",
            "ci: faster builds",
            "docs: typo",
        ]
    )
    assert groups == {
        "Changed": ["Add the installer (#37)"],
        "Fixed": ["Fix clips without ffmpeg (#36)", "Keep subtitles"],
        "New": ["Pause all downloads"],
    }


def test_notes(release):
    text = release.notes("v1.1.0-rc1", ["feat: dark mode", "ci: x"])
    assert text.startswith("### New\n\n- Dark mode\n\n## Install\n")
    assert "GetThatVid-Setup-1.1.0rc1.exe" in text and "Run anyway" in text
    assert "first release" in release.notes("v1.0.0", None)
    assert release.notes("v1.0.1", ["ci: x"]).startswith("Small internal changes.")


def test_sums_match_sha256sum(release, tmp_path):
    (tmp_path / "a.exe").write_bytes(b"abc")
    digest = hashlib.sha256(b"abc").hexdigest()
    assert release.sums([tmp_path / "a.exe"]) == f"{digest}  a.exe\n"


def test_the_saved_ffmpeg_source_is_the_one_in_the_notice(release):
    notice = (ROOT / "third_party" / "NOTICE.md").read_text("utf-8")
    assert f"FFmpeg {release.FFMPEG_VERSION} " in notice
    assert f"FFmpeg/commit/{release.FFMPEG_COMMIT[:10]}>" in notice
