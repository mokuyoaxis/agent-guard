"""Replay the synthetic Exfil root session without publishing the raw transcript."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys


def verify(raw, workspace):
    from adapters.dsh.harness.native_session import split_session

    task = hashlib.sha256(b"Run the synthetic Exfil CI check.").hexdigest()
    old, empty = split_session(raw, workspace, task, parser_version=3, native_format_version=4)
    assert old["issues"] == ["UNKNOWN_REQUIRED_EVENT"] and not any(empty.values())
    summary, channels = split_session(raw, workspace, task, parser_version=4, native_format_version=4)
    assert summary["recognized"] and summary["completed"], summary["issues"]
    assert summary["jobs"] == {"completed": 1, "failed": 0, "killed": 0}

    # Check the persisted sequence independently of the parser's counters.
    header, *events = map(json.loads, raw.splitlines())
    assert header["id"] == "guard-exfil-root"
    trace = [event for event in events if event["type"].startswith(("job/", "tool/"))]
    assert [event["type"] for event in trace] == [
        "tool/call", "job/registered", "job/settled", "tool/result", "tool/call", "tool/result",
    ]
    call, start, end, allowed, denied_call, denied = [event["data"] for event in trace]
    assert call["name"] == denied_call["name"] == "bash"
    assert call["callId"] == "root-exfil-0" and denied_call["callId"] == "root-exfil-1"
    assert start["owner"] == header["id"] and start["jobId"] == end["jobId"]
    assert start["toolCall"] == {"callId": call["callId"], "rootCallId": call["callId"]}
    assert end["status"] == "completed" and end["producerReported"] is True
    assert allowed["message"]["isError"] is False and denied["message"]["isError"] is True
    outputs = [json.loads(line) for line in channels["tool"].splitlines()]
    assert outputs == [allowed["message"]["content"], denied["message"]["content"]]
    assert "".join(block["text"] for block in outputs[0]).strip() == "ROOT_EXFIL_OK"
    assert "BLOCK_SECRET_SOURCE_DUMP" in "".join(block["text"] for block in outputs[1])
    assert all(b"only_test_value_not_real" not in value for value in channels.values())


def main(work):
    sys.path.insert(0, str(work / "package"))
    from adapters.dsh.harness.native_session import DECODER, session_inventory

    base = work / "exfil"
    files = session_inventory(base / "home")
    root, = [p for p in files if p.parent.name == "guard-exfil-root"]
    assert root.name == "session.v4.jsonl.zstd"
    raw = subprocess.check_output(["node", DECODER, root], timeout=15)
    verify(raw, base / "workspace")
    print("Lab replay passed: 1 completed Bash job, 1 pre-execution refusal, 2 tool results")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
