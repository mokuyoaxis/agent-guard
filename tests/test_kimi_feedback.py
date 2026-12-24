"""Kimi Stop feedback consumes recovery audit metadata without changing policy."""
import json
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from core import audit, classifier
from core.recovery import RecoveryEngine
from tests.helpers import RepoFixture, git_available


ROOT = Path(__file__).resolve().parents[1]
STOP = ROOT / "adapters/kimi-code/stop_feedback.py"
PRE = ROOT / "adapters/kimi-code/pre_tool_use.py"
BRIDGE = ROOT / "adapters/kimi-code/hook_bridge.sh"
RESTORE = ROOT / "skills/delete-guard/scripts/restore.py"


@unittest.skipUnless(os.name == "posix" and git_available(), "POSIX and Git required")
class KimiFeedback(RepoFixture):
    def setUp(self):
        super().setUp()
        self.home = tempfile.TemporaryDirectory(prefix="guard-feedback-home-")
        self.addCleanup(self.home.cleanup)
        self.env = {**os.environ, "AGENT_GUARD_WORKSPACE": self.root,
                    "KIMI_CODE_HOME": self.home.name}
        self.env.pop("AGENT_GUARD_TRASH", None)
        self.env.pop("AGENT_GUARD_DEBUG", None)

    def run_hook(self, script, payload, *, env=None):
        return subprocess.run([sys.executable, str(script)], input=json.dumps(payload),
                              cwd=payload["cwd"], env=env or self.env,
                              capture_output=True, text=True, timeout=30)

    def preserve(self, command, session="test-session", *, env=None):
        return self.run_hook(PRE, {"hook_event_name": "PreToolUse", "tool_name": "Bash",
                                  "tool_input": {"command": command}, "cwd": self.root,
                                  "session_id": session, "tool_call_id": "test-call"}, env=env)

    def stop(self, session="test-session", *, active=False, env=None):
        return self.run_hook(STOP, {"hook_event_name": "Stop", "cwd": self.root,
                                   "session_id": session, "stop_hook_active": active}, env=env)

    def txids(self, trash=None):
        path = Path(trash or Path(self.root) / ".agent-trash") / "manifest.jsonl"
        return [row["txid"] for row in map(json.loads, path.read_text().splitlines())
                if row["type"] in {"tx-start", "snapshot"}]

    def restore(self, txid):
        result = subprocess.run([sys.executable, str(RESTORE), txid, "--json"],
                                cwd=self.root, env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    def test_no_audit_is_silent_and_creates_no_cursor(self):
        result = self.stop()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout + result.stderr, "")
        self.assertEqual(list(Path(self.home.name).iterdir()), [])
        self.assertFalse(Path(self.root, ".agent-trash").exists())

    def test_relocation_feedback_has_real_txid_space_gc_and_no_target_text(self):
        target = "private_target_do_not_echo.txt"
        self.write(target, "restore exact bytes")
        self.assertEqual(self.preserve("rm -f " + target).returncode, 0)
        txid, = self.txids()
        manifest = Path(self.root, ".agent-trash/manifest.jsonl")
        before = manifest.read_bytes()
        result = self.stop()
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn(txid, result.stderr)
        self.assertIn("moved=1", result.stderr)
        self.assertIn("still use disk space", result.stderr)
        command = next(line.strip().removeprefix("GC permanent purge after preview: ")
                       for line in result.stderr.splitlines() if "GC permanent purge after preview: " in line)
        self.assertEqual(shlex.split(command), [sys.executable,
                         str(ROOT / "skills/delete-guard/scripts/gc.py"), "--execute", "--txid", txid])
        self.assertNotIn("<txid>", result.stderr)
        self.assertIn("does not free total disk space", result.stderr)
        self.assertIn("Inspect current recovery state", result.stderr)
        self.assertNotIn(target, result.stderr)
        self.assertNotIn("rm -f", result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(manifest.read_bytes(), before)
        self.restore(txid)
        self.assertEqual(Path(self.root, target).read_text(), "restore exact bytes")

    def test_repeated_stop_sends_once_and_next_transaction_still_arrives(self):
        self.write("first.txt")
        self.assertEqual(self.preserve("rm first.txt").returncode, 0)
        first, = self.txids()
        self.assertEqual(self.stop().returncode, 2)
        repeated = self.stop()
        self.assertEqual((repeated.returncode, repeated.stdout + repeated.stderr), (0, ""))
        self.write("second.txt")
        self.assertEqual(self.preserve("rm second.txt").returncode, 0)
        second = self.txids()[-1]
        result = self.stop()
        self.assertIn(second, result.stderr)
        self.assertNotIn(first, result.stderr)

    def test_active_stop_does_not_consume_pending_feedback(self):
        self.write("file.txt")
        self.assertEqual(self.preserve("rm file.txt").returncode, 0)
        active = self.stop(active=True)
        self.assertEqual((active.returncode, active.stderr), (0, ""))
        self.assertEqual(self.stop().returncode, 2)

    def test_concurrent_stop_emits_one_notice(self):
        self.write("file.txt")
        self.assertEqual(self.preserve("rm file.txt").returncode, 0)
        txid, = self.txids()
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: self.stop(), range(2)))
        self.assertEqual(sorted(result.returncode for result in results), [0, 2])
        self.assertEqual(sum(txid in result.stderr for result in results), 1)

    def test_all_transactions_and_session_separation(self):
        for filename in ["first.txt", "second.txt"]:
            self.write(filename)
            self.assertEqual(self.preserve("rm " + filename, session="owner").returncode, 0)
        other = self.stop(session="other")
        self.assertEqual((other.returncode, other.stderr), (0, ""))
        result = self.stop(session="owner")
        for txid in self.txids():
            self.assertIn(txid, result.stderr)
            self.assertIn("--execute --txid " + txid, result.stderr)
        self.assertEqual(self.stop(session="owner").returncode, 0)

    def test_mixed_records_offer_gc_only_for_relocated_files(self):
        self.write("file.txt", "relocation bytes")
        self.assertEqual(self.preserve("rm file.txt").returncode, 0)
        relocation, = self.txids()
        self.write("src/main.py", "unsaved tracked bytes\n")
        self.assertEqual(self.preserve("git restore src/main.py").returncode, 0)
        snapshot = self.txids()[-1]
        result = self.stop()
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("--execute --txid " + relocation, result.stderr)
        self.assertNotIn("--execute --txid " + snapshot, result.stderr)
        self.assertIn("Git snapshot: txid=" + snapshot, result.stderr)
        self.assertIn("GC does not remove Git stash", result.stderr)

    def test_failed_compensation_without_moves_does_not_claim_retained_file_space(self):
        self.write("good.txt", "unmoved bytes")
        engine = RecoveryEngine(self.root)
        check_id = audit.new_txid()
        specs = classifier.classify_paths(["good.txt"], self.root, self.root, engine.trash_root)
        with mock.patch.object(engine, "_move", side_effect=PermissionError("test move refused")):
            with self.assertRaises(PermissionError):
                engine.relocate(specs, meta={"check_id": check_id})
        audit.append({"event": "enforce-error", "check_id": check_id,
                      "session": audit.correlation_id("test-session")},
                     str(Path(engine.trash_root, "audit.jsonl")))
        result = self.stop()
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("status=incomplete", result.stderr)
        self.assertIn("do not guarantee a recoverable copy", result.stderr)
        self.assertNotIn("still use disk space", result.stderr)
        self.assertNotIn("GC permanent purge", result.stderr)
        self.assertEqual(Path(self.root, "good.txt").read_text(), "unmoved bytes")

    def test_partial_compensation_keeps_recovery_information(self):
        self.write("good.txt", "partial recovery bytes")
        result = self.preserve("rm good.txt missing.txt")
        self.assertEqual(result.returncode, 2, result.stderr)
        txid, = self.txids()
        result = self.stop()
        self.assertEqual(result.returncode, 2, result.stderr)
        # The failure audit omits compensations; the journal proves an incomplete move.
        self.assertIn("status=incomplete", result.stderr)
        self.assertIn("moved=1", result.stderr)
        self.assertIn("not confirmation that Bash ran", result.stderr)
        self.assertIn("still use disk space", result.stderr)
        self.assertIn("do not guarantee a recoverable copy", result.stderr)
        self.restore(txid)
        self.assertEqual(Path(self.root, "good.txt").read_text(), "partial recovery bytes")

    def test_same_session_in_other_workspace_does_not_share_cursor(self):
        self.write("first.txt")
        self.assertEqual(self.preserve("rm first.txt").returncode, 0)
        first, = self.txids()
        other = Path(self.home.name) / "other workspace"
        other.mkdir()
        (other / "second.txt").write_text("other bytes")
        env = {**self.env, "AGENT_GUARD_WORKSPACE": str(other)}
        result = self.run_hook(PRE, {"hook_event_name": "PreToolUse", "tool_name": "Bash",
                                    "tool_input": {"command": "rm second.txt"}, "cwd": str(other),
                                    "session_id": "test-session", "tool_call_id": "other-call"}, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        second, = self.txids(other / ".agent-trash")
        result = self.stop()
        self.assertIn(first, result.stderr)
        self.assertNotIn(second, result.stderr)
        result = self.run_hook(STOP, {"hook_event_name": "Stop", "cwd": str(other),
                                     "session_id": "test-session", "stop_hook_active": False}, env=env)
        self.assertIn(second, result.stderr)
        self.assertNotIn(first, result.stderr)

    def test_snapshot_is_not_described_as_file_relocation(self):
        self.write("src/main.py", "unsaved tracked bytes\n")
        result = self.preserve("git restore src/main.py")
        self.assertEqual(result.returncode, 0, result.stderr)
        txid, = self.txids()
        result = self.stop()
        self.assertEqual(result.returncode, 2)
        self.assertIn("Git snapshot", result.stderr)
        self.assertIn(txid, result.stderr)
        self.assertIn("GC does not remove Git stash", result.stderr)
        self.assertNotIn("File relocation", result.stderr)
        self.assertNotIn("still use disk space", result.stderr)
        self.assertNotIn("GC permanent purge", result.stderr)

    def test_direct_artifact_delete_has_no_recovery_notice(self):
        self.write("node_modules/pkg/index.js")
        self.assertEqual(self.preserve("rm -rf node_modules").returncode, 0)
        result = self.stop()
        self.assertEqual((result.returncode, result.stdout + result.stderr), (0, ""))

    def test_clean_git_snapshot_has_no_recovery_notice(self):
        result = self.preserve("git restore src/main.py")
        self.assertEqual(result.returncode, 0, result.stderr)
        records = audit.tail(str(Path(self.root, ".agent-trash/audit.jsonl")))
        snapshot = records[-1]["compensations"][0]
        self.assertEqual(snapshot["strategy"], "snapshot")
        self.assertIsNone(snapshot["sha"])
        result = self.stop()
        self.assertEqual((result.returncode, result.stdout + result.stderr), (0, ""))

    def test_empty_clean_enumeration_has_no_recovery_notice(self):
        self.assertEqual(self.preserve("git clean -fd").returncode, 0)
        result = self.stop()
        self.assertEqual((result.returncode, result.stdout + result.stderr), (0, ""))

    def test_external_trash_and_working_directory_settings_are_respected(self):
        trash = Path(self.home.name) / "external trash"
        env = {**self.env, "AGENT_GUARD_TRASH": str(trash)}
        self.write("file.txt")
        self.assertEqual(self.preserve("rm file.txt", env=env).returncode, 0)
        result = self.stop(env=env)
        self.assertEqual(result.returncode, 2, result.stderr)
        txid, = self.txids(trash)
        self.assertIn(txid, result.stderr)
        self.assertIn("same working directory", result.stderr)
        # Generated guidance must preserve paths containing spaces as one argument.
        command = next(line.removeprefix("GC preview: ") for line in result.stderr.splitlines()
                       if line.startswith("GC preview: "))
        preview = subprocess.run(shlex.split(command) + ["--json"], cwd=self.root, env=env,
                                 capture_output=True, text=True, timeout=30)
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertEqual(json.loads(preview.stdout)["mode"], "plan")

    def resync(self, cursor_id, *, cwd=None, env=None):
        return subprocess.run(
            [sys.executable, str(STOP), "--resync-cursor", cursor_id],
            cwd=cwd or self.root, env=env or self.env,
            capture_output=True, text=True, timeout=30)

    def cursor_file(self):
        cursor, = (Path(self.home.name) / "agent-guard-feedback").glob("*.json")
        return cursor

    def test_corrupt_cursor_reports_failure_without_replaying_or_echoing(self):
        self.write("file.txt")
        self.assertEqual(self.preserve("rm file.txt").returncode, 0)
        self.assertEqual(self.stop().returncode, 2)
        cursor = self.cursor_file()
        cursor.write_text("private_invalid_cursor")
        result = self.stop()
        self.assertEqual(result.returncode, 2)
        self.assertIn("Recovery feedback unavailable", result.stderr)
        self.assertNotIn("private_invalid_cursor", result.stderr)
        self.assertNotIn(self.txids()[0], result.stderr)

    def test_cursor_device_change_is_tolerated(self):
        self.write("file.txt")
        self.assertEqual(self.preserve("rm file.txt").returncode, 0)
        self.assertEqual(self.stop().returncode, 2)
        cursor = self.cursor_file()
        state = json.loads(cursor.read_text())
        self.assertEqual(set(state), {"device", "inode", "offset", "tail_bytes", "tail_sha256"})
        expected_offset = state["offset"]
        expected_digest = state["tail_sha256"]
        state["device"] += 1
        cursor.write_text(json.dumps(state))
        result = self.stop()
        self.assertEqual((result.returncode, result.stdout + result.stderr), (0, ""))
        updated = json.loads(cursor.read_text())
        self.assertEqual(updated["device"], Path(self.root, ".agent-trash/audit.jsonl").stat().st_dev)
        self.assertEqual(updated["offset"], expected_offset)
        self.assertEqual(updated["tail_sha256"], expected_digest)
        again = self.stop()
        self.assertEqual((again.returncode, again.stdout + again.stderr), (0, ""))

    def test_cursor_device_change_then_append_reports_new_tx_once(self):
        self.write("first.txt")
        self.assertEqual(self.preserve("rm first.txt").returncode, 0)
        first, = self.txids()
        self.assertEqual(self.stop().returncode, 2)
        cursor = self.cursor_file()
        state = json.loads(cursor.read_text())
        old_offset = state["offset"]
        state["device"] += 1
        cursor.write_text(json.dumps(state))
        self.write("second.txt")
        self.assertEqual(self.preserve("rm second.txt").returncode, 0)
        second = self.txids()[-1]
        result = self.stop()
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn(second, result.stderr)
        self.assertNotIn(first, result.stderr)
        updated = json.loads(cursor.read_text())
        self.assertEqual(updated["device"], Path(self.root, ".agent-trash/audit.jsonl").stat().st_dev)
        self.assertGreater(updated["offset"], old_offset)
        quiet = self.stop()
        self.assertEqual((quiet.returncode, quiet.stdout + quiet.stderr), (0, ""))

    def test_empty_and_partial_first_line_cursor_tolerates_device_change(self):
        audit_path = Path(self.root, ".agent-trash/audit.jsonl")
        audit_path.parent.mkdir()
        audit_path.write_bytes(b"")
        self.assertEqual(self.stop().returncode, 0)
        cursor = self.cursor_file()
        state = json.loads(cursor.read_text())
        self.assertEqual(state["offset"], 0)
        self.assertEqual(state["tail_bytes"], 0)
        self.assertIsNone(state["tail_sha256"])
        # Device change at offset 0 on both v2 and legacy v1 cursors has no skipped history.
        for mutated in (
            {**state, "device": state["device"] + 1},
            {"device": state["device"] + 2, "inode": state["inode"], "offset": 0},
        ):
            cursor.write_text(json.dumps(mutated))
            result = self.stop()
            self.assertEqual((result.returncode, result.stdout + result.stderr), (0, ""))
            synced = json.loads(cursor.read_text())
            self.assertEqual(synced["device"], audit_path.stat().st_dev)
            self.assertEqual((synced["offset"], synced["tail_bytes"], synced["tail_sha256"]), (0, 0, None))
        # Partial first line keeps offset 0 across device change, then emits once completed.
        txid = "20261224-123456-00000001"
        line = (json.dumps({
            "session": audit.correlation_id("test-session"),
            "event": "enforce-proceed",
            "compensations": [{"strategy": "relocate", "txid": txid, "status": "complete", "moved": 1}],
        }) + "\n").encode("utf-8")
        split = len(line) // 2
        with audit_path.open("ab") as handle:
            handle.write(line[:split])
        synced = json.loads(cursor.read_text())
        synced["device"] += 3
        cursor.write_text(json.dumps(synced))
        self.assertEqual(self.stop().returncode, 0)
        self.assertEqual(json.loads(cursor.read_text())["offset"], 0)
        with audit_path.open("ab") as handle:
            handle.write(line[split:])
        emitted = self.stop()
        self.assertEqual(emitted.returncode, 2, emitted.stderr)
        self.assertIn(txid, emitted.stderr)
        after = json.loads(cursor.read_text())
        self.assertEqual(after["offset"], len(line))
        self.assertEqual(after["tail_bytes"], len(line))
        self.assertIsNotNone(after["tail_sha256"])

    def test_cursor_device_change_with_audit_larger_than_tail_window(self):
        audit_path = Path(self.root, ".agent-trash/audit.jsonl")
        audit_path.parent.mkdir()
        filler = (json.dumps({
            "session": audit.correlation_id("other-session"),
            "event": "enforce-proceed",
            "compensations": [{"strategy": "relocate", "txid": "20261224-123456-00000001",
                               "status": "complete", "moved": 1}],
        }) + "\n").encode("utf-8")
        payload = filler * 25
        self.assertGreater(len(payload), 4096)
        audit_path.write_bytes(payload)
        self.assertEqual(self.stop().returncode, 0)
        cursor = self.cursor_file()
        state = json.loads(cursor.read_text())
        self.assertEqual(state["offset"], len(payload))
        self.assertEqual(state["tail_bytes"], 4096)
        state["device"] += 1
        cursor.write_text(json.dumps(state))
        quiet = self.stop()
        self.assertEqual((quiet.returncode, quiet.stdout + quiet.stderr), (0, ""))
        self.assertEqual(json.loads(cursor.read_text())["device"], audit_path.stat().st_dev)
        # Mutating bytes inside the trailing 4096-byte window is caught on next Stop.
        modified = bytearray(payload)
        idx = len(modified) - 10
        modified[idx] = ord("2") if modified[idx] != ord("2") else ord("3")
        before_ino = audit_path.stat().st_ino
        with audit_path.open("r+b") as handle:
            handle.write(modified)
            handle.truncate(len(modified))
        self.assertEqual(audit_path.stat().st_ino, before_ino)
        state = json.loads(cursor.read_text())
        state["device"] += 1
        cursor.write_text(json.dumps(state))
        paused = self.stop()
        self.assertEqual(paused.returncode, 2, paused.stderr)
        self.assertIn("Recovery feedback paused", paused.stderr)
        self.assertIn("tail digest", paused.stderr)

    def test_equal_length_replacement_with_device_change_is_not_skipped(self):
        self.write("first_secret_name.txt")
        self.assertEqual(self.preserve("rm first_secret_name.txt").returncode, 0)
        original_txid, = self.txids()
        self.assertEqual(self.stop().returncode, 2)
        audit_path = Path(self.root, ".agent-trash/audit.jsonl")
        original_bytes = audit_path.read_bytes()
        replacement_txid = original_txid[:-1] + ("0" if original_txid[-1] != "0" else "1")
        replaced_bytes = original_bytes.replace(original_txid.encode("ascii"), replacement_txid.encode("ascii"))
        self.assertEqual(len(replaced_bytes), len(original_bytes))
        self.assertNotEqual(replaced_bytes, original_bytes)
        before_ino = audit_path.stat().st_ino
        with audit_path.open("r+b") as handle:
            handle.write(replaced_bytes)
            handle.truncate(len(replaced_bytes))
        self.assertEqual(audit_path.stat().st_ino, before_ino)
        cursor = self.cursor_file()
        cursor_id = cursor.stem
        state = json.loads(cursor.read_text())
        drifted_device = state["device"] + 1
        state["device"] = drifted_device
        cursor.write_text(json.dumps(state))
        result = self.stop()
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("Recovery feedback paused", result.stderr)
        self.assertIn("tail digest", result.stderr)
        self.assertIn("restore.py", result.stderr)
        self.assertIn("--resync-cursor " + cursor_id, result.stderr)
        self.assertNotIn("first_secret_name.txt", result.stderr)
        self.assertNotIn("rm ", result.stderr)
        self.assertNotIn(original_txid, result.stderr)
        self.assertNotIn(replacement_txid, result.stderr)
        paused_state = json.loads(cursor.read_text())
        self.assertEqual(paused_state["device"], drifted_device)
        self.assertEqual(paused_state["offset"], len(original_bytes))
        self.assertEqual(paused_state["tail_sha256"], state["tail_sha256"])
        self.assertEqual(paused_state["paused"]["reason"], "tail_mismatch")
        self.assertEqual(paused_state["paused"]["observed_offset"], len(original_bytes))
        # Idle turns and other-session writes stay quiet without repeated interruptions.
        idle = self.stop()
        self.assertEqual((idle.returncode, idle.stdout + idle.stderr), (0, ""))
        self.write("other_session.txt")
        self.assertEqual(self.preserve("rm other_session.txt", session="other-session").returncode, 0)
        other_idle = self.stop()
        self.assertEqual((other_idle.returncode, other_idle.stdout + other_idle.stderr), (0, ""))
        # New recovery activity for THIS session triggers a single paused reminder.
        self.write("second.txt")
        self.assertEqual(self.preserve("rm second.txt").returncode, 0)
        reminder = self.stop()
        self.assertEqual(reminder.returncode, 2, reminder.stderr)
        self.assertIn("New recovery activity for this session was recorded while feedback is paused", reminder.stderr)
        self.assertIn("--resync-cursor " + cursor_id, reminder.stderr)
        quiet_again = self.stop()
        self.assertEqual((quiet_again.returncode, quiet_again.stdout + quiet_again.stderr), (0, ""))
        # Wrong workspace cannot resync this cursor.
        other_ws = Path(self.home.name) / "wrong-workspace"
        other_ws.mkdir()
        (other_ws / ".agent-trash").mkdir()
        (other_ws / ".agent-trash" / "audit.jsonl").write_bytes(audit_path.read_bytes())
        wrong_env = {**self.env, "AGENT_GUARD_WORKSPACE": str(other_ws)}
        wrong = self.resync(cursor_id, cwd=str(other_ws), env=wrong_env)
        self.assertEqual(wrong.returncode, 1)
        self.assertIn("scope does not match", wrong.stderr)
        self.assertIn("paused", json.loads(cursor.read_text()))
        # Manual resync from the original workspace re-anchors without altering audit/manifest.
        manifest = Path(self.root, ".agent-trash/manifest.jsonl")
        audit_before = audit_path.read_bytes()
        manifest_before = manifest.read_bytes()
        synced = self.resync(cursor_id)
        self.assertEqual(synced.returncode, 0, synced.stderr)
        self.assertIn("Resynced feedback cursor", synced.stdout)
        self.assertEqual(audit_path.read_bytes(), audit_before)
        self.assertEqual(manifest.read_bytes(), manifest_before)
        resumed = json.loads(cursor.read_text())
        self.assertNotIn("paused", resumed)
        self.assertEqual(resumed["device"], audit_path.stat().st_dev)
        self.assertEqual(resumed["offset"], len(audit_before))
        self.assertEqual(self.stop().returncode, 0)
        # Future transactions after resync emit normally once.
        self.write("third.txt")
        self.assertEqual(self.preserve("rm third.txt").returncode, 0)
        third = self.txids()[-1]
        after_resync = self.stop()
        self.assertEqual(after_resync.returncode, 2, after_resync.stderr)
        self.assertIn(third, after_resync.stderr)
        self.assertNotIn(original_txid, after_resync.stderr)
        self.assertEqual(self.stop().returncode, 0)

    def test_same_device_equal_length_overwrite_pauses_feedback(self):
        self.write("first.txt")
        self.assertEqual(self.preserve("rm first.txt").returncode, 0)
        txid, = self.txids()
        self.assertEqual(self.stop().returncode, 2)
        audit_path = Path(self.root, ".agent-trash/audit.jsonl")
        original = audit_path.read_bytes()
        replacement = original.replace(
            txid.encode("ascii"),
            (txid[:-1] + ("0" if txid[-1] != "0" else "1")).encode("ascii"),
        )
        with audit_path.open("r+b") as handle:
            handle.write(replacement)
            handle.truncate(len(replacement))
        paused = self.stop()
        self.assertEqual(paused.returncode, 2, paused.stderr)
        self.assertIn("tail digest", paused.stderr)
        self.assertEqual(self.stop().returncode, 0)

    def test_legacy_cursor_same_device_upgrades_to_tail_digest(self):
        self.write("file.txt")
        self.assertEqual(self.preserve("rm file.txt").returncode, 0)
        self.assertEqual(self.stop().returncode, 2)
        audit_path = Path(self.root, ".agent-trash/audit.jsonl")
        st = audit_path.stat()
        cursor = self.cursor_file()
        cursor.write_text(json.dumps({"device": st.st_dev, "inode": st.st_ino, "offset": st.st_size}))
        upgraded = self.stop()
        self.assertEqual((upgraded.returncode, upgraded.stdout + upgraded.stderr), (0, ""))
        state = json.loads(cursor.read_text())
        self.assertEqual(set(state), {"device", "inode", "offset", "tail_bytes", "tail_sha256"})
        self.assertEqual(state["tail_bytes"], min(st.st_size, 4096))
        # Subsequent device change is now verified via the upgraded tail digest.
        state["device"] += 1
        cursor.write_text(json.dumps(state))
        after = self.stop()
        self.assertEqual((after.returncode, after.stdout + after.stderr), (0, ""))
        self.assertEqual(json.loads(cursor.read_text())["device"], st.st_dev)

    def test_legacy_cursor_device_drift_pauses_once_without_backfilling_digest(self):
        self.write("first.txt")
        self.assertEqual(self.preserve("rm first.txt").returncode, 0)
        first, = self.txids()
        self.assertEqual(self.stop().returncode, 2)
        audit_path = Path(self.root, ".agent-trash/audit.jsonl")
        st = audit_path.stat()
        cursor = self.cursor_file()
        cursor_id = cursor.stem
        legacy = {"device": st.st_dev + 1, "inode": st.st_ino, "offset": st.st_size}
        cursor.write_text(json.dumps(legacy))
        first_stop = self.stop()
        self.assertEqual(first_stop.returncode, 2, first_stop.stderr)
        self.assertIn("Recovery feedback paused", first_stop.stderr)
        self.assertIn("legacy cursor without a tail digest", first_stop.stderr)
        self.assertIn("restore.py", first_stop.stderr)
        self.assertIn("--resync-cursor " + cursor_id, first_stop.stderr)
        self.assertNotIn(first, first_stop.stderr)
        stored = json.loads(cursor.read_text())
        self.assertNotIn("tail_sha256", stored)
        self.assertNotIn("tail_bytes", stored)
        self.assertEqual(stored["device"], st.st_dev + 1)
        self.assertEqual(stored["offset"], st.st_size)
        self.assertEqual(stored["paused"]["reason"], "legacy_device_drift")
        # Next idle turn is quiet; even if device returns to original value, pause stays valid.
        self.assertEqual((self.stop().returncode, self.stop().stderr), (0, ""))
        stored["device"] = st.st_dev
        cursor.write_text(json.dumps(stored))
        still_quiet = self.stop()
        self.assertEqual((still_quiet.returncode, still_quiet.stdout + still_quiet.stderr), (0, ""))
        # Resync preserves an incomplete trailing append until its newline arrives.
        txid2 = "20261224-123456-00000002"
        line2 = (json.dumps({
            "session": audit.correlation_id("test-session"),
            "event": "enforce-proceed",
            "compensations": [{"strategy": "relocate", "txid": txid2, "status": "complete", "moved": 1}],
        }) + "\n").encode("utf-8")
        split = len(line2) // 2
        with audit_path.open("ab") as handle:
            handle.write(line2[:split])
        resynced = self.resync(cursor_id)
        self.assertEqual(resynced.returncode, 0, resynced.stderr)
        resumed = json.loads(cursor.read_text())
        self.assertEqual(resumed["offset"], st.st_size)
        self.assertNotIn("paused", resumed)
        with audit_path.open("ab") as handle:
            handle.write(line2[split:])
        delivered = self.stop()
        self.assertEqual(delivered.returncode, 2, delivered.stderr)
        self.assertIn(txid2, delivered.stderr)
        self.assertEqual(self.stop().returncode, 0)

    def test_concurrent_stop_on_tail_mismatch_emits_pause_once(self):
        self.write("first.txt")
        self.assertEqual(self.preserve("rm first.txt").returncode, 0)
        txid, = self.txids()
        self.assertEqual(self.stop().returncode, 2)
        audit_path = Path(self.root, ".agent-trash/audit.jsonl")
        original = audit_path.read_bytes()
        replaced = original.replace(
            txid.encode("ascii"),
            (txid[:-1] + ("0" if txid[-1] != "0" else "1")).encode("ascii"),
        )
        with audit_path.open("r+b") as handle:
            handle.write(replaced)
            handle.truncate(len(replaced))
        cursor = self.cursor_file()
        state = json.loads(cursor.read_text())
        state["device"] += 1
        cursor.write_text(json.dumps(state))
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: self.stop(), range(2)))
        self.assertEqual(sorted(result.returncode for result in results), [0, 2])
        self.assertEqual(sum("Recovery feedback paused" in result.stderr for result in results), 1)

    def test_inode_change_truncation_and_invalid_v2_cursor_preserve_error(self):
        self.write("file.txt")
        self.assertEqual(self.preserve("rm file.txt").returncode, 0)
        self.assertEqual(self.stop().returncode, 2)
        audit_path = Path(self.root, ".agent-trash/audit.jsonl")
        cursor = self.cursor_file()
        valid_bytes = cursor.read_bytes()
        # Inode change via atomic replacement must stay unavailable without advancing cursor.
        replacement = audit_path.with_suffix(".new")
        replacement.write_bytes(audit_path.read_bytes())
        os.replace(replacement, audit_path)
        inode_err = self.stop()
        self.assertEqual(inode_err.returncode, 2)
        self.assertIn("Recovery feedback unavailable", inode_err.stderr)
        self.assertEqual(cursor.read_bytes(), valid_bytes)
        # Re-seed active cursor at current inode, then test truncation.
        st = audit_path.stat()
        valid_state = json.loads(valid_bytes)
        valid_state["inode"] = st.st_ino
        valid_state["device"] = st.st_dev
        cursor.write_text(json.dumps(valid_state))
        self.assertEqual(self.stop().returncode, 0)
        before_trunc = cursor.read_bytes()
        with audit_path.open("r+b") as handle:
            handle.truncate(max(0, st.st_size - 10))
        trunc_err = self.stop()
        self.assertEqual(trunc_err.returncode, 2)
        self.assertIn("Recovery feedback unavailable", trunc_err.stderr)
        self.assertEqual(cursor.read_bytes(), before_trunc)
        # Invalid v2 cursor shapes fail closed without altering the cursor file.
        for bad in (
            {**valid_state, "tail_bytes": 1},
            {**valid_state, "offset": 0, "tail_bytes": 0, "tail_sha256": "0" * 64},
            {**valid_state, "offset": True},
            {**valid_state, "tail_sha256": "not-hex"},
            {**valid_state, "paused": {"reason": "tail_mismatch", "scope": "0" * 64,
                                       "observed_device": st.st_dev, "observed_offset": valid_state["offset"]}},
        ):
            raw = json.dumps(bad)
            cursor.write_text(raw)
            res = self.stop()
            self.assertEqual(res.returncode, 2, raw)
            self.assertIn("Recovery feedback unavailable", res.stderr, raw)
            self.assertEqual(cursor.read_text(), raw)

    def test_resync_cursor_refuses_active_missing_and_symlink_cursors(self):
        self.write("file.txt")
        self.assertEqual(self.preserve("rm file.txt").returncode, 0)
        self.assertEqual(self.stop().returncode, 2)
        cursor = self.cursor_file()
        before = cursor.read_bytes()
        # Active (non-paused) cursor is refused.
        active = self.resync(cursor.stem)
        self.assertEqual(active.returncode, 1)
        self.assertIn("not paused", active.stderr)
        self.assertEqual(cursor.read_bytes(), before)
        # Missing cursor id is refused and creates no stray lock file.
        missing_id = "0" * 64
        missing = self.resync(missing_id)
        self.assertEqual(missing.returncode, 1)
        self.assertFalse((cursor.parent / (missing_id + ".json.lock")).exists())
        # Non-hex / traversal cursor id is refused.
        invalid = self.resync("../escape")
        self.assertEqual(invalid.returncode, 1)
        # Symlinked cursor is refused without modifying its target.
        target = Path(self.home.name) / "resync-untouched.txt"
        target.write_text("keep intact")
        cursor.unlink()
        cursor.symlink_to(target)
        sym = self.resync(cursor.stem)
        self.assertEqual(sym.returncode, 1)
        self.assertEqual(target.read_text(), "keep intact")

    def test_replacement_with_half_record_alerts_when_record_completes(self):
        audit_path = Path(self.root, ".agent-trash/audit.jsonl")
        audit_path.parent.mkdir()
        key = audit.correlation_id("test-session")
        initial = (json.dumps({
            "session": key, "event": "enforce-proceed",
            "compensations": [{"strategy": "relocate", "txid": "20261224-123456-00000001",
                               "status": "complete", "moved": 1}],
        }) + "\n").encode("utf-8")
        audit_path.write_bytes(initial)
        self.assertEqual(self.stop().returncode, 2)
        cursor = self.cursor_file()
        cursor_id = cursor.stem
        v2_state = json.loads(cursor.read_text())
        saved_offset = v2_state["offset"]

        # Case 1: entire equal-length replacement is an incomplete record (no newline yet).
        longer = (json.dumps({
            "session": key, "event": "enforce-proceed",
            "compensations": [
                {"strategy": "relocate", "txid": "20261224-123456-00000002", "status": "complete", "moved": 1},
                {"strategy": "relocate", "txid": "20261224-123456-00000003", "status": "complete", "moved": 1},
            ],
        }) + "\n").encode("utf-8")
        self.assertGreater(len(longer), saved_offset)
        before_ino = audit_path.stat().st_ino
        with audit_path.open("r+b") as handle:
            handle.write(longer[:saved_offset])
            handle.truncate(saved_offset)
        self.assertEqual(audit_path.stat().st_ino, before_ino)
        cursor.write_text(json.dumps({**v2_state, "device": v2_state["device"] + 1}))

        first = self.stop()
        self.assertEqual(first.returncode, 2, first.stderr)
        self.assertIn("Recovery feedback paused", first.stderr)
        self.assertIn("tail digest", first.stderr)
        self.assertNotIn("New recovery activity", first.stderr)
        paused_state = json.loads(cursor.read_text())
        self.assertEqual(paused_state["paused"]["observed_offset"], 0)
        self.assertEqual((self.stop().returncode, self.stop().stderr), (0, ""))

        with audit_path.open("ab") as handle:
            handle.write(longer[saved_offset:])
        completed = self.stop()
        self.assertEqual(completed.returncode, 2, completed.stderr)
        self.assertIn("New recovery activity for this session was recorded while feedback is paused",
                      completed.stderr)
        self.assertEqual(json.loads(cursor.read_text())["paused"]["observed_offset"], len(longer))
        self.assertEqual((self.stop().returncode, self.stop().stderr), (0, ""))

        # Case 2: short complete prefix + incomplete second record spanning saved_offset.
        prefix = (json.dumps({"session": audit.correlation_id("other"), "event": "check"}) + "\n").encode("utf-8")
        self.assertLess(len(prefix), saved_offset)
        split = saved_offset - len(prefix)
        self.assertLess(split, len(longer))
        with audit_path.open("r+b") as handle:
            handle.write(prefix + longer[:split])
            handle.truncate(saved_offset)
        self.assertEqual(audit_path.stat().st_ino, before_ino)
        cursor.write_text(json.dumps({**v2_state, "device": v2_state["device"] + 2}))

        second = self.stop()
        self.assertEqual(second.returncode, 2, second.stderr)
        self.assertEqual(json.loads(cursor.read_text())["paused"]["observed_offset"], len(prefix))
        self.assertEqual((self.stop().returncode, self.stop().stderr), (0, ""))
        with audit_path.open("ab") as handle:
            handle.write(longer[split:])
        completed2 = self.stop()
        self.assertEqual(completed2.returncode, 2, completed2.stderr)
        self.assertIn("New recovery activity for this session was recorded while feedback is paused",
                      completed2.stderr)
        self.assertEqual(json.loads(cursor.read_text())["paused"]["observed_offset"], len(prefix) + len(longer))
        self.assertEqual(self.resync(cursor_id).returncode, 0)

    def test_mid_record_offset_is_rejected_without_skipping_or_upgrading(self):
        import hashlib

        audit_path = Path(self.root, ".agent-trash/audit.jsonl")
        audit_path.parent.mkdir()
        record = (json.dumps({
            "session": audit.correlation_id("test-session"),
            "event": "enforce-proceed",
            "compensations": [{"strategy": "relocate", "txid": "20261224-123456-00000001",
                               "status": "complete", "moved": 1}],
        }) + "\n").encode("utf-8")
        audit_path.write_bytes(record)
        self.assertEqual(self.stop().returncode, 2)
        cursor = self.cursor_file()
        st = audit_path.stat()
        mid = len(record) // 2
        self.assertNotEqual(record[mid - 1:mid], b"\n")

        # Same-device legacy cursor pointing mid-record must fail closed without upgrading.
        legacy_mid = json.dumps({"device": st.st_dev, "inode": st.st_ino, "offset": mid})
        cursor.write_text(legacy_mid)
        res = self.stop()
        self.assertEqual(res.returncode, 2)
        self.assertIn("Recovery feedback unavailable", res.stderr)
        self.assertEqual(cursor.read_text(), legacy_mid)

        # Even a v2 cursor with matching digest at a mid-record offset must fail closed.
        v2_mid = json.dumps({
            "device": st.st_dev, "inode": st.st_ino, "offset": mid,
            "tail_bytes": mid, "tail_sha256": hashlib.sha256(record[:mid]).hexdigest(),
        })
        cursor.write_text(v2_mid)
        res_v2 = self.stop()
        self.assertEqual(res_v2.returncode, 2)
        self.assertIn("Recovery feedback unavailable", res_v2.stderr)
        self.assertEqual(cursor.read_text(), v2_mid)

        # A paused cursor whose observed_offset lands mid-record must also fail closed.
        scope_hash = hashlib.sha256(json.dumps([
            os.path.realpath(self.root),
            str(Path(self.root, ".agent-trash").resolve()),
        ]).encode("utf-8")).hexdigest()
        paused_mid = json.dumps({
            "device": st.st_dev + 1, "inode": st.st_ino, "offset": len(record),
            "paused": {"reason": "legacy_device_drift", "scope": scope_hash,
                       "observed_device": st.st_dev, "observed_offset": mid},
        })
        cursor.write_text(paused_mid)
        res_paused = self.stop()
        self.assertEqual(res_paused.returncode, 2)
        self.assertIn("Recovery feedback unavailable", res_paused.stderr)
        self.assertEqual(cursor.read_text(), paused_mid)

    def test_non_string_paused_reason_fails_closed_without_traceback(self):
        import hashlib

        self.write("file.txt")
        self.assertEqual(self.preserve("rm file.txt").returncode, 0)
        self.assertEqual(self.stop().returncode, 2)
        cursor = self.cursor_file()
        audit_path = Path(self.root, ".agent-trash/audit.jsonl")
        st = audit_path.stat()
        scope_hash = hashlib.sha256(json.dumps([
            os.path.realpath(self.root),
            str(Path(self.root, ".agent-trash").resolve()),
        ]).encode("utf-8")).hexdigest()
        for bad_reason in ([], {"kind": "tail_mismatch"}, 123, True, None):
            with self.subTest(bad_reason=bad_reason):
                raw = json.dumps({
                    "device": st.st_dev + 1, "inode": st.st_ino, "offset": st.st_size,
                    "paused": {"reason": bad_reason, "scope": scope_hash,
                               "observed_device": st.st_dev, "observed_offset": st.st_size},
                })
                cursor.write_text(raw)
                stop_res = self.stop()
                self.assertEqual(stop_res.returncode, 2)
                self.assertIn("Recovery feedback unavailable", stop_res.stderr)
                self.assertNotIn("Traceback", stop_res.stderr)
                self.assertNotIn("TypeError", stop_res.stderr)
                self.assertEqual(cursor.read_text(), raw)
                resync_res = self.resync(cursor.stem)
                self.assertEqual(resync_res.returncode, 1)
                self.assertIn("Cursor resync failed", resync_res.stderr)
                self.assertNotIn("Traceback", resync_res.stderr)
                self.assertNotIn("TypeError", resync_res.stderr)
                self.assertEqual(cursor.read_text(), raw)

    def test_incomplete_audit_append_is_not_acknowledged(self):
        self.write("file.txt")
        self.assertEqual(self.preserve("rm file.txt").returncode, 0)
        path = Path(self.root, ".agent-trash/audit.jsonl")
        lines = path.read_bytes().splitlines(keepends=True)
        self.assertIn(b'"enforce-proceed"', lines[-1])
        split = len(lines[-1]) // 2
        path.write_bytes(b"".join(lines[:-1]) + lines[-1][:split])
        self.assertEqual(self.stop().returncode, 0)
        with path.open("ab") as output:
            output.write(lines[-1][split:])
        self.assertEqual(self.stop().returncode, 2)
        self.assertEqual(self.stop().returncode, 0)

    def test_cursor_symlink_is_not_followed(self):
        self.write("file.txt")
        self.assertEqual(self.preserve("rm file.txt").returncode, 0)
        self.assertEqual(self.stop().returncode, 2)
        cursor, = (Path(self.home.name) / "agent-guard-feedback").glob("*.json")
        cursor.rename(cursor.with_suffix(".saved"))
        target = Path(self.home.name) / "untouched.txt"
        target.write_text("do not overwrite")
        cursor.symlink_to(target)
        result = self.stop()
        self.assertEqual(result.returncode, 2)
        self.assertIn("feedback unavailable", result.stderr)
        self.assertEqual(target.read_text(), "do not overwrite")

    def test_projected_audit_does_not_copy_free_text(self):
        path = Path(self.root, ".agent-trash/audit.jsonl")
        path.parent.mkdir()
        record = {"session": audit.correlation_id("test-session"), "event": "enforce-proceed",
                  "command": "private_command", "error": "private_error",
                  "compensations": [{"strategy": "relocate", "txid": "private_txid",
                                     "status": "private_status", "moved": "private_count"}]}
        path.write_text(json.dumps(record) + "\n")
        result = self.stop()
        self.assertEqual((result.returncode, result.stdout + result.stderr), (0, ""))

    def test_bridge_dispatches_stop_and_maps_python_startup_failure(self):
        shell = shutil.which("sh")
        if not shell:
            self.skipTest("POSIX sh unavailable")
        payload = json.dumps({"hook_event_name": "Stop", "cwd": self.root,
                              "session_id": "test-session", "stop_hook_active": False})
        for interpreter, expected in [(sys.executable, 0), (str(Path(self.root) / "missing-python"), 2)]:
            result = subprocess.run([shell, str(BRIDGE), interpreter, "--stop-feedback"],
                                    input=payload, cwd=self.root, env=self.env,
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, expected, result.stderr)
        result = subprocess.run([shell, str(BRIDGE), sys.executable, "--unknown"],
                                input=payload, cwd=self.root, env=self.env,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 2)
        self.assertIn("unknown option", result.stderr)


if __name__ == "__main__":
    unittest.main()
