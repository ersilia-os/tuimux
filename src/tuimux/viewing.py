"""What the file browser shows beside its list: text, pictures, zoom (mixed into it).

A picture from another computer arrives in stages, each replacing the last: a
small copy made there (quick over any link, blurred when enlarged), then one as
large as the dialog can show, and the file itself only when you zoom in.
"""

from rich.text import Text
from textual import work
from textual.widgets import OptionList, Static

from . import images, previews
from .file_list import _is_picture, pan
from .files import _mtime, _size
from .picture import FULL, PANE, SMALL, Picture, make_source
from .preview import PEEK_DEBOUNCE
from .theme import AMBER

# A picture larger than this isn't fetched whole until you ask with enter.
ASK_OVER_BYTES = 20_000_000
CACHE_BYTES = 96_000_000  # pictures kept while the browser is open
# How long what was showing stays up while the next file loads: a quick one
# swaps in with no blank flash in between.
HOLD = 0.25
SMALL_PX = 480  # the longest side of the quick first copy
DIRECT_UNDER_BYTES = 150_000  # a file this small is fetched as it is
HOME_VIEW = (1, 0.5, 0.5)


class Viewing:
    """The preview pane: its header line, text, staged pictures and zoom."""

    # ---- the line above the preview ----
    def _head(self):
        entry = self._cur()
        if entry is None or entry["dir"]:
            # nothing matches the filter: the ".." left in the list isn't the news
            lone = entry is None or (self._needle and len(self._rows) == 1)
            name = "" if lone else entry["name"] + "/"
            self.query_one("#file-head", Static).update(Text(name, style="bold"))
            return
        # beside the list, its size and date are already on its row
        facts = []
        if self._full:
            facts = [_size(entry["size"]), _mtime(entry["mtime"])]
        if self._on_picture():
            facts.append("{}×{} px".format(*self._source.true_size))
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

    def _on_picture(self):
        return self._source is not None and self.query_one(Picture).display

    def _need(self):
        """The longest side, in pixels, a picture can take in this dialog."""
        box = self.query_one("#files").size
        cw, ch = self.query_one(Picture).cell
        return max(240, min(4096, max(box.width * cw, box.height * ch)))

    # ---- following the cursor ----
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
        self._view = HOME_VIEW
        if not entry.get("up"):
            self._cursor[self.path] = entry["name"]
        if entry["dir"]:
            self._want = ""
            self.reader.abandon("")
            self._say("")  # its name says it; the footer says enter opens it
            return
        self._want = self._join(entry)
        self.reader.abandon(self._want)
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

    def _pictures(self, entry):
        return self.mode != "off" and _is_picture(entry["name"], self.reader.can_thumb)

    def _waits_for_enter(self, entry):
        return (
            self._pictures(entry)
            and not self.reader.can_thumb  # the whole file would have to come
            and entry["size"] > ASK_OVER_BYTES
            and self._join(entry) not in self._allowed
        )

    def _preview(self, entry, token):
        if token != self._pv_token:
            return
        path = self._join(entry)
        if not self._pictures(entry):
            self._read_head(entry, path, token)
            return
        have = self._sources.get(path)
        if have is not None:
            self._pictured(path, have)
        elif self._waits_for_enter(entry):
            self._details("A large picture. enter loads it.")
            return
        if (have is None or have.stage == SMALL) and path not in self._loading:
            self._load(entry, path, self._need())

    # ---- text ----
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
            self._details(text)
        elif kind == "binary":
            self._details("No preview. o opens it.")
        else:
            complete = entry["size"] <= len(text.encode())
            shown, wraps = previews.build(entry["name"], text, complete)
            state = "" if complete else "the start"
            self._say(shown, state=state, wraps=wraps)

    # ---- pictures ----
    def _source_from(self, data, stage, true_size=None):
        made = images.to_png(data, "copy.png")  # the copy may come as a JPEG
        try:
            return make_source(made, self.mode, stage, true_size) if made else None
        except ValueError:
            return None

    @work(thread=True, group="files-pv")
    def _load(self, entry, path, need, whole=False):
        """Fetch a picture in stages (see the module's note); `whole` skips to
        the file itself."""
        app, size = self.app, entry["size"]
        self._loading.add(path)

        def post(source, why=None):
            app.call_from_thread(self._fetched, entry, path, source, why)

        def wanted():  # still under the cursor, or being fetched ahead
            return path in (self._want, self._ahead)

        try:
            if self.reader.can_thumb and size > DIRECT_UNDER_BYTES and not whole:
                jpeg = images.has_sips()  # a photo travels smaller as a JPEG
                got = self.reader.thumb(path, SMALL_PX, jpeg)
                small = got and self._source_from(got[0], SMALL, got[1])
                if small:
                    post(small)
                    if not wanted():
                        return
                    if max(got[1]) > need * 1.15:
                        got = self.reader.thumb(path, need, jpeg)
                        pane = got and self._source_from(got[0], PANE, got[1])
                        if pane:
                            post(pane)
                            return
                if not wanted():
                    return
            last = [-1]

            def heard(fraction):
                if int(fraction * 20) != last[0]:  # every 5%, not every packet
                    last[0] = int(fraction * 20)
                    app.call_from_thread(self._loading_at, path, fraction)

            data = self.reader.fetch(path, size, heard)
            made = images.to_png(data, entry["name"]) if data else None
            if made is None:
                post(None, "Couldn't read this picture.")
                return
            try:
                post(make_source(made, self.mode, FULL))
            except ValueError as e:
                post(None, f"Can't draw it in this terminal: {e}.")
        finally:
            self._loading.discard(path)

    def _loading_at(self, path, fraction):
        if path == self._want and self.is_attached:
            self._state = f"loading {int(fraction * 100)}%"
            self._head()

    def _fetched(self, entry, path, source, why):
        have = self._sources.get(path)
        if source is not None:
            if have is None or source.stage >= have.stage:
                self._remember(path, source)
            else:
                source = have
        elif have is not None:
            self._no_whole.add(path)  # the copy we have is the best we'll get
            source = have
        if path != self._want or not self.is_attached:
            return  # you moved on: it stays cached for when you come back
        if source is None and path in self.reader.abandoned:
            # its fetch was cut short while you were elsewhere: start it again
            self.reader.abandoned.discard(path)
            self._load(entry, path, self._need())
            return
        self._pictured(path, source, why)

    def _pictured(self, path, source, why=None):
        self._stop_timers()
        if source is None:
            self._details(why)
            return
        self._source = source
        if source.stage == SMALL:
            self._state = "sharpening…"
        elif self._view[0] > 1 and source.stage < FULL and path not in self._no_whole:
            self._state = "loading the original…"
        else:
            self._state = ""
        self.query_one("#file-scroll").display = False
        pic = self.query_one(Picture)
        pic.display = True
        pic.show(source, self._view)
        self._head()
        self.refresh_bindings()
        if self._full and source.stage > SMALL:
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
            and self._pictures(entry)
            and not self._waits_for_enter(entry)
            and path not in self._sources
            and path not in self._loading
        ):
            self._ahead = path
            self._load(entry, path, self._need())

    def _remember(self, path, source):
        self._sources.pop(path, None)
        self._sources[path] = source
        while sum(len(s.png) for s in self._sources.values()) > CACHE_BYTES:
            self._sources.pop(next(iter(self._sources)))  # the oldest goes first

    # ---- zoom ----
    def action_zoom(self, step):
        """Look closer at the picture, or step back out."""
        i = images.ZOOMS.index(self._view[0]) + step
        if 0 <= i < len(images.ZOOMS):
            self._show_view(pan((images.ZOOMS[i], *self._view[1:]), 0, 0))

    def action_whole(self):
        """Show the whole picture again."""
        self._show_view(HOME_VIEW)

    def _show_view(self, view):
        if not self._on_picture() or view == self._view:
            return
        self._view = view
        entry, path = self._cur(), self._want
        src = self._source
        if (
            view[0] > 1
            and src.stage < FULL
            and path not in self._no_whole
            and path not in self._loading
        ):
            # a closer look deserves the file itself; the copy shows meanwhile
            self._load(entry, path, self._need(), whole=True)
        self._pictured(path, src)

    # ---- text in the pane ----
    def _details(self, note):
        self._say(Text(f"\n{note}"))

    def _say(self, content, state="", keep_state=False, wraps=True):
        """Show text in the preview (and take any picture down). `wraps`: it
        flows within the pane's width, not lines that scroll sideways."""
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
        body = self.query_one("#file-text", Static)
        body.set_class(wraps, "-wrap")
        body.update(content)
        self._head()
        self.refresh_bindings()

    def action_page(self, step):
        """Scroll the text preview by a page."""
        view = self.query_one("#file-scroll")
        if step > 0:
            view.scroll_page_down(animate=False)
        else:
            view.scroll_page_up(animate=False)
