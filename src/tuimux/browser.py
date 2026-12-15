"""The file browser: walk a computer's folders, look at its files, download them.

This is the dialog and its folders; what shows beside the list is in `viewing`,
what you can do with a file in `transfers`.
"""

import posixpath

from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, ScrollableContainer, Vertical
from textual.screen import ModalScreen
from textual.widgets import Footer, Input, OptionList, Static
from textual.widgets.option_list import Option

from . import file_list, images, keys
from .file_list import UP, FileList, FilterBox, _row, pan
from .files import LIST_LIMIT, Reader, arrange, parent, tilde
from .picture import Picture
from .screens import GoTo, Help
from .transfers import Transfers
from .viewing import HOME_VIEW, Viewing

RECENT = 8  # folders the "go to" list remembers
NARROW = 90  # under this many columns the list gives up its MODIFIED column


class FileBrowser(Viewing, Transfers, ModalScreen[None]):
    """Walk one computer's folders; text and pictures preview beside the list.

    Parameters
    ----------
    host, login : str
        The computer, and the SSH user to read as.
    folder : str
        Where to start (``~`` and ``~/x`` are that user's home).
    local : bool
        Whether it's this computer.
    places : list of tuple, optional
        ``(label, folder)`` pairs offered by "go to": its sessions' folders.
    """

    # The footer shows the few keys you need every time; ? lists them all.
    BINDINGS = [
        Binding("space", "look", "look"),
        Binding("backspace", "up", "up", key_display="⌫"),
        Binding("slash", "filter", "filter", key_display="/"),
        Binding("plus", "zoom(1)", "zoom in", key_display="+"),
        Binding("minus", "zoom(-1)", "zoom out", key_display="-"),
        Binding("d", "download", "download"),
        Binding("o", "open_app", "app"),
        Binding("question_mark", "help", "all keys", key_display="?"),
        Binding("escape", "back", "back"),
        Binding("enter", "open", show=False),
        Binding("equals_sign", "zoom(1)", show=False),  # + without shift
        Binding("0", "whole", show=False),
        Binding("up", "arrow(0, -1)", show=False),
        Binding("down", "arrow(0, 1)", show=False),
        Binding("left", "arrow(-1, 0)", show=False),
        Binding("right", "arrow(1, 0)", show=False),
        Binding("s", "sort", show=False),
        Binding("full_stop", "hidden", show=False),
        Binding("r", "reload", show=False),
        Binding("tilde", "home", show=False),
        Binding("g", "go_to", show=False),
        Binding("left_square_bracket", "history(-1)", show=False),
        Binding("right_square_bracket", "history(1)", show=False),
        Binding("c", "copy_path", show=False),
        Binding("t", "session_here", show=False),
        Binding("shift+up", "page(-1)", show=False),
        Binding("shift+down", "page(1)", show=False),
        Binding("pageup", "page(-1)", show=False),
        Binding("pagedown", "page(1)", show=False),
    ]

    def __init__(self, host, login, folder, local, places=()):
        super().__init__()
        self.host, self.login = host, login
        self.reader = Reader(host, login, local)
        self.places = list(places)
        self._start = folder or "~"
        self.path = ""  # the folder shown, once the first listing lands
        self._home = ""  # what "~" turned out to be
        self._all = []  # everything in it
        self._rows = []  # what the list shows, in order
        self._hidden = self._newest = self._full = self._narrow = False
        self._needle = ""  # the / filter
        self._counted = ""  # "24 items · 3 not shown"
        self._ls_token = 0  # bumped per listing / preview: late answers are dropped
        self._pv_token = 0
        self._listings = {}  # folder -> its entries, for an instant return
        self._cursor = {}  # folder -> the name your cursor was on
        self._trail, self._at = [], -1  # folders visited, and where you are in them
        self._stepping = False  # moving along the trail, not adding to it
        self._pending = []  # the preview and blank-out timers
        self._sources = {}  # path -> the best copy of its picture so far
        self._loading = set()  # paths being fetched right now
        self._no_whole = set()  # pictures whose file itself can't be shown here
        self._allowed = set()  # big pictures you asked to load
        self._want = self._ahead = ""  # the path under the cursor; the one ahead
        self._source = None  # the picture on show
        self._view = HOME_VIEW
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
                    yield Static(file_list.header(False), id="file-columns")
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
        self._fit()
        self.query_one(FileList).focus()
        self._open(self._start)

    def on_unmount(self):
        """Close the shell and put the terminal back as it was."""
        self.reader.close()
        if self._restore is not None:
            self._restore()
            self._restore = None

    def on_resize(self, _event):
        """Give the preview room when the window gets narrow."""
        self._fit()

    def _fit(self):
        narrow = self.app.size.width < NARROW
        self.query_one("#files").set_class(narrow, "-narrow")
        # and the footer's keys stand closer, so they all fit
        self.query_one(Footer).compact = narrow
        self._columns(narrow)
        if narrow != self._narrow:
            self._narrow = narrow
            if self.path:
                self._refill()

    def _columns(self, narrow):
        header = file_list.header(self._newest, narrow)
        self.query_one("#file-columns", Static).update(header)

    # ---- folders ----
    def _title(self, loading=False):
        parts = [self.host, tilde(self.path, self.reader.home) or self._start]
        if len(self._all) >= LIST_LIMIT:
            parts.append(f"the first {LIST_LIMIT:,} shown")
        if loading:
            parts.append("loading…")
        self.query_one("#files").border_title = "  ·  ".join(parts)

    def _open(self, path, select=""):
        """Show a folder: at once if it was seen before, then as it is now."""
        self._ls_token += 1
        known = self._home if path == "~" else path
        if known in self._listings:
            self._show_folder(known, self._listings[known], select)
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
            self._stepping = False
            if not self.path and asked != "~":
                # the session's folder is gone, or isn't yours: start from home
                self.notify(f"{asked}: {error}; showing your home folder")
                self._open("~")
            elif not self.path:
                self._say(f"{self.host}: {error}. Press r to try again.")
            else:
                self.notify(f"{asked}: {error}", severity="warning")
            return
        if asked == "~":
            self._home = path
        if path == self.path and entries == self._all:
            self._title()  # what was shown from memory is still right
            return
        self._show_folder(path, entries, select)

    def _show_folder(self, path, entries, select=""):
        if path != self.path:  # another folder: its own filter, a step on the trail
            self._needle = ""
            self.query_one(FilterBox).value = ""
            self._filter_bar(False)
            if not self._stepping:
                self._trail = [*self._trail[: self._at + 1], path]
                self._at = len(self._trail) - 1
        self._stepping = False
        self._listings[path] = entries
        self.path, self._all = path, entries
        self._title()
        self._fill(select)

    def _fill(self, select=""):
        shown = arrange(self._all, self._hidden, self._newest, self._needle)
        self._rows = ([UP] if self.path != "/" else []) + shown
        listed = shown
        if self._needle:
            listed = arrange(self._all, self._hidden, self._newest, "")
        self._counted = file_list.count(
            len(self._all), len(listed), len(shown) if self._needle else None
        )
        self._note()
        lst = self.query_one(FileList)
        lst.set_options([Option(_row(e, narrow=self._narrow)) for e in self._rows])
        names = [e["name"] for e in self._rows]
        select = select or self._cursor.get(self.path, "")
        if select in names:
            lst.highlighted = names.index(select)
        elif self._rows:
            lst.highlighted = min(1, len(self._rows) - 1) if self.path != "/" else 0
        if not shown:
            why = "No match." if self._needle else "Empty."
            if self._all and not self._needle:
                why = "Only hidden files. . shows them."
            self._say(why)

    def _refill(self):
        cur = self._cur()
        self._fill(cur["name"] if cur else "")

    def _cur(self):
        i = self.query_one(FileList).highlighted
        return self._rows[i] if i is not None and i < len(self._rows) else None

    def _join(self, entry):
        return posixpath.join(self.path, entry["name"])

    # ---- keys ----
    def check_action(self, action, parameters):
        """Offer only the keys that apply to what is on screen."""
        entry = self._cur()
        if isinstance(self.focused, FilterBox):  # typing: only the filter's keys
            return action in ("filter_clear", "filter_done")
        if action in ("up", "filter", "sort", "hidden", "reload", "home"):
            return not self._full
        if action in ("go_to", "history", "session_here"):
            return not self._full
        if action == "arrow" and parameters[0] == 0:
            return self._full  # in the list, up and down are the list's own
        if action == "zoom":
            return (
                self._full and self._on_picture() and self.query_one(Picture).can_zoom
            )
        if action == "whole":
            return self._full and self._view[0] > 1
        if action == "look":
            return entry is not None and not entry["dir"]
        if action == "download":
            return entry is not None and not entry.get("up")
        if action == "open_app":
            return entry is not None and not entry["dir"]
        return True

    def action_help(self):
        """List every key."""
        self.app.push_screen(Help("File browser", keys.BROWSER))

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

    def action_history(self, step):
        """Go back or forward through the folders you visited."""
        at = self._at + step
        if 0 <= at < len(self._trail):
            self._at, self._stepping = at, True
            self._open(self._trail[at])

    def action_go_to(self):
        """Pick a place to go: home, a session's folder, a recent one, a path."""
        recent = [p for p in reversed(self._trail) if p != self.path]
        recent = list(dict.fromkeys(recent))[:RECENT]
        places = [("Home", "~"), ("/", "/")]
        home = self.reader.home
        places += [(f"{name}  ·  {tilde(f, home)}", f) for name, f in self.places]
        places += [(f"recent  ·  {tilde(p, home)}", p) for p in recent]
        self.app.push_screen(GoTo(places), lambda path: path and self._open(path))

    def action_reload(self):
        """Read the folder again."""
        self._open(self.path or self._start)

    def action_hidden(self):
        """Show or hide dotfiles."""
        self._hidden = not self._hidden
        self._refill()

    def action_sort(self):
        """Switch between sorting by name and newest first."""
        self._newest = not self._newest
        self._columns(self._narrow)
        self._refill()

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

    def action_look(self):
        """Show the file on its own, or go back to the list (quick look)."""
        entry = self._cur()
        if entry is not None and not entry["dir"]:
            self._set_full(not self._full)

    def on_option_list_option_selected(self, e: OptionList.OptionSelected) -> None:
        """Enter on a row."""
        e.stop()
        self.action_open()

    def _set_full(self, full):
        self._full = full
        self.query_one("#files").set_class(full, "-full")
        if not full:
            self._view = HOME_VIEW
            if self._on_picture():
                self.query_one(Picture).show(self._source, self._view)
            self.query_one(FileList).focus()
        elif self._on_picture():
            self._fetch_ahead()
        self._head()  # on its own, the file's line also says its size and date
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
