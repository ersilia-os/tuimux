"""Pictures: the PNG reader, the terminal drawing and thumbnails."""

import base64
import os
import struct
import subprocess
import tempfile
import zlib

import pytest

from tuimux import file_list, files, images, png
from tuimux import hosts as hostmod


def _test_png(width, height, pixels, alpha=False):
    """A PNG whose rows use every filter type in turn (pixels: rows of bytes)."""

    bpp = 4 if alpha else 3
    raw, prev = bytearray(), bytes(width * bpp)
    for y, row in enumerate(pixels):
        kind = y % 5
        raw.append(kind)
        for i, x in enumerate(row):
            left = row[i - bpp] if i >= bpp else 0
            corner = prev[i - bpp] if i >= bpp else 0
            pred = (
                0,
                left,
                prev[i],
                (left + prev[i]) // 2,
                png._paeth(left, prev[i], corner),
            )[kind]
            raw.append((x - pred) & 255)
        prev = row

    def chunk(kind, data):
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    head = struct.pack(">IIBBBBB", width, height, 8, 6 if alpha else 2, 0, 0, 0)
    return (
        png.PNG_SIG
        + chunk(b"IHDR", head)
        + chunk(b"IDAT", zlib.compress(bytes(raw)))
        + chunk(b"IEND", b"")
    )


def test_png_decoder_undoes_every_filter_and_lays_alpha_over_white():

    rows = [
        bytes((x * 7 + y * 13 + c * 5) % 256 for x in range(6) for c in range(3))
        for y in range(10)
    ]
    data = _test_png(6, 10, rows)
    assert png.png_size(data) == (6, 10) and not png.has_alpha(data)
    assert png.decode_png(data) == (6, 10, rows)
    # a transparent pixel shows white, an opaque one its own colour
    rgba = _test_png(2, 1, [bytes((10, 20, 30, 0, 10, 20, 30, 255))], alpha=True)
    assert png.has_alpha(rgba)
    assert png.decode_png(rgba)[2] == [bytes((255, 255, 255, 10, 20, 30))]
    with pytest.raises(ValueError):
        png.decode_png(b"not a png at all")
    whole = (0, 0, 6, 10)
    strips = images.block_strips(png.decode_png(data), whole, 6, 5, 10, left=2)
    assert len(strips) == 5 and all(s.cell_length == 10 for s in strips)
    # each cell half is the average of its area, not one pixel of it
    flat = (3, 2, [bytes((0, 0, 0, 100, 100, 100, 200, 200, 200)), bytes(9)])
    top = [s for s in images.block_strips(flat, (0, 0, 3, 2), 1, 1, 1)[0]][1]
    assert top.style.color.triplet == (100, 100, 100)
    assert top.style.bgcolor.triplet == (0, 0, 0)


def test_pictures_are_sent_in_chunks_and_placed_with_placeholders():

    png = _test_png(
        64, 64, [bytes((x * 3 + y) % 256 for x in range(64 * 3)) for y in range(64)]
    )
    codes = images.transmit(bytes(range(256)) * 40, 0x2A01, 20, 5)
    parts = codes.split("\x1b\\")[:-1]
    assert len(parts) > 1  # more than one chunk
    assert parts[0].startswith("\x1b_Ga=T,U=1,f=100,i=10753,c=20,r=5,q=2,m=1;")
    assert all(p.startswith("\x1b_Gm=1;") for p in parts[1:-1])
    assert parts[-1].startswith("\x1b_Gm=0;")
    assert all(len(p.split(";", 1)[1]) <= images.CHUNK for p in parts)
    # inside tmux every code is wrapped, with its escapes doubled
    wrapped = images.transmit(png, 7, 20, 5, tmux=True)
    assert wrapped.startswith("\x1bPtmux;\x1b\x1b_Ga=T") and wrapped.endswith(
        "\x1b\x1b\\\x1b\\"
    )
    assert images.delete(7) == "\x1b_Ga=d,d=I,i=7,q=2\x1b\\"
    # a line of the picture: one placeholder per cell, the id as its colour
    strip = images.placeholder_strip(0x2A01, 3, 20, 30, left=4)
    assert strip.cell_length == 30
    cells = [s for s in strip if images.PLACEHOLDER in s.text][0]
    assert cells.text.count(images.PLACEHOLDER) == 20
    assert cells.style.color.triplet == (0, 0x2A, 0x01)
    # the box keeps the picture's shape (a cell is twice as tall as wide)
    assert images.fit(640, 400, 64, 30) == (64, 20)
    assert images.fit(400, 1600, 64, 30) == (15, 30)
    assert images.fit(10000, 10000, 999, 999) == (images.MAX_CELLS, 148)
    # with the terminal's real cell size the box is exact, not "about 1:2"
    assert images.fit(1600, 1000, 91, 36, cell=(16, 34)) == (91, 27)
    # a transparent picture gets white cells behind it
    white = [s for s in images.placeholder_strip(7, 0, 2, 2, white=True)][1]
    assert white.style.bgcolor.triplet == (255, 255, 255)


def test_zoomed_views_stay_on_the_picture():

    assert images.view_rect(1600, 1000, 1, 0.5, 0.5) == (0, 0, 1600, 1000)
    assert images.view_rect(1600, 1000, 2, 0.5, 0.5) == (400, 250, 800, 500)
    assert images.view_rect(1600, 1000, 4, 0.0, 1.0) == (0, 750, 400, 250)  # clamped
    # arrows move half a view, and stop at the edges
    assert file_list.pan((2, 0.5, 0.5), 1, 0) == (2, 0.75, 0.5)
    assert file_list.pan((2, 0.75, 0.5), 1, -1) == (2, 0.75, 0.25)
    assert file_list.pan((2, 0.25, 0.25), -1, -1) == (2, 0.25, 0.25)
    # zooming in near an edge pulls the centre back onto the picture
    assert file_list.pan((8, 0.99, 0.5), 0, 0) == (8, 0.9375, 0.5)
    # the view sent is never larger than the cells it fills need
    assert images.render(b"data", (10, 10), (0, 0, 10, 10), (50, 50)) == b"data"


def test_thumb_script_makes_a_small_copy_or_says_it_cannot():

    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "big plot.png")
        row = bytes(range(256)) * 3  # 256 pixels of three bytes
        with open(path, "wb") as f:
            f.write(_test_png(256, 200, [row] * 200))

        def script(target, *more):
            return subprocess.run(
                ["bash", hostmod.ENGINE, "__remote", "thumb", target, *more],
                capture_output=True,
                text=True,
            ).stdout

        def run(text, env=None):
            return subprocess.run(
                ["/bin/sh", "-c", text], capture_output=True, text=True, env=env
            ).stdout

        out = run(script(path, "64"))
        if out.startswith("__DIM__"):  # this computer has a tool that resizes
            head, _, body = out.partition("\n")
            assert head.split()[1:] == ["256", "200"]  # the original's size
            assert max(png.png_size(base64.b64decode(body))) == 64
        else:
            assert out.startswith("__NOTHUMB__ tool")
        # a computer with no tool at all says so, and is not asked again
        bare = run(script(path, "64"), env={"PATH": "/nonexistent", "HOME": tmp})
        assert bare.startswith("__NOTHUMB__ tool")
        assert run(script(os.path.join(tmp, "missing.png"))).startswith("__ERR__")
        # nothing is left behind in the temporary folder
        left = run(script(path, "64"), env={**os.environ, "TMPDIR": tmp})
        assert left and sorted(os.listdir(tmp)) == ["big plot.png"]

    class Shell:
        def __init__(self, out):
            self.out = out

        def run(self, script, timeout, progress=None):
            return 0, self.out

    reader = files.Reader("box", "u", False)
    reader._shell = Shell("__DIM__ 3000 2000\naGVsbG8=\n")
    assert reader.thumb("/a.png", 480) == (b"hello", (3000, 2000))
    reader._shell = Shell("__NOTHUMB__ file\n")
    assert reader.thumb("/a.txt", 480) is None and reader.can_thumb
    reader._shell = Shell("__NOTHUMB__ tool\n")
    assert reader.thumb("/a.png", 480) is None and not reader.can_thumb
    assert not files.Reader("me", "u", True).can_thumb  # nothing to save locally
