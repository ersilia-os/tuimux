"""Reading PNG files with the standard library: size, transparency, pixels."""

import struct
import zlib

PNG_SIG = b"\x89PNG\r\n\x1a\n"
# Decoding is pure Python: beyond this many pixels it takes too long.
MAX_DECODE_PIXELS = 6_000_000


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


def has_alpha(png):
    """Whether a PNG can have transparent pixels (an alpha channel, or ``tRNS``)."""
    if png[:8] != PNG_SIG:
        return False
    if png[25] in (4, 6):  # grey + alpha, RGB + alpha
        return True
    pos = 8
    while pos + 8 <= len(png):
        size, kind = struct.unpack(">I4s", png[pos : pos + 8])
        if kind == b"tRNS":
            return True
        if kind in (b"IDAT", b"IEND"):
            break
        pos += 12 + size
    return False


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
