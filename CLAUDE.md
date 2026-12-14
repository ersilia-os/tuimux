# tuimux — Developer Guide

`tuimux` is a terminal dashboard for tmux sessions across Ersilia's Tailscale tailnet. It follows the Ersilia Python package standard (`ersilia-os/eos-python-package`), with the deviations noted below.

## Working with the user

- **Ask, don't assume.** For any non-trivial decision (approach, naming, a new dependency, an ambiguous case), use `AskUserQuestion` before editing.
- **Plans are mandatory.** Anything beyond a one-line fix or pure read-only investigation must go through plan mode.
- **Surface uncertainty.** When you have multiple reasonable options or are unsure about intent, name them and ask. Don't pick silently.

## Architecture

- `src/tuimux/cli.py` — the `tuimux` entry point. No arguments launches the dashboard; any subcommand is forwarded to the bash engine.
- `src/tuimux/engine.sh` — the bash engine. It does discovery (`tailscale status`), probing over Tailscale SSH, tmux actions, and drives the local terminal emulator. It also implements every subcommand (`attach`, `detach`, `autostart`, `mouse`, `init`, `login`, `devices`, `doctor`) and the internal `__*` commands the dashboard calls.
- `src/tuimux/app.py` — the Textual dashboard: the `Tuimux` app, its lifecycle and rendering. It composes the panels below as mixins, and calls the engine through `hosts.py`.
  - `hosts.py` — talking to machines: engine calls, SSH probes, host actions, and `Host`, the named tuple every fleet row is. `probe.py` reads a probe's text into sessions; `snapshot.py` saves the last table for the next launch; `config.py` holds the dashboard's settings and where they come from. `remote.py` keeps one long-lived SSH shell per computer and login, so an action does not pay a new connection. `fmt.py` — display formatting (ages, folders, session names).
  - `theme.py` — palette, Textual theme, stylesheet, and the column grid both tables share (`fit_columns` chooses the columns a window has room for). `layout.py` applies it before each paint and compacts a short window. `keys.py` lists every key for the `?` help screens: the footers show only the main ones, so a new key goes in `keys.py` too.
  - `sessions_view.py` — `_view`, the sessions table's view-model the tests exercise directly. `fleet.py` keeps hosts and probes fresh; `capacity.py` reads and formats each machine's CPU, RAM and GPU for its header row; `preview.py` mirrors the highlighted pane and switches the panel below the table (`v`); `session_actions.py` holds the session keys; `session_filter.py` the `/` filter and the jump to waiting sessions.
  - `routines_panel.py`, `routine_cells.py`, `routine_actions.py` — the routines panel: rendering and scheduling, its pure cell/status helpers, and its keys. `routines.py` is the registry and run state; `schedule.py` is the schedule language (`daily 09:00`, …).
  - `screens.py` — dialogs and the two `DataTable`s. `routine_form.py` — the form that adds or edits a routine.
  - `browser.py` — the file browser dialog (`b`) and its folders. `viewing.py` is its preview pane (text, and pictures that arrive in stages), `previews.py` formats text files (Markdown, tables, JSON), `file_list.py` is its list and filter box, `transfers.py` its download, open, copy-path and new-session keys, and `keys.py` what its `?` help lists. `files.py` reads a computer's folders and files for it (the engine's `ls`, `head`, `b64` and `thumb` scripts on a shell of its own) and runs downloads (`__download`). `picture.py` is the widget that shows a picture; `images.py` draws it (the Kitty graphics protocol where the terminal speaks it, half-blocks elsewhere; `sips` on macOS to convert, crop and resize); `png.py` reads PNG files with the standard library.
- `config.example` — the authoritative list of `TUIMUX_*` settings. Keep it in sync when the engine gains or loses a setting.

## Deviations from the package standard

- **The CLI is bash, not Click.** The subcommand surface lives in `engine.sh` on purpose: it drives tmux, ssh and terminal emulators directly and is re-invoked inside spawned shells. Do not port it to Click without discussing it first.

## Code style and quality

- **Run ruff before every commit.** `ruff check` and `ruff format` must both pass. `ruff.toml` is the canonical Ersilia config; `pre-commit install` runs it for you, and CI (`.github/workflows/ci.yml`) runs it and `pytest` on every PR.
- **Keep modules under ~600 lines.** Add a mixin or a helper module rather than growing `app.py` back.
- **Docstrings: NumPy convention.** Write succinct NumPy-style docstrings for every public class, function, and method. For private helpers, only add a docstring when the intent isn't obvious from the name and signature.
- **Keep code, docstrings, and docs aligned.** When a subcommand or setting changes, update the engine's usage header, the README, `docs/` and `config.example` in the same commit.

## Tests

- Run `pytest`. The suite is hermetic: the engine runs for real but with stand-ins for `tailscale`, `tmux`, `ssh` and the terminal, so no network, SSH or running Textual app is needed. Keep it that way.
- Smoke-test the user-facing behaviour; skip exhaustive coverage of internals.
- One test file per subject (`tests/test_routines.py`, `tests/test_engine_spawn.py`, …). `tests/conftest.py` sets the tests apart from the computer they run on, before `tuimux` is imported; `tests/helpers.py` holds the builders and engine helpers that several files share. A helper used by one file stays in that file.

## Dependencies and packaging

- **Pin exact versions.** Use `==X.Y.Z` for every entry in `pyproject.toml`. No floors (`>=`), no ranges.
- **Evaluate every new dependency.** Prefer the standard library; the runtime dependencies are deliberately just `textual` and `rich`.
- **Keep `pyproject.toml` in sync with the package**, including `package-data` for `engine.sh`.

## README guidelines

- **Be brutally brief.** The README answers "what is this and how do I use it". Long-form content belongs in `docs/` (`dashboard.md`, `files.md`, `routines.md`, `setup.md`), which the README links to.
- **No AI-style filler.** Skip generic Installation / Contributing / License / Acknowledgements boilerplate.
- Keep the About the Ersilia Open Source Initiative footer, with its logo, as the last section.

## Versioning and releases

- **Semantic versioning only.** Versions are `vMAJOR.MINOR.PATCH`.
- **PyPI releases via GitHub Actions.** `.github/workflows/python-publish.yml` publishes on GitHub release. The git tag, the release name, and `[project].version` in `pyproject.toml` must all match.

## Ersilia ecosystem

- Ersilia maintains a set of skills in [`ersilia-skills`](https://github.com/ersilia-os/ersilia-skills). Check it before writing logic a skill already covers.
