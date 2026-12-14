"""The widget that shows one picture, whole or zoomed (drawing is in `images`)."""

from dataclasses import dataclass

from textual import work
from textual.strip import Strip
from textual.widget import Widget

from . import images, png

RENDERED = 12  # views kept ready, so going back to one is instant


@dataclass(eq=False)
class Source:
    """A picture to show.

    Attributes
    ----------
    png : bytes
        The whole picture, as a PNG file.
    width, height : int
        Its size in pixels.
    alpha : bool
        Whether it can have transparent pixels.
    decoded : tuple or None
        Its pixels (`png.decode_png`), which only the ``blocks`` mode needs.
    stage : int
        How much of the file this is: `SMALL` (a quick, blurred copy), `PANE`
        (a copy as large as the dialog can show) or `FULL` (the file itself).
    true_size : tuple of int
        The file's own ``(width, height)``, whatever the stage.
    """

    png: bytes
    width: int
    height: int
    alpha: bool
    decoded: tuple | None = None
    stage: int = 2
    true_size: tuple = (0, 0)


SMALL, PANE, FULL = 0, 1, 2


def make_source(data, mode, stage=FULL, true_size=None):
    """Build a `Source` from PNG bytes.

    Parameters
    ----------
    data : bytes
        A PNG file.
    mode : str
        ``"kitty"`` or ``"blocks"``; ``blocks`` decodes the pixels now.
    stage : int
        `SMALL`, `PANE` or `FULL`.
    true_size : tuple of int, optional
        The original file's size, when `data` is a smaller copy of it.

    Returns
    -------
    Source

    Raises
    ------
    ValueError
        If it isn't a PNG, or ``blocks`` can't decode it.
    """
    width, height = png.png_size(data)
    decoded = png.decode_png(data) if mode == "blocks" else None
    alpha = png.has_alpha(data)
    return Source(
        data, width, height, alpha, decoded, stage, true_size or (width, height)
    )


class Picture(Widget):
    """Shows one picture, as sharp as the terminal allows.

    Parameters
    ----------
    mode : str
        ``"kitty"`` or ``"blocks"`` (`images.mode`).
    tmux : bool
        Whether graphics codes must be wrapped for tmux.
    """

    _last_id = 0x2A00  # image ids are handed out upwards from here

    def __init__(self, mode, tmux, **kwargs):
        super().__init__(**kwargs)
        self.mode, self.tmux = mode, tmux
        self.cell = images.cell_pixels()
        self.source = None
        self._view = (1, 0.5, 0.5)
        self._key = None  # (source, box, rect) wanted on screen
        self._ready = {}  # key -> what `_paint` needs, most recent last
        self._image = 0  # the terminal's id for what is shown
        self._strips = []
        self._resize_timer = None

    @property
    def can_zoom(self):
        """Whether a closer view can be made here."""
        return self.mode == "blocks" or images.has_sips()

    def show(self, source, view=(1, 0.5, 0.5)):
        """Show a picture, or another view of it.

        Parameters
        ----------
        source : Source
        view : tuple
            ``(zoom, cx, cy)``: how many times closer, and the centre (0 to 1).
        """
        if source is not self.source:
            self._ready.clear()
        self.source, self._view = source, view
        self._place()

    def clear(self):
        """Show nothing, and make the terminal forget the picture."""
        self.source = self._key = None
        self._ready.clear()
        self._strips = []
        self._forget()
        self.refresh()

    def _write(self, codes):
        driver = self.app._driver
        if driver is not None:
            driver.write(codes)
            driver.flush()

    def _forget(self):
        if self._image:
            self._write(images.delete(self._image, self.tmux))
            self._image = 0

    def on_resize(self):
        """Refit the picture once the size has settled."""
        # a window being dragged resizes many times: redo the picture once
        if self._resize_timer is not None:
            self._resize_timer.stop()
        self._resize_timer = self.set_timer(0.15, self._resized)

    def _resized(self):
        self.cell = images.cell_pixels()  # the font size may have changed too
        self._place()

    def _place(self):
        width, height = self.size
        src = self.source
        if src is None or not width or not height:
            return
        rect = images.view_rect(src.width, src.height, *self._view)
        box = images.fit(rect[2], rect[3], width, height, self.cell)
        key = (src, box, rect)
        if key == self._key:
            return
        self._key = key
        if key in self._ready:
            self._paint(key, self._ready[key])
        else:
            self._render(key)

    @work(thread=True, group="picture")
    def _render(self, key):
        src, box, rect = key
        if key != self._key:
            return  # the view moved on while this waited its turn
        if self.mode == "kitty":
            pixels = (box[0] * self.cell[0], box[1] * self.cell[1])
            made = images.render(src.png, (src.width, src.height), rect, pixels)
        else:
            made = (src.decoded, rect)
        self.app.call_from_thread(self._paint, key, made)

    def _paint(self, key, made):
        self._ready.pop(key, None)
        self._ready[key] = made
        while len(self._ready) > RENDERED:
            self._ready.pop(next(iter(self._ready)))
        if key != self._key:
            return
        src, box, _ = key
        width = self.size.width
        left = max(0, (width - box[0]) // 2)
        if self.mode == "kitty":
            self._forget()
            Picture._last_id += 1
            self._image = Picture._last_id
            self._write(images.transmit(made, self._image, *box, self.tmux))
            self._strips = [
                images.placeholder_strip(self._image, y, box[0], width, left, src.alpha)
                for y in range(box[1])
            ]
        else:
            self._strips = images.block_strips(*made, *box, width, left)
        self.refresh()

    def render_line(self, y):
        """One line of the picture (blank below it)."""
        if y < len(self._strips) and self._strips[y].cell_length == self.size.width:
            return self._strips[y]
        return Strip.blank(self.size.width)

    def on_unmount(self):
        """Make the terminal forget the picture."""
        self._forget()
