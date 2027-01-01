"""Validate the Claude Bash adapter's complete output before exposing it to the host."""

import json
import subprocess
import sys
from pathlib import Path


def _unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate field")
    return obj


def valid_decision(raw: bytes) -> bool:
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    except (ValueError, RecursionError):
        return False
    if not isinstance(data, dict) or data.keys() != {"hookSpecificOutput"}:
        return False
    output = data["hookSpecificOutput"]
    if not isinstance(output, dict) or output.keys() != {
        "hookEventName", "permissionDecision", "permissionDecisionReason",
    }:
        return False
    reason = output["permissionDecisionReason"]
    return (output["hookEventName"] == "PreToolUse"
            and output["permissionDecision"] in ("ask", "allow", "deny")
            and isinstance(reason, str) and bool(reason.strip()))


def main() -> int:
    # Inherit stdin and stderr, keeping Python isolated from env/site-packages.
    # Even a valid-looking stdout must wait for exit status.
    script = Path(__file__).with_name("pre_tool_use.py")
    proc = subprocess.run([sys.executable, "-I", "-S", "-B", str(script)],
                          stdout=subprocess.PIPE, check=False)
    if proc.returncode:
        if proc.returncode != 2:
            print("[agent-guard] hook process failed; refusing tool call", file=sys.stderr)
        return 2
    if not proc.stdout:
        return 0
    if not valid_decision(proc.stdout):
        print("[agent-guard] invalid hook output; refusing tool call", file=sys.stderr)
        return 2
    sys.stdout.buffer.write(proc.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
