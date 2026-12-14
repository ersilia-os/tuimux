"""What a probe says: its text read into sessions, and what changed since.

Pure functions: `hosts.probe` fetches the text over SSH and hands it here.
"""

import re

from .fmt import SHELLS, _abbrev, _auto_name, _uptime

AWAKE = "keep-awake"


def _parse_probe_lines(lines):
    """Collect the probe's ``KIND|field|…`` records by kind.

    Parameters
    ----------
    lines : list of str
        The probe output after its leading ``OK`` line.

    Returns
    -------
    tuple
        ``(S, W, L, A, C, notmux)``: sessions, windows, attached clients, agent
        states and agent session names, plus whether tmux is missing there.
    """
    S, W, L, A, C, notmux = {}, {}, {}, {}, set(), False
    for ln in lines:
        if ln == "__NOTMUX__":
            notmux = True
        elif "|" in ln:
            try:
                _take_record(ln.split("|"), S, W, L, A, C)
            except IndexError:
                continue
    return S, W, L, A, C, notmux


def _take_record(p, S, W, L, A, C):
    """File one probe record (already split on "|") into its kind's collection."""
    t = p[0]
    if t == "S":
        S[p[1]] = {
            "attached": p[2] == "1",
            "windows": int(p[3] or 0),
            "dir": p[4] if len(p) > 4 else "",
            "cmd": p[5] if len(p) > 5 else "",
            "created": p[6] if len(p) > 6 else "",
        }
        return
    if t == "W":
        W.setdefault(p[1], []).append((p[2], p[3], p[4] == "1"))
        return
    if t == "L":
        L.setdefault(p[1], []).append(p[2])  # one entry per attached client
        return
    if t == "A":
        A[p[1]] = p[2]
        return
    if t == "C":
        C.add(p[1])


def _session_info(name, s, wins, clients, agent_state, is_agent):
    """One session's row data, from its probe records."""
    dird = _abbrev(s["dir"]) or "~"
    count = len(wins) or s["windows"] or 1
    active = next(
        (w[1] for w in wins if w[2]), wins[0][1] if wins else (s["cmd"] or "?")
    )
    if is_agent and re.match(r"^[0-9][0-9.]*$", active or ""):
        active = "claude"
    state = (
        (agent_state or "idle")
        if is_agent
        else ("idle" if s["cmd"] in SHELLS else "running")
    )
    return {
        "name": name,
        "auto": _auto_name(name, dird, is_agent, s["cmd"]),
        "attached": s["attached"],
        # how many tmux clients hold this session on its host — drives the
        # "on host"/"N clients"/"detached" half of the OPEN IN cell. This is
        # independent of whether a tab is open on *this* Mac (see _window_locs).
        "nclients": clients,
        "dir": dird,
        # window count only when >1 (a lone window's "1" is just noise);
        # a single-window session shows only its active command.
        "tabs": (f"{count}  {active}" if count > 1 else active),
        "state": state,
        "uptime": _uptime(s["created"]),
        "created": s["created"],  # raw epoch — identity key for reconnect
        "agent": is_agent,
    }


def reconcile_sessions(old_sessions, new_sessions):
    """Compare the last-known-good sessions of a host against what's there now,
    just after it has come back online. A session is identified by (name, created)
    — tmux's session_created epoch is stable for the life of a session, so a match
    means the very same session survived (its process kept running); a miss means
    the old one is gone (the host was shut down, or tmux/the session restarted).

    Returns {name: "resumed"|"lost"}. Only _got calls this, and only on an
    unreachable→reachable flip, so routine refreshes never flash badges."""
    old_ids = {(s["name"], s.get("created", "")) for s in old_sessions}
    new_ids = {(s["name"], s.get("created", "")) for s in new_sessions}
    verdicts = {}
    for s in new_sessions:
        if (s["name"], s.get("created", "")) in old_ids:
            verdicts[s["name"]] = "resumed"
    for s in old_sessions:
        if (s["name"], s.get("created", "")) not in new_ids:
            verdicts[s["name"]] = "lost"
    return verdicts


def empty_info(**more):
    """A probe result with nothing in it, to fill or to stand for a computer
    that did not answer.

    Parameters
    ----------
    **more
        Further keys (``lastseen``, ``stale``, …) or values to override.

    Returns
    -------
    dict
        ``reachable``, ``busy``, ``notmux`` and ``awake`` false, no ``sessions``.
    """
    info = {
        "reachable": False,
        "busy": False,
        "notmux": False,
        "awake": False,
        "sessions": [],
    }
    info.update(more)
    return info


def parse_probe(text):
    """Read the engine's probe output for one computer.

    Parameters
    ----------
    text : str
        What the probe script printed: ``OK`` or ``__TIMEOUT__`` on the first
        line, then one record per line.

    Returns
    -------
    dict
        ``reachable``, ``busy``, ``notmux``, ``awake`` and ``sessions`` (a list
        of session dicts, sorted by display name).
    """
    info = empty_info()
    lines = text.splitlines()
    if lines and lines[0].strip() == "__TIMEOUT__":
        # SSH is fine, the host is just too loaded to answer within PROBE_TIMEOUT.
        info["busy"] = True
        return info
    if not lines or lines[0].strip() != "OK":
        return info
    info["reachable"] = True
    S, W, L, A, C, info["notmux"] = _parse_probe_lines(lines[1:])
    info["awake"] = AWAKE in S
    info["sessions"] = sorted(
        (
            _session_info(
                name, s, W.get(name, []), len(L.get(name, [])), A.get(name), name in C
            )
            for name, s in S.items()
            if name != AWAKE
        ),
        key=lambda x: x["auto"].lower(),
    )
    return info
