"""repact-doctor's `compact`, `sandbox`, `moves` and `growthbook` checks: host settings a run needs.

Location: pact-plugin/bin/_doctor_settings.py. Used by bin/_doctor_state.py (LATE_CHECKS),
which run_checks in bin/_doctor.py runs last. Stdlib only. Reads, never writes: both keys are
the owner's choice, so the checks name the key and the file and leave the edit to them.

Settings are read from the user file (<config root>/settings.json) and the project's
.claude/settings.json and .claude/settings.local.json, the local file winning, then the shared
project file, then the user file, as Claude Code applies them. Managed settings and
`--settings` are not read. A missing, unreadable or malformed file adds nothing.

compact: the effective auto-compact window and where it comes from. The variable
CLAUDE_CODE_AUTO_COMPACT_WINDOW beats every setting (a settings `env` block beats the shell, as
the host applies it); then the top-level `autoCompactWindow`; unset means the host default
("auto"). `modelSettings.<model>.autoCompactWindow`, which /autocompact saves since 2.1.288,
beats the top-level key of its own file but not a higher file's.

  green  the window is at or below the ceiling, or the host default
  amber  the window, or a per-model window a session would use, is above the ceiling

The ceiling is 350000 tokens, or PACT_COMPACT_WINDOW_CEILING (reference/config.md).

sandbox (CC-29): since Claude Code 2.1.325 sandboxed Bash asks before each call unless
`sandbox.autoAllowBashIfSandboxed` is true; while unattended every ask becomes a deny. With the
sandbox on at all, `git worktree add` fails (CC-24, Claude Code 2.1.341), so `repact dispatch`
must run with the sandbox off.

  green  the sandbox is off
  amber  on: names the worktree failure, and without autoAllowBashIfSandboxed the file and key

moves (CC-69): since Claude Code 2.1.340 an agent in acceptEdits mode cannot run `mv` or `git mv`
(both prompt, and an unattended prompt is a deny); 11 of 12 rePACT agents run in acceptEdits
unless the session's mode is bypassPermissions. A note, always green: it names the default mode
(`permissions.defaultMode`) and, when that is not bypassPermissions, the limit. A mode given on
the command line is not seen.

growthbook: DISABLE_GROWTHBOOK is retired, and not neutral (README, Task tools): it stops claude.ai
account plugins loading and forces the default feature flags, which withhold the Task tools unless
CLAUDE_CODE_ENABLE_TODO_TOOLS is set. Read like the variables above: a settings `env` block beats
the shell. Any value but absent, null or empty counts as set; the remedy counts only when it is
true, a non-zero number or a string other than empty, 0, false, no or off.

  green  DISABLE_GROWTHBOOK unset
  amber  set, with CLAUDE_CODE_ENABLE_TODO_TOOLS on: remove it
  red    set, with CLAUDE_CODE_ENABLE_TODO_TOOLS off: the Task tools are withheld
"""
from __future__ import annotations

import math
import re
from typing import Any, Iterator, List, Optional, Tuple

from _doctor_dirs import _printable, _sources, load_settings
from _doctor_result import Result, _capped

WINDOW_ENV = "CLAUDE_CODE_AUTO_COMPACT_WINDOW"
CEILING_ENV = "PACT_COMPACT_WINDOW_CEILING"
DEFAULT_CEILING = 350_000
WINDOW_KEY = "autoCompactWindow"
AUTO = "auto"
BYPASS = "bypassPermissions"
RETIRED_ENV = "DISABLE_GROWTHBOOK"
TODO_ENV = "CLAUDE_CODE_ENABLE_TODO_TOOLS"
_OFF_WORDS = ("", "0", "false", "no", "off")
WORKTREE_NOTE = ("with the sandbox on, `git worktree add` fails (Claude Code 2.1.341), so run "
                 "repact dispatch with the sandbox off")
MAX_TOKENS = 1_000_000_000   # no model has a window this size: a larger value is a typo
SHOWN_CHARS = 40
_NUMBER = re.compile(r"(\d{1,10}(?:\.\d{1,6})?)([kKmM]?)")
_SCALE = {"": 1, "k": 1_000, "K": 1_000, "m": 1_000_000, "M": 1_000_000}

Scope = Tuple[str, dict]


def parse_window(value: Any) -> Any:
    """A positive token count (int), AUTO, or None when the value is not usable. Takes a
    JSON number or a string such as "400000", "500k" or "1M" (the variable's forms)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, float):
        value = int(value) if math.isfinite(value) and value.is_integer() else None
    elif isinstance(value, str):
        text = value.strip()
        if text.lower() == AUTO:
            return AUTO
        match = _NUMBER.fullmatch(text)
        value = round(float(match.group(1)) * _SCALE[match.group(2)]) if match else None
    if isinstance(value, int) and 0 < value <= MAX_TOKENS:
        return value
    return None


def _shown(value: Any) -> str:
    return _printable(repr(value))[:SHOWN_CHARS]


def _scopes(ctx) -> List[Scope]:
    """(label, settings object) for each readable settings file, highest precedence first."""
    loaded = []
    for label, path, _base in reversed(_sources(ctx)):
        data = load_settings(path)
        if data is not None:
            loaded.append((label, data))
    return loaded


def _env_value(ctx, scopes: List[Scope], name: str) -> Tuple[Any, str]:
    """A variable as a session here sees it, and where it is set: a settings `env` block (the
    highest file first) beats the shell, as Claude Code applies it. (None, "") when unset."""
    for label, data in scopes:
        block = data.get("env")
        if isinstance(block, dict) and name in block:
            return block[name], f"{label} env"
    if name in ctx.env:
        return ctx.env[name], "the environment"
    return None, ""


def _ceiling(ctx, scopes: List[Scope]) -> Tuple[int, List[str]]:
    raw, where = _env_value(ctx, scopes, CEILING_ENV)
    value = parse_window(raw) if raw is not None else None
    if raw is None or isinstance(value, int):
        return (DEFAULT_CEILING if raw is None else value), []
    return DEFAULT_CEILING, [f"{CEILING_ENV} {_shown(raw)} in {where} is not a token count; "
                             f"using {DEFAULT_CEILING}"]


def _window(ctx, scopes: List[Scope]) -> Tuple[Any, str, List[str]]:
    """(window, source, notes): a token count or AUTO and where it is set, or None and "" for
    the host default. A value the host cannot use is skipped with a note."""
    notes = []
    raw, where = _env_value(ctx, scopes, WINDOW_ENV)
    if raw is not None:
        value = parse_window(raw)
        if value is not None:
            return value, f"{WINDOW_ENV} in {where}", notes
        notes.append(f"{WINDOW_ENV} {_shown(raw)} in {where} is not usable; the host ignores it")
    for label, data in scopes:
        if WINDOW_KEY in data:
            value = parse_window(data[WINDOW_KEY])
            if value is not None:
                return value, label, notes
            notes.append(f"{label}: {WINDOW_KEY} {_shown(data[WINDOW_KEY])} is not a token "
                         "count or \"auto\"; skipped")
    return None, "", notes


def _model_entries(data: dict) -> Iterator[Tuple[str, Any]]:
    models = data.get("modelSettings")
    for model, entry in (models.items() if isinstance(models, dict) else ()):
        if isinstance(entry, dict) and WINDOW_KEY in entry:
            yield str(model), entry[WINDOW_KEY]


def _per_model(scopes: List[Scope]) -> List[Tuple[str, str, int]]:
    """(label, model, tokens) for each per-model window a session on that model would use:
    one in a lower file than a top-level window, or than the same model's entry, loses."""
    found, seen = [], set()
    for label, data in scopes:
        for model, raw in _model_entries(data):
            value = parse_window(raw)
            if model not in seen and value is not None:
                seen.add(model)
                if isinstance(value, int):
                    found.append((label, model, value))
        if parse_window(data.get(WINDOW_KEY)) is not None:
            break
    return found


def check_compact(ctx) -> Result:
    scopes = _scopes(ctx)
    ceiling, notes = _ceiling(ctx, scopes)
    window, source, skipped = _window(ctx, scopes)
    notes += skipped
    if window is None:
        shown = "host default (auto)"
    else:
        shown = f"host default (auto, {source})" if window == AUTO else f"{window} ({source})"
    models = [] if source.startswith(WINDOW_ENV) else _per_model(scopes)
    over = [f"{label}: modelSettings.{_printable(model)[:SHOWN_CHARS]}.{WINDOW_KEY} {tokens} "
            "is above the ceiling (/autocompact saves it there)"
            for label, model, tokens in models if tokens > ceiling]
    high = isinstance(window, int) and window > ceiling
    # Unset or "auto" sets no cap: on 1M-context models the host's own window runs past the ceiling.
    uncapped = window is None or window == AUTO
    if not (high or over or uncapped):
        return Result("compact", "auto-compact window", "green",
                      f"auto-compact window {shown}; ceiling {ceiling}", _capped(notes))
    if high:
        summary = f"auto-compact window {shown} is above the {ceiling} ceiling"
    elif over:
        summary = (f"{len(over)} per-model auto-compact window(s) above the {ceiling} ceiling; "
                   f"default {shown}")
    else:
        summary = (f"auto-compact window {shown} sets no cap; on 1M-context models it can run "
                   f"past the {ceiling} ceiling")
    if source.startswith(WINDOW_ENV):
        lower = f"lower or unset {WINDOW_ENV} (it beats every setting)"
    elif window is None:
        lower = f"set {WINDOW_KEY} to {ceiling} or less in your user settings, or with /autocompact"
    else:
        lower = "lower it in that file or with /autocompact"
    return Result("compact", "auto-compact window", "amber", summary,
                  _capped(over + notes) + [f"{lower}, or raise the ceiling with {CEILING_ENV}"])


def _sandbox_key(scopes: List[Scope], key: str) -> Tuple[Optional[bool], str]:
    """The first true/false a `sandbox` object sets for key, highest file first, and where."""
    for label, data in scopes:
        box = data.get("sandbox")
        if isinstance(box, dict) and isinstance(box.get(key), bool):
            return box[key], label
    return None, ""


def check_sandbox(ctx) -> Result:
    scopes = _scopes(ctx)
    enabled, where = _sandbox_key(scopes, "enabled")
    if enabled is not True:
        return Result("sandbox", "Bash sandbox", "green", "sandbox not enabled in settings")
    allowed, allowed_where = _sandbox_key(scopes, "autoAllowBashIfSandboxed")
    if allowed is True:
        return Result("sandbox", "Bash sandbox", "amber",
                      f"sandbox on ({where}): worktree creation fails inside it, so run "
                      "repact dispatch with the sandbox off",
                      [f"sandboxed Bash runs without asking ({allowed_where})", WORKTREE_NOTE])
    if allowed is False:
        fix = (f"{allowed_where} sets \"autoAllowBashIfSandboxed\": false in \"sandbox\"; "
               "set it to true there to stop the asks")
    else:
        fix = (f"to stop the asks, add \"autoAllowBashIfSandboxed\": true to the \"sandbox\" "
               f"object in {where}")
    return Result("sandbox", "Bash sandbox", "amber",
                  "sandbox on without sandbox.autoAllowBashIfSandboxed: every Bash call will ask; "
                  "while unattended each one becomes a deny",
                  [f"{where} turns the sandbox on", fix, WORKTREE_NOTE,
                   "rePACT never writes this key: letting sandboxed Bash run unasked is your call"])


def _default_mode(scopes: List[Scope]) -> Tuple[Optional[str], str]:
    """The first string `permissions.defaultMode`, highest file first, and where; (None, "")."""
    for label, data in scopes:
        block = data.get("permissions")
        if isinstance(block, dict) and isinstance(block.get("defaultMode"), str):
            return block["defaultMode"], label
    return None, ""


def check_moves(ctx) -> Result:
    mode, where = _default_mode(_scopes(ctx))
    shown = f"{_printable(mode)[:SHOWN_CHARS]} ({where})" if mode is not None else "unset"
    if mode == BYPASS:
        return Result("moves", "file moves", "green",
                      f"default mode {shown}: agents can move files")
    return Result("moves", "file moves", "green",
                  f"default mode {shown}: since Claude Code 2.1.340 agents in acceptEdits cannot "
                  "mv or git mv; they report it as a blocker")


def _is_on(value: Any) -> bool:
    """A variable's value as a switch: true, a non-zero number, or a string not in _OFF_WORDS."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return math.isfinite(value) and value != 0
    return isinstance(value, str) and value.strip().lower() not in _OFF_WORDS


def check_growthbook(ctx) -> Result:
    scopes = _scopes(ctx)
    raw, where = _env_value(ctx, scopes, RETIRED_ENV)
    if raw is None or raw == "":
        return Result("growthbook", "retired DISABLE_GROWTHBOOK", "green", f"{RETIRED_ENV} not set")
    todo_on = _is_on(_env_value(ctx, scopes, TODO_ENV)[0])
    summary = (f"{RETIRED_ENV} is set ({where}) and retired: it stops claude.ai account plugins "
               f"loading and forces default feature flags, which withhold the Task tools unless "
               f"{TODO_ENV} is set")
    remove = (f"remove {RETIRED_ENV} from {where}, then start a new shell and a new session from "
              "it (a removed value stays in processes already running)")
    if todo_on:
        return Result("growthbook", "retired DISABLE_GROWTHBOOK", "amber",
                      f"{summary} (it is)", [remove])
    return Result("growthbook", "retired DISABLE_GROWTHBOOK", "red", f"{summary}, and it is not",
                  [remove, f"and set {TODO_ENV} to \"1\" in the env block of your user settings: "
                   "removal alone can leave the Task tools withheld (README, Task tools)"])
