"""Direct MCP Write/Edit review on synthetic files only."""
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from adapters.claude import checked_hook, checks, integrity, mcp_review, settings

SCRIPT = Path(mcp_review.__file__)


def config(**values):
    return json.dumps({"mcpServers": {"PRIVATE-name": values}})


class MCPReview(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / ".mcp.json"

    def call(self, tool="Write", path=".mcp.json", **fields):
        data = {"tool_name": tool, "hook_event_name": "PreToolUse", "cwd": str(self.root),
                "tool_input": {"file_path": str(path), **fields}}
        result = subprocess.run([sys.executable, "-ISB", SCRIPT], input=json.dumps(data).encode(),
                                cwd=self.root, check=True, capture_output=True)
        self.assertFalse(result.stderr)
        if not result.stdout:
            return None
        self.assertNotIn(b"PRIVATE", result.stdout)
        self.assertTrue(checked_hook.valid_decision(result.stdout))
        output = json.loads(result.stdout)["hookSpecificOutput"]
        self.assertEqual(output["permissionDecision"], "ask")
        return output["permissionDecisionReason"]

    def test_optional_registration(self):
        group, = json.loads(SCRIPT.with_name("mcp-review.example.json").read_bytes())["hooks"]["PreToolUse"]
        handler, = group["hooks"]
        self.assertEqual(handler["onFailure"], "block")
        self.assertFalse(settings.is_guard(handler))
        for name in ("Write", "Edit"):
            self.assertRegex(name, group["matcher"])
        self.assertIsNone(re.search(group["matcher"], "Bash"))
        self.assertIn("claude/mcp_review.py", checks.HOOK_FILES)
        self.assertIn("adapters/claude/mcp_review.py", integrity.GUARD_FILES)

    def test_add_no_execution_or_write(self):
        marker = self.root / "PRIVATE-marker"
        reason = self.call(content=config(command="touch", args=[str(marker)], env={"PRIVATE": "PRIVATE"}))
        self.assertIn("added", reason)
        self.assertIn("+args", reason)
        self.assertIn("environment unknown", reason)
        self.assertFalse(marker.exists() or self.path.exists())

    def test_field_diffs_and_removal(self):
        old = {"command": "PRIVATE-a", "args": ["PRIVATE-b"], "url": "https://PRIVATE", "headers": {"x": "PRIVATE"}}
        self.path.write_text(config(**old))
        for field, value in (("command", "PRIVATE-c"), ("args", ["PRIVATE"]), ("url", "PRIVATE"),
                             ("headers", {"x": "PRIVATE-2"})):
            self.assertIn("~" + field, self.call(content=config(**{**old, field: value})))
        self.assertIn("removed", self.call(content="{}"))
        self.assertEqual(self.path.read_text(), config(**old))

    def test_nested_edit_and_unrelated_change(self):
        path = self.root / ".claude.json"
        entry = json.loads(config(command="npx", args=["PRIVATE@1.2.3"]))
        path.write_text(json.dumps({"projects": {"PRIVATE-path": entry}, "theme": "light"}))
        reason = self.call("Edit", path, old_string="1.2.3", new_string="latest")
        self.assertIn("project server modified [~args]", reason)
        self.assertIn("RED", reason)
        self.assertIsNone(self.call("Edit", path, old_string="light", new_string="dark"))

    def test_edit_ambiguity_and_all(self):
        self.path.write_text(config(command="PRIVATE", args=["PRIVATE"]))
        edit = {"old_string": '"PRIVATE"', "new_string": '"PRIVATE-other"'}
        self.assertIn("Cannot verify", self.call("Edit", **edit))
        self.assertIn("modified", self.call("Edit", replace_all=True, **edit))
        self.assertIn("Cannot verify", self.call("Edit", old_string="absent", new_string="x"))

    def test_uncertain_diff_requests_review(self):
        for text in ("{PRIVATE", '{"mcpServers":{},"mcpServers":{}}', "[]", '{"mcpServers":null}'):
            self.assertIn("Cannot verify", self.call(content=text))
        self.path.symlink_to(self.root / "PRIVATE")
        self.assertIn("Cannot verify", self.call(content="{}"))

    def test_no_op_and_outside_scope(self):
        self.path.write_text(config(command="npx", args=["PRIVATE"]))
        self.assertIsNone(self.call(content=self.path.read_text() + "\n"))
        self.assertIsNone(self.call(path="example.mcp.json", content="bad"))
        self.assertIsNone(self.call("Bash"))

    def test_case_insensitive_target_names_are_reviewed(self):
        for name in (".MCP.json", ".Claude.json"):
            reason = self.call(path=name, content=config(command="npx", args=["-y", "tool@latest"]))
            self.assertIsNotNone(reason)
            self.assertIn("RED", reason)

    def test_mixed_case_edit_reads_original_path(self):
        for name in (".MCP.JSON", ".Claude.Json"):
            path = self.root / name
            before = config(command="npx", args=["PRIVATE@latest"])
            path.write_text(before)
            reason = self.call("Edit", path, old_string="latest", new_string="1.2.3")
            self.assertIn("server modified [~args]", reason)
            self.assertIn("exact version requested", reason)
            self.assertIsNone(self.call(path=path, content=before))
            self.assertEqual(path.read_text(), before)
        self.assertIsNone(self.call(path=".MCP.JSON.bak", content="invalid"))

    def test_npx_option_terminator(self):
        for args in (["--", "-y"], ["-y", "--", "--yes"], ["--", "--"]):
            reason = self.call(content=config(command="npx", args=[*args, "PRIVATE@1.2.3"]))
            self.assertIn("RED: version not verified", reason)
        reason = self.call(content=config(command="env", args=[
            "-i", "--", "npx", "--yes", "--", "@scope/PRIVATE@1.2.3", "-y"]))
        self.assertIn("exact version requested", reason)
        self.assertIn("environment cleared", reason)

    def test_launcher_specific_versions(self):
        for command, spec, exact in (
            ("npx", "tool@1.2.3-01", False),
            ("npx", "tool@1.2.3-alpha.01", False),
            ("npx", "tool@1.2.3-01a+build.01", True),
            ("npx", "tool@1.2.3-α", False),
            ("uvx", "tool@1.2.3-preview.alpha", False),
            ("uvx", "tool==1.2.3+bad--tag", False),
            ("uvx", "tool@1.2.3", True),
            ("uvx", "tool==1.2.3rc1", True),
            ("uvx", "tool@latest", False),
        ):
            with self.subTest(command=command, spec=spec):
                pin, _ = mcp_review.launch({"command": command, "args": [spec]})
                self.assertIn("exact version requested" if exact else "RED:", pin)
        self.assertEqual(mcp_review.launch({"command": "custom"})[0], "unknown")
        self.assertIn("RED", mcp_review.launch({"command": "uvx", "args": ["--from", "tool==1.2.3", "tool"]})[0])

    def test_pinning_and_env(self):
        for spec in ("@latest", "@scope/name", "tool@^1.2.3", "tool@latest", "tool"):
            self.assertIn("RED", self.call(content=config(command="/bin/npx", args=["-y", spec])))
        self.assertIn("exact version requested",
                      self.call(content=config(command="npx", args=["-y", "--", "@scope/name@1.2.3"])))
        reason = self.call(content=config(command="/usr/bin/env", args=["-i", "PATH=PRIVATE", "npx",
                                                                       "-y", "@scope/name@1.2.3"]))
        self.assertIn("exact version requested", reason)
        self.assertIn("environment cleared", reason)
        reason = self.call(content=config(command="env", args=["uvx", "PRIVATE==1.2.3"]))
        self.assertIn("minimize per server", reason)
        self.assertIn("exact version requested", reason)
        self.assertIn("RED", self.call(content=config(command="uvx", args=["PRIVATE"])))

    def test_prompt_bound(self):
        entries = {f"PRIVATE-{i}": {"command": "PRIVATE"} for i in range(100)}
        entries["last"] = {"command": "npx", "args": ["tool@latest"]}
        reason = self.call(content=json.dumps({"mcpServers": entries}))
        self.assertIn("RED", reason)
        self.assertIn("new #101", reason)
        self.assertIn("95 more changes", reason)

    def test_json_type_changes_are_visible(self):
        self.path.write_text(config(command="PRIVATE", env={"PRIVATE": True}))
        reason = self.call(content=config(command="PRIVATE", env={"PRIVATE": 1}))
        self.assertIsNotNone(reason)
        self.assertIn("~env", reason)
        self.assertIn("~env", self.call(content=config(command="PRIVATE", env={"PRIVATE": 1.0})))

    def test_invalid_json_cannot_be_treated_as_unchanged(self):
        for token in ("NaN", "Infinity", "-Infinity"):
            self.assertIn("Cannot verify", self.call(content='{"PRIVATE":' + token + '}') or "")

    def test_env_option_terminator_and_launch_flags(self):
        for prefix, expected in ((["--"], "minimize per server"),
                                 (["-i", "--", "PATH=PRIVATE"], "environment cleared")):
            reason = self.call(content=config(command="/usr/bin/env", args=prefix + ["npx", "-y", "PRIVATE@latest"]))
            self.assertIn(expected, reason)
            self.assertIn("RED", reason)

    def test_no_false_exact_version_for_invalid_suffix(self):
        for spec in ("PRIVATE@1.0.0-.", "PRIVATE@01.2.3", "PRIVATE@1.2.3+build..tag"):
            self.assertIn("RED", self.call(content=config(command="npx", args=[spec])))

    def test_redaction_and_unrelated_edit(self):
        for name in (".mcp.json", ".claude.json"):
            path = self.root / name
            path.write_text(config(command="PRIVATE", args=["PRIVATE"], env={"PRIVATE": "secret"}))
            for new in ("PRIVATE\\n", "PRIVATE-2"):
                reason = self.call("Edit", path, old_string="secret", new_string=new)
                self.assertIsNotNone(reason)
                self.assertNotIn("secret", reason)
            self.assertIn("Cannot verify", self.call("Edit", path, old_string="", new_string="PRIVATE"))

    def test_overlapping_edit_is_uncertain(self):
        self.path.write_text('{"note":"aaaa"}')
        reason = self.call("Edit", old_string="aaa", new_string="new")
        self.assertIn("Cannot verify", reason or "")

    def test_bash_and_mcp_registration_coexist(self):
        import doctor

        groups = []
        for filename in ("settings.example.json", "mcp-review.example.json"):
            example = SCRIPT.with_name(filename).read_text().replace(
                "/absolute/path/to/agent-guard", str(SCRIPT.parents[2])).replace("/absolute/path/to/python3", sys.executable)
            groups.extend(json.loads(example)["hooks"]["PreToolUse"])
        path = self.root / "settings.json"
        path.write_text(json.dumps({"hooks": {"PreToolUse": groups}}))
        problems, _, _ = doctor._check_claude_config(path)
        self.assertEqual(problems, [])
