"""Talking to the machines: the engine, SSH probes, host actions and snapshots."""

import atexit
import os
import subprocess
import threading
from importlib.resources import files
from typing import NamedTuple

from . import remote, routines
from .cli import tuimux_bin
from .config import (
    ACTION_TIMEOUT,
    HOSTS_TIMEOUT,
    PEEK_TIMEOUT,
    PERSIST,
    PROBE_TIMEOUT,
)
from .probe import empty_info, parse_probe

ENGINE = str(files("tuimux").joinpath("engine.sh"))
# TUIMUX_BIN tells the engine its own absolute path, so sessions it spawns into
# new terminal tabs re-invoke tuimux even when it isn't on the tab's PATH
# (e.g. installed in a conda env / venv that isn't activated by default).
_ENV = {**os.environ, "TUIMUX_BIN": tuimux_bin()}


class Host(NamedTuple):
    """One row of the fleet: a computer, as one SSH login sees it.

    A computer with several logins has one row per login; the first is
    `primary`. Rows compare and save as plain tuples.
    """

    name: str
    is_local: bool = False
    status: str = "online"  # or "offline"
    lastseen: str = ""  # Tailscale's words, for an offline computer
    kind: str = "compute"  # or "consumer": a phone or tablet, never probed
    owner: str = ""
    mapping: str = ""  # the login you set for it, if any
    probe: bool = True
    colour: str = ""  # the engine's accent, shared with the tmux status bar
    login: str = ""
    primary: bool = True
    relay: str = ""  # the Tailscale relay it is reached through, if any

    @classmethod
    def of(cls, row):
        """`row` as a `Host`; a shorter tuple takes the defaults for the rest."""
        return row if isinstance(row, cls) else cls(*row)


def _run(args, timeout=None, input=None):
    try:
        return subprocess.run(
            ["bash", ENGINE, *args],
            capture_output=True,
            text=True,
            env=_ENV,
            timeout=timeout,
            input=input,
        )
    except subprocess.TimeoutExpired:
        # Distinct marker so callers can tell "too slow to answer" apart from a
        # genuine SSH failure (engine prints UNREACHABLE for the latter).
        return subprocess.CompletedProcess(args, 124, "__TIMEOUT__\n", "")


# Static remote scripts (probe, keep-awake, ssh options) fetched once from the
# engine; per-session ones (peek/detach/…) are cheap local engine calls.
_SCRIPTS = {}
_POOL = None
_POOL_LOCK = threading.Lock()  # probe threads race to create the pool at startup


def _script(kind, *args):
    key = (kind, *args)
    if key in _SCRIPTS:
        return _SCRIPTS[key]
    out = _run(["__remote", kind, *args], timeout=HOSTS_TIMEOUT).stdout
    if kind in ("probe", "capacity", "awake", "sshopts") and out:
        _SCRIPTS[key] = out
    return out


def _pool():
    global _POOL
    with _POOL_LOCK:
        if _POOL is None:
            # per host: the options also say how to reach a host whose name
            # doesn't resolve (see the engine's ssh_host_opts)
            _POOL = remote.ShellPool(
                lambda h, lg: remote.ssh_argv(h, lg, _script("sshopts", h).split())
            )
            atexit.register(_POOL.close_all)
        return _POOL


def _persistent(host):
    """True when calls to `host` go over its persistent shell: a remote host,
    once discovery has told us which host is this machine."""
    me = _ENV.get("TUIMUX_SELF_HOST")
    return PERSIST and bool(me) and bool(host) and host != me


def _shell(host, login, kind, *args, timeout):
    """Run the engine's `kind` script on a remote host's persistent shell."""
    _script("sshopts", host)  # cached here, so the pool's lock isn't held for it
    return _pool().get(host, login).run(_script(kind, *args), timeout)


# Mutating per-host actions: dashboard kind -> engine command (same arg order).
_ACTIONS = {
    "detach": "__detach",
    "fit": "__fit",
    "kill": "__killraw",
    "rename": "__renameto",
    "awake": "__awaketoggle",
}


def host_action(kind, host, login, *args):
    """Run a mutating action (detach/fit/kill/rename/awake) on a session's host.

    Parameters
    ----------
    kind : str
        The action: a key of ``_ACTIONS``.
    host, login : str
        The machine, and the SSH user to act as.
    *args : str
        The action's arguments (the session name, a new name, …).
    """
    if _persistent(host):
        _shell(host, login, kind, *args, timeout=ACTION_TIMEOUT)
    else:
        _run([_ACTIONS[kind], host, login, *args], timeout=ACTION_TIMEOUT)


def launch_routine(host, login, r):
    """Start a routine's session on its host.

    Parameters
    ----------
    host, login : str
        Where to start it, and as whom.
    r : dict
        The routine (see `routines.load_registry`).

    Returns
    -------
    str
        The engine's output: contains ``__LAUNCHED__``, ``__EXISTS__`` or
        ``__FAIL__``; anything else means the host couldn't be reached.
    """
    ask = "1" if r.get("ask_done", True) else "0"
    alone = "1" if routines.unattended(r) else "0"
    args = [
        routines.session_name(r["name"]),
        r["folder"],
        r["name"],
        host,
        login,
        ask,
        alone,
        r.get("allow", ""),
        "auto" if routines.permissions(r) == "auto" else "list",
    ]
    if not _persistent(host):
        return _run(
            ["__launch", *args], timeout=ACTION_TIMEOUT, input=r["prompt"]
        ).stdout
    script = _run(
        ["__remote", "launch", *args], timeout=HOSTS_TIMEOUT, input=r["prompt"]
    )
    rc, out = _pool().get(host, login).run(script.stdout, ACTION_TIMEOUT)
    return out if rc is not None else ""


def host_read(kind, host, login, *args):
    """Run a read-only remote script on a host and return its output.

    Parameters
    ----------
    kind : str
        The engine's ``__script`` kind to run.
    host, login : str
        The machine, and the SSH user to read as.
    *args : str
        The script's arguments.

    Returns
    -------
    str or None
        The script's stdout, or None if the host couldn't be reached.
    """
    if _persistent(host):
        rc, out = _shell(host, login, kind, *args, timeout=ACTION_TIMEOUT)
        return out if rc is not None else None
    res = _run(["__read", kind, host, login, *args], timeout=ACTION_TIMEOUT)
    return res.stdout if res.returncode == 0 else None


def peek(host, login, session):
    """Capture a session's active pane (with colour escapes) for the preview.

    Parameters
    ----------
    host, login : str
        The machine, and the SSH user to read as.
    session : str
        The tmux session.

    Returns
    -------
    str
        The captured pane ("" if the host couldn't be reached).
    """
    if not _persistent(host):
        return _run(["__peek", host, login, session], timeout=PEEK_TIMEOUT).stdout
    rc, out = _shell(host, login, "peek", session, timeout=PEEK_TIMEOUT)
    return out if rc is not None else ""


def _probe_stdout(host, login):
    if not _persistent(host):
        return _run(["__probe", host, login], timeout=PROBE_TIMEOUT).stdout
    rc, out = _shell(host, login, "probe", timeout=PROBE_TIMEOUT)
    if out == remote.TIMEOUT:
        return "__TIMEOUT__\n"
    return f"OK\n{out}" if rc == 0 else "UNREACHABLE\n"


def fetch_hosts(scope="mine"):
    """List the tailnet's machines, as the engine sees them.

    Parameters
    ----------
    scope : str
        "mine" for your own machines plus any you've mapped a login for, "org"
        for the whole tailnet.

    Returns
    -------
    list of Host
        One row per (machine, login). Your own machines come first, phones
        and tablets last.
    """
    args = ["__hosts", "org"] if scope == "org" else ["__hosts"]
    res = []
    for ln in _run(args, timeout=HOSTS_TIMEOUT).stdout.splitlines():
        parts = ln.split("\t")
        if len(parts) < 2:
            continue
        name = parts[0]
        is_local = parts[1].strip() == "1"
        status = parts[2].strip() if len(parts) > 2 else "online"
        lastseen = parts[3].strip() if len(parts) > 3 else ""
        kind = parts[4].strip() if len(parts) > 4 else "compute"
        owner = parts[5].strip() if len(parts) > 5 else ""
        mapping = parts[6].strip() if len(parts) > 6 else ""
        # probe defaults true when the engine doesn't say (older output / your own).
        probe = parts[7].strip() != "0" if len(parts) > 7 else True
        # accent colour computed by the engine (host_color) — kept there as the
        # single source of truth so the tmux status bar matches this row exactly.
        color = parts[8].strip() if len(parts) > 8 else ""
        # this row's SSH username (a multi-login host emits one row per user).
        login = parts[9].strip() if len(parts) > 9 else ""
        # 1 for the host's first/only login (full header), 0 for extra logins
        # (drawn as a sub-row). Default 1 for older engine output.
        primary = parts[10].strip() != "0" if len(parts) > 10 else True
        relay = parts[11].strip() if len(parts) > 11 else ""
        row = (name, is_local, status, lastseen, kind, owner, mapping, probe)
        res.append(Host(*row, color, login, primary, relay))
    # Order: your own machines first (so the fleet view still opens on you), then
    # other owners grouped together, consumers (phones/tablets) always last. Stable
    # sort keeps the engine's self-leads order within each group.
    my_owner = next((r.owner for r in res if r.is_local), "")
    res.sort(key=lambda r: (r.kind == "consumer", r.owner != my_owner, r.owner))
    return res


def probe(host, login):
    """Probe one machine over SSH for its tmux sessions.

    Parameters
    ----------
    host : str
        The tailnet host name.
    login : str
        The SSH user to log in as ("" for the default).

    Returns
    -------
    dict
        ``reachable``, ``busy``, ``notmux``, ``awake`` and ``sessions`` (a list
        of session dicts, sorted by display name).
    """
    return parse_probe(_probe_stdout(host, login))


def _probe_or_offline(h):
    h = Host.of(h)
    if h.status == "offline":
        # Tailscale already reports it down — skip the SSH probe (and its timeout).
        info = empty_info(lastseen=h.lastseen)
        return (h, info)
    return (h, probe(h.name, h.login))
