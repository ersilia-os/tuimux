"""The engine's view of the tailnet: discovery, logins, colours."""

import colorsys
import os
import re
import subprocess
import tempfile
from pathlib import Path

from helpers import _engine_eval

from tuimux import app, fleet
from tuimux import hosts as hostmod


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
    assert "tailscale up" in fleet.tailscale_note("logged out")
    assert fleet.tailscale_note("ok") == ""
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
    env = {"TUIMUX_LOGINS": "herbert=alma nebula=carol", "USER": "dana"}
    assert _engine_out(["__loginfor", "herbert"], env).strip() == "alma"
    assert _engine_out(["__loginfor", "nebula"], env).strip() == "carol"
    assert _engine_out(["__loginfor", "macmini"], env).strip() == "dana"  # fallback


def test_login_cli_set_list_rm_and_validation():
    with tempfile.TemporaryDirectory() as d:
        cfg = os.path.join(d, "config")
        env = {"TUIMUX_CONFIG": cfg, "USER": "dana"}
        _engine_out(["login", "herbert", "alma"], env)
        _engine_out(["login", "nebula", "alma"], env)
        txt = Path(cfg).read_text()
        assert txt.count("TUIMUX_LOGINS=") == 1  # one line, never duplicated
        assert "herbert=alma" in txt and "nebula=alma" in txt
        # replacing a host rewrites its token in place, still one line
        _engine_out(["login", "herbert", "anna"], env)
        txt = Path(cfg).read_text()
        assert txt.count("TUIMUX_LOGINS=") == 1
        assert "herbert=anna" in txt and "herbert=alma" not in txt
        # list shows the current mappings
        listing = _engine_out(["login"], env)
        assert "herbert" in listing and "anna" in listing
        # --rm drops just that one
        _engine_out(["login", "--rm", "herbert"], env)
        txt = Path(cfg).read_text()
        assert "herbert=" not in txt and "nebula=alma" in txt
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
        "discover_hosts", env={"TUIMUX_LOGINS": "herbert=alma"}, scope="mine"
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
        by["herbert"][5] == "carl"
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
            "hosts_data", env={"TUIMUX_LOGINS": "herbert=alma"}, scope="org"
        ).splitlines()
    ]
    h = {r[0]: r for r in rows2}["herbert"]
    assert h[6] == "alma" and h[7] == "1"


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


def test_login_cli_comma_list_add_and_rm_one_user():
    with tempfile.TemporaryDirectory() as d:
        cfg = os.path.join(d, "config")
        env = {"TUIMUX_CONFIG": cfg, "USER": "dana"}
        # set a two-user list; first is the primary
        _engine_out(["login", "splunk", "alice,bob"], env)
        assert "splunk=alice,bob" in Path(cfg).read_text()
        assert _engine_out(["__loginfor", "splunk"], env).strip() == "alice"
        assert _engine_out(["__loginsfor", "splunk"], env).strip() == "alice,bob"
        # --add appends (and dedups)
        _engine_out(["login", "--add", "splunk", "erin"], env)
        _engine_out(["login", "--add", "splunk", "bob"], env)  # dup → no-op
        assert "splunk=alice,bob,erin" in Path(cfg).read_text()
        # --rm one user keeps the rest; removing the last drops the token entirely
        _engine_out(["login", "--rm", "splunk", "bob"], env)
        assert "splunk=alice,erin" in Path(cfg).read_text()
        _engine_out(["login", "--rm", "splunk", "alice"], env)
        _engine_out(["login", "--rm", "splunk", "erin"], env)
        assert "splunk=" not in Path(cfg).read_text()


def test_login_cli_rejects_duplicate_user_list():
    with tempfile.TemporaryDirectory() as d:
        cfg = os.path.join(d, "config")
        before = Path(cfg).read_text() if os.path.exists(cfg) else ""
        r = subprocess.run(
            ["bash", hostmod.ENGINE, "login", "splunk", "a,a"],
            capture_output=True,
            text=True,
            env={**os.environ, "TUIMUX_CONFIG": cfg, "USER": "dana"},
        )
        assert r.returncode != 0
        assert (Path(cfg).read_text() if os.path.exists(cfg) else "") == before


def test_hosts_data_fans_out_multiple_logins():
    rows = [
        ln.split("\t")
        for ln in _engine_eval(
            "hosts_data",
            env={"TUIMUX_LOGINS": "herbert=alma,bob", "USER": "me"},
            scope="org",
        ).splitlines()
    ]
    herbert = [r for r in rows if r[0] == "herbert"]
    assert len(herbert) == 2  # one row per mapped login
    # login (col 10) + mapping (col 7) + primary (col 11) per row
    assert [r[9] for r in herbert] == ["alma", "bob"]
    assert [r[6] for r in herbert] == ["alma", "bob"]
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


def test_engine_reports_the_relay_of_a_host():
    rows = [
        ln.split("\t") for ln in _engine_eval("hosts_data", scope="org").splitlines()
    ]
    assert all(len(r) == 12 for r in rows)
    assert {r[0]: r[11] for r in rows}["mybox"] == ""
