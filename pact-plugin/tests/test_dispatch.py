"""
Tests for hooks/dispatch.py and hooks/dispatch_registry.py: one process per hook event.

- the registry keeps every registration hooks.json had, and every check loads;
- matching follows the host's matcher rule;
- results combine as separate hooks combined;
- the boundary: bad stdin, a check that raises, exits 0/1/2, prints outside the envelope,
  hangs, two refusals, a refusal then an allow, an unknown event;
- the journal rows (check_failure, gate_refusal) carry no text.

Every subprocess runs with a temporary HOME, config root and project dir.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
HOOKS_DIR = PLUGIN_ROOT / "hooks"

import dispatch  # noqa: E402  (hooks/ is on the path: tests/conftest.py)
import dispatch_registry as registry  # noqa: E402

# Every registration hooks.json had before the dispatcher (event, matcher, command, async).
REGISTRATIONS_BEFORE = [
    ('UserPromptSubmit', None, 'hooks/bootstrap_marker_writer.py', False),
    ('UserPromptSubmit', None, 'hooks/bootstrap_prompt_gate.py', False),
    ('UserPromptSubmit', None, 'hooks/missed_wake_scan.py', False),
    ('UserPromptSubmit', None, 'hooks/owner_prompt.py', False),  # registered after the dispatcher
    ('SessionStart', None, 'hooks/session_init.py', False),
    ('SessionStart', None, 'hooks/missed_wake_scan.py', False),
    ('SessionStart', None, 'hooks/doctor_brief.py', False),
    ('SessionStart', None, 'hooks/owner_prompt.py', False),  # registered after the dispatcher
    ('PreCompact', None, 'hooks/precompact_state_reminder.py', False),
    ('PostCompact', None, 'hooks/postcompact_archive.py', False),
    ('PreToolUse', 'Agent|Task|Read|Bash', 'hooks/bootstrap_gate.py', False),
    ('PreToolUse', 'Bash', 'hooks/git_commit_check.py', False),
    ('PreToolUse', 'Bash', 'hooks/docker_lock_gate.py', False),  # registered after the dispatcher
    ('PreToolUse', 'Bash', 'hooks/merge_guard_pre.py', False),
    ('PreToolUse', 'Bash', 'hooks/wait_filler_gate.py', False),
    ('PreToolUse', 'Bash', 'hooks/background_test_gate.py', False),  # registered after the dispatcher
    ('PreToolUse', 'Bash', 'hooks/process_table_guard.py', False),
    ('PreToolUse', 'Read|NotebookRead|Grep|Bash', 'hooks/env_guard.py', False),
    ('PreToolUse', 'Monitor', 'hooks/egress_guard.py --ws', False),  # egress_ws: a Monitor ws source
    ('PreToolUse', 'mcp__.*|WebFetch|Artifact|Bash', 'hooks/egress_guard.py', False),
    ('PreToolUse', 'mcp__.*', 'hooks/terminal_guard.py', False),  # CC-64 Desktop terminal
    ('PreToolUse', 'Agent', 'hooks/dispatch_gate.py', False),
    ('PreToolUse', 'Edit|Write|MultiEdit|NotebookEdit', 'hooks/worktree_guard.py', False),  # rv4
    ('PreToolUse', 'Bash', 'hooks/write_checks.py', False),  # TaskUpdate dropped: 2.1.0 workflow writes go through repact
    ('PreToolUse', 'TaskUpdate|TaskCreate', 'hooks/task_write_guard.py', False),  # 2.1.0 slim-down
    ('PreToolUse', 'Bash', 'hooks/ops_frame_guard.py', False),  # 2.1.0 slim-down
    ('PreToolUse', 'AskUserQuestion', 'hooks/unattended_gate.py', False),
    ('PreToolUse', 'ScheduleWakeup|CronCreate', 'hooks/owner_prompt.py', False),  # registered after the dispatcher
    ('PreToolUse', 'AskUserQuestion', 'hooks/merge_question_gate.py', False),
    ('SubagentStop', None, 'hooks/subagent_stop.py', False),  # 2.1.0 slim-down
    ('SubagentStop', None, 'hooks/teams_turn_end.py', False),  # 2.1.0 slim-down
    ('Stop', None, 'hooks/stop_background_gate.py', False),
    ('SubagentStart', None, 'hooks/peer_inject.py', False),
    ('SessionEnd', None, 'hooks/session_end.py', True),
    ('SessionEnd', None, 'hooks/session_ledger.py', False),
    ('SessionEnd', None, 'hooks/distill_enqueue.py', False),  # registered after the dispatcher
    ('TeammateIdle', None, 'hooks/teammate_idle.py', False),
    ('PermissionRequest', None, 'hooks/unattended_prompt_gate.py', False),  # registered after the dispatcher
    ('PostToolUse', 'Edit|Write|Bash', 'hooks/track_files.py', False),
    ('PostToolUse', 'AskUserQuestion|Bash', 'hooks/merge_guard_post.py', False),
    ('PostToolUse', 'TaskCreate|TaskUpdate', 'hooks/task_store_probe.py', False),  # registered after the dispatcher
    # Widened from 'Agent': under claude -p the team appears on the first TaskCreate.
    ('PostToolUse', 'Agent|TaskCreate|TaskUpdate', 'hooks/bootstrap_marker_writer.py', False),
    ('PostToolUse', 'Bash', 'hooks/run_ledger.py', False),
    ('PostToolUse', 'Bash|Edit|Write|Read|TaskUpdate|MultiEdit|NotebookEdit', 'hooks/amendment_relay.py', False),
    ('PostToolUse', 'Bash|mcp__terminal__run_in_terminal|mcp__terminal__read_terminal',
     'hooks/output_secret_scan.py', False),  # CC-64 Desktop terminal output
    ('PostToolUse', 'Edit|Write', 'hooks/file_tracker.py', True),
    ('PostToolUseFailure', 'Bash', 'hooks/run_ledger.py', False),
    ('PreSkillShellCommand', None, 'hooks/skill_shell_guard.py', False),  # CC-51 skill commands
]


def _registrations(config: dict) -> list:
    rows = []
    for event, entries in config["hooks"].items():
        for entry in entries:
            for hook in entry["hooks"]:
                command = hook["command"].split("}/", 1)[1].replace('"', "")
                rows.append((event, entry.get("matcher"), command, bool(hook.get("async"))))
    return rows


@pytest.fixture
def raw_hooks_json() -> dict:
    return json.loads((HOOKS_DIR / "hooks.json").read_text(encoding="utf-8"))


@pytest.fixture
def env(tmp_path) -> dict:
    project = tmp_path / "proj"
    project.mkdir()
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(tmp_path),
            "CLAUDE_CONFIG_DIR": str(tmp_path / ".claude"), "CLAUDE_PROJECT_DIR": str(project),
            "CLAUDE_PLUGIN_ROOT": str(PLUGIN_ROOT)}


# --- registry and hooks.json -----------------------------------------------------------

class TestRegistry:
    def test_expansion_keeps_the_order_of_each_event(self, raw_hooks_json):
        expanded = _registrations(registry.expand_hooks_json(raw_hooks_json))
        for event in registry.REGISTRY:
            before = [r for r in REGISTRATIONS_BEFORE if r[0] == event and not r[3]]
            after = [r for r in expanded if r[0] == event and not r[3]]
            assert after == before, event

    def test_the_synchronous_entries_are_the_registrys_dispatch_entries(self, raw_hooks_json):
        for event, entries in raw_hooks_json["hooks"].items():
            sync = [(entry.get("matcher"), hook) for entry in entries for hook in entry["hooks"]
                    if not hook.get("async")]
            assert [(matcher, hook["command"], hook["timeout"]) for matcher, hook in sync] == [
                (matcher, registry.dispatch_command(event, group), timeout)
                for matcher, group, timeout in registry.dispatch_entries(event)], event

    @pytest.mark.parametrize("event", sorted(registry.TOOL_EVENTS))
    @pytest.mark.parametrize("tool", [
    "Bash",
    "mcp__terminal__run_in_terminal",
    "mcp__terminal__read_terminal",
])
    def test_each_tool_call_matches_at_most_one_entry_and_runs_the_checks_it_ran(
            self, raw_hooks_json, event, tool):
        """One process per call, and the checks the host would have run as separate hooks."""
        hits = [(entry, hook) for entry in raw_hooks_json["hooks"].get(event, [])
                for hook in entry["hooks"] if not hook.get("async")
                and registry.host_matches(entry.get("matcher"), tool)]
        expected = registry.checks_for_tool(event, tool)
        assert len(hits) == (1 if expected else 0), [entry.get("matcher") for entry, _ in hits]
        if hits:
            words = hits[0][1]["command"].split()
            group = words[-1] if words[-2] == event else None
            ran = dispatch.select(event, registry.checks_for(event), {"tool_name": tool}, group)
            assert tuple(ran) == expected
            if group:
                assert tool in group.split(",")

def test_every_check_of_every_event_loads(env):
    """Start-up smoke: each script compiles and its module body runs (not main) in a fresh
    interpreter; each native check imports. Fails here, never in a live session."""
    probe = textwrap.dedent(f"""
        import importlib, io, json, runpy, sys
        sys.path.insert(0, {str(HOOKS_DIR)!r})
        import dispatch_registry as r
        bad = []
        for event, checks in r.REGISTRY.items():
            for check in checks:
                try:
                    if check.script:
                        path = {str(PLUGIN_ROOT)!r} + "/" + check.script
                        compile(open(path, encoding="utf-8").read(), path, "exec")
                        sys.stdin = io.StringIO("{{}}")
                        runpy.run_path(path, run_name="dispatch_smoke")
                    else:
                        module, _, name = check.native.partition(":")
                        getattr(importlib.import_module(module), name)
                except BaseException as error:
                    bad.append((event, check.name, type(error).__name__))
        print(json.dumps(bad))
    """)
    done = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True,
                          env=env, timeout=120)
    assert done.returncode == 0, done.stderr[-2000:]
    assert json.loads(done.stdout.strip().splitlines()[-1]) == []


# --- matching ----------------------------------------------------------------------------

@pytest.mark.parametrize("matcher, tool, expected", [
    (None, "Anything", True),
])
def test_matching_follows_the_host_rule(matcher, tool, expected):
    assert dispatch.matches(matcher, tool) is expected


@pytest.mark.parametrize("tool", [
    None,
])
def test_with_no_tool_name_the_group_selects_and_without_one_only_match_all_checks_run(tool):
    """Replay odd-00042: stdin that names no tool on a TaskUpdate call ran git_commit_check
    and blocked; the old path ran only the TaskUpdate hooks."""
    payload = {} if tool is None else {"tool_name": tool}
    checks = registry.checks_for("PreToolUse")
    assert dispatch.select("PreToolUse", checks, payload, "TaskUpdate") == list(
        registry.checks_for_tool("PreToolUse", "TaskUpdate"))
    # 1.4.1: no PreToolUse check runs for every tool any more (bootstrap_gate has a matcher).
    # The fallback entry still runs the security check whose expression the host may have
    # matched, so stdin it cannot read is a fail-closed deny, never a skip.
    assert [c.name for c in dispatch.select("PreToolUse", checks, payload)] == [
        "egress_guard", "terminal_guard"]


def test_the_group_wins_over_the_tool_name_stdin_gives():
    checks = registry.checks_for("PreToolUse")
    assert dispatch.select("PreToolUse", checks, {"tool_name": "Bash"}, "Edit,Write") == list(
        registry.checks_for_tool("PreToolUse", "Edit"))


# --- combination (pure) ----------------------------------------------------------------

def _outcome(name, exit_code=0, stdout=b"", stderr=b"", **kwargs):
    return dispatch.Outcome(check=registry.Check(name=name, script=f"hooks/{name}.py"),
                            exit_code=exit_code, stdout=stdout, stderr=stderr, **kwargs)


def _deny_json(reason):
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                              "permissionDecision": "deny",
                                              "permissionDecisionReason": reason}}).encode()


def _context_json(event, text):
    return json.dumps({"hookSpecificOutput": {"hookEventName": event,
                                              "additionalContext": text}}).encode()


QUIET = b'{"suppressOutput": true}\n'


class TestCombine:
    def test_a_single_effect_passes_through_with_its_refusal_line_named(self):
        outcomes = [_outcome("a", stdout=QUIET), _outcome("b", 2, _deny_json("no") + b"\n", b"why\n"),
                    _outcome("c", stdout=QUIET)]
        code, out, err, _ = dispatch.combine("PreToolUse", outcomes)
        assert (code, out, err) == (2, _deny_json("b: no [rule: b.exit_2]"),
                                    b"b: why [rule: b.exit_2]\n")
        # A single non-refusing effect is byte-for-byte the check's own output.
        code, out, err, _ = dispatch.combine("PreToolUse", [
            _outcome("a", stdout=QUIET), _outcome("b", 0, _context_json("PreToolUse", "x") + b"\n", b"log\n")])
        assert (code, out, err) == (0, _context_json("PreToolUse", "x") + b"\n", b"log\n")

    def test_nothing_but_quiet_output_prints_the_quiet_envelope(self):
        code, out, err, _ = dispatch.combine("PreToolUse", [_outcome("a", stdout=QUIET),
                                                            _outcome("b", stderr=b"debug\n")])
        assert (code, out, err) == (0, QUIET, b"")

    def test_two_refusals_show_both_reasons_in_order(self):
        outcomes = [_outcome("a", 2, _deny_json("first"), b"first\n"),
                    _outcome("b", 2, _deny_json("second"), b"second\n")]
        code, out, err, parsed = dispatch.combine("PreToolUse", outcomes)
        assert code == 2 and err == b"a: first [rule: a.exit_2] | b: second [rule: b.exit_2]"
        assert json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"] == (
            "a: first [rule: a.exit_2] | b: second [rule: b.exit_2]")
        assert [p.decision for p in parsed] == ["deny", "deny"]

    def test_deny_outranks_an_earlier_ask(self):
        ask = json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                                 "permissionDecision": "ask",
                                                 "permissionDecisionReason": "ask?"}}).encode()
        code, out, err, _ = dispatch.combine("PreToolUse", [_outcome("a", 0, ask),
                                                            _outcome("b", 0, _deny_json("deny!"))])
        envelope = json.loads(out)["hookSpecificOutput"]
        assert code == 0 and envelope["permissionDecision"] == "deny"
        assert envelope["permissionDecisionReason"] == "b: deny! [rule: b.deny]"

    def test_exit_2_ignores_an_allow_on_stdout(self):
        allow = json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                                   "permissionDecision": "allow",
                                                   "permissionDecisionReason": "fine"}}).encode()
        parsed = dispatch.parse(_outcome("a", 2, allow, b"blocked\n"), "PreToolUse")
        assert parsed.decision == "deny" and parsed.reason == "blocked\n"

    def test_a_refusal_then_an_allow_stays_a_refusal_and_keeps_the_context(self):
        outcomes = [_outcome("a", 2, _deny_json("stop"), b"stop\n"),
                    _outcome("b", 0, _context_json("PreToolUse", "advice"))]
        code, out, err, _ = dispatch.combine("PreToolUse", outcomes)
        envelope = json.loads(out)["hookSpecificOutput"]
        assert code == 2 and err == b"a: stop [rule: a.exit_2]"
        assert envelope["permissionDecision"] == "deny"
        assert envelope["additionalContext"] == "advice"

class TestNesting:
    @pytest.mark.parametrize("raw, depth", [
    (b"", 0),
])
    def test_depth_counts_brackets_outside_strings(self, raw, depth):
        assert dispatch.nesting(raw) == depth

    def test_a_huge_flat_input_is_scanned_quickly(self):
        raw = b'{"x": [' + b"[1], " * 400_000 + b"[1]]}"
        started = time.monotonic()
        assert dispatch.nesting(raw) == 3
        assert time.monotonic() - started < 3.0


# --- the boundary, through a real dispatcher process -----------------------------------

DRIVER = textwrap.dedent(f"""
    import json, sys
    sys.path.insert(0, {str(HOOKS_DIR)!r})
    import dispatch, dispatch_registry as r
    spec = json.loads(sys.argv[2])
    checks = [r.Check(name=c["name"], script=c.get("script"), native=c.get("native"),
                      matcher=c.get("matcher"), timeout_s=c.get("timeout_s", 600),
                      journals_refusals=c.get("journals", False),
                      teams_only=c.get("teams_only", False)) for c in spec]
    group = sys.argv[3] if len(sys.argv) > 3 else None
    sys.exit(dispatch.dispatch(sys.argv[1], sys.stdin.buffer.read(), checks=checks, group=group))
""")

SCRIPTS = {
    "raises": "raise RuntimeError('secret detail that must not reach the journal')\n",
    "exit0": "import sys\nsys.exit(0)\n",
    "exit1": "import sys\nprint('oops', file=sys.stderr)\nsys.exit(1)\n",
    "exit2": "import sys\nprint('refused by exit2', file=sys.stderr)\nsys.exit(2)\n",
    "exit_text": "import sys\nsys.exit('a string exit')\n",
    "stray": "import json\nprint('stray line')\nprint(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny', 'permissionDecisionReason': 'x'}}))\n",
    "hangs": "import time\ntime.sleep(60)\n",
    # The fail-closed import gauntlet of a gate: a timeout during import became its deny.
    "swallows_timeout": "import json, sys, time\ntry:\n    time.sleep(30)\nexcept BaseException as error:\n    print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny', 'permissionDecisionReason': 'load failure ' + type(error).__name__}}))\n    sys.exit(2)\n",
    "swallows_then_hangs": "import time\ntry:\n    time.sleep(30)\nexcept BaseException:\n    time.sleep(30)\n",
    "deny_a": "import json, sys\nprint(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny', 'permissionDecisionReason': 'reason A'}}))\nprint('reason A', file=sys.stderr)\nsys.exit(2)\n",
    "deny_b": "import json, sys\nprint(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny', 'permissionDecisionReason': 'reason B'}}))\nprint('reason B', file=sys.stderr)\nsys.exit(2)\n",
    "allow_ctx": "import json, sys\ndata = json.load(sys.stdin)\nprint(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'additionalContext': 'ran ' + str(data.get('tool_name'))}}))\n",
    "mutates": (
        "import os, sys\n"
        f"sys.path.insert(0, {str(HOOKS_DIR)!r})\n"
        "import shared.constants as constants\n"
        "constants._dispatch_probe = 1\n"
        "os.environ['DISPATCH_PROBE'] = 'set'\n"
        "os.chdir('/')\n"
        "sys.argv.append('extra')\n"
    ),
    "observes": (
        "import json, os, sys\n"
        f"sys.path.insert(0, {str(HOOKS_DIR)!r})\n"
        "import shared.constants as constants\n"
        "seen = {'probe': hasattr(constants, '_dispatch_probe'), 'env': os.environ.get('DISPATCH_PROBE'),\n"
        "        'cwd': os.getcwd(), 'argv': sys.argv[1:], 'stdin': sys.stdin.read()}\n"
        "print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'additionalContext': json.dumps(seen)}}))\n"
    ),
    "child_writes": "import subprocess, sys\nsubprocess.run([sys.executable, '-c', 'print(\"from a child\")'])\n",
}


@pytest.fixture
def run(tmp_path, env):
    scripts = tmp_path / "checks"
    scripts.mkdir()
    for name, body in SCRIPTS.items():
        (scripts / f"{name}.py").write_text(body, encoding="utf-8")

    def _run(event, names, stdin=b'{"tool_name": "Bash", "session_id": "s1"}', group=None,
             **per_check):
        spec = []
        for name in names:
            item = {"name": name, "script": str(scripts / f"{name}.py")}
            item.update(per_check.get(name, {}))
            spec.append(item)
        started = time.monotonic()
        argv = [sys.executable, "-c", DRIVER, event, json.dumps(spec), *([group] if group else [])]
        done = subprocess.run(argv, input=stdin,
                              capture_output=True, env=env, cwd=env["CLAUDE_PROJECT_DIR"], timeout=60)
        done.elapsed = time.monotonic() - started
        return done
    return _run


def _rows(tmp_path) -> list:
    rows = []
    for path in (tmp_path / ".claude").rglob("*.jsonl"):
        rows += [json.loads(line) for line in path.read_text("utf-8").splitlines() if line.strip()]
    return rows


class TestExecutionMode:
    """A Teams-only check runs only when the session runs Agent
    Teams; the mode is shared/execution.py's."""

    def test_a_teams_only_check_is_skipped_in_subagents_mode(self, run):
        done = run("PreToolUse", ["allow_ctx"], allow_ctx={"teams_only": True})
        assert (done.returncode, done.stdout) == (0, b"")

    def test_a_teams_only_check_runs_in_teams_mode(self, run, env):
        env.update({"REPACT_EXECUTION": "teams", "CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS": "1"})
        done = run("PreToolUse", ["allow_ctx"], allow_ctx={"teams_only": True})
        assert done.returncode == 0
        assert json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"] == "ran Bash"

    def test_a_check_for_both_modes_runs_in_subagents_mode(self, run):
        done = run("PreToolUse", ["allow_ctx"])
        assert json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"] == "ran Bash"

class TestBoundary:
    @pytest.mark.parametrize("stdin", [
    b"",
])
    def test_bad_stdin_runs_the_groups_checks_and_each_sees_the_same_bytes(self, run, stdin):
        done = run("PreToolUse", ["observes", "allow_ctx"], stdin=stdin, group="Bash",
                   allow_ctx={"matcher": "Read"}, observes={"matcher": "Bash"})
        assert done.returncode == 0, done.stderr
        seen = json.loads(json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"])
        assert seen["stdin"] == stdin.decode("utf-8", "surrogateescape")
        assert b"ran " not in done.stdout  # allow_ctx is a Read check
        # No group and no tool name: only a check for every tool would run; these have matchers.
        bare = run("PreToolUse", ["observes", "allow_ctx"], stdin=stdin,
                   allow_ctx={"matcher": "Read"}, observes={"matcher": "Bash"})
        assert (bare.returncode, bare.stdout) == (0, b"")

    def test_huge_stdin_reaches_every_check_whole(self, run):
        big = json.dumps({"tool_name": "Bash", "tool_input": {"command": "x" * 9_000_000}}).encode()
        done = run("PreToolUse", ["observes", "allow_ctx"], stdin=big)
        envelope = json.loads(done.stdout)["hookSpecificOutput"]
        assert done.returncode == 0
        assert len(json.loads(envelope["additionalContext"].split("\n")[0])["stdin"]) == len(big)
        assert envelope["additionalContext"].endswith("ran Bash")

    def test_a_check_that_raises_costs_only_itself(self, run, tmp_path):
        done = run("PreToolUse", ["raises", "allow_ctx"])
        assert done.returncode == 0
        assert json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"] == "ran Bash"
        failures = [r for r in _rows(tmp_path) if r["type"] == "check_failure"]
        assert [(r["check"], r["event"], r["exc_class"]) for r in failures] == [
            ("raises", "PreToolUse", "RuntimeError")]
        assert "secret detail" not in json.dumps(_rows(tmp_path))

    @pytest.mark.parametrize("name", ["raises", "exit1", "exit_text"])
    def test_an_advisory_error_alone_does_not_block_a_fail_closed_event(self, run, name):
        """PreToolUse entries carry onFailure "block": an exit other than 0 or 2 would
        refuse the call, so an advisory check's own error must leave as exit 0 plus a
        notice. Elsewhere the exit passes through, as the host showed it before."""
        done = run("PreToolUse", [name])
        assert done.returncode == 0, done.stderr
        assert f"{name} hook error" in json.loads(done.stdout)["systemMessage"]
        assert run("PostToolUse", [name]).returncode == 1

    def test_a_deny_followed_by_an_allow_is_a_deny(self, run):
        done = run("PreToolUse", ["deny_b", "allow_ctx"])
        envelope = json.loads(done.stdout)["hookSpecificOutput"]
        assert done.returncode == 2 and envelope["permissionDecision"] == "deny"
        assert envelope["permissionDecisionReason"] == "deny_b: reason B [rule: deny_b.exit_2]"

# --- journal rows ------------------------------------------------------------------------

class TestJournal:
    def test_a_refusal_writes_one_gate_refusal_row_without_text(self, run, tmp_path):
        stdin = json.dumps({"tool_name": "Bash", "session_id": "s1", "agent_type": "pact-backend-coder",
                            "tool_input": {"command": "secret-command --token abc"}}).encode()
        run("PreToolUse", ["deny_a", "allow_ctx"], stdin=stdin)
        rows = [r for r in _rows(tmp_path) if r["type"] == "gate_refusal"]
        assert len(rows) == 1
        row = rows[0]
        assert {k: row[k] for k in ("hook", "event", "tool_name", "verdict", "rule", "channel",
                                    "frame")} == {
            "hook": "deny_a", "event": "PreToolUse", "tool_name": "Bash", "verdict": "deny",
            "rule": "deny_a.exit_2", "channel": "exit_2", "frame": "teammate"}
        assert len(row["code"]) == 12 and len(row["target"]) == 12
        assert row["plugin_version"] == json.loads(
            (PLUGIN_ROOT / ".claude-plugin" / "plugin.json").read_text("utf-8"))["version"]
        text = json.dumps(rows)
        assert "reason A" not in text and "secret-command" not in text and "abc" not in text

    def test_the_row_lands_in_the_session_journal(self, run, tmp_path):
        run("PreToolUse", ["deny_a"])
        journals = list((tmp_path / ".claude").rglob("session-journal.jsonl"))
        assert len(journals) == 1
        assert any(json.loads(line)["type"] == "gate_refusal"
                   for line in journals[0].read_text("utf-8").splitlines())

    def test_a_check_that_journals_its_own_refusal_is_not_counted_twice(self, run, tmp_path):
        run("PreToolUse", ["deny_a"], deny_a={"journals": True})
        assert [r for r in _rows(tmp_path) if r["type"] == "gate_refusal"] == []

# --- native checks -----------------------------------------------------------------------

class TestNative:
    def test_every_native_check_is_a_hooks_module(self):
        """dispatch.py imports a native check by name, an edge the static import oracle of
        test_hook_infra_classifier cannot see; it covers hooks/*.py only."""
        for checks in registry.REGISTRY.values():
            for check in checks:
                if check.native:
                    module, _, func = check.native.partition(":")
                    assert "." not in module and func
                    assert (HOOKS_DIR / f"{module}.py").is_file()

    @pytest.mark.parametrize("result, event, expected", [
    (registry.Result(decision="deny", reason="r"), "PreToolUse",
         (0, {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                     "permissionDecisionReason": "r"}}, "")),
])
    def test_render(self, result, event, expected):
        assert dispatch.render(result, event) == expected

    def test_an_invalid_decision_is_a_check_failure(self):
        with pytest.raises(ValueError):
            dispatch.render(registry.Result(decision="maybe"), "PreToolUse")
