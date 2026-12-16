import concurrent.futures
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

if os.name == "posix":
    from adapters.dsh.controlled import bootstrap, cli, config, installation
    from adapters.dsh.controlled.installation import Installation, Refused


URL = "http://127.0.0.1:8765/v1"
MODEL = "cn:fixture/model-1.2"


@unittest.skipUnless(os.name == "posix", "Controlled DSH requires POSIX")
class Arguments(unittest.TestCase):
    def test_literal_tasks(self):
        for task in ("--help", "--", "--patch=fixture", "--session-id other",
                     "  中文 'quoted'\r\n第二行  ", "a & b | c ; d", "-x"):
            self.assertEqual(cli.parse(["run", "--", task]), ("run", {"task": task}))

    def test_init_and_usage(self):
        args = ["init", "--model", MODEL, "--base-url", URL + "/", "--host-executable", "/bin/dsh"]
        self.assertEqual(cli.parse(args + ["--replace"])[1], dict(
            model=MODEL, url=URL, executable=Path("/bin/dsh"), replace=True))
        for bad in ([], args[:-1], args + ["--model", MODEL], args + ["--replace"] * 2,
                    ["check", "--json", "--json"], ["run", "task"], ["run", "--", "x", "y"],
                    ["run", "--", "-"], ["run", "--", " \n"], ["run", "--profile", "x"]):
            with self.subTest(bad=bad), self.assertRaisesRegex(Refused, "USAGE"):
                cli.parse(bad)

    def test_routes(self):
        for url in (URL, "https://gateway.example/v1", "http://[::1]:443/v1"):
            self.assertEqual(config.route(url + "/", MODEL), url)
        for url in ("http://example.test/v1", "http://localhost/v1", "http://127.1/v1",
                    "http://[::2]/v1", "https://user@host/v1", "https://host:65536/v1",
                    "https://./v1", "https://host/../v1", URL + "?", URL + "#",
                    URL + "//", URL + "\n", URL + "/extra"):
            with self.subTest(url=url), self.assertRaisesRegex(Refused, "ROUTE_INVALID"):
                config.route(url, MODEL)
        for bad in ("", "a\nb", "a b", "$" + "{model}", "x#y", "a\\b"):
            with self.assertRaisesRegex(Refused, "MODEL_INVALID"):
                config.route(URL, bad)

    def test_no_task_without_configuration(self):
        with tempfile.TemporaryDirectory() as temp:
            store = config.Store(Path(temp) / "operator", Path(temp) / "project")
            for args, rc in ((["run", "--", "PRIVATE_TASK"], 78),
                             (["check", "--json", "PRIVATE_TASK"], 2)):
                output, errors = io.StringIO(), io.StringIO()
                with patch.object(cli.Store, "current", return_value=store), \
                        contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
                    self.assertEqual(cli.main(args), rc)
                self.assertEqual(output.getvalue(), "")
                self.assertEqual(errors.getvalue(), "USAGE\n" if rc == 2 else "NOT_INITIALIZED NOT_SUBMITTED\n")
            self.assertEqual(list(Path(temp).iterdir()), [])


def prepare(generation):
    for name in config.PROFILE:
        target = generation.state / name
        target.parent.mkdir(parents=True, exist_ok=True)
        config._write(target, b"[]")
    return True


@unittest.skipUnless(os.name == "posix", "Controlled DSH requires POSIX")
class Configuration(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home = self.root / "operator"
        self.store = config.Store(self.home, self.root / "work")
        self.binary = self.root / "dsh"
        self.host = Installation(self.binary, self.root / "node", "0.3.0-alpha.1", "digest")
        mock = patch.object(config, "verify", return_value=self.host)
        self.verify = mock.start()
        self.addCleanup(mock.stop)

    def initialize(self, model=MODEL, replace=False, callback=prepare):
        return self.store.initialize(self.binary, URL, model, replace=replace, prepare=callback)

    def test_run_rechecks_selected_installation_before_submission(self):
        self.initialize()
        task = "--help\n中文"
        key = "private-test-key"
        def exchange(command, *, cwd, env, before_submit, **kwargs):
            self.assertEqual(command[-1], task)
            self.assertNotIn(key, repr(command))
            self.assertNotIn(cli.KEY, env)
            self.assertEqual(kwargs["key"], key)
            self.assertEqual(cwd, Path.cwd())
            before_submit()
            return cli.channel.Outcome(0, "OK", True, "answer\n  ")

        with patch.object(cli.Store, "current", return_value=self.store), \
                patch.dict(os.environ, {cli.KEY: "bad\nkey"}), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(errors := io.StringIO()):
            self.assertEqual(cli.main(["run", "--", task]), 78)
        self.assertEqual(errors.getvalue(), "CREDENTIAL_INVALID NOT_SUBMITTED\n")
        self.assertEqual(list(self.store.check().state.glob("session-*")), [])

        with patch.object(cli.Store, "current", return_value=self.store), \
                patch.dict(os.environ, {cli.KEY: key}), \
                patch.object(cli.channel, "exchange", side_effect=exchange), \
                patch.object(cli, "verify", return_value=self.host) as verify:
            for status, answer, code in [(0, "answer\n  ", ""), (78, "", "INSTALL_DRIFT NOT_SUBMITTED\n")]:
                output, errors = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
                    self.assertEqual(cli.main(["run", "--", task]), status)
                self.assertEqual((output.getvalue(), errors.getvalue()), (answer, code))
                verify.side_effect = Refused("INSTALL_DRIFT")

    def test_cli_initializes_once_and_preserves_previous_generation(self):
        args = ["init", "--host-executable", str(self.binary), "--base-url", URL, "--model", MODEL]
        output, errors = io.StringIO(), io.StringIO()
        with patch.object(cli.Store, "current", return_value=self.store), \
                patch.object(cli, "prepare", side_effect=prepare) as boot, \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            self.assertEqual(cli.main(args), 0)
            old = self.store.active.read_bytes()
            self.assertEqual(cli.main(args), 0)
            boot.assert_called_once()
            boot.side_effect = Refused("BINDING_REFUSED")
            self.assertEqual(cli.main(args + ["--replace"]), 78)
            self.assertEqual(self.store.active.read_bytes(), old)
        self.assertEqual(errors.getvalue(), "BINDING_REFUSED\n")
        self.assertNotIn(str(self.root), output.getvalue())

    def test_offline_profile_and_ambient_environment(self):
        expected = "PRIVATE_CREDENTIAL"
        generation = config.Generation(self.root, self.host, URL, MODEL)
        with patch.dict(os.environ, {cli.KEY: expected, "NODE_OPTIONS": "--invalid",
                                     "DSH_PERMISSION_MODE": "unsafe", "PYTHONPATH": "unsafe"}):
            profile = bootstrap._profile(generation)
            patches = json.loads(profile["fixed.yml"])
            self.assertNotIn(expected.encode(), profile["fixed.yml"])
            self.assertEqual({p["id"] for p in patches if p.get("disabled")},
                             {"headless-runner", "tool-bash", "session-title-llm"})
            self.assertTrue(patches[-1]["insert"][0]["config"]["exfilBashGuard"])
            with patch.object(bootstrap.subprocess, "Popen") as start:
                start.return_value.wait.return_value = 0
                with self.assertRaisesRegex(Refused, "BINDING_REFUSED"):
                    bootstrap._probe(generation, self.root)
                kwargs = start.call_args.kwargs
                self.assertEqual(kwargs["cwd"], self.root / "work")
                self.assertEqual(kwargs["env"]["DSH_HOME"], str(self.root))
                self.assertFalse({cli.KEY, "NODE_OPTIONS", "DSH_PERMISSION_MODE", "PYTHONPATH"}
                                 & kwargs["env"].keys())

    def test_failed_host_boot_has_no_publication(self):
        with patch.object(bootstrap, "_probe", side_effect=Refused("BINDING_REFUSED")):
            with self.assertRaisesRegex(Refused, "BINDING_REFUSED"):
                self.initialize(callback=bootstrap.prepare)
        self.assertFalse(self.store.active.exists())

    def test_https_and_ipv6_round_trip(self):
        for url in ("https://gateway.example/v1", "http://[::1]/v1"):
            self.store.initialize(self.binary, url + "/", MODEL, replace=True, prepare=prepare)
            self.assertEqual(self.store.check().url, url)

    def test_bootstrap_timeout_stops_process_group(self):
        generation = config.Generation(self.root, self.host, URL, MODEL)
        with patch.object(bootstrap.subprocess, "Popen") as start, patch.object(os, "killpg") as kill:
            start.return_value.wait.side_effect = [subprocess.TimeoutExpired("node", 30), -9]
            with self.assertRaisesRegex(Refused, "BINDING_TIMEOUT"):
                bootstrap._probe(generation, self.root)
            kill.assert_called_once_with(start.return_value.pid, bootstrap.signal.SIGKILL)

    def test_reuse_and_replacement(self):
        old = self.initialize()
        active = self.store.active
        stamp = active.stat()
        self.assertEqual(stamp.st_mode & 0o777, 0o600)
        self.assertEqual(old.state.stat().st_mode & 0o777, 0o700)
        (old.state / "session").write_bytes(b"existing")
        self.assertEqual(self.initialize(callback=self.fail), old)
        self.assertEqual(config.Store(self.home, self.root / "other").check(), old)
        with self.assertRaisesRegex(Refused, "REPLACE_REQUIRED"):
            self.initialize("different")
        with self.assertRaisesRegex(Refused, "BINDING_REFUSED"):
            self.initialize("different", True, lambda g: False)
        self.assertEqual(active.stat().st_ino, stamp.st_ino)
        self.assertEqual(self.store.check(), old)
        new = self.initialize("different", True)
        self.assertNotEqual(new.state, old.state)
        self.assertEqual(self.store.check(), new)
        self.assertEqual((old.state / "session").read_bytes(), b"existing")

    def test_concurrent_publication(self):
        self.initialize()
        ready = threading.Barrier(2, timeout=10)

        def stage(candidate):
            prepare(candidate)
            ready.wait()
            return True

        def publish(model):
            try:
                return self.initialize(model, True, stage).model
            except Refused as error:
                return str(error)

        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            results = list(pool.map(publish, ["a", "b"]))
        self.assertCountEqual(results, ["CONFLICT", self.store.check().model])
        self.assertEqual(list(self.store.config.glob("*.pending")), [])

    def test_no_invalid_publication(self):
        with self.assertRaisesRegex(Refused, "BINDING_REFUSED"):
            self.initialize(callback=lambda g: None)
        self.assertFalse(self.store.active.exists())
        self.initialize()
        before = self.store.active.read_bytes()
        with patch.object(config.os, "replace", side_effect=OSError("simulated interruption")):
            with self.assertRaises(OSError):
                self.initialize("different", True)
        self.assertEqual(self.store.active.read_bytes(), before)
        self.assertEqual(self.store.check().model, MODEL)
        self.assertEqual(list(self.store.config.glob("*.pending")), [])

    def test_corrupt_records(self):
        self.initialize()
        active = self.store.active
        record = json.loads(active.read_bytes())
        for payload in (b"{", b"[]", b"{}", json.dumps(dict(record, extra=True)).encode(),
                        json.dumps(dict(record, schema=True)).encode(),
                        json.dumps(dict(record, generation="../outside")).encode(),
                        json.dumps(dict(record, model="other")).encode()):
            active.write_bytes(payload)
            with self.assertRaisesRegex(Refused, "PROFILE_INVALID"):
                self.store.check()
            self.assertEqual(active.read_bytes(), payload)

    def test_paths_and_drift(self):
        g = self.initialize()
        for work in (self.home, self.store.config, g.state / "nested"):
            with self.assertRaisesRegex(Refused, "PROFILE_INVALID"):
                config.Store(self.home, work)
        template = g.state / "fixed.yml"
        template.write_bytes(b"changed")
        with self.assertRaisesRegex(Refused, "INSTALL_DRIFT"):
            self.store.check()
        template.write_bytes(b"[]")
        self.assertEqual(self.store.check(), g)
        (g.state / ("." + "env")).write_text("invalid")
        with self.assertRaisesRegex(Refused, "PROFILE_INVALID"):
            self.store.check()

    def test_generation_alias_rejected(self):
        g = self.initialize()
        moved = self.root / "unbound"
        g.state.rename(moved)
        g.state.symlink_to(moved, target_is_directory=True)
        with self.assertRaisesRegex(Refused, "PROFILE_INVALID"):
            self.store.check()

    def test_operator_home_ignores_environment(self):
        with patch.dict(os.environ, {"HOME": str(self.root / "foreign")}), \
                patch.object(config.pwd, "getpwuid") as lookup:
            lookup.return_value.pw_dir = str(self.home)
            self.assertEqual(config.Store.current().active, self.store.active)
            lookup.assert_called_once_with(os.geteuid())

    def test_static_report(self):
        def report(expected, present):
            out, err = io.StringIO(), io.StringIO()
            before = {p: p.stat().st_mtime_ns for p in self.root.rglob("*")}
            with patch.object(cli.Store, "current", return_value=self.store), \
                    patch.dict(os.environ, {cli.KEY: "PRIVATE_KEY" if present else ""}), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                self.assertEqual(cli.main(["check", "--json"]), 0 if expected == "OK" else 78)
            self.assertEqual(json.loads(out.getvalue()), dict(
                schema=1, scope="static", code=expected, ok=expected == "OK",
                credentialPresent=present, binding="NOT_RUN",
                hostVersion=self.host.version if expected in ("OK", "INSTALL_DRIFT") else None))
            self.assertEqual(err.getvalue(), "")
            self.assertEqual(before, {p: p.stat().st_mtime_ns for p in self.root.rglob("*")})

        report("NOT_INITIALIZED", False)
        self.initialize()
        report("OK", False)
        report("OK", True)
        self.verify.side_effect = Refused("INSTALL_DRIFT", self.host.version)
        report("INSTALL_DRIFT", True)
        self.store.active.chmod(0o644)
        report("PROFILE_INVALID", True)

    def test_installation_lock(self):
        pkg = self.root / "node_modules/@deepseek-ai/dsh"
        binary = pkg / "lib/bin.js"
        binary.parent.mkdir(parents=True)
        binary.write_text("not an executable program")
        binary.chmod(0o700)
        (pkg / "package.json").write_text(json.dumps(dict(name=installation.HOST, version=self.host.version)))
        self.binary.symlink_to(binary)
        node = self.root / "node"
        node.write_bytes(b"node")
        lock = self.root / "lock.json"
        lock.write_text(json.dumps(dict(node=dict(sha256=hashlib.sha256(b"node").hexdigest()),
                                        packages={installation.HOST: dict(version=self.host.version,
                                                                          sha256=installation._inventory(pkg))})))
        with patch.object(installation, "LOCK", lock), patch.object(installation, "_runtime", return_value=node):
            self.assertEqual(installation.verify(self.binary).executable, binary)
            binary.write_text("different")
            with self.assertRaisesRegex(Refused, "INSTALL_DRIFT"):
                installation.verify(self.binary)
            with self.assertRaisesRegex(Refused, "HOST_UNSUPPORTED"):
                installation.verify(node)
