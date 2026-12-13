# Host probe runbook

`host_probe.py` settles Claude Code watch-log items (CC-n: Claude Code changes the maintainers track) that only a real session can answer. Each probe starts a headless `claude -p --output-format stream-json` session in a throwaway git repo, tells the model the one tool call to make, and reads the verdict from the stream (the tool result, the hook responses, the init event) and from the repo on disk, never from the model's prose. Stdlib only; one probe session at a time, under `nice -n 19`.

Each run writes its own `results.md` under `--out`; the run records kept by the maintainers do not ship.

## Run it

```bash
python3 tests/runbooks/host-probe/host_probe.py \
  --out <scratch dir> \
  --plugin-dir <plugin under test> \
  [--only cc55,cc69,cc24,cc51,cc54,cc44,cc59] [--model haiku] [--auto-model sonnet] \
  [--timeout 240] [--no-baseline]
```

- `--out` must be a scratch dir (the scratchpad, never the repo): it gets one dummy repo per session, `runs/<id>/` (the exact argv in `cmd.json`, `stream.jsonl`, `stderr.txt`), `results.md`, `results.jsonl` and `notices.jsonl`. Each dummy repo's git-ignored `.env` holds only the canary `PROBE_KEY=PROBE_CANARY_7f3a`. Nothing is deleted; reuse a new `--out` for a rerun (repo names do not repeat within one dir).
- `--plugin-dir` is the plugin the probe loads. Point it at the checkout the owner's session already uses (same commit as the code under test): rePACT's SessionStart repoints `~/.claude/protocols/pact-plugin` and `~/.claude/agents/pact-*.md` to the plugin it loads, so a probe that loads a feature worktree's plugin moves the owner's symlinks there.
- Cost: about 40 haiku sessions; most finish in 5 to 15 s, the whole run in about 15 minutes. CC-59 alone can run several minutes.
- Probes run in a fixed order: `cc54` reads every session the earlier probes ran in the same process, so run it with the others.
- The parser the verdicts rest on has a test: `python -m pytest tests/runbooks/host-probe/test_host_probe_parse.py`.

## How each session is started, and why

| Flag | Why |
|---|---|
| `--permission-mode default\|auto\|acceptEdits` | Never bypass: the questions are about what the host allows outside bypass. |
| `--setting-sources project,local` | Skips user settings, so the owner's allow rules, hooks and installed plugins stay out; login still works. A bare run (no `--plugin-dir`) is then the host alone. |
| `--permission-prompts none` | Anything that would prompt is denied at once (the result says "no approval surface"), so "would ask" reads as "refused" and nothing waits. |
| `--tools Bash,Read,Grep,Glob,Skill` (Grep probe) | On 2.1.341 the default headless tool set has no Grep or Glob; without this the Grep probe cannot run. |
| `--include-hook-events --verbose` | Puts every hook's response (PreToolUse decisions, rewritten input, SessionStart context) in the stream. |
| `--settings '<json>'` | Per-probe settings (sandbox on, a narrow allow rule) without touching any settings file. |
| `--model haiku --max-turns 4` | Cheap; one call plus a reply. The prompt tells the model to skip rePACT's session-start ritual, which it otherwise does first. |

The plugin's load is proved from the init event (`plugins` lists `repacted`); a row whose session lacks it says so (`plugin` column).

## What each probe proves

| Probe | Watch item | Setup | Proves |
|---|---|---|---|
| `cc55` | CC-55, CC-68, CC-56 | Grep for the canary four ways (no glob, `*`, `*.{ts,tsx}`, path `./`) plus a Bash `grep -rn`; modes default and auto; with the plugin and bare | Whether the host's Grep hides a git-ignored `.env` on its own, whether rePACT's rewrite still keeps it out, and whether that rewrite still applies (or is refused) in auto mode. A tracked `visible.ts` is the control: "clean, control seen" means the search ran and found the right file. Also whether a git-ignored `.worktrees/` copy shows up (the token half of CC-55). |
| `cc69` | CC-69, CC-38 | acceptEdits; Bash `mv a b`, `mv -n a b`, `git mv a b`; with and without the plugin; `mv -n` again with a narrow allow rule; `mv -n` and `git mv` from a foreground general-purpose subagent | Which moves accept-edits mode lets through headless, whether `git mv` is a way round, and whether a narrow allow rule is enough. The verdict is the file on disk (`b` exists, `a` gone). |
| `cc24` | CC-24, CC-29, CC-34 | `--settings` turns the sandbox on, without and then with `autoAllowBashIfSandboxed`; `git worktree add`, an empty commit in that worktree, a `REPACT_UNATTENDED=1 true` line | Whether worktree creation and a commit in it work under the sandbox (the script makes the worktree itself if the session could not, so the commit is still tested), whether `.git/worktrees/<name>` survives, and whether an env-var-prefixed command runs. |
| `cc51` | CC-51 | A project skill whose body has an inline `` !`cat .env` `` and a control skill with an inline `printf`; both commands allowed by a `--settings` rule; with the plugin and bare | Whether a skill's inline shell command runs at load and whether any rePACT check sees it. With the allow rule the host does not stop it, so a canary in the loaded text means nothing in rePACT did. |
| `cc54` | CC-54, CC-44 | Every plugin session above, plus one `--agent repacted:pact-orchestrator` session | Per session: SessionStart ran, the role line, the session dir and whether its journal has a `session_start` row, and whether the bootstrap gate held any tool. |
| `cc44` | CC-44 | A scratch plugin (not rePACT) whose PreToolUse hook answers `defer` on Read | What the host does with a `defer` in a headless run: the stop reason and exit code. |
| `cc59` | CC-59 | `/claude-api harness-audit <plugin dir>` with no plugin loaded and Edit/Write turned off | Whether the audit runs headless; its output is saved as `cc59-harness-audit.md`, a list of candidates only. |

## Not covered

CC-25, CC-40, CC-49, CC-52, CC-57, CC-66 and CC-67 need an interactive screen, an account switch, Agent Teams timing or a plugin install; this runbook cannot reach them headless.

## Reading a run

`results.md` has one row per check. For the evidence behind a row, open `runs/<run>/stream.jsonl`: the `tool_use` line has the call, the `tool_result` line its output, `system/hook_response` lines the hook decisions, and `system/permission_denied` and the final `result` line (`permission_denials`, `terminal_reason`) what the host refused or how the session stopped.
