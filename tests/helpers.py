"""Builders and engine helpers the test files share."""

import contextlib
import os
import subprocess
import sys
from types import SimpleNamespace

from tuimux import app, theme
from tuimux import hosts as hostmod


@contextlib.contextmanager
def stub_engine(stdout):
    """Make every module's _run return canned engine output instead of spawning bash."""
    # every loaded tuimux module, so the stub reaches each one that looks it up
    loaded = [m for n, m in sorted(sys.modules.items()) if n.startswith("tuimux.")]
    mods = [m for m in loaded if hasattr(m, "_run")]
    origs = [m._run for m in mods]
    for m in mods:
        m._run = lambda args, timeout=None: SimpleNamespace(stdout=stdout)
    try:
        yield
    finally:
        for m, orig in zip(mods, origs):
            m._run = orig


def _cell_text(cell):
    return "".join(text for text, _ in cell)


def _cell_styles(cell):
    return " ".join(style for _, style in cell if style)


def _autostart(action, rc):
    r = subprocess.run(
        ["bash", hostmod.ENGINE, "autostart", action],
        capture_output=True,
        text=True,
        env={**os.environ, "TUIMUX_RC": rc},
    )
    return r.stdout + r.stderr  # `note` reports on stderr


def _rekey(hosts, d):
    # Tests key results/snap/reconcile by host name; _view now looks them up by
    # (host, login). Translate using each host's login column (h[9]; "" for the
    # short tuples that predate per-host logins).
    if not d:
        return {}
    login_of = {h[0]: (h[9] if len(h) > 9 else "") for h in hosts}
    return {(k, login_of.get(k, "")): v for k, v in d.items()}


def _view_for(hosts, results, snap=None, reconcile=None):
    a = app.Tuimux()
    a._hosts = hosts
    a._results = _rekey(hosts, results)
    a._snap = _rekey(hosts, snap)
    a._reconcile = _rekey(hosts, reconcile)
    return a._view()


_OPEN_IN = theme._COLS.index("open_in")


def _session(name, **kw):
    return {
        "name": name,
        "auto": name,
        "attached": kw.get("attached", False),
        "nclients": kw.get("nclients", 0),
        "dir": kw.get("dir", "~/p"),
        "tabs": "1  zsh",
        "state": kw.get("state", "running"),
        "uptime": "1h",
        "created": "1",
        "agent": kw.get("agent", False),
    }


# A fake `tailscale` (function on PATH-less shell) emitting a canned multi-owner
# status, so discovery/hosts_data can be exercised without a real tailnet. Self is
# me@ at 100.0.0.1; herbert/curie are carl@; phone is an iOS consumer.
_TS_STUB = r"""tailscale(){ case "$1" in
  ip) echo 100.0.0.1 ;;
  status) cat <<'EOF'
100.0.0.1  mybox     me@      linux  -
100.0.0.2  herbert   carl@   linux  -
100.0.0.3  phone     me@      iOS    -
100.0.0.4  curie     carl@   macOS  offline, last seen 2h ago
EOF
  ;; esac; }; """


def _engine_eval(call, env=None, scope=None):
    """Source the engine (with a stubbed tailscale) and run a shell `call`,
    returning its stdout. CONFIG points at /dev/null so a real user config can't
    leak into the test."""
    e = {**os.environ, "TUIMUX_CONFIG": "/dev/null"}
    e.pop("TUIMUX_LOGINS", None)
    if scope:
        e["TUIMUX_SCOPE"] = scope
    if env:
        e.update(env)
    script = f"source {hostmod.ENGINE} __login >/dev/null 2>&1; {_TS_STUB} {call}"
    return subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, env=e
    ).stdout


def _view_org(hosts, results):
    a = app.Tuimux()
    a._scope = "org"
    a._hosts = hosts
    a._results = _rekey(hosts, results)
    return a._view()


_BOX = ("box", False, "online", "", "compute", "o", "", True, "", "u", True)


_ME = ("me", True, "online", "", "compute", "o", "", True, "", "u", True)


def _live(name, created="100"):
    return {
        "name": name,
        "auto": name,
        "attached": False,
        "nclients": 0,
        "dir": "~",
        "tabs": "zsh",
        "state": "idle",
        "uptime": "1m",
        "created": created,
        "agent": False,
    }


def _app_with(sessions, **info):
    a = app.Tuimux()
    a._hosts = [_ME, _BOX]
    a._results = {
        ("box", "u"): {"reachable": True, "awake": False, "sessions": sessions, **info}
    }
    return a


def _row_named(rows, name):
    return next(cells for cells, m in rows if m.get("session") == name)
