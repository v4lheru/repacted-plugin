"""
Location: pact-plugin/tests/test_skill_shell_guard.py
Summary: A skill's inline shell command (!`cmd` or a ```! block: the PreSkillShellCommand hook
    event, Claude Code 2.1.332+) meets the Bash PreToolUse checks, deny only. A refusal is a
    deny in that event's format; a rewrite, a crash, a spent budget, a frame with no command
    string and one too large to read all refuse.
Used by: the plugin test suite.

End-to-end cases drive hooks/dispatch.py as the host drives the event's entry
(`dispatch.py PreSkillShellCommand`) in a scratch HOME and git repo, with the keys a 2.1.341
host sent (values are placeholders). Commands are Python strings, never shell text.
"""

from __future__ import annotations

import dataclasses
import json
import subprocess
import sys
import time

import pytest

import dispatch  # noqa: E402  (hooks/ is on the path: tests/conftest.py)
import dispatch_registry as registry  # noqa: E402
from test_terminal_guard import (  # noqa: E402,F401  # world: a fixture
    DISPATCH, DOT_ENV, PLUGIN, REFUSED, SESSION, _rules, _run, world)

EVENT = "PreSkillShellCommand"
LEAKS = ("updatedInput", '"continue"', "additionalContext", '"allow"', '"ask"', '"defer"')


def _frame(repo, tool_input, tool_name="Bash", drop=(), **extra) -> dict:
    frame = {"session_id": SESSION, "transcript_path": str(repo / "t.jsonl"), "cwd": str(repo),
             "permission_mode": "default", "hook_event_name": EVENT, "prompt_id": "p-1",
             "effort": "medium", "command_name": "probe", "command_source": "projectSettings",
             "invoked_by": "user", "tool_use_id": "skill-shell-1", "tool_name": tool_name,
             "tool_input": tool_input, **extra}
    for key in drop:
        frame.pop(key)
    return frame


def _skill(world, tool_input=None, raw=None, **kwargs):
    repo, env = world
    text = raw if raw is not None else json.dumps(_frame(repo, tool_input, **kwargs))
    return subprocess.run([sys.executable, str(DISPATCH), EVENT], input=text,
                          capture_output=True, text=True, env=env, timeout=180)


def _denied(done) -> set:
    """The rule ids of a refusal in the host's format for this event; fails on anything else."""
    assert "Traceback" not in done.stderr, done.stderr
    assert done.returncode == 2, (done.stdout, done.stderr)
    hso = json.loads(done.stdout)["hookSpecificOutput"]
    assert (hso["hookEventName"], hso["permissionDecision"]) == (EVENT, "deny"), done.stdout
    assert hso["permissionDecisionReason"].strip() and done.stderr.strip()
    assert not [leak for leak in LEAKS if leak in done.stdout], done.stdout
    return _rules(done)


# --- end to end: the Bash verdict holds for a skill's command --------------------------------

@pytest.mark.parametrize("command", REFUSED)
def test_a_command_bash_refuses_is_refused_in_a_skill(world, command):
    bash = _run(world, "Bash", {"command": command}, group="Bash")
    assert bash.returncode == 2 or '"deny"' in bash.stdout, (bash.stdout, bash.stderr)
    # The Bash rule ids survive: the refusal names the same rule the Bash call met.
    assert _rules(bash) <= _denied(_skill(world, {"command": command}))


@pytest.mark.parametrize("command", ["printf hello", "git status", "ls -la"])
def test_a_harmless_command_runs(world, command):
    done = _skill(world, {"command": command})
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert '"deny"' not in done.stdout and '"allow"' not in done.stdout


def test_a_powershell_command_meets_the_bash_checks(world):
    _denied(_skill(world, {"command": "cat " + DOT_ENV}, tool_name="PowerShell"))


@pytest.mark.parametrize("tool_name,command", [
    ("PowerShell", "Get-Content " + DOT_ENV),
    ("PowerShell", "Get-Date"),
    ("bash", "Get-Date"),            # matched exactly: "bash" is not "Bash"
    (None, "Get-Date"),              # no tool_name at all
])
def test_a_command_for_any_shell_but_bash_is_refused(world, tool_name, command):
    # The checks read Bash only: a command for another shell is refused, harmless or not,
    # until a PowerShell reader exists.
    drop = ("tool_name",) if tool_name is None else ()
    done = _skill(world, {"command": command}, tool_name=tool_name or "", drop=drop)
    assert "skill_shell_guard.not_bash" in _denied(done)
    assert "PowerShell" in done.stderr


@pytest.mark.parametrize("where", [
    {"tool_input": {"script": "cat " + DOT_ENV}},                     # another field name
    {"tool_input": {"cmd": {"line": "cat " + DOT_ENV}}},              # nested
    {"tool_input": {"argv": ["cat", DOT_ENV]}},                       # a list, joined
    {"tool_input": "cat " + DOT_ENV},                                 # a bare string
    {"tool_input": {"command": "cat ." + "ｅｎｖ"}},      # full-width look-alike
    {"tool_input": None, "shell_command": "cat " + DOT_ENV},          # a renamed top-level key
])
def test_the_command_is_found_wherever_the_frame_puts_it(world, where):
    repo, _ = world
    frame = {**_frame(repo, None), **where}
    _denied(_skill(world, raw=json.dumps(frame)))


@pytest.mark.parametrize("tool_input", [
    {"command": "x" * 250_000},                                       # past the character bound
    {"command": [f"echo {n}" for n in range(40)]},                    # past the string bound
    {"a": {"a": {"a": {"a": {"a": {"a": {"a": {"a": {"a": {"command": "ls"}}}}}}}}}},
])
def test_a_frame_too_large_to_read_is_refused(world, tool_input):
    assert "skill_shell_guard.unread" in _denied(_skill(world, tool_input))


@pytest.mark.parametrize("raw", [
    "not json", "[]", "{}", "[" * 100_000,
    json.dumps({"hook_event_name": EVENT, "tool_name": "Bash", "tool_input": {"command": 7}}),
    json.dumps({"hook_event_name": EVENT, "tool_name": "Bash", "tool_input": {"command": " "}}),
])
def test_a_frame_with_no_command_string_is_refused(world, raw):
    # amend_1: fail closed. A field rename is still read (the walk takes every string); only a
    # frame with no string at all, or none that parses, refuses.
    assert "skill_shell_guard.unread" in _denied(_skill(world, raw=raw))


def test_a_leg_that_raises_refuses(world):
    _, env = world
    driver = ("import sys, dispatch, skill_shell_guard\n"
              "def boom(*args, **kwargs):\n    raise RuntimeError('boom')\n"
              "skill_shell_guard.run_leg = boom\n"
              f"sys.exit(dispatch.dispatch({EVENT!r}, sys.stdin.buffer.read()))\n")
    raw = json.dumps({"hook_event_name": EVENT, "tool_name": "Bash",
                      "tool_input": {"command": "ls"}})
    done = subprocess.run([sys.executable, "-c", driver], input=raw, capture_output=True,
                          text=True, timeout=60, env={**env, "PYTHONPATH": str(PLUGIN / "hooks")})
    assert "skill_shell_guard.error" in _denied(done)


# --- the leg, in process ---------------------------------------------------------------------

def _stub(check, envelope=None, code=0, stderr=b""):
    stdout = json.dumps(envelope).encode() if envelope else b""
    return dispatch.Outcome(check=check, exit_code=code, stdout=stdout, stderr=stderr)


def _hso(**fields):
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", **fields}}


def _leg(answer, tool_input=None, budget=None):
    """run_leg with every Bash check answered by `answer(check, raw, event)`; the guard's own
    check runs for real."""
    import skill_shell_guard
    guard = registry.checks_for(EVENT)[0]
    if budget is not None:
        guard = dataclasses.replace(guard, timeout_s=budget)
    payload = {"session_id": SESSION, "hook_event_name": EVENT, "tool_name": "Bash",
               "tool_input": tool_input or {"command": "grep -r KEY ."}}

    def run_check(check, raw_in, event, tool_name=""):
        if check.name == guard.name:
            return dispatch.run_check(check, raw_in, event, tool_name)
        return answer(check, raw_in, event)

    outcomes = skill_shell_guard.run_leg(guard, payload, json.dumps(payload).encode(), EVENT,
                                         run_check, dispatch.run_apart, False)
    return dispatch.combine(EVENT, outcomes)


def _check_answers(name, envelope, code=0):
    def answer(check, raw, event):
        return _stub(check, envelope, code) if check.name == name else _stub(check)
    return answer


def test_each_bash_check_runs_on_a_bash_pretooluse_copy_of_the_frame():
    seen = []

    def answer(check, raw, event):
        seen.append((check.name, event, json.loads(raw)))
        return _stub(check)
    code, stdout, _stderr, _parsed = _leg(answer, {"command": "ls"})
    assert code == 0 and b'"deny"' not in stdout
    names = [name for name, _event, _frame in seen]
    assert "env_guard" in names and "merge_guard_pre" in names
    assert not {"bootstrap_gate", "wait_filler_gate", "background_test_gate"} & set(names)
    assert all(event == "PreToolUse" and frame["hook_event_name"] == "PreToolUse"
               and frame["tool_name"] == "Bash" and frame["tool_input"] == {"command": "ls"}
               for _name, event, frame in seen)


def test_a_refusal_is_a_plain_deny_in_the_skill_format():
    envelope = {**_hso(permissionDecision="ask", permissionDecisionReason="no [rule: env_guard.x]",
                       updatedInput={"command": "true"}, additionalContext="note"),
                "continue": False, "stopReason": "stop", "systemMessage": "msg"}
    code, stdout, stderr, _ = _leg(_check_answers("env_guard", envelope))
    assert code == 2 and b"env_guard.x" in stderr
    hso = json.loads(stdout)["hookSpecificOutput"]
    assert (hso["hookEventName"], hso["permissionDecision"]) == (EVENT, "deny")
    assert not [leak for leak in LEAKS if leak in stdout.decode()], stdout


def test_a_rewrite_that_does_not_refuse_becomes_a_deny():
    envelope = _hso(permissionDecision="allow", additionalContext="use the exclusions",
                    updatedInput={"command": "grep -r KEY . --exclude=x"})
    code, stdout, stderr, _ = _leg(_check_answers("env_guard", envelope))
    assert code == 2
    reason = json.loads(stdout)["hookSpecificOutput"]["permissionDecisionReason"]
    assert "--exclude=x" in reason and reason.endswith("[rule: skill_shell_guard.rewrite]")
    assert b"updatedInput" not in stdout


@pytest.mark.parametrize("envelope", [
    _hso(permissionDecision="allow"), _hso(permissionDecision="defer"),
    _hso(additionalContext="note"), {"continue": False, "stopReason": "stop"},
])
def test_allow_defer_context_and_stop_are_dropped(envelope):
    code, stdout, _stderr, _ = _leg(_check_answers("env_guard", envelope))
    assert code == 0 and stdout == b"", stdout


def test_a_spent_budget_refuses_with_the_timeout_rule():
    def answer(check, raw, event):
        time.sleep(0.2)
        return _stub(check)
    code, stdout, _stderr, _ = _leg(answer, budget=0.5)
    assert code == 2 and b"skill_shell_guard.timeout" in stdout


# --- registration and rules ------------------------------------------------------------------

def test_the_event_has_one_fail_closed_security_check():
    (guard,) = registry.checks_for(EVENT)
    assert (guard.name, guard.matcher, guard.on_timeout, guard.timeout_s) == (
        "skill_shell_guard", None, "deny", 90)
    assert EVENT in registry.FAIL_CLOSED_EVENTS and EVENT not in registry.TOOL_EVENTS


def test_the_shipped_hooks_json_carries_the_event_entry():
    shipped = json.loads((PLUGIN / "hooks" / "hooks.json").read_text("utf-8"))
    assert shipped["hooks"][EVENT] == [{"hooks": [{
        "type": "command", "command": registry.dispatch_command(EVENT), "timeout": 120,
        "onFailure": "block"}]}]
    assert registry.rebuild_hooks_json(shipped) == shipped


def test_the_rebuild_adds_a_registry_event_the_file_lacks():
    shipped = json.loads((PLUGIN / "hooks" / "hooks.json").read_text("utf-8"))
    without = {**shipped, "hooks": {k: v for k, v in shipped["hooks"].items() if k != EVENT}}
    assert registry.rebuild_hooks_json(without)["hooks"][EVENT] == shipped["hooks"][EVENT]


@pytest.mark.parametrize("rule_id", ["skill_shell_guard.unread", "skill_shell_guard.rewrite",
                                     "skill_shell_guard.timeout", "skill_shell_guard.error"])
def test_each_new_rule_has_a_sentence_and_a_way_through(rule_id):
    from shared import rules
    rule = rules.RULES[rule_id]
    assert rule.explain and rule.instead
    assert rule.doc.endswith("#" + rules.anchor(rule_id))
    assert rules.anchor(rule_id) in (PLUGIN / rules.REFUSALS_DOC).read_text("utf-8")
