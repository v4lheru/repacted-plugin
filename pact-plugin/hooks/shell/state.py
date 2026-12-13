"""
Location: pact-plugin/hooks/shell/state.py
Summary: What a command leaves behind in a shell that keeps running between calls: a hook the
    shell runs before a later command, a name or binding a later call would run as something
    else, history a later call replays, or a variable that names a .env-class path or that
    the shell reads to find, split or start what runs. state_reason() says which, or "".
Used by: terminal_guard.py (run_leg, rule terminal_guard.state), for the Claude Desktop
    terminal tool, whose shell keeps its state from one call to the next.

The Bash checks judge one command at a time. In a shell that persists, `F=.env` in one call
and `cat "$F"` in the next are two commands that each look harmless, and a hook set in one
call (PROMPT_COMMAND, zsh's precmd_functions, a precmd function, a DEBUG trap) runs code
before every later command that no check sees. The terminal is an interactive shell, so it
also expands history (`!!`, `^a^b`) in what it is typed. So a command is refused when it:
- sets or names a shell hook variable (PROMPT_COMMAND, the zsh *_functions hook arrays), runs
  add-zsh-hook, or sets a DEBUG, RETURN, ERR, ZERR, CHLD or ALRM trap;
- defines any function (function f, f(), zsh `f g ()`), autoloads one or copies one
  (functions -c), defines an alias, points a name at a program (hash -p, hash name=path),
  loads a builtin (enable -f), or binds a key (bind with an operand or -x, bindkey);
- loads or adds history a later call replays (history -s, -r, -n, -a), runs fc or zsh `r`,
  holds a `!` the shell expands from history (outside single quotes and not escaped, unless
  a blank, `=`, `(`, the line end or a closing double quote follows it, or it is `$!`), or
  has a line that starts with `^`;
- keeps a .env-class path (or a credential file) in a variable, alias or the positional
  parameters: a bare assignment, an assignment before export/declare/typeset/readonly/local/
  alias, eval, source, `.` or another special builtin (`F=.env :`), their operands, `set`
  operands, the words of a for or select loop, or the operands of eval and of trap (its
  action runs later in this shell) read as a command;
- sets a variable at run time to a value that names such a path: ${NAME:=v}, ${NAME=v} or
  zsh ${NAME::=v} for any name (v read to its closing brace, nested expansions included),
  read, mapfile, readarray, sysread or vared in a command whose text or heredoc bodies name
  one (a here-string, heredoc, pipe or process substitution feeding it is not told apart),
  or printf -v, print -v, getopts, zparseopts or strftime whose operands name one (printf's
  format is also judged filled in with its arguments);
- sets a variable the shell reads to find, split, start, record or prompt for what a later
  call runs (PATH, FPATH, CDPATH, IFS, BASH_ENV, ENV, ZDOTDIR, HISTFILE, histchars, MAILPATH,
  the prompt strings, zsh's path, fpath, cdpath, module_path and its function, alias and
  command tables): a bare or kept assignment, a declarer operand or nameref, a loop variable,
  a read, mapfile, getopts or printf -v target, ${NAME:=}, {NAME}> and, for the upper-case
  names, an assignment anywhere else in the text (arithmetic, a subscript, a quoted string).
  `NAME=value program` sets the value for that program alone and still runs.

A path is judged by shell.env.names.token_protected on each piece of the value, by its name
alone: the terminal's working directory is the shell's own, not the hook's. A command this
reader cannot read as the shell would (shell.words.read_script raises, or a quote or bracket
is left open) is refused: the rest of it would be read together with the next call.

Its limits: a path or name built from fragments over several calls (`A=.e` in one call and
`cat "${A}nv"` in a later one), and a value, name or command that arrives at run time from
outside the text (read or mapfile fed from a file or a program's output, a command
substitution's output, a file a command sources or evals). The Bash checks still judge each
call.

Standard library and the shell package only.
"""

from __future__ import annotations

import re

from shell.env.names import reset_glob_budget, token_protected
# The quote scans live in shell/words.py (design C3: no other module reads a quote).
from shell.words import Unreadable, history_expands, read_script
from shell.words import plain_word as _plain, typed_statements as _statements

MAX_EVAL_DEPTH = 4   # eval operands read as a command, eval inside eval, ...

_HOOK_VARIABLES = ("PROMPT_COMMAND", "precmd_functions", "preexec_functions", "chpwd_functions",
                   "periodic_functions", "zshaddhistory_functions", "zshexit_functions",
                   "zsh_directory_name_functions")
# A hook variable set (NAME=, NAME+=, NAME[i]=) or named bare (export, typeset -ga, read).
_HOOK_WORD = re.compile(r"(" + "|".join(_HOOK_VARIABLES) + r")(?:\[[^\]]*\])?(?:\+?=.*)?",
                        re.DOTALL)
_HOOK_FUNCTION = re.compile(r"precmd|preexec|chpwd|periodic|zshexit|zshaddhistory"
                            r"|zsh_directory_name|command_not_found_handler?|TRAP[A-Z0-9]+")
_HOOK_PROGRAMS = frozenset({"add-zsh-hook"})
# CHLD fires as each later command's child exits, ALRM on a timer (zsh TMOUT).
_HOOK_SIGNALS = frozenset({"debug", "return", "err", "zerr", "sigdebug", "sigreturn", "sigerr",
                           "chld", "sigchld", "cld", "sigcld", "alrm", "sigalrm"})

# Variables the shell reads to find, split, start, record or prompt for what a later call
# runs. The upper-case ones are also refused in an assignment anywhere in the text; zsh's
# lower-case arrays only as words, since `path=` is common text in other languages.
_SHELL_VARIABLES = frozenset({
    "PATH", "FPATH", "CDPATH", "IFS", "BASH_ENV", "ENV", "ZDOTDIR", "HISTFILE", "HISTCHARS",
    "MODULE_PATH", "MAILPATH", "PS0", "PS1", "PS2", "PS3", "PS4", "PROMPT", "PROMPT2",
    "PROMPT3", "PROMPT4", "RPROMPT", "RPROMPT2", "RPS1", "RPS2", "SPROMPT"})
_SHELL_ARRAYS = frozenset({
    "path", "fpath", "cdpath", "module_path", "mailpath", "histchars", "functions",
    "dis_functions", "aliases", "galiases", "saliases", "dis_aliases", "dis_galiases",
    "dis_saliases", "commands", "nameddirs"})
_NAMES = "|".join(sorted(_SHELL_VARIABLES | _SHELL_ARRAYS, key=len, reverse=True))
_UPPER_NAMES = "|".join(sorted(_SHELL_VARIABLES, key=len, reverse=True))
_SUBSCRIPT = r"(?:\[[^\]]*\])?"
_SETS_NAME = re.compile(rf"({_NAMES}){_SUBSCRIPT}\+?=")                # PATH=, path[1]+=
_IS_NAME = re.compile(rf"(?:-[A-Za-z]*)?({_NAMES}){_SUBSCRIPT}")      # IFS, -vIFS (fullmatch)
_EXPANSION_SETS = re.compile(rf"\$\{{(?:\([^)]*\))?[#!]?({_NAMES}){_SUBSCRIPT}:{{0,2}}=")
_FD_SETS = re.compile(rf"\{{({_NAMES})\}}\s*[<>]")                     # exec {IFS}>/dev/null
_ANY_SETS = re.compile(rf"(?<![\w$\-./])({_UPPER_NAMES}){_SUBSCRIPT}"
                       r"\s*(?:\*\*|<<|>>|[-+*/%&|^])?=(?!=)")        # (( IFS = 1 )), a[PATH=0]
# Programs whose operands name the variables they set.
_NAME_TAKERS = frozenset({"export", "declare", "typeset", "readonly", "local", "integer",
                          "float", "for", "select", "read", "mapfile", "readarray", "getopts",
                          "printf", "print", "vared", "wait", "zparseopts", "sysread", "zstat",
                          "strftime"})

_RESERVED = frozenset({"!", "{", "}", "if", "then", "else", "elif", "fi", "do", "done", "while",
                       "until", "time", "coproc", "builtin", "command", "noglob", "nocorrect"})
_DECLARERS = frozenset({"export", "declare", "typeset", "readonly", "local", "alias", "integer",
                        "float"})
# POSIX special builtins: an assignment before one stays in the shell (bash in POSIX mode,
# zsh with POSIX_BUILTINS, sh), so `F=.env :` keeps F.
_SPECIAL_BUILTINS = frozenset({":", ".", "break", "continue", "eval", "exec", "exit", "export",
                               "readonly", "return", "set", "shift", "times", "trap", "unset"})
_KEEPS_PREFIX = _DECLARERS | _SPECIAL_BUILTINS | {"source"}   # assignments that can stay
# Builtins that set a variable from their input (stdin, a here-string or heredoc, a pipe, a
# process substitution, a descriptor), and those that set one from their own operands.
_INPUT_SETTERS = frozenset({"read", "mapfile", "readarray", "sysread", "vared"})
_OPERAND_SETTERS = frozenset({"getopts", "zparseopts", "strftime"})
_PRINTERS = frozenset({"printf", "print"})              # set a variable with -v
# ${NAME:=v}, ${NAME=v} and zsh ${NAME::=v} (flags such as (P), ^, = or ~ before the name).
_DEFAULT_SETS = re.compile(r"\$\{(?:\([^)]*\))?[#!^=~+]*[A-Za-z_][A-Za-z0-9_]*"
                           r"(?:\[[^\]]*\])?:{0,2}=")
_PRINTF_SPEC = re.compile(r"%%|%[-+ #0-9.*]*[a-zA-Z]")
_LOOPS = frozenset({"for", "select"})
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\[[^\]]*\])?\+?=")
_FUNCTION_WORD = re.compile(r"([^\s=()'\"]+)\(\)")
_REDIRECT = re.compile(r"\d*[<>]")
_PIECE_BREAKS = re.compile(r"[\s'\"`$();|&<>]+")
_BLANKS = " \t"


def state_reason(command: str) -> str:
    """Why `command` leaves state a later command in the same shell would run or use, as a
    clause ("it sets the shell hook PROMPT_COMMAND"), or "" when it leaves none of that."""
    reset_glob_budget()
    return _history_reason(command) or _reason_of(command, 0)


def _reason_of(command: str, depth: int) -> str:
    if depth > MAX_EVAL_DEPTH:
        return "it nests eval too deeply to read"
    try:
        text, _heredocs = read_script(command)
    except Unreadable:
        return "it cannot be read as the shell reads it, so its end may join the next call"
    statements = _statements(text)
    if statements is None:
        return "it leaves a quote or bracket open, so its end may join the next call"
    for index, words in enumerate(statements):
        why = _statement_reason(words, statements[index:], depth)
        if why:
            return why
    return _text_variable_reason(command, statements) \
        or _run_time_value_reason((command, text), statements)


# --- history the interactive shell expands as it reads the line ----------------------------

def _history_reason(command: str) -> str:
    for line in command.split("\n"):
        if line.lstrip(_BLANKS).startswith("^"):
            return "it starts a line with ^, which replays the last command with a change"
        if history_expands(line):
            return "it holds a ! the shell expands from history into a command no check sees"
    return ""


# --- reading: statements of typed words ---------------------------------------------------

def _names_protected(text: str) -> bool:
    """True when the text, or any piece of it between blanks, quotes and shell punctuation,
    names a .env-class path or a credential file, judged by name (token_protected, no
    directory)."""
    plain = _plain(text)
    pieces = {plain, *_PIECE_BREAKS.split(text), *_PIECE_BREAKS.split(plain)}
    return any(token_protected(piece, None) for piece in pieces if piece.strip())


# --- judging: one statement ---------------------------------------------------------------

def _hook_reason(plains: list, program: str) -> str:
    for plain in plains:
        hook = _HOOK_WORD.fullmatch(plain)
        if hook:
            return f"it sets or names the shell hook {hook.group(1)}"
    if program in _HOOK_PROGRAMS:
        return "it adds a zsh hook"
    if program == "trap" and any(plain.casefold() in _HOOK_SIGNALS for plain in plains[1:]):
        return "it sets a trap that runs around later commands"
    return ""


def _defined_function(head: list) -> str | None:
    """The name of the function a statement defines (function f, f(), f (), zsh f g ()), or
    None."""
    first = _plain(head[0])
    if first == "function" and len(head) > 1:
        return re.sub(r"\(\).*", "", _plain(head[1]), flags=re.DOTALL)
    named = _FUNCTION_WORD.match(head[0])
    if named:
        return _plain(named.group(1))
    if any(word.startswith("()") for word in head[1:]) and "=" not in head[0]:
        return first
    return None


def _builtin_reason(program: str, operands: list) -> str:
    """The reason a builtin leaves a name, binding or history a later call runs, or ""."""
    letters = "".join(word[1:] for word in operands
                      if word.startswith("-") and not word.startswith("--"))
    names = [word for word in operands if not word.startswith(("-", "+"))]
    if (program == "alias" and names) or program == "autoload" \
            or (program == "functions" and set(letters) & set("cM")):
        return f"it defines a name a later call would run in place of a command ({program})"
    if program == "hash" and ("p" in letters or any("=" in word for word in names)):
        return "it points a command name at another program (hash)"
    if program == "enable" and "f" in letters:
        return "it loads a builtin from a file (enable -f)"
    if (program == "bind" and (names or set(letters) & set("xf"))) \
            or (program == "bindkey" and (names or "s" in letters)):
        return "it binds a key to a command or text a later call would run"
    if program == "set" and any(_names_protected(word) for word in names):
        return "it keeps a .env-class path in the positional parameters"
    if (program == "history" and set(letters) & set("srna")) or program in ("fc", "r"):
        return "it loads, adds or replays history, which runs a command no check sees"
    return ""


def _variable_reason(head: list, prefix: int, after: list, program: str) -> str:
    """The reason a statement sets a variable the shell reads to find, split, start or
    prompt for a later command, or "". A prefix before an ordinary program is that
    program's alone."""
    kept = not after or program in _KEEPS_PREFIX
    named = [_SETS_NAME.match(word) for word in head[:prefix]] if kept else []
    for word in after[1:]:
        plain = _plain(word)
        named.append(_SETS_NAME.match(plain))
        if program in _NAME_TAKERS:
            named.append(_IS_NAME.fullmatch(plain))
        if program in _DECLARERS and "=" in plain:
            named.append(_IS_NAME.fullmatch(plain.split("=", 1)[1]))   # declare -n r=PATH
    found = next((match.group(1) for match in named if match), "")
    return f"it sets {found}, which the shell reads to find or run a later command" \
        if found else ""


def _text_variable_reason(command: str, statements: list) -> str:
    """The reason the text sets a protected variable outside a plain word: ${NAME:=x},
    {NAME}>file, or an upper-case NAME= anywhere but a prefix that is one program's own."""
    found = _EXPANSION_SETS.search(command) or _FD_SETS.search(command)
    own = sum(len(_ANY_SETS.findall(word)) for words in statements
              for word in _own_prefix(words))
    if found or len(_ANY_SETS.findall(command)) > own:
        name = found.group(1) if found else _ANY_SETS.search(command).group(1)
        return f"it sets {name}, which the shell reads to find or run a later command"
    return ""


def _simple_command(words: list) -> tuple:
    """(head, prefix, after) of a statement: its words past the reserved words that open it,
    the number of assignments that lead the head, and the words after those assignments
    without redirection operators (after[0] is the program, when there is one)."""
    start = 0
    while start < len(words) and _plain(words[start]) in _RESERVED:
        start += 1
    head = words[start:]
    prefix = 0
    while prefix < len(head) and _ASSIGNMENT.match(head[prefix]):
        prefix += 1
    return head, prefix, [word for word in head[prefix:] if not _REDIRECT.match(word)]


def _own_prefix(words: list) -> list:
    """The prefix assignments of a statement that belong to its program alone."""
    head, prefix, after = _simple_command(words)
    return head[:prefix] if after and _plain(after[0]) not in _KEEPS_PREFIX else []


def _default_values(text: str) -> list:
    """The value of each ${NAME:=v}, ${NAME=v} and ${NAME::=v} in the text, read to the
    brace that closes it (every { counted, so a nested ${...} stays inside), or to the end
    of the text when none does."""
    values = []
    for found in _DEFAULT_SETS.finditer(text):
        depth, end = 1, found.end()
        while end < len(text) and depth:
            depth += {"{": 1, "}": -1}.get(text[end], 0)
            end += 1
        values.append(text[found.end():end - 1 if not depth else end])
    return values


def _printf_value(operands: list) -> str:
    """The value printf -v sets: the format (the first operand past the options) filled in
    with the arguments, repeated while arguments remain."""
    index = 0
    while index < len(operands) and operands[index].startswith("-") and operands[index] != "--":
        index += 2 if operands[index] == "-v" else 1
    index += operands[index:index + 1] == ["--"]
    if index >= len(operands):
        return ""
    form, rest, out = operands[index], list(operands[index + 1:]), []
    while True:
        used = []
        out.append(_PRINTF_SPEC.sub(lambda spec: "%" if spec.group() == "%%" else (
            used.append(1) or (rest.pop(0) if rest else "")), form))
        if not rest or not used:
            return "".join(out)


def _sets_from_operands(program: str, operands: list) -> bool:
    """True when the builtin sets a variable to a value made from its operands: getopts,
    zparseopts, strftime, or printf and print with -v."""
    if program in _OPERAND_SETTERS:
        return True
    return program in _PRINTERS and any(
        word.startswith("-") and not word.startswith("--") and "v" in word for word in operands)


def _run_time_value_reason(texts: tuple, statements: list) -> str:
    """The reason the text sets a variable at run time to a value that names a .env-class
    path: a default-value expansion, an input-fed read, mapfile or readarray anywhere in a
    text that names one (a pipe or a substitution may feed it), or a builtin that sets a
    variable from operands naming one. `texts` is the command as typed and as read."""
    if any(_names_protected(value) for text in texts for value in _default_values(text)):
        return "it sets a variable to a .env-class path in a ${NAME:=value} expansion"
    for words in statements:
        _head, _prefix, after = _simple_command(words)
        program = _plain(after[0]) if after else ""
        operands = [_plain(word) for word in after[1:]]
        if program in _INPUT_SETTERS and any(_names_protected(text) for text in texts):
            return f"it sets a variable with {program} from text that names a .env-class path"
        if _sets_from_operands(program, operands) and (
                any(_names_protected(word) for word in after[1:])
                or (program == "printf" and _names_protected(_printf_value(operands)))):
            return f"it sets a variable with {program} to a value that names a .env-class path"
    return ""


def _statement_reason(words: list, rest: list, depth: int) -> str:
    """The reason one statement leaves state, or "". `rest` is this statement and every one
    after it: a function definition's body is read as all of it."""
    head, prefix, after = _simple_command(words)
    if not head:
        return ""
    defined = _defined_function(head)
    if defined is not None:
        if _HOOK_FUNCTION.fullmatch(defined):
            return f"it defines the shell hook function {defined}"
        return f"it defines the function {defined}, which a later call would run"
    program = _plain(after[0]) if after else ""
    why = _hook_reason([_plain(word) for word in head], program) \
        or _builtin_reason(program, [_plain(word) for word in after[1:]]) \
        or _variable_reason(head, prefix, after, program)
    if why:
        return why
    values = [word[_ASSIGNMENT.match(word).end():] for word in head[:prefix]]
    if after and program not in _KEEPS_PREFIX:
        values = []    # NAME=value cmd: the value is cmd's alone and does not stay
    if program in _DECLARERS:
        values += [word for word in after[1:] if not word.startswith(("-", "+"))]
    elif program in _LOOPS and "in" in after:
        values += after[after.index("in") + 1:]
    if any(_names_protected(value) for value in values):
        return "it sets a variable or alias that names a .env-class path"
    if program == "eval" and len(after) > 1:
        return _reason_of(" ".join(_plain(word) for word in after[1:]), depth + 1)
    if program == "trap":     # an action runs later in this shell: each operand as eval's
        return next(filter(None, (_reason_of(_plain(word), depth + 1)
                                  for word in after[1:])), "")
    return ""
