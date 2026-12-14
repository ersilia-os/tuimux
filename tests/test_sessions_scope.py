"""Which computers the table shows: yours, those you can use, everyone's."""

from helpers import _cell_text, _rekey, _session, _view_for, _view_org

from tuimux import app, theme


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
            "carl",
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
