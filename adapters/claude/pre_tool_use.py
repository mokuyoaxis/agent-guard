#!/usr/bin/env python3
"""Claude Code PreToolUse hook - agent-guard adapter (Decision Protocol).

Reads the hook payload from stdin, runs the shared core (check.py), and
maps decisions onto Claude Code's native hook semantics:

    ALLOW, no compensations      -> exit 0, silent
    ALLOW, compensations applied -> exit 0 + permissionDecision "allow"
                                    (reason surfaces what was quarantined)
    ASK                          -> exit 0 + permissionDecision "ask"
                                    (ASK_ONCE: reason shown to the user)
    BLOCK                        -> exit 2; stderr is fed back to Claude so
                                    the model can self-correct
    guard failure                -> exit 2 (fail-closed)

Install - project .claude/settings.json:

{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Bash",
        "hooks": [
          {
            "type": "command",
            "onFailure": "block",
            "command": "/bin/sh /path/to/agent-guard/adapters/claude/hook_bridge.sh /absolute/path/to/python3"
          }
        ]
      }
    ]
  }
}

The shell bridge is for POSIX hosts. On Windows, use an absolute `python`
path (there is no `python3` alias in a stock install); this direct form does
not protect against interpreter startup failure. The adapter itself
spawns the guard with `sys.executable`, so the interpreter that runs the
hook is the interpreter that runs the guard.

Also copy skills/delete-guard into the project (or reference it) so the
model learns the discipline. Set AGENT_GUARD_DEBUG=1 to print the raw core
verdict JSON to stderr (used by conformance tests).
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(os.path.dirname(_HERE))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from core.classifier import matches_destructive_prefilter  # noqa: E402
from core.dialects import DIALECT_POSIX, resolve_dialect  # noqa: E402

# Payload keys checked (in order) for a dialect selector. Claude Code does
# not define a dialect field today, so this is an extension point: a host
# that grows one takes effect without an adapter change.
_DIALECT_PAYLOAD_KEYS = ("dialect", "shell_dialect", "shellDialect")

CHECK = os.path.join(_REPO_ROOT, "skills", "delete-guard",
                     "scripts", "check.py")


def emit(payload: dict) -> None:
    print(json.dumps(payload))


def allow_reason(code: str, compensations: list) -> str:
    return (f"[agent-guard] {code}: compensated automatically "
            f"({len(compensations)} relocation(s)); restorable via txid")


def _write_sentinel_receipt(payload: dict, command: str) -> None:
    """Record an opt-in live-probe observation without retaining command text.

    The doctor supplies both variables only for an explicit live sentinel.
    Receipt failure must not change the policy decision, and O_EXCL prevents
    an adapter call from overwriting any existing file.
    """
    path = os.environ.get("AGENT_GUARD_SENTINEL_RECEIPT")
    nonce = os.environ.get("AGENT_GUARD_SENTINEL_NONCE")
    if (not path or not nonce or len(nonce) > 64
            or not all(char.isalnum() or char in "-_" for char in nonce)):
        return
    cwd = payload.get("cwd")
    if not isinstance(cwd, str) or not cwd:
        return
    receipt = {
        "schema_version": 1,
        "nonce": nonce,
        "hook_event_name": payload.get("hook_event_name"),
        "tool_name": payload.get("tool_name"),
        "command_sha256": hashlib.sha256(command.encode("utf-8")).hexdigest(),
        "cwd_sha256": hashlib.sha256(
            os.path.realpath(cwd).encode("utf-8")).hexdigest(),
    }
    try:
        descriptor = os.open(
            path, os.O_WRONLY | os.O_CREAT | os.O_EXCL
            | getattr(os, "O_CLOEXEC", 0), 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as receipt_file:
            json.dump(receipt, receipt_file, ensure_ascii=True, separators=(",", ":"))
            receipt_file.write("\n")
    except (OSError, TypeError, ValueError):
        return


def main(ask_is_block: bool = False, strict_payload: bool = True) -> int:
    # Both native Bash hook entrypoints reject malformed event envelopes.
    # A valid non-Bash payload remains out of this adapter's scope.
    def malformed_payload() -> int:
        sys.stderr.write("[agent-guard] malformed hook payload (fail-closed)\n")
        return 2

    try:
        # A text stdin with surrogateescape can otherwise hide invalid bytes
        # inside a syntactically valid JSON string.
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        if strict_payload:
            return malformed_payload()
        return 0
    if strict_payload:
        if not isinstance(payload, dict):
            return malformed_payload()
        if payload.get("hook_event_name") != "PreToolUse":
            return malformed_payload()
        if (not isinstance(payload.get("tool_name"), str)
                or not payload["tool_name"]):
            return malformed_payload()
    if str(payload.get("tool_name", "")).lower() != "bash":
        return 0
    if strict_payload:
        if not isinstance(payload.get("tool_input"), dict):
            return malformed_payload()
        if (not isinstance(payload.get("cwd"), str)
                or not payload["cwd"].strip()):
            return malformed_payload()
    tool_input = payload.get("tool_input") or {}
    command = tool_input.get("command")
    if not isinstance(command, str) or not command:
        if strict_payload:
            return malformed_payload()
        return 0
    cwd = payload.get("cwd") or os.getcwd()
    if os.environ.get("AGENT_GUARD_EXFIL_BASH", "").lower() in {"1", "true", "yes"}:
        sys.dont_write_bytecode = True
        from core import exfil_audit, exfil_bash

        result = exfil_bash.assess(command, cwd)
        if "error" in result["audit"]:
            print(exfil_audit.WRITE_WARNING, file=sys.stderr)
        if result["exit"]:
            print(exfil_bash.refusal_message(result), file=sys.stderr)
            return 2
    _write_sentinel_receipt(payload, command)
    # Dialect resolution must happen BEFORE the prefilter: the POSIX regex
    # cannot see `ri build -r -fo`, so a Windows-native payload would be
    # skipped as harmless. Precedence: payload -> AGENT_GUARD_DIALECT ->
    # posix (the documented default). An unusable selector is NOT swallowed
    # here; it is handed to check.py, which BLOCKs with an explicit code.
    dialect_raw = None
    for key in _DIALECT_PAYLOAD_KEYS:
        candidate = payload.get(key)
        if isinstance(candidate, str) and candidate.strip():
            dialect_raw = candidate
            break
    resolution = resolve_dialect(
        dialect_raw if dialect_raw is not None
        else os.environ.get("AGENT_GUARD_DIALECT"),
        source="payload" if dialect_raw is not None
        else "env AGENT_GUARD_DIALECT")

    # The fast path screens on BOTH vocabularies. It is a cost filter only:
    # a `del`/`rd`/`erase` line must reach check.py even when the session
    # never configured a dialect (default posix), or it would execute with
    # no verdict and no audit record. Selecting the lexer by dialect stays
    # the core's job - deciding whether to look at all does not.
    if resolution.ok and not matches_destructive_prefilter(command):
        return 0  # fast path: regex cost only

    env = dict(os.environ)
    session_id = payload.get("session_id")
    if session_id:
        env["AGENT_GUARD_SESSION"] = str(session_id)
    # Forward the *requested* selector verbatim rather than the resolved
    # value: check.py owns the "is this usable?" verdict, so an unknown
    # dialect becomes BLOCK_DIALECT_UNKNOWN instead of a silent posix
    # fallback. The payload selector travels on argv; the environment
    # variable is inherited by the child as-is.
    # Isolate check.py from PYTHON* env vars and site-packages while keeping
    # its script directory on sys.path for the local `_bootstrap` import.
    argv = [sys.executable, "-E", "-s", "-S", "-B", CHECK, "--enforce", "--json"]
    if dialect_raw is not None:
        argv += ["--dialect", dialect_raw]
    elif resolution.ok:
        argv += ["--dialect", resolution.dialect]
    argv += ["--", command]

    try:
        proc = subprocess.run(
            argv, capture_output=True, text=True, timeout=90, cwd=cwd, env=env,
        )
    except Exception:
        sys.stderr.write(
            "[agent-guard] guard infrastructure error (fail-closed)\n")
        return 2

    try:
        verdict = json.loads(proc.stdout)
    except json.JSONDecodeError:
        verdict = None
    if not isinstance(verdict, dict) or not verdict.get("decision"):
        sys.stderr.write(
            "[agent-guard] unparseable guard output (fail-closed)\n")
        return 2

    if os.environ.get("AGENT_GUARD_DEBUG"):
        sys.stderr.write(json.dumps(verdict, ensure_ascii=False) + "\n")

    code = verdict.get("code", "")
    explanation = verdict.get("explanation", "")
    reasons = "; ".join(verdict.get("reasons") or [])
    decision = verdict["decision"]

    if decision == "ALLOW":
        compensations = verdict.get("compensations") or []
        if compensations:
            emit({"hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "allow",
                "permissionDecisionReason": allow_reason(code, compensations),
            }})
        return 0

    if decision == "ASK":
        if ask_is_block:
            # Kimi Code 0.42.0 ignores permissionDecision="ask" and treats
            # it as allow. Its adapter opts into this conservative mapping.
            sys.stderr.write(
                f"[agent-guard] BLOCKED [{code}] host cannot enforce ASK: "
                "split the destructive operation into a standalone command "
                "and retry; no approval was granted.\n")
            return 2
        # ASK_ONCE: Claude Code prompts the user; the reason is shown to
        # the human. Splitting the command avoids future prompts.
        emit({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "ask",
            "permissionDecisionReason": f"[agent-guard] {code}: {explanation}",
        }})
        return 0

    # BLOCK: exit 2 feeds stderr back to Claude - the model sees WHY and
    # the remediation, which is the teaching channel.
    message = (f"[agent-guard] BLOCKED [{code}] {explanation}"
               + (f" ({reasons})" if reasons else "")
               + " | Restate with explicit workspace-relative paths, or use "
                 "the safe-delete flow. Do NOT circumvent the guard.")
    sys.stderr.write(message + "\n")
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:  # never fail open on adapter bugs
        sys.stderr.write("[agent-guard] adapter error (fail-closed)\n")
        sys.exit(2)
