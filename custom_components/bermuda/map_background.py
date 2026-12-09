"""
A floor plan image behind the map.

The map picture is an SVG shown through an ``<img>`` tag, and a browser will not let such a
picture fetch other files, so the floor plan is read once and placed *inside* the SVG (as a
``data:`` address). That makes every redraw carry the whole image, hence the size limit.

The user says how wide the image is in real life (meters) and, optionally, where its top-left
corner is on the plan; the height follows from the image's own shape.

No Home Assistant imports: the caller checks that the path may be read.
"""

from __future__ import annotations

import base64
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MAX_BYTES = 1_500_000  # the image rides along with every redraw of the map
MIN_WIDTH_METERS = 1.0
MAX_WIDTH_METERS = 500.0
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
PNG_HEADER_BYTES = 24
JPEG_SIGNATURE = b"\xff\xd8"
# JPEG markers that carry the picture's size (start-of-frame), all but the ones that do not.
_JPEG_SIZE_MARKERS = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
_JPEG_BARE_MARKERS = frozenset({0x01, *range(0xD0, 0xDA)})  # markers with no length after them


class BackgroundError(ValueError):
    """The image cannot be used; the message says why in plain words."""


@dataclass(frozen=True)
class Background:
    """A floor plan image, placed on the plan."""

    href: str  # the image as a data: address
    x: float  # meters: the plan position of its top-left corner
    y: float
    width: float  # meters
    height: float

    def geometry(self) -> dict[str, float]:
        """Where the image sits, without the image itself."""
        return {"x": self.x, "y": self.y, "width": self.width, "height": self.height}


def image_size(data: bytes) -> tuple[str, int, int]:
    """The kind (``png`` or ``jpeg``) and pixel size of an image, read from its header."""
    if data.startswith(PNG_SIGNATURE) and len(data) >= PNG_HEADER_BYTES and data[12:16] == b"IHDR":
        width, height = struct.unpack(">II", data[16:24])
        if width and height:
            return "png", width, height
    if data.startswith(JPEG_SIGNATURE):
        at = 2
        while at + 4 <= len(data):
            if data[at] != 0xFF:
                at += 1
                continue
            marker = data[at + 1]
            if marker == 0xFF:  # fill byte
                at += 1
                continue
            if marker in _JPEG_BARE_MARKERS:
                at += 2
                continue
            length = struct.unpack(">H", data[at + 2 : at + 4])[0]
            if marker in _JPEG_SIZE_MARKERS:
                if at + 9 <= len(data):
                    height, width = struct.unpack(">HH", data[at + 5 : at + 9])
                    if width and height:
                        return "jpeg", width, height
                break
            at += 2 + length
    msg = "The floor plan must be a PNG or JPEG image."
    raise BackgroundError(msg)


def load_background(path: str | Path, width: float, x: float = 0.0, y: float = 0.0) -> Background:
    """Read an image file and place it: ``width`` meters wide, top-left corner at ``(x, y)``. Blocking."""
    if not MIN_WIDTH_METERS <= width <= MAX_WIDTH_METERS:
        msg = f"The floor plan's width must be between {MIN_WIDTH_METERS:.0f} and {MAX_WIDTH_METERS:.0f} meters."
        raise BackgroundError(msg)
    file = Path(path)
    try:
        size = file.stat().st_size
        if size > MAX_BYTES:
            msg = (
                f"The floor plan image is {size / 1e6:.1f} MB; the most the map can carry is "
                f"{MAX_BYTES / 1e6:.1f} MB. Save a smaller copy (about 1600 pixels wide is plenty)."
            )
            raise BackgroundError(msg)
        data = file.read_bytes()
    except OSError as err:
        msg = f"The floor plan image '{file}' cannot be read ({err.strerror or err})."
        raise BackgroundError(msg) from err
    kind, pixels_wide, pixels_high = image_size(data)
    href = f"data:image/{kind};base64,{base64.b64encode(data).decode('ascii')}"
    return Background(href, float(x), float(y), float(width), round(width * pixels_high / pixels_wide, 3))


def background_setting(raw: Any) -> tuple[str, float, float, float] | None:
    """The saved setting as ``(path, width, x, y)``, or None when there is none (or it is malformed)."""
    if not isinstance(raw, dict):
        return None
    try:
        path = str(raw["path"])
        width, x, y = float(raw["width"]), float(raw.get("x", 0.0)), float(raw.get("y", 0.0))
    except KeyError, TypeError, ValueError:
        return None
    return (path, width, x, y) if path else None
