"""The command line: `tuimux` itself and the engine's subcommands."""

import contextlib
import os
import re
import subprocess
import tempfile
from types import SimpleNamespace

from helpers import _autostart

from tuimux import app, cli
from tuimux import hosts as hostmod
from tuimux.cli import tuimux_bin


def test_tuimux_bin_is_absolute_or_name():
    got = tuimux_bin()
    assert got == "tuimux" or (os.path.isabs(got) and got.endswith("tuimux"))


def test_unknown_command_prints_the_usage():
    r = subprocess.run(["bash", hostmod.ENGINE, "nope"], capture_output=True, text=True)
    assert r.returncode == 1
    out = r.stdout + r.stderr
    assert "tuimux attach" in out and "tuimux detach" in out
    assert "(end of usage)" not in out  # the mark that ends the header isn't shown


def test_detach_outside_tmux_is_friendly_noop():
    env = {k: v for k, v in os.environ.items() if k != "TMUX"}
    r = subprocess.run(
        ["bash", hostmod.ENGINE, "detach"], capture_output=True, text=True, env=env
    )
    assert r.returncode == 0  # not an error — just nothing to do
    assert "not inside a tmux session" in (r.stdout + r.stderr).lower()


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
        assert set(st) == {"autostart", "mouse"}
        assert st["autostart"] in ("on", "off") and st["mouse"] in ("on", "off")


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


def test_old_python_gets_a_plain_message_not_a_traceback():

    cli._require_python((3, 11, 0))  # new enough: no-op
    try:
        cli._require_python((3, 10, 14))
    except SystemExit as e:
        assert "needs Python 3.11 or newer" in str(e) and "3.10" in str(e)
    else:
        raise AssertionError("3.10 should exit with a message")
