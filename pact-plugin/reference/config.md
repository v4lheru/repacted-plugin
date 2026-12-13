# PACT Configuration Reference

> **Purpose**: The single reference for every PACT runtime option — how to set it, what it does, and the two `settings.json` gotchas.
>
> **Usage**: Read this when enabling greedy-fix or autonomous scope detection, tuning the dispatch gates, or persisting PACT config across sessions.

---

## Options

All PACT options are `PACT_*` environment variables, resolved once per session by `hooks/shared/pact_config.py`. Because the resolver reads `os.environ`, any env-var source works.

| Option | Type | Default | Consumer | Effect |
|---|---|---|---|---|
| `PACT_PR_GREEDY_FIX` | bool | `0` (off) | orchestrator (peer-review) | When on, peer-review greedily auto-delegates **all** minor + future reviewer findings as reversible fixes. `merge` / `close` / `push` stay user-gated; SACROSANCT is never overridden; findings that are widely out of scope, extremely expansive, or pattern-violating are surfaced (not silently dropped). Off = the default per-finding review gate. |
| `PACT_AUTONOMOUS_SCOPE_DETECTION` | bool | `0` (off) | orchestrator (scope detection) | When on, scope detection may auto-decompose a multi-scope task **without** user confirmation when all strong signals fire and no counter-signals are present. Off = the Confirmed tier (the orchestrator proposes; the user confirms). |
| `PACT_DISPATCH_INLINE_MISSION_MODE` | enum | `warn` | hook (`dispatch_gate`) | Disposition of the dispatch-gate inline-mission heuristic: `warn` (advisory `additionalContext`), `deny` (block the spawn), `shadow` (journal only — observed but neither warns nor denies). Any unrecognized value falls back to `warn`. |
| `PACT_DISPATCH_VARIETY_MODE` | enum | `deny` | none since 2.1.0 | No check reads it since 2.1.0: `repact dispatch` takes the variety itself (`--variety`) and refuses a dispatch without a valid one. A value set here is ignored. |
| `PACT_REPACT_SHIM` | bool | `1` (on) | hook (`session_init`) | The `repact` command on PATH: each session start keeps a small shim at `~/.local/bin/repact` that runs the installed plugin's `bin/repact` with your arguments. It never writes over a `repact` it did not write, and never edits a shell rc file; `repact-doctor` prints the PATH line to add when `~/.local/bin` is not on PATH. Off: the next session start deletes its own shim and writes nothing. The doctor also reads it from the `env` block of settings.json. |
| `PACT_COMPACT_WINDOW_CEILING` | int (tokens) | `350000` | `repact-doctor` (`compact` check) | The highest auto-compact window the doctor accepts: its `compact` line turns amber when the effective `autoCompactWindow` (or `CLAUDE_CODE_AUTO_COMPACT_WINDOW`, or a per-model `modelSettings` entry that `/autocompact` saves) is above it, or when no window is set or it is `auto` (the host's own window can run past it on 1M-context models). A number, or `500k` / `1M`; any other value falls back to `350000`. Read from the `env` block of settings.json, else the environment; nothing else reads it. |

**Bool parsing**: `1` / `true` / `yes` / `on` (case-insensitive) → **on**; everything else — including `0`, an unrecognized value, and an unset variable → **off**. This is exact-membership, not truthiness: `0` is off.

**Consumer** distinguishes two runtimes. **LLM-consumed** options (`PACT_PR_GREEDY_FIX`, `PACT_AUTONOMOUS_SCOPE_DETECTION`) are surfaced to the orchestrator at session start in an injected **PACT Runtime Config** block, because markdown flows cannot read environment variables. **Hook-consumed** options (the two `*_MODE` gates) are read directly by the Python hooks at hook load.

## `REPACT_BYPASS_AUTO_ALLOW`: answer routine prompts in bypass mode

**Off by default. On only when the value is exactly `1`**; anything else, an unset variable included, is off. It is not resolved by `pact_config.py`: the PermissionRequest hook (`hooks/unattended_prompt_gate.py`, classifier `hooks/bypass_allow.py`) reads it from its own environment on every prompt. Set it in the `env` block of `~/.claude/settings.json` (`"REPACT_BYPASS_AUTO_ALLOW": "1"`) or in the shell that starts Claude Code.

Since Claude Code 2.1.326 a `bypassPermissions` session still prompts for some Bash commands (some `cp`/`mv`, some macOS commands, very long values) and some file paths. With the switch on, such a prompt is answered allow **only when the call is on a known-safe list**; every other prompt shows as before. All of these must hold: unattended mode is off (its deny always wins), the session's `permission_mode` is `bypassPermissions`, the tool is Bash, Edit, Write, MultiEdit, NotebookEdit, Read, Grep or Glob, and its input has exactly the fields that tool sends.

**Roots.** Reads are allowed only inside a read root; everything else keeps its prompt, so a new way to spell a path outside them cannot reopen a gap. The read roots are:

- the project (`CLAUDE_PROJECT_DIR`);
- the active PACT worktree (`PACT_WORKTREE_PATH`);
- this session's scratchpad;
- the `TMPDIR` folder (not the per-UID Claude tree inside it, and not at all when `TMPDIR` is your home folder, a parent of it, `/`, or any folder directly in your home folder; compared in any letter case);
- this plugin's own folder, because agents read its protocols.

Writes, git and the runners use only the project and the worktree. A project or worktree folder that is your home folder, a parent of it, `/`, or a dot-folder directly in your home folder is not a root for anything. The worktree counts only when its path is absolute, exists, is a git worktree of the project's repository (the same git common dir) and is a real linked worktree: its `.git` file names a folder under the common dir's `worktrees/`, and that folder's `gitdir` file points back at the worktree's `.git`. A worktree path that is set but fails this leaves no project or worktree root at all. Every path is compared by its real path (symlinks resolved), in any letter case (the default macOS volume ignores case). A path with a `..` segment must be inside a root both ways it can resolve: by real path (as the kernel does, after following links) and with `..` cut from the text first (as the Read tool, Node and the shell's `cd` do); a `..` that stays inside the project is still allowed. A path under `/.vol` or `/System/Volumes/Data` is never inside a root, because those aliases reach files without the names the checks look for.

Known safe:

- **Read**: a path inside a read root that is not credential material (Claude Code credentials, `~/.ssh`, `.netrc`, cloud CLI credential files and directories, the keychain), not the `.env` class, not a shell history, not `railway`/`gh`/`op` CLI config, not in the Claude config dir (this plugin's own files aside), not a dotfile or dot-directory directly under your home folder (unless inside the project or worktree), not in the Claude desktop app's folder under `~/Library/Application Support`, and not anything inside a git directory: a folder named `.git` in any letter case, or a folder that holds `HEAD` together with `objects` or `commondir` (a bare repository, or a worktree's git dir under `.git/worktrees/`). A git directory holds the repository's config, which can name programs git starts and can carry credentials, and its logs, refs and fetch records. A linked worktree's `.git` is a file that only names its git dir, so it is not one. Names are checked as written and after symlinks resolve. A file in the scratchpad or `TMPDIR` with more than one hard link keeps its prompt (in the project, package managers such as pnpm hard-link files, so there it is allowed).
- **Grep, Glob**: the same checks, a Glob pattern with no `..`, no protected name and no segment that is `.git` or starts with a dot and could match it (such as `.gi?` or `.*`, in any letter case), and for Grep the `.env` exclusion already in its `glob` (the PreToolUse rewrite has run). A Grep over a folder walks the folder first: if any file or folder in it has a private name that the `.env` exclusion does not already skip, or the folder holds more than 5,000 entries, the call keeps its prompt. The Grep tool itself leaves out `.git`, `.svn`, `.hg`, `.bzr`, `.jj` and `.sl`, so the walk skips those too, but only when no positive glob in the call could match the name (any brace or bracket glob counts as one that could, so then they are walked and the Grep keeps its prompt, because everything inside `.git` does). A Grep in a large repository may therefore prompt; a missed private file is worse.
- **Edit, Write, MultiEdit, NotebookEdit**: a resolved path inside the project (and inside the active worktree when one counts), not under `.git`, `.claude`, `.husky`, `.vscode`, `.cursor`, `.githooks`, `.devcontainer` or `.github/workflows`, not `.mcp.json`, `.gitconfig`, `.gitattributes`, `.envrc`, `.pre-commit-config.yaml`, `pytest.ini`, `CLAUDE.md`, `CLAUDE.local.md`, `AGENTS.md`, a shell rc file or `LaunchAgents`, not a hard link, and nothing the settings or worktree guard would refuse. These files steer agents, hooks, CI or test runs, so a change to them always asks.
- **Bash**: never when the call turns the sandbox off (`dangerouslyDisableSandbox`). Otherwise every simple command at every nesting level (`bash -c`, `eval`, `$( )`, backticks, `xargs`, `find -exec`, `env`, `command`, `nice`, `time`, `timeout`, `rtk`, `tcount`, `uv run`) is a literal program from this list, with only the flags noted. A long option is judged the way the program reads it: `sort`, `grep`, `diff`, `file`, git and pnpm accept any unambiguous prefix, so a prefix of a refused option is refused too. A path attached to an option (`--name=PATH`, `-xPATH`) gets the same checks as the Read rule above. The Bash tool runs zsh, so a word with an unquoted `**` (which recurses into every folder) or a word starting with `=` (which zsh turns into a program's path) keeps its prompt.
  - working directory: git and the runners need to know the folder they run in. It is known when the command has no `cd`, `pushd` or `popd` and the session's folder is inside the project or the worktree, or when every directory change is a plain `cd <folder> &&` link of a top-level `&&` chain, before the call, to an existing folder inside a read root, with no `..` segment in the folder, no subshell, `if` or loop before it and no `$( )` anywhere in the command. Any other directory change (after `||`, `;`, `|` or `&`, as the last command, inside a subshell, `if`, loop, `bash -c` or `eval`, behind a wrapper such as `nice`, `env` or `timeout`, to a missing folder, to a folder with a `..` segment anywhere (after `$HOME`, `~` or another `cd` too, because zsh cuts `..` from the text while the hook would follow links), `cd -`, `cd -1`, `cd +1`, or a relative `cd` while `CDPATH` is set) leaves the folder unknown, and the whole command keeps its prompt. `git -C <folder>` applies to that one git call only;
  - readers: `cat head tail wc sort uniq cut grep rg diff jq file stat ls find basename dirname`, run from a folder inside a read root and outside every git directory, with every path inside a read root (no recursive `grep`/`diff` and no `grep` device or directory handling, no `rg` option that runs a program, follows links, searches hidden, ignored or compressed files, and no `rg` long option the hook does not know; `rg` walks every folder it searches the way the Grep tool does, hidden (dot-named) entries included, whatever the call's options, the environment or any ignore file say, and including folders an unquoted glob names, so a folder holding a private name, a git directory or more than 5,000 entries keeps its prompt. `rg foo` at the root of a repository therefore asks, because the walk reaches `.git`, while `rg foo src` over a folder with no private name is allowed; no `sort` output file, temp folder, compress program or file list; no `file -C`; no `find -delete` or `-fprint`);
  - printers: `echo printf pwd which date true false`;
  - git: `status log diff show rev-parse ls-files blame rev-list merge-base describe ls-tree`, `branch` listing, `worktree list`, `fetch` with only `-q`, `-v`, `--all`, `--tags`, `--no-tags`, `--dry-run` and plain remote or branch names (no refspec with `:`, no path or URL), and bare `remote` (the names only: `-v` and `get-url` print remote URLs, which can carry a token); global options only `-C`, `--no-pager`, `-P`; no option that writes a file or starts another program; git runs only when its working directory (`-C` included) is known and inside the project or the active worktree, because a repository's own config can name programs git starts; `git add` and `git commit -m` only when the commit check passes the same command with no output at all;
  - runners: the working directory must be known and, like every path argument, resolve inside the project or the active worktree (never `TMPDIR`, the scratchpad or this plugin's folder), and every word must be literal (no `$`, substitution or `xargs` input). `python3 -m pytest` and `pytest` take options from a fixed list only: `-k`, `-m`, `-q`, `-v`, `-x`, `-s`, `-l`, `-r<chars>`, `--lf`, `--ff`, `--sw`, `--co`, `--tb`, `--maxfail`, `--durations`, `--color`, `--capture`, `--import-mode`, `--deselect`, `--ignore`, `--ignore-glob`, `-n`/`--dist` (xdist), `--timeout` and a few output flags; anything else, plugin options and `--pastebin`, `-p`, `-c`, `-o`, `--rootdir`, `--basetemp` among them, keeps its prompt. `run-tests` with no options. `pnpm test|build|lint|install` (install with only `--frozen-lockfile`, `--prefer-frozen-lockfile`, `--offline`, `--prefer-offline`, `--silent`; never `--ignore-scripts`, `--dir`, `--prefix`, `--global`, `--config`, `--workspace-root`, `-C`, `-g`, `-w`; a `--filter` value is a plain package name or glob). `uv sync|run|pip install` (registry packages by name only: no URL, VCS, file or path spec, no `-r`, `-e`, `--index*`, `--extra-index-url`, `--find-links`, `-i`, `-f`, `--with*`; `uv run --python` takes a version or name, not a path). `cargo build|test` (no `--config`, `-Z`, `-C`, `--manifest-path`, `--target-dir`, `--artifact-dir`, `--out-dir` or `+toolchain`; after `--` only test-name filters, `--skip`, `--exact`, `--ignored`, `--include-ignored`, `--nocapture`, `--show-output`, `--test-threads` and `-q`). `go build|test` (no `-exec`, `-toolexec`, `-o`, `-overlay`, `-mod`, `-modfile`, `-args`, `-C`, `-pgo`, `-pkgdir`, `-test.*`, the `*flags` family or a profile output). `make <target>`, `repact inspect|report|help`, `env-get --keys FILE`;
  - assignments only to `NO_COLOR FORCE_COLOR CI TERM COLUMNS LANG LC_ALL LC_CTYPE TZ PYTHONDONTWRITEBYTECODE PYTHONUNBUFFERED PYTHONHASHSEED` (and `GIT_PAGER`/`PAGER=cat`); `$` only for `HOME TMPDIR USER PWD`, `$?` and `for` loop names; a write redirect only to `/dev/null` or a resolved path in `TMPDIR` or in this session's own scratchpad (`/tmp/claude-<uid>/<project slug>/<session_id>/scratchpad`, under `CLAUDE_CODE_TMPDIR` when set; no tmp write when it cannot be found), never elsewhere in the per-UID tree, never onto a hard link, and never to a name a project write may not touch (`CLAUDE.md`, `.git`, `.claude`, `.env` and the rest of the list above); no redirect to bash's network names `/dev/tcp` or `/dev/udp`. Inline interpreter code (`python -c`, `node -e`), a script file, process substitution, `case`, functions and arithmetic are never known safe;
  - the merge and `.env` guards must stay silent on the whole command.

One journal row per allow (`prompt_auto_allowed`, rule `bypass.auto_allowed`) and one per prompt left to you while the switch is on (`prompt_not_allowed`, rule `bypass.not_allowed`): the tool name and, for Bash, the first program word only, never the input. To see what the list should cover next, count the not-allowed rows by program: `jq -r 'select(.rule=="bypass.not_allowed") | "\(.tool_name) \(.program // "-")"' <session dir>/session-journal.jsonl | sort | uniq -c | sort -rn`. A routine program that keeps prompting is a candidate to add to `hooks/bypass_allow.py`.

**Known limits.** The hook cannot tell which rule raised the prompt, so **if you keep `permissions.ask` rules you want honoured, leave this off**: a call on the known-safe list is answered even when your own rule asked about it. Runners (`pytest`, `make`, `pnpm`, `cargo`, `go`) run the repository's own code by design (its tests, Makefile, package scripts and build files), and git reads the repository's config (pager, diff drivers); that is why both work only inside the project or the active worktree, so trust the checkout. A git pathspec is matched as a glob, so `git show HEAD -- <pattern>` can print a committed file whose name the pattern only hints at; the hook does not expand pathspecs. The Glob tool, `ls` and `find` list names inside the roots without reading the files, so a private file's name can show (never its content). The Grep and `rg` walk stops at 5,000 entries and then prompts, so searches over a large tree ask. The `rg` walk does not model `rg`'s own skipping of hidden and ignored files, so it checks files `rg` would never open and can prompt for them; that is the price of not letting a call, the environment or an ignore file (even one written earlier in the same command) steer the walk past a private file. A project folder that holds a `HEAD` file together with an `objects` folder or a `commondir` file counts as a git directory, so reads inside it keep their prompt. A project nested deeper inside a home dot-folder (`~/.config/x/project`) still counts as a root, and a worktree counts only when the project folder holds `.git` itself. `CDPATH` is read from the hook's environment, which can differ from the shell's. So is `RIPGREP_CONFIG_PATH`: `rg` asks while the hook's environment sets it (unless the call has `--no-config`), but a variable set only in a shell profile that the Bash tool sources and the hook does not inherit is out of reach. Every file under this plugin's folder is readable without a prompt. `env-get --keys FILE` prints key names only and takes any file. The input fields are a closed set, so a field a later Claude Code adds makes that tool prompt until the list learns it. Claude Code documents no rule for combining several PermissionRequest hooks (they run in parallel), so with a second one of your own the outcome is not specified.

## `PACT_TEST_MEMORY_DIR`: for tests only

**It moves the memory database and nothing else.** It does NOT move `session-tracking/`, which is in the same root but resolves through `get_claude_config_dir()` and thus follows `CLAUDE_CONFIG_DIR`. If you set only this variable, the database moves and the `session-tracking/` data stays where it was. This divides one set of memory data between two trees. The boundary comes first here because that division is the risk.

**It is there so that a test process cannot touch the live database. It is not a supported procedure to move your data.** A general procedure of that type is not available at this time. The test harness sets this variable. Do not set it to move a database of your own.

**It is missing from the Options table above, and that is on purpose.** Each row in that table resolves one time for each session, through `hooks/shared/pact_config.py`. This variable resolves at use time, in `get_memory_dir()` in `skills/pact-memory/scripts/config.py`, and it is a test-harness variable, not a control on behavior. A row in that table can tell the reader three things that are incorrect.

If you find the variable in a process list or in the source, these are its mechanics:

- **Controls** the memory database: `get_memory_dir()` and each path derived from it, which is `memory.db`.
- **Default**, if unset: `~/.claude/pact-memory`.
- **An empty value counts as unset.** Thus `PACT_TEST_MEMORY_DIR=""` cannot move the database to the current directory by accident.
- **The resolver redirects. It does not refuse.** It cannot tell a test path from a live one. It sees only if you set the variable.

<!-- PACT_STORE_BAR_BEGIN -->
**STORE ACCESS.** A memory operation (save, search, get, list, update or
delete a record) goes through the pact-memory CLI. YOU DO NOT SELECT A
STORE. Do not name a store by `--db-path`, by an environment variable, or by
one more route somebody adds later. Let the CLI resolve it. A store you
select is not the store the memory of the team lives in, so a save there is
lost rather than shared. STORE INSPECTION is different: a row count, a
column audit, or a schema check on the file. To inspect, do not run a CLI
verb, do not import a module below `skills/pact-memory/scripts/`, and do not
open the store read-write. In ONE command, against ONE resolved path, check
that `memory.db-wal` and `memory.db-shm` are both absent by their full
names, then open with `mode=ro` and `immutable=1`. Without `immutable=1` the
open fails. If a sidecar is present, stop and report. The read does not load
the vector extension, so it cannot answer a question about `vec_memories`.
Stop and report rather than take a barred route.
<!-- PACT_STORE_BAR_END -->
The `pact-memory` skill carries the full rule.

## Where to set the options

Any env-var source works. In order of persistence:

- **Recommended — the `settings.json` `env` block** (launch-method-independent). Claude Code applies it at startup regardless of how `claude` was launched:
  ```json
  { "env": { "PACT_PR_GREEDY_FIX": "1", "PACT_AUTONOMOUS_SCOPE_DETECTION": "1" } }
  ```
- **Shell rc export.** Use `~/.zshenv` to cover every zsh invocation; `~/.zshrc` covers only interactive shells (GUI/dock launchers, `cron`/`launchd`, and some IDE integrations will not source it). tmux teammate panes may start through `/bin/sh` (Claude Code 2.1.329) and skip shell start-up files; for teammates, set options in the `settings.json` `env` block:
  ```bash
  export PACT_PR_GREEDY_FIX=1
  ```
- **One-shot launch prefix**, valid only when the variable is not pinned in the `env` block (see gotcha 1):
  ```bash
  PACT_PR_GREEDY_FIX=1 claude …
  ```

## Precedence

Claude Code merges the settings tiers into the process environment before a hook subprocess starts, so the resolver sees one already-merged `os.environ`:

```
managed settings → command-line args → env vars → settings files (local → project → user) → defaults
```

## Two gotchas

1. **The `env` block overrides a same-named shell variable.** A value pinned in `settings.json`'s `env` block wins over a shell export of the same name — so a one-shot `PACT_PR_GREEDY_FIX=0 claude …` will **not** override a `"PACT_PR_GREEDY_FIX": "1"` pinned in the `env` block. A one-shot override works only when the variable is not pinned there.
2. **A malformed `settings.json` is dropped WHOLESALE in headless mode.** In `-p` / headless mode, a syntax error anywhere in `settings.json` makes Claude Code silently ignore the **entire** file — including the whole `env` block, so every PACT option persisted there stops applying. `session_init` warns at startup if it reads a malformed `settings.json`. Keep the file valid JSON.

**Namespace guardrail**: name each PACT option `PACT_*`, and do not give a PACT option a `CLAUDE_CODE_*` name. A `PACT_*` name makes the owner of an option unambiguous.

## Team policy

A repository can commit `.repacted/policy.json` at its root to make the guards stricter for everyone who works in it. The policy can only **tighten**: a value that would loosen what this machine already has is ignored, never applied. Start from `templates/policy.example.json`.

| Key | Merge rule |
|---|---|
| `version` | `1`. Another value is noted; the keys are still read as version 1. |
| `modes.<check>` | The stricter of this machine's mode (`bin/checks.json`, else the shipped one) and the policy's, ranked `off` < `shadow` < `advisory`/`note` < `gate`/`enforce`. Checks: `handoff_evidence`, `commit_rule`. A word the check does not have is ignored; `amendment_gate`, `ref_dispositions` and `rejection_shape` were retired in 2.1.0 and are noted. |
| `commit_rule.deny_words` | Added to this machine's words (at most 200, each up to 100 characters); never removes one. |
| `pact_options.PACT_DISPATCH_INLINE_MISSION_MODE`, `pact_options.PACT_DISPATCH_VARIETY_MODE` | The stricter of the env value and the policy's, ranked `shadow` < `warn` < `deny`. |
| `egress.allow_pragma` | `false` makes the egress guard scan lines marked `pragma: allowlist secret` too. `true` changes nothing. The commit scan's pragma is not affected. |
| `egress.network_programs` | Program names added to the ones whose commands the egress guard scans (the whole command; their upload arguments are not parsed). |
| `session.cost_cap_usd` | A number of US dollars above 0 (at most 1,000,000): the session cost cap. The lower of this and `PACT_SESSION_COST_CAP_USD` wins; a policy cap above this machine's is ignored and noted. See [Session cost cap](#session-cost-cap). |
| `agents.project_scope` | `off` stops specialists a project brings in `.claude/agents` from being spawned as teammates (`reference/project-agents.md`). `allow`, the default, changes nothing; any other value is ignored. |

**Where it is read.** The root of the work tree the hook runs in, the nearest directory going up from the working directory that holds `.git`, and the root of every work tree that one sits inside (a submodule, a vendored repository, an empty `.git`, a linked worktree kept inside the main checkout). All of them apply together, the stricter value winning, so a nested `.git` cannot drop an outer policy. A linked worktree reads its own checked-out copy. A policy in a directory that is not a work tree root is never read.

**What is ignored, and noted.** A value that would loosen; an unknown key; a key that only looks like a known one (a fullwidth or other Unicode look-alike); a wrong type (`allow_pragma` must be `true` or `false`, not `0` or `"false"`); a key given twice (neither copy is used). The whole file is ignored when it is a symbolic link (or `.repacted/` is), resolves outside the work tree, is not a regular file, is larger than 64 KiB, is not UTF-8, or is not valid JSON (including `NaN`, `Infinity`, a number like `1e999`, or an integer longer than 18 digits). Nothing in a policy is ever fatal, and there is no switch that turns a policy off.

**How you are told.** `repact-doctor` has a `team policy` line: GREEN with the file's path and how many values it tightens, AMBER when anything in it was ignored. `repact-doctor --policy` prints every value a policy can tighten, its effective value, where it came from (`shipped`, `checks.json`, `env` or `policy`) and each ignored item. A refusal caused by a value the policy raised names the policy files, the key and what was ignored; each key or value it echoes from a file is escaped and cut to 40 characters, and the whole note to about 500.

## Session cost cap

`/repacted:orchestrate` and `/repacted:comPACT` print one line before they dispatch (`repact-cost --preview N`): the planned dispatches and their estimated cost, the session's spend so far and the cap. Once the session's spend is at or past the cap, `dispatch_gate` refuses each new spawn of any agent type with rule `dispatch_gate.session_cost_cap`: PACT specialists, `general-purpose`, built-in, other plugins' and a project's own agents alike. Only the read-only research agents `Explore` and `Plan` and `pact-secretary` are not capped. The cap is the lower of `PACT_SESSION_COST_CAP_USD` (a plain number, like `25` or `12.50`) and the team policy's `session.cost_cap_usd`; with neither set there is no cap.

**Where the spend comes from.** The host records no dollar figure a hook can read. Every assistant message in the session's transcripts (the lead's and each teammate's or subagent's under `<session>/subagents/`) records the API's token usage and model; `hooks/shared/session_spend.py` counts each message once and prices it at Anthropic's list prices, from https://platform.claude.com/docs/en/about-claude/pricing (read 2026-10-17), checked against Claude Code's `claude-api` skill as of 2026-12-10, which added Fable 5.2 and Mythos 5.2 (5-minute and 1-hour cache writes, cache reads, the Haiku 5.5 long-prompt rate, fast mode, US-only inference and web searches included). Every figure is an **estimate at list API prices, not billing**: a subscription plan is not billed per token, discounts and credits are unknown here, calls outside the session's transcripts (a `claude -p` run) are not counted, and a model missing from the table is priced at its highest rates and named in the refusal. The token counts are exact; the dollars are only as current as the table's date.

**The per-dispatch estimate.** The median spend of one teammate transcript over the past sessions on this machine (this session excluded), labelled `a rough guide` when there are fewer than 5 of them. With none recorded yet the line says `cost unknown (no recorded dispatches on this machine yet)`, prints no figure and never warns that the dispatches would pass the cap. The line prints its basis, for example `(median of 12 past dispatches on this machine)`. The cap and the autopilot's `--max-usd` act on measured spend only, never on this estimate.

**When the spend cannot be read** (no transcript found, an unreadable file, a reader error) the dispatch goes ahead and the lead is told once per session; a `cost_cap_note` row goes to the session journal. A `PACT_SESSION_COST_CAP_USD` that is not a plain number above 0 (`abc`, `1e3`, `nan`, `-5`, `0`) is ignored the same way, with one note. The cap is a budget control, not a security boundary: the running totals are cached in the session directory (`cost-spend.json`), or with no session directory in `${XDG_STATE_HOME:-~/.local/state}/repacted/spend/<session id>.json`, never in the project. The session's own agents can write either, so an agent that rewrote it could lower its own figure.

**Reserved keys.** None today.

## Migration — `autonomous-scope-detection` marker → env var

Earlier versions enabled autonomous scope detection with an `autonomous-scope-detection: enabled` line in `CLAUDE.md`. **That marker is no longer read.** To keep autonomous scope detection on, set `PACT_AUTONOMOUS_SCOPE_DETECTION=1` (via the `settings.json` `env` block or a shell export). An existing `CLAUDE.md` marker is now a no-op — remove it at your convenience.

## Telegram

Telegram notifications are configured separately (their own `.env` with credentials), outside this resolver.
