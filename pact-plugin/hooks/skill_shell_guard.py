"""
Location: pact-plugin/hooks/skill_shell_guard.py
Summary: A skill's inline shell command, run when the skill loads, meets the Bash
    PreToolUse checks, deny only. Inline means the skill's !`cmd` and ```! blocks.
Used by: dispatch_registry.py (the skill_shell_guard security check, the only check of the
    PreSkillShellCommand event, Claude Code 2.1.332+: dispatch_check in process, main() when
    the dispatcher runs it apart), and dispatch.py, which calls run_leg for that check at
    dispatch level.

The host starts one PreSkillShellCommand hook per inline command. Its frame (2.1.341) carries
tool_name "Bash" or "PowerShell" and tool_input {"command": <text>}, beside skill keys
(command_name, command_source, invoked_by). run_leg runs each command string of the frame
through the Bash PreToolUse checks with terminal_guard.meet_bash_checks, the leg the Desktop
terminal tool uses, so both meet the same checks under the same rules: one budget, deny only,
a rewrite refuses (skill_shell_guard.rewrite), a spent budget refuses (.timeout).

The checks read Bash: a frame whose tool_name is not exactly "Bash" (PowerShell, any other
shell, or none) is refused (skill_shell_guard.not_bash) until a PowerShell reader exists. The
reason never repeats the tool_name.

Where the command is: every string of the frame outside FRAME_KEYS, at any depth, so a host
that renames or nests the field is still checked. A frame that holds no such string, does not
parse, or is past the walk's bounds refuses (skill_shell_guard.unread): a command that cannot
be read is not run. A refusal reaches the host as a plain deny in this event's format, the
reason on stderr too; nothing else a Bash check writes is passed on (continue:false would
fail the whole skill load). A crash anywhere refuses (dispatch.py and on_timeout deny).
"""

from __future__ import annotations

import dataclasses
import json
import sys
import time

from shell.terminal import command_strings
from terminal_guard import Leg, envelope_of, meet_bash_checks, refusal, refuses

CHECK_NAME = "skill_shell_guard"
EVENT = "PreSkillShellCommand"
UNREAD_RULE = "skill_shell_guard.unread"
TIMEOUT_RULE = "skill_shell_guard.timeout"
ERROR_RULE = "skill_shell_guard.error"
REWRITE_RULE = "skill_shell_guard.rewrite"
NOT_BASH_RULE = "skill_shell_guard.not_bash"
BASH = "Bash"   # the one tool_name whose command the Bash checks can read
# The frame's own fields, never a command. Every other string is read as one.
FRAME_KEYS = frozenset({
    "session_id", "transcript_path", "cwd", "permission_mode", "hook_event_name", "tool_name",
    "tool_use_id", "prompt_id", "effort", "command_name", "command_source", "invoked_by",
    "agent_id", "agent_type"})
SKILL = Leg(CHECK_NAME, "skill inline command", "the skill loader", EVENT, TIMEOUT_RULE,
            REWRITE_RULE)


def _reason(why: str, rule: str = UNREAD_RULE) -> str:
    return f"{CHECK_NAME}: {why}; refused (fail closed) [rule: {rule}]"


NOT_BASH_REASON = _reason(
    "this skill command is for a shell other than Bash, such as PowerShell, and the checks "
    "read Bash only, so it cannot be checked until a PowerShell reader exists; write the "
    "skill's inline command for Bash", NOT_BASH_RULE)


def command_candidates(payload: dict) -> tuple[list, bool]:
    """(every command string of the frame outside FRAME_KEYS, with its variants; oversize)."""
    return command_strings({key: value for key, value in payload.items()
                            if key not in FRAME_KEYS})


def decide(payload, raw=b"") -> tuple[str, str]:
    """(the refusal reason for this frame, its rule), or ("", "") when it holds a Bash
    command the leg can check. The tool_name is matched exactly and never quoted back."""
    if not isinstance(payload, dict) or not payload:
        return _reason("the skill command frame could not be read, so its command cannot be "
                       "checked"), UNREAD_RULE
    if payload.get("tool_name") != BASH:
        return NOT_BASH_REASON, NOT_BASH_RULE
    commands, oversize = command_candidates(payload)
    if oversize:
        return (_reason("the skill command is too large or too deeply nested to check in full"),
                UNREAD_RULE)
    if not commands:
        return _reason("no command string was found in the skill command frame, so it cannot "
                       "be checked"), UNREAD_RULE
    return "", ""


def dispatch_check(payload: dict, ctx=None):
    """The dispatcher entry: a block with the rule, or None. An error raises, and the
    registry denies (`on_timeout="deny"`)."""
    import dispatch_registry as registry

    reason, rule = decide(payload)
    if not reason:
        return None
    return registry.Result(decision="block", reason=reason, rule=rule)


def _reason_of(outcome, envelope: dict) -> str:
    hso = envelope.get("hookSpecificOutput")
    hso = hso if isinstance(hso, dict) else {}
    for text in (hso.get("permissionDecisionReason"), envelope.get("reason")):
        if isinstance(text, str) and text.strip():
            return text.strip()
    text = outcome.stderr.decode("utf-8", "replace").strip()
    return text or f"{outcome.check.name} refused this skill command"


def _plain_deny(outcome):
    """A Bash check's refusal as a plain deny in this event's format; its rule, failure and
    journal state stay. Any other outcome is returned as it is."""
    envelope = envelope_of(outcome)
    if not refuses(outcome, envelope):
        return outcome
    reason = _reason_of(outcome, envelope)
    denied = {"hookSpecificOutput": {"hookEventName": EVENT, "permissionDecision": "deny",
                                     "permissionDecisionReason": reason}}
    return dataclasses.replace(outcome, exit_code=2, stdout=json.dumps(denied).encode("utf-8"),
                               stderr=reason.encode("utf-8", "replace"))


def run_leg(check, payload: dict, raw: bytes, event: str, run_check, run_apart,
            deep: bool) -> list:
    """The outcomes of the skill_shell_guard check and of the Bash checks over each command
    string of the frame (see the module docstring for the rules).

    run_check(check, raw, event, tool_name) and run_apart(check, raw, event) are the
    dispatcher's runners; `deep` picks run_apart, as the dispatcher does for deep stdin."""
    started = time.monotonic()
    tool_name = payload.get("tool_name") if isinstance(payload.get("tool_name"), str) else ""
    first = run_apart(check, raw, event) if deep else run_check(check, raw, event, tool_name)
    first.elapsed_s = time.monotonic() - started
    if refuses(first, envelope_of(first)):
        return [first]
    # The check's own verdict again, on this process's parse: the check may have decided
    # nothing (a failure on a frame it could not read) and the command is still unread.
    unread, rule = decide(payload, raw)
    if unread:
        return [first, refusal(first, unread, rule, event=EVENT)]
    commands, _oversize = command_candidates(payload)
    outcomes = meet_bash_checks(SKILL, check, payload, commands, first, started, run_check,
                                run_apart, deep)
    return [first] + [_plain_deny(outcome) for outcome in outcomes[1:]]


# --- run apart ----------------------------------------------------------------------------

def main() -> int:
    raw = sys.stdin.buffer.read()
    try:
        payload = json.loads(raw.decode("utf-8", "replace") or "{}")
    except (ValueError, RecursionError):
        payload = {}
    try:
        reason, _rule = decide(payload, raw)
    except Exception as error:  # noqa: BLE001 - a security check that cannot run refuses
        reason = (f"{CHECK_NAME}: check failed ({type(error).__name__}); refused (fail "
                  f"closed) [rule: {ERROR_RULE}]")
    if not reason:
        return 0
    print(json.dumps({"hookSpecificOutput": {"hookEventName": EVENT,
                                             "permissionDecision": "deny",
                                             "permissionDecisionReason": reason}}))
    print(reason, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
