# pact-plugin/tests/test_doctor_settings.py
"""repact-doctor's `compact` and `sandbox` checks (bin/_doctor_settings.py).

compact: the effective auto-compact window and the file that sets it; amber above the ceiling
(350000, or PACT_COMPACT_WINDOW_CEILING), also for a per-model modelSettings entry, which
/autocompact writes. sandbox (CC-29): amber when the settings turn the sandbox on without
sandbox.autoAllowBashIfSandboxed, since every Bash call then asks and an unattended run turns
each ask into a deny; with the sandbox on at all, `git worktree add` fails (CC-24), so the row
says to run repact dispatch with the sandbox off. moves (CC-69): a note, when the default
permission mode is not bypassPermissions, that agents in acceptEdits cannot mv or git mv since
Claude Code 2.1.340. Each test builds its own HOME, config root and project under tmp_path;
nothing reads the live config dir."""
from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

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


def _ctx(tmp_path: Path, user=None, project=None, local=None, env=None):
    root = Path(os.path.realpath(tmp_path))
    home, repo = root / "home", root / "repo"
    config = home / ".claude"
    (repo / ".claude").mkdir(parents=True, exist_ok=True)
    config.mkdir(parents=True, exist_ok=True)
    for path, body in ((config / "settings.json", user), (repo / ".claude" / "settings.json", project),
                       (repo / ".claude" / "settings.local.json", local)):
        if body is not None:
            path.write_text(body if isinstance(body, str) else json.dumps(body), encoding="utf-8")
    return SimpleNamespace(config_root=config, home=home, repo_root=repo,
                           env={"HOME": str(home), **(env or {})})


def test_compact_window_reports_its_source_and_warns_above_the_ceiling(tmp_path):
    settings = _load("_doctor_settings")
    capped = settings.check_compact(_ctx(tmp_path / "a", user={"autoCompactWindow": 350000}))
    assert capped.state == "green" and "350000" in capped.summary and "user settings" in capped.summary

    # Unset or "auto" sets no cap, and the host's window can run past the ceiling: amber.
    unset = settings.check_compact(_ctx(tmp_path / "b"))
    assert unset.state == "amber" and "host default" in unset.summary and "no cap" in unset.summary
    auto = settings.check_compact(_ctx(tmp_path / "b2", user={"autoCompactWindow": "auto"}))
    assert auto.state == "amber" and "no cap" in auto.summary

    # The project local file outranks the user file, and a value above the ceiling is amber.
    raised = settings.check_compact(_ctx(tmp_path / "c", user={"autoCompactWindow": 350000},
                                         local={"autoCompactWindow": 1000000}))
    assert raised.state == "amber", raised
    assert "1000000" in raised.summary and "settings.local.json" in raised.summary

    # /autocompact saves per model under modelSettings: that bypass is amber too.
    per_model = settings.check_compact(_ctx(tmp_path / "d", user={
        "autoCompactWindow": 350000,
        "modelSettings": {"claude-opus-5-5": {"autoCompactWindow": 1000000}}}))
    assert per_model.state == "amber"
    assert any("claude-opus-5-5" in line for line in per_model.detail), per_model.detail

    # The environment variable beats every settings file; the ceiling has its own variable.
    env_set = settings.check_compact(_ctx(tmp_path / "e", user={"autoCompactWindow": 350000},
                                          env={"CLAUDE_CODE_AUTO_COMPACT_WINDOW": "500k"}))
    assert env_set.state == "amber" and "CLAUDE_CODE_AUTO_COMPACT_WINDOW" in env_set.summary
    lifted = settings.check_compact(_ctx(tmp_path / "f", user={"autoCompactWindow": 500000},
                                         env={"PACT_COMPACT_WINDOW_CEILING": "600000"}))
    assert lifted.state == "green" and "600000" in lifted.summary

    # Odd values never crash and never read as a window: a bool, NaN, a broken file.
    odd = settings.check_compact(_ctx(tmp_path / "g", user='{"autoCompactWindow": NaN}',
                                      project={"autoCompactWindow": True}, local="{broken"))
    assert odd.state == "amber" and "host default" in odd.summary


def test_sandbox_on_without_auto_allow_warns_and_names_the_key(tmp_path):
    settings = _load("_doctor_settings")
    off = settings.check_sandbox(_ctx(tmp_path / "a", user={"sandbox": {"enabled": False}}))
    assert off.state == "green"

    on = settings.check_sandbox(_ctx(tmp_path / "b", project={"sandbox": {"enabled": True}}))
    assert on.state == "amber", on
    assert "every Bash call will ask" in on.summary and "deny" in on.summary
    assert any("autoAllowBashIfSandboxed" in line and "settings.json" in line for line in on.detail)
    assert any("worktree" in line and "repact dispatch" in line for line in on.detail), on.detail

    # CC-24: even with sandboxed Bash allowed, `git worktree add` fails inside the sandbox.
    allowed = settings.check_sandbox(_ctx(tmp_path / "c", user={"sandbox": {"autoAllowBashIfSandboxed": True}},
                                          project={"sandbox": {"enabled": True}}))
    assert allowed.state == "amber", allowed
    assert "worktree" in allowed.summary and "repact dispatch" in allowed.summary
    assert "sandbox off" in allowed.summary

    # A higher scope's false wins over a lower scope's true.
    refused = settings.check_sandbox(_ctx(tmp_path / "d", user={"sandbox": {"enabled": True,
                                                                       "autoAllowBashIfSandboxed": True}},
                                          local={"sandbox": {"autoAllowBashIfSandboxed": False}}))
    assert refused.state == "amber"


def test_moves_notes_that_agents_outside_bypass_cannot_move_files(tmp_path):
    """CC-69: since Claude Code 2.1.340 a non-bypass agent in acceptEdits cannot mv or git mv."""
    settings = _load("_doctor_settings")
    bypass = settings.check_moves(_ctx(tmp_path / "a", user={"permissions": {"defaultMode": "bypassPermissions"}}))
    assert bypass.state == "green" and "cannot" not in bypass.summary, bypass

    for case, body in (("b", None), ("c", {"permissions": {"defaultMode": "acceptEdits"}}),
                       ("d", {"permissions": {"defaultMode": ["odd"]}}), ("e", "{broken")):
        note = settings.check_moves(_ctx(tmp_path / case, user=body))
        assert note.state == "green", note
        assert "2.1.340" in note.summary and "acceptEdits" in note.summary and "mv" in note.summary

    # The project local file outranks a bypass default in the user file.
    local = settings.check_moves(_ctx(tmp_path / "f", user={"permissions": {"defaultMode": "bypassPermissions"}},
                                      local={"permissions": {"defaultMode": "default"}}))
    assert "2.1.340" in local.summary and "settings.local.json" in local.summary


def test_growthbook_warns_that_the_retired_setting_withholds_the_task_tools(tmp_path):
    """DISABLE_GROWTHBOOK is retired (README, Task tools): amber with the remedy set, red without."""
    settings = _load("_doctor_settings")
    unset = settings.check_growthbook(_ctx(tmp_path / "a"))
    assert unset.state == "green", unset
    for case, value in (("b", ""), ("c", None)):
        empty = settings.check_growthbook(_ctx(tmp_path / case, user={"env": {"DISABLE_GROWTHBOOK": value}}))
        assert empty.state == "green", (value, empty)

    # Set with the remedy on: amber, the cost named, the fix is to remove it.
    kept = settings.check_growthbook(_ctx(tmp_path / "d", user={"env": {
        "DISABLE_GROWTHBOOK": "1", "CLAUDE_CODE_ENABLE_TODO_TOOLS": "1"}}))
    assert kept.state == "amber", kept
    for phrase in ("retired", "claude.ai account plugins", "default feature flags", "Task tools",
                   "CLAUDE_CODE_ENABLE_TODO_TOOLS"):
        assert phrase in kept.summary, (phrase, kept.summary)
    assert any("remove" in line and "user settings env" in line for line in kept.detail), kept.detail

    # Set in the process environment without the remedy: red, and the remedy is named.
    shell = settings.check_growthbook(_ctx(tmp_path / "e", env={"DISABLE_GROWTHBOOK": "1"}))
    assert shell.state == "red", shell
    assert "the environment" in shell.summary and "Task tools" in shell.summary
    assert any("CLAUDE_CODE_ENABLE_TODO_TOOLS" in line and "\"1\"" in line for line in shell.detail)

    # A remedy that is off, or odd, is not on; any non-empty value of the retired setting counts.
    for case, gb, todo in (("f", "0", "0"), ("g", True, "false"), ("h", 1, " "), ("i", ["x"], None),
                           ("j", "yes", {"a": 1})):
        odd = settings.check_growthbook(_ctx(tmp_path / case, local={"env": {
            "DISABLE_GROWTHBOOK": gb, "CLAUDE_CODE_ENABLE_TODO_TOOLS": todo}}))
        assert odd.state == "red", (gb, todo, odd)

    # A settings env block beats the shell, and a higher file beats a lower one; a broken file adds nothing.
    cleared = settings.check_growthbook(_ctx(tmp_path / "k", local={"env": {"DISABLE_GROWTHBOOK": ""}},
                                             project="{broken", env={"DISABLE_GROWTHBOOK": "1"}))
    assert cleared.state == "green", cleared
    remedy = settings.check_growthbook(_ctx(tmp_path / "l", user={"env": {"DISABLE_GROWTHBOOK": "1"}},
                                            env={"CLAUDE_CODE_ENABLE_TODO_TOOLS": "1"}))
    assert remedy.state == "amber", remedy

    state = _load("_doctor_state")
    assert "growthbook" in [check_id for check_id, _ in state.LATE_CHECKS]
