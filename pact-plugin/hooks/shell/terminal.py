"""
Location: pact-plugin/hooks/shell/terminal.py
Summary: Whether an MCP call is the Claude Desktop terminal tool, and the command strings its
    input could run. The one place that matches the terminal tool.
Used by: terminal_guard.py (dispatch_check, main, run_leg and record_shape), which dispatch.py
    runs for every mcp__ PreToolUse call; output_secret_scan.py (is_terminal_call and
    READ_TOOLS).

Claude Desktop runs shell commands through an MCP tool (mcp__terminal__run_in_terminal) that
no Bash hook sees. Its input shape is not documented and may change, so nothing here trusts a
field name. A call is a terminal call when its tool name is a known run tool, or when the
frame marks its server as built in AND its input has a command-like field. Every string in a
terminal call's input, at any depth, is then a candidate command (a list also as one
space-joined string), with its NFKC form and its NFKC form without format characters, so a
full-width or zero-width look-alike reads as the command a shell would run.

Every walk is bounded. An input past a bound is reported oversize, and the caller refuses it:
a command hidden past a bound never runs unchecked. The built-in marker is looked for in the
host's part of the frame first, where a frame too large to walk counts as marked (fail closed),
and then in tool_input, where it does not: there it would refuse every large MCP call with a
command-like key, and a marker in the model's own input only ever adds checks. A PostToolUse
frame's tool_response is not walked: the output must be judged as its input was, and a response
is neither the host's word nor the model's, however large it is or whatever it says.

shape_fields describes a frame by its key names only, for the one terminal_shape journal row a
session records, so a live Desktop frame shows where its command and built-in marker sit. A key
longer than a plain field name, or one the caller's is_secret flags, is written as "?".

Standard library only.
"""

from __future__ import annotations

import collections
import itertools
import re
import unicodedata

RUN_TOOLS = ("mcp__terminal__run_in_terminal",)
READ_TOOLS = ("mcp__terminal__read_terminal",)

MAX_DEPTH = 8          # containers below this depth are not opened
MAX_NODES = 2000       # values visited in one walk
MAX_STRINGS = 16       # distinct candidate commands (leaf strings and joined lists)
MAX_CHARS = 200_000    # characters over all candidate commands
MAX_SHAPE_KEYS = 40    # key paths in one shape row
MAX_SHAPE_KEY_CHARS = 64

_BUILT_IN_KEYS = frozenset({"builtin", "isbuiltin"})
_BUILT_IN_VALUE = "builtin"
_COMMAND_PARTS = ("command", "cmd", "script", "shell")
_COMMAND_KEYS = frozenset({"run", "exec", "keys", "line", "argv", "args"})
_NAME_SEGMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,23}")   # a key read as a field name
_FRAME_OVERFLOW = "?"   # find_built_in's answer for a host frame too large to walk


class _Overflow(Exception):
    """A walk went past one of its bounds."""


def _norm(text) -> str:
    """`text` NFKC-folded, casefolded, letters and digits only; "" for a non-string."""
    if not isinstance(text, str):
        return ""
    folded = unicodedata.normalize("NFKC", text).casefold()
    return "".join(char for char in folded if char.isalnum())


def _children(node):
    """(key, value) pairs of a container, at most MAX_NODES + 1 of them."""
    if isinstance(node, dict):
        return itertools.islice(node.items(), MAX_NODES + 1)
    return itertools.islice(enumerate(node), MAX_NODES + 1)


def _walk(root, prefix: str = ""):
    """Breadth first: (path, key, value, depth) of every value under `root`, the root first,
    each path under `prefix`. Raises _Overflow past MAX_NODES values or below MAX_DEPTH."""
    queue = collections.deque([(prefix, None, root, 0)])
    seen = 0
    while queue:
        path, key, node, depth = queue.popleft()
        seen += 1
        if seen > MAX_NODES:
            raise _Overflow("nodes")
        yield path, key, node, depth
        if not isinstance(node, (dict, list, tuple)) or not node:
            continue
        if depth >= MAX_DEPTH:
            raise _Overflow("depth")
        for child_key, child in _children(node):
            child_path = f"{path}.{child_key}" if path else str(child_key)
            queue.append((child_path, child_key, child, depth + 1))


def _marker_in(root, prefix: str = "") -> str | None:
    """The dotted path of the first built-in marker under `root`, or None. Raises _Overflow."""
    for path, key, value, _depth in _walk(root, prefix):
        if _norm(key) in _BUILT_IN_KEYS and value:
            return path
        if isinstance(value, str) and _norm(value) == _BUILT_IN_VALUE:
            return path
    return None


def find_built_in(payload) -> str | None:
    """The dotted path of a built-in marker in the frame: a key that normalises to builtin or
    isbuiltin with a truthy value, or a string value that normalises to builtin; None when
    there is none.

    The host's part of the frame (all but tool_input and tool_response) is walked first: past
    a bound there the answer is "?", a marker (fail closed), so padding cannot hide the host's
    marker. Then tool_input, the model's own text: past a bound there the answer is None."""
    if not isinstance(payload, dict):
        try:
            return _marker_in(payload)
        except _Overflow:
            return _FRAME_OVERFLOW
    host = {key: value for key, value in payload.items()
            if key not in ("tool_input", "tool_response")}
    try:
        found = _marker_in(host)
    except _Overflow:
        return _FRAME_OVERFLOW
    if found is not None or "tool_input" not in payload:
        return found
    try:
        return _marker_in(payload["tool_input"], "tool_input")
    except _Overflow:
        return None


def _is_command_key(key) -> bool:
    name = _norm(key)
    return name in _COMMAND_KEYS or any(part in name for part in _COMMAND_PARTS)


def has_command_field(tool_input) -> bool:
    """True when a key at any depth of `tool_input` reads as a command field, or when the
    input is too large to tell (the caller then refuses it as oversize)."""
    try:
        return any(_is_command_key(key) for _path, key, _value, depth in _walk(tool_input)
                   if depth)
    except _Overflow:
        return True


def is_terminal_call(payload) -> bool:
    """The terminal tool by name, or a built-in server's tool with a command field."""
    if not isinstance(payload, dict):
        return False
    if payload.get("tool_name") in RUN_TOOLS:
        return True
    return find_built_in(payload) is not None and has_command_field(payload.get("tool_input"))


def _variants(text: str) -> list:
    """`text`, its NFKC form, and its NFKC form without format (Cf) characters."""
    folded = unicodedata.normalize("NFKC", text)
    visible = "".join(char for char in folded if unicodedata.category(char) != "Cf")
    return [text, folded, visible]


def _candidates(tool_input):
    """Each leaf string, and each list's string items joined with a space, in walk order."""
    for _path, _key, value, _depth in _walk(tool_input):
        if isinstance(value, str):
            yield value
        elif isinstance(value, (list, tuple)):
            yield " ".join(item for item in itertools.islice(value, MAX_NODES + 1)
                           if isinstance(item, str))


def command_strings(tool_input) -> tuple[list, bool]:
    """(the distinct non-empty command strings of `tool_input` with their variants, oversize).

    oversize is True past any bound (depth, nodes, MAX_STRINGS distinct candidates,
    MAX_CHARS characters); the list then holds only what was read before the bound."""
    found: list = []
    chars = 0
    try:
        for text in _candidates(tool_input):
            if not text.strip() or text in found:
                continue
            found.append(text)
            chars += len(text)
            if len(found) > MAX_STRINGS or chars > MAX_CHARS:
                raise _Overflow("strings")
    except _Overflow:
        return _with_variants(found[:MAX_STRINGS]), True
    return _with_variants(found), False


def _with_variants(texts: list) -> list:
    commands: list = []
    for text in texts:
        for variant in _variants(text):
            if variant.strip() and variant not in commands:
                commands.append(variant)
    return commands


def _plain_name(segment: str, is_secret) -> bool:
    """True when a key segment reads as a plain field name that is safe to write down: short,
    name-shaped, and not flagged by is_secret. An is_secret that raises flags it."""
    if not _NAME_SEGMENT.fullmatch(segment):
        return False
    if is_secret is None:
        return True
    try:
        return not is_secret(segment)
    except Exception:  # noqa: BLE001 - a key the scan cannot judge is not written down
        return False


def _shape_path(path: str, is_secret=None) -> str:
    """A dotted key path with each list index as "*" and each segment that does not read as a
    plain name (a number, a long or odd key, one is_secret flags or cannot judge: a key that
    could itself carry data) as "?", capped."""
    segments = []
    for segment in path.split("."):
        if segment.isdigit():
            segments.append("*")
        else:
            segments.append(segment if _plain_name(segment, is_secret) else "?")
    return ".".join(segments)[:MAX_SHAPE_KEY_CHARS]


def shape_fields(payload, is_secret=None) -> dict:
    """{tool_name, keys, built_in[, built_in_at]} of a frame: its key paths breadth first
    (MAX_SHAPE_KEYS distinct paths of at most MAX_SHAPE_KEY_CHARS characters), and whether and
    where it carries a built-in marker. Key names only, never a value; is_secret(text) -> bool,
    when given, writes a key segment it flags (or raises on) as "?"."""
    tool_name = payload.get("tool_name") if isinstance(payload, dict) else None
    keys: list = []
    try:
        for path, _key, _value, depth in _walk(payload):
            if not depth:
                continue
            shaped = _shape_path(path, is_secret)
            if shaped not in keys:
                keys.append(shaped)
                if len(keys) >= MAX_SHAPE_KEYS:
                    break
    except _Overflow:
        pass
    fields = {"tool_name": (tool_name if isinstance(tool_name, str) else "")[:MAX_SHAPE_KEY_CHARS],
              "keys": keys}
    built_in_at = find_built_in(payload)
    fields["built_in"] = built_in_at is not None
    if built_in_at:
        fields["built_in_at"] = _shape_path(built_in_at, is_secret)
    return fields
