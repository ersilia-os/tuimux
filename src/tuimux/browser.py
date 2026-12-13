"""The file browser: walk a computer's folders, look at its files, download them."""

import posixpath
import re

from rich.syntax import Syntax
from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, ScrollableContainer, Vertical
from textual.screen import ModalScreen
from textual.widgets import Footer, Input, OptionList, Static
from textual.widgets.option_list import Option

from . import images
from .file_list import UP, FileList, FilterBox, _is_picture, _row, pan
from .files import LIST_LIMIT, Reader, _mtime, _size, arrange, parent
from .hosts import PEEK_DEBOUNCE
from .picture import Picture, make_source
from .theme import AMBER
from .transfers import Transfers

# A picture larger than this isn't fetched until you ask for it with enter.
ASK_OVER_BYTES = 20_000_000
CACHE_BYTES = 96_000_000  # pictures kept while the browser is open
# How long what was showing stays up while the next file loads: a quick one
# swaps in with no blank flash in between.
HOLD = 0.25
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_HOME_VIEW = (1, 0.5, 0.5)


class FileBrowser(Transfers, ModalScreen[None]):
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
        Binding("enter", "open", "back to the list"),
        Binding("backspace", "up", "up a folder", key_display="⌫"),
        Binding("slash", "filter", "filter", key_display="/"),
        Binding("s", "sort", "sort"),
        Binding("full_stop", "hidden", "hidden files", key_display="."),
        Binding("down", "arrow(0, 1)", "move", key_display="↑↓←→"),
        Binding("plus", "zoom(1)", "zoom in", key_display="+"),
        Binding("equals_sign", "zoom(1)", show=False),  # + without shift
        Binding("minus", "zoom(-1)", "zoom out", key_display="-"),
        Binding("0", "whole", "whole picture"),
        Binding("d", "download", "download"),
        Binding("o", "open_app", "open in its app"),
        Binding("escape", "back", "back"),
        Binding("up", "arrow(0, -1)", show=False),
        Binding("left", "arrow(-1, 0)", show=False),
        Binding("right", "arrow(1, 0)", show=False),
        Binding("r", "reload", show=False),
        Binding("tilde", "home", show=False),
        Binding("shift+up", "page(-1)", show=False),
        Binding("shift+down", "page(1)", show=False),
        Binding("pageup", "page(-1)", show=False),
        Binding("pagedown", "page(1)", show=False),
    ]

    def __init__(self, host, login, folder, local):
        super().__init__()
        self.host, self.login = host, login
        self.reader = Reader(host, login, local)
        self._start = folder or "~"
        self.path = ""  # the folder shown, once the first listing lands
        self._all = []  # everything in it
        self._rows = []  # what the list shows, in order
        self._hidden = self._newest = self._full = False
        self._needle = ""  # the / filter
        self._ls_token = 0  # bumped per listing / preview: late answers are dropped
        self._pv_token = 0
        self._pending = []  # the pending preview and blank-out timers
        self._sources = {}  # path -> the picture fetched from it
        self._fetching = set()  # paths being fetched right now
        self._allowed = set()  # big pictures you asked to load
        self._source = None  # the picture on show
        self._view = _HOME_VIEW
        self._state = ""  # what the header says is going on
        self._step = 1  # the direction you last moved in, for fetching ahead
        self._last_row = 0
        self._restore = None  # puts tmux's passthrough setting back
        self.mode = images.mode()
        self.tmux = images.in_tmux()
        if self.mode == "kitty" and self.tmux:
            self._restore = images.allow_passthrough()
            if self._restore is None:
                self.mode = "blocks"

    def compose(self) -> ComposeResult:
        """Lay out the list and the preview beside it."""
        with Vertical(id="files"):
            with Horizontal(id="files-body"):
                with Vertical(id="files-left"):
                    yield FileList(id="file-list")
                    with Horizontal(id="file-filter-bar"):
                        yield Static("/ ", id="file-filter-slash")
                        yield FilterBox(id="file-filter")
                with Vertical(id="file-view"):
                    yield Static(id="file-head")
                    with ScrollableContainer(id="file-scroll"):
                        yield Static(id="file-text")
                    yield Picture(self.mode, self.tmux, id="file-pic")
            yield Footer()

    def on_mount(self):
        """Focus the list and read the starting folder."""
        self.query_one(Picture).display = False
        self.query_one(FileList).focus()
        self._open(self._start)

    def on_unmount(self):
        """Close the shell and put the terminal back as it was."""
        self.reader.close()
        if self._restore is not None:
            self._restore()
            self._restore = None

    # ---- folders ----
    def _title(self, loading=False):
        parts = [self.host, self.path or self._start]
        if self._newest:
            parts.append("newest first")
        if len(self._all) >= LIST_LIMIT:
            parts.append(f"the first {LIST_LIMIT:,} shown")
        if loading:
            parts.append("loading…")
        self.query_one("#files").border_title = "  ·  ".join(parts)

    def _open(self, path, select=""):
        self._ls_token += 1
        self._title(loading=True)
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
            self._title()
            if not self.path and asked != "~":
                # the session's folder is gone, or isn't yours: start from home
                self.notify(f"{asked}: {error}; showing your home folder")
                self._open("~")
            elif not self.path:
                self._say(f"{self.host}: {error}. Press r to try again.")
            else:
                self.notify(f"{asked}: {error}", severity="warning")
            return
        if path != self.path:  # another folder: its own filter
            self._needle = ""
            self.query_one(FilterBox).value = ""
            self._filter_bar(False)
        self.path, self._all = path, entries
        self._title()
        self._fill(select)

    def _fill(self, select=""):
        shown = arrange(self._all, self._hidden, self._newest, self._needle)
        self._rows = ([UP] if self.path != "/" else []) + shown
        lst = self.query_one(FileList)
        lst.set_options([Option(_row(e)) for e in self._rows])
        names = [e["name"] for e in self._rows]
        if select in names:
            lst.highlighted = names.index(select)
        elif self._rows:
            lst.highlighted = min(1, len(self._rows) - 1) if self.path != "/" else 0
        if not shown:
            why = "Nothing here matches." if self._needle else "This folder is empty."
            if self._all and not self._needle:
                why = "Only hidden files here. Press . to show them."
            self._say(why)

    def _cur(self):
        i = self.query_one(FileList).highlighted
        return self._rows[i] if i is not None and i < len(self._rows) else None

    def _join(self, entry):
        return posixpath.join(self.path, entry["name"])

    def _on_picture(self):
        return self._source is not None and self.query_one(Picture).display

    # ---- keys ----
    def check_action(self, action, parameters):
        """Offer only the keys that apply to what is on screen."""
        entry = self._cur()
        if isinstance(self.focused, FilterBox):  # typing: only the filter's keys
            return action in ("filter_clear", "filter_done")
        if action in ("up", "filter", "sort", "hidden", "reload", "home"):
            return not self._full
        if action == "arrow" and parameters[0] == 0:
            return self._full  # in the list, up and down are the list's own
        if action == "zoom":
            return (
                self._full and self._on_picture() and self.query_one(Picture).can_zoom
            )
        if action == "whole":
            return self._full and self._view[0] > 1
        if action == "download":
            return entry is not None and not entry.get("up")
        if action == "open_app":
            return entry is not None and not entry["dir"]
        return True

    def action_back(self):
        """Step back: the whole picture, the list, no filter, then close."""
        if self._view[0] > 1:
            self.action_whole()
        elif self._full:
            self._set_full(False)
        elif self._needle:
            self.action_filter_clear()
        else:
            self.dismiss(None)

    def action_up(self):
        """Go to the folder above."""
        if self.path and self.path != "/":
            self._open(parent(self.path), select=posixpath.basename(self.path))

    def action_home(self):
        """Go to the home folder."""
        self._open("~")

    def action_reload(self):
        """Read the folder again."""
        cur = self._cur()
        self._open(self.path or self._start, select=cur["name"] if cur else "")

    def action_hidden(self):
        """Show or hide dotfiles."""
        self._hidden = not self._hidden
        self._refill()

    def action_sort(self):
        """Switch between sorting by name and newest first."""
        self._newest = not self._newest
        self._title()
        self._refill()

    def _refill(self):
        cur = self._cur()
        self._fill(cur["name"] if cur else "")

    def action_arrow(self, dx, dy):
        """An arrow key outside the list: folders, files, or around a picture."""
        if not self._full:
            if dx < 0:
                self.action_up()
            elif dx > 0:
                self.action_open()
        elif self._view[0] > 1:
            self._show_view(pan(self._view, dx, dy))
        else:
            lst = self.query_one(FileList)
            if dx + dy > 0:
                lst.action_cursor_down()
            else:
                lst.action_cursor_up()

    def action_zoom(self, step):
        """Look closer at the picture, or step back out."""
        i = images.ZOOMS.index(self._view[0]) + step
        if 0 <= i < len(images.ZOOMS):
            self._show_view(pan((images.ZOOMS[i], *self._view[1:]), 0, 0))

    def action_whole(self):
        """Show the whole picture again."""
        self._show_view(_HOME_VIEW)

    def _show_view(self, view):
        if not self._on_picture() or view == self._view:
            return
        self._view = view
        self.query_one(Picture).show(self._source, view)
        self._head()
        self.refresh_bindings()

    def action_page(self, step):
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
        self.query_one("#files").set_class(full, "-full")
        if not full:
            self._view = _HOME_VIEW
            if self._on_picture():
                self.query_one(Picture).show(self._source, self._view)
            self._head()
            self.query_one(FileList).focus()
        self.refresh_bindings()

    # ---- the / filter ----
    def _filter_bar(self, on):
        self.query_one("#file-filter-bar").set_class(on, "-on")

    def action_filter(self):
        """Narrow the list by name as you type."""
        self._filter_bar(True)
        self.query_one(FilterBox).focus()

    def action_filter_done(self):
        """Back to the list, keeping what the filter left."""
        self._filter_bar(bool(self._needle))
        self.query_one(FileList).focus()

    def action_filter_clear(self):
        """Drop the filter."""
        self.query_one(FilterBox).value = ""  # posts Changed, which refills
        self._filter_bar(False)
        self.query_one(FileList).focus()

    def on_input_changed(self, e: Input.Changed) -> None:
        """Refill the list as the filter changes."""
        if e.value.strip() != self._needle:
            self._needle = e.value.strip()
            self._refill()

    def on_input_submitted(self, e: Input.Submitted) -> None:
        """Enter in the filter goes back to the list."""
        self.action_filter_done()

    # ---- preview ----
    def _head(self):
        """The line above the preview: the file, and what is going on."""
        entry = self._cur()
        if entry is None or entry["dir"]:
            name = "" if entry is None else entry["name"] + "/"
            self.query_one("#file-head", Static).update(Text(name, style="bold"))
            return
        facts = [_size(entry["size"]), f"changed {_mtime(entry['mtime'])}"]
        if self._on_picture():
            facts.append(f"{self._source.width}×{self._source.height} px")
            if self._view[0] > 1:
                facts.append(f"{self._view[0]}× zoom")
        line = Text.assemble(
            (entry["name"], "bold"), ("".join(f"  ·  {f}" for f in facts), "dim")
        )
        if self._state:
            line.append(f"  ·  {self._state}", style=AMBER)
        line.no_wrap, line.overflow = True, "ellipsis"
        self.query_one("#file-head", Static).update(line)

    def _stop_timers(self):
        for timer in self._pending:
            timer.stop()
        self._pending = []

    def on_option_list_option_highlighted(
        self, e: OptionList.OptionHighlighted
    ) -> None:
        """Preview the highlighted file once the cursor rests."""
        self._pv_token += 1
        token = self._pv_token
        self._stop_timers()
        self._step = 1 if e.option_index >= self._last_row else -1
        self._last_row = e.option_index
        self.refresh_bindings()
        entry = self._cur()
        if entry is None:
            return
        self._view = _HOME_VIEW
        if entry["dir"]:
            self.reader.abandon("")
            what = "The folder above." if entry.get("up") else "A folder."
            self._say(f"{what} Press enter to open it.")
            return
        self.reader.abandon(self._join(entry))
        self._state = "loading…"
        self._head()
        self._pending = [
            self.set_timer(PEEK_DEBOUNCE, lambda: self._preview(entry, token)),
            # what was showing stays a moment, then makes way for the wait
            self.set_timer(HOLD, lambda: self._blank(token)),
        ]

    def _blank(self, token):
        if token == self._pv_token and self._state:
            self._say("", keep_state=True)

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
        if self.mode == "off" or not _is_picture(entry["name"]):
            self._read_head(entry, path, token)
        elif self._waits_for_enter(entry):
            self._details(entry, "A large picture. Press enter to load it.")
        elif path in self._sources:
            self._pictured(entry, path, self._sources[path])
        elif path not in self._fetching:
            self._fetch(entry, path)

    @work(thread=True, group="files-pv")
    def _read_head(self, entry, path, token):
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
            self._details(
                entry, "No preview for this kind of file. Press o to open it."
            )
        elif not text.strip():
            self._details(entry, "An empty file.")
        else:
            more = entry["size"] > len(text.encode())
            text = _CONTROL.sub("", text.expandtabs(4))
            lexer = Syntax.guess_lexer(entry["name"], code=text)
            shown = Syntax(text, lexer, theme="ansi_dark", background_color="default")
            self._say(shown, state="the start of the file" if more else "")

    @work(thread=True, group="files-pv")
    def _fetch(self, entry, path):
        self._fetching.add(path)
        source = why = None
        try:
            data = self.reader.fetch(path, entry["size"])
            made = images.to_png(data, entry["name"]) if data else None
            if made is None:
                why = "Couldn't read this picture."
            else:
                try:
                    source = make_source(made, self.mode)
                except ValueError as e:
                    why = f"Can't draw it in this terminal: {e}."
        finally:
            self._fetching.discard(path)
        self.app.call_from_thread(self._fetched, entry, path, source, why)

    def _fetched(self, entry, path, source, why):
        if source is not None:
            self._remember(path, source)
        cur = self._cur()
        if cur is None or cur["dir"] or self._join(cur) != path:
            return  # you moved on: it stays cached for when you come back
        if source is None and path in self.reader.abandoned:
            # its fetch was cut short while you were elsewhere: start it again
            self.reader.abandoned.discard(path)
            self._fetch(entry, path)
            return
        self._pictured(entry, path, source, why)

    def _pictured(self, entry, path, source, why=None):
        self._stop_timers()
        if source is None:
            self._details(entry, why)
            return
        self._source, self._state = source, ""
        self.query_one("#file-scroll").display = False
        pic = self.query_one(Picture)
        pic.display = True
        pic.show(source, self._view)
        self._head()
        self.refresh_bindings()
        if self._full:
            self._fetch_ahead()

    def _fetch_ahead(self):
        """Fetch the next picture in the direction of travel, for a quick flip."""
        i = self._last_row + self._step
        if not 0 <= i < len(self._rows):
            return
        entry = self._rows[i]
        path = self._join(entry)
        if (
            not entry["dir"]
            and _is_picture(entry["name"])
            and entry["size"] <= ASK_OVER_BYTES
            and path not in self._sources
            and path not in self._fetching
        ):
            self._fetch(entry, path)

    def _remember(self, path, source):
        self._sources.pop(path, None)
        self._sources[path] = source
        while sum(len(s.png) for s in self._sources.values()) > CACHE_BYTES:
            self._sources.pop(next(iter(self._sources)))  # the oldest goes first

    def _details(self, entry, note):
        self._say(Text(f"\n{note}"))

    def _say(self, content, state="", keep_state=False):
        """Show text in the preview (and take any picture down)."""
        self._stop_timers()
        if not keep_state:
            self._state = state
        self._source = None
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
        self._head()
        self.refresh_bindings()
