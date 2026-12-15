# Files

`b` opens a file browser on the highlighted session's folder (on a computer's header row, its home folder). Text, tables, Markdown and pictures preview beside the list. `?` lists every key. In a window under 90 columns the list drops its MODIFIED column to leave room for the preview.

| Key | |
|---|---|
| `enter` / `⌫` | open a folder, or show a file on its own / go up a folder |
| `space` | quick look: the file on its own, and back |
| `[` `]` `g` | back and forward through visited folders; go to home, a session's folder, a recent folder or a typed path |
| `/` `s` `.` | filter by name, sort by name or newest first, show hidden files |
| `d` / `o` | download the file or folder to `~/Downloads` (`TUIMUX_DOWNLOADS`), never overwriting / open the file in its default app |
| `c` / `t` | copy the path / start a tmux session in this folder |
| `+` `-` `0` | with a picture on its own: zoom in, zoom out, whole picture; the arrows move around it |

In Ghostty and Kitty, pictures show at full resolution, also inside tmux; other terminals get a coarse drawing (`TUIMUX_IMAGES`). A picture on another computer shows blurred at once and then sharpens: that computer makes the small copies itself (with `sips`, Python's Pillow or ImageMagick), and the file itself is fetched only when you zoom in.
