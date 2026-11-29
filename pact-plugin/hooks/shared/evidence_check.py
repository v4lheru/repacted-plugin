"""
Location: pact-plugin/hooks/shared/evidence_check.py
Summary: The slim evidence check `repact accept` runs on a dispatched task: is there a passing
         tcount run whose input tree id equals the worktree's tree as it is now? Plus exact
         acceptance-criterion matching and, for a fix or a feature, a red run first.
         It answers with granular statuses, never one blurred "done":
           inputs_changed    the worktree's tree differs from dispatch.base_tree
           inputs_committed  HEAD holds every input file as it is on disk (what
                             was tested is what ships)
           run_recorded      a passing run of the task since dispatch (required when changed)
           inputs_unchanged  a passing run on the current tree (required when changed)
           checks_passed     each pinned AC has a passing run on the current tree that selects
                             the same tests as its command (acceptance.same_selection)
           red_first         fix and feature only: a failing run, before the first passing run
                             on the current tree, or after it on that tree with the fix switched
                             off by any method (test files identical, other files as the green's
                             except fix files back as at dispatch, and not failing only on test
                             modules that did not load), naming
                             a test file that passing run covers (a dotnet --filter names the
                             .cs files declaring its class, a cargo filter names itself; worker,
                             reporter and build flags never narrow; node setup flags such as
                             --import must match the red's; paths compare relative to the git
                             root, so a run from a sub-directory names the same file)
           needs_human       no tree id (not git, git failed, over content_tree.CHANGED_MAX
                             changed files), no dispatch time, or a config change with no run
         A run is a ledger row with a tree id (tcount stamps it before the run), counted, exit
         0, nothing failed, at least one passed, stamped at or after dispatch.dispatched_at, run
         inside the worktree or on a tree the task held (base_tree or now), and it loaded what
         the tree id covers (`excluded`): a readable command whose targets and
         root/config options lie inside the git root of its directory, no PYTEST_ADDOPTS,
         NODE_OPTIONS, non-empty PYTHONSAFEPATH or VSTest* variable, every PYTHONPATH entry inside that root, and for
         `python -m unittest` a regular module or package inside it for each dotted module name. Tree equality is the whole
         freshness rule: the tree id covers every input file (content_tree.is_input_path),
         named in produced or not, and a commit does not change it.
Used by: shared/ops/evidence.py (the adapter accept and submit call).
Rule ids (shared/rules.py): evidence.no_run, evidence.stale_run, evidence.selection_mismatch,
evidence.red_first_missing, evidence.needs_human, evidence.uncommitted. Known limits: a hand-
written ledger row fakes a run; red_first shows a red run existed, not that the intended
assertion failed, so it says "red run recorded", never "regression proven"; the tree id covers
the git root's input files, not what a run imports from outside it (an editable install of
another checkout, a site-packages copy), nor a test that reads an excluded file (*.md).
"""
from __future__ import annotations

import os
import re
import shlex
from typing import Optional

from shared import acceptance as AC
from shared import content_tree as ct
from shared.check_modes import use_mode
from shared.ledger import _record_time, _run_end, read_runs
from shared.plugin_paths import ledger_path
from shared.runcounts import detect_runner

NO_RUN = "evidence.no_run"
STALE_RUN = "evidence.stale_run"
SELECTION_MISMATCH = "evidence.selection_mismatch"
RED_FIRST = "evidence.red_first_missing"
NEEDS_HUMAN = "evidence.needs_human"
UNCOMMITTED = "evidence.uncommitted"
RULE_IDS = (NO_RUN, STALE_RUN, SELECTION_MISMATCH, RED_FIRST, NEEDS_HUMAN, UNCOMMITTED)
KINDS = ("fix", "feature", "refactor", "config", "docs")
RED_FIRST_KINDS = ("fix", "feature")      # a missing or unknown kind is judged as feature
TREE_ID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
FILES_SHOWN = 5
TCOUNT_HINT = "run `nice -n 19 tcount <test command>` in the worktree after the last edit"
COMMIT_HINT = "commit your work, then rerun tcount"
# Options whose value is a directory or file the runner loads from; `-C dir` or
# `--prefix dir` as two words leave the directory a target, which is checked the same way.
# unittest's -s and -t (and discover's positional start and top) reach here under their long
# names (acceptance._unittest_selection); one under which git tracks no file is a module name
# (_unittest_modules, _tracked_dir).
UNITTEST_DIRS = ("--start-directory", "--top-level-directory")
ROOT_OPTIONS = ("-c", "--rootdir", "--confcutdir", "--config", "--prefix", "--dir", "--directory", "--cwd",
                *UNITTEST_DIRS)
# A dotted unittest target may end in a TestCase class and a method after its module.
UNITTEST_TRAILING = 2
INI_PATH_KEYS = ("pythonpath", "rootdir", "testpaths")   # an ini key whose value is a loaded path
# A run under any of these (or a VSTest* one) selects or imports other tests. PYTHONSAFEPATH (3.11+)
# drops the run's directory from sys.path, so a dotted unittest name loads from site-packages; Python
# reads it only when non-empty (NONEMPTY_ENV), so an empty value excludes nothing.
BARRED_ENV = ("PYTEST_ADDOPTS", "NODE_OPTIONS", "PYTHONSAFEPATH")
NONEMPTY_ENV = ("PYTHONSAFEPATH",)
NOTES_SHOWN = 5
uncommitted_inputs = ct.uncommitted_inputs        # a module name the tests can stand in for


class Verdict:
    """The statuses, the problems (rule, line) that refuse accept, notes, and the runs and tree
    the acceptance record keeps."""

    def __init__(self, tree: Optional[str]):
        self.tree, self.statuses, self.problems, self.notes, self.runs = tree, {}, [], [], []

    def status(self, name: str, state: str, line: str) -> None:
        self.statuses[name] = {"state": state, "line": line}

    def refuse(self, name: str, rule: str, line: str) -> None:
        self.status(name, "fail", line)
        self.problems.append({"rule": rule, "line": line})

    def as_dict(self) -> dict:
        return {"tree": self.tree, "statuses": self.statuses, "problems": self.problems,
                "notes": self.notes, "runs": self.runs}


def _int(run: dict, key: str) -> int:
    value = run.get(key)
    return value if type(value) is int else 0


def is_red(run: dict) -> bool:
    return bool(run.get("count_parsed")) and _int(run, "failed") + _int(run, "errors") > 0


def run_tree(run: dict) -> Optional[str]:
    """The content tree id the run saw: tcount's own (run_tree on a joined hook row), or None."""
    tree = run.get("run_tree") or run.get("tree")
    return tree if isinstance(tree, str) and TREE_ID.fullmatch(tree) else None


def _where(run: dict) -> Optional[str]:
    place = run.get("run_cwd") or run.get("cwd")
    return os.path.realpath(place) if isinstance(place, str) and os.path.isabs(place) else None


def _inside(path: Optional[str], root: str) -> bool:
    return path is not None and (path == root or path.startswith(root.rstrip(os.sep) + os.sep))


def task_runs(runs: list, dispatch: dict, now: str, since: float, notes: Optional[list] = None) -> list:
    """The task's runs, oldest first: a tree id, stamped at or after dispatch, run in the worktree
    or on a tree the task held (its base tree or the current one), and not `excluded`. The
    newest excluded runs, up to NOTES_SHOWN lines in `notes` all told, add a line each to
    `notes` when given, newest first (accept prints the first few); one more line counts the
    older ones left out."""
    root = os.path.realpath(str(dispatch.get("worktree")))
    held = {now, dispatch.get("base_tree")}
    picked = [run for run in runs if isinstance(run, dict) and run_tree(run)
              and (_record_time(run) or 0.0) >= since
              and (_inside(_where(run), root) or run_tree(run) in held)]
    roots: dict = {}
    kept, dropped = [], []
    for run in picked:
        why = excluded(run, roots)
        if why:
            dropped.append((run, why))
        else:
            kept.append(run)
    if notes is not None and dropped:
        newest = sorted(dropped, key=lambda item: _run_end(item[0]) or 0.0, reverse=True)
        room = max(NOTES_SHOWN - len(notes), 0)
        notes.extend(f"run {AC.stem(run)} does not count: {why}" for run, why in newest[:room])
        if len(newest) > room:
            notes.append(f"{len(newest) - room} older run(s) that do not count are not listed")
    return sorted(kept, key=lambda run: _run_end(run) or 0.0)


def run_env(run: dict) -> dict:
    """The selecting variables (acceptance.selecting_env) tcount recorded for the run (run_env on a joined hook row)."""
    env = run.get("run_env") or run.get("env")
    return {k: v for k, v in env.items() if isinstance(v, str)} if isinstance(env, dict) else {}


def _loaded_paths(picked: tuple) -> list:
    """The paths a run's selection loads from: its targets (less a ::node part), the values of
    ROOT_OPTIONS, an attached `-cFILE` included, and each path an -o/--override-ini of an
    INI_PATH_KEYS key names (`-o pythonpath=a b`, `-orootdir=x`)."""
    paths = [target.split("::", 1)[0] for target in picked[2]]
    for option, value in picked[1]:
        if option in ROOT_OPTIONS:
            paths.append(value)
        elif option.startswith("-c") and not option.startswith("--") and len(option) > 2:
            paths.append(option[2:])
        if option in ("-o", "--override-ini") or (option.startswith("-o") and not option.startswith("--")):
            key, _, listed = (value if option in ("-o", "--override-ini") else option[2:]).partition("=")
            if key.strip() in INI_PATH_KEYS:
                paths.extend(listed.split())
    return [path for path in paths if path]


def _plain_path(word: str) -> bool:
    """A unittest target read as a file path (a slash or a .py ending), not a dotted module name."""
    return "/" in word or os.sep in word or word.lower().endswith(".py")


def _tracked_dir(where: str, value: str) -> bool:
    """git tracks at least one file under `value` (read against `where`). A start or top directory
    is judged by what the repository holds, not by what is on disk at accept time: a `mkdir` after
    the run must not turn the module name unittest imported into a repository directory."""
    if not value:
        return False
    listed = ct._git(where, "--literal-pathspecs", "ls-files", "-z", "--", os.path.expanduser(value))
    return bool(listed and listed.strip(b"\0"))


def _dotted_name_unittest_imports_a_file_target_by(target: str, where: str) -> str:
    """The name `python -m unittest` run in `where` imports for a file target, as unittest.main's
    _convert_name builds it: an existing `.py` file (any case) becomes its path relative to the
    run's directory with the slashes read as dots (tests/test_app.py is tests.test_app); an
    absolute path outside that directory, or a target that is not an existing .py file, is
    imported as written, which no module name answers."""
    if not (target.lower().endswith(".py") and os.path.isfile(os.path.join(where, target))):
        return target
    if os.path.isabs(target):
        relative = os.path.relpath(target, os.path.realpath(where))
        if os.path.isabs(relative) or relative.startswith(os.pardir):
            return target
        target = relative
    # Python 3.9's _convert_name does not normalise the path, so there tests/../tests/x.py fails to
    # import and cannot pass; normalising checks the module a unittest that does normalise imports.
    return os.path.normpath(target)[:-3].replace("\\", ".").replace("/", ".")


def _unittest_modules(picked: tuple, where: str) -> tuple:
    """(the selection less its module names, [(module name, trailing parts allowed)]) of a
    `python -m unittest` selection run in `where`. unittest imports a target that is not a file
    path (_plain_path) by its dotted name, a .py file target by the dotted name of its path
    (_dotted_name_unittest_imports_a_file_target_by; the file stays a target, so it is also checked
    to be inside the repository), and a start or top value too unless it is a directory
    (taken as one only when git tracks a file under it, _tracked_dir); sys.path holds the run's
    directory first, so such a name loads from the repository only when a regular module or
    package there answers it (_module_inside)."""
    modules = [(target, UNITTEST_TRAILING) for target in picked[2] if not _plain_path(target)]
    targets = [target for target in picked[2] if _plain_path(target)]
    modules += [(_dotted_name_unittest_imports_a_file_target_by(target, where), 0)
                for target in targets if target.lower().endswith(".py")]
    options = []
    for option, value in picked[1]:
        if option in UNITTEST_DIRS and not _tracked_dir(where, value):
            modules.append((value, 0))
        else:
            options.append((option, value))
    return (picked[0], options, targets), modules


def _named(path: str) -> bool:
    """The last part of `path` is an entry of its parent directory spelled exactly, case included.
    os.path.isfile/isdir match case-insensitively on a case-insensitive disk (macOS default), so a
    committed `Certifi/` would answer `certifi` there, while Python's import compares the exact
    name and loads site-packages certifi instead."""
    parent, name = os.path.split(path)
    try:
        return name in os.listdir(parent or ".")
    except OSError:
        return False


def _package(path: str, top: str) -> bool:
    """`path` is a regular package directory inside the git root `top`: it holds an __init__.py,
    and both the directory and that file are named in exact case (_named)."""
    init = os.path.join(path, "__init__.py")
    return (os.path.isfile(init) and _named(path) and _named(init)
            and _inside(os.path.realpath(init), top))


def _module_inside(where: str, name: str, trailing: int, top: str) -> bool:
    """A regular module or package under `where`, inside the git root `top`, answers the dotted
    `name` (dots read as slashes), with up to `trailing` final parts (a class, a method) left off:
    a file `<x>.py` or a directory `<x>/`, where that directory and every package directory above
    it on the dotted path, from `where` down, holds an __init__.py (_package). Every part matches
    its file or directory name in exact case (_named), as Python's import does.

    A directory without __init__.py is only a namespace portion: Python imports a regular package
    of the same name from anywhere on sys.path (site-packages) before it, so it proves nothing
    about what ran. A repository whose tests live in namespace packages is therefore refused; that
    is the intended safe side (a file target such as tests/test_x.py is imported as tests.test_x
    too, so the fix is an __init__.py on every level)."""
    parts = name.split(".")
    if not all(parts) or any("/" in part or os.sep in part for part in parts):
        return False
    for keep in range(len(parts), max(len(parts) - trailing, 1) - 1, -1):
        packages = [os.path.join(where, *parts[:depth]) for depth in range(1, keep)]
        if not all(_package(path, top) for path in packages):
            continue
        base = os.path.join(where, *parts[:keep])
        if (os.path.isfile(base + ".py") and _named(base + ".py")
                and _inside(os.path.realpath(base + ".py"), top)):
            return True
        if os.path.isdir(base) and _package(base, top):
            return True
    return False


def excluded(run: dict, roots: dict) -> str:
    """Why a run counts for nothing, "" when it counts: its command cannot be read
    (acceptance.selection: a wrapper that changes what runs), it ran under PYTEST_ADDOPTS,
    NODE_OPTIONS, a non-empty PYTHONSAFEPATH or a VSTest* variable, or it loads a target, a root or config option value or a PYTHONPATH entry from
    outside the git root of its directory (the tree id covers that root only), or, for `python -m
    unittest`, it imports a dotted target or start/top module no regular module or package inside
    that root answers (_unittest_modules, _module_inside: it would load from site-packages). `roots` caches the git root
    per directory."""
    picked = AC.selection(_command(run))
    if picked is None:
        return ("its command cannot be read as a test selection (a wrapper option that changes what runs); "
                f"these forms count as the plain command: {AC.COMMAND_FORMS_THAT_COUNT_AS_THE_PLAIN_COMMAND}")
    env = run_env(run)
    barred = [name for name in BARRED_ENV if name in env and (env[name] or name not in NONEMPTY_ENV)]
    barred += sorted(n for n in env if AC.VSTEST_ENV.match(n))
    if barred:
        return f"it ran with {' and '.join(barred)} set, which changes the tests it selects"
    where = _where(run)
    if where not in roots:
        top = ct.work_root(where) if where else None
        roots[where] = os.path.realpath(top) if top else None
    top = roots[where]
    if top is None:
        return "no git repository holds the directory it ran in"
    modules: list = []
    if picked[0] == "unittest":
        picked, modules = _unittest_modules(picked, where)
    for name, trailing in modules:
        if not _module_inside(where, name, trailing, top):
            return (f"it imports {name[:120] or 'an empty name'} as a module, and no regular module or "
                    f"package (__init__.py on every level) of that name is inside its repository {top}")
    entries = env["PYTHONPATH"].split(os.pathsep) if "PYTHONPATH" in env else []
    for path in _loaded_paths(picked) + [entry or "." for entry in entries]:
        if not _inside(os.path.realpath(os.path.join(where, os.path.expanduser(path))), top):
            return f"it loads {path[:120]} from outside its repository {top}"
    return ""


def _command(run: dict) -> str:
    return str(run.get("run_cmd") or run.get("cmd") or "")


def _shown(files: list) -> str:
    more = f" and {len(files) - FILES_SHOWN} more" if len(files) > FILES_SHOWN else ""
    return ", ".join(files[:FILES_SHOWN]) + more


def _changed_since(worktree: str, tree: Optional[str], now: str) -> str:
    files = ct.code_diff(worktree, tree, now) if tree else None
    if files is None:
        return "git could not compare the run's tree with the current one"
    return _shown(files) if files else ("no input file differs between the two tree ids (one was "
                                        "taken by an older tcount or in another checkout): rerun tcount")


# ---------------------------------------------------------------------------
# Which tests a run names (red_first)
# ---------------------------------------------------------------------------

def _norm(path: str) -> str:
    path = path.strip().replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    return path.rstrip("/") or path


# Flags that set workers, resources or build settings, never which tests run: a green that carries
# them selects what it would select without them. The *_VALUE spellings take the next
# word as their value.
_JS_RESOURCE = re.compile(r"--(?:maxWorkers|max-workers|minWorkers|min-workers|pool)(?:=.*)?\Z", re.S)
_JS_RESOURCE_VALUE = ("--maxWorkers", "--max-workers", "--minWorkers", "--min-workers", "--pool")
_JS_RESOURCE_WORD = re.compile(r"[A-Za-z0-9%]+\Z")   # a worker count or pool name; else the flag stays
_JS_RUNNERS = ("vitest", "jest")
_DOTNET_RESOURCE = re.compile(r"(?:-{1,2}|/)(?:m|maxcpucount)(?::\d*)?\Z|--no-build\Z|--no-restore\Z|--nologo\Z"
                              r"|(?:-c|--configuration|-v|--verbosity|-l|--logger)[:=].+\Z", re.I | re.S)
_DOTNET_RESOURCE_VALUE = ("-c", "--configuration", "-v", "--verbosity", "-l", "--logger")
# `-p:Name=Value` sets an MSBuild property; a VSTest* one (VSTestTestCaseFilter) selects tests.
_DOTNET_PROPERTY = re.compile(r"(?:-{1,2}|/)(?:p|property):(.*)\Z", re.I | re.S)
_VSTEST_PROPERTY = re.compile(r"(?:^|[;,])\s*VSTest", re.I)
_DOTNET_FILTER = re.compile(r"--filter[:=](.*)\Z", re.I | re.S)
_DOTNET_PROJECT = re.compile(r".+\.(?:csproj|fsproj|vbproj|sln|slnf|slnx)\Z", re.I)
# One filter term, `Property op value` or a bare value (FullyQualifiedName~value). Grouping,
# negation and escapes are not read: such a filter names no file and selects nothing known.
_FILTER_TERM = re.compile(r"\s*(?:([A-Za-z]+)\s*(=|~)\s*)?([A-Za-z0-9_.+]+)\s*\Z")
# Name is the test method's name (MSTest, NUnit), so it names no class.
_CLASS_PROPERTIES = {"fullyqualifiedname": "FullyQualifiedName", "classname": "ClassName"}
# A type declaration at a line start, after attributes and modifiers (a comment never matches).
_CS_TYPE = re.compile(r"^[ \t]*(?:\[[^\]\n]*\][ \t]*)*(?:(?:public|internal|private|protected|sealed|static"
                      r"|abstract|partial|file|unsafe|new|readonly|ref)\s+)*(?:class|record(?:\s+class)?|struct)"
                      r"\s+@?([A-Za-z_][A-Za-z0-9_]*)", re.M)
_SKIP_DIRS = frozenset(("bin", "obj", ".git", "node_modules"))
CS_FILES_MAX = 5000                      # .cs files read per project directory, at most
CS_BYTES_MAX = 1 << 20                   # bytes read per .cs file


class Target(tuple):
    """A dotnet red's test: (file, class, tail, property, op, group, value). `tail` is the filter
    value after the class segment (a method or its prefix), `group` the canonical text of an
    `&` group (empty for a single term), `value` the term's whole value. Shown as
    `file::Class.tail`."""
    __slots__ = ()

    def __new__(cls, file, klass, tail, prop, op, group, value=""):
        return tuple.__new__(cls, (file, klass, tail, prop, op, group, value))

    file = property(lambda self: self[0])
    klass = property(lambda self: self[1])
    tail = property(lambda self: self[2])
    prop = property(lambda self: self[3])
    op = property(lambda self: self[4])
    group = property(lambda self: self[5])
    value = property(lambda self: self[6])

    def __str__(self) -> str:
        return f"{self.file}::{self.klass}" + (f".{self.tail}" if self.tail else "")


def _js_words(words: list) -> list:
    """A vitest or jest command as `<runner> <args>`: the package-manager words in front, a
    `run` after vitest and the resource flags (with their values) dropped. A flag whose next
    word is not a plain count or name (an option, a path) is kept with it, so the run reads as
    narrowed."""
    runner = next((i for i, word in enumerate(words[:4]) if os.path.basename(word) in _JS_RUNNERS), None)
    if runner is None:
        return words
    rest, kept = iter(words[runner + 1:]), [os.path.basename(words[runner])]
    for index, word in enumerate(rest):
        if index == 0 and kept[0] == "vitest" and word == "run":
            continue
        if word in _JS_RESOURCE_VALUE:
            value = next(rest, None)
            if value is None or not _JS_RESOURCE_WORD.match(value):
                kept += [word] + ([value] if value is not None else [])
        elif not _JS_RESOURCE.match(word):
            kept.append(word)
    return kept


# `node --test`: `--test` itself and the flags below set how a run reports, how many files run at
# once or how long it may take, never which tests run, and are set aside. A setup flag (a module
# loaded first, an export condition, an experimental loader switch) changes how files load: a
# green covers a red only with the same setup flags as the red. Any other flag
# (--test-name-pattern, --test-only, --test-shard, an unknown one) narrows.
_NODE_ALIAS = {"-r": "--require", "-C": "--conditions"}
_NODE_SETUP = ("--import", "--require", "--loader", "--experimental-loader", "--conditions")
_NODE_LOADS = ("--import", "--require", "--loader", "--experimental-loader")   # run in command order
_NODE_SETUP_SWITCH = re.compile(r"--(?:no-)?experimental-(?!test-coverage\Z)[a-z][a-z-]*\Z")
_NODE_VALUE = _NODE_SETUP + ("--test-concurrency", "--test-reporter", "--test-reporter-destination",
                             "--test-timeout", "--test-name-pattern", "--test-skip-pattern", "--test-shard",
                             "--test-isolation")
_NODE_RESOURCE = re.compile(r"--(?:test-force-exit|no-warnings|enable-source-maps|trace-warnings|expose-gc"
                            r"|experimental-test-coverage|test-concurrency=\d+|test-timeout=\d+"
                            r"|test-isolation=(?:process|none)|max-old-space-size=\d+"
                            r"|test-reporter=(?:spec|tap|dot|junit|lcov)|test-reporter-destination=[^=]+)\Z")


def _node_words(words: list) -> list:
    """A `node --test` command with its resource flags dropped and every value flag written as one
    `--name=value` word (`-r x` and `-C x` as --require and --conditions), so a value is never read
    as a target. A value flag with no value, or one whose value starts with `-`, is kept as it is
    and narrows."""
    kept, rest = [words[0]], iter(words[1:])
    for word in rest:
        if word == "--":
            kept += [word, *rest]
            break
        name, eq, value = word.partition("=") if word.startswith("--") else (word, "", "")
        name = _NODE_ALIAS.get(name, name)
        if name in _NODE_VALUE and not eq:
            value = next(rest, None)
            if value is None or value.startswith("-"):
                kept += [word] + ([value] if value is not None else [])
                continue
            word = f"{name}={value}"
        elif eq:
            word = f"{name}={value}"
        if not _NODE_RESOURCE.match(word):
            kept.append(word)
    return kept


def _setup_option(option: tuple) -> bool:
    return option[0] in _NODE_SETUP or bool(_NODE_SETUP_SWITCH.match(option[0]))


def _picked(run: dict) -> Optional[tuple]:
    """acceptance.selection of the run's command with resource flags set aside (vitest, jest,
    node --test)."""
    words = AC.test_words(_command(run))
    if words is None:
        return None
    runner = detect_runner(shlex.join(words))
    if runner in _JS_RUNNERS:
        return AC.selection(shlex.join(_js_words(words)))
    if runner == "node":                 # `--test` stays in the words, so the runner is still read
        picked = AC.selection(shlex.join(_node_words(words)))
        return picked and (picked[0], [option for option in picked[1] if option != ("--test", "")], picked[2])
    return AC.selection(_command(run))


def _setup(run: Optional[dict]) -> Optional[list]:
    """The setup options (node --test) a run carries, in command order (a loader or --import
    runs in that order), or None with no run given."""
    if run is None:
        return None
    picked, words = _picked(run), AC.test_words(_command(run))
    if not picked or picked[0] != "node" or not words:
        return []
    found = []
    for word in _node_words(words)[1:]:
        if word == "--":
            break
        name, _, value = word.partition("=") if word.startswith("--") else (word, "", "")
        if word.startswith("-") and _setup_option((name, value)):
            found.append((name, value))
    return found


# `cargo test [options] [FILTER] [-- libtest options and filters]`. A filter selects every test
# whose path contains it (`--exact`: equals it). Resource options are set aside; a scope option
# (package, target kind, features, profile, manifest) must match; anything else narrows.
_CARGO_VALUE = ("-p", "--package", "--test", "--bench", "--example", "--bin", "-F", "--features",
                "--manifest-path", "-j", "--jobs", "--target", "--target-dir", "--profile", "--color",
                "--message-format", "--exclude", "-Z", "--config")
_CARGO_RESOURCE = ("-j", "--jobs", "--target-dir", "--color", "--message-format", "-q", "--quiet", "-v", "-vv",
                   "--verbose", "--offline", "--locked", "--frozen", "--no-fail-fast", "--timings")
# A plain `cargo test` runs these kinds' tests (lib, bins, integration tests, doc tests), never a
# bench's or an example's, so only a red in these kinds is covered by a green with no kind option.
_CARGO_DEFAULT_KINDS = ("--lib", "--bins", "--bin", "--tests", "--test", "--doc")
_CARGO_KINDS = ("--lib", "--bins", "--bin", "--tests", "--test", "--examples", "--example", "--benches",
                "--bench", "--doc", "--all-targets")
_CARGO_SCOPE = _CARGO_KINDS + ("-p", "--package", "--workspace", "--all", "--exclude", "-F", "--features",
                               "--all-features", "--no-default-features", "--manifest-path", "--release",
                               "--profile", "--target")
_LIBTEST_VALUE = ("--test-threads", "--color", "--format", "--skip", "-Z", "--logfile", "--shuffle-seed")
# Libtest options whose selection is known; a run narrowed by these is covered by one with the same.
_LIBTEST_SELECT = ("--ignored", "--include-ignored", "--skip", "--exclude-should-panic")
_LIBTEST_RESOURCE = ("--test-threads", "--nocapture", "--show-output", "--color", "--format", "-q", "--quiet",
                     "--logfile", "--shuffle", "--shuffle-seed")


class CargoTarget(tuple):
    """A cargo red's test: (repo-relative directory, scope options, filter, exact, the red's own
    narrowing options, its git root)."""
    __slots__ = ()

    def __new__(cls, place, scope, name, exact, narrowing=(), top=None):
        return tuple.__new__(cls, (place, scope, name, exact, tuple(narrowing), top))

    place = property(lambda self: self[0])
    scope = property(lambda self: self[1])
    name = property(lambda self: self[2])
    exact = property(lambda self: self[3])
    narrowing = property(lambda self: self[4])
    top = property(lambda self: self[5])

    def __str__(self) -> str:
        return f"cargo test {self.name}" + (" --exact" if self.exact else "")


def _cargo_options(rest, value_options: tuple, keep: list, filters: list) -> bool:
    """Read options into keep [(name, value)] and positional words into filters; True when a
    word cannot be read (a value option with no value, or one whose value starts with `-`)."""
    for word in rest:
        name, eq, value = word.partition("=") if word.startswith("--") else (word, "", "")
        if name in value_options and not eq:
            value = next(rest, None)
            if value is None or value.startswith("-"):
                return True
        if word.startswith("-"):
            keep.append((name, value))
        else:
            filters.append(word)
    return False


def _cargo(run: dict, cache: dict) -> Optional[dict]:
    """A `cargo test` run read as {top, place, scope, filters, exact, narrowing, unread}, or None
    when it is not one (nextest, another subcommand) or ran outside a git repository. `place` is
    the run's directory relative to its repository `top`; `narrowing` holds, sorted, every option
    other than a resource or scope one, which may select other tests (--skip, --ignored,
    --include-ignored, an unknown flag); `unread` is True when a word cannot be read."""
    words = AC.test_words(_command(run))
    where = _where(run)
    if not words or where is None or os.path.basename(words[0]) != "cargo" or words[1:2] != ["test"]:
        return None
    top = _top(where, cache)
    if top is None:
        return None
    head, tail = words[2:], []
    if "--" in head:
        head, tail = head[:head.index("--")], head[head.index("--") + 1:]
    options, filters, libtest = [], [], []
    unread = _cargo_options(iter(head), _CARGO_VALUE, options, filters)
    unread = _cargo_options(iter(tail), _LIBTEST_VALUE, libtest, filters) or unread
    scope = sorted(option for option in options if option[0] in _CARGO_SCOPE)
    exact = any(name == "--exact" for name, _ in libtest)
    narrowing = [("cargo",) + option for option in options if option[0] not in _CARGO_SCOPE + _CARGO_RESOURCE]
    narrowing += [("libtest",) + option for option in libtest
                  if option[0] not in _LIBTEST_RESOURCE + ("--exact",)]
    return {"top": top, "place": _norm(os.path.relpath(where, top)), "scope": tuple(scope),
            "filters": filters, "exact": exact, "narrowing": tuple(sorted(narrowing)), "unread": unread}


def _covers_cargo(run: dict, red: CargoTarget, cache: dict) -> bool:
    """A passing cargo run covers a cargo red: fully read, the red's own narrowing options and no
    other (none when the red has none: --ignored or --include-ignored select other tests than a
    plain run), and those only libtest selection options whose meaning is known, the same directory of the same repository, the red's scope (or the same scope less its target-kind options when they are all
    kinds a plain `cargo test` runs, which runs more), and no filter or a filter that selects at
    least the red's tests: a plain filter g when g is part of the red's filter, an --exact one
    only the same --exact filter."""
    reading = _cargo(run, cache)
    if reading is None or reading["unread"] or reading["narrowing"] != red.narrowing:
        return False
    if any(option[0] != "libtest" or option[1] not in _LIBTEST_SELECT for option in red.narrowing):
        return False
    if reading["top"] != red.top or reading["place"] != red.place:
        return False
    kinds = [option[0] for option in red.scope if option[0] in _CARGO_KINDS]
    wider = tuple(option for option in red.scope if option[0] not in _CARGO_KINDS)
    if reading["scope"] != red.scope and not (reading["scope"] == wider
                                              and all(kind in _CARGO_DEFAULT_KINDS for kind in kinds)):
        return False
    if not reading["filters"]:
        return not reading["exact"]
    if reading["exact"]:
        return red.exact and red.name in reading["filters"]
    return any(name in red.name for name in reading["filters"])


def _top(where: Optional[str], cache: dict) -> Optional[str]:
    """The real path of the git root holding `where`, cached in `cache`."""
    key = ("top", where)
    if key not in cache:
        top = ct.work_root(where) if where else None
        cache[key] = os.path.realpath(top) if top else None
    return cache[key]


def _repo_rel(where: Optional[str], path: str, cache: dict) -> Optional[str]:
    """`path` (relative to the directory `where`, or absolute) relative to the git root holding
    `where`, or None when there is none or the path lies outside it."""
    top = _top(where, cache)
    if top is None:
        return None
    full = os.path.realpath(os.path.join(where, os.path.expanduser(path)))
    if not _inside(full, top):
        return None
    return _norm(os.path.relpath(full, top))


_GLOB = re.compile(r"[*?\[\]{}]")


def _glob_segment(segment: str) -> str:
    """One glob segment as a regex: any run of `*` matches within the segment (so `**` inside a
    segment is `*`), `?` one character; a wildcard never matches a leading dot."""
    parts = [part for part in re.split(r"(\*+|\?)", segment) if part]
    body = "".join("[^/]*" if part.startswith("*") else "[^/]" if part == "?" else re.escape(part)
                   for part in parts)
    return ("(?!\\.)" if parts and parts[0][0] in "*?" else "") + body


def _glob_match(pattern: str, path: str) -> bool:
    """`path` matches the glob `pattern`: `*` and `?` within one path segment, a whole `**`
    segment any number of whole segments (none starting with a dot). A pattern with a class or a
    brace list matches nothing."""
    if any(mark in pattern for mark in "[]{}") or _GLOB.search(path):
        return False
    segments = pattern.split("/")
    regex = ""
    for index, segment in enumerate(segments):
        last = index == len(segments) - 1
        if segment == "**":
            regex += "(?:(?!\\.)[^/]+/)*(?!\\.)[^/]+" if last else "(?:(?!\\.)[^/]+/)*"
        else:
            regex += _glob_segment(segment) + ("" if last else "/")
    return re.fullmatch(regex, path) is not None


# `node --test` with no target runs the files matching these patterns under its directory
# (node 24: .ts, .mts and .cts too, as type stripping is on), never under node_modules.
_NODE_DEFAULT_FILE = re.compile(r"(?:[^/]*[.\-_]test|test-[^/]*|test)\.[cm]?[jt]s")


def _node_default(path: str) -> bool:
    """`path` (relative to the run's directory) is a file a bare `node --test` runs."""
    parts = path.split("/")
    if path.startswith("../") or any(part.startswith(".") or part == "node_modules" for part in parts):
        return False
    return bool(_NODE_DEFAULT_FILE.fullmatch(parts[-1])) or (
        "test" in parts[:-1] and bool(re.fullmatch(r"[^/]*\.[cm]?[jt]s", parts[-1])))


def _dotnet(run: dict) -> Optional[dict]:
    """A `dotnet test` run read as {projects, filter, narrowed}, or None when the run is not
    one or is a vstest run of a built assembly. `projects` are the absolute project
    directories (the run's directory when none is named); `filter` is the --filter text or
    None; `narrowed` is True when an option other than a resource flag (or a VSTest*
    property, anything after `--`, or a resource flag whose value is missing or starts with
    `-`) may select fewer tests."""
    words = AC.test_words(_command(run))
    where = _where(run)
    if not words or where is None or detect_runner(shlex.join(words)) != "dotnet" or words[1:2] != ["test"]:
        return None
    projects, expr, narrowed, rest = [], None, False, iter(words[2:])
    for word in rest:
        attached = _DOTNET_FILTER.match(word)
        prop = _DOTNET_PROPERTY.match(word)
        if word == "--":
            narrowed = True
            break
        if word.lower().endswith((".dll", ".exe")):
            return None
        if word == "--filter":
            expr = next(rest, "")
        elif attached:
            expr = attached.group(1)
        elif prop:
            narrowed = narrowed or bool(_VSTEST_PROPERTY.search(prop.group(1)))
        elif word in _DOTNET_RESOURCE_VALUE:
            narrowed = narrowed or next(rest, "-").startswith("-")
        elif _DOTNET_RESOURCE.match(word):
            continue
        elif word.startswith("-") or (word.startswith("/") and not os.path.exists(word)):
            narrowed = True
        else:
            path = os.path.realpath(os.path.join(where, word))
            projects.append(os.path.dirname(path) if _DOTNET_PROJECT.match(word) else path)
    return {"projects": projects or [where], "filter": expr, "narrowed": narrowed}


def _classes(folder: str, cache: dict) -> dict:
    """{class name: sorted .cs files declaring it} under `folder` (bin, obj and hidden folders
    skipped; at most CS_FILES_MAX files), cached per folder in `cache`."""
    if folder in cache:
        return cache[folder]
    found: dict = {}
    seen = 0
    for top, dirs, files in os.walk(folder):
        if seen >= CS_FILES_MAX:
            break
        dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS and not d.startswith("."))
        for name in sorted(files):
            if not name.endswith(".cs") or seen >= CS_FILES_MAX:
                continue
            seen += 1
            path = os.path.join(top, name)
            try:
                with open(path, encoding="utf-8", errors="replace") as handle:
                    text = handle.read(CS_BYTES_MAX)
            except OSError:
                continue
            for klass in set(_CS_TYPE.findall(text)):
                found.setdefault(klass, []).append(path)
    cache[folder] = found
    return found


def _filter_groups(expr: str) -> Optional[list]:
    """The --filter text as groups (split on |) of (property, op, value) terms (split on &), or
    None when a term cannot be read (grouping, negation, an escape, odd quoting, empty)."""
    if not expr or any(mark in expr for mark in "()!\\"):
        return None
    groups = []
    for part in expr.split("|"):
        terms = []
        for text in part.split("&"):
            match = _FILTER_TERM.fullmatch(text)
            if not match:
                return None
            name, op, value = match.groups()
            terms.append((name or "FullyQualifiedName", op or "~", value))
        groups.append(terms)
    return groups


def _term_targets(term: tuple, group: str, projects: list, cache: dict) -> list:
    """The Targets a filter term names: the .cs files under the projects that declare the class
    its value's last class segment names (every file of a partial class). [] when the property
    is not one that names a class, or no segment is a declared class."""
    name, op, value = term
    prop = _CLASS_PROPERTIES.get(name.lower())
    if prop is None:
        return []
    segments = [part for part in re.split(r"[.+]", value) if part]
    found = []
    for project in projects:
        declared = _classes(project, cache)
        hits = [index for index, part in enumerate(segments) if part in declared]
        if hits:
            klass = segments[hits[-1]]
            tail = ".".join(segments[hits[-1] + 1:])
            found += [Target(file, klass, tail, prop, op, group, value) for file in declared[klass]]
    return found


def _group_targets(terms: list, projects: list, cache: dict) -> list:
    group = "&".join(sorted(f"{name.lower()}{op}{value}" for name, op, value in terms)) if len(terms) > 1 else ""
    found = []
    for term in terms:
        found += _term_targets(term, group, projects, cache)
    return found


def _dotnet_targets(reading: dict, cache: dict) -> list:
    groups = _filter_groups(reading["filter"]) if reading["filter"] is not None else None
    found = []
    for terms in groups or []:
        found += _group_targets(terms, reading["projects"], cache)
    return found


def test_files(run: dict, nodes: bool = False) -> list:
    """The file part of each target the run's command names (a node id loses its ::part, unless
    `nodes`)."""
    picked = _picked(run)
    found = []
    for target in (picked[2] if picked else []):
        file, mark, node = target.partition("::")
        if target:
            found.append(_norm(file) + (mark + node if nodes else ""))
    return found


def red_targets(run: dict, cache: Optional[dict] = None) -> list:
    """What a red run names: for `dotnet test`, a Target per .cs file its --filter maps to (no
    filter names nothing: the whole project is no test file, and a narrowed run names nothing:
    what else selected its tests is not read); otherwise test_files with node ids."""
    cache = {} if cache is None else cache
    reading = _dotnet(run)
    if reading is not None:
        return [] if reading["narrowed"] else _dotnet_targets(reading, cache)
    words = AC.test_words(_command(run))
    runner = detect_runner(shlex.join(words)) if words else None
    if runner == "dotnet":
        return []                       # a vstest run of a built assembly names no .cs file
    if runner == "cargo":               # a cargo red names its filters; nextest, no filter or an unread word: nothing
        cargo = _cargo(run, cache)
        return [CargoTarget(cargo["place"], cargo["scope"], name, cargo["exact"], cargo["narrowing"], cargo["top"])
                for name in cargo["filters"]] if cargo and not cargo["unread"] else []
    return test_files(run, nodes=True)


def _selects_at_least(green: Target, red: Target) -> bool:
    """The green term selects every test the red term selects. `P~g` contains: any test whose
    P contains the red's value r (`P~r`) or is r (`P=r`) contains g when g is part of r; and a
    test of class C has a FullyQualifiedName that holds C, so `FullyQualifiedName~g` covers a
    ClassName red the same way. `P=v` covers only the same `P=v`, and `ClassName=C` also an
    exact `FullyQualifiedName=C.Method`."""
    if green.op == "~":
        return green.value in red.value and (green.prop == red.prop
                                             or (green.prop, red.prop) == ("FullyQualifiedName", "ClassName"))
    if (green.prop, red.op, green.value) == (red.prop, "=", red.value):
        return True
    method = red.value[len(green.value) + 1:]
    return (green.prop, red.prop, red.op) == ("ClassName", "FullyQualifiedName", "=") \
        and red.value.startswith(green.value + ".") and bool(method) and "." not in method


def _covers_dotnet(run: dict, red: Target, cache: dict) -> bool:
    """A passing dotnet run covers a red Target: it is not narrowed, a project it ran holds the
    red's file, and it has no filter, or a filter group on the red's class file that selects at
    least the red's tests (a single term: _selects_at_least; an `&` group: the same group)."""
    reading = _dotnet(run)
    if reading is None or reading["narrowed"] or not any(_inside(red.file, p) for p in reading["projects"]):
        return False
    if reading["filter"] is None:
        return True
    for terms in _filter_groups(reading["filter"]) or []:
        for green in _group_targets(terms, reading["projects"], cache):
            if green.file != red.file or green.klass != red.klass:
                continue
            if (green.group == red.group) if green.group else _selects_at_least(green, red):
                return True
    return False


def _options_allowed(options: list, setup: Optional[list], own: list) -> bool:
    """A green's options narrow nothing: none at all, or only node setup options (`own`, in
    command order), the same ones as the red's (`setup`), the modules it loads (--import,
    --require, a loader) in the same order; with no red to compare (`setup` None), any setup
    options."""
    if not options:
        return not setup
    if setup is None:
        return all(_setup_option(option) for option in options)
    loads = [option for option in own if option[0] in _NODE_LOADS]
    return list(options) == sorted(setup) and loads == [option for option in setup if option[0] in _NODE_LOADS]


def covers(run: dict, red, root: str, cache: Optional[dict] = None, red_run: Optional[dict] = None,
           ignoring_narrowing_options: bool = False) -> bool:
    """The passing run ran the red target `red` (a file, a file::node id, a dotnet Target or a
    CargoTarget) and selects nothing narrower: no option such as -k, -m or --deselect (resource
    flags such as --maxWorkers or --test-concurrency are set aside; node setup flags such as
    --import must equal the red run's). `ignoring_narrowing_options` skips that option check, so a
    refusal can say which command would have covered the red. A path target is read against the directory of
    `red_run` (the worktree root `root` when none is given) and each of the green's against the
    green's own directory, both relative to their git root, so a run from a sub-directory and
    one from the root name the same file. A run that names the file, a directory above it or a
    glob matching it covers it only with no ::node id among its targets; a node id covers only
    the same node id. No target at all covers it only when the run's directory is `root` (the
    whole suite; for `node --test`, only a red file matching node's default patterns). The red
    and the green must share a git root (a nested repository or submodule is another one)."""
    cache = {} if cache is None else cache
    if isinstance(red, Target):
        return _covers_dotnet(run, red, cache)
    if isinstance(red, CargoTarget):
        return _covers_cargo(run, red, cache)
    picked = _picked(run)
    if picked is None or picked[0] == "cargo":
        return False
    if not ignoring_narrowing_options and not _options_allowed(picked[1], _setup(red_run), _setup(run)):
        return False
    red_picked = _picked(red_run) if red_run is not None else None
    if red_picked is not None and red_picked[0] != picked[0]:
        return False                    # another runner selects files by its own rules
    file, _, node = red.partition("::")
    whole = not any("::" in target for target in picked[2])
    targets = test_files(run, nodes=True)
    where = _where(run)
    red_where = _where(red_run) if red_run is not None else root
    if not targets:
        if where != root or picked[0] != "node":
            return where == root
        full = os.path.realpath(os.path.join(red_where, os.path.expanduser(file))) if red_where else None
        return full is not None and _node_default(_norm(os.path.relpath(full, where)))
    wanted = _repo_rel(red_where, file, cache)
    if wanted is None or _top(red_where, cache) != _top(where, cache):
        return False
    for target in targets:
        path, _, its_node = target.partition("::")
        named = _repo_rel(where, path, cache)
        if named is None:
            continue
        if its_node:
            if node == its_node and named == wanted:
                return True
        elif not whole:
            continue
        elif named in (wanted, ".") or (wanted + "/").startswith(named + "/") or _glob_match(named, wanted):
            return True
    return False


def modules_failed_to_load(run: dict) -> list:
    named = run.get("run_modules_failed_to_load") or run.get("modules_failed_to_load")
    return [module for module in named if isinstance(module, str) and module] if isinstance(named, list) else []


def _dotted_module_key(path_or_module: str) -> str:
    file = path_or_module.partition("::")[0]
    if file.endswith(".py"):
        file = file[:-3]
    return file.replace(os.sep, ".").replace("/", ".").strip(".")


def _names_a_module_that_failed_to_load(target, modules_that_failed_to_load: list) -> bool:
    if not isinstance(target, str):
        return False
    target_key = _dotted_module_key(target)
    if not target_key:
        return False
    for module in modules_that_failed_to_load:
        module_key = _dotted_module_key(module)
        # Either name may hold the other: unittest names only the last part of a module it could not
        # import, pytest names a path from its rootdir, and a red target may be a directory.
        if module_key and (f".{module_key}." in f".{target_key}." or f".{target_key}." in f".{module_key}."):
            return True
    return False


def _why_the_red_is_not_the_fix_switched_off(worktree: str, red_tree: Optional[str], base, now: str) -> str:
    if not red_tree:
        return "it has no tree id"
    if red_tree == now:
        return "it ran on the same inputs as the passing run"
    if not (isinstance(base, str) and TREE_ID.fullmatch(base)):
        return "the dispatch record has no base tree to compare it with"
    fix, to_now, to_base = (ct.code_diff(worktree, a, b) for a, b in ((base, now), (red_tree, now), (red_tree, base)))
    if fix is None or to_now is None or to_base is None:
        return "git could not compare its tree with the current one"
    test_files_that_differ = [path for path in to_now if ct.is_test_path(path)]
    if test_files_that_differ:
        return f"its test files differ from the passing run's ({_shown(test_files_that_differ)})"
    files_outside_the_fix = [path for path in to_now if path not in set(fix)]
    if files_outside_the_fix:
        return f"its non-test files outside the fix differ from the passing run's ({_shown(files_outside_the_fix)})"
    fix_files_unlike_base = [path for path in to_now if path in set(to_base)]
    if fix_files_unlike_base:
        return f"its copy of a fix file matches neither the fix nor base ({_shown(fix_files_unlike_base)})"
    if not to_now:
        return "no input file differs between its tree and the current one, so the fix was not switched off"
    return ""


def _narrowing_options_note(red: dict, targets: list, on_now: list, root: str, cache: dict) -> str:
    for target in targets:
        for green in on_now:
            picked = _picked(green)
            options = " ".join(f"{name} {value}".strip() for name, value in (picked[1] if picked else []))
            if options and covers(green, target, root, cache, red_run=red, ignoring_narrowing_options=True):
                return (f"run {AC.stem(green)} selects with {options[:120]}; the same command without them "
                        f"would cover {target}")
    return ""


def _red_first(verdict: Verdict, kind: str, ours: list, on_now: list, root: str, place: dict,
               base=None) -> None:
    """A red run counts when it ended before the first green (its end stamp, then its ledger
    position `place` by id when the one-second stamps tie), or, after the first green, when it ran
    on the green's inputs with the fix switched off (_why_the_red_is_not_the_fix_switched_off) and
    failed on more than test modules that did not load (modules_failed_to_load; a target naming
    such a module is set aside). A red with no readable end never counts; a green with none comes
    first. Either way a green on the current inputs must cover a test the red names (`covers`:
    the same test selection). The refusal says why the newest red after the green did not count
    and names a green's narrowing options when only they kept it from covering a red."""
    def order(run: dict) -> tuple:
        return (_run_end(run) or 0.0, place.get(id(run), 0))

    reds = [run for run in ours if is_red(run)]
    if kind not in RED_FIRST_KINDS:
        recorded = " (a red run is recorded)" if reds else ""
        verdict.status("red_first", "not_required", f"red-first is not required for a {kind} task{recorded}")
        return
    if not on_now:
        verdict.refuse("red_first", RED_FIRST, f"a {kind} task needs a failing tcount run of its test "
                       "before a passing run on the current inputs, and no passing run is on them")
        return
    first_green = min(order(run) for run in on_now)
    cache: dict = {}
    why_the_newest_red_after_the_green_did_not_count = ""
    narrowing_options_note = ""
    for red in reds:
        if _run_end(red) is None:
            continue
        load_errors: list = []
        after_the_green = order(red) >= first_green
        if after_the_green:
            why = _why_the_red_is_not_the_fix_switched_off(root, run_tree(red), base, verdict.tree)
            load_errors = modules_failed_to_load(red)
            if not why and load_errors and _int(red, "failed") + _int(red, "errors") <= len(load_errors):
                why = (f"its only failures are import or collection errors ({_shown(load_errors)}): make the "
                       "new test fail on an assertion, not on an import or collection error")
            if why:
                why_the_newest_red_after_the_green_did_not_count = f"run {AC.stem(red)} does not count: {why}"
                continue
        targets = [target for target in red_targets(red, cache)
                   if not _names_a_module_that_failed_to_load(target, load_errors)]
        for target in targets:
            if any(covers(green, target, root, cache, red_run=red) for green in on_now):
                how = "on the inputs with the fix reverted" if after_the_green else "before the passing run"
                verdict.status("red_first", "pass", f"red run recorded for {target} {how}")
                return
        narrowing_options_note = narrowing_options_note or _narrowing_options_note(red, targets, on_now, root, cache)
        if after_the_green:
            named = [str(target) for target in targets]
            why = (f"no passing run on the current inputs covers a test it names ({_shown(named)})" if named
                   else f"every test file it names failed to load ({_shown(load_errors)})" if load_errors
                   else "it names no test file")
            why_the_newest_red_after_the_green_did_not_count = f"run {AC.stem(red)} does not count: {why}"
    reasons = "; ".join(part for part in (why_the_newest_red_after_the_green_did_not_count, narrowing_options_note)
                        if part)
    verdict.refuse("red_first", RED_FIRST, f"a {kind} task needs a failing tcount run since dispatch, "
                   "naming a test file a passing run on the current inputs covers, run before that green, "
                   "or after it on the green's inputs with the fix switched off (the same test files, the "
                   "other files as the green's except fix files back as they were at dispatch)"
                   + (f" ({reasons})" if reasons else "") + ". If the green came first: switch the fix off "
                   "with its test files kept (a revert commit, `git checkout <base commit> -- <fix files>`, "
                   "or a stash of the fix files only), run the named test with tcount and see it fail on an "
                   "assertion, not on an import or collection error, then restore the fix. Only if that "
                   "cannot be done, ask the lead for a waiver (`repact accept <id> --waive \"<reason naming "
                   "that red run>\"`; the waiver does not check the run, and unattended it parks the task "
                   "for the owner)")


# ---------------------------------------------------------------------------
# Acceptance criteria (checks_passed)
# ---------------------------------------------------------------------------

def _checks(verdict: Verdict, dispatch: dict, greens: list, on_now: list) -> None:
    pin, why = AC.read_pin(dispatch)
    if why:
        verdict.refuse("checks_passed", NEEDS_HUMAN, f"the dispatch record's {why}")
        return
    if not pin:
        verdict.status("checks_passed", "not_required", "no acceptance criterion is pinned for this task")
        return
    lines = []
    for ident, command in pin.items():
        hits = [run for run in on_now if AC.same_selection(run, command)]
        older = [run for run in greens if AC.same_selection(run, command)]
        if hits:
            lines.append(f"{ident}: run {AC.stem(hits[-1])} passed on the current inputs")
        elif older:
            verdict.problems.append({"rule": STALE_RUN, "line": (
                f"{ident}: the input files changed after its run {AC.stem(older[-1])}: "
                f"{_changed_since(str(dispatch.get('worktree')), run_tree(older[-1]), verdict.tree)}")})
        elif on_now:
            verdict.problems.append({"rule": SELECTION_MISMATCH, "line": (
                f"{ident}: no passing run on the current inputs selects the tests of `{command[:100]}`; "
                f"the newest ran `{_command(on_now[-1])[:100]}`; these forms count as the plain command: "
                f"{AC.COMMAND_FORMS_THAT_COUNT_AS_THE_PLAIN_COMMAND}")})
        else:
            verdict.problems.append({"rule": NO_RUN, "line": (
                f"{ident}: no passing tcount run of `{command[:100]}` on the current inputs")})
    failed = len(pin) - len(lines)
    state = "fail" if failed else "pass"
    verdict.status("checks_passed", state, f"{len(lines)} of {len(pin)} pinned criteria passed"
                   + ("" if failed else ": " + "; ".join(lines))[:600])


# ---------------------------------------------------------------------------
# The check
# ---------------------------------------------------------------------------

def _inputs(verdict: Verdict, dispatch: dict, kind: str, greens: list, on_now: list) -> None:
    worktree = str(dispatch.get("worktree"))
    if not greens:
        if kind == "config":
            verdict.refuse("run_recorded", NEEDS_HUMAN, "a config change with no passing tcount run: "
                           "a human checks it (a schema check, a build or a smoke run), or " + TCOUNT_HINT)
        else:
            verdict.refuse("run_recorded", NO_RUN, "no passing tcount run since dispatch in the "
                           f"worktree or on its current inputs: {TCOUNT_HINT}")
        verdict.status("inputs_unchanged", "fail", "no passing run to compare with the current inputs")
        return
    verdict.status("run_recorded", "pass", f"{len(greens)} passing tcount run(s) since dispatch")
    if on_now:
        verdict.status("inputs_unchanged", "pass", f"run {AC.stem(on_now[-1])} tested the current inputs")
        return
    newest = greens[-1]
    verdict.refuse("inputs_unchanged", STALE_RUN, f"the input files changed after the run "
                   f"{AC.stem(newest)}: {_changed_since(worktree, run_tree(newest), verdict.tree)}; "
                   + TCOUNT_HINT)


def _committed(verdict: Verdict, worktree: str) -> None:
    """inputs_committed: accept closes what HEAD holds, so every input file must
    be committed; a staged, unstaged, untracked or deleted one refuses."""
    files = uncommitted_inputs(worktree)
    if files is None:
        verdict.refuse("inputs_committed", UNCOMMITTED, "git could not list the worktree's uncommitted "
                       f"files: {COMMIT_HINT}")
    elif files:
        verdict.refuse("inputs_committed", UNCOMMITTED, f"input files are not committed ({_shown(files)}), "
                       f"so the branch would not ship what was tested: {COMMIT_HINT}")
    else:
        verdict.status("inputs_committed", "pass", "every input file is committed")


def _pythonpath_notes(verdict: Verdict, on_now: list) -> None:
    for run in on_now[-NOTES_SHOWN:]:
        path = run_env(run).get("PYTHONPATH")
        if path is not None:
            verdict.notes.append(f"run {AC.stem(run)} ran with PYTHONPATH={path[:200]}")


def check(task: dict, runs: Optional[list] = None) -> dict:
    """The verdict on a dispatched task (Verdict.as_dict). `runs` defaults to this machine's
    ledger (shared.ledger.read_runs). Never raises on a malformed task: what it cannot read is a
    needs_human problem, never a pass."""
    meta = task.get("metadata") if isinstance(task, dict) and isinstance(task.get("metadata"), dict) else {}
    dispatch = meta.get("dispatch") if isinstance(meta.get("dispatch"), dict) else {}
    kind = dispatch.get("kind") if dispatch.get("kind") in KINDS else "feature"
    worktree = dispatch.get("worktree")
    now = ct.content_tree(worktree) if isinstance(worktree, str) and os.path.isabs(worktree) else None
    verdict = Verdict(now)
    since = _record_time({"ts": dispatch.get("dispatched_at")})
    if now is None or since is None:
        why = ("the dispatch record has no readable dispatched_at" if now is not None else
               f"the input tree of {worktree!r} has no id (not a git worktree, git failed, or more "
               f"than {ct.CHANGED_MAX} changed input files), so no run can be matched to it")
        verdict.refuse("needs_human", NEEDS_HUMAN, why)
        return _moded(verdict).as_dict()
    if runs is None:
        runs = read_runs(ledger_path(create_dir=False))[0]
    ours = task_runs(runs, dispatch, now, since, verdict.notes)
    greens = [run for run in ours if AC.run_passed(run)]
    on_now = [run for run in greens if run_tree(run) == now]
    verdict.runs = [AC.stem(run) for run in on_now][-20:]
    _pythonpath_notes(verdict, on_now)
    base = dispatch.get("base_tree")
    if base == now:
        verdict.status("inputs_changed", "no", "no input file changed since dispatch")
        line = "no input file changed since dispatch, so no run is required (nothing was verified)"
        verdict.status("run_recorded", "not_required", line)
        verdict.status("inputs_unchanged", "not_required", line)
    else:
        changed = _changed_since(worktree, base if isinstance(base, str) and TREE_ID.fullmatch(base)
                                 else None, now) if base else "the dispatch record has no base tree"
        verdict.status("inputs_changed", "yes", f"changed since dispatch: {changed}")
        _inputs(verdict, dispatch, kind, greens, on_now)
    _committed(verdict, worktree)
    _checks(verdict, dispatch, greens, on_now)
    place = {id(run): run["run_seq"] if type(run.get("run_seq")) is int else seq
             for seq, run in enumerate(runs) if isinstance(run, dict)}
    _red_first(verdict, kind, ours, on_now, os.path.realpath(worktree), place, base)
    return _moded(verdict).as_dict()


def _moded(verdict: Verdict) -> Verdict:
    """checks.json handoff_evidence below 'gate' turns every problem into a note."""
    if verdict.problems and use_mode("handoff_evidence") != "gate":
        verdict.notes += [f"{p['line']} [rule: {p['rule']}] (handoff_evidence is not 'gate')"
                          for p in verdict.problems]
        verdict.problems = []
    return verdict
