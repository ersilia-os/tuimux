"""The routines panel: status, menus, the scheduler and its card."""

from datetime import datetime
from types import SimpleNamespace

from helpers import _BOX, _ME, _cell_styles, _cell_text, _live

from tuimux import app, fmt, routine_cells, routine_form, routines, theme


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
    agent = lambda st: {**_live("routine-lit"), "agent": True, "state": st}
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
    agent = lambda st: {**_live("routine-lit"), "agent": True, "state": st}
    now = datetime(2026, 11, 15, 12, 0).timestamp()
    mon = datetime(2026, 11, 9, 9, 0).timestamp()
    base = dict(
        sched_ok=True, enabled=False, sess=None, due=False, live=True, probed=True
    )
    status = lambda **kw: routine_cells._routine_status(**{**base, **kw}, now=now)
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
    # gray while it is off, as in the sessions table: not its own colour
    assert _cell_text(header[0]) == "○ box"
    assert "#ff9e64" not in _cell_styles(header[0])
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
    a._failed["lit"] = (app.time.monotonic() - routines.ROUTINE_RETRY - 1, "x")
    assert _ticked(a) == [("lit", "u")]  # retried once the backoff has passed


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


def test_unattended_run_that_ended_shows_done_and_stays_open():
    live = {**_live("routine-lit"), "agent": False, "state": "idle"}
    base = dict(
        sched_ok=True, enabled=True, sess=live, due=False, live=True, probed=True
    )
    now = datetime(2026, 11, 15, 12, 0).timestamp()
    status = lambda **kw: routine_cells._routine_status(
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
    theirs = ("theirs", False, "online", "", "compute", "carl", "", True, "", "u")
    shared = ("shared", False, "online", "", "compute", "carl", "", True, "", "u")
    me = ("me", True, "online", "", "compute", "me", "", True, "", "u")
    a = app.Tuimux()
    a._hosts = [me, mine, theirs, shared]
    a._results = {("shared", "u"): {"reachable": True, "sessions": []}}
    names = lambda: [h[0] for h in a._visible_hosts()]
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


def test_form_keeps_what_it_does_not_show():
    # login and ask_done are set in routines.toml only: an edit must not lose them
    old = {**_routine(), "login": "dana", "ask_done": False, "enabled": False}
    typed = {"name": "lit", "host": "box", "prompt": "/other"}
    r = routine_form.saved(old, typed)
    assert (r["login"], r["ask_done"], r["enabled"]) == ("dana", False, False)
    assert r["prompt"] == "/other"


def test_each_computer_ends_with_a_new_routine_row():
    a = _routine_app()
    a._hosts = [_BOX]
    rows, meta = a._routine_rows(0)
    assert meta == [("host", "box"), ("routine", "lit"), ("new", "box")]
    assert _cell_text(rows[-1][0]).strip() == "＋ new routine"
    a._rmeta, a._rtable = meta, SimpleNamespace(cursor_row=2)
    assert a._cur_routine() is None  # nothing to run, edit or delete on it


def test_an_offline_computer_is_gray_with_a_hollow_dot_as_in_the_sessions_table():
    a = _routine_app(reachable=False)
    name = a._host_header_row("box")[0]
    assert _cell_text(name).startswith("○ ") and name[1][1] == "dim"
    up = _routine_app(sessions=[])._host_header_row("box")[0]
    assert _cell_text(up).startswith("● ") and "bold" in up[1][1]
