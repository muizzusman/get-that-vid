"""The exe's icon and version details, made from the app's own SVG and version (M6.1).

Used by ``getthatvid.spec``. Nothing here is committed as a binary: a new
``app-icon.svg`` (M8.2) or version number is picked up by the next build.
"""

from __future__ import annotations

import re
import struct
from pathlib import Path
from typing import Any

ICON_SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)


def version_tuple(version: str) -> tuple[int, int, int, int]:
    """Windows wants four numbers: ``1.2.0rc1`` becomes ``(1, 2, 0, 0)``."""
    match = re.match(r"\d+(?:\.\d+)*", version)
    if match is None:
        raise ValueError(f"Not a version number: {version!r}")
    numbers = [int(n) for n in match.group().split(".")][:4]
    a, b, c, d = numbers + [0] * (4 - len(numbers))
    return a, b, c, d


def version_info(version: str, *, name: str, exe_name: str) -> Any:
    """The "Details" tab of the exe's properties."""
    from PyInstaller.utils.win32 import versioninfo as vi

    numbers = version_tuple(version)
    strings = {
        "CompanyName": name,
        "FileDescription": name,  # the name Task Manager and notifications show
        "FileVersion": version,
        "InternalName": Path(exe_name).stem,
        "LegalCopyright": "Free software under the GNU GPL, version 3 or later",
        "OriginalFilename": exe_name,
        "ProductName": name,
        "ProductVersion": version,
    }
    return vi.VSVersionInfo(
        ffi=vi.FixedFileInfo(filevers=numbers, prodvers=numbers, mask=0x3F, OS=0x40004),
        kids=[
            # US English, Unicode
            vi.StringFileInfo(
                [vi.StringTable("040904B0", [vi.StringStruct(k, v) for k, v in strings.items()])]
            ),
            vi.VarFileInfo([vi.VarStruct("Translation", [0x0409, 0x04B0])]),
        ],
    )


def _render(svg: Path, size: int) -> Any:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer

    renderer = QSvgRenderer(str(svg))
    if not renderer.isValid():
        raise ValueError(f"Can't read the icon: {svg}")
    image = QImage(size, size, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    renderer.render(painter)
    painter.end()
    return image


def _png(image: Any) -> bytes:
    from PySide6.QtCore import QBuffer, QIODevice

    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if not image.save(buffer, "PNG"):
        raise RuntimeError("Qt could not write the icon as PNG")
    return bytes(buffer.data().data())


def _bitmap(image: Any) -> bytes:
    """A 32-bit icon bitmap: header, rows from the bottom up, then an empty mask."""
    size = image.width()
    pixels = bytes(image.constBits())
    stride = size * 4
    rows = [pixels[y * stride : (y + 1) * stride] for y in reversed(range(size))]
    # The height counts the picture and its mask.
    header = struct.pack("<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0, 0, 0, 0, 0, 0)
    mask = bytes((size + 31) // 32 * 4 * size)
    return header + b"".join(rows) + mask


def write_icon(svg: Path, target: Path, sizes: tuple[int, ...] = ICON_SIZES) -> Path:
    """Write *svg* as a multi-size .ico: PNG for 256 px, bitmaps below that, which
    is what every Windows tool can read."""
    entries = [
        (size, _png(image) if size >= 256 else _bitmap(image))
        for size in sizes
        for image in [_render(svg, size)]
    ]
    offset = 6 + 16 * len(entries)
    directory = struct.pack("<HHH", 0, 1, len(entries))
    for size, data in entries:
        side = size % 256  # 0 means 256
        directory += struct.pack("<BBBBHHII", side, side, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(directory + b"".join(data for _, data in entries))
    return target
