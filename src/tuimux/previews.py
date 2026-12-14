"""What the file browser shows for a text file: formatted where it helps."""

import csv
import io
import json
import re

from rich.markdown import Markdown
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text

TABLE_ROWS = 50
TABLE_COLUMNS = 12
CELL = 28  # characters of a table cell shown
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def _table(text, delimiter):
    rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
    rows = [r for r in rows if r]
    if len(rows) < 2 or len(rows[0]) < 2:
        return None
    table = Table(box=None, padding=(0, 1), header_style="bold")
    for name in rows[0][:TABLE_COLUMNS]:
        table.add_column(name[:CELL], no_wrap=True)
    width = min(len(rows[0]), TABLE_COLUMNS)
    for row in rows[1 : TABLE_ROWS + 1]:
        cells = [c[:CELL] for c in row[:width]]
        table.add_row(*cells, *[""] * (width - len(cells)))
    return table


def build(name, text, complete=True):
    """The preview of a text file.

    Markdown is formatted, CSV and TSV become a table of their first rows, and
    JSON is indented when all of it is here; anything else is shown as it is,
    with colours by language.

    Parameters
    ----------
    name : str
        The file's name, for its kind.
    text : str
        The file, or its start.
    complete : bool
        Whether `text` is the whole file.

    Returns
    -------
    tuple
        ``(renderable, wraps)``: `wraps` says it wants the pane's full width
        (flowing text) rather than its own (lines that scroll sideways).
    """
    text = _CONTROL.sub("", text)  # tabs stay: a TSV file needs them
    low = name.lower()
    if low.endswith((".md", ".markdown")):
        return Markdown(text), True
    if low.endswith((".csv", ".tsv")):
        if not complete:  # the last line may be cut mid-row
            text = text[: text.rfind("\n") + 1] or text
        try:
            table = _table(text, "\t" if low.endswith(".tsv") else ",")
        except csv.Error:
            table = None
        if table is not None:
            return table, False
    text = text.expandtabs(4)
    if low.endswith(".json") and complete:
        try:
            text = json.dumps(json.loads(text), indent=2, ensure_ascii=False)
        except ValueError:
            pass
    if not text.strip():
        return Text("An empty file.", style="dim"), True
    lexer = Syntax.guess_lexer(name, code=text)
    return Syntax(text, lexer, theme="ansi_dark", background_color="default"), False
