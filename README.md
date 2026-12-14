# A TUI for Ersilia's Tailnet

[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](https://www.gnu.org/licenses/gpl-3.0)
![Python](https://img.shields.io/badge/python-3.11%2B-blue.svg)

A terminal dashboard to see, open, and keep awake `tmux` sessions across every
machine on Ersilia's [Tailscale](https://tailscale.com) tailnet — over Tailscale SSH, from
one screen.

Built for [Ersilia](https://ersilia.io), where work is spread across shared laptops,
workstations, and servers on a private tailnet. It is internal tooling, shared here in case
it helps others too.

## Requirements

- `tmux` (required — tuimux is a front-end for it), plus `ssh`, `tailscale`, and a terminal. Sessions open in the terminal the dashboard runs in: Ghostty or Terminal.app on macOS; Ghostty (tabs need `tuimux autostart on` and a single Ghostty window; otherwise windows), Ptyxis or GNOME Terminal on Linux; any other through `TUIMUX_TERM_CMD`.
- Python ≥ 3.11.

## Install

```sh
pip install tuimux
```

Settings are optional; [`config.example`](config.example) lists them all.

## Usage

| Command | What it does |
|---|---|
| `tuimux` | the dashboard — all you normally need |
| `tuimux attach [name]` | put this terminal into a tmux session (attach or create) |
| `tuimux detach` | detach this terminal; the session keeps running |
| `tuimux autostart on\|off\|status` | auto-tmux every new local terminal |
| `tuimux mouse on\|off\|status` | tmux mouse mode (wheel scrolls the pane); on by default in the sessions tuimux opens |
| `tuimux login [host user[,user…]]` | show/set the SSH user(s) per host (`--add`, `--rm` for one user) |
| `tuimux init <host>` | make a remote computer attach to tmux on SSH login (asks first) |
| `tuimux devices` | list every device in the tailnet |
| `tuimux doctor` | check your setup |

Everything else happens inside the dashboard. `enter` opens a session; `space` opens the menu of a session (new window, rename, detach, fit to your terminal, close) or of a computer (files, new session, keep awake, SSH user, Tailscale console). `/` filters the table as you type and `j` jumps to the next session waiting on you. `b` browses the files of a session's folder, or of a computer from its header row; see [Files](#files). `?` lists every key.

The table fits the window: narrow windows drop the less important columns first. `online · relay` marks a computer reached through a Tailscale relay, which makes it slow. If Tailscale is logged out (its key expires now and then) or stopped, the frame says so instead of showing this computer alone. A live preview of the highlighted session shows under the table (`v` switches it to routines, or hides it; `tab` moves between the sessions and the routines). The `CPU · RAM · GPU` column says how big and how busy each computer is (`16c 35% · 64G 64% · A100 80%`, or `4×A6000 2 free` for several cards), amber from 90%. GPU figures need `nvidia-smi`; a Mac shows only its chip.

## Files

`b` opens a file browser on the highlighted session's folder (on a computer's header row, its home folder). Text, tables, Markdown and pictures preview beside the list. `?` lists every key.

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

## Routines

Claude prompts you run on a schedule, each on one fixed computer. When one is due, tuimux starts a `routine-<name>` session there with `claude` already working on the prompt, and it waits for you to join. The dashboard is the scheduler: routines start while it's open, and anything missed starts once when you next open it.

`v` switches the bottom panel between the preview, your routines and nothing. In routines:

| Key | |
|---|---|
| `enter` | run it now (or open its session if a run is open) |
| `n` / `e` / `c` / `x` | add / edit / duplicate / delete (`ctrl+o` in the form opens the prompt in `$EDITOR`) |
| `space` | menu: run or open, mark done, edit, duplicate, turn off or on, delete |
| `d` | mark the current run done (closes its session; closing it yourself counts too) |

Routines are grouped by computer. The panel lists the same computers as the sessions table (yours, or everyone's after `o`), each with a row, so `n` on it adds a routine there. THIS RUN says what to do about the current period's run, and since when: `scheduled` (not started yet; NEXT says when), `working · since 09:00`, `answer it · since Mon` (Claude asked you something), `read it · since Mon` (it finished and you haven't looked), `close it`, `done Mon ✓`, `failed Mon`. Amber means it waits on you, red that something broke; only `answer it` blinks, and the sessions box's border counts what waits on you from any view. When the work looks finished, Claude asks “Done with <name>?”; yes notes a one-line outcome and closes the run (`ask_done = false` skips it). The card under the table shows what a run produced and the runs before it. MODE says whether a routine is `interactive` or `unattended`.

They live in `~/.config/tuimux/routines.toml`:

```toml
[[routine]]
name = "lit-digest"
host = "macmini"
login = ""
folder = "~/Documents/GitHub/ersilia-skills"
schedule = "weekly mon 09:00"   # daily 09:00 · weekdays 09:00 · monthly 1 09:00 · every 6h
enabled = true
ask_done = true
mode = "interactive"            # or "unattended"
permissions = "auto"            # unattended only; or "allow list"
allow = ""                      # unattended only, e.g. "Read,Grep,WebFetch,Bash(gh *)"
prompt = """
/literature-digest
"""
```

An interactive routine waits for the network before it starts Claude, because Claude connects its MCP servers and connectors only at the start: a session started before DNS is up (a Mac that just woke, a VPN still connecting) would have none of them. `ctrl+c` skips the wait.

**Unattended routines** run `claude -p` instead: Claude asks nothing, and THIS RUN shows `working`, then `done` or `failed`. The session stays when the run ends (`done 09:12 ✓ · open`), so `enter` opens it at any time to see what it did; the next run replaces it, and `d` closes it sooner. The session shows what Claude does as it goes (this needs `python3` on that computer; without it, only the final answer). With `permissions = "auto"` Claude runs in its auto mode: safe actions go ahead and risky ones are refused. With `"allow list"`, every tool outside `allow` (and your `~/.claude/settings.json` allow rules) is refused. A run that had tools refused shows as `failed · tools refused`, and its card names them. The output is kept in `~/.cache/tuimux/routines/<name>.log`. A run that starts with no network (a sleeping laptop wakes briefly now and then) waits for it, a run cut by a network drop is tried again up to three times, and a Mac is kept awake while Claude works. Use them for skills that need no answers from you.

## Setup conventions

`tuimux` assumes a small, consistent tailnet. The simplest way to have everything work from the start:

- **Enable Tailscale SSH on every computer** — `sudo tailscale up --ssh`. Phones and tablets are status-only (never SSH'd).
- **Use the same SSH username (and password) on all machines.** `tuimux` logs in as your local `$USER` by default, so a consistent username makes every box reachable with no per-host setup. Override per host with `tuimux login` when needed.
- **Give each device a tailnet name matching its hostname**, so the dashboard names line up with the machines.
- **MagicDNS is optional.** If a machine's name doesn't resolve, `tuimux` connects to its Tailscale IP instead.
- **Tag shared machines that several people log into with `tag:dev`** — the Tailscale ACL tag we use for inbound multi-user access.

## About the Ersilia Open Source Initiative

The [Ersilia Open Source Initiative](https://ersilia.io) is a tech-nonprofit organization fueling sustainable research in the Global South. Ersilia's main asset is the [Ersilia Model Hub](https://github.com/ersilia-os/ersilia), an open-source repository of AI/ML models for antimicrobial drug discovery.

![Ersilia Logo](assets/Ersilia_Brand.png)
