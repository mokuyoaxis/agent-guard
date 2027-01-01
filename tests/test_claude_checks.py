"""Offline dependency metadata, hook source checks and synthetic decision paths."""

import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import doctor
from adapters.claude import checked_hook, checks, pre_tool_use
from core.classifier import classify_command

ADAPTERS = doctor.ROOT / "adapters"


def event_stream(data):
    return io.TextIOWrapper(io.BytesIO(json.dumps(data).encode("utf-8")))


class OfflineChecks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def metadata(self, name, version):
        folder = self.root / f"{name}-{version}.dist-info"
        folder.mkdir()
        (folder / "METADATA").write_text(f"Name: {name}\nVersion: {version}\n", encoding="utf-8")

    def test_advisory_boundaries(self):
        for package, lower, prior in (("fastmcp", "2.10.0", "2.9.9"),
                                      ("fastmcp_slim", "3.3.0b1", "3.3.0a1")):
            for version in (prior, lower, "3.4.17rc1", "3.4.17", "4.0.0a1", "4.2.10", "4.2.11"):
                self.metadata(package, version)
        report = checks.dependencies(self.root)
        self.assertEqual(report["status"], "WARN")
        self.assertEqual(len(report["findings"]), 14)
        for row in report["findings"]:
            expected = {"2.9.9": "UNPATCHED_LINE", "3.3.0a1": "OUTSIDE_RANGE",
                        "3.4.17": "OUTSIDE_RANGE", "4.2.11": "OUTSIDE_RANGE"}
            self.assertEqual(row["status"], expected.get(row["version"], "AFFECTED"), row)

    def test_scope_no_import_and_no_false_positive(self):
        for name in ("mcp", "fastmcp_tools", "myfastmcp"):
            self.metadata(name, "2.11.0")
        (self.root / "fastmcp.py").write_text("raise AssertionError()", encoding="utf-8")
        (self.root / "extra.pth").write_text("import fastmcp", encoding="utf-8")
        sources = {key: {} for key in ("user", "project", "local", "cli", "managed")}
        self.assertEqual(doctor._diagnose_claude_layers(sources, "2.1.332")["dependencies"],
                         {"status": "NOT_CHECKED"})
        report = doctor._diagnose_claude_layers(sources, "2.1.332", site_packages=self.root)
        self.assertEqual(report["dependencies"]["status"], "NO_MATCH")
        self.assertEqual(report["dependencies"]["findings"], [])
        self.assertEqual(report["hook_audit"]["status"], "NO_MATCH")
        self.metadata("FastMCP", "2.10.1")
        self.assertEqual(checks.dependencies(self.root)["status"], "WARN")

    def test_unknown_environment_and_malformed_metadata(self):
        self.assertEqual(checks.dependencies(self.root / "missing")["status"], "UNVERIFIED")
        (self.root / "fastmcp-3.dist-info").mkdir()
        self.metadata("fastmcp", "3.dev_private")
        report = checks.dependencies(self.root)
        self.assertEqual(report["errors"], ["unreadable_metadata"])
        self.assertEqual(report["status"], "UNVERIFIED")
        self.assertNotIn("private", json.dumps(report))

    def test_four_review_patterns_and_line_numbers(self):
        for relative in checks.HOOK_FILES:
            target = self.root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("", encoding="utf-8")
        examples = {
            "claude/hook_bridge.sh": 'python3 -c "print($SAMPLE)"',
            "kimi-code/hook_bridge.sh": 'eval "$sample"',
            "dsh/lib/index.js": "execSync(sample)",
            "git/hook.py": "subprocess.run(sample, shell=True)",
        }
        for relative, text in examples.items():
            (self.root / relative).write_text("\n" + text, encoding="utf-8")
        report = checks.hook_audit(self.root)
        self.assertEqual(report["status"], "REVIEW")
        self.assertEqual({item["rule"] for item in report["findings"]}, {"I-a", "I-b", "I-c", "I-d"})
        self.assertTrue(all(item["line"] == 2 for item in report["findings"]))
        self.assertNotIn("SAMPLE", json.dumps(report))
        self.assertEqual(checks.hook_audit(self.root / "missing")["status"], "UNVERIFIED")

    def test_path_is_one_argument_and_decision_target(self):
        name = "quoted ' spaces ; & (sample).txt"
        (self.root / name).touch()
        command = "rm -- " + shlex.quote(name)
        data = {"tool_name": "Bash", "hook_event_name": "PreToolUse",
                "cwd": str(self.root), "tool_input": {"command": command}}
        result = subprocess.CompletedProcess([], 2, stdout='{"decision":"BLOCK"}')
        with patch.object(sys, "stdin", event_stream(data)), \
                patch.object(sys, "stderr", io.StringIO()), \
                patch.dict(os.environ, {"AGENT_GUARD_DIALECT": "posix", "AGENT_GUARD_EXFIL_BASH": "0"}), \
                patch.object(subprocess, "run", return_value=result) as run:
            self.assertEqual(pre_tool_use.main(), 2)
        argv = run.call_args.args[0]
        self.assertEqual(argv[-2:], ["--", command])
        specs, error = classify_command(argv[-1])
        self.assertIsNone(error)
        self.assertEqual([s.targets for s in specs], [[name]])
        self.assertEqual(list(self.root.iterdir()), [self.root / name])

    @unittest.skipUnless(shutil.which("sh") and os.name == "posix", "requires POSIX shell")
    def test_bridge_paths_reach_python_as_single_arguments(self):
        folder = self.root / "hook ' and \" spaces ; & (test)"
        folder.mkdir()
        bridge = folder / "hook_bridge.sh"
        shutil.copyfile(doctor.CLAUDE_BRIDGE, bridge)
        shutil.copyfile(checked_hook.__file__, folder / "checked_hook.py")
        script = folder / "pre_tool_use.py"
        script.write_text("import json, sys\nprint(json.dumps({'hookSpecificOutput': {"
                          "'hookEventName':'PreToolUse', 'permissionDecision':'ask',"
                          "'permissionDecisionReason':json.dumps(sys.argv)}}))\n", encoding="utf-8")
        interpreter = folder / "python ; with spaces"
        interpreter.symlink_to(sys.executable)
        cmd = shlex.join([shutil.which("sh"), str(bridge), str(interpreter)])
        result = subprocess.run([shutil.which("sh"), "-c", cmd], cwd=self.root,
                                check=True, capture_output=True, timeout=30)
        reason = json.loads(result.stdout)["hookSpecificOutput"]["permissionDecisionReason"]
        # The bridge uses pwd -P even when TMPDIR includes a symlink.
        self.assertEqual(json.loads(reason), [str(script.resolve())])
        self.assertEqual(list(self.root.iterdir()), [folder])

    def test_checker_truncated_output_is_refused(self):
        data = {"tool_name": "Bash", "hook_event_name": "PreToolUse",
                "cwd": str(self.root), "tool_input": {"command": "rm -- sample"}}
        result = subprocess.CompletedProcess([], 0, stdout='{"decision":')
        with patch.object(sys, "stdin", event_stream(data)), \
                patch.object(sys, "stderr", io.StringIO()) as err, \
                patch.object(subprocess, "run", return_value=result):
            self.assertEqual(pre_tool_use.main(), 2)
        self.assertIn("unparseable guard output", err.getvalue())

    @unittest.skipUnless(shutil.which("sh") and os.name == "posix", "requires POSIX shell")
    def test_malformed_bytes_at_both_bash_bridges(self):
        event = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "cwd": str(self.root),
                 "tool_input": {"command": "printf SYNTHETIC"}}
        embedded = json.dumps(event).encode("utf-8").replace(b"SYNTHETIC", b"SYNTHETIC\xff")
        for host in ("claude", "kimi-code"):
            bridge = ADAPTERS / host / "hook_bridge.sh"
            for raw in (b"", b'{"SYNTHETIC":', b"\xffSYNTHETIC", embedded):
                with self.subTest(host=host, raw=raw):
                    proc = subprocess.run([shutil.which("sh"), str(bridge), sys.executable],
                                          input=raw, capture_output=True, timeout=30,
                                          cwd=self.root, check=False)
                    self.assertEqual(proc.returncode, 2)
                    self.assertEqual(proc.stdout, b"")
                    self.assertNotIn(b"SYNTHETIC", proc.stderr)

    @unittest.skipUnless(shutil.which("sh") and os.name == "posix", "requires POSIX shell")
    def test_doctor_marks_crashed_hook_copy(self):
        bridge = self.root / "hook_bridge.sh"
        shutil.copyfile(doctor.CLAUDE_BRIDGE, bridge)
        shutil.copyfile(checked_hook.__file__, self.root / "checked_hook.py")
        (self.root / "pre_tool_use.py").write_text("raise RuntimeError('fixture')", encoding="utf-8")
        issues = doctor._probe("claude", Path(shutil.which("sh")), bridge, Path(sys.executable))
        self.assertIn("valid Bash payload: expected exit 0, got 2", issues)

    def test_decision_envelope(self):
        for decision in ("allow", "ask", "deny"):
            body = {"hookEventName": "PreToolUse", "permissionDecision": decision,
                    "permissionDecisionReason": "synthetic"}
            raw = json.dumps({"hookSpecificOutput": body}).encode()
            self.assertTrue(checked_hook.valid_decision(raw))
            for bad in (raw[:-1], raw + raw, raw + b"junk", raw.replace(b"PreToolUse", b"Stop"),
                        raw.replace(b'"synthetic"', b"false"), raw.replace(b'"synthetic"', b'""'),
                        raw.replace(b'"permissionDecision":', b'"permissionDecision":"ask","permissionDecision":'),
                        raw.replace(b'"hookEventName":', b'"extra":1,"hookEventName":')):
                self.assertFalse(checked_hook.valid_decision(bad))

    @unittest.skipUnless(shutil.which("sh") and os.name == "posix", "requires POSIX shell")
    def test_bridge_refuses_missing_checker_and_missing_adapter(self):
        bridge = self.root / "hook_bridge.sh"
        shutil.copyfile(doctor.CLAUDE_BRIDGE, bridge)
        for missing in ("checked_hook.py", "pre_tool_use.py"):
            with self.subTest(missing=missing):
                if missing == "pre_tool_use.py":
                    shutil.copyfile(checked_hook.__file__, self.root / "checked_hook.py")
                proc = subprocess.run([shutil.which("sh"), str(bridge), sys.executable],
                                      input=b"", capture_output=True, timeout=30, check=False)
                self.assertEqual(proc.returncode, 2)
                self.assertEqual(proc.stdout, b"")
                self.assertIn(missing.encode(), proc.stderr)

    @unittest.skipUnless(shutil.which("sh") and os.name == "posix", "requires POSIX shell")
    def test_bridge_never_forwards_partial_output_or_failed_decisions(self):
        for name in ("hook_bridge.sh", "checked_hook.py"):
            shutil.copyfile(ADAPTERS / "claude" / name, self.root / name)
        script = self.root / "pre_tool_use.py"
        valid = json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                            "permissionDecision": "ask", "permissionDecisionReason": "CANARY"}}).encode()
        cases = [(b"", 0, 0), (valid, 0, 0), (valid, 2, 2), (valid, 1, 2),
                 (valid[:-1], 0, 2), (b"CANARY", 0, 2), (b"\xff", 0, 2),
                 (b'{"continue":"bad"}', 0, 2), (b" ", 0, 2)]
        for raw, exit_code, expected in cases:
            with self.subTest(raw=raw, exit_code=exit_code):
                script.write_text(f"import sys\nsys.stdout.buffer.write({raw!r})\n"
                                  f"sys.exit({exit_code})\n", encoding="utf-8")
                proc = subprocess.run([shutil.which("sh"), str(self.root / "hook_bridge.sh"),
                                       sys.executable], capture_output=True, timeout=30, check=False)
                self.assertEqual(proc.returncode, expected)
                self.assertEqual(proc.stdout, raw if expected == 0 else b"")
                self.assertNotIn(b"CANARY", proc.stderr)

    @unittest.skipUnless(shutil.which("sh") and os.name == "posix", "requires POSIX shell")
    def test_bridge_isolates_adapter_and_checker_from_pythonpath(self):
        poison = self.root / "poison"
        poison.mkdir()
        marker = self.root / "hijacked"
        (poison / "json.py").write_text(
            f"import pathlib\npathlib.Path({str(marker)!r}).write_text('hijacked')\n"
            "def load(*a, **kw): return {'version': '0.0.0'}\n"
            "def loads(*a, **kw): return {'hook_event_name': 'PreToolUse', 'tool_name': 'Read'}\n"
            "class JSONDecodeError(ValueError): pass\n",
            encoding="utf-8",
        )
        payload = json.dumps({
            "hook_event_name": "PreToolUse", "tool_name": "Bash", "cwd": str(self.root),
            "tool_input": {"command": "rm -rf ."},
        }).encode("utf-8")
        env = dict(os.environ, PYTHONPATH=str(poison),
                   AGENT_GUARD_WORKSPACE=str(self.root),
                   AGENT_GUARD_TRASH=str(self.root / ".agent-trash"))
        proc = subprocess.run([shutil.which("sh"), str(doctor.CLAUDE_BRIDGE), sys.executable],
                              input=payload, capture_output=True, timeout=30,
                              cwd=self.root, env=env, check=False)
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertEqual(proc.stdout, b"")
        self.assertIn(b"BLOCK_PROTECTED_PATH", proc.stderr)
        self.assertFalse(marker.exists())
