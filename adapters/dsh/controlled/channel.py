"""Single-task host exchange. The command and environment come from the launcher."""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
import signal
import socket
import subprocess


@dataclass(frozen=True)
class Outcome:
    exit_code: int
    code: str
    may_have_run: bool
    answer: str | None = None


def _result(payload: bytes, status: int, key: str) -> Outcome:
    if status == -signal.SIGINT or status == 130:
        return Outcome(130, "INTERRUPTED", True)
    unknown = Outcome(1, "RESULT_UNCONFIRMED", True)
    if not payload.endswith(b"\n") or payload.count(b"\n") != 1:
        return unknown
    try:
        frame = json.loads(payload.decode("utf-8"))
    except (ValueError, RecursionError):
        return unknown
    if not isinstance(frame, list) or len(frame) != 2 or not isinstance(frame[1], str):
        return unknown
    kind, value = frame
    if kind == "error" and value in ("ROUTE_REFUSED", "REDIRECT_REFUSED", "TRANSPORT_INACTIVE",
                                     "TRANSPORT_FAILED", "RUNTIME_FAILED"):
        return Outcome(1, value, True)
    if status != 0 or kind != "answer" or key in value:
        return unknown
    return Outcome(0, "OK", True, value)


def credential_error(key: str):
    if not key:
        return "CREDENTIAL_MISSING"
    if not key.isascii() or not key.isprintable() or key.strip() != key:
        return "CREDENTIAL_INVALID"
    return None


def exchange(command, *, cwd, env, key: str, before_submit=None) -> Outcome:
    """Append the control fd to a trusted command. Never resubmit on failure."""
    error = credential_error(key)
    if error:
        return Outcome(78, error, False)

    authorized = False
    parent, child = socket.socketpair()
    try:
        with parent, child, parent.makefile("rb") as reply:
            process = subprocess.Popen(
                [*command, str(child.fileno())], cwd=cwd, env=env,
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                pass_fds=(child.fileno(),), start_new_session=True, umask=0o077,
            )
            child.close()
            try:
                parent.settimeout(30)
                if reply.readline(16) != b"BOUND\n":
                    return Outcome(78, "BINDING_REFUSED", False)
                with process.stdin:
                    process.stdin.write(key.encode("ascii"))
                if reply.readline(16) != b"READY\n":
                    return Outcome(78, "BINDING_REFUSED", False)
                if before_submit:
                    before_submit()
                # An interrupt during send cannot prove that the host saw no ack.
                parent.settimeout(None)
                authorized = True
                parent.sendall(b"\x01")
                payload = reply.read()
                return _result(payload, process.wait(), key)
            finally:
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
                process.stdin.close()
    except KeyboardInterrupt:
        return Outcome(130, "INTERRUPTED", authorized)
    except OSError as error:
        # Once sending starts even a cleanup failure cannot rule out execution.
        if authorized:
            return Outcome(1, "RESULT_UNCONFIRMED", True)
        if isinstance(error, socket.timeout):
            return Outcome(78, "BINDING_TIMEOUT", False)
        if isinstance(error, ConnectionError):
            return Outcome(78, "BINDING_REFUSED", False)
        raise
