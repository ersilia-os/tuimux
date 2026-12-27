"""Acting on the table: menus, pending actions, the filter, the panel below."""

from types import SimpleNamespace

from helpers import (
    _app_with,
    _cell_styles,
    _cell_text,
    _live,
    _rekey,
    _row_named,
    _session,
    _view_for,
)

from tuimux import app, preview, session_actions, theme
from tuimux.session_filter import next_waiting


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


def test_session_menu_options():
    opts = session_actions._session_options
    assert [i for _, i in opts({"action": "new"})] == ["open", "window", "rename"]
    closed = [i for _, i in opts({"action": "attach", "open": False})]
    assert closed == ["open", "window", "rename", "links", "close"]
    shown = [i for _, i in opts({"action": "attach", "open": True})]
    assert shown == ["open", "window", "rename", "links", "detach", "fit", "close"]


def test_links_opens_a_lone_url_and_offers_several(monkeypatch):
    a = app.Tuimux()
    opened, picked = [], []
    a._open_url = opened.append
    a.call_from_thread = lambda fn, *args, **kw: fn(*args, **kw)
    a._pick_link = lambda session, urls: picked.append(urls)
    a.notify = lambda *args, **kw: None
    reads = iter(["see https://a.org", "https://a.org and https://b.org", "nothing"])
    monkeypatch.setattr(session_actions, "host_read", lambda *args: next(reads))
    find = session_actions.SessionActions._find_links.__wrapped__
    for _ in range(3):
        find(a, "box", "u", "s")
    assert opened == ["https://a.org"]
    assert picked == [["https://b.org", "https://a.org"]]


def test_v_cycles_the_bottom_panel_and_remembers_it(monkeypatch):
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
    monkeypatch.setattr(
        preview, "save_snapshot", lambda path, hosts, snap, panel: saved.append(panel)
    )
    seen = []
    for _ in range(3):
        a.action_panel()
        seen.append((a._panel, a._preview.display, wrap.display, focused[-1]))
    assert seen == [
        ("routines", False, True, "routines"),  # routines: cursor goes into it
        ("none", False, False, "sessions"),  # none: sessions get the full height
        ("preview", True, False, "sessions"),
    ]
    assert saved == ["routines", "none", "preview"]
    assert a._preview_on  # captures run only while the preview is shown


def test_computer_menu_and_relay_marker():

    up = session_actions._machine_options({"action": "machine", "awake": False})
    assert [act for _, act in up] == ["browse", "new", "awake", "login", "console"]
    assert "keep awake" in up[2][0]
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
