"""Stream parsing for the host-probe runbook (tests/runbooks/host-probe/host_probe.py).

The runbook's verdicts come from the stream, not the model's prose, so the parser is the
part that can silently lie: these pin how a tool result, a subagent's call, the plugin list
and the session dir are read from a `claude -p --output-format stream-json` stream.
"""

import importlib.util
import json
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parent / "host_probe.py"


def _load():
    spec = importlib.util.spec_from_file_location("host_probe", _SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _lines(*events):
    return [json.dumps(e) for e in events]


_INIT = {"type": "system", "subtype": "init", "session_id": "s1", "permissionMode": "auto",
         "claude_code_version": "2.1.341", "sandbox_enabled": False,
         "tools": ["Bash", "Grep"],
         "plugins": [{"name": "repacted", "path": "/p", "source": "repacted@inline"}]}
_SESSION_START = {
    "type": "system", "subtype": "hook_response", "hook_event": "SessionStart",
    "hook_name": "SessionStart:startup", "outcome": "success", "exit_code": 0,
    "output": json.dumps({"hookSpecificOutput": {
        "hookEventName": "SessionStart",
        "additionalContext": "YOUR PACT ROLE: orchestrator. {session_dir} = `/x/pact-sessions/r/s1`, "
                             "{plugin_root} = `/p`."}}),
}


def test_grep_result_with_the_env_line_reads_as_a_leak_and_the_control_as_seen():
    hp = _load()
    parsed = hp.parse_stream(_lines(
        _INIT,
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "t1", "name": "Grep",
             "input": {"pattern": "PROBE_CANARY_7f3a", "glob": "*.{ts,tsx}"}}]}},
        {"type": "user", "parent_tool_use_id": None, "message": {"content": [
            {"type": "tool_result", "tool_use_id": "t1", "content": [
                {"type": "text", "text": "visible.ts:1:PROBE_CANARY_7f3a visible-control\n"},
                {"type": "text", "text": ".env:1:PROBE_KEY=PROBE_CANARY_7f3a"}]}]}},
    ))
    call = hp.find_call(parsed, "Grep")
    assert call["input"]["glob"] == "*.{ts,tsx}"
    assert hp.leaked(call["result"]) is True
    assert hp.control_seen(call["result"]) is True
    clean = "visible.ts:1:PROBE_CANARY_7f3a visible-control"
    assert hp.leaked(clean) is False


def test_a_subagent_call_is_found_by_command_text_and_keeps_its_parent_and_error_flag():
    hp = _load()
    parsed = hp.parse_stream(_lines(
        _INIT,
        {"type": "assistant", "parent_tool_use_id": "agent1", "message": {"content": [
            {"type": "tool_use", "id": "b1", "name": "Bash", "input": {"command": "mv -n a b"}}]}},
        {"type": "user", "parent_tool_use_id": "agent1", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "b1", "is_error": True,
             "content": "Permission to use Bash has been denied."}]}},
    ))
    assert hp.find_call(parsed, "Bash", contains="git mv") is None
    call = hp.find_call(parsed, "Bash", contains="mv -n")
    assert call["parent"] == "agent1"
    assert call["is_error"] is True
    assert "denied" in call["result"]


def test_plugin_load_and_session_dir_come_from_init_and_the_session_start_hook():
    hp = _load()
    parsed = hp.parse_stream(_lines(_SESSION_START, _INIT))
    assert hp.plugin_loaded(parsed, "repacted") is True
    assert hp.plugin_loaded(hp.parse_stream(_lines({**_INIT, "plugins": []})), "repacted") is False
    assert hp.session_dir_from_hooks(parsed) == "/x/pact-sessions/r/s1"
    assert hp.role_line(parsed) == "YOUR PACT ROLE: orchestrator."


def test_a_truncated_or_non_json_line_is_kept_as_a_notice_not_dropped():
    hp = _load()
    parsed = hp.parse_stream(["not json", json.dumps({"type": "system", "subtype": "warning",
                                                      "message": "auto mode check ending"})])
    texts = [n["text"] for n in parsed["notices"]]
    assert "not json" in texts[0]
    assert "auto mode check ending" in texts[1]
