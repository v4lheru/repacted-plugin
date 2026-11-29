import json
import subprocess
import sys
from pathlib import Path

import pytest

from project_tasks_support import GIT_ENV, PLUGIN_ROOT

COMMIT_CHECK_HOOK = PLUGIN_ROOT / "hooks" / "git_commit_check.py"
# Log calls, the pragma, key headers and fake values are joined at run time: the commit check
# reads this file's own added lines, and a literal one would block committing this file.
LOG, PRINT = "console" ".log", "pri" "nt"
PRAGMA = "pragma: allowlist" " secret"
FIRST_FAKE_GITHUB_TOKEN = "ghp_" + "Fk9mQ2vLp7Rz4tXk9mQ2vLp7Rz4tXk9mQ2vL"
SECOND_FAKE_GITHUB_TOKEN = "ghp_" + "Zq8wN3xRt6Yk2Hm5Jc9Vb4Lp7Df1Gs0Aa8Q"
PRIVATE_KEY_BLOCK_LINES = ["-----BEGIN " + "OPENSSH PRIVATE KEY-----", "b3BlbnNzaC1rZXktdjE",
                           "-----END " + "OPENSSH PRIVATE KEY-----"]
LOG_EXPOSURE_FINDING = "Potential secret exposure in log"
STUB_THAT_LOGS_JSON_AND_READS_THE_ENVIRONMENT_APART = (
    LOG + "(JSON.stringify({ ok: true })); require('fs').writeFileSync(process.env.CAPTURE_OUT, 'called');")
LINE_THAT_LOGS_THE_WHOLE_ENVIRONMENT = LOG + "(process.env)"


@pytest.fixture(autouse=True)
def isolated_git_identity(monkeypatch):
    for key, value in GIT_ENV.items():
        monkeypatch.setenv(key, value)


def git_in(repository: Path, *arguments: str) -> str:
    return subprocess.run(["git", "-C", str(repository), *arguments], capture_output=True,
                          text=True, check=True).stdout


def write_file(repository: Path, relative_path: str, text: str) -> None:
    path = repository / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def stage_file(repository: Path, relative_path: str, text: str) -> None:
    write_file(repository, relative_path, text)
    git_in(repository, "add", "-f", relative_path)


def judge_with_commit_check(repository: Path, command: str) -> subprocess.CompletedProcess:
    payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(repository)}
    judged = subprocess.run([sys.executable, str(COMMIT_CHECK_HOOK)], input=json.dumps(payload),
                            capture_output=True, text=True, timeout=120)
    for fake_value in (FIRST_FAKE_GITHUB_TOKEN, SECOND_FAKE_GITHUB_TOKEN):
        assert fake_value not in judged.stdout + judged.stderr, "a value reached the hook output"
    return judged


def assert_allowed(judged: subprocess.CompletedProcess) -> None:
    assert judged.returncode == 0, (judged.stdout, judged.stderr)


def assert_denied(judged: subprocess.CompletedProcess) -> str:
    assert judged.returncode == 2, (judged.stdout, judged.stderr)
    return judged.stdout + judged.stderr


@pytest.fixture
def repository(tmp_path) -> Path:
    path = tmp_path / "repository"
    path.mkdir()
    git_in(path, "init", "-q", "-b", "main")
    write_file(path, ".gitignore", ".env\n")
    write_file(path, "README.md", "readme\n")
    git_in(path, "add", "-A")
    git_in(path, "commit", "-q", "-m", "root")
    return path


@pytest.fixture
def repository_with_feature_branch_that_logs_the_environment(repository) -> Path:
    git_in(repository, "checkout", "-q", "-b", "feature")
    write_file(repository, "src/leak.js", LINE_THAT_LOGS_THE_WHOLE_ENVIRONMENT + "\n")
    git_in(repository, "add", "src/leak.js")
    git_in(repository, "commit", "-q", "--no-verify", "-m", "feature logs the environment")
    git_in(repository, "checkout", "-q", "main")
    write_file(repository, "MAIN.md", "main moved\n")
    git_in(repository, "add", "MAIN.md")
    git_in(repository, "commit", "-q", "-m", "main moved")
    return repository


@pytest.fixture
def repository_mid_merge_of_feature_that_logs_the_environment(
        repository_with_feature_branch_that_logs_the_environment) -> Path:
    repository = repository_with_feature_branch_that_logs_the_environment
    git_in(repository, "merge", "-q", "--no-ff", "--no-commit", "feature")
    return repository


class TestLogRulesReadOnlyTheLogCallsOwnArguments:

    @pytest.mark.parametrize("relative_path, line", [
        ("tests/bin.js", STUB_THAT_LOGS_JSON_AND_READS_THE_ENVIRONMENT_APART),
        ("tools/stub.py", PRINT + "(json.dumps({'ok': True})); target = os.environ['CAPTURE_OUT']"),
        ("src/login.js", LOG + "('ok'); login(password)"),
    ], ids=["environment-read-after-the-log-call", "python-environment-read-after-the-print",
            "credential-passed-to-another-call"])
    def test_a_log_call_that_does_not_pass_the_value_lets_the_commit_through(
            self, repository, relative_path, line):
        stage_file(repository, relative_path, line + "\n")
        assert_allowed(judge_with_commit_check(repository, "git commit -m x"))

    @pytest.mark.parametrize("relative_path, line", [
        ("src/app.js", LINE_THAT_LOGS_THE_WHOLE_ENVIRONMENT),
        ("src/app.js", LOG + "(JSON.stringify(process.env))"),
        ("src/app.js", LOG + "(\"x\", process.env.SECRET)"),
        ("src/app.js", LOG + "(`${process.env.TOKEN}`)"),
        ("src/app.js", LOG + "('ok'); " + LOG + "(process.env)"),
        ("src/app.js", LOG + "(a / b, process.env)"),
        ("src/app.js", LOG + "(/\\)/.test(s), process.env)"),
        ("src/app.js", LOG + "(\"unterminated, process.env"),
        ("tools/app.py", PRINT + "(os.environ)"),
        ("tools/app.py", PRINT + "(\"\"\"report\"\"\", os.environ['HOME'])"),
        ("src/login.js", LOG + "('pw', password)"),
        ("src/login.js", LOG + "(`pw ${user.password}`)"),
    ], ids=["whole-environment", "stringified-environment", "environment-member-after-a-string",
            "environment-in-a-template", "second-call-on-the-line", "division-cannot-be-bounded",
            "regex-literal-cannot-be-bounded", "unterminated-string-cannot-be-bounded",
            "python-whole-environment", "python-environment-after-a-triple-quoted-string",
            "credential-argument", "credential-in-a-template"])
    def test_a_log_call_that_passes_the_value_or_cannot_be_bounded_still_blocks(
            self, repository, relative_path, line):
        stage_file(repository, relative_path, line + "\n")
        assert LOG_EXPOSURE_FINDING in assert_denied(judge_with_commit_check(repository, "git commit -m x"))


class TestPragmaSkipsOnlyTheLogRules:

    @pytest.mark.parametrize("relative_path, line", [
        ("src/debug.js", LOG + "(process.env.HOME)  // " + PRAGMA),
        ("src/login.js", LOG + "('pw', password)  // " + PRAGMA),
    ], ids=["environment-log-line", "credential-log-line"])
    def test_a_pragma_on_a_log_line_skips_the_log_rules_and_says_so(
            self, repository, relative_path, line):
        stage_file(repository, relative_path, line + "\n")
        judged = judge_with_commit_check(repository, "git commit -m x")
        assert_allowed(judged)
        notice = json.loads(judged.stdout)["systemMessage"]
        assert "1 added line(s) skipped by" in notice and relative_path in notice

    @pytest.mark.parametrize("relative_path, text", [
        ("keys/id_ed25519", "\n".join([PRIVATE_KEY_BLOCK_LINES[0] + "  # " + PRAGMA]
                                      + PRIVATE_KEY_BLOCK_LINES[1:]) + "\n"),
        ("config/tokens.py", f"A = '{FIRST_FAKE_GITHUB_TOKEN}'; B = '{SECOND_FAKE_GITHUB_TOKEN}'  # {PRAGMA}\n"),
        ("src/tokens.js", f"{LOG}('{FIRST_FAKE_GITHUB_TOKEN}', '{SECOND_FAKE_GITHUB_TOKEN}')  // {PRAGMA}\n"),
    ], ids=["private-key-first-line", "two-credential-values", "log-line-with-two-credential-values"])
    def test_a_pragma_never_covers_a_private_key_first_line_or_a_second_credential(
            self, repository, relative_path, text):
        stage_file(repository, relative_path, text)
        assert_denied(judge_with_commit_check(repository, "git commit -m x"))


class TestTextThatOnlyNamesGitIsNotACommitOrMerge:

    @pytest.mark.parametrize("command", [
        "printf 'git commit --no-edit\\n' > notes.txt",
        "echo 'git commit --no-edit' > notes.txt",
        "cat > notes.txt <<'EOF'\ngit commit --no-edit\nEOF",
        "mkdir -p notes && printf 'git commit --no-edit\\n' | tee notes/next.txt",
    ], ids=["printf-argument", "echo-argument", "heredoc-written-to-a-file", "piped-into-tee"])
    def test_writing_text_that_names_a_commit_during_a_merge_is_not_a_commit(
            self, repository_mid_merge_of_feature_that_logs_the_environment, command):
        assert_allowed(judge_with_commit_check(
            repository_mid_merge_of_feature_that_logs_the_environment, command))

    @pytest.mark.parametrize("command", [
        "git commit --no-edit",
        "printf 'x\\n' > notes.txt && git commit --no-edit",
        "printf 'git commit --no-edit\\n' > notes.txt; git commit --no-edit",
        "bash -c 'git commit -m x'",
        "sh -c 'git commit -m x'",
        "eval 'git commit -m x'",
        "env git commit -m x",
        "nice git commit -m x",
        "command git commit -m x",
        "echo 'git commit -m x' | sh",
        "printf 'git commit -m x\\n' > run.sh && sh run.sh",
        "echo x | xargs git commit -m",
        "cat <<'EOF' | sh\ngit commit -m x\nEOF",
        "echo \"$(git commit -m x)\"",
        "cat > notes.txt <<EOF\n$(git commit -m x)\nEOF",
        "echo `git commit -m x` > notes.txt",
    ], ids=["plain", "after-a-printf", "after-printf-that-names-it", "bash-c", "sh-c", "eval",
            "env", "nice", "command", "echo-piped-into-sh", "script-written-then-run", "xargs",
            "heredoc-piped-into-sh", "command-substitution", "substitution-in-an-unquoted-heredoc",
            "backtick-substitution"])
    def test_a_real_commit_beside_or_inside_text_writers_still_blocks(
            self, repository_mid_merge_of_feature_that_logs_the_environment, command):
        assert_denied(judge_with_commit_check(
            repository_mid_merge_of_feature_that_logs_the_environment, command))

    def test_writing_text_that_names_a_merge_is_not_a_merge(
            self, repository_with_feature_branch_that_logs_the_environment):
        assert_allowed(judge_with_commit_check(
            repository_with_feature_branch_that_logs_the_environment,
            "cat > notes.txt <<'EOF'\ngit merge --no-ff feature\nEOF"))

    @pytest.mark.parametrize("command", [
        "git merge --no-ff feature",
        "printf 'x\\n' > notes.txt && git merge --no-ff feature",
        "bash -c 'git merge --no-ff feature'",
        "cat <<'EOF' | sh\ngit merge --no-ff feature\nEOF",
    ], ids=["plain", "after-a-printf", "bash-c", "heredoc-piped-into-sh"])
    def test_a_real_merge_beside_or_inside_text_writers_still_blocks(
            self, repository_with_feature_branch_that_logs_the_environment, command):
        assert_denied(judge_with_commit_check(
            repository_with_feature_branch_that_logs_the_environment, command))
