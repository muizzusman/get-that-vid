"""M4.5: a real worker stops early when the drive is too full."""

from getthatvid.core.jobspec import ClipRange, JobSpec
from localyt import VID, make_info, needs_ffmpeg
from test_worker import _job, _run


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
