# Changelog

## Unreleased

- **Open a link from a session.** `l` (or `space` › `open a link`) lists the links in the session's pane and opens the one you pick in this computer's browser, even when the session runs on another computer. `TUIMUX_OPEN_CMD` chooses the opener and `TUIMUX_LINKS_LINES` how far back to look. Sessions also pass OSC 8 links to your terminal (tmux 3.4 or later).

## v0.7.1 — 2026-12-15

- **Downloads work again.** In v0.7.0, `d` in the file browser crashed the dashboard: one line still looked for a setting where it no longer lives. A test now catches this kind of leftover. (#64)
- **A cleaner file browser.** The title shows `~/…`, the line above the preview no longer repeats the size and date beside it, the count says why files don't show (`11 items · 6 hidden`, `2 of 11` with a filter), the messages and the footer use fewer words, and a narrow window gives the preview the room of the MODIFIED column. (#65)
- **An offline computer looks the same in both panels.** In the routines panel it is gray with a hollow dot, as in the sessions table. (#65)

## v0.7.0 — 2026-12-15

- **Shorter dialogs.** The routine form asks for less: the SSH login and the “done?” box leave it (both stay in `routines.toml`), the tools box shows only for an allow list, and the line about `claude` shows only when something is wrong. Menus, confirmations and prompts lose their explanations, one action has one name (`close`, `detach`, `SSH user`), and the help screens use a few words per key. (#62)
- **`＋ new routine`.** Each computer in the routines panel ends with this row, as the sessions table ends with `＋ new session`; `enter` on it opens the form. (#62)
- **Unattended routines can do their work.** A new `permissions` setting per routine: `auto` runs Claude in its auto mode (safe actions go ahead, risky ones are refused); `allow list` keeps the old behaviour, where every tool outside `allow` is refused. New routines use `auto`, and so does an existing unattended routine with an empty allow list, which could do nothing before. (#56)
- **You see an unattended run working.** Its session shows each tool Claude calls and what it says, as it happens, instead of nothing until the end. This needs `python3` on that computer. (#56)
- **A run that had tools refused shows as failed.** THIS RUN reads `failed 08:00 · tools refused` and the card names the tools, instead of `done ✓`. (#56)
- **The first frame is back.** The dashboard again opens on the table it last showed, instead of on this computer alone until the first probes land. (#57)
- **Inside.** The tests are split by subject, the Python modules are smaller, the engine lost its dead branches, the README is brief with the long texts in `docs/`, and CI also runs on macOS and Python 3.14. (#58, #59, #60, #61)

## v0.6.0 — 2026-12-14

- **A file browser.** `b` on a session or a computer walks its folders inside tuimux. Text, Markdown, CSV and JSON preview beside the list; pictures show at full resolution in Ghostty and Kitty (also inside tmux) and as a coarse drawing elsewhere. A picture on another computer shows blurred at once and then sharpens, because that computer makes the small copies itself. `d` downloads a file or folder, `o` opens it in its app, `c` copies its path, `t` starts a session in the folder, `space` is a quick look, and `?` lists every key. (#47)
- **A table that fits the window.** Columns give way in a set order as the window narrows. `STATUS` and `STATE` are one `STATE` column, `OPEN IN` uses plain words (`this window`, `another window`, `elsewhere`, `in background`), and `online · relay` marks a computer reached through a slow Tailscale relay. (#48)
- **Fewer keys, and a help screen.** The footer shows the main keys and `?` lists them all. `w`, `f`, `a`, `u`, `c` and `m` are no longer keys: what they did is in the menus, and `space` on a computer's row now opens a menu too (files, new session, keep awake, SSH user, Tailscale console). `tab` and the arrows move between the sessions and the routines. (#48)
- **A calmer look.** Everything starts on one column, each frame has room under its title and its column headers, and dialogs look alike. The header bar is gone; the clock is on the frame. (#48)
- **Unattended routines keep their session.** It no longer closes itself when Claude finishes: `enter` opens it at any time, and THIS RUN reads `done 09:12 ✓ · open`. The next run replaces it. (#49)
- **Unattended routines wait for the network.** A run that starts with no network (a sleeping laptop wakes briefly now and then) waits for it, a run cut by a network drop is tried again up to three times, and a Mac stays awake while Claude works. (#52)
- **Interactive routines wait for the network too.** Claude connects its MCP servers and connectors only when it starts, so a routine started before DNS was up (a Mac that just woke, a VPN still connecting) had none of them for the whole session. The session now waits until the API answers, then starts Claude. `ctrl+c` skips the wait. (#55)
- **Routines on every computer you see.** The routines panel lists the same computers as the sessions table, yours or everyone's after `o`, so `n` on a computer adds a routine there. (#46, #51)
- **Both routine modes look alike.** MODE shows `interactive` and `unattended` in the same dim style; one of them no longer reads like a state. (#54)
- **Tailscale logged out or stopped is said.** The frame says so, instead of showing this computer alone. (#50)

## v0.5.5 — 2026-12-05

- **Ghostty tabs open without keystrokes on macOS.** With a Ghostty that can be scripted (1.4 has it), tuimux asks Ghostty to open the tab or window with the session's command, instead of pressing Cmd-T and typing. Nothing is typed into a shell or its history, there is no timing delay, and session names with spaces work. The tab closes itself when the session ends. An older Ghostty keeps the previous behaviour. (#44)
- **`tuimux mouse off` stays off.** Opening a session used to turn tmux mouse mode on again. The choice is now recorded and applied on every open. If you never chose, sessions tuimux opens keep mouse on. (#43)
- **The tests pass when run inside a tuimux session.** (#42)

## v0.5.4 — 2026-12-05

- **Sessions fit the terminal that opens them.** A session could show at another computer's size, as an inset surrounded by dots, because its windows were pinned to a fixed size. tuimux now clears that pin every time it opens a session. For a session that is already open, press `f` ("fit size") in the dashboard. (#40)
- **The first session on a machine gets its title and colour.** With no tmux session running yet, a new tab kept the launch command as its title and the status bar kept the default colour. Run `tuimux autostart on` once per machine to update the rc block. (#39)

## v0.5.3 — 2026-11-29

- **Machines stay reachable without MagicDNS.** If a machine's name doesn't resolve, tuimux connects to its Tailscale IP instead. Such machines used to show as unreachable although Tailscale reported them online. (#37)

## v0.5.2 — 2026-11-29

- **Sessions open in the right terminal on Linux.** tuimux finds the terminal the dashboard runs in from the process tree, not from environment variables, which are stale inside tmux. On Ubuntu with Ghostty it used to open sessions in another terminal, or nothing at all. (#35)
- **Ghostty on Linux.** Sessions open in a Ghostty window. "Open new tab" opens a real tab when autostart is on and a single Ghostty window is open; otherwise a window. Run `tuimux autostart on` once on each machine to enable tabs: it now replaces a block written by an older tuimux. (#35)
- **Ptyxis**, Ubuntu's default terminal, is supported with tabs and windows. (#35)
- A terminal that can't be opened is reported in the dashboard, not ignored. (#35)
- On Linux, opening a session no longer makes the next terminal you open by hand skip autostart. (#35)

## v0.5.1 — 2026-11-29

- The sessions table rebuilds about four times faster on a large fleet: the OPEN IN lookup is indexed once per window scan instead of once per session.

## v0.5.0 — 2026-11-29

- **Filter and jump.** `/` opens a filter bar under the sessions table: rows narrow as you type (machine, session, folder, state; several words must all match). `enter` keeps the filter, `escape` clears it. `j` jumps to the next session waiting on you.

## v0.4.1 — 2026-11-29

- The tables no longer draw a horizontal scroll bar. They still scroll sideways (trackpad, or shift + wheel). The vertical bar is one cell wide instead of two. (#29)

## v0.4.0 — 2026-11-29

- **Routines**: Claude prompts on a schedule, each on a fixed computer, run from the dashboard (`v` shows them). Grouped by computer; THIS RUN says whether the current period's run happened.
- **Unattended routines** (`mode = "unattended"`) run `claude -p` with an `allow` list of tools, close themselves, and show `done` or `failed`. A MODE column shows which kind each routine is.
- THIS RUN says what to do and since when (`answer it · since Mon`, `read it`, `done Mon ✓`, `scheduled`); amber means it waits on you, red that something broke, and only a question blinks.
- `space` on a routine opens its menu, as on a session, instead of pausing it. A routine you switch off there reads `off`, even while a run is open (`answer it · off`, `done Mon ✓ · off`).
- **A `CPU · RAM · GPU` column** says how big and how busy each computer is (`16c 35% · 64G 64% · A100 80%`, or `4×A6000 2 free`), amber from 90%. It is re-read every `TUIMUX_CAPACITY_EVERY` seconds (default 15); GPU figures need `nvidia-smi`, and a Mac shows only its chip.
- The routine form is tidier: flat one-line fields, aligned hints, styled key hints.
- A calmer graphite look, with the sessions and routines columns aligned.
- More responsive over high-latency tailnets.
- The dashboard's settings (`TUIMUX_REFRESH`, the timeouts, `TUIMUX_PERSIST`, …) now work from `~/.config/tuimux/config` too, not only as environment variables.
- CI runs ruff and pytest on Python 3.11–3.13; pre-commit and Dependabot are set up. `app.py` is split into smaller modules.

## v0.3.0 — 2026-10-06

- Remote tabs reconnect after the connection drops (`TUIMUX_RECONNECT=off` disables it).
- `tuimux.__version__` reads the installed package metadata.

## v0.2.2 — 2026-07-29

- Refuse to run inside tmux, with a clear instruction to detach first.

## v0.2.1 — 2026-07-29

- Fix launching tuimux inside tmux, which dropped to a blank shell.

## v0.2.0 — 2026-07-29

- Multi-login hosts, an access-based view, and the org fleet view (`o`).
- A live preview of the highlighted session.
- Per-machine colours, an OWNER / SSH USER pair of columns, and a clearer status model.
- First run enables autostart and mouse scroll once.
