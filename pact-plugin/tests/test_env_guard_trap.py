"""
Location: pact-plugin/tests/test_env_guard_trap.py
Summary: A command the shell runs later in the same shell is judged as the command it is:
         the action of `trap` (run at EXIT, DEBUG, ERR or a signal) and the value of
         PROMPT_COMMAND or a prompt string (PS0, PS1, PS2, PS4; PS4 is expanded, $(..)
         included, on every traced line, so `set -x` runs it in a non-interactive shell).
         One call such as `trap 'cat .env' EXIT` read a .env-class file while every check
         let it through (security review finding S3). Text there that cannot be read is
         refused; harmless traps and prompt strings still run.
Used by: the plugin suite. The Bash route is checked through env_guard.bash_verdict and end
         to end through hooks/dispatch.py; the skill inline-command route end to end.

Commands are Python strings, never shell text. The working directory holds no file: a
.env-class name is refused by its name, so no real or fixture env file is opened.
"""
from __future__ import annotations

import pytest

import env_guard as guard
from test_skill_shell_guard import _denied, _skill  # noqa: E402
from test_terminal_guard import _run, _rules, world  # noqa: E402,F401  # world: a fixture

# The three Bash repros and the skill-route repro of the review (S3).
REPROS = [
    "trap 'cat .env' EXIT; true",
    "trap 'cat .env' EXIT",
    'trap "cat .env" INT TERM EXIT',
]

DENIED = REPROS + [
    "trap $'cat .env' EXIT",                            # ANSI-C quoting
    "trap -- 'cat .env' EXIT",                          # options ended by --
    "trap 'cat .env' DEBUG",                            # before every command
    "trap 'cat .env' HUP INT QUIT TERM ERR RETURN EXIT",
    "trap 'cat .env' 0",                                # a signal by number
    "trap 'bash -c \"cat .env\"' EXIT",                 # a shell -c inside the trap
    "bash -c \"trap 'cat .env' EXIT\"",                 # a trap inside a shell -c
    "eval \"trap 'cat .env' EXIT\"",
    "builtin trap 'cat .env' EXIT",
    "command trap 'cat .env' EXIT",
    "trap 'true; head -n 3 .env' EXIT",
    "trap 'cat .env' EXIT; cd /tmp",                    # runs wherever the shell ends
    "trap env EXIT",                                    # prints every variable at exit
    "CMD='cat .env'; trap \"$CMD\" EXIT",
    "F=.env; trap 'cat $F' EXIT",
    # The action cannot be read: refused whether or not it names the class.
    "trap 'cat \"' EXIT",
    "trap 'echo \"' EXIT",
    "trap 'cat $(printf %s .e nv)\n\"' EXIT",
    # A prompt string or PROMPT_COMMAND value is run or expanded later in the same shell.
    "PS4='$(cat .env) '; set -x; true",
    "PS4=\"'\\$(cat .env)'\"; set -x; true",
    "env PS4='$(cat .env)' bash -xc true",
    "export PS4='$(cat .env)'; bash -x -c true",
    "declare -x PS4='`cat .env`'; set -x; :",
    "PROMPT_COMMAND='cat .env'",
    "export PROMPT_COMMAND='cat .env'",
    "PS1='$(cat .env)'",
]

PASSED = [
    "trap 'rm -f tmpfile' EXIT",
    "trap - EXIT",
    "trap -p",
    "trap -l",
    "trap -p EXIT",
    "trap '' INT",
    "trap",
    "trap 'echo done' EXIT INT",
    "tmp=$(mktemp); trap 'rm -f \"$tmp\"' EXIT; echo hi > \"$tmp\"",
    "trap 'kill $(jobs -p) 2>/dev/null' EXIT",
    "PS4='+ ${BASH_SOURCE}:${LINENO}: '; set -x; true",
    "PS4='+ $(date +%s) '; set -x; true",
    "PS4='+ ${BASH_SOURCE}:${LINENO}:${FUNCNAME[0]:+${FUNCNAME[0]}(): }'; set -x; true",
    "export PROMPT_COMMAND='history -a'",
]


def _refused(command: str, cwd: str) -> str | None:
    verdict = guard.bash_verdict(command, cwd)
    return verdict if verdict and not isinstance(verdict, guard.Notice) else None


@pytest.mark.parametrize("command", DENIED)
def test_a_trap_or_prompt_that_reads_a_protected_file_is_refused(tmp_path, command):
    assert _refused(command, str(tmp_path)), command


@pytest.mark.parametrize("command", PASSED)
def test_a_harmless_trap_or_prompt_still_runs(tmp_path, command):
    assert _refused(command, str(tmp_path)) is None, guard.bash_verdict(command, str(tmp_path))


def test_an_unreadable_action_names_the_unreadable_rule(tmp_path):
    assert "cannot be sure it reads" in _refused("trap 'echo \"' EXIT", str(tmp_path))


# --- end to end: the Bash tool and a skill's inline command -----------------------------------

@pytest.mark.parametrize("command", REPROS)
def test_the_bash_tool_refuses_the_trap_repros(world, command):
    done = _run(world, "Bash", {"command": command}, group="Bash")
    assert "Traceback" not in done.stderr, done.stderr
    assert done.returncode == 2 or '"deny"' in done.stdout, (done.stdout, done.stderr)
    assert "env.read.operand" in _rules(done)


def test_a_skill_inline_command_refuses_the_trap_repro(world):
    assert "env.read.operand" in _denied(_skill(world, {"command": REPROS[0]}))
