"""The scripts the engine writes to run a routine on its computer."""

import json
import os
import subprocess
import sys
import tempfile

from tuimux import hosts as hostmod
from tuimux import routine_cells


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


def test_unattended_routine_runs_claude_in_print_mode_and_closes_on_success():
    out = subprocess.run(
        ["bash", hostmod.ENGINE, "__remote", "launch", "routine-t", "~", "t", "h", "u"]
        + ["1", "1", "Read,Bash(gh *)"],
        input="/literature-digest",
        capture_output=True,
        text=True,
    ).stdout
    typed = next(ln for ln in out.splitlines() if " -l " in ln)
    assert typed.rstrip().endswith("t.run.sh\"'") and "exit" not in typed
    # a run that succeeds closes its session, once its exit file is written;
    # a failed one stays open so its error can be read
    kill = out.index("tmux kill-session -t '=routine-t'", out.index('> "$d/t.exit"'))
    assert 'if [ "$code" = 0 ]; then' in out[out.index('> "$d/t.exit"') : kill]
    assert "This session stays open so you can read it" in out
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
        sh = lambda script: subprocess.run(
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
    assert 'start with \\"FAILED: \\"' in script  # Claude is told how to fail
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

        def run(denials, formatter=True, last="3 emails triaged"):
            end = {"type": "result", "result": last}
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
        # Claude says it couldn't do the job: the run fails, and says why
        out, code, outcome = run([], last="**FAILED:** Gmail was not available")
        assert code == str(routine_cells.UNABLE_EXIT)
        assert outcome == "Gmail was not available"
        assert "counts as failed" in out
        out, code, outcome = run([], formatter=False)  # only the plain answer
        assert "its answer shows when it ends" in out
        assert (code, outcome) == ("0", "3 emails triaged")
    # THIS RUN says why
    assert routine_cells._how(routine_cells.REFUSED_EXIT) == " · tools refused"
    assert routine_cells._how(routine_cells.UNABLE_EXIT) == " · couldn't do it"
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
