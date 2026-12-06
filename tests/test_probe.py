"""M1.3: metadata fetch, with yt-dlp faked (offline) plus real network checks."""

import threading
import time
from typing import ClassVar

import pytest
from yt_dlp.utils import DownloadError

from getthatvid.core import probe
from getthatvid.core.models import LiveStatus, PlaylistEntry, VideoInfo
from getthatvid.core.probe import ProbeCancelled, ProbeError, list_playlist, probe_video

V = "dQw4w9WgXcQ"
PL = "PLrAXtmErZgOeiKm4sgNOknGvNjby9efdf"


class FakeYDL:
    """Stands in for yt_dlp.YoutubeDL; records options and calls."""

    instances: ClassVar[list["FakeYDL"]] = []
    result: object = None
    error: Exception | None = None

    def __init__(self, opts):
        self.opts = opts
        self.calls = []
        self.entered = self.exited = False
        FakeYDL.instances.append(self)

    def __enter__(self):
        self.entered = True
        return self

    def __exit__(self, *exc):
        self.exited = True

    def extract_info(self, url, download=True, process=True):
        self.calls.append({"url": url, "download": download, "process": process})
        if FakeYDL.error:
            raise FakeYDL.error
        return FakeYDL.result


@pytest.fixture
def fake_ydl(monkeypatch):
    FakeYDL.instances, FakeYDL.result, FakeYDL.error = [], None, None
    monkeypatch.setattr(probe.yt_dlp, "YoutubeDL", FakeYDL)
    return FakeYDL


def video_info(**over):
    info = {
        "id": V,
        "title": "Test video",
        "webpage_url": f"https://www.youtube.com/watch?v={V}",
        "channel": "Chan",
        "channel_id": "UC" + "x" * 22,
        "duration": 212.5,
        "upload_date": "20091025",
        "view_count": 123,
        "live_status": "not_live",
        "availability": "public",
        "age_limit": 0,
        "formats": [{"format_id": "18"}],
    }
    info.update(over)
    return info


def flat(n, prefix="v"):
    return {
        "_type": "url",
        "id": f"{prefix}{n:010d}"[:11],
        "title": f"Video {n}",
        "url": f"https://www.youtube.com/watch?v={prefix}{n:010d}"[:54],
        "duration": 60 + n,
    }


# --- probe_video --------------------------------------------------------------


def test_probe_video_returns_typed_info(fake_ydl):
    fake_ydl.result = video_info()
    info = probe_video(f"https://youtu.be/{V}?si=junk&list={PL}")
    assert isinstance(info, VideoInfo)
    assert (info.id, info.title, info.channel, info.duration) == (V, "Test video", "Chan", 212.5)
    assert info.source_url == f"https://www.youtube.com/watch?v={V}"  # canonical, no list
    assert info.raw["formats"] == [{"format_id": "18"}]

    ydl = fake_ydl.instances[0]
    assert ydl.opts["noplaylist"] is True
    assert ydl.opts["socket_timeout"] == probe.SOCKET_TIMEOUT_S
    assert ydl.calls == [
        {"url": f"https://www.youtube.com/watch?v={V}", "download": False, "process": True}
    ]


def test_probe_video_passes_binary_options(fake_ydl):
    fake_ydl.result = video_info()
    opts = {"js_runtimes": {"deno": {"path": r"C:\b\deno.exe"}}, "ffmpeg_location": "x"}
    probe_video(V, base_opts=opts)
    assert fake_ydl.instances[0].opts["js_runtimes"] == opts["js_runtimes"]


def test_probe_video_wraps_errors_without_ansi(fake_ydl):
    fake_ydl.error = DownloadError("\x1b[0;31mERROR:\x1b[0m [youtube] x: Private video")
    with pytest.raises(ProbeError, match=r"^\[youtube\] x: Private video$"):
        probe_video(V)


def test_probe_video_rejects_non_video_links(fake_ydl):
    with pytest.raises(ValueError, match="needs a video link"):
        probe_video(f"https://www.youtube.com/playlist?list={PL}")


def test_probe_video_rejects_playlist_result(fake_ydl):
    fake_ydl.result = {"_type": "playlist", "id": PL, "entries": []}
    with pytest.raises(ProbeError, match="single video"):
        probe_video(V)


def test_video_info_handles_float_and_missing_fields():
    info = VideoInfo.from_info(
        {"id": V, "duration": 61.7, "live_status": "weird_new_value"}, "https://x"
    )
    assert info.title == V
    assert info.duration == 61.7
    assert info.live_status is LiveStatus.UNKNOWN
    assert info.webpage_url == "https://x"


def test_short_detected_from_source_url():
    info = VideoInfo.from_info(
        {"id": V, "original_url": f"https://www.youtube.com/shorts/{V}"}, "https://x"
    )
    assert info.is_short


# --- list_playlist ------------------------------------------------------------


def test_listing_is_flat_lazy_and_typed(fake_ydl):
    pulled = []

    def entries():
        for n in range(1, 6):
            pulled.append(n)
            yield flat(n)

    fake_ydl.result = {"_type": "playlist", "id": PL, "title": "My list", "playlist_count": 5,
                       "entries": entries()}  # fmt: skip
    with list_playlist(f"https://www.youtube.com/playlist?list={PL}&si=x") as listing:
        assert listing.header.title == "My list"
        assert listing.header.count == 5
        assert pulled == []  # nothing fetched until iterated
        first = next(iter(listing))
        assert isinstance(first, PlaylistEntry)
        assert (first.index, first.title) == (1, "Video 1")
        assert pulled == [1]

    ydl = fake_ydl.instances[0]
    assert ydl.opts["extract_flat"] == "in_playlist"
    assert ydl.opts["lazy_playlist"] is True
    assert ydl.calls[0] == {
        "url": f"https://www.youtube.com/playlist?list={PL}",
        "download": False,
        "process": False,
    }
    assert ydl.exited  # closed by the context manager


def test_video_link_with_list_lists_the_playlist(fake_ydl):
    fake_ydl.result = {"_type": "playlist", "id": PL, "entries": []}
    list_playlist(f"https://www.youtube.com/watch?v={V}&list={PL}").close()
    assert fake_ydl.instances[0].calls[0]["url"] == f"https://www.youtube.com/playlist?list={PL}"


def test_plain_video_link_cannot_be_listed(fake_ydl):
    with pytest.raises(ValueError, match="playlist or channel"):
        list_playlist(f"https://youtu.be/{V}")


def test_channel_lists_its_tab(fake_ydl):
    fake_ydl.result = {"_type": "playlist", "id": "UC", "entries": []}
    list_playlist("https://www.youtube.com/@BlenderOfficial").close()
    assert (
        fake_ydl.instances[0].calls[0]["url"] == "https://www.youtube.com/@BlenderOfficial/videos"
    )


def test_non_video_entries_skipped_and_indexes_contiguous(fake_ydl):
    entries = [flat(1), {"_type": "url", "id": "UC_nested_playlist_id"}, None, flat(2)]
    fake_ydl.result = {"_type": "playlist", "id": PL, "entries": iter(entries)}
    with list_playlist(f"https://www.youtube.com/playlist?list={PL}") as listing:
        got = list(listing)
    assert [(e.index, e.title) for e in got] == [(1, "Video 1"), (2, "Video 2")]


def test_unavailable_entries_flagged():
    private = PlaylistEntry.from_flat({"id": V, "title": "[Private video]"}, 1)
    assert private.is_unavailable
    assert not PlaylistEntry.from_flat({"id": V, "title": "Fine"}, 1).is_unavailable


def test_limit_caps_entries(fake_ydl):
    fake_ydl.result = {"_type": "playlist", "id": "RD", "entries": (flat(n) for n in range(1, 999))}
    with list_playlist(f"https://www.youtube.com/watch?v={V}&list=RD{V}", limit=3) as listing:
        assert len(list(listing)) == 3
    assert fake_ydl.instances[0].opts["playlistend"] == 3


def test_cancel_stops_listing(fake_ydl):
    cancel = threading.Event()
    fake_ydl.result = {"_type": "playlist", "id": PL, "entries": (flat(n) for n in range(1, 99))}
    got = []
    with (
        list_playlist(f"https://www.youtube.com/playlist?list={PL}", cancel=cancel) as listing,
        pytest.raises(ProbeCancelled),
    ):
        for entry in listing:
            got.append(entry)
            if len(got) == 2:
                cancel.set()
    assert len(got) == 2


def test_error_while_paging_becomes_probe_error(fake_ydl):
    def entries():
        yield flat(1)
        raise DownloadError("ERROR: network went away")

    fake_ydl.result = {"_type": "playlist", "id": PL, "entries": entries()}
    with list_playlist(f"https://www.youtube.com/playlist?list={PL}") as listing:
        it = iter(listing)
        next(it)
        with pytest.raises(ProbeError, match="network went away"):
            next(it)


def test_failed_start_closes_ytdlp(fake_ydl):
    fake_ydl.error = DownloadError("ERROR: This playlist does not exist")
    with pytest.raises(ProbeError, match="does not exist"):
        list_playlist(f"https://www.youtube.com/playlist?list={PL}")
    assert fake_ydl.instances[0].exited


def test_non_playlist_result_rejected_and_closed(fake_ydl):
    fake_ydl.result = video_info()
    with pytest.raises(ProbeError, match="didn't return a playlist"):
        list_playlist(f"https://www.youtube.com/playlist?list={PL}")
    assert fake_ydl.instances[0].exited


# --- real YouTube (run with: pytest --network) --------------------------------

BIG_PLAYLIST = "https://www.youtube.com/playlist?list=UUSMOQeBJ2RAnuFungnQOxLg"  # Blender uploads
TEST_VIDEO = "https://www.youtube.com/watch?v=aqz-KE-bpKQ"  # Big Buck Bunny 4K, Blender


@pytest.mark.network
def test_network_probe_real_video():
    from getthatvid.core.binaries import find_binaries

    info = probe_video(TEST_VIDEO, base_opts=find_binaries().ytdlp_options())
    assert info.id == "aqz-KE-bpKQ"
    assert info.duration and info.duration > 60
    heights = {f.get("height") for f in info.raw["formats"] if f.get("height")}
    assert max(heights) >= 2160  # JS challenges solved: 4K formats present


@pytest.mark.network
@pytest.mark.slow
def test_network_500_video_playlist_lists_in_under_5s():
    start = time.perf_counter()
    with list_playlist(BIG_PLAYLIST, limit=500) as listing:
        entries = list(listing)
    elapsed = time.perf_counter() - start
    assert len(entries) == 500
    assert len({e.id for e in entries}) == 500
    assert elapsed < 5, f"took {elapsed:.1f}s"


def test_shorts_link_keeps_short_flag_through_probe(fake_ydl):
    # probe_video fetches the plain watch URL; the /shorts/ hint must survive.
    fake_ydl.result = video_info(width=1920, height=1080, duration=600)
    info = probe_video(f"https://www.youtube.com/shorts/{V}")
    assert info.is_short
    assert fake_ydl.instances[0].calls[0]["url"] == f"https://www.youtube.com/watch?v={V}"


def test_vertical_and_short_duration_detected_as_short():
    vertical = VideoInfo.from_info({"id": V, "width": 1080, "height": 1920, "duration": 45}, "u")
    long_vertical = VideoInfo.from_info(
        {"id": V, "width": 1080, "height": 1920, "duration": 600}, "u"
    )
    assert vertical.is_short
    assert not long_vertical.is_short
