"""Set the tests apart from the computer they run on.

pytest loads this file before any test file, and so before tuimux is
imported: its modules copy the environment as they load.

No network, SSH or running Textual app is needed. The engine runs for real,
with stand-ins for `tailscale`, `tmux` and the terminal; the dashboard's
view-model (`_view`) is exercised directly.
"""

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
# Never read the real ~/.config/tuimux/config (the dashboard and engine both do).
os.environ["TUIMUX_CONFIG"] = os.devnull
# tuimux exports several TUIMUX_* variables into the shells it spawns (e.g.
# TUIMUX_SELF_HOST when you run inside a tuimux session). Inherited by the test
# runner, they would override the stand-ins the tests set up.
for _leak in (
    "TUIMUX_SELF_HOST",
    "TUIMUX_SCOPE",
    "TUIMUX_HOSTS",
    "TUIMUX_LOGINS",
    "TUIMUX_SELF_WINID",
):
    os.environ.pop(_leak, None)

from tuimux import routines  # noqa: E402

# Never touch the real routines registry or run state from a test.
_RT = tempfile.mkdtemp(prefix="tuimux-routines-test-")
routines.REGISTRY = os.path.join(_RT, "routines.toml")
routines.STATE = os.path.join(_RT, "routines.json")
# Nor the real "tuimux opened this tab" marker, which the engine drops on every
# spawn (even a dry one) and which would make your next terminal skip auto-tmux.
os.environ["TUIMUX_SKIP_AUTOSTART"] = os.path.join(_RT, "skip-autostart")
