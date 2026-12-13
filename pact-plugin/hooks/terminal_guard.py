"""
Location: pact-plugin/hooks/terminal_guard.py
Summary: Commands sent through the Claude Desktop terminal tool meet the Bash PreToolUse
    checks, deny only.
Used by: dispatch_registry.py (the terminal_guard security check on every mcp__ PreToolUse
    call: dispatch_check in process, main() when the dispatcher runs it apart),
    dispatch.py, which calls run_leg for that check at dispatch level and record_shape once
    its decision is emitted, and skill_shell_guard.py, which runs a skill's inline commands
    through meet_bash_checks.

Claude Desktop's terminal tool (shell/terminal.py decides what counts as one) runs a shell
command that no Bash hook sees. For a terminal call, run_leg runs every command string of the
input (shell/terminal.command_strings) through the Bash PreToolUse checks, as a copy of the
frame with tool_name "Bash" and tool_input {"command": <string>}, marked with the leg's name
under shell/tools.LEG_KEY: merge_guard_pre then retires an approval on its first use (no
PostToolUse Bash hook runs after the leg), and process_table_guard refuses an owner-only step
in the terminal, which is itself a pty.

The leg runs at dispatch level, never inside run_check: a nested run_check would reset the
outer check's SIGALRM timer. Its rules:
- deny only: a refusal keeps its Bash rule id and loses any updatedInput; a rewrite that does
  not refuse becomes a deny (dispatch.terminal_rewrite), since the terminal tool runs a
  command as written; allow, defer and advisory output are dropped.
- one budget, this check's timeout_s, covers the whole leg; a check cut short by it, or a
  budget spent before the last check, refuses (terminal_guard.timeout).
- bootstrap_gate, wait_filler_gate and background_test_gate are not run: they judge how a
  Bash call waits or starts a team session, not what a command does.
- before the Bash checks, a command that leaves state the terminal's shell keeps for a later
  call (shell/state.state_reason: a prompt or zsh hook, a hook function or trap, or a
  variable, alias or function that names a .env-class path) is refused
  (terminal_guard.state): the Bash checks judge each call alone.
- then a command with a program word the shell makes as it runs (shell/opaque.
  runtime_program: an expansion, substitution, glob or brace in a program word, also inside
  a -c body, eval, a script fed to a shell, a substitution or after a runner) is refused
  (terminal_guard.runtime_name): the name can come from a value an earlier call set. A
  command the walker cannot read is refused the same way.

dispatch_check and main() refuse a terminal call whose input is past the read bounds
(terminal_guard.oversize), and an unparseable frame that names the terminal tool or a
built-in marker. A crash anywhere refuses (dispatch.py and the registry's on_timeout deny).

record_shape writes one terminal_shape journal row, the first terminal call's key names
(shell/terminal.shape_fields, never a value; a key shaped like a secret is written "?"), per
session: an O_EXCL marker file in the session dir claims it. Best effort, after the decision:
it never changes one.
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
import sys
import time

from shell.opaque import runtime_program
from shell.state import state_reason
from shell.terminal import RUN_TOOLS, command_strings, is_terminal_call, shape_fields
from shell.tools import LEG_KEY, TERMINAL_LEG

CHECK_NAME = TERMINAL_LEG   # also the leg marker the Bash checks read (shell/tools.LEG_KEY)
EVENT = "PreToolUse"
SKIPPED = ("bootstrap_gate", "wait_filler_gate", "background_test_gate")
OVERSIZE_RULE = "terminal_guard.oversize"
TIMEOUT_RULE = "terminal_guard.timeout"
ERROR_RULE = "terminal_guard.error"
STATE_RULE = "terminal_guard.state"
RUNTIME_RULE = "terminal_guard.runtime_name"
REWRITE_RULE = "dispatch.terminal_rewrite"
BASH_EVENT = "PreToolUse"   # the event every Bash check judges a command string on
HINT_LIMIT = 600   # characters of a rewritten command quoted back in the deny
SHAPE_MARKER = "terminal-shape.marker"   # in the session dir: this session's shape is recorded
_NAMED_IN_RAW = re.compile("|".join(re.escape(name) for name in RUN_TOOLS)
                           + r"|built[\s_\-]*in", re.IGNORECASE)


# --- the check: oversize and unreadable terminal calls ------------------------------------

def _reason(why: str, rule: str) -> str:
    return f"{CHECK_NAME}: {why}; refused (fail closed) [rule: {rule}]"


def decide(payload: dict, raw) -> str:
    """The refusal reason for this frame, or "" when the check has nothing to say."""
    if payload:
        if not is_terminal_call(payload):
            return ""
        _commands, oversize = command_strings(payload.get("tool_input"))
        if not oversize:
            return ""
        return _reason("the terminal command input is too large or too deeply nested to "
                       "check in full", OVERSIZE_RULE)
    text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw or "")
    if _NAMED_IN_RAW.search(text):
        return _reason("the terminal command input could not be parsed, so it cannot be "
                       "checked", OVERSIZE_RULE)
    return ""


def dispatch_check(payload: dict, ctx=None):
    """The dispatcher entry: a block with the rule, or None. An error raises, and the
    registry denies (`on_timeout="deny"`)."""
    import dispatch_registry as registry

    reason = decide(payload, getattr(ctx, "raw", "") if ctx is not None else "")
    if not reason:
        return None
    return registry.Result(decision="block", reason=reason, rule=OVERSIZE_RULE)


# --- the leg: each command string through the Bash checks ---------------------------------

@dataclasses.dataclass(frozen=True)
class Leg:
    """What one caller of meet_bash_checks puts in its refusals: the check name, the noun for
    the command, the runner that would run it as written, the event the refusals are
    written for, and the rule ids of a spent budget and of a rewrite."""
    name: str
    noun: str
    runner: str
    event: str
    timeout_rule: str
    rewrite_rule: str


TERMINAL = Leg(CHECK_NAME, "terminal command", "the terminal tool", EVENT, TIMEOUT_RULE,
               REWRITE_RULE)


def envelope_of(outcome) -> dict:
    """The outcome's stdout as a JSON object, or {}."""
    try:
        loaded = json.loads(outcome.stdout.decode("utf-8", "replace").strip() or "null")
    except ValueError:
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _hso(envelope: dict) -> dict:
    hso = envelope.get("hookSpecificOutput")
    return hso if isinstance(hso, dict) else {}


def refuses(outcome, envelope: dict) -> bool:
    """True when the outcome refuses as the host reads PreToolUse output: exit 2, a top-level
    block, or a deny or ask."""
    return (outcome.exit_code == 2 or envelope.get("decision") == "block"
            or _hso(envelope).get("permissionDecision") in ("deny", "ask"))


def refusal(base, reason: str, rule: str, failure: str = "", event: str = EVENT):
    """A copy of `base` that denies with `reason`, as render() writes a block on `event`."""
    denied = {"hookSpecificOutput": {"hookEventName": event, "permissionDecision": "deny",
                                     "permissionDecisionReason": reason}}
    return dataclasses.replace(base, exit_code=2, stdout=json.dumps(denied).encode("utf-8"),
                               stderr=reason.encode("utf-8", "replace"), failure=failure,
                               discarded=False, rule=rule, journaled=False)


def _rewrite_refusal(outcome, hso: dict, leg: Leg):
    """A deny for a check that answered with a rewrite: the runner would run the original
    command as written. The reason keeps the check's hint and the rewrite."""
    parts = [f"Blocked: a Bash check would rewrite this {leg.noun}, and {leg.runner} runs a "
             "command as written, so the original would run unchecked."]
    hint = hso.get("additionalContext") or hso.get("permissionDecisionReason")
    if isinstance(hint, str) and hint.strip():
        parts.append(hint.strip()[:HINT_LIMIT])
    updated = hso.get("updatedInput")
    command = updated.get("command") if isinstance(updated, dict) else None
    if isinstance(command, str) and command.strip():
        parts.append(f"The rewritten command: {command.strip()[:HINT_LIMIT]}")
    return refusal(outcome, " ".join(parts) + f" [rule: {leg.rewrite_rule}]", leg.rewrite_rule,
                   event=leg.event)


def judge(outcome, leg: Leg = TERMINAL):
    """The outcome as the leg's call may show it, or None when it decides nothing.

    A refusal is kept with updatedInput (and any allow or defer) taken out; a rewrite that
    does not refuse becomes a deny; anything else is dropped, except a failure, kept with
    its output emptied so its check_failure row is still written."""
    envelope = envelope_of(outcome)
    hso = _hso(envelope)
    if refuses(outcome, envelope):
        if "updatedInput" in hso or hso.get("permissionDecision") in ("allow", "defer"):
            hso.pop("updatedInput", None)
            if hso.get("permissionDecision") in ("allow", "defer"):
                hso.pop("permissionDecision")
            outcome.stdout = json.dumps(envelope).encode("utf-8")
        return outcome
    if "updatedInput" in hso:
        return _rewrite_refusal(outcome, hso, leg)
    if outcome.failure:
        outcome.stdout = outcome.stderr = b""
        outcome.exit_code = 0
        return outcome
    return None


def _timed_out(base, budget, leg: Leg):
    reason = (f"{leg.name}: the Bash checks of this {leg.noun} did not finish within "
              f"{budget}s under load; this is not a finding, rerun the same command; refused "
              f"(fail closed) [rule: {leg.timeout_rule}]")
    return refusal(base, reason, leg.timeout_rule, failure="CheckTimeout", event=leg.event)


def bash_checks() -> list:
    """The Bash PreToolUse checks the terminal call meets, in registry order."""
    import dispatch_registry as registry

    return [check for check in registry.checks_for_tool(BASH_EVENT, "Bash")
            if check.name not in SKIPPED]


def run_leg(check, payload: dict, raw: bytes, event: str, run_check, run_apart,
            deep: bool) -> list:
    """The outcomes of the terminal_guard check and, for a terminal call, of the Bash checks
    over each of its command strings (see the module docstring for the rules).

    run_check(check, raw, event, tool_name) and run_apart(check, raw, event) are the
    dispatcher's runners; `deep` picks run_apart, as the dispatcher does for deep stdin."""
    started = time.monotonic()
    tool_name = payload.get("tool_name") if isinstance(payload.get("tool_name"), str) else ""
    first = run_apart(check, raw, event) if deep else run_check(check, raw, event, tool_name)
    first.elapsed_s = time.monotonic() - started
    if event != EVENT or refuses(first, envelope_of(first)):
        return [first]
    # The check's own verdict again, on this process's parse: a frame the dispatcher could
    # not parse, or an input past the read bounds, refuses even if the check said nothing.
    unread = decide(payload, raw)
    if unread:
        return [first, refusal(first, unread, OVERSIZE_RULE)]
    if not is_terminal_call(payload):
        return [first]
    commands, _oversize = command_strings(payload.get("tool_input"))
    for command in commands:
        kept = state_reason(command)
        if kept:
            return [first, refusal(first, state_refusal(kept), STATE_RULE)]
        made = _runtime_name(command)
        if made:
            return [first, refusal(first, runtime_refusal(made), RUNTIME_RULE)]
    return meet_bash_checks(TERMINAL, check, payload, commands, first, started, run_check,
                            run_apart, deep)


def _runtime_name(command: str) -> str | None:
    """Why a program word in `command` is a name the shell makes as it runs, or None. A
    command the walker cannot read refuses: the name could be anything."""
    try:
        return runtime_program(command)
    except Exception as error:          # Unreadable, RecursionError, a parser fault: refuse
        return f"cannot be read to its program words ({type(error).__name__})"


def runtime_refusal(why: str) -> str:
    """The deny reason for a terminal command whose program name is made at run time."""
    return (f"{CHECK_NAME}: in this terminal command {why}; the terminal keeps its shell "
            "between calls, so the name may come from a value an earlier call set and no "
            "check can tell which program runs; refused. Instead: write the program's name "
            f"out literally, or run it with the Bash tool [rule: {RUNTIME_RULE}]")


def state_refusal(why: str) -> str:
    """The deny reason for a terminal command that leaves state for a later call."""
    return (f"{CHECK_NAME}: this terminal command {why}, and the terminal keeps its shell "
            "between calls, so a later command would run or use it with no check seeing both; "
            "refused. Instead: run it with the Bash tool, or spell the path or hook out in the "
            f"one command that uses it [rule: {STATE_RULE}]")


def meet_bash_checks(leg: Leg, check, payload: dict, commands: list, first, started: float,
                     run_check, run_apart, deep: bool) -> list:
    """[first] plus what judge(outcome, leg) keeps of each Bash check over each command
    string, run on a PreToolUse Bash copy of the frame. One budget, check.timeout_s counted
    from `started`, covers the whole leg; spending it refuses with leg.timeout_rule."""
    outcomes, seen, checks = [first], set(), bash_checks()
    for command in commands:
        frame = {**payload, "hook_event_name": BASH_EVENT, "tool_name": "Bash",
                 "tool_input": {"command": command}}
        # Set after the spread, so a key in the payload never names the leg.
        frame[LEG_KEY] = leg.name
        frame_raw = json.dumps(frame).encode("utf-8")
        for bash_check in checks:
            left = check.timeout_s - (time.monotonic() - started)
            if left <= 0:
                return outcomes + [_timed_out(first, check.timeout_s, leg)]
            cut = left < bash_check.timeout_s
            capped = dataclasses.replace(bash_check, timeout_s=min(bash_check.timeout_s, left))
            begun = time.monotonic()
            outcome = (run_apart(capped, frame_raw, BASH_EVENT) if deep
                       else run_check(capped, frame_raw, BASH_EVENT, "Bash"))
            outcome.check, outcome.elapsed_s = bash_check, time.monotonic() - begun
            if cut and outcome.failure == "CheckTimeout":
                return outcomes + [_timed_out(first, check.timeout_s, leg)]
            kept = judge(outcome, leg)
            if kept is None:
                continue
            key = (kept.check.name, kept.exit_code, kept.stdout, kept.stderr)
            if key not in seen:
                seen.add(key)
                outcomes.append(kept)
    return outcomes


# --- shape capture --------------------------------------------------------------------------

def record_shape(payload: dict) -> bool:
    """One terminal_shape journal row for the first terminal call of a session, claimed by an
    O_EXCL marker in the session dir so a later call (or a racing one) writes none. True when
    the row was written; a call with no session dir, or a later call, writes nothing."""
    if not is_terminal_call(payload):
        return False
    session_id = payload.get("session_id")
    project_dir = os.environ.get("CLAUDE_PROJECT_DIR", "")
    if not isinstance(session_id, str) or not session_id or not project_dir:
        return False
    from shared.pact_context import reconstruct_session_dir
    from shared.session_journal import append_event, make_event

    session_dir = reconstruct_session_dir(project_dir, session_id)
    if not session_dir:
        return False
    from shared.scrub import secret_kind

    def is_secret(text: str) -> bool:
        return secret_kind(text) is not None

    event = make_event("terminal_shape", **shape_fields(payload, is_secret))
    os.makedirs(session_dir, mode=0o700, exist_ok=True)
    try:
        marker = os.open(os.path.join(session_dir, SHAPE_MARKER),
                         os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return False
    os.close(marker)
    return append_event(event, session_dir=session_dir)


# --- run apart ----------------------------------------------------------------------------

def main() -> int:
    raw = sys.stdin.buffer.read()
    try:
        payload = json.loads(raw.decode("utf-8", "replace") or "{}")
    except (ValueError, RecursionError):
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    try:
        reason = decide(payload, raw)
    except Exception as error:  # noqa: BLE001 - a security check that cannot run refuses
        reason = _reason(f"check failed ({type(error).__name__})", ERROR_RULE)
    if not reason:
        return 0
    print(json.dumps({"hookSpecificOutput": {"hookEventName": EVENT,
                                             "permissionDecision": "deny",
                                             "permissionDecisionReason": reason}}))
    print(reason, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
