"""Downloading and opening files from the file browser (mixed into it)."""

import os
import subprocess
import sys

from . import files
from .files import _size
from .screens import Confirm


class Transfers:
    """``d`` copies a file or folder to your downloads; ``o`` opens a file."""

    def _note(self, text):
        self.query_one("#files").border_subtitle = text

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
        ask = f"Download the folder {entry['name']} and everything in it to {folder}?"
        self.app.push_screen(
            Confirm(ask, ok_label="↓   yes, download it"),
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
            done = (
                f"{_size(got)}" if entry["dir"] or not size else f"{got * 100 // size}%"
            )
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
            self._note("")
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
