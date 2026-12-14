"""The column grid, the layout and the key help."""

from tuimux import app, keys, layout, screens, theme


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

    owner = theme._COLS.index("owner")

    def row(who):
        cells = [()] * len(theme._COLS)
        cells[owner] = ((who, "dim"),) if who else ()
        return (tuple(cells), {})

    assert not layout._varies([row("me@"), row(""), row("me@")], owner)
    assert layout._varies([row("me@"), row("carl@")], owner)


def test_footer_is_short_and_help_lists_every_key():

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

    for table in (screens.SessionTable, screens.RoutineTable):
        assert any(b.key == "tab" and b.show for b in table.BINDINGS)
    # everything in a frame starts on one column: its padding plus a cell's
    assert "padding: 1 1 0 1;" in theme.APP_CSS
