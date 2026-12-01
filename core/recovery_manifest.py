"""Read validated quarantine journal records and describe query coverage."""
from __future__ import annotations

import json
import os
import re
import stat


TXID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,254}\Z")
RECORD_TYPES = {"tx-start", "relocate", "relocate-intent", "relocate-failed", "snapshot", "restore", "purged"}


def _valid_record(record):
    """Validate external fields used by the existing transaction reducer."""
    if (not isinstance(record, dict) or not isinstance(record.get("txid"), str)
            or TXID.fullmatch(record["txid"]) is None
            or not isinstance(record.get("type"), str) or record["type"] not in RECORD_TYPES
            or (record.get("ts") is not None and not isinstance(record["ts"], str))):
        return False
    if record["type"] in ("relocate", "relocate-intent"):
        return all(isinstance(record.get(key), str) and os.path.isabs(record[key]) and "\0" not in record[key]
                   for key in ("origin_path", "trash_path"))
    if record["type"] == "snapshot":
        return record.get("sha") is None or isinstance(record["sha"], str)
    if record["type"] == "restore":
        return all(isinstance(record.get(key, []), list) for key in ("restored", "conflicts", "errors"))
    return True


def _is_link(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def read_records(path, *, limits=None):
    """Read the journal once, optionally with byte, line and per-line bounds."""
    max_bytes, max_lines, max_line_bytes = limits if limits is not None else (None, None, None)
    records = []
    coverage = {"complete": True, "lines_read": 0, "bytes_read": 0, "invalid_records": 0,
                "max_bytes": max_bytes, "max_lines": max_lines, "issues": []}
    try:
        before = os.lstat(path)
        if _is_link(before) or not stat.S_ISREG(before.st_mode):
            raise ValueError("manifest must be regular")
        flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                 | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
        descriptor = os.open(path, flags)
        with os.fdopen(descriptor, "rb") as source:
            opened = os.fstat(source.fileno())
            if not stat.S_ISREG(opened.st_mode):
                raise ValueError("manifest must be regular")
            if before.st_ino and opened.st_ino and (before.st_dev, before.st_ino) != (opened.st_dev, opened.st_ino):
                raise ValueError("manifest changed before read")
            while True:
                size = -1 if limits is None else min(max_bytes - coverage["bytes_read"], max_line_bytes) + 1
                raw = source.readline(size)
                if not raw:
                    break
                coverage["bytes_read"] += len(raw)
                if limits is not None and (coverage["bytes_read"] > max_bytes or len(raw) > max_line_bytes
                                           or coverage["lines_read"] >= max_lines):
                    coverage["issues"].append("MANIFEST_READ_LIMIT")
                    break
                coverage["lines_read"] += 1
                if not raw.strip():
                    continue
                if not raw.endswith(b"\n"):
                    coverage["issues"].append("MANIFEST_INCOMPLETE_LINE")
                    break
                try:
                    record = json.loads(raw)
                except (ValueError, RecursionError):
                    coverage["invalid_records"] += 1
                    continue
                if _valid_record(record):
                    records.append(record)
                else:
                    coverage["invalid_records"] += 1
    except FileNotFoundError:
        coverage["missing"] = True
    except (OSError, ValueError):
        coverage["issues"].append("MANIFEST_UNREADABLE")
    if coverage["invalid_records"]:
        coverage["issues"].append("MANIFEST_INVALID_RECORDS")
    coverage["complete"] = not coverage["issues"]
    return records, coverage
