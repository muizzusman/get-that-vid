"""Shared test setup."""

import os

# Run Qt without a visible window so tests work in CI and don't flash windows.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
