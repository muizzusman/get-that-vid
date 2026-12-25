"""Write src/getthatvid/_build_info.py from the build's environment (M5.2).

The release build (M6.4) runs this before PyInstaller, with the CI secret
``SENTRY_DSN`` in the environment. An empty or missing value gives a build that
never sends crash reports. The file is git-ignored.

    python scripts/write_build_info.py
"""

from __future__ import annotations

import os
from pathlib import Path

TARGET = Path(__file__).resolve().parents[1] / "src" / "getthatvid" / "_build_info.py"


def write(dsn: str, target: Path = TARGET) -> None:
    target.write_text(
        f'"""Written by scripts/write_build_info.py. Don\'t commit."""\n\nSENTRY_DSN = {dsn!r}\n',
        encoding="utf-8",
    )


if __name__ == "__main__":
    dsn = os.environ.get("SENTRY_DSN", "").strip()
    write(dsn)
    print(f"Wrote {TARGET.name}: crash reports {'can be turned on' if dsn else 'are off'}")
