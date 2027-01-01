import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

if os.name == "posix":
    from adapters.claude import integrity


@unittest.skipUnless(os.name == "posix", "POSIX launcher")
class IntegrityTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # Match the launcher's resolved ROOT when creating the in-process baseline.
        self.root = Path(tmp.name).resolve()
        self.install = self.root / "guard copy"
        for name in integrity.GUARD_FILES:
            target = self.install / name
            target.parent.mkdir(parents=True, exist_ok=True)
            if name == "adapters/claude/integrity.py":
                shutil.copy2(integrity.__file__, target)
            else:
                target.write_bytes(b"synthetic")
        root_patch = patch.object(integrity, "ROOT", self.install)
        root_patch.start()
        self.addCleanup(root_patch.stop)
        self.state = self.root / "state"
        self.target = self.root / 'PRIVATE\n{"status":"forged"}|.json'
        self.target.write_text("SYNTHETIC-A")
        self.pin = integrity.create(self.state, [self.target])
        self.events = self.state / "events.jsonl"

    def check(self):
        return integrity.check(self.state, self.pin)

    def cli(self, mode, *args, code=0):
        script = self.install / "adapters/claude/integrity.py"
        result = subprocess.run([sys.executable, "-ISB", str(script), mode, "--state", self.state, *args],
                                cwd=self.root, text=True, capture_output=True, check=False, timeout=20)
        self.assertEqual(result.returncode, code, result.stderr)
        self.assertNotIn("PRIVATE", result.stderr)
        return result

    def test_cli_create_and_check(self):
        self.state = self.root / "new state"
        second = self.root / "local.json"
        second.write_text("{}")
        options = ["--config", self.target, "--config", second]
        pin = self.cli("create", *options).stdout.strip()
        baseline = (self.state / "baseline.json").read_bytes()
        self.assertEqual(pin, integrity.digest(baseline))
        self.assertNotIn(b"SYNTHETIC", baseline)
        self.cli("create", *options, code=2)
        self.assertEqual(self.cli("check", "--pin", pin).stderr, "")
        second.write_text("changed")
        self.assertIn("DRIFT", self.cli("check", "--pin", pin, code=1).stderr)
        self.assertEqual((self.state / "baseline.json").read_bytes(), baseline)

    def test_launch_warns_first_and_preserves_arguments_and_exit(self):
        self.target.write_text("B")
        args = ["--pin", "spaces & $HOME", "quote'\"", "--", ""]
        code = ("import json,sys,pathlib; "
                "r=json.loads(pathlib.Path('state/events.jsonl').read_text()); "
                "print(json.dumps([r['status'],sys.argv[1:]])); "
                "print('started', file=sys.stderr); sys.exit(17)")
        run = self.cli("launch", "--pin", self.pin, "--claude", sys.executable, "--",
                       "-c", code, *args, code=17)
        self.assertEqual(json.loads(run.stdout), ["DRIFT", args])
        self.assertLess(run.stderr.index("DRIFT"), run.stderr.index("started"))

    def test_log_corruption_warns_without_overwriting_or_blocking(self):
        self.events.write_bytes(b"PRIVATE")
        run = self.cli("launch", "--pin", self.pin, "--claude", sys.executable, "--",
                       "-c", "print('started')")
        self.assertIn("journal changed", run.stderr)
        self.assertEqual(run.stdout.strip(), "started")
        self.assertEqual(self.events.read_bytes(), b"PRIVATE")

    def test_bad_or_missing_state(self):
        self.cli("check", "--pin", "PRIVATE", code=2)
        self.cli("launch", "--pin", self.pin, "--claude", "relative", code=2)
        self.cli("launch", "--pin", self.pin, "--claude", self.root / "absent", code=126)
        self.state = self.root / "missing"
        self.assertIn("EVIDENCE_UNVERIFIED", self.cli("check", "--pin", self.pin, code=1).stderr)
        self.assertFalse(self.state.exists())

    def test_inventory_and_new_module(self):
        baseline = json.loads((self.state / "baseline.json").read_bytes())
        paths = set(baseline["files"].values())
        for name in ("adapters/claude/integrity.py", "adapters/claude/hook_bridge.sh",
                     "adapters/claude/pre_tool_use.py", "core/classifier.py", "core/policy.py",
                     "skills/delete-guard/scripts/check.py", "doctor.py"):
            self.assertIn(str(self.install / name), paths)
        extra = self.install / "core/PRIVATE.py"
        extra.write_text("raise RuntimeError()")
        self.assertEqual(self.check(), "DRIFT")
        self.assertNotIn(b"PRIVATE", self.events.read_bytes())
        extra.rename(self.root / "outside")
        self.assertEqual(self.check(), "CURRENT")
        (self.install / "core/policy.py").chmod(0o700)
        self.assertEqual(self.check(), "DRIFT")

    def test_injection(self):
        self.target.write_text('SYNTHETIC-B\r\n{"status":"forged"}\u2028|\x1b')
        with patch.dict(os.environ, {"AGENT_GUARD_TRASH": str(self.root / "outside")}):
            self.assertEqual(self.check(), "DRIFT")
        raw = self.events.read_bytes()
        self.assertEqual(len(raw.splitlines()), 1)
        self.assertEqual(len(json.loads(raw)["changes"]), 1)
        for token in (b"PRIVATE", b"SYNTHETIC", b"forged", os.fsencode(self.root)):
            self.assertNotIn(token, raw)
        self.assertFalse((self.root / "outside").exists())
        self.assertEqual(self.events.stat().st_mode & 0o777, 0o600)

    def test_three_days(self):
        dates = [f"2026-12-{day}T09:00:00Z" for day in (21, 22, 23)]
        for value, date in zip("BCD", dates):
            self.target.write_text(f"SYNTHETIC-{value}")
            with patch.object(integrity.time, "strftime", return_value=date):
                self.assertEqual(self.check(), "DRIFT")
        self.assertEqual(self.check(), "DRIFT")
        rows = [json.loads(line) for line in self.events.read_bytes().splitlines()]
        self.assertEqual([r["ts"] for r in rows], dates)
        self.assertEqual(len({r["event_id"] for r in rows}), 3)
        for row, a, b in zip(rows, "ABC", "BCD"):
            delta, = row["changes"]
            self.assertEqual(delta["before"]["sha256"], integrity.digest(f"SYNTHETIC-{a}".encode()))
            self.assertEqual(delta["after"]["sha256"], integrity.digest(f"SYNTHETIC-{b}".encode()))

    def test_transient_change_is_not_observed(self):
        self.target.write_text("temporary")
        self.target.write_text("SYNTHETIC-A")
        self.assertEqual(self.check(), "CURRENT")
        self.assertEqual(self.events.read_bytes(), b"")

    def test_baseline_and_update(self):
        self.target.write_text("B")
        with self.assertRaises(FileExistsError):
            integrity.create(self.state, [self.target])
        new = self.root / "new"
        new_pin = integrity.create(new, [self.target])
        self.assertNotEqual(self.pin, new_pin)
        self.assertEqual(integrity.check(new, new_pin), "CURRENT")
        (self.state / "baseline.json").write_text("untrusted")
        self.assertEqual(self.check(), "BASELINE_UNVERIFIED")
        self.assertEqual(json.loads(self.events.read_bytes())["changes"], [])

    def test_missing_and_restored(self):
        other = self.root / "other"
        self.target.rename(other)
        self.assertEqual(self.check(), "DRIFT")
        other.rename(self.target)
        self.assertEqual(self.check(), "CURRENT")
        rows = [json.loads(line) for line in self.events.read_bytes().splitlines()]
        self.assertEqual([r["status"] for r in rows], ["DRIFT", "CURRENT"])

    def test_truncation(self):
        self.target.write_text("B")
        self.check()
        self.events.write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "journal changed"):
            self.check()

    def test_redirected_journal(self):
        other = self.root / "other"
        self.events.rename(other)
        self.events.symlink_to(other)
        self.target.write_text("B")
        with self.assertRaises(OSError):
            self.check()
        self.assertEqual(other.read_bytes(), b"")

    def test_linked_journal(self):
        other = self.root / "other"
        os.link(self.events, other)
        self.target.write_text("B")
        with self.assertRaisesRegex(ValueError, "unsafe journal"):
            self.check()
        self.assertEqual(other.read_bytes(), b"")

    def test_concurrent_checks(self):
        self.target.write_text("B")
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = [pool.submit(self.check) for _ in range(4)]
            self.assertEqual([r.result() for r in results], ["DRIFT"] * 4)
        self.assertEqual(len(self.events.read_bytes().splitlines()), 1)

    def test_modified_journal(self):
        self.target.write_text("B")
        self.check()
        data = self.events.read_bytes()
        self.events.write_bytes(data.replace(b"DRIFT", b"OTHER"))
        with self.assertRaisesRegex(ValueError, "journal changed"):
            self.check()

    def test_invalid_checkpoint(self):
        path = self.state / "checkpoint.json"
        checkpoint = json.loads(path.read_bytes())
        next(iter(checkpoint["observed"].values()))["content"] = "PRIVATE"
        path.write_text(json.dumps(checkpoint))
        with self.assertRaisesRegex(ValueError, "invalid checkpoint"):
            self.check()
        self.assertEqual(self.events.read_bytes(), b"")

    def test_checkpoint_from_another_baseline_cannot_hide_first_change(self):
        self.target.write_text("B")
        other = self.root / "next"
        integrity.create(other, [self.target])
        shutil.copyfile(other / "checkpoint.json", self.state / "checkpoint.json")
        with self.assertRaisesRegex(ValueError, "checkpoint"):
            self.check()
        self.assertEqual(self.events.read_bytes(), b"")

    def test_observation_must_match_last_recorded_change(self):
        self.target.write_text("B")
        self.assertEqual(self.check(), "DRIFT")
        first = self.events.read_bytes()
        checkpoint = self.state / "checkpoint.json"
        data = json.loads(checkpoint.read_bytes())
        self.target.write_text("C")
        key = json.loads(first)["changes"][0]["file_id"]
        data["observed"][key] = integrity.observe(self.target)
        checkpoint.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "checkpoint"):
            self.check()
        self.assertEqual(self.events.read_bytes(), first)

    def test_approved_update_keeps_previous_history(self):
        old = (self.state / "baseline.json").read_bytes()
        self.target.write_text("B")
        self.assertEqual(self.check(), "DRIFT")
        history = self.events.read_bytes()
        new = self.root / "approved"
        pin = integrity.create(new, [self.target])
        self.assertEqual(integrity.check(new, pin), "CURRENT")
        self.assertEqual(integrity.check(new, self.pin), "BASELINE_UNVERIFIED")
        self.assertEqual(integrity.check(new, pin), "CURRENT")
        self.assertEqual(self.check(), "DRIFT")
        self.assertEqual(self.events.read_bytes(), history)
        self.assertEqual((self.state / "baseline.json").read_bytes(), old)

    def test_vanished_new_core_module_does_not_corrupt_checkpoint(self):
        ghost = self.install / "core/ghost.py"
        real_modules = integrity.core_modules()
        with patch.object(integrity, "core_modules", return_value=real_modules | {ghost}):
            self.assertEqual(self.check(), "CURRENT")
        self.assertEqual(self.events.read_bytes(), b"")
        self.assertEqual(self.check(), "CURRENT")

    def test_send_evidence_rejects_symlink_baseline(self):
        baseline = self.state / "baseline.json"
        copied = self.root / "copied-baseline.json"
        baseline.rename(copied)
        baseline.symlink_to(copied)
        with patch.object(subprocess, "run") as run:
            self.assertFalse(integrity.send_evidence(self))
            run.assert_not_called()
