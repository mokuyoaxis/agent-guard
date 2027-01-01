"""Synthetic Claude settings snapshots. No host or user settings required."""

import io
import json
import shlex
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import doctor


def hooks(command, matcher="Bash", **options):
    handler = {"type": "command", "command": command, "onFailure": "block", **options}
    group = {"matcher": matcher, "hooks": [handler]}
    return {"hooks": {"PreToolUse": [group]}}


class ClaudeSettingsTests(unittest.TestCase):
    def setUp(self):
        shell = shutil.which("sh")
        if not shell:
            self.skipTest("POSIX sh unavailable")
        self.command = shlex.join([shell, str(doctor.CLAUDE_BRIDGE), sys.executable])
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "shared settings.json"
        self.path.write_text(json.dumps(hooks(self.command)), encoding="utf-8")
        self.sources = {"user": {}, "project": self.path, "local": {}, "cli": {}, "managed": {}}

    def diagnose(self, version="2.1.353", **options):
        report = doctor._diagnose_claude_layers(self.sources, version, **options)
        self.assertEqual(report["host_interception"], "UNVERIFIED")
        return report

    def cli(self, *options, code=0, human=False):
        args = ["claude", "--layers", "--layer", f"project={self.path}", *options]
        if not human:
            args.append("--json")
        output = io.StringIO()
        with redirect_stdout(output), patch("doctor.subprocess.run", side_effect=AssertionError):
            self.assertEqual(doctor.main(args), code, output.getvalue())
        return output.getvalue() if human else json.loads(output.getvalue())

    def test_cli_versioned_snapshot_and_user_opt_out(self):
        user = self.path.with_name("user=1.json")
        user.write_text('{"disableAllHooks": true}', encoding="utf-8")
        project = {**hooks(self.command), "disableAllHooks": False}
        self.path.write_text(json.dumps(project), encoding="utf-8")
        options = ["--layer", f"user={user}", "--empty-layers", "local,cli,managed", "--claude-version"]
        self.assertEqual(self.cli(*options, "2.1.332")["status"], "CONFIGURED")
        report = self.cli(*options, "2.1.353")
        self.assertEqual(report["status"], "USER_DISABLED")
        self.assertEqual(report["handlers"][0]["suppressed_by"], "user.disableAllHooks")
        self.assertEqual(report["host_interception"], "UNVERIFIED")
        self.assertEqual(self.cli(*options, "2.1.354")["status"], "USER_DISABLED")
        self.assertEqual(self.cli(*options, "2.1.355", code=1)["status"], "UNVERIFIED")
        text = self.cli(*options, "2.1.353", human=True)
        self.assertIn("Suppressed by: user.disableAllHooks", text)
        self.assertIn(str(self.path), text)

    def test_cli_incomplete_and_excluded_sources(self):
        options = ["--setting-sources", "project", "--empty-layers", "cli"]
        report = self.cli(*options, code=1)
        self.assertEqual(report["unknown_sources"], ["managed"])
        self.assertEqual(report["problems"][0]["error"], "unknown_version")
        self.assertEqual(report["dependencies"]["status"], "NOT_CHECKED")
        missing = self.path.with_name("missing.json")
        options += ["--claude-version", "2.1.332", "--layer", f"user={missing}"]
        report = self.cli(*options, "--layer", f"managed={missing}", code=1)
        self.assertNotIn("user", report["sources"])
        self.assertEqual(report["problems"], [
            {"source": "managed", "file": str(missing), "error": "unreadable"}])
        self.assertEqual(self.cli("--setting-sources", "", "--empty-layers", "cli,managed",
                                  code=1)["status"], "MISSING")

    def test_cli_no_config_content_in_either_format(self):
        options = ["--claude-version", "2.1.332", "--empty-layers", "user,local,cli,managed"]
        config = hooks("hook_bridge.sh PRIVATE_TOKEN", **{"if": "PRIVATE_FILTER"})
        self.path.write_text(json.dumps(config), encoding="utf-8")
        report = self.cli(*options, code=1)
        self.assertEqual(report["status"], "INVALID")
        self.assertEqual(report["handlers"][0]["issues"], ["if", "command"])
        self.assertNotIn("PRIVATE", json.dumps(report))
        self.assertNotIn("PRIVATE", self.cli(*options, human=True, code=1))
        self.path.write_text('{"PRIVATE":', encoding="utf-8")
        report = self.cli(*options, code=1)
        self.assertEqual(report["problems"][0]["error"], "invalid_json")
        self.assertNotIn("PRIVATE", json.dumps(report))

    def test_cli_independent_dependency_warning(self):
        directory = self.path.parent / "fastmcp-3.4.16.dist-info"
        directory.mkdir()
        (directory / "METADATA").write_text("Name: fastmcp\nVersion: 3.4.16\n", encoding="utf-8")
        options = ["--claude-version", "2.1.332", "--empty-layers", "user,local,cli,managed"]
        report = self.cli(*options, "--site-packages", str(directory.parent), code=1)
        self.assertEqual(report["status"], "CONFIGURED")
        self.assertEqual(report["dependencies"]["status"], "WARN")
        self.assertEqual(report["hook_audit"]["status"], "NO_MATCH")

    def test_cli_invalid_combinations(self):
        for options in (["--layer", "user=x"], ["--layers", "--config", "x"],
                        ["--layers", "--probe"], ["--layers", "--write-baseline", "x"],
                        ["--layers", "--live-sentinel"], ["--layers", "--check-drift"],
                        ["--layers", "--layer", "user=x", "--empty-layers", "user"],
                        ["--layers", "--layer", 'cli={"PRIVATE":true}'],
                        ["--layers", "--setting-sources", "managed"],
                        ["--layers", "--claude-version", "PRIVATE"]):
            with self.subTest(options=options), redirect_stderr(io.StringIO()) as err:
                with self.assertRaises(SystemExit) as exc:
                    doctor.main(["claude", *options])
                self.assertEqual(exc.exception.code, 2)
                self.assertNotIn("PRIVATE", err.getvalue())

    def test_versioned_switch_in_both_directions(self):
        for value in (True, False):
            self.sources["user"] = {"disableAllHooks": value}
            project = hooks(self.command)
            project["disableAllHooks"] = not value
            self.path.write_text(json.dumps(project), encoding="utf-8")
            old = self.diagnose("2.1.332")
            self.assertEqual(old["status"], "CONFIGURED" if value else "DISABLED")
            self.assertEqual(old["disable_chain"][0]["file"], str(self.path))
            for version in ("2.1.353", "2.1.354"):
                new = self.diagnose(version)
                winner = "user" if value else "project"
                self.assertEqual(new["status"], "USER_DISABLED" if value else "DISABLED")
                self.assertEqual(new["disable_chain"][0]["source"], winner)
                self.assertEqual(new["handlers"][0]["suppressed_by"], winner + ".disableAllHooks")
                self.assertEqual(new["problems"], [])
            self.assertEqual(self.diagnose("2.1.999")["status"], "UNVERIFIED")

    def test_higher_layers_and_exclusions(self):
        for layer, value in zip(("user", "project", "local", "cli", "managed"),
                                (True, False, True, False, True)):
            self.sources[layer] = {"disableAllHooks": value}
        self.sources["project"].update(hooks(self.command))
        report = self.diagnose()
        self.assertEqual([x["source"] for x in report["disable_chain"]],
                         ["managed", "cli", "local", "user", "project"])
        self.assertEqual(report["status"], "DISABLED")
        self.sources["managed"] = {}
        # No order profile, but CLI overrides the disputed pair on both profiles.
        self.assertEqual(self.diagnose("2.1.999")["status"], "CONFIGURED")
        self.sources["cli"] = {}
        self.assertEqual(self.diagnose()["status"], "DISABLED")
        self.assertEqual(self.diagnose(setting_sources=("project",))["status"], "CONFIGURED")
        self.assertEqual(self.diagnose(setting_sources=())["handlers"], [])

    def test_managed_only_preserves_managed_hook(self):
        self.sources["managed"] = {"allowManagedHooksOnly": True}
        report = self.diagnose()
        self.assertEqual(report["status"], "MISSING")
        self.assertEqual(report["handlers"][0]["suppressed_by"], "managed.allowManagedHooksOnly")
        self.sources["user"] = {"disableAllHooks": True}
        self.assertEqual(self.diagnose()["status"], "MISSING")
        self.sources["managed"].update(hooks(self.command))
        self.assertEqual(self.diagnose()["status"], "CONFIGURED")
        del self.sources["managed"]["allowManagedHooksOnly"]
        self.assertEqual(self.diagnose()["status"], "CONFIGURED")
        self.sources["managed"]["disableAllHooks"] = True
        self.assertEqual(self.diagnose()["status"], "DISABLED")

    def test_merge_duplicate_and_redirection(self):
        self.sources["local"] = hooks("unrelated")
        self.assertEqual(self.diagnose()["status"], "CONFIGURED")
        self.sources["cli"] = hooks(self.command)
        report = self.diagnose()
        self.assertEqual(report["status"], "AMBIGUOUS")
        self.assertEqual({h["source"] for h in report["handlers"]}, {"project", "cli"})
        self.sources["cli"] = hooks("/bin/sh /secret/hook_bridge.sh /secret/token", "Edit")
        report = self.diagnose()
        cli = next(h for h in report["handlers"] if h["source"] == "cli")
        self.assertEqual(cli["key"], "hooks.PreToolUse[0].hooks[0]")
        self.assertIn("matcher", cli["issues"])
        self.assertIn("command", cli["issues"])
        self.assertNotIn("secret", json.dumps(report))

    def test_synchronous_failure_policy(self):
        for options in ({"async": True}, {"asyncRewake": True}, {"if": "private"},
                        {"onFailure": "continue"}, {"type": "http"}):
            self.sources["project"] = hooks(self.command, **options)
            report = self.diagnose()
            self.assertEqual(report["status"], "INVALID")
            self.assertNotIn("private", json.dumps(report))
        self.sources["project"] = hooks(self.command)
        del self.sources["project"]["hooks"]["PreToolUse"][0]["hooks"][0]["onFailure"]
        self.assertIn("onFailure", self.diagnose()["handlers"][0]["issues"])

    def test_failure_policy_changes_drift_fingerprint(self):
        before = doctor._check_claude_config(self.path)[2]
        self.path.write_text(json.dumps(hooks(self.command, onFailure="continue")), encoding="utf-8")
        after = doctor._check_claude_config(self.path)[2]
        self.assertIsNotNone(before)
        self.assertIsNotNone(after)
        self.assertNotEqual(before, after)

    def test_failure_policy_support_is_separate_from_precedence(self):
        for version, reason in ((None, "unknown_version"), ("unknown", "unknown_version"),
                                ("2.1.294", "unsupported_version")):
            report = self.diagnose(version)
            self.assertEqual(report["status"], "UNVERIFIED")
            self.assertIn({"key": "onFailure", "error": reason}, report["problems"])
        self.assertEqual(self.diagnose("2.1.295")["status"], "CONFIGURED")

    def test_attribution_requires_evidence_even_when_both_layers_disable(self):
        self.sources["user"] = {"disableAllHooks": True}
        self.path.write_text('{"disableAllHooks": true}', encoding="utf-8")
        self.sources["local"] = hooks(self.command)
        report = self.diagnose("2.1.355")
        self.assertEqual(report["status"], "UNVERIFIED")
        self.assertEqual(report["problems"][0]["error"], "unverified_precedence")
        self.assertNotIn("suppressed_by", report["handlers"][0])

    def test_managed_policy_file_and_excluded_invalid_source(self):
        policy = self.path.with_name("managed-settings.json")
        policy.write_text('{"allowManagedHooksOnly": true}', encoding="utf-8")
        self.sources["managed"] = policy
        self.sources["user"] = self.path.with_name("not-read.json")
        report = self.diagnose(setting_sources=("project", "local"))
        self.assertEqual(report["sources"]["managed"]["file"], str(policy))
        self.assertNotIn("user", report["sources"])
        self.assertEqual(report["handlers"][0]["file"], str(self.path))
        self.assertEqual(report["status"], "MISSING")

    def test_incomplete_or_invalid_input(self):
        del self.sources["managed"]
        self.assertEqual(self.diagnose()["unknown_sources"], ["managed"])
        self.assertEqual(self.diagnose()["status"], "UNVERIFIED")
        for bad in ({"disableAllHooks": 1}, {"hooks": []}, {"hooks": {"PreToolUse": [1]}},
                    {"allowManagedHooksOnly": "true"}):
            self.sources["managed"] = bad
            self.assertEqual(self.diagnose()["status"], "UNVERIFIED")
        self.sources["managed"] = {}
        self.path.write_text("{private", encoding="utf-8")
        report = self.diagnose()
        self.assertEqual(report["problems"][0]["file"], str(self.path))
        self.assertNotIn("private", json.dumps(report))
        self.sources["project"] = self.path.with_name("missing.json")
        self.assertEqual(self.diagnose()["status"], "UNVERIFIED")
