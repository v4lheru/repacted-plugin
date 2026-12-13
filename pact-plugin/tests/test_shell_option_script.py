"""
Location: pact-plugin/tests/test_shell_option_script.py
Summary: A shell started with options before -c runs the -c script all the same, and
         that script is judged. `bash -o pipefail -c 'cat .env'`, `bash +x -c ..`,
         `bash --rcfile x -c ..`, `sh -o errexit -c ..`, `bash -O extglob -c ..` and
         `zsh -o shwordsplit -c ..` printed the file on Bash, skill and terminal (final
         security review): the option's value or the +flag was taken for the command. Each
         shell's own option grammar is read up to the script (-o/+o NAME, -O/+O NAME,
         short clusters, +flags, long options, options after -c), a --rcfile or
         --init-file FILE is a read of FILE, and when the script cannot be located for
         certain while -c is given the command is refused. A credential path in an
         assignment prefix (KUBECONFIG=~/.kube/config kubectl ..) runs, as its operand form
         does; a .env-class path there is still refused.
Used by: the plugin suite, through env_guard.bash_verdict and end to end through
         hooks/dispatch.py on the Bash, skill and terminal routes.

Commands are Python strings, never shell text. No file is opened: a .env-class name is
refused by its name.
"""
from __future__ import annotations

import pytest

import env_guard as guard
from test_skill_shell_guard import _denied, _skill  # noqa: E402
from test_terminal_guard import RUN_TOOL, _run, _rules, world  # noqa: E402,F401  # world: a fixture

DOT_ENV = "." + "env"
CAT = "'cat " + DOT_ENV + "'"
DOUBT = "cannot be sure it reads the way the shell will"

# The review's repros.
REPROS = [
    "bash -o pipefail -c " + CAT,
    "bash +x -c " + CAT,
    "bash --rcfile x -c " + CAT,
    "sh -o errexit -c " + CAT,
    "bash -O extglob -c " + CAT,
    "zsh -o shwordsplit -c " + CAT,
]

# The class: each grammar's value options, clusters, +flags and long options.
DENIED = REPROS + [
    "bash -c -o pipefail " + CAT,                   # options after -c still precede the script
    "bash +c " + CAT,                               # +c runs the script too
    "bash -eo pipefail -c " + CAT,                  # o inside a cluster takes the next word
    "bash -oe pipefail -c " + CAT,
    "bash -ooo a b c -c " + CAT,
    "bash -o pipefail -o errexit -c " + CAT,
    "bash +O extglob -c " + CAT,
    "bash +o posix -c " + CAT,
    "bash -rcfile x -c " + CAT,                     # bash's one-dash long option
    "bash --init-file x -c " + CAT,
    "bash --norc --noprofile -c " + CAT,
    "bash -c -- " + CAT,
    "sh -c - " + CAT,
    "dash -o errexit -c " + CAT,
    "dash +e -c " + CAT,
    "ksh -o errexit -c " + CAT,
    "ksh -oerrexit -c " + CAT,
    "ksh +c " + CAT,
    "zsh -oshwordsplit -c " + CAT,                  # zsh: -o takes the rest of the word
    "zsh -co shwordsplit " + CAT,
    "zsh --emulate sh -c " + CAT,
    "zsh --shwordsplit -c " + CAT,
    "zsh +c " + CAT,
    "fish -c " + CAT,
    "fish -i -c " + CAT,
    "fish --command " + CAT,
    "fish -C " + CAT,
    "env bash -o pipefail -c " + CAT,
    "sudo bash +x -c " + CAT,
    "nice sh -o errexit -c " + CAT,
    "bash -o pipefail -c 'echo ok; cat " + DOT_ENV + "'",
    # The -c script is the command even when it is, or ends in a path to, a runner word.
    "bash -c 'cat " + DOT_ENV + "; /usr/bin/env'",
    "sh -c 'cat " + DOT_ENV + " x/timeout'",
    "bash -o pipefail -c env",
]

# A --rcfile or --init-file the shell reads before the script.
RCFILE = [
    "bash --rcfile " + DOT_ENV + " -c 'echo ok'",
    "bash --init-file ./conf/" + DOT_ENV + ".local -i",
    "bash -rcfile " + DOT_ENV + " -c true",
]

# Where the script cannot be located for certain while -c is given: refused.
UNSURE = [
    "ksh --foo x -c 'echo ok'",                     # a long option whose value is not known
    "sh -oc x 'echo ok'",                           # bash and zsh read -oc differently
    "fish --command='echo ok'",                     # the script glued to its option
    "fish -c 'echo a' -C 'echo b'",                 # two scripts
    "ksh -T x -c 'echo ok'",                        # -T takes a value in mksh only
]

# Everyday forms that still run.
PASSED = [
    "bash -o pipefail -c 'echo ok'",
    "bash -c 'echo ok'",
    "sh -e -c 'make test'",
    "bash -O extglob -c 'echo ok'",
    "zsh -o shwordsplit -c 'echo ok'",
    "bash +x -c 'echo ok'",
    "bash --norc -c 'echo ok'",
    "bash -lc 'echo ok'",
    "bash --rcfile ./bashrc -c 'echo ok'",
    "sh -o errexit -c 'make test'",
    "fish -c 'echo ok'",
    "bash -x ./build.sh",
]

# Credential paths in an assignment prefix run, as the operand forms do.
CREDENTIAL_PREFIXES = [
    "KUBECONFIG=~/.kube/config kubectl get pods",
    "GOOGLE_APPLICATION_CREDENTIALS=./service-account.json python3 app.py",
    "AWS_SHARED_CREDENTIALS_FILE=~/.aws/credentials aws s3 ls",
    "PGPASSFILE=~/.pgpass psql -l",
]
# ... and in an export, which hands it to the same program.
CREDENTIAL_EXPORTS = [
    "export KUBECONFIG=~/.kube/config; kubectl get pods",
    "K=~/.kube/config; export K; kubectl get pods",
]
CLASS_PREFIXES = [
    "KUBECONFIG=a.yaml:" + DOT_ENV + " kubectl config view",
    "PYTHONSTARTUP=" + DOT_ENV + " python3 -i",
    "export PYTHONSTARTUP=" + DOT_ENV + "; python3 -i",
    "F=" + DOT_ENV + "; export F; python3 -i",
]


def _refused(command: str, cwd: str) -> str | None:
    verdict = guard.bash_verdict(command, cwd)
    return verdict if verdict and not isinstance(verdict, guard.Notice) else None


def _bash_denied(world, command):
    done = _run(world, "Bash", {"command": command}, group="Bash")
    assert "Traceback" not in done.stderr, done.stderr
    return done.returncode == 2 or '"deny"' in done.stdout


def _terminal_denied(world, command):
    done = _run(world, RUN_TOOL, {"command": command})
    assert "Traceback" not in done.stderr, done.stderr
    return done.returncode == 2 or '"deny"' in done.stdout


def _skill_passed(world, command):
    done = _skill(world, {"command": command})
    assert "Traceback" not in done.stderr, done.stderr
    return done.returncode == 0 and '"deny"' not in done.stdout


@pytest.mark.parametrize("command", DENIED + RCFILE)
def test_a_script_behind_shell_options_is_judged(tmp_path, command):
    assert _refused(command, str(tmp_path)), command


@pytest.mark.parametrize("command", UNSURE)
def test_a_script_that_cannot_be_located_is_refused(tmp_path, command):
    assert DOUBT in (_refused(command, str(tmp_path)) or ""), guard.bash_verdict(
        command, str(tmp_path))


@pytest.mark.parametrize("command", PASSED + CREDENTIAL_PREFIXES + CREDENTIAL_EXPORTS)
def test_an_everyday_shell_start_still_runs(tmp_path, command):
    assert _refused(command, str(tmp_path)) is None, guard.bash_verdict(command, str(tmp_path))


@pytest.mark.parametrize("command", CLASS_PREFIXES)
def test_a_protected_path_in_a_prefix_is_still_refused(tmp_path, command):
    assert _refused(command, str(tmp_path)), command


@pytest.mark.parametrize("command", REPROS + ["sh -oc x 'echo ok'"])
def test_every_route_refuses_the_repros(world, command):
    assert _bash_denied(world, command), command
    assert _terminal_denied(world, command), command
    assert _denied(_skill(world, {"command": command}))


@pytest.mark.parametrize("command", ["bash -o pipefail -c 'echo ok'", "sh -e -c 'make test'"]
                         + CREDENTIAL_PREFIXES)
def test_every_route_runs_the_everyday_forms(world, command):
    assert not _bash_denied(world, command), command
    assert not _terminal_denied(world, command), command
    assert _skill_passed(world, command), command


def test_the_bash_tool_names_the_read_rule(world):
    done = _run(world, "Bash", {"command": REPROS[0]}, group="Bash")
    assert "env.read.operand" in _rules(done), _rules(done)
