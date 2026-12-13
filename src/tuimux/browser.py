"""The file browser: walk a computer's folders and look at its files."""

import posixpath
import re

from rich.cells import set_cell_size
from rich.syntax import Syntax
from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, ScrollableContainer, Vertical
from textual.screen import ModalScreen
from textual.strip import Strip
from textual.widget import Widget
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option

from . import images
from .files import Reader, _mtime, _size, parent
from .hosts import PEEK_DEBOUNCE

# A picture larger than this isn't fetched until you ask for it with enter.
ASK_OVER_BYTES = 20_000_000
CACHE_BYTES = 64_000_000  # pictures kept while the browser is open
NAME_CELLS = 26
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_UP = {"name": "..", "dir": True, "size": 0, "mtime": 0, "up": True}
_KEYS = "↑↓ move  ·  enter open  ·  ← up  ·  . hidden files  ·  esc close"
_KEYS_FULL = "↑↓ next file  ·  pgup/pgdn scroll  ·  enter or esc back to the list"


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


class Picture(Widget):
    """Shows one PNG, as sharp as the terminal allows (see `images`).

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
        self._png = self._decoded = self._box = self._timer = None
        self._image = 0
        self._strips = []

    def show(self, png, decoded=None):
        """Show a picture.

        Parameters
        ----------
        png : bytes
            The PNG file.
        decoded : tuple, optional
            Its pixels (`images.decode_png`), needed in ``blocks`` mode.
        """
        self._png, self._decoded, self._box = png, decoded, None
        self._place()

    def clear(self):
        """Show nothing, and make the terminal forget the picture."""
        self._png = self._decoded = self._box = None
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
        # a window being dragged resizes many times: resend the picture once
        if self._timer is not None:
            self._timer.stop()
        self._timer = self.set_timer(0.15, self._place)

    def _place(self):
        width, height = self.size
        if self._png is None or not width or not height:
            return
        box = images.fit(*images.png_size(self._png), width, height)
        if box == self._box:
            return
        self._box = box
        left = (width - box[0]) // 2
        if self.mode == "kitty":
            self._forget()
            Picture._last_id += 1
            self._image = Picture._last_id
            self._write(images.transmit(self._png, self._image, *box, self.tmux))
            self._strips = [
                images.placeholder_strip(self._image, y, box[0], width, left)
                for y in range(box[1])
            ]
        elif self._decoded:
            self._strips = images.block_strips(self._decoded, *box, width, left)
        self.refresh()

    def render_line(self, y):
        """One line of the picture (blank below it)."""
        if y < len(self._strips) and self._strips[y].cell_length == self.size.width:
            return self._strips[y]
        return Strip.blank(self.size.width)

    def on_unmount(self):
        """Make the terminal forget the picture."""
        self._forget()


class FileBrowser(ModalScreen[None]):
    """Walk one computer's folders; text and pictures preview beside the list.

    Parameters
    ----------
    host, login : str
        The computer, and the SSH user to read as.
    folder : str
        Where to start (``~`` and ``~/x`` are that user's home).
    local : bool
        Whether it's this computer.
    """

    BINDINGS = [
        Binding("escape", "back", "close"),
        Binding("left,backspace", "up", "up a folder"),
        Binding("right", "open", "open"),
        Binding("full_stop", "hidden", "hidden files"),
        # these reach the screen only in the full view, where the list is hidden
        Binding("up", "move(-1)", show=False),
        Binding("down", "move(1)", show=False),
        Binding("enter", "open", show=False),
        Binding("pageup", "scroll(-1)", show=False),
        Binding("pagedown", "scroll(1)", show=False),
    ]

    def __init__(self, host, login, folder, local):
        super().__init__()
        self.host = host
        self.reader = Reader(host, login, local)
        self._start = folder or "~"
        self.path = ""  # the folder shown, once the first listing lands
        self._all = []  # everything in it
        self._rows = []  # what the list shows, in order
        self._hidden = False
        self._full = False
        self._ls_token = 0  # bumped per listing / preview: late answers are dropped
        self._pv_token = 0
        self._timer = None
        self._cache = {}  # path -> (png, decoded)
        self._allowed = set()  # big pictures you asked to load
        self._restore = None  # puts tmux's passthrough setting back
        self.mode = images.mode()
        self.tmux = images.in_tmux()
        if self.mode == "kitty" and self.tmux:
            self._restore = images.allow_passthrough()
            if self._restore is None:
                self.mode = "blocks"

    def compose(self) -> ComposeResult:
        """Lay out the list and the preview beside it."""
        with Vertical(id="files") as box:
            box.border_subtitle = _KEYS
            with Horizontal(id="files-body"):
                yield OptionList(id="file-list")
                with Vertical(id="file-view"):
                    with ScrollableContainer(id="file-scroll"):
                        yield Static(id="file-text")
                    yield Picture(self.mode, self.tmux, id="file-pic")

    def on_mount(self):
        """Focus the list and read the starting folder."""
        self.query_one("#file-pic").display = False
        self.query_one(OptionList).focus()
        self._say("loading…")
        self._open(self._start)

    def on_unmount(self):
        """Close the shell and put the terminal back as it was."""
        self.reader.close()
        if self._restore is not None:
            self._restore()
            self._restore = None

    # ---- folders ----
    def _open(self, path, select=""):
        self._ls_token += 1
        self._list(path, select, self._ls_token)

    @work(thread=True, group="files-ls")
    def _list(self, path, select, token):
        result = self.reader.list_dir(path)
        self.app.call_from_thread(self._listed, token, path, select, result)

    def _listed(self, token, asked, select, result):
        if token != self._ls_token:
            return
        path, entries, error = result
        if error:
            if not self.path and asked != "~":
                # the session's folder is gone, or isn't yours: start from home
                self.notify(f"{asked}: {error}; showing your home folder")
                self._open("~")
            elif not self.path:
                self._say(f"{self.host}: {error}")
            else:
                self.notify(f"{asked}: {error}", severity="warning")
            return
        self.path, self._all = path, entries
        self.query_one("#files").border_title = f"{self.host}  ·  {path}"
        self._fill(select)

    def _fill(self, select=""):
        shown = [e for e in self._all if self._hidden or not e["name"].startswith(".")]
        self._rows = ([_UP] if self.path != "/" else []) + shown
        lst = self.query_one(OptionList)
        lst.set_options([Option(_row(e)) for e in self._rows])
        names = [e["name"] for e in self._rows]
        if select in names:
            lst.highlighted = names.index(select)
        elif self._rows:
            lst.highlighted = min(1, len(self._rows) - 1) if self.path != "/" else 0
        if not shown:
            self._say(
                "This folder is empty." if not self._all else "Only hidden files."
            )

    def _cur(self):
        i = self.query_one(OptionList).highlighted
        return self._rows[i] if i is not None and i < len(self._rows) else None

    def _join(self, entry):
        return posixpath.join(self.path, entry["name"])

    # ---- keys ----
    def action_back(self):
        """Leave the full view, or close the browser."""
        if self._full:
            self._set_full(False)
        else:
            self.dismiss(None)

    def action_up(self):
        """Go to the folder above."""
        if self.path and self.path != "/" and not self._full:
            self._open(parent(self.path), select=posixpath.basename(self.path))

    def action_hidden(self):
        """Show or hide dotfiles."""
        cur = self._cur()
        self._hidden = not self._hidden
        self._fill(cur["name"] if cur else "")

    def action_move(self, step):
        """Move to the next or previous file (from the full view)."""
        lst = self.query_one(OptionList)
        if step > 0:
            lst.action_cursor_down()
        else:
            lst.action_cursor_up()

    def action_scroll(self, step):
        """Scroll the text preview by a page."""
        view = self.query_one("#file-scroll")
        if step > 0:
            view.scroll_page_down(animate=False)
        else:
            view.scroll_page_up(animate=False)

    def action_open(self):
        """Go into the folder, or show the file on its own."""
        entry = self._cur()
        if entry is None:
            return
        if entry.get("up"):
            self.action_up()
        elif entry["dir"]:
            if not self._full:
                self._open(self._join(entry))
        elif self._waits_for_enter(entry):
            self._allowed.add(self._join(entry))
            self._preview(entry, self._pv_token)
        else:
            self._set_full(not self._full)

    def on_option_list_option_selected(self, e: OptionList.OptionSelected) -> None:
        """Enter on a row."""
        e.stop()
        self.action_open()

    def _set_full(self, full):
        self._full = full
        box = self.query_one("#files")
        box.set_class(full, "-full")
        box.border_subtitle = _KEYS_FULL if full else _KEYS
        if not full:
            self.query_one(OptionList).focus()

    # ---- preview ----
    def on_option_list_option_highlighted(
        self, e: OptionList.OptionHighlighted
    ) -> None:
        """Preview the highlighted file once the cursor rests."""
        self._pv_token += 1
        token = self._pv_token
        if self._timer is not None:
            self._timer.stop()
        entry = self._cur()
        if entry is None:
            return
        if entry["dir"]:
            what = "The folder above." if entry.get("up") else "A folder."
            self._say(f"{what} Press enter to open it.")
            return
        self._timer = self.set_timer(PEEK_DEBOUNCE, lambda: self._preview(entry, token))

    def _waits_for_enter(self, entry):
        return (
            self.mode != "off"
            and _is_picture(entry["name"])
            and entry["size"] > ASK_OVER_BYTES
            and self._join(entry) not in self._allowed
        )

    def _preview(self, entry, token):
        if token != self._pv_token:
            return
        path = self._join(entry)
        if self.mode != "off" and _is_picture(entry["name"]):
            if self._waits_for_enter(entry):
                self._details(entry, "A large picture. Press enter to load it.")
            elif path in self._cache:
                self._pictured(token, entry, self._cache[path])
            else:
                self._say(f"loading {entry['name']} ({_size(entry['size'])}) …")
                self._fetch(entry, path, token)
        else:
            self._head(entry, path, token)

    @work(thread=True, group="files-pv")
    def _head(self, entry, path, token):
        if token != self._pv_token:
            return  # the cursor moved on while this waited its turn
        kind, text = self.reader.head(path)
        self.app.call_from_thread(self._texted, token, entry, kind, text)

    def _texted(self, token, entry, kind, text):
        if token != self._pv_token:
            return
        if kind == "error":
            self._details(entry, text)
        elif kind == "binary":
            self._details(entry, "No preview for this kind of file.")
        elif not text.strip():
            self._details(entry, "An empty file.")
        else:
            text = _CONTROL.sub("", text.expandtabs(4))
            lexer = Syntax.guess_lexer(entry["name"], code=text)
            self._say(
                Syntax(text, lexer, theme="ansi_dark", background_color="default")
            )

    @work(thread=True, group="files-pv")
    def _fetch(self, entry, path, token):
        if token != self._pv_token:
            return
        data = self.reader.fetch(path)
        png = images.to_png(data, entry["name"]) if data else None
        decoded = why = None
        if png is None:
            why = "Couldn't read this picture."
        elif self.mode == "blocks":
            try:
                decoded = images.decode_png(png)
            except ValueError as e:
                png, why = None, f"Can't draw it in this terminal: {e}."
        self.app.call_from_thread(self._pictured, token, entry, (png, decoded), why)

    def _pictured(self, token, entry, picture, why=None):
        png, decoded = picture
        if png is not None:
            self._remember(self._join(entry), picture)
        if token != self._pv_token:
            return
        if png is None:
            self._details(entry, why)
            return
        self.query_one("#file-scroll").display = False
        pic = self.query_one(Picture)
        pic.display = True
        pic.show(png, decoded)

    def _remember(self, path, picture):
        self._cache.pop(path, None)
        self._cache[path] = picture
        while sum(len(p[0]) for p in self._cache.values()) > CACHE_BYTES:
            self._cache.pop(next(iter(self._cache)))  # the oldest goes first

    def _details(self, entry, note):
        self._say(
            Text.assemble(
                (entry["name"], "bold"),
                (
                    f"\n{_size(entry['size'])}  ·  changed {_mtime(entry['mtime'])}",
                    "dim",
                ),
                f"\n\n{note}",
            )
        )

    def _say(self, content):
        """Show text in the preview (and take any picture down)."""
        pic = self.query_one(Picture)
        if pic.display:
            pic.clear()
            pic.display = False
        scroll = self.query_one("#file-scroll")
        scroll.display = True
        scroll.scroll_home(animate=False)
        if isinstance(content, str):
            content = Text(content, style="dim")
        self.query_one("#file-text", Static).update(content)
