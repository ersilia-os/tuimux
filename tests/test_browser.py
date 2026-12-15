"""The file browser: listings, previews, downloads and keys."""

import base64
import os
import subprocess
import tempfile
from datetime import datetime

from tuimux import browser, file_list, files, keys, previews, transfers
from tuimux import hosts as hostmod


def test_parse_ls_reads_gnu_and_bsd_listings():

    gnu = (
        "__DIR__ /home/u/proj\n"
        "regular file|120|1700000000|./b.txt\n"
        "directory|4096|1700000000|./src\n"
        "regular empty file|0|1700000000|./.env\n"
        "regular file|9|1700000000|./odd |name.png\n"
        "garbage line\n"
    )
    path, entries, error = files._parse_ls(gnu)
    assert (path, error) == ("/home/u/proj", "")
    # folders first, then by name; a "|" or a space in a name survives
    assert [(e["name"], e["dir"], e["size"]) for e in entries] == [
        ("src", True, 4096),
        (".env", False, 0),
        ("b.txt", False, 120),
        ("odd |name.png", False, 9),
    ]
    bsd = "__DIR__ /Users/u\nDirectory|64|1700000000|./Docs\nRegular File|3|1|./a\n"
    assert [e["dir"] for e in files._parse_ls(bsd)[1]] == [True, False]
    assert files._parse_ls("__ERR__ cannot open this folder\n")[2].startswith("cannot")


def test_a_listing_names_the_home_folder_and_paths_under_it_read_as_tilde():
    out = "__DIR__ /home/u/proj\n__HOME__ /home/u\nregular file|1|1|./a\n"
    assert files._home_in(out) == "/home/u"
    assert [e["name"] for e in files._parse_ls(out)[1]] == ["a"]  # not an entry
    assert files._home_in("__ERR__ cannot open this folder\n") == ""
    assert files.tilde("/home/u/proj", "/home/u") == "~/proj"
    assert files.tilde("/home/u", "/home/u") == "~"
    assert files.tilde("/home/user2/x", "/home/u") == "/home/user2/x"
    assert files.tilde("/srv/x", "") == "/srv/x"  # home not known yet
    assert files._parse_ls(None)[2]  # the computer didn't answer
    assert files.parent("/home/u/proj") == "/home/u"
    assert files.parent("/home") == "/" and files.parent("/") == "/"
    assert [files._size(n) for n in (512, 4300, 13_000_000)] == ["512B", "4.2K", "12M"]


def test_engine_file_scripts_list_read_and_fetch():

    def run(kind, path):
        script = subprocess.run(
            ["bash", hostmod.ENGINE, "__remote", kind, path],
            capture_output=True,
            text=True,
        ).stdout
        return subprocess.run(
            ["sh", "-c", script], capture_output=True, text=True
        ).stdout

    with tempfile.TemporaryDirectory() as tmp:
        os.mkdir(os.path.join(tmp, "a dir"))
        with open(os.path.join(tmp, "it's.txt"), "w") as f:
            f.write("hello\n")
        with open(os.path.join(tmp, "raw.bin"), "wb") as f:
            f.write(b"a\x00b")
        path, entries, error = files._parse_ls(run("ls", tmp))
        assert files._home_in(run("ls", tmp))  # the real script names the home
        assert error == "" and os.path.samefile(path, tmp)
        assert [(e["name"], e["dir"]) for e in entries] == [
            ("a dir", True),
            ("it's.txt", False),
            ("raw.bin", False),
        ]
        assert run("head", os.path.join(tmp, "it's.txt")) == "hello\n"
        assert run("head", os.path.join(tmp, "raw.bin")).strip() == "__BIN__"
        assert run("head", os.path.join(tmp, "missing")).startswith("__ERR__")
        assert base64.b64decode(run("b64", os.path.join(tmp, "raw.bin"))) == b"a\x00b"
        assert run("ls", os.path.join(tmp, "missing")).startswith("__ERR__")
    # "~" is the remote home, expanded there and not here
    home = subprocess.run(
        ["bash", hostmod.ENGINE, "__remote", "ls", "~/x y"],
        capture_output=True,
        text=True,
    ).stdout
    assert home.startswith("cd \"$HOME\"/'x y' ")


def test_browser_rows_sorting_and_filter():

    assert file_list._row(file_list.UP).plain == "../"
    folder = {"name": "src", "dir": True, "size": 0, "mtime": 5}
    assert file_list._row(folder).plain.startswith("src/")
    long = {"name": "x" * 60 + ".png", "dir": False, "size": 2048, "mtime": 0}
    row = file_list._row(long).plain
    assert "2.0K" in row and len(row) < 50  # a long name is cut, not wrapped
    assert file_list._is_picture("Fig 1.PNG") and not file_list._is_picture("notes.md")

    def f(name, mtime):
        return {"name": name, "dir": False, "size": 1, "mtime": mtime}

    entries = [
        f("b.png", 30),
        f(".env", 99),
        folder,
        f("A.txt", 10),
        f("fig 2.png", 20),
    ]

    def names(**how):
        return [e["name"] for e in files.arrange(entries, **how)]

    assert names() == ["src", "A.txt", "b.png", "fig 2.png"]  # folders first
    assert names(hidden=True)[1] == ".env"
    assert names(newest=True) == ["src", "b.png", "fig 2.png", "A.txt"]
    assert names(needle="PNG fig") == ["fig 2.png"]  # every word, any case
    assert names(needle="nothing") == []


def test_downloads_never_overwrite_and_leave_nothing_half_done():

    def engine(*args):
        return subprocess.run(
            ["bash", hostmod.ENGINE, "__download", "me", "", *args],
            capture_output=True,
            env={**os.environ, "TUIMUX_SELF_HOST": "me"},  # this computer: no SSH
        ).returncode

    with tempfile.TemporaryDirectory() as tmp:
        src, dst = os.path.join(tmp, "there"), os.path.join(tmp, "here")
        os.makedirs(os.path.join(src, "a dir", "deep"))
        os.mkdir(dst)
        with open(os.path.join(src, "it's raw.bin"), "wb") as f:
            f.write(bytes(range(256)) * 50)
        with open(os.path.join(src, "a dir", "deep", "x.txt"), "w") as f:
            f.write("x")
        # a name that is free, then taken, then taken by a download in flight
        first = files.unique_path(dst, "it's raw.bin")
        assert os.path.basename(first) == "it's raw.bin"
        assert engine("file", os.path.join(src, "it's raw.bin"), first) == 0
        with open(first, "rb") as f:
            assert f.read() == bytes(range(256)) * 50
        open(os.path.join(dst, "it's raw (1).bin.part"), "w").close()
        assert (
            os.path.basename(files.unique_path(dst, "it's raw.bin"))
            == "it's raw (2).bin"
        )
        # a folder comes whole
        folder = files.unique_path(dst, "a dir")
        assert engine("dir", os.path.join(src, "a dir"), folder) == 0
        assert os.path.isfile(os.path.join(folder, "deep", "x.txt"))
        # a copy that fails leaves no file and no .part behind
        gone = os.path.join(dst, "gone.txt")
        assert engine("file", os.path.join(src, "missing"), gone) != 0
        assert not os.path.exists(gone) and not os.path.exists(gone + ".part")
        assert files.opened_path("box", "/home/u/a.png").endswith("/box/home/u/a.png")


def test_file_list_dates_kinds_header_and_count():

    now = datetime(2026, 12, 14, 15, 0).timestamp()

    def at(*when):
        return files._mtime(datetime(*when).timestamp(), now)

    assert at(2026, 12, 14, 9, 5) == "09:05"
    assert at(2026, 12, 13, 23, 59) == "Yesterday"
    assert at(2026, 3, 2, 8, 0) == "2 Mar"
    assert at(2025, 12, 20, 8, 0) == "Dec 2025"
    kinds = [file_list.kind(n) for n in ("a.PNG", "run.py", "x.csv", "LICENSE")]
    assert kinds == ["picture", "code", "data", "other"]
    assert "NAME ▾" in file_list.header(False).plain
    assert "MODIFIED ▾" in file_list.header(True).plain
    # the header's columns line up with a row's
    row = file_list._row({"name": "a.py", "dir": False, "size": 5, "mtime": now}, now)
    assert len(row.plain) == len(file_list.header(False).plain)
    # a narrow window drops the date, from the header and from the rows alike
    entry = {"name": "a.py", "dir": False, "size": 5, "mtime": now}
    slim = file_list._row(entry, now, narrow=True)
    assert len(slim.plain) == len(file_list.header(False, narrow=True).plain)
    assert len(slim.plain) < len(row.plain)
    assert "newest" in file_list.header(True, narrow=True).plain
    # the frame's count says why some files don't show
    assert file_list.count(3, 1) == "1 item  ·  2 hidden"
    assert file_list.count(2, 2) == "2 items"
    assert file_list.count(30, 24, 2) == "2 of 24"
    # formats only another computer can convert count as pictures there
    assert file_list._is_picture("scan.tiff", remote=True)


def test_previews_format_markdown_tables_and_json():
    from rich.markdown import Markdown
    from rich.syntax import Syntax
    from rich.table import Table

    shown, wraps = previews.build("README.md", "# Title\n\ntext")
    assert isinstance(shown, Markdown) and wraps
    shown, wraps = previews.build("d.csv", "name,value\na,1\nb,2\nc,")
    assert isinstance(shown, Table) and not wraps
    assert [c.header for c in shown.columns] == ["name", "value"]
    assert shown.row_count == 3
    # a file cut mid-row loses that row, not its shape
    cut, _ = previews.build("d.tsv", "a\tb\n1\t2\n3", complete=False)
    assert cut.row_count == 1
    # one column is no table: shown as it is
    assert isinstance(previews.build("d.csv", "just\nlines\n")[0], Syntax)
    shown, _ = previews.build("c.json", '{"a":[1,2]}')
    assert '"a": [\n' in shown.code
    # the start of a longer JSON file can't be parsed: left alone
    assert previews.build("c.json", '{"a":[1,', complete=False)[0].code == '{"a":[1,'
    assert previews.build("empty.txt", " \n")[0].plain == "Empty."


def test_clipboard_command_and_key_help(monkeypatch):

    monkeypatch.setattr(transfers.sys, "platform", "darwin")
    assert transfers.clipboard_command() == ["pbcopy"]
    monkeypatch.setattr(transfers.sys, "platform", "linux")
    monkeypatch.setattr(transfers.shutil, "which", lambda name: None)
    assert transfers.clipboard_command() is None  # the terminal is asked instead
    monkeypatch.setattr(transfers.shutil, "which", lambda name: name == "xclip")
    assert transfers.clipboard_command()[0] == "xclip"
    # the footer stays short, and the help lists what it leaves out
    shown = [b for b in browser.FileBrowser.BINDINGS if b.show]
    assert len(shown) <= 9
    listed = " ".join(key for _, rows in keys.BROWSER for key, _ in rows)
    for key in ("[", "]", "g", "~", "s", ".", "space", "d", "o", "c", "t", "?"):
        assert key in listed.split()


def test_downloads_go_to_the_folder_you_set(monkeypatch):
    # the setting is read where settings live (a stale reference crashed `d`)
    monkeypatch.delenv("TUIMUX_DOWNLOADS", raising=False)
    assert files.downloads_dir() == os.path.expanduser("~/Downloads")
    monkeypatch.setenv("TUIMUX_DOWNLOADS", "~/elsewhere")
    assert files.downloads_dir() == os.path.expanduser("~/elsewhere")
