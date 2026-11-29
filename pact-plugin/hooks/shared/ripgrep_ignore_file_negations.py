"""
Location: pact-plugin/hooks/shared/ripgrep_ignore_file_negations.py
Summary: Collect the `!` lines of the ignore files rg reads. rg skips a hidden entry
    unless an ignore rule whitelists it, and only a `!` line in .gitignore, .ignore,
    .rgignore, the repository's info/exclude or the global git excludes file can do that.
Used by: hooks/bypass_allow.py (its rg walk skips a hidden entry only when no `!` line
    could match it). Kept apart so the hook, which names transcripts, opens no file.
    Every function returns None when a file it needs cannot be read for sure, and the
    caller then walks hidden entries too.
"""
from __future__ import annotations

import os
import re
import stat

from shared.git_common_dir_reader import read_git_common_dir

_IGNORE_FILE_NAMES_RG_READS_IN_EVERY_FOLDER = (".gitignore", ".ignore", ".rgignore")
_LARGEST_IGNORE_FILE_READ = 1024 * 1024
# The expression rg's ignore crate runs over the git config files; like rg, no include
# directive is followed.
_EXCLUDES_FILE_SETTING = re.compile(r'(?im)^\s*excludesfile\s*=\s*"?\s*(\S+?)\s*"?\s*$')


def _small_regular_file_text_or_none_when_unsure(path: str):
    # A missing file gives "": rg reads nothing there. Anything else that cannot be read
    # whole (a FIFO, a device, a huge file, no permission) could hide a `!` line: None.
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except FileNotFoundError:
        return ""
    except OSError:
        return None
    try:
        status = os.fstat(descriptor)
        if not stat.S_ISREG(status.st_mode) or status.st_size > _LARGEST_IGNORE_FILE_READ:
            return None
        with os.fdopen(descriptor, "rb", closefd=False) as handle:
            raw = handle.read(_LARGEST_IGNORE_FILE_READ + 1)
    except OSError:
        return None
    finally:
        os.close(descriptor)
    if len(raw) > _LARGEST_IGNORE_FILE_READ:
        return None
    return raw.decode("utf-8", "surrogateescape")


def _patterns_of_negated_lines(text: str) -> list:
    return [line.rstrip()[1:] for line in text.splitlines() if line.startswith("!")]


def whitelist_patterns_in_folder(folder: str):
    patterns = []
    for name in _IGNORE_FILE_NAMES_RG_READS_IN_EVERY_FOLDER:
        text = _small_regular_file_text_or_none_when_unsure(os.path.join(folder, name))
        if text is None:
            return None
        patterns += _patterns_of_negated_lines(text)
    if os.path.lexists(os.path.join(folder, ".git")):
        common_dir = read_git_common_dir(folder)
        if not common_dir:
            return None
        text = _small_regular_file_text_or_none_when_unsure(
            os.path.join(common_dir, "info", "exclude"))
        if text is None:
            return None
        patterns += _patterns_of_negated_lines(text)
    return patterns


def whitelist_patterns_in_global_git_excludes():
    home = os.environ.get("HOME", "")
    if not os.path.isabs(home) or "\0" in home:
        return None
    # rg reads the XDG git config only when XDG_CONFIG_HOME is set and ~/.config's
    # otherwise; reading both keeps this list from ever being narrower than rg's.
    config_homes = [os.path.join(home, ".config")]
    xdg_config_home = os.environ.get("XDG_CONFIG_HOME", "")
    if xdg_config_home:
        if not os.path.isabs(xdg_config_home) or "\0" in xdg_config_home:
            return None
        config_homes.append(xdg_config_home)
    git_config_files = [os.path.join(home, ".gitconfig")] + [
        os.path.join(each, "git", "config") for each in config_homes]
    excludes_files = [os.path.join(each, "git", "ignore") for each in config_homes]
    for config_file in git_config_files:
        text = _small_regular_file_text_or_none_when_unsure(config_file)
        if text is None:
            return None
        for named in _EXCLUDES_FILE_SETTING.findall(text):
            if named == "~" or named.startswith("~/"):
                named = home + named[1:]
            if not os.path.isabs(named) or "\0" in named:
                return None
            excludes_files.append(named)
    patterns = []
    for excludes_file in excludes_files:
        text = _small_regular_file_text_or_none_when_unsure(excludes_file)
        if text is None:
            return None
        patterns += _patterns_of_negated_lines(text)
    return patterns
