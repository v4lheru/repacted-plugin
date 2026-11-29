# Changelog

Release notes for rePACTed, newest first. Entries start at the first public release.

`Unreleased` lists what has changed on the main line since the last release and becomes the next version's notes. Each entry says what changed in behaviour and, where it matters, the files involved. An entry marked **Fork action** needs a step from anyone running a clone with local changes (a setting, a migration, a file that moved).

## Unreleased

- The commit check no longer refuses code that only has a log call and the environment on the same line. The log rules (a `console.log` call with `process.env`, a `print` call with `os.environ`, and a log call that passes a value named like a password, secret, API key or token) now look only inside that log call's own parentheses, so a line that logs a fixed message and reads `process.env` elsewhere passes. Logging the environment itself still blocks, including through `JSON.stringify`, as a second argument or inside a template string. A line the check cannot read up to the closing parenthesis is still checked as a whole (`hooks/shared/log_values.py`, `hooks/git_commit_check.py`, `hooks/git_commit_check_patterns.json`).
- `pragma: allowlist secret` on a line now also skips those log rules, and the commit goes through with the usual notice naming the file. Literal credentials keep today's rule: the pragma covers one secret value on its line and never the first line of a private key.
- A command that only writes text (`echo`, `printf`, `cat`, `tee`, `mkdir`, `touch`, `true`, and heredoc bodies) is no longer taken for a git commit or merge because its text names one, for example a note written during a merge. Any other program, a `$` or backtick substitution, a pipe into another program, or `printf -v` turns this off, so a real commit after a `printf`, or through `bash -c`, `sh -c`, `eval`, `env`, `nice`, `command` or `xargs`, is still checked.
- When a security check runs out of time, the refusal now says it timed out under load, that this is not a finding, and to rerun the same command (`hooks/dispatch.py`). `env_guard` gets 30 s instead of 15 s: its push scan of a branch with no remote refs (56 commits) took 18 s under `nice -n 19`, so at 15 s the push was refused as a timeout before the scan reached a verdict. The hook entry timeouts move with it: Read 120 s, Bash 600 s, NotebookRead and Grep 60 s (`hooks/dispatch_registry.py`, `hooks/hooks.json`). **Fork action:** if your clone has its own `hooks/hooks.json`, set those three timeouts.
- `tcount` writes each output line to its log as the run goes, so a long run's log shows progress before the command ends (`bin/tcount`).
- `repact accept` counts an honest revert routine for red-first. When the passing run came first, a failing run after it counts if it ran the same test selection on the same test files, byte for byte, with the other files as the passing run's except the fix's own files put back as they were at dispatch. Any way of switching the fix off counts: a revert commit, `git checkout <base commit> -- <fix files>`, or a stash of the fix files only. Accept compares content trees, so a red on other test files, on test files that differ from the passing run's, or with non-test files changed beyond the fix still does not count (`hooks/shared/evidence_check.py`).
- A failing run after the passing run does not count when its only failures are test modules that could not be imported or collected. `tcount` now records those modules on its ledger row (`modules_failed_to_load`) for pytest collection errors and unittest import failures; for other runners the tree checks decide (`bin/tcount`, `hooks/shared/runcounts.py`, `hooks/shared/ledger.py`).
- These forms now count as the plain test command for red-first and coverage: a leading `VAR=value` or `env VAR=value` (except variables that select tests, such as `PYTEST_ADDOPTS`), `nice -n N`, `npx --no-install`, pytest's `-p no:cacheprovider`, `--junitxml=<path>`, `-q` and `-v`. `-x`, `--exitfirst` and `--maxfail` stay output-only. `-k`, `-m`, `--deselect`, `--lf` and plugins that skip tests still narrow a run. When a run does not count, the refusal names the forms that would, and says when a passing run's narrowing options alone kept it from covering the red (`hooks/shared/acceptance.py`, `hooks/shared/evidence_check.py`, `hooks/shared/rules.py`).
- Two runs that repeat a single-value option in a different order are no longer taken for the same selection. Only the last value counts, as the runner reads it: pytest's `-k` and `-m`, and unittest discover's `-p`, `-s` and `-t` together with the positional start, pattern and top they share. So `-k fast -k slow` and `-k slow -k fast` differ, and `discover -p b.py tests a.py` runs pattern `a.py`. unittest's `-k` and pytest's `--deselect` add up and keep every value (`hooks/shared/acceptance.py`).
- A `python -m unittest tests/test_app.py` run counts only when a regular package of the repository answers `tests.test_app`. unittest imports a file target by its dotted name, so with no `__init__.py` in `tests/` an installed `tests` package could supply the module; such a run now backs nothing, the same as the dotted form (`hooks/shared/evidence_check.py`).
- `repact accept` prints a whole rejection. With three failed checks and three notes the rejection runs to eight lines, and the last one, the message that resumes the coder, was cut off at six (`hooks/shared/ops/accept.py`).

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
