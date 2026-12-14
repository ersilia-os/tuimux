"""Every key, by group: what the help screens list."""

BROWSER = (
    (
        "Moving around",
        (
            ("↑ ↓", "move through the list"),
            ("enter  →", "open the folder, or show the file on its own"),
            ("⌫  ←", "go up a folder"),
            ("[  ]", "back and forward through the folders you visited"),
            ("g", "go to: home, a session's folder, a recent folder, a path"),
            ("~", "go to the home folder"),
            ("r", "read the folder again"),
        ),
    ),
    (
        "The list",
        (
            ("/", "show only names containing what you type"),
            ("s", "sort by name, or newest first"),
            (".", "show or hide hidden files"),
        ),
    ),
    (
        "Looking at a file",
        (
            ("space", "show it on its own, and back (quick look)"),
            ("+  -  0", "on a picture: zoom in, zoom out, the whole picture"),
            ("← → ↑ ↓", "zoomed: move around the picture; otherwise the next file"),
            ("shift+↑ ↓", "scroll a text preview (page up and page down: a page)"),
        ),
    ),
    (
        "Doing something with it",
        (
            ("d", "download the file or folder to your downloads folder"),
            ("o", "fetch the file and open it in its default app"),
            ("c", "copy its path"),
            ("t", "start a tmux session in this folder"),
        ),
    ),
    (
        "",
        (("esc", "step back, then close"), ("?", "this help")),
    ),
)

DASHBOARD = (
    (
        "Sessions",
        (
            ("enter", "open the session in a tab, or go to its tab"),
            (
                "space  →",
                "menu: new window, rename, detach, fit to the terminal, close",
            ),
            ("n", "rename it (on “＋ new session”: name it and create it)"),
            ("d", "detach: close its tab, and it keeps running"),
            ("x", "close it for good"),
            ("b", "browse the files of its folder"),
        ),
    ),
    (
        "Computers",
        (
            ("space  →", "menu: files, new session, keep awake, SSH user, Tailscale"),
            ("b", "browse its files, from the home folder"),
            ("o", "show or hide the computers of everyone in the organisation"),
        ),
    ),
    (
        "The table",
        (
            ("/", "show only the rows that match what you type; esc clears it"),
            ("j", "jump to the next session waiting on you"),
            ("v", "the panel below: preview, routines, or nothing"),
            ("tab", "move between the sessions and the routines (so do ↑ and ↓,"),
            ("", "from the first routine and the last session; esc goes back)"),
            ("r", "refresh now"),
        ),
    ),
    (
        "Routines (with the panel in focus)",
        (
            ("enter", "run it now, or open its session"),
            ("space", "menu: run, mark done, edit, duplicate, turn off, delete"),
            ("n  e  c  x", "new, edit, duplicate, delete"),
            ("E", "edit its prompt in $EDITOR"),
            ("d", "mark the current run done"),
        ),
    ),
    (
        "What the table says",
        (
            ("online · relay", "reached through a Tailscale relay: a slow link"),
            ("☕", "kept awake (it will not sleep while you are away)"),
            ("in background", "running, with no terminal on it"),
            ("elsewhere", "held by a terminal tuimux can't jump to, here or far"),
        ),
    ),
    (
        "",
        (("?", "this help"), ("p", "command palette"), ("q", "quit")),
    ),
)
