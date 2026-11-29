# pact-plugin/tests/test_doctor_dirs.py
"""repact-doctor's `dirs` check (CC-39): a permissions.additionalDirectories entry that does
not exist, or that goes through a symlink, is a warning (amber) naming the real path; a fine
entry, no entry, and an unreadable or malformed settings file are green and never crash.
Each test builds its own HOME, config root and project under tmp_path; nothing reads the
live config dir. Also the compat line's python3-on-PATH note (CC-43)."""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
BIN = PLUGIN_ROOT / "bin"


def _load(name: str):
    if str(BIN) not in sys.path:
        sys.path.insert(0, str(BIN))
    spec = importlib.util.spec_from_file_location(name, BIN / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


dirs = _load("_doctor_dirs")


def _world(tmp_path: Path, user=None, project=None, local=None):
    root = Path(os.path.realpath(tmp_path))
    home, repo = root / "home", root / "repo"
    config = home / ".claude"
    (repo / ".claude").mkdir(parents=True, exist_ok=True)
    config.mkdir(parents=True, exist_ok=True)
    for path, body in ((config / "settings.json", user), (repo / ".claude" / "settings.json", project),
                       (repo / ".claude" / "settings.local.json", local)):
        if body is not None:
            path.write_text(body if isinstance(body, str) else json.dumps(body), encoding="utf-8")
    ctx = SimpleNamespace(config_root=config, home=home, repo_root=repo, env={"HOME": str(home)})
    return root, ctx


def _dirs(*entries):
    return {"permissions": {"additionalDirectories": list(entries)}}


def test_a_missing_entry_warns(tmp_path):
    root, ctx = _world(tmp_path, user=_dirs(str(tmp_path / "gone")))
    result = dirs.check_dirs(ctx)
    assert result.state == "amber"
    assert any("does not exist" in line and "gone" in line for line in result.detail), result.detail


def test_an_entry_through_a_symlink_warns_with_the_real_path(tmp_path):
    root = Path(os.path.realpath(tmp_path))
    real = root / "realhome" / ".claude" / "teams"
    real.mkdir(parents=True)
    (root / "oldhome").symlink_to(root / "realhome")
    _root, ctx = _world(tmp_path, project=_dirs(str(root / "oldhome" / ".claude" / "teams")))
    result = dirs.check_dirs(ctx)
    assert result.state == "amber"
    assert any("symlink" in line and str(real) in line for line in result.detail), result.detail


def test_a_symlink_followed_by_dot_dot_is_judged_by_where_it_really_leads(tmp_path):
    root = Path(os.path.realpath(tmp_path))
    (root / "other" / "deep").mkdir(parents=True)
    (root / "other" / "cache").mkdir()
    (root / "work" / "cache").mkdir(parents=True)
    (root / "work" / "link").symlink_to(root / "other" / "deep")
    _root, ctx = _world(tmp_path, project=_dirs(str(root / "work" / "link" / ".." / "cache")))
    result = dirs.check_dirs(ctx)
    assert result.state == "amber"
    assert any("symlink" in line and str(root / "other" / "cache") in line for line in result.detail), result.detail


def test_dot_dot_without_a_symlink_stays_green(tmp_path):
    root = Path(os.path.realpath(tmp_path))
    (root / "work" / "sub").mkdir(parents=True)
    (root / "work" / "cache").mkdir()
    _root, ctx = _world(tmp_path, project=_dirs(str(root / "work" / "sub" / ".." / "cache")))
    result = dirs.check_dirs(ctx)
    assert (result.state, result.detail) == ("green", []), result


def test_fine_entries_are_green(tmp_path):
    root = Path(os.path.realpath(tmp_path))
    (root / "a").mkdir()
    (root / "home" / ".claude" / "teams").mkdir(parents=True)
    _root, ctx = _world(tmp_path, user=_dirs(str(root / "a"), "~/.claude/teams"),
                        local=_dirs(str(root / "a")))
    result = dirs.check_dirs(ctx)
    assert (result.state, result.detail) == ("green", []), result


def test_unreadable_or_malformed_settings_neither_crash_nor_warn(tmp_path):
    hostile = [None, 7, "x\x00y", {"k": 1}, ["nested"]]
    _root, ctx = _world(tmp_path, user="{not json", project=_dirs(*hostile),
                        local={"permissions": {"additionalDirectories": "not-a-list"}})
    (ctx.repo_root / ".claude" / "settings.json").chmod(0)
    try:
        result = dirs.check_dirs(ctx)
    finally:
        (ctx.repo_root / ".claude" / "settings.json").chmod(0o600)
    assert (result.state, result.detail) == ("green", []), result
    (ctx.repo_root / ".claude" / "settings.json").write_text(json.dumps(_dirs(*hostile)), "utf-8")
    assert dirs.check_dirs(ctx).state == "green"


def test_the_compat_line_says_when_python3_is_not_on_path(tmp_path):
    host = _load("_doctor_host")
    ctx = SimpleNamespace(env={"PATH": str(tmp_path)}, config_root=tmp_path, repo_root=None)
    assert "python3 not on PATH" in host.compat_line(ctx)


@pytest.mark.parametrize("kind", ["fifo", "dev-zero"])
def test_a_settings_file_that_is_not_a_regular_file_is_skipped_without_hanging(tmp_path, kind):
    _root, ctx = _world(tmp_path)
    settings = ctx.config_root / "settings.json"
    if kind == "fifo":
        os.mkfifo(settings)
    else:
        settings.symlink_to("/dev/zero")
    done: list = []
    worker = threading.Thread(target=lambda: done.append(dirs.check_dirs(ctx)), daemon=True)
    worker.start()
    worker.join(10)
    assert done and (done[0].state, done[0].detail) == ("green", []), done
