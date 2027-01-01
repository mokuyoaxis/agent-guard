"""Optional Claude PreToolUse review for direct MCP config writes. Never launch servers."""
from __future__ import annotations

import json
import re
import stat
import sys
from pathlib import Path

TARGETS = {".mcp.json", ".claude.json"}
FIELDS = ("type", "command", "args", "url", "env", "headers")
# Recognize simple requests only. A numeric SemVer prerelease identifier
# cannot start with an extra zero. Build identifiers have no such rule.
TRIPLE = r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}"
PRE = r"(?!0[0-9]+(?:[.+]|$))[0-9A-Za-z-]+"
NPX_SPEC = re.compile(
    rf"(?:@[\w.-]+/)?[\w.-]+@{TRIPLE}(?:-{PRE}(?:\.{PRE})*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?", re.ASCII)
UVX_SPEC = re.compile(
    rf"[a-z0-9](?:[\w.-]*[a-z0-9])?(?:==|@){TRIPLE}(?:(?:a|b|rc)[0-9]+)?"
    r"(?:\.post[0-9]+)?(?:\.dev[0-9]+)?(?:\+[a-z0-9]+(?:\.[a-z0-9]+)*)?", re.ASCII | re.I)


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def invalid_constant(_):
    raise ValueError("non-JSON number")


def parse(text):
    return json.loads(text, object_pairs_hook=unique, parse_constant=invalid_constant)


def servers(text):
    """Index top-level and per-project entries. Never include index keys in output."""
    data = parse(text)
    if not isinstance(data, dict) or not isinstance(data.get("projects", {}), dict):
        raise TypeError("invalid configuration")
    result = {}
    for scope, section in [(None, data), *data.get("projects", {}).items()]:
        if not isinstance(section, dict) or not isinstance(section.get("mcpServers", {}), dict):
            raise TypeError("invalid server map")
        for name, entry in section.get("mcpServers", {}).items():
            if not isinstance(entry, dict):
                raise TypeError("invalid server")
            result[scope, name] = entry
    return result


def launch(entry):
    command = entry.get("command")
    args = entry.get("args", [])
    if not isinstance(command, str) or not isinstance(args, list) or not all(isinstance(a, str) for a in args):
        return "unknown", "unknown"
    name = Path(command).name
    environment = "unknown"
    if name == "env" and args:
        if args[0] in ("-i", "--ignore-environment"):
            environment = "cleared"
            args = args[1:]
        if args and args[0] == "--":
            args = args[1:]
        if environment == "unknown" and args and not args[0].startswith("-"):
            environment = "inherited from launcher, minimize per server"
        while args and re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*=.*", args[0]):
            args = args[1:]
        if not args:
            return "unknown", environment
        name, args = Path(args[0]).name, args[1:]
    if name == "npx":
        while args and args[0] in ("-y", "--yes"):
            args = args[1:]
        if args and args[0] == "--":
            args = args[1:]
        pattern = NPX_SPEC
    elif name == "uvx":
        pattern = UVX_SPEC
    else:
        return "unknown", environment
    if args and pattern.fullmatch(args[0]):
        return "exact version requested", environment
    if args and args[0].startswith("-"):
        return "RED: version not verified", environment
    return "RED: unpinned launch", environment


def field_values(entry):
    # Python equality conflates JSON booleans and numbers, even in nested maps.
    return {key: json.dumps(value, sort_keys=True, allow_nan=False) for key, value in entry.items()}


def review(before, after):
    old, new = servers(before), servers(after)
    changes = []
    positions = {key: i for i, key in enumerate(new, 1)}
    previous_positions = {key: i for i, key in enumerate(old, 1)}
    for key in dict.fromkeys([*old, *new]):
        previous, current = old.get(key), new.get(key)
        left, right = field_values(previous or {}), field_values(current or {})
        if previous is not None and current is not None and left == right:
            continue
        action = "added" if previous is None else "removed" if current is None else "modified"
        fields = []
        for field in FIELDS:
            if field not in left and field not in right:
                continue
            if field not in left:
                fields.append("+" + field)
            elif field not in right:
                fields.append("-" + field)
            elif left[field] != right[field]:
                fields.append("~" + field)
        if not fields or any(left.get(k) != right.get(k)
                             for k in (left.keys() | right.keys()) - set(FIELDS)):
            fields.append("other")
        scope = "project" if key[0] is not None else "root"
        position = f"new #{positions[key]}" if current is not None else f"old #{previous_positions[key]}"
        line = f"{position} {scope} server {action} [{', '.join(fields)}]"
        if current is not None:
            pin, environment = launch(current)
            line += f" | {pin} | environment {environment}"
        changes.append(line)
    if not changes:
        return None
    # Bound the host prompt and keep every input-controlled string out of it.
    shown = sorted(changes, key=lambda line: "RED:" not in line)[:6]
    if len(changes) > len(shown):
        shown.append(f"{len(changes) - len(shown)} more changes")
    return "Review MCP changes before writing (+ add, - remove, ~ modify). " + "\n".join(shown)


def inspect_write(payload):
    if not isinstance(payload, dict):
        raise TypeError("invalid event")
    tool = payload.get("tool_name")
    if tool not in ("Write", "Edit"):
        return None
    data = payload.get("tool_input")
    if not isinstance(data, dict) or not isinstance(data.get("file_path"), str):
        raise TypeError("missing path")
    path = Path(data["file_path"])
    if path.name.casefold() not in TARGETS:
        return None
    if not path.is_absolute():
        cwd = payload.get("cwd")
        if not isinstance(cwd, str) or not Path(cwd).is_absolute():
            raise ValueError("missing cwd")
        path = Path(cwd) / path
    if path.is_symlink():
        raise ValueError("linked target")
    try:
        mode = path.stat().st_mode
    except FileNotFoundError:
        before = "{}"
        if tool == "Edit":
            raise ValueError("missing source")
    else:
        if not stat.S_ISREG(mode):
            raise ValueError("not a file")
        before = path.read_bytes().decode("utf-8")
    if tool == "Write":
        after = data.get("content")
        if not isinstance(after, str):
            raise TypeError("missing content")
    else:
        old, new = data.get("old_string"), data.get("new_string")
        replace_all = data.get("replace_all", False)
        if not isinstance(old, str) or not isinstance(new, str) or not isinstance(replace_all, bool):
            raise TypeError("invalid edit")
        first = before.find(old)
        if not old or first < 0 or (not replace_all and before.find(old, first + 1) >= 0):
            raise ValueError("uncertain edit")
        after = before.replace(old, new, -1 if replace_all else 1)
    return review(before, after)


def main():
    try:
        reason = inspect_write(parse(sys.stdin.buffer.read().decode("utf-8")))
    except (OSError, ValueError, TypeError, RecursionError):
        reason = "Cannot verify MCP configuration diff. Inspect the proposed write manually."
    if reason:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                          "permissionDecision": "ask", "permissionDecisionReason": reason}}))


if __name__ == "__main__":
    main()
