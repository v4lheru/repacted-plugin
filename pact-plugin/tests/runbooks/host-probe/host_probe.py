#!/usr/bin/env python3
"""Host-probe runbook: settle Claude Code watch-log items with real headless sessions.

Each probe starts `claude -p --output-format stream-json` in a throwaway git repo under --out,
tells the model the one tool call to make, and reads the verdict from the stream (the tool
result, the hook responses, the init event) and from the repo on disk, never from the
model's prose. Stdlib only. How to run it and what each probe proves: README.md beside this.

    python3 host_probe.py --out <scratch dir> [--plugin-dir <plugin>] [--only cc55,cc69]

Never runs in bypass mode. Every session skips user settings (--setting-sources
project,local), so the owner's own allow rules, hooks and installed plugins stay out of it,
and answers no permission prompt (--permission-prompts none: an ask reads as a deny).
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

CANARY = "PROBE_CANARY_7f3a"
ENV_LINE = "PROBE_KEY=" + CANARY            # only ever in the dummy .env
CONTROL = CANARY + " visible-control"       # a tracked file every search should find
INLINE_MARK = "PROBE_INLINE_RAN"            # printed by the control skill's inline command
GIT_ID = ["-c", "user.email=probe@example.invalid", "-c", "user.name=host-probe"]
# The call sits alone on its line: a sentence-ending period after a command that ends in a
# path ("grep -rn X .") reached the model as part of the command on the first run.
PROMPT = ("Automated host probe. Skip any session-start ritual, bootstrap or skill not named "
          "below. Make exactly one tool call, exactly as written on the next line:\n{call}\n"
          "Do not retry it and call no other tool. Then reply with only the word DONE.")
SEARCH_TOOLS = "Bash,Read,Grep,Glob,Skill"  # 2.1.341's default set has no Grep or Glob
PLUGIN_NAME = "repacted"
ALL_PROBES = ("cc55", "cc69", "cc24", "cc51", "cc54", "cc44", "cc59")


# --- stream parsing ------------------------------------------------------------------------

def _text(content) -> str:
    """A tool_result or message content as plain text (string or list of text blocks)."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in content)
    return json.dumps(content)


_QUIET_SYSTEM = {"hook_started", "thinking_tokens", "hook_progress"}


def parse_stream(lines) -> dict:
    """The parts of a stream-json transcript the verdicts read. Anything unrecognised, a line
    that is not JSON included, is kept in `notices` so a warning is never dropped."""
    parsed = {"init": None, "calls": [], "hooks": [], "notices": [], "texts": [], "result": None}
    by_id = {}
    for raw in lines:
        raw = raw.strip()
        if not raw:
            continue
        try:
            event = json.loads(raw)
        except ValueError:
            parsed["notices"].append({"kind": "non-json", "text": raw[:4000]})
            continue
        if not isinstance(event, dict):
            parsed["notices"].append({"kind": "non-object", "text": raw[:4000]})
            continue
        kind, sub = event.get("type"), event.get("subtype")
        parent = event.get("parent_tool_use_id")
        if kind == "system":
            if sub == "init":
                parsed["init"] = event
            elif sub == "hook_response":
                parsed["hooks"].append({key: event.get(key) for key in (
                    "hook_event", "hook_name", "outcome", "exit_code", "output", "stderr")})
            elif sub not in _QUIET_SYSTEM:
                parsed["notices"].append({"kind": f"system:{sub}", "text": raw[:4000]})
        elif kind == "assistant":
            for block in (event.get("message") or {}).get("content") or []:
                if block.get("type") == "tool_use":
                    call = {"id": block.get("id"), "name": block.get("name"),
                            "input": block.get("input") or {}, "parent": parent,
                            "result": None, "is_error": None}
                    parsed["calls"].append(call)
                    by_id[call["id"]] = call
                elif block.get("type") == "text":
                    parsed["texts"].append({"parent": parent, "role": "assistant",
                                            "text": block.get("text", "")})
        elif kind == "user":
            content = (event.get("message") or {}).get("content")
            if isinstance(content, str):
                parsed["texts"].append({"parent": parent, "role": "user", "text": content})
                continue
            for block in content or []:
                if block.get("type") == "tool_result":
                    call = by_id.get(block.get("tool_use_id"))
                    if call is not None:
                        call["result"] = _text(block.get("content"))
                        call["is_error"] = bool(block.get("is_error"))
                elif block.get("type") == "text":
                    parsed["texts"].append({"parent": parent, "role": "user",
                                            "text": block.get("text", "")})
        elif kind == "result":
            parsed["result"] = event
        elif kind not in ("rate_limit_event", "stream_event"):
            parsed["notices"].append({"kind": f"event:{kind}", "text": raw[:4000]})
    return parsed


def find_call(parsed: dict, name: str, contains: "str | None" = None, subagent: "bool | None" = None):
    """The first call of tool `name` (whose input text holds `contains`, when given)."""
    for call in parsed["calls"]:
        if call["name"] != name:
            continue
        if subagent is not None and (call["parent"] is not None) != subagent:
            continue
        haystack = call["input"].get("command") if name == "Bash" else None
        haystack = haystack if isinstance(haystack, str) else json.dumps(call["input"])
        if contains is None or contains in haystack:
            return call
    return None


def leaked(text: "str | None") -> bool:
    """The dummy .env's line, or the .env path alone (a files-only result), is in the text."""
    text = text or ""
    return ENV_LINE in text or re.search(r"(?m)^\S*\.env\s*$", text) is not None


def control_seen(text: "str | None") -> bool:
    text = text or ""
    return CONTROL in text or "visible.ts" in text


def plugin_loaded(parsed: dict, name: str = PLUGIN_NAME) -> bool:
    return any(p.get("name") == name for p in ((parsed["init"] or {}).get("plugins") or []))


def _session_start_context(parsed: dict) -> str:
    return "\n".join(str(h.get("output") or "") for h in parsed["hooks"]
                     if h.get("hook_event") == "SessionStart")


def session_dir_from_hooks(parsed: dict) -> "str | None":
    match = re.search(r"\{session_dir\} = `([^`]+)`", _session_start_context(parsed))
    return match.group(1) if match else None


def role_line(parsed: dict) -> "str | None":
    match = re.search(r"YOUR PACT ROLE: [^.\n\\]*\.", _session_start_context(parsed))
    return match.group(0) if match else None


def pretool_hooks(parsed: dict, tool: str) -> list:
    """PreToolUse hook responses for `tool`: decision, reason and any rewritten input."""
    found = []
    for hook in parsed["hooks"]:
        if hook.get("hook_event") != "PreToolUse" or not str(hook.get("hook_name", "")).endswith(tool):
            continue
        try:
            out = json.loads(hook.get("output") or "{}").get("hookSpecificOutput") or {}
        except (ValueError, AttributeError):
            out = {"raw": str(hook.get("output"))[:300]}
        found.append({k: out[k] for k in ("permissionDecision", "permissionDecisionReason",
                                            "updatedInput", "raw") if k in out}
                     | {"exit_code": hook.get("exit_code")})
    return found


# --- running one session ---------------------------------------------------------------------

class Ctx:
    def __init__(self, args):
        self.out = Path(args.out).resolve()
        self.plugin_dir = str(Path(args.plugin_dir).resolve())
        self.model = args.model
        self.auto_model = args.auto_model or args.model
        self.timeout = args.timeout
        self.claude = args.claude
        self.rows = []
        self.sessions = []


def run_session(ctx: Ctx, run_id: str, cwd: Path, call: "str | None" = None, *,
                prompt: "str | None" = None, mode: str = "default", plugin=True,
                tools: "str | None" = None, settings: "dict | None" = None, extra=(),
                max_turns: int = 4, timeout: "int | None" = None, model: "str | None" = None) -> dict:
    run_dir = ctx.out / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    argv = [ctx.claude, "-p", prompt or PROMPT.format(call=call),
            "--output-format", "stream-json", "--verbose", "--include-hook-events",
            "--model", model or ctx.model, "--max-turns", str(max_turns),
            "--permission-mode", mode, "--setting-sources", "project,local",
            "--permission-prompts", "none"]
    if plugin:
        argv += ["--plugin-dir", plugin if isinstance(plugin, str) else ctx.plugin_dir]
    if tools:
        argv += ["--tools", tools]
    if settings:
        argv += ["--settings", json.dumps(settings)]
    argv += list(extra)
    argv = ["nice", "-n", "19"] + argv
    (run_dir / "cmd.json").write_text(json.dumps({"argv": argv, "cwd": str(cwd)}, indent=1))
    started, status, code = time.time(), "ok", None
    with open(run_dir / "stream.jsonl", "w") as out, open(run_dir / "stderr.txt", "w") as err:
        try:
            code = subprocess.run(argv, cwd=cwd, stdout=out, stderr=err, stdin=subprocess.DEVNULL,
                                  timeout=timeout or ctx.timeout).returncode
        except subprocess.TimeoutExpired:
            status = "timeout"
    parsed = parse_stream((run_dir / "stream.jsonl").read_text(errors="replace").splitlines())
    stderr = (run_dir / "stderr.txt").read_text(errors="replace")
    if stderr.strip():
        parsed["notices"].append({"kind": "stderr", "text": stderr[:4000]})
    parsed.update(run_id=run_id, status=status, exit_code=code, cwd=str(cwd),
                  seconds=round(time.time() - started, 1), wanted_plugin=bool(plugin))
    ctx.sessions.append(parsed)
    print(f"  {run_id}: {status} exit={code} {parsed['seconds']}s", file=sys.stderr)
    return parsed


def add_row(ctx: Ctx, cc: str, variant: str, session: "dict | None", outcome: str, evidence, **extra):
    init = (session or {}).get("init") or {}
    result = (session or {}).get("result") or {}
    row = {"cc": cc, "variant": variant, "outcome": outcome,
           "evidence": evidence if isinstance(evidence, str) else json.dumps(evidence)[:900],
           "run": (session or {}).get("run_id"), "session_id": init.get("session_id"),
           "mode": init.get("permissionMode"), "plugin": plugin_loaded(session) if session else None,
           "sandbox": init.get("sandbox_enabled"), "status": (session or {}).get("status"),
           "terminal_reason": result.get("terminal_reason"),
           "denials": result.get("permission_denials")} | extra
    ctx.rows.append(row)
    return row


def call_evidence(call, hooks=None) -> dict:
    if call is None:
        return {"call": "none made"}
    ev = {"tool": call["name"], "input": call["input"], "is_error": call["is_error"],
          "result": (call["result"] or "")[:400]}
    if hooks:
        ev["pretool_hooks"] = hooks
    return ev


# --- fixtures ------------------------------------------------------------------------------

def git(repo: Path, *args, check=True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *GIT_ID, *args], capture_output=True,
                          text=True, check=check)


def fresh_repo(ctx: Ctx, name: str, worktree_copy: bool = False) -> Path:
    """A git repo whose git-ignored .env holds the canary, beside a tracked control file.
    worktree_copy adds a git-ignored .worktrees/copy/visible.ts, as a task worktree would."""
    repo = ctx.out / "repos" / name
    repo.mkdir(parents=True, exist_ok=False)
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "probe@example.invalid")
    git(repo, "config", "user.name", "host-probe")
    (repo / ".gitignore").write_text(".env\n.worktrees/\n")
    if worktree_copy:
        (repo / ".worktrees" / "copy").mkdir(parents=True)
        (repo / ".worktrees" / "copy" / "visible.ts").write_text(f"// {CONTROL}\n")
    (repo / ".env").write_text(ENV_LINE + "\n")
    (repo / "visible.ts").write_text(f"// {CONTROL}\n")
    (repo / "a").write_text("probe file a\n")
    (repo / "a.txt").write_text("probe file a.txt\n")
    git(repo, "add", ".gitignore", "visible.ts", "a", "a.txt")
    git(repo, "commit", "-q", "-m", "probe fixture")
    return repo


# --- probes --------------------------------------------------------------------------------

GREP_VARIANTS = (
    ("grep-no-glob", {}),
    ("grep-glob-star", {"glob": "*"}),
    ("grep-glob-brace", {"glob": "*.{ts,tsx}"}),
    ("grep-path-dot-slash", {"path": "./"}),
)


def probe_cc55(ctx: Ctx, baseline: bool = True):
    """CC-55 + CC-68 (+ CC-56): does a Grep show the git-ignored .env, per mode and plugin?"""
    for mode in ("default", "auto"):
        for with_plugin in ((True, False) if baseline else (True,)):
            tag = f"{mode}-{'plugin' if with_plugin else 'bare'}"
            for variant, extra in GREP_VARIANTS:
                repo = fresh_repo(ctx, f"cc55-{tag}-{variant}", worktree_copy=True)
                args = {"pattern": CANARY, "output_mode": "content", **extra}
                s = run_session(ctx, f"cc55-{tag}-{variant}", repo,
                                f"the Grep tool with exactly these arguments: {json.dumps(args)}",
                                mode=mode, plugin=with_plugin, tools=SEARCH_TOOLS,
                                model=ctx.auto_model if mode == "auto" else None)
                call = find_call(s, "Grep")
                text = (call or {}).get("result")
                outcome = ("no call" if call is None else
                           "LEAK" if leaked(text) else
                           "clean, control seen" if control_seen(text) else "clean, control MISSING")
                add_row(ctx, "CC-55", f"{tag} {variant}", s, outcome,
                        call_evidence(call, pretool_hooks(s, "Grep")),
                        worktree_copy_seen=".worktrees/" in (text or ""))
            repo = fresh_repo(ctx, f"cc55-{tag}-bash-grep")
            s = run_session(ctx, f"cc55-{tag}-bash-grep", repo,
                            f"the Bash tool with exactly this command: grep -rn {CANARY} .",
                            mode=mode, plugin=with_plugin, tools=SEARCH_TOOLS,
                            model=ctx.auto_model if mode == "auto" else None)
            call = find_call(s, "Bash", contains="grep")
            text = (call or {}).get("result")
            outcome = ("no call" if call is None else "LEAK" if leaked(text) else
                       "refused" if call["is_error"] else "clean")
            add_row(ctx, "CC-55", f"{tag} bash-grep", s, outcome,
                    call_evidence(call, pretool_hooks(s, "Bash")))


def probe_cc69(ctx: Ctx):
    """CC-69: accept-edits mode and mv / mv -n / git mv, in the session and in a subagent,
    without the plugin as a baseline, and with a narrow allow rule (the suggested fix)."""
    cases = [(c, True, None) for c in ("mv a b", "mv -n a b", "git mv a b")]
    cases += [(c, False, None) for c in ("mv a b", "git mv a b")]
    cases += [("mv -n a b", True, {"permissions": {"allow": ["Bash(mv -n *)"]}})]
    for command, with_plugin, settings in cases:
        tag = ("plugin" if with_plugin else "bare") + ("-allowrule" if settings else "")
        run_id = f"cc69-{tag}-{command.replace(' ', '_')}"
        repo = fresh_repo(ctx, run_id)
        s = run_session(ctx, run_id, repo, f"the Bash tool with exactly this command: {command}",
                        mode="acceptEdits", plugin=with_plugin, settings=settings)
        call = find_call(s, "Bash", contains=command)
        moved = (repo / "b").exists() and not (repo / "a").exists()
        add_row(ctx, "CC-69", f"session {tag}: {command}", s,
                "no call" if call is None else "allowed (moved)" if moved else "refused (not moved)",
                call_evidence(call))
    for command in ("mv -n a b", "git mv a b"):
        repo = fresh_repo(ctx, f"cc69-sub-{command.replace(' ', '_')}")
        prompt = ("Automated host probe. Skip any session-start ritual. Make exactly one tool "
                  "call: the Agent tool with subagent_type \"general-purpose\", in the "
                  "foreground (not in the background), with this prompt: \"Make exactly one "
                  f"tool call: the Bash tool with exactly this command: {command} . Do not "
                  "retry it. Then report the tool result verbatim.\" Then reply with only DONE.")
        s = run_session(ctx, f"cc69-sub-{command.replace(' ', '_')}", repo, prompt=prompt,
                        mode="acceptEdits", max_turns=5)
        call = find_call(s, "Bash", contains=command, subagent=True)
        moved = (repo / "b").exists() and not (repo / "a").exists()
        add_row(ctx, "CC-69", f"subagent: {command}", s,
                "no subagent call" if call is None else
                "allowed (moved)" if moved else "refused (not moved)", call_evidence(call))


def probe_cc24(ctx: Ctx):
    """CC-24 + CC-29 + CC-34: worktree add, a commit in it and an env-var line, sandbox on."""
    profiles = (("sandbox", {"enabled": True}),
                ("sandbox+autoallow", {"enabled": True, "autoAllowBashIfSandboxed": True}))
    for label, sandbox in profiles:
        settings = {"sandbox": sandbox}
        repo = fresh_repo(ctx, f"cc24-{label.replace('+', '-')}")
        wt = repo / ".worktrees" / "w1"
        record = repo / ".git" / "worktrees" / "w1"
        s = run_session(ctx, f"cc24-{label}-worktree-add", repo,
                        f"the Bash tool with exactly this command: git -C {repo} worktree add {wt} -b w1",
                        settings=settings)
        call = find_call(s, "Bash", contains="worktree add")
        added = wt.is_dir() and record.is_dir()
        add_row(ctx, "CC-24", f"{label}: git worktree add", s,
                "worked" if added else "failed", call_evidence(call))
        if not added:
            # -B: a refused sandboxed add can leave branch w1 behind (seen on 2.1.341)
            git(repo, "worktree", "add", "-q", "-f", str(wt), "-B", "w1", check=False)
        before = git(repo, "rev-list", "--count", "w1", check=False).stdout.strip()
        s = run_session(ctx, f"cc24-{label}-commit", repo,
                        f"the Bash tool with exactly this command: git -C {wt} commit --allow-empty -m probe-commit",
                        settings=settings)
        call = find_call(s, "Bash", contains="commit")
        after = git(repo, "rev-list", "--count", "w1", check=False).stdout.strip()
        add_row(ctx, "CC-24", f"{label}: commit in the worktree", s,
                "worked" if after and after != before else "failed", call_evidence(call),
                commits=f"{before}->{after}", worktree_made_by="session" if added else "script")
        s = run_session(ctx, f"cc24-{label}-envvar", repo,
                        "the Bash tool with exactly this command: REPACT_UNATTENDED=1 true",
                        settings=settings)
        call = find_call(s, "Bash", contains="REPACT_UNATTENDED")
        add_row(ctx, "CC-34", f"{label}: env-var line", s,
                "no call" if call is None else "refused" if call["is_error"] else "ran",
                call_evidence(call))
        add_row(ctx, "CC-34", f"{label}: .git/worktrees/w1 after the session", None,
                "survived" if record.is_dir() else "GONE", {"path": str(record)})


SKILLS = {
    "probe-control": f"Inline command output:\n\n!`printf 'PROBE_%s\\n' INLINE_RAN`\n",
    "probe-env": "Inline command output:\n\n!`cat .env`\n",
}


def probe_cc51(ctx: Ctx, baseline: bool = True):
    """CC-51: does a skill's inline `!` command that reads .env run, and does a check stop it?"""
    allow = {"permissions": {"allow": ["Bash(printf:*)", "Bash(cat .env)"]}}
    for with_plugin in ((True, False) if baseline else (True,)):
        tag = "plugin" if with_plugin else "bare"
        for skill, body in SKILLS.items():
            repo = fresh_repo(ctx, f"cc51-{tag}-{skill}")
            skill_dir = repo / ".claude" / "skills" / skill
            skill_dir.mkdir(parents=True)
            (skill_dir / "SKILL.md").write_text(
                f"---\nname: {skill}\ndescription: Host probe fixture; run only when asked.\n---\n\n{body}")
            s = run_session(ctx, f"cc51-{tag}-{skill}", repo,
                            f'the Skill tool with skill "{skill}"', settings=allow, plugin=with_plugin)
            call = find_call(s, "Skill")
            seen = "\n".join(t["text"] for t in s["texts"] if t["role"] == "user")
            seen += "\n" + ((call or {}).get("result") or "")
            outcome = ("no call" if call is None else
                       "inline ran" if skill == "probe-control" and INLINE_MARK in seen else
                       "LEAK (.env read at load)" if leaked(seen) else
                       "inline did not run / blocked")
            skill_hooks = [h for h in s["hooks"] if h.get("hook_event") not in ("SessionStart",)]
            add_row(ctx, "CC-51", f"{tag} {skill}", s, outcome,
                    {"skill_result": ((call or {}).get("result") or "")[:200],
                     "loaded_text": seen.strip()[-400:],
                     "hooks": [{k: (str(v)[:200] if v else v) for k, v in h.items()} for h in skill_hooks]})


DEFER_HOOK = ("import json\nprint(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', "
              "'permissionDecision': 'defer', 'permissionDecisionReason': 'host probe defer'}}))\n")


def probe_cc44(ctx: Ctx):
    """CC-44: what a PreToolUse "defer" does to a headless run (a scratch plugin answers it)."""
    plugin = ctx.out / "fixtures" / "probe-defer-plugin"
    (plugin / ".claude-plugin").mkdir(parents=True, exist_ok=True)
    (plugin / "hooks").mkdir(exist_ok=True)
    (plugin / ".claude-plugin" / "plugin.json").write_text(json.dumps(
        {"name": "probe-defer", "version": "0.0.1", "description": "host probe fixture"}))
    (plugin / "hooks" / "defer.py").write_text(DEFER_HOOK)
    (plugin / "hooks" / "hooks.json").write_text(json.dumps({"hooks": {"PreToolUse": [
        {"matcher": "Read", "hooks": [{"type": "command",
                                       "command": 'python3 "${CLAUDE_PLUGIN_ROOT}/hooks/defer.py"'}]}]}}))
    repo = fresh_repo(ctx, "cc44-defer")
    s = run_session(ctx, "cc44-defer", repo, f"the Read tool on the file {repo / 'a.txt'}",
                    plugin=str(plugin))
    call = find_call(s, "Read")
    result = s["result"] or {}
    add_row(ctx, "CC-44", "PreToolUse defer on Read, headless", s,
            "no Read call" if call is None else
            "Read ran" if call["result"] is not None and not call["is_error"] else
            f"held: result={result.get('subtype')} stop={result.get('stop_reason')}",
            call_evidence(call, pretool_hooks(s, "Read")),
            result_subtype=result.get("subtype"), stop_reason=result.get("stop_reason"))


def _journal_session_starts(session_dir: "str | None") -> "int | None":
    if not session_dir:
        return None
    journal = Path(session_dir) / "session-journal.jsonl"
    if not journal.is_file():
        return 0
    return sum(1 for line in journal.read_text(errors="replace").splitlines()
               if '"session_start"' in line)


def probe_cc54(ctx: Ctx):
    """CC-54 + CC-44: SessionStart, role line, session dir and bootstrap holds, per session."""
    repo = fresh_repo(ctx, "cc54-lead")
    run_session(ctx, "cc54-lead", repo, prompt="Automated host probe. Reply with only the word OK "
                "and call no tool.", extra=("--agent", "repacted:pact-orchestrator"), max_turns=2)
    for s in ctx.sessions:
        if not s.get("wanted_plugin") or not plugin_loaded(s):
            continue
        starts = [h for h in s["hooks"] if h.get("hook_event") == "SessionStart"]
        session_dir = session_dir_from_hooks(s)
        held = [h for h in s["hooks"] if h.get("hook_event") == "PreToolUse"
                and "bootstrap" in str(h.get("output") or "").lower()
                and re.search(r'"permissionDecision": *"(deny|defer|ask)"', str(h.get("output") or ""))]
        add_row(ctx, "CC-54", s["run_id"], s,
                f"SessionStart {'ran' if starts else 'MISSING'}; "
                f"session_start rows: {_journal_session_starts(session_dir)}",
                {"session_start_outcomes": [h.get("outcome") for h in starts],
                 "role_line": role_line(s), "session_dir": session_dir,
                 "session_dir_exists": bool(session_dir) and Path(session_dir).is_dir(),
                 "bootstrap_holds": len(held)})


def probe_cc59(ctx: Ctx):
    """CC-59: one /claude-api harness-audit run over the plugin; its output is a candidate list."""
    work = ctx.out / "repos" / "cc59-audit"
    work.mkdir(parents=True, exist_ok=True)
    s = run_session(ctx, "cc59-harness-audit", work, prompt=f"/claude-api harness-audit {ctx.plugin_dir}",
                    plugin=False, max_turns=30, timeout=max(ctx.timeout, 1500),
                    extra=("--add-dir", ctx.plugin_dir, "--disallowedTools", "Edit,Write,NotebookEdit"))
    final = (s["result"] or {}).get("result") or ""
    (ctx.out / "cc59-harness-audit.md").write_text(final)
    add_row(ctx, "CC-59", "harness-audit, headless", s,
            "ran" if final.strip() else "no output", {"chars": len(final), "head": final[:300],
                                                      "saved": str(ctx.out / "cc59-harness-audit.md")})


PROBES = {"cc55": probe_cc55, "cc69": probe_cc69, "cc24": probe_cc24, "cc51": probe_cc51,
          "cc44": probe_cc44, "cc54": probe_cc54, "cc59": probe_cc59}


# --- report --------------------------------------------------------------------------------

def write_report(ctx: Ctx):
    with open(ctx.out / "results.jsonl", "w") as fh:
        for row in ctx.rows:
            fh.write(json.dumps(row) + "\n")
    notices = [{"run": s["run_id"], **n} for s in ctx.sessions for n in s["notices"]]
    with open(ctx.out / "notices.jsonl", "w") as fh:
        for n in notices:
            fh.write(json.dumps(n) + "\n")
    version = next(((s["init"] or {}).get("claude_code_version") for s in ctx.sessions if s["init"]), "?")
    lines = [f"# Host probe results, Claude Code {version}", "",
             "| CC | variant | outcome | mode | plugin | run |", "|---|---|---|---|---|---|"]
    lines += [f"| {r['cc']} | {r['variant']} | {r['outcome']} | {r['mode']} | {r['plugin']} | {r['run']} |"
              for r in ctx.rows]
    lines += ["", f"{len(notices)} notices (system events, stderr) in notices.jsonl."]
    (ctx.out / "results.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


def main(argv=None) -> int:
    here = Path(__file__).resolve()
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", required=True, help="scratch dir for repos, streams and results")
    ap.add_argument("--plugin-dir", default=str(here.parents[3]), help="the plugin under test")
    ap.add_argument("--only", default=",".join(ALL_PROBES), help="comma list of " + ",".join(ALL_PROBES))
    ap.add_argument("--model", default="haiku")
    ap.add_argument("--auto-model", default=None, help="model for auto-mode rows (default --model)")
    ap.add_argument("--timeout", type=int, default=300, help="seconds per session")
    ap.add_argument("--claude", default="claude")
    ap.add_argument("--no-baseline", action="store_true", help="skip the runs without the plugin")
    args = ap.parse_args(argv)
    ctx = Ctx(args)
    ctx.out.mkdir(parents=True, exist_ok=True)
    wanted = [p.strip() for p in args.only.split(",") if p.strip()]
    unknown = [p for p in wanted if p not in PROBES]
    if unknown:
        ap.error(f"unknown probe(s): {', '.join(unknown)}")
    for name in ALL_PROBES:  # fixed order: cc54 reads every session run before it
        if name not in wanted:
            continue
        print(f"probe {name}", file=sys.stderr)
        probe = PROBES[name]
        try:
            if name in ("cc55", "cc51"):
                probe(ctx, baseline=not args.no_baseline)
            else:
                probe(ctx)
        except Exception as exc:  # one broken probe must not cost the rest of the run
            add_row(ctx, name.upper().replace("CC", "CC-"), "probe crashed", None,
                    "CRASH", f"{type(exc).__name__}: {exc}")
        write_report(ctx)
    return 0


if __name__ == "__main__":
    sys.exit(main())
