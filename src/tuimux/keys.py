"""Every key, by group: what the help screens list.

A few words per key. The words are the ones the menus use.
"""

BROWSER = (
    (
        "Moving",
        (
            ("↑ ↓", "next and previous"),
            ("enter  →", "open the folder; show the file on its own"),
            ("⌫  ←", "up a folder"),
            ("[  ]", "back and forward"),
            ("g  ~", "go to a place or a path; home"),
            ("r", "read the folder again"),
        ),
    ),
    (
        "The list",
        (
            ("/", "filter by name"),
            ("s", "sort by name or newest"),
            (".", "hidden files"),
        ),
    ),
    (
        "A file",
        (
            ("space", "show it on its own, and back"),
            ("+  -  0", "picture: zoom in, zoom out, whole"),
            ("← → ↑ ↓", "zoomed: move around the picture"),
            ("shift+↑ ↓", "scroll a text (page keys: a page)"),
            ("d", "download (a folder too)"),
            ("o", "open in its app"),
            ("c", "copy its path"),
            ("t", "new session in this folder"),
        ),
    ),
    (
        "",
        (("esc", "step back, then close"), ("?", "this help")),
    ),
)

DASHBOARD = (
    (
        "Sessions and computers",
        (
            ("enter", "open, or go to its tab"),
            ("space  →", "menu"),
            ("n", "rename (on ＋ new session: name it)"),
            ("d", "detach: it keeps running"),
            ("x", "close"),
            ("b", "files"),
            ("l", "open a link from the pane"),
            ("o", "everyone's computers, or yours"),
        ),
    ),
    (
        "The table",
        (
            ("/", "filter; esc clears"),
            ("j", "next session waiting on you"),
            ("v", "panel below: preview, routines, none"),
            ("tab", "between sessions and routines"),
            ("r", "refresh"),
        ),
    ),
    (
        "Routines",
        (
            ("enter", "run now, or open its session; add one"),
            ("space", "menu"),
            ("n  e  c  x", "new, edit, duplicate, delete"),
            ("E", "prompt in $EDITOR"),
            ("d", "mark done"),
        ),
    ),
    (
        "Words",
        (
            ("relay", "a slow link, through a Tailscale relay"),
            ("☕", "kept awake"),
            ("in background", "running, no terminal on it"),
            ("elsewhere", "in a terminal tuimux can't jump to"),
        ),
    ),
    (
        "",
        (("?  p  q", "this help, command palette, quit"),),
    ),
)
