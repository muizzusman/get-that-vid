"""M6.3: getthatvid:// links and the command-line options around them."""

import pytest

import getthatvid.app
from getthatvid.__main__ import main
from getthatvid.core.links import link_target

VIDEO = "https://youtu.be/dQw4w9WgXcQ"


@pytest.mark.parametrize(
    ("link", "url"),
    [
        ("getthatvid://open?url=https%3A%2F%2Fyoutu.be%2FdQw4w9WgXcQ", VIDEO),
        ("getthatvid://open/?url=https%3A%2F%2Fyoutu.be%2FdQw4w9WgXcQ", VIDEO),  # browsers add /
        ("GetThatVid:https://youtu.be/dQw4w9WgXcQ", VIDEO),
        (
            "getthatvid://www.youtube.com/watch?v=dQw4w9WgXcQ&list=PL123",
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=PL123",
        ),
    ],
)
def test_youtube_links_get_through(link, url):
    assert link_target(link) == url


@pytest.mark.parametrize(
    "link",
    [
        "",
        "getthatvid:",
        "getthatvid://open",
        "getthatvid://open?url=",
        "getthatvid://open?url=file%3A%2F%2F%2FC%3A%2FWindows",
        "getthatvid://example.com/watch?v=dQw4w9WgXcQ",
        "getthatvid://[bad",
        "https://youtu.be/dQw4w9WgXcQ",
        "--worker C:\\job.json",
    ],
)
def test_anything_else_is_dropped(link):
    assert link_target(link) is None


@pytest.fixture
def opened(monkeypatch):
    urls = []
    monkeypatch.setattr(
        getthatvid.app, "run_gui", lambda initial_url=None: urls.append(initial_url)
    )
    return urls


def test_open_link(opened):
    main(["--open-link", "getthatvid:" + VIDEO])
    assert opened == [VIDEO]


def test_a_crafted_link_cannot_add_options(opened, monkeypatch):
    """Windows pastes the link into the command line, so a quote in it can split it."""
    monkeypatch.setattr("getthatvid.core.worker.main", lambda *a: pytest.fail("ran a worker"))
    main(["--open-link", "getthatvid:x", "--worker", r"C:\job.json"])
    main(["--open-link", "getthatvid:x", "--quit"])
    assert opened == [None, None]
