"""M4.5: the free disk space check, in the options panel and in the worker."""

import pytest

from getthatvid.core import diskspace
from getthatvid.core.diskspace import (
    NotEnoughSpace,
    SpaceCheck,
    check_space,
    free_bytes,
    info_size,
    make_space_pp,
    needed_bytes,
    partial_bytes,
)
from getthatvid.core.errors import ErrorCode, classify
from getthatvid.core.jobspec import ClipRange, JobSpec
from localyt import make_info, needs_ffmpeg
from test_ui_options import ui  # noqa: F401  (the ui fixture)
from test_worker import VID, _job, _run

GB = 1024**3


# --- the rules ----------------------------------------------------------------------------


def test_needed_bytes_adds_a_margin_for_merging():
    assert needed_bytes(1000) == 1100
    assert needed_bytes(None) is None and needed_bytes(0) is None


def test_check_space(tmp_path):
    ok = check_space(tmp_path, 1 * GB, free=2 * GB)
    assert ok is not None and ok.ok
    short = check_space(tmp_path, 1 * GB, free=GB)  # 1.1 GB needed
    assert short is not None and not short.ok
    assert short.message.startswith(f"Not enough free space on {tmp_path.drive}: this needs about")
    # A resumed download only needs the rest.
    assert check_space(tmp_path, 1 * GB, free=GB, already=GB // 2).ok
    # Never block on a guess.
    assert check_space(tmp_path, None, free=0) is None


def test_free_space_of_a_folder_that_doesnt_exist_yet(tmp_path):
    free = free_bytes(tmp_path / "not" / "yet")
    assert isinstance(free, int) and free > 0
    assert check_space(tmp_path / "new", 1000) is not None


def test_info_size_from_the_chosen_formats():
    two = {"requested_formats": [{"filesize": 300}, {"filesize_approx": 100}], "duration": 100}
    assert info_size(two) == 400
    assert info_size(two, clip=(10, 35)) == 100  # a quarter of the video
    assert info_size({"filesize": 50}) == 50
    assert info_size({"requested_formats": [{"filesize": 300}, {}]}) is None  # one unknown


def test_partial_bytes_counts_only_this_download(tmp_path):
    (tmp_path / "Clip [abc].f137.mp4.part").write_bytes(b"x" * 10)
    (tmp_path / "Clip [abc].f140.m4a.part").write_bytes(b"x" * 5)
    (tmp_path / "Clip [abc].mp4").write_bytes(b"x" * 99)  # finished file: not partial
    (tmp_path / "Other [zzz].mp4.part").write_bytes(b"x" * 7)
    assert partial_bytes(tmp_path, "Clip [abc]") == 15
    assert partial_bytes(tmp_path, "Nothing") is None


def test_the_postprocessor_stops_a_download_that_wont_fit(tmp_path, monkeypatch):
    monkeypatch.setattr(diskspace, "free_bytes", lambda folder: 1000)
    pp = make_space_pp(tmp_path, "Video [x]", None)
    with pytest.raises(NotEnoughSpace) as caught:
        pp.run({"requested_formats": [{"filesize": 5000}]})
    assert classify(caught.value).code is ErrorCode.DISK_FULL
    assert pp.run({"filesize": 500}) == ([], {"filesize": 500})
    assert pp.run({"is_live": True, "filesize": 10**12})[0] == []  # live: no end, no estimate
    assert pp.run({}) == ([], {})  # size unknown: go ahead


# --- end to end in a real worker -----------------------------------------------------------


def _huge(info: dict) -> dict:
    for f in info["formats"]:
        f["filesize"] = 10**16  # 10 PB: no drive has that free
    return info


@needs_ffmpeg
def test_worker_fails_early_when_the_drive_is_too_full(server, media, tmp_path):
    out = tmp_path / "out"
    spec = JobSpec(video_id=VID, title="Too big")
    events, code = _run(_job(spec, out, _huge(make_info(server, media))), tmp_path)
    assert code == 1
    (error,) = [e["error"] for e in events if e["event"] == "error"]
    assert error["code"] == "DISK_FULL" and "Not enough free space" in error["message"]
    assert not [e for e in events if e.get("phase", "").startswith("downloading")]
    assert not out.exists() or not any(out.iterdir())


@needs_ffmpeg
def test_download_anyway_skips_the_check(server, media, tmp_path):
    spec = JobSpec(video_id=VID, title="Big", skip_space_check=True, clip=ClipRange(0, 1))
    events, code = _run(_job(spec, tmp_path / "out", _huge(make_info(server, media))), tmp_path)
    assert code == 0, events


# --- the options panel -----------------------------------------------------------------------


@pytest.fixture
def space(ui, tmp_path, monkeypatch):  # noqa: F811
    state = {"free": 10 * GB, "asked": [], "answer": True}
    monkeypatch.setattr(diskspace, "free_bytes", lambda folder: state["free"])
    ui.panel.download_dir = lambda: tmp_path
    ui.panel.confirm_space = lambda message: state["asked"].append(message) or state["answer"]
    ui.show()
    return state


def _size(u) -> float:
    u.panel.refresh()
    size = u.panel.current_plan.size_bytes
    assert size, "the fixture video should have file sizes"
    return size


def test_enough_space_says_nothing(ui, space):  # noqa: F811
    _size(ui)
    assert ui.footer.space_warning.isHidden()
    ui.footer.download_button.click()
    assert space["asked"] == [] and not ui.queued[0].skip_space_check


def test_too_little_space_warns_and_asks(ui, space):  # noqa: F811
    space["free"] = int(_size(ui) / 2)
    ui.panel.refresh()
    assert not ui.footer.space_warning.isHidden()
    assert ui.footer.space_warning.text().startswith("Not enough free space")
    assert ui.footer.download_button.isEnabled()  # a warning, not a block
    space["answer"] = False
    ui.footer.download_button.click()
    assert len(space["asked"]) == 1 and ui.queued == []
    space["answer"] = True
    ui.footer.download_button.click()
    assert ui.queued[0].skip_space_check


def test_a_smaller_choice_clears_the_warning(ui, space):  # noqa: F811
    space["free"] = int(_size(ui) / 2)
    ui.panel.refresh()
    assert not ui.footer.space_warning.isHidden()
    space["free"] = 10**15
    ui.panel.refresh()
    assert ui.footer.space_warning.isHidden()


def test_no_check_without_a_folder(ui):  # noqa: F811
    ui.show()
    ui.panel.refresh()
    assert ui.panel.space is None and ui.footer.space_warning.isHidden()


def test_space_check_reads_well():
    check = SpaceCheck(needed=3 * GB, free=GB, drive="D:")
    assert check.message == (
        "Not enough free space on D:: this needs about 3.0 GB and 1.0 GB is free."
    )
