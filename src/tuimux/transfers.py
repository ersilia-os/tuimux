"""What the file browser does with a file: download, open, copy its path, or
start a session beside it (mixed into the browser)."""

import base64
import os
import shutil
import subprocess
import sys

from . import files
from .files import _size
from .screens import Confirm


def clipboard_command():
    """The command that takes text on stdin to the clipboard, or None."""
    if sys.platform == "darwin":
        return ["pbcopy"]
    if shutil.which("wl-copy"):
        return ["wl-copy"]
    if shutil.which("xclip"):
        return ["xclip", "-selection", "clipboard"]
    return None


class Transfers:
    """``d`` downloads, ``o`` opens, ``c`` copies the path, ``t`` starts a session."""

    def _note(self, text=""):
        """A line in the dialog's frame: a transfer's progress, else the count."""
        self.query_one("#files").border_subtitle = text or self._counted

    def action_download(self):
        """Copy the highlighted file or folder to your downloads folder."""
        entry = self._cur()
        if entry is None or entry.get("up"):
            return
        folder = files.downloads_dir()
        local = files.unique_path(folder, entry["name"])
        if not entry["dir"]:
            self._transfer(entry, local)
            return
        shown = folder.replace(os.path.expanduser("~"), "~", 1)
        ask = f"Download folder “{entry['name']}” to {shown}?"
        self.app.push_screen(
            Confirm(ask, "↓  download"),
            lambda yes: self._transfer(entry, local) if yes else None,
        )

    def action_open_app(self):
        """Fetch the highlighted file and open it in its default app."""
        entry = self._cur()
        if entry is None or entry["dir"]:
            return
        local = files.opened_path(self.host, self._join(entry))
        try:
            os.remove(local)  # a copy from an earlier look
        except OSError:
            pass
        self._transfer(entry, local, then_open=True)

    def _transfer(self, entry, local, then_open=False):
        app, name, size = self.app, entry["name"], entry["size"]
        remote = self._join(entry)
        self._note(f"↓ {name} …")

        def progress(got):
            done = _size(got) if entry["dir"] or not size else f"{got * 100 // size}%"
            app.call_from_thread(self._progress, f"↓ {name}  {done}")

        def copy():
            # on the app, not this dialog: closing the browser doesn't stop it
            error = files.download(
                self.host, self.login, entry["dir"], remote, local, progress
            )
            app.call_from_thread(self._copied, app, name, local, error, then_open)

        app.run_worker(copy, thread=True, group="downloads")

    def _progress(self, text):
        if self.is_attached:
            self._note(text)

    def _copied(self, app, name, local, error, then_open):
        if self.is_attached:
            self._note()
        if error:
            app.notify(f"{name}: {error}", severity="error", timeout=8)
        elif then_open:
            opener = "open" if sys.platform == "darwin" else "xdg-open"
            try:
                subprocess.Popen(
                    [opener, local],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except OSError:
                app.notify(f"can't open files here; it is saved as {local}", timeout=8)
        else:
            shown = local.replace(os.path.expanduser("~"), "~", 1)
            app.notify(f"saved {shown}", timeout=6)

    def action_copy_path(self):
        """Copy the highlighted file's path (the folder's, on ``..``)."""
        entry = self._cur()
        path = self.path if entry is None or entry.get("up") else self._join(entry)
        command = clipboard_command()
        try:
            if command is None:
                raise OSError
            subprocess.run(command, input=path.encode(), timeout=5, check=True)
        except (OSError, subprocess.SubprocessError):
            # no clipboard tool: ask the terminal itself (OSC 52)
            code = base64.b64encode(path.encode()).decode()
            driver = self.app._driver
            if driver is not None:
                driver.write(f"\x1b]52;c;{code}\x07")
                driver.flush()
        self.notify(f"copied {path}", timeout=3)

    def action_session_here(self):
        """Start a tmux session in this folder, in a new tab."""
        spawn = getattr(self.app, "_spawn", None)
        if spawn is None or not self.path:
            return
        spawn(["__open", "tab", self.host, self.login, "__NEW__", "new", self.path])
        self.app._after_open()
        self.notify(f"starting a session in {self.path}", timeout=4)
