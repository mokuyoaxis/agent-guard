"""Real stdio protocol tests; SDK remains optional for the default Core suite."""
import importlib.util
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import unittest

from core import redaction, safe_view
from tests.test_exfil_audit import SECRET

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "adapters/mcp/server.py"
MCP_PYTHON = os.environ.get("AGENT_GUARD_MCP_PYTHON") or sys.executable
SDK_AVAILABLE = bool(os.environ.get("AGENT_GUARD_MCP_PYTHON") or importlib.util.find_spec("mcp"))


class Connection:
    def __init__(self, workspace, *, trash_root=None, session=None, approval_channel=None,
                 capabilities=None, elicitation_handler=None, audit_exfil=False):
        self.stderr = tempfile.TemporaryFile()
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        command = [MCP_PYTHON, "-B", str(SERVER), "--workspace", str(workspace)]
        if trash_root is not None:
            command += ["--trash-root", str(trash_root)]
        if session is not None:
            command += ["--session", session]
        if approval_channel is not None:
            command += ["--approval-channel", approval_channel]
        if audit_exfil:
            command.append("--audit-exfil")
        self.child = subprocess.Popen(command,
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=self.stderr, env=env, text=True, encoding="utf-8")
        self.received = queue.Queue()
        self.counter = 0
        self.closed = False
        self.elicitations = []
        self.elicitation_handler = elicitation_handler

        def read():
            for line in self.child.stdout:
                try:
                    self.received.put(json.loads(line))
                except ValueError:
                    self.received.put(AssertionError("non-protocol stdout: " + repr(line)))
            self.received.put(EOFError("server closed protocol output"))

        self.reader = threading.Thread(target=read, daemon=True)
        self.reader.start()
        result = self.request("initialize", {"protocolVersion": "2025-06-18",
                               "capabilities": capabilities or {}, "clientInfo": {"name": "synthetic-test", "version": "1"}})
        self.initialized = result["result"]
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def send(self, value):
        self.child.stdin.write(json.dumps(value) + "\n")
        self.child.stdin.flush()

    def request(self, method, params):
        self.counter += 1
        self.send({"jsonrpc": "2.0", "id": self.counter, "method": method, "params": params})
        while True:
            value = self.received.get(timeout=150)
            if isinstance(value, Exception):
                self.stderr.seek(0)
                raise AssertionError(str(value) + ": " + self.stderr.read().decode("utf-8", errors="replace"))
            if value.get("method") == "elicitation/create" and "id" in value:
                self.elicitations.append(value["params"])
                if self.elicitation_handler is None:
                    raise AssertionError("test client has no elicitation answerer")
                self.send({"jsonrpc": "2.0", "id": value["id"],
                           "result": self.elicitation_handler(value["params"])})
                continue
            if value.get("id") == self.counter:
                return value

    def call(self, name, **arguments):
        return self.request("tools/call", {"name": name, "arguments": arguments})

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.child.stdin.close()
        try:
            self.child.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.child.kill()
            self.child.wait(timeout=10)
        self.child.stdout.close()
        self.reader.join(timeout=2)
        self.stderr.close()


class McpBootstrapTests(unittest.TestCase):
    def test_help_needs_no_optional_sdk_or_workspace_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run([sys.executable, "-B", "-S", str(SERVER), "--help"],
                                    cwd=directory, capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("--workspace", result.stdout)
            self.assertNotIn("--transport", result.stdout)
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_missing_sdk_is_clear_and_does_not_create_guard_state(self):
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run([sys.executable, "-B", "-S", str(SERVER), "--workspace", directory],
                                    capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(result.stdout, "")
            self.assertIn("SDK is optional", result.stderr)
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_handoff_tool_descriptions_preserve_scope_and_receipt_boundaries(self):
        from adapters.mcp.server import TOOL_DEFINITIONS

        discover = TOOL_DEFINITIONS["cleanup_discover"]["description"]
        self.assertIn("Omit scopes to query the workspace root.", discover)
        self.assertIn("recorded receipt state and what is currently visible", discover)

        status = TOOL_DEFINITIONS["cleanup_task_status"]["description"]
        self.assertIn("Keep unconfirmed and not_dispatched distinct.", status)
        self.assertIn("report its historical outcome as unknown.", status)
        self.assertIn("absent from the task receipt", status)
        self.assertIn("present at inspection time", status)


@unittest.skipUnless(SDK_AVAILABLE, "optional MCP SDK required for real stdio protocol tests")
class McpProtocolTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.workspace = Path(self.temporary.name)
        subprocess.run(["git", "init", "-q", str(self.workspace)], check=True, capture_output=True)
        (self.workspace / ".gitignore").write_text(".agent-trash/\nnode_modules/\n")
        self.connection = None

    def start(self):
        self.connection = Connection(self.workspace)
        self.addCleanup(self.connection.close)
        return self.connection

    def config(self, **fields):
        directory = self.workspace / ".agent-guard"
        directory.mkdir(exist_ok=True)
        (directory / "delete-policy.json").write_text(json.dumps(fields))

    def content(self, reply):
        result = reply["result"]
        parsed = json.loads(result["content"][0]["text"])
        self.assertEqual(parsed, result["structuredContent"])
        self.assertEqual(result.get("isError", False), not parsed["ok"])
        return parsed

    def test_classic_handshake_discovery_and_annotations(self):
        connection = self.start()
        self.assertEqual(connection.initialized["protocolVersion"], "2025-06-18")
        self.assertEqual(connection.initialized["serverInfo"]["version"],
                         json.loads((ROOT / "package.json").read_text())["version"])
        tools = connection.request("tools/list", {})["result"]["tools"]
        self.assertEqual({row["name"] for row in tools},
                         {"safe_delete", "restore", "restore_preview", "transactions", "status", "gc_plan",
                          "cleanup_discover", "cleanup_measure", "cleanup_plan", "cleanup_execute",
                          "cleanup_task_status", "config_safe_view", "safe_read", "exfil_check", "exfil_sanitize"})
        for tool in tools:
            self.assertFalse(tool["inputSchema"]["additionalProperties"])
            self.assertFalse(tool["annotations"]["openWorldHint"])
            self.assertEqual(tool["annotations"]["readOnlyHint"],
                             tool["name"] in ("restore_preview", "status", "transactions", "gc_plan",
                                              "cleanup_discover", "cleanup_measure", "cleanup_task_status",
                                              "config_safe_view", "safe_read", "exfil_check", "exfil_sanitize"))
        self.assertTrue(next(row for row in tools if row["name"] == "safe_delete")["annotations"]["destructiveHint"])
        by_name = {tool["name"]: tool for tool in tools}
        for name in ("exfil_check", "exfil_sanitize"):
            schema = by_name[name]["inputSchema"]
            self.assertEqual(schema["properties"]["channel"]["enum"], sorted(redaction.CHANNELS))
            self.assertEqual(set(schema["required"]), {"text", "channel"})
            self.assertFalse(by_name[name]["annotations"]["destructiveHint"])
        from adapters.mcp.server import TOOL_DEFINITIONS
        for name in ("cleanup_discover", "cleanup_task_status"):
            self.assertEqual(by_name[name]["description"], TOOL_DEFINITIONS[name]["description"])

    def test_exfil_tools_withhold_values_and_refusals_across_real_stdio(self):
        (self.workspace / "-config.json").write_text(json.dumps({"credential": SECRET}), encoding="utf-8")
        (self.workspace / "config.toml").write_text('access = "' + SECRET + '"\n', encoding="utf-8")
        connection = self.start()
        view = self.content(connection.call("config_safe_view", path="-config.json"))
        self.assertTrue(view["ok"], view)
        self.assertEqual(view["result"]["view"]["fields"]["credential"], {"type": "string", "state": "set"})
        toml = self.content(connection.call("config_safe_view", path="config.toml"))
        self.assertEqual(toml["ok"], safe_view.tomllib is not None)
        if safe_view.tomllib is None:
            self.assertEqual(toml["result"]["code"], "UNSUPPORTED_RUNTIME")
        missing = self.content(connection.call("config_safe_view", path=SECRET + ".json"))
        self.assertEqual(missing["result"]["code"], "UNSAFE_FILE")
        invalid = self.content(connection.call("exfil_check", text=SECRET, channel=SECRET))
        self.assertEqual(invalid["error"]["code"], "MCP_INVALID_ARGUMENTS")
        check = self.content(connection.call("exfil_check", text=SECRET, channel="issue-body"))
        self.assertTrue(check["ok"])
        self.assertEqual(check["result"]["decision"], "SANITIZE")
        self.assertIn("Redaction is required", check["notice"])
        rewritten = self.content(connection.call("exfil_sanitize", text=SECRET, channel="issue-body"))
        self.assertEqual(rewritten["result"]["text"], "ghp_<REDACTED>")
        for channel, status in (("shell-stdout", 3), ("git-commit-message", 2)):
            denied = self.content(connection.call("exfil_sanitize", text=SECRET, channel=channel))
            self.assertEqual(denied["exit_code"], status)
            self.assertEqual((denied["result"]["text"], denied["result"]["redaction_plan"]), ("", []))
            self.assertNotIn(SECRET, json.dumps(denied))
        (self.workspace / "app.log").write_text("line1\ntoken=" + SECRET + "\n", encoding="utf-8")
        (self.workspace / ("." + "env")).write_text("SECRET=" + SECRET + "\n", encoding="utf-8")
        page1 = self.content(connection.call("safe_read", path="app.log", start_line=1, end_line=1))
        self.assertTrue(page1["ok"], page1)
        self.assertEqual(page1["result"]["decision"], "ALLOW")
        self.assertEqual(page1["result"]["code"], "ALLOW_NOOP")
        self.assertNotIn("workspace", page1["result"])
        page2 = self.content(connection.call("safe_read", path="app.log", start_line=2, end_line=2))
        self.assertTrue(page2["ok"], page2)
        self.assertEqual(page2["result"]["decision"], "SANITIZE")
        self.assertEqual(page2["result"]["text"], "token=ghp_<REDACTED>\n")
        dotenv_denied = self.content(connection.call("safe_read", path="." + "env"))
        self.assertFalse(dotenv_denied["ok"])
        self.assertEqual(dotenv_denied["result"]["error_code"], "SECRET_STORE_REFUSED")
        self.assertEqual(dotenv_denied["result"]["text"], "")
        self.assertNotIn(SECRET, json.dumps((view, toml, missing, invalid, check, rewritten, page1, page2, dotenv_denied)))
        self.assertFalse((self.workspace / ".agent-trash").exists())

    def test_startup_audit_writes_only_bound_bucket_and_annotation_changes(self):
        (self.workspace / "notes.txt").write_text("clean line\ntoken=" + SECRET + "\n", encoding="utf-8")
        with tempfile.TemporaryDirectory() as bucket:
            connection = Connection(self.workspace, trash_root=bucket, audit_exfil=True, session="owned-session")
            try:
                tools = connection.request("tools/list", {})["result"]["tools"]
                by_name = {tool["name"]: tool["annotations"] for tool in tools}
                self.assertTrue(by_name["config_safe_view"]["readOnlyHint"])
                for name in ("exfil_check", "exfil_sanitize", "safe_read"):
                    self.assertFalse(by_name[name]["readOnlyHint"])
                    self.assertFalse(by_name[name]["destructiveHint"])
                for name in ("exfil_check", "exfil_sanitize"):
                    result = self.content(connection.call(name, text=SECRET, channel="file-write"))
                    self.assertTrue(result["result"]["audit"]["recorded"])
                read_res = self.content(connection.call("safe_read", path="notes.txt"))
                self.assertTrue(read_res["ok"], read_res)
                self.assertTrue(read_res["result"]["audit"]["recorded"])
                self.assertNotIn("workspace", read_res["result"])
                self.assertIn("ghp_<REDACTED>", read_res["result"]["text"])
                log = Path(bucket, "audit.jsonl").read_text()
                self.assertNotIn(SECRET, log)
                self.assertIn("exfil_safe_read", log)
                self.assertFalse((self.workspace / ".agent-trash").exists())
                self.assertEqual(len(list(Path(bucket).iterdir())), 1)
            finally:
                connection.close()

    def test_read_only_tools_do_not_initialize_workspace_state(self):
        connection = self.start()
        before = sorted(str(path.relative_to(self.workspace)) for path in self.workspace.rglob("*"))
        for name in ("status", "transactions", "gc_plan"):
            self.assertTrue(self.content(connection.call(name))["ok"])
        after = sorted(str(path.relative_to(self.workspace)) for path in self.workspace.rglob("*"))
        self.assertEqual(before, after)

    def test_actual_delete_transactions_restore_and_gc_preview(self):
        path = self.workspace / "valuable.txt"
        original = b"synthetic recovery evidence\n"
        path.write_bytes(original)
        connection = self.start()
        deleted = self.content(connection.call("safe_delete", paths=[path.name]))
        self.assertTrue(deleted["ok"], deleted)
        self.assertFalse(path.exists())
        transactions = self.content(connection.call("transactions"))["result"]["transactions"]
        self.assertEqual(len(transactions), 1)
        self.assertEqual(transactions[0]["state"], "RESTORABLE")
        self.assertTrue(self.content(connection.call("gc_plan"))["ok"])
        restored = self.content(connection.call("restore", txid=transactions[0]["txid"]))
        self.assertTrue(restored["ok"], restored)
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(self.content(connection.call("transactions"))["result"]["transactions"][0]["state"], "RESTORED")

    def test_cleanup_discovery_measurement_and_partial_results_over_stdio(self):
        area = self.workspace / 'area'
        area.mkdir()
        (area / 'one').write_text('one')
        (area / 'two').write_text('two')
        before = {str(p): (p.stat().st_size, p.stat().st_mtime_ns)
                  for p in self.workspace.rglob('*') if p.is_file()}
        connection = self.start()
        first = self.content(connection.call('cleanup_discover', scopes=['area'], max_entries=1))
        self.assertTrue(first['ok'], first)
        self.assertTrue(first['partial'])
        self.assertEqual(first['exit_code'], 1)
        measured = self.content(connection.call('cleanup_measure', scopes=['area']))
        self.assertTrue(measured['ok'], measured)
        self.assertFalse(measured['partial'])
        self.assertEqual(measured['result']['workspace'], str(self.workspace.resolve()))
        self.assertEqual(measured['result']['scopes'][0]['size_bytes'], 6)
        refused = connection.call('cleanup_measure', scopes=['area'], execute=True)
        self.assertTrue('error' in refused or refused['result'].get('isError'), refused)
        after = {str(p): (p.stat().st_size, p.stat().st_mtime_ns)
                 for p in self.workspace.rglob('*') if p.is_file()}
        self.assertEqual(before, after)
        self.assertFalse((self.workspace / '.agent-trash').exists())

    def test_budget_survives_reconnect_and_restore_does_not_refund(self):
        self.config(session_max_entries=1)
        first, second = self.workspace / "first.txt", self.workspace / "second.txt"
        first.write_text("first")
        second.write_text("second")
        connection = self.start()
        self.assertTrue(self.content(connection.call("safe_delete", paths=[first.name]))["ok"])
        txid = self.content(connection.call("transactions"))["result"]["transactions"][0]["txid"]
        connection.close()
        connection = self.start()
        denied = self.content(connection.call("safe_delete", paths=[second.name]))
        self.assertFalse(denied["ok"])
        self.assertEqual(denied["result"]["verdict"]["code"], "BLOCK_DELETE_LIMIT")
        self.assertEqual(second.read_text(), "second")
        self.assertTrue(self.content(connection.call("restore", txid=txid))["ok"])
        self.assertEqual(first.read_text(), "first")
        self.assertEqual(self.content(connection.call("status"))["result"]["delete_admission"]["used_entries"], 1)

    def test_protection_and_batch_gate_remain_blocks(self):
        protected, batch = self.workspace / "protected.txt", self.workspace / "batch.txt"
        protected.write_text("protected")
        batch.write_text("batch")
        self.config(protected_paths=[protected.name], batch_max_bytes=0)
        connection = self.start()
        for path, code in ((protected, "BLOCK_DELETE_PROTECTED"), (batch, "BLOCK_DELETE_BATCH_CONFIRM")):
            value = self.content(connection.call("safe_delete", paths=[path.name]))
            self.assertFalse(value["ok"])
            self.assertEqual(value["result"]["verdict"]["code"], code)
            self.assertTrue(path.exists())

    def test_unknown_override_and_coerced_arguments_never_mutate(self):
        path = self.workspace / "valuable.txt"
        path.write_text("preserve")
        connection = self.start()
        for name, args in (("safe_delete", {"paths": [path.name], "confirm": True}),
                           ("safe_delete", {"paths": [path.name], "workspace": "/"}),
                           ("safe_delete", {"paths": path.name}),
                           ("safe_delete", {"paths": [path.name], "dry_run": "false"}),
                           ("status", {"tail": True}), ("status", {"tail": 101}),
                           ("gc_plan", {"execute": True}), ("restore", {"txid": "x", "force": True})):
            with self.subTest(name=name, args=args):
                reply = connection.call(name, **args)
                self.assertTrue("error" in reply or reply["result"].get("isError"), reply)
                self.assertEqual(path.read_text(), "preserve")
        self.assertFalse((self.workspace / ".agent-trash").exists())

    def test_quarantine_option_is_exposed_and_roundtrips_over_real_stdio(self):
        target = self.workspace / 'node_modules/cache'
        target.parent.mkdir()
        target.write_text('regenerable fixture, keep recovery')
        connection = self.start()
        definitions = {tool['name']: tool for tool in connection.request('tools/list', {})['result']['tools']}
        for name in ('safe_delete', 'cleanup_plan'):
            self.assertEqual(definitions[name]['inputSchema']['properties']['quarantine']['type'], 'boolean')
        self.assertNotIn('quarantine', definitions['cleanup_execute']['inputSchema']['properties'])
        preview = self.content(connection.call('safe_delete', paths=['node_modules'], dry_run=True, quarantine=True))
        self.assertTrue(preview['ok'], preview)
        self.assertEqual(preview['result']['verdict']['decision'], 'RELOCATE')
        deleted = self.content(connection.call('safe_delete', paths=['node_modules'], quarantine=True))
        self.assertTrue(deleted['ok'], deleted)
        self.assertFalse(target.exists())
        connection.close()
        fresh = self.start()
        restored = self.content(fresh.call('restore', txid=deleted['result']['txid']))
        self.assertTrue(restored['ok'], restored)
        self.assertEqual(target.read_text(), 'regenerable fixture, keep recovery')
        saved = self.content(fresh.call('cleanup_plan', targets=['node_modules'], quarantine=True, save=True, view='full'))
        self.assertTrue(saved['ok'], saved)
        self.assertTrue(saved['result']['plan']['options']['quarantine'])
        self.assertEqual(saved['result']['plan']['entries'][0]['effect'], 'quarantine')

    def test_quarantine_payload_cannot_be_deleted_through_safe_delete(self):
        path = self.workspace / "valuable.txt"
        path.write_text("preserve")
        connection = self.start()
        self.assertTrue(self.content(connection.call("safe_delete", paths=[path.name]))["ok"])
        payloads = [p for p in (self.workspace / ".agent-trash").rglob("*") if p.is_file() and p.read_bytes() == b"preserve"]
        self.assertTrue(payloads)
        reply = self.content(connection.call("safe_delete", paths=[str(payloads[0])]))
        self.assertFalse(reply["ok"])
        self.assertEqual(reply["error"]["code"], "MCP_QUARANTINE_PROTECTED")
        self.assertEqual(payloads[0].read_bytes(), b"preserve")

    def test_restore_preview_reports_conflict_without_mutating_over_real_stdio(self):
        path = self.workspace / "valuable.txt"
        path.write_text("original bytes", encoding="utf-8")
        connection = self.start()
        deleted = self.content(connection.call("safe_delete", paths=[path.name]))
        self.assertTrue(deleted["ok"], deleted)
        txid = deleted["result"]["txid"]
        path.write_text("replacement occupant", encoding="utf-8")
        before = sorted(str(p.relative_to(self.workspace)) for p in self.workspace.rglob("*"))
        audit_before = (self.workspace / ".agent-trash" / "audit.jsonl").read_bytes()

        preview = self.content(connection.call("restore_preview", txid=txid))
        self.assertTrue(preview["ok"], preview)
        self.assertEqual(preview["result"]["schema"], "restore_preview/v1")
        self.assertFalse(preview["result"]["can_restore"])
        self.assertTrue(preview["result"]["can_restore_with_force"])
        self.assertEqual(preview["result"]["items"][0]["status"], "conflict")
        self.assertEqual(preview["result"]["items"][0]["comparison"]["basis"], "size_diff")
        self.assertNotIn("original bytes", json.dumps(preview))
        self.assertNotIn("replacement occupant", json.dumps(preview))

        refused = connection.call("restore_preview", txid=txid, force=True)
        self.assertTrue("error" in refused or refused["result"].get("isError"), refused)
        short_preview = self.content(connection.call("restore_preview", txid=txid[:12]))
        self.assertFalse(short_preview["ok"], short_preview)
        self.assertIn("unknown transaction", short_preview["result"]["error"])
        self.assertEqual(sorted(str(p.relative_to(self.workspace)) for p in self.workspace.rglob("*")), before)
        self.assertEqual((self.workspace / ".agent-trash" / "audit.jsonl").read_bytes(), audit_before)

    def test_selection_is_shared_by_restore_and_preview_over_real_stdio(self):
        first = self.workspace / "first.txt"
        second = self.workspace / "-second.txt"
        first.write_bytes(b"first synthetic copy")
        second.write_bytes(b"second synthetic copy")
        connection = self.start()
        definitions = {tool["name"]: tool for tool in connection.request("tools/list", {})["result"]["tools"]}
        for name in ("restore", "restore_preview"):
            schema = definitions[name]["inputSchema"]
            self.assertEqual(schema["required"], ["txid"])
            self.assertEqual(schema["properties"]["paths"]["minItems"], 1)
            self.assertEqual(schema["properties"]["paths"]["maxItems"], 1000)
            self.assertNotIn("force", schema["properties"])

        quarantined = self.content(connection.call("safe_delete", paths=[first.name, second.name]))
        self.assertTrue(quarantined["ok"], quarantined)
        txid = quarantined["result"]["txid"]
        trash = self.workspace / ".agent-trash"
        before = {name: (trash / name).read_bytes() for name in ("manifest.jsonl", "audit.jsonl")}
        preview = self.content(connection.call("restore_preview", txid=txid, paths=[second.name]))
        self.assertTrue(preview["result"]["can_restore"], preview)
        self.assertEqual(preview["result"]["selected_paths"], [str(second.resolve())])
        for name, payload in before.items():
            self.assertEqual((trash / name).read_bytes(), payload)

        selected = self.content(connection.call("restore", txid=txid, paths=[second.name]))
        self.assertTrue(selected["ok"], selected)
        self.assertEqual(second.read_bytes(), b"second synthetic copy")
        self.assertFalse(first.exists())
        journal = (trash / "manifest.jsonl").read_bytes()
        mixed = self.content(connection.call("restore", txid=txid, paths=[first.name, second.name]))
        self.assertFalse(mixed["ok"], mixed)
        self.assertEqual(mixed["result"]["restored"], [])
        self.assertEqual((trash / "manifest.jsonl").read_bytes(), journal)
        listed = self.content(connection.call("transactions"))["result"]["transactions"][0]
        self.assertEqual((listed["state"], listed["restorable_items"]), ("RESTORABLE", 1))
        finished = self.content(connection.call("restore", txid=txid))
        self.assertTrue(finished["ok"], finished)
        self.assertEqual(first.read_bytes(), b"first synthetic copy")
        listed = self.content(connection.call("transactions"))["result"]["transactions"][0]
        self.assertEqual((listed["state"], listed["restorable_items"]), ("RESTORED", 0))

    def test_status_measure_storage_reports_complete_and_partial_over_real_stdio(self):
        connection = self.start()
        definitions = {tool["name"]: tool for tool in connection.request("tools/list", {})["result"]["tools"]}
        status_props = definitions["status"]["inputSchema"]["properties"]
        self.assertEqual(status_props["measure_storage"]["type"], "boolean")
        self.assertEqual(status_props["max_measure_entries"]["type"], "integer")
        self.assertTrue(definitions["status"]["annotations"]["readOnlyHint"])

        # Uncreated quarantine: complete zero without creating .agent-trash.
        empty = self.content(connection.call("status", view="overview", measure_storage=True))
        self.assertTrue(empty["ok"], empty)
        self.assertFalse(empty["partial"])
        self.assertEqual(empty["result"]["storage"]["logical_bytes"], 0)
        self.assertEqual(empty["result"]["storage"]["entries"], 0)
        self.assertEqual(empty["result"]["storage"]["top_transactions"], [])
        self.assertFalse((self.workspace / ".agent-trash").exists())

        # Create a real quarantined file and verify measured totals, top_transactions, truncation, and read-only.
        payload = self.workspace / "owned-note.txt"
        payload.write_text("quarantine measurement stdio payload\n", encoding="utf-8")
        deleted = self.content(connection.call("safe_delete", paths=[payload.name]))
        self.assertTrue(deleted["ok"], deleted)
        txid = deleted["result"]["txid"]
        before = sorted(str(p.relative_to(self.workspace)) for p in self.workspace.rglob("*"))
        audit_before = (self.workspace / ".agent-trash" / "audit.jsonl").read_bytes()

        measured = self.content(connection.call("status", view="overview", measure_storage=True))
        self.assertTrue(measured["ok"], measured)
        self.assertFalse(measured["partial"])
        self.assertTrue(measured["result"]["storage"]["complete"])
        self.assertGreater(measured["result"]["storage"]["logical_bytes"], 0)
        self.assertEqual([row["txid"] for row in measured["result"]["storage"]["top_transactions"]], [txid])
        self.assertNotIn("owned-note.txt", json.dumps(measured["result"]["storage"]["top_transactions"]))

        truncated = self.content(connection.call(
            "status", view="overview", measure_storage=True, max_measure_entries=1))
        self.assertTrue(truncated["ok"], truncated)
        self.assertTrue(truncated["partial"])
        self.assertEqual(truncated["exit_code"], 1)
        self.assertFalse(truncated["result"]["storage"]["complete"])
        self.assertTrue(truncated["result"]["storage"]["truncated"])
        self.assertIsNone(truncated["result"]["storage"]["logical_bytes"])
        self.assertIsNone(truncated["result"]["storage"]["top_transactions"])
        self.assertEqual(truncated["result"]["storage"]["issues"], ["STORAGE_ENTRY_LIMIT"])

        for bad_args in (
            {"view": "full", "measure_storage": True},
            {"view": "full", "measure_storage": False},
            {"measure_storage": False},
        ):
            refused = connection.call("status", **bad_args)
            self.assertTrue("error" in refused or refused["result"].get("isError"), (bad_args, refused))
        self.assertEqual(sorted(str(p.relative_to(self.workspace)) for p in self.workspace.rglob("*")), before)
        self.assertEqual((self.workspace / ".agent-trash" / "audit.jsonl").read_bytes(), audit_before)


if __name__ == "__main__":
    unittest.main()
