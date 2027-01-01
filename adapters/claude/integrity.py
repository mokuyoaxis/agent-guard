#!/usr/bin/env -S python3 -ISB
"""Check local guard files before launching Claude Code (POSIX, opt-in)."""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GUARD_FILES = (
    "doctor.py", "package.json", "skills/delete-guard/scripts/check.py",
    "skills/delete-guard/scripts/_bootstrap.py", "adapters/claude/hook_bridge.sh",
    "adapters/claude/checked_hook.py", "adapters/claude/pre_tool_use.py",
    "adapters/claude/settings.py", "adapters/claude/checks.py",
    "adapters/claude/compatibility.json", "adapters/claude/integrity.py",
    "adapters/claude/delivery.py", "adapters/claude/mcp_review.py",
    "core/classifier.py", "core/policy.py", "core/redaction.py", "core/admission.py",
)


def core_modules():
    try:
        return {path for path in (ROOT / "core").iterdir() if path.suffix == ".py"}
    except (FileNotFoundError, NotADirectoryError):
        # Existing approved modules will each be observed as missing or unreadable.
        return set()


def inventory(configs):
    # Do not import code from the installation being checked.
    return {ROOT / name for name in GUARD_FILES} | core_modules() | set(configs)


def hash_stream(stream):
    value = hashlib.sha256()
    for chunk in iter(lambda: stream.read(65536), b""):
        value.update(chunk)
    return value


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encode(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()


def observe(path):
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode):
            return {"status": "not_regular"}
        with path.open("rb") as stream:
            return {"status": "file", "sha256": hash_stream(stream).hexdigest(),
                    "mode": stat.S_IMODE(info.st_mode)}
    except FileNotFoundError:
        return {"status": "missing"}
    except OSError:
        return {"status": "unreadable"}


def save_checkpoint(state, snapshot, journal_hash):
    value = {"observed": snapshot, "journal": journal_hash}
    with tempfile.NamedTemporaryFile(dir=state, delete=False) as stream:
        stream.write(encode(value))
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(stream.name, state / "checkpoint.json")


def create(state, configs):
    files = {digest(os.fsencode(path.absolute())): str(path.absolute()) for path in inventory(configs)}
    snapshot = {key: observe(Path(path)) for key, path in files.items()}
    if any(item["status"] != "file" for item in snapshot.values()):
        raise ValueError("baseline requires readable regular files")
    raw = encode({"version": 1, "installation": str(ROOT), "files": files, "snapshot": snapshot})
    state.mkdir(mode=0o700)
    for name, payload in (("baseline.json", raw), ("events.jsonl", b"")):
        fd = os.open(state / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
    save_checkpoint(state, snapshot, digest(b""))
    return digest(raw)


class EvidenceError(ValueError):
    """Fixed operator messages only. Never interpolate data from state files."""


def check(state, pin):
    directory = os.open(state, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if os.fstat(directory).st_mode & 0o077:
            raise EvidenceError("state directory must be private")
        fcntl.flock(directory, fcntl.LOCK_EX)
        fd = os.open("events.jsonl", os.O_RDWR | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK,
                     dir_fd=directory)
        with os.fdopen(fd, "a+b") as journal:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise EvidenceError("unsafe journal")
            journal.seek(0)
            previous = hash_stream(journal)
            checkpoint_file = state / "checkpoint.json"
            if not stat.S_ISREG(checkpoint_file.lstat().st_mode):
                raise EvidenceError("unsafe checkpoint")
            checkpoint = json.loads(checkpoint_file.read_bytes())
            if not isinstance(checkpoint, dict) or "observed" not in checkpoint:
                raise EvidenceError("invalid checkpoint")
            if previous.hexdigest() != checkpoint.get("journal"):
                raise EvidenceError("journal changed outside checkpoint")
            return compare(state, pin, checkpoint["observed"], journal, previous)
    finally:
        os.close(directory)


def valid_observation(item):
    if not isinstance(item, dict):
        return False
    if item.get("status") in ("missing", "unreadable", "not_regular"):
        return len(item) == 1
    return (set(item) == {"status", "mode", "sha256"} and item["status"] == "file"
            and type(item["mode"]) is int and 0 <= item["mode"] <= 0o7777
            and isinstance(item["sha256"], str) and re.fullmatch("[0-9a-f]{64}", item["sha256"]))


def verify_checkpoint(journal, pin, expected, last):
    """Rebuild the last observation from the approved snapshot and recorded deltas."""
    observed = expected.copy()
    missing = {"status": "missing"}
    journal.seek(0)
    for line in journal:
        event = json.loads(line)
        if not isinstance(event, dict) or not isinstance(event.get("changes"), list):
            raise EvidenceError("invalid journal event")
        if event.get("status") == "BASELINE_UNVERIFIED" and not event["changes"]:
            # An incorrect pin can trigger a warning but never advances the snapshot.
            continue
        if event.get("baseline") != pin:
            raise EvidenceError("journal belongs to another baseline")
        for change in event["changes"]:
            if not isinstance(change, dict) or not isinstance(change.get("file_id"), str):
                raise EvidenceError("invalid journal change")
            key = change["file_id"]
            after = change.get("after")
            if change.get("before") != observed.get(key, missing) or not valid_observation(after):
                raise EvidenceError("inconsistent journal change")
            if key not in expected and after == missing:
                observed.pop(key, None)
            else:
                observed[key] = after
    if observed != last:
        raise EvidenceError("checkpoint disagrees with recorded changes")


def compare(state, pin, last, journal, previous):
    baseline = state / "baseline.json"
    try:
        raw = baseline.read_bytes() if stat.S_ISREG(baseline.lstat().st_mode) else None
    except OSError:
        raw = None
    if raw is None or digest(raw) != pin:
        # Never follow a manifest whose independent digest does not match.
        status, current, changes = "BASELINE_UNVERIFIED", last, []
    else:
        manifest = json.loads(raw)
        if (not isinstance(manifest, dict) or manifest.get("version") != 1 or "installation" not in manifest
                or not isinstance(manifest.get("files"), dict) or not manifest["files"]
                or not isinstance(manifest.get("snapshot"), dict)
                or manifest["files"].keys() != manifest["snapshot"].keys()
                or not all(isinstance(path, str) and key == digest(os.fsencode(path))
                           for key, path in manifest["files"].items())):
            raise EvidenceError("invalid manifest")
        files = manifest["files"]
        expected = manifest["snapshot"]
        if (not isinstance(last, dict) or not files.keys() <= last.keys()
                or not all(re.fullmatch("[0-9a-f]{64}", k) and valid_observation(v) for k, v in last.items())):
            raise EvidenceError("invalid checkpoint snapshot")
        if manifest["installation"] != str(ROOT):
            raise EvidenceError("baseline belongs to another installation")
        verify_checkpoint(journal, pin, expected, last)
        current = {key: observe(Path(path)) for key, path in files.items()}
        # New modules have no approved entry. Keep their paths out of the log,
        # and ignore modules that disappear between directory scan and stat.
        for path in core_modules():
            key = digest(os.fsencode(path))
            if key not in current:
                observed = observe(path)
                if observed["status"] != "missing":
                    current[key] = observed
        status = "DRIFT" if current != expected else "CURRENT"
        missing = {"status": "missing"}
        changes = [{"file_id": key, "before": last.get(key, missing), "after": current.get(key, missing)}
                   for key in sorted(last.keys() | current.keys()) if current.get(key) != last.get(key)]
        if not changes:
            return status
    event = {"event_id": uuid.uuid4().hex, "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
             "status": status, "baseline": pin, "changes": changes}
    line = encode(event)
    journal.write(line)
    journal.flush()
    os.fsync(journal.fileno())
    previous.update(line)
    save_checkpoint(state, current, previous.hexdigest())
    return status


def send_evidence(args):
    # A drift warning must never cause execution of an unapproved sender.
    path = ROOT / "adapters/claude/delivery.py"
    baseline = args.state / "baseline.json"
    if not stat.S_ISREG(baseline.lstat().st_mode):
        return False
    raw = baseline.read_bytes()
    if digest(raw) != args.pin:
        return False
    key = digest(os.fsencode(path))
    approved = json.loads(raw)["snapshot"].get(key)
    if observe(path) != approved:
        return False
    command = [sys.executable, "-ISB", str(path), "send", "--state", str(args.state),
               "--to", args.deliver_to]
    if args.receiver:
        command.extend(["--receiver", args.receiver])
    result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            timeout=15, check=False)
    return result.returncode == 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    create_cmd = modes.add_parser("create", help="write a new baseline and print its SHA-256")
    manual = modes.add_parser("check", help="record changes and return nonzero on any warning")
    launch = modes.add_parser("launch", help="warn before starting Claude, even if hooks are off")
    for cmd in (create_cmd, manual, launch):
        cmd.add_argument("--state", required=True, type=Path, help="absolute private state directory")
    create_cmd.add_argument("--config", required=True, action="append", type=Path,
                            help="explicit configuration file (repeatable)")
    for cmd in (manual, launch):
        cmd.add_argument("--pin", required=True, help="independently approved baseline SHA-256")
        cmd.add_argument("--deliver-to", metavar="ALIAS:/ABSOLUTE/STORE",
                         help="queue and attempt SSH delivery before returning (15 second limit)")
        cmd.add_argument("--receiver", help="absolute remote evidence executable")
    launch.add_argument("--claude", required=True, type=Path, help="absolute Claude executable")
    launch.add_argument("arguments", nargs=argparse.REMAINDER, help="-- followed by Claude arguments")
    args = parser.parse_args(argv)
    if not args.state.is_absolute():
        parser.error("--state must be absolute")
    if args.mode == "create":
        try:
            print(create(args.state, args.config))
        except FileExistsError:
            parser.error("state already exists; use a new directory")
        except (OSError, ValueError) as exc:
            parser.error(f"cannot create baseline ({type(exc).__name__}); check files and directory permissions")
        return 0
    if args.mode == "launch" and not args.claude.is_absolute():
        parser.error("--claude must be absolute")
    if args.receiver and not args.deliver_to:
        parser.error("--receiver requires --deliver-to")
    if not re.fullmatch("[0-9a-f]{64}", args.pin):
        parser.error("--pin must be a SHA-256 digest")
    try:
        status = check(args.state, args.pin)
    except EvidenceError as exc:
        status = f"EVIDENCE_UNVERIFIED ({exc})"
    except (OSError, ValueError, RecursionError) as exc:
        # Untrusted state errors can contain filenames or data. Never echo them.
        status = f"EVIDENCE_UNVERIFIED ({type(exc).__name__})"
    if status != "CURRENT":
        print(f"[agent-guard] integrity warning: {status}", file=sys.stderr, flush=True)
    sent = True
    if args.deliver_to:
        try:
            sent = status in ("DRIFT", "CURRENT") and send_evidence(args)
        except (OSError, subprocess.TimeoutExpired):
            sent = False
        if not sent:
            print("[agent-guard] delivery unconfirmed; check local evidence", file=sys.stderr, flush=True)
    if args.mode == "check":
        return int(status != "CURRENT" or not sent)
    forwarded = args.arguments
    if forwarded[:1] == ["--"]:
        forwarded = forwarded[1:]
    try:
        os.execv(args.claude, [str(args.claude), *forwarded])
    except OSError as exc:
        print(f"[agent-guard] Claude launch failed (errno {exc.errno})", file=sys.stderr)
        return 126


if __name__ == "__main__":
    sys.exit(main())
