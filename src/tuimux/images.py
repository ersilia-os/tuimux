"""Pictures in the terminal, with nothing but the standard library.

Two ways to draw a PNG, picked by `mode`:

- ``kitty``: the Kitty graphics protocol, which Ghostty and Kitty speak. The
  PNG is sent to the terminal as it is, and the terminal draws it at full
  resolution wherever its *placeholder* cells are. Those cells are ordinary
  text (U+10EEEE plus two combining marks giving the row and column, coloured
  with the image's id), so Textual scrolls and repaints them like any other
  text. Inside tmux the codes travel wrapped in its passthrough sequence.
- ``blocks``: any other terminal. The PNG is decoded here and drawn coarsely
  with half-block characters.
"""

import base64
import os
import struct
import subprocess
import sys
import tempfile
import zlib

from rich.color import Color
from rich.segment import Segment
from rich.style import Style
from textual.strip import Strip

from .hosts import _setting

PNG_SIG = b"\x89PNG\r\n\x1a\n"
PLACEHOLDER = "\U0010eeee"
# The protocol's row/column marks, in order: the Nth says "row N" or "column N"
# (from Kitty's gen/rowcolumn-diacritics.txt). A picture can't span more cells.
_MARKS = [
    chr(int(code, 16))
    for code in """
0305 030D 030E 0310 0312 033D 033E 033F 0346 034A 034B 034C 0350 0351 0352 0357 035B
0363 0364 0365 0366 0367 0368 0369 036A 036B 036C 036D 036E 036F 0483 0484 0485 0486
0487 0592 0593 0594 0595 0597 0598 0599 059C 059D 059E 059F 05A0 05A1 05A8 05A9 05AB
05AC 05AF 05C4 0610 0611 0612 0613 0614 0615 0616 0617 0657 0658 0659 065A 065B 065D
065E 06D6 06D7 06D8 06D9 06DA 06DB 06DC 06DF 06E0 06E1 06E2 06E4 06E7 06E8 06EB 06EC
0730 0732 0733 0735 0736 073A 073D 073F 0740 0741 0743 0745 0747 0749 074A 07EB 07EC
07ED 07EE 07EF 07F0 07F1 07F3 0816 0817 0818 0819 081B 081C 081D 081E 081F 0820 0821
0822 0823 0825 0826 0827 0829 082A 082B 082C 082D 0951 0953 0954 0F82 0F83 0F86 0F87
135D 135E 135F 17DD 193A 1A17 1A75 1A76 1A77 1A78 1A79 1A7A 1A7B 1A7C 1B6B 1B6D 1B6E
1B6F 1B70 1B71 1B72 1B73 1CD0 1CD1 1CD2 1CDA 1CDB 1CE0 1DC0 1DC1 1DC3 1DC4 1DC5 1DC6
1DC7 1DC8 1DC9 1DCB 1DCC 1DD1 1DD2 1DD3 1DD4 1DD5 1DD6 1DD7 1DD8 1DD9 1DDA 1DDB 1DDC
1DDD 1DDE 1DDF 1DE0 1DE1 1DE2 1DE3 1DE4 1DE5 1DE6 1DFE 20D0 20D1 20D4 20D5 20D6 20D7
20DB 20DC 20E1 20E7 20E9 20F0 2CEF 2CF0 2CF1 2DE0 2DE1 2DE2 2DE3 2DE4 2DE5 2DE6 2DE7
2DE8 2DE9 2DEA 2DEB 2DEC 2DED 2DEE 2DEF 2DF0 2DF1 2DF2 2DF3 2DF4 2DF5 2DF6 2DF7 2DF8
2DF9 2DFA 2DFB 2DFC 2DFD 2DFE 2DFF A66F A67C A67D A6F0 A6F1 A8E0 A8E1 A8E2 A8E3 A8E4
A8E5 A8E6 A8E7 A8E8 A8E9 A8EA A8EB A8EC A8ED A8EE A8EF A8F0 A8F1 AAB0 AAB2 AAB3 AAB7
AAB8 AABE AABF AAC1 FE20 FE21 FE22 FE23 FE24 FE25 FE26 10A0F 10A38 1D185 1D186 1D187
1D188 1D189 1D1AA 1D1AB 1D1AC 1D1AD 1D242 1D243 1D244
""".split()
]
MAX_CELLS = len(_MARKS)
CHUNK = 4096  # base64 characters per escape code, the protocol's limit
# The fallback decodes in pure Python: beyond this many pixels it takes too long.
MAX_DECODE_PIXELS = 6_000_000
# Formats macOS can turn into PNG with its built-in `sips`.
CONVERTIBLE = (
    ".jpg",
    ".jpeg",
    ".gif",
    ".heic",
    ".tif",
    ".tiff",
    ".bmp",
    ".webp",
    ".pdf",
)
# A big PNG is shrunk (macOS only) before it is sent: no pane shows more pixels.
SHRINK_OVER_BYTES = 2_000_000
SHRINK_TO = 2400


def in_tmux():
    """Whether the dashboard runs inside tmux."""
    return bool(os.environ.get("TMUX"))


def _tmux(*args):
    try:
        return subprocess.run(
            ["tmux", *args], capture_output=True, text=True, timeout=5
        )
    except (OSError, subprocess.TimeoutExpired):
        return subprocess.CompletedProcess(args, 1, "", "")


def mode():
    """How this terminal can show pictures.

    ``TUIMUX_IMAGES`` (``kitty``, ``blocks`` or ``off``) decides when set;
    otherwise Ghostty and Kitty get ``kitty`` and everything else ``blocks``.
    Inside tmux, the terminal is the one tmux is shown in.

    Returns
    -------
    str
        ``"kitty"``, ``"blocks"`` or ``"off"``.
    """
    forced = _setting("TUIMUX_IMAGES", "auto").lower()
    if forced in ("kitty", "blocks", "off"):
        return forced
    env = os.environ
    names = f"{env.get('TERM', '')} {env.get('TERM_PROGRAM', '')}"
    if in_tmux():
        names += " " + _tmux("display-message", "-p", "#{client_termname}").stdout
    if "ghostty" in names.lower() or "kitty" in names.lower():
        return "kitty"
    return "blocks"


def allow_passthrough():
    """Let this tmux pane pass graphics codes to the terminal.

    Returns
    -------
    callable or None
        Call it to put the pane's setting back; None if tmux refused (older
        than 3.3), in which case pictures can't be sent through it.
    """
    pane = os.environ.get("TMUX_PANE", "")
    before = _tmux("show", "-pv", "-t", pane, "allow-passthrough").stdout.strip()
    if _tmux("set", "-p", "-t", pane, "allow-passthrough", "on").returncode != 0:
        return None
    if before:
        return lambda: _tmux("set", "-p", "-t", pane, "allow-passthrough", before)
    return lambda: _tmux("set", "-pu", "-t", pane, "allow-passthrough")


def _wrap(code, tmux):
    if not tmux:
        return code
    return "\x1bPtmux;" + code.replace("\x1b", "\x1b\x1b") + "\x1b\\"


def transmit(png, image_id, cols, rows, tmux=False):
    """The escape codes that hand a PNG to the terminal.

    Parameters
    ----------
    png : bytes
        The PNG file.
    image_id : int
        The id its placeholder cells carry (1 to 2**24 - 1).
    cols, rows : int
        The box of cells the picture is fitted into.
    tmux : bool
        Wrap the codes for tmux's passthrough.

    Returns
    -------
    str
    """
    data = base64.b64encode(png).decode()
    out = []
    keys = f"a=T,U=1,f=100,i={image_id},c={cols},r={rows},q=2,"
    for i in range(0, len(data), CHUNK):
        more = 1 if i + CHUNK < len(data) else 0
        out.append(_wrap(f"\x1b_G{keys}m={more};{data[i : i + CHUNK]}\x1b\\", tmux))
        keys = ""
    return "".join(out)


def delete(image_id, tmux=False):
    """The escape code that makes the terminal forget an image."""
    return _wrap(f"\x1b_Ga=d,d=I,i={image_id},q=2\x1b\\", tmux)


def placeholder_strip(image_id, row, cols, width, left=0):
    """One line of a picture's placeholder cells.

    Parameters
    ----------
    image_id : int
        The id the picture was sent with.
    row : int
        Which line of the picture this is.
    cols : int
        How many cells wide the picture is.
    width : int
        The widget's width; the rest of the line is blank.
    left : int
        Blank cells before the picture.

    Returns
    -------
    textual.strip.Strip
    """
    # the terminal reads the image id from the cells' foreground colour
    colour = Color.from_rgb(image_id >> 16 & 255, image_id >> 8 & 255, image_id & 255)
    mark = _MARKS[row]
    cells = "".join(PLACEHOLDER + mark + _MARKS[x] for x in range(cols))
    return Strip(
        [
            Segment(" " * left),
            Segment(cells, Style(color=colour)),
            Segment(" " * (width - cols - left)),
        ],
        width,
    )


def png_size(png):
    """Width and height of a PNG, in pixels.

    Raises
    ------
    ValueError
        If the bytes aren't a PNG.
    """
    if png[:8] != PNG_SIG or png[12:16] != b"IHDR":
        raise ValueError("not a PNG")
    return struct.unpack(">II", png[16:24])


def fit(width, height, cols, rows):
    """The box of cells a picture takes inside ``cols`` × ``rows``.

    A cell is about twice as tall as it is wide, so the box keeps the
    picture's shape.

    Returns
    -------
    tuple of int
        ``(cols, rows)``, each at least 1 and at most `MAX_CELLS`.
    """
    cols, rows = min(cols, MAX_CELLS), min(rows, MAX_CELLS)
    need = round(cols * height / width / 2)
    if need > rows:
        return max(1, min(cols, round(rows * 2 * width / height))), max(1, rows)
    return max(1, cols), max(1, need)


def can_convert(name):
    """Whether `to_png` can turn this file into a PNG on this machine."""
    return sys.platform == "darwin" and name.lower().endswith(CONVERTIBLE)


def _sips(data, suffix, *args):
    with tempfile.TemporaryDirectory(prefix="tuimux-img-") as tmp:
        src, out = os.path.join(tmp, "in" + suffix), os.path.join(tmp, "out.png")
        with open(src, "wb") as f:
            f.write(data)
        try:
            subprocess.run(
                ["sips", "-s", "format", "png", *args, src, "--out", out],
                capture_output=True,
                timeout=30,
            )
            with open(out, "rb") as f:
                return f.read()
        except (OSError, subprocess.TimeoutExpired):
            return None


def to_png(data, name):
    """A file's picture as PNG bytes, ready to send to the terminal.

    A PNG passes through (shrunk on macOS if it is very large); the formats in
    `CONVERTIBLE` are converted with macOS's ``sips``.

    Parameters
    ----------
    data : bytes
        The file's contents.
    name : str
        Its name, for the extension.

    Returns
    -------
    bytes or None
        None if it can't be shown as a picture here.
    """
    if data[:8] == PNG_SIG:
        try:
            big = max(png_size(data)) > SHRINK_TO
        except ValueError:
            return None
        if big and len(data) > SHRINK_OVER_BYTES and sys.platform == "darwin":
            return _sips(data, ".png", "-Z", str(SHRINK_TO)) or data
        return data
    if can_convert(name):
        png = _sips(data, os.path.splitext(name)[1].lower())
        return png if png and png[:8] == PNG_SIG else None
    return None


def _paeth(a, b, c):
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    return a if pa <= pb and pa <= pc else b if pb <= pc else c


def _unfilter(kind, row, prev, bpp):
    if kind == 0:
        return row
    if kind == 2:
        return bytearray((x + up) & 255 for x, up in zip(row, prev))
    for i in range(len(row)):
        left = row[i - bpp] if i >= bpp else 0
        if kind == 1:
            row[i] = (row[i] + left) & 255
        elif kind == 3:
            row[i] = (row[i] + (left + prev[i]) // 2) & 255
        else:
            corner = prev[i - bpp] if i >= bpp else 0
            row[i] = (row[i] + _paeth(left, prev[i], corner)) & 255
    return row


def decode_png(png):
    """Decode a PNG into rows of RGB pixels (for the ``blocks`` fallback).

    Handles 8- and 16-bit grey, RGB, palette and alpha images, not interlaced.
    Transparency is laid over white, as a figure expects.

    Parameters
    ----------
    png : bytes

    Returns
    -------
    tuple
        ``(width, height, rows)``: each row a ``bytes`` of ``width * 3`` RGB
        values.

    Raises
    ------
    ValueError
        If it isn't a PNG, or is a kind this decoder doesn't handle.
    """
    width, height = png_size(png)
    depth, ctype, _, _, interlace = struct.unpack(">BBBBB", png[24:29])
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(ctype)
    if channels is None or interlace or depth not in (8, 16):
        raise ValueError("a kind of PNG that can't be drawn here")
    if ctype == 3 and depth != 8:
        raise ValueError("a kind of PNG that can't be drawn here")
    if width * height > MAX_DECODE_PIXELS:
        raise ValueError("too large to draw in this terminal")
    palette, idat, pos = b"", [], 8
    while pos + 8 <= len(png):
        size, kind = struct.unpack(">I4s", png[pos : pos + 8])
        body = png[pos + 8 : pos + 8 + size]
        pos += 12 + size
        if kind == b"PLTE":
            palette = body
        elif kind == b"IDAT":
            idat.append(body)
        elif kind == b"IEND":
            break
    try:
        raw = zlib.decompress(b"".join(idat))
    except zlib.error as e:
        raise ValueError("a damaged PNG") from e
    step = depth // 8  # of a 16-bit sample, only the high byte is kept
    bpp = channels * step
    stride = width * bpp
    if len(raw) < (stride + 1) * height:
        raise ValueError("a damaged PNG")
    rows, prev = [], bytearray(stride)
    for y in range(height):
        at = y * (stride + 1)
        prev = _unfilter(raw[at], bytearray(raw[at + 1 : at + 1 + stride]), prev, bpp)
        rows.append(_to_rgb(prev, ctype, step, bpp, palette))
    return width, height, rows


def _to_rgb(row, ctype, step, bpp, palette):
    if ctype == 2 and step == 1:
        return bytes(row)
    out = bytearray()
    for i in range(0, len(row), bpp):
        if ctype == 0:
            out += bytes((row[i],)) * 3
        elif ctype == 2:
            out += bytes((row[i], row[i + step], row[i + 2 * step]))
        elif ctype == 3:
            out += palette[row[i] * 3 : row[i] * 3 + 3].ljust(3, b"\0")
        else:
            # grey + alpha, or RGB + alpha: lay it over white
            alpha = row[i + bpp - step]
            rgb = (row[i],) * 3 if ctype == 4 else row[i : i + 3 * step : step]
            out += bytes((c * alpha + 255 * (255 - alpha)) // 255 for c in rgb)
    return bytes(out)


def block_strips(decoded, cols, rows, width, left=0):
    """A decoded picture drawn with half-block characters, two pixels per cell.

    Parameters
    ----------
    decoded : tuple
        ``(width, height, rows)`` from `decode_png`.
    cols, rows : int
        The box of cells to draw in (see `fit`).
    width : int
        The widget's width; the rest of each line is blank.
    left : int
        Blank cells before the picture.

    Returns
    -------
    list of textual.strip.Strip
    """
    w, h, pixels = decoded
    xs = [min(w - 1, x * w // cols) * 3 for x in range(cols)]
    ys = [min(h - 1, y * h // (rows * 2)) for y in range(rows * 2)]
    before, after = Segment(" " * left), Segment(" " * (width - cols - left))
    strips = []
    for r in range(rows):
        top, bottom = pixels[ys[2 * r]], pixels[ys[2 * r + 1]]
        cells = [
            Segment(
                "▀",
                Style(
                    color=Color.from_rgb(*top[x : x + 3]),
                    bgcolor=Color.from_rgb(*bottom[x : x + 3]),
                ),
            )
            for x in xs
        ]
        strips.append(Strip([before, *cells, after], width))
    return strips
