"""
Location: pact-plugin/hooks/shared/acceptance.py
Summary: Acceptance criteria against the run ledger: read docs/<feature>/acceptance.md, find the
         ledger runs an AC's HANDOFF citation or command names, and say whether a run passed.
         Reads the ledger through the evidence package's readers (read_runs, _run_key, RUN_STEM),
         unchanged; the AC id grammar and dispositions live in shared/ref_dispositions.py.
Used by: shared/evidence_check.py (a done AC's cited runs, for `repact accept`), shared/ops/dispatch.py (the pin), bin/_front/criteria.py (`repact inspect --acceptance`, the one-screen view).
Both judge a bound AC with `judge`: the newest cited run must pass, run the AC's
command, inside the tree holding the acceptance file, and end after the task's claim. The lead pins
each AC's command at dispatch in metadata.acceptance_pin ({AC id: command}, printed by
`repact inspect --acceptance <file> --pin`); a file line that disagrees with the pin is refused (`pin_problem`),
since the coder's checkout holds the file. "Runs the AC's command" means the same test
selection (`selection`): the same runner, targets and options, compared exactly once the
wrappers (WRAPPERS) and the output-only options (OUTPUT_ONLY) are set aside.

acceptance.md: one criterion per line, `AC-<n>: <criterion> `<command that proves it>``, a list
marker or bold around the id allowed. The command is the line's last backtick span.
"""
from __future__ import annotations

import os
import re
import shlex
from pathlib import Path
from typing import Optional

from shared import ref_dispositions as RD
from shared.ledger import RUN_STEM, _record_time, _run_end, _run_key, read_runs
from shared.plugin_paths import ledger_path
from shared.runcounts import detect_runner
from shell.words import words as _shell_words  # the one reader every guard shares

LINE = re.compile(r"\s*(?:[-*+]\s+)?(?:\*\*)?(AC-\S*?)(?:\*\*)?\s*[:.)]\s+(.*)")
CODE = re.compile(r"`([^`\n]+)`")
MAX_TEXT = 1 << 20
# The wrappers `_unwrap` sets aside run the command after them as it is: a leading `NAME=value`, `tcount`, `rtk [proxy]`,
# `nice [-n N]`, `taskpolicy [options]`, `env NAME=value`, `uv run [uv options]`, `python[3[.N]] -m`, `npx`'s `--no-install`
# (but `python -m unittest` is kept whole: it is the runner, and a bare `unittest` is no command). `uv run --with PKG`
# and `--no-project` only set up the environment and are set aside too (this repo's own test
# recipe). A wrapper option that moves what runs or where (another directory or
# project, an editable or requirements install, an env file; an env option, or an env
# assignment of a selecting variable, see selecting_env) makes the command unreadable:
# selection() gives None and the run counts for nothing.
_PYTHON = re.compile(r"python(?:\d+(?:\.\d+)*)?\Z")
_UV_VALUE = ("-p", "--python", "--extra", "--group", "--with")
_UV_CHANGES = re.compile(r"--(?:directory|project|with-editable|with-requirements|env-file)(?:=.*)?\Z")
_ASSIGNMENT = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=.*", re.DOTALL)
_TASKPOLICY_VALUE = ("-c", "-d", "-g", "-t", "-l", "-p")   # macOS taskpolicy: QoS and I/O tiers
# Environment variables that change which tests run or what they import: tcount
# records them, and a run under the first two never counts (shared/evidence_check.py).
# PYTHONSAFEPATH (3.11+) drops the run's directory from sys.path, so a dotted unittest target
# imports from site-packages instead of the repository.
SELECTING_ENV = ("PYTEST_ADDOPTS", "NODE_OPTIONS", "PYTHONPATH", "PYTHONSAFEPATH")
# MSBuild reads every environment variable as a property, names in any case: a VSTest* one
# (VSTestTestCaseFilter) selects the tests of a `dotnet test`.
VSTEST_ENV = re.compile(r"VSTest", re.I)
# Options that change what a run prints or how soon it stops, never which tests it selects; the
# second list takes a value as the next word (`--tb short`). Every other option must match.
OUTPUT_ONLY = re.compile(r"-[qvsxl]+\Z|--(?:quiet|verbose|no-header|exitfirst|showlocals)\Z"
                         r"|--(?:tb|color|durations|maxfail|numprocesses|junitxml|junit-xml)=")
OUTPUT_VALUE = ("--tb", "--color", "--durations", "--maxfail", "--numprocesses", "-n", "--junitxml", "--junit-xml")
# pytest's `-p no:cacheprovider` only stops the run writing .pytest_cache; every other `-p` plugin
# can change which tests run (`-p no:randomly` reorders them) and stays a selecting option.
PYTEST_CACHE_PLUGIN_OFF = "no:cacheprovider"
COMMAND_FORMS_THAT_COUNT_AS_THE_PLAIN_COMMAND = (
    "a leading VAR=value or env VAR=value (not a variable that selects tests: PYTEST_ADDOPTS, NODE_OPTIONS, "
    "PYTHONPATH, PYTHONSAFEPATH, VSTest*), nice -n N, npx --no-install, pytest's -p no:cacheprovider, "
    "--junitxml=<path>, -q, -v, -x and --maxfail=N")
# `python -m unittest` (its own argparse, read by _unittest_selection). Output-only: -v/--verbose,
# -q/--quiet, -b/--buffer (hold output), -c/--catch (Ctrl-C handling), -f/--failfast (stop at the
# first failure, as pytest's -x), --locals and --durations N. Selecting: -k, and in discovery only
# -p/--pattern, -s/--start-directory, -t/--top-level-directory; any option unittest does not know.
UNITTEST_SHORT_OUTPUT = "vqbcf"
UNITTEST_SHORT_VALUE = {"k": "-k"}
UNITTEST_DISCOVER_SHORT = {"p": "--pattern", "s": "--start-directory", "t": "--top-level-directory"}
UNITTEST_LONG_OUTPUT = ("--verbose", "--quiet", "--buffer", "--catch", "--failfast", "--locals")
UNITTEST_LONG_VALUE = ("--durations",)
UNITTEST_DISCOVER_LONG = ("--pattern", "--start-directory", "--top-level-directory")
# Discovery is unittest's mode when the first word after `-m unittest` is `discover`, in any case
# (unittest.main compares argv[1].lower()); its positionals are, in order, the start directory, the
# pattern and the top-level directory. The mode reads as this option pair, never as a target.
UNITTEST_DISCOVER = ("discover", "")
UNITTEST_POSITIONALS = ("--start-directory", "--pattern", "--top-level-directory")
# pytest stores -k and -m (a repeat replaces the earlier value), while unittest's -k and pytest's
# --deselect, --ignore and -p add up, so only these keep their last value before two runs compare.
PYTEST_OPTIONS_WHERE_THE_LAST_VALUE_WINS = ("-k", "-m")
# pytest's report option: `-rfE` or `-r fE`. For node and mocha `-r` loads a module.
_PYTEST_REPORT = re.compile(r"-r[fEsxXpPaAN]+\Z")
_PYTEST = ("pytest", "py.test")
_SHELLS = ("sh", "bash", "zsh", "dash", "ksh")
_INLINE_RUNNERS = ("node", "bun", "deno")    # detect_runner can name these with inline code given
_INLINE_FLAGS = ("-e", "--eval", "-p", "--print")
# Selection options whose value is the next word: `-k expr` is one (option, value) pair.
VALUE_OPTIONS = ("-k", "-m", "-c", "-p", "-o", "--deselect", "--ignore", "--ignore-glob", "--rootdir",
                 "--confcutdir", "--override-ini", "--exclude", "-t", "--testNamePattern", "--config",
                 "-run", "-tags", "-r", "--require", "--import")
PIN_KEY = "acceptance_pin"
PIN_RULE = "acceptance.pin"
PIN_MARK = "the lead's pin"   # in every pin refusal line, so the reason gains PIN_THROUGH
PIN_THROUGH = ("The lead reviews the change to the acceptance file and re-pins it: `repact inspect --pin --acceptance "
               "<acceptance.md>` prints the {AC id: command} map for metadata.acceptance_pin.")


def parse_criteria(text: str) -> tuple[list[dict], list[str]]:
    """([{id, line, criterion, command}], [ignored id-like starts]) in file order. A line whose id
    is not an AC id (AC-0, a fullwidth digit) is ignored and named; a duplicate is kept and flagged
    by the caller."""
    found, ignored = [], []
    for number, raw in enumerate(text[:MAX_TEXT].splitlines(), 1):
        match = LINE.match(raw)
        if not match:
            continue
        ident, rest = match.groups()
        if not RD.is_ac(ident):
            ignored.append(ident[:20])
            continue
        spans = CODE.findall(rest)
        found.append({"id": ident, "line": number, "command": spans[-1].strip() if spans else "",
                      "criterion": CODE.sub("", rest).strip()})
    return found, ignored


def selecting_env(name: str) -> bool:
    """The environment variable changes which tests run or what they import: a SELECTING_ENV
    name or a VSTest* one (VSTEST_ENV). tcount records these."""
    return name in SELECTING_ENV or bool(VSTEST_ENV.match(name))


def _unwrap(words: list[str]) -> Optional[list[str]]:
    """The words less the leading wrappers (NAME=value, tcount, rtk, nice, taskpolicy, env, uv run,
    python -m) and npx's --no-install, or None when a wrapper changes what runs (see _UV_CHANGES and
    SELECTING_ENV)."""
    while words and (assigned := _ASSIGNMENT.match(words[0])):
        if selecting_env(assigned.group(1)):
            return None
        words = words[1:]
    while words:
        head = os.path.basename(words[0])
        if head == "tcount":
            words = words[1:]
        elif head == "rtk":
            words = words[2:] if words[1:2] == ["proxy"] else words[1:]
        elif head == "nice":
            words = words[3:] if words[1:2] == ["-n"] else words[2:] if re.fullmatch(
                r"-n?-?\d+", "".join(words[1:2])) else words[1:]
        elif head == "taskpolicy":
            words = words[1:]
            while words and words[0].startswith("-"):
                words = words[2:] if words[0] in _TASKPOLICY_VALUE else words[1:]
        elif head == "env":
            words = words[1:]
            while words and (assigned := _ASSIGNMENT.match(words[0])):
                if selecting_env(assigned.group(1)):
                    return None
                words = words[1:]
            if words and words[0].startswith("-"):
                return None
        elif head == "uv" and words[1:2] == ["run"]:
            words = words[2:]
            while words and words[0].startswith("-"):
                if _UV_CHANGES.match(words[0]):
                    return None
                words = words[2:] if words[0] in _UV_VALUE else words[1:]
        elif head == "npx" and words[1:2] == ["--no-install"]:
            return [words[0], *words[2:]]
        elif _PYTHON.match(head) and words[1:2] == ["-m"]:
            if words[2:3] == ["unittest"]:
                return words     # the runner is `python -m unittest` itself: a bare `unittest` is no command
            words = words[2:]
        else:
            return words
    return words


def _runs_tests(words: list[str]) -> bool:
    """The first word is a test runner (runcounts.detect_runner, read by its base name, or py.test)
    and no word hands a shell or an interpreter code inline (`sh -c`, `node -e`): what such a run
    does is not in its words."""
    head = os.path.basename(words[0])
    if head in _SHELLS:
        return False
    if head in _INLINE_RUNNERS and any(word.split("=", 1)[0] in _INLINE_FLAGS for word in words[1:]):
        return False
    return head in _PYTEST or detect_runner(shlex.join([head, *words[1:]])) is not None


def test_words(command: str) -> Optional[list[str]]:
    """The words of a test command less its wrappers, or None when it cannot be split, a wrapper
    changes what runs, or it runs no test runner (shared/evidence_check.py reads dotnet and
    vitest options from these)."""
    split = _shell_words(command)
    words = _unwrap(split) if split is not None else None
    return words if words and _runs_tests(words) else None


def _is_unittest(words: list[str]) -> bool:
    """The words (as _unwrap leaves them) run `python[3[.N]] -m unittest`."""
    return bool(_PYTHON.match(os.path.basename(words[0]))) and words[1:3] == ["-m", "unittest"]


def _target(word: str) -> str:
    word = word[2:] if word.startswith("./") else word
    return word.rstrip("/") or word


def _unittest_long(word: str, discovery: bool) -> tuple[str, Optional[str]]:
    """(the long option a `--name[=value]` word names, its attached value or None). unittest's
    argparse takes a unique prefix of a long option (`--start` is --start-directory), so a
    prefix is expanded the same way, among the options of the mode (`discovery`: -p, -s and -t
    exist there only); anything else stays as written."""
    name, equals, value = word.partition("=")
    longs = (*UNITTEST_LONG_OUTPUT, *UNITTEST_LONG_VALUE, *(UNITTEST_DISCOVER_LONG if discovery else ()))
    known = [option for option in longs if option.startswith(name)]
    name = name if name in known else known[0] if len(known) == 1 else name
    return name, value if equals else None


def _keep_only_the_last_value_of_each(options: list, single_value_option_names) -> list:
    """`options` in word order without the earlier pairs of each option named in
    `single_value_option_names`, since the runner keeps only the last value of those."""
    kept = []
    for index, (name, value) in enumerate(options):
        if name in single_value_option_names and any(later[0] == name for later in options[index + 1:]):
            continue
        kept.append((name, value))
    return kept


def _unittest_selection(args: list[str]) -> tuple:
    """("unittest", sorted (option, value) pairs, targets) of the arguments after `python -m
    unittest`, read by role the way unittest.main reads them. A first word `discover` (any case)
    is discovery: UNITTEST_DISCOVER joins the options, -p, -s and -t select there under their
    long names, and the positionals map in order to --start-directory, --pattern and
    --top-level-directory (UNITTEST_POSITIONALS), so `discover tests x.py` carries the pattern
    x.py as an option, never as a target; a fourth positional stays a ("discover", word) pair.
    -p, -s and -t share one place each with their positional, so of each only the word given last
    counts (`-p a.py -p b.py` is pattern b.py, `-p b.py tests a.py` is pattern a.py), as
    unittest's argparse reads them. Otherwise every positional is a module or file target, and -p, -s and -t are options unittest
    does not know there (argparse refuses them), kept as written. Either way short flags may
    cluster (`-vb`), a value may be attached (`-stests`, `-vstests`, `--pattern=x`) or the next
    word, a long option may be a unique prefix; output-only options (UNITTEST_SHORT_OUTPUT,
    UNITTEST_LONG_OUTPUT, --durations N) are set aside, -k selects and is kept, and any other
    option stays as written, a selecting one. A start or top directory is a path or module
    evidence_check checks stays in the repository."""
    discovery = bool(args) and args[0].lower() == "discover"
    positional_marker = None
    options = []
    rest = iter(args[1:] if discovery else args)
    shorts = {**UNITTEST_SHORT_VALUE, **(UNITTEST_DISCOVER_SHORT if discovery else {})}
    for word in rest:
        if word == "--":
            options.extend((positional_marker, after) for after in rest)
        elif word.startswith("--"):
            name, value = _unittest_long(word, discovery)
            if name in UNITTEST_LONG_OUTPUT:
                continue
            if name in UNITTEST_LONG_VALUE or (discovery and name in UNITTEST_DISCOVER_LONG):
                value = next(rest, "") if value is None else value
                if name != "--durations":
                    options.append((name, value))
            else:
                options.append((name, value or ""))
        elif word.startswith("-") and len(word) > 1:
            for index, letter in enumerate(word[1:], 1):
                if letter in UNITTEST_SHORT_OUTPUT:
                    continue
                if letter in shorts:
                    value = word[index + 1:] or next(rest, "")
                    options.append((shorts[letter], value))
                else:
                    options.append((word, ""))
                break
        else:
            options.append((positional_marker, word))
    if not discovery:
        targets = [_target(word) for name, word in options if name is positional_marker]
        return "unittest", sorted(pair for pair in options if pair[0] is not positional_marker), targets
    options_with_positional_roles, positionals_seen = [UNITTEST_DISCOVER], 0
    for name, word in options:
        if name is positional_marker:
            name = UNITTEST_POSITIONALS[positionals_seen] if positionals_seen < len(UNITTEST_POSITIONALS) \
                else UNITTEST_DISCOVER[0]
            positionals_seen += 1
        options_with_positional_roles.append((name, word))
    return "unittest", sorted(_keep_only_the_last_value_of_each(options_with_positional_roles,
                                                                UNITTEST_DISCOVER_LONG)), []


def selection(command: str) -> Optional[tuple]:
    """(runner, sorted (option, value) pairs, targets) of a test command, or None when it cannot be
    split (an open quote) or names nothing. Wrappers, OUTPUT_ONLY options and pytest's
    `-p no:cacheprovider` are set aside; of pytest's -k and -m only the last value counts, as pytest
    reads them; a target loses a leading `./` and a trailing `/`. `python -m unittest` reads as runner
    `unittest` with its own options (_unittest_selection): discovery is the ("discover", "") option
    pair and its start, pattern and top are options, never targets."""
    words = test_words(command)
    if words is None:
        return None
    if _is_unittest(words):
        return _unittest_selection(words[3:])
    pytest = os.path.basename(words[0]) in _PYTEST
    options, targets, rest = [], [], iter(words[1:])
    for word in rest:
        if word in OUTPUT_VALUE or (pytest and word == "-r"):
            next(rest, None)
        elif OUTPUT_ONLY.match(word) or (pytest and _PYTEST_REPORT.match(word)):
            continue
        elif pytest and word == "-p" + PYTEST_CACHE_PLUGIN_OFF:
            continue
        elif word in VALUE_OPTIONS:
            value = next(rest, "")
            if not (pytest and word == "-p" and value == PYTEST_CACHE_PLUGIN_OFF):
                options.append((word, value))
        elif word.startswith("-"):
            name, _, value = word.partition("=") if word.startswith("--") else (word, "", "")
            options.append((name, value))
        else:
            word = word[2:] if word.startswith("./") else word
            targets.append(word.rstrip("/") or word)
    if pytest:
        options = _keep_only_the_last_value_of_each(options, PYTEST_OPTIONS_WHERE_THE_LAST_VALUE_WINS)
    return os.path.basename(words[0]), sorted(options), targets


def ledger_runs(path: Optional[os.PathLike] = None) -> Optional[list[dict]]:
    """Every run in the ledger (read_runs), or None when the ledger is absent or unreadable."""
    target = Path(path) if path else ledger_path(create_dir=False)
    if not target.is_file() or not os.access(target, os.R_OK):
        return None
    return read_runs(target)[0]


def runs_for(citation: str, runs: list[dict]) -> list[dict]:
    """The ledger runs a cited log stem names; a short stem (no date) matches on clock and pid."""
    match = RUN_STEM.search(citation)
    if not match:
        return []
    date, clock, pid = match.groups()
    return [run for run in runs if (key := _run_key(run))
            and key[1] == clock and key[2] == pid and (date is None or key[0] == date)]


def _count(record: dict, key: str) -> Optional[int]:
    value = record.get(key, 0)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def run_passed(record: dict) -> bool:
    """A counted run with exit 0, no failure or error, and at least one test passed."""
    counts = [_count(record, key) for key in ("passed", "failed", "errors", "exit_code")]
    return bool(record.get("count_parsed")) and None not in counts and counts[0] > 0 \
        and counts[1] == counts[2] == counts[3] == 0


def _command(record: dict) -> str:
    return str(record.get("run_cmd") or record.get("cmd") or "")


def same_selection(record: dict, command: str) -> bool:
    """The run selected the tests `command` selects: the same runner and options, and its targets
    pair one to one with the command's (a relative target also matches an absolute path ending in
    `/<target>`)."""
    want, got = selection(command), selection(_command(record))
    if not want or not got or want[:2] != got[:2] or len(want[2]) != len(got[2]):
        return False
    left = list(got[2])
    for target in want[2]:
        hit = next((word for word in left if word == target or (os.path.isabs(word) and not os.path.isabs(target)
                                                               and word.endswith("/" + target))), None)
        if hit is None:
            return False
        left.remove(hit)
    return True


def _inside(record: dict, root: Optional[str]) -> bool:
    """The run's directory (tcount's own cwd, else the hook's) lies in `root`; any when root is None."""
    if root is None:
        return True
    cwd = record.get("run_cwd") or record.get("cwd")
    if not isinstance(cwd, str) or not os.path.isabs(cwd):
        return False
    real = os.path.realpath(cwd)
    return real == root or real.startswith(root.rstrip(os.sep) + os.sep)


def runs_of(command: str, runs: list[dict], root: Optional[str]) -> list[dict]:
    """The runs, oldest first, of the same selection as `command` (same_selection), run inside
    `root` when one is given."""
    picked = [run for run in runs if same_selection(run, command) and _inside(run, root)]
    return sorted(picked, key=lambda run: _record_time(run) or 0.0)


def judge(ids: list[str], runs: list[dict], command: str, root: Optional[str],
          since: Optional[float]) -> tuple[Optional[dict], str]:
    """(the newest cited run, "" when it closes the AC, else why not) for an AC bound to its
    acceptance line. A cited id the ledger lacks gives (None, why). Only the newest cited run is
    judged, so an older passing run cannot stand beside a newer failing one. `since` None skips
    the claim check (the caller notes it)."""
    absent = [run_id for run_id in ids if not runs_for(run_id, runs)]
    if absent:
        return None, f"run {', '.join(absent[:3])} is not in this machine's run ledger"
    hits = [run for run_id in ids for run in runs_for(run_id, runs)]
    if not hits:
        return None, "no cited run"
    newest = max(hits, key=lambda run: _run_end(run) or 0.0)
    label = stem(newest)
    if not run_passed(newest):
        return newest, f"newest cited run {label} did not pass"
    if not same_selection(newest, command):
        return newest, (f"newest cited run {label} does not run the AC command `{command[:120]}`: it ran "
                        f"`{_command(newest)[:120]}`, another test selection")
    if not _inside(newest, root):
        return newest, f"newest cited run {label} ran outside the task's tree {root}"
    end = _run_end(newest)
    if since is not None and (end is None or end <= since):
        return newest, f"newest cited run {label} ended before the task was claimed"
    return newest, ""


def read_criteria(path: Path) -> Optional[dict]:
    """{AC id: item} of an acceptance file (first line per id wins), or None when it cannot be read."""
    try:
        if not path.is_file() or path.stat().st_size > MAX_TEXT:
            return None
        text = path.read_text(encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        return None
    items: dict = {}
    for item in parse_criteria(text)[0]:
        items.setdefault(item["id"], item)
    return items


def make_pin(items: dict) -> dict:
    """The pin of an acceptance file's criteria: {AC id: command}."""
    return {ident: item["command"] for ident, item in items.items()}


def read_pin(metadata) -> tuple[Optional[dict], str]:
    """(the lead's pin, "") from a task's stored metadata; (None, "") with no pin; ({}, why) when
    the value is not an {AC id: command} map, which the caller refuses."""
    value = metadata.get(PIN_KEY) if isinstance(metadata, dict) else None
    if value is None:
        return None, ""
    if not isinstance(value, dict) or not all(isinstance(key, str) and isinstance(command, str)
                                              for key, command in value.items()):
        return {}, f"metadata.acceptance_pin, {PIN_MARK}, is not an {{AC id: command}} map"
    return value, ""


def pin_problem(ident: str, item: Optional[dict], pin: dict) -> str:
    """Why the acceptance file's line for `ident` disagrees with the lead's pin, else ""."""
    if ident not in pin:
        return f"not in {PIN_MARK} (metadata.acceptance_pin)"
    if item is None:
        return f"gone from the acceptance file, though {PIN_MARK} holds it"
    if item["command"].split() != pin[ident].split():
        return (f"its command in the acceptance file is `{item['command'][:80]}`, {PIN_MARK} says "
                f"`{pin[ident][:80]}`")
    return ""


def resolve_file(named, cwd) -> Optional[Path]:
    """metadata.acceptance as a path: absolute as given, else relative to the repository holding
    `cwd` (the writer's checkout). None when it is not a usable string or no base is known."""
    if not isinstance(named, str) or not named.strip() or len(named) > 4096 or "\x00" in named:
        return None
    path = Path(named.strip()).expanduser()
    if not path.is_absolute():
        base = project_root(Path(cwd)) if isinstance(cwd, str) and os.path.isabs(cwd) else None
        if base is None:
            return None
        path = Path(base) / path
    return Path(os.path.realpath(path))


def project_root(path: Path) -> Optional[str]:
    """The nearest directory at or above `path` holding `.git` (a file in a linked worktree)."""
    for folder in [path, *path.parents]:
        if (folder / ".git").exists():
            return os.path.realpath(folder)
    return None


def stem(record: dict) -> str:
    key = _run_key(record)
    return f"{key[0]}T{key[1]}Z-{key[2]}" if key and key[0] else (f"{key[1]}Z-{key[2]}" if key else "-")
