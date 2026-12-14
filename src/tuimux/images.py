"""Pictures in the terminal, with nothing but the standard library.

Two ways to draw a PNG, picked by `mode`:

- ``kitty``: the Kitty graphics protocol, which Ghostty and Kitty speak. The
  PNG is sent to the terminal as it is, and the terminal draws it at full
  resolution wherever its *placeholder* cells are. Those cells are ordinary
  text (U+10EEEE plus two combining marks giving the row and column, coloured
  with the image's id), so Textual scrolls and repaints them like any other
  text. Inside tmux the codes travel wrapped in its passthrough sequence.
- ``blocks``: any other terminal. The PNG is decoded here (`png`) and drawn
  coarsely with half-block characters.

Before a picture is sent, macOS's ``sips`` resizes it to the exact pixels of
the cells it will fill (`render`): the terminal then shows it as it is, with no
scaling of its own to blur thin lines.
"""

import base64
import fcntl
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import termios

from rich.color import Color
from rich.segment import Segment
from rich.style import Style
from textual.strip import Strip

from .hosts import _setting
from .png import PNG_SIG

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
ZOOMS = (1, 2, 4, 8)
WHITE = Color.from_rgb(255, 255, 255)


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


def cell_pixels():
    """The size of one terminal cell in pixels.

    Returns
    -------
    tuple of int
        ``(width, height)``; ``(8, 16)`` when the terminal doesn't say.
    """
    if in_tmux():
        fmt = "#{client_cell_width} #{client_cell_height}"
        got = _tmux("display-message", "-p", fmt).stdout.split()
        if len(got) == 2 and all(g.isdigit() and int(g) > 0 for g in got):
            return int(got[0]), int(got[1])
    try:
        with open("/dev/tty", "rb") as tty:
            packed = fcntl.ioctl(tty, termios.TIOCGWINSZ, bytes(8))
        rows, cols, xpixel, ypixel = struct.unpack("HHHH", packed)
        if rows and cols and xpixel and ypixel:
            return xpixel // cols, ypixel // rows
    except OSError:
        pass
    return 8, 16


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


def placeholder_strip(image_id, row, cols, width, left=0, white=False):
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
    white : bool
        Paint the cells white behind the picture, for one with transparency:
        a figure's dark text would vanish on a dark dialog.

    Returns
    -------
    textual.strip.Strip
    """
    # the terminal reads the image id from the cells' foreground colour
    colour = Color.from_rgb(image_id >> 16 & 255, image_id >> 8 & 255, image_id & 255)
    mark = _MARKS[row]
    cells = "".join(PLACEHOLDER + mark + _MARKS[x] for x in range(cols))
    style = Style(color=colour, bgcolor=WHITE if white else None)
    return Strip(
        [
            Segment(" " * left),
            Segment(cells, style),
            Segment(" " * (width - cols - left)),
        ],
        width,
    )


def fit(width, height, cols, rows, cell=(1, 2)):
    """The box of cells a picture takes inside ``cols`` × ``rows``.

    Parameters
    ----------
    width, height : int
        The picture, in pixels.
    cols, rows : int
        The cells available.
    cell : tuple of int
        A cell's ``(width, height)`` in pixels (`cell_pixels`); only its shape
        matters here.

    Returns
    -------
    tuple of int
        ``(cols, rows)`` keeping the picture's shape, each at least 1 and at
        most `MAX_CELLS`.
    """
    cw, ch = cell
    cols, rows = min(cols, MAX_CELLS), min(rows, MAX_CELLS)
    need = round(cols * cw * height / width / ch)
    if need > rows:
        fitted = round(rows * ch * width / height / cw)
        return max(1, min(cols, fitted)), max(1, rows)
    return max(1, cols), max(1, need)


def view_rect(width, height, zoom, cx, cy):
    """The part of a picture a zoomed view shows.

    Parameters
    ----------
    width, height : int
        The picture, in pixels.
    zoom : int
        How many times closer than the whole picture (1 = all of it).
    cx, cy : float
        The view's centre, each from 0 to 1 across the picture.

    Returns
    -------
    tuple of int
        ``(x, y, w, h)`` in pixels, kept inside the picture.
    """
    w, h = max(1, round(width / zoom)), max(1, round(height / zoom))
    x = min(max(0, round(cx * width - w / 2)), width - w)
    y = min(max(0, round(cy * height - h / 2)), height - h)
    return x, y, w, h


def has_sips():
    """Whether macOS's ``sips`` is here, to convert, crop and resize pictures."""
    return sys.platform == "darwin" and shutil.which("sips") is not None


def can_convert(name):
    """Whether `to_png` can turn this file into a PNG on this machine."""
    return has_sips() and name.lower().endswith(CONVERTIBLE)


def _sips(data, suffix, *steps):
    """Run `data` through one ``sips`` call per step; the PNG result or None."""
    with tempfile.TemporaryDirectory(prefix="tuimux-img-") as tmp:
        src = os.path.join(tmp, "0" + suffix)
        with open(src, "wb") as f:
            f.write(data)
        try:
            for n, step in enumerate(steps, 1):
                out = os.path.join(tmp, f"{n}.png")
                args = [str(a) for a in step]
                subprocess.run(
                    ["sips", "-s", "format", "png", *args, src, "--out", out],
                    capture_output=True,
                    timeout=30,
                )
                src = out
            with open(src, "rb") as f:
                return f.read()
        except (OSError, subprocess.TimeoutExpired):
            return None


def to_png(data, name):
    """A file's picture as PNG bytes.

    A PNG passes through; the formats in `CONVERTIBLE` are converted with
    macOS's ``sips``.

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
        return data
    if data[:2] == b"\xff\xd8" and has_sips():  # a JPEG, whatever its name
        name = "copy.jpg"
    if can_convert(name):
        png = _sips(data, os.path.splitext(name)[1].lower(), [])
        return png if png and png[:8] == PNG_SIG else None
    return None


def render(png, size, rect, box_pixels):
    """The PNG to send for one view of a picture.

    With ``sips``, the view is cut out of the picture and, if it is larger
    than the cells it will fill, resized to exactly their pixels. Without it,
    the picture goes as it is and the terminal does the scaling.

    Parameters
    ----------
    png : bytes
        The whole picture.
    size : tuple of int
        Its ``(width, height)`` in pixels.
    rect : tuple of int
        The view, from `view_rect`.
    box_pixels : tuple of int
        The pixels of the box of cells it will fill.

    Returns
    -------
    bytes
    """
    x, y, w, h = rect
    scale = min(box_pixels[0] / w, box_pixels[1] / h)
    steps = []
    if (w, h) != tuple(size):
        steps.append(["-c", h, w, "--cropOffset", y, x])
    if scale < 1:
        steps.append(["-z", max(1, round(h * scale)), max(1, round(w * scale))])
    if not steps or not has_sips():
        return png
    out = _sips(png, ".png", *steps)
    return out if out and out[:8] == PNG_SIG else png


def _average(pixels, x0, x1, y0, y1):
    # a few evenly spread samples stand for the area: close to a true average,
    # at a cost that stays small in pure Python
    xs = {x0 + (x1 - x0) * i // 3 for i in range(3)}
    ys = {y0 + (y1 - y0) * i // 3 for i in range(3)}
    r = g = b = 0
    for y in ys:
        row = pixels[y]
        for x in xs:
            r, g, b = r + row[x * 3], g + row[x * 3 + 1], b + row[x * 3 + 2]
    n = len(xs) * len(ys)
    return Color.from_rgb(r // n, g // n, b // n)


def block_strips(decoded, rect, cols, rows, width, left=0):
    """A view of a decoded picture drawn with half-blocks, two pixels per cell.

    Parameters
    ----------
    decoded : tuple
        ``(width, height, rows)`` from `png.decode_png`.
    rect : tuple of int
        The view, from `view_rect`.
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
    pixels = decoded[2]
    x, y, w, h = rect
    xs = [x + c * w // cols for c in range(cols + 1)]
    ys = [y + r * h // (rows * 2) for r in range(rows * 2 + 1)]
    before, after = Segment(" " * left), Segment(" " * (width - cols - left))
    strips = []
    for r in range(rows):
        top, mid, low = ys[2 * r], ys[2 * r + 1], ys[2 * r + 2]
        cells = [
            Segment(
                "▀",
                Style(
                    color=_average(pixels, xs[c], xs[c + 1], top, mid),
                    bgcolor=_average(pixels, xs[c], xs[c + 1], mid, low),
                ),
            )
            for c in range(cols)
        ]
        strips.append(Strip([before, *cells, after], width))
    return strips
