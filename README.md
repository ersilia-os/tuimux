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

Everything else happens inside the dashboard: `enter` opens a session, `space` opens the menu of a session or of a computer, and `?` lists every key. More in [docs/dashboard.md](docs/dashboard.md).

- **Files.** `b` browses the files of a session's folder, with previews of text, tables, Markdown and pictures. See [docs/files.md](docs/files.md).
- **Routines.** Claude prompts that run on a schedule, each on one computer, interactive or unattended. `v` shows them. See [docs/routines.md](docs/routines.md).
- **Setup.** tuimux assumes Tailscale SSH on every computer and the same username on all of them. See [docs/setup.md](docs/setup.md).

## About the Ersilia Open Source Initiative

The [Ersilia Open Source Initiative](https://ersilia.io) is a tech-nonprofit organization fueling sustainable research in the Global South. Ersilia's main asset is the [Ersilia Model Hub](https://github.com/ersilia-os/ersilia), an open-source repository of AI/ML models for antimicrobial drug discovery.

![Ersilia Logo](assets/Ersilia_Brand.png)
