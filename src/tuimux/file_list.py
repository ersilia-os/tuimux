"""The file browser's list and filter box, and the small rules beside them."""

import os

from rich.cells import set_cell_size
from rich.text import Text
from textual.binding import Binding
from textual.widgets import Input, OptionList

from . import images
from .files import _mtime, _size
from .theme import AGENT, AMBER, GREEN

NAME_CELLS = 26
UP = {"name": "..", "dir": True, "size": 0, "mtime": 0, "up": True}
# What can be drawn as a picture: here (PNG, and what sips converts), or by a
# remote computer that makes its own small copies (`files.Reader.thumb`).
PICTURES = (".png", ".jpg", ".jpeg", ".gif", ".tif", ".tiff", ".bmp", ".webp")
_CODE = (".py", ".sh", ".js", ".ts", ".r", ".ipynb", ".c", ".cpp", ".rs", ".go")
_CODE += (".java", ".html", ".css", ".sql", ".toml", ".yml", ".yaml", ".cfg")
_DATA = (".csv", ".tsv", ".json", ".parquet", ".xlsx", ".h5", ".npy", ".pkl")
_DATA += (".sdf", ".smi", ".pdb", ".joblib", ".db", ".gz", ".zip", ".tar")
# a name's colour says what kind of file it is; the rest keep the plain one
_KIND_STYLE = {"picture": AGENT, "code": GREEN, "data": AMBER, "other": ""}


def _is_picture(name, remote=False):
    """Whether a file can be shown as a picture.

    Parameters
    ----------
    name : str
    remote : bool
        Whether its computer can make small copies itself, which covers the
        formats this one can't convert.
    """
    low = name.lower()
    return (
        low.endswith(".png")
        or images.can_convert(name)
        or (remote and low.endswith((*PICTURES, ".heic", ".pdf")))
    )


def kind(name):
    """``"picture"``, ``"code"``, ``"data"`` or ``"other"``, from the extension."""
    ext = os.path.splitext(name.lower())[1]
    if ext in PICTURES or ext in (".heic", ".pdf", ".svg"):
        return "picture"
    return "code" if ext in _CODE else "data" if ext in _DATA else "other"


def header(newest, narrow=False):
    """The line above the list: column names, an arrow on the sorted one.

    Parameters
    ----------
    newest : bool
        Whether the list is sorted newest first, not by name.
    narrow : bool
        Whether the window is too narrow for the MODIFIED column.
    """
    if narrow:
        name = "NAME · newest ▾" if newest else "NAME ▾"
        return Text(f"{set_cell_size(name, NAME_CELLS)} {'SIZE':>5}", "dim")
    name, when = ("NAME", "MODIFIED ▾") if newest else ("NAME ▾", "MODIFIED")
    return Text(f"{set_cell_size(name, NAME_CELLS)} {'SIZE':>5} {when:>10}", "dim")


def _row(entry, now=None, narrow=False):
    """A file's line in the list: name, size and, with room, when it changed."""
    if entry.get("up"):
        return Text("../", style="bold")
    if entry["dir"]:
        return Text(set_cell_size(entry["name"] + "/", NAME_CELLS), style="bold")
    style = "dim" if entry["name"].startswith(".") else _KIND_STYLE[kind(entry["name"])]
    facts = f" {_size(entry['size']):>5}"
    if not narrow:
        facts += f" {_mtime(entry['mtime'], now):>10}"
    return Text.assemble(
        (set_cell_size(entry["name"], NAME_CELLS), style), (facts, "dim"), no_wrap=True
    )


def count(total, listed, matching=None):
    """What the frame says of a folder: how many, and why some don't show.

    Parameters
    ----------
    total : int
        Everything in the folder.
    listed : int
        What the list holds without a filter (hidden files or not).
    matching : int, optional
        With a filter on: how many of those match it.

    Returns
    -------
    str
        ``"24 items"``, ``"24 items  ·  3 hidden"`` or ``"2 of 24"``.
    """
    if matching is not None:
        return f"{matching} of {listed}"
    text = f"{listed} item{'' if listed == 1 else 's'}"
    hidden = total - listed
    return f"{text}  ·  {hidden} hidden" if hidden else text


def pan(view, dx, dy):
    """A zoomed view moved half its own width or height, kept on the picture.

    Parameters
    ----------
    view : tuple
        ``(zoom, cx, cy)``, the centre from 0 to 1.
    dx, dy : int
        -1, 0 or 1 each.

    Returns
    -------
    tuple
    """
    zoom, cx, cy = view
    half = 0.5 / zoom
    return (
        zoom,
        min(max(half, cx + dx * half), 1 - half),
        min(max(half, cy + dy * half), 1 - half),
    )


class FileList(OptionList):
    """The folder's list. A click selects; a click on the selected row opens."""

    # shown in the footer in the list's own name: its enter is the one that fires
    BINDINGS = [Binding("enter", "select", "open")]

    async def _on_click(self, event):
        clicked = event.style.meta.get("option")
        if clicked is None or self.get_option_at_index(clicked).disabled:
            return
        if clicked == self.highlighted:
            self.action_select()
        else:
            self.highlighted = clicked


class FilterBox(Input):
    """The ``/`` filter: escape clears it, down or enter goes back to the list."""

    BINDINGS = [
        Binding("down", "screen.filter_done", "list", key_display="⏎"),
        Binding("escape", "screen.filter_clear", "clear"),
    ]
