#!/usr/bin/env bash
#
# tuimux — a TUI to open, reach, and keep awake tmux sessions across your
# tailnet over Tailscale SSH.
#
# Usage:
#   tuimux                    Launch the dashboard — this is all you normally need
#   tuimux attach [name]      Put THIS terminal into a tmux session — attach if it
#                             exists, create it otherwise (shows up in the dashboard);
#                             no name = a fresh auto-named one
#   tuimux detach             Detach THIS terminal's session — it keeps running in
#                             the background; the terminal drops back to a shell
#   tuimux autostart on|off   Auto-attach EVERY new local terminal to its own tmux
#                  |status     session (edits your shell rc); status shows the state
#   tuimux mouse on|off       Toggle tmux mouse mode — wheel scrolls the pane, not
#                  |status     shell history (persists in ~/.tmux.conf; on by default
#                             in the sessions tuimux opens)
#   tuimux init <host>        Make a remote auto-tmux on SSH login (opt-in, asks first)
#   tuimux login [host users] Show or set the SSH username(s) per host (for shared
#                             machines). "users" may be comma-separated to see several
#                             accounts' sessions on one box (first = default); no args
#                             lists. --add host user appends; --rm host [user] removes.
#   tuimux devices            List every device in the tailnet (the team fleet)
#   tuimux doctor             Check local deps + per-host reachability and remote tmux
#   tuimux -h|--help          This help
# (end of usage)
#
# Everything else (open / rename / detach / fit size / browse files / close / keep-awake) lives in the
# dashboard. This script is the engine it calls for discovery, probing, actions.
#
# Config (optional): ~/.config/tuimux/config  — see config.example for the full,
#   authoritative list of TUIMUX_* settings (hosts, logins, timeouts, terminal, …).
#
set -uo pipefail

# Public command name used when we re-invoke ourselves into a new terminal
# (set by the `tuimux` entry point); ENGINE_FILE is this script, for usage text.
SELF="${TUIMUX_BIN:-tuimux}"
ENGINE_FILE="$0"

# ----- defaults / config -----------------------------------------------------
TUIMUX_HOSTS="${TUIMUX_HOSTS:-}"
TUIMUX_LOGIN="${TUIMUX_LOGIN:-$USER}"
# Per-host SSH usernames, for shared machines where your account differs from the
# default ($USER). A space-separated list of host=user tokens, e.g.
#   TUIMUX_LOGINS="herbert=mduran nebula=mduran"
# Plain string (not an associative array) so it works on macOS's bash 3.2. Manage
# it with `tuimux login`. Unmapped hosts fall back to TUIMUX_LOGIN.
TUIMUX_LOGINS="${TUIMUX_LOGINS:-}"
TUIMUX_DEFAULT_SESSION="${TUIMUX_DEFAULT_SESSION:-main}"
TUIMUX_SSH_TIMEOUT="${TUIMUX_SSH_TIMEOUT:-5}"
# When a remote tab's connection drops (laptop slept, network changed), wait for
# the host and re-attach the same session in place. "off" closes on error instead.
TUIMUX_RECONNECT="${TUIMUX_RECONNECT:-on}"
# TERM to use for *remote* interactive sessions. Ghostty's own "xterm-ghostty"
# terminfo usually isn't installed on other machines, so propagating it makes
# remote tmux abort with "missing or unsuitable terminal" and the tab dies.
# xterm-256color is present essentially everywhere. (Local stays as-is.)
TUIMUX_REMOTE_TERM="${TUIMUX_REMOTE_TERM:-xterm-256color}"
# Pause (seconds) after opening a new tab/window before the command is sent to
# it — must cover the new shell becoming ready. Lower = snappier opens; raise it
# if the first keystrokes ever get dropped on a slower machine.
TUIMUX_SPAWN_DELAY="${TUIMUX_SPAWN_DELAY:-0.2}"
# Title the dashboard puts on its own surface (matches app.py `self.title`). A new
# tab is opened INTO this window, so "new tab" always lands beside the panel —
# never in whatever window happens to be frontmost (e.g. one you just opened).
# Keep in sync with app.py's window-self detection.
TUIMUX_SELF_TITLE="${TUIMUX_SELF_TITLE:-tuimux}"
# One-shot marker the dashboard drops right before it spawns a surface, so the
# `tuimux autostart` rc snippet knows THAT terminal was opened by tuimux (and
# already has its own attach command coming) and skips auto-attaching it.
TUIMUX_SKIP_AUTOSTART="${TUIMUX_SKIP_AUTOSTART:-$HOME/.cache/tuimux/skip-autostart}"
# Ghostty on Linux opens a tab with a plain shell and takes no command, so the
# attach command waits in this file for that shell's autostart block to run it.
TUIMUX_NEXT_TAB="${TUIMUX_NEXT_TAB:-$HOME/.cache/tuimux/next-tab}"
# Where a tab opened through Ghostty's own scripting finds its tab id, to close
# itself when its session ends (see ghostty_native_spawn / tab_close_self).
TUIMUX_TABS="${TUIMUX_TABS:-$HOME/.cache/tuimux/tabs}"

CONFIG_FILE="${TUIMUX_CONFIG:-$HOME/.config/tuimux/config}"
# shellcheck disable=SC1090
[ -f "$CONFIG_FILE" ] && . "$CONFIG_FILE"

NEW_SENTINEL="__NEW__"
NONE_SENTINEL="__NONE__"
AWAKE_SESSION="keep-awake"   # dedicated tmux session that holds the keep-awake lock

# No ControlMaster/ControlPersist multiplexing: Tailscale SSH accepts the master
# connection but then hangs every multiplexed session over it. Instead, the
# dashboard keeps one plain `ssh host sh` open per host (remote.py) and feeds it
# the scripts from `__remote`, so it pays the ~2s handshake once, not per call.
# The CLI paths here still make one connection per command.
SSH_OPTS=(-o ConnectTimeout="$TUIMUX_SSH_TIMEOUT" -o BatchMode=yes -o StrictHostKeyChecking=accept-new)

# ----- helpers ---------------------------------------------------------------
err()  { printf '\033[31m%s\033[0m\n' "$*" >&2; }
note() { printf '\033[2m%s\033[0m\n'  "$*" >&2; }
have() { command -v "$1" >/dev/null 2>&1; }
# Single-quote a string for any POSIX sh (no bash-only $'…' forms).
sh_quote() { printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\''/g")"; }
# the header of this file, from its third line to the "(end of usage)" mark
usage() { sed -n '3,/^# (end of usage)/p' "$ENGINE_FILE" | sed '$d' | sed 's/^# \{0,1\}//'; }

# ----- platform and terminal detection ---------------------------------------
# Which terminal we're running inside, normalized to a spawn driver:
#   ghostty   → drive Ghostty (its own scripting; keystrokes on an older one)
#   terminal  → drive Apple Terminal.app (AppleScript `do script`)
# Apple Terminal is the universal macOS fallback — always installed and
# scriptable — so any terminal we don't specifically recognise routes through it.
# Force a driver with TUIMUX_TERM=ghostty|terminal (e.g. for an unsupported term).
term_kind() {
  case "${TUIMUX_TERM:-${TERM_PROGRAM:-}}" in
    Ghostty|ghostty) echo ghostty ;;
    *)               echo terminal ;;   # Apple_Terminal + universal fallback
  esac
}

# Platform we open new terminal surfaces on: darwin (osascript) or linux. macOS
# drives Ghostty/Terminal.app via AppleScript; Linux launches a terminal binary.
# Override with TUIMUX_OS=darwin|linux (mirrors TUIMUX_TERM; lets the Linux paths
# be exercised from a Mac, and forces a choice on an unrecognised `uname`).
os_kind() {
  case "${TUIMUX_OS:-$(uname 2>/dev/null)}" in
    Darwin|darwin) echo darwin ;;
    *)             echo linux ;;
  esac
}

# Which Linux terminal to launch — ghostty, ptyxis (Ubuntu's default terminal),
# gnome (GNOME Terminal), custom (TUIMUX_TERM_CMD template) or generic
# (x-terminal-emulator/$TERMINAL). TUIMUX_TERM forces it; otherwise we look at the
# terminal we are actually running in, and fall back to what's on PATH. A detected
# terminal whose binary is missing is skipped, so we never launch nothing.
linux_term() {
  [ -n "${TUIMUX_TERM_CMD:-}" ] && { echo custom; return; }
  case "${TUIMUX_TERM:-}" in
    ghostty|Ghostty) echo ghostty; return ;;
    ptyxis|gnome|custom|generic) echo "$TUIMUX_TERM"; return ;;
  esac
  local t; t="$(linux_term_detect)"
  case "$t" in
    ghostty) have ghostty        && { echo ghostty; return; } ;;
    ptyxis)  have ptyxis         && { echo ptyxis;  return; } ;;
    gnome)   have gnome-terminal && { echo gnome;   return; } ;;
  esac
  if have gnome-terminal; then echo gnome
  elif have ptyxis; then echo ptyxis
  else echo generic
  fi
}

# The terminal emulator this process runs in, by walking up the process tree —
# prints ghostty, ptyxis, gnome or nothing. Environment variables can't be trusted
# for this: inside tmux they are those of whichever terminal first started the tmux
# server (a stale VTE_VERSION made every Ghostty look like GNOME Terminal). So in
# tmux we start the walk from the attached client, which lives in the real terminal.
# TUIMUX_PROC points the walk at another tree (the tests use a fake one).
linux_term_detect() {
  local proc="${TUIMUX_PROC:-/proc}" pid="$$" comm hops=0
  if [ -n "${TMUX:-}" ] && have tmux; then
    pid="$(tmux display-message -p '#{client_pid}' 2>/dev/null)"
    case "$pid" in ''|*[!0-9]*) pid="$$" ;; esac
  fi
  while [ "${pid:-0}" -gt 1 ] && [ "$hops" -lt 20 ]; do
    comm="$(cat "$proc/$pid/comm" 2>/dev/null)" || break
    case "$comm" in
      *ghostty*)       echo ghostty; return ;;   # also wrapped builds (.ghostty-wrapped)
      ptyxis*)         echo ptyxis;  return ;;
      gnome-terminal*) echo gnome;   return ;;
    esac
    pid="$(awk '$1 == "PPid:" {print $2; exit}' "$proc/$pid/status" 2>/dev/null)"
    hops=$((hops + 1))
  done
  # Not found in the tree (no /proc, or an unknown terminal): take the environment
  # as a hint, but only outside tmux, where it is this terminal's own.
  [ -n "${TMUX:-}" ] && return 0
  case "${TERM_PROGRAM:-}" in ghostty|Ghostty) echo ghostty; return ;; esac
  if [ -n "${GHOSTTY_RESOURCES_DIR:-}" ]; then echo ghostty
  elif [ -n "${GNOME_TERMINAL_SCREEN:-}" ]; then echo gnome
  fi
}

# X11 vs Wayland — decides whether jump-to-window / window-listing are possible at
# all (X11: best-effort via wmctrl; Wayland: the compositor blocks cross-window control).
linux_display() {
  case "${XDG_SESSION_TYPE:-}" in
    wayland) echo wayland; return ;;
    x11)     echo x11; return ;;
  esac
  [ -n "${WAYLAND_DISPLAY:-}" ] && { echo wayland; return; }
  echo x11
}

# ----- tailnet and fleet -----------------------------------------------------
# `tailscale status`/`ip` memoized per invocation via env vars. A single __hosts
# otherwise shells out to tailscale ~16 times (discover + offline + once per host
# via self_host); hosts_data fills this cache so its command-substitution
# subshells reuse one snapshot. Other entry points just call tailscale directly.
ts_status() {
  [ -n "${_TUIMUX_TS_STATUS+x}" ] && { printf '%s' "$_TUIMUX_TS_STATUS"; return; }
  tailscale status 2>/dev/null
}
# Whether Tailscale can show us the tailnet: "ok", or why not ("logged out":
# never signed in, or its key expired; "stopped"; "missing"). The dashboard
# asks when it sees no computer but this one, to say why.
ts_state() {
  have tailscale || { echo missing; return; }
  case "$(tailscale status 2>&1 | head -n 1)" in
    "Logged out."*)            echo "logged out" ;;
    "Tailscale is stopped."*)  echo stopped ;;
    *)                         echo ok ;;
  esac
}
ts_ip() {
  [ -n "${_TUIMUX_TS_IP+x}" ] && { printf '%s' "$_TUIMUX_TS_IP"; return; }
  tailscale ip -4 2>/dev/null | head -1
}

# This machine's tailnet hostname. The dashboard already learned it during host
# discovery and passes it back as TUIMUX_SELF_HOST, which lets every probe skip
# the tailscale lookups below; we only compute it when that hint is absent.
self_host() {
  if [ -n "${TUIMUX_SELF_HOST:-}" ]; then printf '%s' "$TUIMUX_SELF_HOST"; return; fi
  local ip name
  ip="$(ts_ip)"
  name="$(ts_status | awk -v ip="$ip" '$1==ip {print $2; exit}')"
  [ -n "$name" ] || name="$(hostname -s 2>/dev/null)"
  printf '%s' "$name"
}
is_local() { [ "$1" = "$(self_host)" ]; }

# Canonical tailnet fleet: every device name, sorted — the same absolute, stable
# ordering on every machine and for every teammate, so a host's accent colour is
# identical everywhere. Derived from one place (here) and exposed to the dashboard
# as a hosts_data column, so the UI and the tmux status bar can never disagree.
fleet_order() {
  [ -n "${_TUIMUX_FLEET_ORDER+x}" ] && { printf '%s' "$_TUIMUX_FLEET_ORDER"; return; }
  ts_status | awk '$1 ~ /^[0-9]/ && NF>=2 {print $2}' | LC_ALL=C sort -u
}
# 0-based position of a host in the fleet ordering (or the count, i.e. "past the
# end", for a name not in the tailnet — e.g. a TUIMUX_HOSTS-only entry).
fleet_index() {
  local h="$1" i=0 name
  while IFS= read -r name; do
    [ "$name" = "$h" ] && { printf '%d' "$i"; return; }
    i=$((i + 1))
  done <<EOF
$(fleet_order)
EOF
  printf '%d' "$i"
}

# Stable per-machine accent colour. This machine is always teal; every other host
# gets its own distinct hue from its fleet index (golden-angle stepping around the
# colour wheel → adjacent machines look clearly different, and a given host is the
# same colour everywhere). The dashboard reuses this exact value (hosts_data color
# column), so a session's tmux status bar always matches its row.
TEAL="#34d8b1"   # the local machine's fixed accent (single source of truth)
# Bright accent for a given 0-based fleet index (golden-angle hue).
color_for_index() {
  awk -v i="$1" '
    function abs(x) { return x < 0 ? -x : x }
    BEGIN {
      # Golden-angle hue over a 300° arc, then skip a 60° band around the local
      # machine'"'"'s fixed teal (~166°) so no remote host is a confusable near-teal.
      H = i * 137.508; H = H - int(H / 300) * 300
      if (H >= 136) H = H + 60
      S = 0.62; L = 0.66                            # tuned for dark text on the bar
      C = (1 - abs(2 * L - 1)) * S
      Hp = H / 60.0
      X = C * (1 - abs((Hp - 2 * int(Hp / 2)) - 1))
      m = L - C / 2
      if      (Hp < 1) { r = C; g = X; b = 0 }
      else if (Hp < 2) { r = X; g = C; b = 0 }
      else if (Hp < 3) { r = 0; g = C; b = X }
      else if (Hp < 4) { r = 0; g = X; b = C }
      else if (Hp < 5) { r = X; g = 0; b = C }
      else             { r = C; g = 0; b = X }
      printf "#%02x%02x%02x", int((r+m)*255+0.5), int((g+m)*255+0.5), int((b+m)*255+0.5)
    }'
}
host_color() {
  is_local "$1" && { printf '%s' "$TEAL"; return; }
  color_for_index "$(fleet_index "$1")"
}

# ----- tmux styling and session names ----------------------------------------
# tmux options tuimux sets on every session it drives, as tmux commands to put in
# front of the one that opens the session: `tmux $(tmux_opts)new -A -s name`.
# They must share that invocation: a separate `tmux set` only reaches a running
# server, so on a host with no session yet it failed and the first session came up
# with tmux's defaults — no title, no colour. set-titles makes window titles match
# the dashboard's "open in" detection; mouse on so the trackpad scrolls tmux's
# scrollback and selects text — without it, being wrapped in tmux hides the
# terminal's own scrollback and scrolling does nothing. (Hold Shift to bypass
# tmux and use the terminal's native selection.) `tuimux mouse off` on this
# computer turns it off, for every session opened from here. The `hyperlinks`
# terminal feature lets OSC 8 links reach your local terminal, so you can Cmd+click
# them from a remote pane (tmux >= 3.4; -q ignores it on older tmux, and the fixed
# array index keeps repeated attaches from piling up entries). Kept in one place
# so the attach, new, and routine paths can't drift apart.
tmux_opts() {
  printf '%s' "set -g set-titles on \\; set -g set-titles-string '#S · #W' \\; set -g mouse $(mouse_state) \\; set -sq 'terminal-features[100]' '*:hyperlinks' \\; "
}

# tmux commands that tint the status bar with the host's accent + a name label,
# so once you're attached you can see at a glance which machine you're on. Same
# form as tmux_opts: commands for the invocation that opens the session.
status_style() {
  local host="$1" login="${2:-}" label="$1"
  # show the login in the bar only when it isn't the default — the accent colour is
  # per-host, so this is what tells two attaches to one host as different users apart.
  [ -n "$login" ] && [ "$login" != "$TUIMUX_LOGIN" ] && label="$host · $login"
  printf "set -g status-style 'bg=%s,fg=#16161e' \\\\; set -g status-left ' #[bold]%s#[nobold] ' \\\\; set -g status-left-length 40 \\\\; " \
    "$(host_color "$host")" "$label"
}

# Docker-style random name:  <adjective>-<scientist>  (e.g. happy-curie).
# Big pools (~115 × ~150 ≈ 17k combos) so names rarely repeat or look alike.
docker_name() {
  local adj=(
    admiring adoring adventurous affectionate agitated amazing awesome blissful
    bold boring brave bright bubbly busy calm charming cheerful clever cool
    compassionate competent confident cosmic cranky crafty crazy curious daring
    dazzling determined distracted dreamy eager ecstatic elated elegant eloquent
    epic exciting fearless fervent festive fierce flamboyant focused friendly
    frosty funny gallant gentle gifted gleaming goofy gracious happy hardy
    heuristic hopeful hungry infallible inspiring jolly jovial joyful keen kind
    laughing lively loving lucid luminous magical mellow merry mighty modest
    musing mystic nifty nimble nostalgic objective optimistic peaceful pensive
    playful practical precious quirky quizzical radiant relaxed reverent rustic
    sage serene sharp shiny silly sleepy snappy spirited stoic sturdy sunny sweet
    tender thirsty trusty upbeat vibrant vigilant vigorous vivid witty wizardly
    wonderful youthful zealous zen zesty
  )
  local sci=(
    agnesi archimedes aryabhata babbage banach bardeen bartik bassi bell bohr
    booth bose boyd brahmagupta brattain brown buck cannon carson cartwright cerf
    chandra chaplygin chatelet chebyshev clarke cohen colden cori cray curie
    darwin davinci dewdney dhawan diffie dijkstra dirac driscoll easley edison
    einstein elion ellis engelbart euclid euler faraday fermat fermi feynman
    franklin gagarin galileo galois gates gauss germain goldberg goodall gould
    greider hamilton hawking heisenberg hertz hodgkin hoover hopper hypatia
    jackson jang jemison jennings jepsen johnson jones kalam kapitsa kare keller
    kepler khorana kilby kirch knuth lamarr lamport leakey leavitt lederberg
    lehmann lewin liskov lovelace lumiere maxwell mayer mccarthy mcclintock
    mclean meitner mendel mendeleev merkle mestorf moore morse moser nash newton
    nightingale nobel noether noyce ohm pare pascal pasteur payne perlman pike
    poincare ptolemy raman ramanujan rhodes ride ritchie robinson roentgen rubin
    saha sammet satoshi shamir shannon shaw shirley shockley snyder solomon spence
    sutherland swanson swartz tesla thompson torvalds turing vaughan villani volta
    wescoff wilbur wiles williams wilson wing wozniak wright wu yalow yonath
  )
  printf '%s-%s' "${adj[RANDOM % ${#adj[@]}]}" "${sci[RANDOM % ${#sci[@]}]}"
}

# ----- logins and ssh --------------------------------------------------------
# The PRIMARY SSH username for a host: the first user of its explicit TUIMUX_LOGINS
# mapping if any, else the global TUIMUX_LOGIN ($USER). A mapping's value may be a
# comma-list ("user1,user2") of accounts to probe on that host; the first is the
# connect-as default, so we slice it off here (tokens are "host=user[,user...]").
login_for() {
  local m; m="$(mapping_for "$1")"
  [ -n "$m" ] && printf '%s' "${m%%,*}" || printf '%s' "$TUIMUX_LOGIN"
}

# Every SSH login to probe on a host, one per line, primary first: the mapped
# comma-list expanded if the host has a mapping, else the single default login.
# Each host's tmux server is per-user, so this is the fan-out the dashboard walks.
logins_for() {
  local m; m="$(mapping_for "$1")"
  if [ -n "$m" ]; then
    printf '%s' "$m" | tr ',' '\n' | sed '/^$/d'
  else
    printf '%s\n' "$TUIMUX_LOGIN"
  fi
}

# The EXPLICIT mapped login for a host, or empty if it has none. Unlike login_for
# this never falls back to $USER — the dashboard uses the emptiness to tell a real
# mapping ("connect as gturon") apart from the default.
mapping_for() {
  local host="$1" tok
  for tok in $TUIMUX_LOGINS; do
    case "$tok" in "$host="?*) printf '%s' "${tok#*=}"; return ;; esac
  done
}

# True when ssh can turn a host's name into an address. Asks ssh for the target it
# would really use, so a HostName in ~/.ssh/config counts, and leaves ProxyJump /
# ProxyCommand hosts alone (their name is resolved elsewhere). The lookup is capped
# at 2s: a resolver that hangs counts as "does not resolve".
host_resolves() {
  local target
  have python3 || return 0
  target="$(ssh -G "$1" 2>/dev/null | awk '
    $1=="hostname" { h=$2 }
    ($1=="proxyjump" || $1=="proxycommand") && $2!="none" { proxied=1 }
    END { print (proxied ? "" : h) }')"
  [ -n "$target" ] || return 0
  python3 -c '
import os, socket, sys, threading
def look():
    try:
        socket.getaddrinfo(sys.argv[1], None)
    except OSError:
        os._exit(1)
    os._exit(0)
threading.Thread(target=look, daemon=True).start()
threading.Event().wait(2)
os._exit(1)' "$target" 2>/dev/null
}

# Extra ssh options, one per line, that reach a host by its Tailscale IP when its
# name doesn't resolve (MagicDNS off or broken) — tailscale already told us the
# address. HostKeyAlias keeps known_hosts keyed by the name. Empty when the name
# resolves or the host isn't in the tailnet, so working setups are untouched.
ssh_host_opts() {
  local host="$1" ip
  [ -n "$host" ] || return 0
  host_resolves "$host" && return 0
  ip="$(ts_status | awk -v n="$host" '$1 ~ /^[0-9]/ && $2==n {print $1; exit}')"
  [ -n "$ip" ] && printf '%s\n' -o "HostName=$ip" -o "HostKeyAlias=$host"
  return 0
}

# Run a command string on a host as a SPECIFIC login — locally if it's this
# machine (the login is irrelevant to a local shell), else over SSH as that user.
# The dashboard probes the same host as several users, so the login is explicit.
rssh_as() {
  local login="$1" host="$2"; shift 2
  if is_local "$host"; then sh -c "$*"
  else
    # unquoted on purpose: the options hold no spaces or globs
    # shellcheck disable=SC2046
    ssh "${SSH_OPTS[@]}" $(ssh_host_opts "$host") "$login@$host" "$*"
  fi
}

# Convenience wrapper: run on a host as its PRIMARY login (login_for). Used by the
# host-only CLI paths (init, doctor probe) that don't carry an explicit login.
rssh() {
  local host="$1"; shift
  rssh_as "$(login_for "$host")" "$host" "$@"
}

# Abort unless $1 is one of your currently-reachable machines.
require_reachable_host() {
  local only="$1" hosts
  [ -n "$only" ] || return 1
  hosts="$(discover_hosts)" || exit 1
  printf '%s\n' "$hosts" | grep -qx "$only" && return 0
  err "host '$only' is not in your reachable set:"; printf '%s\n' "$hosts" >&2; exit 1
}

# ----- discovery -------------------------------------------------------------
# Discover reachable peers: this machine first, then EVERY online tailnet peer
# (any owner). Ownership no longer gates inclusion — the dashboard decides what to
# SHOW per scope (access-based "mine" vs the full "org" fleet); discovery just
# enumerates candidates so each online compute host can be SSH-probed to learn
# whether you can actually log in.
discover_hosts() {
  if [ -n "$TUIMUX_HOSTS" ]; then
    printf '%s\n' $TUIMUX_HOSTS
    return
  fi
  have tailscale || { err "tailscale not found"; return 1; }
  local self_ip
  self_ip="$(ts_ip)"
  [ -n "$self_ip" ] || { err "could not determine this machine's tailscale IP"; return 1; }
  printf '%s\n' "$(self_host)"           # this machine first — always reachable
  ts_status | awk -v ip="$self_ip" '
    $1 ~ /^[0-9]/ && $1!=ip && $0 !~ /offline/ { print $2 }'
}

# Every tailnet machine (any owner) Tailscale currently reports as offline, with
# elapsed time:  host \t <last-seen text, e.g. "2h ago">  (may be empty if unknown).
# Empty when TUIMUX_HOSTS pins the set (we can't tell which are down) — those fall
# back to showing offline via a failed probe instead.
offline_hosts() {
  [ -n "$TUIMUX_HOSTS" ] && return 0
  have tailscale || return 0
  local self_ip
  self_ip="$(ts_ip)"
  [ -n "$self_ip" ] || return 0
  ts_status | awk -v ip="$self_ip" '
    $1 ~ /^[0-9]/ && $1!=ip && /offline/ {
      seen=""; n2=index($0, "last seen ")
      if (n2>0) { seen=substr($0, n2+10); sub(/[[:space:]]+$/, "", seen) }
      print $2 "\t" seen
    }'
}

# Tailnet owner of a host (column 3, e.g. "arnau@"), trailing '@' stripped for
# display. Empty if the host isn't in the snapshot.
host_owner() {
  ts_status | awk -v n="$1" '$2==n {o=$3; sub(/@$/,"",o); print o; exit}'
}

# ----- session probe ---------------------------------------------------------
# Remote probe: list sessions (S|…) plus which sessions are running Claude (C|…).
# Claude shows up as a `claude` process under a pane's shell. One `ps` listing is
# joined against the pane pids in awk (a per-pane pgrep/ps loop cost ~0.1s per
# pane), then only the Claude panes are captured — all in one SSH round-trip.
REMOTE_PROBE='command -v tmux >/dev/null 2>&1 || { echo __NOTMUX__; exit 0; }
tmux list-sessions -F "S|#{session_name}|#{?session_attached,1,0}|#{session_windows}|#{pane_current_path}|#{pane_current_command}|#{session_created}" 2>/dev/null
tmux list-windows -a -F "W|#{session_name}|#{window_index}|#{window_name}|#{?window_active,1,0}" 2>/dev/null
tmux list-clients -F "L|#{client_session}|#{client_termname}" 2>/dev/null
{ tmux list-panes -a -F "P #{pane_pid} #{pane_id} #{session_name}" 2>/dev/null
  ps -Ao ppid=,comm= 2>/dev/null; } | awk '\''
  # pane lines come first: pane pid -> "pane_id session" (the name may have spaces)
  $1 == "P" { r = $0; sub(/^P [^ ]+ /, "", r); pane[$2] = r; next }
  # then every process: the first claude child of a pane marks that pane
  ($1 in pane) && !($1 in seen) { c = $0; sub(/^ *[0-9]+ +/, "", c)
    if (c ~ /claude/) { seen[$1] = 1; print pane[$1] } }
'\'' | while read -r pane s; do
  echo "C|$s"
  # Three states from the visible pane:
  #   running — "esc to interrupt" shows only while Claude is generating
  #   waiting — an approval/question prompt is on screen expecting the user
  #   idle    — Claude is up but nothing is happening (finished, at the box)
  cap="$(tmux capture-pane -p -t "$pane" 2>/dev/null)"
  if printf "%s\n" "$cap" | grep -qi "esc to interrupt"; then
    echo "A|$s|running"
  elif printf "%s\n" "$cap" | grep -qiE "Do you want|Would you like|Enter to confirm|❯[[:space:]]*[0-9]|\(y/n\)"; then
    echo "A|$s|waiting"
  else
    echo "A|$s|idle"
  fi
done
true'

# Remote capacity read: how loaded a computer is, for its header row. Raw
# records only (the dashboard formats them), Linux or macOS, always exits 0:
#   CPU|<cores>|<1-minute load>          MEM|<used MiB>|<total MiB>
#   GPU|<name>|<util %>|<used MiB>|<total MiB>   one per NVIDIA GPU
#   CHIP|<cpu brand>                     macOS only (names the Apple GPU too)
# Run on its own slower cadence (TUIMUX_CAPACITY_EVERY), not with the probe:
# nvidia-smi can take a second.
REMOTE_CAPACITY='if [ -r /proc/loadavg ]; then
  read -r tuimux_load tuimux_rest < /proc/loadavg
  echo "CPU|$(getconf _NPROCESSORS_ONLN 2>/dev/null)|$tuimux_load"
  awk '\''/^MemTotal:/ { t = $2 } /^MemAvailable:/ { a = $2 }
    END { if (t) printf "MEM|%d|%d\n", (t - a) / 1024, t / 1024 }'\'' /proc/meminfo 2>/dev/null
else
  echo "CPU|$(sysctl -n hw.ncpu 2>/dev/null)|$(LC_ALL=C sysctl -n vm.loadavg 2>/dev/null | awk '\''{ print $2 }'\'')"
  vm_stat 2>/dev/null | awk -v t="$(sysctl -n hw.memsize 2>/dev/null)" '\''
    /page size of/ { for (i = 1; i <= NF; i++) if ($i ~ /^[0-9]+$/) ps = $i }
    /^Pages active/ { a = $NF } /^Pages wired down/ { w = $NF }
    /occupied by compressor/ { c = $NF }
    END { if (t && ps) printf "MEM|%d|%d\n", (a + w + c) * ps / 1048576, t / 1048576 }'\''
  echo "CHIP|$(sysctl -n machdep.cpu.brand_string 2>/dev/null)"
fi
command -v nvidia-smi >/dev/null 2>&1 &&
  nvidia-smi --query-gpu=name,utilization.gpu,memory.used,memory.total \
    --format=csv,noheader,nounits 2>/dev/null |
  awk -F", *" '\''{ print "GPU|" $1 "|" $2 "|" $3 "|" $4 }'\''
true'

# ----- machine-readable backend for the Textual UI ---------------------------
# List (machine, login) rows, tab-separated:
#   host \t islocal \t status \t lastseen \t kind \t owner \t mapping \t probe \t color \t login \t primary \t relay
#   relay   the Tailscale relay an online host is reached through (e.g. "par"),
#           empty for a direct link: a relayed computer is a slow one
#   kind    "compute" (we SSH into it) or "consumer" (phone/tablet — status only)
#   owner   tailnet owner login handle (e.g. "miquel"); the UI shows it as
#           "miquel@". For the org-fleet view + the OWNER column.
#   mapping this row's login when the host is explicitly mapped, else empty (lets
#           the UI tell a real per-host login from the default)
#   probe   1 if tuimux should SSH-probe it: every online computer, a teammate's
#           too (that is how it learns which ones you can use); 0 for an offline
#           one and for phones and tablets
#   color   the machine's accent (host_color) — UI uses it so the tmux bar matches
#   login   the SSH username THIS row connects as (a host with several mapped users
#           fans out to one row per user, each its own tmux server / session set)
#   primary 1 for the host's first/only login (draw the header once), 0 for extras
# Self leads; Tailscale-offline ones follow; the dashboard re-sorts consumers last.
# hostname<TAB>tag for every tagged node, read from the JSON status (plain status
# only shows the generic "tagged-devices" for these). First tag wins (e.g.
# "tag:dev"). Only called when plain status actually contains a tagged device, so
# tag-free tailnets never pay for the extra `tailscale status --json`.
tag_labels() {
  have tailscale || return 0
  tailscale status --json 2>/dev/null | python3 -c '
import sys, json
try:
    d = json.load(sys.stdin)
except Exception:
    sys.exit(0)
def emit(node):
    if not node:
        return
    dns = (node.get("DNSName") or "").split(".")[0]
    tags = node.get("Tags") or []
    if dns and tags:
        print(dns + "\t" + tags[0])
emit(d.get("Self"))
for p in (d.get("Peer") or {}).values():
    emit(p)
' 2>/dev/null
}

hosts_data() {
  local me myowner
  # One tailscale snapshot + fleet ordering for the whole call, cached in the
  # environment so discover_hosts/offline_hosts/self_host/host_owner reuse them
  # instead of re-shelling tailscale. The per-host classification, colouring and
  # login resolution then happen in a SINGLE awk pass over that snapshot (rather
  # than ~5 subprocesses per host), keyed off the exported caches via ENVIRON.
  export _TUIMUX_TS_STATUS _TUIMUX_TS_IP _TUIMUX_FLEET_ORDER _TUIMUX_ONLINE _TUIMUX_OFFLINE _TUIMUX_TS_TAGS
  _TUIMUX_TS_STATUS="$(tailscale status 2>/dev/null)"
  _TUIMUX_TS_IP="$(tailscale ip -4 2>/dev/null | head -1)"
  _TUIMUX_FLEET_ORDER="$(fleet_order)"
  # real tag labels (tag:dev …) for tagged devices — only when some exist
  _TUIMUX_TS_TAGS=""
  case "$_TUIMUX_TS_STATUS" in *tagged-devices*) _TUIMUX_TS_TAGS="$(tag_labels)" ;; esac
  _TUIMUX_ONLINE="$(discover_hosts)" || return 1
  me="$(self_host)"
  myowner="$(host_owner "$me")"
  _TUIMUX_OFFLINE="$(offline_hosts)"
  awk -v self="$me" -v myowner="$myowner" -v deflogin="$TUIMUX_LOGIN" \
      -v logins="$TUIMUX_LOGINS" -v teal="$TEAL" '
    function abso(x) { return x < 0 ? -x : x }
    # Golden-angle accent for a fleet index — identical math to color_for_index
    # (300 deg arc, skipping a 60 deg band around the local teal ~166 deg).
    function hsl(i,   H,S,L,C,Hp,X,m,r,g,b) {
      H = i * 137.508; H = H - int(H / 300) * 300
      if (H >= 136) H = H + 60
      S = 0.62; L = 0.66
      C = (1 - abso(2*L - 1)) * S; Hp = H / 60.0
      X = C * (1 - abso((Hp - 2*int(Hp/2)) - 1)); m = L - C/2
      if      (Hp < 1) { r=C; g=X; b=0 } else if (Hp < 2) { r=X; g=C; b=0 }
      else if (Hp < 3) { r=0; g=C; b=X } else if (Hp < 4) { r=0; g=X; b=C }
      else if (Hp < 5) { r=X; g=0; b=C } else             { r=C; g=0; b=X }
      return sprintf("#%02x%02x%02x", int((r+m)*255+0.5), int((g+m)*255+0.5), int((b+m)*255+0.5))
    }
    function emit(h, islocal, status, seen,   kind, ownshort, color, probe, i, nlog, arr, lg, mapping) {
      kind = (OS[h]=="ios" || OS[h]=="android" || OS[h]=="androidtv" || OS[h]=="tvos") ? "consumer" : "compute"
      ownshort = (h in OWN && OWN[h] != "") ? OWN[h] : myowner          # owner login handle (UI shows it as "@")
      # tagged nodes report the generic "tagged-devices" as owner — swap in the real
      # tag (e.g. "tag:dev") when we have it from the JSON status.
      if (ownshort == "tagged-devices" && (h in TAGS)) ownshort = TAGS[h]
      color = islocal ? teal : hsl(IDX[h])
      # every online compute host is probeable — we SSH-probe teammate boxes too, to
      # learn whether you can log in (the app then shows only the reachable ones by
      # default). consumers (phones) and offline hosts are never contacted.
      probe = (status == "offline" || kind != "compute") ? 0 : 1
      # Fan out over the mapped login list ONLY for a reachable remote compute host
      # we actually probe. Offline / consumer / org-no-account / local hosts stay a
      # single row on the primary login (never contacted as the extra users anyway).
      if (status != "offline" && kind == "compute" && probe == 1 && !islocal && (h in LG))
        nlog = split(LG[h], arr, ",")
      else { nlog = 1; arr[1] = (h in LG) ? LG_FIRST[h] : deflogin }
      for (i = 1; i <= nlog; i++) {
        lg = arr[i]; if (lg == "") continue
        mapping = (h in LG) ? lg : ""
        printf "%s\t%d\t%s\t%s\t%s\t%s\t%s\t%d\t%s\t%s\t%d\t%s\n", \
          h, islocal, status, seen, kind, ownshort, mapping, probe, color, lg, (i==1 ? 1 : 0), \
          (status == "online" && (h in RELAY)) ? RELAY[h] : ""
      }
    }
    BEGIN {
      n = split(ENVIRON["_TUIMUX_FLEET_ORDER"], F, "\n")
      for (i=1; i<=n; i++) if (F[i] != "") IDX[F[i]] = i - 1
      m = split(ENVIRON["_TUIMUX_TS_STATUS"], S, "\n")
      for (i=1; i<=m; i++) {
        c = split(S[i], f, /[ \t]+/)
        if (c >= 4) { o = f[3]; sub(/@$/, "", o); OWN[f[2]] = o; OS[f[2]] = tolower(f[4]) }
        # "active; relay "par", tx …": reached through a relay, not directly
        if (c >= 4 && match(S[i], /relay "[^"]+"/)) RELAY[f[2]] = substr(S[i], RSTART + 7, RLENGTH - 8)
      }
      # host -> real tag (tag:dev …) for tagged devices, from tag_labels
      mt = split(ENVIRON["_TUIMUX_TS_TAGS"], TL, "\n")
      for (i=1; i<=mt; i++) {
        if (TL[i] == "") continue
        tt = index(TL[i], "\t")
        if (tt > 0) TAGS[substr(TL[i],1,tt-1)] = substr(TL[i],tt+1)
      }
      p = split(logins, Lk, /[ \t]+/)
      for (i=1; i<=p; i++) {
        e = index(Lk[i], "=")
        if (e > 1 && length(Lk[i]) > e) {
          hk = substr(Lk[i],1,e-1); vv = substr(Lk[i],e+1)
          LG[hk] = vv
          cp = index(vv, ","); LG_FIRST[hk] = (cp > 0) ? substr(vv,1,cp-1) : vv  # primary login
        }
      }
      no = split(ENVIRON["_TUIMUX_ONLINE"], ON, "\n")
      for (i=1; i<=no; i++) { h = ON[i]; if (h == "") continue; emit(h, (h==self)?1:0, "online", "") }
      nf = split(ENVIRON["_TUIMUX_OFFLINE"], OFL, "\n")
      for (i=1; i<=nf; i++) {
        if (OFL[i] == "") continue
        t = index(OFL[i], "\t")
        if (t > 0) { nm = substr(OFL[i],1,t-1); sn = substr(OFL[i],t+1) } else { nm = OFL[i]; sn = "" }
        emit(nm, 0, "offline", sn)
      }
    }
  ' </dev/null
}

# Raw probe output for one host (S|/W|/L|/A|/C| lines); first line OK or UNREACHABLE.
probe_host() {
  local host="$1" login="$2" out
  if out="$(rssh_as "$login" "$host" "$REMOTE_PROBE" 2>/dev/null)"; then printf 'OK\n%s\n' "$out"; else echo UNREACHABLE; fi
}

# Read-only snapshot of a session's active pane, for the dashboard's live preview.
# `-p` → stdout, `-e` → keep colour escapes (the UI renders them). Non-intrusive;
# empty output if the session/host is gone. Local via sh, remote via Tailscale SSH.
peek_pane() {
  local host="$1" login="$2" session="$3"
  [ -n "$host" ] && [ -n "$session" ] || return 0
  rssh_as "$login" "$host" "$(remote_script peek "$session")"
}

# The shell script each remote dashboard action runs on its host. One place for
# them, shared by the engine's own commands and `__remote` (which prints the
# script so the dashboard can run it over its persistent per-host shell).
# Unknown kinds print nothing and fail.

# ----- file browser scripts --------------------------------------------------
# A path as the remote shell should see it: "~" and "~/x" expand to the remote
# $HOME, anything else is quoted as it is.
remote_path() {
  case "${1:-}" in
    ""|"~") printf '"$HOME"' ;;
    "~/"*)  printf '"$HOME"/%s' "$(sh_quote "${1#\~/}")" ;;
    *)      sh_quote "$1" ;;
  esac
}

# The file browser's reads (after a `cd` / `f=` line from remote_script). They
# answer "__ERR__ <why>" instead of failing, so the dashboard can say why.
# ls: the folder's real path, then type|size|mtime|./name per entry (the name
# last: it may hold a "|"). stat's flags differ between GNU and BSD (macOS).
REMOTE_LS='printf "__DIR__ %s\n" "$(pwd -P)"
printf "__HOME__ %s\n" "$(cd "$HOME" 2>/dev/null && pwd -P)"
if stat -c %s . >/dev/null 2>&1; then o=-c f="%F|%s|%Y|%n"; else o=-f f="%HT|%z|%m|%N"; fi
find . -mindepth 1 -maxdepth 1 -exec stat -L "$o" "$f" {} + 2>/dev/null | head -n 5000'
# head: the start of a text file, or __BIN__ when its first bytes hold a NUL.
REMOTE_HEAD='[ -f "$f" ] && [ -r "$f" ] || { echo "__ERR__ cannot read this file"; exit 0; }
a=$(head -c 8192 "$f" | wc -c); b=$(head -c 8192 "$f" | LC_ALL=C tr -d "\000" | wc -c)
[ $a -eq $b ] || { echo __BIN__; exit 0; }
head -c 65536 "$f" | head -n 200'
# b64: a whole file as base64, the one encoding that survives a text channel.
REMOTE_B64='[ -f "$f" ] && [ -r "$f" ] || { echo "__ERR__ cannot read this file"; exit 0; }
base64 < "$f" 2>/dev/null || openssl base64 -in "$f"'
# thumb: a picture no larger than $m pixels, made on the remote so that only a
# small file crosses a slow link. Prints "__DIM__ <width> <height>" (the
# original's) and the copy as base64: a PNG, or with q=best a JPEG when that is
# smaller and the picture has no transparency to lose (a photo; a plot stays
# PNG). It tries sips (macOS), then Python with Pillow, then ImageMagick;
# "__NOTHUMB__ tool" says the computer has none of them, "__NOTHUMB__ file"
# that they couldn't read this file.
REMOTE_THUMB=$(cat <<'TUIMUX_THUMB'
[ -f "$f" ] && [ -r "$f" ] || { echo "__ERR__ cannot read this file"; exit 0; }
t=$(mktemp "${TMPDIR:-/tmp}/tuimux-thumb.XXXXXX") || { echo "__NOTHUMB__ tool"; exit 0; }
o="$t.png"; j="$t.jpg"; trap 'rm -f "$t" "$o" "$j"' EXIT
tool= dim=
if command -v sips >/dev/null 2>&1; then
  tool=1
  dim=$(sips -g pixelWidth -g pixelHeight "$f" 2>/dev/null | awk '/pixelWidth/{w=$2} /pixelHeight/{h=$2} END{if (w+0 > 0 && h+0 > 0) print w, h}')
  if [ -n "$dim" ]; then
    # -Z would enlarge a smaller picture, so only shrink
    if [ "${dim% *}" -gt "$m" ] || [ "${dim#* }" -gt "$m" ]; then z="-Z $m"; else z=; fi
    sips $z -s format png "$f" --out "$o" >/dev/null 2>&1 || dim=
    if [ -n "$dim" ] && [ "$q" = best ] && sips -g hasAlpha "$f" 2>/dev/null | grep -q "hasAlpha: no"; then
      sips $z -s format jpeg -s formatOptions 90 "$f" --out "$j" >/dev/null 2>&1
    fi
  fi
fi
if [ -z "$dim" ]; then
  for p in python3 "$HOME/miniconda3/bin/python" "$HOME/miniforge3/bin/python" "$HOME/anaconda3/bin/python"; do
    command -v "$p" >/dev/null 2>&1 && "$p" -c "import PIL" 2>/dev/null || continue
    tool=1
    dim=$("$p" -c '
import sys
from PIL import Image
im = Image.open(sys.argv[1])
print(im.width, im.height)
im.thumbnail((int(sys.argv[3]),) * 2)
if im.mode not in ("RGB", "RGBA", "L", "LA", "P"):
    im = im.convert("RGBA")
im.save(sys.argv[2], "PNG")
if sys.argv[5] == "best" and im.mode in ("RGB", "L") and "transparency" not in im.info:
    im.save(sys.argv[4], "JPEG", quality=90)
' "$f" "$o" "$m" "$j" "$q" 2>/dev/null) || dim=
    break
  done
fi
if [ -z "$dim" ]; then
  for c in magick convert; do
    command -v "$c" >/dev/null 2>&1 || continue
    tool=1
    dim=$("$c" "$f[0]" -format "%w %h" -write info:- -thumbnail "${m}x${m}>" "png:$o" 2>/dev/null) || dim=
    break
  done
fi
if [ -z "$dim" ] || [ ! -s "$o" ]; then
  if [ -n "$tool" ]; then echo "__NOTHUMB__ file"; else echo "__NOTHUMB__ tool"; fi
  exit 0
fi
s="$o"; if [ -s "$j" ] && [ "$(wc -c < "$j")" -lt "$(wc -c < "$o")" ]; then s="$j"; fi
echo "__DIM__ $dim"
base64 < "$s" 2>/dev/null || openssl base64 -in "$s"
TUIMUX_THUMB
)

# ----- remote scripts, by kind -----------------------------------------------
remote_script() {
  local kind="${1:-}"; shift
  case "$kind" in
    probe)  printf '%s' "$REMOTE_PROBE" ;;
    capacity) printf '%s' "$REMOTE_CAPACITY" ;;
    peek)   printf "tmux capture-pane -p -e -t '%s' 2>/dev/null" "${1:-}" ;;
    # the pane's text with its scrollback, wrapped lines joined (-J) so a long URL
    # stays in one piece; no colour escapes. The dashboard's `l` key reads it.
    links)  printf "tmux capture-pane -p -J -S -%s -t '%s' 2>/dev/null" "${TUIMUX_LINKS_LINES:-500}" "${1:-}" ;;
    detach) printf "tmux detach-client -s '%s' 2>/dev/null" "${1:-}" ;;
    kill)   printf "tmux kill-session -t '%s' 2>/dev/null" "${1:-}" ;;
    rename) printf "tmux rename-session -t '%s' '%s'" "${1:-}" "${2:-}" ;;
    # let a session take the size of the terminal that uses it: `resize-window`
    # (run by anything inside it) pins a window to one size, which then shows as an
    # inset surrounded by dots in every terminal of another size. Clear that pin on
    # each of its windows; tmux then follows the terminal that attached or typed last.
    fit)    printf "tmux set -gq window-size latest; tmux list-windows -t '=%s' -F '#{window_id}' 2>/dev/null | xargs -I{} tmux set -wqu -t {} window-size" "${1:-}" ;;
    awake)  awake_toggle_script ;;
    launch) launch_script "$@" ;;
    # what the routine's claude wrote about its run (empty if nothing), after an
    # "__EXIT__ <code>" line when it ran unattended
    outcome) printf 'd="$HOME/.cache/tuimux/routines"; [ -f "$d/%s.exit" ] && printf "__EXIT__ %%s\\n" "$(cat "$d/%s.exit")"; cat "$d/%s.outcome" 2>/dev/null; true' "${1:-}" "${1:-}" "${1:-}" ;;
    claude_check) claude_check_script ;;
    # the file browser: list a folder, read the start of a file, fetch a file
    ls)     printf 'cd %s 2>/dev/null || { echo "__ERR__ cannot open this folder"; exit 0; }\n%s' "$(remote_path "${1:-}")" "$REMOTE_LS" ;;
    head)   printf 'f=%s\n%s' "$(remote_path "${1:-}")" "$REMOTE_HEAD" ;;
    b64)    printf 'f=%s\n%s' "$(remote_path "${1:-}")" "$REMOTE_B64" ;;
    thumb)  printf 'f=%s\nm=%d\nq=%s\n%s' "$(remote_path "${1:-}")" "${2:-480}" "$([ "${3:-}" = best ] && echo best || echo png)" "$REMOTE_THUMB" ;;
    # the ssh options, one per line, so the dashboard's shells honour the config;
    # given a host, also what it takes to reach it when its name doesn't resolve
    sshopts) printf '%s\n' "${SSH_OPTS[@]}"; ssh_host_opts "${1:-}" ;;
    *)      return 1 ;;
  esac
}

# Copy a file or a folder from a host to this computer, for the file browser:
# __download <host> <login> <file|dir> <remote> <local>. Streamed and binary-safe;
# it lands as <local>.part and takes its name only once complete, so a transfer
# that fails leaves nothing behind. A folder travels as a tar stream.
download_path() {
  local host="$1" login="$2" kind="$3" q dst="$5" part="$5.part" ok=0
  q="$(remote_path "$4")"
  rm -rf "$part"
  if [ "$kind" = dir ]; then
    mkdir -p "$part" && rssh_as "$login" "$host" "cd $q && tar -cf - ." | tar -xf - -C "$part" && ok=1
  else
    rssh_as "$login" "$host" "cat $q" > "$part" && ok=1
  fi
  if [ "$ok" = 1 ] && mv "$part" "$dst"; then return 0; fi
  rm -rf "$part"
  return 1
}

# ----- attach / new ----------------------------------------------------------
# Run an action; when $4 = exec, replace the process (CLI). Otherwise return
# control to the caller after the SSH session ends (TUI home loop).
do_attach() {
  local host="$1" login="$2" session="$3" action="$4" mode="${5:-return}" cmd nm
  local dir='"$HOME"'   # where a new session starts: its 6th argument, else home
  [ -n "${6:-}" ] && dir="$(remote_path "$6")"
  case "$action" in
    attach) note "attaching to $session on $host (as $login) …"
            nm="$session"
            cmd="$(tmux_opts)attach -t '$session'" ;;
    new)    nm="$session"; [ "$nm" = "$NEW_SENTINEL" ] && nm="$(docker_name)"
            note "opening session '$nm' on $host (as $login) …"
            cmd="$(tmux_opts)new -A -s '$nm' -c $dir" ;;
    *)      return 1 ;;   # callers pass only attach or new
  esac
  cmd="tmux $(status_style "$host" "$login")$cmd"   # tint the bar with the machine's colour
  cmd="$(remote_script fit "$nm"); $cmd"            # and fit it to this terminal
  if is_local "$host"; then
    surface "$mode" sh -c "$cmd"
  else
    surface "$mode" remote_session "$host" "$login" "$nm" "$cmd" "$mode"
  fi
}

# Interactive ssh into a remote host running <cmd>. Keepalives make a dead link
# (laptop slept, network changed) exit with 255 in ~30s instead of hanging.
remote_tty() {
  local host="$1" login="$2" cmd="$3"
  # Force a portable TERM so remote tmux doesn't choke on xterm-ghostty.
  # shellcheck disable=SC2046
  TERM="$TUIMUX_REMOTE_TERM" ssh -t "${SSH_OPTS[@]}" $(ssh_host_opts "$host") \
    -o ServerAliveInterval=10 -o ServerAliveCountMax=3 "$login@$host" "$cmd"
}

# A remote attach. In a spawned tab (exec mode), a dropped connection (ssh's own
# exit code 255) hands over to remote_reconnect instead of ending the tab.
remote_session() {
  local host="$1" login="$2" session="$3" cmd="$4" mode="$5" ec
  remote_tty "$host" "$login" "$cmd"
  ec=$?
  if [ "$ec" -eq 255 ] && [ "$mode" = exec ] && [ "$TUIMUX_RECONNECT" != off ]; then
    remote_reconnect "$host" "$login" "$session"
    return
  fi
  return "$ec"
}

# Wait for <host> to come back, then re-attach <session> in place. Each try asks
# the remote whether the session still exists: if it was closed meanwhile, say so
# and let the tab close rather than silently creating an empty one. Enter closes
# the tab at any point. Returns the exit code for surface (0 closes the tab).
remote_reconnect() {
  local host="$1" login="$2" session="$3" wait=3 ec cmd
  cmd="$(remote_script fit "$session"); tmux $(status_style "$host" "$login")$(tmux_opts)attach -t '=$session'"
  printf '\n\033[33m[tuimux] connection to %s lost — reconnecting … (Enter closes this tab)\033[0m\n' "$host" >&2
  while :; do
    read -r -t "$wait" _ 2>/dev/null </dev/tty
    ec=$?
    [ "$ec" -eq 0 ] && return 0          # Enter: give up, close the tab
    [ "$ec" -le 128 ] && sleep "$wait"   # no tty / EOF: read didn't wait, so do
    rssh_as "$login" "$host" "tmux has-session -t '=$session' 2>/dev/null"
    case $? in
      255) wait=$((wait * 2)); [ "$wait" -gt 30 ] && wait=30 ;;   # still unreachable
      0)   note "reconnected to $host."
           remote_tty "$host" "$login" "$cmd"
           ec=$?
           [ "$ec" -eq 255 ] || return "$ec"
           printf '\n\033[33m[tuimux] connection to %s lost again — reconnecting …\033[0m\n' "$host" >&2
           wait=3 ;;
      *)   printf "\n\033[33m[tuimux] session '%s' was closed on %s.\033[0m\n" "$session" "$host" >&2
           read -r -t 3 _ 2>/dev/null </dev/tty || true
           return 0 ;;
    esac
  done
}

# Run the attach/new command for a spawned terminal tab/window. In exec mode the
# tab is meant to *become* ssh+tmux — but if that command fails (host
# unreachable, no such session, …) we keep the tab open showing the exit code
# instead of letting it vanish before the error can be read. A clean detach
# (exit 0) still closes the tab. In return mode (TUI home loop) just run it.
surface() {
  local mode="$1"; shift
  "$@"
  local ec=$?
  [ "$mode" = exec ] || return "$ec"
  [ "$ec" -eq 0 ] && exit 0
  printf '\n\033[31m[tuimux] terminal exited (code %s).\033[0m Press Enter to close … ' "$ec" >&2
  read -r _ </dev/tty 2>/dev/null || true
  exit "$ec"
}

# `tuimux attach [name]` — put the CURRENT terminal into a (local) tmux session,
# so it persists and shows up in the dashboard. With no name it starts a fresh
# auto-named session; with a name it creates that one or re-attaches if it
# exists. Same create-or-attach path (titles + status colour) as the dashboard.
attach_here() {
  have tmux || { err "tmux is not installed here."; exit 1; }
  local name="${1:-$(docker_name)}" self
  self="$(self_host)"
  do_attach "$self" "$(login_for "$self")" "$name" new exec
}

# `tuimux detach` — detach THIS terminal from its tmux session: the session keeps
# running in the background (and stays in the dashboard) while the terminal drops
# back to a normal shell. The local counterpart to the dashboard's detach (which
# detaches a named session on any host). A friendly no-op when not inside tmux.
detach_here() {
  [ -n "${TMUX:-}" ] || { err "Not inside a tmux session — nothing to detach."; return 0; }
  tmux detach-client
}

# Detach a session: drop any attached clients so its tab closes, but keep it
# running in the background.
detach_session() {
  local host="$1" login="$2" session="$3"
  case "$session" in "$NEW_SENTINEL"|"$NONE_SENTINEL") return 0 ;; esac
  rssh_as "$login" "$host" "$(remote_script detach "$session")"
}

# Open a URL in THIS computer's browser (never the remote's). TUIMUX_OPEN_CMD wins,
# else the first opener found: open (macOS), xdg-open (Linux), wslview (WSL),
# termux-open-url (Android). Exits 3 when there is none, so the dashboard can
# copy the URL instead. Only web/mail schemes: nothing from a pane's text is run.
open_url() {
  local url="${1:-}" cmd=()
  case "$url" in
    http://*|https://*|ftp://*|mailto:*) ;;
    *) err "not a web link: $url"; return 1 ;;
  esac
  if [ -n "${TUIMUX_OPEN_CMD:-}" ]; then read -ra cmd <<<"$TUIMUX_OPEN_CMD"
  else
    local c
    for c in open xdg-open wslview termux-open-url; do
      have "$c" && { cmd=("$c"); break; }
    done
  fi
  [ "${#cmd[@]}" -gt 0 ] || { err "no browser opener found (set TUIMUX_OPEN_CMD)"; return 3; }
  "${cmd[@]}" "$url"
}

# Open the Tailscale admin console (machines page) in the default browser —
# handy for checking online/DNS/ACL state when a host shows up as "no ssh".
open_console() { open_url "https://login.tailscale.com/admin/machines"; }

# ----- spawning new terminal surfaces ----------------------------------------
# Opening a session launches a new terminal tab/window that execs straight into
# ssh+tmux. macOS drives Ghostty / Apple Terminal.app via AppleScript (osascript);
# Linux launches a terminal binary (GNOME Terminal, Ptyxis, Ghostty, another
# known one, or a configured command).
# Everything routes through term_spawn / term_focus / list_windows, each of which
# branches on os_kind, so the rest of the engine stays platform-agnostic.

# AppleScript string-escape: backslash and double-quote.
osa_escape() {
  local s="$1"; s="${s//\\/\\\\}"; s="${s//\"/\\\"}"; printf '%s' "$s"
}

# The shell command a spawned surface runs: `exec [env hint] <argv…>`, each
# argument shell-quoted so names with spaces survive. The env hint carries our
# tailnet identity into the fresh shell: it doesn't inherit the dashboard's env,
# and "$(hostname -s)" can differ from the tailnet name (e.g. Miquels-MacBook-Pro
# vs miquel-macbook-pro). Without it the new session could decide "this isn't me"
# and try to SSH to the local machine by a name that doesn't resolve — the tab
# would just flash and die.
build_exec_cmd() {
  local out="exec" a
  [ -n "${TUIMUX_SELF_HOST:-}" ] && printf -v out 'exec env TUIMUX_SELF_HOST=%q' "$TUIMUX_SELF_HOST"
  for a in "$@"; do printf -v out '%s %q' "$out" "$a"; done
  printf '%s' "$out"
}

# Launch a spawned surface's argv. With TUIMUX_DRY_RUN set we just print the exact
# command (shell-quoted) and succeed — used to verify the Linux launchers without a
# GUI. Otherwise run it detached so the dashboard never blocks waiting on it. A
# missing launcher is an error we report, never a silent no-op.
do_spawn() {
  if [ -n "${TUIMUX_DRY_RUN:-}" ]; then
    local q a; for a in "$@"; do printf -v q '%s %q' "${q:-}" "$a"; done
    printf '[dry-run]%s\n' "$q"; return 0
  fi
  have "$1" || { err "can't open a terminal: '$1' is not installed (set TUIMUX_TERM or TUIMUX_TERM_CMD)"; return 1; }
  ( "$@" >/dev/null 2>&1 & )
}

# Linux: launch a new terminal surface running <argv…> (the engine re-invocation).
# $1 = "tab" or "window". GNOME Terminal and Ptyxis get real tabs (--tab) against
# their running instance; Ghostty gets a tab when it can (see ghostty_linux_tab); a
# TUIMUX_TERM_CMD template covers any other terminal; otherwise we fall back to
# x-terminal-emulator/$TERMINAL (window only). The TUIMUX_SELF_HOST identity
# hint rides along exactly as on macOS (here as a literal `env VAR=val` argv prefix,
# since VTE runs the argv directly — no shell to interpret it).
# X11: raise the dashboard's own window so a following `gnome-terminal --tab` (which
# opens into the server's active window) lands beside the panel, not in whatever
# window is frontmost. Prefer the window id the dashboard captured at startup
# (TUIMUX_SELF_WINID); fall back to matching the "tuimux" title (VTE does expose the
# escape-set title in WM_NAME). Best-effort: a no-op on Wayland or without the tools.
linux_raise_self() {
  [ "$(linux_display)" = x11 ] || return 0
  if [ -n "${TUIMUX_SELF_WINID:-}" ]; then
    have wmctrl && wmctrl -i -a "$TUIMUX_SELF_WINID" 2>/dev/null && return 0
    have xdotool && xdotool windowactivate "$TUIMUX_SELF_WINID" 2>/dev/null && return 0
  fi
  have wmctrl && wmctrl -a "$TUIMUX_SELF_TITLE" 2>/dev/null
}

# Ghostty 1.2+ has `+new-window`, which asks the running instance for a window.
ghostty_has_new_window() {
  ghostty +help 2>/dev/null | grep -q -- '+new-window'
}

# Ghostty on Linux, a new window. `+new-window -e` asks the running instance over
# D-Bus, so the window appears at once; an older Ghostty starts a new process.
# `+new-window` appends its own --working-directory=… after our arguments, so the
# command goes through `sh -c`, where that stray word lands in $0.
ghostty_linux_window() {
  if [ -n "${TUIMUX_DRY_RUN:-}" ] || ghostty_has_new_window; then
    do_spawn ghostty +new-window -e sh -c "$(build_exec_cmd "$@")"
  else
    do_spawn ghostty -e sh -c "$(build_exec_cmd "$@")"
  fi
}

# Ghostty on Linux, a new tab. Each Ghostty window offers a `new-tab` action on
# D-Bus, with three limits that decide when we can use it:
#   • it takes no command — the tab starts a plain shell, so the attach command is
#     left in TUIMUX_NEXT_TAB for the autostart block of that shell to run;
#   • Ghostty doesn't say which window is the dashboard's, so we only go ahead
#     when there is exactly one;
#   • it does nothing while Ghostty isn't focused.
# ghostty_tab_window prints the window to ask, or fails → the caller opens a window.
ghostty_linux_windows() {
  gdbus introspect --session --dest com.mitchellh.ghostty \
    --object-path /com/mitchellh/ghostty/window 2>/dev/null \
    | awk '$1 == "node" && $2 ~ /^[0-9]+$/ {print $2}'
}

ghostty_tab_window() {
  have gdbus && autostart_has_tabs || return 1
  local w; w="$(ghostty_linux_windows)"
  case "$w" in ''|*[!0-9]*) return 1 ;; esac   # none, or more than one line
  printf '%s' "$w"
}

# $1 = window, rest = the command. Runs in the background: it waits for the new
# shell to pick the command up, and if none does (Ghostty wasn't focused, the rc
# didn't run) it takes the file back — so it can't hijack the next terminal opened
# by hand — and opens a window instead. A session always opens somewhere.
# Several opens can run at once (routines start together), so the file is taken
# with noclobber, one tab at a time, and only ever removed by the one who wrote it.
ghostty_linux_tab() {
  local win="$1" i=0 mine; shift
  mine="$(build_exec_cmd "$@")"
  mkdir -p "$(dirname "$TUIMUX_NEXT_TAB")" 2>/dev/null
  until ( set -C; umask 077; printf '%s\n' "$mine" > "$TUIMUX_NEXT_TAB" ) 2>/dev/null; do
    i=$((i + 1))
    [ "$i" -lt 100 ] || { ghostty_linux_window "$@"; return; }
    sleep 0.1
  done
  gdbus call --session --timeout 3 --dest com.mitchellh.ghostty \
    --object-path "/com/mitchellh/ghostty/window/$win" \
    --method org.gtk.Actions.Activate new-tab '[]' '{}' >/dev/null 2>&1
  i=0
  while [ "$(cat "$TUIMUX_NEXT_TAB" 2>/dev/null)" = "$mine" ]; do
    if [ "$i" -ge "${TUIMUX_TAB_WAIT:-50}" ]; then
      rm -f "$TUIMUX_NEXT_TAB"
      ghostty_linux_window "$@"
      return
    fi
    sleep 0.1; i=$((i + 1))
  done
}

linux_spawn() {
  local mode="$1"; shift
  # env-hint as an argv prefix (empty if unset). The ${env[@]+…} guard keeps an
  # empty array from tripping `set -u` on bash 3.2.
  local env=()
  [ -n "${TUIMUX_SELF_HOST:-}" ] && env=(env "TUIMUX_SELF_HOST=$TUIMUX_SELF_HOST")
  case "$(linux_term)" in
    gnome)
      local flag=--window
      # A new tab must land in the dashboard's window; bring it forward first.
      [ "$mode" = tab ] && { flag=--tab; linux_raise_self; }
      do_spawn gnome-terminal "$flag" -- ${env[@]+"${env[@]}"} "$@" ;;
    ptyxis)
      # --tab opens in Ptyxis's active window: the dashboard's, since the key was
      # just pressed there.
      local flag=--new-window
      [ "$mode" = tab ] && flag=--tab
      do_spawn ptyxis "$flag" -- ${env[@]+"${env[@]}"} "$@" ;;
    ghostty)
      local win
      if [ "$mode" = tab ] && win="$(ghostty_tab_window)"; then
        if [ -n "${TUIMUX_DRY_RUN:-}" ]; then
          printf '[dry-run] ghostty new-tab in window %s: %s\n' "$win" "$(build_exec_cmd "$@")"
        else
          ( ghostty_linux_tab "$win" "$@" >/dev/null 2>&1 & )
        fi
      else
        ghostty_linux_window "$@"
      fi ;;
    custom)
      # TUIMUX_TERM_CMD is a template run via `sh -c`; {cmd} ← the engine command
      # as a single shell-quoted token, so the author wraps it for their terminal,
      # e.g. 'kitty -e sh -c {cmd}' or 'wezterm start -- sh -c {cmd}'.
      local cmd resolved; printf -v cmd '%q' "$(build_exec_cmd "$@")"
      resolved="${TUIMUX_TERM_CMD//\{cmd\}/$cmd}"
      do_spawn sh -c "$resolved" ;;
    *)
      # Generic: most terminals take `-e <cmd> <args…>` for a new window. We pass
      # argv directly (no shell), so the engine binary runs as the surface process.
      local term="${TERMINAL:-x-terminal-emulator}"
      do_spawn "$term" -e ${env[@]+"${env[@]}"} "$@" ;;
  esac
}

# Ghostty: drive its own keybind via AppleScript (needs Accessibility), then type
# the command — $1 = "t" (new tab) or "n" (new window). Ghostty on macOS can't
# open a tab/window with a command straight from the CLI, hence the keystroke
# dance. Falls back to `open` (a single window) if AppleScript can't drive it —
# note: NO `-n`, so it reuses the running instance rather than spawning a second.
# Speed: Ghostty is already frontmost (we run inside it), so the activate pause is
# tiny; the bigger wait is for the new shell to be ready — TUIMUX_SPAWN_DELAY.
# Bring the dashboard's own Ghostty window to the front so a following Cmd-T adds
# its tab there. Matched by the exact "tuimux" tab/window title; best-effort — if
# it can't be found we leave focus alone and the tab just opens in the front window.
ghostty_raise_self() {
  osascript >/dev/null 2>&1 <<OSA
tell application "System Events" to tell process "ghostty"
  set target to missing value
  repeat with w in windows
    set hit to false
    try
      repeat with r in radio buttons of tab group 1 of w
        if (name of r) is "$TUIMUX_SELF_TITLE" then set hit to true
      end repeat
    end try
    if (not hit) and (name of w is "$TUIMUX_SELF_TITLE") then set hit to true
    if hit then
      set target to w
      exit repeat
    end if
  end repeat
  if target is missing value then error "no self window"
  try
    perform action "AXRaise" of target
  end try
  set frontmost to true
end tell
OSA
}

# Ghostty's own AppleScript dictionary (macOS; Ghostty 1.4 has it): open a tab or
# window that runs the command directly — $1 = "t" (tab) or "n" (window). No
# keystrokes, so no Accessibility permission, no guessing when a shell is ready,
# nothing typed into a shell (and its history), and names with spaces survive.
# Fails (→ the caller falls back to keystrokes) on a Ghostty without it.
#   • The command runs without your shell's rc, so PATH is handed over from the
#     dashboard — that is where tmux, ssh and tailscale were found.
#   • A tab opens in the dashboard's window, found by its "tuimux" tab.
#   • Ghostty keeps such a tab open after its command ends, so the tab gets a
#     token (TUIMUX_TAB) and we note its Ghostty id under it: tab_close_self,
#     run by the engine inside the tab, closes it when the session is over.
ghostty_native_spawn() {
  local key="$1" token cmd="" a envs id; shift
  token="$$.$RANDOM"
  # Through `env`: Ghostty rewrites a command that starts with a shell's name to
  # load its shell integration (`bash --posix` …), which the engine must not get.
  for a in /usr/bin/env "$@"; do printf -v cmd '%s %q' "$cmd" "$a"; done
  envs="\"TUIMUX_TAB=$token\", \"PATH=$(osa_escape "$PATH")\""
  [ -n "${TUIMUX_SELF_HOST:-}" ] && envs="$envs, \"TUIMUX_SELF_HOST=$(osa_escape "$TUIMUX_SELF_HOST")\""
  id="$(osascript 2>/dev/null <<OSA
if application "Ghostty" is not running then error "ghostty is not running"
tell application "Ghostty"
  set cfg to {command:"$(osa_escape "${cmd# }")", environment variables:{$envs}}
  if "$key" is "n" then
    set w to new window with configuration cfg
    return id of selected tab of w
  end if
  set target to front window
  repeat with w in windows
    repeat with t in tabs of w
      if (name of t) is "$TUIMUX_SELF_TITLE" then set target to contents of w
    end repeat
  end repeat
  set t to new tab in target with configuration cfg
  return id of t
end tell
OSA
)" || return 1
  [ -n "$id" ] || return 1
  mkdir -p "$TUIMUX_TABS" 2>/dev/null && printf '%s\n' "$id" > "$TUIMUX_TABS/$token"
  # ids of tabs that died without closing themselves (killed, a crash)
  find "$TUIMUX_TABS" -type f -mtime +1 -delete 2>/dev/null
  return 0
}

# Close the Ghostty tab this engine runs in, if ghostty_native_spawn opened it.
# The id file is written just after the tab appears, so wait for it briefly.
tab_close_self() {
  [ -n "${TUIMUX_TAB:-}" ] || return 0
  local f="$TUIMUX_TABS/$TUIMUX_TAB" id i=0
  # Our terminal is already gone (you closed the tab): nothing to close — and
  # Ghostty reuses tab ids, so asking now could close a tab opened since.
  { : > /dev/tty; } 2>/dev/null || { rm -f "$f"; return 0; }
  while [ ! -s "$f" ] && [ "$i" -lt 20 ]; do sleep 0.1; i=$((i + 1)); done
  id="$(cat "$f" 2>/dev/null)"; rm -f "$f"
  [ -n "$id" ] || return 0
  osascript >/dev/null 2>&1 <<OSA
tell application "Ghostty"
  repeat with w in windows
    repeat with t in tabs of w
      if (id of t) is "$id" then
        close tab t
        return
      end if
    end repeat
  end repeat
end tell
OSA
}

ghostty_spawn() {
  local key="$1"; shift
  local env=()
  [ -n "${TUIMUX_SELF_HOST:-}" ] && env=(env "TUIMUX_SELF_HOST=$TUIMUX_SELF_HOST")
  # A new tab must land in the dashboard's window, not whatever's frontmost
  # (e.g. a window you opened a moment ago). New windows are exempt — they're new.
  [ "$key" = t ] && ghostty_raise_self
  osascript >/dev/null 2>&1 \
    -e 'tell application "Ghostty" to activate' \
    -e 'delay 0.04' \
    -e "tell application \"System Events\" to keystroke \"$key\" using command down" \
    -e "delay $TUIMUX_SPAWN_DELAY" \
    -e "tell application \"System Events\" to keystroke \"exec ${env[*]:+${env[*]} }$*\"" \
    -e 'tell application "System Events" to key code 36' \
    || open -a Ghostty.app --args -e ${env[@]+"${env[@]}"} "$@"  # bash 3.2: an empty array is "unbound"
}

# Apple Terminal.app: its AppleScript dictionary runs a command directly with
# `do script` — `do script "cmd"` opens a new WINDOW. For a TAB we make an empty
# one with Cmd-T (System Events), then run the command in the front window's new
# (selected) tab via `do script … in front window`. Cmd-T is what reliably creates
# a *new* tab: `do script … in <window>` won't add a tab while that window's tab is
# busy (and the dashboard's tab always is), so we don't use it here.
#
# Targeting the dashboard's own window for a tab: unlike Ghostty, Terminal.app does
# NOT expose Textual's title to AppleScript (the dashboard window shows only login +
# size), so we can't find it by name. Instead the dashboard captured its window id
# at startup (TUIMUX_SELF_WINID, via __selfwin) while it was frontmost; we bring
# exactly that window to the front before Cmd-T. Falls back to the front window if
# the id is unknown or stale (closed) — degrading to the old behaviour, never erroring.
terminal_spawn() {
  local mode="$1"; shift
  local esc; esc="$(osa_escape "$(build_exec_cmd "$@")")"
  if [ "$mode" = tab ]; then
    local pin=""
    [ -n "${TUIMUX_SELF_WINID:-}" ] && pin="
  try
    set index of window id ${TUIMUX_SELF_WINID} to 1
  end try"
    osascript >/dev/null 2>&1 <<OSA && return 0
tell application "Terminal"$pin
  activate
end tell
tell application "System Events" to keystroke "t" using command down
delay $TUIMUX_SPAWN_DELAY
tell application "Terminal" to do script "$esc" in front window
OSA
  fi
  osascript >/dev/null 2>&1 \
    -e 'tell application "Terminal" to activate' \
    -e "tell application \"Terminal\" to do script \"$esc\""
}

# Spawn dispatcher: mode is "tab" or "window"; the rest is the command + its args.
term_spawn() {
  local mode="$1"; shift
  # Linux launchers run the attach command directly, with no interactive shell
  # in between — so there is no rc snippet to hold back, and no marker to leave.
  if [ "$(os_kind)" = linux ]; then linux_spawn "$mode" "$@"; return; fi
  # Ghostty that can be scripted runs the command itself: no shell, no marker.
  if [ "$(term_kind)" = ghostty ]; then
    case "$mode" in window) ghostty_native_spawn n "$@" ;; *) ghostty_native_spawn t "$@" ;; esac && return 0
  fi
  # This surface is ours and carries its own attach command, so tell the
  # `tuimux autostart` rc snippet to leave the new shell alone (it consumes the
  # marker and skips auto-attaching). Harmless when autostart is off.
  mkdir -p "$(dirname "$TUIMUX_SKIP_AUTOSTART")" 2>/dev/null && : > "$TUIMUX_SKIP_AUTOSTART" 2>/dev/null || true
  case "$(term_kind)" in
    ghostty) case "$mode" in window) ghostty_spawn n "$@" ;; *) ghostty_spawn t "$@" ;; esac ;;
    *)       terminal_spawn "$mode" "$@" ;;
  esac
}

# Note: spawned surfaces re-enter the engine via `bash <engine> …` rather than
# the `tuimux` wrapper, so the new tab skips a whole Python interpreter startup
# (~150ms) before it can attach.

# List the local terminal's windows/tabs and which window each lives in, so the
# dashboard can show where a session is open ("this window" vs another). Output:
# "<win>|<title>" per line, <win> being the window order (z-order). Best-effort:
# if it can't be read, the UI just falls back to showing the attaching term type.

# Ghostty: tabs are radio buttons in each window's tab group; single-tab windows
# have no tab group, so we fall back to the window name.
ghostty_windows() {
  local out
  # Ghostty's own dictionary lists every tab by name, without Accessibility.
  out="$(osascript 2>/dev/null <<'OSA'
if application "Ghostty" is not running then return ""
tell application "Ghostty"
  set out to ""
  set i to 0
  repeat with w in windows
    set i to i + 1
    repeat with t in tabs of w
      set out to out & i & "|" & (name of t) & linefeed
    end repeat
  end repeat
  return out
end tell
OSA
)" && [ -n "$out" ] && { printf '%s\n' "$out"; return 0; }
  # An older Ghostty: read the tab bar through System Events.
  osascript 2>/dev/null <<'OSA'
tell application "System Events"
  if not (exists process "ghostty") then return ""
  tell process "ghostty"
    set out to ""
    set i to 0
    repeat with w in windows
      set i to i + 1
      set n to 0
      try
        repeat with r in radio buttons of tab group 1 of w
          set out to out & i & "|" & (name of r) & linefeed
          set n to n + 1
        end repeat
      end try
      if n is 0 then
        try
          set out to out & i & "|" & (name of w) & linefeed
        end try
      end if
    end repeat
    return out
  end tell
end tell
OSA
}

# Terminal.app: each window's title bar reflects its selected tab's title (the
# "#S · #W" string tmux sets via set-titles), so one line per window suffices —
# tuimux opens sessions as separate windows here.
terminal_windows() {
  osascript 2>/dev/null <<'OSA'
tell application "Terminal"
  set out to ""
  set i to 0
  repeat with w in windows
    set i to i + 1
    try
      set out to out & i & "|" & (name of w) & linefeed
    end try
  end repeat
  return out
end tell
OSA
}

# Linux/X11: list terminal windows via wmctrl. `wmctrl -lx` gives
# "<id> <desk> <WM_CLASS> <host> <title…>"; we keep windows whose class looks like a
# terminal and emit "<n>|<title>". Empty on Wayland or without wmctrl — the UI then
# falls back to the attaching terminal type. wmctrl sees only the active tab's title
# per window, so background tabs won't be located (documented limitation).
linux_windows() {
  { [ "$(linux_display)" = x11 ] && have wmctrl; } || return 0
  wmctrl -lx 2>/dev/null | awk '
    tolower($3) ~ /term/ {
      title = ""
      for (i = 5; i <= NF; i++) title = title (i > 5 ? " " : "") $i
      print ++n "|" title
    }'
}

list_windows() {
  if [ "$(os_kind)" = linux ]; then linux_windows; return; fi
  case "$(term_kind)" in
    ghostty) ghostty_windows ;;
    *)       terminal_windows ;;
  esac
}

# Identifier of the dashboard's OWN window, captured once at startup (while it's
# frontmost) and handed back to spawns as TUIMUX_SELF_WINID so "new tab" can target
# this exact window. Only the terminals that hide the dashboard title need it:
#   • Terminal.app → the AppleScript window id (its title isn't matchable later)
#   • Linux/X11    → the focused X11 window id (xdotool), used by linux_raise_self
# Ghostty matches by the visible "tuimux" title instead, so it needs nothing here.
self_winid() {
  if [ "$(os_kind)" = darwin ]; then
    [ "$(term_kind)" = terminal ] || return 0
    osascript -e 'tell application "Terminal" to id of front window' 2>/dev/null
  elif [ "$(linux_display)" = x11 ] && have xdotool; then
    xdotool getactivewindow 2>/dev/null
  fi
}

# Focus an existing surface whose title matches the session name (surfaces are
# titled "#S · #W" via set-titles) and raise it. Returns 0 if focused. Too-short
# names (0,1) are ambiguous — don't guess.

# Ghostty: click the matching tab (multi-tab windows) or match the window title
# (single-tab windows), then AXRaise that window.
ghostty_focus() {
  local n="$1"
  [ ${#n} -ge 3 ] || return 1
  # Ghostty's own dictionary first; System Events for an older Ghostty.
  osascript >/dev/null 2>&1 <<OSA && return 0
if application "Ghostty" is not running then error "ghostty is not running"
tell application "Ghostty"
  repeat with w in windows
    repeat with t in tabs of w
      if (name of t) contains "$n" then
        select tab t
        activate window w
        activate
        return
      end if
    end repeat
  end repeat
  error "not found"
end tell
OSA
  osascript >/dev/null 2>&1 <<OSA
tell application "System Events" to tell process "ghostty"
  set target to missing value
  repeat with w in windows
    set found to false
    try
      repeat with r in radio buttons of tab group 1 of w
        if (name of r) contains "$n" then
          click r
          set found to true
          exit repeat
        end if
      end repeat
    end try
    if (not found) and (name of w contains "$n") then set found to true
    if found then
      set target to w
      exit repeat
    end if
  end repeat
  if target is missing value then error "not found"
  try
    perform action "AXRaise" of target
  end try
  set frontmost to true
end tell
OSA
}

# Terminal.app: match a window title (or a tab's custom title), select that tab,
# bring its window to front. No Accessibility needed — all via Terminal's own API.
terminal_focus() {
  local n="$1"
  [ ${#n} -ge 3 ] || return 1
  osascript >/dev/null 2>&1 <<OSA
tell application "Terminal"
  set target to missing value
  repeat with w in windows
    if (name of w) contains "$n" then
      set target to w
      exit repeat
    end if
    repeat with t in tabs of w
      try
        if (custom title of t) contains "$n" then
          set selected of t to true
          set target to w
          exit repeat
        end if
      end try
    end repeat
    if target is not missing value then exit repeat
  end repeat
  if target is missing value then error "not found"
  set index of target to 1
  activate
end tell
OSA
}

# Linux/X11: raise the window whose title matches the session via wmctrl (or
# xdotool). Returns non-zero on Wayland / without the tools, so open_surface's auto
# mode cleanly falls through to opening a fresh surface instead of erroring.
linux_focus() {
  local n="$1"
  [ ${#n} -ge 3 ] || return 1
  [ "$(linux_display)" = x11 ] || return 1
  if have wmctrl; then
    wmctrl -a "$n"
  elif have xdotool; then
    local id; id="$(xdotool search --name "$n" 2>/dev/null | head -1)"
    [ -n "$id" ] && xdotool windowactivate "$id" >/dev/null 2>&1
  else
    return 1
  fi
}

term_focus() {
  if [ "$(os_kind)" = linux ]; then linux_focus "$@"; return; fi
  case "$(term_kind)" in
    ghostty) ghostty_focus "$@" ;;
    *)       terminal_focus "$@" ;;
  esac
}

# Open a session in a new terminal surface. The new surface runs `tuimux
# __attach …`, which execs straight into ssh+tmux.
open_surface() {
  local mode="$1" host="$2" login="$3" session="$4" action="$5" dir="${6:-}"
  case "$action" in attach|new) ;; *) return 0 ;; esac   # ignore headers/spacers
  case "$mode" in
    auto)
      # already open in a surface? jump to it. otherwise open a fresh tab.
      if [ "$action" = "attach" ] && term_focus "$session"; then return 0; fi
      open_surface tab "$host" "$login" "$session" "$action" ${dir:+"$dir"} ;;
    window) term_spawn window bash "$ENGINE_FILE" __attach "$host" "$login" "$session" "$action" ${dir:+"$dir"} ;;
    tab)    term_spawn tab    bash "$ENGINE_FILE" __attach "$host" "$login" "$session" "$action" ${dir:+"$dir"} ;;
  esac
}

# ----- routines --------------------------------------------------------------
# Where a routine's files live on its computer, as its shell will read it (the
# engine prints this text into scripts; it never expands it here).
RDIR='$HOME/.cache/tuimux/routines'

# The lines that write <content> to <path> on the routine's computer, between
# <tag> marks nothing in it may equal; they end the launch with __FAIL__ when
# the file can't be written.
write_file_script() {
  printf '%s\n%s\n%s' \
    "cat > \"$1\" <<'$2' || { echo \"__FAIL__ couldn't write the prompt file (disk full?)\"; exit 0; }" \
    "$3" "$2"
}

# Start a routine: a detached tmux session in <folder> on the host, with claude
# typed into its normal interactive shell — so the user's rc files put claude on
# PATH, exactly as when you open a session by hand. The prompt (read from stdin)
# goes to a file first and claude reads it with $(cat …), so quotes, $ and
# newlines in it survive untouched. Prints __LAUNCHED__, __EXISTS__, or
# "__FAIL__ <reason>" — then nothing was started (e.g. the prompt couldn't be
# written because the disk is full: claude must never start without it).
# Args: <session> <folder> <name> <host> <login> [ask_done] [unattended] [allow]
# [permissions]; <name> is a slug. With ask_done=1 claude also gets done_instruction (via
# --append-system-prompt, so a skill prompt like "/literature-digest" stays
# exactly as written). With unattended=1 claude runs in print mode instead (see
# unattended_run): nobody is asked anything, and <permissions> says what it
# may do ("auto": Claude Code's auto mode; "list": only the tools in <allow>).
# An interactive routine first waits for the network (interactive_wait),
# then starts claude. An unattended session stays when claude is done, so the
# output can be read at any time; the next run (or you) closes it. A finished
# run is told from a working one by its <name>.exit file, which only a finished
# run has.
launch_script() {
  local session="$1" folder="$2" name="$3" host="$4" login="$5" ask="${6:-0}"
  local unattended="${7:-0}" allow="${8:-}" perms="${9:-list}"
  local prompt delim dir pfile writes="" claude_cmd replace=""
  prompt="$(cat)"
  delim="TUIMUX_PROMPT_$RANDOM$RANDOM"
  while printf '%s\n' "$prompt" | grep -qxF "$delim"; do delim="${delim}X"; done
  dir="$(remote_path "$folder")"
  pfile="$RDIR/$name.prompt"
  if [ "$unattended" = 1 ]; then
    writes="$(write_file_script "$RDIR/$name.run.sh" TUIMUX_RUN_SCRIPT "$(unattended_run "$name" "$allow" "$perms")")
$(write_file_script "$RDIR/show.py" TUIMUX_SHOW_SCRIPT "$SHOW_ACTIVITY")"
    # sh runs it whatever the login shell is; the session stays after it
    claude_cmd="sh \"$RDIR/$name.run.sh\""
    # the last run's session, left open to be read, makes way for this one
    replace="[ -f \"$RDIR/$name.exit\" ] && tmux kill-session -t $(sh_quote "=$session") 2>/dev/null"
  else
    claude_cmd="claude \"\$(cat \"$pfile\")\""
    if [ "$ask" = 1 ]; then
      writes="$(write_file_script "$RDIR/$name.done.md" TUIMUX_DONE_TEXT "$(done_instruction "$name" "$session")")"
      claude_cmd="claude --append-system-prompt \"\$(cat \"$RDIR/$name.done.md\")\" \"\$(cat \"$pfile\")\""
    fi
    # claude starts only once the network is there (see interactive_wait); the
    # ";" is typed into the login shell, whichever it is
    writes="$writes
$(write_file_script "$RDIR/$name.wait.sh" TUIMUX_WAIT_SCRIPT "$(interactive_wait)")"
    claude_cmd="sh \"$RDIR/$name.wait.sh\"; $claude_cmd"
  fi
  cat <<EOF
${replace:-:}
if tmux has-session -t $(sh_quote "=$session") 2>/dev/null; then echo __EXISTS__; exit 0; fi
rm -f "$RDIR/$name.outcome" "$RDIR/$name.exit"  # a fresh run, a fresh outcome
mkdir -p "$RDIR" && cat > "$pfile" <<'$delim' || { echo "__FAIL__ couldn't write the prompt file (disk full?)"; exit 0; }
$prompt
$delim
$writes
dir=$dir; [ -d "\$dir" ] || dir="\$HOME"
tmux $(tmux_opts)$(status_style "$host" "$login")new -d -s $(sh_quote "$session") -c "\$dir" || { echo "__FAIL__ tmux couldn't start the session"; exit 0; }
tmux send-keys -t $(sh_quote "=$session:") -l '$claude_cmd'
tmux send-keys -t $(sh_quote "=$session:") Enter
echo __LAUNCHED__
EOF
}

# Where claude lives on a host, found WITHOUT an interactive shell (that would
# trip the autostart snippet): PATH first, then the usual install locations.
# Prints the path, or __NONE__.
claude_check_script() {
  printf '%s' 'for c in "$(command -v claude 2>/dev/null)" "$HOME/.local/bin/claude" \
  /opt/homebrew/bin/claude /usr/local/bin/claude "$HOME/.claude/local/claude" \
  "$HOME/.npm-global/bin/claude" "$HOME"/.nvm/versions/node/*/bin/claude; do
  [ -n "$c" ] && [ -x "$c" ] && { echo "$c"; exit 0; }
done
echo __NONE__'
}

# The two POSIX sh functions a routine uses to wait for the network: online
# (does the API answer? any HTTP answer counts, a failed DNS lookup does not)
# and wait_online (ask every 30 s, for up to 6 hours). Both kinds of routine
# need them: one that starts while DNS is not up yet (a Mac that just woke, a
# VPN still connecting) would otherwise run claude with no connectors.
net_wait_functions() {
  cat <<'EOF'
online() {
  command -v curl >/dev/null 2>&1 || return 0   # can't tell: just try
  curl -s -o /dev/null --max-time 8 "${TUIMUX_API_URL:-https://api.anthropic.com}" 2>/dev/null
}
wait_online() {
  n=0
  until online; do
    [ $n -eq 0 ] && echo "No network: waiting for it since $(date +%H:%M)."
    n=$((n + 1))
    [ $n -gt ${TUIMUX_NET_TRIES:-720} ] && return 1
    sleep ${TUIMUX_NET_EVERY:-30}
  done
  [ $n -gt 0 ] && echo "The network is back at $(date +%H:%M)."
  return 0
}
EOF
}

# The script an interactive routine runs before claude (POSIX sh, written next
# to the prompt): it returns once the API answers. claude connects its MCP
# servers and connectors only when it starts, so a session started with no
# network keeps none of them, even after the network is back. Ctrl-C ends the
# wait and claude starts at once; so it does when the wait gives up.
interactive_wait() {
  net_wait_functions
  cat <<'EOF'
wait_online || echo "No network for hours: starting claude anyway."
exit 0
EOF
}

# What an unattended run's session shows while claude works (Python 3, standard
# library; written next to the run scripts as show.py). claude in print mode
# says nothing until it ends, which looks stuck, so the run asks for its
# streaming output (one JSON object per line) and this prints one line per
# tool call and claude's text as they come. Lines that are not JSON (claude's
# errors) pass through. Argument: the file to write the refused tools to, one
# name per line, from the final result's permission_denials.
SHOW_ACTIVITY=$(cat <<'EOF'
import json
import sys


def brief(tool):
    """One line for a tool call: its name and the telling argument."""
    args = tool.get("input") or {}
    for key in ("description", "command", "file_path", "path", "pattern", "query", "url", "skill", "prompt"):
        if isinstance(args.get(key), str) and args[key].strip():
            return "%s: %s" % (tool.get("name", "tool"), " ".join(args[key].split())[:110])
    return str(tool.get("name", "tool"))


def main(denied_file):
    said = ""
    for line in sys.stdin:
        try:
            event = json.loads(line)
            kind = event.get("type")
        except (ValueError, AttributeError):
            print(line.rstrip("\n"), flush=True)  # not JSON: an error from claude
            continue
        if kind == "assistant":
            for part in (event.get("message") or {}).get("content") or []:
                if part.get("type") == "text" and part.get("text", "").strip():
                    said = part["text"].strip()
                    print(said, flush=True)
                elif part.get("type") == "tool_use":
                    print("  · " + brief(part), flush=True)
        elif kind == "result":
            last = str(event.get("result") or "").strip()
            if last and last != said:  # an error, or an answer not shown yet
                print(last, flush=True)
            names = [str(d.get("tool_name", "?")) for d in event.get("permission_denials") or []]
            with open(denied_file, "w") as f:
                f.write("".join(n + "\n" for n in names))


main(sys.argv[1])
EOF
)

# The script an unattended run executes (POSIX sh, written next to the prompt):
# claude in print mode, its activity shown in the session (SHOW_ACTIVITY; a
# computer with no python3 shows only the final answer) and kept in
# <name>.log; then its exit code and last line go to <name>.exit and
# <name>.outcome for tuimux to read, and a closing line says the session stays
# open. Args: <name> <allow> <permissions>.
#
# <permissions> "auto" runs claude in auto mode: safe actions go ahead, risky
# ones are refused. Anything else is "don't ask" mode: every tool outside
# <allow> (and the allow rules of ~/.claude/settings.json) is refused. A run
# that ends well but had tools refused did not do its job, so it exits with
# REFUSED_EXIT and its outcome names the tools.
#
# A run can start on a computer with no network: a sleeping Mac wakes for a
# few seconds now and then, long enough for tuimux to start what is due. So
# the run first waits until the API answers (up to 6 hours: on a sleeping
# laptop, until you open it), runs claude again (up to 3 times) when a run
# fails for want of network, and on macOS holds off sleep while claude works.
# <name>.exit is written only at the very end: it is how tuimux tells a
# finished run from one that is waiting or working.
REFUSED_EXIT=77   # routine_cells.REFUSED_EXIT is the same number
unattended_run() {
  local name="$1" allow="$2" mode=dontAsk tools=""
  [ "${3:-}" = auto ] && mode=auto
  [ -n "$allow" ] && tools=" --allowedTools $(sh_quote "$allow")"
  cat <<EOF
d="$RDIR"
echo "tuimux routine $name: unattended, started \$(date +%H:%M). Log: \$d/$name.log"
$(net_wait_functions)
awake=""; command -v caffeinate >/dev/null 2>&1 && awake="caffeinate -i"
if command -v python3 >/dev/null 2>&1 && [ -f "\$d/show.py" ]; then
  stream="--output-format stream-json --verbose"
  show() { python3 "\$d/show.py" "\$d/$name.denied"; }
else
  stream=""
  show() { cat; }
  echo "Claude is working; its answer shows when it ends."
fi
try=1
while :; do
  if ! wait_online; then
    echo "No network for hours: gave up at \$(date +%H:%M)." | tee "\$d/$name.log"
    code=1; break
  fi
  rm -f "\$d/$name.denied"
  {
    \$awake claude -p "\$(cat "\$d/$name.prompt")" --permission-mode $mode$tools \$stream \\
      --append-system-prompt "$(unattended_instruction "$name")"
    echo \$? > "\$d/$name.code"
  } 2>&1 | show | tee "\$d/$name.log"
  code=\$(cat "\$d/$name.code" 2>/dev/null || echo 1); rm -f "\$d/$name.code"
  [ "\$code" = 0 ] && break
  grep -qiE "reach the API|ENOTFOUND|EAI_AGAIN|ECONNRESET|ECONNREFUSED|ETIMEDOUT|fetch failed|network error" "\$d/$name.log" || break
  [ \$try -ge 3 ] && break
  try=\$((try + 1))
  echo "The network dropped: trying again (\$try of 3)."
  sleep \${TUIMUX_NET_EVERY:-30}
done
grep -v '^[[:space:]]*\$' "\$d/$name.log" | tail -n 1 | cut -c1-200 > "\$d/$name.outcome"
if [ "\$code" = 0 ] && [ -s "\$d/$name.denied" ]; then
  code=$REFUSED_EXIT
  refused="\$(sort "\$d/$name.denied" | uniq -c | awk '{printf "%s%s", (NR > 1 ? ", " : ""), (\$1 > 1 ? \$2 " x" \$1 : \$2)}')"
  echo "Tools refused: \$refused" | cut -c1-200 > "\$d/$name.outcome"
  echo
  echo "Claude was refused these tools, so the run counts as failed: \$refused"
fi
rm -f "\$d/$name.denied"
echo "\$code" > "\$d/$name.exit"
echo
echo "tuimux routine $name: finished at \$(date +%H:%M) (exit \$code). This session stays open until its next run; close it when you have read it."
EOF
}

# What an unattended routine's claude is told: nobody is there to answer.
unattended_instruction() {
  printf '%s ' \
    "This is the tuimux routine \\\"$1\\\", running unattended on a schedule: nobody will read or answer questions until it has finished." \
    "Never ask the user anything; make sensible choices and note them." \
    "If a tool is denied, skip that step and say so." \
    "End your final message with ONE short line saying what this run produced (e.g. \\\"12 new papers, 3 flagged for the Hub\\\")."
}

# What a routine's claude is told about finishing: ask, and on "yes" close its
# own tmux session — which tuimux sees and records as the run being done.
done_instruction() {
  local name="$1" session="$2"
  printf '%s\n' \
    "This session is the tuimux routine \"$name\" (tmux session $session)." \
    "When you believe the routine's work is finished, ask the user with your multiple-choice question tool: \"Done with $name?\" with the options \"Yes, close it\" and \"Not yet\"." \
    "If they choose \"Yes, close it\", first write ONE short line saying what this run produced (e.g. \"12 new papers, 3 flagged for the Hub\") with: printf '%s\\n' \"<that line>\" > \"$RDIR/$name.outcome\"" \
    "Then run exactly: tmux kill-session -t '=$session'" \
    "That ends this session, and tuimux records the run as done, with your line as its outcome." \
    "If they choose \"Not yet\", keep helping, and ask again the next time you believe the work is finished. Never ask before the work is done."
}

# ----- keep-awake ------------------------------------------------------------
# Flip keep-awake in ONE remote round trip: if the keeper session exists, kill it;
# otherwise start an OS-appropriate keeper inside it. Prints exactly one of
# __OFF__ / __ON__ / __UNSUPPORTED__ / __FAIL__.
awake_toggle_script() {
  printf '%s' '
    if tmux has-session -t '"'$AWAKE_SESSION'"' 2>/dev/null; then
      tmux kill-session -t '"'$AWAKE_SESSION'"' 2>/dev/null; echo __OFF__; exit 0
    fi
    os=$(uname)
    if [ "$os" = Darwin ]; then
      keeper="caffeinate -dimsu"
    elif command -v systemd-inhibit >/dev/null 2>&1; then
      keeper="systemd-inhibit --what=sleep:idle --who=tuimux --why=keep-awake sleep infinity"
    else
      echo __UNSUPPORTED__; exit 0
    fi
    tmux new -d -s '"'$AWAKE_SESSION'"' $keeper 2>/dev/null && echo __ON__ || echo __FAIL__'
}

toggle_awake() {
  local host="$1" login="$2" out
  out="$(rssh_as "$login" "$host" "$(awake_toggle_script)" 2>/dev/null)"
  case "$out" in
    *__OFF__*)         note "$host: keep-awake OFF" ;;
    *__ON__*)          note "$host: keep-awake ON" ;;
    *__UNSUPPORTED__*) err  "$host: no supported keep-awake method (need caffeinate or systemd-inhibit)" ;;
    *__FAIL__*)        err  "$host: failed to enable keep-awake" ;;
    *)                 err  "$host is unreachable." ;;
  esac
}

# ----- init (auto-tmux on login) ---------------------------------------------
autotmux_snippet() {
cat <<SNIP
# >>> tuimux auto-tmux >>>
# Auto-attach interactive SSH logins to a persistent tmux session, so every
# terminal opened here is discoverable / re-attachable via tuimux.
# Skip for one connection with:  TUIMUX_NO_AUTOTMUX=1 ssh <host>
if [ -n "\$SSH_CONNECTION" ] && [ -z "\$TMUX" ] && [ -z "\$TUIMUX_NO_AUTOTMUX" ] && command -v tmux >/dev/null 2>&1; then
  case \$- in *i*) tmux set -g mouse on \\; new -A -s '$TUIMUX_DEFAULT_SESSION' ;; esac
fi
# <<< tuimux auto-tmux <<<
SNIP
}

init_host() {
  local host="${1:-}" rc snippet ans
  [ -n "$host" ] || { err "usage: tuimux init <host>"; exit 1; }
  require_reachable_host "$host"
  rc="$(rssh "$host" 'case "$SHELL" in *zsh) echo "$HOME/.zshrc";; *bash) echo "$HOME/.bashrc";; *) echo "$HOME/.profile";; esac')"
  [ -n "$rc" ] || { err "could not determine remote shell rc on $host"; exit 1; }
  if rssh "$host" "grep -q 'tuimux auto-tmux' '$rc' 2>/dev/null"; then
    note "$host already initialized ($rc) — nothing to do."; return 0
  fi
  snippet="$(autotmux_snippet)"
  printf '\nWill append to %s:%s\n\n%s\n\n' "$host" "$rc" "$snippet"
  printf 'Proceed? [y/N] '; read -r ans
  case "$ans" in y|Y|yes|YES) ;; *) note "aborted — nothing changed."; return 1 ;; esac
  if printf '%s\n' "$snippet" | rssh "$host" "cat >> '$rc'"; then
    note "done — new SSH logins to $host will auto-attach to tmux '$TUIMUX_DEFAULT_SESSION'."
    note "skip it for one session with:  TUIMUX_NO_AUTOTMUX=1 ssh $(login_for "$host")@$host"
  else
    err "failed to write $rc on $host"; exit 1
  fi
}

# ----- autostart (auto-tmux for every LOCAL terminal) ------------------------
# The local counterpart to `init`: instead of SSH logins on a remote, every new
# interactive terminal on THIS machine drops into its own fresh tmux session.

# Which shell family we're configuring (drives the bash login-shell hardening).
rc_kind() {
  case "${SHELL:-}" in *zsh) echo zsh ;; *bash) echo bash ;; *) echo other ;; esac
}

# Shell rc this user's INTERACTIVE shells read. TUIMUX_RC overrides it (tests).
#   zsh  → ~/.zshrc       (sourced by every interactive zsh, login or not)
#   bash → ~/.bashrc      (interactive non-login; login shells need the link below)
#   else → ~/.profile
default_rc() {
  case "$(rc_kind)" in
    zsh)  printf '%s' "$HOME/.zshrc" ;;
    bash) printf '%s' "$HOME/.bashrc" ;;
    *)    printf '%s' "$HOME/.profile" ;;
  esac
}

# bash login shells (e.g. macOS Terminal.app / Ghostty) read .bash_profile (or
# .bash_login / .profile), NOT .bashrc — so the autostart block in .bashrc wouldn't
# run there unless one of those sources .bashrc. This is the file we ensure does.
# TUIMUX_LOGIN_RC overrides it (tests).
bash_login_profile() {
  local f
  for f in "$HOME/.bash_profile" "$HOME/.bash_login" "$HOME/.profile"; do
    [ -f "$f" ] && { printf '%s' "$f"; return; }
  done
  printf '%s' "$HOME/.bash_profile"   # none exist → the default login file to create
}

# Block helpers: present? / append (idempotent, keeps a separating newline) /
# remove the marked region. index() matches the markers literally (no regex).
_block_present() { grep -qF "$2" "$1" 2>/dev/null; }   # $1=file $2=begin-marker
_block_append() {                          # $1=file $2=snippet-fn [extra args → fn]
  local f="$1" fn="$2"; shift 2
  [ -s "$f" ] && [ -n "$(tail -c1 "$f" 2>/dev/null)" ] && printf '\n' >> "$f"
  "$fn" "$@" >> "$f"
}
_block_remove() {                                        # $1=file $2=begin $3=end
  local tmp; [ -f "$1" ] || return 0
  tmp="$(mktemp)" || return 1
  awk -v b="$2" -v e="$3" 'index($0,b){s=1} !s; index($0,e){s=0}' "$1" > "$tmp" \
    && mv "$tmp" "$1" || { rm -f "$tmp"; return 1; }
}

# Login-shell link block, added to .bash_profile/.profile so bash login shells pull
# in .bashrc (and thus the autostart block). Only added when that file doesn't
# already reference .bashrc — we never duplicate an existing source.
autostart_login_snippet() {
cat <<'SNIP'
# >>> tuimux autostart (login) >>>
# Load .bashrc in login shells (macOS Terminal.app/Ghostty) so tuimux autostart runs there too.
[ -f "$HOME/.bashrc" ] && . "$HOME/.bashrc"
# <<< tuimux autostart (login) <<<
SNIP
}

# The rc block installed by `tuimux autostart on`. $1 = the ABSOLUTE path to the
# tuimux binary (baked in at install time): a fresh terminal usually hasn't
# activated the conda env tuimux lives in, so a bare `tuimux` wouldn't be on PATH —
# the absolute path always resolves. It generates the same happy-curie names tuimux
# uses elsewhere (`__autoname`), and if it can't run for any reason the session
# falls back to tmux's numbering. The heredoc is UNQUOTED so the path interpolates;
# every live shell var is escaped (\$) to stay literal in your rc. set-titles match
# the dashboard's window detection ("go to"); the skip-marker is how tuimux's OWN
# spawned tabs opt out (see term_spawn).
autostart_snippet() {
  local self="${1:-tuimux}"
cat <<SNIP
# >>> tuimux autostart >>>
# Auto-attach every new interactive terminal to its own tmux session, so it
# persists and shows up in the tuimux dashboard. Toggle: tuimux autostart off
# Skip once (e.g. to launch the dashboard itself): TUIMUX_NO_AUTOTMUX=1 <command>
if [ -z "\$TMUX" ] && [ -z "\$SSH_CONNECTION" ] && [ -z "\$TUIMUX_NO_AUTOTMUX" ] \\
   && command -v tmux >/dev/null 2>&1; then
  case \$- in *i*)
    if [ -s "\$HOME/.cache/tuimux/next-tab" ]; then
      # a tab tuimux asked Ghostty for: run the attach command left for it
      _tx_cmd="\$(command cat "\$HOME/.cache/tuimux/next-tab")"
      command rm -f "\$HOME/.cache/tuimux/next-tab"
      eval "\$_tx_cmd"
      unset _tx_cmd
    elif [ -e "\$HOME/.cache/tuimux/skip-autostart" ]; then
      command rm -f "\$HOME/.cache/tuimux/skip-autostart"   # this tab was opened by tuimux
    else
      _tx_name="\$('$self' __autoname 2>/dev/null || command tuimux __autoname 2>/dev/null)"
      # The title options go in the same tmux call as new-session: on their own
      # they can't reach a server that isn't running yet (the first terminal).
      _tx_new() { tmux set -g set-titles on \\; set -g set-titles-string '#S · #W' \\; new-session "\$@"; }
      # An explicit if, NOT a ":+" alternate-value expansion: zsh doesn't word-split
      # that, so tmux would get one "-s name" token → a " name" with a leading space.
      if [ -n "\$_tx_name" ]; then _tx_new -s "\$_tx_name" 2>/dev/null || _tx_new
      else _tx_new; fi
      unset _tx_name; unset -f _tx_new
    fi ;;
  esac
fi
# <<< tuimux autostart <<<
SNIP
}

# Whether the installed autostart block can hand a command to a new tab (blocks
# written before that existed can't; `tuimux autostart on` rewrites them).
autostart_has_tabs() {
  grep -qF 'tuimux/next-tab' "${TUIMUX_RC:-$(default_rc)}" 2>/dev/null
}

# Machine-readable autostart state for the dashboard: prints "on" or "off".
autostart_state() {
  local rc; rc="${TUIMUX_RC:-$(default_rc)}"
  _block_present "$rc" '# >>> tuimux autostart >>>' && echo on || echo off
}

autostart() {
  local action="${1:-status}" rc lp kind did=0
  rc="${TUIMUX_RC:-$(default_rc)}"
  kind="$(rc_kind)"
  lp="${TUIMUX_LOGIN_RC:-$(bash_login_profile)}"
  case "$action" in
    on)
      have tmux || { err "tmux is not installed here."; exit 1; }
      # A block from an older tuimux is replaced, so it gains what newer ones do.
      if _block_present "$rc" '# >>> tuimux autostart >>>' && ! autostart_has_tabs; then
        _block_remove "$rc" '# >>> tuimux autostart >>>' '# <<< tuimux autostart <<<' \
          || { err "failed to update $rc"; exit 1; }
      fi
      _block_present "$rc" '# >>> tuimux autostart >>>' \
        || { _block_append "$rc" autostart_snippet "$SELF" || { err "failed to write $rc"; exit 1; }; did=1; }
      # bash login shells (macOS) read .bash_profile/.profile, not .bashrc — make
      # sure one of them sources .bashrc, unless it already references it.
      if [ "$kind" = bash ] \
         && ! _block_present "$lp" '# >>> tuimux autostart (login) >>>' \
         && ! grep -q 'bashrc' "$lp" 2>/dev/null; then
        _block_append "$lp" autostart_login_snippet && did=1
      fi
      if [ "$did" = 1 ]; then
        note "autostart ON ($rc) — every new terminal now attaches to its own tmux session."
        [ "$kind" = bash ] && _block_present "$lp" '# >>> tuimux autostart (login) >>>' \
          && note "(also linked $lp → .bashrc so login shells pick it up.)"
        note "launch the dashboard itself without it:  TUIMUX_NO_AUTOTMUX=1 tuimux"
        note "open a new terminal (or restart your shell) for it to take effect."
      else
        note "autostart already on ($rc) — nothing to do."
      fi
      ;;
    off)
      _block_present "$rc" '# >>> tuimux autostart >>>' \
        && { _block_remove "$rc" '# >>> tuimux autostart >>>' '# <<< tuimux autostart <<<' \
             || { err "failed to update $rc"; exit 1; }; did=1; }
      if [ "$kind" = bash ] && _block_present "$lp" '# >>> tuimux autostart (login) >>>'; then
        _block_remove "$lp" '# >>> tuimux autostart (login) >>>' '# <<< tuimux autostart (login) <<<' && did=1
      fi
      [ "$did" = 1 ] && note "autostart OFF ($rc) — new terminals no longer auto-attach." \
                     || note "autostart already off — nothing to do."
      ;;
    status)
      if _block_present "$rc" '# >>> tuimux autostart >>>'; then
        note "autostart: on ($rc)"
      else
        note "autostart: off ($rc)"
      fi
      ;;
    *) err "usage: tuimux autostart on|off|status"; exit 1 ;;
  esac
}

# ----- mouse (tmux mouse mode: wheel scrolls the pane, not shell history) -----
# tmux's config; TUIMUX_TMUX_CONF overrides it (tests). It's read when a tmux
# SERVER starts, so we also apply the change live to any running server.
tmux_conf() { printf '%s' "${TUIMUX_TMUX_CONF:-$HOME/.tmux.conf}"; }

mouse_snippet() {   # $1 = on|off
cat <<SNIP
# >>> tuimux mouse >>>
set -g mouse ${1:-on}
# <<< tuimux mouse <<<
SNIP
}

# What the block in tmux's config says: "on", "off", or nothing when there is no
# block (you never chose).
mouse_choice() {
  awk '/^# >>> tuimux mouse >>>/{s=1} s && $1=="set" && $3=="mouse"{print $4; exit} /^# <<< tuimux mouse <<</{s=0}' \
    "$(tmux_conf)" 2>/dev/null
}

# Mouse mode in the sessions tuimux opens from this computer: prints "on" or "off".
# On unless you turned it off — every open applies it (see tmux_opts), so an
# explicit "off" has to be recorded, not just be the absence of "on".
mouse_state() {
  [ "$(mouse_choice)" = off ] && echo off || echo on
}

# `tuimux mouse on|off|status` — persist the choice in ~/.tmux.conf (so new tmux
# servers pick it up) AND apply it to any running server now (so it takes effect
# without restarting tmux). on: wheel scrolls the pane; off: back to tmux's default.
mouse() {
  local action="${1:-status}" conf; conf="$(tmux_conf)"
  case "$action" in
    on|off)
      if [ "$(mouse_choice)" = "$action" ]; then
        note "mouse already $action ($conf) — nothing to do."
      else
        _block_remove "$conf" '# >>> tuimux mouse >>>' '# <<< tuimux mouse <<<' \
          && _block_append "$conf" mouse_snippet "$action" || { err "failed to write $conf"; exit 1; }
        if [ "$action" = on ]; then
          note "mouse ON ($conf) — the wheel now scrolls the pane (hold Option to select text)."
        else
          note "mouse OFF ($conf) — sessions tuimux opens leave the mouse to the terminal."
        fi
      fi
      tmux set -g mouse "$action" 2>/dev/null   # apply to the running server immediately
      ;;
    status)
      case "$(mouse_choice)" in
        on)  note "mouse: on ($conf)" ;;
        off) note "mouse: off ($conf)" ;;
        *)   note "mouse: not set — on in the sessions tuimux opens (turn it off: tuimux mouse off)" ;;
      esac
      ;;
    *) err "usage: tuimux mouse on|off|status"; exit 1 ;;
  esac
}

# ----- first run -------------------------------------------------------------
# On the very first run (pip can't reliably run post-install hooks, so we do it
# here), turn on the sensible defaults: autostart + mouse scroll. A one-time
# marker means it never repeats — so it won't fight a later `… off`, and upgrades
# don't re-enable. TUIMUX_STATE_DIR overrides the marker location (tests).
first_run_setup() {
  local state marker
  state="${TUIMUX_STATE_DIR:-$HOME/.config/tuimux}"
  marker="$state/initialized"
  [ -e "$marker" ] && return 0
  mkdir -p "$state" 2>/dev/null
  : > "$marker"   # mark first, so a hiccup can't make this loop on every launch
  note "tuimux first run — enabling autostart + mouse scroll by default"
  note "(turn either off any time:  tuimux autostart off  /  tuimux mouse off)"
  autostart on >/dev/null 2>&1
  mouse on >/dev/null 2>&1
}

# ----- doctor ----------------------------------------------------------------
doctor() {
  printf 'tuimux doctor\n==============\n'
  for dep in tailscale ssh tmux; do
    if have "$dep"; then printf '  [ok]   %s\n' "$dep"
    else printf '  [MISS] %s\n' "$dep"; fi
  done
  echo
  local self_ip owner hosts h
  self_ip="$(tailscale ip -4 2>/dev/null | head -1)"
  # plain status already prints the owner as "miquel@" (login handle + @) — enough
  owner="$(tailscale status 2>/dev/null | awk -v ip="$self_ip" '$1==ip {print $3; exit}')"
  printf 'this machine: %s  (owner %s)\n' "${self_ip:-?}" "${owner:-?}"
  printf 'login user:   %s  (default; unmapped hosts use this)\n' "$TUIMUX_LOGIN"
  if [ -n "$TUIMUX_LOGINS" ]; then
    printf 'per-host:     %s\n' "$TUIMUX_LOGINS"
  fi
  # how this machine will open sessions in new terminal surfaces
  if [ "$(os_kind)" = linux ]; then
    local lt ld jump
    lt="$(linux_term)"; ld="$(linux_display)"
    case "$lt" in
      gnome)   lt="GNOME Terminal (tabs + windows)"; have gnome-terminal || lt="$lt — NOT FOUND" ;;
      ptyxis)  lt="Ptyxis (tabs + windows)"; have ptyxis || lt="$lt — NOT FOUND" ;;
      ghostty)
        lt="Ghostty (tabs with autostart and a single Ghostty window; else windows)"
        if ! have ghostty; then lt="$lt — NOT FOUND"
        elif [ "$(autostart_state)" = on ] && ! autostart_has_tabs; then
          lt="$lt — run \"tuimux autostart on\" again to enable tabs"
        fi ;;
      custom)  lt="custom: $TUIMUX_TERM_CMD" ;;
      generic) lt="${TERMINAL:-x-terminal-emulator} (windows)"; have "${TERMINAL:-x-terminal-emulator}" || lt="$lt — NOT FOUND" ;;
    esac
    if [ "$ld" = x11 ] && { have wmctrl || have xdotool; }; then jump="jump-to-window + OPEN IN: yes"
    elif [ "$ld" = x11 ]; then jump="jump-to-window + OPEN IN: install wmctrl or xdotool"
    else jump="jump-to-window + OPEN IN: unavailable on Wayland (always a new surface)"; fi
    printf 'terminal:     linux → %s\n' "$lt"
    printf 'display:      %s — %s\n\n' "$ld" "$jump"
  elif have osascript; then
    case "$(term_kind)" in
      ghostty) printf 'terminal:     %s → new tabs/windows via Ghostty\n\n' "${TERM_PROGRAM:-?}" ;;
      *)       printf 'terminal:     %s → new windows via Apple Terminal.app\n\n' "${TERM_PROGRAM:-?}" ;;
    esac
  else
    printf 'terminal:     opening sessions in new tabs/windows needs macOS (osascript)\n\n'
  fi
  hosts="$(discover_hosts)" || return 1
  printf 'machines:\n'
  local probe lg
  for h in $hosts; do
    if is_local "$h"; then
      if have tmux; then printf '  [ok]   %-15s this machine (local)\n' "$h"
      else printf '  [warn] %-15s this machine — tmux NOT installed\n' "$h"; fi
      continue
    fi
    # Reachability is per-login (you may SSH as one user but be denied as another),
    # so probe each mapped login for the host and report one line apiece.
    while IFS= read -r lg; do
      [ -n "$lg" ] || continue
      probe="$(rssh_as "$lg" "$h" 'command -v tmux >/dev/null 2>&1 && echo tmux-ok || echo tmux-missing' 2>/dev/null)"
      case "$probe" in
        tmux-ok)      printf '  [ok]   %-15s ssh + tmux  (as %s)\n' "$h" "$lg" ;;
        tmux-missing) printf '  [warn] %-15s ssh ok, tmux NOT installed  (as %s)\n' "$h" "$lg" ;;
        *)            printf '  [FAIL] %-15s no Tailscale SSH as %s (run "sudo tailscale up --ssh" there + check ACLs)\n' "$h" "$lg" ;;
      esac
    done <<EOF
$(logins_for "$h")
EOF
  done
}

# ----- devices ---------------------------------------------------------------
# A flat catalog of every device in the tailnet (whoever owns it), up or down —
# the team fleet at a glance, without launching the dashboard.
cmd_devices() {
  have tailscale || { err "tailscale not found"; exit 1; }
  printf '%-22s %-12s %-9s %-6s %s\n' HOST OWNER OS STATE 'LAST SEEN'
  local status; status="$(tailscale status 2>/dev/null)"
  export _TUIMUX_TS_TAGS; _TUIMUX_TS_TAGS=""
  case "$status" in *tagged-devices*) _TUIMUX_TS_TAGS="$(tag_labels)" ;; esac
  printf '%s\n' "$status" | awk '
    BEGIN {
      n=split(ENVIRON["_TUIMUX_TS_TAGS"], TL, "\n")
      for (i=1;i<=n;i++) { t=index(TL[i],"\t"); if (t>0) TAGS[substr(TL[i],1,t-1)]=substr(TL[i],t+1) }
    }
    $1=="" { next }
    {
      host=$2; owner=$3; os=$4   # owner already reads "miquel@" from plain status
      if (owner=="tagged-devices" && (host in TAGS)) owner=TAGS[host]
      state="up"; seen=""
      if ($0 ~ /offline/) {
        state="down"; n=index($0,"last seen ")
        if (n>0) { seen=substr($0,n+10); sub(/[[:space:]]+$/,"",seen) }
      }
      printf "%-22s %-12s %-9s %-6s %s\n", host, owner, os, state, seen
    }'
}

# ----- per-host logins -------------------------------------------------------
# Persist KEY="VALUE" into the config file, creating it (and its dir) if needed
# and replacing any existing assignment so the line never duplicates. VALUE is
# only ever the validated, space-joined login map, so plain double-quoting is safe.
set_config_kv() {
  local key="$1" val="$2" tmp
  mkdir -p "$(dirname "$CONFIG_FILE")" 2>/dev/null || true
  [ -f "$CONFIG_FILE" ] || : > "$CONFIG_FILE"
  tmp="$(mktemp "${TMPDIR:-/tmp}/tuimux.XXXXXX")" || { err "could not write config"; return 1; }
  awk -v k="$key" -v v="$val" '$0 ~ "^"k"=" {next} {print} END {print k"=\""v"\""}' \
    "$CONFIG_FILE" > "$tmp" && mv "$tmp" "$CONFIG_FILE"
}

# A login token must be a bare host/user name — no spaces, '=', or quotes — so it
# round-trips safely through the space-separated, '='-delimited TUIMUX_LOGINS map.
valid_login_token() { case "$1" in ""|*[!A-Za-z0-9._-]*) return 1 ;; *) return 0 ;; esac; }

# A comma-list of login tokens: every element a valid token, no duplicates, at
# least one present. Empty elements (from a stray "a,," ) are ignored, not errors.
valid_login_list() {
  local rest="$1" e seen=""
  while [ -n "$rest" ]; do
    e="${rest%%,*}"
    case "$rest" in *,*) rest="${rest#*,}" ;; *) rest="" ;; esac
    [ -n "$e" ] || continue
    valid_login_token "$e" || return 1
    case " $seen " in *" $e "*) return 1 ;; esac
    seen="$seen $e"
  done
  [ -n "$seen" ]
}

# TUIMUX_LOGINS with one host's mapping removed — or, with a user, just that user
# removed from the host's comma-list (dropping the whole token when its last user
# goes, so discovery stops surfacing a shared box you no longer log in to).
logins_without() {
  local drop="$1" dropuser="${2:-}" tok out="" h v newv rest e
  for tok in $TUIMUX_LOGINS; do
    case "$tok" in *=?*) h="${tok%%=*}"; v="${tok#*=}" ;; *) continue ;; esac
    if [ "$h" = "$drop" ]; then
      [ -z "$dropuser" ] && continue          # drop the whole host mapping
      newv=""; rest="$v"                       # rebuild list without dropuser
      while [ -n "$rest" ]; do
        e="${rest%%,*}"
        case "$rest" in *,*) rest="${rest#*,}" ;; *) rest="" ;; esac
        { [ -n "$e" ] && [ "$e" != "$dropuser" ]; } || continue
        newv="$newv${newv:+,}$e"
      done
      [ -n "$newv" ] || continue               # last user removed → drop token
      out="$out${out:+ }$h=$newv"
    else
      out="$out${out:+ }$tok"
    fi
  done
  printf '%s' "$out"
}

# `tuimux login` — manage the per-host SSH username map (TUIMUX_LOGINS). A host may
# map to a comma-list of users, all probed (each has its own tmux server); the
# first is the connect-as default.
#   tuimux login                        list current mappings
#   tuimux login <host> <user[,user…]>  set/replace the whole list
#   tuimux login --add <host> <user>    append one user (dedup)
#   tuimux login --rm  <host>           remove the host; --rm <host> <user> one user
cmd_login() {
  local tok host user base cur newv
  case "${1:-}" in
    "")
      if [ -z "$TUIMUX_LOGINS" ]; then
        printf 'No per-host logins set — every host uses "%s".\n' "$TUIMUX_LOGIN"
      else
        printf 'Per-host SSH logins (unmapped hosts use "%s"):\n' "$TUIMUX_LOGIN"
        for tok in $TUIMUX_LOGINS; do
          case "$tok" in *=?*) printf '  %-20s %s\n' "${tok%%=*}" "$(printf '%s' "${tok#*=}" | sed 's/,/, /g')" ;; esac
        done
      fi ;;
    --rm)
      host="${2:-}"; user="${3:-}"
      [ -n "$host" ] || { err "usage: tuimux login --rm <host> [user]"; exit 1; }
      set_config_kv TUIMUX_LOGINS "$(logins_without "$host" "$user")" \
        && { [ -n "$user" ] && note "removed $user from $host" || note "removed login mapping for $host"; }
      ;;
    --add)
      host="${2:-}"; user="${3:-}"
      [ -n "$user" ] || { err "usage: tuimux login --add <host> <user>"; exit 1; }
      valid_login_token "$host" || { err "invalid host name: '$host'"; exit 1; }
      valid_login_token "$user" || { err "invalid user name: '$user'"; exit 1; }
      cur="$(mapping_for "$host")"
      case ",$cur," in *",$user,"*) note "$host already maps $user"; return 0 ;; esac
      newv="${cur:+$cur,}$user"; base="$(logins_without "$host")"
      set_config_kv TUIMUX_LOGINS "${base:+$base }$host=$newv" \
        && note "added $user to $host ($newv)"
      ;;
    *)
      host="$1"; user="${2:-}"
      [ -n "$user" ] || { err "usage: tuimux login <host> <user[,user...]>"; exit 1; }
      valid_login_token "$host" || { err "invalid host name: '$host'"; exit 1; }
      valid_login_list "$user"  || { err "invalid user list: '$user'"; exit 1; }
      base="$(logins_without "$host")"
      set_config_kv TUIMUX_LOGINS "${base:+$base }$host=$user" \
        && note "set $host → $user"
      ;;
  esac
}

# ----- dispatch --------------------------------------------------------------
case "${1:-}" in
  attach        ) shift; attach_here "${1:-}" ;;
  detach        ) detach_here ;;
  autostart     ) shift; autostart "${1:-}" ;;
  mouse         ) shift; mouse "${1:-status}" ;;
  init          ) shift; init_host "${1:-}" ;;
  login         ) shift; cmd_login "$@" ;;
  devices       ) cmd_devices ;;
  doctor        ) doctor ;;
  # ----- backend called by the Textual UI -----
  __hosts       ) hosts_data ;;
  __probe       ) shift; probe_host "${1:-}" "${2:-}" ;;
  __peek        ) shift; peek_pane "${1:-}" "${2:-}" "${3:-}" ;;
  __login       ) printf '%s\n' "$TUIMUX_LOGIN" ;;
  __loginfor    ) shift; login_for "${1:-}"; echo ;;
  # the raw comma-list mapped for a host (empty if none) — dialog prefill
  __loginsfor   ) shift; mapping_for "${1:-}"; echo ;;
  # set a mapping (host user); an empty user removes it
  __setlogin    ) shift; if [ -n "${2:-}" ]; then cmd_login "${1:-}" "${2:-}" >/dev/null 2>&1; else cmd_login --rm "${1:-}" >/dev/null 2>&1; fi ;;
  # in a tab of its own: close it when done; if the tab is closed under us, just
  # forget its id
  __attach      ) shift; trap tab_close_self EXIT
                  trap 'rm -f "$TUIMUX_TABS/${TUIMUX_TAB:-.}" 2>/dev/null; trap - EXIT; exit 129' HUP TERM
                  do_attach "${1:-}" "${2:-}" "${3:-}" "${4:-}" exec "${5:-}" ;;
  # __open <tab|window|auto> <host> <login> <session> <attach|new> [start folder]
  __open        ) shift; open_surface "${1:-}" "${2:-}" "${3:-}" "${4:-}" "${5:-}" "${6:-}" ;;
  __detach      ) shift; detach_session "${1:-}" "${2:-}" "${3:-}" ;;
  __fit         ) shift; rssh_as "${2:-}" "${1:-}" "$(remote_script fit "${3:-}")" ;;
  __killraw     ) shift; rssh_as "${2:-}" "${1:-}" "$(remote_script kill "${3:-}")" ;;
  __renameto    ) shift; rssh_as "${2:-}" "${1:-}" "$(remote_script rename "${3:-}" "${4:-}")" ;;
  # print (don't run) the remote script for a dashboard action: __remote <kind> [args]
  __remote      ) shift; remote_script "$@" ;;
  # run a read-only remote_script on a host: __read <kind> <host> <login> [args]
  __read        ) shift; k="${1:-}" h="${2:-}" l="${3:-}"; shift 3; rssh_as "$l" "$h" "$(remote_script "$k" "$@")" ;;
  # start a routine (prompt on stdin): __launch <session> <folder> <name> <host> <login>
  __launch      ) shift; rssh_as "${5:-}" "${4:-}" "$(launch_script "$@")" ;;
  # copy a file or folder here: __download <host> <login> <file|dir> <remote> <local>
  __download    ) shift; download_path "${1:-}" "${2:-}" "${3:-}" "${4:-}" "${5:-}" ;;
  __windows     ) list_windows ;;
  __selfwin     ) self_winid ;;
  __autoname    ) docker_name ;;
  __tailscale   ) ts_state ;;
  __settings    ) printf 'autostart=%s\nmouse=%s\n' "$(autostart_state)" "$(mouse_state)" ;;
  __firstrun    ) first_run_setup ;;
  __console     ) open_console ;;
  __openurl     ) shift; open_url "${1:-}" ;;
  __awaketoggle ) shift; toggle_awake "${1:-}" "${2:-}" >/dev/null 2>&1 ;;
  -h|--help|"" ) usage ;;
  *             ) usage; exit 1 ;;
esac
