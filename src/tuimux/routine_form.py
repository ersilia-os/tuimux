"""The form that adds or edits a routine, and its prompt in $EDITOR."""

import os
import shlex
import subprocess
import tempfile
from datetime import datetime

from rich.text import Text
from textual.app import ComposeResult, SuspendNotSupported
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, Label, Select, TextArea

from . import routines, schedule
from .theme import AMBER, RED, STEEL

MODES = ("interactive", "unattended")
# what the chosen mode (or, unattended, the chosen permissions) means
HOW = {
    "interactive": "Claude waits for you in its session.",
    "auto": "Claude runs alone: safe actions go ahead, risky ones are refused.",
    "allow list": "Claude runs alone, with only the tools you list.",
}
SCHEDULES = (
    "daily 09:00 · weekdays 09:00 · weekly mon,thu 09:00 · monthly 1 09:00 · every 6h"
)


def saved(routine, typed):
    """The routine the form saves: what you typed over what it does not show.

    Parameters
    ----------
    routine : dict
        The routine the form opened with.
    typed : dict
        The form's fields.

    Returns
    -------
    dict
        `typed`, with ``login``, ``ask_done`` and ``enabled`` as `routine` had
        them: they are set in ``routines.toml`` and from the panel.
    """
    return {
        **typed,
        "login": routine.get("login", ""),
        "ask_done": routine.get("ask_done", True),
        "enabled": routine["enabled"],
    }


def edit_in_editor(app, text):
    """Open `text` in $EDITOR (vi if unset), suspending the dashboard meanwhile.

    Parameters
    ----------
    app : textual.app.App
        The running app, suspended while the editor is open.
    text : str
        The text to edit.

    Returns
    -------
    str or None
        The edited text, or None if the editor couldn't run.
    """
    editor = shlex.split(os.environ.get("VISUAL") or os.environ.get("EDITOR") or "vi")
    fd, path = tempfile.mkstemp(prefix="tuimux-prompt-", suffix=".md")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        with app.suspend():
            rc = subprocess.run([*editor, path]).returncode
        if rc != 0:
            return None
        with open(path) as f:
            return f.read()
    except SuspendNotSupported:
        app.notify("can't open an editor from this terminal", severity="warning")
        return None
    except OSError:
        return None
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def _keys(*pairs):
    """A key-hint line styled like the footer: steel keys, muted actions."""
    out = Text()
    for i, (key, what) in enumerate(pairs):
        if i:
            out.append("   ")
        out.append(key, f"bold {STEEL}")
        out.append(f" {what}", "dim")
    return out


class RoutineForm(ModalScreen[dict]):
    """Add or edit a routine. Dismisses with the routine dict, or None."""

    BINDINGS = [
        ("escape", "cancel", "cancel"),
        ("ctrl+s", "save", "save"),
        # ctrl+o: the text fields keep ctrl+e (end of line) for themselves
        Binding("ctrl+o", "editor", "prompt in $EDITOR", priority=True),
    ]

    def __init__(self, routine, hosts, taken, title=None, check_claude=None):
        super().__init__()
        self.routine = routine
        self.hosts = hosts
        self.taken = taken  # names already used by other routines
        self.title_text = title or (
            "edit routine" if routine["name"] else "new routine"
        )
        # check_claude(host, callback) reports where claude lives on a computer
        self.check_claude = check_claude

    def compose(self) -> ComposeResult:
        """Lay out the routine's fields."""
        r = self.routine
        host = r["host"] if r["host"] in self.hosts else self.hosts[0]
        with Vertical(id="form"):
            yield Label(self.title_text, id="form-title")
            with Horizontal(classes="row"):
                with Vertical(classes="col"):
                    yield Label("name", classes="field")
                    yield Input(r["name"], placeholder="lit-digest", id="f-name")
                with Vertical(classes="col"):
                    yield Label("computer", classes="field")
                    yield Select(
                        [(h, h) for h in self.hosts],
                        value=host,
                        allow_blank=False,
                        id="f-host",
                    )
            yield Label("", id="f-claude", classes="hint")
            with Horizontal(classes="row"):
                # the schedule on the left: the line under the row is about it
                with Vertical(classes="col"):
                    yield Label("schedule", classes="field")
                    yield Input(r["schedule"], id="f-schedule")
                with Vertical(classes="col"):
                    yield Label("folder", classes="field")
                    yield Input(r["folder"], placeholder="~", id="f-folder")
            yield Label("", id="f-next", classes="hint")
            yield Label("prompt", classes="field")
            yield TextArea(r["prompt"], placeholder="/literature-digest", id="f-prompt")
            with Horizontal(classes="row"):
                with Vertical(classes="col"):
                    yield Label("mode", classes="field")
                    yield Select(
                        [(m, m) for m in MODES],
                        value=r.get("mode") or "interactive",
                        allow_blank=False,
                        id="f-mode",
                    )
                with Vertical(classes="col", id="f-perms-col"):
                    yield Label("permissions", classes="field")
                    yield Select(
                        [(p, p) for p in routines.PERMISSIONS],
                        value=routines.permissions(r),
                        allow_blank=False,
                        id="f-perms",
                    )
            yield Label("", id="f-how", classes="hint")
            yield Label("allowed tools", classes="field", id="f-allow-label")
            yield Input(
                r.get("allow", ""),
                placeholder="Read,Grep,WebFetch,Bash(gh *)",
                id="f-allow",
            )
            yield Label("", id="f-error")
            yield Label(
                _keys(("ctrl+s", "save"), ("ctrl+o", "editor"), ("esc", "cancel")),
                id="form-keys",
            )

    def on_mount(self):
        """Focus the name and show the schedule, computer and mode."""
        self.query_one("#f-name", Input).focus()
        self._preview_schedule(self.routine["schedule"])
        self._check(str(self.query_one("#f-host", Select).value))
        self._show_mode()

    def on_input_changed(self, e: Input.Changed) -> None:
        """Show what a schedule means as you type it."""
        if e.input.id == "f-schedule":
            self._preview_schedule(e.value)

    def on_select_changed(self, e: Select.Changed) -> None:
        """Check the chosen computer, or switch the mode's fields."""
        if e.select.id == "f-host":
            self._check(str(e.value))
        elif e.select.id in ("f-mode", "f-perms"):
            self._show_mode()

    def _show_mode(self):
        # unattended needs its permissions; the tools box only for an allow list
        alone = str(self.query_one("#f-mode", Select).value) == "unattended"
        perms = str(self.query_one("#f-perms", Select).value)
        listed = alone and perms == "allow list"
        # out of sight, still in its place: the mode keeps its half of the row
        self.query_one("#f-perms-col").visible = alone
        for field in ("#f-allow-label", "#f-allow"):
            self.query_one(field).display = listed
        how = "interactive" if not alone else perms
        self.query_one("#f-how", Label).update(Text(HOW[how], "dim"))

    def _preview_schedule(self, text):
        # Live: when it would next run, or what's wrong with the phrase.
        hint = self.query_one("#f-next", Label)
        try:
            sched = schedule.parse(text)
        except ValueError as err:
            msg = f"{err}" if text.strip() else SCHEDULES
            hint.update(Text(msg, style=AMBER if text.strip() else "dim"))
            return
        now = datetime.now()
        t = schedule.next_slot(sched, now, now.timestamp())
        hint.update(
            Text(f"{schedule.describe(text)}  ·  next {t:%a %d %b, %H:%M}", "dim")
        )

    def _check(self, host):
        # the line under the computer speaks only when something is wrong
        self.query_one("#f-claude", Label).display = False
        if self.check_claude is not None:
            self.check_claude(host, self._show_claude)

    def _show_claude(self, host, where):
        # where: a path (found), "" (not there) or None (couldn't reach it)
        if not self.is_mounted or str(self.query_one("#f-host", Select).value) != host:
            return  # the form closed, or you picked another computer meanwhile
        label = self.query_one("#f-claude", Label)
        label.display = not where
        if where == "":
            label.update(Text(f"no claude on {host}", RED))
        elif where is None:
            label.update(Text(f"couldn't reach {host} to look for claude", AMBER))

    @staticmethod
    def _schedule_error(text):
        try:
            schedule.parse(text)
        except ValueError as err:
            return f"schedule: {err}"
        return ""

    def _error(self, msg):
        err = self.query_one("#f-error", Label)
        err.update(Text(msg, style=AMBER))
        err.display = True  # hidden until there's something to say

    def action_editor(self):
        """Edit the prompt in $EDITOR."""
        area = self.query_one("#f-prompt", TextArea)
        text = edit_in_editor(self.app, area.text)
        if text is not None:
            area.text = text.strip("\n")

    def action_save(self):
        """Validate the form and dismiss with the routine."""
        typed = {
            "name": self.query_one("#f-name", Input).value.strip(),
            "host": str(self.query_one("#f-host", Select).value),
            "folder": self.query_one("#f-folder", Input).value.strip() or "~",
            "schedule": " ".join(self.query_one("#f-schedule", Input).value.split()),
            "mode": str(self.query_one("#f-mode", Select).value),
            "permissions": str(self.query_one("#f-perms", Select).value),
            "allow": self.query_one("#f-allow", Input).value.strip(),
            "prompt": self.query_one("#f-prompt", TextArea).text.strip("\n"),
        }
        r = saved(self.routine, typed)
        try:
            routines.check_name(r["name"])
        except ValueError as err:
            return self._error(str(err))
        if r["name"] in self.taken:
            return self._error(f"name: {r['name']} is already used")
        err = self._schedule_error(r["schedule"])
        if err:
            return self._error(err)
        if not r["prompt"].strip():
            return self._error("prompt: write what claude should start with")
        self.dismiss(r)

    def action_cancel(self):
        """Dismiss without a choice."""
        self.dismiss(None)
