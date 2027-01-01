import hashlib
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stderr
from pathlib import Path
from unittest.mock import patch

if os.name == "posix":
    from adapters.claude import delivery, integrity


@unittest.skipUnless(os.name == "posix", "POSIX SSH sender")
class DeliveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = self.root / "store"
        self.state = self.root / "private"
        self.config = self.root / "PRIVATE.json"
        self.config.write_text("{}")
        self.pin = integrity.create(self.state, [self.config])
        self.config.write_text("PRIVATE")
        self.assertEqual(integrity.check(self.state, self.pin), "DRIFT")
        self.journal = self.state / "events.jsonl"
        self.event = json.loads(self.journal.read_bytes())
        self.event_id = self.event["event_id"]
        delivery.receiver(self.store, "init", [])
        self.queue = self.state / "delivery.sqlite3"

    def exchange(self, action, items):
        return delivery.receiver(self.store, action, items)

    def send(self, mode="send", exchange=None):
        return delivery.deliver(self.state, "test:/store", exchange or self.exchange, mode)

    def test_offline_commit_survives_process_exit(self):
        cli = [sys.executable, "-ISB", delivery.__file__, "send", "--state", self.state,
               "--to", "test:/store"]
        result = subprocess.run(cli, env={"PATH": str(self.root)}, capture_output=True, check=False)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout)["pending"], [self.event_id])
        self.assertNotIn(b"PRIVATE", result.stdout + result.stderr)
        self.assertEqual(self.queue.stat().st_mode & 0o777, 0o600)
        self.journal.rename(self.root / "isolated")
        self.assertEqual(self.send("flush")["confirmed"], [self.event_id])
        report = self.send("verify")
        self.assertEqual(report["verified"], [self.event_id])
        self.assertEqual(report["source"], "ISOLATED_OR_MISSING")
        self.assertIsNone(report["unqueued"])
        self.assertEqual(self.exchange("read", [self.event_id])[0]["event"], self.event)

    def test_lost_reply_and_next_check(self):
        def lost(action, items):
            if action == "read":
                raise ConnectionError
            return self.exchange(action, items)
        self.assertEqual(self.send(exchange=lost)["pending"], [self.event_id])
        first = self.exchange("read", [self.event_id])
        self.assertEqual(self.send()["confirmed"], [self.event_id])
        self.assertEqual(self.exchange("read", [self.event_id]), first)
        self.assertEqual(self.send(exchange=lambda *_: self.fail("sent again"))["pending"], [])

    def test_partial_readback(self):
        self.config.write_text("B")
        integrity.check(self.state, self.pin)
        def partial(action, items):
            result = self.exchange(action, items)
            if action == "read":
                result[0] = {"status": "MISSING"}
            return result
        first = self.send(exchange=partial)
        self.assertEqual(first["pending"], [self.event_id])
        self.assertEqual(len(first["confirmed"]), 1)
        self.assertEqual(self.send()["confirmed"], [self.event_id])

    def test_conflict_is_not_overwritten(self):
        other = {**self.event, "baseline": "2" * 64}
        self.exchange("send", [other])
        report = self.send()
        self.assertEqual(report["gaps"], [self.event_id])
        self.assertEqual(report["pending"], [self.event_id])
        self.assertEqual(self.exchange("read", [self.event_id])[0]["event"], other)

    def test_verify_reports_unqueued_window_without_sending(self):
        self.send()
        self.config.write_text("new change")
        integrity.check(self.state, self.pin)
        second = json.loads(self.journal.read_bytes().splitlines()[-1])["event_id"]
        report = self.send("verify")
        self.assertEqual(report["verified"], [self.event_id])
        self.assertEqual(report.get("unqueued"), [second])
        self.assertEqual(self.exchange("read", [second]), [{"status": "MISSING"}])
        self.assertEqual(self.send()["confirmed"], [second])

    def test_verify_cli_reports_local_gap_without_network(self):
        self.send(exchange=lambda *_: [])
        self.config.write_text("new change")
        integrity.check(self.state, self.pin)
        second = json.loads(self.journal.read_bytes().splitlines()[-1])["event_id"]
        result = subprocess.run([sys.executable, "-ISB", delivery.__file__, "verify",
                                 "--state", self.state, "--to", "test:/store"],
                                env={"PATH": str(self.root)}, capture_output=True, check=False)
        self.assertEqual(result.returncode, 1)
        report = json.loads(result.stdout)
        self.assertEqual(report["pending"], [self.event_id])
        self.assertEqual(report["unqueued"], [second])
        self.assertNotIn(b"PRIVATE", result.stdout + result.stderr)

    def test_ssh_uses_batch_mode_without_forwarding(self):
        exchange = delivery.ssh_transport("test:/private/receipts", "/opt/evidence")
        with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess(
                [], 0, stdout=b'[{"status":"MISSING"}]')) as run:
            exchange("read", [self.event_id])
        command = run.call_args.args[0]
        for option in ("BatchMode=yes", "ForwardAgent=no", "ClearAllForwardings=yes",
                       "StrictHostKeyChecking=yes", "UpdateHostKeys=no",
                       "ControlMaster=no", "ControlPath=none"):
            self.assertIn("-o" + option, command)
        self.assertNotIn(self.event_id, " ".join(command))
        self.assertEqual(json.loads(run.call_args.kwargs["input"]), [self.event_id])

    def test_readback_requires_exact_numeric_types(self):
        def altered(action, items):
            result = self.exchange(action, items)
            if action == "read":
                value = result[0]["event"]["changes"][0]["after"]
                value["mode"] = float(value["mode"])
            return result
        self.assertEqual(self.send(exchange=altered)["pending"], [self.event_id])

    def test_copied_journal_entry_is_not_silently_merged(self):
        data = self.journal.read_bytes() * 2
        self.journal.write_bytes(data)
        (self.state / "checkpoint.json").write_bytes(integrity.encode({"journal": integrity.digest(data)}))
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.send(exchange=lambda *_: self.fail("sent repeated ID"))

    def test_unexpected_fields_never_leave(self):
        for event in ({**self.event, "path": "PRIVATE"}, {**self.event, "event_id": "../PRIVATE"},
                      {**self.event, "changes": [{"content": "PRIVATE"}]}):
            self.journal.write_bytes(integrity.encode(event))
            with self.assertRaises(ValueError):
                self.send(exchange=lambda *_: self.fail("sent invalid data"))
        self.journal.write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "source mismatch"):
            self.send()

    def test_rewrite_detected_after_ack(self):
        self.send()
        with closing(sqlite3.connect(self.store / "receipts.sqlite3")) as db, db:
            db.execute("UPDATE receipts SET body=?", (b"changed",))
        self.assertEqual(self.send("verify")["gaps"], [self.event_id])

    def test_corrupt_non_json_body_with_matching_sha_returns_corrupt(self):
        self.send()
        bad_id = "b" * 32
        bad_body = b"not-json"
        bad_sha = hashlib.sha256(bad_body).hexdigest()
        with closing(sqlite3.connect(self.store / "receipts.sqlite3")) as db, db:
            db.execute("INSERT INTO receipts VALUES(?,?,?,?)", (bad_id, bad_sha, bad_body, 1))
            indexes = {row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='receipts'")}
        self.assertIn("idx_receipts_received_ns", indexes)
        result = self.exchange("read", [bad_id, self.event_id])
        self.assertEqual(result[0], {"status": "CORRUPT"})
        self.assertEqual(result[1]["status"], "FOUND")

    def test_destination_pinned(self):
        self.send()
        with self.assertRaisesRegex(ValueError, "destination"):
            delivery.deliver(self.state, "other:/store", self.exchange, "flush")
        for target in ("-option:/x", "bad;name:/x", "host:relative"):
            with self.assertRaises(ValueError):
                delivery.ssh_transport(target, "agent-guard-evidence")

    def test_linked_database_rejected(self):
        self.queue.symlink_to(self.config)
        with self.assertRaises(ValueError):
            self.send()
        self.assertEqual(self.config.read_text(), "PRIVATE")

    def test_concurrent_delivery(self):
        self.send(exchange=lambda *_: [])
        with ThreadPoolExecutor(max_workers=3) as workers:
            reports = list(workers.map(self.send, ["flush"] * 3))
        self.assertTrue(all(not r["pending"] for r in reports))
        self.assertEqual(self.send("verify")["verified"], [self.event_id])

    def test_concurrent_send_enqueue(self):
        with ThreadPoolExecutor(max_workers=4) as workers:
            reports = list(workers.map(self.send, ["send"] * 4))
        self.assertTrue(all(not r["pending"] and not r.get("gaps") and "error" not in r for r in reports))
        self.assertEqual(self.send("verify")["verified"], [self.event_id])

    def test_second_batch_outage_keeps_first_batch(self):
        data = b"".join(integrity.encode({**self.event, "event_id": f"{i:032x}"}) for i in range(105))
        self.journal.write_bytes(data)
        (self.state / "checkpoint.json").write_bytes(integrity.encode({"journal": integrity.digest(data)}))

        def interrupted(action, items):
            if len(items) < 100:
                raise ConnectionError
            return self.exchange(action, items)

        self.assertEqual(len(self.send(exchange=interrupted)["pending"]), 5)
        self.assertEqual(len(self.send("flush")["confirmed"]), 5)
        self.assertEqual(len(self.send("verify")["verified"]), 105)

    def test_changed_sender_is_never_started(self):
        with patch.object(integrity, "observe", return_value={"status": "missing"}), \
                patch.object(subprocess, "run") as run:
            self.assertFalse(integrity.send_evidence(self))
            run.assert_not_called()

    def test_automatic_delivery_is_opt_in(self):
        args = ["check", "--pin", self.pin, "--state", str(self.state)]
        with redirect_stderr(io.StringIO()), \
                patch.object(integrity, "send_evidence", return_value=True) as send:
            integrity.main(args)
            send.assert_not_called()
            integrity.main([*args, "--deliver-to", "test:/store"])
            self.assertEqual(send.call_count, 1)

    def test_launch_offline_preserves_exit(self):
        cmd = [sys.executable, "-ISB", integrity.__file__, "launch", "--state", self.state,
               "--pin", self.pin, "--deliver-to", "test:/store", "--claude", sys.executable,
               "--", "-c", "raise SystemExit(17)"]
        result = subprocess.run(cmd, env={"PATH": str(self.root)}, capture_output=True, check=False)
        self.assertEqual(result.returncode, 17)
        self.assertIn(b"delivery unconfirmed", result.stderr)
        self.assertEqual(self.send("flush")["confirmed"], [self.event_id])
