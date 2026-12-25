"""M1.3: recognising and cleaning up YouTube links."""

import pytest

from getthatvid.core.urls import UrlError, UrlKind, parse_start_time, parse_youtube_url

V = "dQw4w9WgXcQ"
PL = "PLrAXtmErZgOeiKm4sgNOknGvNjby9efdf"

# (pasted text, kind, video_id, playlist_id, channel_path, extra flags)
CASES = [
    # plain watch links, with junk parameters dropped
    (f"https://www.youtube.com/watch?v={V}", "video", V, None, None, {}),
    (f"youtube.com/watch?v={V}", "video", V, None, None, {}),
    (f"http://m.youtube.com/watch?v={V}&feature=share", "video", V, None, None, {}),
    (f"https://www.youtube.com/watch?v={V}&pp=ygUEdGVzdA%3D%3D&si=abc", "video", V, None, None, {}),
    (f"https://music.youtube.com/watch?v={V}&si=x", "video", V, None, None, {}),
    (f"  https://www.youtube.com/watch?v={V}\n", "video", V, None, None, {}),
    (f"https://WWW.YouTube.com/watch?v={V}", "video", V, None, None, {}),
    (f"https://www.youtube.com/watch?feature=x&v={V}", "video", V, None, None, {}),
    # timestamps
    (f"https://www.youtube.com/watch?v={V}&t=90", "video", V, None, None, {"start_time": 90}),
    (f"https://youtu.be/{V}?t=1m30s", "video", V, None, None, {"start_time": 90}),
    # short links
    (f"https://youtu.be/{V}", "video", V, None, None, {}),
    (f"https://youtu.be/{V}?si=tracking123", "video", V, None, None, {}),
    (f"youtu.be/{V}?list={PL}", "video", V, PL, None, {}),
    # Shorts, live, embeds
    (f"https://www.youtube.com/shorts/{V}", "video", V, None, None, {"is_short": True}),
    (f"https://youtube.com/shorts/{V}?si=abc", "video", V, None, None, {"is_short": True}),
    (f"https://www.youtube.com/live/{V}?si=x", "video", V, None, None, {"is_live": True}),
    (f"https://www.youtube.com/embed/{V}?start=30", "video", V, None, None, {"start_time": 30}),
    (f"https://www.youtube-nocookie.com/embed/{V}", "video", V, None, None, {}),
    (f"https://www.youtube.com/v/{V}", "video", V, None, None, {}),
    # bare ID
    (V, "video", V, None, None, {}),
    # video inside a playlist: video, with the choice offered
    (f"https://www.youtube.com/watch?v={V}&list={PL}&index=3", "video", V, PL, None, {}),
    # playlists
    (f"https://www.youtube.com/playlist?list={PL}", "playlist", None, PL, None, {}),
    (f"https://www.youtube.com/playlist?list={PL}&si=x", "playlist", None, PL, None, {}),
    (f"https://www.youtube.com/watch?list={PL}", "playlist", None, PL, None, {}),
    ("https://www.youtube.com/playlist?list=WL", "playlist", None, "WL", None, {}),
    # channels: default tab is videos; known tabs kept; other pages map to videos
    ("https://www.youtube.com/@BlenderOfficial", "channel", None, None, "@BlenderOfficial/videos", {}),
    ("https://www.youtube.com/@BlenderOfficial/shorts", "channel", None, None, "@BlenderOfficial/shorts", {}),
    ("https://www.youtube.com/@BlenderOfficial/streams", "channel", None, None, "@BlenderOfficial/streams", {}),
    ("https://www.youtube.com/@BlenderOfficial/featured", "channel", None, None, "@BlenderOfficial/videos", {}),
    ("https://www.youtube.com/@some.name-x/community", "channel", None, None, "@some.name-x/videos", {}),
    (
        "https://www.youtube.com/channel/UCSMOQeBJ2RAnuFungnQOxLg/playlists",
        "channel", None, None, "channel/UCSMOQeBJ2RAnuFungnQOxLg/playlists", {},
    ),
    ("https://www.youtube.com/c/BlenderFoundation", "channel", None, None, "c/BlenderFoundation/videos", {}),
    ("https://www.youtube.com/user/BlenderFoundation/videos", "channel", None, None, "user/BlenderFoundation/videos", {}),
]  # fmt: skip


@pytest.mark.parametrize(("text", "kind", "vid", "plist", "channel", "flags"), CASES)
def test_parse(text, kind, vid, plist, channel, flags):
    u = parse_youtube_url(text)
    assert u.kind is UrlKind(kind)
    assert (u.video_id, u.playlist_id, u.channel_path) == (vid, plist, channel)
    assert u.is_short is flags.get("is_short", False)
    assert u.is_live is flags.get("is_live", False)
    assert u.start_time == flags.get("start_time")


def test_canonical_urls_drop_junk():
    assert (
        parse_youtube_url(f"https://youtu.be/{V}?si=track&t=5").canonical_url
        == f"https://www.youtube.com/watch?v={V}"
    )
    assert (
        parse_youtube_url(f"https://www.youtube.com/shorts/{V}").canonical_url
        == f"https://www.youtube.com/watch?v={V}"
    )
    assert (
        parse_youtube_url(f"https://www.youtube.com/playlist?list={PL}&si=x").canonical_url
        == f"https://www.youtube.com/playlist?list={PL}"
    )
    assert (
        parse_youtube_url("https://www.youtube.com/@BlenderOfficial").canonical_url
        == "https://www.youtube.com/@BlenderOfficial/videos"
    )


def test_video_in_playlist_offers_choice():
    u = parse_youtube_url(f"https://www.youtube.com/watch?v={V}&list={PL}")
    assert u.has_playlist_choice
    assert u.playlist_url == f"https://www.youtube.com/playlist?list={PL}"
    assert not parse_youtube_url(f"https://youtu.be/{V}").has_playlist_choice


def test_mix_and_private_lists_flagged():
    mix = parse_youtube_url(f"https://www.youtube.com/watch?v={V}&list=RD{V}")
    assert mix.is_mix and mix.has_playlist_choice
    assert parse_youtube_url("https://www.youtube.com/playlist?list=WL").needs_sign_in
    assert not parse_youtube_url(f"https://www.youtube.com/playlist?list={PL}").is_mix


@pytest.mark.parametrize(
    ("text", "message_part"),
    [
        ("", "Paste a YouTube link"),
        ("   ", "Paste a YouTube link"),
        ("https://vimeo.com/123456", "only downloads from YouTube"),
        ("https://www.tiktok.com/@x/video/1", "tiktok.com"),
        ("https://www.youtube.com/watch?v=short", "valid video ID"),
        ("https://www.youtube.com/watch", "valid video ID"),
        ("https://youtu.be/", "valid video ID"),
        ("https://www.youtube.com/shorts/", "valid video ID"),
        ("https://www.youtube.com/playlist", "no playlist ID"),
        ("https://www.youtube.com/feed/subscriptions", "isn't a video, playlist or channel"),
        ("https://www.youtube.com/", "isn't a video, playlist or channel"),
        ("ftp://youtube.com/watch?v=dQw4w9WgXcQ", "doesn't look like a link"),
        ("just some words", "doesn't look like a link"),
    ],
)
def test_rejected_with_friendly_message(text, message_part):
    with pytest.raises(UrlError, match=message_part):
        parse_youtube_url(text)


@pytest.mark.parametrize(
    ("value", "seconds"),
    [
        ("90", 90),
        ("90s", 90),
        ("1m30s", 90),
        ("1h2m3s", 3723),
        ("2m", 120),
        ("", None),
        (None, None),
        ("abc", None),
        ("1x", None),
        ("1m30", None),
    ],
)
def test_parse_start_time(value, seconds):
    assert parse_start_time(value) == seconds
