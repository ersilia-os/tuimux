"""The engine opening terminals: tabs, windows and reconnecting."""

import os
import subprocess
import tempfile

from helpers import _autostart

from tuimux import hosts as hostmod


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
        ["__open", "tab", "macmini", "alma", "main", "attach"],
        {"TUIMUX_TERM": "gnome"},
    )
    assert (
        out.strip()
        == f"[dry-run] gnome-terminal --tab -- bash {hostmod.ENGINE} __attach macmini alma main attach"
    )


def test_linux_gnome_window_carries_identity_and_quotes_spaces():
    out = _engine_dry(
        ["__open", "window", "macmini", "alma", "weird name", "attach"],
        {"TUIMUX_TERM": "gnome", "TUIMUX_SELF_HOST": "mybox"},
    )
    assert "gnome-terminal --window -- env TUIMUX_SELF_HOST=mybox bash" in out
    assert "weird\\ name attach" in out  # the spaced session name stays one token


def test_linux_ptyxis_tab_and_window():
    args = ["macmini", "alma", "main", "attach"]
    tab = _engine_dry(["__open", "tab", *args], {"TUIMUX_TERM": "ptyxis"})
    win = _engine_dry(["__open", "window", *args], {"TUIMUX_TERM": "ptyxis"})
    tail = f"-- bash {hostmod.ENGINE} __attach macmini alma main attach"
    assert tab.strip() == f"[dry-run] ptyxis --tab {tail}"
    assert win.strip() == f"[dry-run] ptyxis --new-window {tail}"


def test_linux_ghostty_opens_a_window_for_tab_and_window():
    # Without the autostart hand-off a "tab" is a window too. The command is one
    # `sh -c` word: Ghostty appends an argument of its own after it.
    for mode in ("tab", "window"):
        out = _engine_dry(
            ["__open", mode, "macmini", "alma", "weird name", "attach"],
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
            "alma",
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
        ["__open", "tab", "macmini", "alma", "main", "attach"],
        {"TUIMUX_TERM_CMD": "kitty -e sh -c {cmd}"},
    )
    assert out.startswith("[dry-run] sh -c ")
    # {cmd} expanded to the engine invocation, wrapped for the user's terminal
    for piece in ("kitty", "__attach", "macmini", "alma", "main"):
        assert piece in out


def test_linux_generic_terminal_window_only():
    out = _engine_dry(
        ["__open", "window", "macmini", "alma", "main", "new"],
        {"TUIMUX_TERM": "generic", "TERMINAL": "alacritty"},
    )
    assert (
        out.strip()
        == f"[dry-run] alacritty -e bash {hostmod.ENGINE} __attach macmini alma main new"
    )


def test_linux_wayland_auto_falls_through_to_new_surface():
    # Wayland blocks jump-to-window, so `auto` can't focus → opens a fresh tab.
    out = _engine_dry(
        ["__open", "auto", "macmini", "alma", "happy-curie", "attach"],
        {"TUIMUX_TERM": "gnome", "XDG_SESSION_TYPE": "wayland"},
    )
    assert "[dry-run] gnome-terminal --tab -- bash" in out
    assert "__attach macmini alma happy-curie attach" in out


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


def test_new_session_can_start_in_a_folder():
    out = _engine_dry(
        ["__open", "tab", "macmini", "alma", "__NEW__", "new", "/data/my runs"],
        {"TUIMUX_TERM": "gnome"},
    )
    assert "__attach macmini alma __NEW__ new" in out and "/data/my" in out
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
