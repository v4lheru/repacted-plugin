"""
Location: pact-plugin/tests/test_git_commit_routes.py
Summary: The commit check scans what the other commit-creating git verbs bring in
         (hooks/shared/commit_routes.py): cherry-pick and revert per named commit, merge,
         rebase and `pull .` per commit since the merge base (a --squash merge its net diff), am
         from its patch files with mail encodings decoded, commit-tree against its parent, and
         each --continue as a plain commit. A same-line `pragma: allowlist secret` passes,
         as for a commit. Boundary rows: quoting, -C, env-located git dirs, nested shells,
         redirects, option-shaped revs, an empty diff, a hostile file name. Commits a configured
         remote's tracking ref already reaches are skipped by merge, rebase and `pull .` only for
         the updated branch's push remote with network urls; another remote, a local-path url
         in any form, no push remote, git config or location set in the command's environment,
         a hand-written tracking ref and a rewritten commit are not.
Used by: the plugin suite. Plain-commit rows live in tests/test_git_commit_egress.py.
"""
from __future__ import annotations

import base64
import json
import os
import quopri
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from project_tasks_support import GIT_ENV, PLUGIN_ROOT

HOOK = PLUGIN_ROOT / "hooks" / "git_commit_check.py"
FAKE = "ghp_" + "Fk9mQ2vLp7Rz4tXk9mQ2vLp7Rz4tXk9mQ2vL"          # github-token shape, fake
PRAGMA = "pragma: allowlist secret"


@pytest.fixture(autouse=True)
def _git_env(monkeypatch):
    for key, value in GIT_ENV.items():
        monkeypatch.setenv(key, value)


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          check=True).stdout


def commit_file(repo: Path, rel: str, text: str, message: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    git(repo, "add", "-f", "--", rel)
    git(repo, "commit", "-q", "-m", message)


@pytest.fixture
def repo(tmp_path) -> Path:
    """main (one root commit) and side (one commit adding the fake token); main checked out."""
    path = tmp_path / "repo"
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    commit_file(path, ".gitignore", ".env\n", "root")
    git(path, "checkout", "-q", "-b", "side")
    commit_file(path, "leak.py", f'TOKEN = "{FAKE}"\n', "leak")
    git(path, "checkout", "-q", "main")
    return path


def run(repo: Path, command: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
    payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(cwd or repo)}
    done = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload),
                          capture_output=True, text=True, timeout=60)
    assert FAKE not in done.stdout + done.stderr, "a value reached the hook output"
    return done


def refused(done: subprocess.CompletedProcess, *needles: str) -> None:
    assert done.returncode == 2, (done.returncode, done.stdout, done.stderr)
    for needle in needles:
        assert needle in done.stdout + done.stderr


def allowed(done: subprocess.CompletedProcess) -> None:
    assert done.returncode == 0, (done.returncode, done.stdout, done.stderr)


@pytest.mark.parametrize("command", [
    "git cherry-pick side",
    "git merge --squash side",
    "git status; git merge side",
])
def test_route_bringing_a_secret_is_refused_naming_the_line_and_the_marker(repo, command):
    refused(run(repo, command), "leak.py line 1", PRAGMA)


def test_marked_fixture_passes_and_history_is_read_per_commit(repo):
    git(repo, "checkout", "-q", "side")
    commit_file(repo, "leak.py", f'TOKEN = "{FAKE}"  # {PRAGMA}\n', "mark the fixture")
    git(repo, "checkout", "-q", "main")
    allowed(run(repo, "git cherry-pick side"))       # the marking commit adds only the marked line
    allowed(run(repo, "git merge --squash side"))    # a squash commits the net change only
    refused(run(repo, "git merge side"), "leak.py line 1")   # the unmarked commit comes along


def test_merge_reads_a_token_added_then_removed(repo):
    git(repo, "checkout", "-q", "-b", "addrm", "side")
    git(repo, "rm", "-q", "leak.py")
    git(repo, "commit", "-q", "-m", "drop it")
    git(repo, "checkout", "-q", "main")
    refused(run(repo, "git merge --no-ff addrm"), "leak.py line 1")
    allowed(run(repo, "git merge --squash addrm"))


def test_clean_routes_and_nothing_to_read_ahead_are_allowed(repo):
    git(repo, "checkout", "-q", "-b", "clean", "main")
    commit_file(repo, "notes.md", "plain text\n", "notes")
    git(repo, "checkout", "-q", "main")
    for command in ("git merge clean", "git cherry-pick clean", "git rebase clean",
                    "git merge --abort", "git cherry-pick --quit", "git rebase --skip",
                    "git pull", "git stash push -m keep", "git revert side",
                    "git rebase --root"):   # a bare `git stash` is refused by shared_stash
        allowed(run(repo, command))


def test_empty_diff_merge_of_an_already_merged_branch_is_allowed(repo):
    git(repo, "checkout", "-q", "-b", "older", "main")
    git(repo, "checkout", "-q", "main")
    allowed(run(repo, "git merge older"))


def test_revert_scans_the_reversed_diff(repo):
    git(repo, "checkout", "-q", "side")
    git(repo, "rm", "-q", "leak.py")
    git(repo, "commit", "-q", "-m", "drop the token")
    done = run(repo, "git revert HEAD")                             # the revert adds it back
    refused(done, "in leak.py line 1")
    assert "a/leak.py" not in done.stdout + done.stderr
    allowed(run(repo, "git revert HEAD~1"))                         # removing it adds nothing


def test_am_scans_patch_files_and_refuses_standard_input(repo, tmp_path):
    patch_dir = tmp_path / "patches"
    git(repo, "format-patch", "-q", "-1", "side", "-o", str(patch_dir))
    patch = next(patch_dir.glob("*.patch"))
    refused(run(repo, f"git am '{patch}'"), "leak.py")
    refused(run(repo, f"git am -3 < '{patch}'"), "leak.py")
    refused(run(repo, "git am"), "standard input")
    refused(run(repo, f"git am '{patch_dir}'"), "mailbox directory")
    refused(run(repo, "git am missing.patch"), "could not be read")
    refused(run(repo, "git cherry-pick --stdin"), "at run time")
    fifo = tmp_path / "pipe.patch"
    os.mkfifo(fifo)
    refused(run(repo, f"git am '{fifo}'"), "not a regular file")    # never blocks in open()


@pytest.mark.parametrize("name", [
    "/dev/stdin",
])
def test_am_refuses_standard_input_by_name_when_the_event_comes_from_a_file(repo, tmp_path, name):
    event = tmp_path / "event.json"                 # the hook's stdin is a regular file here
    event.write_text(json.dumps({"tool_name": "Bash", "cwd": str(repo),
                                 "tool_input": {"command": f"git am {name}"}}), encoding="utf-8")
    with event.open("rb") as handle:
        done = subprocess.run([sys.executable, str(HOOK)], stdin=handle, capture_output=True,
                              text=True, timeout=60)
    refused(done, "standard input")


@pytest.mark.parametrize("encoding", [
    "base64",
])
def test_am_decodes_mail_bodies(repo, tmp_path, encoding):
    body = git(repo, "format-patch", "-1", "side", "--stdout").split("\n\n", 1)[1]
    encoded = (base64.encodebytes(body.encode()).decode() if encoding == "base64"
               else quopri.encodestring(body.encode()).decode().replace(FAKE[:9], FAKE[:9] + "=\n"))
    mail = (f"From 0 Mon Sep 17 00:00:00 2001\nFrom: t <t@t>\nSubject: [PATCH] leak\n"
            f"MIME-Version: 1.0\nContent-Type: text/plain; charset=UTF-8\n"
            f"Content-Transfer-Encoding: {encoding}\n\n{encoded}")
    patch = tmp_path / "encoded.patch"
    patch.write_text(mail, encoding="utf-8")
    assert FAKE not in mail
    refused(run(repo, f"git am '{patch}'"), "leak.py")


def test_continue_scans_the_index_like_a_commit(repo):
    (repo / "fix.py").write_text(f'TOKEN = "{FAKE}"\n', encoding="utf-8")
    git(repo, "add", "fix.py")
    for verb in ("cherry-pick", "revert", "merge", "rebase", "am"):
        refused(run(repo, f"git {verb} --continue"), "fix.py line 1")
    refused(run(repo, "git am -r"), "fix.py line 1")
    git(repo, "reset", "-q")
    refused(run(repo, "git add fix.py && git cherry-pick --continue"), "fix.py line 1")


@pytest.mark.parametrize("command", [
    "git 'cherry-pick' side",
])
def test_quoted_wrapped_and_nested_verbs_are_read(repo, command):
    refused(run(repo, command), "leak.py")


@pytest.mark.parametrize("command", [
    "git rebase -r side",
])
def test_option_values_and_later_calls_are_read(repo, command):
    refused(run(repo, command), "leak.py line 1")


def test_second_commit_and_pull_from_a_local_path_are_refused(repo, tmp_path):
    refused(run(repo, "git commit -m a && git commit -m b"), "second commit")
    refused(run(repo, f"git pull '{repo}' side", cwd=tmp_path), "finds no repository")
    refused(run(repo, f"git pull '{repo}' side"), "not fetched yet")


@pytest.mark.parametrize("command", [
    "git rebase -x 'git add u.txt && git commit -m x' --root",
])
def test_rebase_steps_that_run_git_are_refused(repo, command):
    refused(run(repo, command))


def test_inert_interactive_rebase_is_read_like_a_rebase(repo):
    refused(run(repo, "GIT_SEQUENCE_EDITOR=: git rebase -i side"), "leak.py line 1")
    allowed(run(repo, "GIT_SEQUENCE_EDITOR=: git rebase -i --autosquash main"))


def test_git_location_by_option_and_environment(repo, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    refused(run(repo, f"git -C '{repo}' cherry-pick side", cwd=elsewhere), "leak.py")
    refused(run(repo, f"cd '{repo}' && git merge side", cwd=elsewhere), "leak.py")
    refused(run(repo, f"GIT_DIR='{repo}/.git' GIT_WORK_TREE='{repo}' git cherry-pick side",
                cwd=elsewhere), "leak.py")
    refused(run(repo, f"git --git-dir='{repo}/.git' merge side", cwd=elsewhere), "leak.py")
    refused(run(repo, f"GIT_DIR='{repo}/.git' GIT_WORK_TREE='{repo}' bash -c 'git merge side'",
                cwd=elsewhere), "leak.py")
    refused(run(repo, f"export GIT_DIR='{repo}/.git'; bash -c 'git merge side'", cwd=elsewhere),
            "leak.py")


def test_option_shaped_rev_is_never_passed_to_git_as_an_option(repo, tmp_path):
    target = tmp_path / "written"
    done = run(repo, f"git cherry-pick -- --output={target}")
    assert not target.exists()
    refused(done)                       # an unresolvable rev denies (fail closed), it never runs


def test_hostile_file_name_is_still_scanned(repo):
    git(repo, "checkout", "-q", "-b", "odd", "main")
    commit_file(repo, "dir with space/ü -n;$(x).py", f'TOKEN = "{FAKE}"\n', "odd name")
    git(repo, "checkout", "-q", "main")
    refused(run(repo, "git cherry-pick odd"), "line 1")


@pytest.mark.parametrize("command", [
    "git merge --ff-only bytes",
])
def test_bytes_that_are_not_utf8_are_scanned_not_a_runtime_failure(repo, command):
    # Regression: a merge bringing a file that is not valid UTF-8 crashed the scan
    # (UnicodeDecodeError) and was refused as a runtime failure; the token beside the bad
    # bytes must still be found.
    git(repo, "checkout", "-q", "-b", "bytes", "main")
    (repo / "notes.md").write_bytes(b"caf\xe9 \xff\xfe\n" * 40 + b'TOKEN = "' + FAKE.encode()
                                    + b'" \xe9\n')
    git(repo, "add", "notes.md")
    git(repo, "commit", "-q", "-m", "bytes")
    git(repo, "checkout", "-q", "main")
    done = run(repo, command)
    assert "runtime failure" not in done.stdout + done.stderr
    refused(done, "notes.md line 41")


# --- Commits already on a remote (reachable from a configured remote's tracking ref) ---------

@pytest.fixture
def published(tmp_path) -> Path:
    """A repo whose remote `origin` (a network url; its tracking refs are filled by fetching a
    bare copy by path) has a main carrying a commit adding the fake token (pushed, so
    origin/main reaches it); `feature` branches from the root with one clean commit, publishes
    to origin and is checked out; `local` is main plus one unpushed commit adding the token in
    another file."""
    path = tmp_path / "work"
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    git(path, "remote", "add", "origin", "https://example.invalid/remote.git")
    commit_file(path, ".gitignore", ".env\n", "root")
    commit_file(path, "fixture.py", f'TOKEN = "{FAKE}"\n', "fixture already on main")
    publish(path, "origin", "main")
    git(path, "checkout", "-q", "-b", "local", "main")
    commit_file(path, "unpushed.py", f'TOKEN = "{FAKE}"\n', "not pushed")
    git(path, "checkout", "-q", "-b", "feature", "main~1")
    commit_file(path, "f.txt", "feature\n", "feature work")
    git(path, "config", "branch.feature.remote", "origin")
    return path


def publish(repo: Path, remote: str, *branches: str) -> None:
    """Push `branches` to a bare repo standing in for `remote`, then fill refs/remotes/<remote>/
    by fetching that bare repo by path (the remote's own url is a network one no test reaches)."""
    bare = repo.parent / f"{remote}.git"
    if not bare.exists():
        git(repo.parent, "init", "-q", "--bare", "-b", "main", str(bare))
    git(repo, "push", "-q", str(bare), *branches)
    git(repo, "fetch", "-q", str(bare), f"+refs/heads/*:refs/remotes/{remote}/*")


@pytest.mark.parametrize("command", [
    "git rebase origin/main", "git rebase main", "git rebase main feature",
    "git rebase --onto origin/main main~1", "git merge origin/main", "git merge main",
    "git pull . main",
])
def test_updating_onto_published_commits_is_allowed(published, command):
    allowed(run(published, command))


def test_a_rebase_naming_its_branch_judges_that_branch_push_remote(published):
    git(published, "checkout", "-q", "main")             # main publishes nowhere; feature does
    allowed(run(published, "git rebase main feature"))


def test_a_commit_on_another_remote_is_scanned_when_the_branch_publishes_elsewhere(published):
    # internal carries the unpushed secret; feature publishes to origin, which lacks it.
    git(published, "remote", "add", "internal", "https://internal.invalid/repo.git")
    publish(published, "internal", "local:main")
    refused(run(published, "git merge internal/main"), "unpushed.py line 1")
    refused(run(published, "git rebase internal/main"), "unpushed.py line 1")
    refused(run(published, "git pull . internal/main"), "unpushed.py line 1")
    # The same commit on the remote the branch publishes to is skipped.
    publish(published, "origin", "local")
    allowed(run(published, "git merge internal/main"))


@pytest.mark.parametrize("key", ["branch.feature.pushRemote", "remote.pushDefault"])
def test_push_remote_and_push_default_outrank_the_branch_remote(published, key):
    git(published, "remote", "add", "internal", "https://internal.invalid/repo.git")
    publish(published, "internal", "local:main")
    git(published, "config", key, "internal")
    allowed(run(published, "git merge internal/main"))
    git(published, "config", key, "origin")
    refused(run(published, "git merge internal/main"), "unpushed.py line 1")


def test_a_failed_push_remote_lookup_scans_everything_instead_of_falling_back(
        published, tmp_path, monkeypatch):
    git(published, "remote", "add", "internal", "https://internal.invalid/repo.git")
    publish(published, "internal", "feature")
    git(published, "config", "branch.feature.pushRemote", "internal")
    refused(run(published, "git merge origin/main"), "fixture.py line 1")
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    wrapper = fake_bin / "git"
    wrapper.write_text(
        "#!/bin/sh\n"
        'for argument in "$@"; do\n'
        '  if [ "$argument" = "branch.feature.pushRemote" ]; then exit 3; fi\n'
        "done\n"
        f'exec {shutil.which("git")} "$@"\n', encoding="utf-8")
    wrapper.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake_bin}{os.pathsep}{os.environ['PATH']}")
    refused(run(published, "git merge origin/main"), "fixture.py line 1")


def test_a_remote_named_inside_another_remotes_namespace_is_not_that_remotes_publication(
        published):
    # git 2.54 refuses `remote add` of a name nested under an existing remote; config still allows it
    git(published, "config", "remote.origin/internal.url", "https://internal.invalid/repo.git")
    git(published, "config", "remote.origin/internal.fetch",
        "+refs/heads/*:refs/remotes/origin/internal/*")
    publish(published, "origin/internal", "local:main")
    refused(run(published, "git merge origin/internal/main"), "unpushed.py line 1")
    refused(run(published, "git rebase origin/internal/main"), "unpushed.py line 1")


@pytest.mark.parametrize("setup", [
    ("config", "--unset", "branch.feature.remote"),      # no push remote
    ("checkout", "-q", "--detach", "feature"),           # no branch
    ("config", "branch.feature.remote", "."),            # the repository itself
])
def test_without_a_push_remote_everything_is_scanned(published, setup):
    git(published, *setup)
    refused(run(published, "git merge main"), "fixture.py line 1")
    refused(run(published, "git rebase main"), "fixture.py line 1")


def test_published_part_is_skipped_and_the_unpushed_rest_still_scanned(published):
    git(published, "branch", "ahead", "main")
    git(published, "checkout", "-q", "ahead")
    commit_file(published, "clean.txt", "clean\n", "unpushed but clean")
    git(published, "checkout", "-q", "feature")
    allowed(run(published, "git rebase ahead"))
    allowed(run(published, "git merge ahead"))
    for command in ("git rebase local", "git merge local", "git pull . local"):
        done = run(published, command)
        refused(done, "unpushed.py line 1")
        assert "fixture.py" not in done.stdout + done.stderr


def test_without_a_remote_everything_is_scanned(published):
    git(published, "remote", "remove", "origin")        # drops refs/remotes/origin/*
    refused(run(published, "git rebase main"), "fixture.py line 1")
    refused(run(published, "git merge main"), "fixture.py line 1")


def test_a_tracking_ref_of_no_configured_remote_is_not_trusted(published):
    # The bypass: write a remote-tracking ref by hand onto an unpushed commit.
    git(published, "update-ref", "refs/remotes/x/y", "local")
    refused(run(published, "git merge local"), "unpushed.py line 1")


@pytest.mark.parametrize("urls", [
    (".",), ("./",), (".git",), ("{path}",), ("file://{path}",),
    ("https://example.invalid/self.git", "."),           # a second url beside a network one
    ("https://mirror.invalid/self.git",),                # rewritten to {path} by insteadOf
])
def test_a_push_remote_with_a_local_url_is_not_trusted(published, urls):
    # A remote whose url is this repository, in any spelling, only mirrors local branches.
    git(published, "remote", "add", "self", urls[0].format(path=published))
    for url in urls[1:]:
        git(published, "config", "--add", "remote.self.url", url)
    git(published, "config", f"url.{published}.insteadOf", "https://mirror.invalid/self.git")
    git(published, "config", "branch.feature.pushRemote", "self")
    git(published, "fetch", "-q", str(published), "+refs/heads/*:refs/remotes/self/*")
    for command in ("git merge local", "git rebase local", "git pull . local"):
        refused(run(published, command), "unpushed.py line 1")


_ONE_CALL_REMOTE = ("GIT_CONFIG_COUNT=2 GIT_CONFIG_KEY_0=remote.zz.url "
                    "GIT_CONFIG_VALUE_0=https://zz.invalid/r "
                    "GIT_CONFIG_KEY_1=branch.feature.pushRemote GIT_CONFIG_VALUE_1=zz")


@pytest.mark.parametrize("prefix", [
    _ONE_CALL_REMOTE, f"export {_ONE_CALL_REMOTE};", f"env {_ONE_CALL_REMOTE}",
    "GIT_CONFIG_GLOBAL=/dev/null", "GIT_CONFIG_SYSTEM=/dev/null", "GIT_DIR=.git",
])
def test_git_config_or_location_set_for_the_call_scans_everything(published, prefix):
    # A remote configured for one call only, with a hand-written ref under its name.
    git(published, "update-ref", "refs/remotes/zz/y", "local")
    refused(run(published, f"{prefix} git merge local"), "unpushed.py line 1")
    refused(run(published, f"{prefix} git merge main"), "fixture.py line 1")


def test_a_published_commit_rewritten_locally_is_scanned_again(published):
    # main's tip is on origin; amending it makes a new, unpushed commit with the same content.
    git(published, "checkout", "-q", "main")
    git(published, "commit", "-q", "--amend", "-m", "fixture, reworded")
    git(published, "checkout", "-q", "feature")
    refused(run(published, "git rebase main"), "fixture.py line 1")
    allowed(run(published, "git rebase origin/main"))
