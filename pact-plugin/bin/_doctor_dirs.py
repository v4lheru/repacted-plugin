"""repact-doctor's `dirs` check: permissions.additionalDirectories entries that no longer work.

Location: pact-plugin/bin/_doctor_dirs.py. Used by bin/_doctor_state.py (LATE_CHECKS),
which run_checks in bin/_doctor.py runs last. Stdlib only. Reads, never writes.

Claude Code 2.1.327 narrowed what counts as inside a working directory and refuses some
paths through a symbolic link (CC-39). An additionalDirectories entry that names a missing
directory, or one reached through a symlink (an old home name linked to the new one), then
stops being a working directory with no message: agents start asking, or are refused, on
writes to the session, task and memory dirs. Read from the user settings
(<config root>/settings.json, the config root being $CLAUDE_CONFIG_DIR, else $HOME/.claude)
and the project's .claude/settings.json and .claude/settings.local.json.

  green  no entry, or every entry exists with no symlink on its path
  amber  one detail line per entry that does not exist, or goes through a symlink (with the
         real path to use instead)

A file that is missing, unreadable or not the expected JSON shape adds nothing: a warning
about the user's own settings syntax is the host's job, and this check must not crash.
`~` expands to the check's HOME; a relative entry is read against the project root (for
the user file, against HOME).
"""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import List, Optional, Tuple

from _doctor_result import Result, _capped

MAX_SETTINGS_BYTES = 1_000_000


def _read_regular(path: Path) -> Optional[bytes]:
    """The bytes of a regular settings file of at most MAX_SETTINGS_BYTES, else None. Opened
    without blocking and checked on the open descriptor, so a FIFO or a link to /dev/zero
    is skipped instead of hanging doctor or reading without end."""
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        chunks, left = [], MAX_SETTINGS_BYTES + 1
        while left > 0:
            chunk = os.read(fd, min(left, 65536))
            if not chunk:
                break
            chunks.append(chunk)
            left -= len(chunk)
    finally:
        os.close(fd)
    raw = b"".join(chunks)
    return None if len(raw) > MAX_SETTINGS_BYTES else raw


def load_settings(path: Path) -> Optional[dict]:
    """One settings file's top-level object, or None when it is missing, unreadable, not a
    regular file, too large or not a JSON object. Also used by bin/_doctor_settings.py."""
    try:
        raw = _read_regular(path)
        data = None if raw is None else json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, RecursionError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _entries(path: Path) -> List[str]:
    """The string entries of permissions.additionalDirectories in one settings file."""
    data = load_settings(path)
    permissions = data.get("permissions") if data is not None else None
    listed = permissions.get("additionalDirectories") if isinstance(permissions, dict) else None
    if not isinstance(listed, list):
        return []
    # A NUL cannot be in a path: a malformed entry, not a missing directory.
    return [entry for entry in listed if isinstance(entry, str) and entry.strip() and "\x00" not in entry]


def _printable(text: str) -> str:
    return "".join(ch if ch.isprintable() else "?" for ch in text)


def finding(entry: str, base: Path, home: Path) -> Optional[str]:
    """Why one entry does not work as a working directory, or None when it does."""
    raw = entry.strip()
    if raw == "~" or raw.startswith("~/"):
        raw = str(home) + raw[1:]
    try:
        # Not normalised before the lookup: "link/../x" must follow link, as the OS does.
        joined = os.path.join(str(base), raw)
        if not os.path.exists(joined):
            return f"{_printable(entry)} does not exist"
        real = os.path.realpath(joined)
        absolute = os.path.normpath(os.path.abspath(joined))
    except (ValueError, OSError):   # an embedded NUL, an over-long name
        return None
    if real != absolute:
        return f"{_printable(entry)} goes through a symlink; use {_printable(real)}"
    return None


def _sources(ctx) -> List[Tuple[str, Path, Path]]:
    """(label, settings file, base for relative entries), user file first."""
    home = Path(ctx.home)
    sources = [("user settings", Path(ctx.config_root) / "settings.json", home)]
    project = ctx.repo_root if getattr(ctx, "repo_root", None) else Path.cwd()
    for name in ("settings.json", "settings.local.json"):
        sources.append((f"project .claude/{name}", Path(project) / ".claude" / name, Path(project)))
    return sources


def check_dirs(ctx) -> Result:
    home = Path(ctx.home)
    checked, lines = 0, []
    for label, path, base in _sources(ctx):
        for entry in _entries(path):
            checked += 1
            why = finding(entry, base, home)
            if why:
                lines.append(f"{label}: {why}")
    if lines:
        return Result("dirs", "working directories", "amber",
                      f"{len(lines)} of {checked} additionalDirectories entries will not work",
                      _capped(lines) + ["edit permissions.additionalDirectories in that file; "
                                        "Claude Code 2.1.327+ refuses symlinked paths there"])
    if not checked:
        return Result("dirs", "working directories", "green", "no additionalDirectories set")
    return Result("dirs", "working directories", "green",
                  f"{checked} additionalDirectories entries exist, none through a symlink")
