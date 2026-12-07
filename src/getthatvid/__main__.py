"""Command-line entry point: ``python -m getthatvid`` or the ``getthatvid`` script.

Qt is imported lazily so that non-GUI modes (``--version`` now, ``--worker``
and ``--diagnose`` later) start fast and never load Qt.
"""

from __future__ import annotations

import argparse
import sys

from getthatvid import APP_NAME, __version__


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
        "url", nargs="?", help="a YouTube link to open (handed to the running copy if there is one)"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.worker:
        from getthatvid.core.worker import main as worker_main

        return worker_main(args.worker)

    if args.diagnose:
        from getthatvid.diagnose import run

        return run()

    from getthatvid.app import run_gui  # lazy: keeps Qt out of non-GUI paths

    return run_gui(initial_url=args.url)


if __name__ == "__main__":
    sys.exit(main())
