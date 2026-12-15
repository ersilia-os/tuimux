"""The dashboard's look: palette, Textual theme, stylesheet and table columns."""

from rich.text import Text
from textual.theme import Theme

# A graphite palette: greys everywhere, colour only where it means something.
AGENT = "#8fa8d0"  # an AI agent (claude) in a session's tabs
AMBER = "#e5c07b"  # waiting on you / no ssh / a warning
GREEN = "#98c379"  # active session / running / working
MUTED = "#5c6370"  # gray (offline status dot)
RED = "#e06c75"  # a routine that failed / can't run
STEEL = "#6c8ebf"  # focus: the focused panel's frame, the cursor

THEME = Theme(
    name="tuimux",
    primary=STEEL,
    secondary="#8b929e",
    accent=STEEL,
    foreground="#d7dae0",
    background="#16181c",
    surface="#1b1e23",
    panel="#23272e",
    success=GREEN,
    warning=AMBER,
    error=RED,
    dark=True,
)

# The sessions table's columns (key, header, width). Fixed widths, sized to
# the widest realistic content in each column so the table reads as evenly
# distributed (and the separator rule lines up):
#   NAME    dot + hostname; longest real name ~23, sub-login rows a bit more
#   STATE   a computer's ("local", "online · relay", "offline", "no ssh") or
#           a session's ("running…", "waiting", "idle")
#   UPTIME  values are tiny ("2d"); the header sets the floor
#   FOLDER  a short basename on session rows, doubling as the machine hint
#           ("tailscale up --ssh", "no account", "last seen 2h ago")
#   TABS    "N  <active-cmd>"
#   OPEN IN longest is "lost — not restored" (19)
#   OWNER   "miquel@" / "tag:dev"        SSH USER  "mduranfrigola"
#   CPU · RAM · GPU  machine header rows only: how big and how busy each is,
#           "64c 92% · 512G 6% · 4×A6000 2 free" (capacity.py)
# key, header, the width it would like, the least it can do with
SESSION_COLUMNS = (
    ("name", "NAME", 26, 22),
    # fits "online · relay", the animated "running…" and, in the routines
    # table, a schedule like "monthly 2 09:00"
    ("state", "STATE", 15, 15),
    ("uptime", "UPTIME", 6, 6),
    ("folder", "FOLDER", 22, 18),
    ("tabs", "TABS", 13, 13),
    ("open", "OPEN IN", 20, 20),
    ("owner", "OWNER", 10, 10),
    ("user", "SSH USER", 14, 14),
    ("capacity", "CPU · RAM · GPU", 34, 18),
)
# column key → the width it would like
SESSION_WIDTHS = {key: width for key, _, width, _ in SESSION_COLUMNS}
# In a window too narrow for every column at its least width, these go, the
# first one first. NAME, STATE and FOLDER always stay; CPU · RAM · GPU is the
# last to go (at its least width it leaves the GPU out).
_DROP_ORDER = ("user", "owner", "uptime", "tabs", "open", "capacity")
# Room to spare is handed out in this order, each column up to the width given.
_GROW = (("name", 26), ("folder", 22), ("capacity", 34), ("folder", 44), ("name", 34))


def fit_columns(width, owner=True, user=True):
    """The sessions columns that fit a window, and their widths.

    Parameters
    ----------
    width : int
        The table's width in characters.
    owner, user : bool
        Whether OWNER and SSH USER are worth a column (they aren't while every
        row would say the same).

    Returns
    -------
    tuple of tuple
        ``(key, header, width)`` per column shown, in display order. Each
        takes its width plus two characters of padding.
    """
    skip = {k for k, on in (("owner", owner), ("user", user)) if not on}
    widths = {key: low for key, _, _, low in SESSION_COLUMNS if key not in skip}

    def taken():
        return sum(w + 2 for w in widths.values())

    for key in _DROP_ORDER:
        if taken() <= width:
            break
        widths.pop(key, None)
    spare = max(0, width - taken())
    for key, top in _GROW:
        if key in widths and spare > 0:
            more = max(0, min(spare, top - widths[key]))
            widths[key] += more
            spare -= more
    return tuple((k, h, widths[k]) for k, h, _, _ in SESSION_COLUMNS if k in widths)


# The routines table's columns, each spanning whole sessions columns, so every
# routines column starts exactly where a sessions column does.
ROUTINE_COLUMNS = (
    ("name", "ROUTINE", ("name",)),
    ("schedule", "SCHEDULE", ("state", "uptime")),
    ("status", "THIS RUN", ("folder",)),
    ("next", "NEXT", ("tabs", "open")),
    ("mode", "MODE", ("owner", "user", "capacity")),
)


def routine_columns(session_columns):
    """The routines columns that go with a sessions layout.

    Parameters
    ----------
    session_columns : tuple of tuple
        What `fit_columns` returned.

    Returns
    -------
    tuple of tuple
        ``(key, header, width)``: each as wide as the sessions columns it
        spans. A column whose sessions columns are all gone goes too, but
        NEXT first takes the place of MODE, or else of SCHEDULE: when a
        routine runs next matters more than either.
    """
    widths = {key: width for key, _, width in session_columns}
    out = []
    for key, header, spans in ROUTINE_COLUMNS:
        seen = [widths[k] for k in spans if k in widths]
        if seen:
            out.append((key, header, sum(seen) + 2 * (len(seen) - 1)))
    keys = [key for key, _, _ in out]
    if "next" not in keys:
        gives = "mode" if "mode" in keys else "schedule"
        out = [("next", "NEXT", w) if k == gives else (k, h, w) for k, h, w in out]
    return tuple(out)


# Colour convention, the same in both panels (keep to it when adding styles):
#   machine colour → a machine's NAME on its header row, in both tables (it
#                    matches that machine's tmux status bar). Nothing under the
#                    header is coloured: session and routine names are plain.
#   green → only the status dot of a machine you can use (see _marker).
#   amber → waits on you: Claude asked something, a run to read or finish, a
#           box you can't SSH into yet. Only a question blinks.
#   red   → broken: a failed run, no claude, a bad schedule.
#   blue  → "claude" in the TABS column (AGENT).
#   steel → keys and focus ($primary), e.g. a key named in a hint.
#   plain → active (running, working, starting); dim → everything else:
#           metadata, idle or offline, off, done, scheduled.
#   bold  → machine names, their dots, and the item a hint is about.


def _marker(state):
    """The bold status dot in front of a machine's NAME — a traffic light for how
    reachable it is: ● green = usable (local / online over SSH), ● amber = online
    but no working SSH (or too busy to answer), ● gray = a non-SSH device (phone),
    ● dim = still checking, ○ gray = offline."""
    if state == "up":
        return ("● ", f"bold {GREEN}")
    if state == "warn":
        return ("● ", f"bold {AMBER}")
    if state == "device":
        return ("● ", f"bold {MUTED}")
    if state == "checking":
        return ("● ", "dim")
    return ("○ ", f"bold {MUTED}")  # offline


# Per-session STATE word → style. A Claude session is one of three states:
#   running — actively generating (things happening)
#   waiting — expecting a response FROM YOU: the one thing that wants you, so it
#             blinks amber (the only blink in the UI, kept rare so it truly pops)
#   idle    — up but nothing happening (finished, sitting at the input box)
# Non-agent sessions are "running" (a live command) or "idle" (a shell), dim.
_STATE_STYLE = {
    "waiting": f"blink bold {AMBER}",
    "running": "",
    "idle": "dim",
}

# What a row says while an action on it is in flight (until the host is re-probed).
_PENDING_LABEL = {
    "kill": "closing…",
    "detach": "detaching…",
    "fit": "fitting…",
    "rename": "renaming…",
    "awake": "☕ …",
}


# Table columns in display order. A "cell" is a tuple of (text, style) segments
# so one cell can mix styles (e.g. a dim marker + a bold host name); an empty
# tuple renders blank. _row() builds a (cells, meta) pair, filling only the
# columns you name and leaving the rest empty — keeps _view readable.
_COLS = (
    "name",
    "state",
    "uptime",
    "folder",
    "tabs",
    "open_in",
    "owner",
    "user",
    "capacity",
)


def cell_text(segments):
    """A table cell: its ``(text, style)`` segments as one `rich.text.Text`."""
    txt = Text()
    for text, style in segments:
        txt.append(text, style=style or None)
    return txt


def _row(meta, **cells):
    return (tuple(cells.get(c, ()) for c in _COLS), meta)


# The dashboard's stylesheet (Tuimux.CSS).
APP_CSS = """
    Screen { background: $surface; }
    /* Every panel sits on one grid: the same margins, padding, frame and title
       placement, so their columns line up. Frames are quiet grey; only the
       focused panel's frame takes the accent.
       One left edge for everything: a frame's title starts three columns in
       from its border, and so does all text inside it (padding 1 plus a table
       cell's own padding of 1; text that isn't in a table gets padding 2) and
       the footer under it. An empty line sits under each frame's title, and
       one under each table's column headers; a short window (.-short) drops
       the first so no row is lost. */
    #table-wrap, #preview, #routines-wrap {
        border: round $foreground 12%;
        border-title-color: $foreground 55%;
        border-title-style: bold;
        border-title-align: left;
        border-subtitle-color: $text-muted;
        border-subtitle-align: right;
        padding: 1 1 0 1;
        margin: 0 2 1 2;
    }
    #table-wrap { height: 3fr; margin: 1 2 1 2; }
    #preview, #routines-wrap { height: 2fr; }
    #preview {
        background: $surface; color: $text; overflow: hidden; padding: 1 2 0 2;
    }
    Screen.-short #table-wrap, Screen.-short #routines-wrap { padding: 0 1 0 1; }
    Screen.-short #preview { padding: 0 2 0 2; }
    Screen > Footer { padding: 0 5 0 4; }
    #table-wrap:focus-within, #routines-wrap:focus-within {
        border: round $primary 70%;
        border-title-color: $foreground;
    }
    /* Tables sit flat on their panel: no fill, no focus tint, no header band,
       no hover band. Focus shows on the panel's frame instead (focus-within),
       and only the focused table shows its cursor — a soft band that leaves
       the row's own colours alone (cursor_foreground_priority="renderable"). */
    /* A table wider than its panel still scrolls sideways (trackpad, or
       shift + wheel), but draws no horizontal bar: it cost a row and looked
       heavy. The vertical bar stays, one cell wide, only when rows overflow. */
    DataTable {
        height: 1fr; background: transparent;
        scrollbar-size-horizontal: 0; scrollbar-size-vertical: 1;
    }
    DataTable:focus { background-tint: $foreground 0%; }
    DataTable > .datatable--header,
    DataTable:focus > .datatable--header {
        color: $foreground 45%; text-style: bold;
        background: transparent; background-tint: $foreground 0%;
    }
    DataTable > .datatable--cursor { background: transparent; text-style: none; }
    DataTable:focus > .datatable--cursor { background: $primary 18%; text-style: none; }
    DataTable > .datatable--hover { background: transparent; }
    /* The `/` filter: one flat line under the sessions table, shown only while
       you type in it or a filter is set. */
    #filter-bar { height: 1; display: none; padding: 0 1; }
    #filter-bar.-on { display: block; }
    #filter-slash { width: 2; color: $primary; text-style: bold; }
    #filter, #filter:focus {
        width: 1fr; height: 1; border: none; padding: 0; background: transparent;
    }
    #routine-detail {
        height: 4; padding: 1 1 0 1; color: $text-muted;  /* rule, gap, 2 lines */
        border-top: solid $foreground 8%;
    }
    /* The routine form: flat one-line fields on a soft fill (no boxes), quiet
       labels above them, hints aligned with the field text, focus as a tint. */
    #form {
        width: 92; height: auto; max-height: 100%; padding: 1 3; margin: 1;
        background: $panel; border: round $foreground 20%;
        overflow-y: auto;
    }
    #form-title {
        width: 1fr; color: $foreground; text-style: bold;
        padding: 0 0 1 0; border-bottom: solid $foreground 10%;
    }
    #form .row { height: auto; }
    #form .col { width: 1fr; height: auto; }
    #form .col:first-of-type { margin-right: 2; }
    #form .field { color: $text-muted; margin-top: 1; height: 1; }
    #form .hint { height: 1; padding: 0 1; }
    #f-claude { display: none; }
    #form Input, #form TextArea, #form Select > SelectCurrent {
        border: none; background: $surface; padding: 0 1;
    }
    #form Input, #form Select > SelectCurrent { height: 1; }
    #form Select { height: auto; }
    #form Input:focus, #form TextArea:focus, #form Select:focus > SelectCurrent {
        background: $primary 22%;
    }
    #form TextArea { height: 4; }
    #f-error { margin-top: 1; height: auto; display: none; }
    #form-keys {
        margin-top: 1; padding: 1 0 0 0; border-top: solid $foreground 10%;
        width: 1fr;
    }
    /* Dialogs are alike: one frame, one padding, a bold title on the left
       with an empty line under it, and options that start under the title. */
    #dialog, #help {
        height: auto; padding: 1 3; margin: 1;
        background: $panel; border: round $foreground 20%;
    }
    #dialog { width: 60; }
    #dialog-msg { width: 1fr; padding: 0 0 1 0; text-style: bold; }
    /* the same flat one-row box as the routine form's fields */
    #dialog-input {
        height: 1; border: none; padding: 0 1; background: $surface;
    }
    #dialog-input.-above-list { margin-bottom: 1; }
    #dialog-input:focus { background: $primary 22%; }
    #menu-list {
        height: auto; max-height: 14; border: none;
        background: $panel; padding: 0;
    }
    #menu-list > .option-list--option { padding: 0; }
    #menu-list > .option-list--option-highlighted { background: $primary 20%; }
    #files {
        width: 94%; height: 94%; padding: 1 1 0 1;
        background: $panel; border: round $foreground 20%;
        border-title-color: $foreground; border-subtitle-color: $warning;
    }
    #files Footer { background: $panel; }
    #files-body { height: 1fr; padding: 0 1 1 1; }
    #files-left { width: 46; height: 1fr; }
    #files.-narrow #files-left { width: 35; }
    #file-columns { height: 1; margin-bottom: 1; }
    #file-list { height: 1fr; border: none; background: $panel; padding: 0; }
    #file-list > .option-list--option-highlighted { background: $primary 20%; }
    #file-filter-bar { height: 1; display: none; }
    #file-filter-bar.-on { display: block; }
    #file-filter-slash { width: 2; color: $foreground 50%; }
    #file-filter { height: 1; border: none; padding: 0; background: $panel; }
    #file-view { width: 1fr; height: 1fr; padding: 0 0 0 2; }
    #file-head { height: 1; margin-bottom: 1; }
    #file-scroll { height: 1fr; }
    #file-text { width: auto; height: auto; }
    #file-text.-wrap { width: 100%; }
    #help { width: auto; max-width: 90%; max-height: 90%; overflow-y: auto; }
    #file-pic { width: 1fr; height: 1fr; }
    #files.-full #files-left { display: none; }
    ModalScreen { align: center middle; background: $background 70%; }
"""
