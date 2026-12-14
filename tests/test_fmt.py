"""Display formatting: ages, folders, session names, the preview's tail."""

from tuimux import app, fmt


def test_abbrev_collapses_home():
    assert fmt._abbrev("/Users/alice/code") == "~/code"
    assert fmt._abbrev("/home/bob/x") == "~/x"
    assert fmt._abbrev("/etc/hosts") == "/etc/hosts"
    assert fmt._abbrev("") == ""


def test_uptime_buckets():
    assert fmt._uptime(None) == ""
    assert fmt._uptime("not-a-number") == ""
    now = int(app.time.time())
    assert fmt._uptime(now - 120).endswith("m")
    assert fmt._uptime(now - 7200).endswith("h")
    assert fmt._uptime(now - 200000).endswith("d")


def test_auto_name():
    # a bare tmux number in a real folder → the folder's basename
    assert fmt._auto_name("0", "~/code/ersilia", False, "zsh") == "ersilia"
    # numeric session running an agent → claude
    assert fmt._auto_name("3", "~", True, "node") == "claude"
    # numeric session running a non-shell command → that command
    assert fmt._auto_name("3", "~", False, "vim") == "vim"
    # an explicitly named session is kept as-is
    assert fmt._auto_name("build", "~", False, "zsh") == "build"


def test_preview_tail_trims_trailing_blanks_and_keeps_newest():
    # A tmux pane pads empty rows below the prompt; the preview drops them so the
    # last real line lands at the bottom, and keeps only the newest `height`.
    raw = "line1\nline2\nline3\nprompt $ \n\n\n"
    assert fmt._preview_tail(raw, 10) == ["line1", "line2", "line3", "prompt $ "]
    assert fmt._preview_tail(raw, 2) == ["line3", "prompt $ "]


def test_preview_tail_empty_capture_is_empty_list():
    assert fmt._preview_tail("", 12) == []
    assert fmt._preview_tail("\n\n  \n", 12) == []
