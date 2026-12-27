"""What you can do to sessions and machines: open, detach, fit, close, rename."""

import re
import subprocess
import tempfile
import time

from rich.text import Text
from textual import work

from . import keys
from .browser import FileBrowser
from .config import ACTION_TIMEOUT, HOSTS_TIMEOUT
from .hosts import _ENV, ENGINE, _run, host_action, host_read
from .links import find_urls
from .screens import (
    Ask,
    Confirm,
    Help,
    Menu,
)

# Opening a surface drives a GUI (AppleScript on macOS), which can take seconds.
SPAWN_TIMEOUT = 30
_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def _session_options(meta):
    """The menu for a session row: ``[(label, action_id)]``.

    Parameters
    ----------
    meta : dict
        The row's meta (``action`` is "attach" or "new"; ``open`` whether it's
        open in a local tab).

    Returns
    -------
    list of tuple
    """
    if meta["action"] != "attach":
        return [
            ("↵  in a tab", "open"),
            ("⊕  in a window", "window"),
            ("✎  name it first", "rename"),
        ]
    opened = meta.get("open")
    opts = [
        ("↵  go to its tab" if opened else "↵  open in a tab", "open"),
        ("⊕  open in a window", "window"),
        ("✎  rename", "rename"),
        ("⧉  open a link", "links"),
    ]
    if opened:  # only meaningful when it's actually open
        opts.append(("⏏  detach", "detach"))
        opts.append(("⤢  fit to this terminal", "fit"))
    opts.append(("✕  close", "close"))
    return opts


def _machine_options(meta):
    """The menu for a computer's row: ``[(label, action_id)]``.

    Parameters
    ----------
    meta : dict
        The row's meta: ``action`` is "machine" for a computer you can use
        (``awake`` says whether it is kept awake), "none" for one you can't.

    Returns
    -------
    list of tuple
    """
    opts = []
    if meta["action"] == "machine":
        awake = "☕  let it sleep" if meta.get("awake") else "☕  keep awake"
        opts = [
            ("▤  files", "browse"),
            ("+  new session", "new"),
            (awake, "awake"),
        ]
    opts.append(("@  SSH user", "login"))
    opts.append(("⌂  Tailscale console", "console"))
    return opts


# The keys that act on the sessions table: they don't apply, and leave the
# footer, while the routines panel has focus.
SESSION_KEYS = {
    "menu",
    "rename",
    "detach",
    "browse",
    "links",
    "close",
    "filter",
    "next_waiting",
}


class SessionActions:
    """The sessions table's key actions (mixed into Tuimux)."""

    def _cur(self):
        t = self._table
        if t is not None and 0 <= t.cursor_row < len(self.row_meta):
            return self.row_meta[t.cursor_row]
        return None

    @work(thread=True)
    def _spawn(self, args):
        # Off the UI thread, and with stderr kept: a terminal that can't be
        # opened must say so here, not scribble on the screen or fail unseen.
        # A file, not a pipe: what the engine starts (a browser, a terminal) can
        # outlive it holding stderr, and a pipe would keep us waiting for it.
        with tempfile.TemporaryFile() as errs:
            try:
                rc = subprocess.run(
                    ["bash", ENGINE, *args],
                    env=_ENV,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=errs,
                    timeout=SPAWN_TIMEOUT,
                ).returncode
            except subprocess.TimeoutExpired:
                return
            errs.seek(0)
            lines = _ANSI.sub("", errs.read().decode(errors="replace")).split("\n")
        lines = [ln.strip() for ln in lines if ln.strip()]
        if rc and lines:
            self.call_from_thread(self.notify, lines[-1], severity="error", timeout=10)

    def _act(self, kind, host, login, *args):
        # Show the action on its row at once ("closing…", the new name, …); the
        # re-probe after it finishes confirms the real outcome.
        session = None if kind == "awake" else args[0]
        new_name = args[1] if kind == "rename" else None
        self._pending[(host, login, session)] = (kind, new_name, time.monotonic())
        self._request_render()
        self._act_worker(kind, host, login, *args)

    @work(thread=True)
    def _act_worker(self, kind, host, login, *args):
        # Run a mutating action (detach/kill/rename/awake) off the UI thread so a
        # slow host can't freeze the TUI, then re-probe that host at once. Tabs
        # close/retitle a moment later, so re-read the window titles after that.
        host_action(kind, host, login, *args)
        self.call_from_thread(self._reprobe, host, login)
        self.call_from_thread(self.set_timer, 1.0, self._rescan_windows)

    def _after_open(self):
        # A new tab takes a moment to appear and retitle (ssh + tmux attach);
        # look twice so OPEN IN catches up without waiting for the slow cadence.
        self.set_timer(2.0, self._rescan_windows)
        self.set_timer(5.0, self._rescan_windows)

    # ---- actions ----
    def on_data_table_row_selected(self, event):
        """Enter: open the session, or run the routine (or add one)."""
        if event.data_table is self._rtable:
            if (self._cur_rmeta() or ("",))[0] == "new":  # "＋ new routine"
                self.action_routine_new()
            else:
                self.action_routine_run()
        else:
            self.action_open()

    def action_menu(self):
        """Show the actions for the highlighted session, or computer."""
        m = self._cur()
        if not m:
            return
        if m["action"] not in ("attach", "new"):
            # a computer's own row (not a phone, a remembered session or the rule)
            if m.get("host") and m.get("session") is None and not m.get("consumer"):
                self._machine_menu(m)
            return
        handlers = {
            "window": self.action_window,
            "rename": self.action_rename,
            "detach": self.action_detach,
            "fit": self.action_fit,
            "links": self.action_links,
            "close": self.action_close,
            "open": self.action_open,
        }

        def chosen(act):
            if act in handlers:
                handlers[act]()

        title = m["session"] if m["action"] == "attach" else "new session"
        self.push_screen(Menu(title, _session_options(m)), chosen)

    def _machine_menu(self, m):
        handlers = {
            "browse": self.action_browse,
            "new": lambda: self._new_session(m),
            "awake": self.action_awake,
            "login": self.action_login,
            "console": self.action_console,
        }
        self.push_screen(
            Menu(m["host"], _machine_options(m)),
            lambda act: handlers[act]() if act in handlers else None,
        )

    def _new_session(self, m):
        self._spawn(["__open", "tab", m["host"], m.get("login", ""), "__NEW__", "new"])
        self._after_open()

    def action_help(self):
        """List every key."""
        self.push_screen(Help("tuimux", keys.DASHBOARD))

    def action_open(self):
        """Open the highlighted session in a tab (focus it if already open)."""
        m = self._cur()
        if m and m["action"] in ("attach", "new"):
            # "auto" first looks for an existing tab to focus (an AppleScript walk);
            # skip it when we already know the session isn't open here.
            self._spawn(
                [
                    "__open",
                    "auto" if m.get("open") else "tab",
                    m["host"],
                    m.get("login", ""),
                    m["session"],
                    m["action"],
                ]
            )
            self._after_open()

    def action_window(self):
        """Open the highlighted session in a new window."""
        m = self._cur()
        if m and m["action"] in ("attach", "new"):
            self._spawn(
                [
                    "__open",
                    "window",
                    m["host"],
                    m.get("login", ""),
                    m["session"],
                    m["action"],
                ]
            )
            self._after_open()

    def action_browse(self):
        """Browse the files of the highlighted session's folder, or computer."""
        m = self._cur()
        if not m or not m.get("host") or m.get("consumer") or m["action"] == "none":
            return
        key = (m["host"], m.get("login", ""))
        sessions = (self._results.get(key) or {}).get("sessions", [])
        folder = next((s["dir"] for s in sessions if s["name"] == m["session"]), "~")
        local = any(h.name == m["host"] and h.is_local for h in self._hosts)
        # its sessions' folders, as places to jump to
        places = list(dict.fromkeys((s["name"], s["dir"]) for s in sessions))
        self.push_screen(FileBrowser(*key, folder, local, places))

    def action_detach(self):
        """Detach every client from the highlighted session."""
        m = self._cur()
        if m and m["action"] == "attach":
            self._act("detach", m["host"], m.get("login", ""), m["session"])

    def action_fit(self):
        """Let the highlighted session take the size of the terminal using it."""
        m = self._cur()
        if m and m["action"] == "attach":
            self._act("fit", m["host"], m.get("login", ""), m["session"])

    def action_links(self):
        """List the links in the highlighted session's pane; open one here."""
        m = self._cur()
        if m and m["action"] == "attach":
            self._find_links(m["host"], m.get("login", ""), m["session"])

    @work(thread=True, exclusive=True, group="links")
    def _find_links(self, host, login, session):
        # Read the pane (scrollback, wrapped lines joined) on its own host, then
        # let the user pick: a click that fails in a remote terminal becomes
        # opening the URL on THIS computer.
        text = host_read("links", host, login, session)
        if text is None:
            self.call_from_thread(
                self.notify, f"couldn't read {host}", severity="error"
            )
            return
        urls = find_urls(text)
        if not urls:
            self.call_from_thread(self.notify, f"no links in {session}")
        elif len(urls) == 1:
            self._open_url(urls[0])
        else:
            self.call_from_thread(self._pick_link, session, urls)

    def _pick_link(self, session, urls):
        options = [(Text(u, no_wrap=True, overflow="ellipsis"), u) for u in urls]

        def chosen(url):
            if url:
                self._open_link(url)

        self.push_screen(Menu(f"links in {session}", options), chosen)

    @work(thread=True, group="openurl")
    def _open_link(self, url):
        self._open_url(url)

    def _open_url(self, url):
        # Opens on this computer. With no opener at all (a bare server) the URL
        # goes to the clipboard instead, which reaches the terminal over OSC 52.
        res = subprocess.run(
            ["bash", ENGINE, "__openurl", url],
            env=_ENV,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=SPAWN_TIMEOUT,
        )
        if res.returncode == 0:
            self.call_from_thread(self.notify, f"opened {url}", timeout=3)
        elif res.returncode == 3:
            self.call_from_thread(self.copy_to_clipboard, url)
            self.call_from_thread(self.notify, f"no browser opener; copied {url}")
        else:
            err = res.stderr.decode(errors="replace").strip().splitlines()
            self.call_from_thread(
                self.notify,
                _ANSI.sub("", err[-1]) if err else "failed",
                severity="error",
            )

    def action_close(self):
        """Close the highlighted session, after asking."""
        m = self._cur()
        if not m or m["action"] != "attach":
            return

        def done(ok):
            if ok:
                self._act("kill", m["host"], m.get("login", ""), m["session"])

        self.push_screen(
            Confirm(
                f"Close “{m['session']}” on {m['host']}?\nEverything running in it stops.",
                "✕  close it",
            ),
            done,
        )

    def action_rename(self):
        """Rename the highlighted session (or name a new one)."""
        m = self._cur()
        if not m or m["action"] not in ("attach", "new"):
            return
        if m["action"] == "new":

            def made(name):
                if name:
                    self._spawn(
                        ["__open", "tab", m["host"], m.get("login", ""), name, "new"]
                    )
                    self._after_open()

            self.push_screen(Ask("New session", placeholder="name"), made)
        else:

            def renamed(name):
                if name:
                    self._act(
                        "rename", m["host"], m.get("login", ""), m["session"], name
                    )

            self.push_screen(Ask(f"Rename {m['session']}", m["session"]), renamed)

    def action_console(self):
        """Open the Tailscale admin console in the browser."""
        # open the Tailscale admin console in the browser — no row needed
        self._spawn(["__console"])

    def action_awake(self):
        """Toggle keep-awake on the highlighted machine."""
        m = self._cur()
        if m and m["host"]:
            self._act("awake", m["host"], m.get("login", ""))

    def action_orgview(self):
        """Switch between your machines and the whole tailnet."""
        # Flip between the access view (machines you can SSH into) and the whole
        # tailnet fleet. Scope is now purely a display filter over already-fetched,
        # already-probed data, so just re-render — no re-fetch/re-probe needed, which
        # makes the toggle instant.
        self._scope = "org" if self._scope == "mine" else "mine"
        self.notify(
            "everyone's computers" if self._scope == "org" else "your computers",
            timeout=2,
        )
        self._request_render()

    def action_login(self):
        """Set the SSH user(s) tuimux uses for the highlighted machine."""
        # Set/clear the SSH username(s) tuimux uses for the highlighted host. The
        # login map is per host (not per login sub-row), so this acts on the host
        # regardless of which login row the cursor is on. Multiple comma-separated
        # users are allowed — each is probed as its own tmux server; the first is
        # the connect-as default.
        m = self._cur()
        if not m or not m.get("host") or m.get("consumer"):
            return
        self._ask_login(m["host"])

    @work(thread=True)
    def _ask_login(self, host):
        # the raw comma-list currently mapped for the host (empty if none)
        current = _run(["__loginsfor", host], timeout=HOSTS_TIMEOUT).stdout.strip()
        self.call_from_thread(self._push_login_dialog, host, current)

    def _push_login_dialog(self, host, current):
        def chosen(users):
            # Empty clears the mapping (engine falls back to the default login);
            # otherwise set the whole comma-list. Reload either way.
            self._set_login(host, users)

        self.push_screen(
            Ask(
                f"SSH user on {host}",
                current,
                placeholder="your default; several: a,b",
            ),
            chosen,
        )

    @work(thread=True)
    def _set_login(self, host, users):
        _run(["__setlogin", host, users], timeout=ACTION_TIMEOUT)
        # The host list itself changes (new login rows), so refresh everything now.
        self.call_from_thread(self.reload, True)
