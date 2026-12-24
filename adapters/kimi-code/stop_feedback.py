#!/usr/bin/env python3
"""Optional POSIX Kimi Stop hook: report this session's recovery records once.

Reads existing guard audit metadata; never authorizes or executes a command.
Exit 2 asks Kimi for one additional answer after its initial response. The
cursor records emission, not acknowledgement by the model or the user.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import shlex
import stat
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import AUDIT_NAME, MANIFEST_NAME, TRASH_DIRNAME, audit, classifier  # noqa: E402
from core.messages import QUARANTINE_NOTICE  # noqa: E402

_TXID = re.compile(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{8}\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
TAIL_WINDOW = 4096
_LEGACY_KEYS = frozenset({"device", "inode", "offset"})
_V2_KEYS = frozenset({"device", "inode", "offset", "tail_bytes", "tail_sha256"})
_PAUSED_KEYS = frozenset({"reason", "scope", "observed_device", "observed_offset"})
_PAUSE_REASONS = frozenset({"legacy_device_drift", "tail_mismatch"})


def incomplete_compensations(trash, check_ids):
    """Failed audit records omit compensations; correlate existing journal IDs.

    Read only transaction headers and count journal events. Exact target paths,
    commands and failure reasons never enter the feedback projection.
    """
    if not check_ids:
        return {}
    try:
        manifest = (trash / MANIFEST_NAME).open("rb")
    except FileNotFoundError:
        return {}
    records = {}
    with manifest:
        for line in manifest:
            if not line.endswith(b"\n"):
                break
            try:
                row = json.loads(line)
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue
            if not isinstance(row, dict):
                continue
            txid = row.get("txid")
            if not isinstance(txid, str) or not _TXID.fullmatch(txid):
                continue
            meta = row.get("meta")
            check_id = meta.get("check_id") if isinstance(meta, dict) else None
            related = isinstance(check_id, str) and check_id in check_ids
            if row.get("type") == "tx-start" and related and row.get("strategy") == "relocate":
                records[txid] = {"txid": txid, "strategy": "relocate", "status": "incomplete", "moved": 0}
            elif row.get("type") == "snapshot" and related:
                records[txid] = {"txid": txid, "strategy": "snapshot", "status": "incomplete"}
            elif txid in records:
                if row.get("type") == "relocate":
                    records[txid]["moved"] += 1
    return records


def recovery_message(records):
    """Only projected IDs/counts/statuses, never commands or target paths."""
    lines = ["[agent-guard] Recovery records for this session:"]
    has_files = False
    has_snapshot = False
    incomplete = False
    restore = [sys.executable, str(ROOT / "skills/delete-guard/scripts/restore.py")]
    gc = [sys.executable, str(ROOT / "skills/delete-guard/scripts/gc.py")]
    for item in records:
        snapshot = item["strategy"] == "snapshot"
        incomplete |= item.get("status") != "complete"
        label = "Git snapshot" if snapshot else "File relocation"
        line = f"- {label}: txid={item['txid']}; status={item.get('status', 'unknown')}"
        if not snapshot:
            line += f"; moved={item.get('moved', 0)}; skipped={item.get('skipped', 'not recorded')}"
            has_files |= item.get("moved", 0) > 0
        has_snapshot |= snapshot
        lines.append(line)
        lines.append("  Restore after checking its current state: " +
                     shlex.join(restore + [item["txid"]]))
        if not snapshot and item.get("moved", 0) > 0:
            lines.append("  GC permanent purge after preview: " +
                         shlex.join(gc + ["--execute", "--txid", item["txid"]]))
    lines += [
        "Recorded before Bash, not confirmation that Bash ran.",
        "Inspect current recovery state: " + shlex.join(restore + ["list", "--json"]),
    ]
    if incomplete:
        lines.append("Incomplete or failed records do not guarantee a recoverable copy.")
    if has_files:
        lines += [
            QUARANTINE_NOTICE,
            "Restoring files moves them back; it does not free total disk space.",
            "Already restored or purged records may no longer have a copy in quarantine.",
            "GC preview: " + shlex.join(gc),
        ]
    if has_snapshot:
        lines.append("GC does not remove Git stash snapshots.")
    lines += [
        "Use the same working directory and AGENT_GUARD_WORKSPACE / AGENT_GUARD_TRASH settings.",
        "Supplement or correct the previous answer in at most three short bullets: "
        "recovery result and txid, disk space, and the commands. "
        "Copy commands verbatim on separate lines; do not abbreviate paths or replace txids. "
        "Do not repeat the destructive command or restore/purge data for this feedback.",
    ]
    return "\n".join(lines)


def paused_feedback_message(reason, cursor_id, *, new_activity=False):
    """Actionable pause notice when audit continuity cannot be verified."""
    restore = [sys.executable, str(ROOT / "skills/delete-guard/scripts/restore.py")]
    resync = [sys.executable, str(ROOT / "adapters/kimi-code/stop_feedback.py"),
              "--resync-cursor", cursor_id]
    if reason == "legacy_device_drift":
        headline = (
            "[agent-guard] Recovery feedback paused: audit device changed on a legacy "
            "cursor without a tail digest, so prior log continuity cannot be verified."
        )
    else:
        headline = (
            "[agent-guard] Recovery feedback paused: audit content before the saved "
            "cursor offset does not match the recorded tail digest."
        )
    lines = [headline]
    if new_activity:
        lines.append("New recovery activity for this session was recorded while feedback is paused.")
    lines += [
        "Inspect current recovery state: " + shlex.join(restore + ["list", "--json"]),
        "This pause does not mean no files were preserved, and it does not replay earlier records.",
        "Further idle turns stay quiet until new session recovery activity appears or you resync.",
        "To resume after verifying recovery state, start a new session or run from the original "
        "workspace with the same AGENT_GUARD_WORKSPACE / AGENT_GUARD_TRASH / KIMI_CODE_HOME:",
        "  Resync cursor to current audit end: " + shlex.join(resync),
        "Tell the user this notice and the commands verbatim in at most three short bullets. "
        "Do not run restore, purge, or --resync-cursor automatically for this feedback.",
    ]
    return "\n".join(lines)


def _is_nonneg_int(value):
    return type(value) is int and value >= 0


def _resolve_locations(cwd):
    workspace = classifier.discover_workspace(cwd)
    trash = Path(os.environ.get("AGENT_GUARD_TRASH", str(Path(workspace) / TRASH_DIRNAME)))
    if not trash.is_absolute():
        trash = Path(cwd) / trash
    home = Path(os.environ.get("KIMI_CODE_HOME", str(Path.home() / ".kimi-code")))
    real_workspace = os.path.realpath(workspace)
    resolved_trash = str(trash.resolve())
    scope_payload = json.dumps([real_workspace, resolved_trash])
    scope_hash = hashlib.sha256(scope_payload.encode("utf-8")).hexdigest()
    return real_workspace, resolved_trash, trash, trash / AUDIT_NAME, home / "agent-guard-feedback", scope_hash


def _read_tail_digest(source, offset):
    """Digest up to TAIL_WINDOW bytes ending at offset; (0, None) when offset == 0.

    Verifies only the bounded tail ending at offset, not earlier log bytes when
    offset exceeds TAIL_WINDOW.
    """
    if offset == 0:
        return 0, None
    tail_bytes = min(offset, TAIL_WINDOW)
    source.seek(offset - tail_bytes)
    chunk = source.read(tail_bytes)
    if len(chunk) != tail_bytes:
        raise ValueError("audit log changed while reading tail digest")
    return tail_bytes, hashlib.sha256(chunk).hexdigest()


def _is_record_boundary(source, offset):
    """Return True iff offset is 0 or immediately follows a newline byte."""
    if offset == 0:
        return True
    source.seek(offset - 1)
    return source.read(1) == b"\n"


def _last_line_boundary(source, limit):
    """Return the byte offset after the last newline within [0, limit), or 0."""
    if limit <= 0:
        return 0
    pos = limit
    while pos > 0:
        read_start = max(0, pos - TAIL_WINDOW)
        source.seek(read_start)
        chunk = source.read(pos - read_start)
        if len(chunk) != pos - read_start:
            raise ValueError("audit log changed while locating complete record end")
        newline = chunk.rfind(b"\n")
        if newline != -1:
            return read_start + newline + 1
        pos = read_start
    return 0


def _cursor_state(info, offset, tail_bytes, tail_sha256):
    return {
        "device": info.st_dev,
        "inode": info.st_ino,
        "offset": offset,
        "tail_bytes": tail_bytes,
        "tail_sha256": tail_sha256,
    }


def _validate_cursor(saved, scope_hash):
    """Validate legacy (v1), tail-anchored (v2), or paused cursor metadata."""
    if not isinstance(saved, dict):
        raise ValueError("feedback cursor must be a JSON object")
    has_paused = "paused" in saved
    paused = saved.get("paused")
    base_keys = set(saved) - ({"paused"} if has_paused else set())
    if base_keys == _LEGACY_KEYS:
        version = 1
    elif base_keys == _V2_KEYS:
        version = 2
    else:
        raise ValueError("feedback cursor does not match the append-only audit")
    if any(not _is_nonneg_int(saved[key]) for key in ("device", "inode", "offset")):
        raise ValueError("feedback cursor does not match the append-only audit")
    offset = saved["offset"]
    if version == 2:
        tail_bytes = saved["tail_bytes"]
        tail_sha256 = saved["tail_sha256"]
        if not _is_nonneg_int(tail_bytes):
            raise ValueError("feedback cursor does not match the append-only audit")
        if offset == 0:
            if tail_bytes != 0 or tail_sha256 is not None:
                raise ValueError("feedback cursor does not match the append-only audit")
        elif (tail_bytes != min(offset, TAIL_WINDOW)
              or not isinstance(tail_sha256, str)
              or not _SHA256.fullmatch(tail_sha256)):
            raise ValueError("feedback cursor does not match the append-only audit")
    if has_paused:
        if not isinstance(paused, dict) or set(paused) != _PAUSED_KEYS:
            raise ValueError("feedback cursor pause metadata is invalid")
        reason = paused["reason"]
        if not isinstance(reason, str) or reason not in _PAUSE_REASONS:
            raise ValueError("feedback cursor pause reason is invalid")
        if (not isinstance(paused["scope"], str)
                or not _SHA256.fullmatch(paused["scope"])
                or not hmac.compare_digest(paused["scope"], scope_hash)):
            raise ValueError("feedback cursor scope does not match workspace")
        if (not _is_nonneg_int(paused["observed_device"])
                or not _is_nonneg_int(paused["observed_offset"])
                or offset == 0):
            raise ValueError("feedback cursor pause position is invalid")
        if reason == "legacy_device_drift" and version != 1:
            raise ValueError("legacy device drift pause requires a legacy cursor")
        if reason == "tail_mismatch" and version != 2:
            raise ValueError("tail mismatch pause requires a tail-anchored cursor")
    return version, paused


def _scan_audit(source, offset, session_key):
    """Consume complete newline-terminated audit lines for session_key from offset."""
    source.seek(offset)
    records = {}
    failed_checks = set()
    while True:
        line = source.readline()
        if not line or not line.endswith(b"\n"):
            break  # An incomplete append must be read again next time.
        offset = source.tell()
        try:
            raw = json.loads(line)
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue  # Same malformed-line rule as the shared audit reader.
        if not isinstance(raw, dict):
            continue
        record = audit.project(raw)
        if (record.get("session") != session_key
                or record.get("event") not in {"enforce-proceed", "enforce-error", "enforce-block"}):
            continue
        if (not record.get("compensations") and record.get("check_id")
                and record.get("event") in {"enforce-error", "enforce-block"}):
            failed_checks.add(record["check_id"])
        for item in record.get("compensations", []):
            txid = item.get("txid", "")
            if not _TXID.fullmatch(txid):
                continue
            strategy = item.get("strategy")
            if (strategy == "snapshot" and (item.get("sha") or item.get("status") != "complete")
                    or strategy in {"relocate", "clean-enumerate"}
                    and (item.get("moved", 0) > 0 or item.get("status") != "complete")):
                records[txid] = item
    return offset, records, failed_checks


def save_cursor(path, state):
    """Replace the checkpoint atomically while its separate lock stays held."""
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     prefix=path.stem + ".", suffix=".tmp", delete=False) as temporary:
        temporary_path = Path(temporary.name)
        try:
            json.dump(state, temporary)
            temporary.flush()
            os.fsync(temporary.fileno())
            os.replace(temporary_path, path)
        finally:
            temporary_path.unlink(missing_ok=True)


def pending_feedback(cwd, session):
    """Consume complete audit lines under a per-workspace/session cursor lock."""
    real_workspace, resolved_trash, trash, audit_path, cursors, scope_hash = _resolve_locations(cwd)
    try:
        source = audit_path.open("rb")
    except FileNotFoundError:
        return None

    session_key = audit.correlation_id(session)
    identity = json.dumps([real_workspace, resolved_trash, session_key])
    cursor_id = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    name = cursor_id + ".json"
    with source:
        # This optional integration is POSIX-only, matching its shell bridge.
        import fcntl

        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            raise ValueError("audit log is not a regular file")
        if cursors.is_symlink():
            raise ValueError("feedback cursor directory is a symlink")
        cursors.mkdir(mode=0o700, parents=True, exist_ok=True)
        flags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(cursors / (name + ".lock"), flags | os.O_CREAT, 0o600)
        with os.fdopen(descriptor, "r+", encoding="utf-8") as lock:
            if not stat.S_ISREG(os.fstat(lock.fileno()).st_mode):
                raise ValueError("feedback lock is not a regular file")
            fcntl.flock(lock, fcntl.LOCK_EX)
            info = os.fstat(source.fileno())
            saved = None
            try:
                descriptor = os.open(cursors / name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            except FileNotFoundError:
                offset = 0
            else:
                with os.fdopen(descriptor, "r", encoding="utf-8") as cursor:
                    if not stat.S_ISREG(os.fstat(cursor.fileno()).st_mode):
                        raise ValueError("feedback cursor is not a regular file")
                    saved = json.load(cursor)
                version, paused = _validate_cursor(saved, scope_hash)
                if saved["inode"] != info.st_ino or saved["offset"] > info.st_size:
                    raise ValueError("feedback cursor does not match the append-only audit")
                if paused is not None:
                    if paused["observed_offset"] > info.st_size:
                        raise ValueError("audit log was truncated while feedback was paused")
                    if not _is_record_boundary(source, paused["observed_offset"]):
                        raise ValueError("paused cursor offset is not at a complete record boundary")
                    new_obs, records, failed_checks = _scan_audit(
                        source, paused["observed_offset"], session_key)
                    for txid, item in incomplete_compensations(trash, failed_checks).items():
                        records.setdefault(txid, item)
                    if new_obs != paused["observed_offset"] or paused["observed_device"] != info.st_dev:
                        updated = dict(saved)
                        updated["paused"] = {
                            **paused,
                            "observed_device": info.st_dev,
                            "observed_offset": new_obs,
                        }
                        save_cursor(cursors / name, updated)
                    if records:
                        return paused_feedback_message(
                            paused["reason"], cursor_id, new_activity=True)
                    return None
                offset = saved["offset"]
                if version == 1:
                    # Legacy cursors store only (device, inode, offset). On the same
                    # device, or at offset 0 (no consumed bytes), require a complete
                    # record boundary and upgrade to v2 after scanning. On device drift
                    # with offset > 0, never backfill a digest from unverified bytes:
                    # pause once and align observed_offset to a complete record boundary.
                    if saved["device"] != info.st_dev and offset > 0:
                        scan_start = _last_line_boundary(source, offset)
                        observed_offset, post_records, post_failed = _scan_audit(
                            source, scan_start, session_key)
                        for txid, item in incomplete_compensations(trash, post_failed).items():
                            post_records.setdefault(txid, item)
                        paused_state = {
                            "device": saved["device"],
                            "inode": saved["inode"],
                            "offset": offset,
                            "paused": {
                                "reason": "legacy_device_drift",
                                "scope": scope_hash,
                                "observed_device": info.st_dev,
                                "observed_offset": observed_offset,
                            },
                        }
                        save_cursor(cursors / name, paused_state)
                        return paused_feedback_message(
                            "legacy_device_drift", cursor_id, new_activity=bool(post_records))
                    if not _is_record_boundary(source, offset):
                        raise ValueError("feedback cursor offset is not at a complete record boundary")
                elif offset > 0:
                    # Device numbers can change across remounts (Android/PRoot). When
                    # inode and offset hold, verify the bounded tail digest ending at
                    # offset before advancing or syncing st_dev. This confirms only the
                    # trailing TAIL_WINDOW bytes, not earlier history beyond the window.
                    actual_bytes, actual_digest = _read_tail_digest(source, offset)
                    if (actual_bytes != saved["tail_bytes"]
                            or not hmac.compare_digest(actual_digest, saved["tail_sha256"])):
                        scan_start = _last_line_boundary(source, offset)
                        observed_offset, post_records, post_failed = _scan_audit(
                            source, scan_start, session_key)
                        for txid, item in incomplete_compensations(trash, post_failed).items():
                            post_records.setdefault(txid, item)
                        paused_state = {
                            "device": saved["device"],
                            "inode": saved["inode"],
                            "offset": offset,
                            "tail_bytes": saved["tail_bytes"],
                            "tail_sha256": saved["tail_sha256"],
                            "paused": {
                                "reason": "tail_mismatch",
                                "scope": scope_hash,
                                "observed_device": info.st_dev,
                                "observed_offset": observed_offset,
                            },
                        }
                        save_cursor(cursors / name, paused_state)
                        return paused_feedback_message(
                            "tail_mismatch", cursor_id, new_activity=bool(post_records))
                    if not _is_record_boundary(source, offset):
                        raise ValueError("feedback cursor offset is not at a complete record boundary")

            new_offset, records, failed_checks = _scan_audit(source, offset, session_key)
            for txid, item in incomplete_compensations(trash, failed_checks).items():
                records.setdefault(txid, item)
            message = recovery_message(records.values()) if records else None
            tail_bytes, tail_sha256 = _read_tail_digest(source, new_offset)
            new_state = _cursor_state(info, new_offset, tail_bytes, tail_sha256)
            if saved is None or new_state != saved:
                save_cursor(cursors / name, new_state)
            return message


def resync_cursor(cwd, cursor_id):
    """Manually re-anchor a paused cursor to the current complete end of audit.jsonl."""
    if not isinstance(cursor_id, str) or not _SHA256.fullmatch(cursor_id):
        raise ValueError("cursor id must be a 64-character lowercase hex digest")
    _, _, _, audit_path, cursors, scope_hash = _resolve_locations(cwd)
    source = audit_path.open("rb")
    name = cursor_id + ".json"
    with source:
        import fcntl

        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            raise ValueError("audit log is not a regular file")
        if cursors.is_symlink() or not cursors.is_dir():
            raise FileNotFoundError("feedback cursor directory does not exist")
        if not stat.S_ISREG(os.lstat(cursors / name).st_mode):
            raise ValueError("feedback cursor is not a regular file")
        flags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(cursors / (name + ".lock"), flags | os.O_CREAT, 0o600)
        with os.fdopen(descriptor, "r+", encoding="utf-8") as lock:
            if not stat.S_ISREG(os.fstat(lock.fileno()).st_mode):
                raise ValueError("feedback lock is not a regular file")
            fcntl.flock(lock, fcntl.LOCK_EX)
            info = os.fstat(source.fileno())
            descriptor = os.open(cursors / name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            with os.fdopen(descriptor, "r", encoding="utf-8") as cursor:
                if not stat.S_ISREG(os.fstat(cursor.fileno()).st_mode):
                    raise ValueError("feedback cursor is not a regular file")
                saved = json.load(cursor)
            _, paused = _validate_cursor(saved, scope_hash)
            if paused is None:
                raise ValueError("feedback cursor is not paused")
            if saved["inode"] != info.st_ino:
                raise ValueError("feedback cursor inode does not match current audit")
            if saved["offset"] > info.st_size or paused["observed_offset"] > info.st_size:
                raise ValueError("audit log was truncated; inspect restore.py list and start a new session")
            new_offset = _last_line_boundary(source, source.seek(0, os.SEEK_END))
            tail_bytes, tail_sha256 = _read_tail_digest(source, new_offset)
            save_cursor(cursors / name, _cursor_state(info, new_offset, tail_bytes, tail_sha256))
            return new_offset


def main(argv=None):
    args = sys.argv[1:] if argv is None else list(argv)
    if args:
        if len(args) == 2 and args[0] == "--resync-cursor":
            offset = resync_cursor(os.getcwd(), args[1])
            sys.stdout.write(
                f"[agent-guard] Resynced feedback cursor to audit offset {offset}. "
                "Recovery data and audit logs were not modified.\n"
            )
            return 0
        sys.stderr.write(
            "[agent-guard] Invalid stop_feedback.py arguments; "
            "hook mode takes no arguments, manual resync takes --resync-cursor <64-hex-id>.\n"
        )
        return 2
    payload = json.load(sys.stdin)
    if (not isinstance(payload, dict) or payload.get("hook_event_name") != "Stop"
            or not isinstance(payload.get("cwd"), str) or not payload["cwd"].strip()
            or not isinstance(payload.get("session_id"), str) or not payload["session_id"].strip()
            or type(payload.get("stop_hook_active")) is not bool):
        raise ValueError("invalid Stop hook payload")
    if payload["stop_hook_active"]:
        return 0
    message = pending_feedback(payload["cwd"], payload["session_id"])
    if message:
        sys.stderr.write(message + "\n")
        return 2
    return 0


if __name__ == "__main__":
    is_resync = len(sys.argv) >= 2 and sys.argv[1] == "--resync-cursor"
    try:
        sys.exit(main())
    except (OSError, ValueError, ImportError) as error:
        if is_resync:
            detail = str(error) if type(error) is ValueError else type(error).__name__
            sys.stderr.write(
                f"[agent-guard] Cursor resync failed ({detail}). "
                "Inspect restore.py list from the original workspace; "
                "recovery data and audit logs were not modified.\n"
            )
            sys.exit(1)
        sys.stderr.write(
            f"[agent-guard] Recovery feedback unavailable ({type(error).__name__}). "
            "Inspect restore.py list from the original workspace; "
            "this does not mean no files were preserved.\n")
        sys.exit(2)
