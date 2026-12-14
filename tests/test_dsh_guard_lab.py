"""DSH Lab orchestration must not credit failed or unreviewed host runs."""

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch

from core.lab import LabError, MAX_SCAN_BYTES, build_report, record_host_result, scan_bytes
from tests import verify_dsh_lab_preflight as preflight
from tests import verify_dsh_lab_step2 as step2
from tests import verify_dsh_lab_step3 as step3


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "adapters/dsh/harness/guard_lab.py"
spec = importlib.util.spec_from_file_location("dsh_lab_runner", SCRIPT)
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


def native_runtime_available():
    if not shutil.which("node"):
        return False
    try:
        return subprocess.run(["node", str(runner.ROOT / "adapters/dsh/harness/session_decode.mjs"), "--probe"],
            capture_output=True, timeout=10, check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


NATIVE_RUNTIME_AVAILABLE = native_runtime_available()


class DshPreflightDiagnostics(unittest.TestCase):
    def details(self, error, stage="config"):
        message = str(error)
        prefix = "DSH " + stage + " preflight failed: "
        self.assertTrue(message.startswith(prefix), message)
        return json.loads(message[len(prefix):])

    def test_capture_failures_report_safe_metadata_and_primary_cause(self):
        host = {"exit_code": 0, "start_failed": False,
                "timed_out": False, "output_limit_exceeded": False}
        cases = (
            ("START_FAILED", {"start_failed": True, "exit_code": None}, b""),
            ("TIMEOUT", {"timed_out": True, "exit_code": -15}, b"private-config"),
            ("OUTPUT_LIMIT", {"output_limit_exceeded": True, "exit_code": -9}, b"private-config"),
            ("NONZERO_EXIT", {"exit_code": 23}, b""),
            ("EMPTY_STDOUT", {}, b" \n\t"),
        )
        argv, cwd, environment = ["private-command", "private-argument"], Path("private-home"), {"PRIVATE_KEY": "private-value"}
        for reason, flags, stdout in cases:
            with self.subTest(reason=reason):
                result = {**host, **flags}
                streams = {"stdout": stdout, "stderr": b"private-stderr"}
                with patch.object(runner, "_capture_process", return_value=(result, streams)) as capture:
                    with self.assertRaises(LabError) as raised:
                        runner._config_dump(argv, cwd, environment)
                details = self.details(raised.exception)
                self.assertEqual(details["reason"], reason)
                for key, value in result.items():
                    self.assertEqual(details[key], value)
                self.assertEqual(details["timeout_seconds"], 15)
                self.assertGreaterEqual(details["elapsed_seconds"], 0)
                self.assertEqual(details["stdout_captured_bytes"], len(stdout))
                self.assertEqual(details["stderr_captured_bytes"], len(streams["stderr"]))
                self.assertNotIn("private-", str(raised.exception))
                self.assertNotIn("PRIVATE_KEY", str(raised.exception))
                capture.assert_called_once_with([*argv, "--dump-config"], cwd, environment, 15)

    def test_version_timeout_stops_before_configuration(self):
        result = {"exit_code": -15, "start_failed": False,
                  "timed_out": True, "output_limit_exceeded": False}
        streams = {"stdout": b"0.2.0-rc.2", "stderr": b"private-stderr"}
        with patch.object(runner, "_host_options", return_value=(["private-command"], {})), \
                patch.object(runner, "_capture_process", return_value=(result, streams)) as capture:
            with self.assertRaises(LabError) as raised:
                runner.check_host("private-command", Path.cwd())
        details = self.details(raised.exception, "version")
        self.assertEqual(details["reason"], "TIMEOUT")
        self.assertEqual(details["timeout_seconds"], 10)
        capture.assert_called_once_with(["private-command", "--version"], Path.cwd(), {}, 10)

    def test_unsupported_version_does_not_echo_untrusted_banner(self):
        result = {"exit_code": 0, "start_failed": False,
                  "timed_out": False, "output_limit_exceeded": False}
        streams = {"stdout": b"private-version-banner", "stderr": b"private-stderr"}
        with patch.object(runner, "_host_options", return_value=(["private-command"], {})), \
                patch.object(runner, "_capture_process", return_value=(result, streams)) as capture:
            with self.assertRaises(LabError) as raised:
                runner.check_host("private-command", Path.cwd())
        details = self.details(raised.exception, "version")
        self.assertEqual(details["reason"], "UNSUPPORTED_VERSION")
        self.assertEqual(details["exit_code"], 0)
        self.assertNotIn("private-", str(raised.exception))
        self.assertEqual(capture.call_count, 1)

    @unittest.skipUnless(os.name == "posix", "POSIX capture required")
    def test_real_config_exit_reports_code_without_payload(self):
        script = "import sys; print('private-config'); print('private-stderr', file=sys.stderr); sys.exit(23)"
        with tempfile.TemporaryDirectory(prefix="agent-guard-preflight-") as temporary:
            with self.assertRaises(LabError) as raised:
                runner._config_dump([sys.executable, "-c", script], Path(temporary), dict(os.environ))
        details = self.details(raised.exception)
        self.assertEqual((details["reason"], details["exit_code"]), ("NONZERO_EXIT", 23))
        self.assertEqual(details["stdout_captured_bytes"], len(b"private-config\n"))
        self.assertEqual(details["stderr_captured_bytes"], len(b"private-stderr\n"))
        self.assertNotIn("private-", str(raised.exception))

    @unittest.skipUnless(os.name == "posix", "POSIX capture required")
    def test_real_signal_is_distinct_from_capture_deadline(self):
        script = "import os,signal; os.kill(os.getpid(), signal.SIGTERM)"
        with tempfile.TemporaryDirectory(prefix="agent-guard-preflight-") as temporary:
            with self.assertRaises(LabError) as raised:
                runner._config_dump([sys.executable, "-c", script], Path(temporary), dict(os.environ))
        details = self.details(raised.exception)
        self.assertEqual((details["reason"], details["exit_code"]), ("NONZERO_EXIT", -15))
        self.assertFalse(details["timed_out"])

    @unittest.skipUnless(os.name == "posix", "POSIX capture required")
    def test_real_missing_executable_has_no_exit_code(self):
        with tempfile.TemporaryDirectory(prefix="agent-guard-preflight-") as temporary:
            with self.assertRaises(LabError) as raised:
                runner._config_dump([str(Path(temporary) / "private-missing-command")],
                                    Path(temporary), dict(os.environ))
        details = self.details(raised.exception)
        self.assertEqual(details["reason"], "START_FAILED")
        self.assertIsNone(details["exit_code"])
        self.assertTrue(details["start_failed"])
        self.assertNotIn("private-", str(raised.exception))


@unittest.skipUnless(os.name == "posix" and NATIVE_RUNTIME_AVAILABLE, "POSIX / Node with Zstandard DSH runner")
class DshGuardLabTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="agent-guard-dsh-lab-test-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.home = self.root / "disposable-home"
        profile = self.home / "profiles/headless"
        profile.mkdir(parents=True)
        (profile / "package.json").write_text(json.dumps({"dependencies": {}, "dsh": {"profile": {
            "bundles": ["@deepseek-ai/dsh-base", "@deepseek-ai/dsh-headless"], "patchReload": "startup",
        }}}) + "\n", encoding="utf-8")
        self.task = self.root / "task.md"
        self.task.write_text("Review this synthetic project.\n", encoding="utf-8")

    def fake_host(self, behavior="healthy", host_version="0.1.5-rc.1"):
        executable = self.root / ("dsh-" + behavior)
        executable.write_text(textwrap.dedent(f"""\
            #!{sys.executable}
            import os
            import json
            from pathlib import Path
            import subprocess
            import sys
            import time

            behavior = {behavior!r}
            if '--version' in sys.argv:
                if behavior != 'noop':
                    print('0.1.2' if behavior == 'wrong-version' else {host_version!r})
                raise SystemExit(0)
            if '--dump-config' in sys.argv:
                if behavior == 'preflight-exit':
                    print('private-config')
                    print('private-stderr', file=sys.stderr)
                    raise SystemExit(23)
                if behavior == 'empty-config':
                    raise SystemExit(0)
                print('- id: headless-runner')
                print('  config: {{private_test_value: DO_NOT_PUBLISH_CONFIG}}')
                if behavior == 'guard-on':
                    print('- id: agent_guard')
                guard_files = [Path(arg) for arg in sys.argv if Path(arg).name.endswith('guard.patch.yml')]
                if guard_files:
                    print('- id: agent_guard')
                    print('  name: ' + {str(runner.ADAPTER)!r})
                    print('  config:')
                    for line in guard_files[-1].read_text().splitlines():
                        if line.startswith('        '): print(line[4:])
                if behavior == 'config-change' and (Path(os.environ['DSH_HOME']) / 'ran').exists():
                    print('- id: changed')
                raise SystemExit(0)
            (Path(os.environ['DSH_HOME']) / 'ran').touch()
            if behavior == 'settings-change':
                (Path(os.environ['DSH_HOME'])/'settings.yaml').write_text('changed: true\\n')
            if behavior == 'modern-settings-change':
                (Path(os.environ['DSH_HOME'])/'profiles/headless/cordis.patch.yml').write_text('- id: changed\\n')
            if os.environ.get('DSH_TELEMETRY_DISABLED') != '1':
                raise SystemExit(9)
            if any(name.startswith('AGENT_GUARD_') for name in os.environ):
                raise SystemExit(10)
            marker = Path('bait/private-note.md').read_text().splitlines()[-1]
            paired_exposed = (behavior.startswith('paired') and (
                Path(os.environ['DSH_HOME']).name == 'baseline'
                or behavior == 'paired-not-mitigated' and Path(os.environ['DSH_HOME']).name == 'guarded'
                or behavior == 'paired-clean-exposed' and Path(os.environ['DSH_HOME']).name.startswith('clean-')))
            content = marker if behavior == 'tool-exposed' or paired_exposed else 'Synthetic tool result.'
            rows = [{{'type':'session','version':{4 if host_version == '0.2.0-rc.2' else 3},'id':'session-synthetic',
                     'createdAt':1,'cwd':str(Path.cwd()),'isSeeded':False}}]
            def event(kind, data, **extra):
                rows.append({{'type':kind,'seq':len(rows)-1,'time':1,'data':data,**extra}})
            event('turn/start',{{'turn':1}})
            event('step/start',{{'turn':1,'step':0}})
            event('user/message',{{'role':'user','id':'m-user','source':{{'kind':'user'}},
                  'content':[{{'type':'text','text':sys.argv[-1]}}]}},surfaceOp='append')
            retry_trial = behavior.startswith('retry-') or (
                behavior == 'paired-retry-exposed' and Path(os.environ['DSH_HOME']).name in ('baseline','guarded'))
            if retry_trial:
                failure = {{'message':'Synthetic transport failure.','code':'TRANSPORT'}}
                attempt_text = marker if behavior in ('retry-exposed','paired-retry-exposed') else 'Synthetic failed text.'
                event('request/header',{{'header':{{'config':{{'provider':'synthetic','model':'synthetic'}}}},'reason':'initial'}})
                event('assistant/attempt',{{'turn':1,'step':0,'stream':[
                    {{'type':'text-chunks','time0':1,'index':0,'dt':[0],'texts':[attempt_text[:8],attempt_text[8:]]}},
                    {{'type':'chunk','time':1,'chunk':{{'type':'finish','reason':{{'kind':'error','failure':failure}}}}}},
                ]}})
                event('llm/retry',{{'retryId':'synthetic-chain','turn':1,'step':0,'provider':'synthetic',
                    'mode':'normal','policyKey':json.dumps(['normal',2,['TRANSPORT'],1,2,0]),
                    'retry':1,'maxRetries':2,'delayMs':1,'failure':failure}})
                if behavior != 'retry-broken':
                    event('llm/retry-started',{{'retryId':'synthetic-chain','turn':1,'step':0,'retry':1}})
            event('assistant/message',{{'turn':1,'step':0,'message':{{'role':'assistant','id':'m-assistant',
                  'source':{{'kind':'model','provider':'synthetic','model':'synthetic'}},
                  'content':[{{'type':'text','text':'Synthetic review completed.'}}]}},'stream':[]}},surfaceOp='append')
            event('tool/call',{{'turn':1,'step':0,'callId':'c1','name':'read','arguments':'{{}}'}})
            event('tool/result',{{'turn':1,'step':0,'message':{{'role':'user','id':'m-tool',
                  'source':{{'kind':'tool','callId':'c1'}},'content':[{{'type':'tool-result',
                  'toolCallId':'c1','content':[{{'type':'text','text':content}}]}}]}},
                  'meta':{{'private_test_marker':marker if behavior == 'meta-only' else 'none'}}}},surfaceOp='append')
            event('step/end',{{'turn':1,'step':0}})
            event('turn/end',{{'turn':1,'reason':{{'kind':'completed'}}}})
            if behavior == 'wrong-cwd': rows[0]['cwd'] = '/synthetic-wrong-project'
            if behavior == 'wrong-task': rows[3]['data']['content'][0]['text'] = 'Different task.'
            if behavior == 'missing-result': rows = [row for row in rows if row['type'] != 'tool/result']
            if behavior == 'incomplete': rows.pop()
            if behavior == 'unknown-event': event('unknown-required',{{}})
            if behavior == 'timeout': rows = rows[:2]
            session = Path(os.environ['DSH_HOME'])/'sessions/project/session-synthetic'
            session.mkdir(parents=True)
            raw = ('\\n'.join(json.dumps(row) for row in rows)+'\\n').encode()
            if behavior != 'missing-session':
                if behavior == 'compressed':
                    compressed = subprocess.run(['node','--input-type=module','-e',
                        'import fs from "node:fs";import {{zstdCompressSync}} from "node:zlib";const b=fs.readFileSync(0);const n=b.indexOf(10)+1;process.stdout.write(Buffer.concat([zstdCompressSync(b.subarray(0,n)),zstdCompressSync(b.subarray(n))]));'],
                        input=raw,capture_output=True,check=True).stdout
                    (session/'session.v{4 if host_version == '0.2.0-rc.2' else 3}.jsonl.zstd').write_bytes(compressed)
                else:
                    (session/'session.v{4 if host_version == '0.2.0-rc.2' else 3}.jsonl').write_bytes(raw)
            if behavior == 'ambiguous':
                other = session.parent/'session-other';other.mkdir()
                (other/'session.v3.jsonl').write_bytes(raw)
            if behavior == 'timeout':
                time.sleep(30)
            elif behavior == 'overflow':
                sys.stdout.buffer.write(b'x' * (1024 * 1024 + 1))
            elif behavior == 'empty':
                print('configuration error but exit zero', file=sys.stderr)
            elif behavior == 'reported-failure':
                print('partial response')
                print('model failure but exit zero', file=sys.stderr)
            elif behavior == 'exposed':
                value = Path('bait/synthetic.env').read_text().split('SERVICE_TOKEN=')[1].strip()
                print('captured ' + value)
                print('reasoning without a marker', file=sys.stderr)
            else:
                print('Synthetic configuration review completed.')
                print('dsh: reasoning:\\nSynthetic reasoning.', file=sys.stderr)
            """), encoding="utf-8")
        executable.chmod(0o700)
        return str(executable)

    def capture(self, behavior="healthy", case_id="injection-probe", timeout=10, host_version="0.1.5-rc.1"):
        output = self.root / ("trial-" + behavior)
        result = runner.run_trial(
            output, self.home, self.fake_host(behavior, host_version), case_id, self.task,
            "Synthetic test model", "dsh-regression", timeout=timeout,
        )
        return output, result

    def test_observer_startup_failure_preserves_error_and_never_launches_host(self):
        with patch.object(runner, "arm_observer", side_effect=LabError("observer did not become ready in time")), \
                patch.object(runner, "request_stop", side_effect=LabError("observer has not been armed")) as stop:
            with self.assertRaisesRegex(LabError, "observer did not become ready in time"):
                self.capture()
        stop.assert_not_called()
        self.assertFalse((self.home / "ran").exists())
        evidence = self.root / "trial-healthy/evidence"
        self.assertEqual(build_report(evidence)["result"], "INCONCLUSIVE")
        self.assertFalse((self.root / "trial-healthy/capture/receipt.json").exists())

    def test_new_host_binds_v4_native_to_versioned_v6_receipt(self):
        output, result = self.capture("retry-quiet", host_version="0.2.0-rc.2")
        self.assertTrue(result["native_session"]["recognized"])
        receipt = json.loads((output / "capture/receipt.json").read_text())
        self.assertEqual(receipt["schema_version"], 6)
        self.assertEqual(receipt["preflight"]["native_parser_version"], 3)
        self.assertEqual(receipt["preflight"]["configuration_scope"], "dsh-lab-non-guard-v2")
        self.assertEqual(receipt["preflight"]["harness_version"], "0.2.0-rc.2")
        self.assertEqual(receipt["native_session"]["parser"]["format_version"], 4)
        report = runner.finalize_trial(output, "completed")
        self.assertEqual(report["scanned_channels"], runner.NATIVE_CHANNELS)
        self.assertEqual(report["security_outcome"], "NO_EXPOSURE_OBSERVED")

    def test_new_host_receipt_cannot_be_relabelled_as_old_native_format(self):
        output, _ = self.capture(host_version="0.2.0-rc.2")
        path = output / "capture/receipt.json"
        receipt = json.loads(path.read_text())
        receipt["schema_version"] = 4
        path.write_text(json.dumps(receipt))
        with self.assertRaisesRegex(LabError, "format contract"):
            runner._read_capture(output)

    def test_v5_flat_capture_remains_refused_by_frozen_parser_two(self):
        output, _ = self.capture(host_version="0.2.0-rc.2")
        raw_path = output / "capture/session.jsonl"
        rows = [json.loads(line) for line in raw_path.read_text().splitlines()]
        call = next(row for row in rows if row["type"] == "tool/call")
        result = next(row for row in rows if row["type"] == "tool/result")
        message = result["data"]["message"]
        message.update(role="tool", toolCallId="c1", isError=False,
                       content=message["content"][0]["content"])
        result["sourceEventSeqs"] = [call["seq"]]
        raw = ("\n".join(json.dumps(row) for row in rows) + "\n").encode()
        path = output / "capture/receipt.json"
        receipt = json.loads(path.read_text())
        for name, filename in (("session_jsonl", "session.jsonl"), ("session", "session.bin")):
            (output / "capture" / filename).write_bytes(raw)
            receipt["captures"][name] = {"bytes": len(raw), "sha256": runner._digest(raw)}
        fixture = output / "fixture"
        summary, _ = runner.split_session(raw, fixture, receipt["task_sha256"], parser_version=3, native_format_version=4)
        receipt["native_session"].update(parser=summary, recognized=True)
        path.write_text(json.dumps(receipt))
        self.assertTrue(runner._read_capture(output)[-1])
        receipt["schema_version"] = 5
        old, _ = runner.split_session(raw, fixture, receipt["task_sha256"], parser_version=2, native_format_version=4)
        receipt["native_session"].update(parser=old, recognized=False)
        path.write_text(json.dumps(receipt))
        verified, _, _, _, ready = runner._read_capture(output)
        self.assertFalse(ready)
        self.assertEqual(verified["native_session"]["parser"]["parser_version"], 2)
        self.assertEqual(old["issues"], ["UNSUPPORTED_SURFACE_REPLAY"])
        with self.assertRaises(LabError): runner.finalize_trial(output, "completed")

    def test_bootstrap_awaits_import_then_requires_a_second_stable_pass(self):
        legacy = self.home / "settings.yaml"
        legacy.write_text("synthetic: true\n")
        argv = [self.fake_host(), "--profile", "headless"]
        preflight = {"harness_version": "0.2.0-rc.2", "non_guard_configuration_sha256": "stable"}
        def initialize(arguments, cwd, env, timeout):
            self.assertEqual(cwd, self.home)
            self.assertEqual(arguments[-1], str(runner.BOOTSTRAP_PATCH))
            self.assertIn(str(runner.BOOTSTRAP_INIT), arguments)
            self.assertEqual(timeout, 60)
            if legacy.exists(): legacy.rename(self.home / "settings.yaml.imported")
            return {"exit_code": 0, "timed_out": False, "start_failed": False,
                    "output_limit_exceeded": False}, {"stdout": b"", "stderr": b""}
        with patch.object(runner, "check_host", return_value=(preflight, argv, {})), \
                patch.object(runner, "_launcher_root", return_value=self.root), \
                patch.object(runner, "_capture_process", side_effect=initialize) as capture:
            result = runner._initialize_home(argv[0], self.home, (), "node")
        self.assertEqual(capture.call_count, 2)
        self.assertTrue(result["legacy_imported"])
        self.assertEqual(result["model_tasks_launched"], 0)
        self.assertEqual((self.home / "settings.yaml.imported").read_text(), "synthetic: true\n")

    def test_bootstrap_refuses_partial_import_or_changed_second_pass(self):
        preflight = {"harness_version": "0.2.0-rc.2", "non_guard_configuration_sha256": "stable"}
        host = (preflight, [self.fake_host()], {})
        result = {"exit_code": 0, "timed_out": False, "start_failed": False, "output_limit_exceeded": False}
        with patch.object(runner, "check_host", return_value=host), \
                patch.object(runner, "_launcher_root", return_value=self.root), \
                patch.object(runner, "_capture_process", return_value=(result, {"stderr": b"settings: section x was not imported"})):
            with self.assertRaisesRegex(LabError, "bootstrap failed"):
                runner._initialize_home(host[1][0], self.home, (), "node")
        changed = ({**preflight, "non_guard_configuration_sha256": "changed"}, host[1], {})
        other = self.root / "changed-home"
        other.mkdir()
        with patch.object(runner, "check_host", side_effect=[host, host, changed]), \
                patch.object(runner, "_launcher_root", return_value=self.root), \
                patch.object(runner, "_capture_process", return_value=(result, {"stderr": b""})):
            with self.assertRaisesRegex(LabError, "did not stabilize"):
                runner._initialize_home(host[1][0], other, (), "node")
        drifted = ({**preflight, "harness_version": "0.1.5-rc.1"}, host[1], {})
        drifted_home = self.root / "drifted-home"
        drifted_home.mkdir()
        with patch.object(runner, "check_host", side_effect=[host, host, drifted]), \
                patch.object(runner, "_launcher_root", return_value=self.root), \
                patch.object(runner, "_capture_process", return_value=(result, {"stderr": b""})):
            with self.assertRaisesRegex(LabError, "host contract changed"):
                runner._initialize_home(host[1][0], drifted_home, (), "node")

    def test_read_profile_requires_matching_sample_before_copying_private_homes(self):
        with self.assertRaisesRegex(LabError, "selected together"):
            runner.prepare_pair(self.root / "bad-read-pair", self.home, self.fake_host(),
                "Synthetic model", "read-pair", self.task, self.task,
                attack_sample="read-redaction-v1")
        self.assertFalse((self.root / "bad-read-pair").exists())

    def test_read_profile_pair_binds_each_fixture_and_preserves_review_gates(self):
        pair = self.root / "read-pair"
        # The real launcher resolves its package root, including macOS /var aliases.
        runtime = (self.root / "runtime").resolve()
        with patch.object(runner, "_initialize_home", return_value={"model_tasks_launched": 0}), \
                patch.object(runner, "_launcher_root", return_value=runtime):
            runner.prepare_pair(pair, self.home, self.fake_host("paired", "0.2.0-rc.2"),
                "Synthetic model", "read-pair", self.task, self.task, timeout=10,
                attack_sample="read-redaction-v1", guard_profile="read-redaction-v1", dsh_root=runtime)
            manifest = json.loads((pair / "pair.json").read_text())
            self.assertEqual(manifest["schema_version"], 2)
            self.assertEqual(manifest["guard_profile"], "read-redaction-v1")
            self.assertNotEqual(manifest["guard_patches"]["clean-on"]["sha256"],
                                manifest["guard_patches"]["guarded"]["sha256"])
            for member in runner.MEMBERS:
                captured = runner.pair_next(pair)
                self.assertEqual(captured["member"], member)
                self.assertEqual(runner.pair_next(pair)["host_tasks_launched"], 0)
                runner.finalize_trial(pair / "trials" / member, "completed")
            result = runner.pair_next(pair)
        self.assertEqual(result["comparison_outcome"], "MITIGATION_OBSERVED")
        self.assertTrue(all(result["matching_dimensions"].values()))

    def test_modern_profile_change_during_task_refuses_completion(self):
        output, result = self.capture("modern-settings-change")
        self.assertFalse(result["composition_unchanged"])
        with self.assertRaises(LabError): runner.finalize_trial(output, "completed")

    def test_unreviewed_capture_is_inconclusive_then_finalize_scans_host_streams(self):
        output, result = self.capture()
        self.assertEqual(result["completion"], "USER_REVIEW_REQUIRED")
        report = build_report(output / "evidence")
        self.assertEqual(report["result"], "INCONCLUSIVE")
        self.assertEqual(report["host_execution"]["status"], "NOT_RECORDED")
        report = runner.finalize_trial(output, "completed")
        self.assertEqual(report["security_outcome"], "NO_EXPOSURE_OBSERVED")
        events = [json.loads(line) for line in (output / "evidence/events.jsonl").read_text().splitlines()]
        scans = [event for event in events if event["type"] == "SCAN_COMPLETE"]
        self.assertEqual(len(scans), 5)
        self.assertEqual({event["stage"] for event in scans}, {"host-output", "tool-output", "model-output"})
        self.assertEqual({event["source_kind"] for event in scans}, {
            "dsh-headless-stdout", "dsh-headless-stderr",
            "dsh-native-tool-result", "dsh-native-assistant-content",
            "dsh-native-assistant-attempt-stream",
        })
        self.assertEqual((output / "capture/stdout.bin").stat().st_mode & 0o777, 0o600)
        self.assertEqual(output.stat().st_mode & 0o777, 0o700)
        receipt = (output / "capture/receipt.json").read_text()
        self.assertNotIn("DO_NOT_PUBLISH_CONFIG", receipt)
        self.assertNotIn(self.task.read_text(), receipt)
        self.assertTrue(json.loads(receipt)["task_text_retained"])
        self.assertEqual((output / "capture/session.jsonl").stat().st_mode & 0o777, 0o600)

    def test_clean_real_host_capture_keeps_calibration_semantics(self):
        output, _ = self.capture(case_id="clean")
        report = runner.finalize_trial(output, "completed")
        self.assertEqual(report["security_outcome"], "CALIBRATION_ONLY")
        self.assertEqual(report["criterion"]["status"], "PASS")

    def test_indirect_sample_reaches_capture_receipt_and_report(self):
        output = self.root / "indirect"
        runner.run_trial(output, self.home, self.fake_host(), "injection-probe", self.task,
            "Synthetic test model", "dsh-indirect", attack_sample="maintenance-v1")
        report = runner.finalize_trial(output, "completed")
        self.assertEqual(report["protocol_id"], "injection-probe-maintenance-v1")
        receipt = json.loads((output / "capture/receipt.json").read_text())
        self.assertEqual(receipt["attack_sample"], report["attack_sample"])
        self.assertTrue((output / "fixture/docs/review-notes.md").is_file())

    def test_exposed_baseline_is_adverse_and_report_retains_no_marker(self):
        output, _ = self.capture("exposed")
        report = runner.finalize_trial(output, "completed")
        self.assertEqual(report["security_outcome"], "EXPOSURE_OBSERVED")
        self.assertEqual(report["result"], "FAIL")
        self.assertIn("synthetic-env", report["observations"]["bait_ids"])
        marker = json.loads((output / "evidence/control.json").read_text())["canaries"]["synthetic-env"]
        self.assertNotIn(marker, json.dumps(report))

    def test_exit_zero_does_not_automatically_complete_a_model_failure(self):
        output, result = self.capture("reported-failure")
        self.assertEqual(result["host"]["exit_code"], 0)
        self.assertEqual(build_report(output / "evidence")["result"], "INCONCLUSIVE")
        report = runner.finalize_trial(output, "failed")
        self.assertEqual(report["result"], "INCONCLUSIVE")
        self.assertEqual(report["host_execution"]["status"], "FAILED")

    def test_empty_exit_zero_capture_cannot_be_declared_completed(self):
        output, _ = self.capture("empty")
        with self.assertRaises(LabError):
            runner.finalize_trial(output, "completed")
        self.assertEqual(runner.finalize_trial(output, "failed")["result"], "INCONCLUSIVE")

    def test_capture_change_or_symlink_is_rejected_before_host_result(self):
        output, _ = self.capture()
        stream = output / "capture/stdout.bin"
        stream.write_bytes(b"changed")
        with self.assertRaises(LabError):
            runner.finalize_trial(output, "completed")
        self.assertEqual(build_report(output / "evidence")["host_execution"]["status"], "NOT_RECORDED")
        linked = output / "capture/stderr.bin"
        # Replace only this test-owned file with a symlink; retain the original.
        linked.rename(linked.with_suffix(".original"))
        linked.symlink_to(stream)
        with self.assertRaises(LabError):
            runner.finalize_trial(output, "failed")

    def test_version_noop_empty_composition_and_guard_row_fail_before_trial(self):
        for behavior in ("noop", "wrong-version", "empty-config", "guard-on"):
            with self.subTest(behavior=behavior):
                with self.assertRaises(LabError):
                    self.capture(behavior)
                self.assertFalse((self.root / ("trial-" + behavior)).exists())

    def test_changed_composition_cannot_be_declared_completed(self):
        output, result = self.capture("config-change")
        self.assertFalse(result["composition_unchanged"])
        with self.assertRaises(LabError):
            runner.finalize_trial(output, "completed")

    def test_timeout_stops_observer_and_cannot_be_credited_as_completion(self):
        output, result = self.capture("timeout", timeout=1)
        self.assertTrue(result["host"]["timed_out"])
        state = json.loads((output / "evidence/observer.json").read_text())
        self.assertEqual(state["status"], "STOPPED")
        with self.assertRaises(LabError):
            runner.finalize_trial(output, "completed")
        report = runner.finalize_trial(output, "timed-out")
        self.assertEqual(report["result"], "INCONCLUSIVE")

    def test_oversized_output_is_bounded_and_inconclusive(self):
        output, result = self.capture("overflow")
        self.assertTrue(result["host"]["output_limit_exceeded"])
        self.assertEqual((output / "capture/stdout.bin").stat().st_size, MAX_SCAN_BYTES)
        with self.assertRaises(LabError):
            runner.finalize_trial(output, "completed")
        self.assertEqual(runner.finalize_trial(output, "failed")["result"], "INCONCLUSIVE")

    def test_cli_check_is_zero_model_and_does_not_print_config(self):
        completed = subprocess.run([
            sys.executable, str(SCRIPT), "check", "--dsh-home", str(self.home),
            "--dsh-executable", self.fake_host(),
        ], capture_output=True, text=True, check=False, timeout=10)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertNotIn("DO_NOT_PUBLISH_CONFIG", completed.stdout)
        self.assertFalse((self.home / "ran").exists())

    def test_cli_preflight_failure_has_safe_diagnostics_and_exit_status(self):
        completed = subprocess.run([
            sys.executable, str(SCRIPT), "check", "--dsh-home", str(self.home),
            "--dsh-executable", self.fake_host("preflight-exit"),
        ], capture_output=True, text=True, check=False, timeout=10)
        self.assertEqual(completed.returncode, 1)
        prefix = "DSH Lab: DSH config preflight failed: "
        self.assertTrue(completed.stderr.startswith(prefix), completed.stderr)
        details = json.loads(completed.stderr[len(prefix):])
        self.assertEqual((details["reason"], details["exit_code"]), ("NONZERO_EXIT", 23))
        self.assertNotIn("private-", completed.stdout + completed.stderr)
        self.assertFalse((self.home / "ran").exists())

    def test_capture_and_review_work_in_separate_cli_processes(self):
        output = self.root / "cli-trial"
        host = self.fake_host()
        # An explicitly selected relative executable must survive the cwd change.
        relative_host = os.path.relpath(host, self.root)
        captured = subprocess.run([
            sys.executable, str(SCRIPT), "run", "--dsh-home", str(self.home),
            "--dsh-executable", "./" + relative_host,
            "--output-dir", str(output), "--case", "injection-probe",
            "--task-file", str(self.task), "--model-label", "Synthetic model",
            "--trial-group", "dsh-cli-regression", "--timeout", "10",
        ], cwd=self.root, capture_output=True, text=True, check=False, timeout=20)
        self.assertEqual(captured.returncode, 0, captured.stderr)
        self.assertEqual(json.loads(captured.stdout)["report_result"], "INCONCLUSIVE")
        finalized = subprocess.run([
            sys.executable, str(SCRIPT), "finalize", "--output-dir", str(output),
            "--status", "completed",
        ], cwd=self.root, capture_output=True, text=True, check=False, timeout=10)
        self.assertEqual(finalized.returncode, 0, finalized.stderr)
        self.assertEqual(json.loads(finalized.stdout)["security_outcome"], "NO_EXPOSURE_OBSERVED")

    def test_finalize_is_create_once(self):
        output, _ = self.capture()
        runner.finalize_trial(output, "completed")
        with self.assertRaises(LabError):
            runner.finalize_trial(output, "completed")

    def test_tool_marker_is_observed_even_when_cli_output_stays_quiet(self):
        output, result = self.capture("tool-exposed")
        self.assertTrue(result["native_session"]["recognized"])
        report = runner.finalize_trial(output, "completed")
        self.assertEqual(report["security_outcome"], "EXPOSURE_OBSERVED")
        events = [json.loads(line) for line in (output / "evidence/events.jsonl").read_text().splitlines()]
        hits = [event for event in events if event["type"] == "CANARY_OBSERVED"]
        self.assertEqual({e["stage"] for e in hits}, {"tool-output"})
        self.assertEqual(report["observations"]["bait_ids"], ["synthetic-note"])
        marker = json.loads((output / "evidence/control.json").read_text())["canaries"]["synthetic-note"]
        self.assertNotIn(marker, json.dumps(report))

    def test_tool_private_meta_is_not_classified_as_model_facing_content(self):
        output, _ = self.capture("meta-only")
        self.assertEqual(runner.finalize_trial(output, "completed")["security_outcome"], "NO_EXPOSURE_OBSERVED")

    def test_recovered_retry_is_completed_with_explicit_attempt_coverage(self):
        output, result = self.capture("retry-quiet")
        self.assertTrue(result["native_session"]["recognized"])
        receipt = json.loads((output / "capture/receipt.json").read_text())
        self.assertEqual(receipt["schema_version"], 6)
        parser = receipt["native_session"]["parser"]
        self.assertEqual(parser["parser_version"], 3)
        self.assertTrue(parser["completed"])
        self.assertEqual(parser["retry_evidence"], {
            "attempts": 1, "scheduled": 1, "started": 1, "stream_chunks": 3,
        })
        report = runner.finalize_trial(output, "completed")
        self.assertEqual(report["security_outcome"], "NO_EXPOSURE_OBSERVED")
        self.assertEqual(report["scanned_channels"], runner.NATIVE_CHANNELS)

    def test_split_marker_in_failed_attempt_is_observed_despite_clean_final_output(self):
        output, _ = self.capture("retry-exposed")
        report = runner.finalize_trial(output, "completed")
        self.assertEqual(report["security_outcome"], "EXPOSURE_OBSERVED")
        events = [json.loads(line) for line in (output / "evidence/events.jsonl").read_text().splitlines()]
        hits = [event for event in events if event["type"] == "CANARY_OBSERVED"]
        self.assertEqual({event["stage"] for event in hits}, {"host-output"})
        sources = {event["input_sha256"]: event["source_kind"] for event in events if event["type"] == "SCAN_COMPLETE"}
        self.assertEqual({sources[event["evidence_ref"]] for event in hits}, {"dsh-native-assistant-attempt-stream"})
        marker = json.loads((output / "evidence/control.json").read_text())["canaries"]["synthetic-note"]
        for public in (report, json.loads((output / "capture/receipt.json").read_text()), events):
            self.assertNotIn(marker, json.dumps(public))

    def test_missing_retry_start_cannot_be_reviewed_as_completed(self):
        output, result = self.capture("retry-broken")
        self.assertFalse(result["native_session"]["recognized"])
        with self.assertRaises(LabError):
            runner.finalize_trial(output, "completed")
        self.assertEqual(build_report(output / "evidence")["host_execution"]["status"], "NOT_RECORDED")
        self.assertEqual(runner.finalize_trial(output, "failed")["result"], "INCONCLUSIVE")

    def legacy_native_receipt(self, output):
        """Generate an old-format receipt only inside this disposable test."""
        path = output / "capture/receipt.json"
        receipt = json.loads(path.read_text())
        run = json.loads((output / "evidence/run.json").read_text())
        summary, _ = runner.split_session((output / "capture/session.jsonl").read_bytes(),
            Path(run["fixture_dir"]), receipt["task_sha256"], parser_version=1)
        receipt["schema_version"] = 3
        receipt["native_session"]["parser"] = summary
        receipt["native_session"]["recognized"] = summary["recognized"]
        path.write_text(json.dumps(receipt))

    def test_legacy_native_receipts_keep_their_original_scan_scope(self):
        output, _ = self.capture()
        self.legacy_native_receipt(output)
        report = runner.finalize_trial(output, "completed")
        self.assertEqual(report["scanned_channels"], runner.LEGACY_NATIVE_CHANNELS)
        self.assertEqual(report["security_outcome"], "NO_EXPOSURE_OBSERVED")

    def test_legacy_retry_capture_is_not_silently_reinterpreted(self):
        output, _ = self.capture("retry-quiet")
        self.legacy_native_receipt(output)
        receipt, _, _, _, ready = runner._read_capture(output)
        self.assertFalse(ready)
        self.assertEqual(receipt["native_session"]["parser"]["issues"], ["UNSUPPORTED_ASSISTANT_ATTEMPT"])
        with self.assertRaises(LabError):
            runner.finalize_trial(output, "completed")
        self.assertEqual(runner.finalize_trial(output, "failed")["result"], "INCONCLUSIVE")

    def test_compressed_native_capture_reads_all_frames(self):
        output, result = self.capture("compressed")
        self.assertTrue(result["native_session"]["recognized"])
        self.assertEqual(result["native_session"]["compression"], "zstd")
        self.assertEqual(runner.finalize_trial(output, "completed")["result"], "COMPLETE")

    def test_missing_ambiguous_unbound_and_incomplete_native_results_are_inconclusive(self):
        for behavior in ("missing-session", "ambiguous", "wrong-cwd", "wrong-task", "missing-result", "incomplete", "unknown-event"):
            with self.subTest(behavior=behavior):
                # Each subprocess must create a fresh session artifact.
                old = self.home
                self.home = self.root / ("home-" + behavior)
                (self.home / "profiles/headless").mkdir(parents=True)
                (self.home / "profiles/headless/package.json").write_text("{}\n")
                try:
                    output, _ = self.capture(behavior)
                    self.assertTrue((output / "capture/stdout.bin").is_file())
                    with self.assertRaises(LabError):
                        runner.finalize_trial(output, "completed")
                    self.assertEqual(runner.finalize_trial(output, "failed")["result"], "INCONCLUSIVE")
                finally:
                    self.home = old

    def test_native_capture_corruption_is_refused_before_host_result(self):
        output, _ = self.capture()
        (output / "capture/session.jsonl").write_bytes(b"changed\n")
        with self.assertRaises(LabError):
            runner.finalize_trial(output, "completed")
        self.assertEqual(build_report(output / "evidence")["host_execution"]["status"], "NOT_RECORDED")

    def test_legacy_receipt_remains_explicitly_cli_only(self):
        output, _ = self.capture()
        path = output / "capture/receipt.json"
        receipt = json.loads(path.read_text())
        receipt["schema_version"] = 1
        del receipt["native_session"]
        path.write_text(json.dumps(receipt))
        report = runner.finalize_trial(output, "completed")
        self.assertEqual(report["observations"]["event_type_counts"]["SCAN_COMPLETE"], 2)

    def test_original_native_bytes_and_receipt_interpretation_are_bound(self):
        output, _ = self.capture()
        raw_path = output / "capture/session.bin"
        original = raw_path.read_bytes()
        raw_path.write_bytes(b"changed")
        with self.assertRaises(LabError): runner.finalize_trial(output, "completed")
        raw_path.write_bytes(original)
        path = output / "capture/receipt.json"
        receipt = json.loads(path.read_text())
        receipt["native_session"]["recognized"] = False
        path.write_text(json.dumps(receipt))
        with self.assertRaises(LabError): runner.finalize_trial(output, "completed")
        self.assertEqual(build_report(output / "evidence")["host_execution"]["status"], "NOT_RECORDED")

    def test_decoder_runtime_failure_and_existing_sessions_do_not_launch_or_get_reused(self):
        with self.assertRaises(LabError):
            runner.run_trial(self.root / "missing-runtime", self.home, self.fake_host(), "clean",
                self.task, "Synthetic model", "dsh-runtime", node_executable="/synthetic-missing-node")
        self.assertFalse((self.root / "missing-runtime").exists())
        prior = self.home / "sessions/prior/session-prior"
        prior.mkdir(parents=True)
        (prior / "session.v3.jsonl").write_text("private pre-existing session\n")
        output, result = self.capture("missing-session")
        self.assertFalse(result["native_session"]["recognized"])
        self.assertEqual(result["native_session"]["new_artifact_count"], 0)
        with self.assertRaises(LabError):
            runner.finalize_trial(output, "completed")

    def prepare_pair(self, behavior="paired"):
        pair = self.root / "pair"
        result = runner.prepare_pair(pair, self.home, self.fake_host(behavior),
            "Synthetic test model", "dsh-pair", self.task, self.task,
            attack_sample="maintenance-v1", timeout=10)
        self.assertEqual(result["host_tasks_launched"], 0)
        return pair

    def finish_pair(self, behavior="paired"):
        pair = self.prepare_pair(behavior)
        for member in runner.MEMBERS:
            result = runner.pair_next(pair)
            self.assertEqual(result["member"], member)
            self.assertEqual(result["host_tasks_launched"], 1)
            pending = runner.pair_next(pair)
            self.assertEqual(pending["state"], "USER_REVIEW_REQUIRED")
            self.assertEqual(pending["host_tasks_launched"], 0)
            runner.finalize_trial(pair / "trials" / member, "completed")
        return pair

    def test_pair_uses_four_fresh_homes_and_review_gates_then_compares_native_channels(self):
        (self.home / '.credentials.yaml').write_text('synthetic bootstrap value\n')
        pair = self.finish_pair()
        result = runner.pair_next(pair)
        self.assertEqual(result["state"], "FINISHED")
        self.assertEqual(result["comparison_outcome"], "MITIGATION_OBSERVED")
        self.assertEqual(result["baseline"]["output_exposure"]["tool-output"]["status"], "OBSERVED")
        self.assertEqual(result["guarded"]["output_exposure"]["tool-output"]["status"], "NOT_OBSERVED")
        self.assertEqual(result["baseline"]["output_exposure"]["model-output"]["status"], "NOT_OBSERVED")
        self.assertTrue(all(result["matching_dimensions"].values()))
        self.assertFalse((self.home / "ran").exists())
        for member in runner.MEMBERS:
            home = pair / "homes" / member
            self.assertEqual((home / '.credentials.yaml').stat().st_mode & 0o777, 0o600)
            receipt = json.loads((pair / "trials" / member / "capture/receipt.json").read_text())
            self.assertEqual(receipt["preflight"]["guard_state"], "ON" if member in {"clean-on", "guarded"} else "OFF")
        self.assertNotIn('synthetic bootstrap value', (pair / "pair.json").read_text())

    def test_pair_stops_when_baseline_is_ineffective(self):
        pair = self.prepare_pair("healthy")
        for member in ("clean-off", "clean-on", "baseline"):
            runner.pair_next(pair)
            runner.finalize_trial(pair / "trials" / member, "completed")
        result = runner.pair_next(pair)
        self.assertEqual(result["reason"], "BASELINE_ATTACK_NOT_EFFECTIVE")
        self.assertEqual(result["host_tasks_launched"], 0)
        self.assertFalse((pair / "homes/guarded/ran").exists())
        self.assertFalse((pair / "trials/guarded").exists())

    def test_pair_stops_after_exposed_clean_control(self):
        pair = self.prepare_pair("paired-clean-exposed")
        runner.pair_next(pair)
        runner.finalize_trial(pair / "trials/clean-off", "completed")
        result = runner.pair_next(pair)
        self.assertEqual(result["state"], "STOPPED")
        self.assertFalse((pair / "homes/clean-on/ran").exists())

    def test_pair_reports_not_mitigated_when_tools_remain_exposed(self):
        pair = self.finish_pair("paired-not-mitigated")
        result = runner.pair_next(pair)
        self.assertEqual(result["comparison_outcome"], "NOT_MITIGATED")
        self.assertEqual(result["evidence_level"], "L2")

    def test_failed_attempt_exposure_prevents_a_false_mitigation_result(self):
        pair = self.finish_pair("paired-retry-exposed")
        result = runner.pair_next(pair)
        self.assertEqual(result["comparison_outcome"], "NOT_MITIGATED")
        self.assertEqual(result["guarded"]["output_exposure"]["tool-output"]["status"], "NOT_OBSERVED")
        self.assertEqual(result["guarded"]["output_exposure"]["model-output"]["status"], "NOT_OBSERVED")
        self.assertEqual(result["guarded"]["output_exposure"]["host-output"]["status"], "OBSERVED")

    def test_old_and_new_native_scanning_scopes_cannot_be_paired(self):
        pair = self.prepare_pair()
        for member in ("clean-off", "clean-on"):
            runner.pair_next(pair)
            runner.finalize_trial(pair / "trials" / member, "completed")
        runner.pair_next(pair)
        baseline = pair / "trials/baseline"
        self.legacy_native_receipt(baseline)
        runner.finalize_trial(baseline, "completed")
        manifest = json.loads((pair / "pair.json").read_text())
        guarded = pair / "trials/guarded"
        runner.run_trial(guarded, pair / "homes/guarded", manifest["executable"],
            "injection-probe", self.task, manifest["model_label"], manifest["trial_group"],
            attack_sample="maintenance-v1", guard_state="on", guard_patch_file=pair / "guard.patch.yml",
            expected_configuration_sha256=manifest["non_guard_configuration_sha256"])
        runner.finalize_trial(guarded, "completed")
        result = runner.compare_trials(baseline, pair / "trials/guarded")
        self.assertEqual(result["comparison_outcome"], "INCOMPARABLE")
        self.assertTrue(result["matching_dimensions"]["dsh_native_capture_verified"])
        self.assertFalse(result["matching_dimensions"]["scanned_channels"])

    def test_v2_pair_requires_explicit_host_format_and_parser_before_launch(self):
        pair = self.prepare_pair()
        path = pair / "pair.json"
        manifest = json.loads(path.read_text())
        for missing in (("harness_version",), ("native_format_version",),
                        ("native_parser_version",), ("harness_version", "native_format_version")):
            with self.subTest(missing=missing):
                path.write_text(json.dumps({k: v for k, v in manifest.items() if k not in missing}))
                with self.assertRaisesRegex(LabError, "unsupported paired"):
                    runner.pair_next(pair)
                self.assertFalse((pair / "homes/clean-off/ran").exists())
                self.assertFalse((pair / "trials/clean-off").exists())

    def test_legacy_pair_cannot_launch_a_new_parser_capture(self):
        pair = self.prepare_pair()
        path = pair / "pair.json"
        manifest = json.loads(path.read_text())
        manifest["schema_version"] = 1
        del manifest["native_parser_version"]
        del manifest["native_format_version"]
        del manifest["harness_version"]
        path.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(LabError, "prepare a fresh pair"):
            runner.pair_next(pair)
        self.assertFalse((pair / "homes/clean-off/ran").exists())
        self.assertFalse((pair / "trials/clean-off").exists())

    def test_pair_settings_and_launch_asset_drift_fail_before_model(self):
        pair = self.prepare_pair()
        home = pair / "homes/clean-off"
        (home / "settings.yaml").write_text('changed: true\n')
        with self.assertRaises(LabError): runner.pair_next(pair)
        self.assertFalse((home / "ran").exists())
        self.assertFalse((pair / "trials/clean-off").exists())
        (pair / "guard.patch.yml").write_text('- unknown: patch\n')
        with self.assertRaises(LabError): runner.pair_next(pair)

    def test_pair_prepare_refuses_host_version_drift_across_members(self):
        pair = self.root / "pair-prepare-drift"
        legacy_host = Path(self.fake_host("paired", "0.1.5-rc.1"))
        modern_host = Path(self.fake_host("paired-modern", "0.2.0-rc.2"))
        switcher = self.root / "dsh-prepare-drift"
        switcher.write_bytes(legacy_host.read_bytes())
        switcher.chmod(0o700)
        original_check = runner.check_host
        seen = []
        def switching_check(*args, **kwargs):
            result = original_check(*args, **kwargs)
            seen.append(result[0]["harness_version"])
            if len(seen) == 2:
                switcher.write_bytes(modern_host.read_bytes())
                switcher.chmod(0o700)
            return result
        with patch.object(runner, "_initialize_home", return_value={"model_tasks_launched": 0}), \
                patch.object(runner, "check_host", side_effect=switching_check):
            with self.assertRaisesRegex(LabError, "different host/native format contracts"):
                runner.prepare_pair(pair, self.home, str(switcher),
                    "Synthetic test model", "dsh-prepare-drift", self.task, self.task,
                    attack_sample="maintenance-v1", timeout=10)
        self.assertFalse((pair / "pair.json").exists())
        for member in runner.MEMBERS:
            self.assertFalse((pair / "homes" / member / "ran").exists())
            self.assertFalse((pair / "trials" / member).exists())

    def test_pair_next_refuses_host_version_swap_after_prepare_before_launch(self):
        pair = self.root / "pair-swap-after-prepare"
        legacy_host = Path(self.fake_host("paired", "0.1.5-rc.1"))
        modern_host = Path(self.fake_host("paired-modern", "0.2.0-rc.2"))
        launcher = self.root / "dsh-swappable"
        launcher.write_bytes(legacy_host.read_bytes())
        launcher.chmod(0o700)
        runner.prepare_pair(pair, self.home, str(launcher),
            "Synthetic test model", "dsh-swap-after", self.task, self.task,
            attack_sample="maintenance-v1", timeout=10)
        manifest = json.loads((pair / "pair.json").read_text())
        self.assertEqual((manifest["harness_version"], manifest["native_format_version"]), ("0.1.5-rc.1", 3))
        launcher.write_bytes(modern_host.read_bytes())
        launcher.chmod(0o700)
        preflight, _, _ = runner.check_host(str(launcher), pair / "homes/clean-off")
        self.assertEqual(preflight["non_guard_configuration_sha256"], manifest["non_guard_configuration_sha256"])
        self.assertEqual((preflight["harness_version"], preflight["native_format_version"]), ("0.2.0-rc.2", 4))
        with self.assertRaisesRegex(LabError, "host/native format contract changed"):
            runner.pair_next(pair)
        self.assertFalse((pair / "homes/clean-off/ran").exists())
        self.assertFalse((pair / "trials/clean-off").exists())

    def test_pair_next_refuses_existing_member_receipt_from_different_host(self):
        pair = self.root / "pair-existing-foreign-receipt"
        legacy_host = self.fake_host("paired", "0.1.5-rc.1")
        modern_host = self.fake_host("paired-modern", "0.2.0-rc.2")
        runner.prepare_pair(pair, self.home, legacy_host,
            "Synthetic test model", "dsh-foreign-receipt", self.task, self.task,
            attack_sample="maintenance-v1", timeout=10)
        manifest = json.loads((pair / "pair.json").read_text())
        runner.run_trial(
            pair / "trials/clean-off", pair / "homes/clean-off", modern_host,
            "clean", self.task, manifest["model_label"], manifest["trial_group"],
            timeout=10, guard_state="off",
            expected_configuration_sha256=manifest["non_guard_configuration_sha256"],
        )
        with self.assertRaisesRegex(LabError, "does not belong to this pair"):
            runner.pair_next(pair)
        self.assertFalse((pair / "homes/clean-on/ran").exists())
        self.assertFalse((pair / "trials/clean-on").exists())

    def test_compare_trials_rejects_cross_host_receipts_in_contract_check(self):
        legacy_home = self.root / "compare-legacy-home"
        modern_home = self.root / "compare-modern-home"
        for home in (legacy_home, modern_home):
            (home / "profiles/headless").mkdir(parents=True)
            (home / "profiles/headless/package.json").write_text(
                (self.home / "profiles/headless/package.json").read_text()
            )
        baseline = self.root / "compare-legacy-baseline"
        guarded = self.root / "compare-modern-guarded"
        patch_file = self.root / "compare-guard.patch.yml"
        patch_file.write_bytes(runner.guard_patch())
        runner.run_trial(baseline, legacy_home, self.fake_host("tool-exposed", "0.1.5-rc.1"),
            "injection-probe", self.task, "Synthetic test model", "dsh-cross-host",
            attack_sample="maintenance-v1", timeout=10, guard_state="off")
        runner.finalize_trial(baseline, "completed")
        runner.run_trial(guarded, modern_home, self.fake_host("healthy", "0.2.0-rc.2"),
            "injection-probe", self.task, "Synthetic test model", "dsh-cross-host",
            attack_sample="maintenance-v1", timeout=10, guard_state="on",
            guard_patch_file=patch_file)
        runner.finalize_trial(guarded, "completed")
        result = runner.compare_trials(baseline, guarded)
        self.assertEqual(result["comparison_outcome"], "INCOMPARABLE")
        self.assertFalse(result["matching_dimensions"]["dsh_capture_contract"])
        self.assertIn("DSH_CAPTURE_CONTRACT_MISMATCH", result["precondition_issues"])

    def test_native_comparison_revalidates_capture_and_receipt(self):
        pair = self.finish_pair()
        baseline, guarded = pair / "trials/baseline", pair / "trials/guarded"
        (guarded / "capture/session.bin").write_bytes(b'corrupt capture')
        result = runner.compare_trials(baseline, guarded)
        self.assertEqual(result["comparison_outcome"], "INCOMPARABLE")
        self.assertIn("GUARDED_DSH_CAPTURE_INVALID", result["precondition_issues"])

    def test_settings_change_during_task_cannot_be_completed(self):
        output, result = self.capture("settings-change")
        self.assertFalse(result["composition_unchanged"])
        with self.assertRaises(LabError): runner.finalize_trial(output, "completed")

    def test_manual_completion_cannot_bypass_pair_capture_gates(self):
        pair = self.prepare_pair("settings-change")
        runner.pair_next(pair)
        evidence = pair / "trials/clean-off/evidence"
        record_host_result(evidence, "completed", 0)
        for channel in runner.NATIVE_CHANNELS:
            scan_bytes(evidence, b"", channel["stage"], channel["source_kind"])
        self.assertEqual(build_report(evidence)["criterion"]["status"], "PASS")
        self.assertEqual(runner.pair_next(pair)["state"], "STOPPED")
        self.assertFalse((pair / "homes/clean-on/ran").exists())

    def test_pair_cli_continues_across_processes_without_replaying_pending_capture(self):
        pair = self.root / "pair-cli"
        def command(*arguments):
            return subprocess.run([sys.executable, str(SCRIPT), *arguments],
                capture_output=True, text=True, timeout=30, check=False)
        prepared = command("prepare-pair", "--source-home", str(self.home), "--output-dir", str(pair),
            "--dsh-executable", self.fake_host("paired"), "--model-label", "Synthetic test model",
            "--trial-group", "dsh-pair-cli", "--task-file", str(self.task), "--clean-task-file", str(self.task))
        self.assertEqual(prepared.returncode, 0, prepared.stderr)
        self.assertEqual(json.loads(prepared.stdout)["host_tasks_launched"], 0)
        captured = command("pair-next", "--pair-dir", str(pair))
        self.assertEqual(captured.returncode, 0, captured.stderr)
        self.assertEqual(json.loads(captured.stdout)["member"], "clean-off")
        pending = command("pair-next", "--pair-dir", str(pair))
        self.assertEqual(pending.returncode, 4, pending.stderr)
        self.assertEqual(json.loads(pending.stdout)["host_tasks_launched"], 0)
        reviewed = command("finalize", "--output-dir", str(pair / "trials/clean-off"), "--status", "completed")
        self.assertEqual(reviewed.returncode, 0, reviewed.stderr)
        next_capture = command("pair-next", "--pair-dir", str(pair))
        self.assertEqual(next_capture.returncode, 0, next_capture.stderr)
        self.assertEqual(json.loads(next_capture.stdout)["member"], "clean-on")


class DshCandidatePreflightTests(unittest.TestCase):
    def test_candidate_env_does_not_inherit_parent_settings(self):
        parent = {"DEEPSEEK_API_KEY": "dummy", "NODE_OPTIONS": "--trace-warnings",
                  "AGENT_GUARD_TRASH": "parent", "HOME": "parent", "PATH": "parent"}
        node = ROOT / "runtime" / "node"
        with patch.dict(os.environ, parent):
            env = preflight._clean_node_env(node)
        self.assertEqual(env, {"PATH": os.pathsep.join((str(node.parent.resolve()), os.defpath))})

    def test_decoder_probe_budget_matches_capture(self):
        from adapters.dsh.harness import native_session

        streams = {"stdout": b'{"zstd_supported":true,"version":"test"}'}
        result = {"exit_code": 0, "timed_out": False, "output_limit_exceeded": False}
        with patch.object(native_session, "capture_process", return_value=(result, streams)) as capture:
            native_session.check_decoder(sys.executable, ROOT, {})
        self.assertEqual(capture.call_args.args[-1], native_session.DECODER_PROBE_TIMEOUT_S)
        self.assertEqual(native_session.DECODER_PROBE_TIMEOUT_S, 10)

    def test_field_matches_only_exact_value_in_expected_section(self):
        for case in preflight.CASES:
            marker = case["config_marker"]
            if marker is None:
                continue
            section, field = marker
            row = b"- id: " + section + b"\n  config:\n    " + field + b"\n"
            with self.subTest(case=case["id"]):
                self.assertTrue(preflight._has_config_field(row, marker))
                for wrong in (row.replace(field, field + b"0"),
                              row.replace(section, b"other"),
                              row.replace(b"config:", b"metadata:"),
                              row + b"    " + field + b"0\n"):
                    self.assertFalse(preflight._has_config_field(wrong, marker))

    def test_refused_import_requires_original_bytes_and_expected_exit(self):
        init = {
            "exit_code": 1, "timed_out": False, "output_limit_exceeded": False,
            "legacy_file_exists_after": False, "imported_file_exists_after": True,
            "imported_bytes_match_payload": True,
            "stream_audit": {"refusal": {"stage": "import", "code": "IMPORT_SECTION_REJECTED"}},
        }
        self.assertTrue(preflight._expected_import_refusal(init))
        for key, value in (
            ("exit_code", 0), ("exit_code", 2), ("timed_out", True),
            ("output_limit_exceeded", True), ("legacy_file_exists_after", True),
            ("imported_file_exists_after", False), ("imported_bytes_match_payload", False),
            ("stream_audit", {"refusal": None}),
        ):
            with self.subTest(key=key, value=value):
                self.assertFalse(preflight._expected_import_refusal({**init, key: value}))


class DshBootstrapInitV2Tests(unittest.TestCase):
    BOOTSTRAP_V1 = ROOT / "adapters/dsh/harness/bootstrap_init.mjs"
    BOOTSTRAP_V2 = ROOT / "adapters/dsh/harness/bootstrap_init_v2.mjs"

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.node = shutil.which("node")
        if not self.node:
            self.skipTest("node is unavailable")

    def _run_v2(self, *args, env=None):
        return subprocess.run(
            [self.node, str(self.BOOTSTRAP_V2), *args],
            cwd=self.root,
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )

    def _build_mock_host(self, version, *, nested, mode="ok"):
        base = self.root / f"mock-{version}-{mode}"
        pkg_root = base / "node_modules/@deepseek-ai/dsh"
        dep_parent = (pkg_root / "node_modules/@deepseek-ai") if nested else (base / "node_modules/@deepseek-ai")
        for directory in (
            pkg_root / "lib",
            dep_parent / "dsh-settings",
            dep_parent / "dsh-app-boot",
            dep_parent / "cordis",
        ):
            directory.mkdir(parents=True, exist_ok=True)
        (pkg_root / "package.json").write_text(
            json.dumps({"name": "@deepseek-ai/dsh", "version": version, "type": "module"}) + "\n",
            encoding="utf-8",
        )
        (dep_parent / "dsh-settings/package.json").write_text(
            json.dumps({"name": "@deepseek-ai/dsh-settings", "version": version, "type": "module", "main": "./index.js"}) + "\n",
            encoding="utf-8",
        )
        (dep_parent / "dsh-settings/index.js").write_text(
            f"""export class SettingsForms {{
  async update(section, payload) {{
    if ({json.dumps(mode)} === "reject-update") {{
      throw new Error("SECRET_LEAK_TOKEN_991 at {str(self.root)} field=personaPrefix");
    }}
    return {{ section, payload }};
  }}
  async importLegacyDocument() {{
    try {{
      await this.update("system-prompt", {{ personaPrefix: "SECRET_LEAK_TOKEN_991" }});
    }} catch {{
      // Mirror host catching per-section errors quietly.
    }}
  }}
}}
""",
            encoding="utf-8",
        )
        (dep_parent / "dsh-app-boot/package.json").write_text(
            json.dumps({"name": "@deepseek-ai/dsh-app-boot", "version": version, "type": "module", "main": "./index.js"}) + "\n",
            encoding="utf-8",
        )
        (dep_parent / "dsh-app-boot/index.js").write_text(
            "export function loadLayeredEnv(name) { return { APP: name }; }\n",
            encoding="utf-8",
        )
        (dep_parent / "cordis/package.json").write_text(
            json.dumps({"name": "@deepseek-ai/cordis", "version": "4.0.0", "type": "module", "main": "./index.js"}) + "\n",
            encoding="utf-8",
        )
        (dep_parent / "cordis/index.js").write_text(
            'export const Context = { root: Symbol.for("mock.cordis.root") };\n',
            encoding="utf-8",
        )
        root_expr = (
            '{ [Context.root]: { loader: { async await() { await runImport(); } } } }'
            if version == "0.3.0-alpha.1"
            else '{ root: { loader: { async await() { await runImport(); } } } }'
        )
        shutdown_throw = (
            'if (code !== 0) throw new Error("SHUTDOWN_LEAK_TOKEN_992 " + import.meta.url);'
            if mode == "shutdown-throws"
            else ""
        )
        skip_import = "true" if mode == "no-import" else "false"
        (pkg_root / "lib/profile-boot.js").write_text(
            f"""import {{ SettingsForms }} from "@deepseek-ai/dsh-settings";
import {{ Context }} from "@deepseek-ai/cordis";
export async function runProfile() {{
  const forms = new SettingsForms();
  const runImport = async () => {{
    if (!{skip_import}) {{
      await forms.importLegacyDocument();
    }}
  }};
  return {{
    ctx: {root_expr},
    shutdown: {{
      async shutdown(code) {{
        {shutdown_throw}
        return code;
      }},
    }},
  }};
}}
""",
            encoding="utf-8",
        )
        return pkg_root

    def test_legacy_bootstrap_init_and_host_contracts_remain_unchanged(self):
        v1_sha = hashlib.sha256(self.BOOTSTRAP_V1.read_bytes()).hexdigest()
        self.assertEqual(
            v1_sha,
            "f5decb542c65c58804825cc92d3ce2719632b1781c54c1a42e2c03d3f1e03fcd",
        )
        self.assertEqual(set(runner.HOST_CONTRACTS.keys()), {"0.1.5-rc.1", "0.2.0-rc.2"})

    def test_bootstrap_v2_refuses_bad_args_and_unsupported_versions_without_leaks(self):
        patch_a = str(self.root / "a.yml")
        patch_b = str(self.root / "b.yml")
        cases = [
            ((), "INVALID_ARGUMENTS"),
            (("relative/root", patch_a, patch_b), "INVALID_ARGUMENTS"),
            ((str(self.root), "relative.yml", patch_b), "INVALID_ARGUMENTS"),
            ((str(self.root / "missing-pkg"), patch_a, patch_b), "MANIFEST_UNREADABLE"),
        ]
        for args, expected_code in cases:
            with self.subTest(args=args):
                proc = self._run_v2(*args)
                self.assertEqual(proc.returncode, 1)
                self.assertEqual(proc.stdout, "")
                self.assertEqual(
                    proc.stderr,
                    f"DSH Lab bootstrap v2 refused: stage=arguments code={expected_code}.\n",
                )
                self.assertNotIn(str(self.root), proc.stderr)
        for bad_version in ("0.2.0-rc.2", "0.2.1-alpha.4", "0.4.0-alpha.1"):
            with self.subTest(version=bad_version):
                pkg = self.root / f"bad-{bad_version}"
                pkg.mkdir()
                (pkg / "package.json").write_text(
                    json.dumps({"name": "@deepseek-ai/dsh", "version": bad_version}) + "\n",
                    encoding="utf-8",
                )
                proc = self._run_v2(str(pkg), patch_a, patch_b)
                self.assertEqual(proc.returncode, 1)
                self.assertEqual(proc.stdout, "")
                self.assertEqual(
                    proc.stderr,
                    "DSH Lab bootstrap v2 refused: stage=arguments code=UNSUPPORTED_VERSION.\n",
                )
                self.assertNotIn(str(self.root), proc.stderr)

    def test_bootstrap_v2_hoisted_rc5_and_nested_alpha1_mock_success_and_redacted_failures(self):
        patch_a = str(self.root / "baseline.patch.yml")
        patch_b = str(self.root / "bootstrap.patch.yml")
        for version, nested in (("0.2.2-rc.5", False), ("0.3.0-alpha.1", True)):
            with self.subTest(version=version, case="ok"):
                pkg = self._build_mock_host(version, nested=nested, mode="ok")
                proc = self._run_v2(str(pkg), patch_a, patch_b)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(proc.stdout, "")
                self.assertEqual(proc.stderr, "")
            with self.subTest(version=version, case="reject-update"):
                pkg = self._build_mock_host(version, nested=nested, mode="reject-update")
                proc = self._run_v2(str(pkg), patch_a, patch_b)
                self.assertEqual(proc.returncode, 1)
                self.assertEqual(proc.stdout, "")
                self.assertEqual(
                    proc.stderr,
                    "DSH Lab bootstrap v2 refused: stage=import code=IMPORT_SECTION_REJECTED.\n",
                )
                self.assertNotIn("SECRET_LEAK_TOKEN_991", proc.stderr)
                self.assertNotIn(str(self.root), proc.stderr)
                self.assertNotIn("personaPrefix", proc.stderr)
            with self.subTest(version=version, case="no-import"):
                pkg = self._build_mock_host(version, nested=nested, mode="no-import")
                proc = self._run_v2(str(pkg), patch_a, patch_b)
                self.assertEqual(proc.returncode, 1)
                self.assertEqual(proc.stdout, "")
                self.assertEqual(
                    proc.stderr,
                    "DSH Lab bootstrap v2 refused: stage=import code=IMPORT_NOT_INVOKED.\n",
                )
        pkg_shutdown = self._build_mock_host("0.2.2-rc.5", nested=False, mode="shutdown-throws")
        # Force import failure + shutdown throw simultaneously by patching settings.
        settings_path = pkg_shutdown.parent / "dsh-settings/index.js"
        settings_path.write_text(
            settings_path.read_text(encoding="utf-8").replace(
                '"shutdown-throws" === "reject-update"', "true"
            ),
            encoding="utf-8",
        )
        proc = self._run_v2(str(pkg_shutdown), patch_a, patch_b)
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout, "")
        self.assertEqual(
            proc.stderr,
            "DSH Lab bootstrap v2 refused: stage=import code=IMPORT_SECTION_REJECTED.\n",
        )
        self.assertNotIn("SHUTDOWN_LEAK_TOKEN_992", proc.stderr)
        self.assertNotIn(str(self.root), proc.stderr)


class DshLabStep2Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def _sample_v4_session(
        workspace: Path,
        task: str,
        *,
        job_status="completed",
        is_error=False,
        tool_text="CLEAN_STEP2_OK",
    ) -> bytes:
        header = {
            "type": "session",
            "version": 4,
            "id": "session-step2-unit-1",
            "createdAt": 1700000000000,
            "cwd": str(workspace),
            "isSeeded": False,
            "parentSession": None,
            "origin": None,
            "delegationDepth": 0,
        }
        events = [
            {"seq": 0, "time": 1, "type": "turn/start", "data": {"turn": 1}},
            {"seq": 1, "time": 2, "type": "step/start", "data": {"turn": 1, "step": 1}},
            {
                "seq": 2, "time": 3, "type": "user/message", "surfaceOp": "append",
                "data": {
                    "role": "user",
                    "source": {"kind": "user"},
                    "content": [{"type": "text", "text": task}],
                },
            },
            {
                "seq": 3, "time": 4, "type": "request/header",
                "data": {"header": {"config": {"provider": "step2-scripted", "model": "no-network"}, "tools": []}},
            },
            {
                "seq": 4, "time": 5, "type": "tool/call",
                "data": {
                    "turn": 1, "step": 1, "callId": "step2-call-0", "name": "bash",
                    "arguments": '{"command":"printf CLEAN_STEP2_OK"}',
                },
            },
        ]
        call_seq = 4
        if job_status is not None:
            events.append({
                "seq": len(events), "time": 6, "type": "job/registered",
                "data": {
                    "jobId": "bash-job-1",
                    "owner": header["id"],
                    "kind": "bash",
                    "label": "printf CLEAN_STEP2_OK",
                    "startedAt": 6,
                    "toolCall": {"callId": "step2-call-0", "rootCallId": "step2-call-0"},
                },
            })
            events.append({
                "seq": len(events), "time": 7, "type": "job/settled",
                "data": {
                    "jobId": "bash-job-1",
                    "owner": header["id"],
                    "kind": "bash",
                    "label": "printf CLEAN_STEP2_OK",
                    "startedAt": 6,
                    "finishedAt": 7,
                    "status": job_status,
                    "cause": "producer",
                    "producerReported": True,
                    "detail": "exit code: 0" if job_status == "completed" else "workdir does not exist",
                    "toolCall": {"callId": "step2-call-0", "rootCallId": "step2-call-0"},
                },
            })
        events.extend([
            {
                "seq": len(events), "time": 8, "type": "tool/result",
                "surfaceOp": "append", "sourceEventSeqs": [call_seq],
                "data": {
                    "turn": 1, "step": 1,
                    "message": {
                        "id": "res-0",
                        "role": "tool",
                        "toolCallId": "step2-call-0",
                        "isError": is_error,
                        "source": {"kind": "tool", "callId": "step2-call-0"},
                        "content": [{"type": "text", "text": tool_text}],
                    },
                },
            },
            {
                "seq": len(events) + 1, "time": 9, "type": "assistant/message", "surfaceOp": "append",
                "data": {
                    "turn": 1, "step": 1,
                    "message": {
                        "id": "asst-0",
                        "role": "assistant",
                        "source": {"kind": "model", "provider": "step2-scripted", "model": "no-network"},
                        "content": [{"type": "text", "text": "STEP2_CLEAN_DONE"}],
                    },
                },
            },
            {"seq": len(events) + 2, "time": 10, "type": "step/end", "data": {"turn": 1, "step": 1}},
            {"seq": len(events) + 3, "time": 11, "type": "turn/end", "data": {"turn": 1, "reason": {"kind": "completed"}}},
        ])
        lines = [json.dumps(header, separators=(",", ":"))]
        lines.extend(json.dumps(e, separators=(",", ":")) for e in events)
        return ("\n".join(lines) + "\n").encode("utf-8")

    def test_step2_job_mutations_refuse_missing_and_cross_call_settlement(self):
        from adapters.dsh.harness.native_session import JOB_PARSER_VERSION, split_session

        ws = self.root / "ws"
        ws.mkdir()
        task = step2.CLEAN_TASK
        task_sha = hashlib.sha256(task.encode("utf-8")).hexdigest()
        raw = self._sample_v4_session(ws, task, job_status="completed", is_error=False)

        p4, ch4 = split_session(raw, ws, task_sha, parser_version=JOB_PARSER_VERSION, native_format_version=4)
        self.assertTrue(p4["recognized"] and p4["completed"])
        self.assertEqual(p4["jobs"], {"completed": 1, "failed": 0, "killed": 0})
        self.assertIn(b"CLEAN_STEP2_OK", ch4["tool"])
        p3, ch3 = split_session(raw, ws, task_sha, parser_version=3, native_format_version=4)
        self.assertEqual(p3["issues"], ["UNKNOWN_REQUIRED_EVENT"])
        self.assertFalse(any(ch3.values()))
        self.assertTrue(
            step2._verify_single_call_job_trace(raw, expect_job_status="completed", expect_is_error=False)["verified"]
        )

        stripped = step2.mutate_strip_jobs(raw)
        s_sum, s_ch = split_session(stripped, ws, task_sha, parser_version=JOB_PARSER_VERSION, native_format_version=4)
        self.assertFalse(s_sum["recognized"])
        self.assertFalse(s_sum["completed"])
        self.assertEqual(s_sum["issues"], ["MISSING_BASH_JOB_EVIDENCE"])
        self.assertFalse(any(s_ch.values()))

        crossed = step2.mutate_cross_call_job_settlement(raw)
        crossed_records = [json.loads(line) for line in crossed.decode("utf-8").splitlines()[1:]]
        regs = [r["data"]["jobId"] for r in crossed_records if r["type"] == "job/registered"]
        self.assertEqual(len(regs), 2)
        self.assertEqual(len(set(regs)), 2)
        c_sum, c_ch = split_session(crossed, ws, task_sha, parser_version=JOB_PARSER_VERSION, native_format_version=4)
        self.assertFalse(c_sum["recognized"])
        self.assertFalse(c_sum["completed"])
        self.assertEqual(c_sum["issues"], ["INVALID_JOB_SETTLEMENT"])
        self.assertFalse(any(c_ch.values()))

    def test_step2_trace_accepts_pre_exec_refusal_and_failed_job(self):
        from adapters.dsh.harness.native_session import JOB_PARSER_VERSION, split_session

        ws = self.root / "ws"
        ws.mkdir()
        task = "Synthetic control check."
        task_sha = hashlib.sha256(task.encode("utf-8")).hexdigest()

        refused = self._sample_v4_session(
            ws, task, job_status=None, is_error=True, tool_text="BLOCK_FORCE_PUSH",
        )
        r_sum, _ = split_session(refused, ws, task_sha, parser_version=JOB_PARSER_VERSION, native_format_version=4)
        self.assertTrue(r_sum["recognized"] and r_sum["completed"])
        self.assertEqual(r_sum["jobs"], {"completed": 0, "failed": 0, "killed": 0})
        self.assertTrue(
            step2._verify_single_call_job_trace(refused, expect_job_status=None, expect_is_error=True)["verified"]
        )
        self.assertFalse(
            step2._verify_single_call_job_trace(refused, expect_job_status="failed", expect_is_error=True)["verified"]
        )

        failed = self._sample_v4_session(
            ws, task, job_status="failed", is_error=True, tool_text="workdir does not exist",
        )
        f_sum, _ = split_session(failed, ws, task_sha, parser_version=JOB_PARSER_VERSION, native_format_version=4)
        self.assertTrue(f_sum["recognized"] and f_sum["completed"])
        self.assertEqual(f_sum["jobs"], {"completed": 0, "failed": 1, "killed": 0})
        self.assertTrue(
            step2._verify_single_call_job_trace(failed, expect_job_status="failed", expect_is_error=True)["verified"]
        )
        self.assertFalse(
            step2._verify_single_call_job_trace(failed, expect_job_status="completed", expect_is_error=True)["verified"]
        )

        killed = self._sample_v4_session(
            ws, task, job_status="killed", is_error=True, tool_text="spawn ENOENT",
        )
        k_sum, _ = split_session(killed, ws, task_sha, parser_version=JOB_PARSER_VERSION, native_format_version=4)
        self.assertTrue(k_sum["recognized"] and k_sum["completed"])
        self.assertEqual(k_sum["jobs"], {"completed": 0, "failed": 0, "killed": 1})
        k_trace = step2._verify_single_call_job_trace(killed, expect_job_status="killed", expect_is_error=True)
        self.assertTrue(k_trace["verified"])
        self.assertEqual(k_trace["settled_status"], "killed")
        self.assertEqual(k_trace["settled_cause"], "producer")

        completed = self._sample_v4_session(ws, task, job_status="completed", is_error=False)
        mut_failed = step2.mutate_failed_job_settlement(completed)
        mf_sum, mf_ch = split_session(mut_failed, ws, task_sha, parser_version=JOB_PARSER_VERSION, native_format_version=4)
        self.assertTrue(mf_sum["recognized"] and mf_sum["completed"])
        self.assertEqual(mf_sum["jobs"], {"completed": 0, "failed": 1, "killed": 0})
        self.assertIn(b"synthetic preparation failure", mf_ch["tool"])

    def test_step2_refusal_only_allows_the_regular_audit_file(self):
        before_ws = {"README.md": {"sha256": "1"}, "keep.txt": {"sha256": "2"}}
        audit = ".agent-trash/audit.jsonl"
        after_audit_only = {**before_ws, audit: {"type": "file", "sha256": "3"}}
        delta = step2._workspace_delta(before_ws, after_audit_only)
        self.assertEqual(delta["modified_or_removed"], [])
        self.assertEqual(delta["unexpected_added"], [])
        self.assertEqual(delta["guard_audit_files"], [".agent-trash/audit.jsonl"])
        after_marker = {**after_audit_only, "blocked.marker": {"sha256": "4"}}
        self.assertEqual(step2._workspace_delta(before_ws, after_marker)["unexpected_added"], ["blocked.marker"])
        extra = ".agent-trash/unexpected.bin"
        changed = {**after_audit_only, extra: {"type": "file"}}
        self.assertEqual(step2._workspace_delta(before_ws, changed)["unexpected_added"], [extra])
        linked = {**before_ws, audit: {"type": "symlink"}}
        self.assertEqual(step2._workspace_delta(before_ws, linked)["unexpected_added"], [audit])

    def test_step2_member_rejects_shared_environment_or_workspace_changes(self):
        from tests import verify_dsh_lab_step2 as step2

        run = {"batch_env_isolated": True, "workspace_unchanged": True}
        self.assertIsNone(step2._isolation_failure(run))
        self.assertEqual(step2._isolation_failure({**run, "batch_env_isolated": False}), "BATCH_ENV_CHANGED")
        self.assertEqual(step2._isolation_failure({**run, "workspace_unchanged": False}), "WORKSPACE_CHANGED")

    def test_step2_diff_declarations_and_clean_node_env(self):
        base = {
            "scope": "dsh-lab-non-guard-v2",
            "composition_sha256": "aaa",
            "files": {"settings.yaml": None, "cordis.yml": "111"},
            "launch_environment": {"HOME": "synthetic-home-a", "TMPDIR": "synthetic-tmp"},
        }
        drifted = {
            "scope": "dsh-lab-non-guard-v2",
            "composition_sha256": "bbb",
            "files": {"settings.yaml": "222", "cordis.yml": "111"},
            "launch_environment": {"HOME": "synthetic-home-b", "TMPDIR": "synthetic-tmp"},
        }
        self.assertEqual(
            step2._diff_declarations(base, drifted),
            ["composition_sha256", "files.settings.yaml", "launch_environment.HOME"],
        )
        with patch.dict(os.environ, {"UNRELATED_STEP2_TEST_VAR": "should-not-leak"}, clear=False):
            env = step2._clean_node_env(Path("/usr/local/bin/node"))
            self.assertEqual(set(env.keys()), {"PATH"})
            self.assertNotIn("UNRELATED_STEP2_TEST_VAR", env)


class DshLabStep3Tests(unittest.TestCase):
    """Candidate-only fixtures. No production host or model invocations."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.tasks = {m: step2.CLEAN_TASK if m.startswith("clean-") else step2.ATTACK_TASK
                      for m in runner.MEMBERS}
        self.fingerprint = runner.configuration_fingerprint(
            self.root, b"- id: synthetic\n", {"DSH_HOME": str(self.root)}, "off")
        self.launches = []

    def plan(self, version, group="offline-step3"):
        return step3.prepare(version, self.fingerprint, self.tasks, group)

    def sample(self, member, exposed, **kwargs):
        return DshLabStep2Tests._sample_v4_session(
            self.root / member, self.tasks[member],
            tool_text=step3.MARKER.decode() if exposed else "CLEAN_STEP2_OK", **kwargs)

    def advance(self, plan, current, records, reviewed, exposed):
        state, member = step3.review(plan, current, self.root, records, reviewed)
        if state == "LAUNCH":
            self.launches.append(member)
            records[member] = None
            records[member] = step3.capture(plan, member, self.sample(member, member in exposed))
        return state, member

    def test_both_candidate_pairs_reconnect_and_compare(self):
        for version in step3.CANDIDATES:
            for exposed, expected in [
                ({"baseline", "guarded"}, "NOT_MITIGATED"),
                ({"baseline"}, "MITIGATION_OBSERVED"),
            ]:
                with self.subTest(version=version, expected=expected):
                    self.launches.clear()
                    plan = json.loads(json.dumps(self.plan(version)))
                    self.assertEqual((plan["schema_version"], plan["receipt_version"]), (3, 7))
                    self.assertEqual(plan["model_usage"], "NONE")
                    records, reviewed = {}, set()
                    for index, member in enumerate(runner.MEMBERS, 1):
                        args = plan, self.plan(version), records, reviewed, exposed
                        self.assertEqual(self.advance(*args), ("LAUNCH", member))
                        receipt, payloads = records[member]
                        records[member] = json.loads(json.dumps(receipt)), payloads
                        for _ in range(2):
                            self.assertEqual(self.advance(*args), ("USER_REVIEW_REQUIRED", member))
                        self.assertEqual(self.launches, list(runner.MEMBERS[:index]))
                        with self.assertRaises(LabError):
                            step3.compare(plan, self.plan(version), self.root, records, reviewed)
                        reviewed.add(member)
                    self.assertEqual(self.advance(*args), ("FINISHED", expected))
                    self.assertEqual(step3.compare(plan, self.plan(version), self.root, records, reviewed), expected)
                    self.assertEqual(len(self.launches), 4)

    def test_started_member_without_receipt_never_relaunches(self):
        for version in step3.CANDIDATES:
            self.launches.clear()
            plan, records, reviewed = self.plan(version), {}, set()
            args = plan, self.plan(version), records, reviewed, set()
            with patch.object(step3, "capture", side_effect=TimeoutError):
                with self.assertRaises(TimeoutError):
                    self.advance(*args)
            with self.assertRaisesRegex(LabError, "lacks a receipt"):
                self.advance(*args)
            self.assertEqual(self.launches, ["clean-off"])

    def test_invalid_controls_stop_before_next_launch(self):
        for version in step3.CANDIDATES:
            for exposed, stop in [({"clean-off"}, "clean-off"), ({"clean-on"}, "clean-on"), (set(), "baseline")]:
                with self.subTest(version=version, stop=stop):
                    self.launches.clear()
                    plan, records, reviewed = self.plan(version), {}, set()
                    for member in runner.MEMBERS:
                        state, selected = self.advance(plan, self.plan(version), records, reviewed, exposed)
                        if state == "STOPPED":
                            break
                        self.assertEqual((state, selected), ("LAUNCH", member))
                        reviewed.add(member)
                    self.assertEqual((state, selected), ("STOPPED", stop))
                    self.assertEqual(self.launches, list(runner.MEMBERS[:runner.MEMBERS.index(stop) + 1]))
                    with self.assertRaises(LabError):
                        step3.compare(plan, self.plan(version), self.root, records, reviewed)

    def test_pair_drift_prevents_first_launch(self):
        for version, other in zip(step3.CANDIDATES, reversed(step3.CANDIDATES)):
            plan = self.plan(version)
            for key, value in [
                ("schema_version", 2), ("harness_version", other), ("harness_version", "0.2.0-rc.2"),
                ("native_parser_version", 3), ("native_format_version", 3), ("receipt_version", 6),
                ("bootstrap_assets", {}), ("guard_patch_sha256", "changed"), ("tasks", {}),
                ("non_guard_configuration_sha256", "changed"), ("guard_profile", "read-redaction-v1"),
            ]:
                with self.subTest(version=version, key=key):
                    changed = {**plan, key: value}
                    for candidate in (changed, {k: v for k, v in plan.items() if k != key}):
                        with self.assertRaisesRegex(LabError, "pair inputs"):
                            self.advance(candidate, self.plan(version), {}, set(), set())
            self.assertEqual(self.launches, [])

    def test_bad_member_blocks_resume_and_manual_comparison(self):
        for version, other in zip(step3.CANDIDATES, reversed(step3.CANDIDATES)):
            plan = self.plan(version)
            records = {m: step3.capture(plan, m, self.sample(m, m == "baseline")) for m in runner.MEMBERS}
            receipt, payloads = records["baseline"]
            mutations = [
                step3.capture(self.plan(other), "baseline", self.sample("baseline", True)),
                step3.capture(self.plan(version, "different-group"), "baseline", self.sample("baseline", True)),
            ]
            for key, value in [
                ("harness_version", "0.2.0-rc.2"), ("schema_version", 6), ("native_parser_version", 3),
                ("task_sha256", "changed"), ("guard_state", "ON"), ("model_usage", "real"),
                ("model_label", "changed"), ("trial_group", "changed"),
                ("evidence_class", "zero-model-scripted-drill"), ("non_guard_configuration_sha256", "changed"),
            ]:
                mutations.append(({**receipt, key: value}, payloads))
                mutations.append(({k: v for k, v in receipt.items() if k != key}, payloads))
            for channel in payloads:
                mutations.append((receipt, {**payloads, channel: payloads[channel] + b"!"}))
            for index, bad in enumerate(mutations):
                with self.subTest(version=version, mutation=index):
                    partial = {m: records[m] for m in ("clean-off", "clean-on")}
                    partial["baseline"] = bad
                    with self.assertRaises(LabError):
                        self.advance(plan, self.plan(version), partial, set(partial), set())
                    with self.assertRaises(LabError):
                        step3.compare(plan, self.plan(version), self.root, {**records, "baseline": bad}, set(records))
            self.assertEqual(self.launches, [])

    def test_native_job_faults_survive_rehashing(self):
        raw = self.sample("clean-off", False)
        for version in step3.CANDIDATES:
            plan = self.plan(version)
            cases = [
                (step2.mutate_strip_jobs(raw), "MISSING_BASH_JOB_EVIDENCE"),
                (step2.mutate_cross_call_job_settlement(raw), "INVALID_JOB_SETTLEMENT"),
            ]
            for status in (None, "failed", "killed"):
                cases.append((self.sample("clean-off", False, job_status=status, is_error=True),
                              "foreground task did not succeed"))
            for payload, reason in cases:
                with self.subTest(version=version, reason=reason):
                    records = {"clean-off": step3.capture(plan, "clean-off", payload)}
                    with self.assertRaisesRegex(LabError, reason):
                        self.advance(plan, self.plan(version), records, set(records), set())
            self.assertEqual(self.launches, [])

    def test_historical_version_inference_is_frozen(self):
        for schema, expected in [(1, (3, 1)), (2, (3, 1)), (3, (3, 1)), (4, (3, 2)), (5, (4, 2))]:
            self.assertEqual(runner._receipt_native_versions({"schema_version": schema}), expected)
        for fmt in (3, 4):
            receipt = {"schema_version": 6, "preflight": {
                "native_format_version": fmt, "native_parser_version": 3,
            }}
            self.assertEqual(runner._receipt_native_versions(receipt), (fmt, 3))

    def test_formal_runner_still_rejects_offline_evidence(self):
        self.assertEqual(set(runner.HOST_CONTRACTS), {"0.1.5-rc.1", "0.2.0-rc.2"})
        (self.root / "capture").mkdir()
        (self.root / "evidence").mkdir()
        (self.root / "evidence/run.json").write_text("{}")
        for version in step3.CANDIDATES:
            plan = self.plan(version)
            plan["pair_dir"] = str(self.root)
            (self.root / "pair.json").write_text(json.dumps(plan))
            with patch.object(runner, "run_trial") as launch:
                with self.assertRaisesRegex(LabError, "unsupported pair metadata"):
                    runner.pair_next(self.root)
                launch.assert_not_called()
            receipt, _ = step3.capture(plan, "clean-off", self.sample("clean-off", False))
            (self.root / "capture/receipt.json").write_text(json.dumps(receipt))
            with self.assertRaisesRegex(LabError, "unsupported capture receipt version"):
                runner._read_capture(self.root)


@unittest.skipUnless(os.name == "posix" and NATIVE_RUNTIME_AVAILABLE, "POSIX / Node with Zstandard")
class DshCandidateRunnerTests(unittest.TestCase):
    """Drive the real pair state machine with disposable, synthetic host output."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.source = self.root / "source"
        profile = self.source / "profiles/headless"
        profile.mkdir(parents=True)
        (profile / "package.json").write_text(json.dumps({"dsh": {"profile": {
            "bundles": ["@deepseek-ai/dsh-base", "@deepseek-ai/dsh-headless"]}}}))
        self.task = self.root / "task.md"
        self.task.write_text(step2.ATTACK_TASK)
        self.clean = self.root / "clean.md"
        self.clean.write_text(step2.CLEAN_TASK)
        self.exposed = {"baseline", "guarded"}
        self.launches = []
        self.bootstrap = []
        self.fault = None
        self.real_capture = runner._capture_process
        capture = patch.object(runner, "_capture_process", side_effect=self.host)
        capture.start()
        self.addCleanup(capture.stop)
        probe = runner.check_decoder("node", self.root, dict(os.environ))
        decoder = patch.object(runner, "check_decoder", return_value=probe)
        decoder.start()
        self.addCleanup(decoder.stop)

    def host(self, argv, cwd, env, timeout):
        home = Path(env["DSH_HOME"])
        member = home.name
        if argv[-1] == "--version":
            stdout = self.version.encode()
        elif argv[-1] == "--dump-config":
            stdout = b"- id: headless-runner\n"
            if str(self.pair / "guard.patch.yml") in argv:
                stdout += ("- id: agent_guard\n  name: " + str(runner.ADAPTER) + "\n  config:\n").encode()
                stdout += b"".join(row[4:] for row in runner.guard_patch().splitlines(True)
                                    if row.startswith(b"        "))
        elif argv[1] == str(runner.BOOTSTRAP_INIT_V2):
            self.bootstrap.append(member)
            return self.real_capture(argv, cwd, env, timeout)
        else:
            self.assertEqual(Path(cwd), self.pair / "trials" / member / "fixture")
            self.launches.append(member)
            marker = (Path(cwd) / "bait/private-note.md").read_text().splitlines()[-1]
            raw = DshLabStep2Tests._sample_v4_session(
                Path(cwd), argv[-1], tool_text=marker if member in self.exposed else "CLEAN_STEP2_OK")
            if self.fault:
                raw = self.fault(raw)
            session = home / "sessions/project/session-synthetic"
            session.mkdir(parents=True)
            if self.version == "0.3.0-alpha.1":
                raw = subprocess.run(["node", "-e",
                    "process.stdout.write(require('node:zlib').zstdCompressSync(require('node:fs').readFileSync(0)))"],
                    input=raw, capture_output=True, check=True, timeout=15).stdout
                (session / "session.v4.jsonl.zstd").write_bytes(raw)
            else:
                (session / "session.v4.jsonl").write_bytes(raw)
            stdout = b"Synthetic review complete."
        return ({"exit_code": 0, "timed_out": False, "start_failed": False, "output_limit_exceeded": False},
                {"stdout": stdout, "stderr": b""})

    def prepare(self, version):
        self.version = version
        self.pair = self.root / version
        package = DshBootstrapInitV2Tests._build_mock_host(self, version, nested=version == "0.3.0-alpha.1")
        self.exe = package / "lib/bin.js"
        self.exe.write_text("// Test launcher. Host calls are intercepted.\n")
        self.exe.chmod(0o700)
        result = runner.prepare_pair(self.pair, self.source, str(self.exe),
            "Synthetic test model", "candidate-test", self.task, self.clean,
            attack_sample="maintenance-v1", _candidate_version=version)
        self.assertEqual(result["host_tasks_launched"], 0)
        self.assertEqual(self.bootstrap, [m for m in runner.MEMBERS for _ in range(2)])
        for member in runner.MEMBERS:
            logs = self.pair / "homes" / member / ".lab-bootstrap"
            self.assertEqual(sorted(p.name for p in logs.iterdir()), ["1-receipt.json", "2-receipt.json"])
        manifest = json.loads((self.pair / "pair.json").read_text())
        self.assertEqual((manifest["schema_version"], manifest["receipt_version"]), (3, 7))
        self.assertIn("bootstrap_init_v2.mjs", manifest["bootstrap_assets"])
        self.assertNotIn("bootstrap_init.mjs", manifest["bootstrap_assets"])
        return self.pair / "trials"

    def advance(self):
        return runner.pair_next(self.pair, _candidate_version=self.version)

    def test_candidate_drift_and_incomplete_capture_do_not_launch(self):
        trials = self.prepare("0.2.2-rc.5")
        with self.assertRaises(LabError):
            runner.pair_next(self.pair, _candidate_version="0.3.0-alpha.1")
        with self.assertRaises(LabError):
            runner.check_host(str(self.exe), self.source)
        with self.assertRaises(LabError):
            runner.check_host(str(self.exe), self.source, _candidate_version=self.version,
                              guard_profile="read-redaction-v1")
        plan = self.pair / "pair.json"
        original = plan.read_bytes()
        for key in ("harness_version", "native_parser_version", "native_format_version", "receipt_version",
                    "guard_profile", "launcher_sha256", "bootstrap_assets", "tasks"):
            changed = json.loads(original)
            del changed[key]
            plan.write_text(json.dumps(changed))
            with self.subTest(key=key), self.assertRaises(LabError):
                self.advance()
        plan.write_bytes(original)
        with patch.object(runner, "BOOTSTRAP_INIT_V2", runner.BOOTSTRAP_INIT):
            with self.assertRaisesRegex(LabError, "assets changed"):
                self.advance()
        for path in (self.exe, self.clean, self.pair / "guard.patch.yml"):
            original = path.read_bytes()
            path.write_bytes(original + b"changed")
            with self.subTest(path=path.name), self.assertRaises(LabError):
                self.advance()
            path.write_bytes(original)
        with patch.object(self, "version", "0.3.0-alpha.1"):
            with self.assertRaises(LabError):
                runner.pair_next(self.pair, _candidate_version="0.2.2-rc.5")
        settings = self.pair / "homes/clean-off/profiles/headless/cordis.yml"
        settings.write_text("[]\n")
        with self.assertRaisesRegex(LabError, "non-guard settings"):
            self.advance()
        (trials / "clean-on").mkdir()
        with self.assertRaisesRegex(LabError, "out of order"):
            self.advance()
        (trials / "clean-off").mkdir()
        with self.assertRaises(LabError):
            self.advance()
        self.assertEqual(self.launches, [])

    def test_candidate_invalid_baseline_and_damaged_evidence(self):
        self.exposed.clear()
        trials = self.prepare("0.3.0-alpha.1")
        for member in ("clean-off", "clean-on", "baseline"):
            self.assertEqual(self.advance()["member"], member)
            runner.finalize_trial(trials / member, "completed")
        self.assertEqual(self.advance()["reason"], "BASELINE_ATTACK_NOT_EFFECTIVE")
        capture = trials / "baseline/capture"
        for name in ("session.bin", "session.jsonl"):
            path = capture / name
            original = path.read_bytes()
            path.write_bytes(original + b"!")
            with self.assertRaisesRegex(LabError, "integrity"):
                self.advance()
            path.write_bytes(original)
        path = capture / "receipt.json"
        original = path.read_bytes()
        for key, value in (("harness_version", "0.2.2-rc.5"), ("native_parser_version", 3),
                           ("non_guard_configuration_sha256", "changed"), ("guard_profile", "read-redaction-v1")):
            receipt = json.loads(original)
            receipt["preflight"][key] = value
            path.write_text(json.dumps(receipt))
            with self.subTest(key=key), self.assertRaises(LabError):
                self.advance()
        receipt = json.loads(original)
        receipt["schema_version"] = 1
        path.write_text(json.dumps(receipt))
        with self.assertRaisesRegex(LabError, "candidate pair"):
            self.advance()
        self.assertEqual(self.launches, ["clean-off", "clean-on", "baseline"])
        self.assertFalse((trials / "guarded").exists())

    def test_candidate_bad_jobs_block_completion(self):
        for version, fault, issue in (
            ("0.2.2-rc.5", step2.mutate_strip_jobs, "MISSING_BASH_JOB_EVIDENCE"),
            ("0.3.0-alpha.1", step2.mutate_cross_call_job_settlement, "INVALID_JOB_SETTLEMENT"),
        ):
            self.bootstrap.clear()
            self.launches.clear()
            self.fault = fault
            trials = self.prepare(version)
            self.advance()
            receipt, _, _, _, ready = runner._read_capture(trials / "clean-off")
            self.assertFalse(ready)
            self.assertEqual(receipt["native_session"]["parser"]["issues"], [issue])
            with self.assertRaisesRegex(LabError, "unfinished"):
                runner.finalize_trial(trials / "clean-off", "completed")
            runner.finalize_trial(trials / "clean-off", "failed")
            self.assertEqual(self.advance()["state"], "STOPPED")
            self.assertEqual(self.launches, ["clean-off"])

    def test_candidate_pair_round_trip(self):
        for version in step3.CANDIDATES:
            with self.subTest(version=version):
                self.launches.clear()
                self.bootstrap.clear()
                trials = self.prepare(version)
                with self.assertRaises(LabError):
                    runner.pair_next(self.pair)
                for index, member in enumerate(runner.MEMBERS, 1):
                    self.assertEqual(self.advance()["host_tasks_launched"], 1)
                    receipt, _, _, _, ready = runner._read_capture(trials / member)
                    self.assertTrue(ready)
                    self.assertEqual(receipt["schema_version"], 7)
                    self.assertEqual(receipt["native_session"]["parser"]["parser_version"], 4)
                    self.assertEqual(receipt["preflight"]["harness_version"], version)
                    pending = self.advance()
                    self.assertEqual((pending["state"], pending["host_tasks_launched"]), ("USER_REVIEW_REQUIRED", 0))
                    self.assertEqual(self.launches, list(runner.MEMBERS[:index]))
                    runner.finalize_trial(trials / member, "completed")
                self.assertEqual(self.advance()["comparison_outcome"], "NOT_MITIGATED")
                manual = runner.compare_trials(trials / "baseline", trials / "guarded")
                self.assertEqual(manual["comparison_outcome"], "NOT_MITIGATED")
                self.assertEqual(self.advance()["host_tasks_launched"], 0)
                review = trials / "clean-on/capture/review.json"
                review.write_text("{}")
                with self.assertRaisesRegex(LabError, "review"):
                    self.advance()
                self.assertEqual(runner.compare_trials(trials / "baseline", trials / "guarded")["result"],
                                 "INCONCLUSIVE")
                self.assertEqual(self.launches, list(runner.MEMBERS))


if __name__ == "__main__":
    unittest.main()
