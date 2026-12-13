"""Reading a computer's files for the file browser: folders, text, whole files.

Every read is one of the engine's remote scripts (``ls``, ``head``, ``b64``) run
on a shell of the browser's own (`Reader`), apart from the dashboard's probes:
fetching a large picture never delays a probe of the same computer.
"""

import base64
import binascii
import posixpath
import time
from datetime import datetime

from . import hosts, remote

LIST_TIMEOUT = 20
FETCH_TIMEOUT = 120
ERR = "__ERR__"


def _parse_ls(out):
    """Parse the engine's ``ls`` script output.

    Parameters
    ----------
    out : str or None
        ``__DIR__ <path>`` then ``type|size|mtime|./name`` lines, or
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


def _size(n):
    """A file size in a few characters: ``512B``, ``4.2K``, ``13M``, ``1.1G``."""
    if n < 1024:
        return f"{n}B"
    for unit in "KMGT":
        n /= 1024
        if n < 1024 or unit == "T":
            return f"{n:.1f}{unit}" if n < 10 else f"{n:.0f}{unit}"


def _mtime(ts, now=None):
    """When a file changed: ``14:32`` today, ``12 Dec`` this year, else ``Dec 2025``."""
    t, now = datetime.fromtimestamp(ts), datetime.fromtimestamp(now or time.time())
    if t.date() == now.date():
        return t.strftime("%H:%M")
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

    def _run(self, kind, path, timeout):
        script = hosts._script(kind, path)
        if not script:
            return None
        if self._shell is None:
            argv = ["sh"]
            if not self.local:
                opts = hosts._script("sshopts", self.host).split()
                argv = remote.ssh_argv(self.host, self.login, opts)
            self._shell = remote.HostShell(argv)
        rc, out = self._shell.run(script, timeout)
        return out if rc is not None else None

    def list_dir(self, path):
        """List a folder: ``(path, entries, error)`` as `_parse_ls` returns."""
        return _parse_ls(self._run("ls", path, LIST_TIMEOUT))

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

    def fetch(self, path):
        """A whole file's bytes, or None if it couldn't be read."""
        out = self._run("b64", path, FETCH_TIMEOUT)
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
