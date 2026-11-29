"""Finding sessions: the `/` filter bar and the jump to what waits on you."""

from textual.binding import Binding
from textual.widgets import Input


def _row_text(cells):
    """The lower-cased plain text of a row's cells, for matching."""
    return " ".join(text for cell in cells for text, _ in cell).lower()


def filter_group(rows, terms):
    """Narrow one machine's rows to those matching the filter.

    Parameters
    ----------
    rows : list
        The machine's ``(cells, meta)`` rows; the first is its header.
    terms : list of str
        Lower-cased words; every one must match.

    Returns
    -------
    list
        All the rows when the header alone matches every term. Otherwise the
        header and the live sessions that match, each term found in the header
        or in the session's own row. Empty when nothing matches.
    """
    if not terms or not rows:
        return rows
    head = _row_text(rows[0][0])
    if all(t in head for t in terms):
        return rows
    kept = [
        (cells, meta)
        for cells, meta in rows[1:]
        # only live sessions count: not "＋ new session", not a lost one
        if meta.get("action") == "attach"
        and all(t in head or t in _row_text(cells) for t in terms)
    ]
    return [rows[0], *kept] if kept else []


def next_waiting(row_meta, start):
    """The next row after `start` whose session waits on you, wrapping around.

    Parameters
    ----------
    row_meta : list of dict
        The table's row metas, in display order.
    start : int
        The cursor's row.

    Returns
    -------
    int or None
        The row's index (`start` itself when it is the only one), or None.
    """
    n = len(row_meta)
    for step in range(1, n + 1):
        i = (start + step) % n
        if row_meta[i].get("state") == "waiting":
            return i
    return None


class FilterInput(Input):
    """The filter bar's input: escape clears the filter."""

    BINDINGS = [Binding("escape", "app.filter_clear", "clear", show=False)]


class SessionFilter:
    """The sessions table's filter and jump keys (mixed into Tuimux)."""

    def _filter_bar(self, on):
        self.query_one("#filter-bar").set_class(on, "-on")

    def action_filter(self):
        """Open the filter bar and type into it."""
        self._filter_bar(True)
        self.query_one("#filter", Input).focus()

    def action_filter_clear(self):
        """Drop the filter, hide its bar and go back to the table."""
        box = self.query_one("#filter", Input)
        box.value = ""  # posts Changed, which resets self._filter and repaints
        self._filter = ""
        self._filter_bar(False)
        self._table.focus()
        self._request_render()

    def action_next_waiting(self):
        """Move the cursor to the next session waiting on you."""
        t = self._table
        i = next_waiting(self.row_meta, t.cursor_row)
        if i is None:
            self.notify("Nothing is waiting on you")
            return
        t.focus()
        t.move_cursor(row=i)

    def on_input_changed(self, event: Input.Changed):
        """Narrow the table as you type in the filter bar."""
        # dialogs (rename, login) have inputs too: only the bar filters
        if event.input.id == "filter":
            self._filter = event.value.strip().lower()
            self._request_render()

    def on_input_submitted(self, event: Input.Submitted):
        """Enter in the filter bar: back to the table, the filter stays."""
        if event.input.id == "filter":
            self._filter_bar(bool(self._filter))
            self._table.focus()
