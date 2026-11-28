"""
Location: pact-plugin/hooks/shared/git_common_dir_reader.py
Summary: Read a repository's git common dir from its `.git` folder or file without running git.
Used by: hooks/bypass_allow.py (a PACT worktree counts as a root only when it shares the
         project's common dir). Kept apart so the hook, which names transcripts, opens no file.
"""
from __future__ import annotations

import os


def read_git_common_dir(directory: str) -> str:
    """The resolved git common dir of the repository whose `.git` sits directly in
    `directory`, or "" when there is none: a `.git` folder is its own common dir, a `.git`
    file names its gitdir, and a linked worktree's gitdir names the common dir in its
    `commondir` file."""
    dot_git = os.path.join(directory, ".git")
    try:
        if os.path.isdir(dot_git):
            return os.path.realpath(dot_git)
        if not os.path.isfile(dot_git):
            return ""
        with open(dot_git, encoding="utf-8") as handle:
            first_line = handle.readline().strip()
        if not first_line.startswith("gitdir:"):
            return ""
        gitdir = os.path.join(directory, first_line[len("gitdir:"):].strip())
        commondir_file = os.path.join(gitdir, "commondir")
        if os.path.isfile(commondir_file):
            with open(commondir_file, encoding="utf-8") as handle:
                common = handle.readline().strip()
            return os.path.realpath(os.path.join(gitdir, common)) if common else ""
        return os.path.realpath(gitdir)
    except (OSError, UnicodeDecodeError, ValueError):
        return ""
