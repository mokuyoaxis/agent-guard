"""Resolve an explicit snapshot of Claude's PreToolUse settings without running hooks."""

from __future__ import annotations

import json
import re
from pathlib import Path

FILE_SOURCES = ("user", "project", "local")
# High to low, for disableAllHooks only.
_GENERAL = ("managed", "cli", "local", "project", "user")
_USER_FIRST = ("managed", "cli", "local", "user", "project")
_DISABLE_ORDER = {"2.1.332": _GENERAL, "2.1.353": _USER_FIRST, "2.1.354": _USER_FIRST}


def is_guard(handler):
    command = handler.get("command")
    return isinstance(command, str) and any(
        marker in command for marker in ("hook_bridge.sh", "pre_tool_use.py"))


def _groups(config):
    hooks = config.get("hooks", {})
    if not isinstance(hooks, dict):
        return None
    groups = hooks.get("PreToolUse", [])
    if not isinstance(groups, list):
        return None
    for group in groups:
        if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
            return None
        if not all(isinstance(handler, dict) for handler in group["hooks"]):
            return None
    return groups


def _classify(handlers, managed_only, disabled_by):
    active = []
    for handler in handlers:
        if disabled_by == "managed":
            handler["suppressed_by"] = "managed.disableAllHooks"
        elif handler["source"] != "managed" and managed_only:
            handler["suppressed_by"] = "managed.allowManagedHooksOnly"
        elif handler["source"] != "managed" and disabled_by:
            handler["suppressed_by"] = f"{disabled_by}.disableAllHooks"
        else:
            active.append(handler)
    if len(active) > 1:
        return "AMBIGUOUS"
    if active:
        return "INVALID" if active[0]["issues"] else "CONFIGURED"
    if disabled_by == "managed":
        return "DISABLED"
    if managed_only or not disabled_by:
        return "MISSING"
    return "USER_DISABLED" if disabled_by == "user" else "DISABLED"


def resolve(sources, version, setting_sources, inspect_handler):
    """Path or decoded JSON per layer. Omitted means unknown, {} means known empty."""
    unknown, problems, chain, handlers, origins = [], [], [], [], {}
    managed_only = False
    order = _DISABLE_ORDER.get(version, _GENERAL)
    for name in order:
        if name in FILE_SOURCES and name not in setting_sources:
            continue
        if name not in sources:
            unknown.append(name)
            continue
        config = sources[name]
        origin = {"source": name}
        origins[name] = origin
        if isinstance(config, Path):
            origin["file"] = str(config)
            try:
                config = json.loads(config.read_text(encoding="utf-8"))
            except (OSError, UnicodeError):
                problems.append({**origin, "error": "unreadable"})
                continue
            except json.JSONDecodeError:
                problems.append({**origin, "error": "invalid_json"})
                continue
        if not isinstance(config, dict):
            problems.append({**origin, "error": "expected_object"})
            continue
        if name == "managed":
            value = config.get("allowManagedHooksOnly", False)
            if isinstance(value, bool):
                managed_only = value
            else:
                problems.append({**origin, "key": "allowManagedHooksOnly", "error": "expected_bool"})
        if "disableAllHooks" in config:
            value = config["disableAllHooks"]
            field = {**origin, "key": "disableAllHooks"}
            if isinstance(value, bool):
                chain.append({**field, "value": value})
            else:
                problems.append({**field, "error": "expected_bool"})
        groups = _groups(config)
        if groups is None:
            problems.append({**origin, "key": "hooks.PreToolUse", "error": "invalid_groups"})
            continue
        for i, group in enumerate(groups):
            for j, handler in enumerate(group["hooks"]):
                if is_guard(handler):
                    handlers.append({**origin, "key": f"hooks.PreToolUse[{i}].hooks[{j}]",
                                     "issues": inspect_handler(group, handler)})

    # A user opt-out wins, but user false does not cancel a project opt-out.
    if (order == _USER_FIRST and len(chain) >= 2
            and chain[-2]["source"] == "user" and chain[-1]["source"] == "project"
            and not chain[-2]["value"] and chain[-1]["value"]):
        chain[-2], chain[-1] = chain[-1], chain[-2]

    # Unknown releases must not borrow a winner from the default display order.
    # Equal true values still affect attribution (user opt-out vs project).
    if (version not in _DISABLE_ORDER and len(chain) == 2
            and chain[0]["source"] == "project" and chain[1]["source"] == "user"
            and any(item["value"] for item in chain)):
        problems.append({"key": "disableAllHooks", "error": "unverified_precedence"})
    if handlers:
        if version is None or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
            problems.append({"key": "onFailure", "error": "unknown_version"})
        elif tuple(map(int, version.split("."))) < (2, 1, 295):
            problems.append({"key": "onFailure", "error": "unsupported_version"})

    status = "UNVERIFIED"
    if not unknown and not problems:
        disabled_by = chain[0]["source"] if chain and chain[0]["value"] else None
        status = _classify(handlers, managed_only, disabled_by)

    return {"status": status, "host_interception": "UNVERIFIED", "version": version,
            "unknown_sources": unknown, "problems": problems, "disable_chain": chain,
            "sources": origins, "managed_only": managed_only, "handlers": handlers}
