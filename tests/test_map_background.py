"""Tests for the floor plan image behind the map (pure, no Home Assistant)."""

from __future__ import annotations

import base64
import struct
import zlib

import pytest

from custom_components.bermuda.map_background import (
    MAX_BYTES,
    BackgroundError,
    background_setting,
    image_size,
    load_background,
)


def png(width: int, height: int) -> bytes:
    """A real (blank) PNG of the given size."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    rows = b"".join(b"\x00" + b"\xff" * width for _ in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


def jpeg(width: int, height: int, *, progressive: bool = False) -> bytes:
    """The header of a JPEG: enough to carry its size the way real files do."""
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00" + bytes(9)
    tables = b"\xff\xdb" + struct.pack(">H", 4) + b"\x00\x00"
    frame = (b"\xff\xc2" if progressive else b"\xff\xc0") + struct.pack(">HBHHB", 8, 8, height, width, 1) + b"\x00"
    return b"\xff\xd8" + app0 + b"\xff" + tables + b"\xff\xd0" + frame + b"\xff\xd9"


def test_png_and_jpeg_sizes_are_read_from_the_header():
    assert image_size(png(120, 80)) == ("png", 120, 80)
    assert image_size(jpeg(640, 480)) == ("jpeg", 640, 480)
    assert image_size(jpeg(300, 200, progressive=True)) == ("jpeg", 300, 200)


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"GIF89a" + bytes(20),
        b"<svg xmlns='http://www.w3.org/2000/svg'/>",
        b"\x89PNG\r\n\x1a\n" + bytes(16),  # a PNG signature with no size after it
        b"\xff\xd8\xff\xe0\x00\x10" + bytes(14),  # a JPEG that ends before its size
        b"\xff\xd8\x00\x00\xff\xc0\x00\x08\x08",  # ...or is cut off inside it
        b"\xff\xd8\xff\xc0\x00\x08\x08\x00\x00\x00\x00",  # ...or claims to be 0 by 0
    ],
)
def test_anything_else_is_refused(data):
    with pytest.raises(BackgroundError, match="PNG or JPEG"):
        image_size(data)


def test_loading_places_the_image_and_keeps_its_shape(tmp_path):
    file = tmp_path / "plan.png"
    file.write_bytes(png(200, 100))
    background = load_background(file, 12.0, x=-1.0, y=2.5)
    assert background.geometry() == {"x": -1.0, "y": 2.5, "width": 12.0, "height": 6.0}
    kind, _, encoded = background.href.partition(";base64,")
    assert kind == "data:image/png"
    assert base64.b64decode(encoded) == file.read_bytes()


def test_loading_says_what_is_wrong(tmp_path):
    with pytest.raises(BackgroundError, match="cannot be read"):
        load_background(tmp_path / "missing.png", 10.0)
    big = tmp_path / "big.png"
    big.write_bytes(png(10, 10) + bytes(MAX_BYTES))
    with pytest.raises(BackgroundError, match=r"1\.5 MB"):
        load_background(big, 10.0)
    small = tmp_path / "small.png"
    small.write_bytes(png(10, 10))
    for width in (0.0, -3.0, 5000.0):
        with pytest.raises(BackgroundError, match="between 1 and 500 meters"):
            load_background(small, width)
    text = tmp_path / "notes.txt"
    text.write_text("not a picture")
    with pytest.raises(BackgroundError, match="PNG or JPEG"):
        load_background(text, 10.0)


def test_the_saved_setting_is_read_back_or_ignored():
    assert background_setting({"path": "/local/plan.png", "width": "12.5", "x": 1, "y": -2}) == (
        "/local/plan.png",
        12.5,
        1.0,
        -2.0,
    )
    assert background_setting({"path": "plan.png", "width": 8}) == ("plan.png", 8.0, 0.0, 0.0)
    for bad in (None, "plan.png", {}, {"path": "plan.png"}, {"path": "", "width": 8}, {"path": "p", "width": "wide"}):
        assert background_setting(bad) is None
