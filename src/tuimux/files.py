"""A computer's files for the file browser: listing, reading, downloading.

Every read is one of the engine's remote scripts (``ls``, ``head``, ``b64``, ``thumb``) run
on a shell of the browser's own (`Reader`), apart from the dashboard's probes:
fetching a large picture never delays a probe of the same computer. Downloads
(`download`) are a process each, streamed by the engine's ``__download``.
"""

import base64
import binascii
import os
import posixpath
import subprocess
import tempfile
import time
from datetime import datetime

from . import hosts, remote
from .config import setting

LIST_TIMEOUT = 20
FETCH_TIMEOUT = 120
ERR = "__ERR__"
LIST_LIMIT = 5000  # the engine's ``ls`` script stops there
# A fetch larger than this is dropped, not waited for, once you've moved on.
ABANDON_OVER_BYTES = 5_000_000
OPENED = os.path.expanduser("~/.cache/tuimux/files")  # copies made to open a file


def _home_in(out):
    """The home folder an ``ls`` answer names (its ``__HOME__`` line), or ""."""
    for ln in (out or "").splitlines()[:3]:
        if ln.startswith("__HOME__ "):
            return ln[len("__HOME__ ") :].strip()
    return ""


def tilde(path, home):
    """`path` as it reads best: ``~/x`` when it is under `home`.

    Parameters
    ----------
    path : str
    home : str
        The home folder there, or "" when it isn't known.

    Returns
    -------
    str
    """
    if home and home != "/" and (path == home or path.startswith(home + "/")):
        return "~" + path[len(home) :]
    return path


def _parse_ls(out):
    """Parse the engine's ``ls`` script output.

    Parameters
    ----------
    out : str or None
        ``__DIR__ <path>`` and ``__HOME__ <path>``, then
        ``type|size|mtime|./name`` lines, or
        ``__ERR__ <why>``; None when the computer didn't answer.

    Returns
    -------
    tuple
        ``(path, entries, error)``. ``entries`` are dicts (``name``, ``dir``,
        ``size``, ``mtime``), folders first, then by name. ``error`` is empty
        when the folder was read.
    """
    if out is None:
        return "", [], "the computer didn't answer"
    path, entries = "", []
    for ln in out.splitlines():
        if ln.startswith(ERR):
            return "", [], ln[len(ERR) :].strip() or "can't open this folder"
        if ln.startswith("__DIR__ "):
            path = ln[len("__DIR__ ") :]
            continue
        p = ln.split("|", 3)
        if len(p) != 4 or not p[1].isdigit() or not p[2].isdigit():
            continue
        name = p[3][2:] if p[3].startswith("./") else p[3]
        entries.append(
            {
                "name": name,
                "dir": p[0].lower().startswith("directory"),
                "size": int(p[1]),
                "mtime": int(p[2]),
            }
        )
    if not path:
        return "", [], "can't open this folder"
    entries.sort(key=lambda e: (not e["dir"], e["name"].lower(), e["name"]))
    return path, entries, ""


def arrange(entries, hidden=False, newest=False, needle=""):
    """The entries a folder's list shows, in order.

    Parameters
    ----------
    entries : list of dict
        Everything in the folder (`_parse_ls`).
    hidden : bool
        Keep dotfiles.
    newest : bool
        Order by when each changed, latest first, instead of by name.
    needle : str
        Keep only names containing every word of it (case ignored).

    Returns
    -------
    list of dict
        Folders first either way.
    """
    words = needle.lower().split()
    kept = [
        e
        for e in entries
        if (hidden or not e["name"].startswith("."))
        and all(w in e["name"].lower() for w in words)
    ]
    if newest:
        kept.sort(key=lambda e: (not e["dir"], -e["mtime"], e["name"].lower()))
    else:
        kept.sort(key=lambda e: (not e["dir"], e["name"].lower(), e["name"]))
    return kept


def unique_path(folder, name):
    """A path in `folder` for `name` that overwrites nothing.

    ``plot.png`` becomes ``plot (1).png``, ``plot (2).png``… while the name, or
    a download in progress under it (``.part``), exists.
    """
    stem, ext = os.path.splitext(name)
    path, n = os.path.join(folder, name), 0
    while os.path.lexists(path) or os.path.lexists(path + ".part"):
        n += 1
        path = os.path.join(folder, f"{stem} ({n}){ext}")
    return path


def downloads_dir():
    """Where downloads go: ``TUIMUX_DOWNLOADS``, else ``~/Downloads``."""
    return os.path.expanduser(setting("TUIMUX_DOWNLOADS", "~/Downloads"))


def opened_path(host, path):
    """Where the copy made to open ``host``'s `path` is kept."""
    return os.path.join(OPENED, host, path.lstrip("/"))


def _tree_bytes(path):
    if os.path.isfile(path):
        return os.path.getsize(path)
    total = 0
    for root, _, names in os.walk(path):
        for name in names:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass
    return total


def download(host, login, is_dir, remote_path, local_path, progress=None):
    """Copy a file or a folder from a computer to this one, and wait for it.

    Parameters
    ----------
    host, login : str
        The computer, and the SSH user to read as.
    is_dir : bool
        Whether `remote_path` is a folder.
    remote_path, local_path : str
        From where, to where. Nothing appears at `local_path` unless the whole
        copy arrived.
    progress : callable, optional
        Called about twice a second with the bytes received so far.

    Returns
    -------
    str
        Empty on success, else why it failed.
    """
    os.makedirs(os.path.dirname(local_path), exist_ok=True)
    kind = "dir" if is_dir else "file"
    args = ["bash", hosts.ENGINE, "__download", host, login, kind]
    with tempfile.TemporaryFile() as errs:
        try:
            proc = subprocess.Popen(
                [*args, remote_path, local_path],
                env=hosts._ENV,
                stdout=subprocess.DEVNULL,
                stderr=errs,
            )
        except OSError as e:
            return str(e)
        while proc.poll() is None:
            time.sleep(0.5)
            if progress is not None and os.path.lexists(local_path + ".part"):
                progress(_tree_bytes(local_path + ".part"))
        if proc.returncode == 0:
            return ""
        errs.seek(0)
        lines = errs.read().decode(errors="replace").strip().splitlines()
    return lines[-1] if lines else "the copy failed"


def _size(n):
    """A file size in a few characters: ``512B``, ``4.2K``, ``13M``, ``1.1G``."""
    if n < 1024:
        return f"{n}B"
    for unit in "KMGT":
        n /= 1024
        if n < 1024 or unit == "T":
            return f"{n:.1f}{unit}" if n < 10 else f"{n:.0f}{unit}"


def _mtime(ts, now=None):
    """When a file changed: ``14:32`` today, ``Yesterday``, ``12 Dec`` this year,
    else ``Dec 2025``."""
    t, now = datetime.fromtimestamp(ts), datetime.fromtimestamp(now or time.time())
    days = (now.date() - t.date()).days
    if days == 0:
        return t.strftime("%H:%M")
    if days == 1:
        return "Yesterday"
    if t.year == now.year:
        return f"{t.day} {t.strftime('%b')}"
    return t.strftime("%b %Y")


def parent(path):
    """The folder above `path` (``/`` stays ``/``)."""
    return posixpath.dirname(path.rstrip("/")) or "/"


class Reader:
    """Reads one computer's files, over one shell kept open while you browse.

    Parameters
    ----------
    host, login : str
        The computer, and the SSH user to read as.
    local : bool
        Whether it's this computer (a local shell, no SSH).
    """

    def __init__(self, host, login, local):
        self.host, self.login, self.local = host, login, local
        self._shell = None
        self._fetching = None  # (path, size) of the whole-file read in flight
        self.abandoned = set()  # paths whose fetch `abandon` cut short
        self.home = ""  # the home folder there, once a listing has named it
        # whether this computer can make small pictures itself (`thumb`); this
        # one doesn't need to: nothing crosses a network
        self.can_thumb = not local

    def _run(self, kind, path, timeout, *args, progress=None):
        script = hosts._script(kind, path, *args)
        if not script:
            return None
        shell = self._shell  # `abandon` may swap it out under us
        if shell is None:
            argv = ["sh"]
            if not self.local:
                opts = hosts._script("sshopts", self.host).split()
                argv = remote.ssh_argv(self.host, self.login, opts)
            shell = self._shell = remote.HostShell(argv)
        rc, out = shell.run(script, timeout, progress)
        return out if rc is not None else None

    def abandon(self, path):
        """Drop a large fetch still in flight for a file other than `path`.

        The shell runs one read at a time: without this, the file you moved on
        to would wait for the one you left. The next read opens a new shell.
        """
        busy = self._fetching
        if busy and busy[0] != path and busy[1] > ABANDON_OVER_BYTES:
            self.abandoned.add(busy[0])
            shell, self._shell, self._fetching = self._shell, None, None
            if shell is not None:
                shell.shutdown()

    def list_dir(self, path):
        """List a folder: ``(path, entries, error)`` as `_parse_ls` returns."""
        out = self._run("ls", path, LIST_TIMEOUT)
        self.home = _home_in(out) or self.home
        return _parse_ls(out)

    def head(self, path):
        """The start of a file.

        Returns
        -------
        tuple
            ``(kind, text)``: ``("text", <first lines>)``, ``("binary", "")``
            or ``("error", <why>)``.
        """
        out = self._run("head", path, LIST_TIMEOUT)
        if out is None:
            return "error", "the computer didn't answer"
        if out.startswith(ERR):
            return "error", out[len(ERR) :].strip()
        if out.startswith("__BIN__"):
            return "binary", ""
        return "text", out

    def thumb(self, path, max_px, jpeg=False):
        """A small PNG of a picture, made on the computer itself.

        Only the small file crosses the link, which is what makes a picture
        quick to show from a slow computer.

        Parameters
        ----------
        path : str
        max_px : int
            The longest side wanted; a smaller picture isn't enlarged.
        jpeg : bool
            Accept a JPEG when it is the smaller file (a photo): say so only
            if this computer can turn one into a PNG.

        Returns
        -------
        tuple or None
            ``(data, (width, height))``, the size being the original's. None
            when it couldn't be made; `can_thumb` then says whether asking
            this computer again is any use.
        """
        if not self.can_thumb:
            return None
        how = "best" if jpeg else "png"
        out = self._run("thumb", path, FETCH_TIMEOUT, str(int(max_px)), how)
        if out is None or not out.startswith("__DIM__ "):
            if out is not None and out.startswith("__NOTHUMB__ tool"):
                self.can_thumb = False  # nothing there can resize a picture
            return None
        head, _, body = out.partition("\n")
        try:
            width, height = (int(n) for n in head.split()[1:3])
            return base64.b64decode("".join(body.split())), (width, height)
        except (binascii.Error, ValueError):
            return None

    def fetch(self, path, size=0, progress=None):
        """A whole file's bytes, or None if it couldn't be read.

        Parameters
        ----------
        path : str
        size : int
            Its size, so `abandon` knows whether it is worth dropping.
        progress : callable, optional
            Called with the fraction received so far (0 to 1) as it arrives.
        """
        heard = None
        if progress is not None and size:
            # the file travels as base64: four characters for three bytes
            def heard(got):
                progress(min(1.0, got * 0.74 / size))

        self._fetching = (path, size)
        try:
            out = self._run("b64", path, FETCH_TIMEOUT, progress=heard)
        finally:
            if self._fetching == (path, size):
                self._fetching = None
        if out is None or out.startswith(ERR):
            return None
        try:
            return base64.b64decode("".join(out.split()))
        except (binascii.Error, ValueError):
            return None

    def close(self):
        """Close the shell (when the browser closes)."""
        if self._shell is not None:
            self._shell.shutdown()
