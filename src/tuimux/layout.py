"""Fitting both tables' columns to the window (mixed into Tuimux)."""

from .theme import _COLS, ROUTINE_COLUMNS, SESSION_WIDTHS, fit_columns, routine_columns

SHORT = 30  # rows: below this, frames lose the empty line under their title
_OWNER, _USER = _COLS.index("owner"), _COLS.index("user")
_ROUTINE_KEYS = [key for key, _, _ in ROUTINE_COLUMNS]


def _varies(rows, column):
    """Whether a column says more than one thing: if not, it isn't worth showing."""
    said = {"".join(text for text, _ in cells[column]) for cells, _ in rows}
    return len(said - {""}) > 1


class Layout:
    """Which columns show, and how wide: decided again whenever the window,
    or what the rows say, changes."""

    def _init_layout(self):
        self._cols = None  # the sessions columns on show: (key, header, width)
        self._widths = dict(SESSION_WIDTHS)  # column key → its width right now
        self._col_idx = list(range(len(_COLS)))  # which of a row's cells show
        self._rcol_idx = list(range(len(_ROUTINE_KEYS)))
        self._recolumn = self._rrecolumn = False  # columns to rebuild at next paint

    def _fit(self, rows):
        """Choose the columns for the window; True if they changed."""
        t = self._table
        width = t.scrollable_content_region.width if t is not None else 0
        if width <= 0:
            return False
        org = self._scope == "org"
        cols = fit_columns(
            width, org or _varies(rows, _OWNER), org or _varies(rows, _USER)
        )
        if cols == self._cols:
            return False
        self._cols = cols
        self._widths = {**SESSION_WIDTHS, **{key: w for key, _, w in cols}}
        self._col_idx = [
            _COLS.index("open_in" if key == "open" else key) for key, _, _ in cols
        ]
        self._rcols = routine_columns(cols)
        self._rcol_idx = [_ROUTINE_KEYS.index(key) for key, _, _ in self._rcols]
        # both tables are rebuilt, columns and all, at their next paint
        self._recolumn = self._rrecolumn = True
        self._last_sig = self._last_rsig = None
        self._last_keys = None
        return True

    def _set_columns(self, table, columns):
        table.clear(columns=True)
        for key, header, width in columns:
            table.add_column(header, key=key, width=width)

    def on_resize(self, event):
        """Fit the columns, and the spacing, to the new window size."""
        # a short window gives its empty lines back to the rows
        self.screen_stack[0].set_class(event.size.height < SHORT, "-short")
        self._request_render()
