# Changelog

Release notes for rePACTed, newest first. Entries start at the first public release.

`Unreleased` lists what has changed on the main line since the last release and becomes the next version's notes. Each entry says what changed in behaviour and, where it matters, the files involved. An entry marked **Fork action** needs a step from anyone running a clone with local changes (a setting, a migration, a file that moved).

## Unreleased

Three ways a commit with a secret could slip past the push and commit-route scans are closed, and two checks that let a call through when they failed now refuse it. Every change makes a check stricter.

- The push scan leaves out only commits that the target remote's own fetch refspec already tracks (`refs/remotes/<remote>/...` as that refspec writes it). A ref written by hand under `refs/remotes/`, or one belonging to another remote, no longer hides the commits it reaches. The target is the remote the push names, else the branch's `pushRemote`, `remote.pushDefault`, branch remote or `origin`; when it cannot be told, or its refspecs cannot be read, the whole range is scanned (`hooks/shell/env/git_egress.py`).
- A remote whose name another remote's name extends (`origin` and `origin/internal`) excludes nothing, in the push scan and in the merge, rebase and pull scans, because `refs/remotes/origin/` also holds the other remote's refs (`hooks/shared/commit_routes.py`).
- In the commit-route scans, a push-remote lookup that times out or fails now scans the whole range; before, it fell back to the next setting and could treat commits on `origin` as already published when the branch publishes to another remote. Only a setting that is not set falls back.
- The `ScheduleWakeup` and `CronCreate` recording check now refuses the call when it times out, so a later wake-up of that schedule cannot read as the owner typing and turn unattended mode off (`hooks/dispatch_registry.py`).
- A permission prompt from a session that cannot be named is never auto-allowed by `REPACT_BYPASS_AUTO_ALLOW` (`hooks/unattended_prompt_gate.py`).
- `repact doctor` judges an `additionalDirectories` entry by the path it really reaches, so a symlink followed by `..` (`/work/link/../cache`) is no longer reported green (`bin/_doctor_dirs.py`).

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
