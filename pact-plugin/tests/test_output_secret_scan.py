"""
Location: pact-plugin/tests/test_output_secret_scan.py
Summary: hooks/output_secret_scan.py: a secret value in Bash or terminal-tool
         output is replaced before the model sees it, and the model is told not to repeat it.
         Every value is assembled at import, so the repository's own scan never sees a whole
         token, and the .env files are temporary fixtures.
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import quote

import pytest

import dispatch_registry as registry
from shell.terminal import READ_TOOLS, RUN_TOOLS, is_terminal_call

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
HOOK = PLUGIN_ROOT / "hooks" / "output_secret_scan.py"
DISPATCH = PLUGIN_ROOT / "hooks" / "dispatch.py"

VALUE_A = "Zq7mR2" + "vLp9xWk3Tb"           # a key with a secret-like name
VALUE_B = "hT4nQ8" + "sWm2Kd6Yp1Rz"         # export, double quotes
VALUE_C = "uY3bN7" + "cXq5Lf9Gv2"           # single quotes, inline comment
VALUE_D = "Wp2Ks9" + "Lm4Qx7Tz8Rb"          # .env.local
VALUE_U = "ключ" + "Σ7xQ2mR9vL"             # unicode value
EXAMPLE_VALUE = "Ex4mPl3" + "Va1ueNotUsed9"  # .env.example only
NESTED_VALUE = "N3st3d" + "Va1ueUsed8Qx"     # sub/.env, one directory down
DEEP_VALUE = "D33pD1r" + "Va1ueNotUsed7"     # two down, skipped or symlinked dirs only
GITHUB_TOKEN = "gh" + "p_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"

ENV_TEXT = "\n".join([
    "# local settings",
    "",
    f"DB_PASSWORD={VALUE_A}",
    f'export API_TOKEN="{VALUE_B}"',
    f"SERVICE_SECRET='{VALUE_C}'   # rotated monthly",
    "SHORT_TOKEN=abc12",
    "OTHER_KEY=your_api_key_here",
    "NODE_ENV=production",
    "AWS_REGION=eu-west-1",
    "LOG_DIR=/var/log/app",
    f"UNICODE_SECRET={VALUE_U}",
    "",
])


def _git_init(path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(path)], check=True, timeout=30,
                   capture_output=True)


@pytest.fixture
def home(tmp_path) -> Path:
    return tmp_path


@pytest.fixture
def project(tmp_path) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    _git_init(root)
    (root / ".env").write_text(ENV_TEXT, encoding="utf-8")
    (root / ".env.local").write_text(f"PAYMENT_KEY={VALUE_D}\n", encoding="utf-8")
    (root / ".env.example").write_text(f"PAYMENT_KEY={EXAMPLE_VALUE}\n", encoding="utf-8")
    (root / "sub").mkdir()
    (root / "sub" / ".env").write_text(f"NESTED_KEY={NESTED_VALUE}\n", encoding="utf-8")
    return root


def _env(home: Path) -> dict:
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home),
            "CLAUDE_CONFIG_DIR": str(home / ".claude"), "CLAUDE_PLUGIN_ROOT": str(PLUGIN_ROOT)}


def _payload(cwd: Path, stdout: str = "", stderr: str = "", tool: str = "Bash") -> dict:
    return {"hook_event_name": "PostToolUse", "session_id": "s-wc-test", "cwd": str(cwd),
            "tool_name": tool, "tool_input": {"command": "./run.sh"},
            "tool_response": {"stdout": stdout, "stderr": stderr, "interrupted": False,
                              "isImage": False}}


def run_hook(payload, home: Path, raw: bytes | None = None) -> subprocess.CompletedProcess:
    data = raw if raw is not None else json.dumps(payload).encode("utf-8")
    return subprocess.run([sys.executable, str(HOOK)], input=data, capture_output=True,
                          env=_env(home), timeout=60)


def _out(done: subprocess.CompletedProcess) -> dict:
    assert done.returncode == 0
    return json.loads(done.stdout)["hookSpecificOutput"]


def _assert_no_value(done: subprocess.CompletedProcess, *values: str) -> None:
    for value in values:
        for form in (value, quote(value, safe="")):
            assert form.encode("utf-8") not in done.stdout
            assert form.encode("utf-8") not in done.stderr
            assert json.dumps(form).strip('"').encode() not in done.stdout


# --- .env values ------------------------------------------------------------------------

class TestEnvValues:
    def test_a_value_in_stdout_is_replaced_and_the_model_is_told(self, project, home):
        done = run_hook(_payload(project, stdout=f"connecting with {VALUE_A}\nok\n"), home)
        out = _out(done)
        new = out["updatedToolOutput"]
        assert new == {"stdout": "connecting with [REDACTED:env-value]\nok\n", "stderr": "",
                       "interrupted": False, "isImage": False}
        assert "DB_PASSWORD" in out["additionalContext"] and ".env" in out["additionalContext"]
        assert "not repeat" in out["additionalContext"]
        _assert_no_value(done, VALUE_A)

    def test_a_value_inside_a_token_and_in_stderr_is_replaced(self, project, home):
        done = run_hook(_payload(project, stdout=f"x=pre{VALUE_A}post",
                                 stderr=f"warn: {VALUE_D}"), home)
        new = _out(done)["updatedToolOutput"]
        assert new["stdout"] == "x=pre[REDACTED:env-value]post"
        assert new["stderr"] == "warn: [REDACTED:env-value]"
        assert ".env.local" in _out(done)["additionalContext"]
        _assert_no_value(done, VALUE_A, VALUE_D)

    def test_comments_export_quotes_and_inline_comments_are_read(self, project, home):
        text = " ".join([VALUE_A, VALUE_B, VALUE_C, VALUE_U])
        done = run_hook(_payload(project, stdout=text), home)
        assert _out(done)["updatedToolOutput"]["stdout"] == " ".join(["[REDACTED:env-value]"] * 4)
        context = _out(done)["additionalContext"]
        for key in ("DB_PASSWORD", "API_TOKEN", "SERVICE_SECRET", "UNICODE_SECRET"):
            assert key in context
        _assert_no_value(done, VALUE_A, VALUE_B, VALUE_C, VALUE_U)

    def test_url_encoded_and_base64_values_are_replaced(self, project, home):
        special = "Pa55:w0rd/With&Sym"
        (project / ".env.test").write_text(f"DB_PASS={special}\n", encoding="utf-8")
        encoded = base64.b64encode(VALUE_A.encode()).decode().rstrip("=")
        done = run_hook(_payload(project, stdout=f"{quote(special, safe='')} {encoded}"), home)
        new = _out(done)["updatedToolOutput"]["stdout"]
        assert quote(special, safe="") not in new and encoded not in new
        _assert_no_value(done, special)

    def test_unicode_around_a_value(self, project, home):
        done = run_hook(_payload(project, stdout=f"🔑 值:{VALUE_B}✓ é"), home)
        assert _out(done)["updatedToolOutput"]["stdout"] == "🔑 值:[REDACTED:env-value]✓ é"

    def test_an_env_file_two_directories_down_is_read(self, project, home):
        """F10 (rv2): a monorepo's apps/api/.env, the case the docstring cites."""
        folder = project / "apps" / "api"
        folder.mkdir(parents=True)
        (folder / ".env").write_text(f"API_TOKEN={DEEP_VALUE}\n", encoding="utf-8")
        done = run_hook(_payload(project, stdout=f"got {DEEP_VALUE}"), home)
        out = _out(done)
        assert out["updatedToolOutput"]["stdout"] == "got [REDACTED:env-value]"
        assert "API_TOKEN from apps/api/.env" in out["additionalContext"]
        _assert_no_value(done, DEEP_VALUE)

    def test_a_subdirectory_cwd_reads_the_git_toplevel(self, project, home):
        done = run_hook(_payload(project / "sub", stdout=VALUE_A), home)
        assert _out(done)["updatedToolOutput"]["stdout"] == "[REDACTED:env-value]"

# --- the shared detector ----------------------------------------------------------------

class TestDetector:
    def test_a_detector_class_is_replaced_without_any_env_file(self, tmp_path, home):
        bare = tmp_path / "bare"
        bare.mkdir()
        done = run_hook(_payload(bare, stdout=f"remote token {GITHUB_TOKEN} set"), home)
        out = _out(done)
        assert GITHUB_TOKEN not in out["updatedToolOutput"]["stdout"]
        assert "[REDACTED:" in out["updatedToolOutput"]["stdout"]
        assert "not repeat" in out["additionalContext"]
        _assert_no_value(done, GITHUB_TOKEN)


# --- size, shape and fail-open ----------------------------------------------------------

class TestBoundaries:
    def test_clean_output_gives_no_output_at_all(self, project, home):
        done = run_hook(_payload(project, stdout="all 42 tests passed\n"), home)
        assert (done.returncode, done.stdout, done.stderr) == (0, b"", b"")

    def test_huge_output_is_scanned_up_to_the_cap_in_bounded_time(self, project, home):
        filler = "lorem ipsum dolor sit amet " * 200_000          # about 5.4 MB
        stdout = VALUE_A + filler + VALUE_B
        started = time.monotonic()
        done = run_hook(_payload(project, stdout=stdout), home)
        assert time.monotonic() - started < 20
        new = _out(done)["updatedToolOutput"]["stdout"]
        assert new.startswith("[REDACTED:env-value]lorem")
        # Known limit: past the scan cap a value is left as it was.
        assert new.endswith(VALUE_B) and len(new) == len(stdout) - len(VALUE_A) + 20

    @pytest.mark.parametrize("raw", [
    b"",
    b'{"tool_name": "Bash", "cwd": 5, "tool_response": {}}',
])
    def test_odd_stdin_gives_nothing(self, raw, home):
        done = run_hook(None, home, raw=raw)
        assert (done.returncode, done.stdout) == (0, b"")

# --- registration and the whole dispatcher path -----------------------------------------

class TestThroughTheDispatcher:
    @pytest.mark.parametrize("tool", ["Bash", *RUN_TOOLS, *READ_TOOLS, "mcp__desktop__exec"])
    def test_registered_on_post_tool_use_bash_and_every_mcp_tool(self, tool):
        assert "output_secret_scan" in [
            check.name for check in registry.checks_for_tool("PostToolUse", tool)]

    def test_no_value_reaches_stdout_stderr_or_any_written_file(self, project, home):
        group = next(",".join(names) for names in registry.tool_groups("PostToolUse")
                     if "Bash" in names)
        payload = _payload(project, stdout=f"{VALUE_A} {GITHUB_TOKEN}", stderr=VALUE_D)
        env = {**_env(home), "CLAUDE_PROJECT_DIR": str(project)}
        done = subprocess.run([sys.executable, str(DISPATCH), "PostToolUse", group],
                              input=json.dumps(payload).encode(), capture_output=True,
                              env=env, timeout=120)
        assert done.returncode == 0
        out = json.loads(done.stdout)["hookSpecificOutput"]
        assert set(out["updatedToolOutput"]) == {"stdout", "stderr", "interrupted", "isImage"}
        assert "not repeat" in out["additionalContext"]
        _assert_no_value(done, VALUE_A, VALUE_D, GITHUB_TOKEN)
        fixtures = {project / ".env", project / ".env.local"}
        for path in home.rglob("*"):
            if path.is_file() and path not in fixtures and ".git" not in path.parts:
                data = path.read_bytes()
                for value in (VALUE_A, VALUE_D, GITHUB_TOKEN):
                    assert value.encode() not in data, path


# ── 1.5.0 leakfix L2: the .env class is env_guard's ───────────────────────────────────────
# The env-file list comes from env_guard.file_is_protected, so prod.env, .envrc and an
# upper-case .ENV.local are read; a template (.env.example, prod.env.sample) still is not.
CLASS_VALUES = {"prod.env": "Pr0dEnv" + "V4lueQx9Lm2",
                ".envrc": "Env" + "Rc7Qm3Xv9Lp2Tk",
                ".ENV.local": "Upp3r" + "CaseQx9Lm2Wz"}


@pytest.mark.parametrize("name", sorted(CLASS_VALUES))
def test_leakfix_every_env_class_file_is_read(project, home, name):
    (project / name).write_text(f"export SERVICE_TOKEN={CLASS_VALUES[name]}\n", encoding="utf-8")
    done = run_hook(_payload(project, stdout=f"got {CLASS_VALUES[name]}"), home)
    assert _out(done)["updatedToolOutput"]["stdout"] == "got [REDACTED:env-value]"


def test_leakfix_a_template_of_the_class_is_still_not_read(project, home):
    (project / "prod.env.sample").write_text(f"SERVICE_TOKEN={EXAMPLE_VALUE}\n", encoding="utf-8")
    done = run_hook(_payload(project, stdout=EXAMPLE_VALUE), home)
    assert (done.returncode, done.stdout) == (0, b"")


def test_leakfix_a_directory_named_like_the_class_is_not_read(project, home):
    (project / "venv.env").mkdir()
    done = run_hook(_payload(project, stdout=VALUE_A), home)
    assert _out(done)["updatedToolOutput"]["stdout"] == "[REDACTED:env-value]"


# ── CC-64: the Claude Desktop terminal tools ─────────────────────────────────────────────
# read_terminal returns the Terminal panel's screen and run_in_terminal what a command
# printed; neither is Bash, so their output met no scan. An MCP response may be a string, a
# list of content blocks or a dict; the rewrite keeps whichever shape came in.
READ_TOOL, RUN_TOOL = READ_TOOLS[0], RUN_TOOLS[0]


def _terminal_payload(cwd: Path, tool: str, response) -> dict:
    return {"hook_event_name": "PostToolUse", "session_id": "s-wc-test", "cwd": str(cwd),
            "tool_name": tool, "tool_input": {}, "tool_response": response}


def _blocks(text: str) -> list:
    return [{"type": "text", "text": "$ ./deploy.sh"}, {"type": "text", "text": text}]


@pytest.mark.parametrize("tool", [READ_TOOL, RUN_TOOL])
def test_terminal_string_output_is_redacted(project, home, tool):
    screen = f"$ env\nDB_PASSWORD={VALUE_A}\nremote {GITHUB_TOKEN}\n"
    done = run_hook(_terminal_payload(project, tool, screen), home)
    out = _out(done)
    assert isinstance(out["updatedToolOutput"], str)
    assert out["updatedToolOutput"].startswith("$ env\nDB_PASSWORD=[REDACTED:env-value]\n")
    assert "Bash" not in out["additionalContext"] and "not repeat" in out["additionalContext"]
    _assert_no_value(done, VALUE_A, GITHUB_TOKEN)


@pytest.mark.parametrize("tool", [READ_TOOL, RUN_TOOL])
def test_terminal_content_blocks_are_redacted_in_their_shape(project, home, tool):
    done = run_hook(_terminal_payload(project, tool, _blocks(f"token {GITHUB_TOKEN}")), home)
    new = _out(done)["updatedToolOutput"]
    assert [sorted(block) for block in new] == [["text", "type"], ["text", "type"]]
    assert new[0]["text"] == "$ ./deploy.sh" and "[REDACTED:" in new[1]["text"]
    _assert_no_value(done, GITHUB_TOKEN)


def test_terminal_dict_output_is_redacted_in_its_shape(project, home):
    response = {"content": _blocks(f"key {VALUE_D}"), "isError": False}
    done = run_hook(_terminal_payload(project, READ_TOOL, response), home)
    new = _out(done)["updatedToolOutput"]
    assert set(new) == {"content", "isError"} and new["isError"] is False
    assert new["content"][1]["text"] == "key [REDACTED:env-value]"
    _assert_no_value(done, VALUE_D)


@pytest.mark.parametrize("response", ["", [], {}, "all 42 tests passed\n", None, 7])
def test_clean_or_empty_terminal_output_gives_nothing(project, home, response):
    done = run_hook(_terminal_payload(project, READ_TOOL, response), home)
    assert (done.returncode, done.stdout, done.stderr) == (0, b"", b"")


def test_another_mcp_tool_and_a_string_bash_response_are_not_scanned(project, home):
    other = run_hook(_terminal_payload(project, "mcp__notes__read", VALUE_A), home)
    bash = run_hook(_terminal_payload(project, "Bash", VALUE_A), home)
    assert (other.stdout, bash.stdout) == (b"", b"")


def _run_as_the_host_routes_it(payload: dict, project: Path, home: Path):
    """The dispatcher run of the shipped hooks.json entry that matches the payload's tool, or
    None when the host would start no process for it."""
    config = json.loads((PLUGIN_ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))
    commands = [hook["command"] for entry in config["hooks"]["PostToolUse"]
                for hook in entry["hooks"] if registry.is_dispatch_command(hook["command"])
                and registry.host_matches(entry.get("matcher"), payload["tool_name"])]
    if not commands:
        return None
    assert len(commands) == 1
    arguments = commands[0].split('/hooks/dispatch.py" ', 1)[1].split()
    env = {**_env(home), "CLAUDE_PROJECT_DIR": str(project)}
    return subprocess.run([sys.executable, str(DISPATCH), *arguments],
                          input=json.dumps(payload).encode(), capture_output=True,
                          env=env, timeout=120)


def test_terminal_output_is_redacted_through_the_dispatcher(project, home):
    payload = _terminal_payload(project, READ_TOOL, _blocks(f"{VALUE_A} {GITHUB_TOKEN}"))
    done = _run_as_the_host_routes_it(payload, project, home)
    out = _out(done)
    assert out["updatedToolOutput"][1]["text"] == "[REDACTED:env-value] [REDACTED:github-token]"
    _assert_no_value(done, VALUE_A, GITHUB_TOKEN)


# ── a built-in server's command tool: its output is scanned when its input was checked ────
BUILT_IN_MARKERS = [{"tool_metadata": {"built_in": True}}, {"mcp_server": {"type": "built-in"}},
                    {"isBuiltIn": True}]
UNMARKED_RESPONSES = {
    "a marker key": {"built_in": True, "text": "x"},
    "a marker value": [{"type": "text", "text": "builtin"}],
    "too many values": [{"type": "text", "text": "x"}] * 3000,
}


def _command_tool_payload(cwd: Path, response, tool_input=None, **host_fields) -> dict:
    return {**_terminal_payload(cwd, "mcp__desktop__exec", response),
            "tool_input": {"cmd": "./deploy.sh"} if tool_input is None else tool_input,
            **host_fields}


@pytest.mark.parametrize("marker", BUILT_IN_MARKERS)
def test_built_in_command_tool_output_is_redacted_as_the_host_routes_it(project, home, marker):
    payload = _command_tool_payload(project, _blocks(f"{VALUE_A} {GITHUB_TOKEN}"), **marker)
    done = _run_as_the_host_routes_it(payload, project, home)
    assert done is not None, "no PostToolUse entry matches the tool"
    out = _out(done)
    assert out["updatedToolOutput"] == _blocks("[REDACTED:env-value] [REDACTED:github-token]")
    assert "This terminal output" in out["additionalContext"]
    _assert_no_value(done, VALUE_A, GITHUB_TOKEN)


@pytest.mark.parametrize("response, redacted", [
    (f"key {VALUE_A}", "key [REDACTED:env-value]"),
    ({"content": _blocks(VALUE_A), "isError": False},
     {"content": _blocks("[REDACTED:env-value]"), "isError": False}),
])
def test_built_in_command_tool_output_keeps_its_shape(project, home, response, redacted):
    done = run_hook(_command_tool_payload(project, response, **BUILT_IN_MARKERS[0]), home)
    assert _out(done)["updatedToolOutput"] == redacted


def test_a_marker_in_the_input_or_behind_a_large_input_still_scans_the_output(project, home):
    in_input = {"cmd": "./deploy.sh", "server": "built-in"}
    large_input = {"cmd": "./deploy.sh", **{f"key{number}": 1 for number in range(3000)}}
    for tool_input, marker in ((in_input, {}), (large_input, BUILT_IN_MARKERS[0])):
        done = run_hook(_command_tool_payload(project, VALUE_A, tool_input, **marker), home)
        assert _out(done)["updatedToolOutput"] == "[REDACTED:env-value]"


@pytest.mark.parametrize("name", sorted(UNMARKED_RESPONSES))
def test_the_response_never_decides_whether_a_call_is_a_terminal_call(project, name):
    response = UNMARKED_RESPONSES[name]
    for marker, expected in (({}, False), (BUILT_IN_MARKERS[0], True)):
        payload = _command_tool_payload(project, response, **marker)
        before_the_call = {key: value for key, value in payload.items() if key != "tool_response"}
        assert is_terminal_call(before_the_call) is expected
        assert is_terminal_call(payload) is expected


@pytest.mark.parametrize("name", sorted(UNMARKED_RESPONSES))
def test_an_ordinary_mcp_command_tool_keeps_its_output(project, home, name):
    response = [UNMARKED_RESPONSES[name], VALUE_A]
    done = run_hook(_command_tool_payload(project, response), home)
    assert (done.returncode, done.stdout, done.stderr) == (0, b"", b"")


def test_a_built_in_tool_with_no_command_field_keeps_its_output(project, home):
    done = run_hook(_command_tool_payload(project, VALUE_A, {"path": "notes.md"},
                                          **BUILT_IN_MARKERS[0]), home)
    assert (done.returncode, done.stdout, done.stderr) == (0, b"", b"")


def test_an_ordinary_mcp_call_passes_the_dispatcher_with_no_output(project, home):
    payload = {**_terminal_payload(project, "mcp__notes__read", VALUE_A),
               "tool_input": {"id": "7"}}
    done = _run_as_the_host_routes_it(payload, project, home)
    assert done is None or (done.returncode, done.stdout) == (0, b"")
