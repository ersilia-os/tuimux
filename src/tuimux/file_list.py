"""The file browser's list and filter box, and the small rules beside them."""

from rich.cells import set_cell_size
from rich.text import Text
from textual.binding import Binding
from textual.widgets import Input, OptionList

from . import images
from .files import _mtime, _size

NAME_CELLS = 26
UP = {"name": "..", "dir": True, "size": 0, "mtime": 0, "up": True}


def _is_picture(name):
    return name.lower().endswith(".png") or images.can_convert(name)


def _row(entry):
    """A file's line in the list: name, size, when it changed."""
    if entry.get("up"):
        return Text("../", style="bold")
    if entry["dir"]:
        return Text(set_cell_size(entry["name"] + "/", NAME_CELLS), style="bold")
    return Text.assemble(
        set_cell_size(entry["name"], NAME_CELLS),
        (f" {_size(entry['size']):>5} {_mtime(entry['mtime']):>8}", "dim"),
        no_wrap=True,
    )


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
        Binding("down", "screen.filter_done", "to the list", key_display="↓ ⏎"),
        Binding("escape", "screen.filter_clear", "clear the filter"),
    ]
