"""
Location: pact-plugin/tests/test_terminal_guard.py
Summary: Commands sent through the Claude Desktop terminal tool (mcp__terminal__run_in_terminal,
    or any built_in MCP server tool with a command field) meet the Bash PreToolUse checks, deny
    only: no allow, no rewrite, and a crash or an input too large to read refuses.
Used by: the plugin test suite.

Each end-to-end case drives hooks/dispatch.py as the host drives the mcp__ fallback entry
(`dispatch.py PreToolUse`, no group) in a scratch HOME and git repo. Commands are Python
strings, never shell text, so the guards do not judge this file's own runs.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parent.parent
DISPATCH = PLUGIN / "hooks" / "dispatch.py"
SESSION = "11111111-2222-3333-4444-555555555555"
RUN_TOOL = "mcp__terminal__run_in_terminal"
DOT_ENV = "." + "env"

import dispatch  # noqa: E402  (hooks/ is on the path: tests/conftest.py)
import dispatch_registry as registry  # noqa: E402
from test_merge_approval_record import (  # noqa: E402,F401  # scratch: a fixture
    COMMAND, _mint, _record_answer, scratch)


@pytest.fixture
def world(tmp_path):
    repo = tmp_path / "proj"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    config = tmp_path / "config"
    (config / "pact-sessions").mkdir(parents=True)
    env = {key: value for key, value in os.environ.items()
           if key not in ("REPACT_AGENT_NAME", "CLAUDE_SESSION_ID", "REPACT_UNATTENDED",
                          "CLAUDE_CODE_SESSION_ID")}
    env.update(HOME=str(tmp_path), CLAUDE_CONFIG_DIR=str(config), CLAUDE_PLUGIN_ROOT=str(PLUGIN),
               CLAUDE_PROJECT_DIR=str(repo))
    return repo, env


def _run(world, tool_name, tool_input, group=None, **extra):
    repo, env = world
    payload = {"session_id": SESSION, "hook_event_name": "PreToolUse", "cwd": str(repo),
               "tool_name": tool_name, "tool_input": tool_input, **extra}
    argv = [sys.executable, str(DISPATCH), "PreToolUse", *([group] if group else [])]
    return subprocess.run(argv, input=json.dumps(payload), capture_output=True, text=True,
                          env=env, timeout=180)


def _verdict(done) -> str:
    assert "Traceback" not in done.stderr, done.stderr
    if done.returncode == 2 or '"deny"' in done.stdout:
        return "deny"
    return "ask" if '"ask"' in done.stdout else "pass"


def _rules(done) -> set:
    return set(re.findall(r"\[rule: ([\w.\-]+)\]", done.stdout + done.stderr))


# --- the run tool meets the Bash verdict --------------------------------------------------

REFUSED = [
    "cat " + DOT_ENV,
    "cat ./x/" + DOT_ENV + ".local",
    "p" + "s aux",
    "gh pr merge 3",
    "git stash",
]


@pytest.mark.parametrize("command", REFUSED)
def test_a_refused_bash_command_is_refused_in_the_terminal(world, command):
    bash = _run(world, "Bash", {"command": command}, group="Bash")
    assert _verdict(bash) == "deny", (bash.stdout, bash.stderr)
    done = _run(world, RUN_TOOL, {"command": command})
    assert _verdict(done) == "deny", (done.stdout, done.stderr)
    assert "updatedInput" not in done.stdout
    # The Bash rule ids survive: the refusal names the same rule the Bash call met.
    assert _rules(bash) <= _rules(done), (_rules(bash), _rules(done))


def test_a_recursive_grep_over_a_secret_file_is_refused_in_the_terminal(world):
    repo, _ = world
    (repo / DOT_ENV).write_text("KEY=placeholder\n")
    bash = _run(world, "Bash", {"command": "grep -r KEY ."}, group="Bash")
    assert _verdict(bash) == "deny", (bash.stdout, bash.stderr)
    done = _run(world, RUN_TOOL, {"command": "grep -r KEY ."})
    assert _verdict(done) == "deny", (done.stdout, done.stderr)
    assert _rules(bash) <= _rules(done)


def test_git_stash_names_the_shared_stash_rule(world):
    done = _run(world, RUN_TOOL, {"command": "git stash"})
    assert "git_commit_check.shared_stash" in _rules(done)


@pytest.mark.parametrize("tool_input", [
    {"text": "cat " + DOT_ENV},                                   # an unexpected field name
    {"request": {"shell": {"line": "cat " + DOT_ENV}}},           # a nested field
    {"argv": ["cat", DOT_ENV]},                                   # a list, joined
    {"args": ["cat", 7, None, DOT_ENV]},                          # non-strings in the list
    {"command": "cat ." + "\uff45\uff4e\uff56"},                  # full-width look-alike
    {"command": "c\u200bat " + DOT_ENV},                          # a format character inside
    "cat " + DOT_ENV,                                             # a bare string input
])
def test_the_command_is_found_wherever_the_input_puts_it(world, tool_input):
    done = _run(world, RUN_TOOL, tool_input)
    assert _verdict(done) == "deny", (done.stdout, done.stderr)


@pytest.mark.parametrize("tool_input", [
    {"command": 42, "timeout": None, "args": [1, 2.5, True, None], "env": {}},
    {"command": ""},
    {},
    [],
    None,
])
def test_non_string_values_raise_nowhere_and_decide_nothing(world, tool_input):
    done = _run(world, RUN_TOOL, tool_input)
    assert _verdict(done) == "pass", (done.stdout, done.stderr)
    assert ".error]" not in done.stdout + done.stderr


def test_a_harmless_command_passes_and_is_not_allowed(world):
    done = _run(world, RUN_TOOL, {"command": "ls -la"})
    assert done.returncode == 0, done.stderr
    assert _verdict(done) == "pass"
    assert '"allow"' not in done.stdout and "updatedInput" not in done.stdout


@pytest.mark.parametrize("tool_input", [
    {"command": "echo " + "a" * 250_000},                         # past the character cap
    {f"k{index}": f"echo {index}" for index in range(40)},        # past the string cap
])
def test_an_oversize_input_is_refused(world, tool_input):
    done = _run(world, RUN_TOOL, tool_input)
    assert _verdict(done) == "deny"
    assert "terminal_guard.oversize" in _rules(done)


def test_an_input_nested_past_the_dispatcher_depth_is_refused(world):
    nested: object = "echo hi"
    for _ in range(300):
        nested = {"a": nested}
    done = _run(world, RUN_TOOL, nested)
    assert _verdict(done) == "deny", (done.stdout, done.stderr)
    assert "terminal_guard.oversize" in _rules(done)


def test_an_unparseable_frame_that_names_the_terminal_tool_is_refused(world):
    repo, env = world
    raw = '{"tool_name": "' + RUN_TOOL + '", "tool_input": {"command": "ls"'
    done = subprocess.run([sys.executable, str(DISPATCH), "PreToolUse"], input=raw,
                          capture_output=True, text=True, env=env, timeout=60, cwd=str(repo))
    assert _verdict(done) == "deny", (done.stdout, done.stderr)
    assert "terminal_guard.oversize" in _rules(done)


# --- which MCP tools the leg judges --------------------------------------------------------

@pytest.mark.parametrize("tool_name,tool_input", [
    ("mcp__notes__save", {"text": "cat " + DOT_ENV}),             # no command field
    ("mcp__ci__run", {"command": "cat " + DOT_ENV}),              # not built in
])
def test_an_mcp_tool_that_is_not_a_built_in_terminal_is_untouched(world, tool_name, tool_input):
    done = _run(world, tool_name, tool_input)
    assert _verdict(done) == "pass", (done.stdout, done.stderr)


@pytest.mark.parametrize("marker", [
    {"tool_metadata": {"isBuiltIn": True}},
    {"server": {"source": "built-in"}},
])
def test_a_built_in_tool_with_a_command_field_is_checked(world, marker):
    done = _run(world, "mcp__desktop__exec", {"cmd": "cat " + DOT_ENV}, **marker)
    assert _verdict(done) == "deny", (done.stdout, done.stderr)


def test_a_built_in_tool_with_no_command_field_is_untouched(world):
    done = _run(world, "mcp__desktop__note", {"text": "cat " + DOT_ENV},
                tool_metadata={"built_in": True})
    assert _verdict(done) == "pass", (done.stdout, done.stderr)


def test_padding_the_input_does_not_hide_a_nested_built_in_marker(world):
    # 2001 input keys used to end the marker walk before it reached the frame's marker.
    padded = {f"k{index}": "x" for index in range(2001)}
    done = _run(world, "mcp__desktop__exec", {**padded, "cmd": "cat " + DOT_ENV},
                mcp_server={"info": {"built_in": True}})
    assert _verdict(done) == "deny", (done.stdout, done.stderr)
    assert "terminal_guard.oversize" in _rules(done)


def test_a_large_input_to_an_mcp_tool_that_is_not_built_in_is_untouched(world):
    padded = {f"k{index}": "x" for index in range(2001)}
    done = _run(world, "mcp__docs__batch", {**padded, "cmd": "cat " + DOT_ENV})
    assert _verdict(done) == "pass", (done.stdout, done.stderr)


# --- the terminal is a pty, and its shell keeps state across calls ----------------------------

OWNER_STEPS = [
    "repact-distill promote --repo .",
    "vault-note decide ID accepted --by alice",
    "repact-task close 3 --waive tests",
    "repact-unattended off",
    # The verb arrives at run time, on stdin through a runner or from an expansion.
    "echo promote | xargs repact-distill",
    "printf '%s\\n' team | xargs -n1 repact-distill",
    "repact-distill $(echo promote)",
    "repact-distill pro'mo'te",
    # A row parked for the owner: repact-task asks owner_confirms, and the terminal is a tty.
    "repact-task done 3",
    "repact-task reopen 3",
    "repact-task start 3",
    "repact-task --repo . drop 3",
    "repact-task set 3 --st blocked",
    "repact-task set 3 --note=answered",
    "repact decide 2 done",
]


@pytest.mark.parametrize("command", OWNER_STEPS)
def test_an_owner_step_is_refused_in_the_terminal_which_is_a_pty(world, command):
    done = _run(world, RUN_TOOL, {"command": command})
    assert _verdict(done) == "deny", (done.stdout, done.stderr)
    assert "process.pty_wrap" in _rules(done)
    # Bash with no pty wrapper is unchanged: the step's own terminal check decides there.
    assert "process.pty_wrap" not in _rules(_run(world, "Bash", {"command": command},
                                                 group="Bash"))


# The terminal names no owner-step program in any form or verb: a copy or link of one runs as
# the owner step in a later call. The Bash tool still runs these agent forms.
@pytest.mark.parametrize("command", [
    "repact-distill promote --dry-run --repo .",
    "repact-init --dry-run",
    "repact-unattended status",
    "repact-task list",
    "repact-task show 3",
    "repact-task set 3 --priority high",
    "repact decide",
    "repact decide --count",
])
def test_the_agent_forms_of_an_owner_step_are_refused_in_the_terminal(world, command):
    done = _run(world, RUN_TOOL, {"command": command})
    assert "process.pty_wrap" in _rules(done), (done.stdout, done.stderr)
    assert "process.pty_wrap" not in _rules(_run(world, "Bash", {"command": command},
                                                 group="Bash"))


def test_a_runner_with_no_owner_program_passes_in_the_terminal(world):
    done = _run(world, RUN_TOOL, {"command": "printf '%s\\n' a.py | xargs grep -n TODO"})
    assert "process.pty_wrap" not in _rules(done), (done.stdout, done.stderr)


STATE_REFUSED = [
    "F=" + DOT_ENV,
    "export F=" + DOT_ENV,
    "declare -x F='./conf/" + DOT_ENV + ".local'",
    "F=$(echo " + DOT_ENV + ")",
    "alias show='less " + DOT_ENV + "'",
    "show() { less \"$1\"; }; S=" + DOT_ENV,
    "function show { F=" + DOT_ENV + "; }",
    "PROMPT_COMMAND='date'",
    "export PROMPT_COMMAND=date",
    "precmd() { date; }",
    "precmd_functions+=(show)",
    # A name that a later call runs as something else.
    "alias c=cat",
    "c() { cat \"$@\"; }",
    "function c { cat \"$@\"; }",
    "hash -p /bin/cat c",
    "enable -f ./reader.so reader",
    # A protected name kept in the positional parameters.
    "set -- " + DOT_ENV,
    "set " + DOT_ENV,
    # History that a later call replays.
    "history -s 'cat " + DOT_ENV + "'",
    "history -r notes.txt",
    "history -n",
    "history -a",
    "fc -s cat",
    "fc -e - cat",
    "r cat",
    "!!",
    "echo \"!cat\"",
    "!-2 " + DOT_ENV,
    "^ls^cat",
    # Variables the shell reads to find, split or start what a later call runs.
    "export PATH=/tmp/bin:$PATH",
    "PATH=/tmp/bin",
    "IFS=.",
    "export BASH_ENV=setup.sh",
    "ENV=setup.sh",
    "declare -x ZDOTDIR=/tmp/z",
    "HISTFILE=/tmp/h",
    "typeset FPATH=/tmp/f",
    "CDPATH=/tmp",
    "for PATH in /tmp/bin; do :; done",
    "read -r PATH",
    "printf -v IFS %s .",
    ": ${PATH:=/tmp/bin}",
    "path+=(/tmp/bin)",
]


@pytest.mark.parametrize("command", STATE_REFUSED)
def test_state_that_a_later_terminal_call_would_run_is_refused(world, command):
    done = _run(world, RUN_TOOL, {"command": command})
    assert _verdict(done) == "deny", (done.stdout, done.stderr)
    assert "terminal_guard.state" in _rules(done)


@pytest.mark.parametrize("command", ["X=1", "export NAME=value && echo $NAME",
                                     "source .venv/bin/activate", "history", "history 20",
                                     "set -e", "set -- a b", "set -o pipefail",
                                     "PATH=/tmp/bin:$PATH make", "echo hi!", "[ ! -f x ] && :",
                                     "if ! true; then :; fi", "echo 'wow!'", "echo $! ${#a}",
                                     "export ENV_NAME=prod", "git log --format='%h !x'"])
def test_an_ordinary_assignment_passes_in_the_terminal(world, command):
    done = _run(world, RUN_TOOL, {"command": command})
    assert _verdict(done) == "pass", (done.stdout, done.stderr)


@pytest.mark.parametrize("command", [
    "eval 'F=" + DOT_ENV + "'", "eval " * 7 + "F=x", "for f in " + DOT_ENV + "; do :; done",
    "true && F=x" + DOT_ENV, "if :; then local F=" + DOT_ENV + "; fi", "F=`echo " + DOT_ENV + "`",
    "F=${HOME}/" + DOT_ENV, "F=\\." + "env", "trap 'date' DEBUG", "add-zsh-hook precmd show",
    "function precmd { :; }", "command_not_found_handler() { :; }", "echo 'open", "F=$(echo",
])
def test_the_state_reader_refuses_the_routes_around_a_plain_assignment(command):
    from shell.state import state_reason

    assert state_reason(command), command


# A value the shell sets at run time, not in a plain assignment: a default-value expansion,
# read, mapfile or readarray fed text that names the path, printf -v, a special builtin's prefix.
RUN_TIME_VALUES = [
    ": ${F:=" + DOT_ENV + "}",
    ": ${F=" + DOT_ENV + "}",
    "echo ${F::=./conf/" + DOT_ENV + ".local}",
    "echo \"${F:=${HOME}/" + DOT_ENV + "}\"",
    "read F <<< " + DOT_ENV,
    "IFS= read -r F <<< '" + DOT_ENV + "'",
    "read F <<EOF\n" + DOT_ENV + "\nEOF",
    "echo " + DOT_ENV + " | read F",
    "mapfile -t A <<< " + DOT_ENV,
    "readarray A < <(echo " + DOT_ENV + ")",
    "mapfile A <<'EOF'\n./conf/" + DOT_ENV + ".local\nEOF",
    "while read F; do :; done <<< " + DOT_ENV,
    "printf -v F %s " + DOT_ENV,
    "printf -vF '%s' " + DOT_ENV,
    "F=" + DOT_ENV + " :",
]


@pytest.mark.parametrize("command", RUN_TIME_VALUES)
def test_a_value_set_at_run_time_to_a_protected_path_is_refused(world, command):
    done = _run(world, RUN_TOOL, {"command": command})
    assert _verdict(done) == "deny", (done.stdout, done.stderr)
    assert "terminal_guard.state" in _rules(done)


@pytest.mark.parametrize("command", [": ${F:=build}", "echo ${F:-x}", "read -r line < notes.txt",
                                     "printf -v X %s hello", "IFS= read -r a b <<< 'x y'"])
def test_a_value_set_at_run_time_to_an_ordinary_path_passes(world, command):
    done = _run(world, RUN_TOOL, {"command": command})
    assert _verdict(done) == "pass", (done.stdout, done.stderr)


# --- a program whose name the shell makes at run time ----------------------------------------

RUNTIME_NAMES = [
    "X=repact; $X-task done 3",
    "X=-task; repact$X done 3",
    "\"$X\" done 3",
    "${X:-make} test",
    "$(printf make) test",
    "`echo make` test",
    "ma?e test",
    "./bin/ma[k]e test",
    "ma{k,}e test",
    "bash -c '$X-task done 3'",
    "X=repact; bash -c \"$X-task done 3\"",
    "eval '$X-task done 3'",
    "echo '$X-task done 3' | sh",
    "if $X-task done 3; then :; fi",
    "true && sudo $X done 3",
    "echo 3 | xargs $X done",
    "echo $($X-task done 3)",
]


@pytest.mark.parametrize("command", RUNTIME_NAMES)
def test_a_program_name_made_at_run_time_is_refused_in_the_terminal(world, command):
    done = _run(world, RUN_TOOL, {"command": command})
    assert _verdict(done) == "deny", (done.stdout, done.stderr)
    assert "terminal_guard.runtime_name" in _rules(done)
    # The Bash tool runs no pty and keeps no shell: its own checks decide there.
    assert "terminal_guard.runtime_name" not in _rules(
        _run(world, "Bash", {"command": command}, group="Bash"))


# $'make' is spelled to its value as the command is read (shell/words.read_script), so its
# name is fixed by the text, not made as the shell runs.
@pytest.mark.parametrize("command", ["make test", "$'make' test", "PATH=/tmp/bin:$PATH make",
                                     "echo $HOME",
                                     "[ -f x ] && echo y", "[[ -n $x ]] && :",
                                     "{ echo a; echo b; }", "ls *.py", "echo $(date)",
                                     "for f in a b; do echo \"$f\"; done"])
def test_a_literal_program_name_passes_in_the_terminal(world, command):
    done = _run(world, RUN_TOOL, {"command": command})
    assert _verdict(done) == "pass", (done.stdout, done.stderr)


# --- merge approval works unchanged ----------------------------------------------------------

def _terminal(scratch, command):
    payload = {"hook_event_name": "PreToolUse", "session_id": "", "cwd": str(scratch["repo"]),
               "transcript_path": str(scratch["transcript"]), "tool_name": RUN_TOOL,
               "tool_input": {"command": command}}
    return subprocess.run([sys.executable, str(DISPATCH), "PreToolUse"],
                          input=json.dumps(payload), capture_output=True, text=True,
                          cwd=str(scratch["repo"]), env=scratch["env"], timeout=120)


@pytest.mark.real_approval_record
def test_an_approved_push_passes_in_the_terminal(scratch):
    assert _terminal(scratch, COMMAND).returncode == 2
    _record_answer(scratch["transcript"], COMMAND, time.time())
    _mint(scratch, COMMAND)
    done = _terminal(scratch, COMMAND)
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert '"deny"' not in done.stdout


@pytest.mark.real_approval_record
def test_one_approval_buys_one_terminal_push(scratch):
    # No PostToolUse Bash hook retires the approval after a terminal run, so the pre-call
    # itself must spend it: a second push on the same approval is refused.
    _record_answer(scratch["transcript"], COMMAND, time.time())
    _mint(scratch, COMMAND)
    first = _terminal(scratch, COMMAND)
    assert first.returncode == 0, (first.stdout, first.stderr)
    second = _terminal(scratch, COMMAND)
    assert second.returncode == 2, (second.stdout, second.stderr)


# --- the leg as a unit -------------------------------------------------------------------------

def _stub_outcome(check, hso=None, code=0, stderr=b""):
    stdout = json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", **hso}}).encode() \
        if hso else b""
    return dispatch.Outcome(check=check, exit_code=code, stdout=stdout, stderr=stderr)


def _leg(answer, tool_input=None, budget=None):
    """run_leg with every Bash check answered by `answer(check, raw)`; the native check runs
    for real."""
    import terminal_guard
    guard = next(c for c in registry.checks_for("PreToolUse") if c.name == "terminal_guard")
    if budget is not None:
        import dataclasses
        guard = dataclasses.replace(guard, timeout_s=budget)
    payload = {"session_id": SESSION, "hook_event_name": "PreToolUse", "tool_name": RUN_TOOL,
               "tool_input": tool_input or {"command": "grep -r KEY ."}}
    raw = json.dumps(payload).encode()

    def run_check(check, raw_in, event, tool_name=""):
        if check.name == "terminal_guard":
            return dispatch.run_check(check, raw_in, event, tool_name)
        return answer(check, raw_in)

    return terminal_guard.run_leg(guard, payload, raw, "PreToolUse", run_check,
                                  dispatch.run_apart, False)


def _effective(outcomes):
    return [p for p in (dispatch.parse(o, "PreToolUse") for o in outcomes) if p.effect]


def test_a_rewrite_that_does_not_refuse_becomes_a_deny():
    def answer(check, raw):
        if check.name != "env_guard":
            return _stub_outcome(check)
        return _stub_outcome(check, {"permissionDecision": "allow",
                                     "additionalContext": "use the exclusions",
                                     "updatedInput": {"command": "grep -r KEY . --exclude=x"}})
    effective = _effective(_leg(answer))
    assert [p.decision for p in effective] == ["deny"]
    reason = effective[0].reason
    assert "use the exclusions" in reason and "--exclude=x" in reason
    assert reason.endswith("[rule: dispatch.terminal_rewrite]")
    assert b"updatedInput" not in effective[0].outcome.stdout


def test_a_refusal_keeps_its_rule_and_loses_its_rewrite():
    def answer(check, raw):
        if check.name != "env_guard":
            return _stub_outcome(check)
        return _stub_outcome(check, {"permissionDecision": "deny",
                                     "permissionDecisionReason": "no [rule: env_guard.x]",
                                     "updatedInput": {"command": "true"}})
    effective = _effective(_leg(answer))
    assert [(p.decision, p.rule) for p in effective] == [("deny", "env_guard.x")]
    assert b"updatedInput" not in effective[0].outcome.stdout


def test_allow_defer_and_context_are_neutralised():
    answers = iter([{"permissionDecision": "allow"}, {"permissionDecision": "defer"},
                    {"additionalContext": "note"}])

    def answer(check, raw):
        return _stub_outcome(check, next(answers, None))
    assert _effective(_leg(answer)) == []


def test_identical_refusals_are_shown_once():
    def answer(check, raw):
        if check.name != "env_guard":
            return _stub_outcome(check)
        return _stub_outcome(check, {"permissionDecision": "deny",
                                     "permissionDecisionReason": "no [rule: env_guard.x]"})
    # Three strings (the original, its NFKC form, a joined list) that all draw one answer.
    effective = _effective(_leg(answer, {"command": "grep KEY", "argv": ["grep", "KEY"],
                                         "alt": "grep\u200b KEY"}))
    assert len(effective) == 1


def test_a_spent_budget_refuses_with_the_timeout_rule():
    calls = []

    def answer(check, raw):
        calls.append(check.timeout_s)
        time.sleep(0.2)
        return _stub_outcome(check)
    effective = _effective(_leg(answer, budget=0.5))
    assert [p.rule for p in effective] == ["terminal_guard.timeout"]
    # The Bash checks ran, each under what was left of the budget, until it was spent.
    assert 1 <= len(calls) < len(terminal_guard_checks())
    assert all(timeout <= 0.5 for timeout in calls)


def terminal_guard_checks():
    import terminal_guard
    return terminal_guard.bash_checks()


def test_each_check_runs_on_a_bash_shaped_copy_of_the_frame():
    seen = []

    def answer(check, raw):
        seen.append((check.name, json.loads(raw)))
        return _stub_outcome(check)
    _leg(answer, {"command": "ls"})
    names = [name for name, _ in seen]
    assert "env_guard" in names and "merge_guard_pre" in names
    assert not {"bootstrap_gate", "wait_filler_gate", "background_test_gate"} & set(names)
    assert all(frame["tool_name"] == "Bash" and frame["tool_input"] == {"command": "ls"}
               and frame["session_id"] == SESSION for _, frame in seen)


def test_the_skipped_gates_are_bash_checks_by_those_names():
    import terminal_guard
    bash = {check.name for check in registry.checks_for_tool("PreToolUse", "Bash")}
    assert set(terminal_guard.SKIPPED) <= bash


def test_a_leg_that_raises_refuses(world):
    _, env = world
    driver = ("import sys, dispatch, terminal_guard\n"
              "def boom(*args, **kwargs):\n    raise RuntimeError('boom')\n"
              "terminal_guard.run_leg = boom\n"
              "sys.exit(dispatch.dispatch('PreToolUse', sys.stdin.buffer.read()))\n")
    raw = json.dumps({"hook_event_name": "PreToolUse", "tool_name": RUN_TOOL,
                      "tool_input": {"command": "ls"}})
    done = subprocess.run([sys.executable, "-c", driver], input=raw, capture_output=True,
                          text=True, timeout=60, env={**env, "PYTHONPATH": str(PLUGIN / "hooks")})
    assert done.returncode == 2, (done.stdout, done.stderr)
    assert "terminal_guard.error" in _rules(done)


# --- registration and rules --------------------------------------------------------------------

def test_the_guard_is_a_security_check_on_every_mcp_tool():
    guard = next(c for c in registry.checks_for("PreToolUse") if c.name == "terminal_guard")
    assert guard.on_timeout == "deny" and guard.timeout_s == 90
    assert registry.host_matches(guard.matcher, RUN_TOOL)
    assert not registry.host_matches(guard.matcher, "Bash")
    fallback = [timeout for matcher, group, timeout in registry.dispatch_entries("PreToolUse")
                if group is None]
    assert fallback == [180]


def test_the_shipped_hooks_json_carries_the_rebuilt_entries():
    shipped = json.loads((PLUGIN / "hooks" / "hooks.json").read_text("utf-8"))
    assert registry.rebuild_hooks_json(shipped) == shipped


@pytest.mark.parametrize("rule_id", ["dispatch.terminal_rewrite", "terminal_guard.oversize",
                                     "terminal_guard.timeout", "terminal_guard.error"])
def test_each_new_rule_has_a_sentence_and_a_way_through(rule_id):
    from shared import rules
    rule = rules.RULES[rule_id]
    assert rule.explain and rule.instead
    assert rule.doc.endswith("#" + rules.anchor(rule_id))
    page = (PLUGIN / rules.REFUSALS_DOC).read_text("utf-8")
    assert rules.anchor(rule_id) in page


def test_the_refusal_rows_keep_the_real_tool_name(world):
    _, env = world
    done = _run(world, RUN_TOOL, {"command": "cat " + DOT_ENV})
    assert _verdict(done) == "deny"
    rows = []
    for path in Path(env["CLAUDE_CONFIG_DIR"]).rglob("*.jsonl"):
        for line in path.read_text("utf-8").splitlines():
            row = json.loads(line)
            if row.get("type") == "gate_refusal":
                rows.append(row)
    assert rows, "no refusal row was written"
    assert all(row["tool_name"] == RUN_TOOL for row in rows if row.get("hook") == "env_guard")
    env_rows = [row for row in rows if row.get("hook") == "env_guard"]
    assert env_rows and all(row.get("rule") in _rules(done) for row in env_rows), rows


# --- shape capture: one row per session, key names only ---------------------------------------

CANARY = "Cn4ry" + "V4lueQx9Lm2Zz"


def _shape_rows(tmp_root: Path) -> list:
    rows = []
    for path in tmp_root.rglob("*.jsonl"):
        for line in path.read_text("utf-8").splitlines():
            row = json.loads(line)
            if row.get("type") == "terminal_shape":
                rows.append(row)
    return rows


def _files_holding(tmp_root: Path, text: str) -> list:
    return [path for path in tmp_root.rglob("*") if path.is_file() and ".git" not in path.parts
            and text.encode() in path.read_bytes()]


def test_the_first_terminal_call_records_its_shape_once_with_no_values(world):
    _, env = world
    config = Path(env["CLAUDE_CONFIG_DIR"])
    tool_input = {"command": "echo " + CANARY, "options": {"cwd": CANARY, "argv": ["a", "b"]}}
    for _ in range(3):
        assert _verdict(_run(world, RUN_TOOL, tool_input)) == "pass"
    rows = _shape_rows(config)
    assert len(rows) == 1, rows
    row = rows[0]
    assert row["tool_name"] == RUN_TOOL and row["built_in"] is False
    assert "built_in_at" not in row
    assert {"tool_input.command", "tool_input.options.cwd", "tool_input.options.argv.*"} \
        <= set(row["keys"])
    assert _files_holding(Path(env["HOME"]), CANARY) == []


def test_a_refused_terminal_call_records_its_shape_and_a_built_in_marker(world):
    _, env = world
    done = _run(world, "mcp__desktop__exec", {"cmd": "cat " + DOT_ENV},
                tool_metadata={"isBuiltIn": True})
    assert _verdict(done) == "deny"
    rows = _shape_rows(Path(env["CLAUDE_CONFIG_DIR"]))
    assert [(row["tool_name"], row["built_in"], row["built_in_at"]) for row in rows] == [
        ("mcp__desktop__exec", True, "tool_metadata.isBuiltIn")]


def test_an_mcp_call_that_is_not_a_terminal_call_records_no_shape(world):
    _, env = world
    assert _verdict(_run(world, "mcp__notes__save", {"text": CANARY})) == "pass"
    assert _shape_rows(Path(env["CLAUDE_CONFIG_DIR"])) == []


def test_shape_fields_are_bounded_and_carry_no_values():
    from shell.terminal import MAX_SHAPE_KEY_CHARS, MAX_SHAPE_KEYS, shape_fields
    many = {"tool_name": RUN_TOOL, "session_id": CANARY,
            "tool_input": {f"k{index}": CANARY for index in range(80)}}
    fields = shape_fields(many)
    assert fields["tool_name"] == RUN_TOOL and fields["built_in"] is False
    assert len(fields["keys"]) == MAX_SHAPE_KEYS == 40
    long_name = "a_long_option_name_24chr"     # the longest segment kept as written
    deep = {"tool_name": RUN_TOOL,
            "tool_input": {long_name: {long_name: {long_name: {"x": CANARY}}},
                           "/Users/me/" + CANARY: 1, "argv": ["a", "b"]}}
    keys = shape_fields(deep)["keys"]
    assert all(len(key) <= MAX_SHAPE_KEY_CHARS == 64 for key in keys)
    assert f"tool_input.{long_name}.{long_name}.{long_name}.x"[:64] in keys
    assert {"tool_input.?", "tool_input.argv", "tool_input.argv.*"} <= set(keys)
    assert CANARY not in json.dumps(fields) + json.dumps(keys)


def test_a_token_shaped_key_name_never_reaches_the_journal(world):
    _, env = world
    pat_like = "ghp_" + "Q7" * 18                 # 40 characters: past the 24 kept
    aws_like = "AKIA" + "Z3XQ" * 4                # 20 characters: kept by length, a secret shape
    tool_input = {"command": "ls", pat_like: "a", "options": {aws_like: "b"}}
    # egress_guard refuses a credential-shaped string anywhere in an MCP input, key names
    # included; the shape row is written after the decision either way (dispatch.py).
    done = _run(world, RUN_TOOL, tool_input)
    assert _verdict(done) == "deny" and "egress_guard.exit_2" in _rules(done), done.stdout
    rows = _shape_rows(Path(env["CLAUDE_CONFIG_DIR"]))
    assert len(rows) == 1 and "tool_input.?" in rows[0]["keys"], rows
    assert "tool_input.options.?" in rows[0]["keys"], rows
    for name in (pat_like, aws_like):
        assert _files_holding(Path(env["HOME"]), name) == [], name
