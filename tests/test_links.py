"""Finding links in a pane, and opening one on this computer."""

import os
import subprocess

from tuimux import hosts as hostmod
from tuimux import links


def _openurl(url, env=None, bash="bash"):
    return subprocess.run(
        [bash, hostmod.ENGINE, "__openurl", url],
        capture_output=True,
        text=True,
        env=env,
    )


def test_find_urls_trims_prose_and_dedupes_newest_first():
    text = (
        "see https://a.org/x, then (https://b.org/wiki/Foo_(bar)).\n"
        "again https://a.org/x\nmail mailto:me@ersilia.io; none: ftp-ish\n"
    )
    assert links.find_urls(text) == [
        "mailto:me@ersilia.io",
        "https://a.org/x",
        "https://b.org/wiki/Foo_(bar)",
    ]
    assert links.find_urls("") == []
    assert links.find_urls("no links, just http:// here") == []


def test_open_url_refuses_non_web_schemes():
    res = _openurl("-a/bin/sh")
    assert res.returncode == 1
    assert "not a web link" in res.stderr


def test_open_url_uses_the_configured_command():
    res = _openurl("https://ersilia.io", dict(os.environ, TUIMUX_OPEN_CMD="echo hi"))
    assert res.stdout.strip() == "hi https://ersilia.io"


def test_open_url_with_no_opener_exits_3_for_a_clipboard_copy():
    bare = dict(os.environ, PATH="/nonexistent", TUIMUX_OPEN_CMD="")
    assert _openurl("https://ersilia.io", bare, "/bin/bash").returncode == 3
