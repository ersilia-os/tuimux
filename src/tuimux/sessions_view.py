"""The sessions table's view-model: one row per machine and session."""

import time
from functools import partial

from . import capacity
from .fmt import (
    _folder,
    _title_parts,
)
from .hosts import (
    ACTION_TIMEOUT,
    PROBE_TIMEOUT,
    RECONCILE_TTL,
)
from .session_filter import filter_group
from .theme import (
    _PENDING_LABEL,
    _STATE_STYLE,
    AGENT,
    AMBER,
    MUTED,
    _marker,
    _row,
)


def _header_name(host, primary, marker_state, style):
    """NAME cell for a machine header. Primary → dot + bold host name.

    A secondary login → an indented, de-bolded "↳ <host>" sub-row that groups it
    under the machine; the login itself shows in SSH USER."""
    if primary:
        return (_marker(marker_state), (host, style))
    return (("    ↳ ", "dim"), (host, style.replace("bold ", "") or "dim"))


def _offline_row(dead, hdr, lastseen, ident):
    """A machine or device that's down: a hollow dot, and when it was last seen."""
    return _row(
        dead,
        name=hdr("offline", "dim"),
        state=(("offline", "dim italic"),),
        # tailscale's own words can run on ("3m ago, tx 8736 rx 0")
        folder=((f"last seen {lastseen.split(',')[0]}", "dim"),) if lastseen else (),
        **ident,
    )


def _device_row(dead, hdr, status, lastseen, ident):
    """A phone or tablet: never SSH'd, so only whether it's online.

    A "device", not something you log into — calm gray (a computer that can't
    be reached is amber; a phone that can't be reached is just what a phone is)."""
    if status == "offline":
        return _offline_row(dead, hdr, lastseen, ident)
    return _row(dead, name=hdr("device", "dim"), state=(("device", MUTED),), **ident)


def _warn_row(dead, hdr, word, hint, ident):
    """An online machine you can't use right now: an amber word and a hint."""
    return _row(
        dead,
        name=hdr("warn", f"bold {AMBER}"),
        state=((word, AMBER),),
        folder=((hint, "dim"),),
        **ident,
    )


class SessionsView:
    """The sessions table's rows, built as plain data (mixed into Tuimux)."""

    def _window_locs(self, session_name):
        """Labels for every terminal window *on this Mac* showing this session.

        tuimux-opened surfaces are titled "<session> · <window>" (tmux set-titles),
        so we match the part before " · " against the session name — per title
        component, so Terminal.app's "<login> — …" decorations don't get in the way.
        Returns a list (a session can be open in more than one local window); empty
        if it isn't open anywhere on this Mac."""
        return self._window_index().get(session_name, [])

    def _window_index(self):
        """Session name → its window labels, rebuilt only after a window scan.

        `_view` asks for every session twice a second; walking every title for
        each of them was most of its cost. A scan replaces `_windows` with a new
        list, so the list's identity says whether the index is still good."""
        cached = self._win_index
        if cached and cached[0] is self._windows and cached[1] == self._self_win:
            return cached[2]
        index = {}
        for idx, title in self._windows:
            mine = self._self_win is not None and idx == self._self_win
            label = "this window" if mine else "other window"
            for name in {p.split(" · ", 1)[0].strip() for p in _title_parts(title)}:
                index.setdefault(name, []).append(label)
        self._win_index = (self._windows, self._self_win, index)
        return index

    def _open_in_cell(self, s, locs):
        """OPEN IN — where you can reach this session.

        If it's open as a tab on THIS Mac, say just that ("this window" /
        "another window") and stop: you can jump to it, and the host-side
        attachment is implied. With no local tab, say who else holds it on the
        host that runs it — "elsewhere (2 clients)", e.g. a teammate on a shared
        box, or you from another computer — else "in background": running, with
        no terminal on it. We never say "on host": for a local session the host
        *is* this Mac, which only ever read as confusing."""
        if "this window" in locs:
            return [("this window", "")]
        if locs:
            return [("another window", "dim")]
        n = s.get("nclients", 0)
        # No local tab, but a client may still hold it from elsewhere. Trust
        # attached too (a switch-client'd session can show attached with no
        # list-clients line); n only splits one client from many.
        if n > 1:
            return [(f"elsewhere ({n} clients)", "dim")]
        if n == 1 or s.get("attached"):
            return [("elsewhere", "dim")]
        return [("in background", "dim")]

    @staticmethod
    def _owner_cell(owner, primary):
        """The gray OWNER cell: the tailnet account that owns the box, shown as its
        login handle + "@" (e.g. "miquel@") — the domain adds nothing on a
        single-org tailnet. Primary header only; a host's extra-login sub-rows share
        the same owner, so repeating it there would just be noise. Tag-owned nodes
        carry a tag instead of an account (e.g. "tag:dev", or the literal
        "tagged-devices" if the tag couldn't be resolved); those render bare, since
        "@" would imply a login handle that doesn't exist."""
        handle = (owner or "").split("@")[0]
        if not (primary and handle):
            return ()
        is_tag = handle.startswith("tag:") or handle == "tagged-devices"
        return ((handle if is_tag else handle + "@", "dim"),)

    @staticmethod
    def _login_cell(login, confirmed, mapping):
        """The gray SSH USER cell: the account tuimux logs in as here — shown only
        when it's real, i.e. a box we actually reached (`confirmed`) or one you've
        explicitly mapped a login for. On a box you can't reach and haven't mapped,
        the login is just the speculative default ($USER); showing it there would
        wrongly imply you have an account (e.g. on a teammate's machine)."""
        if not login or not (confirmed or mapping):
            return ()
        return ((login, "dim"),)

    @staticmethod
    def _tabs_cell(tabs):
        """TABS reads "<count>  <active-cmd>", or just "<active-cmd>" for a lone
        window (no count prefix). Tint the command blue when the active window is
        an AI agent (its command contains "claude")."""
        head, sep, cmd = tabs.partition("  ")
        if not sep:  # single window → the whole cell is the active command
            return ((tabs, AGENT),) if "claude" in tabs.lower() else ((tabs, "dim"),)
        if "claude" in cmd.lower():
            return ((head + sep, "dim"), (cmd, AGENT))
        return ((tabs, "dim"),)

    # Build the table as plain data — a list of (cells, meta) rows — so we can
    # diff cheaply and only repaint when something actually changed.
    #
    # Colours follow the one convention in theme.py, shared with the routines panel.
    def _view(self):
        # Two buckets: the machines you can use right now (local + reachable, any
        # owner) go on TOP; everything else (your own phones/offline boxes, and —
        # only under "o" — other people's unreachable stuff) goes BELOW a thin line.
        top, bottom = [], []
        # Your tailnet owner, from the local row — decides what counts as "yours".
        my_owner = next((h[5] for h in self._hosts if h[1] and len(h) > 5), "")
        terms = self._filter.split()  # the `/` filter narrows each machine
        for h in self._hosts:
            placed = self._host_rows(h, my_owner)
            if placed is not None:
                shown, rows = placed
                (top if shown else bottom).extend(filter_group(rows, terms))
        # usable machines on top; a thin line; then the rest (your own not-usable
        # devices always, plus — under "o" — everyone else's). The line only shows
        # when there's content on BOTH sides.
        rows = list(top)
        if top and bottom:
            rows.append(self._separator_row())
        rows.extend(bottom)
        return rows

    def _host_usable(self, h):
        """Whether you can attach right now: this machine, or a box whose SSH
        probe came back OK (busy counts — it answered, just slowly)."""
        info = self._results.get((h[0], h[9] if len(h) > 9 else ""))
        return h[1] or bool(info and (info.get("reachable") or info.get("busy")))

    def _visible_hosts(self):
        """The host rows both panels show: yours and those you can use, or
        every one in the org view (``o``)."""
        if self._scope == "org":
            return list(self._hosts)
        my_owner = next((h[5] for h in self._hosts if h[1] and len(h) > 5), "")
        return [
            h
            for h in self._hosts
            if (h[5] if len(h) > 5 else "") == my_owner or self._host_usable(h)
        ]

    def _host_rows(self, h, my_owner):
        """One machine's rows: ``(shown, rows)``, or None when it's hidden.

        `shown` puts the rows above the separator; hidden machines (other
        people's boxes you can't use) only appear under "o", below it."""
        # Tolerate short host tuples (owner/mapping/probe/color/login are newer
        # columns): default to no owner/login and "probe it" (pre-fleet behavior).
        host, is_local, status, lastseen, kind = h[0], h[1], h[2], h[3], h[4]
        owner = h[5] if len(h) > 5 else ""
        mapping = h[6] if len(h) > 6 else ""
        accent = h[8] if len(h) > 8 else ""  # engine-computed color (may be "")
        relay = h[11] if len(h) > 11 else ""  # reached through a relay: slow
        login = h[9] if len(h) > 9 else ""  # this row's SSH user
        # primary = the host's first/only login; extras (a multi-login host)
        # come as their own rows with primary False, drawn as light sub-headers.
        primary = h[10] if len(h) > 10 else True
        key = (host, login)
        info = self._results.get(key)
        consumer = kind == "consumer"
        mine = owner == my_owner
        usable = self._host_usable(h)  # you can attach right now
        # Shown by default: everything that's yours (incl. your phone, offline
        # boxes) plus any box you can actually reach. Everything else — other
        # people's machines you can't use — appears only under "o" (org view),
        # below the separator.
        shown = mine or usable
        if not shown and self._scope != "org":
            return None
        machine = {
            "host": host,
            "login": login,
            "session": None,
            "action": "machine",
            "consumer": consumer,
            "mapping": mapping,
            "primary": primary,
        }
        dead = {**machine, "action": "none"}
        # Two gray identity cells for the header: OWNER (tailnet handle, primary
        # row only) and SSH USER (the login — only where it's a real account:
        # a box we reached, or one you've explicitly mapped).
        ident = {
            "owner": self._owner_cell(owner, primary),
            "user": self._login_cell(login, usable and not consumer, mapping),
        }
        hdr = partial(_header_name, host, primary)
        if consumer:
            return shown, [_device_row(dead, hdr, status, lastseen, ident)]
        if status == "offline":
            return shown, self._offline_rows(dead, hdr, key, lastseen, ident)
        if info is None:
            # not probed yet this refresh — neutral placeholder while we check
            checking = (("checking…", "dim italic"),)
            return shown, [
                _row(machine, name=hdr("checking", "dim"), state=checking, **ident)
            ]
        if info.get("busy"):
            # SSH works, the host is just too loaded to answer in time.
            return shown, [_warn_row(dead, hdr, "busy", "high load", ident)]
        if not info["reachable"]:
            # online on the tailnet, but no working SSH login. Your own box →
            # Tailscale SSH probably isn't enabled there; a teammate's box → you
            # have no account/permission on it. The hint says which to fix.
            hint = "tailscale up --ssh" if mine else "no account"
            return shown, [_warn_row(dead, hdr, "no ssh", hint, ident)]
        link = "local" if is_local else "relay" if relay else "online"
        rows = self._reachable_rows(machine, hdr, key, info, accent, link, ident)
        return shown, rows

    def _offline_rows(self, dead, hdr, key, lastseen, ident):
        """A machine that's down: its header, then what was last running on it."""
        # Down (asleep / off the network / shut down): a hollow dot + last
        # seen. Decided by tailscale status, not by a probe — offline hosts
        # aren't probed, so info stays None for them.
        rows = [_offline_row(dead, hdr, lastseen, ident)]
        # Its tmux sessions almost certainly aren't gone — just out of reach
        # until it's back. Show what was last running, dimmed, so you know
        # what's "paused" (truth only becomes knowable at reconnect; see
        # _reconcile_sessions). Non-interactive: there's nothing to attach.
        host, login = key
        for s in self._snap.get(key, []):
            meta = {"host": host, "login": login, "session": s["name"]}
            rows.append(
                _row(
                    {**meta, "action": "none"},
                    name=(("  ", ""), (s["auto"], "dim")),
                    state=((s["state"], "dim"),),
                    folder=((_folder(s["dir"]), "dim"),),
                    tabs=((s["tabs"], "dim"),),
                    open_in=(("unreachable", "dim italic"),),
                )
            )
        return rows

    def _reachable_rows(self, machine, hdr, key, info, accent, link, ident):
        """A machine you can use: its header, its sessions, and "＋ new session".

        `link` is how it is reached: "local", "online", or "relay" (through a
        Tailscale relay, so everything on it is slower)."""
        # reachable — the NAME carries the machine's colour (matching its tmux
        # bar); the green dot says it's usable, so the STATE word stays dim.
        host, login = key
        # remembered from the last run, not yet re-probed: same rows, dimmed
        stale = info.get("stale", False)
        word = ((link, "dim"),)  # the green dot says it
        if link == "relay":
            word = (("online", "dim"), (" · ", "dim"), ("relay", AMBER))
        # a cup after the name: this computer is kept awake
        name = hdr("checking", "dim") if stale else hdr("up", f"bold {accent}")
        if self._pending_for(host, login, None):
            name += ((f"  {_PENDING_LABEL['awake']}", "dim italic"),)
        elif info["awake"]:
            name += (("  ☕", ""),)
        # how big and how loaded the computer is (once per machine, when known)
        load = ()
        if machine["primary"] and not stale:
            load = capacity.cell(self._capacity.get(host), self._widths["capacity"])
        rows = [
            _row(
                {**machine, "awake": bool(info["awake"])},
                name=name,
                state=(("checking…", "dim italic"),) if stale else word,
                capacity=load,
                **ident,
            )
        ]
        # Just-reconnected? Show for RECONCILE_TTL which sessions are the
        # same ones as before (resumed) and which are gone (lost).
        rec = self._reconcile.get(key)
        verdicts = rec[1] if rec and time.monotonic() - rec[0] < RECONCILE_TTL else {}
        for s in info["sessions"]:  # its sessions, indented beneath it
            rows.append(self._session_row(key, s, stale, verdicts.get(s["name"])))
        # Sessions that were here before the host dropped but didn't come
        # back — the host was shut down / tmux restarted, so they're gone.
        live = {s["name"] for s in info["sessions"]}
        meta = {"host": host, "login": login}
        for name, verdict in verdicts.items():
            if verdict == "lost" and name not in live:
                rows.append(
                    _row(
                        {**meta, "session": name, "action": "none"},
                        name=(("  ", ""), (name, "dim")),
                        open_in=(("lost — not restored", "dim italic"),),
                    )
                )
        rows.append(
            _row(
                {**meta, "session": "__NEW__", "action": "new"},
                name=(("  ＋ new session", "dim italic"),),
            )
        )
        return rows

    def _session_row(self, key, s, stale, verdict):
        """One live session's row, under its machine."""
        host, login = key
        # `open` means "we have a confirmed local tab to jump to" — the same
        # signal that drives the OPEN IN cell. If we can't pin down the tab,
        # the menu honestly offers a new tab instead of promising focus the
        # engine can't deliver.
        locs = self._window_locs(s["name"])
        # Session names are plain (only the machine's name carries its colour),
        # dim when it's just an idle, unattached shell.
        nm_style = (
            "dim" if stale or (s["state"] == "idle" and not s["attached"]) else ""
        )
        # "running" gets a live ellipsis (running / running. / running.. /
        # running…) that cycles on the animation tick — a quiet sign of
        # activity. Other states are static.
        st = s["state"]
        st_word = st + "." * (self._tick % 4) if st == "running" else st
        state_c = ((st_word, "dim" if stale else _STATE_STYLE.get(st, "")),)
        name_c = (("  ", ""), (s["auto"], nm_style))
        pend = self._pending_for(host, login, s["name"])
        if pend:
            state_c = ((_PENDING_LABEL[pend[0]], "dim italic"),)
            if pend[1]:  # rename: show the new name right away
                name_c = (("  ", ""), (pend[1], "dim italic"))
        resumed = (("  resumed", ""),) if verdict == "resumed" else ()
        return _row(
            {
                "host": host,
                "login": login,
                "session": s["name"],
                "action": "attach",
                "open": bool(locs),
                "state": s["state"],  # for the jump to what waits on you
            },
            name=name_c,
            state=state_c,
            uptime=((s["uptime"], "dim"),),
            folder=((_folder(s["dir"]), "dim"),),
            tabs=self._tabs_cell(s["tabs"]),
            open_in=tuple(self._open_in_cell(s, locs)) + resumed,
        )

    def _pending_for(self, host, login, session):
        """The in-flight action on a row, or None (also once it's long overdue)."""
        p = self._pending.get((host, login, session))
        if p and time.monotonic() - p[2] < ACTION_TIMEOUT + PROBE_TIMEOUT:
            return p
        return None

    def _separator_row(self):
        """An inert, end-to-end divider between your devices and everyone else's
        (only ever shown under "o"). A thin rule across every column; not a real
        row you can act on (every action gates on action in (attach|new))."""
        # dashes sized to each column so the line reads as continuous across the
        # whole table (the row's "open_in" cell is the OPEN IN column, "open")
        meta = {"host": None, "login": "", "session": None, "action": "separator"}
        cells = {
            ("open_in" if key == "open" else key): (("─" * w, "dim"),)
            for key, w in self._widths.items()
        }
        return _row(meta, **cells)
