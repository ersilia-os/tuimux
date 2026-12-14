"""The last-known table, saved on exit and shown at the next launch."""

import json
import os

from .fmt import _uptime

# Last-known hosts + sessions, saved on exit and shown (dimmed) at the next launch
# while the real probes run, so the table is useful from the first frame.
SNAPSHOT = os.path.expanduser("~/.cache/tuimux/snapshot.json")


def save_snapshot(path, hosts, snap, panel="preview"):
    """Save the hosts, last-known sessions and bottom panel for the next launch.

    Parameters
    ----------
    path : str
        The snapshot file; its folder is created if needed.
    hosts : list of tuple
        The host rows from `fetch_hosts`.
    snap : dict
        ``{(host, login): [session, …]}``, the last sessions seen on each.
    panel : str
        What the bottom panel shows: one of ``PANELS``.
    """
    data = {
        "hosts": [list(h) for h in hosts],
        "snap": {f"{h}\t{lg}": v for (h, lg), v in snap.items()},
        "panel": panel,
    }
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(data, f)
        os.replace(tmp, path)
    except OSError:
        pass


def load_snapshot(path):
    """Read a snapshot written by `save_snapshot`.

    Parameters
    ----------
    path : str
        The snapshot file.

    Returns
    -------
    tuple
        ``(hosts, snap, panel)``; empty (and ``""``) if the file is missing
        or unreadable. The panel is the saved name, which the caller checks.
    """
    try:
        with open(path) as f:
            data = json.load(f)
        # rows saved before the relay field (11 items) load with none
        hosts = [
            tuple(h) + ("",) * (12 - len(h))
            for h in data["hosts"]
            if len(h) in (11, 12)
        ]
        snap = {}
        for k, sessions in data["snap"].items():
            host, _, login = k.partition("\t")
            for x in sessions:  # uptime was frozen at save time; recompute it
                x["uptime"] = _uptime(x.get("created", ""))
            snap[(host, login)] = sessions
        return hosts, snap, str(data.get("panel") or "")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return [], {}, ""
