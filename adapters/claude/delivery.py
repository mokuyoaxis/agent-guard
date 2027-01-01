#!/usr/bin/env -S python3 -ISB
"""Deliver redacted Claude integrity events to an explicit SSH receiver."""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import shlex
import sqlite3
import stat
import subprocess
import sys
import time
from contextlib import closing, contextmanager
from pathlib import Path


def hex_id(value, size=64):
    return isinstance(value, str) and len(value) == size and re.fullmatch("[0-9a-f]+", value)


def observation(value):
    if not isinstance(value, dict):
        return False
    if value.get("status") in ("missing", "unreadable", "not_regular"):
        return len(value) == 1
    return (set(value) == {"status", "mode", "sha256"} and value["status"] == "file"
            and type(value["mode"]) is int and 0 <= value["mode"] <= 0o7777 and hex_id(value["sha256"]))


def encode(event):
    return json.dumps(event, sort_keys=True, separators=(",", ":")).encode()


def canonical(event):
    if not isinstance(event, dict) or set(event) != {"event_id", "ts", "baseline", "status", "changes"}:
        raise ValueError("unexpected event fields")
    if not (hex_id(event["event_id"], 32) and hex_id(event["baseline"])
            and isinstance(event["ts"], str)
            and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", event["ts"])
            and event["status"] in ("DRIFT", "CURRENT", "BASELINE_UNVERIFIED")
            and isinstance(event["changes"], list)
            and bool(event["changes"]) == (event["status"] != "BASELINE_UNVERIFIED")):
        raise ValueError("invalid event metadata")
    for item in event["changes"]:
        if not (isinstance(item, dict) and set(item) == {"file_id", "before", "after"}
                and hex_id(item["file_id"]) and observation(item["before"]) and observation(item["after"])):
            raise ValueError("invalid delta")
    return encode(event)


def digest(event):
    return hashlib.sha256(canonical(event)).hexdigest()


def receive(db, event):
    payload = canonical(event)
    checksum = hashlib.sha256(payload).hexdigest()
    with db:
        result = db.execute("INSERT INTO receipts VALUES(?,?,?,?) ON CONFLICT(id) DO NOTHING",
                            (event["event_id"], checksum, payload, time.time_ns()))
        if result.rowcount:
            return "STORED"
        row = db.execute("SELECT sha,body FROM receipts WHERE id=?", (event["event_id"],)).fetchone()
        return "DUPLICATE" if row == (checksum, payload) else "CONFLICT"


def lookup(db, key):
    row = db.execute("SELECT sha,body,received_ns FROM receipts WHERE id=?", (key,)).fetchone()
    if row is None:
        return {"status": "MISSING"}
    sha, body, received = row
    if not isinstance(body, (bytes, bytearray)) or hashlib.sha256(body).hexdigest() != sha:
        return {"status": "CORRUPT"}
    try:
        event = json.loads(body)
        actual_sha = digest(event)
    except (ValueError, TypeError, UnicodeError, RecursionError):
        return {"status": "CORRUPT"}
    if actual_sha != sha or event["event_id"] != key:
        return {"status": "CORRUPT"}
    return {"status": "FOUND", "event": event, "sha256": sha, "received_ns": received}


@contextmanager
def database(directory, name, mode):
    info = directory.lstat()
    if not directory.is_absolute() or not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o077:
        raise ValueError("private directory required")
    path = directory / name
    if mode == "rwc":
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & 0o077:
        raise ValueError("unsafe database")
    with closing(sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True)) as db:
        yield db


def receiver(directory, action, items):
    if not isinstance(items, list) or len(items) > 100:
        raise ValueError("invalid batch")
    if action == "init":
        directory.mkdir(mode=0o700)
    mode = {"init": "rwc", "send": "rw", "read": "ro"}[action]
    with database(directory, "receipts.sqlite3", mode) as db:
        if action == "init":
            with db:
                db.execute("CREATE TABLE receipts(id TEXT PRIMARY KEY,sha TEXT,body BLOB,received_ns INTEGER)")
                db.execute("CREATE INDEX idx_receipts_received_ns ON receipts(received_ns)")
            return "READY"
        if action == "send":
            return [receive(db, event) for event in items]
        if not all(hex_id(key, 32) for key in items):
            raise ValueError("invalid ID")
        return [lookup(db, key) for key in items]


def ssh_transport(target, executable):
    host, _, directory = target.partition(":")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", host) or not directory.startswith("/"):
        raise ValueError("expected SSH alias and absolute directory")
    if executable != "agent-guard-evidence" and not executable.startswith("/"):
        raise ValueError("absolute receiver required")
    command = ["ssh", "-T", "-oBatchMode=yes", "-oStrictHostKeyChecking=yes",
               "-oUpdateHostKeys=no", "-oForwardAgent=no", "-oClearAllForwardings=yes",
               "-oControlMaster=no", "-oControlPath=none", "-oConnectTimeout=5", host]

    def exchange(action, items):
        remote = shlex.join([executable, "receive", "--store", directory, action])
        result = subprocess.run([*command, remote], input=json.dumps(items).encode(),
                                capture_output=True, timeout=15, check=True)
        response = json.loads(result.stdout)
        if not isinstance(response, list) or len(response) != len(items):
            raise ValueError("incomplete reply")
        return response

    return exchange


def inspect_source(state, db, *, enqueue):
    """Check one journal snapshot. Only send may add rows to the queue."""
    directory = os.open(state, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX if enqueue else fcntl.LOCK_SH)
        journal = state / "events.jsonl"
        checkpoint = state / "checkpoint.json"
        if not enqueue:
            try:
                journal.lstat()
            except FileNotFoundError:
                return None
        for path in (journal, checkpoint):
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("unsafe source")
        expected = json.loads(checkpoint.read_bytes())
        checksum = hashlib.sha256()
        seen, unqueued = set(), []
        with db, journal.open("rb") as stream:
            for line in stream:
                checksum.update(line)
                event = json.loads(line)
                if canonical(event) + b"\n" != line:
                    raise ValueError("non-canonical source")
                key = event["event_id"]
                if key in seen:
                    raise ValueError("duplicate source ID")
                seen.add(key)
                sha = digest(event)
                if enqueue:
                    inserted = db.execute(
                        "INSERT INTO queue(id,body,sha) VALUES(?,?,?) ON CONFLICT(id) DO NOTHING",
                        (key, line, sha),
                    )
                    if not inserted.rowcount:
                        previous = db.execute("SELECT body,sha FROM queue WHERE id=?", (key,)).fetchone()
                        if previous != (line, sha):
                            raise ValueError("event ID conflict")
                else:
                    previous = db.execute("SELECT body,sha FROM queue WHERE id=?", (key,)).fetchone()
                    if previous is None:
                        unqueued.append(key)
                    elif previous != (line, sha):
                        raise ValueError("event ID conflict")
            if not isinstance(expected, dict) or checksum.hexdigest() != expected.get("journal"):
                raise ValueError("source mismatch")
        return unqueued
    finally:
        os.close(directory)


def transfer(db, exchange, verify=False):
    # Never trust a send acknowledgement alone. Compare a second, read-only response.
    where = "received_ns IS NOT NULL" if verify else "received_ns IS NULL"
    # Don't keep a read cursor open across SSH. Other checks may need to enqueue.
    last = 0
    limit, = db.execute("SELECT COALESCE(MAX(rowid),0) FROM queue").fetchone()
    confirmed, gaps = [], []
    while last < limit:
        batch = db.execute(f"SELECT id,body,received_ns,sha,rowid FROM queue WHERE {where} "
                           "AND rowid>? AND rowid<=? ORDER BY rowid LIMIT 100", (last, limit)).fetchall()
        if not batch:
            break
        last = batch[-1][-1]
        ids = [row[0] for row in batch]
        events = [json.loads(row[1]) for row in batch]
        for (key, body, _, sha, _), event in zip(batch, events):
            if canonical(event) + b"\n" != body or key != event["event_id"] or digest(event) != sha:
                raise ValueError("invalid queue entry")
        sent = None if verify else exchange("send", events)
        records = exchange("read", ids)
        if len(records) != len(ids) or (not verify and len(sent) != len(ids)):
            raise ValueError("incomplete response")
        with db:
            for i, (key, body, stamp, sha, _) in enumerate(batch):
                row = records[i]
                if (not isinstance(row, dict) or row.get("status") != "FOUND"
                        or row.get("sha256") != sha or not isinstance(row.get("event"), dict)
                        or encode(row["event"]) + b"\n" != body
                        or type(row.get("received_ns")) is not int or not 0 < row["received_ns"] < 2**63
                        or (verify and stamp != row["received_ns"])
                        or (not verify and sent[i] not in ("STORED", "DUPLICATE"))):
                    gaps.append(key)
                    continue
                if not verify:
                    db.execute("UPDATE queue SET received_ns=? WHERE id=? AND received_ns IS NULL",
                               (row["received_ns"], key))
                confirmed.append(key)
    return {"verified" if verify else "confirmed": confirmed, "gaps": gaps}


def deliver(state, target, exchange, mode):
    with database(state, "delivery.sqlite3", "rwc" if mode == "send" else "rw") as db:
        if mode == "send":
            with db:
                db.execute("CREATE TABLE IF NOT EXISTS destination(singleton INTEGER PRIMARY KEY, target TEXT)")
                db.execute("INSERT OR IGNORE INTO destination VALUES(1,?)", (target,))
                db.execute("CREATE TABLE IF NOT EXISTS queue(id TEXT PRIMARY KEY,body BLOB,received_ns INTEGER,sha TEXT)")
        if db.execute("SELECT target FROM destination WHERE singleton=1").fetchone() != (target,):
            raise ValueError("destination mismatch")
        if mode != "flush":
            unqueued = inspect_source(state, db, enqueue=mode == "send")
        try:
            report = transfer(db, exchange, mode == "verify")
        except (OSError, subprocess.SubprocessError, ValueError, RecursionError):
            report = {"error": "UNCONFIRMED"}
        if mode == "verify":
            report["source"] = "ISOLATED_OR_MISSING" if unqueued is None else "CHECKED"
            report["unqueued"] = unqueued
        report["pending"] = [key for key, in db.execute("SELECT id FROM queue WHERE received_ns IS NULL")]
        if not all(hex_id(key, 32) for key in report["pending"]):
            raise ValueError("invalid queue ID")
        return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    init = modes.add_parser("init", help="create a private receiver directory on this machine")
    server = modes.add_parser("receive", help="handle one request on the receiver")
    for cmd in (init, server):
        cmd.add_argument("--store", type=Path, required=True)
    server.add_argument("action", choices=("send", "read"))
    for mode, help_text in (("send", "queue local events and deliver pending records"),
                            ("flush", "retry the durable queue without the source journal"),
                            ("verify", "read back confirmed events and list gaps"),
                            ("read", "look up an event without any sender state")):
        cmd = modes.add_parser(mode, help=help_text)
        cmd.add_argument("--to", required=True, metavar="ALIAS:/ABSOLUTE/STORE")
        cmd.add_argument("--receiver", default="agent-guard-evidence", help="remote executable path")
        if mode == "read":
            cmd.add_argument("--event-id", required=True)
        else:
            cmd.add_argument("--state", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.mode in ("init", "receive"):
            if not args.store.is_absolute():
                parser.error("--store must be absolute")
            response = (receiver(args.store, "init", []) if args.mode == "init"
                        else receiver(args.store, args.action, json.load(sys.stdin)))
            print(json.dumps(response))
            return 0
        exchange = ssh_transport(args.to, args.receiver)
        if args.mode == "read":
            if not hex_id(args.event_id, 32):
                parser.error("invalid event ID")
            row, = exchange("read", [args.event_id])
            if not isinstance(row, dict) or row.get("status") != "FOUND":
                print(json.dumps({"error": "UNVERIFIED"}))
                return 1
            event = row.get("event")
            if digest(event) != row.get("sha256") or event["event_id"] != args.event_id:
                raise ValueError("bad receipt")
            print(json.dumps(event))
            return 0
        report = deliver(args.state, args.to, exchange, args.mode)
        print(json.dumps(report))
        return int(bool(report.get("error") or report.get("gaps") or report.get("unqueued") or report["pending"]))
    except (OSError, ValueError, RecursionError, sqlite3.Error, subprocess.SubprocessError) as exc:
        print(f"[agent-guard] evidence unavailable ({type(exc).__name__})", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
