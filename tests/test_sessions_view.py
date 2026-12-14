"""The sessions table: its view-model, rows and cells."""

from helpers import (
    _OPEN_IN,
    _cell_styles,
    _cell_text,
    _session,
    _view_for,
    _view_org,
    stub_engine,
)

from tuimux import app, config, fmt, theme
from tuimux import hosts as hostmod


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
    # The machine NAME text is bold only when online; STATE word/sessions never.
    assert "bold" in name_style(me, "me")
    assert "bold" not in name_style(off, "off")
    assert "bold" not in name_style(att, "att")
    assert "bold" not in name_style(det, "det")
    assert "bold" not in _cell_styles(me[1])  # STATE word not bold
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
    stale = app.time.monotonic() - config.RECONCILE_TTL - 1
    reconcile = {"rem": (stale, {"build": "resumed", "gone": "lost"})}
    rows = _view_for(hosts, results, reconcile=reconcile)
    # past the TTL: no "resumed" badge, no transient "lost" row
    assert not any("resumed" in _cell_text(c[_OPEN_IN]) for c, _ in rows)
    assert not any(_cell_text(c[0]).strip() == "gone" for c, _ in rows)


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
        ("1", "dana — tuimux — -zsh — 80×24"),  # the dashboard itself
        ("2", "dana — main · zsh — tmux — 80×24"),
        ("3", "dana — build · vim — tmux — 120×40"),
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


def test_session_rows_are_plain_and_only_the_machine_is_coloured():
    base = {"reachable": True, "busy": False, "notmux": False, "awake": False}
    hosts = [("rem", False, "online", "", "compute", "carl", "", True, "#abcdef")]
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
    hosts = [("rem", False, "online", "", "compute", "carl", "", True, "#abcdef")]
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
            "dana",
            "",
            True,
            "#34d8b1",
            "alice",
        ),
        (
            "herbert",
            False,
            "online",
            "",
            "compute",
            "carl",
            "",
            False,
            "#73ccde",
            "alice",
        ),
        (
            "pujarnol",
            False,
            "online",
            "",
            "compute",
            "gemma",
            "alma",
            True,
            "#d573de",
            "alma",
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
    assert owner_of("mybox") == "dana@" and user_of("mybox") == "alice"
    # unmapped foreign (no account): owner shown, SSH USER blank
    assert owner_of("herbert") == "carl@" and user_of("herbert") == ""
    # mapped foreign: owner + the login we connect as, each in its own column
    assert owner_of("pujarnol") == "gemma@" and user_of("pujarnol") == "alma"
    # herbert has no probe result here → shown as "checking…", SSH USER blank
    herbert = cells_of("herbert")
    assert "checking…" in _cell_text(herbert[1])


def test_owner_and_login_cells_split():
    owner_cell = app.Tuimux._owner_cell
    login_cell = app.Tuimux._login_cell
    # OWNER: "handle@" on the primary row (domain dropped whether given a bare
    # handle or a full email); blank on secondary sub-rows / when unknown
    assert owner_cell("dana", True) == (("dana@", "dim"),)
    assert owner_cell("dana@example.org", True) == (("dana@", "dim"),)
    assert owner_cell("dana", False) == ()
    assert owner_cell("", True) == ()
    # tag-owned nodes are not accounts: rendered bare, never "tag:dev@"
    assert owner_cell("tag:dev", True) == (("tag:dev", "dim"),)
    assert owner_cell("tagged-devices", True) == (
        ("tagged-devices", "dim"),
    )  # fallback
    assert owner_cell("tag:dev", False) == ()
    # SSH USER (login, confirmed, mapping): show only when it's a real account —
    # a box we reached (confirmed), or one you've explicitly mapped a login for.
    assert login_cell("alice", True, "") == (("alice", "dim"),)  # reached
    assert login_cell("alice", False, "alice") == (
        ("alice", "dim"),
    )  # explicitly mapped
    assert login_cell("alice", False, "") == ()  # speculative default → hidden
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
    hosts = [("herbert", False, "online", "", "compute", "carl", "", False)]
    rows = _view_org(hosts, {})
    _cells, meta = rows[0]
    assert meta["host"] == "herbert" and meta["action"] == "machine"
    assert meta.get("consumer") is False  # its menu can set the login


def test_view_uses_engine_color_for_machine_header():
    # The dashboard must paint the header with the engine-supplied colour (so it
    # matches the tmux bar), not recompute its own.
    hosts = [("rem", False, "online", "", "compute", "carl", "", True, "#abcdef")]
    base = {"reachable": True, "busy": False, "notmux": False, "awake": False}
    rows = _view_for(hosts, {"rem": {**base, "sessions": []}})
    header = rows[0][0]
    styles = _cell_styles(header[0]) + " " + _cell_styles(header[1])
    assert "#abcdef" in styles


def test_view_secondary_login_is_a_subrow_with_its_own_sessions():
    base = {"reachable": True, "busy": False, "notmux": False, "awake": False}
    # same host, two logins: primary alma + secondary bob (11-col tuples)
    hosts = [
        (
            "herbert",
            False,
            "online",
            "",
            "compute",
            "carl@ersilia.io",
            "alma",
            True,
            "#abcdef",
            "alma",
            True,
        ),
        (
            "herbert",
            False,
            "online",
            "",
            "compute",
            "carl@ersilia.io",
            "bob",
            True,
            "#abcdef",
            "bob",
            False,
        ),
    ]
    a = app.Tuimux()
    a._scope = "org"
    a._hosts = hosts
    a._results = {
        ("herbert", "alma"): {**base, "sessions": [_session("m1")]},
        ("herbert", "bob"): {**base, "sessions": [_session("g1")]},
    }
    rows = a._view()
    metas = [m for _, m in rows]
    # each session row carries the login it belongs to
    m1 = next(m for m in metas if m.get("session") == "m1")
    g1 = next(m for m in metas if m.get("session") == "g1")
    assert m1["login"] == "alma" and g1["login"] == "bob"
    # the secondary header is a sub-row of the machine (not marked primary): it
    # groups under the host in NAME and carries its login in the SSH USER column.
    user_col = theme._COLS.index("user")
    sub = next(
        c for c, m in rows if m.get("action") == "machine" and not m.get("primary")
    )
    assert "herbert" in _cell_text(sub[0])
    assert _cell_text(sub[user_col]) == "bob"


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
