"""Offline Claude diagnostics. Read metadata and source text, never import audited code."""

from __future__ import annotations

import ast
import re
from email.parser import BytesHeaderParser
from pathlib import Path

ADVISORY = "GHSA-c2xp-w798-5c6j"
# Compare canonical release and pre-release forms only. Unknown formats stay unverified.
_VERSION = re.compile(r"([0-9]{1,6})\.([0-9]{1,6})(?:\.([0-9]{1,6}))?"
                      r"(?:(a|b|rc)([0-9]{1,6}))?(?:\.post[0-9]+)?(?:\+[a-z0-9.]+)?")
_LOWER = {"fastmcp": (2, 10, 0, 3, 0), "fastmcp-slim": (3, 3, 0, 1, 1)}


def _exposure(name, version):
    match = _VERSION.fullmatch(version)
    if not match:
        return "UNVERIFIED"
    major, minor, patch, stage, number = match.groups()
    key = (int(major), int(minor), int(patch or 0),
           ("a", "b", "rc", None).index(stage), int(number or 0))
    if (_LOWER[name] <= key < (3, 4, 17, 3, 0)
            or (4, 0, 0, 0, 1) <= key < (4, 2, 11, 3, 0)):
        return "AFFECTED"
    if name == "fastmcp" and key[0] == 2:
        return "UNPATCHED_LINE"
    return "OUTSIDE_RANGE"


def dependencies(directory: Path) -> dict:
    """Inspect one explicitly selected site-packages directory, not the process PATH."""
    findings, errors = [], []
    try:
        entries = sorted(directory.iterdir())
    except OSError:
        entries = []
        errors.append("unreadable_directory")
    for entry in entries:
        if not entry.name.endswith(".dist-info"):
            continue
        if not re.match(r"fastmcp(?:[-_.]+slim)?-[0-9]", entry.name, re.IGNORECASE):
            continue
        metadata = entry / "METADATA"
        try:
            with metadata.open("rb") as stream:
                headers = BytesHeaderParser().parse(stream)
        except OSError:
            errors.append("unreadable_metadata")
            continue
        name = re.sub(r"[-_.]+", "-", headers.get("Name", "").lower())
        version = headers.get("Version", "")
        if name not in _LOWER or not version:
            errors.append("invalid_metadata")
            continue
        status = _exposure(name, version)
        findings.append({"package": name, "version": version if status != "UNVERIFIED" else None,
                         "status": status})
    if errors or any(f["status"] == "UNVERIFIED" for f in findings):
        status = "UNVERIFIED"
    elif any(f["status"] != "OUTSIDE_RANGE" for f in findings):
        status = "WARN"
    else:
        status = "NO_MATCH"
    return {"directory": str(directory), "advisory": ADVISORY, "status": status,
            "findings": findings, "errors": errors}


# Installed entry points and DSH hook workers, excluding scenario drivers.
HOOK_FILES = (
    "claude/hook_bridge.sh", "claude/checked_hook.py", "claude/pre_tool_use.py",
    "claude/mcp_review.py",
    "kimi-code/hook_bridge.sh", "kimi-code/pre_tool_use.py", "kimi-code/stop_feedback.py",
    "git/hook.py", "dsh/lib/index.js", "dsh/lib/bash_result_guard.mjs",
    "dsh/lib/bash_worker.mjs", "dsh/lib/bash_worker.py",
    "dsh/lib/read_result_guard.js", "dsh/lib/read_result_guard.py",
)


def _python_hits(source):
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
        if name in ("eval", "exec"):
            yield node.lineno, "I-a" if any(isinstance(n, ast.Call) for n in node.args) else "I-d"
        for arg in node.keywords:
            if arg.arg == "shell" and isinstance(arg.value, ast.Constant) and arg.value.value is True:
                yield arg.lineno, "I-d"


def _script_hits(source, shell):
    for line, text in enumerate(source.splitlines(), 1):
        if text.lstrip().startswith(("#", "//")):
            continue
        if shell:
            if re.search(r"""\b(?:python3?\s+-c|node\s+-e)\s+"[^"]*[$\x60]""", text):
                yield line, "I-b"
            if re.search(r"(?:^|[;&|]\s*|\s)eval\s", text):
                yield line, "I-a"
        else:
            if re.search(r"\bexecSync\s*\(", text):
                yield line, "I-c"
            if re.search(r"\beval\s*\(", text):
                yield line, "I-a"
            if re.search(r"\bshell\s*:\s*true\b", text):
                yield line, "I-d"


def hook_audit(adapters: Path) -> dict:
    """List review sites, without quoting source lines in diagnostics."""
    findings, errors = [], []
    for relative in HOOK_FILES:
        path = adapters / relative
        try:
            source = path.read_text(encoding="utf-8")
            hits = (_python_hits(source) if path.suffix == ".py"
                    else _script_hits(source, path.suffix == ".sh"))
            for line, rule in hits:
                findings.append({"file": relative, "line": line, "rule": rule})
        except (OSError, UnicodeError, SyntaxError):
            errors.append(relative)
    return {"files": list(HOOK_FILES), "findings": findings, "errors": errors,
            "status": "UNVERIFIED" if errors else "REVIEW" if findings else "NO_MATCH"}
