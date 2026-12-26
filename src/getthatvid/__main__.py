"""Command-line entry point: ``python -m getthatvid`` or the ``getthatvid`` script.

Qt is imported lazily so that non-GUI modes (``--version``, ``--worker`` and
``--diagnose``) start fast and never load Qt.
"""

from __future__ import annotations

import argparse
import logging
import sys

from getthatvid import APP_NAME, __version__

PRINTING_OPTIONS = frozenset({"--diagnose", "--version", "--help", "-h"})


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="getthatvid", description=APP_NAME)
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    parser.add_argument(
        "--diagnose",
        action="store_true",
        help="print versions and the paths of ffmpeg, ffprobe and Deno, then exit",
    )
    parser.add_argument(
        "--worker",
        metavar="JOB_JSON",
        help=argparse.SUPPRESS,  # internal: one download per process (M1.8)
    )
    parser.add_argument(
        "--check-ytdlp",
        metavar="FOLDER",
        help=argparse.SUPPRESS,  # internal: try a downloaded yt-dlp before using it (M7.1)
    )
    parser.add_argument(
        "--quit",
        action="store_true",
        help="close the running copy (its downloads are paused), then exit",
    )
    parser.add_argument(
        "--check-build",
        action="store_true",
        help=argparse.SUPPRESS,  # internal: what a frozen build contains (M6.1)
    )
    parser.add_argument(
        "url", nargs="?", help="a YouTube link to open (handed to the running copy if there is one)"
    )
    return parser


def _start_gui(url: str | None) -> int:
    from getthatvid.app import run_gui  # lazy: keeps Qt out of non-GUI paths

    return run_gui(initial_url=url)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--open-link"]:
        # From a web page (M6.3). Everything after it is the link, never an option.
        from getthatvid.core.links import link_target

        return _start_gui(link_target(" ".join(argv[1:])))
    if sys.stdout is None and PRINTING_OPTIONS.intersection(argv):
        from getthatvid import console

        console.attach()  # the windowed exe has no output of its own (M6.1)
    args = build_parser().parse_args(argv)

    if args.check_ytdlp:
        from getthatvid.core.ytdlp_check import main as check_ytdlp

        return check_ytdlp(args.check_ytdlp)

    if args.worker:
        from getthatvid.core import ytdlp_runtime
        from getthatvid.core.worker import main as worker_main

        logging.basicConfig(level=logging.WARNING, stream=sys.stderr)  # stdout is for events
        ytdlp_runtime.activate()
        return worker_main(args.worker)

    if args.diagnose:
        from getthatvid.core import ytdlp_runtime
        from getthatvid.diagnose import run

        ytdlp_runtime.activate()
        return run()

    if args.check_build:
        from getthatvid.buildcheck import run as check_build

        return check_build()

    if args.quit:
        from getthatvid.app import quit_running

        return quit_running()

    return _start_gui(args.url)


if __name__ == "__main__":
    sys.exit(main())
