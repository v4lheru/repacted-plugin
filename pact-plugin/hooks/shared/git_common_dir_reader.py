"""
Location: pact-plugin/hooks/shared/git_common_dir_reader.py
Summary: Read a repository's git common dir from its `.git` folder or file without running git.
Used by: hooks/bypass_allow.py (a PACT worktree counts as a root only when it shares the
         project's common dir and is a linked worktree whose gitdir points back at it) and
         hooks/shared/ripgrep_ignore_file_negations.py (info/exclude). Kept apart so the
         hook, which names transcripts, opens no file.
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


def linked_worktree_points_back_at_common_dir(worktree: str, common_dir: str) -> bool:
    dot_git = os.path.join(worktree, ".git")
    try:
        if os.path.islink(dot_git) or not os.path.isfile(dot_git):
            return False
        with open(dot_git, encoding="utf-8") as handle:
            first_line = handle.readline(4096).strip()
        if not first_line.startswith("gitdir:"):
            return False
        gitdir = os.path.realpath(os.path.join(worktree, first_line[len("gitdir:"):].strip()))
        worktrees_folder = os.path.realpath(os.path.join(common_dir, "worktrees"))
        if os.path.dirname(gitdir).casefold() != worktrees_folder.casefold():
            return False
        back_pointer_file = os.path.join(gitdir, "gitdir")
        if os.path.islink(back_pointer_file) or not os.path.isfile(back_pointer_file):
            return False
        with open(back_pointer_file, encoding="utf-8") as handle:
            back_pointer = handle.readline(4096).strip()
        if not back_pointer:
            return False
        pointed_at = os.path.realpath(os.path.join(gitdir, back_pointer))
        return pointed_at.casefold() == os.path.realpath(dot_git).casefold()
    except (OSError, UnicodeDecodeError, ValueError):
        return False
