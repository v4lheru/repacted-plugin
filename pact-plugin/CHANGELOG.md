# Changelog

Release notes for rePACTed, newest first. Entries start at the first public release.

`Unreleased` lists what has changed on the main line since the last release and becomes the next version's notes. Each entry says what changed in behaviour and, where it matters, the files involved. An entry marked **Fork action** needs a step from anyone running a clone with local changes (a setting, a migration, a file that moved).

## Unreleased

- Bypass auto-allow (`REPACT_BYPASS_AUTO_ALLOW=1`) answers fewer prompts, closing the gaps a security review found: a Bash call that turns the sandbox off always asks; git and the test and build runners are allowed only when their working directory and every path argument are inside the project or the active worktree, never `TMPDIR` or the scratchpad; long options are judged the way each program reads them, so a prefix of a refused option is refused too; pytest takes options from a fixed list (`--pastebin`, `-p`, `-c`, `-o` and plugin options now ask), `run-tests` takes none, and `cargo` and `go` refuse the options that change where code or config comes from; reads of any dotfile or dot-directory directly under your home folder, or of the Claude desktop app's folder, now ask (there is no list of safe dotfiles), names are compared in any letter case, and paths attached to options get the same checks; `git remote -v` and `get-url` now ask because remote URLs can carry a token, and `git fetch` takes only a few plain flags; writes to `CLAUDE.local.md`, `AGENTS.md`, `.cursor/`, `.githooks/`, `.devcontainer/`, `.github/workflows/`, `.pre-commit-config.yaml`, `pytest.ini` and `.gitattributes` always ask, as do redirects onto a hard link or to `/dev/tcp` and `/dev/udp`. Expect more prompts for reads under `~/.config` or `~/.local` and for git or test runs in a clone outside the project (`hooks/bypass_allow.py`, `reference/config.md`).
- Bypass auto-allow closes the gaps a second security review found. Reads (the Read, Grep and Glob tools and every Bash reader or lister) are now allowed only inside the project, the active worktree, the session scratchpad, `TMPDIR` and the plugin's own folder; a read anywhere else asks, and macOS volume aliases of a path never count as inside. Inside those folders, keys, `.env` files, history and the other private names still ask, a Grep or `rg` over a folder asks when the folder holds a private name or more than 5,000 entries, and a zsh `**` or `=word` asks. git and the test and build runners need a working directory the hook can be sure of: a `cd` is trusted only as a plain `cd <folder> &&` link at the start of the command, and any other directory change makes the whole command ask; `git -C` no longer moves the folder later commands are judged in. A project or worktree folder that is your home folder, a parent of it, `/` or a dot-folder in your home folder no longer counts, a `PACT_WORKTREE_PATH` counts only when it is a real worktree of the project's repository, writes to the scratchpad or `TMPDIR` follow the same protected-name list as project writes, and a hard-linked file in the scratchpad or `TMPDIR` asks before it is read. Expect prompts for reads outside the project (`/etc`, other folders in your home), for a `cd` that is not at the start of an `&&` chain, and for Grep over large trees (`hooks/bypass_allow.py`, `hooks/shared/git_common_dir_reader.py`, `reference/config.md`).
- Bypass auto-allow closes the gaps a third security review found. A `cd` to a folder with a `..` segment anywhere now makes the whole command ask, because zsh cuts `..` from the text while the hook followed links, so the two could land in different folders; a read path with `..` must stay inside a root both ways it can resolve, and a `..` that stays inside the project is still allowed. Reads of a git config file (`.git/config`, `config.worktree`, or the one in a worktree's git dir) ask, through the Read tool, Bash readers and a Grep over `.git`; the Grep walk skips the folders the Grep tool itself leaves out (`.git` and other version-control folders) only when no glob in the call could bring them back. `rg` also walks folders named by an unquoted glob. A `TMPDIR` that is your home folder, a parent of it, `/` or any folder directly in your home folder no longer counts (compared in any letter case), and a `PACT_WORKTREE_PATH` counts only when its git dir sits under the repository's `worktrees/` folder and points back at the worktree. Expect a prompt for `cd` with `..` and for reads of git config files (`hooks/bypass_allow.py`, `hooks/shared/git_common_dir_reader.py`, `reference/config.md`).
- Bypass auto-allow closes the gaps a fourth security review found. A Bash `rg` now walks hidden entries in every folder it searches, whatever its options, the environment or any ignore file say, because an ignore file can be written in the same command or read differently by `rg` than by the hook; so `rg` at the root of a repository asks (the walk reaches `.git`), while `rg` over a folder with no private name, such as `rg foo src`, is still allowed. Any read inside a git directory now asks: a folder named `.git` in any letter case, or a folder holding `HEAD` with `objects` or `commondir` (a bare repository or a worktree's git dir), through the Read tool, Bash readers, `cd` into it, `rg` or Grep paths, the folder walks and Glob patterns with a segment that is or could match `.git`; this replaces the narrower git config rule. git commands themselves are unchanged, and a linked worktree's `.git` file does not count, so `rg` at a linked worktree's root is still allowed. The hook no longer reads ignore files at all (`hooks/bypass_allow.py`, `hooks/shared/git_common_dir_reader.py`, `reference/config.md`; `hooks/shared/ripgrep_ignore_file_negations.py` removed).
- Bypass auto-allow closes seven review findings. A path that differs from the project, worktree, plugin or `TMPDIR` folder only in letter case counts as inside only when the file system says it is the same folder, so on a case-sensitive volume a sibling such as `PROJ` next to `proj` now asks (reads, the Read and Write tools, and the working directory of git and the runners). A Bash `rg` asks while `RIPGREP_CONFIG_PATH` is set in the hook's environment, because ripgrep would add the options in that file, unless the call has `--no-config`. The Grep and `rg` walk stops counting entries as soon as it passes 5,000 instead of listing the whole folder first. The reader of a worktree's `.git` file and `commondir` refuses a pointer line of 4,096 bytes or more with no newline. Tests: the shared fixture no longer inherits `CDPATH`, the rows that expect no decision send a complete Read, Write or Edit payload, and the relative-path worktree test skips only when git does not know `--relative-paths` (`hooks/bypass_allow.py`, `hooks/shared/git_common_dir_reader.py`, `reference/config.md`).

## 2.3.0 (2026-11-27)

Bypass sessions can have routine permission prompts answered for them (opt-in), guarded tool calls are refused when a hook cannot run, and `repact doctor` checks `additionalDirectories` entries and `python3`. Forks with their own `hooks/hooks.json` must add `onFailure`. Known limits in the release notes.

- Guarded tool calls fail closed at the host: every PreToolUse hook entry sets `"onFailure": "block"`, so if the hook cannot start, crashes or times out, Claude Code refuses the call instead of letting it through (`hooks/hooks.json`, Claude Code 2.1.295+). An advisory check that crashes still only shows a notice; a blocking check that exits without a decision now counts as failed. `repact doctor` says when `python3` is not on PATH, because every hook needs it. **Fork action:** if your clone has its own `hooks/hooks.json`, add `"onFailure": "block"` to each PreToolUse hook; make sure `python3` is on the PATH Claude Code starts with, or every guarded tool call is refused.
- `repact doctor` warns when a `permissions.additionalDirectories` entry in your user or project settings does not exist or goes through a symlink, and names the real path to use (a settings path that is a FIFO or device is skipped, not read); Claude Code 2.1.327 stops treating such entries as working directories. **Fork action:** run `repact doctor` and fix any additionalDirectories warning it shows.
- Docs: after compaction, read a finished agent's result with `repact inspect <id> --key handoff` instead of messaging it; tmux teammate panes may skip shell start-up files, so set options in the `settings.json` `env` block; a note that after auto-compaction (Claude Code 2.1.328+) the system-prompt copy of CLAUDE.md is current; old grep-based absence claims should be re-run; never use the user's email as a client identity in headers, User-Agents, scripts, files or MCP calls.
- Bypass sessions can have routine permission prompts answered for them. Since Claude Code 2.1.326 bypass mode still asks about some commands and paths; with `REPACT_BYPASS_AUTO_ALLOW=1` the PermissionRequest hook answers allow only for calls on a known-safe list: reads outside sign-in, `.env`, shell history and CLI config files; file writes inside the project and worktree (never `.git`, `.claude` or shell rc files); Bash made only of allowlisted readers, printers, read-only git, test and build runners, and git add/commit that the commit check passes. Everything else still prompts, and each such prompt adds one `prompt_not_allowed` journal row with the tool and program name, so you can see what to add. Unattended mode still denies. Off by default; if you keep `permissions.ask` rules you want honoured, leave it off (`reference/config.md`). **Fork action**: set `REPACT_BYPASS_AUTO_ALLOW=1` in the settings.json `env` block to opt in; to widen the list, count `bypass.not_allowed` rows by program and add routine ones to `hooks/bypass_allow.py`.
- `repact accept` understands `python -m unittest` runs: it reads their arguments the way unittest does (module and dotted names and file paths are what ran, `-k` narrows the run, output-only flags such as `-v` or `--failfast` are ignored), so a unittest run counts as test evidence. When accept rejects, it now prints why a recorded run did not count (`hooks/shared/acceptance.py`, `hooks/shared/evidence_check.py`, `hooks/shared/ops/accept.py`).
- `python -m unittest discover` is read by role: the start directory, pattern and top-level directory (positional or `-s`, `-p`, `-t`) are options, not test targets, and a dotted name or start directory must stay inside the repository to count.
- A dotted unittest name counts only when it names a regular package (one with `__init__.py`) in a tracked directory.
- Unittest module and package names match by exact case, so on a case-insensitive disk a folder that differs only in case does not answer a dotted name.

## 2.2.0 (2026-11-09)

Unattended mode denies permission prompts instead of waiting on them, warns before your sign-in runs out, and the red-first check reads `node --test` and `cargo test`. Forks with their own `hooks/hooks.json` must merge in the new hook. Known limits in the release notes.

- While unattended mode is on, a tool call that would wait on a permission prompt is denied at once, so the agent takes another route instead of stalling until someone comes back (`hooks/unattended_prompt_gate.py`). Turning unattended mode on applies it without a restart; with the mode off nothing changes. Claude Code's own `permissions.denyInsteadOfPrompting` setting is not used, because it also takes away the agent's questions to you; `repact doctor` mentions it as an option only. **Fork action:** if your clone has its own `hooks/hooks.json`, merge in the new `PermissionRequest` entry.
- Turning unattended mode on, or launching an unattended run, warns when your claude.ai sign-in ends within 48 hours.
- The hooks that run after each tool call can be cut off mid-write without leaving a broken file (Claude Code 2.1.319 gives them 10 seconds after an interrupt). This covers the merge-approval token and the session journal.
- The state reminder written before a compaction stays under Claude Code's 10,000-character limit, with the most important lines first, so the cut never drops them.
- Agents are told to re-read only the part of a file they need: since Claude Code 2.1.317 every re-read returns the whole file. Rules on message delivery and long commands note what was checked on 2.1.319, and `/clear` is now safe while background agents are still working.
- A call denied instead of prompted shows up as a tool error; agents are told not to retry it but to take another route.
- The red-first check reads `node --test` and `cargo test` runs: setup and resource flags, bare runs and globs as node reads them, cargo test filters, sub-directory paths, and bench and example targets. A red run is covered only by a green from the same runner, git root, load order and cargo narrowing.
- A `produced` path that holds spaces stays one path when a HANDOFF is submitted (`repact submit`).

## 2.1.3 (2026-11-03)

The shell guards also check Monitor commands, each specialist gets its own compaction cap, the lead no longer asks you to compact, a message you type ends unattended mode, and the red-first check reads .NET tests. Known limits in the release notes.

- The shell guards check Monitor commands as well as Bash ones. Claude Code ignores a hook's rewrite of a Monitor command, so a rewrite becomes a refusal there. Monitor output is not scanned for secrets.
- Each specialist caps its own compaction window (120,000 tokens for the secretary and auditor, 200,000 for the rest); the secretary runs at low effort and the auditor at medium.
- The test suite is far smaller: the guard decisions the old suite checked are kept as recorded tables, replayed through the real hooks.
- The lead no longer warns about its own context or asks you to compact; Claude Code compacts on its own and the work goes on.
- A message you type in the session turns unattended mode off. Teammate messages, notifications, scheduled wake-ups and the launch prompt of an unattended run do not.
- The red-first check credits a `dotnet test --filter` red, and a red run on the work with the fix reverted. A green that only sets worker or build flags still covers the red.
- Teammates are told never to leave work waiting on an approval prompt, and to spell commit and write commands literally.

## 2.1.2 (2026-10-23)

Fixes from an outside review of 2.1.1, and the upstream PACT 4.8.2 to 4.8.6 fixes that apply. Known limits in the release notes.

- A merge, force-push, branch delete or push to main now needs your answer to the approval question for that exact command, given in the main session in the last 15 minutes. Only an option you picked counts.
- The checks read more of a command before they judge it: a command whose program or script is built while it runs is refused, a git alias is expanded, and a variable set to one plain value is read as that value. Common shell setup lines such as `eval "$(ssh-agent -s)"` and `<tool> completion <shell>` stay allowed.
- Specialists can no longer write the task log, the approval records or the session transcripts, including through folder copies and archives.
- A spawn is refused, not allowed, when the dispatch check times out. Deleting a task no longer stops all spawning, and the stop message is in plain words.
- `repact-task fsck` fails and `repact-task show` says `unverified` when a task's recorded evidence no longer checks out.
- CLAUDE.md markers inside a code fence are no longer mistaken for the managed block (upstream PACT 4.8.3).

Two fixes for checks that failed in the 2.1.0 test matrix. Known limit in the release notes.

- `repact-doctor` no longer reports the `repact` command as a warning on a fresh install before your first session; it shows it as skipped until a session puts the command in place.
- The knowledge-base transcript reader now refuses a line with an integer over 4,300 digits or a number too large for a float on every Python version, not only where Python itself caps integer digits.

## 2.1.0 (2026-10-19)

A simpler team that is stricter about what counts as done. Upgrade steps and known limits are in the release notes.

- Four commands for you: `repact work`, `repact inspect`, `repact decide` and `repact resume`, with matching slash commands.
- Specialists run as background subagents by default; Agent Teams is optional.
- Each workflow step is one `repact` command (`dispatch`, `submit`, `accept`, `reject`, `amend`) that is safe to run again.
- Work is accepted only on a recorded passing test run of the current files, with a failing run first for fixes and new behaviour, and with the acceptance criteria's exact commands.
- `repact inspect <task id>` prints a change receipt; `repact accept --feature` accepts a feature on its merged tree.
- Autopilot works through the task log on its own; an unattended waiver parks the task for you instead of closing it.
- Task files, session state and Claude Code's settings are protected from direct writes by agents.
- Renamed and removed commands and tools are listed in the release notes.

## 2.0.0 (2026-10-18)

Knowledge base, team features, skill packs and unattended comPACT in CI. Known limits are in the release notes.

- Knowledge base (off by default): `repact-distill` proposes lessons from agent notes, with a dry run that shows what it would read and cost, through `claude -p`, the Anthropic API or the Batch API. Review one at a time or 20 at a time; `repact-distill promote` copies accepted lessons into a repository's `.repacted/kb/`. A session can queue its notes for distilling when it ends.
- Team policy: a committed `.repacted/policy.json` can only make the rules stricter.
- Your own specialists: `repact-agent new <role>` scaffolds a project agent the lead can spawn.
- Cost preview and cap: `/repacted:orchestrate` and `/repacted:comPACT` print a cost estimate before they dispatch, and `session.cost_cap_usd` refuses a spawn past the cap.
- Team lessons: `repact-distill team stage` and `team push` share reviewed lessons through a repository the team owns.
- Unattended comPACT in CI: a recipe and a workflow template that stop at a pull request.
- `repact-report --since` counts work across sessions, with a JSON export.
- Skill packs: an installed plugin can add recall fragments. The first pack, `repacted-n8n`, installs with `/plugin install repacted-n8n@repacted`.
- Hook latency: hooks record their run time, `repact-report` prints p50 and p95 per hook, and CI fails past a budget.

## 1.7.2 (2026-10-17)

- Tests: the task-log replay timing test no longer fails on Python 3.14 when a full garbage collection lands inside its timed window. No change to the plugin's behaviour.

## 1.7.1 (2026-10-17)

First-run fixes from a clean-install walkthrough.

- The `CLAUDE.md` lock file lives in `${XDG_STATE_HOME:-~/.local/state}/repacted/locks/`, not in the project, so `git add -A` no longer picks it up.
- `/repacted:init` adds `CLAUDE_CODE_ENABLE_TODO_TOOLS="1"` next to the Agent Teams flag, and its last line says what the doctor's exit code means.
- `repact-doctor` leaves out the rows that only apply to the plugin's own source repository when they do not apply.
- Python 3.9 works as the requirements say: scratch cleanup, the task-file reader and two time and number checks used behaviour that only Python 3.11 and newer have.

## 1.7.0 (2026-10-17)

First public release.
