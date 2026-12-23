"""
Location: pact-plugin/tests/test_env_guard_shell_files.py
Summary: A file the shell itself reads is judged as a read of that file. bash sources
         BASH_ENV (sh and zsh sources ENV) when a non-interactive shell starts, HISTFILE is
         the file history loads and writes, and `history -r FILE` or zsh `fc -R FILE` loads
         a file into the history that `history` then prints. `BASH_ENV=.env bash -c '...'` and
         `history -r .env; history` passed every check (security re-verify, Bash route).
         An ordinary value of these variables and history with no protected operand still run.
         Any program can read a file an environment variable names (python3 -i runs
         PYTHONSTARTUP), so an assignment of ANY name to a .env-class path is a read too: a
         prefix, an env operand or a declarer operand. `echo |
         PYTHONSTARTUP=.env python3 -i` printed a value on Bash, skill and terminal (final
         verify). A bare assignment (`F=.env`) reaches no program unless the shell exports
         it (export F, set -a, or a name already in the environment): only then is it a
         read, so `F=.env; env-get "$F" KEY -- cmd` runs. The terminal keeps state between
         calls, so there a bare one, and one in a trap action (`trap 'F=.env' USR1`), is
         refused as state (hooks/shell/state.py).
Used by: the plugin suite. The Bash route is checked through env_guard.bash_verdict and end
         to end through hooks/dispatch.py, as are the terminal and skill routes.

Commands are Python strings, never shell text. The working directory holds no file: a
.env-class name is refused by its name, so no real or fixture env file is opened.
"""
from __future__ import annotations

import time

import pytest

import env_guard as guard
from shell.env import script_verdict
from test_skill_shell_guard import _denied, _skill  # noqa: E402
from test_terminal_guard import RUN_TOOL, _run, _rules, world  # noqa: E402,F401  # world: a fixture

DOT_ENV = "." + "env"

# The two Bash repros of the re-verify.
REPROS = [
    "BASH_ENV=" + DOT_ENV + " bash -c 'echo \"$PROBE\"'",
    "history -r " + DOT_ENV + "; history",
]

DENIED = REPROS + [
    "export BASH_ENV=" + DOT_ENV + "; bash -c true",
    "ENV=" + DOT_ENV + " sh -c true",
    "env BASH_ENV=./conf/" + DOT_ENV + ".local bash -c true",
    "declare -x ENV=" + DOT_ENV,
    "HISTFILE=" + DOT_ENV,
    "export HISTFILE=" + DOT_ENV + "; history -w",
    "history -n " + DOT_ENV,
    "history -a " + DOT_ENV,
    "history -w " + DOT_ENV,
    "builtin history -r " + DOT_ENV,
    "fc -R " + DOT_ENV,
    "fc -W " + DOT_ENV,
    "fc -A " + DOT_ENV,
    # readline reads INPUTRC (or `bind -f FILE`) as its init file and reports its lines.
    "INPUTRC=" + DOT_ENV + " bash -ic true",
    "export INPUTRC=./conf/" + DOT_ENV + ".local; bash -i",
    "env INPUTRC=" + DOT_ENV + " zsh -i",
    "bind -f " + DOT_ENV,
    "bind -f" + DOT_ENV,
    "builtin bind -f ./conf/" + DOT_ENV + ".local",
]

# Any name: the program, not the shell, reads the file the variable names.
ASSIGNED = [
    "echo | PYTHONSTARTUP=" + DOT_ENV + " python3 -i",
    "X=" + DOT_ENV + " true",
    "PROBE_NAME=" + DOT_ENV + " true",
    "export X=" + DOT_ENV,
    "export -n X=" + DOT_ENV,
    "declare X=" + DOT_ENV,
    "typeset -x X=" + DOT_ENV,
    "readonly X=" + DOT_ENV,
    "f() { local X=" + DOT_ENV + "; python3 -i; }",
    "env DOTENV_CONFIG_PATH=" + DOT_ENV + " node app.js",
    "env -i X=" + DOT_ENV + " python3 -i",
    "X+=" + DOT_ENV + " true",
    "A[0]=" + DOT_ENV + " true",
    "X=\"" + DOT_ENV + "\" true",
    "KUBECONFIG=a.yaml:" + DOT_ENV + " kubectl config view",
    "KUBECONFIG=-a:" + DOT_ENV + " kubectl config view",
]
# A bare assignment the shell exports: later (export F), before (export F; F=..), by set -a
# or allexport, by a value copied into a prefix, or inside a -c script or a trap action.
EXPORTED = [
    "F=" + DOT_ENV + "; export F; python3 -i",
    "set -a; F=" + DOT_ENV + "; python3 -i",
    "set -ea; F=" + DOT_ENV + "; true",
    "set -o allexport; F=" + DOT_ENV + "; true",
    "setopt ALL_EXPORT; F=" + DOT_ENV + "; true",
    "export F; F=" + DOT_ENV + "; python3 -i",
    "declare -x F; F=./conf/" + DOT_ENV + ".local; true",
    "F=" + DOT_ENV + "; typeset -x F",
    "X=" + DOT_ENV + "; PYTHONSTARTUP=\"$X\" python3 -i",
    "bash -c 'X=" + DOT_ENV + "; export X; python3 -i'",
    "export PYTHONSTARTUP; trap 'PYTHONSTARTUP=" + DOT_ENV + "' USR1; kill -USR1 $$",
]
# The exported name held a credential file first: that path is its program's own setting, the
# .env-class one after it is not.
CREDENTIAL = "~/.aws/credentials"
EXPORTED_AFTER_A_CREDENTIAL = [
    "X=" + CREDENTIAL + "; X=" + DOT_ENV + "; export X; python3 -i",
    "X=" + CREDENTIAL + " X=" + DOT_ENV + "; export X; python3 -i",
    "X=" + CREDENTIAL + "; export X; X=" + DOT_ENV + "; python3 -i",
    "set -a; X=" + CREDENTIAL + "; X=" + DOT_ENV + "; python3 -i",
    "HOME=" + CREDENTIAL + "; HOME=" + DOT_ENV + "; python3 -i",
    "X=" + CREDENTIAL + "; bash -c 'X=" + DOT_ENV + "; export X; python3 -i'",
    "X='-a " + CREDENTIAL + " -r " + DOT_ENV + " -q'; export X; node app.js",
    "X=" + CREDENTIAL + ":" + DOT_ENV + "; export X; python3 -i",
    "X=" + DOT_ENV + ":" + CREDENTIAL + "; export X; python3 -i",
    "X=" + DOT_ENV + "; X=" + CREDENTIAL + "; export X; python3 -i",
]
# The .env-class path reaches the program through another name that copies the first one.
COPIED_AFTER_ANOTHER_PATH = [
    "F=" + CREDENTIAL + "; F=" + DOT_ENV + "; export G=$F; python3 x.py",
    "F=" + CREDENTIAL + "; F=" + DOT_ENV + "; G=$F python3 x.py",
    "F=" + CREDENTIAL + "; F=" + DOT_ENV + "; G=\"${F}\"; export G; python3 x.py",
    "F=" + CREDENTIAL + "; F=" + DOT_ENV + "; G=$F; H=$G python3 x.py",
    "F=" + CREDENTIAL + "; F=" + DOT_ENV + "; F=~/.kube/config; G=$F python3 x.py",
    "F=" + DOT_ENV + "; F=" + CREDENTIAL + "; G=$F python3 x.py",
    "for F in " + CREDENTIAL + " " + DOT_ENV + "; do G=$F python3 x.py; done",
    "F=notes.txt; F=" + DOT_ENV + "; G=$F; cat $G",
    "F=notes.txt; F=" + DOT_ENV + "; G=$F; H=${G}; cat \"$H\"",
    "F=notes.txt; F=" + DOT_ENV + "; G=$F; export G; python3 x.py",
]
EXPORTED += EXPORTED_AFTER_A_CREDENTIAL
ASSIGNED += EXPORTED
DENIED += ASSIGNED
DENIED += COPIED_AFTER_ANOTHER_PATH
# Bare and never exported: no program sees the value (the terminal refuses these as state).
BARE = [
    "X=" + DOT_ENV,
    "X=./conf/" + DOT_ENV + ".local; true",
    "F=" + DOT_ENV + "; env-get \"$F\" KEY -- true",
    "trap 'F=" + DOT_ENV + "' USR1; kill -USR1 $$",
    "bash -c 'X=" + DOT_ENV + "'",
    "F=" + DOT_ENV + "; set +o vi; true",
    "X=" + CREDENTIAL + "; X=" + DOT_ENV + "; true",
    "X=" + CREDENTIAL + "; Y=" + DOT_ENV + "; export X; aws s3 ls",
]

# A shell -c script that opens with an assignment was read as a prefix assignment, so the
# script was never judged (pre-existing on every route): it is the command now.
SHELL_C = [
    "bash -c 'X=1; cat " + DOT_ENV + "'",
    "sh -c 'X=1; head " + DOT_ENV + "'",
    "env -i bash -c 'X=1; cat " + DOT_ENV + "'",
    "bash -lc 'X=1 cat " + DOT_ENV + "'",
    "bash -e -x -c 'X=1; cat " + DOT_ENV + "'",
    "bash --norc -c 'X=1; cat " + DOT_ENV + "' arg0",
    "sudo bash -c 'X=1; cat " + DOT_ENV + "'",
]
DENIED += SHELL_C

PASSED = [
    "X=" + CREDENTIAL + "; export X; aws s3 ls",
    "X=" + CREDENTIAL + "; X=~/.kube/config; export X; kubectl get pods",
    "X=" + CREDENTIAL + ":~/.kube/config; export X; kubectl get pods",
    "F=" + CREDENTIAL + "; F=~/.kube/config; G=$F python3 x.py",
    "for F in " + CREDENTIAL + " ~/.kube/config; do G=$F python3 x.py; done",
    "F=notes.txt; F=" + DOT_ENV + ".example; G=$F; cat $G",
    "F=notes.txt; G=$F; cat $G",
    "BASH_ENV=./setup.sh bash -c true",
    "ENV=production npm start",
    "export ENV=staging",
    "HISTFILE=/tmp/history bash -c true",
    "history",
    "history -r notes.txt",
    "fc -l",
    "INPUTRC=./keys.inputrc bash -ic true",
    "bind -f ./keys.inputrc",
    "X=1 true",
    "NODE_ENV=production npm test",
    "ENVDIR=./envs true",
    "export ENVDIR=./envs",
    "X=" + DOT_ENV + ".example true",
    "PYTHONSTARTUP=./startup.py python3 -i",
    "PATH=./bin:/usr/bin true",
    "echo X=" + DOT_ENV,
    "trap 'F=1' USR1",
    "bash -c 'X=1 true'",
    "bash -lc 'X=1; echo ok'",
    "sh -c 'FOO=bar make test'",
]


def _refused(command: str, cwd: str) -> str | None:
    verdict = guard.bash_verdict(command, cwd)
    return verdict if verdict and not isinstance(verdict, guard.Notice) else None


@pytest.mark.parametrize("command", DENIED)
def test_a_protected_file_the_shell_reads_is_refused(tmp_path, command):
    assert _refused(command, str(tmp_path)), command


@pytest.mark.parametrize("command", PASSED)
def test_an_ordinary_shell_file_still_runs(tmp_path, command):
    assert _refused(command, str(tmp_path)) is None, guard.bash_verdict(command, str(tmp_path))


@pytest.mark.parametrize("command", BARE)
def test_a_bare_assignment_no_program_sees_still_runs(tmp_path, command):
    assert _refused(command, str(tmp_path)) is None, guard.bash_verdict(command, str(tmp_path))


def test_a_bare_assignment_to_a_name_already_exported_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("PROBE_EXPORTED", "1")
    assert _refused("PROBE_EXPORTED=" + DOT_ENV + "; true", str(tmp_path))
    assert _refused("trap 'PROBE_EXPORTED=" + DOT_ENV + "' USR1", str(tmp_path))


# The terminal's shell keeps a bare assignment, or one a trap action makes later, for the
# next call: refused there as state, as eval's operands are.
TERMINAL_STATE = [
    "trap 'F=" + DOT_ENV + "' USR1",
    "trap 'F=" + DOT_ENV + "' USR1; kill -USR1 $$",
    "trap -- 'X=./conf/" + DOT_ENV + ".local' HUP",
    "trap \"eval 'F=" + DOT_ENV + "'\" USR2",
    "X=" + DOT_ENV,
]


@pytest.mark.parametrize("command", TERMINAL_STATE)
def test_the_terminal_refuses_a_bare_or_trapped_assignment_as_state(world, command):
    done = _run(world, RUN_TOOL, {"command": command})
    assert "Traceback" not in done.stderr, done.stderr
    assert done.returncode == 2 or '"deny"' in done.stdout, (done.stdout, done.stderr)
    assert "terminal_guard.state" in _rules(done), _rules(done)


@pytest.mark.parametrize("command", REPROS)
def test_the_bash_tool_refuses_the_repros(world, command):
    done = _run(world, "Bash", {"command": command}, group="Bash")
    assert "Traceback" not in done.stderr, done.stderr
    assert done.returncode == 2 or '"deny"' in done.stdout, (done.stdout, done.stderr)
    assert "env.read.operand" in _rules(done)


# The final-verify repros, end to end on every route.
ROUTE_REPROS = [
    "echo | PYTHONSTARTUP=" + DOT_ENV + " python3 -i",
    "PROBE_NAME=" + DOT_ENV + " true",
    "F=" + DOT_ENV + "; export F; python3 -i",
    "set -a; F=" + DOT_ENV + "; python3 -i",
    "bash -c 'X=1; cat " + DOT_ENV + "'",
    "sh -c 'X=1; head " + DOT_ENV + "'",
]


@pytest.mark.parametrize("command", ROUTE_REPROS)
def test_the_bash_tool_refuses_an_assigned_protected_file(world, command):
    done = _run(world, "Bash", {"command": command}, group="Bash")
    assert "Traceback" not in done.stderr, done.stderr
    assert done.returncode == 2 or '"deny"' in done.stdout, (done.stdout, done.stderr)
    assert "env.read.operand" in _rules(done)


@pytest.mark.parametrize("command", ROUTE_REPROS)
def test_the_terminal_refuses_an_assigned_protected_file(world, command):
    done = _run(world, RUN_TOOL, {"command": command})
    assert "Traceback" not in done.stderr, done.stderr
    assert done.returncode == 2 or '"deny"' in done.stdout, (done.stdout, done.stderr)


@pytest.mark.parametrize("command", ROUTE_REPROS)
def test_a_skill_inline_command_refuses_an_assigned_protected_file(world, command):
    assert _denied(_skill(world, {"command": command}))


@pytest.mark.parametrize("command", ["NODE_ENV=production npm test", "export ENVDIR=./envs",
                                     "trap 'F=1' USR1",
                                     "NODE_OPTIONS=--max-old-space-size=4096 node app.js",
                                     "node -r dotenv/config app.js"])
def test_the_terminal_still_runs_an_ordinary_assignment(world, command):
    done = _run(world, RUN_TOOL, {"command": command})
    assert "Traceback" not in done.stderr, done.stderr
    assert done.returncode == 0 and '"deny"' not in done.stdout, (command, done.stdout)


# A bare `F=.env` stays in the shell, but a nameref, an indirect or modified expansion, or
# a copy made by printf -v or read hands the path to a reader all the same.
INDIRECT_REPROS = [
    "F=" + DOT_ENV + "; declare -n G=F; cat \"$G\"",
    "F=" + DOT_ENV + "; G=F; cat \"${!G}\"",
    "F=" + DOT_ENV + "; cat \"${F:-x}\"",
    "F=" + DOT_ENV + "; printf -v G %s \"$F\"; cat \"$G\"",
]
INDIRECT = INDIRECT_REPROS + [
    "F=" + DOT_ENV + "; typeset -n G=F; cat \"$G\"",
    "F=" + DOT_ENV + "; local -n G=F; cat \"$G\"",
    "F=" + DOT_ENV + "; declare -n G; G=F; cat \"$G\"",
    "F=" + DOT_ENV + "; G=F; cat \"${(P)G}\"",
    "F=" + DOT_ENV + "; G=F; cat \"${!G:-x}\"",
    "F=" + DOT_ENV + "; cat \"${F-x}\" \"${F:+$F}\" \"${F+$F}\"",
    "F=" + DOT_ENV + "; cat \"${F:?}\"",
    "F=" + DOT_ENV + "; cat \"${F?}\"",
    "F=" + DOT_ENV + "; cat \"${F#x}\"",
    "F=" + DOT_ENV + "; cat \"${F%x}\"",
    "F=" + DOT_ENV + "; cat \"${F/a/b}\"",
    "F=" + DOT_ENV + "; cat \"${F^}\"",
    "F=" + DOT_ENV + "; cat \"${F,}\"",
    "F=" + DOT_ENV + "; cat \"${F:0}\"",
    "F=" + DOT_ENV + "; cat \"${F@Q}\"",
    "F=" + DOT_ENV + "; cat \"${F[0]}\"",
    "F=" + DOT_ENV + "; cat ${(j::)F}",
    "F=" + DOT_ENV + "; printf -vG %s \"$F\"; cat \"$G\"",
    "F=" + DOT_ENV + "; read -r G <<< \"$F\"; cat \"$G\"",
]
INDIRECT_PASSED = [
    "F=1; cat \"${F:-x}\"",
    "declare -n G=H",
    "F=" + DOT_ENV + "; env-get \"$F\" KEY -- true",
    "F=" + DOT_ENV + "; env-get \"${F}\" KEY -- true",
    "printf -v G %s x; echo \"$G\"",
    "G=F; echo \"${!G}\"",
    "print -v G hello; echo $G",
    "set -A G a b c; echo $G",
    "F=1; echo $~F $F[1,-1] ${${F}}",
]


@pytest.mark.parametrize("command", INDIRECT)
def test_a_protected_path_reached_through_an_indirection_is_refused(tmp_path, command):
    assert _refused(command, str(tmp_path)), command


@pytest.mark.parametrize("command", INDIRECT_PASSED)
def test_an_indirection_with_no_protected_value_still_runs(tmp_path, command):
    assert _refused(command, str(tmp_path)) is None, guard.bash_verdict(command, str(tmp_path))


@pytest.mark.parametrize("command", INDIRECT_REPROS)
def test_every_route_refuses_the_indirection_repros(world, command):
    done = _run(world, "Bash", {"command": command}, group="Bash")
    assert "Traceback" not in done.stderr, done.stderr
    assert done.returncode == 2 or '"deny"' in done.stdout, (done.stdout, done.stderr)
    assert "env.read.operand" in _rules(done)
    done = _run(world, RUN_TOOL, {"command": command})
    assert done.returncode == 2 or '"deny"' in done.stdout, (done.stdout, done.stderr)
    assert _denied(_skill(world, {"command": command}))


# verify4 findings 2 and 3: allexport switched on as a shell starts (SHELLOPTS, -o, shopt -o,
# zsh setopt -a or --allexport) exports a held path, and option text in an assignment value
# or a preload operand (node -r F, NODE_OPTIONS='-r F') names the file a program loads.
START_AND_OPTION_REPROS = [
    "SHELLOPTS=allexport bash -c 'F=" + DOT_ENV + "; echo | python3 -i'",
    "env SHELLOPTS=braceexpand:allexport bash -c 'F=" + DOT_ENV + "; echo | python3 -i'",
    "bash -o allexport -c 'F=" + DOT_ENV + "; echo | python3 -i'",
    "bash -c 'shopt -so allexport; PYTHONSTARTUP=" + DOT_ENV + "; echo | python3 -i'",
    "zsh -c 'setopt -a; F=" + DOT_ENV + "; echo | python3 -i'",
    "zsh --allexport -c 'F=" + DOT_ENV + "; echo | python3 -i'",
    "NODE_OPTIONS='-r ./" + DOT_ENV + "' node -e 1",
    "NODE_OPTIONS=--require=./" + DOT_ENV + " node -e 1",
    "node -r ./" + DOT_ENV + " -e 1",
    "node --require ./" + DOT_ENV,
    "node --import=./" + DOT_ENV + " -e 1",
]


@pytest.mark.parametrize("command", START_AND_OPTION_REPROS)
def test_every_route_refuses_start_up_allexport_and_option_values(world, command):
    done = _run(world, "Bash", {"command": command}, group="Bash")
    assert "Traceback" not in done.stderr, done.stderr
    assert done.returncode == 2 or '"deny"' in done.stdout, (done.stdout, done.stderr)
    done = _run(world, RUN_TOOL, {"command": command})
    assert done.returncode == 2 or '"deny"' in done.stdout, (done.stdout, done.stderr)
    assert _denied(_skill(world, {"command": command}))


# verify4 finding 4: zsh, the Bash tool's shell, reaches a held path by forms bash lacks.
ZSH_COPIES = [
    "F=" + DOT_ENV + "; cat $~F",
    "F=" + DOT_ENV + "; cat $=F",
    "F=" + DOT_ENV + "; cat $F[1,-1]",
    "F=" + DOT_ENV + "; cat ${${F}}",
    "F=" + DOT_ENV + "; print -v G -- \"$F\"; cat $G",
    "print -v G " + DOT_ENV + "; cat $G",
    "set -A G " + DOT_ENV + "; cat $G",
]


@pytest.mark.parametrize("command", ZSH_COPIES)
def test_the_bash_tool_and_skills_refuse_the_zsh_copy_forms(world, command):
    done = _run(world, "Bash", {"command": command}, group="Bash")
    assert "Traceback" not in done.stderr, done.stderr
    assert done.returncode == 2 or '"deny"' in done.stdout, (done.stdout, done.stderr)
    assert _denied(_skill(world, {"command": command}))


def test_each_copy_in_a_chain_is_compared_with_its_own_source_only(tmp_path, monkeypatch):
    comparisons = []

    class NameThatCountsComparisons(str):
        __hash__ = str.__hash__

        def __eq__(self, other):
            comparisons.append(other)
            return str.__eq__(self, other)

    whole_variable = script_verdict._WHOLE_VARIABLE

    class WholeVariableWithCountedNames:
        @staticmethod
        def fullmatch(value):
            found = whole_variable.fullmatch(value)
            return found and [name and NameThatCountsComparisons(name)
                              for name in (found[0], found[1], found[2])]

    monkeypatch.setattr(script_verdict, "_WHOLE_VARIABLE", WholeVariableWithCountedNames)
    copies = 60
    chain = "; ".join(["F0=" + DOT_ENV] + [f"F{n + 1}=$F{n}" for n in range(copies)])
    _spelled, pairs = script_verdict._expand_path_variables(chain, str(tmp_path), False)
    assert pairs == [(f"F{n}", DOT_ENV) for n in range(copies + 1)]
    assert len(comparisons) <= 2 * copies


def _assert_bash_and_skills_refuse(world, command):
    done = _run(world, "Bash", {"command": command}, group="Bash")
    assert "Traceback" not in done.stderr, done.stderr
    assert done.returncode == 2 or '"deny"' in done.stdout, (done.stdout, done.stderr)
    assert _denied(_skill(world, {"command": command}))


def _assert_bash_allows(world, command):
    done = _run(world, "Bash", {"command": command}, group="Bash")
    assert "Traceback" not in done.stderr, done.stderr
    assert done.returncode == 0 and '"deny"' not in done.stdout, (done.stdout, done.stderr)


@pytest.mark.parametrize("command", [
    f"F={DOT_ENV}\nfor i in 1 2; do\n  H=$G\n  G=$F\ndone\ncat $H",
    f"for i in 1 2 3; do I=$H; H=$G; G=$F; F={DOT_ENV}; done; cat $I",
    f"while true; do cat $H; H=${{G}}; G=\"$F\"; F={DOT_ENV}; done",
    f"show() {{ H=$G; cat $H; }}; G={DOT_ENV}; show",
    f"f() {{ cat $H; }}; g() {{ H=$G; }}; G=$F; F={DOT_ENV}; G=$F; g; f",
    f"function show {{ H=$G; cat $H; }}; G={DOT_ENV}; show",
    f"for i in 1 2; do cat $H; H=$G; for F in {DOT_ENV}; do G=$F; done; done"])
def test_a_copy_written_before_its_source_is_followed_where_commands_can_run_again(world, command):
    _assert_bash_and_skills_refuse(world, command)


@pytest.mark.parametrize("command", [
    "F=notes.txt; for i in 1 2; do H=$G; G=$F; done; cat $H", "A=$B; B=$A; cat $A",
    "for i in 1 2; do A=$B; B=$A; done; cat $A", f"F={DOT_ENV}; H=$G; G=$F; cat $H",
    "for i in 1 2 3; do F=x$F; done; cat $F"])
def test_copies_that_never_hold_a_protected_path_still_pass(world, command):
    _assert_bash_allows(world, command)


def test_copies_written_before_their_sources_are_followed_in_close_to_linear_time(tmp_path):
    copies = 2000
    chain = "\n".join([f"F{n + 1}=$F{n}" for n in reversed(range(copies))] + ["F0=" + DOT_ENV])
    started = time.process_time()
    pairs = script_verdict._assigned_path_pairs(
        f"for i in 1; do {chain}; done", str(tmp_path), False)
    assert (f"F{copies}", DOT_ENV) in pairs
    assert time.process_time() - started < 2


def test_values_built_by_doubling_a_name_stay_bounded(tmp_path):
    doubling = "for i in 1; do F=$F$F; F=ab; G=$F$G$F$G$F$G$F$G; done"
    started = time.process_time()
    assert script_verdict._expand_path_variables(doubling, str(tmp_path), False)[1] == []
    assert time.process_time() - started < 2


@pytest.mark.parametrize("command", [
    f"{operator} out cat {DOT_ENV}"
    for operator in (">!", ">>!", ">&|", ">&!", "&>|", "&>!", ">>&|", ">>&!", "&>>|", "2>!")] + [
    f"zsh -c '>! out cat {DOT_ENV}'", f"echo \"$(>! out cat {DOT_ENV})\""])
def test_a_program_after_the_target_of_a_zsh_forced_redirection_is_judged(world, command):
    _assert_bash_and_skills_refuse(world, command)


@pytest.mark.parametrize("command", [
    f"F=notes.txt; F={DOT_ENV}; G=./$F; cat $G",
    f"F=notes.txt; F={DOT_ENV}; G=\"$PWD/${{F}}\"; cat $G",
    f"F=notes.txt; F={DOT_ENV}; G=./\"$F\"; cat $G",
    f"F=notes.txt; F={DOT_ENV}; G=\"\"$F; cat $G",
    f"D=app; D=.; F=notes.txt; F={DOT_ENV}; G=$D/$F; cat $G",
    "F=x; F=env; G=.$F; cat $G", "F=x; F=env; A=$F; G=.$A; cat $G",
    f"for i in 1 2; do cat $H; H=./$G; G=$F; F={DOT_ENV}; done",
    "for i in 1 2; do cat $H; H=.$G; for G in x env; do :; done; done"])
def test_a_value_built_around_a_name_is_judged_with_each_value_of_that_name(world, command):
    _assert_bash_and_skills_refuse(world, command)


READ_THROUGH_F = "python3 -c 'import os; open(os.environ[\"F\"]).read()'"


@pytest.mark.parametrize("command", [
    f"for F in {DOT_ENV}; do export F; {READ_THROUGH_F}; done",
    f"export F; for F in notes.txt {DOT_ENV}; do {READ_THROUGH_F}; done",
    f"for F in {DOT_ENV}; do declare -x F; {READ_THROUGH_F}; done",
    f"for F ({DOT_ENV}) {{ export F; {READ_THROUGH_F} }}"])
def test_an_exported_loop_variable_that_names_a_protected_file_is_judged(world, command):
    _assert_bash_and_skills_refuse(world, command)


@pytest.mark.parametrize("command", [
    ">! out cat notes.txt", ">&| out cat notes.txt", f"echo A=1 >! {DOT_ENV}.example",
    "F=notes.txt; F=other.txt; G=./$F; cat $G", "D=app; D=.; F=a; F=b; cat $D/$F",
    f"for F in notes.txt; do export F; {READ_THROUGH_F}; done",
    f"for F in {DOT_ENV}; do test -f $F; done",
    f"set -a; for F in {DOT_ENV} {DOT_ENV}.local; do . \"$F\"; done; set +a; ./run", "F=a; F=b; G='./$F'; echo $G"])
def test_forced_redirections_built_values_and_exported_loops_of_other_files_pass(world, command):
    _assert_bash_allows(world, command)


def test_a_command_that_builds_more_values_than_are_judged_is_refused(tmp_path):
    names = [f"N{n}" for n in range(400)]
    command = "for i in 1; do " + "; ".join(
        [f"A={n}; B={n}" for n in range(40)] + [f"{name}=$A$B" for name in names]) + "; done"
    assert script_verdict.bash_verdict(command, str(tmp_path))


@pytest.mark.parametrize("command", [
    f"F=notes.txt; F={DOT_ENV}; G=x=$F; cp $F $G",
    f'for F in ./{DOT_ENV} "{DOT_ENV}"; do wc -l < $G; H="-n $F"; G=$F; cp $F $G; done',
])
def test_a_value_found_only_by_following_names_never_allows_a_refused_copy(command, tmp_path):
    assert script_verdict.bash_verdict(command, str(tmp_path))


# bash splits an unquoted $F at its blanks, so a value with a blank after or beside the path
# still names the file.
@pytest.mark.parametrize("command", [
    f"bash -c A=1';f() {{ F={DOT_ENV};cat $F; }};f'",
    f"bash -c A=1';G={DOT_ENV};F=$G;cat $F'",
    f"bash -c A=1';for i in 1; do F={DOT_ENV};cat $F; done'",
    f"bash -c A=1';f() {{ F={DOT_ENV}\" \";cat $F; }};f'",
    f"bash -c A=1';G={DOT_ENV};F=$G\" x\";cat $F'",
    f"bash -c 'G={DOT_ENV}; F=$G\" \"; cat $F'",
    f"G={DOT_ENV}; F=$G\" x\"; cat $F",
    f"G={DOT_ENV}; F=$G\" \"; cat $F",
    f"G={DOT_ENV}; F=\"$G x\"; cat $F",
    f"G={DOT_ENV}; F=x\" $G\"; cat $F",
    f"G={DOT_ENV}; F=${{G}}\" \"; cat ./$F",
    f"G={DOT_ENV}; F=$G$'\\n'; cat $F",
    f"f() {{ F={DOT_ENV}\" \"; cat $F; }}; f",
    f"F={DOT_ENV}\" x\"; cat $F",
    f"F='x {DOT_ENV}'; cat $F",
    f"eval 'F={DOT_ENV}\" \"; cat $F'",
    f"for i in 1; do cat $F; F=$G\" \"; G={DOT_ENV}; done"])
def test_an_assigned_value_that_bash_splits_into_a_protected_path_is_judged(world, command):
    _assert_bash_and_skills_refuse(world, command)


@pytest.mark.parametrize("command", [
    f"MSG=\"update {DOT_ENV} docs\"; git commit -m \"$MSG\"",
    f"MSG=\"don't touch {DOT_ENV}; ask first\"; echo \"$MSG\"",
    f"MSG=\"don't touch {DOT_ENV}; ask first\"; TITLE=\"$MSG\"; echo \"$TITLE\"",
    f"MSG=\"update {DOT_ENV} docs\"; export TITLE=$MSG; echo $TITLE",
    f"MSG=\"don't touch {DOT_ENV} (ask first)\"; echo $MSG",
    f"MSG=\"don't touch {DOT_ENV}; ask first\"; echo \"$MSG\" \"${{MSG:-none}}\"",
    f"MSG=\"see ({DOT_ENV}) docs\"; echo \"$MSG\"; echo \"${{MSG:-none}}\"",
    "G=notes; F=$G\" x\"; cat $F", "bash -c A=1';f() { F=notes.txt;cat $F; };f'",
    f"G={DOT_ENV}; F=$G\".example\"; cat $F"])
def test_an_assigned_value_of_several_words_that_is_only_printed_or_names_other_files_passes(
        world, command):
    _assert_bash_allows(world, command)


@pytest.mark.parametrize("command", [
    f"env -S 'nice -n 1' cat {DOT_ENV}", f"env -S'nice -n 1' cat {DOT_ENV}",
    f"env --split-string='nice -n 1' cat {DOT_ENV}", f"env -iS 'A=1 nice' cat {DOT_ENV}",
    f"/usr/bin/env -S 'nice cat' {DOT_ENV}", f"env -S 'env -S \"nice -n 1\"' cat {DOT_ENV}",
    f"nice env -S 'nice -n 1' cat {DOT_ENV}"])
def test_a_read_after_the_words_env_splits_is_judged(world, command):
    _assert_bash_and_skills_refuse(world, command)


@pytest.mark.parametrize("command", [
    "env -S 'nice -n 1' cat notes.txt", f"env -S 'nice -n 1' ls {DOT_ENV}",
    f'env -S "nice -n 19" env-get {DOT_ENV} K -- true'])
def test_other_commands_after_the_words_env_splits_pass(world, command):
    _assert_bash_allows(world, command)
