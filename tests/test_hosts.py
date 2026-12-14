"""Talking to computers: probes, persistent SSH shells, settings, the snapshot."""

import contextlib
import os
import subprocess
import tempfile
from types import SimpleNamespace

from helpers import _BOX, _ME, _engine_eval, _live, stub_engine

from tuimux import app, remote
from tuimux import hosts as hostmod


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
        "carl",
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
    with fake_shell((0, "")) as calls, stub_engine(""):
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
        # a row as fetch_hosts builds it (12 fields, the relay last), and one
        # saved before that field existed, which loads with no relay
        relayed = (*_BOX, "fra")
        hostmod.save_snapshot(path, [_ME, relayed], snap, "routines")
        saved, got, panel = hostmod.load_snapshot(path)
        assert saved == [(*_ME, ""), relayed] and panel == "routines"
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
