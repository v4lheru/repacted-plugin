"""
Location: pact-plugin/hooks/shell/env/script_verdict.py
Summary: judge, bash_verdict and the filters around the walk: listed names, quiet groups,
         procsub consumers, fed texts, path-variable expansion, literal expansion.
Used by: hooks/env_guard.py (the entry hook and façade) and the other shell.env
         modules per the imports below. Carved from env_guard.py at M2; every
         decision is pinned by tests/fixtures/shell/decisions/live.jsonl.
Map: judge, _pattern_words, _find_filters, _listed_names_verdict, _quiet_group, _procsub_consumer, _FED, _sent_procsub, _command_start, _own_words, _fed_texts, _fed_text_verdict, _PATH_VARIABLE, _WHOLE_VARIABLE, _names_class, _AssignedValues, _is_several_words_with_a_flag, _names_used, _written_assignments, _first_value_and_first_in_class, _path_pairs_of_values_up_to_a_closing_quote, _assigned_path_pairs, _readings_of_assigned_paths, _expand_path_variables, _spell_pairs, _UNSPELLED_DOLLAR, _spell_pairs_where_bash_splits, _FORCED_REDIRECT, _script_verdict, _reading_verdict, _loose_verdict, bash_verdict.
"""

from __future__ import annotations

import os
import re
import sys

from shell.words import Unreadable
from shell.words import segments
from shell.words import strip_prefix
from shell.words import without_outer_quote_characters, without_quote_characters
from shell.words import words as shell_words
from shell.env.git_egress import (Notice, git_egress_pass, git_egress_verdict)
from shell.env.judge import (_body_as_script, _echoes_request, _group_words, _heredoc_verdict, _note_quoting, _printed_text, _prints_alone, _prints_loaded, _program, _sent_values, _shows_command, _sub_verdict, _traces_anywhere, command_verdict)
from shell.env.names import (GLOB_BUDGET_MESSAGE, _WRITE_REDIRECT, glob_budget_overspent,
                             mentions_class, reset_glob_budget, token_in_class,
                             token_protected)
from shell.env.places import (_Directory, _PIPE, _merge, _names_only_search, _search_skip, resolve_path_substitutions)
from shell.env.programs import (EGRESS_PROGRAMS, FIND_ACTIONS, GREP_PROGRAMS, NAME_CONSUMERS, OPERAND_READERS, PARSE_MESSAGE, PRINTERS, READERS, RG_PROGRAMS, SILENT_STDIN, SUGGESTION, UNREADABLE_MESSAGE, WALK_LIMIT)
from shell.env.script import (_BODY, _BODY_KEY, _SUB_KEY, _State, _Step, _command_steps, _literal_rounds, _pull_substitutions, _read, _spell_rounds, bind_names, loop_bindings, normalize_env_get)
from shell.env.search import (_TooLarge, _named_message, _search_roots, first_protected_file, recursive_search)
from shell.env import judge as _judge

# The judge hands sub-shell, heredoc and script bodies back up to this layer (judge._upper);
# registering here keeps the package's import direction downward.
_judge._UPPER = sys.modules[__name__]

def judge(command: str, cwd: str | None, state: _State, captured: bool = False) -> str | None:
    """Pull out substitutions and judge each as captured output (the command around it
    decides whether that output is printed), then judge the simple commands in order, each
    with the heredocs fed to it. Each is judged in every directory it may run in (see
    _Directory); a substitution runs where the commands carrying it do. `command` has been
    through _read."""
    command = _pull_substitutions(command, state)
    if state.unscanned:                                 # quoted or split: judge._sent_keys
        _note_quoting(command, state)
    steps, exact = _command_steps(command)
    where = _Directory(cwd, exact)
    placed = [(step, where.step(step)) for step in steps]
    carriers: dict[str, list] = {}
    for step, places in placed:
        for word in step.words + step.stdin + step.strings:
            for key in _SUB_KEY.findall(word):
                carriers.setdefault(key, []).append(places)
    for key in dict.fromkeys(_SUB_KEY.findall(command)):
        for here in _merge(*carriers.get(key, ())) or (None,):
            reason = _sub_verdict(key, here, True, state)
            if reason:
                return reason
    state.captured = captured
    fed = {key for step in steps for key in step.bodies}
    for index, (step, places) in enumerate(placed):
        unscanned = state.unscanned
        state.unscanned = unscanned and not _sent_procsub(steps, index, state)
        try:
            for here in places if not _quiet_group(steps, index) else ():
                reason = command_verdict(step.words, step.stdin, here, state, step.strings)
                if reason:
                    return reason
        finally:
            state.unscanned = unscanned
        for key in step.bodies:
            reason = _heredoc_verdict(key, index, steps, command, places, state)
            if reason:
                return reason
        for text, consumer in _fed_texts(steps, index, state):
            reason = _fed_text_verdict(text, steps, consumer, places, state)
            if reason:
                return reason
    for key in dict.fromkeys(_BODY_KEY.findall(command)):  # the tokenizer lost its operator
        if key in state.bodies and key not in fed:
            bare, body = state.bodies[key]
            reason = _body_as_script(state.spell(body) if bare else body, (cwd, None), state)
            if reason:
                return reason
    programs = [(strip_prefix(step.words)[:1] or [""])[0].rsplit("/", 1)[-1] for step in steps]
    if state.loop_read and not captured and any(
            _prints_loaded(program, strip_prefix(step.words)[1:], _State.any_variable())
            for program, step in zip(programs, steps)):
        return ("Blocked: this loop would print lines it reads from a .env-class file into the "
                f"transcript; {SUGGESTION}.")
    if not captured and any(set(step.words) & NAME_CONSUMERS and program in READERS
                            | GREP_PROGRAMS | RG_PROGRAMS for program, step in zip(programs, steps)):
        # `ls .env | xargs cat`: the names one command lists, another reads.
        for step, places in placed:
            named = [w for here in places for w in step.words
                     if w not in _pattern_words(step.words) and token_protected(w, here)]
            if named and strip_prefix(step.words)[:1] != ["env-get"]:
                return _named_message(named[0])
        return _listed_names_verdict(placed)
    if not captured:
        return _find_exec_verdict(placed) or _archive_verdict(placed)
    return None


def _pattern_words(words: list[str]) -> set[str]:
    """The words of a listing that are name patterns, not files: a search's pattern and
    filter globs, find's -name values. What they let through is judged by walking the tree
    (see _listed_names_verdict)."""
    command = strip_prefix(words)
    program, args = (command[0].rsplit("/", 1)[-1], command[1:]) if command else ("", [])
    if program in GREP_PROGRAMS | RG_PROGRAMS:
        return _search_skip(program, args)
    if program == "find":
        return {args[i + 1] for i, word in enumerate(args[:-1])
                if word in ("-name", "-iname", "-path", "-ipath")}
    return set()


def _find_filters(args: list[str]) -> tuple[list[str], list[str], list[str]] | None:
    """(roots, excluded names, included names) of a find that lists files, from its -name
    and -iname tests (`! -name`, `-not -name` exclude); None when it lists directories only."""
    roots = []
    while len(roots) < len(args) and not args[len(roots)].startswith(("-", "(", "!")):
        roots.append(args[len(roots)])
    includes, excludes, negate = [], [], False
    for i in range(len(roots), len(args)):
        word = args[i]
        if word in ("!", "-not"):
            negate = True
            continue
        if word in ("-name", "-iname") and i + 1 < len(args):
            pattern = args[i + 1].casefold() if word == "-iname" else args[i + 1]
            (excludes if negate else includes).append(pattern)
        elif word == "-type" and args[i + 1:i + 2] == ["d"]:
            return None
        negate = False
    return roots or ["."], excludes, includes


def _listed_names_verdict(placed: list) -> str | None:
    """`find . -type f | xargs grep KEY`, `grep -rl KEY . | xargs grep -n KEY`: the names a
    listing hands to xargs are read by the program xargs runs, so the listing is checked as
    the recursive search it amounts to."""
    for index, (step, places) in enumerate(placed):
        words = step.words
        command = strip_prefix(words)
        program = command[0].rsplit("/", 1)[-1] if command else ""
        if not (index and set(words) & {"xargs", "parallel"} and _PIPE.search(step.before)
                and program in READERS | GREP_PROGRAMS | RG_PROGRAMS
                and not (program not in READERS and _names_only_search(command[1:]))):
            continue
        source, source_places = placed[index - 1]
        listing = strip_prefix(source.words)
        lister, args = (listing[0].rsplit("/", 1)[-1], listing[1:]) if listing else ("", [])
        shallow = ()
        if lister == "find":
            search = _find_filters(args)
            search = search and (*search, True)
        elif lister == "ls":
            search, shallow = _ls_listing(args)
        else:
            search = recursive_search(lister, args)
        if not search:
            continue
        roots, excludes, includes, hidden = search
        for here in source_places:
            found = _reach(roots, here, excludes, hidden, includes, shallow)
            if found:
                return (f"Blocked: {lister} hands the names it lists to {program}, which prints "
                        f"each file, and it would list {found} (.env class); exclude the class "
                        f"from the listing (find: ! -name '.env*' ! -name '*.env' ! -name .envrc "
                        f"! -name .netrc; grep/rg: the --exclude or -g '!' forms), or "
                        f"{SUGGESTION}.")
    return None


def _reach(roots: list[str], here: str | None, excludes, hidden: bool, includes=(),
           skip_dirs=()) -> str | None:
    """The first protected file a walk of `roots` from `here` reaches, a description of why
    the walk could not be made (an unchecked tree is not a clean one), or None."""
    try:
        known = _search_roots(roots, here)
        found = known and first_protected_file(known, here, excludes, hidden, includes, skip_dirs)
    except _TooLarge:
        return f"one of more than {WALK_LIMIT} entries"
    return "a name from a path not known here" if known is None else found or None


def _ls_listing(args: list[str]) -> tuple:
    """((roots, excludes, includes, hidden), skip_dirs) for an ls that lists hidden names
    (-a, -A, --all, --almost-all), else (None, ()): `ls -a | xargs cat` reads every name
    ls prints. Without -R only the named directories are listed."""
    short = "".join(word[1:] for word in args if word.startswith("-") and not word.startswith("--"))
    hidden = bool(set(short) & set("aAf")) or any(word in ("--all", "--almost-all") for word in args)
    if not hidden:
        return None, ()
    roots = [word for word in args if not word.startswith("-")] or ["."]
    recursive = "R" in short or "--recursive" in args
    return (roots, [], [], True), (() if recursive else ("*",))


# Programs that print or send the file find hands them (grep has its own names-only rule).
_FIND_EXEC_READERS = READERS | OPERAND_READERS | EGRESS_PROGRAMS


def _find_exec_verdict(placed: list) -> str | None:
    """`find . -type f -exec cat {} \;`: the program -exec runs prints every file the find
    lists, so the find is walked as the search it amounts to (its -name filters honoured)."""
    for step, places in placed:
        command = strip_prefix(step.words)
        if not command or command[0].rsplit("/", 1)[-1] != "find":
            continue
        args = command[1:]
        for i, word in enumerate(args):
            if word not in FIND_ACTIONS or i + 1 >= len(args):
                continue
            program = args[i + 1].rsplit("/", 1)[-1]
            rest = args[i + 2:]
            if not (program in _FIND_EXEC_READERS or program in GREP_PROGRAMS | RG_PROGRAMS
                    and not _names_only_search(rest)):
                continue
            search = _find_filters(args[:i])
            if not search:
                continue
            roots, excludes, includes = search
            for here in places:
                found = _reach(roots, here, excludes, True, includes)
                if found:
                    return (f"Blocked: this recursive search would read {found} (.env class) "
                            f"and hand it to {program} through find {word}, which prints or "
                            "sends it; exclude the class (! -name '.env*' ! -name '*.env' ! "
                            f"-name .envrc ! -name .netrc), or {SUGGESTION}.")
    return None


ARCHIVE_MESSAGE = ("Blocked: this archive would carry {found} (a .env-class file) into {program}, "
                   "which prints or sends it; leave the class out (--exclude '.env*' --exclude "
                   "'*.env' --exclude .envrc --exclude .netrc), or " + SUGGESTION + ".")


def _tar_to_stdout(args: list[str]) -> tuple[list[str], list[str]] | None:
    """(paths, exclude patterns) of a tar that creates an archive on stdout (`tar cf - .`,
    `tar -c .`), else None."""
    words = list(args)
    if words and not words[0].startswith("-"):              # old style: tar cf - .
        words[0] = "-" + words[0]
    creates, archive, paths, excludes, base, i = False, None, [], [], "", 0
    while i < len(words):
        word = words[i]
        following = words[i + 1] if i + 1 < len(words) else ""
        name, equals, value = word.partition("=")
        if word == "--create":
            creates = True
        elif name in ("--exclude", "--file", "--directory"):
            value = value if equals else following
            i += 0 if equals else 1
            if name == "--exclude":
                excludes.append(value)
            elif name == "--file":
                archive = value
            else:
                base = value
        elif word == "-C":
            base, i = following, i + 1
        elif word.startswith("-") and not word.startswith("--") and len(word) > 1:
            letters = word[1:]
            creates = creates or "c" in letters
            if "f" in letters:
                glued = letters[letters.index("f") + 1:]
                archive = glued or following
                i += 0 if glued else 1
        elif not word.startswith("-"):
            paths.append(os.path.join(base, word) if base else word)
        i += 1
    if not creates or archive not in (None, "-", "/dev/stdout"):
        return None
    return paths or [base or "."], excludes


def _archive_verdict(placed: list) -> str | None:
    """`tar cf - . | strings`, `tar cf - . | curl -T -`: an archive written to a pipe carries
    every file it packs to the next program, unless that program unpacks it (`| tar x`)."""
    for index, (step, places) in enumerate(placed):
        command = strip_prefix(step.words)
        if not command or command[0].rsplit("/", 1)[-1] not in ("tar", "bsdtar", "gtar"):
            continue
        if not _PIPE.search(step.after) or index + 1 >= len(placed):
            continue
        made = _tar_to_stdout(command[1:])
        if made is None:
            continue
        consumer = strip_prefix(placed[index + 1][0].words)
        program = consumer[0].rsplit("/", 1)[-1] if consumer else "the next command"
        if program in ("tar", "bsdtar", "gtar") and any(
                "x" in word.lstrip("-") and not word.startswith("--") or word == "--extract"
                for word in consumer[1:2] + [w for w in consumer[2:] if w.startswith("-")]):
            continue
        paths, excludes = made
        for here in places:
            found = _reach(paths, here, excludes, True)
            if found:
                return ARCHIVE_MESSAGE.format(found=found, program=program)
    return None


def _quiet_group(steps: list[_Step], index: int) -> bool:
    """True when steps[index] only closes a group (`{ ..; } < f`, `( .. ) < f`) whose commands
    all read its stdin without printing it (read, mapfile, wc): the redirect feeds the
    group, and nothing in it prints."""
    if _program(steps[index].words) or not steps[index].stdin:
        return False
    programs = []
    for k in range(index - 1, -1, -1):
        programs.append(_program(steps[k].words))
        if steps[k].words[:1] == ["{"] or "(" in steps[k].before:
            return all(program in SILENT_STDIN for program in programs)
    return False


def _procsub_consumer(steps: list[_Step], index: int) -> int | None:
    """The step whose `<(...)` holds steps[index], the first command inside it: the one that
    reads what the commands inside print."""
    if "<(" not in steps[index].before:
        return None
    level = 0
    for k in range(index - 1, -1, -1):
        for char in reversed(steps[k + 1].before):
            level += {")": 1, "(": -1}.get(char, 0)
        if level < 0:
            return k
    return None


_FED = "\x01"                                       # where the <(...) stands in its client's words


def _sent_procsub(steps: list[_Step], index: int, state: _State) -> bool:
    """True when steps[index] is the only command of a `<(...)` an HTTP client reads as the
    value of a send option (curl -H @<(env-get ...), judge._sent_values) without showing
    its request, and it prints only to that client (_prints_alone): what it prints is sent
    where it belongs, not to the transcript. The client is judged as under Monitor (judge
    calls this only there): a trace to any file, --libcurl, -K or a file:// target shows
    what it sends, and so do the shell's trace (set -x, or a switch anywhere in the command:
    judge._traces_anywhere) and a runner that prints the command (env -v, xargs -t). A
    <(...) on stdin (`< <(..)`) or in any other option is not sent.
    The parser does not keep the space before `<(`, so both readings are tried: glued to
    the word before it (-H @<(..)) and on its own (-H <(..)); neither reads a file the
    client would not send."""
    consumer = _procsub_consumer(steps, index)
    if consumer is None or state.traced or state.traces \
            or not steps[index].after.startswith(")") \
            or not _prints_alone(steps[index], state):
        return False
    start = _command_start(steps, consumer)
    words = _group_words(_own_words(steps, start))
    command = strip_prefix(words)
    lead = len(words) - len(command)
    program = command[0].rsplit("/", 1)[-1] if command else ""
    if program not in EGRESS_PROGRAMS or _shows_command(words[:lead]) \
            or _echoes_request(program, command[1:], unscanned=True):
        return False
    before = _group_words(_own_words(steps, start, index))[lead + 1:]
    readings = [before + [_FED]] + ([before[:-1] + [before[-1] + _FED]] if before else [])
    return any(len(args) - 1 in _sent_values(program, args, fed=True) for args in readings)


def _command_start(steps: list[_Step], index: int) -> int:
    """The first step of the command steps[index] is part of: a step with only `)` before
    it resumes the command a `<(...)` interrupted (the `-d @` of `curl -H @<(..) -d @<(..)`),
    so the walk goes back past that `<(...)`."""
    while index > 0 and steps[index].before and set(steps[index].before) <= {")"}:
        level = 0
        for k in range(index, 0, -1):
            level += steps[k].before.count(")") - steps[k].before.count("(")
            if level <= 0:
                break
        else:
            return index
        index = k - 1
    return index


def _own_words(steps: list[_Step], start: int, stop: int | None = None) -> list[str]:
    """The words of the command that begins at steps[start], before steps[stop]: its own
    and those of each step a `)` alone brings back to its level (`curl -H @<(..) -v URL`)."""
    words, level = list(steps[start].words), 0
    for step in steps[start + 1:stop]:
        level += step.before.count("(") - step.before.count(")")
        if level < 0 or level == 0 and set(step.before) & set(";|&\n"):
            break
        if level == 0:
            words += step.words
    return words


def _fed_texts(steps: list[_Step], index: int, state: _State) -> list[tuple[str, int]]:
    """(text, index of the step that reads it) for what steps[index] hands to another
    program as input without a heredoc: its here-strings (to itself), what echo or printf
    prints into a pipe or a `>(...)`, and what the first command of a `<(...)` prints."""
    step = steps[index]
    # A here-string read into names (read -r a b <<< "$line") is never run.
    fed = [("\n".join(step.strings), index)] \
        if step.strings and _program(step.words) not in SILENT_STDIN - {"done"} else []
    printed = _printed_text(step, state)
    if printed is None or index + 1 >= len(steps) and "<(" not in step.before:
        return fed
    if _program(step.words) in PRINTERS and (_PIPE.search(step.after) or ">(" in step.after):
        fed.append((printed, index + 1))
    consumer = _procsub_consumer(steps, index)
    if consumer is not None:
        fed.append((printed, consumer))
    return fed


def _fed_text_verdict(text: str, steps: list[_Step], consumer: int, places: tuple,
                      state: _State) -> str | None:
    """The verdict on `text` reaching steps[consumer] on its input, read as a heredoc fed
    there is (see _heredoc_verdict): a shell or eval runs it, awk can run or open it."""
    key = _BODY.format(len(state.bodies))
    state.bodies[key] = (False, text)
    return _heredoc_verdict(key, 0, steps[consumer:], "", places, state)


_PATH_VARIABLE = re.compile(
    r"""(?<![\w$])([A-Za-z_]\w*)=((?:"[^"]*"|'[^']*'|[^\s;&|"'])*)""")
_QUOTED_START = re.compile(r"\"[^\"]*\"|'[^']*'")
_QUOTED_PIECE = re.compile(r""""([^"]*)"|'([^']*)'""")
_PATH_VARIABLE_UP_TO_A_CLOSING_QUOTE = re.compile(
    r"""(?<![\w$])([A-Za-z_]\w*)=("[^"]*"|'[^']*'|[^\s;&|]*)""")
_BLANK_OR_OPERATOR = re.compile(r"[\s;&|()<>`]")
_SHELL_SYNTAX = re.compile(r"""[\s;&|()<>`"'\\]+""")
# A loop sets its variable to each word of its list in turn: `for W in a b`, `select W in a b`
# and zsh's `for W (a b)`.
_LOOP_VARIABLE = re.compile(r"(?<![\w$.-])(?:for|select)[ \t]+([A-Za-z_]\w*)[ \t]*"
                            r"(?:[ \t]in[ \t]([^;&|\n()]*)|\(([^;&|\n()]*)\))")


_WHOLE_VARIABLE = re.compile(r"\$(?:\{([A-Za-z_]\w*)\}|([A-Za-z_]\w*))")
# A loop body, a function or a trap can run an assignment after one written below it.
_RUNS_OUT_OF_TEXT_ORDER = re.compile(
    r"(?<![\w$.-])(?:for|foreach|while|until|select|repeat|function|trap)(?![\w.-])|\(\s*\)")


def _names_class(value: str, cwd: str | None) -> bool:
    return any(token_in_class(piece, cwd) for piece in [value, *value.split()])


# Bounds on the values followed: a loop such as `do F=$F$F; done` builds new ones for ever.
_WRITTEN_VALUES_PER_NAME = 256
_BUILT_VALUES_PER_NAME = 16
_LONGEST_FOLLOWED_VALUE = 4096
_COMBINATIONS_PER_ASSIGNMENT = 256
_COMBINATIONS_PER_COMMAND = 2000


class _AssignedValues:
    """The values each name of one command may hold, and in `pairs` the protected paths among
    them. Of a name's paths only the first and the first of the .env class can change a
    verdict, so only those are passed on to its copies, and a long loop list or a chain of
    copies stays cheap to judge. The other values matter only inside a longer one
    (F=env; G=.$F)."""

    def __init__(self, cwd: str | None, flags: bool, split_at_blanks: bool = False):
        self.cwd, self.flags, self.split_at_blanks = cwd, flags, split_at_blanks
        self.pairs: list[tuple[str, str]] = []
        self.paths_by_name: dict[str, list[str]] = {}
        self.values_by_name: dict[str, dict[str, None]] = {}
        self.uses_by_source: dict[str, list[tuple[str, str | None]]] = {}
        self.judged_combinations: set[tuple] = set()

    def _keep_path(self, name: str, path: str) -> bool:
        """True when `path` is one that `name` passes on and did not hold yet."""
        kept = self.paths_by_name.setdefault(name, [])
        if kept and (len(kept) > 1 or _names_class(kept[0], self.cwd)
                     or not _names_class(path, self.cwd)):
            return False
        kept.append(path)
        return True

    def _keep_value(self, name: str, value: str, most: int) -> bool:
        kept = self.values_by_name.setdefault(name, {})
        if value in kept or len(kept) >= most or len(value) > _LONGEST_FOLLOWED_VALUE:
            return False
        kept[value] = None
        return True

    def _is_left_unspelled(self, value: str) -> bool:
        return not self.flags and _is_several_words_with_a_flag(value)

    def _is_path(self, value: str) -> bool:
        return bool(value) and (token_protected(value, self.cwd)
                                or _is_several_words_with_a_flag(value) and any(
                                    token_protected(piece, self.cwd) for piece in value.split()))

    def _path_spelled_by(self, value: str) -> str | None:
        """How `value` is spelled where its name stands, or None when it names no path. With
        split_at_blanks a path among its words counts, as bash splits an unquoted $F."""
        if self._is_path(value):
            return value
        if not self.split_at_blanks:
            return None
        # A quote or an operator inside a value is plain text to the shell, but would be read as
        # syntax once the value is written into the command.
        words = _SHELL_SYNTAX.sub(" ", value).split()
        return " ".join(words) if any(token_protected(word, self.cwd) for word in words) else None

    def assign(self, name: str, written: str, only_copy: bool = False) -> None:
        value = without_outer_quote_characters(written)
        quoted_start = _QUOTED_START.match(written)
        if quoted_start and quoted_start.end() < len(written):
            self.assign(name, quoted_start[0], only_copy)
        if not quoted_start or quoted_start.end() < len(written):
            value = without_quote_characters(value)
        if self._is_left_unspelled(value):
            return
        path = self._path_spelled_by(value)
        if path:
            self.pairs.append((name, path))
            self._keep_path(name, path)
            return
        copied = _WHOLE_VARIABLE.fullmatch(value)
        if copied:
            source = copied[1] or copied[2]
            self.uses_by_source.setdefault(source, []).append((name, None))
            self.pairs += [(name, path) for path in self.paths_by_name.get(source, ())]
            self._copy(source, name)
        elif "$" in value and not written.startswith("'"):
            for source in _names_used(value):
                self.uses_by_source.setdefault(source, []).append((name, value))
            if not only_copy:
                self._build(name, value)
        else:
            self._keep_value(name, value, _WRITTEN_VALUES_PER_NAME)

    def assign_loop_words(self, name: str, listed: str) -> None:
        words = shell_words(listed) or listed.split()    # as the shell reads it
        held = [word for word in words if token_protected(word, self.cwd)]
        in_class = [word for word in held if _names_class(word, self.cwd)]
        for word in dict.fromkeys(held[:1] + in_class[:1]):
            self.pairs.append((name, word))
            self._keep_path(name, word)
        for word in words:
            self._keep_value(name, word, _WRITTEN_VALUES_PER_NAME)

    def _copy(self, source: str, name: str) -> tuple[list[str], bool]:
        """(the paths `name` gains as a copy of `source`, whether it gains anything)."""
        paths = [path for path in self.paths_by_name.get(source, ())
                 if self._keep_path(name, path)]
        values = [value for value in list(self.values_by_name.get(source, ()))
                  if self._keep_value(name, value, _BUILT_VALUES_PER_NAME)]
        return paths, bool(paths or values)

    def _build(self, name: str, written: str) -> bool:
        """Judge `written` with each value of the names in it, and say whether `name` gained
        one. A name that holds nothing known stays as written."""
        known = {source: [*self.paths_by_name.get(source, ()),
                          *self.values_by_name.get(source, ())] for source in _names_used(written)}
        known = {source: values for source, values in known.items() if values}
        if not known:
            return False
        most = int(_COMBINATIONS_PER_ASSIGNMENT ** (1 / len(known)))
        combinations: list[tuple[str, ...]] = [()]
        for values in known.values():
            combinations = [(*combination, value) for combination in combinations
                            for value in values[:most]]
        gained = False
        for combination in combinations:
            judged = (name, written, *zip(known, combination))
            if judged in self.judged_combinations:
                continue
            self.judged_combinations.add(judged)
            if len(self.judged_combinations) > _COMBINATIONS_PER_COMMAND:
                raise Unreadable("more values built from other variables than can be followed",
                                 "write the values out, or split the command")
            chosen = dict(zip(known, combination))
            value = _WHOLE_VARIABLE.sub(
                lambda found, chosen=chosen: chosen.get(found[1] or found[2], found[0]), written)
            if self._is_left_unspelled(value):
                continue
            path = self._path_spelled_by(value)
            if not path:
                gained |= self._keep_value(name, value, _BUILT_VALUES_PER_NAME)
            elif self._keep_path(name, path):
                self.pairs.append((name, path))
                gained = True
        return gained

    def follow_assignments_in_any_order(self) -> None:
        """Pass values on until no name gains one. What a name can gain is bounded, so the work
        grows with the number of assignments and not with its square."""
        sources = list(dict.fromkeys([*self.paths_by_name, *self.values_by_name]))
        while sources:
            source = sources.pop()
            for name, written in self.uses_by_source.get(source, ()):
                if written is None:
                    paths, gained = self._copy(source, name)
                    self.pairs += [(name, path) for path in paths]
                else:
                    gained = self._build(name, written)
                if gained:
                    sources.append(name)


def _is_several_words_with_a_flag(value: str) -> bool:
    pieces = value.split()
    return len(pieces) > 1 and any(piece.startswith("-") for piece in pieces)


def _names_used(value: str) -> list[str]:
    return list(dict.fromkeys(
        braced or plain for braced, plain in _WHOLE_VARIABLE.findall(value)))


def _written_assignments(command: str) -> list[tuple[str, str]]:
    """The assignments in `command`, those inside a quoted piece of a value included. In
    `bash -c A=1';F=$G" ";cat $F'` that piece is script, and in `bash -c 'F=$G'; echo ' '` the
    quote after $G closes the script, so the value is also read up to a piece that holds a
    blank or an operator."""
    assignments = []
    for name, written in _PATH_VARIABLE.findall(command):
        assignments.append((name, written))
        for piece in _QUOTED_PIECE.finditer(written):
            content = piece[1] or piece[2] or ""
            if piece.start() and _BLANK_OR_OPERATOR.search(content):
                assignments.append((name, written[:piece.start()]))
                break
        for piece in _QUOTED_PIECE.finditer(written):
            assignments += _written_assignments(piece[1] or piece[2] or "")
    return assignments


def _first_value_and_first_in_class(values: list[str], cwd: str | None) -> list[str]:
    in_class = next((value for value in values if _names_class(value, cwd)), None)
    return values[:1] + ([in_class] if in_class not in (None, *values[:1]) else [])


def _path_pairs_of_values_up_to_a_closing_quote(command: str, cwd: str | None,
                                                flags: bool) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    values_by_name: dict[str, list[str]] = {}
    for name, value in _PATH_VARIABLE_UP_TO_A_CLOSING_QUOTE.findall(command):
        value = without_outer_quote_characters(value)
        flagged = _is_several_words_with_a_flag(value)
        if flagged and not flags:
            continue
        if value and (token_protected(value, cwd) or flagged and any(
                token_protected(piece, cwd) for piece in value.split())):
            pairs.append((name, value))
            values_by_name.setdefault(name, []).append(value)
            continue
        copied = _WHOLE_VARIABLE.fullmatch(value)
        if copied:
            held = values_by_name.get(copied[1] or copied[2], [])
            copied_values = _first_value_and_first_in_class(held, cwd)
            pairs += [(name, path) for path in copied_values]
            values_by_name.setdefault(name, []).extend(copied_values)
    for name, listed, bracketed in _LOOP_VARIABLE.findall(command):
        listed = listed or bracketed
        held = [word for word in shell_words(listed) or listed.split()
                if token_protected(word, cwd)]
        pairs += [(name, word) for word in _first_value_and_first_in_class(held, cwd)]
    return pairs


def _assigned_path_pairs(command: str, cwd: str | None, flags: bool,
                         only_copies_in_text_order: bool = False,
                         split_at_blanks: bool = False) -> list[tuple[str, str]]:
    assigned = _AssignedValues(cwd, flags, split_at_blanks)
    written_assignments = (_written_assignments(command) if split_at_blanks
                           else _PATH_VARIABLE.findall(command))
    for name, written in written_assignments:
        assigned.assign(name, written, only_copies_in_text_order)
    for name, listed, bracketed in _LOOP_VARIABLE.findall(command):
        assigned.assign_loop_words(name, listed or bracketed)
    if not only_copies_in_text_order and _RUNS_OUT_OF_TEXT_ORDER.search(command):
        assigned.follow_assignments_in_any_order()
    return assigned.pairs


# No reading replaces another, although each knows more than the one before it: a longer value
# can hide the path a shorter one shows, and a value only a later reading finds can make the
# target of a copy look protected, and so allow the copy.
def _readings_of_assigned_paths(command: str, cwd: str | None):
    """The (name, value) pairs of each reading, with the function that spells them."""
    for flags in (False, True):
        yield _path_pairs_of_values_up_to_a_closing_quote(command, cwd, flags), _spell_pairs
    for only_copies_in_text_order, split_at_blanks in ((True, False), (False, False), (False, True)):
        for flags in (False, True):
            pairs = _assigned_path_pairs(command, cwd, flags, only_copies_in_text_order,
                                         split_at_blanks)
            yield pairs, _spell_pairs_where_bash_splits if split_at_blanks else _spell_pairs


def _expand_path_variables(command: str, cwd: str | None,
                           flags: bool) -> tuple[str, list[tuple[str, str]]]:
    """(`command` with $F spelled as its value where the command assigns F a protected path
    (F=.env; cat $F) or a copy of one or a path built from it (G=$F, G=./$F, in any order
    where a loop or a function can run them again), the (name, value) pairs spelled). A value
    that holds several words with a flag among them reaches the program as ONE word under zsh,
    so the flags (an --exclude list) do not apply there, and as separate words under bash,
    where a file among them is read: it is left unspelled without `flags` and spelled with it,
    and the command is judged both ways (see _script_verdict)."""
    pairs = _assigned_path_pairs(command, cwd, flags)
    return _spell_pairs(command, pairs), pairs


def _spell_pairs(text: str, pairs: list[tuple[str, str]]) -> str:
    for name, value in pairs:
        text = re.sub(rf"\$(?:\{{{name}\}}|{name}\b)", lambda _, value=value: value, text)
    return text


_UNSPELLED_DOLLAR = "\ue000"


def _spell_pairs_where_bash_splits(text: str, pairs: list[tuple[str, str]]) -> str:
    """As _spell_pairs, but the $G of F=$G stays: bash does not split there, and
    `F=.env docs` would run docs."""
    def keep_unquoted_names(assignment: re.Match) -> str:
        return re.sub(r"""("[^"]*"|'[^']*')|\$""",
                      lambda piece: piece[1] or _UNSPELLED_DOLLAR, assignment[0])

    kept = _PATH_VARIABLE.sub(keep_unquoted_names, text)
    return _spell_pairs(kept, pairs).replace(_UNSPELLED_DOLLAR, "$")


# zsh's forced redirections: `>! out cat F` runs `cat F`, where bash runs a command `out` with
# a file named `!`. The guard cannot know which shell runs the text, so it judges both.
_FORCED_REDIRECT = re.compile(r"(?:&>>?|>>?&)[|!]|>>?!|>>\|")


def _script_verdict(text: str, cwd: str | None, state: _State,
                    captured: bool = False) -> str | None:
    """A deny reason (or a Notice) for one script run in `cwd`: the command as typed, or a
    heredoc body a shell runs. Raises shell_words.Unreadable for text that cannot be read."""
    notice = None
    for reading in dict.fromkeys((text, _FORCED_REDIRECT.sub(">", text))):
        reason = _reading_verdict(reading, cwd, state, captured)
        if reason and not isinstance(reason, Notice):
            return reason
        notice = notice or reason
    return notice


def _reading_verdict(text: str, cwd: str | None, state: _State,
                     captured: bool) -> str | None:
    command = _read(text, state)
    original = command
    command = normalize_env_get(command)
    if shell_words(command) is None and mentions_class(command):
        return PARSE_MESSAGE
    # An escaped parenthesis is a literal argument (find's grouping), not a subshell.
    command = command.replace("\\(", " ").replace("\\)", " ")
    # A write redirect into a protected file is a write, not a read: drop its target.
    command = _WRITE_REDIRECT.sub(
        lambda m: " " if token_protected(m.group(2), cwd) else m.group(0), command)
    command, rounds = _literal_rounds(command)
    for name, listed, bracketed in _LOOP_VARIABLE.findall(command):
        listed = listed or bracketed
        state.loop_words.setdefault(name, []).extend(shell_words(listed) or listed.split())
    outer = state.spell
    try:
        for binding in loop_bindings(command):      # once per loop word
            bound = bind_names(command, binding)
            judged, notice = [], None
            for found, spell_pairs in _readings_of_assigned_paths(bound, cwd):
                # A spelled name shows one value only, so a name that holds several is also
                # judged with its .env-class value.
                in_class_first = sorted(found, key=lambda pair: not _names_class(pair[1], cwd))
                for pairs in (found, in_class_first):
                    variant = spell_pairs(bound, pairs)
                    if variant in judged:
                        continue
                    judged.append(variant)
                    for name, value in pairs:
                        # Words that only mention a path (MSG="update F docs") would refuse ${MSG:-x}.
                        if token_protected(value, cwd) or _is_several_words_with_a_flag(value):
                            state.path_names.setdefault(name, value)
                    state.spell = lambda body, pairs=pairs, spell_pairs=spell_pairs: spell_pairs(
                        _spell_rounds(body, rounds), pairs)
                    reason = judge(variant, cwd, state, captured)
                    if reason and not isinstance(reason, Notice):
                        return reason
                    notice = notice or reason
            if notice:
                return notice
        notice = None
        for binding in loop_bindings(original):
            reason = git_egress_pass(bind_names(original, binding), cwd)
            if reason and not isinstance(reason, Notice):
                return reason
            notice = notice or reason
        return notice
    finally:
        state.spell = outer


def _loose_verdict(text: str, places: tuple, state: _State) -> str | None:
    """A deny reason for text this guard cannot read as a script: every run of words in it
    is taken as a command, quotes deleted, in each of `places`. That shows every command
    the text could hold, and some it does not."""
    for words in segments(text):
        for here in places if words else ():
            try:
                reason = command_verdict(words, [], here, state)
            except Unreadable as odd:
                reason = UNREADABLE_MESSAGE.format(what=odd.what, instead=odd.instead)
            if reason:
                return reason
        command = strip_prefix(words)
        if command and command[0].rsplit("/", 1)[-1] == "git":
            reason = git_egress_verdict(command[1:], None)     # where it runs: not known
            if reason and not isinstance(reason, Notice):
                return reason
    return None


# A file named env-get that the command itself writes, links or copies into place: the
# target of a redirect, or a word after a writer in the same simple command. Two anchored
# searches per simple command, so a long line costs its length (one pattern spanning
# "writer ... target" costs its square, inside one call no timer can interrupt).
_ENV_GET_TARGET = r"""['"]?(?:[^\s;&|'"]*/)?env-get\b"""
_ENV_GET_REDIRECT = re.compile(r">\s*" + _ENV_GET_TARGET)
_ENV_GET_OPERAND = re.compile(r"\s" + _ENV_GET_TARGET)
_WRITER = re.compile(r"\b(?:tee|cp|mv|ln|install|curl|wget)\b")
_COMMAND_END = re.compile(r"[;&|\n]")


def _writes_env_get(command: str) -> bool:
    if "env-get" not in command:
        return False
    if _ENV_GET_REDIRECT.search(command):
        return True
    for chunk in _COMMAND_END.split(command):
        writer = _WRITER.search(chunk)
        if writer and _ENV_GET_OPERAND.search(chunk, writer.end()):
            return True
    return False


def bash_verdict(command: str, cwd: str, unscanned: bool = False) -> str | None:
    """Why `command` is blocked, or None. A command with more globs than names.GLOB_BUDGET is
    blocked whatever else it holds: past the budget no glob is judged. `unscanned`: no scan
    sees the output (Monitor), so a value env-get hands a command it prints counts too."""
    verdict = _bash_verdict(command, cwd, unscanned)
    return GLOB_BUDGET_MESSAGE if glob_budget_overspent() else verdict


def _bash_verdict(command: str, cwd: str, unscanned: bool = False) -> str | None:
    state = _State()
    state.unscanned = unscanned
    state.traces = unscanned and _traces_anywhere(command)    # no send pass: judge._sent_keys
    state.env_get_written = _writes_env_get(command)
    reset_glob_budget()
    try:
        command = resolve_path_substitutions(command, cwd)
        return _script_verdict(command, cwd, state)
    except Unreadable as odd:
        if not odd.broken:
            return UNREADABLE_MESSAGE.format(what=odd.what, instead=odd.instead)
        # Something is left open: the shell stops there too, after the commands before it.
        if mentions_class(command):
            return PARSE_MESSAGE
        loose = _State()
        loose.unscanned, loose.traces = unscanned, state.traces
        return _loose_verdict(command, (cwd, None), loose)
    except RecursionError:
        return UNREADABLE_MESSAGE.format(what="commands nested too deep to follow",
                                         instead="run the inner command on its own")
