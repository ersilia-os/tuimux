"""Unit tests for tuimux's pure logic — parsing, naming, and table rendering.

No network, SSH, or running Textual app required: the engine call is stubbed and
the dashboard's view-model (`_view`) is exercised directly. Run with `pytest`, or
standalone with `python tests/test_tuimux.py`.
"""

import contextlib
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
# Never read the real ~/.config/tuimux/config (the dashboard and engine both do).
os.environ["TUIMUX_CONFIG"] = os.devnull
# Hermetic env: tuimux exports several TUIMUX_* vars into the shells it spawns (e.g.
# TUIMUX_SELF_HOST when you run inside a tuimux session). If the test runner inherits
# them, they override the stubbed tailscale/identity these tests set up and cause
# spurious failures. Strip them once so the suite is independent of where it runs —
# before importing tuimux, whose modules copy the environment as they load.
for _leak in (
    "TUIMUX_SELF_HOST",
    "TUIMUX_SCOPE",
    "TUIMUX_HOSTS",
    "TUIMUX_LOGINS",
    "TUIMUX_SELF_WINID",
):
    os.environ.pop(_leak, None)

from tuimux import (  # noqa: E402
    app,
    capacity,
    fmt,
    preview,
    routine_cells,
    routines,
    session_actions,
    theme,
)
from tuimux import hosts as hostmod  # noqa: E402

# every loaded tuimux module, so a stub reaches each module that looks a name up
_MODULES = [m for n, m in sorted(sys.modules.items()) if n.startswith("tuimux.")]

# Never touch the real routines registry or run state from a test.
_RT = tempfile.mkdtemp(prefix="tuimux-routines-test-")
routines.REGISTRY = os.path.join(_RT, "routines.toml")
routines.STATE = os.path.join(_RT, "routines.json")
# Nor the real "tuimux opened this tab" marker, which the engine drops on every
# spawn (even a dry one) and which would make your next terminal skip auto-tmux.
os.environ["TUIMUX_SKIP_AUTOSTART"] = os.path.join(_RT, "skip-autostart")
from tuimux.cli import tuimux_bin  # noqa: E402


@contextlib.contextmanager
def stub_engine(stdout):
    """Make every module's _run return canned engine output instead of spawning bash."""
    mods = [m for m in _MODULES if hasattr(m, "_run")]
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


# ---- small pure helpers ------------------------------------------------------
def test_abbrev_collapses_home():
    assert fmt._abbrev("/Users/alice/code") == "~/code"
    assert fmt._abbrev("/home/bob/x") == "~/x"
    assert fmt._abbrev("/etc/hosts") == "/etc/hosts"
    assert fmt._abbrev("") == ""


def test_uptime_buckets():
    assert fmt._uptime(None) == ""
    assert fmt._uptime("not-a-number") == ""
    now = int(app.time.time())
    assert fmt._uptime(now - 120).endswith("m")
    assert fmt._uptime(now - 7200).endswith("h")
    assert fmt._uptime(now - 200000).endswith("d")


def test_probe_counts_clients_per_session():
    # two clients attached to the same session → nclients == 2
    canned = "\n".join(
        [
            "OK",
            "S|main|1|1|/home/u|zsh|100",
            "L|main|xterm-ghostty",
            "L|main|xterm-256color",
        ]
    )
    with stub_engine(canned):
        info = hostmod.probe("host", "u")
    main = info["sessions"][0]
    assert main["attached"] is True and main["nclients"] == 2


def test_auto_name():
    # a bare tmux number in a real folder → the folder's basename
    assert fmt._auto_name("0", "~/code/ersilia", False, "zsh") == "ersilia"
    # numeric session running an agent → claude
    assert fmt._auto_name("3", "~", True, "node") == "claude"
    # numeric session running a non-shell command → that command
    assert fmt._auto_name("3", "~", False, "vim") == "vim"
    # an explicitly named session is kept as-is
    assert fmt._auto_name("build", "~", False, "zsh") == "build"


def test_tuimux_bin_is_absolute_or_name():
    got = tuimux_bin()
    assert got == "tuimux" or got.endswith("tuimux")


# ---- CLI: attach / detach (replaced the old `here`) -------------------------
def test_here_command_is_gone_and_usage_advertises_attach_detach():
    r = subprocess.run(["bash", hostmod.ENGINE, "here"], capture_output=True, text=True)
    assert r.returncode == 1  # unknown command → usage + non-zero
    out = r.stdout + r.stderr
    assert "tuimux attach" in out and "tuimux detach" in out
    assert "tuimux here" not in out


def test_detach_outside_tmux_is_friendly_noop():
    env = {k: v for k, v in os.environ.items() if k != "TMUX"}
    r = subprocess.run(
        ["bash", hostmod.ENGINE, "detach"], capture_output=True, text=True, env=env
    )
    assert r.returncode == 0  # not an error — just nothing to do
    assert "not inside a tmux session" in (r.stdout + r.stderr).lower()


# ---- CLI: autostart (auto-attach every new local terminal) ------------------
def _autostart(action, rc):
    r = subprocess.run(
        ["bash", hostmod.ENGINE, "autostart", action],
        capture_output=True,
        text=True,
        env={**os.environ, "TUIMUX_RC": rc},
    )
    return r.stdout + r.stderr  # `note` reports on stderr


def test_autostart_on_off_status_and_idempotency():
    with tempfile.TemporaryDirectory() as d:
        rc = os.path.join(d, "rc")
        with open(rc, "w") as f:
            f.write("export FOO=1\nalias x=y\n")

        assert "off" in _autostart("status", rc)
        _autostart("on", rc)
        assert "on" in _autostart("status", rc)
        body = open(rc).read()
        assert "# >>> tuimux autostart >>>" in body and "export FOO=1" in body

        _autostart("on", rc)  # idempotent — exactly one block
        assert open(rc).read().count("# >>> tuimux autostart >>>") == 1

        _autostart("off", rc)
        after = open(rc).read()
        assert "tuimux autostart" not in after  # block removed
        assert "export FOO=1" in after and "alias x=y" in after  # rest untouched
        assert "off" in _autostart("status", rc)


# ---- CLI: mouse (tmux mouse-mode toggle) ------------------------------------
def _mouse(action, conf, tmpdir):
    # TMUX_TMPDIR points tmux at an empty socket dir, so the command's live
    # `tmux set -g mouse …` finds no server and can't touch a real one.
    r = subprocess.run(
        ["bash", hostmod.ENGINE, "mouse", action],
        capture_output=True,
        text=True,
        env={**os.environ, "TUIMUX_TMUX_CONF": conf, "TMUX_TMPDIR": tmpdir},
    )
    return r.stdout + r.stderr


def test_mouse_on_off_status_and_idempotency():
    with tempfile.TemporaryDirectory() as d:
        conf = os.path.join(d, "tmux.conf")
        with open(conf, "w") as f:
            f.write("set -g status on\n")  # pre-existing config to preserve

        assert "not set" in _mouse("status", conf, d)
        _mouse("on", conf, d)
        body = open(conf).read()
        assert "# >>> tuimux mouse >>>" in body and "set -g mouse on" in body
        assert "set -g status on" in body  # original config untouched
        assert "on" in _mouse("status", conf, d)

        _mouse("on", conf, d)  # idempotent — one block
        assert open(conf).read().count("# >>> tuimux mouse >>>") == 1

        _mouse("off", conf, d)
        after = open(conf).read()
        # the choice is recorded, not just removed: every open applies the setting
        assert after.count("# >>> tuimux mouse >>>") == 1
        assert "set -g mouse off" in after and "set -g mouse on" not in after
        assert "set -g status on" in after  # rest preserved
        assert "mouse: off" in _mouse("status", conf, d)

        _mouse("on", conf, d)  # and back: still one block
        body = open(conf).read()
        assert body.count("# >>> tuimux mouse >>>") == 1 and "set -g mouse on" in body


def _settings(env):
    """The engine's ``__settings`` read, as a dict (autostart, mouse)."""
    out = subprocess.run(
        ["bash", hostmod.ENGINE, "__settings"], capture_output=True, text=True, env=env
    ).stdout
    return dict(ln.split("=", 1) for ln in out.splitlines() if "=" in ln)


def test_mouse_state_command_reports_on_off():
    with tempfile.TemporaryDirectory() as d:
        conf = os.path.join(d, "tmux.conf")

        def state():
            env = {**os.environ, "TUIMUX_TMUX_CONF": conf, "TMUX_TMPDIR": d}
            return _settings(env)["mouse"]

        assert state() == "on"  # never chosen: on in the sessions tuimux opens
        _mouse("off", conf, d)
        assert state() == "off"
        _mouse("on", conf, d)
        assert state() == "on"


def test_opening_a_session_respects_mouse_off():
    # `tuimux mouse off` used to be undone by the next open, which set it on again.
    with tempfile.TemporaryDirectory() as d:
        conf = os.path.join(d, "tmux.conf")
        log = os.path.join(d, "log")
        stub = os.path.join(d, "tmux")
        with open(stub, "w") as f:
            f.write('#!/bin/sh\necho "$*" >> "$TMUX_LOG"\n')
        os.chmod(stub, 0o755)

        def opened():
            open(log, "w").close()
            subprocess.run(
                ["bash", hostmod.ENGINE, "__attach", "me", "someone", "s", "new"],
                capture_output=True,
                text=True,
                env={
                    **os.environ,
                    "PATH": d + os.pathsep + os.environ["PATH"],
                    "TMUX_LOG": log,
                    "TUIMUX_SELF_HOST": "me",
                    "TUIMUX_TMUX_CONF": conf,
                },
            )
            return open(log).read()

        assert "set -g mouse on ;" in opened()
        _mouse("off", conf, d)
        assert "set -g mouse off ;" in opened()


def test_settings_command_batches_autostart_and_mouse():
    # The dashboard reads autostart + mouse in one engine spawn (__settings) at
    # startup instead of one per setting; it must emit parseable key=value lines.
    with tempfile.TemporaryDirectory() as d:
        conf = os.path.join(d, "tmux.conf")
        rc = os.path.join(d, "zshrc")
        env = {
            **os.environ,
            "TUIMUX_TMUX_CONF": conf,
            "TUIMUX_RC": rc,
            "TUIMUX_STATE_DIR": os.path.join(d, "state"),
            "TMUX_TMPDIR": d,
            "SHELL": "/bin/zsh",
        }
        out = subprocess.run(
            ["bash", hostmod.ENGINE, "__settings"],
            capture_output=True,
            text=True,
            env=env,
        ).stdout
        st = dict(ln.split("=", 1) for ln in out.splitlines() if "=" in ln)
        assert set(st) == {"autostart", "mouse"}  # no tabcolor anymore
        assert st["autostart"] in ("on", "off") and st["mouse"] in ("on", "off")


# ---- first run: enable autostart + mouse by default, once -------------------
def test_first_run_enables_defaults_once_then_respects_off():
    with tempfile.TemporaryDirectory() as d:
        state = os.path.join(d, "state")
        rc = os.path.join(d, "zshrc")
        conf = os.path.join(d, "tmux.conf")
        env = {
            **os.environ,
            "HOME": d,
            "TUIMUX_STATE_DIR": state,
            "TUIMUX_RC": rc,
            "TUIMUX_TMUX_CONF": conf,
            "TMUX_TMPDIR": d,  # isolate the live `tmux set` from any real server
            "TUIMUX_BIN": "/x/tuimux",
            "SHELL": "/bin/zsh",
        }

        def firstrun():
            subprocess.run(
                ["bash", hostmod.ENGINE, "__firstrun"],
                env=env,
                capture_output=True,
                text=True,
            )

        firstrun()  # first run → both defaults on, marker written
        assert os.path.exists(os.path.join(state, "initialized"))
        assert "# >>> tuimux autostart >>>" in open(rc).read()
        assert "# >>> tuimux mouse >>>" in open(conf).read()

        # user turns autostart off; a later run must NOT re-enable it (marker guards)
        subprocess.run(
            ["bash", hostmod.ENGINE, "autostart", "off"],
            env=env,
            capture_output=True,
            text=True,
        )
        firstrun()
        assert "tuimux autostart" not in open(rc).read()


def test_autostart_bash_links_login_profile():
    # bash login shells (macOS) read .bash_profile/.profile, not .bashrc — so
    # `autostart on` must also make the login profile source .bashrc, and `off`
    # must remove both blocks. Force SHELL=bash and point both files at temps.
    def run(action, bashrc, profile):
        return subprocess.run(
            ["bash", hostmod.ENGINE, "autostart", action],
            capture_output=True,
            text=True,
            env={
                **os.environ,
                "SHELL": "/bin/bash",
                "TUIMUX_RC": bashrc,
                "TUIMUX_LOGIN_RC": profile,
            },
        )

    with tempfile.TemporaryDirectory() as d:
        bashrc = os.path.join(d, "bashrc")
        profile = os.path.join(d, "bash_profile")
        with open(profile, "w") as f:
            f.write("export PATH=/x\n")  # a login profile that does NOT source .bashrc

        run("on", bashrc, profile)
        assert "# >>> tuimux autostart >>>" in open(bashrc).read()
        prof = open(profile).read()
        assert "# >>> tuimux autostart (login) >>>" in prof  # linked to .bashrc
        assert '. "$HOME/.bashrc"' in prof

        run("on", bashrc, profile)  # idempotent — one login block
        assert open(profile).read().count("# >>> tuimux autostart (login) >>>") == 1

        run("off", bashrc, profile)
        assert "tuimux autostart" not in open(bashrc).read()
        after = open(profile).read()
        assert "tuimux autostart" not in after  # both blocks gone
        assert "export PATH=/x" in after  # original preserved


def test_autostart_bash_skips_link_when_profile_already_sources_bashrc():
    with tempfile.TemporaryDirectory() as d:
        bashrc = os.path.join(d, "bashrc")
        profile = os.path.join(d, "bash_profile")
        with open(profile, "w") as f:
            f.write("[ -f ~/.bashrc ] && . ~/.bashrc\n")  # already sources it
        subprocess.run(
            ["bash", hostmod.ENGINE, "autostart", "on"],
            capture_output=True,
            text=True,
            env={
                **os.environ,
                "SHELL": "/bin/bash",
                "TUIMUX_RC": bashrc,
                "TUIMUX_LOGIN_RC": profile,
            },
        )
        # no duplicate source line added to the login profile
        assert "tuimux autostart (login)" not in open(profile).read()
        assert "# >>> tuimux autostart >>>" in open(bashrc).read()


def test_autostart_state_reports_on_off_for_the_panel():
    # `__settings` gives the machine-readable on/off the dashboard shows in its border.
    with tempfile.TemporaryDirectory() as d:
        rc = os.path.join(d, "rc")
        env = {**os.environ, "TUIMUX_RC": rc}

        def state():
            return _settings(env)["autostart"]

        assert state() == "off"
        _autostart("on", rc)
        assert state() == "on"
        _autostart("off", rc)
        assert state() == "off"


def test_new_session_sets_its_options_in_one_tmux_call():
    # A separate `tmux set` can't reach a server that isn't running yet, so the
    # first session on a host came up untitled. The options must share the call
    # that creates the session.
    with tempfile.TemporaryDirectory() as d:
        log = os.path.join(d, "log")
        stub = os.path.join(d, "tmux")
        with open(stub, "w") as f:
            f.write('#!/bin/sh\necho "$*" >> "$TMUX_LOG"\n')
        os.chmod(stub, 0o755)
        subprocess.run(
            ["bash", hostmod.ENGINE, "__attach", "me", "someone", "happy-curie", "new"],
            capture_output=True,
            text=True,
            env={
                **os.environ,
                "PATH": d + os.pathsep + os.environ["PATH"],
                "TMUX_LOG": log,
                "TUIMUX_SELF_HOST": "me",
            },
        )
        calls = open(log).read().splitlines()
    # the fit script first (two calls; the session doesn't exist, so no windows) …
    assert calls[0] == "set -gq window-size latest"
    assert calls[1].startswith("list-windows -t =happy-curie")
    # … then one call that sets the options and creates the session
    assert len(calls) == 3, calls
    assert "set -g set-titles on ;" in calls[2]
    assert "set -g status-style" in calls[2]
    assert calls[2].index("set-titles") < calls[2].index("new -A -s happy-curie")


def test_fit_script_clears_the_size_pin_on_every_window():
    r = subprocess.run(
        ["bash", hostmod.ENGINE, "__remote", "fit", "work"],
        capture_output=True,
        text=True,
    )
    assert "list-windows -t '=work'" in r.stdout
    assert "set -wqu -t {} window-size" in r.stdout


def test_autostart_snippet_carries_every_guard():
    with tempfile.TemporaryDirectory() as d:
        rc = os.path.join(d, "rc")
        _autostart("on", rc)
        body = open(rc).read()
    for guard in (
        '[ -z "$TMUX" ]',  # not already in tmux
        '[ -z "$SSH_CONNECTION" ]',  # local only (remote is `tuimux init`)
        '[ -z "$TUIMUX_NO_AUTOTMUX" ]',  # per-shell opt-out
        "case $- in *i*",  # interactive shells only
        "skip-autostart",  # the tuimux-spawned-tab exemption marker
        "__autoname",  # auto-named (happy-curie), not a bare number
        "new-session",  # each terminal → its own fresh session
    ):
        assert guard in body, guard


def test_autostart_names_session_portably_not_zsh_broken():
    # zsh doesn't word-split `${x:+-s "$x"}` the way bash does, which made tmux
    # create sessions named " name" (leading space) → unopenable. The snippet must
    # use an explicit, quoted `-s "$_tx_name"` instead.
    with tempfile.TemporaryDirectory() as d:
        rc = os.path.join(d, "rc")
        _autostart("on", rc)
        body = open(rc).read()
    assert "${_tx_name:+" not in body  # the zsh-broken splitting trick must be gone
    assert '_tx_new -s "$_tx_name"' in body


def test_autostart_bakes_absolute_tuimux_path():
    # A fresh terminal often hasn't activated the conda env tuimux lives in, so the
    # snippet must call tuimux by ABSOLUTE path (baked from TUIMUX_BIN), not bare.
    with tempfile.TemporaryDirectory() as d:
        rc = os.path.join(d, "rc")
        fake = "/opt/envs/tuimux/bin/tuimux"
        subprocess.run(
            ["bash", hostmod.ENGINE, "autostart", "on"],
            capture_output=True,
            text=True,
            env={**os.environ, "TUIMUX_RC": rc, "TUIMUX_BIN": fake},
        )
        body = open(rc).read()
        assert f"'{fake}' __autoname" in body


def test_autoname_prints_a_two_word_name():
    r = subprocess.run(
        ["bash", hostmod.ENGINE, "__autoname"], capture_output=True, text=True
    )
    # docker-style "<adjective>-<scientist>", same generator tuimux uses elsewhere
    assert r.returncode == 0
    assert re.fullmatch(r"[a-z]+-[a-z]+", r.stdout.strip()), r.stdout


def test_term_spawn_drops_skip_autostart_marker():
    # tuimux's own spawns mark the new tab so the rc snippet skips auto-attaching it.
    # Only on macOS: a Linux launcher runs the attach command with no shell in
    # between, so a marker there would make the user's next terminal skip autostart.
    for platform, marked in (("darwin", True), ("linux", False)):
        _term_spawn_marker_case(platform, marked)


def _term_spawn_marker_case(platform, marked):
    with tempfile.TemporaryDirectory() as d:
        mark = os.path.join(d, "skip")
        subprocess.run(
            [
                "bash",
                "-c",
                f"source {hostmod.ENGINE} __login >/dev/null 2>&1; "
                "linux_spawn(){ :; }; ghostty_spawn(){ :; }; terminal_spawn(){ :; }; "
                "term_spawn tab bash x __attach h s attach",
            ],
            env={**os.environ, "TUIMUX_SKIP_AUTOSTART": mark, "TUIMUX_OS": platform},
            stdin=subprocess.DEVNULL,
        )
        assert os.path.exists(mark) is marked


# ---- probe parsing -----------------------------------------------------------
CANNED = "\n".join(
    [
        "OK",
        "S|keep-awake|0|1|/|caffeinate|0",
        "S|main|1|1|/Users/u/code|zsh|0",
        "S|cl|0|1|/Users/u/agent|node|0",
        "W|main|0|zsh|1",
        "L|main|xterm-ghostty",
        "C|cl",
        "A|cl|waiting",
    ]
)


def test_probe_parses_sessions_awake_and_agent():
    with stub_engine(CANNED):
        info = hostmod.probe("host", "u")
    assert info["reachable"] is True
    assert info["busy"] is False
    assert info["awake"] is True  # the keep-awake helper session is present
    # keep-awake is hidden; sessions are sorted by display name
    assert [s["auto"] for s in info["sessions"]] == ["cl", "main"]
    cl, main = info["sessions"]
    assert cl["agent"] is True and cl["state"] == "waiting"
    assert cl["attached"] is False and cl["nclients"] == 0  # not attached
    assert main["agent"] is False and main["state"] == "idle"  # zsh → idle
    assert main["attached"] is True and main["nclients"] == 1  # one client on host


def test_probe_timeout_marks_busy_not_failed():
    with stub_engine("__TIMEOUT__\n"):
        info = hostmod.probe("host", "u")
    assert info["busy"] is True and info["reachable"] is False


def test_probe_unreachable():
    with stub_engine("UNREACHABLE\n"):
        info = hostmod.probe("host", "u")
    assert info["reachable"] is False and info["busy"] is False


def test_probe_keeps_raw_created_for_reconnect_identity():
    with stub_engine(CANNED):
        info = hostmod.probe("host", "u")
    # the raw session_created epoch is preserved (not just the formatted uptime),
    # so a reconnect can tell whether the very same session survived.
    assert all("created" in s for s in info["sessions"])
    assert {s["created"] for s in info["sessions"]} == {"0"}


# ---- reconnect reconciliation -----------------------------------------------
def _sess(name, created):
    return {"name": name, "created": created}


def test_reconcile_resumed_lost_and_quiet():
    old = [_sess("a", "100"), _sess("b", "200")]
    # a survived (same created), b is gone, c is brand new
    new = [_sess("a", "100"), _sess("c", "300")]
    assert hostmod._reconcile_sessions(old, new) == {"a": "resumed", "b": "lost"}
    # same name but a new created → the old instance was lost (tmux restarted it)
    assert hostmod._reconcile_sessions([_sess("a", "100")], [_sess("a", "999")]) == {
        "a": "lost"
    }
    # everything survived → all resumed (the happy reconnect case)
    assert hostmod._reconcile_sessions(old, old) == {"a": "resumed", "b": "resumed"}
    assert hostmod._reconcile_sessions([], []) == {}


# ---- view-model / rendering --------------------------------------------------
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


def test_view_status_words_per_state():
    hosts = [
        ("me", True, "online", "", "compute"),
        ("rem", False, "online", "", "compute"),
        ("busyh", False, "online", "", "compute"),
        ("noss", False, "online", "", "compute"),
        ("off", False, "offline", "2h ago", "compute"),
        ("pending", False, "online", "", "compute"),  # left unprobed → "checking…"
    ]
    base = {"reachable": False, "busy": False, "notmux": False, "awake": False}
    results = {
        "me": {**base, "reachable": True, "awake": True, "sessions": []},
        "rem": {**base, "reachable": True, "sessions": []},
        "busyh": {**base, "busy": True, "sessions": []},
        "noss": {**base, "sessions": []},
        "off": {**base, "sessions": [], "lastseen": "2h ago"},
    }
    rows = _view_for(hosts, results)
    status = {
        _cell_text(cells[0]).strip().lstrip("●○◐ "): _cell_text(cells[1])
        for cells, _ in rows
    }
    # a cup after the name says the computer is kept awake
    assert status.pop("me  ☕") == "local"
    assert status["rem"] == "online"
    assert status["busyh"] == "busy"
    assert status["noss"] == "no ssh"
    assert status["off"] == "offline"
    assert status["pending"] == "checking…"


def test_consumer_devices_show_status_only():
    # Phones/tablets are status-only: a "device" when up (never SSH'd, calm gray),
    # "offline" when down — never "no ssh" or "checking…".
    hosts = [
        ("phone-on", False, "online", "", "consumer"),
        ("phone-off", False, "offline", "1m ago", "consumer"),
    ]
    rows = _view_org(hosts, {})  # no probe results — must not show "checking…"
    status = {
        _cell_text(cells[0]).strip().lstrip("●○◐ "): _cell_text(cells[1])
        for cells, _ in rows
    }
    assert status["phone-on"] == "device"
    assert status["phone-off"] == "offline"
    # consumer rows are non-actionable
    assert all(m["action"] == "none" for _, m in rows)


def test_consumer_devices_sorted_last():
    raw = "comp\t0\toffline\t2h\tcompute\nphone\t0\tonline\t\tconsumer\nme\t1\tonline\t\tcompute\n"
    with stub_engine(raw):
        found = hostmod.fetch_hosts()
    assert [h[0] for h in found] == ["comp", "me", "phone"]


def test_view_bold_only_on_identifiers():
    hosts = [
        ("me", True, "online", "", "compute"),
        ("off", False, "offline", "1h", "compute"),
    ]
    results = {
        "me": {
            "reachable": True,
            "busy": False,
            "notmux": False,
            "awake": False,
            "sessions": [
                {
                    "name": "a",
                    "auto": "att",
                    "attached": True,
                    "nclients": 1,
                    "dir": "~",
                    "tabs": "1",
                    "state": "running",
                    "uptime": "1h",
                    "agent": False,
                },
                {
                    "name": "b",
                    "auto": "det",
                    "attached": False,
                    "nclients": 0,
                    "dir": "~",
                    "tabs": "1",
                    "state": "idle",
                    "uptime": "1h",
                    "agent": False,
                },
            ],
        },
        "off": {
            "reachable": False,
            "busy": False,
            "notmux": False,
            "awake": False,
            "sessions": [],
            "lastseen": "1h",
        },
    }
    rows = _view_for(hosts, results)

    def find(label):
        return next(c for c, _ in rows if label in _cell_text(c[0]))

    def name_style(cells, text):
        # style of the segment in the NAME cell whose text is `text`
        return next(st for t, st in cells[0] if t.strip() == text)

    me, off, att, det = find("me"), find("off"), find("att"), find("det")
    # The machine NAME text is bold only when online; STATUS word/sessions never.
    assert "bold" in name_style(me, "me")
    assert "bold" not in name_style(off, "off")
    assert "bold" not in name_style(att, "att")
    assert "bold" not in name_style(det, "det")
    assert "bold" not in _cell_styles(me[1])  # STATUS word not bold
    # The status dot is ALWAYS bold (green=ssh / orange=online / hollow=offline).
    assert "bold" in name_style(me, "●")
    assert "bold" in name_style(off, "○")


def test_view_row_meta_actions():
    hosts = [("me", True, "online", "", "compute")]
    results = {
        "me": {
            "reachable": True,
            "busy": False,
            "notmux": False,
            "awake": False,
            "sessions": [
                {
                    "name": "s1",
                    "auto": "s1",
                    "attached": False,
                    "nclients": 0,
                    "dir": "~",
                    "tabs": "1",
                    "state": "idle",
                    "uptime": "1h",
                    "agent": False,
                },
            ],
        }
    }
    rows = _view_for(hosts, results)
    actions = [meta["action"] for _, meta in rows]
    assert actions == ["machine", "attach", "new"]
    assert rows[-1][1]["session"] == "__NEW__"


# ---- offline "paused" sessions + reconnect verdicts -------------------------
_OPEN_IN = theme._COLS.index("open_in")


def _snap_session(name, created="100", state="running"):
    return {
        "name": name,
        "auto": name,
        "attached": False,
        "nclients": 0,
        "dir": "~/code",
        "tabs": f"1  {state}",
        "state": state,
        "created": created,
        "uptime": "1h",
        "agent": False,
    }


def test_offline_host_shows_remembered_sessions_as_unreachable():
    hosts = [("off", False, "offline", "2h ago", "compute")]
    base = {"reachable": False, "busy": False, "notmux": False, "awake": False}
    results = {"off": {**base, "sessions": [], "lastseen": "2h ago"}}
    snap = {"off": [_snap_session("build"), _snap_session("api")]}
    rows = _view_for(hosts, results, snap=snap)
    # machine row + its two remembered sessions (no "+ new" for an offline host)
    assert [m["action"] for _, m in rows] == ["none", "none", "none"]
    sess = rows[1:]
    assert {_cell_text(c[0]).strip() for c, _ in sess} == {"build", "api"}
    # each remembered session is flagged unreachable, and nothing is attachable
    assert all(_cell_text(c[_OPEN_IN]) == "unreachable" for c, _ in sess)
    assert all(m["session"] in ("build", "api") for _, m in sess)


def test_offline_host_without_snapshot_shows_only_the_machine_row():
    # no remembered sessions (e.g. never probed before going down) → unchanged
    hosts = [("off", False, "offline", "2h ago", "compute")]
    base = {"reachable": False, "busy": False, "notmux": False, "awake": False}
    results = {"off": {**base, "sessions": [], "lastseen": "2h ago"}}
    rows = _view_for(hosts, results)
    assert len(rows) == 1 and _cell_text(rows[0][0][1]) == "offline"


def test_reconnect_marks_resumed_and_lost():
    hosts = [("rem", False, "online", "", "compute")]
    live = _snap_session("build", created="100")
    live.update(auto="build", attached=False)
    results = {
        "rem": {
            "reachable": True,
            "busy": False,
            "notmux": False,
            "awake": False,
            "sessions": [live],
        }
    }
    # "build" survived (still live); "gone" did not come back
    reconcile = {"rem": (app.time.monotonic(), {"build": "resumed", "gone": "lost"})}
    rows = _view_for(hosts, results, reconcile=reconcile)
    texts = [_cell_text(c[0]).strip() for c, _ in rows]
    # the surviving session carries a "resumed" marker in its OPEN IN cell
    build_row = next(c for c, _ in rows if _cell_text(c[0]).strip() == "build")
    assert "resumed" in _cell_text(build_row[_OPEN_IN])
    # the lost session gets its own transient row that isn't attachable
    lost = next((c, m) for c, m in rows if _cell_text(c[0]).strip() == "gone")
    assert _cell_text(lost[0][_OPEN_IN]) == "lost — not restored"
    assert lost[1]["action"] == "none"
    assert "gone" in texts


def test_reconnect_verdicts_age_out_after_ttl():
    hosts = [("rem", False, "online", "", "compute")]
    live = _snap_session("build", created="100")
    results = {
        "rem": {
            "reachable": True,
            "busy": False,
            "notmux": False,
            "awake": False,
            "sessions": [live],
        }
    }
    stale = app.time.monotonic() - hostmod.RECONCILE_TTL - 1
    reconcile = {"rem": (stale, {"build": "resumed", "gone": "lost"})}
    rows = _view_for(hosts, results, reconcile=reconcile)
    # past the TTL: no "resumed" badge, no transient "lost" row
    assert not any("resumed" in _cell_text(c[_OPEN_IN]) for c, _ in rows)
    assert not any(_cell_text(c[0]).strip() == "gone" for c, _ in rows)


# ---- window location ("OPEN IN") --------------------------------------------
def test_window_locs_this_vs_other():
    a = app.Tuimux()
    # tuimux + "main" share window 1; "build" is alone in window 2
    a._windows = [("1", "tuimux"), ("1", "main · zsh"), ("2", "build · vim")]
    a._self_win = "1"
    assert a._window_locs("main") == ["this window"]
    assert a._window_locs("build") == ["other window"]
    assert a._window_locs("missing") == []  # no matching tab


def test_window_locs_handles_terminal_app_decorations():
    # Terminal.app decorates the "#S · #W" title tmux sets into
    # "<login> — <session> · <window> — <proc> — <WxH>". _title_parts splits on the
    # em-dash so the decorations don't defeat the match. (Terminal.app opens each
    # session as its own window, so they read "other window", never "this window".)
    a = app.Tuimux()
    a._windows = [
        ("1", "miquel — tuimux — -zsh — 80×24"),  # the dashboard itself
        ("2", "miquel — main · zsh — tmux — 80×24"),
        ("3", "miquel — build · vim — tmux — 120×40"),
    ]
    a._self_win = "1"
    assert a._window_locs("main") == ["other window"]
    assert a._window_locs("build") == ["other window"]
    assert a._window_locs("missing") == []


def test_open_in_cell():
    a = app.Tuimux()
    a._windows = [("1", "tuimux"), ("1", "main · zsh"), ("2", "build · vim")]
    a._self_win = "1"

    def cell(s):
        # the word tokens, dropping the dim " · " separator
        segs = a._open_in_cell(s, a._window_locs(s["name"]))
        return [seg[0] for seg in segs if seg[0] != " · "]

    # a local tab → just that one token; the host attachment is implied
    assert cell({"name": "main", "attached": True, "nclients": 1}) == ["this window"]
    assert cell({"name": "build", "attached": True, "nclients": 1}) == [
        "another window"
    ]
    # a local tab wins even if the host shows it detached (you can still jump there)
    assert cell({"name": "main", "attached": False, "nclients": 0}) == ["this window"]
    # no local tab → who holds it on the host that runs it, in plain words
    assert cell({"name": "x", "attached": False, "nclients": 0}) == ["in background"]
    assert cell({"name": "zzz", "attached": True, "nclients": 1}) == ["elsewhere"]
    assert cell({"name": "zzz", "attached": True, "nclients": 2}) == [
        "elsewhere (2 clients)"
    ]
    # switch-client'd away: attached with no client line → still a held client
    assert cell({"name": "zzz", "attached": True, "nclients": 0}) == ["elsewhere"]
    # we never say "on host" anymore (confusing for local sessions)
    for s in (
        {"name": "main", "attached": True, "nclients": 1},
        {"name": "zzz", "attached": True, "nclients": 3},
    ):
        words = " ".join(cell(s))
        assert "on host" not in words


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


def test_session_rows_are_plain_and_only_the_machine_is_coloured():
    base = {"reachable": True, "busy": False, "notmux": False, "awake": False}
    hosts = [("rem", False, "online", "", "compute", "arnau", "", True, "#abcdef")]
    results = {
        "rem": {
            **base,
            "sessions": [
                _session("att", attached=True, state="running"),
                _session("idle1", attached=False, state="idle"),
                _session("run1", attached=False, state="running"),
            ],
        }
    }
    rows = _view_for(hosts, results)

    def cells_for(n):
        return next(c for c, _ in rows if n in _cell_text(c[0]))

    # session names are plain, as routine names are; idle+unattached → dim. Only
    # the machine's header carries its colour, in both panels.
    assert _cell_styles(cells_for("att")[0]) == ""
    assert "dim" in _cell_styles(cells_for("idle1")[0])
    assert _cell_styles(cells_for("run1")[0]) == ""
    header = rows[0][0]
    assert "#abcdef" in _cell_styles(header[0]) and _cell_styles(header[1]) == "dim"
    # folder is dim metadata now, not a fixed cyan
    assert _cell_styles(cells_for("att")[theme._COLS.index("folder")]) == "dim"


def test_waiting_agent_is_amber_working_is_not():
    base = {"reachable": True, "busy": False, "notmux": False, "awake": False}
    hosts = [("rem", False, "online", "", "compute", "arnau", "", True, "#abcdef")]
    results = {
        "rem": {
            **base,
            "sessions": [
                _session("w", agent=True, state="waiting"),
                _session("k", agent=True, state="working"),
            ],
        }
    }
    rows = _view_for(hosts, results)
    state = {}  # session name → STATE cell styles
    for c, m in rows:
        if m.get("session") in ("w", "k"):
            state[m["session"]] = _cell_styles(c[theme._COLS.index("state")])
    assert theme.AMBER in state["w"]  # waiting wants you → amber
    assert theme.AMBER not in state["k"]  # working is calm


# ---- run(): tuimux must never nest inside tmux ------------------------------
@contextlib.contextmanager
def _patched_run(tmux):
    """Stub Tuimux + $TMUX so run() can be exercised offline. Yields `launched`:
    whether the dashboard was actually started in-process."""
    launched = []
    orig_tuimux = app.Tuimux
    had_tmux = "TMUX" in os.environ
    prev_tmux = os.environ.get("TMUX")
    app.Tuimux = lambda: SimpleNamespace(run=lambda: launched.append(True))
    if tmux is None:
        os.environ.pop("TMUX", None)
    else:
        os.environ["TMUX"] = tmux
    try:
        yield launched
    finally:
        app.Tuimux = orig_tuimux
        if had_tmux:
            os.environ["TMUX"] = prev_tmux
        else:
            os.environ.pop("TMUX", None)


def test_run_inside_tmux_refuses_and_recommends_detach():
    with _patched_run(tmux="/tmp/tmux-501/default,9,0") as launched:
        try:
            app.run()
        except SystemExit as e:
            msg = str(e)
        else:
            raise AssertionError("expected SystemExit when run inside tmux")
    assert launched == []  # never opens a dashboard nested in the session
    assert "tuimux detach" in msg  # the one recommended way out


def test_run_outside_tmux_launches_dashboard():
    with _patched_run(tmux=None) as launched:
        app.run()
    assert launched == [True]


# ---- Linux spawn command builder (engine.sh) --------------------------------
# These shell out to the engine forcing TUIMUX_OS=linux + TUIMUX_DRY_RUN=1, so they
# exercise the Linux launch-command construction on any platform (incl. this macOS
# box) without ever opening a GUI window or touching osascript.
def _engine_dry(args, env=None):
    e = {**os.environ, "TUIMUX_OS": "linux", "TUIMUX_DRY_RUN": "1"}
    if env:
        e.update(env)
    return subprocess.run(
        ["bash", hostmod.ENGINE, *args], capture_output=True, text=True, env=e
    ).stdout


def test_linux_gnome_tab():
    out = _engine_dry(
        ["__open", "tab", "macmini", "mduran", "main", "attach"],
        {"TUIMUX_TERM": "gnome"},
    )
    assert (
        out.strip()
        == f"[dry-run] gnome-terminal --tab -- bash {hostmod.ENGINE} __attach macmini mduran main attach"
    )


def test_linux_gnome_window_carries_identity_and_quotes_spaces():
    out = _engine_dry(
        ["__open", "window", "macmini", "mduran", "weird name", "attach"],
        {"TUIMUX_TERM": "gnome", "TUIMUX_SELF_HOST": "mybox"},
    )
    assert "gnome-terminal --window -- env TUIMUX_SELF_HOST=mybox bash" in out
    assert "weird\\ name attach" in out  # the spaced session name stays one token


def test_linux_ptyxis_tab_and_window():
    args = ["macmini", "mduran", "main", "attach"]
    tab = _engine_dry(["__open", "tab", *args], {"TUIMUX_TERM": "ptyxis"})
    win = _engine_dry(["__open", "window", *args], {"TUIMUX_TERM": "ptyxis"})
    tail = f"-- bash {hostmod.ENGINE} __attach macmini mduran main attach"
    assert tab.strip() == f"[dry-run] ptyxis --tab {tail}"
    assert win.strip() == f"[dry-run] ptyxis --new-window {tail}"


def test_linux_ghostty_opens_a_window_for_tab_and_window():
    # Without the autostart hand-off a "tab" is a window too. The command is one
    # `sh -c` word: Ghostty appends an argument of its own after it.
    for mode in ("tab", "window"):
        out = _engine_dry(
            ["__open", mode, "macmini", "mduran", "weird name", "attach"],
            # no autostart block → no tab hand-off → never asks a real Ghostty
            {
                "TUIMUX_TERM": "ghostty",
                "TUIMUX_SELF_HOST": "mybox",
                "TUIMUX_RC": os.devnull,
            },
        )
        assert out.startswith("[dry-run] ghostty +new-window -e sh -c exec\\ env\\ ")
        assert "TUIMUX_SELF_HOST=mybox" in out
        assert "__attach" in out and "weird" in out


def _ghostty_tab(d, windows, block=True, wait="3", stubs=""):
    """Run the Linux Ghostty tab path with a stubbed gdbus; returns (stdout, log)."""
    rc, log = os.path.join(d, "rc"), os.path.join(d, "log")
    with open(rc, "w") as f:
        f.write('[ -s "$HOME/.cache/tuimux/next-tab" ]\n' if block else "# old block\n")
    open(log, "w").close()
    nodes = "".join(f"echo '    node {w} {{';" for w in windows)
    out = _engine_func(
        "linux_spawn tab bash x __attach h s attach; wait; sleep 0.6",
        env={
            "TUIMUX_TERM": "ghostty",
            "TUIMUX_RC": rc,
            "TUIMUX_NEXT_TAB": os.path.join(d, "next-tab"),
            "TUIMUX_TAB_WAIT": wait,
        },
        stubs=(
            f'gdbus(){{ case "$1" in introspect) {nodes} : ;; '
            f'*) echo "ACTIVATE $*" >> {log} ;; esac; }}; '
            f'do_spawn(){{ echo "WINDOW $*" >> {log}; }}; '
            "ghostty_has_new_window(){ return 0; }; " + stubs
        ),
    )
    return out, open(log).read()


def test_linux_ghostty_tab_hands_the_command_to_the_new_shell():
    # One window + a current autostart block: ask that window for a tab and leave
    # the attach command for its shell. The stub "shell" consumes it at once.
    with tempfile.TemporaryDirectory() as d:
        took = os.path.join(d, "took")
        consume = (
            'gdbus(){ case "$1" in introspect) echo "    node 4 {" ;; '
            f'*) mv "$TUIMUX_NEXT_TAB" {took} ;; esac; }}; '
        )
        _, log = _ghostty_tab(d, [4], stubs=consume)
        assert open(took).read().strip() == "exec bash x __attach h s attach"
        assert "WINDOW" not in log  # the tab took it: no fallback window


def test_linux_ghostty_tab_falls_back_to_a_window():
    with tempfile.TemporaryDirectory() as d:
        # nobody picks the command up (Ghostty not focused): take it back, open a
        # window — and leave no file to hijack the next terminal opened by hand
        _, log = _ghostty_tab(d, [4])
        assert "ACTIVATE" in log and "/window/4" in log
        assert "WINDOW ghostty +new-window -e sh -c" in log
        assert not os.path.exists(os.path.join(d, "next-tab"))
    for windows, block in (([4, 7], True), ([], True), ([4], False)):
        # several windows (which one is ours?), none, or an old autostart block
        with tempfile.TemporaryDirectory() as d:
            _, log = _ghostty_tab(d, windows, block=block)
            assert "ACTIVATE" not in log and "WINDOW ghostty" in log


def test_autostart_block_runs_the_command_left_for_a_new_tab():
    with tempfile.TemporaryDirectory() as home:
        rc, ran = os.path.join(home, "rc"), os.path.join(home, "ran")
        _autostart("on", rc)
        os.makedirs(os.path.join(home, ".cache", "tuimux"))
        nxt = os.path.join(home, ".cache", "tuimux", "next-tab")
        with open(nxt, "w") as f:
            f.write(f"echo attached > {ran}")
        env = {
            k: v for k, v in os.environ.items() if k not in ("TMUX", "SSH_CONNECTION")
        }
        subprocess.run(
            ["bash", "--norc", "-i", "-c", f". {rc}"],
            env={**env, "HOME": home},
            stdin=subprocess.DEVNULL,
            capture_output=True,
        )
        assert open(ran).read().strip() == "attached"
        assert not os.path.exists(nxt)  # one-shot


def test_autostart_on_replaces_a_block_from_an_older_tuimux():
    with tempfile.TemporaryDirectory() as d:
        rc = os.path.join(d, "rc")
        with open(rc, "w") as f:
            f.write(
                "export FOO=1\n# >>> tuimux autostart >>>\nold stuff\n"
                "# <<< tuimux autostart <<<\nexport BAR=2\n"
            )
        _autostart("on", rc)
        body = open(rc).read()
        assert "old stuff" not in body and "tuimux/next-tab" in body
        assert "export FOO=1" in body and "export BAR=2" in body
        assert body.count("# >>> tuimux autostart >>>") == 1
        _autostart("on", rc)  # now current: left alone
        assert open(rc).read() == body


def _fake_proc(root, tree):
    """Write a /proc look-alike: ``{pid: (comm, ppid)}``."""
    for pid, (comm, ppid) in tree.items():
        os.makedirs(os.path.join(root, str(pid)))
        with open(os.path.join(root, str(pid), "comm"), "w") as f:
            f.write(comm + "\n")
        with open(os.path.join(root, str(pid), "status"), "w") as f:
            f.write(f"Name:\t{comm}\nPPid:\t{ppid}\n")


def test_linux_terminal_is_found_from_the_tmux_client_not_the_environment():
    # Inside tmux the environment is the one of whichever terminal started the
    # server: a stale VTE_VERSION must not make a Ghostty look like GNOME Terminal.
    with tempfile.TemporaryDirectory() as d:
        _fake_proc(
            d, {700: ("tmux: client", 600), 600: ("bash", 500), 500: ("ghostty", 1)}
        )
        out = _engine_func(
            "linux_term_detect",
            env={"TUIMUX_PROC": d, "TMUX": "/tmp/x,1,0", "VTE_VERSION": "8400"},
            stubs="tmux(){ echo 700; }; ",
        )
        assert out.strip() == "ghostty"
        _fake_proc(d, {900: ("tmux: client", 800), 800: ("ptyxis-agent", 1)})
        out = _engine_func(
            "linux_term_detect",
            env={"TUIMUX_PROC": d, "TMUX": "/tmp/x,1,0", "TERM_PROGRAM": "ghostty"},
            stubs="tmux(){ echo 900; }; ",
        )
        assert out.strip() == "ptyxis"


def test_linux_missing_terminal_is_an_error_not_silence():
    r = subprocess.run(
        [
            "bash",
            hostmod.ENGINE,
            "__open",
            "tab",
            "macmini",
            "mduran",
            "main",
            "attach",
        ],
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "TUIMUX_OS": "linux",
            "TUIMUX_TERM": "generic",
            "TERMINAL": "no-such-terminal-xyz",
        },
        stdin=subprocess.DEVNULL,
    )
    assert r.returncode != 0
    assert "no-such-terminal-xyz" in r.stderr


def test_linux_custom_template_wraps_via_sh():
    out = _engine_dry(
        ["__open", "tab", "macmini", "mduran", "main", "attach"],
        {"TUIMUX_TERM_CMD": "kitty -e sh -c {cmd}"},
    )
    assert out.startswith("[dry-run] sh -c ")
    # {cmd} expanded to the engine invocation, wrapped for the user's terminal
    for piece in ("kitty", "__attach", "macmini", "mduran", "main"):
        assert piece in out


def test_linux_generic_terminal_window_only():
    out = _engine_dry(
        ["__open", "window", "macmini", "mduran", "main", "new"],
        {"TUIMUX_TERM": "generic", "TERMINAL": "alacritty"},
    )
    assert (
        out.strip()
        == f"[dry-run] alacritty -e bash {hostmod.ENGINE} __attach macmini mduran main new"
    )


def test_linux_wayland_auto_falls_through_to_new_surface():
    # Wayland blocks jump-to-window, so `auto` can't focus → opens a fresh tab.
    out = _engine_dry(
        ["__open", "auto", "macmini", "mduran", "happy-curie", "attach"],
        {"TUIMUX_TERM": "gnome", "XDG_SESSION_TYPE": "wayland"},
    )
    assert "[dry-run] gnome-terminal --tab -- bash" in out
    assert "__attach macmini mduran happy-curie attach" in out


# ---- new-tab targeting (engine.sh) ------------------------------------------
# osascript can't run headless, so we source the engine and stub it. The macOS
# spawners feed their AppleScript to osascript on stdin (tab) or via -e (window);
# the stub appends stdin to a capture file so we can assert what each path builds.
def _engine_func(call, env=None, stubs=""):
    e = {**os.environ}
    if env:
        e.update(env)
    script = (
        f"source {hostmod.ENGINE} __login >/dev/null 2>&1; "
        "osascript(){ return 0; }; "  # never drive the GUI in tests
        f"{stubs}{call}"
    )
    return subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env=e,
        stdin=subprocess.DEVNULL,
    ).stdout


def test_ghostty_new_tab_targets_dashboard_window():
    # Ghostty finds its window by the visible "tuimux" title: a new *tab* raises it
    # first; a new *window* does not.
    stubs = "ghostty_raise_self(){ echo RAISED_SELF; }; "
    tab = _engine_func("ghostty_spawn t bash x __attach h s attach", stubs=stubs)
    win = _engine_func("ghostty_spawn n bash x __attach h s attach", stubs=stubs)
    assert "RAISED_SELF" in tab  # new tab → opened into the dashboard window
    assert "RAISED_SELF" not in win  # new window → a brand-new window, left alone


def _native_ghostty(d, call, tab_id="tab-1"):
    """Run an engine call with an osascript stub that answers like Ghostty's own
    scripting; returns (stdout, the AppleScript it was given)."""
    cap = os.path.join(d, "osa")
    stubs = (
        f"osascript(){{ printf '%s\\n' \"$*\" >> {cap}; cat >> {cap} 2>/dev/null; "
        f'[ -n "{tab_id}" ] && echo {tab_id}; return 0; }}; '
        "ghostty_raise_self(){ echo RAISED_SELF; }; "
    )
    env = {"TUIMUX_TABS": os.path.join(d, "tabs"), "TUIMUX_SELF_HOST": "me"}
    out = _engine_func(call, env=env, stubs=stubs)
    return out, (open(cap).read() if os.path.exists(cap) else "")


def test_ghostty_opens_tabs_through_its_own_scripting():
    # No keystrokes: the command goes to Ghostty as the tab's command, quoted, and
    # the tab's id is kept so the tab can close itself when the session ends.
    with tempfile.TemporaryDirectory() as d:
        out, osa = _native_ghostty(
            d, "ghostty_native_spawn t bash x __attach h u 'my s' new"
        )
        assert "new tab in target with configuration" in osa
        assert "/usr/bin/env bash x __attach h u my\\\\ s new" in osa  # not `bash …`
        assert '"TUIMUX_SELF_HOST=me"' in osa and '"TUIMUX_TAB=' in osa
        assert "keystroke" not in osa and "RAISED_SELF" not in out
        (token,) = os.listdir(os.path.join(d, "tabs"))
        assert open(os.path.join(d, "tabs", token)).read().strip() == "tab-1"

        _, osa = _native_ghostty(d, "ghostty_native_spawn n bash x __attach h u s new")
        assert "new window with configuration" in osa


def test_ghostty_falls_back_to_keystrokes_when_it_cannot_be_scripted():
    with tempfile.TemporaryDirectory() as d:
        marker = os.path.join(d, "skip")
        call = (
            f"TUIMUX_SKIP_AUTOSTART={marker}; os_kind(){{ echo darwin; }}; "
            "term_kind(){ echo ghostty; }; term_spawn tab bash x __attach h u s new"
        )
        out, osa = _native_ghostty(d, call, tab_id="")  # no id back: not scriptable
        assert "RAISED_SELF" in out and "keystroke" in osa
        assert os.path.exists(marker)  # a shell starts: autostart must stand down
        assert not os.path.exists(os.path.join(d, "tabs"))

        os.remove(marker)
        _native_ghostty(d, call)  # scriptable: no shell, so no marker left behind
        assert not os.path.exists(marker)


def test_native_tab_closes_itself_only_while_its_terminal_exists():
    with tempfile.TemporaryDirectory() as d:
        tabs = os.path.join(d, "tabs")
        os.mkdir(tabs)
        with open(os.path.join(tabs, "tok"), "w") as f:
            f.write("tab-9\n")
        cap = os.path.join(d, "osa")
        # the test has no terminal, like a tab that was closed by hand: Ghostty
        # reuses tab ids, so nothing may be closed — only the id forgotten
        _engine_func(
            "tab_close_self",
            env={"TUIMUX_TABS": tabs, "TUIMUX_TAB": "tok"},
            stubs=f"osascript(){{ cat >> {cap}; }}; ",
        )
        assert not os.path.exists(cap) and os.listdir(tabs) == []


def test_terminal_new_tab_pins_dashboard_window_id():
    # Terminal.app hides our title, so a new *tab* pins the dashboard by the window
    # id we captured at startup (set index … to 1) before Cmd-T; a *window* doesn't.
    with tempfile.TemporaryDirectory() as d:
        cap = os.path.join(d, "cap")
        stubs = (
            "build_exec_cmd(){ echo CMD; }; osa_escape(){ printf '%s' \"$1\"; }; "
            f"osascript(){{ cat >> {cap} 2>/dev/null; return 0; }}; "
        )
        env = {"TUIMUX_SELF_WINID": "4242"}
        open(cap, "w").close()
        _engine_func("terminal_spawn tab bash x", env=env, stubs=stubs)
        tab_script = open(cap).read()
        open(cap, "w").close()
        _engine_func("terminal_spawn window bash x", env=env, stubs=stubs)
        win_script = open(cap).read()
    assert "set index of window id 4242 to 1" in tab_script
    assert 'keystroke "t"' in tab_script  # the new tab itself
    assert "window id 4242" not in win_script  # a window is brand-new, not pinned


def test_terminal_new_tab_without_winid_does_not_pin():
    # No captured id (e.g. Ghostty/Linux, or capture failed) → no pin, just front
    # window — degrades to the old behaviour, never errors.
    with tempfile.TemporaryDirectory() as d:
        cap = os.path.join(d, "cap")
        stubs = (
            "build_exec_cmd(){ echo CMD; }; osa_escape(){ printf '%s' \"$1\"; }; "
            f"osascript(){{ cat >> {cap} 2>/dev/null; return 0; }}; "
        )
        open(cap, "w").close()
        _engine_func("terminal_spawn tab bash x", stubs=stubs)  # no TUIMUX_SELF_WINID
        tab_script = open(cap).read()
    assert "set index of window id" not in tab_script
    assert 'keystroke "t"' in tab_script


def test_linux_list_windows_x11_keeps_only_terminals():
    with tempfile.TemporaryDirectory() as d:
        stub = os.path.join(d, "wmctrl")
        with open(stub, "w") as f:
            f.write(
                "#!/bin/bash\n"
                'if [ "$1" = "-lx" ]; then\n'
                '  echo "0x01 0 gnome-terminal-server.Gnome-terminal h tuimux"\n'
                '  echo "0x02 0 gnome-terminal-server.Gnome-terminal h happy-curie · main"\n'
                '  echo "0x03 0 firefox.Firefox h Mozilla Firefox"\n'
                "fi\n"
            )
        os.chmod(stub, 0o755)
        out = _engine_dry(
            ["__windows"],
            {"XDG_SESSION_TYPE": "x11", "PATH": d + os.pathsep + os.environ["PATH"]},
        )
    # firefox dropped; terminals emitted as "<n>|<title>" for the OPEN IN column
    assert out.strip().splitlines() == ["1|tuimux", "2|happy-curie · main"]


def test_preview_tail_trims_trailing_blanks_and_keeps_newest():
    # A tmux pane pads empty rows below the prompt; the preview drops them so the
    # last real line lands at the bottom, and keeps only the newest `height`.
    raw = "line1\nline2\nline3\nprompt $ \n\n\n"
    assert fmt._preview_tail(raw, 10) == ["line1", "line2", "line3", "prompt $ "]
    assert fmt._preview_tail(raw, 2) == ["line3", "prompt $ "]


def test_preview_tail_empty_capture_is_empty_list():
    assert fmt._preview_tail("", 12) == []
    assert fmt._preview_tail("\n\n  \n", 12) == []


def test_peek_with_missing_args_is_an_empty_noop():
    # The engine's __peek must not error or capture anything when it has no
    # session to point at (e.g. cursor on a machine header) — it just returns
    # nothing, which the UI renders as an empty preview.
    r = subprocess.run(
        ["bash", hostmod.ENGINE, "__peek", "somehost"],
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0
    assert r.stdout.strip() == ""


# ---- per-host logins + org fleet (engine.sh) --------------------------------
# A fake `tailscale` (function on PATH-less shell) emitting a canned multi-owner
# status, so discovery/hosts_data can be exercised without a real tailnet. Self is
# me@ at 100.0.0.1; herbert/curie are arnau@; phone is an iOS consumer.
_TS_STUB = r"""tailscale(){ case "$1" in
  ip) echo 100.0.0.1 ;;
  status) cat <<'EOF'
100.0.0.1  mybox     me@      linux  -
100.0.0.2  herbert   arnau@   linux  -
100.0.0.3  phone     me@      iOS    -
100.0.0.4  curie     arnau@   macOS  offline, last seen 2h ago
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


def test_tailscale_state_says_why_the_tailnet_is_empty():
    def state(first_line):
        stub = f"tailscale(){{ echo '{first_line}'; }}; "
        script = f"source {hostmod.ENGINE} __login >/dev/null 2>&1; {stub} ts_state"
        env = {**os.environ, "TUIMUX_CONFIG": "/dev/null"}
        return subprocess.run(
            ["bash", "-c", script], capture_output=True, text=True, env=env
        ).stdout.strip()

    assert state("Logged out.") == "logged out"  # also once its key has expired
    assert state("Tailscale is stopped.") == "stopped"
    assert state("100.0.0.1  mybox  me@  linux  -") == "ok"
    assert "tailscale up" in app.tailscale_note("logged out")
    assert app.tailscale_note("ok") == ""
    assert app.Tuimux()._tailscale == "ok"  # nothing is said until it's known


def _engine_out(args, env=None):
    e = {**os.environ, "TUIMUX_CONFIG": "/dev/null"}
    e.pop("TUIMUX_LOGINS", None)
    if env:
        e.update(env)
    return subprocess.run(
        ["bash", hostmod.ENGINE, *args], capture_output=True, text=True, env=e
    ).stdout


def test_login_for_resolves_mapping_else_default():
    env = {"TUIMUX_LOGINS": "herbert=mduran nebula=arnaul", "USER": "miquel"}
    assert _engine_out(["__loginfor", "herbert"], env).strip() == "mduran"
    assert _engine_out(["__loginfor", "nebula"], env).strip() == "arnaul"
    assert _engine_out(["__loginfor", "macmini"], env).strip() == "miquel"  # fallback


def test_login_cli_set_list_rm_and_validation():
    with tempfile.TemporaryDirectory() as d:
        cfg = os.path.join(d, "config")
        env = {"TUIMUX_CONFIG": cfg, "USER": "miquel"}
        _engine_out(["login", "herbert", "mduran"], env)
        _engine_out(["login", "nebula", "mduran"], env)
        txt = Path(cfg).read_text()
        assert txt.count("TUIMUX_LOGINS=") == 1  # one line, never duplicated
        assert "herbert=mduran" in txt and "nebula=mduran" in txt
        # replacing a host rewrites its token in place, still one line
        _engine_out(["login", "herbert", "mfrigola"], env)
        txt = Path(cfg).read_text()
        assert txt.count("TUIMUX_LOGINS=") == 1
        assert "herbert=mfrigola" in txt and "herbert=mduran" not in txt
        # list shows the current mappings
        listing = _engine_out(["login"], env)
        assert "herbert" in listing and "mfrigola" in listing
        # --rm drops just that one
        _engine_out(["login", "--rm", "herbert"], env)
        txt = Path(cfg).read_text()
        assert "herbert=" not in txt and "nebula=mduran" in txt
        # an invalid token is rejected and leaves the config untouched
        before = Path(cfg).read_text()
        r = subprocess.run(
            ["bash", hostmod.ENGINE, "login", "foo", "bad user"],
            capture_output=True,
            text=True,
            env={**os.environ, **env},
        )
        assert r.returncode != 0
        assert Path(cfg).read_text() == before


def test_discover_returns_all_online_regardless_of_scope():
    # Discovery is now owner-agnostic: self + every ONLINE peer, any owner (the app
    # decides what to SHOW per scope). curie is offline → never discovered.
    mine = _engine_eval("discover_hosts", scope="mine").split()
    org = _engine_eval("discover_hosts", scope="org").split()
    assert set(mine) == {"mybox", "herbert", "phone"}
    assert set(org) == {"mybox", "herbert", "phone"}
    assert "curie" not in mine and "mybox" == mine[0]  # self leads


def test_discover_includes_mapped_foreign_host():
    # A teammate-owned host you've mapped a login for shows up even in mine scope.
    mine = _engine_eval(
        "discover_hosts", env={"TUIMUX_LOGINS": "herbert=mduran"}, scope="mine"
    ).split()
    assert "herbert" in mine


def test_hosts_data_columns_owner_mapping_probe():
    rows = [
        ln.split("\t") for ln in _engine_eval("hosts_data", scope="org").splitlines()
    ]
    by = {r[0]: r for r in rows}
    # name islocal status lastseen kind owner mapping probe
    assert by["mybox"][1] == "1" and by["mybox"][5] == "me" and by["mybox"][7] == "1"
    assert by["phone"][4] == "consumer" and by["phone"][7] == "0"  # never SSH'd
    # foreign, unmapped, but online + compute → now probeable (access is discovered
    # by trying); owner recorded, mapping still empty
    assert (
        by["herbert"][5] == "arnau"
        and by["herbert"][6] == ""
        and by["herbert"][7] == "1"
    )
    assert (
        by["curie"][2] == "offline" and by["curie"][7] == "0"
    )  # offline → never probed
    # mapping a foreign host flips it to probe=1 and records the login
    rows2 = [
        ln.split("\t")
        for ln in _engine_eval(
            "hosts_data", env={"TUIMUX_LOGINS": "herbert=mduran"}, scope="org"
        ).splitlines()
    ]
    h = {r[0]: r for r in rows2}["herbert"]
    assert h[6] == "mduran" and h[7] == "1"


def _view_org(hosts, results):
    a = app.Tuimux()
    a._scope = "org"
    a._hosts = hosts
    a._results = _rekey(hosts, results)
    return a._view()


def test_view_user_column_shows_owner_and_login():
    base = {"reachable": False, "busy": False, "notmux": False, "awake": False}
    # full host tuples incl color + resolved login (last two columns)
    hosts = [
        (
            "mybox",
            True,
            "online",
            "",
            "compute",
            "miquel",
            "",
            True,
            "#34d8b1",
            "mduranfrigola",
        ),
        (
            "herbert",
            False,
            "online",
            "",
            "compute",
            "arnau",
            "",
            False,
            "#73ccde",
            "mduranfrigola",
        ),
        (
            "pujarnol",
            False,
            "online",
            "",
            "compute",
            "gemma",
            "mduran",
            True,
            "#d573de",
            "mduran",
        ),
    ]
    results = {
        "mybox": {**base, "reachable": True, "sessions": []},
        "pujarnol": {**base, "reachable": True, "sessions": []},
    }
    rows = _view_org(hosts, results)
    owner_col = theme._COLS.index("owner")
    user_col = theme._COLS.index("user")

    def cells_of(label):
        return next(c for c, _ in rows if label in _cell_text(c[0]))

    def owner_of(label):
        return _cell_text(cells_of(label)[owner_col])

    def user_of(label):
        return _cell_text(cells_of(label)[user_col])

    # OWNER column = tailnet account (shown as "handle@"); SSH USER = login we use.
    # local: owner in one column, our login in the other
    assert owner_of("mybox") == "miquel@" and user_of("mybox") == "mduranfrigola"
    # unmapped foreign (no account): owner shown, SSH USER blank
    assert owner_of("herbert") == "arnau@" and user_of("herbert") == ""
    # mapped foreign: owner + the login we connect as, each in its own column
    assert owner_of("pujarnol") == "gemma@" and user_of("pujarnol") == "mduran"
    # herbert has no probe result here → shown as "checking…", SSH USER blank
    herbert = cells_of("herbert")
    assert "checking…" in _cell_text(herbert[1])


def test_owner_and_login_cells_split():
    owner_cell = app.Tuimux._owner_cell
    login_cell = app.Tuimux._login_cell
    # OWNER: "handle@" on the primary row (domain dropped whether given a bare
    # handle or a full email); blank on secondary sub-rows / when unknown
    assert owner_cell("miquel", True) == (("miquel@", "dim"),)
    assert owner_cell("miquel@ersilia.io", True) == (("miquel@", "dim"),)
    assert owner_cell("miquel", False) == ()
    assert owner_cell("", True) == ()
    # tag-owned nodes are not accounts: rendered bare, never "tag:dev@"
    assert owner_cell("tag:dev", True) == (("tag:dev", "dim"),)
    assert owner_cell("tagged-devices", True) == (
        ("tagged-devices", "dim"),
    )  # fallback
    assert owner_cell("tag:dev", False) == ()
    # SSH USER (login, confirmed, mapping): show only when it's a real account —
    # a box we reached (confirmed), or one you've explicitly mapped a login for.
    assert login_cell("mduranfrigola", True, "") == (
        ("mduranfrigola", "dim"),
    )  # reached
    assert login_cell("mduranfrigola", False, "mduranfrigola") == (
        ("mduranfrigola", "dim"),
    )  # explicitly mapped
    assert login_cell("mduranfrigola", False, "") == ()  # speculative default → hidden
    assert login_cell("", True, "") == ()


def test_tabs_cell_tints_claude():
    tc = app.Tuimux._tabs_cell
    assert tc("1  zsh") == (("1  zsh", "dim"),)
    agent = tc("2  claude")
    assert agent[-1] == ("claude", theme.AGENT)  # command tinted blue
    assert "dim" in agent[0][1]  # the count stays dim


def test_status_dot_color_tracks_connection():
    base = {"busy": False, "notmux": False, "awake": False}
    hosts = [
        ("ok", False, "online", "", "compute"),
        ("noss", False, "online", "", "compute"),
        ("off", False, "offline", "2h", "compute"),
    ]
    results = {
        "ok": {**base, "reachable": True, "sessions": []},
        "noss": {**base, "reachable": False, "sessions": []},
        "off": {**base, "reachable": False, "sessions": [], "lastseen": "2h"},
    }
    rows = _view_for(hosts, results)
    dot = {}
    for cells, m in rows:
        if m.get("host") and m.get("session") is None:
            dot[m["host"]] = next(
                (t.strip(), st) for t, st in cells[0] if t.strip() in ("●", "○")
            )
    assert dot["ok"] == ("●", f"bold {theme.GREEN}")  # reachable over SSH → green
    assert dot["noss"] == ("●", f"bold {theme.AMBER}")  # online, no SSH → orange
    assert dot["off"] == ("○", f"bold {theme.MUTED}")  # offline → hollow gray


def test_offline_host_with_probe_zero_renders_offline():
    # Offline hosts come back with probe=0 and are never probed (info stays None),
    # so the offline branch must win over "no login"/"checking" — decided by status.
    hosts = [
        (
            "down",
            False,
            "offline",
            "3h ago",
            "compute",
            "gemma",
            "",
            False,
            "#b08cff",
            "me",
        )
    ]
    rows = _view_org(
        hosts, {}
    )  # org scope — a teammate's offline box is hidden by default
    cells, meta = rows[0]
    assert meta["action"] == "none"
    assert "offline" in _cell_text(cells[1])
    assert _cell_text(cells[theme._COLS.index("folder")]) == "last seen 3h ago"
    dot = next(t.strip() for t, _ in cells[0] if t.strip() in ("●", "○"))
    assert dot == "○"


def test_view_org_unmapped_row_is_login_actionable():
    hosts = [("herbert", False, "online", "", "compute", "arnau", "", False)]
    rows = _view_org(hosts, {})
    _cells, meta = rows[0]
    assert meta["host"] == "herbert" and meta["action"] == "machine"
    assert meta.get("consumer") is False  # u (set login) applies


# ---- absolute per-machine colours (engine.sh) -------------------------------
# Sorted fleet from the stub: curie(0) herbert(1) mybox(2) phone(3).
def test_fleet_index_follows_sorted_order():
    assert _engine_eval("fleet_index curie").strip() == "0"
    assert _engine_eval("fleet_index herbert").strip() == "1"
    assert _engine_eval("fleet_index phone").strip() == "3"


def test_host_color_local_teal_remotes_distinct_and_stable():
    # mybox is self in the stub → always teal; others get distinct fleet-index hues.
    assert _engine_eval("host_color mybox").strip() == "#34d8b1"
    herb = _engine_eval("host_color herbert").strip()
    phone = _engine_eval("host_color phone").strip()
    assert re.match(r"^#[0-9a-f]{6}$", herb) and re.match(r"^#[0-9a-f]{6}$", phone)
    assert herb != phone  # different index → different colour
    assert _engine_eval("host_color herbert").strip() == herb  # deterministic


def test_fleet_palette_excludes_local_teal_band():
    # The golden-angle palette carves out a band around the local machine's fixed
    # teal (~166°) so no remote host ever reads as a near-teal look-alike.
    import colorsys

    def hue(hexs):
        r, g, b = (int(hexs[i : i + 2], 16) / 255 for i in (1, 3, 5))
        return colorsys.rgb_to_hls(r, g, b)[0] * 360

    teal = hue("#34d8b1")
    for i in range(24):
        c = _engine_eval(f"color_for_index {i}").strip()
        assert re.match(r"^#[0-9a-f]{6}$", c)
        d = abs(hue(c) - teal)
        assert min(d, 360 - d) > 20, f"index {i} → {c} is too close to teal"
    # the two code paths (color_for_index and hosts_data's inline hsl) must agree
    rows = [
        ln.split("\t") for ln in _engine_eval("hosts_data", scope="org").splitlines()
    ]
    by = {r[0]: r for r in rows}
    idx = int(_engine_eval("fleet_index herbert").strip())
    assert by["herbert"][8] == _engine_eval(f"color_for_index {idx}").strip()


def test_hosts_data_emits_color_column():
    rows = [
        ln.split("\t") for ln in _engine_eval("hosts_data", scope="org").splitlines()
    ]
    by = {r[0]: r for r in rows}
    assert by["mybox"][8] == "#34d8b1"  # local → teal
    assert re.match(r"^#[0-9a-f]{6}$", by["herbert"][8])
    assert by["herbert"][8] != by["phone"][8]


def test_view_uses_engine_color_for_machine_header():
    # The dashboard must paint the header with the engine-supplied colour (so it
    # matches the tmux bar), not recompute its own.
    hosts = [("rem", False, "online", "", "compute", "arnau", "", True, "#abcdef")]
    base = {"reachable": True, "busy": False, "notmux": False, "awake": False}
    rows = _view_for(hosts, {"rem": {**base, "sessions": []}})
    header = rows[0][0]
    styles = _cell_styles(header[0]) + " " + _cell_styles(header[1])
    assert "#abcdef" in styles


# ---- multiple logins per host ----------------------------------------------
def test_login_cli_comma_list_add_and_rm_one_user():
    with tempfile.TemporaryDirectory() as d:
        cfg = os.path.join(d, "config")
        env = {"TUIMUX_CONFIG": cfg, "USER": "miquel"}
        # set a two-user list; first is the primary
        _engine_out(["login", "splunk", "mduranfrigola,gturon"], env)
        assert "splunk=mduranfrigola,gturon" in Path(cfg).read_text()
        assert _engine_out(["__loginfor", "splunk"], env).strip() == "mduranfrigola"
        assert (
            _engine_out(["__loginsfor", "splunk"], env).strip()
            == "mduranfrigola,gturon"
        )
        # --add appends (and dedups)
        _engine_out(["login", "--add", "splunk", "marina"], env)
        _engine_out(["login", "--add", "splunk", "gturon"], env)  # dup → no-op
        assert "splunk=mduranfrigola,gturon,marina" in Path(cfg).read_text()
        # --rm one user keeps the rest; removing the last drops the token entirely
        _engine_out(["login", "--rm", "splunk", "gturon"], env)
        assert "splunk=mduranfrigola,marina" in Path(cfg).read_text()
        _engine_out(["login", "--rm", "splunk", "mduranfrigola"], env)
        _engine_out(["login", "--rm", "splunk", "marina"], env)
        assert "splunk=" not in Path(cfg).read_text()


def test_login_cli_rejects_duplicate_user_list():
    with tempfile.TemporaryDirectory() as d:
        cfg = os.path.join(d, "config")
        before = Path(cfg).read_text() if os.path.exists(cfg) else ""
        r = subprocess.run(
            ["bash", hostmod.ENGINE, "login", "splunk", "a,a"],
            capture_output=True,
            text=True,
            env={**os.environ, "TUIMUX_CONFIG": cfg, "USER": "miquel"},
        )
        assert r.returncode != 0
        assert (Path(cfg).read_text() if os.path.exists(cfg) else "") == before


def test_hosts_data_fans_out_multiple_logins():
    rows = [
        ln.split("\t")
        for ln in _engine_eval(
            "hosts_data",
            env={"TUIMUX_LOGINS": "herbert=mduran,gturon", "USER": "me"},
            scope="org",
        ).splitlines()
    ]
    herbert = [r for r in rows if r[0] == "herbert"]
    assert len(herbert) == 2  # one row per mapped login
    # login (col 10) + mapping (col 7) + primary (col 11) per row
    assert [r[9] for r in herbert] == ["mduran", "gturon"]
    assert [r[6] for r in herbert] == ["mduran", "gturon"]
    assert [r[10] for r in herbert] == ["1", "0"]  # first is primary
    assert all(r[7] == "1" for r in herbert)  # both probed


def test_hosts_data_offline_and_consumer_do_not_fan_out():
    # curie is offline, phone is a consumer — even if mapped to several users they
    # stay a single row (never SSH'd as the extras).
    rows = [
        ln.split("\t")
        for ln in _engine_eval(
            "hosts_data",
            env={"TUIMUX_LOGINS": "curie=a,b phone=a,b", "USER": "me"},
            scope="org",
        ).splitlines()
    ]
    assert len([r for r in rows if r[0] == "curie"]) == 1
    assert len([r for r in rows if r[0] == "phone"]) == 1


def test_view_secondary_login_is_a_subrow_with_its_own_sessions():
    base = {"reachable": True, "busy": False, "notmux": False, "awake": False}
    # same host, two logins: primary mduran + secondary gturon (11-col tuples)
    hosts = [
        (
            "herbert",
            False,
            "online",
            "",
            "compute",
            "arnau@ersilia.io",
            "mduran",
            True,
            "#abcdef",
            "mduran",
            True,
        ),
        (
            "herbert",
            False,
            "online",
            "",
            "compute",
            "arnau@ersilia.io",
            "gturon",
            True,
            "#abcdef",
            "gturon",
            False,
        ),
    ]
    a = app.Tuimux()
    a._scope = "org"
    a._hosts = hosts
    a._results = {
        ("herbert", "mduran"): {**base, "sessions": [_session("m1")]},
        ("herbert", "gturon"): {**base, "sessions": [_session("g1")]},
    }
    rows = a._view()
    metas = [m for _, m in rows]
    # each session row carries the login it belongs to
    m1 = next(m for m in metas if m.get("session") == "m1")
    g1 = next(m for m in metas if m.get("session") == "g1")
    assert m1["login"] == "mduran" and g1["login"] == "gturon"
    # the secondary header is a sub-row of the machine (not marked primary): it
    # groups under the host in NAME and carries its login in the SSH USER column.
    user_col = theme._COLS.index("user")
    sub = next(
        c for c, m in rows if m.get("action") == "machine" and not m.get("primary")
    )
    assert "herbert" in _cell_text(sub[0])
    assert _cell_text(sub[user_col]) == "gturon"


def test_folder_cell_shows_last_component():
    assert fmt._folder("~/Documents/GitHub/tuimux") == "tuimux"
    assert fmt._folder("/var/log/") == "log"
    assert fmt._folder("~") == "~"
    assert fmt._folder("/") == "/"
    assert fmt._folder("") == "~"


def test_tabs_cell_drops_lone_window_count():
    # single window → just the command, no "1" prefix; violet when it's claude
    assert app.Tuimux._tabs_cell("zsh") == (("zsh", "dim"),)
    assert app.Tuimux._tabs_cell("claude") == (("claude", theme.AGENT),)
    # multi-window keeps the count and still tints a claude command
    cell = app.Tuimux._tabs_cell("3  claude")
    assert cell[0] == ("3  ", "dim") and cell[1] == ("claude", theme.AGENT)


def test_waiting_state_blinks_running_and_idle_do_not():
    assert "blink" in theme._STATE_STYLE["waiting"]
    assert theme.AMBER in theme._STATE_STYLE["waiting"]
    assert "blink" not in theme._STATE_STYLE["running"]
    assert "blink" not in theme._STATE_STYLE["idle"]


# ---- access-based default view (scope filter) ------------------------------
def _acc_hosts():
    # local + reachable-teammate + unreachable-teammate, all 11-col tuples
    return [
        ("mybox", True, "online", "", "compute", "me", "", True, "#111", "me", True),
        (
            "reach",
            False,
            "online",
            "",
            "compute",
            "arnau",
            "",
            True,
            "#222",
            "me",
            True,
        ),
        (
            "noacc",
            False,
            "online",
            "",
            "compute",
            "gemma",
            "",
            True,
            "#333",
            "me",
            True,
        ),
    ]


def _hdr_hosts(rows):
    # the set of hosts that produced a machine-header row (session None); the
    # separator divider has host None and is skipped.
    return {m["host"] for _, m in rows if m.get("session") is None and m.get("host")}


def test_default_view_shows_reachable_hides_unreachable_teammate():
    base = {"busy": False, "notmux": False, "awake": False}
    results = {
        "mybox": {**base, "reachable": True, "sessions": []},
        "reach": {**base, "reachable": True, "sessions": []},
        "noacc": {**base, "reachable": False, "sessions": []},
    }
    # default (mine): local + the teammate box you can reach; the one you can't is hidden
    assert _hdr_hosts(_view_for(_acc_hosts(), results)) == {"mybox", "reach"}
    # org (o): the whole fleet, including the box you can't log into
    assert _hdr_hosts(_view_org(_acc_hosts(), results)) == {"mybox", "reach", "noacc"}


def test_default_view_keeps_own_offline_and_no_ssh():
    base = {"busy": False, "notmux": False, "awake": False}
    hosts = [
        ("mybox", True, "online", "", "compute", "me", "", True, "#111", "me", True),
        (
            "mine-off",
            False,
            "offline",
            "2h",
            "compute",
            "me",
            "",
            False,
            "#222",
            "me",
            True,
        ),
        (
            "mine-nossh",
            False,
            "online",
            "",
            "compute",
            "me",
            "",
            True,
            "#333",
            "me",
            True,
        ),
    ]
    results = {
        "mybox": {**base, "reachable": True, "sessions": []},
        "mine-nossh": {**base, "reachable": False, "sessions": []},  # SSH not working
    }
    # your own machines stay visible whatever their SSH state (offline / no-ssh)
    assert {"mybox", "mine-off", "mine-nossh"} <= _hdr_hosts(_view_for(hosts, results))


def test_own_phone_shown_teammate_phone_hidden_until_o():
    base = {"reachable": True, "busy": False, "notmux": False, "awake": False}
    hosts = [
        ("mybox", True, "online", "", "compute", "me", "", True, "#111", "me", True),
        # your own phone: not SSH-able, but yours → always shown (below the line)
        (
            "myphone",
            False,
            "online",
            "",
            "consumer",
            "me",
            "",
            False,
            "#222",
            "me",
            True,
        ),
        # a teammate's phone: hidden by default, only under "o"
        (
            "herphone",
            False,
            "online",
            "",
            "consumer",
            "gemma",
            "",
            False,
            "#333",
            "me",
            True,
        ),
    ]
    results = {"mybox": {**base, "sessions": []}}
    mine = _hdr_hosts(_view_for(hosts, results))
    assert "mybox" in mine and "myphone" in mine  # your own devices always show
    assert "herphone" not in mine  # someone else's phone is hidden by default
    assert "herphone" in _hdr_hosts(_view_org(hosts, results))  # revealed under "o"


def test_separator_only_under_o_divides_yours_from_others():
    base = {"busy": False, "notmux": False, "awake": False}
    hosts = [
        ("mybox", True, "online", "", "compute", "me", "", True, "#111", "me", True),
        # a teammate box you can't reach — hidden by default, shown only under "o"
        (
            "theirs",
            False,
            "online",
            "",
            "compute",
            "gemma",
            "",
            True,
            "#222",
            "me",
            True,
        ),
    ]
    results = {
        "mybox": {**base, "reachable": True, "sessions": []}
    }  # theirs unreachable
    # default: just your box, no divider (nothing below the line)
    default = _view_for(hosts, results)
    assert _hdr_hosts(default) == {"mybox"}
    assert not any(m.get("action") == "separator" for _, m in default)
    # under "o": the teammate box appears below a single inert divider
    org = _view_org(hosts, results)
    seps = [m for _, m in org if m.get("action") == "separator"]
    assert len(seps) == 1 and seps[0]["host"] is None
    assert _hdr_hosts(org) == {"mybox", "theirs"}


def test_no_ssh_hint_adapts_to_owner():
    base = {"reachable": False, "busy": False, "notmux": False, "awake": False}
    folder = theme._COLS.index("folder")
    hosts = [
        ("mybox", True, "online", "", "compute", "me", "", True, "#111", "me", True),
        ("mine-x", False, "online", "", "compute", "me", "", True, "#222", "me", True),
        (
            "their-x",
            False,
            "online",
            "",
            "compute",
            "gemma",
            "",
            True,
            "#333",
            "me",
            True,
        ),
    ]
    results = {
        "mybox": {**base, "reachable": True, "sessions": []},
        "mine-x": {**base, "sessions": []},  # my box, SSH not working
        "their-x": {**base, "sessions": []},  # teammate box, no account for me
    }
    rows = _view_org(hosts, results)
    hint = {
        m["host"]: _cell_text(c[folder])
        for c, m in rows
        if m.get("session") is None and m.get("host")
    }
    assert hint["mine-x"] == "tailscale up --ssh"  # your own box → enable SSH there
    assert hint["their-x"] == "no account"  # teammate box: its menu maps a login


def test_running_state_animates_ellipsis():
    base = {"reachable": True, "busy": False, "notmux": False, "awake": False}
    hosts = [
        ("mybox", True, "online", "", "compute", "me", "", True, "#111", "me", True)
    ]
    state_col = theme._COLS.index("state")

    def state_word(sess_state, tick):
        a = app.Tuimux()
        a._hosts = hosts
        a._results = _rekey(
            hosts, {"mybox": {**base, "sessions": [_session("job", state=sess_state)]}}
        )
        a._tick = tick
        c = next(c for c, m in a._view() if m.get("session") == "job")
        return _cell_text(c[state_col])

    # "running" grows a cycling ellipsis with the animation tick
    assert state_word("running", 0) == "running"
    assert state_word("running", 1) == "running."
    assert state_word("running", 3) == "running..."
    assert state_word("running", 4) == "running"  # wraps
    # other states are static regardless of tick
    assert state_word("idle", 2) == "idle"


def test_kick_rechecks_failed_hosts_sparingly():
    # A box that refused SSH is retried only every RECHECK; reachable boxes every tick.
    a = app.Tuimux()
    probed = []
    a._probe_one = lambda h, key: probed.append(key)
    a._capacity_one = lambda host, login: None
    a._render = lambda: None
    a._scan_windows = lambda: None
    host = (
        "box",
        False,
        "online",
        "",
        "compute",
        "arnau",
        "",
        True,
        "#fff",
        "me",
        True,
    )
    key = ("box", "me")

    # known-unreachable + just probed → skipped
    a._results[key] = {"reachable": False, "busy": False}
    a._last_probe[key] = app.time.monotonic()
    a._kick([host])
    assert key not in probed

    # known-unreachable but stale → rechecked
    a._last_probe[key] = app.time.monotonic() - hostmod.RECHECK - 1
    a._probing.clear()
    a._kick([host])
    assert key in probed

    # reachable → always re-probed, even right after a probe (sessions change)
    probed.clear()
    a._probing.clear()
    a._results[key] = {"reachable": True, "busy": False}
    a._last_probe[key] = app.time.monotonic()
    a._kick([host])
    assert key in probed


# ---- reconnecting a remote tab after the link drops -------------------------
# `ssh` is stubbed to return a scripted sequence of exit codes (255 = ssh's own
# connection failure) and echo the remote command it was asked to run; sleep and
# the colour lookup are stubbed so the loop runs instantly and headless.
def _reconnect(codes, mode="exec", env=None):
    stubs = (
        f"CODES=({' '.join(map(str, codes))}); N=0; "
        'ssh(){ echo "SSH ${*: -1}"; local c=${CODES[$N]}; N=$((N+1)); return $c; }; '
        "sleep(){ :; }; status_style(){ :; }; "
    )
    call = f"remote_session remotebox me work 'FIRST' {mode} 2>&1; echo EC=$?"
    return _engine_func(call, env=env, stubs=stubs)


def test_reconnect_reattaches_same_session_after_drop():
    out = _reconnect([255, 0, 0])  # attach drops → session still there → re-attach
    assert "connection to remotebox lost" in out
    assert "SSH tmux has-session -t '=work'" in out
    assert "\\; attach -t '=work'" in out  # exact match, never `new -A`
    assert "new -A" not in out
    assert out.strip().endswith("EC=0")


def test_reconnect_waits_while_host_is_unreachable():
    out = _reconnect([255, 255, 255, 0, 0])
    assert out.count("SSH tmux has-session") == 3
    assert out.strip().endswith("EC=0")


def test_reconnect_reports_session_closed_on_remote():
    out = _reconnect([255, 1])  # host back, but the session is gone
    assert "session 'work' was closed on remotebox" in out
    assert "tmux attach -t '=work'" not in out
    assert out.strip().endswith("EC=0")  # 0 → the tab closes


def test_reconnect_only_on_connection_failure():
    out = _reconnect([1])  # e.g. no such session: keep the old error path
    assert "lost" not in out
    assert out.strip().endswith("EC=1")


def test_reconnect_off_or_outside_a_spawned_tab():
    assert _reconnect([255], env={"TUIMUX_RECONNECT": "off"}).strip().endswith("EC=255")
    assert _reconnect([255], mode="return").strip().endswith("EC=255")


if __name__ == "__main__":
    import inspect

    tests = [
        fn
        for name, fn in sorted(globals().items())
        if name.startswith("test_") and inspect.isfunction(fn)
    ]
    for fn in tests:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(tests)} tests passed")


# ---- persistent remote shells (remote.py) -------------------------------------
# A local `sh` stands in for `ssh host sh`: same stdin protocol, no network.
from tuimux import remote  # noqa: E402


def test_host_shell_runs_scripts_and_survives_exit():
    sh = remote.HostShell(["sh"])
    try:
        assert sh.run("echo hi", 5) == (0, "hi\n")
        # an `exit` inside a script (the probe has one) ends only its subshell
        assert sh.run("echo x; exit 3", 5) == (3, "x\n")
        assert sh.run("printf 'no newline'", 5) == (0, "no newline")
    finally:
        sh.close()


def test_host_shell_timeout_then_recovers():
    sh = remote.HostShell(["sh"])
    try:
        assert sh.run("sleep 5", 0.3) == (None, remote.TIMEOUT)
        assert sh.run("echo again", 5) == (0, "again\n")  # a fresh shell
    finally:
        sh.close()


def test_host_shell_reconnects_once_after_a_drop():
    sh = remote.HostShell(["sh"])
    try:
        assert sh.run("true", 5)[0] == 0
        sh._proc.kill()  # the link dropped while idle
        sh._proc.wait()
        assert sh.run("echo back", 5) == (0, "back\n")
    finally:
        sh.close()


def test_host_shell_unreachable_host():
    sh = remote.HostShell(["sh", "-c", "exit 255"])  # like ssh refusing a login
    assert sh.run("echo hi", 5) == (None, "")


def test_remote_prints_scripts_without_running_them():
    def script(*args):
        return subprocess.run(
            ["bash", hostmod.ENGINE, "__remote", *args], capture_output=True, text=True
        )

    assert "tmux list-sessions" in script("probe").stdout
    awake = script("awake").stdout
    assert "__ON__" in awake and "__OFF__" in awake
    assert script("peek", "my s").stdout.startswith("tmux capture-pane -p -e -t 'my s'")
    assert "BatchMode=yes" in script("sshopts").stdout.split()
    assert script("bogus").returncode != 0


def test_unresolvable_host_is_reached_by_its_tailscale_ip():
    # MagicDNS off/broken: the name fails, so ssh is pointed at the address
    # tailscale reports, with known_hosts still keyed by the name.
    broken = "host_resolves(){ return 1; }; "
    opts = _engine_eval(broken + "ssh_host_opts herbert").split()
    assert opts == ["-o", "HostName=100.0.0.2", "-o", "HostKeyAlias=herbert"]
    assert _engine_eval(broken + "ssh_host_opts not-in-tailnet") == ""
    full = _engine_eval(broken + "remote_script sshopts herbert").split()
    assert "BatchMode=yes" in full and "HostName=100.0.0.2" in full
    # a name that resolves is left alone
    fine = "host_resolves(){ return 0; }; "
    assert _engine_eval(fine + "ssh_host_opts herbert") == ""


def test_each_persistent_shell_gets_its_hosts_ssh_options():
    orig_pool, orig_script = hostmod._POOL, hostmod._script
    hostmod._POOL = None
    hostmod._script = lambda kind, *a: f"-o Kind={kind} -o For={a[0]}"
    try:
        argv = hostmod._pool().get("box", "u").argv
        assert "For=box" in argv and argv[-2:] == ["u@box", "sh"]
    finally:
        hostmod._pool().close_all()
        hostmod._POOL, hostmod._script = orig_pool, orig_script


@contextlib.contextmanager
def fake_shell(result, me="me"):
    """Route remote calls to a canned shell result, as if hosts != `me`."""
    calls = []

    class Shell:
        def run(self, script, timeout):
            calls.append(script)
            return result

    orig_pool, orig_script = hostmod._pool, hostmod._script
    hostmod._pool = lambda: SimpleNamespace(get=lambda h, lg: Shell())
    hostmod._script = lambda kind, *a: f"<{kind}{''.join(' ' + x for x in a)}>"
    hostmod._ENV["TUIMUX_SELF_HOST"] = me
    try:
        yield calls
    finally:
        hostmod._pool, hostmod._script = orig_pool, orig_script
        hostmod._ENV.pop("TUIMUX_SELF_HOST", None)


def test_probe_over_persistent_shell():
    body = CANNED.split("\n", 1)[1]
    with fake_shell((0, body)) as calls:
        info = hostmod.probe("remote-box", "u")
    assert calls == ["<probe>"]
    assert info["reachable"] and [s["auto"] for s in info["sessions"]] == ["cl", "main"]
    with fake_shell((None, remote.TIMEOUT)):
        assert hostmod.probe("remote-box", "u")["busy"] is True
    with fake_shell((None, "")):
        info = hostmod.probe("remote-box", "u")
    assert not info["reachable"] and not info["busy"]


def test_actions_use_the_shell_remotely_and_the_engine_locally():
    with fake_shell((0, "")) as calls, stub_engine("") as _:
        hostmod.host_action("rename", "remote-box", "u", "old", "new")
        assert calls == ["<rename old new>"]
        hostmod.host_action("kill", "me", "u", "s")  # the local host: engine path
        assert calls == ["<rename old new>"]
        hostmod.host_action("fit", "remote-box", "u", "s")
        assert calls[-1] == "<fit s>"


def test_reprobe_targets_one_host_and_skips_in_flight():
    t = app.Tuimux()
    hosts = [
        ("a", False, "online", "", "compute", "o", "", True, "", "u", True),
        ("b", False, "online", "", "compute", "o", "", True, "", "u", True),
    ]
    t._hosts = hosts
    probed = []
    t._probe_one = lambda h, key: probed.append(key)
    t._reprobe("b", "u")
    assert probed == [("b", "u")]
    t._reprobe("b", "u")  # already in flight
    assert probed == [("b", "u")]


def test_pool_reuses_shells_and_stops_after_close():
    pool = remote.ShellPool(lambda h, lg: ["sh"])
    a = pool.get("h", "u")
    assert pool.get("h", "u") is a  # one shell per (host, login)
    assert a.run("echo 1", 5) == (0, "1\n")
    pool.close_all()
    # a probe still in flight at exit gets a dead shell, not a new connection
    assert pool.get("h", "u").run("echo 1", 5) == (None, "")
    assert a.run("echo 1", 5) == (None, "")  # nor can a shell handed out before


# ---- latency hiding: optimistic actions, snapshot, preview cache ---------------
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


def test_pending_action_shows_at_once_and_rename_shows_new_name():
    a = _app_with([_live("old"), _live("other")])
    a._request_render = lambda: None
    a._act_worker = lambda *args: None
    a._act("rename", "box", "u", "old", "new")
    a._act("kill", "box", "u", "other")
    rows = a._view()
    old = _row_named(rows, "old")
    assert "new" in _cell_text(old[0]) and _cell_text(old[1]) == "renaming…"
    assert _cell_text(_row_named(rows, "other")[1]) == "closing…"


def test_only_a_probe_started_after_the_action_clears_it():
    a = _app_with([_live("s")])
    a._request_render = lambda: None
    a._act_worker = lambda *args: None
    before = app.time.monotonic()
    a._act("detach", "box", "u", "s")
    info = {"reachable": True, "awake": False, "sessions": [_live("s")]}
    a._got(("box", "u"), info, started=before)  # older, in-flight probe
    assert _cell_text(_row_named(a._view(), "s")[1]) == "detaching…"
    a._got(("box", "u"), info, started=app.time.monotonic())
    assert _cell_text(_row_named(a._view(), "s")[1]) == "idle"


def test_stale_snapshot_rows_are_dim_but_actionable():
    a = _app_with([_live("s")], stale=True)
    rows = a._view()
    machine = next(cells for cells, m in rows if m.get("host") == "box")
    assert _cell_text(machine[1]) == "checking…"
    cells, meta = next((c, m) for c, m in rows if m.get("session") == "s")
    assert meta["action"] == "attach"  # Enter works before the probe lands
    assert "dim" in _cell_styles(cells[0])


def test_dashboard_settings_come_from_the_config_file_too():
    with tempfile.TemporaryDirectory() as d:
        cfg = os.path.join(d, "config")
        with open(cfg, "w") as f:
            f.write(
                "# a comment\n"
                "TUIMUX_REFRESH=7   # seconds\n"
                'export TUIMUX_PERSIST="off"\n'
                "TUIMUX_QUIET='2.5'\n"
                "NOT_OURS=1\n"
            )
        got = hostmod._read_config(cfg)
        assert got == {
            "TUIMUX_REFRESH": "7",
            "TUIMUX_PERSIST": "off",
            "TUIMUX_QUIET": "2.5",
        }
        assert hostmod._read_config(os.path.join(d, "missing")) == {}
    orig = hostmod._CONFIG
    hostmod._CONFIG = {"TUIMUX_REFRESH": "7"}
    try:
        assert hostmod._setting("TUIMUX_REFRESH", "3") == "7"  # from the file
        os.environ["TUIMUX_REFRESH"] = "9"
        assert hostmod._setting("TUIMUX_REFRESH", "3") == "9"  # env wins
        del os.environ["TUIMUX_REFRESH"]
        assert hostmod._setting("TUIMUX_QUIET", "1.2") == "1.2"  # default
    finally:
        hostmod._CONFIG = orig
        os.environ.pop("TUIMUX_REFRESH", None)


def test_quitting_closes_the_ssh_shells():
    # the pool is created lazily inside hosts, so the app must read it live
    closed = []
    orig_pool, orig_save = hostmod._POOL, app.save_snapshot
    hostmod._POOL = SimpleNamespace(close_all=lambda: closed.append(True))
    app.save_snapshot = lambda *a: None
    try:
        app.Tuimux().on_unmount()
    finally:
        hostmod._POOL, app.save_snapshot = orig_pool, orig_save
    assert closed == [True]


def test_snapshot_round_trip_and_corrupt_file():
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "sub", "snapshot.json")
        snap = {("box", "u"): [_live("s", created="0")]}
        hostmod.save_snapshot(path, [_ME, _BOX], snap, "routines")
        saved, got, panel = hostmod.load_snapshot(path)
        assert saved == [_ME, _BOX] and panel == "routines"
        assert [x["name"] for x in got[("box", "u")]] == ["s"]
        assert got[("box", "u")][0]["uptime"].endswith("d")  # recomputed
        with open(path, "w") as f:
            f.write("{not json")
        assert hostmod.load_snapshot(path) == ([], {}, "preview")
        assert hostmod.load_snapshot(os.path.join(d, "missing.json")) == (
            [],
            {},
            "preview",
        )
        # a snapshot from before the panel existed (or a bad value) opens in preview
        hostmod.save_snapshot(path, [_ME], {}, "bogus")
        assert hostmod.load_snapshot(path)[2] == "preview"


def test_preview_cache_paints_on_return_and_prunes_closed_sessions():
    a = _app_with([_live("s")])
    painted = []
    a._paint_preview = painted.append
    a._request_render = lambda: None
    a._preview_key = ("box", "u", "s")
    a._show_preview(("box", "u", "s"), "hello")
    assert painted == ["hello"] and a._peek_cache[("box", "u", "s")] == "hello"
    a._show_preview(("box", "u", "gone"), "x")  # cursor moved on: cache only
    assert painted == ["hello"]
    a._got(("box", "u"), {"reachable": True, "awake": False, "sessions": [_live("s")]})
    assert ("box", "u", "gone") not in a._peek_cache


def test_open_skips_the_focus_walk_when_not_open():
    a = app.Tuimux()
    spawned = []
    a._spawn = spawned.append
    a._after_open = lambda: None
    for is_open in (False, True):
        meta = {"host": "box", "login": "u", "session": "s", "action": "attach"}
        a._cur = lambda m={**meta, "open": is_open}: m
        a.action_open()
    assert [args[1] for args in spawned] == ["tab", "auto"]


# ---- routines -----------------------------------------------------------------


def test_schedule_phrases_and_slots():
    now = datetime(2026, 2, 10, 12, 0)  # a Tuesday
    weekly = routines.parse("weekly mon,thu 09:00")
    assert routines.last_slot(weekly, now) == datetime(2026, 2, 9, 9, 0)
    assert routines.next_slot(weekly, now, 0) == datetime(2026, 2, 12, 9, 0)
    monthly = routines.parse("monthly 31 08:00")  # clamps to the month's last day
    assert routines.last_slot(monthly, now) == datetime(2026, 1, 31, 8, 0)
    assert routines.next_slot(monthly, now, 0) == datetime(2026, 2, 28, 8, 0)
    jan1 = datetime(2026, 1, 1, 7, 0)  # before the slot: falls back into last year
    assert routines.last_slot(monthly, jan1) == datetime(2025, 12, 31, 8, 0)
    weekdays = routines.parse("weekdays 07:30")
    sunday = datetime(2026, 2, 15, 10, 0)
    assert routines.last_slot(weekdays, sunday) == datetime(2026, 2, 13, 7, 30)
    every = routines.parse("every 6h")
    assert routines.next_slot(every, now, now.timestamp()) == datetime(2026, 2, 10, 18)
    for bad in ("", "weekly 09:00", "daily 25:00", "monthly 0 09:00", "every 0h"):
        try:
            routines.parse(bad)
        except ValueError:
            continue
        raise AssertionError(f"{bad!r} should not parse")


def test_due_fires_once_and_not_at_creation():
    daily = routines.parse("daily 09:00")
    at = lambda *a: datetime(2026, 2, *a).timestamp()  # noqa: E731
    created = at(10, 14, 0)  # added at 14:00, after today's slot
    assert not routines.is_due(daily, created, at(10, 18, 0))
    assert routines.is_due(daily, created, at(11, 9, 1))
    # away for three days: one run owed, not three; after it, nothing until the next
    assert routines.is_due(daily, created, at(14, 12, 0))
    assert not routines.is_due(daily, at(14, 12, 0), at(14, 20, 0))
    every = routines.parse("every 2d")
    assert not routines.is_due(every, created, created + 86400)
    assert routines.is_due(every, created, created + 2 * 86400)


def test_registry_round_trip_keeps_awkward_prompts():
    prompt = '/lit "q" """ triple \\ back\n\tline $HOME `x` \x01'
    rs = [
        {
            "name": "lit",
            "host": "h",
            "login": "",
            "folder": "~/a b",
            "schedule": "daily 09:00",
            "enabled": False,
            "ask_done": False,
            "mode": "unattended",
            "permissions": "allow list",
            "allow": 'Read,Bash(gh "x" *)',
            "prompt": prompt,
        }
    ]
    routines.save_registry(rs)
    assert routines.load_registry() == rs
    # a routine written before ask_done/mode existed asks, and is interactive
    with open(routines.REGISTRY, "w") as f:
        f.write('[[routine]]\nname = "old"\nprompt = "/x"\nmode = "bogus"\n')
    old = routines.load_registry()[0]
    assert old["ask_done"] is True
    assert (old["mode"], old["allow"]) == ("interactive", "")
    # written before `permissions` existed: a list keeps "allow list"; with
    # no list nothing was allowed, so it gets "auto"
    assert routines.permissions({"allow": "Read"}) == "allow list"
    assert routines.permissions({"allow": ""}) == "auto"
    explicit = {"allow": "", "permissions": "allow list"}
    assert routines.permissions(explicit) == "allow list"
    assert old["permissions"] == "auto"
    # a state file from before opened/done existed still loads
    routines.save_state({"lit": {"since": 1.0, "last": None}})
    entry = {"since": 1.0, "last": None, "opened": False, "done": None, "runs": []}
    assert routines.load_state() == {"lit": entry}


def test_launch_script_types_claude_and_keeps_the_prompt_exact():
    prompt = "/test \"q\" 'single' $HOME `x` \\back\nline2"
    with tempfile.TemporaryDirectory() as d:
        log = os.path.join(d, "tmux.log")
        fake = os.path.join(d, "tmux")
        with open(fake, "w") as f:  # has-session: no such session; log the rest
            f.write(
                f'#!/bin/sh\n[ "$1" = has-session ] && exit 1\necho "$@" >> {log}\n'
            )
        os.chmod(fake, 0o755)
        script = subprocess.run(
            [
                "bash",
                hostmod.ENGINE,
                "__remote",
                "launch",
                "routine-t",
                "~",
                "t",
                "h",
                "u",
            ],
            input=prompt,
            capture_output=True,
            text=True,
        ).stdout
        env = {**os.environ, "HOME": d, "PATH": f"{d}:{os.environ['PATH']}"}
        out = subprocess.run(
            ["sh", "-c", script], env=env, capture_output=True, text=True
        )
        assert out.stdout.strip() == "__LAUNCHED__"
        with open(os.path.join(d, ".cache/tuimux/routines/t.prompt")) as f:
            assert f.read() == prompt + "\n"  # $(cat …) drops the final newline
        calls = open(log).read()
        assert f"new -d -s routine-t -c {d}" in calls
        # claude is typed after the wait for the network, in one line
        assert "send-keys -t =routine-t: -l sh " in calls
        assert 't.wait.sh"; claude "$(cat ' in calls
        assert "send-keys -t =routine-t: Enter" in calls
        # a prompt that can't be written (e.g. a full disk) starts nothing
        rdir = os.path.join(d, ".cache/tuimux/routines")
        os.remove(os.path.join(rdir, "t.prompt"))
        os.chmod(rdir, 0o500)
        open(log, "w").close()
        out = subprocess.run(
            ["sh", "-c", script], env=env, capture_output=True, text=True
        )
        assert out.stdout.startswith("__FAIL__ couldn't write the prompt")
        assert "new -d" not in open(log).read()
        os.chmod(rdir, 0o700)


def _routine(**kw):
    return {
        "name": "lit",
        "host": "box",
        "login": "",
        "folder": "~",
        "schedule": "daily 09:00",
        "enabled": True,
        "prompt": "/lit",
        **kw,
    }


def _routine_app(sessions=None, reachable=True, stale=False, since=0.0):
    a = app.Tuimux()
    a._hosts = [_ME, _BOX]
    a._routines = [_routine()]
    a._rstate = {"lit": {"since": since, "last": None}}
    if sessions is not None or not reachable:
        a._results = {
            ("box", "u"): {
                "reachable": reachable,
                "stale": stale,
                "awake": False,
                "sessions": sessions or [],
            }
        }
    return a


def _status(a):
    return _cell_text(a._routine_row(a._routines[0], app.time.time())[2])


def test_routine_status_lifecycle():
    agent = lambda st: {**_live("routine-lit"), "agent": True, "state": st}  # noqa: E731
    now = datetime(2026, 11, 15, 12, 0).timestamp()  # a Sunday
    mon = datetime(2026, 11, 9, 9, 0).timestamp()
    hour = now - 3600
    base = dict(
        sched_ok=True, enabled=True, sess=None, due=False, live=True, probed=True
    )
    open_run = {"since": mon}
    cases = [
        ({}, ("scheduled", None)),
        ({"done_at": mon}, ("done Mon ✓", None)),
        ({"due": True}, ("starting…", None)),
        ({"due": True, "live": False, "probed": False}, ("due · checking…", None)),
        ({"due": True, "live": False}, ("missed · computer off", None)),
        ({"failed": True}, ("couldn't start", None)),
        # an open run: what to do about it, and since when
        ({**open_run, "sess": agent("idle")}, ("read it · since Mon", "to read")),
        (
            {**open_run, "sess": agent("idle"), "opened": True},
            ("close it · since Mon", None),
        ),
        (
            {**open_run, "sess": agent("waiting")},
            ("answer it · since Mon", "to answer"),
        ),
        ({**open_run, "sess": agent("running")}, ("working    · since Mon", None)),
        (
            {**open_run, "sess": _live("routine-lit")},
            ("check it · no claude", "to check"),
        ),
        (
            {**open_run, "sess": agent("idle"), "opened": True, "due": True},
            ("finish it · since Mon", "to finish"),
        ),
        ({"enabled": False}, ("off", None)),
        ({"sched_ok": False}, ("fix schedule", None)),
        # unattended: an open session is just working, never waiting on you
        (
            {"since": hour, "sess": agent("idle"), "unattended": True},
            ("working    · since 11:00", None),
        ),
        ({"done_at": hour, "exit_code": 0}, ("done 11:00 ✓", None)),
        ({"done_at": hour, "exit_code": 3}, ("failed 11:00", None)),
    ]
    for kw, (word, todo) in cases:
        got = routine_cells._routine_status(**{**base, **kw}, now=now)
        assert (got[0], got[2]) == (word, todo), (kw, got)
    # only a question blinks; amber is for what waits on you, red for what broke
    styles = {
        w: routine_cells._routine_status(**{**base, **kw}, now=now)[1]
        for kw, (w, _) in cases
    }
    assert [w for w, st in styles.items() if "blink" in st] == ["answer it · since Mon"]
    assert "#" not in styles["done Mon ✓"] and "#" not in styles["scheduled"]


def test_off_shows_next_to_the_run_state():
    agent = lambda st: {**_live("routine-lit"), "agent": True, "state": st}  # noqa: E731
    now = datetime(2026, 11, 15, 12, 0).timestamp()
    mon = datetime(2026, 11, 9, 9, 0).timestamp()
    base = dict(
        sched_ok=True, enabled=False, sess=None, due=False, live=True, probed=True
    )
    status = lambda **kw: routine_cells._routine_status(**{**base, **kw}, now=now)  # noqa: E731
    assert status(since=mon, sess=agent("waiting"))[0] == "answer it · off"
    assert status(done_at=mon)[0] == "done Mon ✓ · off"
    assert status(done_at=mon, exit_code=2)[0] == "failed Mon · off"
    assert status()[0] == "off"


def test_routine_menu_offers_what_fits_the_run():
    r = {"enabled": True}
    idle = [i for _, i in routine_cells._routine_options(r, open_run=False)]
    assert idle == ["run", "edit", "copy", "toggle", "delete"]
    running = routine_cells._routine_options(r, open_run=True)
    assert running[0] == ("↵  open its session", "run") and running[1][1] == "done"
    labels = dict(
        (i, t) for t, i in routine_cells._routine_options({"enabled": False}, False)
    )
    assert labels["toggle"] == "●  turn on"


def test_space_on_a_routine_opens_its_menu_and_turns_nothing_off():
    a = _routine_app(sessions=[])
    a._cur_routine = lambda: a._routines[0]
    shown = []
    a.push_screen = lambda screen, cb: shown.append((screen, cb))
    a.action_routine_menu()
    ((menu, chosen),) = shown
    assert menu.title_text == "lit" and a._routines[0]["enabled"]  # still on
    saved = []
    a._save_routines = lambda: saved.append(True)
    a.notify = lambda *x, **k: None
    chosen("toggle")  # pausing is now a deliberate menu choice
    assert not a._routines[0]["enabled"] and saved


def test_session_menu_options_are_unchanged():
    opts = session_actions._session_options
    assert [i for _, i in opts({"action": "new"})] == ["open", "window", "rename"]
    closed = [i for _, i in opts({"action": "attach", "open": False})]
    assert closed == ["open", "window", "rename", "close"]
    shown = [i for _, i in opts({"action": "attach", "open": True})]
    assert shown == ["open", "window", "rename", "detach", "fit", "close"]


def test_this_run_dates_are_short():
    now = datetime(2026, 11, 15, 12, 0).timestamp()
    day = routine_cells._day
    assert day(datetime(2026, 11, 15, 9, 5).timestamp(), now) == "09:05"
    assert day(datetime(2026, 11, 9, 9, 0).timestamp(), now) == "Mon"
    assert day(datetime(2026, 11, 8, 9, 0).timestamp(), now) == "8 Nov"


def test_routine_row_blinks_only_when_an_open_run_wants_you():
    asking = {**_live("routine-lit"), "agent": True, "state": "waiting"}
    a = _routine_app(sessions=[asking], since=app.time.time())  # not due yet
    cells = a._routine_row(a._routines[0], app.time.time())
    assert _cell_text(cells[0]).strip() == "lit"
    assert _cell_text(cells[1]) == "daily 09:00"
    assert _cell_text(cells[2]).startswith("answer it · since")
    assert "blink" in _cell_styles(cells[2])
    assert _cell_text(cells[4]) == "interactive"
    assert a._pending_routines(app.time.time()) == {"to answer": 1}
    a._routines[0]["mode"] = "unattended"
    alone = a._routine_row(a._routines[0], app.time.time())[4]
    assert _cell_text(alone) == "unattended"
    assert _cell_styles(alone) == _cell_styles(cells[4])  # both modes look alike
    a = _routine_app(reachable=False)  # due, but its computer is off: nothing to do
    a._hosts = [h[:8] + ("#ff9e64",) + h[9:] for h in a._hosts]
    cells = a._routine_row(a._routines[0], app.time.time())
    assert _cell_text(cells[2]) == "missed · computer off"
    assert "blink" not in _cell_styles(cells[2])
    assert a._pending_routines(app.time.time()) == {}
    header = a._host_header_row("box")
    assert _cell_text(header[0]) == "○ box" and "#ff9e64" in _cell_styles(header[0])
    assert _cell_text(header[1]) == "offline"
    calm = _routine_app(sessions=[], since=app.time.time())  # just scheduled
    assert "blink" not in _cell_styles(calm._routine_row(calm._routines[0], 0)[2])
    assert _cell_text(calm._host_header_row("box")[1]) == "online"
    me = _cell_text(calm._host_header_row("me")[0]), calm._host_header_row("me")[1]
    assert me[0] == "● me" and _cell_text(me[1]) == "local"  # this machine


def test_probe_marks_a_run_joined_then_done():
    a = _routine_app(sessions=[])
    a._save_state = lambda: None
    a._rstate["lit"].update(last=100.0, opened=False, done=None)
    joined = {**_live("routine-lit"), "attached": True}
    a._track_routine_runs(("box", "u"), {"sessions": [joined]}, wall=200.0)
    assert a._rstate["lit"]["opened"] is True
    # the session went away after the run started: that run is done
    a._track_routine_runs(("box", "u"), {"sessions": []}, wall=300.0)
    assert a._rstate["lit"]["done"] == 300.0
    # a probe from before the run started proves nothing
    a._rstate["lit"].update(last=500.0, done=None)
    a._track_routine_runs(("box", "u"), {"sessions": []}, wall=400.0)
    assert a._rstate["lit"]["done"] is None


def test_mark_done_closes_the_session_and_records_it():
    a = _routine_app(sessions=[{**_live("routine-lit"), "agent": True}])
    a._save_state = lambda: None
    a._rstate["lit"].update(last=100.0)
    a._cur_routine = lambda: a._routines[0]
    killed, screens = [], []
    a._act = lambda *args: killed.append(args)
    a.push_screen = lambda screen, cb: screens.append(cb)
    a.action_routine_done()
    screens[0](True)  # confirm
    assert killed == [("kill", "box", "u", "routine-lit")]
    assert a._rstate["lit"]["done"]


def test_badge_counts_pending_outside_the_routines_view():
    asking = {**_live("routine-lit"), "agent": True, "state": "waiting"}
    a = _routine_app(sessions=[asking], since=app.time.time())  # one open run asking
    wrap = SimpleNamespace(border_subtitle="")
    a.query_one = lambda sel, *_: wrap
    a._status_note = "autostart: on"
    a._refresh_badge()
    assert "routines: 1 to answer (v)" in wrap.border_subtitle
    assert "blink" in wrap.border_subtitle  # Claude is stuck on a question
    assert wrap.border_subtitle.endswith("autostart: on")
    a._panel = "routines"
    a._refresh_badge()
    assert wrap.border_subtitle == "autostart: on"


def _ticked(a):
    a._table = object()  # mounted enough for the tick
    a._modal_open = lambda: False
    a._request_render = lambda: None
    a._registry_mtime = lambda: a._routines_mtime
    started = []
    a._launch = lambda r, login, open_after: started.append((r["name"], login))
    a._tick_routines()
    return started


def test_tick_starts_only_due_routines_on_a_live_computer_without_a_session():
    assert _ticked(_routine_app(sessions=[])) == [("lit", "u")]
    assert _ticked(_routine_app(reachable=False)) == []
    assert _ticked(_routine_app(sessions=[], stale=True)) == []  # snapshot only
    assert _ticked(_routine_app(sessions=[_live("routine-lit")])) == []  # one at a time
    assert _ticked(_routine_app(sessions=[], since=app.time.time())) == []  # not due
    a = _routine_app(sessions=[])
    a._launching.add("lit")  # already being started
    assert _ticked(a) == []


def test_failed_start_backs_off_and_warns_once():
    a = _routine_app(sessions=[])
    toasts = []
    a.notify = lambda msg, **kw: toasts.append(msg)
    a._request_render = lambda: None
    r = a._routines[0]
    a._launched(r, "u", "__FAIL__ couldn't write the prompt file (disk full?)\n", False)
    assert _status(a) == "couldn't start"
    assert _ticked(a) == []  # no retry on the next probe
    a._launched(r, "u", "__FAIL__ couldn't write the prompt file (disk full?)\n", False)
    assert len(toasts) == 1 and "disk full" in toasts[0]
    a._failed["lit"] = (app.time.monotonic() - hostmod.ROUTINE_RETRY - 1, "x")
    assert _ticked(a) == [("lit", "u")]  # retried once the backoff has passed


def test_old_python_gets_a_plain_message_not_a_traceback():
    from tuimux import cli

    cli._require_python((3, 11, 0))  # new enough: no-op
    try:
        cli._require_python((3, 10, 14))
    except SystemExit as e:
        assert "needs Python 3.11 or newer" in str(e) and "3.10" in str(e)
    else:
        raise AssertionError("3.10 should exit with a message")


def test_v_cycles_the_bottom_panel_and_remembers_it():
    a = app.Tuimux()
    a._preview = SimpleNamespace(display=True)
    wrap = SimpleNamespace(display=False)
    a.query_one = lambda sel, *_: wrap
    focused = []
    a._table = SimpleNamespace(focus=lambda: focused.append("sessions"))
    a._rtable = SimpleNamespace(focus=lambda: focused.append("routines"))
    a._sync_routine_detail = lambda: None
    a._sync_preview_target = lambda: None
    saved = []
    orig = preview.save_snapshot
    preview.save_snapshot = lambda path, hosts, snap, panel: saved.append(panel)
    try:
        seen = []
        for _ in range(3):
            a.action_panel()
            seen.append((a._panel, a._preview.display, wrap.display, focused[-1]))
    finally:
        preview.save_snapshot = orig
    assert seen == [
        ("routines", False, True, "routines"),  # routines: cursor goes into it
        ("none", False, False, "sessions"),  # none: sessions get the full height
        ("preview", True, False, "sessions"),
    ]
    assert saved == ["routines", "none", "preview"]
    assert a._preview_on  # captures run only while the preview is shown


def test_routine_detail_card():
    r = _routine(folder="~/repo", enabled=False, prompt="/lit\nmore")
    entry = routines.new_entry(0)
    first, second = routine_cells._routine_detail(r, entry, now=1000).plain.split("\n")
    assert first == "Daily · 09:00  ·  ~/repo  ·  /lit  ↵  more  ·  off"
    assert second == "never run"
    day = datetime.fromtimestamp(0).strftime("%-d %b")
    routines.add_run(entry, 0, failed=True)
    routines.add_run(entry, 0)
    entry["runs"][-1].update(done=1500.0, outcome="12 new papers")
    second = routine_cells._routine_detail(r, entry, now=9000).plain.split("\n")[1]
    assert second == f"last outcome: 12 new papers  ·  took 25m  ·  earlier: ✕ {day}"
    failed = routine_cells._routine_detail(r, entry, "disk full").plain.split("\n")[1]
    assert failed.startswith("couldn't start: disk full")


def test_short_schedule_phrases():
    cases = {
        "weekly mon 09:00": "Mon 09:00",
        "weekly mon,thu 9:00": "Mon,Thu 09:00",
        "daily 08:00": "daily 08:00",
        "weekdays 07:30": "weekdays 07:30",
        "monthly 1 09:00": "monthly 1 09:00",
        "every  6h": "every 6h",
        "nonsense": "nonsense",
    }
    for phrase, short in cases.items():
        assert routines.short(phrase) == short


def test_routines_are_grouped_by_computer_in_tailnet_order():
    rs = [
        _routine(name="a", host="me"),
        _routine(name="b", host="gone"),
        _routine(name="c", host="box"),
        _routine(name="d", host="me"),
    ]
    idle = ("idle", False, "online", "", "compute", "o", "", True, "", "u", True)
    phone = ("phone", False, "online", "", "consumer", "o", "", False, "", "", False)
    groups = routine_cells._routine_groups(rs, [_BOX, idle, _ME, phone])
    assert [(h, [r["name"] for r in g]) for h, g in groups] == [
        ("box", ["c"]),
        ("idle", []),  # no routines yet: still listed, to add one with n
        ("me", ["a", "d"]),
        ("gone", ["b"]),  # not in the tailnet: last; phones never listed
    ]


def test_cursor_on_a_header_row_selects_no_routine():
    a = _routine_app()
    a._rmeta = [("host", "box"), ("routine", "lit")]
    a._rtable = SimpleNamespace(cursor_row=0)
    assert a._cur_routine() is None
    a._rtable.cursor_row = 1
    assert a._cur_routine()["name"] == "lit"
    meta = [("host", "box"), ("routine", "lit")]
    assert routine_cells._keep_cursor([], meta, 0) == 1  # lands on the first routine
    assert (
        routine_cells._keep_cursor(meta, [("host", "me")] + meta, 1) == 2
    )  # follows it


def test_routines_panel_summary():
    assert routine_cells._routine_summary(0, {}) == ""
    assert routine_cells._routine_summary(1, {}) == "1 routine"
    note = routine_cells._routine_summary(8, {"waiting": 1, "unopened": 2})
    assert note.startswith("8 routines:") and "1 waiting  ·  2 unopened" in note


def test_routine_on_a_computer_tailscale_reports_offline_is_offline_not_checking():
    a = _routine_app()  # no probe result for "box"
    a._hosts = [
        _ME,
        ("box", False, "offline", "2h ago", "compute", "o", "", False, "", "u", True),
    ]
    assert _status(a) == "missed · computer off"
    assert a._host_state("box") == "offline"
    a._hosts = [_ME]  # not in the tailnet at all
    assert _status(a) == "missed · computer off"
    a._hosts = []  # before discovery: still checking
    assert _status(a) == "due · checking…"
    assert a._host_state("box") == "checking…"


def test_ask_done_hands_claude_the_finish_instruction_separately():
    def script(ask):
        return subprocess.run(
            [
                "bash",
                hostmod.ENGINE,
                "__remote",
                "launch",
                "routine-t",
                "~",
                "t",
                "h",
                "u",
                ask,
            ],
            input="/literature-digest",
            capture_output=True,
            text=True,
        ).stdout

    asking = script("1")
    # the instruction goes in through --append-system-prompt, the prompt untouched
    typed = next(ln for ln in asking.splitlines() if " -l " in ln)
    assert "claude --append-system-prompt" in typed and "t.prompt" in typed
    assert '"Done with t?"' in asking
    assert "tmux kill-session -t '=routine-t'" in asking
    plain = script("0")
    assert "--append-system-prompt" not in plain and "Done with" not in plain


def test_unattended_routine_runs_claude_in_print_mode_and_stays_open():
    out = subprocess.run(
        ["bash", hostmod.ENGINE, "__remote", "launch", "routine-t", "~", "t", "h", "u"]
        + ["1", "1", "Read,Bash(gh *)"],
        input="/literature-digest",
        capture_output=True,
        text=True,
    ).stdout
    typed = next(ln for ln in out.splitlines() if " -l " in ln)
    # the session stays when the run ends, so it can be opened at any time
    assert typed.rstrip().endswith("t.run.sh\"'") and "exit" not in typed
    assert "This session stays open" in out
    # the last run's session, finished, makes way; a working one never does
    first = out.splitlines()[0]
    assert 't.exit" ] && tmux kill-session' in first
    assert "claude -p" in out and "--permission-mode dontAsk" in out
    assert "--allowedTools 'Read,Bash(gh *)'" in out
    assert "Never ask the user anything" in out
    assert "Done with" not in out  # unattended never asks "done?"
    # the exit file is written last: it is what says the run has ended
    assert out.index('> "$d/t.exit"') > out.index("claude -p")
    assert "caffeinate -i" in out  # a Mac stays awake while claude works


def test_outcome_read_carries_an_unattended_runs_exit_code():
    assert routine_cells._parse_outcome("__EXIT__ 3\n12 new papers\n") == (
        "12 new papers",
        3,
    )
    assert routine_cells._parse_outcome("\n  done fine \n") == ("done fine", None)
    assert routine_cells._parse_outcome("") == ("", None)


def test_describe_reads_like_people_talk():
    cases = {
        "weekly mon 08:00": "Mondays · 08:00",
        "weekly mon,thu 08:00": "Mon & Thu · 08:00",
        "weekdays 08:30": "Weekdays · 08:30",
        "daily 07:00": "Daily · 07:00",
        "monthly 1 09:00": "Monthly · 1st · 09:00",
        "monthly 22 09:00": "Monthly · 22nd · 09:00",
        "every 6h": "Every 6 hours",
        "every 1d": "Every day",
        "nonsense": "nonsense",
    }
    for phrase, said in cases.items():
        assert routines.describe(phrase) == said


def test_run_history_records_starts_failures_and_caps():
    entry = routines.new_entry(0)
    for i in range(10):
        routines.add_run(entry, float(i))
    assert len(entry["runs"]) == routines.HISTORY  # oldest dropped
    assert entry["runs"][0]["start"] == 2.0
    routines.add_run(entry, 20.0, failed=True)
    assert routines.current_run(entry)["start"] == 9.0  # a failed start isn't a run
    assert entry["runs"][-1]["failed"]


def test_done_run_fetches_and_keeps_its_outcome():
    a = _routine_app(sessions=[])
    a._save_state = lambda: None
    a._request_render = lambda: None
    entry = a._rstate["lit"]
    entry["last"] = 100.0
    routines.add_run(entry, 100.0)
    fetched = []
    a._fetch_outcome = lambda r, login, start: fetched.append(start)
    a._track_routine_runs(("box", "u"), {"sessions": []}, wall=200.0)
    assert entry["runs"][-1]["done"] == 200.0 and fetched == [100.0]
    a._got_outcome("lit", 100.0, "3 flagged")
    assert entry["runs"][-1]["outcome"] == "3 flagged"


def test_engine_outcome_and_claude_check_scripts():
    def engine(*args, inp=""):
        return subprocess.run(
            ["bash", hostmod.ENGINE, *args], input=inp, capture_output=True, text=True
        ).stdout

    launch = engine(
        "__remote", "launch", "routine-t", "~", "t", "h", "u", "1", inp="/x"
    )
    assert 'rm -f "$HOME/.cache/tuimux/routines/t.outcome"' in launch
    assert "t.outcome" in launch.split("TUIMUX_DONE_TEXT")[1]  # claude is told where
    with tempfile.TemporaryDirectory() as d:
        env = {**os.environ, "HOME": d, "PATH": "/usr/bin:/bin"}
        os.makedirs(os.path.join(d, ".cache/tuimux/routines"))
        with open(os.path.join(d, ".cache/tuimux/routines/t.outcome"), "w") as f:
            f.write("12 new papers\n")
        sh = lambda script: subprocess.run(  # noqa: E731
            ["sh", "-c", script], env=env, capture_output=True, text=True
        ).stdout.strip()
        assert sh(engine("__remote", "outcome", "t")) == "12 new papers"
        check = engine("__remote", "claude_check")
        assert sh(check) == "__NONE__"
        os.makedirs(os.path.join(d, ".local/bin"))
        claude = os.path.join(d, ".local/bin/claude")
        with open(claude, "w") as f:
            f.write("#!/bin/sh\n")
        os.chmod(claude, 0o755)
        assert sh(check) == claude


def test_duplicate_opens_a_copy_that_is_off():
    a = _routine_app(sessions=[])
    a._cur_routine = lambda: a._routines[0]
    a._compute_hosts = lambda also="": ["box"]
    screens = []
    a.push_screen = lambda screen, cb: screens.append(screen)
    a.action_routine_copy()
    form = screens[0]
    assert form.routine["name"] == "lit-copy" and form.routine["enabled"] is False


def test_next_run_shows_the_date():
    assert fmt._when(datetime(2026, 2, 13, 8, 0)) == "Fri 13 Feb 08:00"
    assert fmt._when(datetime(2026, 2, 10, 9, 40)) == "Tue 10 Feb 09:40"


def test_routines_columns_line_up_with_the_sessions_columns():
    def starts(columns):
        out, x = [], 0
        for _, _, w in columns:
            out.append(x)
            x += w + 2  # each cell has 1 column of padding on both sides
        return out

    for width in (70, 90, 110, 130, 160, 200):
        sessions = theme.fit_columns(width)
        routines = theme.routine_columns(sessions)
        assert set(starts(routines)) <= set(starts(sessions))
        keys = [key for key, _, _ in routines]
        # what a routine is, how it is doing and when it runs next always show
        assert {"name", "status", "next"} <= set(keys)


def test_columns_fit_the_window_and_go_in_a_set_order():
    def keys(width, **kw):
        return [key for key, _, _ in theme.fit_columns(width, **kw)]

    every = [key for key, _, _, _ in theme.SESSION_COLUMNS]
    for width in range(62, 240, 7):
        for who in (True, False):
            cols = theme.fit_columns(width, owner=who, user=who)
            assert sum(w + 2 for _, _, w in cols) <= width  # never wider
            assert [k for k, _, _ in cols][:2] == ["name", "state"]
    assert keys(200) == every  # room for everything
    # the same owner and user on every row: those two columns say nothing
    assert "owner" not in keys(200, owner=False, user=False)
    # narrower: SSH USER and OWNER go first, CPU · RAM · GPU last
    assert keys(150) == [k for k in every if k != "user"]
    assert keys(122) == ["name", "state", "folder", "tabs", "open", "capacity"]
    assert keys(110) == ["name", "state", "folder", "open", "capacity"]
    assert keys(85) == ["name", "state", "folder", "capacity"]
    assert keys(70) == ["name", "state", "folder"]
    # spare room goes to FOLDER and NAME, never past the window
    wide = dict((k, w) for k, _, w in theme.fit_columns(230))
    assert wide["folder"] > theme.SESSION_WIDTHS["folder"]


def test_layout_hides_columns_that_say_one_thing():
    from tuimux import layout

    owner = theme._COLS.index("owner")

    def row(who):
        cells = [()] * len(theme._COLS)
        cells[owner] = ((who, "dim"),) if who else ()
        return (tuple(cells), {})

    assert not layout._varies([row("me@"), row(""), row("me@")], owner)
    assert layout._varies([row("me@"), row("arnau@")], owner)


def test_computer_menu_and_relay_marker():
    from tuimux import session_actions

    up = session_actions._machine_options({"action": "machine", "awake": False})
    assert [act for _, act in up] == ["browse", "new", "awake", "login", "console"]
    assert "keep it awake" in up[2][0]
    kept = session_actions._machine_options({"action": "machine", "awake": True})
    assert "sleep" in kept[2][0]
    # a computer you can't use: only what could fix that
    down = session_actions._machine_options({"action": "none"})
    assert [act for _, act in down] == ["login", "console"]

    base = {"reachable": True, "busy": False, "notmux": False, "awake": False}
    hosts = [
        (
            "far",
            False,
            "online",
            "",
            "compute",
            "me",
            "",
            True,
            "#abc",
            "u",
            True,
            "par",
        ),
        ("near", False, "online", "", "compute", "me", "", True, "#abc", "u", True, ""),
    ]
    results = {name: {**base, "sessions": []} for name in ("far", "near")}
    rows = _view_for(hosts, results)
    state = {
        m["host"]: c[theme._COLS.index("state")]
        for c, m in rows
        if m["action"] == "machine"
    }
    assert _cell_text(state["far"]) == "online · relay"
    assert theme.AMBER in _cell_styles(state["far"])  # a slow link: worth a look
    assert _cell_text(state["near"]) == "online"


def test_engine_reports_the_relay_of_a_host():
    rows = [
        ln.split("\t") for ln in _engine_eval("hosts_data", scope="org").splitlines()
    ]
    assert all(len(r) == 12 for r in rows)
    assert {r[0]: r[11] for r in rows}["mybox"] == ""


def test_footer_is_short_and_help_lists_every_key():
    from tuimux import keys

    shown = [b for b in app.Tuimux.BINDINGS if b.show]
    assert len(shown) <= 7  # plus the table's own "enter"
    bound = [b.key for b in app.Tuimux.BINDINGS]
    assert len(bound) == len(set(bound))  # no key bound twice
    listed = " ".join(key for _, rows in keys.DASHBOARD for key, _ in rows).split()
    for key in (
        "enter",
        "space",
        "tab",
        "n",
        "d",
        "x",
        "b",
        "o",
        "/",
        "j",
        "v",
        "r",
        "?",
        "q",
    ):
        assert key in listed
    # what moved into the menus is no longer a key
    assert not {"w", "f", "a", "u", "c", "m"} & set(bound)
    # the tables move the keyboard between them, and say so in the footer
    from tuimux import screens

    for table in (screens.SessionTable, screens.RoutineTable):
        assert any(b.key == "tab" and b.show for b in table.BINDINGS)
    # everything in a frame starts on one column: its padding plus a cell's
    assert "padding: 1 1 0 1;" in theme.APP_CSS


def test_failed_unattended_run_is_kept_and_shown():
    a = _routine_app(sessions=[])
    a._save_state = lambda: None
    a._request_render = lambda: None
    a._routines[0]["mode"] = "unattended"
    entry = a._rstate["lit"] = routines.new_entry(0)
    routines.add_run(entry, 100.0)
    entry["runs"][-1]["done"] = 200.0
    a._got_outcome("lit", 100.0, "couldn't reach the API", 1)
    assert entry["runs"][-1]["exit"] == 1
    card = routine_cells._routine_detail(a._routines[0], entry, now=300).plain.split(
        "\n"
    )
    assert "unattended" in card[0]
    assert card[1].startswith("failed (exit 1): couldn't reach the API")
    assert "routines/lit.log" in card[1]


def test_unattended_launch_replaces_a_finished_session_only():
    with tempfile.TemporaryDirectory() as d:
        log, stub = os.path.join(d, "log"), os.path.join(d, "tmux")
        with open(stub, "w") as f:  # a tmux where the session always exists
            f.write('#!/bin/sh\necho "$*" >> "$TMUX_LOG"\n[ "$1" = has-session ]\n')
        os.chmod(stub, 0o755)
        script = subprocess.run(
            ["bash", hostmod.ENGINE, "__remote", "launch", "routine-t", "~", "t"]
            + ["h", "u", "0", "1", ""],
            input="hello",
            capture_output=True,
            text=True,
        ).stdout
        env = {**os.environ, "HOME": d, "TMUX_LOG": log}
        env["PATH"] = d + os.pathsep + env["PATH"]

        def launch():
            open(log, "w").close()
            out = subprocess.run(
                ["sh", "-c", script], capture_output=True, text=True, env=env
            ).stdout
            return out, open(log).read()

        out, calls = launch()  # still working: no exit file
        assert "__EXISTS__" in out and "kill-session" not in calls
        os.makedirs(os.path.join(d, ".cache/tuimux/routines"))
        open(os.path.join(d, ".cache/tuimux/routines/t.exit"), "w").write("0\n")
        out, calls = launch()  # finished: its session is closed first
        assert "kill-session -t =routine-t" in calls


def _engine_text(call):
    """What a shell `call` prints with the engine sourced."""
    return subprocess.run(
        ["bash", "-c", f"source {hostmod.ENGINE} __login >/dev/null 2>&1; {call}"],
        capture_output=True,
        text=True,
        env={**os.environ, "TUIMUX_CONFIG": "/dev/null"},
    ).stdout


def test_unattended_run_shows_activity_and_fails_on_refused_tools():
    script = _engine_text("unattended_run t '' auto")
    assert "--permission-mode auto" in script
    listed = _engine_text("unattended_run t Read list")
    assert "--permission-mode dontAsk --allowedTools 'Read'" in listed
    show = _engine_text('printf "%s\\n" "$SHOW_ACTIVITY"')
    compile(show, "show.py", "exec")  # it is Python that parses
    said = {"type": "text", "text": "Reading the inbox."}
    called = {"type": "tool_use", "name": "Bash", "input": {"command": "gh  pr list"}}
    answer = {"type": "text", "text": "3 emails triaged"}
    events = [
        {"type": "system", "subtype": "init"},
        {"type": "assistant", "message": {"content": [said, called]}},
        {"type": "user", "message": {"content": [{"type": "tool_result"}]}},
        {"type": "assistant", "message": {"content": [answer]}},
    ]
    with tempfile.TemporaryDirectory() as d:
        cache = os.path.join(d, ".cache/tuimux/routines")
        os.makedirs(cache)
        for name, text in (("t.prompt", "hello"), ("show.py", show)):
            open(os.path.join(cache, name), "w").write(text)
        stubs = {
            "curl": "exit 0",
            # like the real one, it prints events only when asked to stream
            "claude": 'case "$*" in *stream-json*) cat "$HOME/stream" ;; '
            '*) echo "3 emails triaged" ;; esac',
            "python3": f'exec {sys.executable} "$@"',
        }
        for name, body in stubs.items():
            path = os.path.join(d, name)
            open(path, "w").write("#!/bin/sh\n" + body + "\n")
            os.chmod(path, 0o755)

        def run(denials, formatter=True):
            end = {"type": "result", "result": "3 emails triaged"}
            end["permission_denials"] = denials
            with open(os.path.join(d, "stream"), "w") as f:
                f.write("".join(json.dumps(e) + "\n" for e in [*events, end]))
            if not formatter:  # as on a computer where it can't be used
                os.remove(os.path.join(cache, "show.py"))
            path = f"{d}:/usr/bin:/bin"
            out = subprocess.run(
                ["/bin/sh", "-c", script],
                capture_output=True,
                text=True,
                env={"HOME": d, "PATH": path},
            ).stdout
            exit_code = open(os.path.join(cache, "t.exit")).read().strip()
            return out, exit_code, open(os.path.join(cache, "t.outcome")).read().strip()

        out, code, outcome = run([])
        # each step as it happens, the answer once, and a clean end
        assert "Reading the inbox." in out and "  · Bash: gh pr list" in out
        assert out.count("3 emails triaged") == 1
        assert (code, outcome) == ("0", "3 emails triaged")
        assert not os.path.exists(os.path.join(cache, "t.denied"))
        refused = [{"tool_name": n} for n in ("Write", "Bash", "Write")]
        out, code, outcome = run(refused)
        assert code == str(routine_cells.REFUSED_EXIT)
        assert outcome == "Tools refused: Bash, Write x2"
        assert "counts as failed" in out
        out, code, outcome = run([], formatter=False)  # only the plain answer
        assert "its answer shows when it ends" in out
        assert (code, outcome) == ("0", "3 emails triaged")
    # THIS RUN says why
    assert routine_cells._how(routine_cells.REFUSED_EXIT) == " · tools refused"
    assert routine_cells._how(1) == ""


def test_unattended_run_waits_for_the_network_and_tries_again():
    script = subprocess.run(
        [
            "bash",
            "-c",
            f"source {hostmod.ENGINE} __login >/dev/null 2>&1; unattended_run t ''",
        ],
        capture_output=True,
        text=True,
        env={**os.environ, "TUIMUX_CONFIG": "/dev/null"},
    ).stdout
    with tempfile.TemporaryDirectory() as d:
        cache = os.path.join(d, ".cache/tuimux/routines")
        os.makedirs(cache)
        open(os.path.join(cache, "t.prompt"), "w").write("hello")
        stubs = {
            # the network is there once this stand-in has been asked twice
            "curl": 'echo x >> "$HOME/asked"; [ "$(wc -l < "$HOME/asked")" -ge "${ONLINE_AT:-1}" ]',
            # claude fails for want of network until its FAIL_TIMES-th call
            "claude": 'echo x >> "$HOME/calls"\n'
            'if [ "$(wc -l < "$HOME/calls")" -lt "${FAIL_TIMES:-0}" ]; then\n'
            '  echo "API Error: Can\'t reach the API server (ENOTFOUND)"; exit 1\nfi\n'
            'echo "3 emails triaged"; exit "${LAST_EXIT:-0}"',
        }
        for name, body in stubs.items():
            path = os.path.join(d, name)
            open(path, "w").write("#!/bin/sh\n" + body.replace("\\n", "\n") + "\n")
            os.chmod(path, 0o755)

        def run(**env):
            for f in ("asked", "calls"):
                if os.path.exists(os.path.join(d, f)):
                    os.remove(os.path.join(d, f))
            base = {"HOME": d, "PATH": f"{d}:/usr/bin:/bin", "TUIMUX_NET_EVERY": "0"}
            out = subprocess.run(
                ["sh", "-c", script],
                capture_output=True,
                text=True,
                env={**base, **env},
            ).stdout
            calls = os.path.join(d, "calls")
            n = len(open(calls).readlines()) if os.path.exists(calls) else 0
            return out, open(os.path.join(cache, "t.exit")).read().strip(), n

        out, code, calls = run(ONLINE_AT="3")  # no network at first
        assert "waiting for it" in out and "network is back" in out
        assert (code, calls) == ("0", 1) and "3 emails triaged" in out
        out, code, calls = run(FAIL_TIMES="3")  # drops twice, then holds
        assert (code, calls) == ("0", 3) and "trying again (3 of 3)" in out
        out, code, calls = run(FAIL_TIMES="9")  # never holds: three tries, then failed
        assert (code, calls) == ("1", 3)
        out, code, calls = run(LAST_EXIT="2")  # another kind of failure: no retry
        assert (code, calls) == ("2", 1)
        out, code, calls = run(ONLINE_AT="99", TUIMUX_NET_TRIES="2")  # never online
        assert (code, calls) == ("1", 0) and "gave up" in out
        assert "gave up" in open(os.path.join(cache, "t.outcome")).read()


def test_interactive_routine_waits_for_the_network_before_claude():
    script = subprocess.run(
        [
            "bash",
            "-c",
            f"source {hostmod.ENGINE} __login >/dev/null 2>&1; interactive_wait",
        ],
        capture_output=True,
        text=True,
        env={**os.environ, "TUIMUX_CONFIG": "/dev/null"},
    ).stdout
    with tempfile.TemporaryDirectory() as d:
        # the network is there once this stand-in has been asked ONLINE_AT times
        curl = (
            'echo x >> "$HOME/asked"; [ "$(wc -l < "$HOME/asked")" -ge "$ONLINE_AT" ]'
        )
        open(os.path.join(d, "curl"), "w").write("#!/bin/sh\n" + curl + "\n")
        os.chmod(os.path.join(d, "curl"), 0o755)

        def run(**env):
            asked = os.path.join(d, "asked")
            if os.path.exists(asked):
                os.remove(asked)
            base = {"HOME": d, "PATH": f"{d}:/usr/bin:/bin", "TUIMUX_NET_EVERY": "0"}
            r = subprocess.run(
                ["sh", "-c", script],
                capture_output=True,
                text=True,
                env={**base, **env},
            )
            return r.stdout, r.returncode, len(open(asked).readlines())

        assert run(ONLINE_AT="1") == ("", 0, 1)  # online: nothing said, no delay
        out, code, asked = run(ONLINE_AT="3")  # no network at first
        assert "waiting for it" in out and "network is back" in out
        assert (code, asked) == (0, 3)
        out, code, _ = run(ONLINE_AT="99", TUIMUX_NET_TRIES="2")  # never online
        assert code == 0 and "starting claude anyway" in out
    # the launch writes that script and types it before claude; an unattended
    # run has its own wait and types only its run script
    launch = ["bash", hostmod.ENGINE, "__remote", "launch", "routine-t", "~", "t"]
    launch += ["h", "u"]
    out = subprocess.run(
        launch + ["1"], input="/lit", capture_output=True, text=True
    ).stdout
    typed = next(ln for ln in out.splitlines() if " -l " in ln)
    assert 't.wait.sh"; claude --append-system-prompt' in typed
    assert out.index("TUIMUX_WAIT_SCRIPT") < out.index("new -d")
    out = subprocess.run(
        launch + ["1", "1", ""], input="/lit", capture_output=True, text=True
    ).stdout
    assert "wait.sh" not in out


def test_unattended_run_that_ended_shows_done_and_stays_open():
    live = {**_live("routine-lit"), "agent": False, "state": "idle"}
    base = dict(
        sched_ok=True, enabled=True, sess=live, due=False, live=True, probed=True
    )
    now = datetime(2026, 11, 15, 12, 0).timestamp()
    status = lambda **kw: routine_cells._routine_status(  # noqa: E731
        **base, unattended=True, since=now - 3600, now=now, **kw
    )
    assert status()[0].startswith("working")  # no exit code yet
    word, style, todo = status(done_at=now - 60)
    assert word == "done 11:59 ✓ · open" and todo is None  # it never nags
    word, style, todo = status(done_at=now - 60, exit_code=2)
    assert word == "failed 11:59 · open" and theme.RED in style
    # its menu: open it, run it again, or close it
    acts = [a for _, a in routine_cells._routine_options(_routine(), True, True)]
    assert acts[:3] == ["run", "again", "done"]

    # a due routine whose finished session is still open is started again
    a = _routine_app(sessions=[live])
    a._routines[0]["mode"] = "unattended"
    a._table = object()
    a._modal_open = lambda: False
    a._registry_mtime = lambda: a._routines_mtime
    a._request_render = lambda: None
    started = []
    a._launch = lambda r, login, open_after: started.append(r["name"])
    a._rstate["lit"] = {**routines.new_entry(0), "last": 10.0, "done": None}
    a._tick_routines()
    assert started == []  # still working: left alone
    a._rstate["lit"]["done"] = 20.0
    a._tick_routines()
    assert started == ["lit"]


def test_routines_list_the_same_computers_as_the_sessions():
    mine = ("mine", False, "offline", "2h ago", "compute", "me", "", False, "", "u")
    theirs = ("theirs", False, "online", "", "compute", "arnau", "", True, "", "u")
    shared = ("shared", False, "online", "", "compute", "arnau", "", True, "", "u")
    me = ("me", True, "online", "", "compute", "me", "", True, "", "u")
    a = app.Tuimux()
    a._hosts = [me, mine, theirs, shared]
    a._results = {("shared", "u"): {"reachable": True, "sessions": []}}
    names = lambda: [h[0] for h in a._visible_hosts()]  # noqa: E731
    # yours (even when off) and what you can use; not a teammate's you can't
    assert names() == ["me", "mine", "shared"]
    a._scope = "org"
    assert names() == ["me", "mine", "theirs", "shared"]
    # a routine on a computer that isn't shown is still listed, last
    a._scope = "mine"
    groups = routine_cells._routine_groups(
        [{**_routine(), "host": "theirs"}], a._visible_hosts()
    )
    assert [h for h, _ in groups] == ["me", "mine", "shared", "theirs"]


# ---- capacity: each computer's CPU, RAM and GPU on its header row ----------
_LINUX_CAPACITY = """CPU|16|5.60
MEM|41984|65536
GPU|NVIDIA A100-SXM4-40GB|80|12288|40960
"""


def _header(rows, host):
    return next(c for c, m in rows if m["host"] == host and m["session"] is None)


def test_capacity_reads_linux_and_mac_records():
    cap = capacity.parse(_LINUX_CAPACITY + "junk\nGPU|broken\n")
    assert (cap["cores"], cap["load"], cap["mem_total"]) == (16, 5.6, 65536)
    assert cap["gpus"] == [
        {
            "name": "NVIDIA A100-SXM4-40GB",
            "util": 80.0,
            "used": 12288.0,
            "total": 40960.0,
        }
    ]
    mac = capacity.parse("CPU|10|7,94\nMEM|10583|16384\nCHIP|Apple M2 Pro\n")
    assert mac["load"] == 7.94 and mac["chip"] == "Apple M2 Pro" and not mac["gpus"]
    assert capacity.parse("") is None and capacity.parse(None) is None


def _capacity_text(records):
    return _cell_text(capacity.cell(capacity.parse(records)))


def test_capacity_cell_says_how_big_and_how_busy_a_computer_is():
    assert _capacity_text(_LINUX_CAPACITY) == "16c 35% · 64G 64% · A100 80%"
    mac = "CPU|10|7.94\nMEM|10583|16384\nCHIP|Apple M2 Pro\n"
    assert _capacity_text(mac) == "10c 79% · 16G 65% · M2 Pro"
    # an Intel Mac names no GPU; a Linux box without nvidia-smi has none either
    assert _capacity_text("CPU|8|1\nCHIP|Intel(R) Core(TM) i7\n") == "8c 12%"
    # a card whose memory is taken is busy, even while it computes nothing
    assert _capacity_text("GPU|Tesla T4|0|14000|15360\n") == "T4 91%"
    # several cards: how many, and how many nobody is using
    many = "GPU|NVIDIA RTX A6000|0|300|49140\nGPU|NVIDIA RTX A6000|97|40000|49140\n"
    assert _capacity_text(many) == "2×A6000 1 free"
    assert _capacity_text(many + "GPU|Tesla T4|0|0|15360\n") == "3 gpus 2 free"
    assert capacity.cell(None) == ()


def test_capacity_cell_drops_the_gpu_model_to_fit_its_column():
    width = theme.SESSION_WIDTHS["capacity"]
    big = "CPU|128|128\nMEM|500000|524288\n"
    cards = "GPU|NVIDIA RTX A6000|0|0|49140\n" * 8
    assert _capacity_text(big + cards) == "128c 100% · 512G 95% · 8/8 free"
    one = "GPU|NVIDIA GeForce RTX 3090 Ti|100|24000|24564\n"
    assert _capacity_text(big + one) == "128c 100% · 512G 95% · gpu 100%"
    # the usual cases keep it
    usual = "CPU|64|59\nMEM|31000|524288\n" + cards[: len(cards) // 2]
    assert _capacity_text(usual) == "64c 92% · 512G 6% · 4×A6000 4 free"
    assert len(_capacity_text(usual)) <= width
    # a narrow window's column: the GPU goes, the rest stays whole
    narrow = capacity.cell(capacity.parse(usual), 18)
    assert _cell_text(narrow) == "64c 92% · 512G 6%"


def test_capacity_parts_turn_amber_one_by_one():
    amber = lambda records: [  # noqa: E731
        text
        for text, style in capacity.cell(capacity.parse(records))
        if theme.AMBER in style
    ]
    assert amber(_LINUX_CAPACITY) == []
    full_ram = "CPU|16|2\nMEM|60000|65536\nGPU|NVIDIA A100|10|9000|40960\n"
    assert amber(full_ram) == ["64G 92%"]
    assert amber("CPU|16|15\nGPU|NVIDIA A100|10|39000|40960\n") == [
        "16c 94%",
        "A100 95%",
    ]
    busy = "GPU|NVIDIA A100|50|9000|40960\nGPU|NVIDIA A100|0|9000|40960\n"
    assert amber(busy) == ["2×A100 0 free"]  # no card is free


def test_capacity_has_its_own_column_on_a_reachable_header():
    a = _app_with([_live("s")])
    a._capacity = {"box": capacity.parse(_LINUX_CAPACITY)}
    col = theme._COLS.index("capacity")
    hdr = _header(a._view(), "box")
    assert _cell_text(hdr[col]) == "16c 35% · 64G 64% · A100 80%"
    # the columns named for something else stay blank on the header
    assert [_cell_text(hdr[theme._COLS.index(c)]) for c in ("folder", "tabs")] == [
        ""
    ] * 2
    assert _cell_text(hdr[_OPEN_IN]) == ""
    # a session row says nothing about the computer
    assert _cell_text(_row_named(a._view(), "s")[col]) == ""
    # remembered from the last launch and not re-probed yet: nothing to show
    a._results[("box", "u")]["stale"] = True
    assert _cell_text(_header(a._view(), "box")[col]) == ""


def test_capacity_is_read_on_its_own_slower_cadence():
    a = _app_with([])
    a._probe_one = lambda h, key: None
    a._render = lambda: None
    a._scan_windows = lambda: None
    read = []
    a._capacity_one = lambda host, login: read.append((host, login))
    a._kick([_BOX])
    a._probing.clear()
    a._kick([_BOX])  # a read is in flight: not started twice
    assert read == [("box", "u")]
    asked = []
    a._request_render = lambda: None
    orig = capacity.host_read
    capacity.host_read = lambda *x: asked.append(x) or _LINUX_CAPACITY
    try:
        a._got_capacity("box", capacity.fetch("box", "u"))
    finally:
        capacity.host_read = orig
    assert asked == [("capacity", "box", "u")] and a._capacity["box"]["cores"] == 16
    a._probing.clear()
    a._kick([_BOX])  # landed, but CAPACITY_EVERY hasn't passed
    assert read == [("box", "u")]
    a._last_capacity["box"] -= capacity.CAPACITY_EVERY + 1
    a._probing.clear()
    a._kick([_BOX])
    assert len(read) == 2
    # the computer drops off: its old figures go with it
    a._results[("box", "u")] = {"reachable": False, "busy": False}
    a._kick([_BOX])
    assert "box" not in a._capacity


def _filtered(query):
    """The NAME cells of a two-machine fleet, narrowed by the `/` filter."""
    base = {"reachable": True, "busy": False, "notmux": False, "awake": False}
    hosts = [
        ("alpha", True, "online", "", "compute"),
        ("beta", False, "online", "", "compute"),
    ]
    results = {
        "alpha": {**base, "sessions": [_session("docs"), _session("fix-bug")]},
        "beta": {**base, "sessions": [_session("fix-ci", dir="~/hub")]},
    }
    a = app.Tuimux()
    a._hosts = hosts
    a._results = _rekey(hosts, results)
    a._filter = query
    return [_cell_text(cells[0]).strip().lstrip("● ") for cells, _ in a._view()]


def test_filter_narrows_sessions_and_keeps_their_machine():
    everything = ["alpha", "docs", "fix-bug", "＋ new session"]
    everything += ["beta", "fix-ci", "＋ new session"]
    assert _filtered("") == everything
    # a session match keeps its machine's header, and nothing else of it
    assert _filtered("docs") == ["alpha", "docs"]
    assert _filtered("fix") == ["alpha", "fix-bug", "beta", "fix-ci"]
    # a machine match keeps all its rows
    assert _filtered("beta") == ["beta", "fix-ci", "＋ new session"]
    # words may be split between the machine and the session; folders count
    assert _filtered("alpha fix") == ["alpha", "fix-bug"]
    assert _filtered("hub") == ["beta", "fix-ci"]
    assert _filtered("nothing-here") == []


def test_next_waiting_wraps_and_reports_none():
    from tuimux.session_filter import next_waiting

    metas = [
        {"state": None},
        {"state": "waiting"},
        {"state": "running"},
        {"state": "waiting"},
    ]
    assert next_waiting(metas, 0) == 1
    assert next_waiting(metas, 1) == 3
    assert next_waiting(metas, 3) == 1  # wraps
    assert next_waiting([{"state": "waiting"}], 0) == 0
    assert next_waiting([{"state": "idle"}], 0) is None
    assert next_waiting([], 0) is None


# ---- the file browser ----
def test_parse_ls_reads_gnu_and_bsd_listings():
    from tuimux import files

    gnu = (
        "__DIR__ /home/u/proj\n"
        "regular file|120|1700000000|./b.txt\n"
        "directory|4096|1700000000|./src\n"
        "regular empty file|0|1700000000|./.env\n"
        "regular file|9|1700000000|./odd |name.png\n"
        "garbage line\n"
    )
    path, entries, error = files._parse_ls(gnu)
    assert (path, error) == ("/home/u/proj", "")
    # folders first, then by name; a "|" or a space in a name survives
    assert [(e["name"], e["dir"], e["size"]) for e in entries] == [
        ("src", True, 4096),
        (".env", False, 0),
        ("b.txt", False, 120),
        ("odd |name.png", False, 9),
    ]
    bsd = "__DIR__ /Users/u\nDirectory|64|1700000000|./Docs\nRegular File|3|1|./a\n"
    assert [e["dir"] for e in files._parse_ls(bsd)[1]] == [True, False]
    assert files._parse_ls("__ERR__ cannot open this folder\n")[2].startswith("cannot")
    assert files._parse_ls(None)[2]  # the computer didn't answer
    assert files.parent("/home/u/proj") == "/home/u"
    assert files.parent("/home") == "/" and files.parent("/") == "/"
    assert [files._size(n) for n in (512, 4300, 13_000_000)] == ["512B", "4.2K", "12M"]


def test_engine_file_scripts_list_read_and_fetch():
    import base64

    def run(kind, path):
        script = subprocess.run(
            ["bash", hostmod.ENGINE, "__remote", kind, path],
            capture_output=True,
            text=True,
        ).stdout
        return subprocess.run(
            ["sh", "-c", script], capture_output=True, text=True
        ).stdout

    from tuimux import files

    with tempfile.TemporaryDirectory() as tmp:
        os.mkdir(os.path.join(tmp, "a dir"))
        with open(os.path.join(tmp, "it's.txt"), "w") as f:
            f.write("hello\n")
        with open(os.path.join(tmp, "raw.bin"), "wb") as f:
            f.write(b"a\x00b")
        path, entries, error = files._parse_ls(run("ls", tmp))
        assert error == "" and os.path.samefile(path, tmp)
        assert [(e["name"], e["dir"]) for e in entries] == [
            ("a dir", True),
            ("it's.txt", False),
            ("raw.bin", False),
        ]
        assert run("head", os.path.join(tmp, "it's.txt")) == "hello\n"
        assert run("head", os.path.join(tmp, "raw.bin")).strip() == "__BIN__"
        assert run("head", os.path.join(tmp, "missing")).startswith("__ERR__")
        assert base64.b64decode(run("b64", os.path.join(tmp, "raw.bin"))) == b"a\x00b"
        assert run("ls", os.path.join(tmp, "missing")).startswith("__ERR__")
    # "~" is the remote home, expanded there and not here
    home = subprocess.run(
        ["bash", hostmod.ENGINE, "__remote", "ls", "~/x y"],
        capture_output=True,
        text=True,
    ).stdout
    assert home.startswith("cd \"$HOME\"/'x y' ")


def _test_png(width, height, pixels, alpha=False):
    """A PNG whose rows use every filter type in turn (pixels: rows of bytes)."""
    import struct
    import zlib

    from tuimux import png

    bpp = 4 if alpha else 3
    raw, prev = bytearray(), bytes(width * bpp)
    for y, row in enumerate(pixels):
        kind = y % 5
        raw.append(kind)
        for i, x in enumerate(row):
            left = row[i - bpp] if i >= bpp else 0
            corner = prev[i - bpp] if i >= bpp else 0
            pred = (
                0,
                left,
                prev[i],
                (left + prev[i]) // 2,
                png._paeth(left, prev[i], corner),
            )[kind]
            raw.append((x - pred) & 255)
        prev = row

    def chunk(kind, data):
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    head = struct.pack(">IIBBBBB", width, height, 8, 6 if alpha else 2, 0, 0, 0)
    return (
        png.PNG_SIG
        + chunk(b"IHDR", head)
        + chunk(b"IDAT", zlib.compress(bytes(raw)))
        + chunk(b"IEND", b"")
    )


def test_png_decoder_undoes_every_filter_and_lays_alpha_over_white():
    import pytest

    from tuimux import images, png

    rows = [
        bytes((x * 7 + y * 13 + c * 5) % 256 for x in range(6) for c in range(3))
        for y in range(10)
    ]
    data = _test_png(6, 10, rows)
    assert png.png_size(data) == (6, 10) and not png.has_alpha(data)
    assert png.decode_png(data) == (6, 10, rows)
    # a transparent pixel shows white, an opaque one its own colour
    rgba = _test_png(2, 1, [bytes((10, 20, 30, 0, 10, 20, 30, 255))], alpha=True)
    assert png.has_alpha(rgba)
    assert png.decode_png(rgba)[2] == [bytes((255, 255, 255, 10, 20, 30))]
    with pytest.raises(ValueError):
        png.decode_png(b"not a png at all")
    whole = (0, 0, 6, 10)
    strips = images.block_strips(png.decode_png(data), whole, 6, 5, 10, left=2)
    assert len(strips) == 5 and all(s.cell_length == 10 for s in strips)
    # each cell half is the average of its area, not one pixel of it
    flat = (3, 2, [bytes((0, 0, 0, 100, 100, 100, 200, 200, 200)), bytes(9)])
    top = [s for s in images.block_strips(flat, (0, 0, 3, 2), 1, 1, 1)[0]][1]
    assert top.style.color.triplet == (100, 100, 100)
    assert top.style.bgcolor.triplet == (0, 0, 0)


def test_pictures_are_sent_in_chunks_and_placed_with_placeholders():
    from tuimux import images

    png = _test_png(
        64, 64, [bytes((x * 3 + y) % 256 for x in range(64 * 3)) for y in range(64)]
    )
    codes = images.transmit(bytes(range(256)) * 40, 0x2A01, 20, 5)
    parts = codes.split("\x1b\\")[:-1]
    assert len(parts) > 1  # more than one chunk
    assert parts[0].startswith("\x1b_Ga=T,U=1,f=100,i=10753,c=20,r=5,q=2,m=1;")
    assert all(p.startswith("\x1b_Gm=1;") for p in parts[1:-1])
    assert parts[-1].startswith("\x1b_Gm=0;")
    assert all(len(p.split(";", 1)[1]) <= images.CHUNK for p in parts)
    # inside tmux every code is wrapped, with its escapes doubled
    wrapped = images.transmit(png, 7, 20, 5, tmux=True)
    assert wrapped.startswith("\x1bPtmux;\x1b\x1b_Ga=T") and wrapped.endswith(
        "\x1b\x1b\\\x1b\\"
    )
    assert images.delete(7) == "\x1b_Ga=d,d=I,i=7,q=2\x1b\\"
    # a line of the picture: one placeholder per cell, the id as its colour
    strip = images.placeholder_strip(0x2A01, 3, 20, 30, left=4)
    assert strip.cell_length == 30
    cells = [s for s in strip if images.PLACEHOLDER in s.text][0]
    assert cells.text.count(images.PLACEHOLDER) == 20
    assert cells.style.color.triplet == (0, 0x2A, 0x01)
    # the box keeps the picture's shape (a cell is twice as tall as wide)
    assert images.fit(640, 400, 64, 30) == (64, 20)
    assert images.fit(400, 1600, 64, 30) == (15, 30)
    assert images.fit(10000, 10000, 999, 999) == (images.MAX_CELLS, 148)
    # with the terminal's real cell size the box is exact, not "about 1:2"
    assert images.fit(1600, 1000, 91, 36, cell=(16, 34)) == (91, 27)
    # a transparent picture gets white cells behind it
    white = [s for s in images.placeholder_strip(7, 0, 2, 2, white=True)][1]
    assert white.style.bgcolor.triplet == (255, 255, 255)


def test_browser_rows_sorting_and_filter():
    from tuimux import file_list, files

    assert file_list._row(file_list.UP).plain == "../"
    folder = {"name": "src", "dir": True, "size": 0, "mtime": 5}
    assert file_list._row(folder).plain.startswith("src/")
    long = {"name": "x" * 60 + ".png", "dir": False, "size": 2048, "mtime": 0}
    row = file_list._row(long).plain
    assert "2.0K" in row and len(row) < 50  # a long name is cut, not wrapped
    assert file_list._is_picture("Fig 1.PNG") and not file_list._is_picture("notes.md")

    def f(name, mtime):
        return {"name": name, "dir": False, "size": 1, "mtime": mtime}

    entries = [
        f("b.png", 30),
        f(".env", 99),
        folder,
        f("A.txt", 10),
        f("fig 2.png", 20),
    ]

    def names(**how):
        return [e["name"] for e in files.arrange(entries, **how)]

    assert names() == ["src", "A.txt", "b.png", "fig 2.png"]  # folders first
    assert names(hidden=True)[1] == ".env"
    assert names(newest=True) == ["src", "b.png", "fig 2.png", "A.txt"]
    assert names(needle="PNG fig") == ["fig 2.png"]  # every word, any case
    assert names(needle="nothing") == []


def test_zoomed_views_stay_on_the_picture():
    from tuimux import file_list, images

    assert images.view_rect(1600, 1000, 1, 0.5, 0.5) == (0, 0, 1600, 1000)
    assert images.view_rect(1600, 1000, 2, 0.5, 0.5) == (400, 250, 800, 500)
    assert images.view_rect(1600, 1000, 4, 0.0, 1.0) == (0, 750, 400, 250)  # clamped
    # arrows move half a view, and stop at the edges
    assert file_list.pan((2, 0.5, 0.5), 1, 0) == (2, 0.75, 0.5)
    assert file_list.pan((2, 0.75, 0.5), 1, -1) == (2, 0.75, 0.25)
    assert file_list.pan((2, 0.25, 0.25), -1, -1) == (2, 0.25, 0.25)
    # zooming in near an edge pulls the centre back onto the picture
    assert file_list.pan((8, 0.99, 0.5), 0, 0) == (8, 0.9375, 0.5)
    # the view sent is never larger than the cells it fills need
    assert images.render(b"data", (10, 10), (0, 0, 10, 10), (50, 50)) == b"data"


def test_downloads_never_overwrite_and_leave_nothing_half_done():
    from tuimux import files

    def engine(*args):
        return subprocess.run(
            ["bash", hostmod.ENGINE, "__download", "me", "", *args],
            capture_output=True,
            env={**os.environ, "TUIMUX_SELF_HOST": "me"},  # this computer: no SSH
        ).returncode

    with tempfile.TemporaryDirectory() as tmp:
        src, dst = os.path.join(tmp, "there"), os.path.join(tmp, "here")
        os.makedirs(os.path.join(src, "a dir", "deep"))
        os.mkdir(dst)
        with open(os.path.join(src, "it's raw.bin"), "wb") as f:
            f.write(bytes(range(256)) * 50)
        with open(os.path.join(src, "a dir", "deep", "x.txt"), "w") as f:
            f.write("x")
        # a name that is free, then taken, then taken by a download in flight
        first = files.unique_path(dst, "it's raw.bin")
        assert os.path.basename(first) == "it's raw.bin"
        assert engine("file", os.path.join(src, "it's raw.bin"), first) == 0
        with open(first, "rb") as f:
            assert f.read() == bytes(range(256)) * 50
        open(os.path.join(dst, "it's raw (1).bin.part"), "w").close()
        assert (
            os.path.basename(files.unique_path(dst, "it's raw.bin"))
            == "it's raw (2).bin"
        )
        # a folder comes whole
        folder = files.unique_path(dst, "a dir")
        assert engine("dir", os.path.join(src, "a dir"), folder) == 0
        assert os.path.isfile(os.path.join(folder, "deep", "x.txt"))
        # a copy that fails leaves no file and no .part behind
        gone = os.path.join(dst, "gone.txt")
        assert engine("file", os.path.join(src, "missing"), gone) != 0
        assert not os.path.exists(gone) and not os.path.exists(gone + ".part")
        assert files.opened_path("box", "/home/u/a.png").endswith("/box/home/u/a.png")


def test_thumb_script_makes_a_small_copy_or_says_it_cannot():
    import base64

    from tuimux import png

    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "big plot.png")
        row = bytes(range(256)) * 3  # 256 pixels of three bytes
        with open(path, "wb") as f:
            f.write(_test_png(256, 200, [row] * 200))

        def script(target, *more):
            return subprocess.run(
                ["bash", hostmod.ENGINE, "__remote", "thumb", target, *more],
                capture_output=True,
                text=True,
            ).stdout

        def run(text, env=None):
            return subprocess.run(
                ["/bin/sh", "-c", text], capture_output=True, text=True, env=env
            ).stdout

        out = run(script(path, "64"))
        if out.startswith("__DIM__"):  # this computer has a tool that resizes
            head, _, body = out.partition("\n")
            assert head.split()[1:] == ["256", "200"]  # the original's size
            assert max(png.png_size(base64.b64decode(body))) == 64
        else:
            assert out.startswith("__NOTHUMB__ tool")
        # a computer with no tool at all says so, and is not asked again
        bare = run(script(path, "64"), env={"PATH": "/nonexistent", "HOME": tmp})
        assert bare.startswith("__NOTHUMB__ tool")
        assert run(script(os.path.join(tmp, "missing.png"))).startswith("__ERR__")
        # nothing is left behind in the temporary folder
        left = run(script(path, "64"), env={**os.environ, "TMPDIR": tmp})
        assert left and sorted(os.listdir(tmp)) == ["big plot.png"]

    class Shell:
        def __init__(self, out):
            self.out = out

        def run(self, script, timeout, progress=None):
            return 0, self.out

    from tuimux import files

    reader = files.Reader("box", "u", False)
    reader._shell = Shell("__DIM__ 3000 2000\naGVsbG8=\n")
    assert reader.thumb("/a.png", 480) == (b"hello", (3000, 2000))
    reader._shell = Shell("__NOTHUMB__ file\n")
    assert reader.thumb("/a.txt", 480) is None and reader.can_thumb
    reader._shell = Shell("__NOTHUMB__ tool\n")
    assert reader.thumb("/a.png", 480) is None and not reader.can_thumb
    assert not files.Reader("me", "u", True).can_thumb  # nothing to save locally


def test_new_session_can_start_in_a_folder():
    out = _engine_dry(
        ["__open", "tab", "macmini", "mduran", "__NEW__", "new", "/data/my runs"],
        {"TUIMUX_TERM": "gnome"},
    )
    assert "__attach macmini mduran __NEW__ new" in out and "/data/my" in out
    with tempfile.TemporaryDirectory() as d:
        log, stub = os.path.join(d, "log"), os.path.join(d, "tmux")
        with open(stub, "w") as f:
            f.write('#!/bin/sh\necho "$*" >> "$TMUX_LOG"\n')
        os.chmod(stub, 0o755)

        def opened(*folder):
            open(log, "w").close()
            subprocess.run(
                [
                    "bash",
                    hostmod.ENGINE,
                    "__attach",
                    "me",
                    "someone",
                    "s",
                    "new",
                    *folder,
                ],
                capture_output=True,
                text=True,
                env={
                    **os.environ,
                    "PATH": d + os.pathsep + os.environ["PATH"],
                    "TMUX_LOG": log,
                    "TUIMUX_SELF_HOST": "me",
                    "HOME": d,
                },
            )
            return open(log).read()

        assert f"-c {d}\n" in opened() + "\n"  # home, as before
        assert "-c /data/my runs" in opened("/data/my runs")
        assert f"-c {d}/work" in opened("~/work")


def test_file_list_dates_kinds_header_and_count():
    from tuimux import file_list, files

    now = datetime(2026, 12, 14, 15, 0).timestamp()

    def at(*when):
        return files._mtime(datetime(*when).timestamp(), now)

    assert at(2026, 12, 14, 9, 5) == "09:05"
    assert at(2026, 12, 13, 23, 59) == "Yesterday"
    assert at(2026, 3, 2, 8, 0) == "2 Mar"
    assert at(2025, 12, 20, 8, 0) == "Dec 2025"
    kinds = [file_list.kind(n) for n in ("a.PNG", "run.py", "x.csv", "LICENSE")]
    assert kinds == ["picture", "code", "data", "other"]
    assert "Name ▾" in file_list.header(False).plain
    assert "Modified ▾" in file_list.header(True).plain
    # the header's columns line up with a row's
    row = file_list._row({"name": "a.py", "dir": False, "size": 5, "mtime": now}, now)
    assert len(row.plain) == len(file_list.header(False).plain)
    assert file_list.count([1, 2, 3], [1]) == "1 item  ·  2 not shown"
    assert file_list.count([1, 2], [1, 2]) == "2 items"
    # formats only another computer can convert count as pictures there
    assert file_list._is_picture("scan.tiff", remote=True)


def test_previews_format_markdown_tables_and_json():
    from rich.markdown import Markdown
    from rich.syntax import Syntax
    from rich.table import Table

    from tuimux import previews

    shown, wraps = previews.build("README.md", "# Title\n\ntext")
    assert isinstance(shown, Markdown) and wraps
    shown, wraps = previews.build("d.csv", "name,value\na,1\nb,2\nc,")
    assert isinstance(shown, Table) and not wraps
    assert [c.header for c in shown.columns] == ["name", "value"]
    assert shown.row_count == 3
    # a file cut mid-row loses that row, not its shape
    cut, _ = previews.build("d.tsv", "a\tb\n1\t2\n3", complete=False)
    assert cut.row_count == 1
    # one column is no table: shown as it is
    assert isinstance(previews.build("d.csv", "just\nlines\n")[0], Syntax)
    shown, _ = previews.build("c.json", '{"a":[1,2]}')
    assert '"a": [\n' in shown.code
    # the start of a longer JSON file can't be parsed: left alone
    assert previews.build("c.json", '{"a":[1,', complete=False)[0].code == '{"a":[1,'
    assert previews.build("empty.txt", " \n")[0].plain == "An empty file."


def test_clipboard_command_and_key_help(monkeypatch):
    from tuimux import browser, keys, transfers

    monkeypatch.setattr(transfers.sys, "platform", "darwin")
    assert transfers.clipboard_command() == ["pbcopy"]
    monkeypatch.setattr(transfers.sys, "platform", "linux")
    monkeypatch.setattr(transfers.shutil, "which", lambda name: None)
    assert transfers.clipboard_command() is None  # the terminal is asked instead
    monkeypatch.setattr(transfers.shutil, "which", lambda name: name == "xclip")
    assert transfers.clipboard_command()[0] == "xclip"
    # the footer stays short, and the help lists what it leaves out
    shown = [b for b in browser.FileBrowser.BINDINGS if b.show]
    assert len(shown) <= 9
    listed = " ".join(key for _, rows in keys.BROWSER for key, _ in rows)
    for key in ("[", "]", "g", "~", "s", ".", "space", "d", "o", "c", "t", "?"):
        assert key in listed.split()
