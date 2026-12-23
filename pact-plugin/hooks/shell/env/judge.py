"""
Location: pact-plugin/hooks/shell/env/judge.py
Summary: command_verdict: the per-command walk (printing words, env-get, printed text,
         substitutions, loads, traces, echoes) and the stdin / heredoc verdicts.
Used by: hooks/env_guard.py (the entry hook and façade) and the other shell.env
         modules per the imports below. Carved from env_guard.py at M2; every
         decision is pinned by tests/fixtures/shell/decisions/live.jsonl.
Map: _printing_words, _is_env_get, _PRINTF_SPEC, _ESCAPES, _unescape, _printed_text, _sub_paths, _sub_verdict, _sub_reads, _STDOUT_TARGETS, _LONE_PRINTERS, _LONE_SEPARATORS, _NESTED, _prints_alone, _lone_steps, _sub_names, _load, _uses_loaded, _ENV_READ, _prints_loaded, _LATER_ASSIGNMENT, _later_scripts, _later_verdict, _SHELL_FILE_ASSIGNMENT, _FILE_READING_BUILTINS, _SHELL_READS, _ASSIGNMENT, _NAME, _VARIABLE_READS, _ASSIGNING_PROGRAMS, _ALL_NAMES, _EXPORT_OPTION, _ALLEXPORT_FLAG, _values, _is_bare, _assigned_values, _option_name, _exports, _export_verdict, _shell_file_verdict, _INDIRECT_READS, _NAMEREF_PROGRAMS, _NAMEREF_OPTION, _INDIRECT_EXPANSION, _COPYING_SETTERS, _indirect_verdict, _inner_script, _SSH_VALUE_OPTIONS, _group_words, _trace_switch, _LOADED, _COMPUTED, _echoes_request, _ANY, _NOT_A_FILE, _NAMED, _CURL_SENDS, _GH_SENDS, _SENDERS, _ITEM_CLIENTS, _ITEM_VALUED, _ITEM_FLAGS, _ITEM_SENT, _CLUSTER, _sent_values, _send_option, _ends_option, _request_items, _SHOWS_COMMAND, _shows_command, _sent_keys, _note_quoting, _TRACE_OPTIONS, _TRACE_WORDS, _TRACE_TRAP, _traces_anywhere, _glued_unknown, _AWK, _AWK_VALUE_OPTIONS, _AWK_GLUED_OPTION, _awk_program_word, command_verdict, _typed_words_verdict, _hand_keys, _program, _STDIN_ACTORS, _PAGERS, _DATA_CONSUMERS, _TEXT_COMMANDS, _NAMES_FROM_STDIN, _GIT_NAMES_FROM_STDIN, _BODY_WORD, _BODY_WORDS_READ, _COMPOUND_END, _STDIN_AS_FILE, _reads_script_from_stdin, _script_on_stdin, _stdin_role, _json_actor, _body_names, _body_as_script, _heredoc_verdict.
"""

from __future__ import annotations

import os
import re

from shell.words import PREFIX_WORDS
from shell.words import Unreadable
from shell.words import segments
from shell.words import strip_prefix
from shell.words import quoted_matches
from shell.words import without_quotes
from shell.words import runner_prefix, SHELL_FILE_OPTIONS, SHELL_SCRIPT, SHELL_UNSURE
from shell.words import substitution_spans
from shell.words import with_env_split_strings_as_words
from shell.inline_code import code_option, runs_inline_code
from shell.opaque import DECLARERS
from shell.env.git_egress import (Notice, _git_split)
from shell.env.names import (token_in_class, token_protected)
from shell.env.places import (_PIPE, _names_only_search, _search_skip)
from shell.env.programs import (DUMP_MESSAGE, EGRESS_PROGRAMS, FIND_ACTIONS, GREP_PROGRAMS, LOADERS, OPERAND_READERS, PRINTERS, READERS, RG_PROGRAMS, SILENT_STDIN, SUGGESTION, UNREADABLE_MESSAGE, _GIT_VALUE_OPTIONS)
from shell.env.script import (json_literal, _sub_program, SHELLS, _BODY_RUNNERS, _INTERPRETER, _SCRIPT_OPTIONS, _SCRIPT_PRINTS, _STDIN_PRINTERS, _SUB_KEY, _SUB_MARK, _State, _Step, _command_steps, _heredoc_expansions, _pull_substitutions, _read, _script_prints_file)
from shell.env.search import (_cut_lists_names_only, _file_keys, _git_verdict, _named_message, _option_values, _positionals, _recurse_verdict, _SENDS, _sent_words, dumps_environment)

def _printing_words(words: list[str], state: "_State | None" = None) -> list[str]:
    """The words of a substitution's command that can name a file whose contents it prints.
    For `env-get FILE KEY -- cmd` these are cmd's alone: env-get never prints a value, and
    what cmd prints is what the standing ruling already lets env-get print when run directly."""
    command = strip_prefix(words)
    program = command[0].rsplit("/", 1)[-1] if command else ""
    if program in GREP_PROGRAMS | RG_PROGRAMS:          # not its pattern or --exclude='.env*'
        skip = _search_skip(program, command[1:])
        return [word for word in words if word not in skip]
    if len(command) > 1 and _INTERPRETER.fullmatch(program):
        command = command[1:]                           # python3 .../env-get is env-get
    if not command or not _is_env_get(command[0], state):
        return words
    return command[command.index("--") + 1:] if "--" in command else []


def _is_env_get(word: str, state: "_State | None" = None) -> bool:
    """env-get as the shell finds it on PATH, by an absolute path, or by a relative path
    unless the same command writes a file of that name (printf .. > env-get; ./env-get .env):
    there it is whatever that command put in it."""
    return word.rsplit("/", 1)[-1] == "env-get" and (
        word == "env-get" or os.path.isabs(os.path.expanduser(word))
        or not (state and state.env_get_written))


_PRINTF_SPEC = re.compile(r"%%|%[-+ #0-9.]*[a-zA-Z]")
_ESCAPES = {"n": "\n", "t": "\t", "\\": "\\"}


def _unescape(text: str) -> str:
    return re.sub(r"\\([nt\\])", lambda found: _ESCAPES[found.group(1)], text)


def _printed_text(step: _Step, state: _State) -> str | None:
    """The text one simple command writes to stdout when it only prints what it was given:
    echo and printf of their words (printf's format filled in), a stdin printer fed a
    heredoc or a here-string. None for any other command."""
    command = strip_prefix(step.words)
    program = command[0].rsplit("/", 1)[-1] if command else ""
    args = command[1:]
    if program in ("echo", "print"):
        while args[:1] and re.fullmatch(r"-[neE]+", args[0]):
            args = args[1:]
        return _unescape(" ".join(args))
    if program == "printf" and args and args[0] != "-v":
        rest, out = list(args[1:]), []
        while True:
            used = []
            out.append(_PRINTF_SPEC.sub(lambda spec: "%" if spec.group() == "%%" else (
                used.append(1) or (rest.pop(0) if rest else "")), args[0]))
            if not rest or not used:
                return _unescape("".join(out))
    if program in _STDIN_PRINTERS and not args and (step.bodies or step.strings):
        return "\n".join([state.bodies[key][1] for key in step.bodies if key in state.bodies]
                         + step.strings)
    return None


def _sub_paths(words: list[str], state: _State, cwd: str, shown: bool = False) -> list[str]:
    """The protected paths named by the substitutions these words carry ($(ls .env)), and
    with `shown` the names they print as text ($(printf '.e%s' nv) is .env)."""
    return [w for word in words for key in _SUB_KEY.findall(word) if key in state.subs
            for steps in [_command_steps(state.subs[key])[0]]
            for index, step in enumerate(steps)
            for w in _printing_words(step.words, state) + step.stdin
            + ((_printed_text(step, state) or "").split() if shown else [])
            + (_decoded_text(steps, index, state).split() if shown else [])
            if token_protected(w, cwd)]


_DECODE_OPTIONS = frozenset({"-d", "-D", "--decode"})


def _decoded_text(steps: list[_Step], index: int, state: _State) -> str:
    """What `base64 -d` prints when the text it decodes is a literal in the command: a
    here-string, or echo or printf piped into it ($(echo LmVudg== | base64 -d) is .env)."""
    command = strip_prefix(steps[index].words)
    if not command or command[0].rsplit("/", 1)[-1] not in ("base64", "base32") \
            or not set(command[1:]) & _DECODE_OPTIONS:
        return ""
    if steps[index].strings:
        encoded = "\n".join(steps[index].strings)
    elif index and "|" in steps[index].before:
        encoded = _printed_text(steps[index - 1], state) or ""
    else:
        return ""
    import base64                                   # lazy: env_guard runs before every call
    decode = base64.b32decode if command[0].endswith("32") else base64.b64decode
    try:
        return decode("".join(encoded.split())).decode("utf-8", "replace")
    except ValueError:                              # binascii.Error is a ValueError
        return ""


def _sub_verdict(key: str, cwd: str | None, captured: bool, state: _State,
                 unscanned: bool | None = None) -> str | None:
    """The verdict on one substitution run in one directory, reached once however many
    words carry it: judged again at every level, a nest of them took 2^depth steps.
    `unscanned` overrides the flag the fork inherits (None keeps it)."""
    unscanned = state.unscanned if unscanned is None else unscanned
    slot = (key, cwd, captured, unscanned)
    if key not in state.subs:                           # typed text that looks like a key
        return None
    if slot not in state.verdicts:
        fork = _State(state)
        fork.unscanned = unscanned
        if unscanned and state.handed:              # sh -c 'echo "$(printenv KEY)"'
            _hand_keys(state.loaded_from, ",".join(state.handed), fork)
        state.verdicts[slot] = _upper().judge(state.subs[key], cwd, fork, captured=captured)
    return state.verdicts[slot]


def _sub_reads(words: list[str], state: _State, cwd: str | None,
               sent: set[str] | frozenset = frozenset()) -> bool:
    """True when a substitution these words carry reads a protected file's contents.
    `sent`: the keys of those a client sends without showing them (_sent_keys), so one
    that only prints to that client (_prints_alone) is judged as under Bash."""
    return any(_sub_verdict(key, cwd, False, state,
                            False if key in sent and _prints_alone(state.subs.get(key, ""),
                                                                   state)
                            else None)
               for word in words for key in _SUB_KEY.findall(word))


# Where a lone printer may send output and still print only to its reader: /dev/null
# (> /dev/null, 2>/dev/null). The parser keeps the target, not the operator or fd, so >&1
# and `> 1` (a file named 1, which a later `cat 1` prints) read alike: both are refused,
# and >&1 or 2>&1 in a sent substitution falls back to the Monitor check.
_STDOUT_TARGETS = frozenset({"/dev/null"})
_LONE_PRINTERS = frozenset({"printenv", "echo", "printf"})
_LONE_SEPARATORS = frozenset({"", ";", "&&", "||", "\n"})
_NESTED = ("$(", "`", "<(", ">(", _SUB_MARK)


def _prints_alone(text: str | _Step, state: _State) -> bool:
    """True when `text` (a substitution's text, or the one step of a `<(...)`) is a single
    command that prints only to stdout: no pipe, no stdin, heredoc or here-string, no
    redirect but to /dev/null, no substitution, and the program is printenv, echo or
    printf, or `sh -c` with a script of only those joined by ; && ||, run directly or by
    env-get FILE KEYS --. Only such a command is exempt when a sending client reads what it
    prints: anything more can also put the value in a file or on stderr
    (env-get .. -- printenv K > /tmp/x, | tee /tmp/x, python3 -c '..stderr.write(..)')."""
    if isinstance(text, str):
        steps = _lone_steps(text.strip())
        if steps is None or len(steps) != 1:
            return False
        text = steps[0]
    step = text
    if step.stdin or step.bodies or step.strings or not set(step.redirects) <= _STDOUT_TARGETS \
            or any(mark in word for word in step.words for mark in _NESTED):
        return False
    words = step.words
    if words and _INTERPRETER.fullmatch(words[0].rsplit("/", 1)[-1]) and words[1:2] \
            and _is_env_get(words[1], state):
        words = words[1:]                               # python3 .../env-get is env-get
    if words and words[0].rsplit("/", 1)[-1] == "env-get" and _is_env_get(words[0], state):
        words = words[words.index("--") + 1:] if "--" in words else []
    program = words[0].rsplit("/", 1)[-1] if words else ""
    if program in _LONE_PRINTERS:
        return True
    if program not in SHELLS or words[1:2] != ["-c"] or len(words) < 3:
        return False                                    # bash -xc traces to stderr
    steps = _lone_steps(words[2])
    return steps is not None and all(_prints_alone(each, state) for each in steps)


def _lone_steps(script: str) -> list[_Step] | None:
    """The steps of `script` when only ; && || or a newline joins them and nothing in it
    nests a command, else None."""
    if not script or any(mark in script for mark in _NESTED):
        return None
    steps, exact = _command_steps(script)
    if not exact or not steps or steps[-1].after.strip(" \t") not in _LONE_SEPARATORS:
        return None
    return steps if all(step.before.strip(" \t") in _LONE_SEPARATORS for step in steps) \
        else None


def _sub_names(word: str, state: _State, cwd: str | None) -> list[str]:
    """The protected paths a substitution's output can name when that output is run as a
    command: among the words of the substitutions `word` carries, the heredocs and
    here-strings fed to them, the text they print, and the substitutions inside in turn."""
    found = []
    for key in _SUB_KEY.findall(word):
        if key not in state.subs:
            continue
        for step in _command_steps(_pull_substitutions(state.subs[key], state))[0]:
            text = [piece for body in step.bodies if body in state.bodies
                    for piece in _BODY_WORD.findall(state.bodies[body][1])]
            text += _BODY_WORD.findall(" ".join(step.strings + [
                _printed_text(step, state) or ""]))
            for each in step.words + step.stdin + text:
                found += _sub_names(each, state, cwd) if _SUB_MARK in each \
                    else [each] if token_protected(each, cwd) else []
    return found


def _load(state: _State, path: str, cwd: str) -> None:
    """Note the keys a sourced file sets; if unreadable, any later $VARIABLE counts."""
    state.loaded_from = state.loaded_from or path
    keys = _file_keys(path, cwd)
    if keys is None:
        state.sourced = True
    else:
        state.loaded |= keys


def _uses_loaded(texts: list[str], state: _State) -> bool:
    """True when a text expands a loaded name: $KEY, ${KEY}, ${KEY:0:9}, ${KEY#x}."""
    if state.sourced:
        return any("$" in text for text in texts)
    return any(re.search(rf"\$\{{?{re.escape(name)}\b", text)
               for text in texts for name in state.loaded)


_ENV_READ = re.compile(r"environ|getenv|\bENV\b|process\.env|\$_ENV|%ENV|Deno\.env")


def _prints_loaded(program: str, args: list[str], state: _State,
                   strings: list[str] = ()) -> bool:
    """True when this command shows a value loaded earlier in the same command: printed as
    an argument or a here-string, printenv NAME, or a -c/-e script that reads it and prints.
    Once env-get handed keys (state.handed, Monitor only), a script that reads the whole
    environment and prints shows them whatever names it spells (ruby -e 'p ENV.to_h')."""
    if not (state.loaded or state.sourced):
        return False
    if program in PRINTERS and _uses_loaded(args, state) \
            or strings and program not in SILENT_STDIN and _uses_loaded(list(strings), state):
        return True
    if program == "printenv":
        return any(arg in state.loaded or state.sourced and not arg.startswith("-")
                   for arg in args)
    if _INTERPRETER.fullmatch(program):
        for script in _option_values(args, _SCRIPT_OPTIONS):
            names = set(re.findall(r"\w+", script))
            if (names & state.loaded or state.sourced or state.handed) \
                    and _ENV_READ.search(script) and (
                    _SCRIPT_PRINTS.search(script) or "-p" in args or "--print" in args):
                return True
    return False


# An assignment the shell runs or expands later in this same shell: PROMPT_COMMAND at each
# prompt, a prompt string as it is shown (PS4 on every line `set -x` traces, so a
# non-interactive shell expands it too), and BASH_ENV or ENV, which a shell expands as it
# starts to find the file it sources. `PS4[0]=` and `+=` set the same value.
_LATER_ASSIGNMENT = re.compile(r"(PROMPT_COMMAND|PS[0124]|BASH_ENV|ENV)(?:\[[^\]]*\])?\+?=")


def _later_scripts(words: list[str], command: list[str]) -> list[str]:
    """The text this simple command hands to the shell to run later, read as a script: every
    operand of `trap` (its action runs at EXIT, DEBUG, ERR or a signal; a signal name, `-`
    or '' reads as nothing, so none is told apart), a PROMPT_COMMAND value, and for a prompt
    string the line that prints what it expands: its $(..) and `..` (quotes are plain text
    there, as in a heredoc body) and the variables it names."""
    found = command[1:] if command and command[0].rsplit("/", 1)[-1] == "trap" else []
    for word in words:
        assigned = _LATER_ASSIGNMENT.match(word)
        value = word[assigned.end():] if assigned else ""
        if assigned and assigned.group(1) == "PROMPT_COMMAND":
            found.append(value)
        elif assigned:
            shown = [value[a:b] for a, b, _ in substitution_spans(value, quoting=False)]
            shown += ["$" + name for name in re.findall(r"\$\{?([A-Za-z_]\w*)", value)]
            found += ["echo " + " ".join(shown)] if shown else []
    return found


def _later_verdict(words: list[str], command: list[str], cwd: str | None,
                   state: _State) -> str | None:
    """A deny reason for what this command leaves the shell to run later (_later_scripts),
    judged where the command runs and where the shell may be by then (not known). Text that
    cannot be read is refused: the shell reads it when it runs it, line by line."""
    for script in _later_scripts(words, command):
        try:
            text = _read(script, state)
        except Unreadable as odd:
            return UNREADABLE_MESSAGE.format(
                what=f"{odd.what} in what a trap or prompt variable runs", instead=odd.instead)
        for here in dict.fromkeys((cwd, None)):
            reason = _upper().judge(text, here, state, captured=state.captured)
            if reason:
                return reason
    return None


# A file the shell itself reads: bash sources BASH_ENV (sh, and zsh as sh, source ENV) as a
# non-interactive shell starts, HISTFILE is the file history loads and `history` prints,
# readline reads INPUTRC as its init file and reports the lines it cannot parse, and
# `history -r FILE` (-n, -a, -w), zsh `fc -R FILE` (-W, -A) or `bind -f FILE` reads a file.
_SHELL_FILE_ASSIGNMENT = re.compile(r"(?:BASH_ENV|ENV|HISTFILE|INPUTRC)(?:\[[^\]]*\])?\+?=")
_FILE_READING_BUILTINS = frozenset({"history", "fc", "bind"})
_SHELL_READS = ("print the contents of {path} (a .env-class file) into the transcript, "
                "through the shell, which reads it as a startup, history or key-binding file")
# Any program can read the file an environment variable names (python3 -i runs
# PYTHONSTARTUP, a dotenv loader its path variable, kubectl each KUBECONFIG entry), so an
# assignment of any name is a read where a program gets it: a prefix or runner operand
# (`env X=F cmd`), a declarer operand (`export X=F`), or a bare assignment the shell
# exports (_export_verdict). Only a .env-class value counts (token_in_class): a credential
# file named so (KUBECONFIG=~/.kube/config) is that program's own setting, as its operand
# form (--kubeconfig F) is.
_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*(?:\[[^\]]*\])?\+?=")
_NAME = re.compile(r"[A-Za-z_]\w*")
_VARIABLE_READS = ("print the contents of {path} (a .env-class file) into the transcript, "
                   "through a program that reads the file an environment variable names")
# make exports a command-line variable to every recipe's environment (and may include it).
_ASSIGNING_PROGRAMS = DECLARERS | {"make", "gmake", "bmake"}
# In state.exported: allexport is on, so the shell exports every name it assigns.
_ALL_NAMES = "*"
_EXPORT_OPTION = re.compile(r"-[A-Za-z]*x[A-Za-z]*")         # declare -x, typeset -gx
_ALLEXPORT_FLAG = re.compile(r"-[A-Za-z]*a[A-Za-z]*")        # set -a, set -ea, bash -ac
_VALUE_PARTS = re.compile(r"[\s:=]+")
_SHELLOPTS = "SHELLOPTS="                                     # bash reads it as it starts


def _values(assignments: list[str]) -> list[str]:
    """The value of each assignment word, and each part of it split at spaces, "=" and ":"
    as a value too: a list entry (`KUBECONFIG=a:F`) or option text a program acts on
    (`NODE_OPTIONS='-r F'`, `NODE_OPTIONS=--require=F`) names the file it loads. A part
    that opens with "-" is judged like any other."""
    values = [word[found.end():] for word in assignments
              for found in [_ASSIGNMENT.match(word)] if found]
    return [part for value in values
            for part in dict.fromkeys([value, *_VALUE_PARTS.split(value)]) if part]


def _is_bare(words: list[str], command: list[str]) -> bool:
    """True for assignments with no command word and no runner (`F=.env`, `A=1 B=2`)."""
    return not command and all(_ASSIGNMENT.match(word) for word in words)


def _assigned_values(words: list[str], command: list[str]) -> list[str]:
    """The values this simple command hands a program, of any name: each leading assignment
    (a prefix, an env or sudo operand) and each assignment operand of a declarer or make.
    A bare assignment is left to _export_verdict. An operand of any other program
    (`echo X=F`) is text, not an assignment."""
    if _is_bare(words, command):
        return []
    leading = words[:len(words) - len(command)]
    program = command[0].rsplit("/", 1)[-1] if command else ""
    return _values(leading + (command[1:] if program in _ASSIGNING_PROGRAMS else []))


def _option_name(word: str) -> str:
    """An option's name as zsh compares it: ALL_EXPORT, all-export and --allexport are
    allexport."""
    return word.lstrip("-+").lower().replace("_", "").replace("-", "")


def _turns_allexport_on(word: str) -> bool:
    """True for an option word that switches allexport on: a short cluster holding a (set -a,
    bash -ac, zsh setopt -a) or the option's own name (set -o allexport, zsh --allexport)."""
    return bool(_ALLEXPORT_FLAG.fullmatch(word)) or _option_name(word) == "allexport"


def _exports(command: list[str]) -> tuple[list[str], bool]:
    """(the names this command exports, whether it turns allexport on): export NAME, a
    declarer with -x (declare -x, typeset -x, local -x), set -a (any short cluster holding
    a) or set -o allexport, bash shopt -s -o allexport, zsh setopt allexport or -a, or
    unsetopt noallexport."""
    program = command[0].rsplit("/", 1)[-1] if command else ""
    args = command[1:]
    if program in DECLARERS and (program == "export" or any(
            _EXPORT_OPTION.fullmatch(word) for word in args)):
        names = [_NAME.match(word) for word in args if not word.startswith(("-", "+"))]
        return [found.group() for found in names if found], False
    if program == "set":
        options = args[:args.index("--")] if "--" in args else args
        return [], any(_turns_allexport_on(word) for word in options)
    if program == "shopt":                               # shopt -so allexport, shopt -s -o ..
        letters = "".join(word[1:] for word in args if word.startswith("-"))
        return [], "s" in letters and "o" in letters and any(
            _option_name(word) == "allexport" for word in args if not word.startswith("-"))
    if program == "setopt":
        return [], any(_turns_allexport_on(word) for word in args)
    if program == "unsetopt":
        return [], any(_option_name(word) == "noallexport" for word in args)
    return [], False


def _starts_allexport(words: list[str]) -> bool:
    """True when a SHELLOPTS assignment naming allexport stands in these words (a prefix, an
    env or declarer operand): bash, started with it in its environment, exports every name."""
    return any(word.startswith(_SHELLOPTS) and any(
        _option_name(part) == "allexport" for part in word[len(_SHELLOPTS):].split(":"))
        for word in words)


def _export_verdict(words: list[str], command: list[str], cwd: str | None,
                    state: _State) -> str | None:
    """A deny reason when a bare assignment of a protected path reaches a program: the
    shell exports the name (export or declare -x before or after it, allexport on before or
    after it) or the name is already in the environment the shell inherits. Until then the
    value stays in the shell (`F=.env; env-get "$F" KEY -- cmd`), held in state.held.
    Exports and held values are shared with every state forked from this one."""
    names, allexport = _exports(command)
    state.exported.update(names)
    if allexport or _starts_allexport(words):            # SHELLOPTS=allexport bash -c ..
        state.exported.add(_ALL_NAMES)
    if _is_bare(words, command):
        for word in words:
            for path in _values([word]):
                if token_protected(path, cwd):
                    state.held.setdefault(_NAME.match(word).group(), []).append(path)
    exported = [path for name, paths in state.held.items() for path in paths
                if name in state.exported or _ALL_NAMES in state.exported or name in os.environ]
    # allexport does not count for a loop's words: `set -a; for f in .env .env.local; do . "$f";
    # done` is how a project loads its files, and the program after it has no use for $f.
    exported += [word for name, listed in state.loop_words.items() for word in listed
                 if name in state.exported or name in os.environ]
    for path in exported:                               # a credential path is its program's setting
        if token_in_class(path, cwd):
            return _named_message(path, _VARIABLE_READS)
    return None


def _shell_file_verdict(words: list[str], command: list[str], cwd: str | None,
                        state: _State) -> str | None:
    """A deny reason when the shell itself would read a protected file: the value of a
    BASH_ENV, ENV, HISTFILE or INPUTRC assignment wherever it stands (a prefix, an env or
    declarer operand, a bare assignment), or an operand of history, fc or bind, with an
    option's attached value (`bind -fFILE`) read as one too. Then the value of an
    assignment of any other name a program gets (_assigned_values, _export_verdict)."""
    named = [word[found.end():] for word in words
             for found in [_SHELL_FILE_ASSIGNMENT.match(word)] if found]
    named += [value for runner, option, value in runner_prefix(words)[1]   # bash --rcfile F
              if runner in SHELLS and option in SHELL_FILE_OPTIONS and value]
    if command and command[0].rsplit("/", 1)[-1] in _FILE_READING_BUILTINS:
        named += command[1:]
        named += [word[2:] for word in command[1:] if word.startswith("-") and len(word) > 2]
    for path in named:
        if token_protected(path, cwd):
            return _named_message(path, _SHELL_READS)
    for path in _assigned_values(words, command):       # KUBECONFIG=~/.kube/config kubectl runs
        if token_in_class(path, cwd):
            return _named_message(path, _VARIABLE_READS)
    return _export_verdict(words, command, cwd, state)


# A name that holds a protected path reaches a reader by routes that spell no plain $F:
# a nameref (declare -n G=F), an indirect expansion (${!G}, zsh ${(P)G}), any expansion
# that modifies the name (${F:-x}, ${F#x}, ${F[0]}, ${F@Q}, zsh ${(j::)F}), or a copy into
# another name (printf -v G %s "$F", read G <<< "$F"). Unquoted, zsh's ${(P)G} reaches the
# reader split at its parenthesis (`${`, `P`, `G}`): a ${ left open is read as one too.
_INDIRECT_READS = ("print the contents of {path} (a .env-class file) into the transcript, "
                   "through a variable that reaches the file by another name")
_NAMEREF_PROGRAMS = frozenset({"declare", "typeset", "local", "nameref"})
_NAMEREF_OPTION = re.compile(r"-[A-Za-z]*n[A-Za-z]*")
_INDIRECT_EXPANSION = re.compile(r"\$\{(?:!|\([^)]*P|[^}]*$)")
_COPYING_SETTERS = frozenset({"read", "mapfile", "readarray"})
_COPY_OPTION = re.compile(r"-[A-Za-z]*v")               # printf -v G, -vG; zsh print -v G, -rv G
_ARRAY_OPTION = re.compile(r"[-+][A-Za-z]*A[A-Za-z]*")  # zsh and ksh set -A G words, set +A


def _copied_words(program: str, args: list[str], strings: list[str]) -> list[str]:
    """The words a builtin stores under another name: the operands of printf -v, zsh print
    -v and zsh or ksh set -A, or the here-strings of read, mapfile and readarray."""
    if program in ("printf", "print") and any(_COPY_OPTION.match(word) for word in args):
        return args
    if program == "set" and any(_ARRAY_OPTION.fullmatch(word) for word in args):
        return args
    return list(strings) if program in _COPYING_SETTERS else []


def _indirect_verdict(words: list[str], command: list[str], cwd: str | None,
                      state: _State, strings: list[str]) -> str | None:
    """A deny reason when a copying builtin stores a protected path under a name (print -v G
    F, set -A G F), or when some name holds one (a bare assignment in state.held, any
    assignment the script makes in state.path_names) and this command reaches it by another
    name: any nameref, any ${!G} or zsh ${(P)G}, a modified expansion of the name (zsh $~F,
    $=F, $^F, $F[1,-1] and a nested ${${F}} as well), or a copy that mentions it. None when
    no name holds one (declare -n G=H, F=1; cat "${F:-x}")."""
    program = command[0].rsplit("/", 1)[-1] if command else ""
    args = command[1:]
    copied = _copied_words(program, args, strings)
    for word in copied:
        if token_protected(word.strip(), cwd):
            return _named_message(word.strip(), _INDIRECT_READS)
    names = {**state.path_names, **{name: paths[0] for name, paths in state.held.items()}}
    if not names:
        return None
    first = next(iter(names.values()))
    if program in _NAMEREF_PROGRAMS and (program == "nameref" or any(
            _NAMEREF_OPTION.fullmatch(word) for word in args)):
        return _named_message(first, _INDIRECT_READS)
    alternatives = "|".join(re.escape(name) for name in sorted(names, key=len, reverse=True))
    modified = re.compile(r"\$\{((?:\([^)]*\)|[=~^]|\$\{?)*)(" + alternatives + r")(?!\w)(.?)")
    unbraced = re.compile(r"\$(?:[=~^]+(" + alternatives + r")(?!\w)|(" + alternatives + r")\[)")
    mentioned = re.compile(r"\$\{?(?:" + alternatives + r")(?!\w)")
    # The script's plain $F and ${F} arrive spelled as the path: $F[1,-1] as F[1,-1] and
    # ${${F}} as ${F}, with F the path itself.
    paths = "|".join(re.escape(path) for path in sorted(
        {*names.values(), *(path for held in state.held.values() for path in held)},
        key=len, reverse=True))
    spelled = re.compile(r"\$\{(?:" + paths + r")|(?:" + paths + r")\[")
    for word in words:
        found = spelled.search(word)
        if found:
            return _named_message(first, _INDIRECT_READS)
        if _INDIRECT_EXPANSION.search(word):
            return _named_message(first, _INDIRECT_READS)
        for found in modified.finditer(word):
            if found.group(1) or found.group(3) != "}":
                return _named_message(names[found.group(2)], _INDIRECT_READS)
        found = unbraced.search(word)
        if found:
            return _named_message(names[found.group(1) or found.group(2)], _INDIRECT_READS)
    for word in copied:
        if mentioned.search(word):
            return _named_message(first, _INDIRECT_READS)
    return None


def _inner_script(words: list[str], command: list[str]) -> str | None:
    """The script a runner prefix hands to a shell: `bash -c S`, `eval S`."""
    leading = words[:len(words) - len(command)]
    names = [word.rsplit("/", 1)[-1] for word in leading]
    if "eval" in names:                     # eval 'X=$(..)': its words, assignments included
        return " ".join(words[names.index("eval") + 1:])
    if command and any(runner in SHELLS and option == SHELL_SCRIPT
                       for runner, option, _ in runner_prefix(words)[1]):
        return command[0]
    return None


_SSH_VALUE_OPTIONS = frozenset({"-i", "-p", "-l", "-o", "-F", "-J", "-L", "-R", "-D", "-b", "-c",
                                "-E", "-e", "-m", "-O", "-Q", "-S", "-W", "-w", "-B", "-I"})


def _group_words(words: list[str]) -> list[str]:
    """The words of a simple command past what opens or closes a brace group or a function
    body: `{ cat .env; }`, `f() { cat .env; }` and `function f { cat .env; }` run cat."""
    if words[:1] == ["function"]:
        words = words[2:]
    while words[:1] in (["{"], ["}"]):
        words = words[1:]
    return words


def _trace_switch(command: list[str]) -> bool | None:
    """True when this command turns on the shell's trace or verbose mode (set -x, set -v,
    set -o xtrace, setopt verbose), which prints each line a later `source` runs; False when
    it turns them off; None when it does neither."""
    program = command[0].rsplit("/", 1)[-1] if command else ""
    args = [arg.casefold() for arg in command[1:]]
    if program == "setopt":
        return True if {"xtrace", "verbose"} & {arg.replace("_", "") for arg in args} else None
    if program != "set":
        return None
    switch = None
    for i, arg in enumerate(args):
        option = args[i + 1] if arg in ("-o", "+o") and i + 1 < len(args) else ""
        if re.fullmatch(r"[-+][a-z]*[xv][a-z]*", arg) or option in ("xtrace", "verbose"):
            switch = arg.startswith("-")
    return switch


_LOADED = ("Blocked: this would {what} a value the same command loaded from {path} (a .env-class "
           "file); " + SUGGESTION + ".")
_COMPUTED = ("print the contents of {path} (a name the shell computes that can be a .env-class "
             "file) into the transcript")


_CURL_VALUED, _WGET_VALUED = "oHduXAebcFTwxEKmrYyzCPQtUu", "OoaeitTwQPUlDXIRAB"
# A -w/--write-out format that prints the URL (%{url}, %{url.query}, %{urle.*}, %{json}) or
# the Referer sent, or reads its format from a file (@FILE).
_WRITES_URL = re.compile(r"%\{(?:url|urle|json|referer)|^@")


def _echoes_request(program: str, args: list[str], unscanned: bool = False) -> bool:
    """Whether an HTTP client prints the request it sends, headers included: curl -v,
    --verbose or --trace/--trace-ascii to stdout or stderr, wget -d/--debug, and httpie or xh
    -v/--verbose/--offline or a --print/-p selecting request parts (H or B). `unscanned`
    (Monitor, whose output no scan sees) adds what can show the request anywhere: curl
    --trace, --trace-ascii or --trace-config to any file, --libcurl, a -w format that prints
    the URL, a file:// target, any -K/--config file (it can turn on -v); wget -i (it prints
    each URL it fetches) or a URL that carries a value, unless -q; httpie or xh -pH, -P or
    --history-print or --debug, xh --curl or --curl-long; gh --verbose; and pbcopy, whose copy
    a later pbpaste prints. Bash keeps the narrow set: its output is scanned."""
    def short_value(arg: str, flag: str, valued: str, value: str) -> str | None:
        # -sSv holds -v; -ofilev does not (-o takes the rest of the word as its value).
        if not re.fullmatch(r"-[^-].*", arg):
            return None
        for at, char in enumerate(arg[1:], 2):
            if char == flag:
                return arg[at:] or value
            if char in valued:
                return None
        return None

    def flagged(arg: str, flag: str, valued: str) -> bool:
        return short_value(arg, flag, valued, "") is not None

    def option(arg: str, value: str, long: str, short: str, valued: str) -> str | None:
        # The value of --long V, --long=V, -s V or -sV (in a cluster), or None when absent.
        if arg == long:
            return value
        if arg.startswith(long + "="):
            return arg[len(long) + 1:]
        return short_value(arg, short, valued.replace(short, ""), value) if short else None

    if unscanned and program == "pbcopy":
        return True
    quiet = program == "wget" and any(
        arg == "--quiet" or flagged(arg, "q", _WGET_VALUED) for arg in args)
    for index, arg in enumerate(args):
        value = args[index + 1] if index + 1 < len(args) else ""
        if program == "curl":
            if arg == "--verbose" or flagged(arg, "v", _CURL_VALUED):
                return True
            if arg in ("--trace", "--trace-ascii") and value in ("-", "%"):
                return True
            if re.fullmatch(r"--trace(-ascii)?=[-%]", arg):
                return True
            if unscanned and (
                    re.fullmatch(r"--(?:trace(?:-ascii|-config)?|libcurl)(?:=.*)?", arg)
                    or option(arg, value, "--config", "K", _CURL_VALUED) is not None
                    or re.match(r"(?i)(?:--url=)?file:/", arg)
                    or _WRITES_URL.search(option(arg, value, "--write-out", "w", _CURL_VALUED)
                                          or "")):
                return True
        elif program == "wget":
            if arg == "--debug" or flagged(arg, "d", _WGET_VALUED):
                return True
            if unscanned and not quiet and (
                    option(arg, value, "--input-file", "i", _WGET_VALUED) is not None
                    or "://" in arg and ("$" in arg or _SUB_MARK in arg)):
                return True
        elif program in ("http", "https", "xh"):
            if arg in ("--verbose", "--offline") or flagged(arg, "v", "paoAs"):
                return True
            printed = (value if arg in ("--print", "-p") else
                       arg.split("=", 1)[1] if arg.startswith("--print=") else "")
            if unscanned:
                printed += "".join(option(arg, value, name, short, "paoAsP") or ""
                                   for name, short in (("--print", "p"),
                                                       ("--history-print", "P")))
                if arg == "--debug" or program == "xh" and arg in ("--curl", "--curl-long"):
                    return True
            if re.search(r"[HB]", printed):
                return True
        elif program == "gh" and unscanned and arg == "--verbose":
            return True
    return False


# Under Monitor a client's $(...) or <(...) is judged as under Bash only in the value of one
# of its send options: anywhere else the client can print it back (a URL or proxy it cannot
# reach, a --resolve entry, a --stderr file name). Per client: the subcommand it needs, the
# short letters that take a value, the long options known to take none (any other can take
# the next word as its value: curl --resolve -H ..), and each send option with a pattern its
# value must match from the start, a $(...) in it written as \0: -d @FILE is a name curl
# prints when it cannot read it, -u with no password prompts with the user name, a header
# with no name is echoed. A <(...) needs no pattern: the client opens it only to send it.
_ANY, _NOT_A_FILE, _NAMED = "", r"(?!@)", r"[^:\s\0]+:"
_CURL_SENDS = {"-H": _NOT_A_FILE, "--header": _NOT_A_FILE, "-d": _NOT_A_FILE,
               "--data": _NOT_A_FILE, "--data-binary": _NOT_A_FILE, "--json": _NOT_A_FILE,
               "--data-raw": _ANY, "--data-urlencode": r"(?![^=]*[@\0])", "-u": r"[^:]*:",
               "--user": r"[^:]*:", "-F": r"[^=\0]*=(?![@<])", "--form": r"[^=\0]*=(?![@<])",
               "--form-string": _ANY, "--oauth2-bearer": _ANY}
_GH_SENDS = {"-H": _NAMED, "--header": _NAMED, "-f": r"[^=\0]+=", "--raw-field": r"[^=\0]+=",
             "-F": r"[^=\0]+=(?!@)", "--field": r"[^=\0]+=(?!@)", "--input": r"(?!)"}
# curl's -D (a file name) and -h (a help category) take a value too: `-D -H ..` and `-DH ..`
# hold no -H. They join here only, so the echo checks, Bash's among them, read as before.
_SENDERS = {
    "curl": ("", _CURL_VALUED + "Dh", frozenset({
        "--silent", "--show-error", "--fail", "--fail-with-body", "--fail-early", "--location",
        "--location-trusted", "--compressed", "--insecure", "--include", "--globoff", "--get",
        "--head", "--http1.0", "--http1.1", "--http2", "--http2-prior-knowledge", "--http3",
        "--no-progress-meter", "--progress-bar", "--no-buffer", "--no-keepalive", "--raw",
        "--remote-name", "--remote-name-all", "--remote-header-name", "--create-dirs",
        "--path-as-is", "--ipv4", "--ipv6", "--ssl-reqd", "--tlsv1.2", "--tlsv1.3",
        "--anyauth", "--basic", "--digest", "--negotiate", "--ntlm", "--proxytunnel",
        "--netrc", "--netrc-optional", "--tcp-nodelay", "--disable", "--parallel",
        "--retry-connrefused", "--retry-all-errors", "--show-headers", "--styled-output"}),
        _CURL_SENDS),
    "wget": ("", _WGET_VALUED, frozenset({
        "--quiet", "--no-verbose", "--server-response", "--spider", "--no-check-certificate",
        "--content-on-error", "--no-cache", "--continue", "--timestamping", "--no-clobber",
        "--inet4-only", "--inet6-only", "--https-only", "--auth-no-challenge", "--no-hsts",
        "--show-progress", "--no-dns-cache", "--ignore-length", "--save-headers",
        "--content-disposition", "--no-proxy", "--keep-session-cookies", "--no-cookies"}),
        {"--header": _NAMED, "--post-data": _ANY, "--body-data": _ANY, "--user": _ANY,
         "--password": _ANY}),
    "gh": ("api", "FHXfpqt", frozenset({"--include", "--paginate", "--silent", "--slurp"}),
           _GH_SENDS),
    "glab": ("api", "FHXf", frozenset({"--include", "--paginate", "--silent"}), _GH_SENDS),
}
# httpie and xh: a request item after METHOD and URL, Name:value or name=value with the name
# typed out; never == (part of the URL), := (invalid JSON is echoed) or an @ file name.
_ITEM_CLIENTS = frozenset({"http", "https", "xh"})
_ITEM_VALUED = "paoAsP"
_ITEM_FLAGS = frozenset({
    "--json", "--form", "--multipart", "--ignore-stdin", "--follow", "--check-status",
    "--quiet", "--headers", "--body", "--download", "--continue", "--stream", "--all",
    "--path-as-is", "--chunked", "--compress", "--https", "--ignore-netrc", "--native-tls"})
_ITEM_SENT = re.compile(r"(?:[^:=@\\\s\0]|\\.)+(?::(?![=@])|=(?![=@]))")
_CLUSTER = re.compile(r"-[^-].*")


def _sent_values(program: str, args: list[str], fed: bool = False) -> set[int]:
    """The indices of the words of `args` that the client `program` sends as the value of
    one of its send options (_SENDERS), or, for httpie and xh, as a request item. `fed`: the
    word holds a <(...) path, which no pattern needs to pass. Other clients send none."""
    if program in _ITEM_CLIENTS:
        return {at for at in _request_items(args)
                if fed or _ITEM_SENT.match(_SUB_KEY.sub("\0", args[at]))}
    if program not in _SENDERS:
        return set()
    needs, valued, flags, sends = _SENDERS[program]
    start = 1 if needs else 0
    if needs and args[:1] != [needs]:
        return set()
    end = args.index("--") if "--" in args else len(args)
    sent = set()
    for index in range(start, end):
        found = _send_option(args, index, valued, sends, equals=program != "curl")
        if found is None or index > start and not _ends_option(args[index - 1], valued, flags):
            continue
        option, at, value = found
        if at < end and (fed or re.match(sends[option], _SUB_KEY.sub("\0", value))):
            sent.add(at)
    return sent


def _send_option(args: list[str], index: int, valued: str, sends: dict,
                 equals: bool = True) -> tuple[str, int, str] | None:
    """(send option, index of the word holding its value, the value) when args[index] is one
    of `sends`: --header V, --header=V, -H V, -HV or a cluster ending in one (-sSH V).
    `equals` False: the client has no --name=value form (curl names that word, value and
    all, as an unknown option), so such a word is none."""
    arg, following = args[index], args[index + 1] if index + 1 < len(args) else ""
    if arg.startswith("--"):
        name, glued, value = arg.partition("=")
        if name not in sends or glued and not equals:
            return None
        return (name, index, value) if glued else (name, index + 1, following)
    if not _CLUSTER.fullmatch(arg):
        return None
    for at, char in enumerate(arg[1:], 2):
        if "-" + char in sends:
            return ("-" + char, index, arg[at:]) if arg[at:] else ("-" + char, index + 1,
                                                                    following)
        if char in valued:
            return None
    return None


def _ends_option(word: str, valued: str, flags: frozenset) -> bool:
    """False when `word` can take the next word as its value: a long option not known to
    take none, or a cluster ending in a letter that takes one (-o in `-o -H ..`)."""
    if word.startswith("--"):
        return "=" in word or word in flags
    if _CLUSTER.fullmatch(word):
        for at, char in enumerate(word[1:], 2):
            if char in valued:
                return bool(word[at:])
    return True


def _request_items(args: list[str]) -> list[int]:
    """The indices of httpie's or xh's request items: the words that are no option or
    option value, past the URL and a METHOD before it. A long option not known to take no
    value is taken to take the next word, so the URL is never read as an item."""
    found, index = [], 0
    while index < len(args):
        arg = args[index]
        if arg == "--":
            found += range(index + 1, len(args))
            break
        index += 1
        if arg.startswith("--"):
            index += 0 if "=" in arg or arg in _ITEM_FLAGS else 1
        elif _CLUSTER.fullmatch(arg):
            letters = arg[1:]
            cut = next((at for at, char in enumerate(letters) if char in _ITEM_VALUED), None)
            index += 1 if cut == len(letters) - 1 else 0
        else:
            found.append(index - 1)
    skip = 2 if found and re.fullmatch(r"[A-Za-z]+", args[found[0]]) else 1
    return found[skip:]


# Runner words that print the command line they run, its expanded arguments with it:
# env -v or --debug, xargs -t, --verbose, -p or --interactive (letters, long options, and
# the letters that take a value).
_SHOWS_COMMAND = {"env": ("v", ("--debug",), "uCPLUS"),
                  "xargs": ("tp", ("--verbose", "--interactive"), "adEIJLnPsRS")}


def _shows_command(leading: list[str]) -> bool:
    """True when a runner word in `leading` (the words before the program) prints the
    command it runs: env -v, xargs -t and the like (_SHOWS_COMMAND)."""
    runner = ""
    for word in leading:
        if word in PREFIX_WORDS:
            runner = word
            continue
        letters, longs, valued = _SHOWS_COMMAND.get(runner, ("", (), ""))
        if word.split("=", 1)[0] in longs:
            return True
        for char in word[1:] if _CLUSTER.fullmatch(word) else "":
            if char in letters:
                return True
            if char in valued:
                break
    return False


def _sent_keys(program: str, args: list[str], leading: list[str], state: _State) -> set[str]:
    """Under Monitor, the keys of the substitutions a client sends without showing them: in
    the value of a send option (_sent_values) and inside quotes wherever the key stood
    (_note_quoting: unquoted, its output splits into words that can become a URL), unless
    the client prints its request, a trace switch stands anywhere in the command
    (_traces_anywhere) or a runner before the client prints it (_shows_command)."""
    if not state.unscanned or program not in EGRESS_PROGRAMS or state.traced \
            or state.traces or _shows_command(leading) \
            or _echoes_request(program, args, unscanned=True):
        return set()
    return {key for at in _sent_values(program, args) for key in _SUB_KEY.findall(args[at])
            if key in state.quoted and key not in state.bare}


def _note_quoting(text: str, state: _State) -> None:
    """Note each substitution key in `text`, a command the judge splits into words, as
    standing inside quotes (state.quoted) or outside them (state.bare), as
    shell.words.quoted_matches reads it. A key it never meets counts as bare."""
    for key, inside in quoted_matches(text, _SUB_KEY):
        (state.quoted if inside else state.bare).add(key)


# A trace switch anywhere in a Monitor command turns the send pass off for all of it: set -x
# or -o xtrace in a function body or a loop, after the client as well as before it, a shell
# given -x, -v or -o xtrace, SHELLOPTS naming xtrace or verbose, setopt, a DEBUG trap. The
# text is read with quotes and backslashes taken out (trap 'set -x' DEBUG, "bash" -x).
_TRACE_OPTIONS = re.compile(
    r"(?:^|(?<=[\s;&|(){}`=]))(?:[^\s;&|(){}`]*/)?(?:set|" + "|".join(sorted(SHELLS))
    + r")((?:[ \t]+[-+][^\s;&|(){}`]*)+)")
_TRACE_WORDS = re.compile(r"(?i)\bx_?trace\b|(?<![\w-])[-+][a-z]*o[ \t]*verbose\b"
                          r"|\bSHELLOPTS=\S*\bverbose\b|\bsetopt\b[^;&|\n]*\bverbose\b")
_TRACE_TRAP = (re.compile(r"\btrap\b"), re.compile(r"(?i)\bdebug\b"))


def _traces_anywhere(command: str) -> bool:
    """True when a trace switch stands anywhere in `command` (_TRACE_OPTIONS, _TRACE_WORDS,
    a trap and DEBUG), read with its quotes and backslashes taken out. Over-reading only
    refuses more under Monitor; Bash never asks."""
    text = without_quotes(command)
    if _TRACE_WORDS.search(text) or all(part.search(text) for part in _TRACE_TRAP):
        return True
    return any(re.fullmatch(r"-[a-zA-Z]*[xv][a-zA-Z]*|--verbose", option)
               for found in _TRACE_OPTIONS.finditer(text) for option in found.group(1).split())


def _glued_unknown(word: str, cwd: str | None) -> str | None:
    """The word with each part the shell computes (a substitution, $NAME, ${NAME}) as `*`,
    when such a part is glued to written text in the last path component and the result can
    be a protected name (`$(echo .en)v`, `${f}v`, `"$x.env"`); a computed part alone or in a
    directory (`"$f"`, `"$(pwd)/a.txt"`) is not judged here."""
    marked = re.sub(r"\$\{\w+\}|\$\w+|" + _SUB_MARK + r"\d+__", "\0", word)
    base = marked.rsplit("/", 1)[-1]
    if "\0" not in base or not base.replace("\0", ""):
        return None
    shown = marked.replace("\0", "*")
    return shown if token_protected(shown.rsplit("/", 1)[-1], None) else None


# Interpreter options whose value is a file loaded as code before the script (node -r F,
# --require F, --import F, --loader F, bun --preload F, ruby -r F).
_PRELOAD_OPTIONS = ("-r", "--require", "--import", "--loader", "--experimental-loader",
                    "--preload")
_AWK = frozenset({"awk", "gawk", "mawk", "nawk"})
# The only awk options read past on the way to the program text; any other option (-f, -e,
# --source, an unknown one) leaves every word judged as a file operand.
_AWK_VALUE_OPTIONS = frozenset({"-F", "-v", "--field-separator", "--assign"})
_AWK_GLUED_OPTION = re.compile(r"-[Fv].+|--(?:field-separator|assign)=.*")


def _awk_program_word(program: str, args: list[str]) -> int | None:
    """The index in `args` of awk's program text (its first operand: `{print $6,$7}` is code
    whose `$6` is an awk field, not a file name the shell computes), or None when the
    program comes from elsewhere or an option is not one this reads past. Every later
    operand is a file and is judged as one."""
    if program not in _AWK:
        return None
    i = 0
    while i < len(args):
        word = args[i]
        if word in _AWK_VALUE_OPTIONS:
            i += 2
        elif _AWK_GLUED_OPTION.fullmatch(word):
            i += 1
        elif word == "--":
            return i + 1 if i + 1 < len(args) else None
        elif word.startswith("-") and word != "-":
            return None
        else:
            return i
    return None


def command_verdict(words: list[str], stdin: list[str], cwd: str | None,
                    state: _State, strings: list[str] = ()) -> str | None:
    """A deny reason for one simple command, or None. Inside a substitution whose output a
    variable captures (state.captured) a read prints nothing, so only egress is judged.
    `strings` are the command's here-strings. Words `env -S` splits are judged as the one value
    typed and as the words env makes of it."""
    typed = _typed_words_verdict(words, stdin, cwd, state, strings)
    if typed and not isinstance(typed, Notice):
        return typed
    split_words = with_env_split_strings_as_words(words)
    if split_words == words:
        return typed
    traced = state.traced
    split = _typed_words_verdict(split_words, stdin, cwd, state, strings)
    state.traced = state.traced or traced
    return split or typed


def _typed_words_verdict(words: list[str], stdin: list[str], cwd: str | None,
                         state: _State, strings: list[str]) -> str | None:
    if dumps_environment(words):
        return DUMP_MESSAGE
    words = _group_words(words)
    command = strip_prefix(words)
    leading = words[:len(words) - len(command)]
    unsure = [value for runner, option, value in runner_prefix(words)[1]
              if runner in SHELLS and option == SHELL_UNSURE]
    if unsure:                                          # bash --foo -c ..: where is the script?
        return UNREADABLE_MESSAGE.format(
            what="a shell start whose -c script cannot be located for certain (" + unsure[0]
            + ")", instead="give the shell -c and its script before any other option")
    for word in words:                                  # X=$(cat .env): X now holds values
        name = word.split("=", 1)[0]
        if "=" in word and name.isidentifier() and _SUB_MARK in word:
            # X=$(grep -rn K .): a capture refused when printed holds what it would print.
            found = _sub_paths([word], state, cwd)
            if found or _sub_reads([word], state, cwd):
                state.loaded.add(name)
                state.loaded_from = state.loaded_from or (found or ["a .env-class file"])[0]
        elif "=" in word and name.isidentifier() and _uses_loaded([word.split("=", 1)[1]], state):
            state.loaded.add(name)                      # Y=$X: a copy of a loaded value
    later = _later_verdict(words, command, cwd, state)  # trap 'cat .env' EXIT, PS4='$(..)'
    if later:
        return later
    indirect = _indirect_verdict(words, command, cwd, state, strings)  # ${F:-x}, ${!G}
    if indirect:
        return indirect
    shell_file =_shell_file_verdict(words, command, cwd, state)  # BASH_ENV=.env bash -c ..
    if shell_file:
        return shell_file
    switch = _trace_switch(command)
    if switch is not None:
        state.traced = switch
        return None
    script = _inner_script(words, command)
    if script is not None:
        # bash -x -c '...': the inner shell traces what it runs.
        state.traced = state.traced or any(
            re.fullmatch(r"-[a-z]*[xv][a-z]*", word) for word in leading)
        if any(_turns_allexport_on(word) for word in leading):   # bash -ac, zsh --allexport
            state.exported.add(_ALL_NAMES)
        return _upper().judge(_read(script, state), cwd, state, captured=state.captured)
    program = command[0].rsplit("/", 1)[-1] if command else ""
    args = command[1:]
    if command and _SUB_MARK in command[0]:
        # The output of a substitution is the program: it can be any reader, whether or
        # not its own output is captured, so a protected name among its words is a read.
        named = [w for w in args if token_protected(w, cwd)] + _sub_names(command[0], state, cwd)
        if named:
            return _named_message(named[0])
        if _sub_reads(command[:1], state, cwd):        # $(grep -rn K .): the output runs, and
            return _named_message("a .env-class file")  # "command not found" prints it on stderr
        spelled = _sub_program(command[0], state)       # $(echo grep) -rn K . is grep;
        if not state.captured and (spelled is None or spelled in GREP_PROGRAMS | RG_PROGRAMS):
            reason = _recurse_verdict(spelled or "grep", args, cwd)   # unspelled: read as grep
            if reason:
                return reason
    if _INTERPRETER.fullmatch(program) and args and _is_env_get(args[0], state):
        program, args = "env-get", args[1:]            # python3 .../env-get is env-get
    elif program == "env-get" and not _is_env_get(command[0], state):
        program = "./env-get"                           # a file of that name: any program
    if program == "env-get":
        if "--" not in args:
            return None
        if state.unscanned and args.index("--") == 2:
            _hand_keys(args[0], args[1], state)
        return command_verdict(args[args.index("--") + 1:], [], cwd, state)
    if program == "ssh":
        sent = [path for path in stdin if token_protected(path, cwd)]
        if sent:                                        # ssh host 'cat > x' < .env
            return _named_message(sent[0], _SENDS)
        remote = _positionals(args, _SSH_VALUE_OPTIONS)[1:]
        return _upper().judge(_read(" ".join(remote), state), cwd, state) if remote else None
    if program == "export" and _sub_paths(args, state, cwd):
        for path in _sub_paths(args, state, cwd):       # export $(grep -v '^#' .env | xargs)
            _load(state, path, cwd)
        return None
    if not state.captured and _prints_loaded(program, args, state, strings):
        return _LOADED.format(what="print", path=state.loaded_from or "a .env-class file")
    # curl -H "Auth: $KEY" https://api sends the value where it belongs and passes (the
    # design rule); a client that echoes its own request (curl -v) prints it. Unscanned
    # (Monitor), so does one that shows it anywhere (curl --trace-ascii FILE, --libcurl).
    if program in EGRESS_PROGRAMS and _echoes_request(program, args, state.unscanned) \
            and _uses_loaded(args + list(strings), state):
        return _LOADED.format(what="print (the client echoes its request)",
                              path=state.loaded_from or "a .env-class file")
    reader = program in READERS | OPERAND_READERS | GREP_PROGRAMS | RG_PROGRAMS \
        or program.startswith("$") or _SUB_MARK in program or program == "./env-get"
    # ls "$(cat .env)": a value handed to any program as an argument or a here-string can
    # come back in its output or its error text. An assignment (X=$(cat .env)) is a load.
    assigns = program in ("local", "declare", "typeset", "readonly")
    carried = [word for word in args + list(strings) if _SUB_MARK in word
               and not (assigns and "=" in word and word.split("=", 1)[0].isidentifier())]
    # A client sends what a substitution in a send option's value prints where it belongs
    # (curl -H "..$(env-get ..)"), so there a lone printer's env-get value is judged as
    # under Bash, unless the client, the shell's trace or a runner shows the request. Bash
    # judges every substitution with the flag off already.
    sent = _sent_keys(program, args, leading, state)
    if program not in SILENT_STDIN and carried and (
            program in EGRESS_PROGRAMS or not state.captured) and _sub_reads(
            carried, state, cwd, sent):
        found = _sub_paths(carried, state, cwd)
        return _named_message(found[0] if found else "a .env-class file")
    if reader and not state.captured and _sub_paths(args, state, cwd, shown=True):
        return _named_message(_sub_paths(args, state, cwd, shown=True)[0])   # cat $(ls .env)
    if program in ("read", "mapfile", "readarray") and (
            _sub_paths(list(strings), state, cwd) or _sub_reads(list(strings), state, cwd)):
        state.loaded.update(arg for arg in args if not arg.startswith("-"))   # read X <<<"$(..)"
        state.loaded_from = state.loaded_from or "a .env-class file"
    reading = [path for path in stdin if token_protected(path, cwd)]
    if reading:
        if program in ("read", "mapfile", "readarray"):
            state.loaded.update(arg for arg in args if not arg.startswith("-"))
            state.loaded_from = state.loaded_from or reading[0]
        elif program == "done":
            state.loop_read = True                      # while read ...; done < .env
            state.loaded_from = state.loaded_from or reading[0]
        elif program in EGRESS_PROGRAMS:
            return _named_message(reading[0], _SENDS)
        elif not state.captured and program not in SILENT_STDIN and not (
                program in GREP_PROGRAMS | RG_PROGRAMS and _names_only_search(args)
                or program == "cut" and _cut_lists_names_only(args, cwd)):
            # A protected stdin reaches the transcript through any program that may print
            # it (tee, tr, a group, a script), not only through READERS.
            return _named_message(reading[0])
    if _INTERPRETER.fullmatch(program) and not state.captured:
        for script in _option_values(args, _SCRIPT_OPTIONS):
            named = _script_prints_file(script, cwd, prints="-p" in args or "--print" in args)
            if named:
                return _named_message(named)
    if "xargs" in {word.rsplit("/", 1)[-1] for word in leading} and not state.captured:
        # xargs -a .env / --arg-file=.env: the file's lines become the command's arguments.
        named = [word for word in leading if token_protected(word, cwd)]
        if named:
            return _named_message(named[0])
    skip = _search_skip(program, args) if program in GREP_PROGRAMS | RG_PROGRAMS else set()
    named = [w for w in command if w not in skip and token_protected(w, cwd)]
    if not named:
        if program in GREP_PROGRAMS | RG_PROGRAMS | {"git"} and not state.captured \
                and not _names_only_search(args):
            # git -C DIR grep searches from DIR, wherever the shell is.
            return _recurse_verdict(program, args,
                                    _git_split(args, cwd)[2] if program == "git" else cwd)
        if reader and not state.captured and not (
                program in GREP_PROGRAMS | RG_PROGRAMS and _names_only_search(args)):
            code = _awk_program_word(program, args)
            guessed = [shown for i, w in enumerate(args) if w not in skip and i != code
                       for shown in [_glued_unknown(w, cwd)] if shown]
            if guessed:
                return _named_message(guessed[0], _COMPUTED)
        return None
    if program in LOADERS:
        _load(state, named[0], cwd)                     # source .env: loads, prints nothing
        if state.traced and not state.captured:
            return _named_message(named[0], "print the lines of {path} (a .env-class file) "
                                            "through the shell's trace (set -x or -v)")
        return None
    if program in EGRESS_PROGRAMS:
        sent = _sent_words(program, args, cwd)
        return _named_message(sent[0], _SENDS) if sent else None
    if program == "git":
        if _git_verdict(args):
            return None
        sub = (_positionals(args, _GIT_VALUE_OPTIONS) or [""])[0]
        if sub in ("add", "stage"):
            return _named_message(named[0], "stage {path} (a .env-class file), one commit and "
                                            "one push from leaving the machine")
        return _named_message(named[0])
    if program in ("cp", "mv", "ln", "install"):
        # A copy or link of a protected SOURCE under an unprotected name is the next
        # command's plain read. A protected destination is a write into the file.
        paths = [arg for arg in args if not arg.startswith("-")]
        every_source = len(paths) < 2 or any(
            arg.startswith("--target-directory") or
            arg.startswith("-") and not arg.startswith("--") and "t" in arg for arg in args)
        sources = paths if every_source else paths[:-1]
        leaked = [path for path in sources if token_protected(path, cwd)]
        # GNU -b, --backup, -S, --suffix: the file written over is kept under another name.
        if not every_source and token_protected(paths[-1], cwd) and any(
                arg.startswith(("--backup", "--suffix")) or arg.startswith("-")
                and not arg.startswith("--") and set(arg[1:]) & set("bS") for arg in args):
            leaked = [paths[-1]]
        elif not leaked or not every_source and token_protected(paths[-1], cwd):
            return None
        return _named_message(leaked[0], "copy {path} (a .env-class file) to a name this guard "
                                         "does not protect")
    if state.captured:
        return None
    if program == "cut":
        allowed = _cut_lists_names_only(args, cwd)
    elif program == "find":
        allowed = not any(arg in FIND_ACTIONS for arg in args)
    elif program in GREP_PROGRAMS | RG_PROGRAMS:
        allowed = _names_only_search(args)
    elif program in ("perl", "ruby"):
        allowed = not any(word.startswith("-") and not word.startswith("--")
                          and set(word[1:]) & set("np") for word in args)   # perl -ne prints
    elif _INTERPRETER.fullmatch(program):
        # python3 -m base64 .env, -m json.tool: a module run on the file prints it. node -r
        # .env (--require, --import): the file is loaded as code, and its error quotes it.
        allowed = not any(word.startswith("-m") for word in args) and not any(
            token_protected(value, cwd) for value in _option_values(args, _PRELOAD_OPTIONS))
    else:
        allowed = not (reader or program == named[0].rsplit("/", 1)[-1])
    return None if allowed else _named_message(named[0])


def _hand_keys(path: str, keys: str, state: _State) -> None:
    """`env-get FILE KEY[,KEY..] -- cmd` whose output no scan sees (state.unscanned): the
    keys count as loaded from FILE, so printenv KEY, echo $KEY or curl -v -H "..$KEY" in cmd
    is refused and ${#KEY} or a plain send passes. As after `source`, they stay loaded for
    the rest of the command, so a heredoc or here-string fed to cmd is read with them; a
    later `echo $KEY` of the shell's own KEY is refused too (Monitor only, and rare). Unlike
    a sourced key, a handed one also reaches the substitutions judged inside (_sub_verdict),
    except one a sending client carries. A key the guard cannot read ("$KN", $(..)) can be
    any name, so it counts as an unread source (any $VARIABLE); handed keeps the word, so a
    fork handed the keys again reads them the same way."""
    named = {key.strip() for key in keys.split(",") if key.strip()}
    unread = {key for key in named   # a pulled $(..) is a word that looks like a name
              if _SUB_MARK in key or not re.fullmatch(r"[A-Za-z_]\w*", key)}
    state.handed |= named
    state.loaded |= named - unread
    state.sourced = state.sourced or bool(unread)
    state.loaded_from = state.loaded_from or path


def _program(words: list[str]) -> str:
    command = strip_prefix(_group_words(words))
    return command[0].rsplit("/", 1)[-1] if command else ""


# Programs that can run a command, or open a file, that their stdin names: awk (system($0),
# getline < $0), sed (GNU `e`, -f -), yq (load(.path)), ack (-x: the files to search),
# sdiff (-o: its `e` command starts an editor that reads the rest).
_STDIN_ACTORS = frozenset({"awk", "gawk", "mawk", "nawk", "sed", "gsed", "yq", "ack", "ack-grep",
                           "sdiff"})
# A pager can be told to pass its input through a command first (LESSOPEN='|-CMD').
_PAGERS = frozenset({"less", "more", "most", "bat", "batcat"})
# Programs for which a heredoc is only data: they print it, count it or pass it on, and
# nothing on their stdin can make them run a command or open a file. A body fed to any
# other program may be a script to it (tcsh, make -f -, psql \!).
_DATA_CONSUMERS = (_STDIN_PRINTERS | GREP_PROGRAMS | RG_PROGRAMS | {"wc", "tr", "cut"}) \
    - _STDIN_ACTORS - _PAGERS
# git, gh and glab run whatever an alias names (git -c alias.x='!sh' x), and many of their
# own commands take paths on stdin. These take a message, a body or a value there and
# nothing else; none can be an alias, which may not shadow a built-in command.
_TEXT_COMMANDS = {
    "git": frozenset({"commit", "tag", "notes", "stripspace", "interpret-trailers"}),
    "gh": frozenset({"pr", "issue", "release", "api", "gist", "secret", "variable", "auth",
                     "repo", "label", "run", "workflow"}),
    "glab": frozenset({"mr", "issue", "release", "api", "snippet", "variable", "auth", "repo",
                       "label"}),
}
# Options that make an otherwise plain reader take file names from its stdin, or hand what
# it read to a program. GNU tools and git take any unambiguous start of a long option.
_NAMES_FROM_STDIN = ("--files0-from", "--files-from", "--compress-program")
_GIT_NAMES_FROM_STDIN = ("--pathspec-from-file", "--stdin-paths")
_BODY_WORD = re.compile(r"""[^\s'"`;|&()<>{},=]+""")
_BODY_WORDS_READ = 4000
# What a heredoc feeds when its operator follows a compound command or stands alone.
_COMPOUND_END = frozenset({"", "done", "fi", "esac", "}"})
_STDIN_AS_FILE = ("/dev/stdin", "/dev/fd/0", "/proc/self/fd/0")


def _reads_script_from_stdin(words: list[str]) -> bool:
    """jq -f /dev/stdin, sed -f -: a reader told to take its program from stdin."""
    return any(os.path.normpath(word).endswith(_STDIN_AS_FILE) or word == "-f-"
               or word == "-" and words[i - 1:i] == ["-f"] for i, word in enumerate(words))


def _script_on_stdin(args: list[str]) -> bool:
    """True when an interpreter with these arguments takes the heredoc as its script
    (python3 <<EOF, node - <<EOF): no code option and no script file before it. With
    either, the body is input to code this guard has not read."""
    for word in args:
        if not word.startswith("-") or word == "-":
            return word == "-"
        if code_option(word):
            return False
    return True


def _stdin_role(words: list[str]) -> str:
    """What the program of one pipeline step can do with a heredoc it is fed:
      data    nothing but print, count or pass it on (_DATA_CONSUMERS, _TEXT_COMMANDS)
      script  an interpreter that runs it as its script
      acts    it can run a command or open a file the body names (_STDIN_ACTORS, an
              interpreter running other code, a reader given its program or its file
              names on stdin, an alias of git, gh or glab)
      other   a program this guard does not know."""
    command = strip_prefix(words[1:] if words[:1] == ["{"] else words)
    program, args = (command[0].rsplit("/", 1)[-1], command[1:]) if command else ("", [])
    if _INTERPRETER.fullmatch(program):
        return "script" if _script_on_stdin(args) else "acts"
    options = _GIT_NAMES_FROM_STDIN if program in _TEXT_COMMANDS else _NAMES_FROM_STDIN
    names = [word.split("=", 1)[0] for word in args if word.startswith("--")]
    if program in _STDIN_ACTORS or _reads_script_from_stdin(args) \
            or any(len(name) > 2 and option.startswith(name)
                   for name in names for option in options):
        return "acts"
    if program in _TEXT_COMMANDS:
        sub = _positionals(args, _GIT_VALUE_OPTIONS if program == "git" else frozenset())
        return "data" if sub[:1] and sub[0] in _TEXT_COMMANDS[program] else "acts"
    if program in _DATA_CONSUMERS:
        return "data"
    # stdbuf -o0 awk ..: a runner strip_prefix does not know still runs the program it names.
    names = {word.rsplit("/", 1)[-1] for word in args}
    return "acts" if names & _STDIN_ACTORS or any(map(_INTERPRETER.fullmatch, names)) else "other"


def _inline_code(words: list[str]) -> bool:
    """True when the step is an interpreter given its code on the command line, by any code
    option, clustered or not (`perl -lne`, `python3 -Ic`): shell.inline_code's rule."""
    return runs_inline_code(strip_prefix(words[1:] if words[:1] == ["{"] else words))


def _json_actor(words: list[str]) -> bool:
    """True when the step can act on a JSON literal it is fed: an interpreter given inline
    code, or any step whose role is `acts` but an interpreter running a script file (the
    declared inert row `| python3 tool.py`). A runner this guard does not strip (stdbuf awk)
    reads as `acts` with a program that is not an interpreter, so it counts."""
    if _inline_code(words):
        return True
    return _stdin_role(words) == "acts" and not _INTERPRETER.fullmatch(_program(words))


def _body_names(body: str, places: tuple) -> str | None:
    """The deny reason for a body that names a protected file to a program that can open
    what its input names (sed -f - with `r FILE`, awk reading `getline < $0`)."""
    words = list(dict.fromkeys(_BODY_WORD.findall(body)))
    if len(words) > _BODY_WORDS_READ:
        return UNREADABLE_MESSAGE.format(
            what=f"a heredoc of more than {_BODY_WORDS_READ} different words fed to a program "
                 "that can open the files its input names",
            instead="write the text to a file and pass the file")
    for word in words:
        if any(token_protected(word, here) for here in places):
            return _named_message(word)
    return None


def _body_as_script(body: str, places: tuple, state: _State) -> str | None:
    for here in places:
        reason = _upper()._script_verdict(body, here, state, captured=state.captured)
        if reason and not isinstance(reason, Notice):
            return reason
    return None


def _heredoc_verdict(key: str, index: int, steps: list[_Step], command: str, places: tuple,
                     state: _State) -> str | None:
    """A deny reason for the heredoc `key` fed to steps[index], or None. Who gets the body
    decides how it is read, and each class is closed: nothing falls through unread.
      run     a shell, eval, source, ssh or a name consumer (xargs, read) anywhere in the
              pipeline or on the operator line, or a compound command (`done <<EOF`): the
              body is a script, judged whole in a shell of its own.
      script  an interpreter (python3 <<EOF, cat <<EOF | node): denied when it names a
              protected file and can print or run a command (see _script_prints_file).
      data    only programs that cannot act on what they read: nothing to judge.
      acts    a program that can run or open what its stdin names (awk, sed, an alias of
              git, python3 -c CODE): read as `other`, and denied when a word of the body
              is a protected file.
      other   any other program: it may run the body in a language this guard does not
              read, so every word of it is read as a command, quotes deleted.
    A bare delimiter leaves the body's expansions live in every class: they are judged as
    well (see _heredoc_expansions). The class is the worst of every program the body
    reaches down its pipeline, each named past its runner words (see _stdin_role)."""
    if key not in state.bodies:                         # typed text that looks like a key
        return None
    bare, body = state.bodies[key]
    if bare:
        body = state.spell(body)
    first = last = index
    while first and _PIPE.search(steps[first].before):
        first -= 1
    while last + 1 < len(steps) and _PIPE.search(steps[last].after):
        last += 1
    at = command.find("<<" + key)
    start = command.rfind("\n", 0, at) + 1
    end = command.find("\n", at)
    line = command[start:len(command) if end < 0 else end] if at >= 0 else ""
    names = {word.rsplit("/", 1)[-1] for step in steps[first:last + 1] for word in step.words}
    names |= {word.rsplit("/", 1)[-1] for words in segments(line) for word in words}
    programs = [_program(step.words) for step in steps[index:last + 1]]
    interpreted = [bool(_INTERPRETER.fullmatch(program)) for program in programs]
    roles = {_stdin_role(step.words) for step in steps[index:last + 1]}
    # A JSON literal is data to a program (refactor §3.7), unless a consumer's own code is in
    # the command (`python3 -c ...`) or the consumer acts on its input (awk `getline < $0`,
    # yq load(), a git alias): that code can open what the literal names.
    data = json_literal(body) and not any(_json_actor(step.words) for step in steps[index:last + 1])
    # `> >(sh)`: what stands inside a process substitution gets the body too.
    aside = any(">(" in step.before + step.after for step in steps[first:last + 1])
    if aside or names & _BODY_RUNNERS or programs[0] in _COMPOUND_END:
        reason = _body_as_script(body, places, state)
        if reason:
            return reason
        # A body that is harmless as a script can still name a file to an actor beside the
        # runner (`yq '.[] | load(.)'`: the `.` read as source).
        reason = "acts" in roles and not data and _body_names(body, places)
        if reason:
            return reason
    elif roles & {"acts", "other"} and not data:
        reason = _upper()._loose_verdict(body, places, state) \
            or ("acts" in roles and _body_names(body, places)) or None
        if reason:
            return reason
    for here in places if any(interpreted) and not data else ():
        named = _script_prints_file(body, here)
        if named:
            return _named_message(named)
    for text in _heredoc_expansions(line, at - start, at - start + 2 + len(key), body) \
            if bare else ():
        flat = _read(text, state)
        for here in places:
            reason = _upper().judge(flat, here, state, captured=state.captured)
            if reason:
                return reason
    return None


# The script layer (shell.env.script_verdict) registers itself here when it loads.
_UPPER = None


def _upper():
    """The script-level verdicts (judge, _script_verdict, _loose_verdict): a sub-shell,
    heredoc or script body inside a command is judged by the layer above this one, which
    imports this module and registers itself in _UPPER, so this module imports nothing
    above it (tests/contract/test_shell_package.py C5). Reached without that layer loaded
    (never through the entry), the verdict raises rather than guesses."""
    if _UPPER is None:
        raise RuntimeError("shell.env.script_verdict is not loaded; import it (or env_guard) first")
    return _UPPER
