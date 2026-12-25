"""The script PyInstaller freezes. The exe takes the same arguments as ``python -m getthatvid``."""

import sys

from getthatvid.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
