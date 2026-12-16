# Routines

Claude prompts you run on a schedule, each on one fixed computer. When one is due, tuimux starts a `routine-<name>` session there with `claude` already working on the prompt, and it waits for you to join. The dashboard is the scheduler: routines start while it's open, and anything missed starts once when you next open it.

`v` switches the bottom panel between the preview, your routines and nothing. In routines:

| Key | |
|---|---|
| `enter` | run it now (or open its session if a run is open) |
| `n` / `e` / `c` / `x` | add / edit / duplicate / delete (`ctrl+o` in the form opens the prompt in `$EDITOR`) |
| `space` | menu: run or open, mark done, edit, duplicate, turn off or on, delete |
| `d` | mark the current run done (closes its session; closing it yourself counts too) |

Routines are grouped by computer. The panel lists the same computers as the sessions table (yours, or everyone's after `o`), each ending in a `＋ new routine` row: `enter` on it, or `n` anywhere on that computer, adds a routine there. THIS RUN says what to do about the current period's run, and since when: `scheduled` (not started yet; NEXT says when), `working · since 09:00`, `answer it · since Mon` (Claude asked you something), `read it · since Mon` (it finished and you haven't looked), `close it`, `done Mon ✓`, `failed Mon`. Amber means it waits on you, red that something broke; only `answer it` blinks, and the sessions box's border counts what waits on you from any view. When the work looks finished, Claude asks “Done with <name>?”; yes notes a one-line outcome and closes the run (`ask_done = false` skips it). The card under the table shows what a run produced and the runs before it. MODE says whether a routine is `interactive` or `unattended`.

They live in `~/.config/tuimux/routines.toml`. The form asks for the name, computer, schedule, folder, prompt and mode; `login` and `ask_done` are set here only:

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

**Unattended routines** run `claude -p` instead: Claude asks nothing, and THIS RUN shows `working`, then `done` or `failed`. A run that succeeds closes its session (`done 09:12 ✓`). A failed run keeps it (`failed 09:12 · open`), so `enter` opens it to see what went wrong; the next run replaces it, and `d` closes it sooner. The session shows what Claude does as it goes (this needs `python3` on that computer; without it, only the final answer). With `permissions = "auto"` Claude runs in its auto mode: safe actions go ahead and risky ones are refused. With `"allow list"`, every tool outside `allow` (and your `~/.claude/settings.json` allow rules) is refused. A run that had tools refused shows as `failed · tools refused`, and its card names them. Claude is told to start its last line with `FAILED:` when it couldn't do the job (say a connector it needs is missing); that run shows as `failed · couldn't do it`, and its card says why. The output is kept in `~/.cache/tuimux/routines/<name>.log`. A run that starts with no network (a sleeping laptop wakes briefly now and then) waits for it, a run cut by a network drop is tried again up to three times, and a Mac is kept awake while Claude works. Use them for skills that need no answers from you.
