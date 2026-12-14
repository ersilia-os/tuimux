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
            ("shift+↑ ↓", "scroll a text preview"),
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
