"""M4.5: the free disk space check, the rules. The worker is checked in
integration/test_diskspace_worker.py, the options panel in ui/test_ui_diskspace.py."""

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


def test_space_check_reads_well():
    check = SpaceCheck(needed=3 * GB, free=GB, drive="D:")
    assert check.message == (
        "Not enough free space on D:: this needs about 3.0 GB and 1.0 GB is free."
    )
