"""
Location: pact-plugin/hooks/bypass_allow.py
Summary: Opt-in auto-answer for routine permission prompts in a bypassPermissions session
    (CC-32). Since Claude Code 2.1.326 bypass mode still prompts for some Bash commands and
    file paths; with REPACT_BYPASS_AUTO_ALLOW=1 this answers allow for the calls on a
    known-safe list. Every other call keeps its prompt.
Used by: hooks/unattended_prompt_gate.py (auto_allow, after the unattended deny), so it
    runs through hooks/dispatch.py PermissionRequest. Tested by
    tests/test_bypass_auto_allow.py.

An allowlist: allowed(payload) returns the journal label of the call (a Bash command's
program word, "" for a file tool) only when the call is positively known safe, else None.
Gates first: the env switch is exactly "1", permission_mode is exactly
"bypassPermissions", the tool is one of Bash, Edit, Write, MultiEdit, NotebookEdit, Read,
Grep, Glob, and tool_input has exactly the expected keys and types. Any doubt, exception
or guard that would speak gives None.

Roots. The project root is CLAUDE_PROJECT_DIR and the worktree root is PACT_WORKTREE_PATH,
each only when it is not HOME, a parent of HOME, "/" or a dot-folder directly under HOME;
the worktree counts only when it is absolute, exists, has the project's git common dir and
is a real linked worktree (its .git file names a folder under the common dir's worktrees/
whose gitdir file points back at it), and one that is set but fails these leaves no
project or worktree root at all. Read roots add this session's scratchpad, the TMPDIR root
(outside the per-UID Claude tree; never HOME, a parent of HOME, "/" or any folder directly
under HOME) and this plugin's own real root. Paths are compared by real path, casefolded,
and anything under /.vol or /System/Volumes/Data is never inside a root. A path with a ".."
segment must be inside a root both ways it can resolve: by real path, and with ".." cut
from the text first (as the Read tool, Node and the shell's cd do).

Known safe:
- Read: a path inside a read root that is no .env-class or credential file, no shell
  history, no railway, gh or op config, nothing in the Claude config dir (outside this
  plugin), no dotfile or dot-directory directly under HOME (outside the project or
  worktree), nothing in the Claude desktop app's folder, no git config file (.git/config,
  config.worktree, or the config beside a git dir's HEAD), and no hard-linked file outside
  the project, worktree and plugin, as written and resolved, in any letter case.
- Grep: the same checks, the .env exclusion already in its glob (env_guard's PreToolUse
  rewrite has run), and a folder is walked entry by entry: any private name the exclusion
  does not leave out, or more than _TREE_WALK_ENTRY_BOUND entries, keeps the prompt. The
  tool's own .git, .svn, .hg, .bzr, .jj and .sl exclusions are left out of the walk only
  when no positive glob in the call could match the name.
  Glob: a root with the same checks and a pattern with no ".." or protected name.
- Edit, Write, MultiEdit, NotebookEdit: a resolved path inside the project root (and the
  worktree root when one counts), never under .git, .claude, .husky, .vscode, .cursor,
  .githooks, .devcontainer or .github/workflows, never a shell rc file, .mcp.json,
  .gitconfig, .gitattributes, .envrc, .pre-commit-config.yaml, pytest.ini, CLAUDE.md,
  CLAUDE.local.md, AGENTS.md or LaunchAgents, not a hard link, and nothing settings_guard
  or worktree_guard would refuse.
- Bash: never with dangerouslyDisableSandbox set. Every simple command at every nesting
  level (bash/sh/zsh -c and eval payloads, $( ) and backticks, xargs, find -exec, env,
  command, nice, time, timeout, rtk, tcount, uv run) is a literal program from _READERS,
  _PRINTERS, git's read-only subcommands, git add/commit (only when git_commit_check
  passes the command cleanly), or a test or build runner, with only the flags allowed
  below. A long option is judged the way the program reads it: where getopt_long, git or
  pnpm accept an unambiguous prefix, a prefix of a refused name is refused too. A path
  attached to an option (--opt=path, -fpath) passes the same read checks as a plain one.
  A reader runs only in a working directory inside a read root, and rg walks every
  folder it searches the way Grep does, including folders an unquoted glob names. The rg
  walk leaves out hidden (dot-named) entries only when rg itself would skip them: no
  option that turns hidden on, no positive glob or type selection, no environment
  assignment in the command, RIPGREP_CONFIG_PATH unset in the hook's own environment, and
  no `!` line in an ignore file rg reads (.gitignore, .ignore, .rgignore in the folder or
  above it, info/exclude, the global git excludes file) that could match the name; when any
  of that fails or a file cannot be read for sure, hidden entries are walked too. A hidden
  path named on the command line is judged by the path rules. git and every runner work
  only with a working
  directory, and every path argument, inside the project or worktree root, and a
  runner's words are all literal (no substitution or xargs input). The working directory
  is known only when the command changes none, or when every change is a plain
  `cd <literal folder>` link at the top level of an && chain before the call, to an
  existing folder inside a read root, with no ".." segment, no top-level subshell or
  compound command before it and no substitution anywhere in the command; any other cd,
  pushd or popd keeps the prompt for the whole command. git -C applies to that one git
  call. zsh runs the Bash tool, so an unquoted ** or a word starting with = keeps the
  prompt. Assignments only to _SAFE_ASSIGN names; $ only for
  HOME, TMPDIR, USER, PWD, $? and for-loop names; a write redirect only to /dev/null or a
  resolved path in TMPDIR or this session's own scratchpad (none elsewhere in the
  per-UID Claude tree, never onto a hard link, and through the same protected-name list
  as a project write); no /dev/tcp or /dev/udp redirect; package installs by registry
  name only, never a URL, VCS, file or path spec, another index or --ignore-scripts.
  Inline interpreter code, process substitution, case, functions and arithmetic are
  never known safe.

Known limits: a runner still runs the repository's own code (its tests, Makefile, package
scripts, build files); a git pathspec is a glob the hook does not expand; Glob, ls and find
list names without reading the files they match. An rg config file or XDG_CONFIG_HOME set
only in the Bash tool's shell profile is not visible to the hook. rg's skipping of ignored
files that are not hidden is not modelled, so the walk checks more than rg searches; a
project file named config in a folder that holds HEAD, objects or commondir keeps its
prompt.
label(payload) and active(payload) feed the not-allowed journal row.
"""

from __future__ import annotations

import contextlib
import fnmatch
import glob
import io
import json
import os
import re
import subprocess
import sys
import unicodedata
from itertools import islice

SWITCH = "REPACT_BYPASS_AUTO_ALLOW"
BYPASS_MODE = "bypassPermissions"
RULE = "bypass.auto_allowed"
EVENT_TYPE = "prompt_auto_allowed"
NOT_ALLOWED_RULE = "bypass.not_allowed"
NOT_ALLOWED_EVENT = "prompt_not_allowed"

WRITE_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})
_KEYS = {
    "Read": ({"file_path"}, {"offset", "limit", "pages"}),
    "Write": ({"file_path", "content"}, set()),
    "Edit": ({"file_path", "old_string", "new_string"}, {"replace_all"}),
    "MultiEdit": ({"file_path", "edits"}, set()),
    "NotebookEdit": ({"notebook_path", "new_source"}, {"cell_id", "cell_type", "edit_mode"}),
    "Grep": ({"pattern"}, {"path", "glob", "type", "output_mode", "-i", "-n", "-A", "-B",
                           "-C", "context", "multiline", "head_limit", "offset"}),
    "Glob": ({"pattern"}, {"path"}),
}
ALLOWED_TOOLS = frozenset(_KEYS) | {"Bash"}

_MAX_COMMAND = 64_000
_MAX_DEPTH = 4              # script nesting: bash -c, eval, $( ), backticks
_MAX_CHAIN = 8              # wrappers in one simple command (env nice timeout ...)
_MAX_GLOB = 200
_LABEL_MAX = 40
_COMMIT_CHECK_SECONDS = 20
_SUB = "\x00S\x00"          # stands in for a substitution's output; NUL never reaches here
_HEREDOC = re.compile(r"__repact_heredoc_(\d+)__")
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_ASSIGN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=.*", re.S)
_PROGRAM = re.compile(r"[A-Za-z0-9._+-]+")
_OPERATORS = "|;&()\n<>"
_OPS = ("&>>", "<<<", "&>", ">>", ">|", ">&", "<&", "<<", "<>", "&&", "||", "|&", ";;",
        ";&", "|", "&", ";", "\n", "(", ")", ">", "<")
_WRITE_OPS = frozenset({">", ">>", ">|", "&>", "&>>"})
_DUP_OPS = frozenset({">&", "<&"})
_SEPARATORS = frozenset({";", "|", "&", "&&", "||", "|&", "\n"})

_RESERVED = frozenset({"if", "then", "else", "elif", "fi", "while", "until", "do", "done",
                       "{", "}", "!"})
_NEVER = frozenset({"case", "esac", "function", "[[", "]]", "select", "coproc"})
_SAFE_ASSIGN = frozenset({"NO_COLOR", "FORCE_COLOR", "CI", "TERM", "COLUMNS", "LANG",
                          "LC_ALL", "LC_CTYPE", "TZ", "PYTHONDONTWRITEBYTECODE",
                          "PYTHONUNBUFFERED", "PYTHONHASHSEED"})
_PAGER_ASSIGN = frozenset({"GIT_PAGER", "PAGER"})
_DOLLAR_NAMES = frozenset({"HOME", "TMPDIR", "USER", "PWD"})
_PROGRAM_DIRS = ("/bin", "/usr/bin", "/usr/local/bin", "/opt/homebrew/bin")

_READERS = frozenset({"cat", "head", "tail", "wc", "sort", "uniq", "cut", "grep", "rg",
                      "diff", "jq", "file", "stat", "ls", "find", "basename", "dirname"})
_PRINTERS = frozenset({"echo", "printf", "pwd", "which", "date", "true", "false"})
_RUNTIME_OK = frozenset({"echo", "printf"})

_HISTORY = frozenset({".zsh_history", ".bash_history", ".python_history",
                      ".node_repl_history", ".psql_history", ".mysql_history",
                      ".sqlite_history", ".lesshst", ".zhistory", "fish_history",
                      ".zsh_sessions"})
_CONFIG_PAIRS = ((("railway", ".railway"), "config.json"), (("op",), "config"),
                 (("gh",), "hosts.yml"))
_CREDENTIAL_DIRS = frozenset({".ssh", ".gnupg", ".aws", ".azure", ".kube", "gcloud",
                              "keychains", ".password-store", ".docker"})
_KEYCHAIN_SUFFIXES = (".keychain", ".keychain-db")
_WRITE_NEVER = frozenset({".git", ".claude", ".mcp.json", ".gitconfig", ".husky", ".vscode",
                          ".envrc", "claude" + ".md", ".bashrc", ".zshrc", ".profile",
                          ".bash_profile", ".zprofile", ".zshenv", ".zlogin", ".zlogout",
                          ".bash_login", ".bash_logout", ".inputrc", "launchagents",
                          "launchdaemons", "claude" + ".local" + ".md", "agents" + ".md", ".cursor",
                          ".githooks", ".pre-commit-config.yaml", "pytest.ini",
                          ".gitattributes", ".devcontainer"})
_TREE_WALK_ENTRY_BOUND = 5000
_VOLUME_ALIAS_ROOTS = ("/.vol", "/system/volumes/data")
_PLUGIN_REAL_ROOT = os.path.realpath(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# The place checks run deep in helpers that never see the payload, and a tree walk would
# otherwise re-read the git common dirs for every entry: allowed() resets these per call.
_session_scratch_for_this_call = ""
_validated_roots_for_this_call = None


class _Excluded(Exception):
    """Raised inside the classifier: this call keeps its prompt."""


# ── entry points ────────────────────────────────────────────────────────────────────────
def active(payload) -> bool:
    """True when the owner's switch and the session's mode both turn the auto-answer on."""
    return (isinstance(payload, dict) and os.environ.get(SWITCH) == "1"
            and payload.get("permission_mode") == BYPASS_MODE)


def allowed(payload: dict) -> str | None:
    """The journal label when this prompt may be answered allow, else None. Never raises."""
    global _session_scratch_for_this_call, _validated_roots_for_this_call
    _session_scratch_for_this_call = ""
    _validated_roots_for_this_call = None
    try:
        if not active(payload):
            return None
        tool = payload.get("tool_name")
        tool_input = payload.get("tool_input")
        if tool not in ALLOWED_TOOLS or not isinstance(tool_input, dict):
            return None
        cwd = payload.get("cwd")
        if not isinstance(cwd, str) or not os.path.isabs(cwd):
            return None
        _session_scratch_for_this_call = _session_scratch(payload)
        # A guard module that fails to load prints its fail-closed deny and exits: keep
        # that off this hook's stdout and read it as no decision.
        with contextlib.redirect_stdout(io.StringIO()):
            if tool == "Bash":
                _bash(payload, tool_input, cwd)
                return label(payload) or "?"
            _file_tool(payload, tool, tool_input, cwd)
            return ""
    except BaseException:  # noqa: BLE001 - _Excluded, an error, a guard's exit: the prompt shows
        return None


def label(payload) -> str:
    """A Bash command's first program word for the journal: the word after any leading
    assignments, base name only, made of [A-Za-z0-9._+-] (else "?"), clipped. "" for any
    other tool. Never an argument, never raises."""
    try:
        if payload.get("tool_name") != "Bash":
            return ""
        command = (payload.get("tool_input") or {}).get("command")
        if not isinstance(command, str):
            return ""
        from shell.words import tokens

        read = tokens(command, _OPERATORS) or []
        words = [w for w in read if not set(w) <= set(_OPERATORS)]
        while words and _ASSIGN.fullmatch(words[0]):
            words = words[1:]
        first = os.path.basename(words[0].rstrip("/")) if words else ""
        return first[:_LABEL_MAX] if _PROGRAM.fullmatch(first or "?") else "?"
    except Exception:  # noqa: BLE001 - a label never decides anything
        return "?"


# ── Bash: the walker ────────────────────────────────────────────────────────────────────
class _Word:
    __slots__ = ("raw", "value", "runtime", "glob", "start", "end")

    def __init__(self, raw, value, runtime, glob_, start, end):
        self.raw, self.value, self.runtime, self.glob = raw, value, runtime, glob_
        self.start, self.end = start, end


class _Ctx:
    def __init__(self, cwd: str, scratch: str = ""):
        self.cwd = cwd
        self.cwds = {os.path.realpath(cwd)}
        self.moved = False
        self.loop_vars: set = set()
        self.commits = False
        self.home = _env_value("HOME")
        self.scratch = scratch          # this session's resolved scratchpad, or ""
        self.every_directory_entered_so_far = set(self.cwds)
        self.directory_change_allowed_here = False
        self.every_top_level_separator_so_far_is_and = True
        self.compound_command_seen_at_top_level = False
        self.substitution_seen_at_top_level = False
        self.an_environment_assignment_was_seen = False


def _env_value(name: str) -> str:
    value = os.environ.get(name, "")
    if not value or any(c in value for c in "\0\n"):
        raise _Excluded
    return value


def _control(text: str) -> bool:
    return any(unicodedata.category(c)[0] == "C" and c not in "\t\n" for c in text)


def _bash(payload: dict, tool_input: dict, cwd: str) -> None:
    if set(tool_input) - {"command", "description", "timeout", "run_in_background",
                          "dangerouslyDisableSandbox"}:
        raise _Excluded
    if tool_input.get("dangerouslyDisableSandbox", False) is not False:
        raise _Excluded
    command = tool_input.get("command")
    if not isinstance(command, str) or not command.strip() or len(command) > _MAX_COMMAND:
        raise _Excluded
    if _control(command) or "__repact_" in command or "$((" in command:
        raise _Excluded
    from shell.opaque import opaque_reason

    if opaque_reason(command):
        raise _Excluded
    ctx = _Ctx(cwd, _session_scratch_for_this_call)
    _script(command, ctx, 0, None)
    import env_guard

    if env_guard.decide(dict(payload)) is not None:
        raise _Excluded
    _merge_gated(command, cwd)
    if ctx.commits:
        _commit_check_passes(payload)


def _script(text: str, ctx: _Ctx, depth: int, heredocs) -> None:
    """Every simple command in `text` is known safe, or raise _Excluded. `heredocs` is the
    list read_script already returned when `text` is a substitution of a read script."""
    if depth > _MAX_DEPTH:
        raise _Excluded
    from shell.words import read_script, substitution_spans, token_spans

    if heredocs is None:
        if "__repact_" in text:
            raise _Excluded
        body, heredocs = read_script(text)          # Unreadable: the prompt shows
        if _control(body):
            raise _Excluded
        for bare, content in heredocs:
            # A bare delimiter expands its body: only plain text is known safe.
            if bare and any(c in content for c in "$`\\"):
                raise _Excluded
    else:
        body = text
    substitutions = substitution_spans(body)
    if depth == 0 and substitutions:
        ctx.substitution_seen_at_top_level = True
    for start, end, inner in reversed(substitutions):
        _script(inner, ctx, depth + 1, heredocs)
        body = body[:start] + _SUB + body[end:]
    spans = token_spans(body, _OPERATORS)
    if spans is None:
        raise _Excluded
    _segments(body, spans, ctx, depth, heredocs)


def _split_ops(run: str) -> list:
    found, i = [], 0
    while i < len(run):
        for op in _OPS:
            if run.startswith(op, i):
                found.append(op)
                i += len(op)
                break
        else:
            raise _Excluded
    return found


def _segments(body: str, spans: list, ctx: _Ctx, depth: int, heredocs) -> None:
    words: list = []
    pending = None              # a redirect operator waiting for its target
    prev_open = False           # the token before was "(": "((" is arithmetic
    for start, end, cooked in spans:
        raw = body[start:end]
        if raw == cooked and set(raw) <= set(_OPERATORS):
            for op in _split_ops(raw):
                if pending is not None or op in (";;", ";&", "<>"):
                    raise _Excluded
                if op == "(":
                    if words or prev_open:
                        raise _Excluded          # f() {..}, *(qualifier), ((arithmetic))
                    prev_open = True
                    if depth == 0:
                        ctx.compound_command_seen_at_top_level = True
                    continue
                prev_open = False
                if op in _SEPARATORS or op == ")":
                    _simple_followed_by_separator(words, ctx, depth, op)
                    words = []
                    continue
                if words and words[-1].raw.isdigit() and words[-1].end == start:
                    words.pop()                 # 2>/dev/null: the fd number
                pending = op
            continue
        prev_open = False
        word = _cook(raw, ctx, start, end)
        if pending is not None:
            _redirect(pending, word, ctx, heredocs)
            pending = None
            continue
        words.append(word)
    if pending is not None:
        raise _Excluded
    _simple_followed_by_separator(words, ctx, depth, None)


def _simple_followed_by_separator(words: list, ctx: _Ctx, depth: int, separator) -> None:
    """Walk one simple command, knowing the operator that ends it (None at the end of the
    script). A `cd` may move the tracked cwd only as a link of one top-level && chain."""
    ctx.directory_change_allowed_here = (
        depth == 0 and separator == "&&" and ctx.every_top_level_separator_so_far_is_and
        and not ctx.compound_command_seen_at_top_level
        and not ctx.substitution_seen_at_top_level)
    try:
        _simple(words, ctx, depth)
    finally:
        ctx.directory_change_allowed_here = False
    if depth == 0 and separator != "&&":
        ctx.every_top_level_separator_so_far_is_and = False
    # A failed link skips the rest of its && chain, so after any other separator the next
    # command may run in any directory this command line has entered so far.
    if ctx.moved and separator not in ("&&", "|", "|&", None):
        ctx.cwds = set(ctx.every_directory_entered_so_far)


def _redirect(op: str, word: _Word, ctx: _Ctx, heredocs) -> None:
    if op == "<<":
        match = _HEREDOC.fullmatch(word.raw)
        if not match or int(match.group(1)) >= len(heredocs):
            raise _Excluded
        return
    if op == "<<<":
        _mentions(word)
        return
    if word.runtime or word.glob:
        raise _Excluded
    if op in _DUP_OPS:
        if not (word.value.isdigit() or word.value == "-"):
            raise _Excluded
        return
    # bash opens a network socket for these names in a redirect, whether or not they exist.
    if re.sub("/+", "/", word.value).casefold().startswith(("/dev/tcp", "/dev/udp")):
        raise _Excluded
    if op == "<":
        _path_ok(word, ctx)
        return
    if op in _WRITE_OPS:
        _write_target(word.value, ctx)
        return
    raise _Excluded


def _write_target(value: str, ctx: _Ctx) -> None:
    if value in ("/dev/null", "/dev/stdout", "/dev/stderr"):
        return
    parts = value.replace("\\", "/").split("/")
    if ".." in parts or any(p.casefold() == ".git" for p in parts):
        raise _Excluded
    trees = _claude_tmp_trees()
    tmp_root = _tmpdir_root()
    roots = ([ctx.scratch] if ctx.scratch else []) + ([tmp_root] if tmp_root else [])
    for cwd in ctx.cwds:
        target = os.path.realpath(os.path.join(cwd, os.path.expanduser(value)))
        # realpath cannot see a hard link: one in the scratchpad can share a file outside it.
        if os.path.isfile(target) and os.stat(target).st_nlink > 1:
            raise _Excluded
        if ctx.scratch and _inside(target, ctx.scratch) and target != ctx.scratch:
            _temp_write_target_avoids_protected_names(target, ctx.scratch)
            continue
        # TMPDIR may hold the per-UID Claude tree (TMPDIR=/tmp): other sessions stay out.
        if any(_inside(target, tree) for tree in trees):
            raise _Excluded
        matching_roots = [root for root in roots if _inside(target, root) and target != root]
        if not matching_roots:
            raise _Excluded
        _temp_write_target_avoids_protected_names(target, matching_roots[0])


def _temp_write_target_avoids_protected_names(target: str, root: str) -> None:
    """A scratchpad or TMPDIR write passes the same name checks as a project write: no
    .env-class name and nothing on _WRITE_NEVER or under .github/workflows."""
    from shell.env.names import is_protected_name

    parts = [part.casefold() for part in os.path.relpath(target, root).split(os.sep)]
    if ".." in parts or any(part in _WRITE_NEVER or is_protected_name(part) for part in parts):
        raise _Excluded
    if any(folder == ".github" and child == "workflows"
           for folder, child in zip(parts, parts[1:])):
        raise _Excluded


def _claude_tmp_trees() -> list:
    """The resolved per-UID Claude temp trees: /tmp/claude-<uid>, and the one under
    CLAUDE_CODE_TMPDIR when that is set."""
    bases = ["/tmp", "/private/tmp"]
    override = os.environ.get("CLAUDE_CODE_TMPDIR", "")
    if override and os.path.isabs(override) and "\0" not in override:
        bases.append(override)
    return sorted({os.path.realpath(os.path.join(b, f"claude-{os.getuid()}")) for b in bases})


_ID = re.compile(r"[A-Za-z0-9_-]{1,200}")


def _session_scratch(payload: dict) -> str:
    """This session's own scratchpad, resolved, or "" when it cannot be named: the
    <base>/claude-<uid>/<project slug>/<session_id>/scratchpad directory Claude Code makes,
    with the slug from CLAUDE_PROJECT_DIR (each non-alphanumeric as "-") or the projects/
    segment of transcript_path. It must exist and resolve inside the per-UID tree."""
    session = payload.get("session_id")
    if not isinstance(session, str) or not _ID.fullmatch(session):
        return ""
    slugs = []
    project = os.environ.get("CLAUDE_PROJECT_DIR", "")
    if project and os.path.isabs(project):
        slugs.append(re.sub(r"[^A-Za-z0-9]", "-", project))
    transcript = payload.get("transcript_path")
    if isinstance(transcript, str):
        parts = transcript.split("/")
        if "projects" in parts[:-1]:
            slugs.append(parts[parts.index("projects") + 1])
    base = os.environ.get("CLAUDE_CODE_TMPDIR", "") or "/tmp"
    if not os.path.isabs(base) or "\0" in base:
        return ""
    tree = os.path.realpath(os.path.join(base, f"claude-{os.getuid()}"))
    for slug in slugs:
        if not _ID.fullmatch(slug):
            continue
        place = os.path.join(tree, slug, session, "scratchpad")
        real = os.path.realpath(place)
        if real == place and os.path.isdir(real) and not os.path.islink(place):
            return real
    return ""


def _inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def _cook(raw: str, ctx: _Ctx, start: int, end: int) -> _Word:
    """A word as the shell expands it, for the names this walker knows; raise _Excluded
    for any expansion it does not."""
    out, runtime, globbed, quote, i, n = [], False, False, "", 0, len(raw)
    if raw.startswith("="):
        raise _Excluded                          # zsh =cmd names a program's full path
    if raw.startswith("~"):
        cut = raw.find("/")
        if raw[1:cut] if cut >= 0 else raw[1:]:
            raise _Excluded                      # ~user, ~+, ~-
        out.append(ctx.home)
        i = 1
    while i < n:
        char = raw[i]
        if raw.startswith(_SUB, i):
            runtime, i = True, i + len(_SUB)
            continue
        if quote == "'":
            if char == "'":
                quote = ""
            else:
                out.append(char)
            i += 1
            continue
        if char == "\\":
            nxt = raw[i + 1:i + 2]
            if quote == '"' and nxt not in ('$', '`', '"', '\\', '\n'):
                out.append(char)
                i += 1
            else:
                out.append("" if nxt == "\n" else nxt)
                i += 2
            continue
        if char == "'" and not quote:
            quote, i = "'", i + 1
            continue
        if char == '"':
            quote, i = ("" if quote else '"'), i + 1
            continue
        if char == "$":
            value, i, late = _dollar(raw, i, ctx, quoted=bool(quote))
            out.append(value)
            runtime = runtime or late
            continue
        if char == "`" or char == "\0":
            raise _Excluded
        if not quote:
            if char == "*" and raw[i + 1:i + 2] == "*":
                raise _Excluded                  # zsh **/ recurses to any depth
            if char in "*?[":
                globbed = True
            elif char == "{" and raw[i + 1:i + 2] != "}":
                raise _Excluded                  # brace expansion
        out.append(char)
        i += 1
    if quote:
        raise _Excluded
    return _Word(raw, "".join(out), runtime, globbed, start, end)


def _dollar(raw: str, i: int, ctx: _Ctx, quoted: bool) -> tuple:
    if raw.startswith("$?", i):
        return "0", i + 2, True
    match = re.match(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)", raw[i:])
    if not match:
        raise _Excluded                          # $1 $@ $* $# $! $$ $- ${x:-y} $"..."
    name = match.group(1) or match.group(2)
    end = i + match.end()
    if name in ctx.loop_vars:
        return "", end, True
    if name not in _DOLLAR_NAMES:
        raise _Excluded
    value = ctx.cwd if name == "PWD" else _env_value(name)
    if not quoted and (any(c.isspace() for c in value) or any(c in value for c in "*?[{")):
        raise _Excluded                          # it would split or glob
    return value, end, name == "PWD" and ctx.moved


# ── one simple command ──────────────────────────────────────────────────────────────────
def _simple(words: list, ctx: _Ctx, depth: int) -> None:
    reserved_word_stripped = False
    while words and words[0].raw in _RESERVED:
        words = words[1:]
        reserved_word_stripped = True
    if depth == 0 and (reserved_word_stripped or (words and words[0].raw == "for")):
        ctx.compound_command_seen_at_top_level = True
        ctx.directory_change_allowed_here = False
    if not words:
        return
    if words[0].raw in _NEVER:
        raise _Excluded
    if words[0].raw == "for":
        _for(words, ctx)
        return
    while words and _ASSIGN.fullmatch(words[0].raw):
        _assignment(words[0])
        ctx.an_environment_assignment_was_seen = True
        words = words[1:]
    if words:
        _command(words, ctx, depth, 0)


def _for(words: list, ctx: _Ctx) -> None:
    if len(words) < 3 or not _NAME.fullmatch(words[1].raw) or words[2].raw != "in":
        raise _Excluded
    for word in words[3:]:
        _arg(word, ctx)
    ctx.loop_vars.add(words[1].raw)


def _assignment(word: _Word) -> None:
    name = word.raw.partition("=")[0]
    value = word.value.partition("=")[2]
    if word.runtime or word.glob:
        raise _Excluded
    if name in _PAGER_ASSIGN and value == "cat":
        return
    if name not in _SAFE_ASSIGN:
        raise _Excluded


def _program(word: _Word) -> str:
    if word.runtime or word.glob:
        raise _Excluded
    value = word.value
    if _PROGRAM.fullmatch(value):
        return value
    if os.path.isabs(value):
        folder, base = os.path.split(value)
        plugin_bin = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                  "bin")
        if (folder in _PROGRAM_DIRS or folder == plugin_bin) and _PROGRAM.fullmatch(base):
            return base
    raise _Excluded


def _command(words: list, ctx: _Ctx, depth: int, chain: int) -> None:
    if chain > _MAX_CHAIN or not words:
        raise _Excluded
    name = _program(words[0])
    args = words[1:]
    handler = _HANDLERS.get(name)
    if handler is not None:
        handler(name, args, ctx, depth, chain)
    elif name in _READERS:
        _reader(name, args, ctx, depth, chain)
    elif name in _PRINTERS:
        _printer(name, args, ctx)
    elif re.fullmatch(r"python3?(\.\d+)?", name):
        _python(args, ctx)
    else:
        raise _Excluded


# ── argument checks ─────────────────────────────────────────────────────────────────────
def _mentions(word: _Word) -> None:
    from shell.env.names import mentions_class

    if mentions_class(word.value) or mentions_class(word.raw):
        raise _Excluded


def _arg(word: _Word, ctx: _Ctx, runtime_ok: bool = False) -> None:
    """A literal argument that names no credential, .env, history or Claude config file."""
    if word.runtime and not runtime_ok:
        raise _Excluded
    _mentions(word)
    _path_ok(word, ctx)
    for attached in _option_attached_parts(word.value):
        _path_value_ok(attached, word.glob and any(c in attached for c in "*?["), ctx)


def _option_attached_parts(value: str) -> list:
    """The paths a word can carry besides itself: what follows its first `=`, and what
    follows a single-dash option letter (`-fNAME`)."""
    parts = []
    if value.startswith("-") and not value.startswith("--") and len(value) > 2:
        parts.append(value[2:])
    if "=" in value:
        parts.append(value.split("=", 1)[1])
    return [part for part in parts if part]


def _path_ok(word: _Word, ctx: _Ctx) -> None:
    _path_value_ok(word.value, word.glob, ctx)


def _path_value_ok(value: str, glob_: bool, ctx: _Ctx) -> None:
    from shell.env.names import token_protected

    for cwd in ctx.cwds:
        if glob_:
            if token_protected(value, cwd):
                raise _Excluded
            pattern = value if os.path.isabs(value) else os.path.join(glob.escape(cwd), value)
            matches = list(islice(glob.iglob(pattern), _MAX_GLOB + 1))
            if len(matches) > _MAX_GLOB:
                raise _Excluded
            for match in matches:
                _place_ok(match, cwd)
        _place_ok(value, cwd)


def _place_ok(value: str, cwd: str) -> None:
    """Raise _Excluded unless `value` (joined to `cwd` and resolved) is inside a read root
    (_inside_a_read_root) or is /dev/null, and raise when it (as written, joined, or
    resolved) is a protected place: the .env class, a credential file or directory, a
    shell history, a railway/gh/op config, the Claude config dir, a path through a volume
    alias, or a file with a second hard link outside the project and worktree."""
    from shell.env.names import is_credential_path, mentions_class, path_is_protected

    if path_is_protected(value, cwd):
        raise _Excluded
    joined = os.path.join(cwd, os.path.expanduser(value))
    resolutions = _real_and_lexical_resolutions(joined)
    if any(_on_a_volume_alias(each) for each in (value, joined, *resolutions)):
        raise _Excluded
    if any(each != "/dev/null" and not _inside_a_read_root(each) for each in resolutions):
        raise _Excluded
    roots = _validated_project_and_worktree_roots()
    in_plugin = all(_inside_this_plugin(each) for each in resolutions)
    in_project_or_worktree = all(any(_inside(each.casefold(), root.casefold()) for root in roots)
                                 for each in resolutions)
    for each in (value, joined, *resolutions):
        if is_credential_path(os.path.expanduser(each)) or _credential_place(each.casefold()):
            raise _Excluded
        if _private_name(each):
            raise _Excluded
        if not in_plugin and _claude_place(each):
            raise _Excluded
        if not in_plugin and not in_project_or_worktree and _private_home_place(each):
            raise _Excluded
    if _names_a_git_config_file({os.path.normpath(joined)} | resolutions):
        raise _Excluded
    for real in resolutions:
        if mentions_class(real):
            raise _Excluded
        # Package managers (pnpm) hard-link files inside a project; elsewhere a second link
        # can share a file that lives outside every root.
        if not in_plugin and not in_project_or_worktree and os.path.isfile(real) and \
                os.stat(real).st_nlink > 1:
            raise _Excluded


def _real_and_lexical_resolutions(joined: str) -> set:
    # The kernel resolves `..` after following links, but the Read tool, Node, pytest's
    # abspath and zsh's cd cut `..` from the text first; a path can land in either place.
    resolutions = {os.path.realpath(joined)}
    if ".." in joined.split("/"):
        resolutions.add(os.path.realpath(os.path.normpath(joined)))
    return resolutions


def _names_a_git_config_file(paths) -> bool:
    for path in paths:
        if os.path.basename(path).casefold() not in ("config", "config.worktree"):
            continue
        folder = os.path.dirname(path)
        if os.path.basename(folder).casefold() == ".git":
            return True
        # A worktree's git dir (.git/worktrees/<id>) or a bare repository has no `.git`
        # name to go by, only the files git keeps beside its config.
        if any(os.path.lexists(os.path.join(folder, marker))
               for marker in ("HEAD", "commondir", "objects")):
            return True
    return False


def _private_home_place(path: str) -> bool:
    """A dotfile or dot-directory directly under HOME (or anything below one), or Claude's
    Application Support folder. HOME itself is not private."""
    home = os.environ.get("HOME", "")
    if not home or not os.path.isabs(home) or "\0" in home:
        return True
    folded = os.path.normpath(os.path.expanduser(path)).casefold()
    for each_home in {os.path.normpath(home).casefold(), os.path.realpath(home).casefold()}:
        prefix = each_home.rstrip("/") + "/"
        if not folded.startswith(prefix):
            continue
        below = folded[len(prefix):].split("/")
        if below[0].startswith(".") or below[:3] == ["library", "application support",
                                                     "claude"]:
            return True
    return False


def _root_is_too_broad(real: str) -> bool:
    """True for a folder that would put private home files inside a root: `/`, HOME, any
    folder holding HOME, or a dot-folder directly under HOME (~/.claude, ~/.ssh ...)."""
    home = os.environ.get("HOME", "")
    if not home or not os.path.isabs(home) or "\0" in home:
        return True
    folded = real.casefold()
    if folded == "/":
        return True
    for each_home in {os.path.normpath(home).casefold(), os.path.realpath(home).casefold()}:
        if _inside(each_home, folded):
            return True
        if os.path.dirname(folded) == each_home and os.path.basename(folded).startswith("."):
            return True
    return False


def _usable_root(value: str) -> str:
    if not value or "\0" in value or not os.path.isabs(value):
        return ""
    real = os.path.realpath(value)
    if not os.path.isdir(real) or _root_is_too_broad(real):
        return ""
    return real


def _project_and_worktree_roots_that_count() -> tuple:
    """(project,) or (project, worktree), resolved, or () when the project does not count.
    A PACT_WORKTREE_PATH that is set but is no worktree of the project's own repository
    removes every root, so no decision rests on a worktree nobody can vouch for."""
    project = _usable_root(os.environ.get("CLAUDE_PROJECT_DIR", ""))
    if not project:
        return ()
    worktree_setting = os.environ.get("PACT_WORKTREE_PATH", "")
    if not worktree_setting:
        return (project,)
    worktree = _usable_root(worktree_setting)
    if not worktree:
        return ()
    from shared.git_common_dir_reader import (linked_worktree_points_back_at_common_dir,
                                              read_git_common_dir)

    project_common_dir = read_git_common_dir(project)
    if not project_common_dir or read_git_common_dir(worktree) != project_common_dir:
        return ()
    if worktree.casefold() != project.casefold() and \
            not linked_worktree_points_back_at_common_dir(worktree, project_common_dir):
        return ()
    return (project, worktree)


def _validated_project_and_worktree_roots() -> tuple:
    global _validated_roots_for_this_call
    if _validated_roots_for_this_call is None:
        _validated_roots_for_this_call = _project_and_worktree_roots_that_count()
    return _validated_roots_for_this_call


def _tmpdir_root() -> str:
    """The resolved TMPDIR, or "" when it is unset, `/`, HOME, holds HOME, or is any folder
    directly under HOME; compared casefolded."""
    tmpdir = os.environ.get("TMPDIR", "")
    if not tmpdir or "\0" in tmpdir or not os.path.isabs(tmpdir):
        return ""
    real_tmp = os.path.realpath(tmpdir)
    if _root_is_too_broad(real_tmp):
        return ""
    home = os.environ.get("HOME", "")
    homes = {os.path.normpath(home).casefold(), os.path.realpath(home).casefold()}
    if os.path.dirname(real_tmp.casefold()) in homes:
        return ""
    return real_tmp


def _inside_this_plugin(real: str) -> bool:
    if _root_is_too_broad(_PLUGIN_REAL_ROOT):
        return False
    return _inside(real.casefold(), _PLUGIN_REAL_ROOT.casefold())


def _on_a_volume_alias(path: str) -> bool:
    """A path through /.vol or /System/Volumes/Data, which name any file by another path
    that realpath does not resolve back to the one the checks know."""
    folded = os.path.normpath(re.sub("/+", "/", path)).casefold()
    return any(_inside(folded, alias_root) for alias_root in _VOLUME_ALIAS_ROOTS)


def _inside_a_read_root(real: str) -> bool:
    """`real` (a resolved path) is inside the project, the active worktree, this plugin,
    this session's scratchpad, or TMPDIR outside the per-UID Claude trees; compared
    casefolded, as the default macOS volume ignores case."""
    folded = real.casefold()
    roots = list(_validated_project_and_worktree_roots())
    if _inside_this_plugin(real):
        return True
    if _session_scratch_for_this_call:
        roots.append(_session_scratch_for_this_call)
    if any(_inside(folded, root.casefold()) for root in roots):
        return True
    tmp_root = _tmpdir_root()
    if tmp_root and _inside(folded, tmp_root.casefold()):
        return not any(_inside(folded, tree.casefold()) for tree in _claude_tmp_trees())
    return False


def _runner_stays_inside_project_or_worktree(words: list, ctx: _Ctx) -> None:
    """Raise _Excluded unless the cwd and every path a runner's words can name resolve
    inside CLAUDE_PROJECT_DIR or the active PACT worktree. TMPDIR and the scratchpad are
    deliberately outside: a runner there runs code nobody reviewed in this project."""
    roots = _validated_project_and_worktree_roots()
    if not roots:
        raise _Excluded

    def inside_a_root(path: str) -> bool:
        return any(_inside(path.casefold(), root.casefold()) for root in roots)

    if not all(inside_a_root(os.path.realpath(cwd)) for cwd in ctx.cwds):
        raise _Excluded
    for word in words:
        if word.runtime:
            raise _Excluded
        for part in _runner_path_candidates(word.value):
            for cwd in ctx.cwds:
                places = _real_and_lexical_resolutions(
                    os.path.join(cwd, os.path.expanduser(part))) | \
                    _real_and_lexical_resolutions(os.path.join(cwd, part))
                if word.glob and any(c in part for c in "*?["):
                    pattern = part if os.path.isabs(part) else os.path.join(glob.escape(cwd),
                                                                            part)
                    matches = list(islice(glob.iglob(pattern), _MAX_GLOB + 1))
                    if len(matches) > _MAX_GLOB:
                        raise _Excluded
                    for match in matches:
                        places |= _real_and_lexical_resolutions(match)
                if not all(inside_a_root(place) for place in places):
                    raise _Excluded


def _runner_path_candidates(value: str) -> list:
    """Every way a runner word can name a path: the word itself unless it is an option,
    what follows `=`, and what follows a single-dash option letter. A go `/...` pattern
    and a pytest `::node` id are cut back to the path they start with."""
    if value.startswith("--"):
        parts = [value.split("=", 1)[1]] if "=" in value else []
    elif value.startswith("-"):
        parts = _option_attached_parts(value)
    else:
        parts = [value] + ([value.split("=", 1)[1]] if "=" in value else [])
    trimmed = []
    for part in parts:
        part = part.split("::", 1)[0]
        if part.endswith("/..."):
            part = part[:-len("/...")] or "/"
        if part:
            trimmed.append(part)
    return trimmed


def _private_name(path: str) -> bool:
    parts = [p.casefold() for p in path.replace("\\", "/").split("/") if p]
    if any(p in _HISTORY for p in parts):
        return True
    return any(part in folders and parts[-1] == leaf
               for part in parts[:-1] for folders, leaf in _CONFIG_PAIRS)


def _claude_place(path: str) -> bool:
    # Folded on both sides: the default macOS volume ignores case, and realpath keeps it.
    real = os.path.realpath(os.path.expanduser(path)).casefold()
    home = os.path.realpath(os.path.expanduser("~"))
    roots = [os.path.join(home, ".claude").casefold()]
    config = os.environ.get("CLAUDE_CONFIG_DIR", "")
    if config:
        roots.append(os.path.realpath(config).casefold())
    if real == os.path.join(home, ".claude.json").casefold():
        return True
    return any(_inside(real, root) for root in roots)


def _credential_place(folded: str) -> bool:
    """A path into a credential directory (~/.ssh, ~/.aws, a keychain) or a keychain file."""
    parts = [part for part in folded.replace("\\", "/").split("/") if part]
    if not parts:
        return False
    if any(part.endswith(_KEYCHAIN_SUFFIXES) for part in parts):
        return True
    if "/" in folded:
        return any(part in _CREDENTIAL_DIRS for part in parts)
    return parts[0] in _CREDENTIAL_DIRS and parts[0] != "gcloud"


def _all_args(args: list, ctx: _Ctx, runtime_ok: bool = False) -> None:
    for word in args:
        _arg(word, ctx, runtime_ok)


def _shorts(value: str) -> str:
    # The whole tail, attached value included: `-nro,b.txt` bundles -o with its file.
    return value[1:] if value.startswith("-") and not value.startswith("--") else ""


def _long_option_abbreviates_refused(value: str, refused_names) -> bool:
    """A long option that getopt_long or git parse-options would read as one of
    `refused_names`: the name itself, any prefix of it, with or without `=value`."""
    if not value.startswith("--"):
        return False
    name = value[2:].split("=", 1)[0].casefold()
    if not name:
        return False
    return any(refused.startswith(name) or name.startswith(refused) for refused in refused_names)


def _rg_searches_home_or_claude_support(args: list, ctx: _Ctx) -> bool:
    """rg always recurses: refuse it from or over HOME, a folder above HOME, ~/Library or
    ~/Library/Application Support, where Claude's desktop config sits unhidden."""
    homes = {os.path.normpath(ctx.home).casefold(), os.path.realpath(ctx.home).casefold()}
    refused_places = set()
    for each_home in homes:
        library = os.path.join(each_home, "library")
        refused_places |= {library, os.path.join(library, "application support")}
    for cwd in ctx.cwds:
        candidates = [cwd] + [os.path.join(cwd, os.path.expanduser(w.value))
                              for w in args if not w.value.startswith("-")]
        for candidate in candidates:
            for place in (os.path.normpath(candidate).casefold(),
                          os.path.realpath(candidate).casefold()):
                if place in refused_places or any(_inside(h, place) for h in homes):
                    return True
    return False


# ── handlers ────────────────────────────────────────────────────────────────────────────
def _printer(name: str, args: list, ctx: _Ctx) -> None:
    for word in args:
        if word.runtime and name not in _RUNTIME_OK:
            raise _Excluded
        _mentions(word)
        if word.glob:
            _path_ok(word, ctx)
    if name == "date" and any(w.value in ("-s", "--set") or w.value.startswith("--set=")
                              or w.value[:1] not in ("-", "+") for w in args):
        raise _Excluded


def _reader(name: str, args: list, ctx: _Ctx, depth: int, chain: int) -> None:
    for cwd in ctx.cwds:
        real_cwd = os.path.realpath(cwd)
        if _on_a_volume_alias(cwd) or not _inside_a_read_root(real_cwd):
            raise _Excluded
    if name == "find":
        _find(args, ctx, depth, chain)
        return
    _all_args(args, ctx)
    values = [w.value for w in args]
    shorts = "".join(_shorts(v) for v in values)

    def abbreviates(*refused_names):
        return any(_long_option_abbreviates_refused(v, refused_names) for v in values)

    bad = {
        "sort": lambda: set(shorts) & set("oT") or abbreviates(
            "output", "compress-program", "files0-from", "temporary-directory"),
        "uniq": lambda: len([v for v in values if not v.startswith("-") or v == "-"]) > 1,
        "grep": lambda: set(shorts) & set("rRdD") or abbreviates(
            "recursive", "dereference-recursive", "directories", "devices"),
        # rg reads long options exactly, so a prefix test on the whole word is enough.
        "rg": lambda: set(shorts) & set("u.zL") or any(
            v.startswith(("--pre", "--no-ignore", "--hidden", "--search-zip",
                          "--hostname-bin", "--hyperlink-format", "--follow"))
            for v in values) or _rg_searches_home_or_claude_support(args, ctx),
        "diff": lambda: set(shorts) & set("rN") or abbreviates(
            "recursive", "new-file", "unidirectional-new-file"),
        "jq": lambda: any("env" in v.casefold() for v in values),
        "file": lambda: "C" in shorts or abbreviates("compile"),
    }.get(name)
    if bad is not None and bad():
        raise _Excluded
    if name == "rg":
        search_path_words, pattern_word, selects_files_by_glob_or_type = \
            _rg_search_paths_and_file_selection(args)
        rg_skips_hidden_entries = not (
            ctx.an_environment_assignment_was_seen
            or "RIPGREP_CONFIG_PATH" in os.environ
            or set(shorts) & set("u.")
            or any(v.startswith("--hidden") for v in values)
            or selects_files_by_glob_or_type)
        global_unhiding_patterns = None
        if rg_skips_hidden_entries:
            from shared.ripgrep_ignore_file_negations import (
                whitelist_patterns_in_global_git_excludes)

            global_unhiding_patterns = whitelist_patterns_in_global_git_excludes()
        # An unquoted glob pattern word can split into file names in the shell, so rg
        # may search those as paths too.
        words_that_can_name_search_paths = list(search_path_words)
        if pattern_word is not None and pattern_word.glob:
            words_that_can_name_search_paths.append(pattern_word)
        for cwd in ctx.cwds:
            search_paths = [os.path.join(cwd, each) for word in words_that_can_name_search_paths
                            for each in _rg_word_as_paths(word, cwd)] or [cwd]
            for search_path in search_paths:
                for resolved in _real_and_lexical_resolutions(search_path):
                    if not os.path.isdir(resolved):
                        continue
                    unhiding_patterns = _unhiding_patterns_above_or_none_when_unsure(
                        resolved, global_unhiding_patterns)
                    _walk_tree_checking_every_entry(
                        resolved, unhiding_patterns_above_top=unhiding_patterns)


def _rg_word_as_paths(word, cwd: str) -> list:
    if not (word.glob and any(c in word.value for c in "*?[")):
        return [word.value]
    pattern = word.value if os.path.isabs(word.value) else os.path.join(glob.escape(cwd),
                                                                        word.value)
    matches = list(islice(glob.iglob(pattern), _MAX_GLOB + 1))
    if len(matches) > _MAX_GLOB:
        raise _Excluded
    return matches


def _unhiding_patterns_above_or_none_when_unsure(top: str, global_unhiding_patterns):
    if global_unhiding_patterns is None:
        return None
    from shared.ripgrep_ignore_file_negations import whitelist_patterns_in_folder

    patterns, folder = list(global_unhiding_patterns), os.path.dirname(top)
    while True:
        patterns_here = whitelist_patterns_in_folder(folder)
        if patterns_here is None:
            return None
        patterns += patterns_here
        parent = os.path.dirname(folder)
        if parent == folder:
            return patterns
        folder = parent


def _ignore_negation_could_match(name: str, patterns: list) -> bool:
    for pattern in patterns:
        pattern = pattern.rstrip("/")
        if not pattern or "\\" in pattern or "[" in pattern:
            return True
        if fnmatch.fnmatchcase(name.casefold(), pattern.rsplit("/", 1)[-1].casefold()):
            return True
    return False


_RG_SHORT_OPTIONS_WITH_A_VALUE = "ABCEefgjMmrTtd"
_RG_LONG_OPTIONS_WITH_A_VALUE = frozenset({
    "--after-context", "--before-context", "--context", "--encoding", "--regexp", "--file",
    "--glob", "--iglob", "--threads", "--max-columns", "--max-count", "--replace",
    "--type-not", "--type", "--max-depth", "--max-filesize", "--sort", "--sortr",
    "--color", "--colors", "--context-separator", "--field-context-separator",
    "--field-match-separator", "--path-separator", "--engine", "--type-add", "--type-clear"})
_RG_LONG_FLAGS = frozenset({
    "--line-number", "--no-line-number", "--ignore-case", "--smart-case", "--case-sensitive",
    "--word-regexp", "--line-regexp", "--fixed-strings", "--invert-match", "--count",
    "--count-matches", "--files-with-matches", "--files-without-match", "--files",
    "--only-matching", "--heading", "--no-heading", "--with-filename", "--no-filename",
    "--column", "--no-column", "--vimgrep", "--json", "--stats", "--quiet", "--multiline",
    "--multiline-dotall", "--no-messages", "--trim", "--byte-offset", "--crlf", "--null",
    "--null-data", "--passthru", "--pretty", "--text", "--binary", "--type-list",
    "--debug", "--trace", "--sort-files", "--unicode", "--no-unicode", "--pcre2",
    "--auto-hybrid-regex", "--max-columns-preview", "--block-buffered", "--line-buffered"})


def _rg_search_paths_and_file_selection(args: list) -> tuple:
    """The words an rg command line names to search, its pattern word (None when -e, -f,
    --files or --type-list supplies the patterns), and whether a positive glob or a type
    selects files (rg then searches hidden entries those match). A long option rg does not
    list here raises: its word could be a value or a path, and a path left out of the
    walk is a folder nobody checked."""
    positionals, i, patterns_given_by_option, options_ended = [], 0, False, False
    selects_files_by_glob_or_type = False

    def positive_glob(glob_value) -> bool:
        return glob_value is None or not glob_value.startswith("!")

    while i < len(args):
        value = args[i].value
        if options_ended or not value.startswith("-") or value == "-":
            positionals.append(args[i])
            i += 1
            continue
        if value == "--":
            options_ended = True
            i += 1
            continue
        if value.startswith("--"):
            option_name, equals, attached_value = value.partition("=")
            next_value = args[i + 1].value if i + 1 < len(args) else None
            option_value = attached_value if equals else next_value
            if option_name in ("--regexp", "--file", "--files", "--type-list"):
                patterns_given_by_option = True
            if option_name in ("--glob", "--iglob") and positive_glob(option_value):
                selects_files_by_glob_or_type = True
            if option_name == "--type":
                selects_files_by_glob_or_type = True
            if option_name in _RG_LONG_OPTIONS_WITH_A_VALUE:
                i += 1 if equals else 2
            elif option_name in _RG_LONG_FLAGS and not equals:
                i += 1
            else:
                raise _Excluded
            continue
        letters = value[1:]
        for position, letter in enumerate(letters):
            if letter in _RG_SHORT_OPTIONS_WITH_A_VALUE:
                if letter in "ef":
                    patterns_given_by_option = True
                attached = letters[position + 1:]
                option_value = attached or (args[i + 1].value if i + 1 < len(args) else None)
                if letter == "g" and positive_glob(option_value):
                    selects_files_by_glob_or_type = True
                if letter == "t":
                    selects_files_by_glob_or_type = True
                if not attached:
                    i += 1
                break
        i += 1
    pattern_word = None
    if not patterns_given_by_option and positionals:
        pattern_word, positionals = positionals[0], positionals[1:]
    search_path_words = [word for word in positionals if word.value != "-"]
    return search_path_words, pattern_word, selects_files_by_glob_or_type


def _walk_tree_checking_every_entry(top: str, name_left_out_of_the_search=None,
                                    unhiding_patterns_above_top=None) -> None:
    """Every file and folder under `top` passes _place_ok, or raise _Excluded; past
    _TREE_WALK_ENTRY_BOUND entries, or on an unreadable folder, raise too. Names the search
    itself leaves out (name_left_out_of_the_search) are not checked. With
    unhiding_patterns_above_top (rg's own hidden skip), a dot-named entry no `!` ignore
    line could match is not checked either, nor are linked folders entered, as rg does."""
    from shared.ripgrep_ignore_file_negations import whitelist_patterns_in_folder

    folders_to_read = [(top, unhiding_patterns_above_top)]
    folders_already_read, entries_checked = set(), 0
    while folders_to_read:
        folder, unhiding_patterns = folders_to_read.pop()
        real_folder = os.path.realpath(folder)
        if real_folder in folders_already_read:
            continue
        folders_already_read.add(real_folder)
        if unhiding_patterns is not None:
            patterns_in_this_folder = whitelist_patterns_in_folder(folder)
            unhiding_patterns = None if patterns_in_this_folder is None else \
                unhiding_patterns + patterns_in_this_folder
        try:
            with os.scandir(folder) as listing:
                entries = list(listing)
        except OSError:
            raise _Excluded
        for entry in entries:
            entries_checked += 1
            if entries_checked > _TREE_WALK_ENTRY_BOUND:
                raise _Excluded
            if name_left_out_of_the_search is not None and name_left_out_of_the_search(entry.name):
                continue
            if unhiding_patterns is not None and entry.name.startswith(".") and \
                    not _ignore_negation_could_match(entry.name, unhiding_patterns):
                continue
            _place_ok(entry.path, folder)
            try:
                if unhiding_patterns is not None:
                    enters_folder = entry.is_dir(follow_symlinks=False)
                else:
                    enters_folder = entry.is_dir()
            except OSError:
                raise _Excluded
            if enters_folder:
                folders_to_read.append((entry.path, unhiding_patterns))


_FIND_VALUE = frozenset({"-name", "-iname", "-path", "-ipath", "-type", "-maxdepth",
                         "-mindepth", "-newer", "-mtime", "-mmin", "-size", "-regex",
                         "-iregex", "-perm", "-user", "-group"})
_FIND_FLAG = frozenset({"-print", "-print0", "-prune", "-o", "-a", "-not", "!", "(", ")",
                        "-empty", "-ls", "-or", "-and", "-true", "-false", "-depth"})
_FIND_EXEC = frozenset({"-exec", "-execdir", "-ok", "-okdir"})


def _find(args: list, ctx: _Ctx, depth: int, chain: int) -> None:
    i, n = 0, len(args)
    while i < n and args[i].value in ("-L", "-H", "-P"):
        i += 1
    while i < n and not args[i].value.startswith("-") and args[i].value not in ("!", "(", ")"):
        _arg(args[i], ctx)                        # the starting points
        i += 1
    while i < n:
        word = args[i]
        if word.runtime:
            raise _Excluded
        value = word.value
        if value in _FIND_VALUE:
            if i + 1 >= n or args[i + 1].runtime:
                raise _Excluded
            _mentions(args[i + 1])
            if value == "-newer":
                _path_ok(args[i + 1], ctx)
            i += 2
        elif value in _FIND_FLAG:
            i += 1
        elif value in _FIND_EXEC:
            j = i + 1
            while j < n and args[j].value not in (";", "+"):
                j += 1
            if j >= n or j == i + 1:
                raise _Excluded
            inner = [_Word(w.raw, w.value, True, w.glob, w.start, w.end) if "{}" in w.value
                     else w for w in args[i + 1:j]]
            _command(inner, ctx, depth, chain + 1)
            i = j + 1
        else:
            raise _Excluded                       # -delete, -fprint, -fls, anything unknown


def _cd(name, args, ctx, depth, chain) -> None:
    """A plain `cd <literal dir>` link of a top-level && chain into an existing folder in a
    read root; any other directory change leaves the cwd unknown, so it raises."""
    if not ctx.directory_change_allowed_here or depth != 0 or chain != 0:
        raise _Excluded
    if len(args) != 1 or args[0].runtime or args[0].glob:
        raise _Excluded
    value = args[0].value
    if not value or value.startswith(("-", "+")):
        raise _Excluded                           # cd -, zsh's cd -1 / +1 stack entries
    if not os.path.isabs(value) and os.environ.get("CDPATH", ""):
        raise _Excluded
    # zsh and bash cut `..` from the text before following links, so through a linked
    # folder the shell lands where realpath does not; the hook would track the wrong cwd.
    if ".." in value.split("/"):
        raise _Excluded
    _arg(args[0], ctx)
    targets = {os.path.realpath(os.path.join(cwd, value)) for cwd in ctx.cwds}
    for target in targets:
        if not os.path.isdir(target):
            raise _Excluded
        _place_ok(target, target)
    ctx.cwds = targets
    ctx.moved = True
    ctx.every_directory_entered_so_far |= targets


def _env(name, args, ctx, depth, chain) -> None:
    i = 0
    while i < len(args) and _ASSIGN.fullmatch(args[i].raw):
        _assignment(args[i])
        ctx.an_environment_assignment_was_seen = True
        i += 1
    _command(args[i:], ctx, depth, chain + 1)


def _command_word(name, args, ctx, depth, chain) -> None:
    if args and args[0].value in ("-v", "-V"):
        _all_args(args[1:], ctx)
        return
    if args and args[0].value == "-p":
        args = args[1:]
    _command(args, ctx, depth, chain + 1)


def _nice(name, args, ctx, depth, chain) -> None:
    if len(args) > 1 and args[0].value == "-n" and re.fullmatch(r"-?\d+", args[1].value):
        args = args[2:]
    elif args and re.fullmatch(r"-\d+", args[0].value):
        args = args[1:]
    _command(args, ctx, depth, chain + 1)


def _time(name, args, ctx, depth, chain) -> None:
    if args and args[0].value == "-p":
        args = args[1:]
    _command(args, ctx, depth, chain + 1)


def _timeout(name, args, ctx, depth, chain) -> None:
    i = 0
    while i < len(args) and args[i].value.startswith("-"):
        value = args[i].value
        if value in ("-s", "-k", "--signal", "--kill-after"):
            i += 2
        elif value in ("--preserve-status", "--foreground", "-v", "--verbose") or \
                value.startswith(("--signal=", "--kill-after=")):
            i += 1
        else:
            raise _Excluded
    if i >= len(args) or not re.fullmatch(r"\d+(\.\d+)?[smhd]?", args[i].value):
        raise _Excluded
    _command(args[i + 1:], ctx, depth, chain + 1)


def _xargs(name, args, ctx, depth, chain) -> None:
    i, marker = 0, None
    while i < len(args) and args[i].value.startswith("-"):
        value = args[i].value
        if value in ("-0", "-r", "-t", "--null", "--no-run-if-empty", "--verbose"):
            i += 1
        elif value in ("-n", "-L", "-P"):
            if i + 1 >= len(args) or not args[i + 1].value.isdigit():
                raise _Excluded
            i += 2
        elif re.fullmatch(r"-[nLP]\d+", value):
            i += 1
        elif value == "-I" and i + 1 < len(args):
            marker, i = args[i + 1].value, i + 2
        elif value.startswith("-I") and len(value) > 2:
            marker, i = value[2:], i + 1
        else:
            raise _Excluded
    inner = args[i:]
    if not inner:
        raise _Excluded
    if marker:
        inner = [_Word(w.raw, w.value, True, w.glob, w.start, w.end) if marker in w.value
                 else w for w in inner]
    else:
        inner = inner + [_Word(_SUB, "", True, False, -1, -1)]
    _command(inner, ctx, depth, chain + 1)


def _passthrough(name, args, ctx, depth, chain) -> None:
    """rtk and tcount run the command that follows them."""
    if name == "rtk" and args and args[0].value == "proxy":
        args = args[1:]
    _command(args, ctx, depth, chain + 1)


def _shell(name, args, ctx, depth, chain) -> None:
    i, payload = 0, None
    while i < len(args):
        value = args[i].value
        if value == "-o" and i + 1 < len(args) and args[i + 1].value == "pipefail":
            i += 2
        elif re.fullmatch(r"-[eux]*c[eux]*", value):
            if i + 1 >= len(args):
                raise _Excluded
            payload, i = args[i + 1], i + 2
            break
        elif re.fullmatch(r"-[eux]+", value):
            i += 1
        else:
            raise _Excluded                       # bash x.sh, bash with stdin, -l, -i
    if payload is None or i != len(args) or payload.runtime or payload.glob:
        raise _Excluded
    _script(payload.value, ctx, depth + 1, None)


def _eval(name, args, ctx, depth, chain) -> None:
    if not args or any(w.runtime or w.glob for w in args):
        raise _Excluded
    _script(" ".join(w.value for w in args), ctx, depth + 1, None)


_GIT_READ = frozenset({"status", "log", "diff", "show", "rev-parse", "ls-files", "blame",
                       "rev-list", "merge-base", "describe", "ls-tree"})
_GIT_OUTPUT_OPTION_NAMES = ("output", "output-directory", "ext-diff", "open-files-in-pager")
_GIT_FETCH_FLAG = frozenset({"-q", "--quiet", "-v", "--verbose", "--all", "--tags",
                             "--no-tags", "--dry-run"})
_BRANCH_LIST = frozenset({"-a", "-r", "-v", "-vv", "-l", "--list", "--all", "--remotes",
                          "--show-current", "--no-color", "--color", "--verbose"})
_ADD_FLAGS = frozenset({"-A", "--all", "-u", "--update", "-N", "--intent-to-add", "-v",
                        "--verbose", "--"})
_COMMIT_VALUE = frozenset({"-m", "--message", "--author", "--trailer", "-F", "--file"})
_COMMIT_FLAGS = frozenset({"-a", "--all", "-q", "--quiet", "-s", "--signoff",
                           "--allow-empty"})


def _git(name, args, ctx, depth, chain) -> None:
    i = 0
    git_call_cwds = None
    while i < len(args) and args[i].value.startswith("-"):
        value = args[i].value
        if value == "-C" and i + 1 < len(args):
            git_call_cwds = _git_dash_c_directories(args[i + 1], git_call_cwds or ctx.cwds)
            i += 2
        elif value in ("--no-pager", "-P", "--no-optional-locks"):
            i += 1
        else:
            raise _Excluded                       # -c, --config-env, --git-dir, --exec-path
    if i >= len(args) or args[i].runtime:
        raise _Excluded
    if git_call_cwds is None:
        _git_subcommand(args[i:], ctx)
        return
    cwds_outside_this_git_call = ctx.cwds
    ctx.cwds = git_call_cwds
    try:
        _git_subcommand(args[i:], ctx)
    finally:
        ctx.cwds = cwds_outside_this_git_call


def _git_dash_c_directories(word: _Word, base_cwds: set) -> set:
    """The folders `git -C <word>` runs in, from each of `base_cwds`: existing literal
    folders in a read root. They hold for that one git call only."""
    if word.runtime or word.glob or not word.value:
        raise _Excluded
    _mentions(word)
    targets = {os.path.realpath(os.path.join(cwd, os.path.expanduser(word.value)))
               for cwd in base_cwds}
    for target in targets:
        if not os.path.isdir(target):
            raise _Excluded
        _place_ok(target, target)
    return targets


def _git_subcommand(args: list, ctx: _Ctx) -> None:
    # A repository's own config can name programs git runs (core.fsmonitor, a pager, a
    # diff driver), so git is known safe only in the project or the active worktree.
    roots = _validated_project_and_worktree_roots()
    if not roots or not all(any(_inside(os.path.realpath(cwd).casefold(), root.casefold())
                                for root in roots) for cwd in ctx.cwds):
        raise _Excluded
    sub, rest = args[0].value, args[1:]
    if sub in ("add", "commit"):
        _git_change(sub, rest, ctx)
        return
    _all_args(rest, ctx)
    values = [w.value for w in rest]
    if any(_long_option_abbreviates_refused(v, _GIT_OUTPUT_OPTION_NAMES) for v in values):
        raise _Excluded
    if sub in _GIT_READ:
        return
    if sub == "branch":
        listing = "-l" in values or "--list" in values
        for value in values:
            if value.startswith("-"):
                if value not in _BRANCH_LIST and not value.startswith(
                        ("--sort=", "--format=", "--color=", "--contains", "--merged",
                         "--no-merged", "--points-at")):
                    raise _Excluded
            elif not listing:
                raise _Excluded
        return
    if sub == "worktree" and values[:1] == ["list"]:
        if any(v not in ("--porcelain", "-v", "--verbose", "-z") for v in values[1:]):
            raise _Excluded
        return
    if sub == "fetch":
        for value in values:
            if value.startswith("-"):
                if value not in _GIT_FETCH_FLAG:
                    raise _Excluded               # git takes any prefix: --upl is --upload-pack
            elif not _git_fetch_name_is_plain(value):
                raise _Excluded
        return
    # The listing alone: -v and get-url print remote URLs, which can carry a token.
    if sub == "remote" and values == []:
        return
    raise _Excluded


def _git_fetch_name_is_plain(value: str) -> bool:
    """A remote or branch name: no refspec colon, URL, absolute path or `..` step."""
    if not re.fullmatch(r"[A-Za-z0-9._/-]+", value) or value in (".", ".."):
        return False
    if value.startswith(("/", "./", "../")):
        return False
    return ".." not in value.split("/")


def _git_change(sub: str, rest: list, ctx: _Ctx) -> None:
    if sub == "add":
        if not rest:
            raise _Excluded
        for word in rest:
            if word.value.startswith("-") and word.value not in _ADD_FLAGS:
                raise _Excluded                   # -f, -p, -e, --chmod ...
            _arg(word, ctx)
    else:
        i, message = 0, False
        while i < len(rest):
            value = rest[i].value
            if value in _COMMIT_VALUE:
                if i + 1 >= len(rest):
                    raise _Excluded
                if value in ("-m", "--message"):
                    message = True
                    if rest[i + 1].glob:
                        raise _Excluded
                else:
                    _arg(rest[i + 1], ctx)
                i += 2
            elif value.startswith("--message="):
                message, i = True, i + 1
            elif value in _COMMIT_FLAGS:
                i += 1
            else:
                raise _Excluded                   # --amend, --no-verify, -n, paths, ...
        if not message:
            raise _Excluded
    ctx.commits = True


def _python(args: list, ctx: _Ctx) -> None:
    if len(args) < 2 or args[0].value != "-m" or args[1].value != "pytest":
        raise _Excluded                           # -c code, a script, any other module
    _pytest("pytest", args[2:], ctx, 0, 0)


# pytest options are allowed by name, not refused by name: plugins add options that write
# files, upload results or load code, and argparse reads a prefix as the full name.
_PYTEST_FLAG = frozenset({"--lf", "--last-failed", "--ff", "--failed-first", "--nf",
                          "--new-first", "--sw", "--stepwise", "--sw-skip", "--co",
                          "--collect-only", "--exitfirst", "--quiet", "--verbose",
                          "--showlocals", "--no-header", "--no-summary", "--disable-warnings",
                          "--strict-markers", "--runxfail", "--setup-show"})
_PYTEST_FLAG_PATTERN = re.compile(r"-[qvxsl]+|-r[fEsxXpPaAwN]+|-n(?:\d+|auto|logical)")
_PYTEST_CHOICE = {
    "--tb": r"auto|long|short|line|native|no",
    "--maxfail": r"\d+",
    "--durations": r"\d+",
    "--durations-min": r"\d+(?:\.\d+)?",
    "--color": r"yes|no|auto",
    "--capture": r"fd|sys|no|tee-sys",
    "--import-mode": r"prepend|append|importlib",
    "-n": r"\d+|auto|logical",
    "--numprocesses": r"\d+|auto|logical",
    "--dist": r"load|loadscope|loadfile|loadgroup|worksteal|no|each",
    "--timeout": r"\d+(?:\.\d+)?",
}
_PYTEST_EXPRESSION = frozenset({"-k", "-m"})
_PYTEST_PATH_VALUE = frozenset({"--deselect", "--ignore", "--ignore-glob"})


def _pytest(name, args, ctx, depth, chain) -> None:
    i = 0
    while i < len(args):
        word = args[i]
        value = word.value
        if word.runtime:
            raise _Excluded
        if not value.startswith("-"):
            _arg(word, ctx)
            i += 1
            continue
        if value in _PYTEST_FLAG or _PYTEST_FLAG_PATTERN.fullmatch(value):
            i += 1
            continue
        option, equals, operand = value.partition("=")
        operand_word = None
        if equals and option.startswith("--"):
            i += 1
        elif not equals and i + 1 < len(args) and not args[i + 1].runtime:
            operand_word = args[i + 1]
            operand = operand_word.value
            i += 2
        else:
            raise _Excluded
        if operand.startswith("-"):
            raise _Excluded
        if option in _PYTEST_EXPRESSION and operand_word is not None:
            _mentions(operand_word)
        elif option in _PYTEST_PATH_VALUE and operand:
            _arg(operand_word or word, ctx)
        elif option not in _PYTEST_CHOICE or not re.fullmatch(_PYTEST_CHOICE[option], operand):
            raise _Excluded
    _runner_stays_inside_project_or_worktree(args, ctx)


def _run_tests(name, args, ctx, depth, chain) -> None:
    if any(w.value.startswith("-") for w in args):
        raise _Excluded                           # --raw runs any command; the rest reach pytest
    _all_args(args, ctx)
    _runner_stays_inside_project_or_worktree(args, ctx)


def _pnpm(name, args, ctx, depth, chain) -> None:
    i = 0
    while i < len(args) and args[i].value in ("--filter", "-F", "-r", "--recursive"):
        if args[i].value in ("--filter", "-F"):
            if i + 1 >= len(args) or args[i + 1].runtime or \
                    not re.fullmatch(r"[A-Za-z0-9@._/*!^-]+", args[i + 1].value):
                raise _Excluded
            i += 2
        else:
            i += 1
    if i >= len(args):
        raise _Excluded
    sub, rest = args[i].value, args[i + 1:]
    if sub == "run":
        if not rest or rest[0].value not in ("test", "build", "lint"):
            raise _Excluded
        rest = rest[1:]
    elif sub not in ("test", "build", "lint", "install", "i"):
        raise _Excluded
    for word in args[:i] + rest:
        value = word.value
        # pnpm reads a long option from any unambiguous prefix (`--di` is --dir).
        if _long_option_abbreviates_refused(value, ("dir", "prefix", "global", "ignore-scripts",
                                                    "config", "workspace-root")):
            raise _Excluded
        if value.startswith("-") and not value.startswith("--") and set(value[1:]) & set("Cgw"):
            raise _Excluded
    if sub in ("install", "i") and any(w.value not in _PNPM_INSTALL_FLAG for w in rest):
        raise _Excluded                           # a package spec, --registry, --config.* ...
    _all_args(args[:i] + rest, ctx)
    _runner_stays_inside_project_or_worktree(args[:i] + rest, ctx)


# pnpm install with the lockfile and the project's own settings, nothing named on the line.
_PNPM_INSTALL_FLAG = frozenset({"--frozen-lockfile", "--prefer-frozen-lockfile", "--offline",
                                "--prefer-offline", "--silent", "-s"})
_UV_RUN_FLAG = frozenset({"--frozen", "--no-sync", "-q", "--quiet", "--offline", "--locked",
                          "--all-extras", "--no-dev", "--isolated"})
_UV_RUN_VALUE = frozenset({"--python", "--extra", "--group", "-p"})
# uv sync and uv pip install: the project's own index and lockfile only. No --index*,
# --find-links, -i, -f, -r, -e, -c, --with*, URL, VCS, file or path spec is on either list.
_UV_SYNC_FLAG = _UV_RUN_FLAG - {"--no-sync", "--isolated"} | {"--dev", "--inexact",
                                                              "--all-packages",
                                                              "--no-install-project"}
_UV_SYNC_VALUE = frozenset({"--python", "--extra", "--group", "-p", "--package"})
_UV_PIP_FLAG = frozenset({"-q", "--quiet", "-U", "--upgrade", "--offline", "--no-cache",
                          "--reinstall"})
_UV_PIP_VALUE = frozenset({"--python", "-p"})
# A registry package by name: name[extras] and version clauses, nothing else.
_PACKAGE_SPEC = re.compile(
    r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?(?:\[[A-Za-z0-9._-]+(?:,[A-Za-z0-9._-]+)*\])?"
    r"(?:(?:===|==|!=|~=|<=|>=|<|>)[A-Za-z0-9.*+!_-]+"
    r"(?:,(?:===|==|!=|~=|<=|>=|<|>)[A-Za-z0-9.*+!_-]+)*)?")


def _uv_options(rest: list, flags: frozenset, values: frozenset, specs: bool, ctx) -> None:
    """Every word is a listed flag, a listed value flag and its plain value, or (specs) a
    registry package spec; any other word, `--flag=value` spelling included, raises."""
    i = 0
    while i < len(rest):
        word = rest[i]
        if word.runtime or word.glob:
            raise _Excluded
        if word.value in flags:
            i += 1
        elif word.value in values and i + 1 < len(rest) and \
                re.fullmatch(r"[A-Za-z0-9._-]+", rest[i + 1].value) and not rest[i + 1].runtime:
            _arg(rest[i + 1], ctx)
            i += 2
        elif specs and _PACKAGE_SPEC.fullmatch(word.value) and not word.value.endswith(
                (".whl", ".zip", ".tar.gz", ".tgz")):
            _arg(word, ctx)
            i += 1
        else:
            raise _Excluded


def _uv(name, args, ctx, depth, chain) -> None:
    if not args:
        raise _Excluded
    sub, rest = args[0].value, args[1:]
    if any(w.value.startswith(("--directory", "--project", "--config-file")) for w in rest):
        raise _Excluded
    if sub == "sync":
        _uv_options(rest, _UV_SYNC_FLAG, _UV_SYNC_VALUE, False, ctx)
        _runner_stays_inside_project_or_worktree(rest, ctx)
        return
    if sub == "pip" and rest[:1] and rest[0].value == "install":
        if len(rest) < 2:
            raise _Excluded
        _uv_options(rest[1:], _UV_PIP_FLAG, _UV_PIP_VALUE, True, ctx)
        _runner_stays_inside_project_or_worktree(rest, ctx)
        return
    if sub != "run":
        raise _Excluded
    i = 0
    while i < len(rest) and rest[i].value.startswith("-"):
        value = rest[i].value
        if value in _UV_RUN_FLAG:
            i += 1
        elif value in _UV_RUN_VALUE and i + 1 < len(rest) and not rest[i + 1].runtime and \
                re.fullmatch(r"[A-Za-z0-9._-]+", rest[i + 1].value):
            _arg(rest[i + 1], ctx)
            i += 2
        else:
            raise _Excluded                       # --with*, --index*, --script, -m ...
    _runner_stays_inside_project_or_worktree(rest[:i], ctx)
    _command(rest[i:], ctx, depth, chain + 1)


def _cargo(name, args, ctx, depth, chain) -> None:
    if not args or args[0].value not in ("build", "test"):
        raise _Excluded
    values = [w.value for w in args]
    separator = values.index("--") if "--" in values else len(values)
    for value in values[:separator]:
        if value.startswith(("--config", "-Z", "--target-dir", "--artifact-dir", "--out-dir",
                             "+", "--manifest-path")):
            raise _Excluded
        # clap bundles short options, so -qC or -vZ still reach -C and -Z.
        if value.startswith("-") and not value.startswith("--") and set(value[1:]) & set("CZ"):
            raise _Excluded
    _cargo_test_binary_options(values[separator + 1:])
    _all_args(args[1:], ctx)
    _runner_stays_inside_project_or_worktree(args[1:], ctx)


def _cargo_test_binary_options(values: list) -> None:
    """The words after `--` go to the test binary: only filters and display options, never
    one that names a file (--logfile) or a format that writes one."""
    i = 0
    while i < len(values):
        value = values[i]
        if value in ("--nocapture", "--exact", "--ignored", "--include-ignored", "-q",
                     "--quiet", "--show-output") or re.fullmatch(r"--test-threads=\d+", value):
            i += 1
        elif value in ("--skip", "--test-threads") and i + 1 < len(values) and \
                re.fullmatch(r"[A-Za-z0-9_:]+", values[i + 1]):
            i += 2
        elif re.fullmatch(r"[A-Za-z0-9_:]+", value):
            i += 1
        else:
            raise _Excluded


def _go(name, args, ctx, depth, chain) -> None:
    if not args or args[0].value not in ("test", "build"):
        raise _Excluded
    for word in args[1:]:
        flag = word.value.lstrip("-").split("=", 1)[0]
        if word.value.startswith("-") and (
                flag in ("exec", "toolexec", "o", "overlay", "modfile", "trace", "outputdir",
                         "C", "pgo", "mod", "args", "ldflags", "gcflags", "asmflags",
                         "gccgoflags") or flag.endswith("profile")
                or flag.startswith(("test.", "pkgdir"))):
            raise _Excluded
    _all_args(args[1:], ctx)
    _runner_stays_inside_project_or_worktree(args[1:], ctx)


def _make(name, args, ctx, depth, chain) -> None:
    targets, i = 0, 0
    while i < len(args):
        value = args[i].value
        if args[i].runtime:
            raise _Excluded
        if value in ("-k", "-s", "--no-print-directory") or re.fullmatch(r"-j\d*", value):
            if value == "-j" and i + 1 < len(args) and args[i + 1].value.isdigit():
                i += 1
            i += 1
            continue
        if value.startswith("-") or not re.fullmatch(r"[A-Za-z0-9._/-]+", value):
            raise _Excluded                        # -f, -C, -e, VAR=value
        targets += 1
        i += 1
    if not targets:
        raise _Excluded
    _all_args(args, ctx)
    _runner_stays_inside_project_or_worktree(args, ctx)


def _repact(name, args, ctx, depth, chain) -> None:
    if not args or args[0].value not in ("inspect", "report", "help", "--help"):
        raise _Excluded
    _all_args(args[1:], ctx)


def _env_get(name, args, ctx, depth, chain) -> None:
    if len(args) != 2 or args[0].value != "--keys" or args[1].runtime or args[1].glob:
        raise _Excluded


_HANDLERS = {
    "cd": _cd, "env": _env, "command": _command_word, "nice": _nice, "time": _time,
    "timeout": _timeout, "xargs": _xargs, "rtk": _passthrough, "tcount": _passthrough,
    "bash": _shell, "sh": _shell, "zsh": _shell, "eval": _eval, "git": _git,
    "pytest": _pytest, "run-tests": _run_tests, "pnpm": _pnpm, "uv": _uv, "cargo": _cargo,
    "go": _go, "make": _make, "repact": _repact, "env-get": _env_get,
}


# ── guards that must stay silent ────────────────────────────────────────────────────────
def _merge_gated(command: str, cwd: str) -> None:
    """What the merge check gates: merges, PR merge or close, force pushes, branch deletes,
    pushes to main or master, and a git alias that runs one."""
    from shared.merge_guard_common import (
        bound_long_runs, canonical_spelling, flag_flood, is_dangerous_command)
    from merge_guard_pre import _alias_danger

    spelled = canonical_spelling(command)
    probe = bound_long_runs(spelled)
    if flag_flood(probe) or is_dangerous_command(probe) or is_dangerous_command(spelled):
        raise _Excluded
    if _alias_danger(probe, cwd) is not None:
        raise _Excluded


def _commit_check_passes(payload: dict) -> None:
    """git add / git commit are known safe only when git_commit_check, run on this same
    payload, exits 0 with no decision at all. Run apart, so its timeout holds."""
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "git_commit_check.py")
    probe = {key: payload.get(key) for key in ("session_id", "cwd", "tool_name", "tool_input",
                                               "permission_mode")}
    probe["hook_event_name"] = "PreToolUse"
    try:
        done = subprocess.run([sys.executable, script], input=json.dumps(probe), text=True,
                              capture_output=True, timeout=_COMMIT_CHECK_SECONDS,
                              cwd=payload.get("cwd"))
    except (OSError, subprocess.SubprocessError):
        raise _Excluded
    out = done.stdout.strip()
    if done.returncode != 0 or done.stderr.strip():
        raise _Excluded
    if out and json.loads(out) != {"suppressOutput": True}:
        raise _Excluded


# ── file tools ──────────────────────────────────────────────────────────────────────────
def _file_tool(payload: dict, tool: str, tool_input: dict, cwd: str) -> None:
    required, optional = _KEYS[tool]
    keys = set(tool_input)
    if not required <= keys or keys - required - optional:
        raise _Excluded
    path_key = "notebook_path" if tool == "NotebookEdit" else (
        "path" if tool in ("Grep", "Glob") else "file_path")
    raw = tool_input.get(path_key, cwd if tool in ("Grep", "Glob") else None)
    if not isinstance(raw, str) or not raw or _control(raw) or "\t" in raw or "\n" in raw:
        raise _Excluded
    from shell.env.names import mentions_class, token_protected

    if mentions_class(raw):
        raise _Excluded
    target = os.path.join(cwd, os.path.expanduser(raw))
    _place_ok(target, cwd)
    real = os.path.realpath(target)
    if tool == "Read":
        import env_guard

        if env_guard.decide(dict(payload)) is not None:
            raise _Excluded
        return
    if tool in ("Grep", "Glob"):
        pattern = tool_input.get("pattern")
        if not isinstance(pattern, str):
            raise _Excluded
        if tool == "Glob":
            parts = pattern.replace("\\", "/").split("/")
            if os.path.isabs(pattern) or ".." in parts or mentions_class(pattern) or \
                    token_protected(pattern, real):
                raise _Excluded
        else:
            import env_guard

            if env_guard.grep_output(tool_input, cwd) is not None:
                raise _Excluded
            positive_globs = [each for each in str(tool_input.get("glob", "")).split()
                              if not each.startswith("!")]

            def grep_tool_leaves_this_name_out(name: str) -> bool:
                return _grep_tool_leaves_this_name_out(name) or (
                    name in _VERSION_CONTROL_FOLDERS_THE_GREP_TOOL_EXCLUDES and
                    not any(_glob_could_match_name(each, name) for each in positive_globs))

            for resolved in _real_and_lexical_resolutions(target):
                if os.path.isdir(resolved):
                    _walk_tree_checking_every_entry(resolved, grep_tool_leaves_this_name_out)
        return
    roots = _validated_project_and_worktree_roots()
    if not roots:
        raise _Excluded
    real_project = roots[0]
    if not _inside(real.casefold(), real_project.casefold()):
        raise _Excluded
    for each in (os.path.relpath(real, real_project),
                 os.path.relpath(os.path.normpath(target), real_project)):
        parts = [p.casefold() for p in each.split(os.sep)]
        if ".." in parts or any(p in _WRITE_NEVER for p in parts):
            raise _Excluded
        if any(folder == ".github" and child == "workflows"
               for folder, child in zip(parts, parts[1:])):
            raise _Excluded
    if os.path.isfile(real) and os.stat(real).st_nlink > 1:
        raise _Excluded
    if len(roots) > 1 and not _inside(real.casefold(), roots[1].casefold()):
        raise _Excluded
    from settings_guard import decide as settings_decide

    if settings_decide(dict(payload)) is not None:
        raise _Excluded
    if len(roots) > 1:
        from worktree_guard import check_worktree_boundary

        if check_worktree_boundary(target, os.environ["PACT_WORKTREE_PATH"]) is not None:
            raise _Excluded


def _grep_tool_leaves_this_name_out(name: str) -> bool:
    """A name the Grep tool's .env exclusion glob (env_guard's rewrite) keeps rg from
    searching, file or folder, matched the way rg matches a slash-free glob."""
    from shell.env.programs import GREP_EXCLUSION

    return any(fnmatch.fnmatchcase(name, pattern[1:])
               for pattern in GREP_EXCLUSION.split() if pattern.startswith("!"))


# The Grep tool adds its own exclusion globs for these folders, but whether they come
# before or after the call's own globs is not known; a positive glob that could match one
# may reopen it, so the walk then enters it.
_VERSION_CONTROL_FOLDERS_THE_GREP_TOOL_EXCLUDES = frozenset(
    {".git", ".svn", ".hg", ".bzr", ".jj", ".sl"})


def _glob_could_match_name(glob_pattern: str, name: str) -> bool:
    if any(c in glob_pattern for c in "{[\\"):
        return True
    return fnmatch.fnmatchcase(name, glob_pattern) or \
        fnmatch.fnmatchcase(name, glob_pattern.rstrip("/").rsplit("/", 1)[-1])
