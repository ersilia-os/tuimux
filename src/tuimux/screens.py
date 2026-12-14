"""Dialogs and tables: the confirm, ask, menu, help and go-to screens, and the
two `DataTable`s."""

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import (
    DataTable,
    Input,
    Label,
    OptionList,
)
from textual.widgets.option_list import Option

from .theme import (
    STEEL,
)


class Confirm(ModalScreen[bool]):
    """A yes/no dialog; dismisses with True on yes.

    Parameters
    ----------
    message : str
        The question, in a line; a second line only to warn of a loss.
    ok_label : str
        The option that goes ahead, with its icon: ``"✕  close it"``.
    """

    BINDINGS = [("escape", "no"), ("n", "no"), ("y", "yes")]

    def __init__(self, message, ok_label):
        super().__init__()
        self.message = message
        self.ok_label = ok_label

    def compose(self) -> ComposeResult:
        """Lay out the message and the yes/cancel options."""
        with Vertical(id="dialog"):
            yield Label(self.message, id="dialog-msg")
            yield OptionList(
                Option("↩  cancel", id="cancel"),
                Option(self.ok_label, id="ok"),
                id="menu-list",
            )

    def on_mount(self):
        """Focus the options."""
        self.query_one(OptionList).focus()

    def on_option_list_option_selected(self, e: OptionList.OptionSelected) -> None:
        """Dismiss with True when yes was chosen."""
        self.dismiss(e.option.id == "ok")

    def action_yes(self):
        """Answer yes."""
        self.dismiss(True)

    def action_no(self):
        """Answer no."""
        self.dismiss(False)


class Ask(ModalScreen[str]):
    """A one-line text prompt; dismisses with the text, or "" on escape.

    Parameters
    ----------
    prompt : str
        What is asked, in a few words.
    default : str
        The text the box starts with.
    placeholder : str
        What the empty box says, for what would otherwise be a sentence.
    """

    BINDINGS = [("escape", "cancel")]

    def __init__(self, prompt, default="", placeholder=""):
        super().__init__()
        self.prompt = prompt
        self.default = default
        self.placeholder = placeholder

    def compose(self) -> ComposeResult:
        """Lay out the prompt and its input."""
        with Vertical(id="dialog"):
            yield Label(self.prompt, id="dialog-msg")
            yield Input(
                value=self.default, placeholder=self.placeholder, id="dialog-input"
            )

    def on_mount(self):
        """Focus the input."""
        self.query_one(Input).focus()

    def on_input_submitted(self, e: Input.Submitted) -> None:
        """Dismiss with the typed text."""
        self.dismiss(e.value.strip())

    def action_cancel(self):
        """Dismiss without a choice."""
        self.dismiss("")


class Menu(ModalScreen[str]):
    """The actions for a row (``space``); dismisses with the chosen action id.

    Parameters
    ----------
    title : str
        What the menu is about: a session or a routine name.
    options : list of tuple
        ``(label, action_id)`` pairs, in display order.
    """

    BINDINGS = [("escape", "cancel")]

    def __init__(self, title, options):
        super().__init__()
        self.title_text = title
        self.options = options

    def compose(self) -> ComposeResult:
        """Lay out the title and its actions."""
        with Vertical(id="dialog"):
            yield Label(self.title_text, id="dialog-msg")
            yield OptionList(
                *[Option(t, id=i) for t, i in self.options], id="menu-list"
            )

    def on_mount(self):
        """Focus the actions."""
        self.query_one(OptionList).focus()

    def on_option_list_option_selected(self, e: OptionList.OptionSelected) -> None:
        """Dismiss with the chosen action."""
        self.dismiss(e.option.id)

    def action_cancel(self):
        """Dismiss without a choice."""
        self.dismiss(None)


class Help(ModalScreen[None]):
    """Every key, by group; any of escape, ``?`` or ``q`` closes it.

    Parameters
    ----------
    title : str
    groups : tuple
        ``((group, ((key, what), ...)), ...)``, as in `keys`.
    """

    BINDINGS = [("escape", "close"), ("question_mark", "close"), ("q", "close")]

    def __init__(self, title, groups):
        super().__init__()
        self.title_text = title
        self.groups = groups

    def compose(self) -> ComposeResult:
        """Lay out the keys in two columns: the key, and what it does."""
        width = max(len(key) for _, rows in self.groups for key, _ in rows)
        body = Text()
        for group, rows in self.groups:
            if body:
                body.append("\n")
            if group:
                body.append(f"{group}\n", "bold")
            for key, what in rows:
                body.append(f"  {key:<{width}}", f"bold {STEEL}")
                body.append(f"   {what}\n", "dim")
        body.rstrip()
        # a scrolling box, in focus: the arrows reach the end in a small window
        with VerticalScroll(id="help"):
            yield Label(Text(f"{self.title_text}\n", "bold"))
            yield Label(body)

    def on_mount(self):
        """Take the focus, so the arrow keys scroll the list."""
        self.query_one("#help").focus()

    def action_close(self):
        """Close the help."""
        self.dismiss(None)


class GoTo(ModalScreen[str]):
    """Pick a place to go, or type a path; dismisses with the path, or None.

    Parameters
    ----------
    places : list of tuple
        ``(label, path)`` pairs, in display order.
    """

    BINDINGS = [("escape", "cancel")]

    def __init__(self, places):
        super().__init__()
        self.places = places

    def compose(self) -> ComposeResult:
        """Lay out the path line and the places under it."""
        with Vertical(id="dialog"):
            yield Label("Go to", id="dialog-msg")
            yield Input(placeholder="a path", id="dialog-input", classes="-above-list")
            yield OptionList(
                *[Option(label) for label, _ in self.places], id="menu-list"
            )

    def on_mount(self):
        """Start in the list: most trips are to a known place."""
        self.query_one(OptionList).focus()

    def on_key(self, event):
        """Up from the first place reaches the path line; down leaves it."""
        lst, box = self.query_one(OptionList), self.query_one(Input)
        if event.key == "up" and lst.has_focus and lst.highlighted in (0, None):
            box.focus()
            event.stop()
        elif event.key == "down" and box.has_focus:
            lst.focus()
            event.stop()

    def on_option_list_option_selected(self, e: OptionList.OptionSelected) -> None:
        """Dismiss with the chosen place."""
        self.dismiss(self.places[e.option_index][1])

    def on_input_submitted(self, e: Input.Submitted) -> None:
        """Dismiss with the typed path."""
        self.dismiss(e.value.strip() or None)

    def action_cancel(self):
        """Dismiss without a choice."""
        self.dismiss(None)


class SessionTable(DataTable):
    """The sessions table: enter opens the highlighted session."""

    # DataTable already binds enter→select_cursor (hidden) which posts RowSelected;
    # we just make it visible on the footer as "open". Doing it here — on the
    # focused widget — instead of an app-level priority binding is crucial: a
    # priority binding fires app-wide and would hijack Enter inside the modal
    # menus (selecting a menu option, submitting a rename), breaking them.
    # `right` (drill into the row → actions menu) is also bound here because the
    # table's own column-nav binding would otherwise shadow an app-level one.
    BINDINGS = [
        Binding("enter", "select_cursor", "open", key_display="enter"),
        Binding("right", "app.menu", "menu", show=False),  # app.* → App.action_menu
        Binding("escape", "app.filter_clear", "clear filter", show=False),
        # offered only while the routines panel is open (Tuimux.check_action)
        Binding("tab", "app.to_panel('routines')", "routines", key_display="tab"),
        Binding("shift+tab", "app.to_panel('routines')", show=False),
    ]

    def action_cursor_down(self):
        """Move down; from the last row, on into the routines when they show."""
        if self.cursor_row >= self.row_count - 1 and self.app._panel == "routines":
            self.app.action_to_panel("routines", across=True)
        else:
            super().action_cursor_down()


class RoutineTable(DataTable):
    """The routines panel. Its keys apply only while it has focus."""

    BINDINGS = [
        Binding("enter", "select_cursor", "run", key_display="enter"),
        Binding("tab", "app.to_panel('sessions')", "sessions", key_display="tab"),
        Binding("shift+tab", "app.to_panel('sessions')", show=False),
        Binding("escape", "app.to_panel('sessions')", show=False),
        Binding("n", "app.routine_new", "new"),
        Binding("e", "app.routine_edit", "edit"),
        Binding("d", "app.routine_done", "done"),
        # also there, kept out of the footer so it stays calm
        Binding("x", "app.routine_delete", "delete", show=False),
        Binding("space", "app.routine_menu", "menu"),
        Binding("c", "app.routine_copy", "duplicate", show=False),
        Binding("E", "app.routine_editor", "prompt in $EDITOR", show=False),
    ]

    def action_cursor_up(self):
        """Move up; from the first row, back into the sessions."""
        if self.cursor_row <= 0:
            self.app.action_to_panel("sessions", across=True)
        else:
            super().action_cursor_up()
