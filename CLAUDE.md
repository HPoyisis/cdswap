# cdswap — contributor and agent guide

cdswap lets several Claude Desktop accounts share the same Code sessions, archives and local routines, switches the desktop app's signed-in account, and records a sidebar group/pin template for the `/cdswap-groups` slash command. Commands, account numbering and the full-screen UI follow [claude-swap](https://github.com/realiti4/claude-swap) (`cswap`). User-facing behaviour, rules and limitations are documented in `README.md` (English) and `README.zh-TW.md` (Traditional Chinese); keep both in sync when behaviour changes.

## Running tests (no build step)

- Core self-test: `python tests/test_cdswap.py` (stdlib only, runs in temp dirs). It **must end with `cdswap self-test: all passed`**. Exit code 0 alone is not proof: on a synced or nearly full disk a script can be read as an empty file and "pass" without running anything. Any change to a rule needs this run plus a new assertion.
- UI self-test: `python tests/test_cdswap_tui.py` in an environment where claude-swap is installed. It must end with `cdswap UI self-test: all passed`. Run it after every claude-swap upgrade.
- UI visual check: in an environment with claude-swap, drive the app with Textual's `App.run_test()` and `save_screenshot()` to get an SVG, then convert it to PNG to compare with cswap (on macOS `qlmanage -t -s 1500 <file.svg>`; CJK glyph overlap in the PNG is a font issue of the converter, not of the terminal).
- Real-data drill (read-only on the real data; writes only to a copy): copy the app's `claude-code-sessions` directory and its two sibling files `claude_desktop_config.json` and `cowork-enabled-cli-ops.json` into `<tmp>/Claude/`, then run
  `python -m cdswap sync --root <tmp>/Claude/claude-code-sessions --state <tmp>/state -y --no-app`.
  Check that a second run reports no changes and that `python -m cdswap restore --root <tmp>/Claude/claude-code-sessions --state <tmp>/state -y --no-app` leaves the copy byte-identical to the original. Delete the copy afterwards.
- Tests must never touch real data or real tools: they point `APP_LOG` at a temp file, replace `CSWAP` with a fake script and `cswap_accounts` with a fake mapping, and set the language flag `ZH` directly. Never call a real `cswap switch` from a test.

## Layout

```
cdswap/__init__.py               __version__
cdswap/__main__.py               python -m cdswap
cdswap/cli.py                    core: discover, plan, apply, backups, login snapshots, commands (stdlib only)
cdswap/tui.py                    full-screen UI, subclasses claude-swap's Textual app
cdswap/commands/cdswap-groups.md /cdswap-groups slash command (installed by `cdswap install-command`)
tests/test_cdswap.py             core self-test (stdlib)
tests/test_cdswap_tui.py         UI self-test (needs claude-swap)
tools/probe_windows.py           Windows diagnostic (see Windows notes)
```

## Architecture

- **`cli.py`** is the whole engine and depends only on the standard library. `discover()` finds each account's home org; `load_account()` reads one org directory and raises `FormatError` on anything unexpected; it keeps no raw file bytes and stores equal JSON values once through `share()` (each session file carries its own ~250 KB copy of the account's connector config, `remoteMcpServersConfig`; holding all of them took about 3 GB for 3,000 sessions), and a copy that must stay byte-identical to its source is read again by `file_bytes()`; `plan()` builds the full set of writes/removes and the new state from a three-way merge against `state.json`; `apply()` backs up, then writes; `restore_plan()` turns a backup into writes/removes that go through `apply()` again. `main()` is the argparse entry point. User-visible strings go through `t(en, zh)`; `ZH` is decided once from `CDSWAP_LANG`, then `LC_ALL`/`LC_MESSAGES`/`LANG`, then (Windows) the user UI language.
- **`tui.py`** subclasses claude-swap's `CswapApp`. It intercepts `push_screen` to swap cswap's dashboard and switch screens for cdswap's versions, and wraps `source.take` so the snapshot marks the account the app is signed in to as active and adds session counts. Actions call `cli.main()` in a worker thread with stdout/stderr redirected line by line into a progress modal. Any import failure of claude-swap internals is raised as `ImportError`, and `cli.launch_tui()` falls back to the text list.
- **`commands/cdswap-groups.md`** is run by Claude inside the desktop app: it calls `cdswap groups --json`, applies groups and pins with the app's `mcp__ccd_sidebar__*` tools, then calls `cdswap groups --applied`.

## Iron rules

- **Agents must never run `switch`, `sync`, `restore` or `add` against real data.** They quit Claude Desktop, which stops every session in it, including the agent's own. cdswap refuses these when `CLAUDECODE` is set and `--root` is the real directory. Agents may run `--dry-run`, `list`, `status`, `groups`, `backups`, `help`, and any command against a copy via `--root`/`--state`. Real operations are run by the user in their own terminal.
- Write only after the app has quit, and re-plan after quitting before applying (the app may write files while it shuts down).
- Any unexpected file format raises `FormatError` → stop with **zero writes** (exit 2). When the app changes a format, confirm the new format first and then update the guard; never relax a guard into "skip what we don't understand".
- **Never modify loaded session data in place.** `share()` makes equal values one object across sessions and accounts, so an in-place change would leak into other sessions' files. Copy the dict and replace top-level keys, as `plan()` does.
- The backup must be complete before any write: files go into a `.partial` directory, the manifest is written, then the directory is renamed. Restores always go through `apply()`, so a restore is itself backed up and can be undone.
- **Sidebar groups and new-session presets live in the app's web layer** (embedded Local Storage, origin https://claude.ai, one store shared by all accounts and keyed by account/org, e.g. `LSS-persisted.dframe-group-scopes`). `claude_desktop_config.json` and `ccd-session-presets.json` are copies the app writes out; external writes are overwritten when the app starts or signs in (observed 2026-10-15). **Never write those two files, and never edit LevelDB directly** (a corrupted store can wipe all of Local Storage). Groups are applied only through the app's `ccd_sidebar` tools via `/cdswap-groups`.
- **Pins also live in the web layer** (web store `starred-local-code-sessions`); `isStarred` in the session files is a copy pushed from it (a full push of `true` values at app start, then diffs). After a switch the app pushes back that account's own old pins (observed 2026-10-15; probably tied to the IndexedDB that cdswap swaps, unconfirmed). `move_sessions` unpins a pinned session, so `/cdswap-groups` must group first and pin afterwards. It does so even when the session is already in the target group, and it also removes the session from the pinned section's order (`pinnedOrder`, set by dragging); pinning again only adds it back to `starredIds`, and pins missing from `pinnedOrder` are listed after the ordered ones (read from the app's sidebar code, 2026-11-13). Hence `/cdswap-groups` moves only sessions whose `group` from `list_sessions` differs from the target. A `set_pinned(true)` on an already pinned session is a no-op and keeps its place. Hence `plan()` only trusts `isStarred` changes from the account in `state['pins_ok']`: `switch` resets it to `None`, and `cdswap groups --applied` (run at the end of `/cdswap-groups`) sets it to the current account. Accounts that are not trusted keep their own pin values. `groups --json` returns `pinned` (merged `isStarred`), `pinned_now` and `unpin_candidates`.
- **Login snapshots**: switching swaps only login state (`LOGIN_KEYS` in `config.json`, `LOGIN_FILES`, `LOGIN_DIRS`). Local Storage is never swapped (it holds every account's groups). Before saving, `cowork-enabled-cli-ops.json`'s `ownerAccountId` must equal `config.json`'s `lastKnownAccountUuid`, otherwise stop. Snapshots live only in `~/.local/state/cdswap/logins/<account>/` (0700). Never decrypt, print, log, commit or upload them; never copy them into a synced or version-controlled directory.
- **The UI must look identical to cswap**: change content, not appearance. UI labels are English like cswap's. Textual 8 gotchas: to not inherit key bindings write `class X(Base, inherit_bindings=False)`; `CSS_PATH` must point back at `cswap.tcss` in claude-swap's install directory (a relative path resolves against the subclass's folder); custom modals need their own `align: center middle` (cswap.tcss only styles its three modals); text inside confirm dialogs must go through `rich.markup.escape`. The UI must not keep the full sync plan in memory (it carries every session's data, still a few hundred MB with shared values); keep only the summary.
- **Windows**: PowerShell commands built by cdswap must not contain double quotes (Windows rewrites them when building the command line). Only `claude.exe` under `%LOCALAPPDATA%\AnthropicClaude` counts as the app; the terminal Claude Code `claude.exe` must never match. Quit sends a normal `taskkill` (never `/F`) to the main process only.
- Imports from terminal sessions are the app's job. cdswap never writes session index entries for CLI transcripts; it only reads the app log to remind the user.

## Windows notes

The same code branches on `WIN` (based on a hardware probe, 2026-10-20; the full switch flow has since been tested on a real Windows machine):

- Paths: `DEFAULT_ROOT` = `%APPDATA%\Claude\claude-code-sessions`; `APP_EXE_DIR` = `%LOCALAPPDATA%\AnthropicClaude` (Squirrel install, the app binary is `app-<version>\claude.exe`); `APP_LOG` = `%LOCALAPPDATA%\Claude\logs\main.log` (the copy under Roaming is no longer written).
- `LOGIN_FILES` uses `Network\Cookies` (+ journal), encrypted with the DPAPI key in `Local State`, which is per Windows user and not swapped.
- `win_app_procs()` lists app processes via PowerShell `Get-CimInstance`, filtering by install path and excluding crashpad. `win_main_pids()` picks the process whose parent is not an app process. `quit_app()` sends `taskkill /PID …` without `/F` and waits up to 5 minutes (`do_quit()`), because with a Code session running the app asks for confirmation and the user must confirm or quit from the tray. `open_app()` uses `explorer.exe shell:AppsFolder\com.squirrel.AnthropicClaude.claude`.
- `lock_nb()` uses `msvcrt`; `replace()` retries briefly when antivirus or indexing holds a just-written file.
- Observed on hardware: with no session running, the main process exits within about 1 s and the AppID reopens the app in about 0.5 s; with a Code session running, it did not exit within 20 s (a confirmation dialog is the likely cause, unconfirmed).
- `tools/probe_windows.py` is a diagnostic: it does not modify app files and masks UUIDs and emails in its report (written to `probe-out/`, which is git-ignored). `--quit-test` closes the app after asking. Run on macOS it is its own self-test. The macOS self-tests cover saving/swapping/signing out with the `Network\Cookies` subfolder and process-list parsing; PowerShell itself and the full Windows switch flow can only be verified on Windows.

## Domain vocabulary

- **CCS**: the app's `claude-code-sessions` directory (`~/Library/Application Support/Claude/claude-code-sessions`; Windows `%APPDATA%\Claude\claude-code-sessions`). Layout `<account>/<org>/`.
- **Home org**: the org directory under an account that holds its `local_*.json` files. Determined once and remembered in `state.json` `homes`; config keys are `account/org`. Several accounts may share one home org (members of the same Team/Enterprise org), so never key anything by org alone.
- **sid**: `local_<uuid>`, both the file stem and the JSON `sessionId`. Deletion markers are `deleted_<uuid>`. `forkedFromSessionId` = nested under a parent session (moves with the parent in the sidebar).
- **Winning copy**: when one sid exists in several accounts, the copy with the largest `lastActivityAt`; it decides conversation-progress fields only. `STATE_FIELDS` (`isArchived`, `isStarred`, `title`) take the copy changed since the last sync.
- **ACCOUNT_LOCAL**: per-account connector fields (`remoteMcpServersConfig`, `enabledMcpTools`); the target account keeps its own values when a copy is overwritten.
- **merge3 / prev**: three-way merge with base = the value in `state.json` after the last sync. `prev` = the accounts that took part in the last sync (an account not in `prev` cannot express deletions).
- **Group template**: `state.json` `groups`, captured on every switch/sync from the currently signed-in account (only that account's config copy is fresh), stored as group names plus session lists.
- **pins_ok**: the account whose `isStarred` changes are trusted (see Iron rules).
- **Login snapshot**: `~/.local/state/cdswap/logins/<account>/` (`config-keys.json` + login files + `IndexedDB`).
- **cswap mapping** (`cswap_accounts()` + `cswap_of()`): `cswap list --json` gives number, email and org but no account UUID, so the UUID comes from cswap's own `sequence.json` (`CSWAP_SEQ`; trusted only when the slot's email matches). An app account matches the cswap account with its UUID; failing that, its home org, only when that org is one-to-one on both sides. Without cswap, accounts have no number and are switched by UUID prefix (≥ 6 characters); `list` then prints how to add it. `uv tool install` links only cdswap's own commands, so the README installs with `--with-executables-from claude-swap`. Do not add a `cswap` console script to `pyproject.toml` instead: uv refuses to install over an existing `cswap`, so `uv tool install cdswap` would fail for everyone who already has claude-swap as its own tool (tested with uv 0.13.5, 2026-11-02).
- **CLI import**: the app's native Troubleshooting › Import Claude Code CLI Sessions… (main-process `scanRecoverableCliSessions` / `recoverCliSessions`; adopted entries carry `adoptedFromOtherSurface: true` and `indexedAt`). cdswap only reads `APP_LOG`: the last `Probe: N importable` minus any later `Recovery complete: recovered=R`.
- **link-cli**: `settings.json` `link_cli` (default false). When on, `switch` finishes with `cswap switch <number>` (numeric argument, no prompt; failure only prints a notice).

## State directory

`~/.local/state/cdswap/` (0700): `state.json` (merge base, homes, groups, pins_ok), `settings.json`, `backups/<id>/` (latest 10 kept), `logins/<account>/`, `lock`.
