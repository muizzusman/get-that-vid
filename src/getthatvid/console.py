"""Text output from the installed app (sweep_01.md M6.1).

The exe is a windowed program, so Windows gives it no console and Python sets
``sys.stdout`` to None. For the modes that print (``--diagnose``, ``--version``,
``--help``) the exe borrows the console it was started from, if there is one.
Output that is redirected or piped works without this.

The GUI never does this: closing or pressing Ctrl+C in a borrowed console would
also stop the app.
"""

from __future__ import annotations

import contextlib
import ctypes
import sys

_ATTACH_PARENT_PROCESS = 0xFFFFFFFF


def attach() -> bool:
    """Make ``print`` work if possible. Returns False when there is nowhere to print."""
    if sys.stdout is not None:
        return True
    if sys.platform != "win32" or not ctypes.windll.kernel32.AttachConsole(_ATTACH_PARENT_PROCESS):
        return False
    with contextlib.suppress(OSError):
        sys.stdout = open("CONOUT$", "w", encoding="utf-8")  # noqa: PTH123, SIM115 - a device
        if sys.stderr is None:
            sys.stderr = sys.stdout
    return sys.stdout is not None
