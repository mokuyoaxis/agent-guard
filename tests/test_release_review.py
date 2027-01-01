"""Offline checks use disposable keys. No user identity or release service."""
import io
import json
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_release_verification import FixtureSources

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / ".github/scripts"), *sys.path]):
    import release_controller as controller
    import release_review as gate


def package(version, members, **fields):
    stream = io.BytesIO()
    manifest = json.dumps({"name": gate.PACKAGE, "version": version, **fields}).encode()
    with tarfile.open(fileobj=stream, mode="w:gz") as tar:
        for path, content, mode in [("package.json", manifest, 0o644), *members]:
            info = tarfile.TarInfo("package/" + path)
            info.size, info.mode = len(content), mode
            tar.addfile(info, io.BytesIO(content))
    return stream.getvalue()


class SourceTests(unittest.TestCase):
    def test_inventory_uses_tracked_files_even_when_export_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "init", "--quiet", "--template=", tmp], check=True)
            (root / "package.json").write_bytes(gate.encode({"name": gate.PACKAGE, "version": gate.VERSION}))
            (root / ".gitattributes").write_text("core/** export-ignore\n")
            (root / "core").mkdir()
            (root / "core/policy.py").write_bytes(b"fixture\n")
            subprocess.run(["git", "add", "-f", "."], cwd=root, check=True)
            tree = subprocess.check_output(["git", "write-tree"], cwd=root, text=True).strip()
            with patch.dict("os.environ", GIT_DIR=str(root / ".git")):
                _, files = gate.source(tree)
            self.assertIn("core/policy.py", files)
            self.assertEqual(files["core/policy.py"]["sha256"], gate.sha(b"fixture\n"))


class ReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.rows = [("docs/note.md", b"one", 0o644), ("docs/kept.md", b"two", 0o644)]
        self.bases = {label: package(label, self.rows) for label in gate.BASELINES}
        self.tree = "f" * 40
        self.pack = package(gate.VERSION, self.rows)
        self.source = {gate.BASELINES[k][0]: gate.inventory(v, "package/") for k, v in self.bases.items()}
        self.source[self.tree] = gate.inventory(self.pack, "package/")
        pins = {k: (gate.BASELINES[k][0], gate.sha(v)) for k, v in self.bases.items()}
        for change in (patch.object(gate, "BASELINES", pins),
                       patch.object(gate, "source", side_effect=self.source.__getitem__)):
            change.start()
            self.addCleanup(change.stop)
        self.extra = []
        self.signers = self.root / "allowed"

    def review(self):
        return gate.review(self.pack, self.tree, self.bases, self.extra)

    def sign(self, report, scope, decision="approve", namespace=None):
        if not shutil.which("ssh-keygen"):
            self.skipTest("OpenSSH required for temporary signature fixture")
        key = self.root / scope
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
        reviewer = "fixture-" + scope
        with self.signers.open("a") as stream:
            stream.write(f'{reviewer} namespaces="agent-guard-{scope}" ' + key.with_suffix(".pub").read_text())
        path = key.with_suffix(".json")
        path.write_bytes(gate.encode({"reviewer": reviewer, "scope": scope, "decision": decision,
                                     "review_sha256": gate.sha(gate.encode(report)),
                                     "time_utc": "2020-01-01T00:00:00Z"}))
        subprocess.run(["ssh-keygen", "-Y", "sign", "-q", "-f", str(key),
                        "-n", "agent-guard-" + (namespace or scope), str(path)], check=True)

    def verify(self):
        return gate.verify(self.review(), self.root, self.signers)

    def add(self, path):
        self.extra.append({"path": path, "before": None, "after": {"mode": "0600", "sha256": "a" * 64}})

    def controlled_bundle(self):
        control = self.root / "control"
        control.mkdir()
        bundle = self.root / "candidate"
        bundle.mkdir()
        change = patch.object(controller, "CONTROL", control)
        change.start()
        self.addCleanup(change.stop)
        for label, body in self.bases.items():
            (control / (label + ".tgz")).write_bytes(body)
        self.add(".git/hooks/pre-commit")
        (control / "supplement.json").write_bytes(gate.encode(self.extra))
        (bundle / controller.FILENAME).write_bytes(self.pack)
        (bundle / "commit.txt").write_text(self.tree + "\n")
        (bundle / "notes.md").write_text("Reviewed notes")
        expected, report = controller.prepare(bundle, self.tree)
        self.sign(report, "release")
        self.sign(report, "sensitive")
        decisions = control / "decisions"
        decisions.mkdir()
        for scope in ("release", "sensitive"):
            for suffix in (".json", ".json.sig"):
                shutil.copy(self.root / (scope + suffix), decisions)
        shutil.copy(self.signers, control / "allowed_signers")
        return bundle, FixtureSources(expected)

    def test_controller_rejects_untrusted_inputs_before_network_or_write(self):
        bundle, sources = self.controlled_bundle()
        writes = []
        for path in (controller.CONTROL / "allowed_signers",
                     controller.CONTROL / "decisions/sensitive.json.sig",
                     controller.CONTROL / "decisions/release.json",
                     controller.CONTROL / "supplement.json"):
            with self.subTest(path=path.name):
                # A candidate-provided copy cannot substitute for a trusted input.
                path.rename(bundle / path.name)
                openssh = path.name in ("allowed_signers", "sensitive.json.sig")
                error = subprocess.CalledProcessError if openssh else FileNotFoundError
                with self.assertRaises(error):
                    controller.execute(bundle, self.tree, self.root, sources, lambda *args: writes.append(args))
                (bundle / path.name).rename(path)
        (bundle / "notes.md").write_text("changed after review")
        with self.assertRaises(ValueError):
            controller.execute(bundle, self.tree, self.root, sources, lambda *args: writes.append(args))
        self.assertEqual((sources.calls, writes), ([], []))

    def test_controller_refuses_wrong_commit_and_remote_regression(self):
        bundle, sources = self.controlled_bundle()
        with self.assertRaisesRegex(ValueError, "provenance"):
            controller.prepare(bundle, "a" * 40)
        info = sources.endpoints["releases/tags/" + gate.VERSION]
        checksum = info["assets"].pop()
        actions = []

        def write(action, *_):
            actions.append(action)
            info["assets"].append(checksum)
            sources.metadata = {"name": gate.PACKAGE, "versions": {"0.4.0": {}}, "dist-tags": {"latest": "0.4.0"}}

        with self.assertRaisesRegex(ValueError, "did not advance"):
            controller.execute(bundle, self.tree, self.root, sources, write)
        self.assertEqual(actions, ["checksum"])

    def test_controller_rechecks_each_step_and_uses_approved_bytes(self):
        bundle, sources = self.controlled_bundle()
        endpoint = "releases/tags/" + gate.VERSION
        info = sources.endpoints[endpoint]
        sources.endpoints[endpoint] = None
        metadata = sources.metadata
        sources.metadata = {"name": gate.PACKAGE, "versions": {"0.4.0": {}}, "dist-tags": {"latest": "0.4.0"}}
        actions = []

        def write(action, commit, notes, payload):
            self.assertEqual((commit, notes, payload), (self.tree, "Reviewed notes", self.pack))
            actions.append(action)
            if action == "create":
                (bundle / controller.FILENAME).write_bytes(b"changed")
                sources.endpoints[endpoint] = dict(info, assets=[])
            elif action == "publish":
                sources.metadata = metadata
            else:
                sources.endpoints[endpoint]["assets"].append(info["assets"][int(action == "checksum")])

        self.assertEqual(controller.execute(bundle, self.tree, self.root, sources, write), "done")
        self.assertEqual(actions, ["create", "upload", "checksum", "publish"])
        self.assertEqual(sources.calls.count("registry"), 5)

    def test_controller_blocks_conflict_and_stale_readback(self):
        bundle, sources = self.controlled_bundle()
        actions = []
        info = sources.endpoints["releases/tags/" + gate.VERSION]
        info["assets"].pop()
        sources.assets[1] = b"different"

        def run(directory):
            directory.mkdir()
            return controller.execute(bundle, self.tree, directory, sources, lambda action, *_: actions.append(action))

        with self.assertRaises(controller.remote.Observation):
            run(self.root / "conflict")
        self.assertEqual(actions, [])
        sources.assets[1] = self.pack
        with self.assertRaisesRegex(ValueError, "did not advance"):
            run(self.root / "stale")
        self.assertEqual(actions, ["checksum"])

    def test_ordinary_requires_approval(self):
        self.add("docs/ordinary.md")
        self.assertEqual(self.review()["sensitive"], [])
        with self.assertRaises(FileNotFoundError):
            self.verify()
        self.sign(self.review(), "release")
        self.assertEqual(len(self.verify()), 1)

    def test_independent_sensitive_scope(self):
        for path in (".git/hooks/pre-commit", ".agent-guard/exfil-allow.toml", ".secrets/private",
                     ".claude/settings.json", ".github/workflows/release.yml"):
            with self.subTest(path=path):
                self.extra.clear()
                self.add(path)
                self.assertEqual([path], self.review()["sensitive"])
        self.sign(self.review(), "release")
        with self.assertRaises(FileNotFoundError):
            self.verify()
        self.sign(self.review(), "sensitive")
        self.assertEqual(len(self.verify()), 2)
        self.extra[0]["after"]["mode"] = "0700"
        with self.assertRaises(ValueError):
            self.verify()

    def test_package_entry_changes_still_require_sensitive_review(self):
        self.pack = package(gate.VERSION, self.rows, bin={"example": "new.py"})
        self.source[self.tree] = gate.inventory(self.pack, "package/")
        self.assertIn("package.json", self.review()["sensitive"])

    def test_packaging_and_ci_controls(self):
        for path in (".npmignore", ".gitattributes", ".cnb.yml", ".git/hooks", "core/.npmignore"):
            with self.subTest(path=path):
                self.assertTrue(gate.sensitive(path))

    def test_hidden_package_settings_and_environment_files(self):
        for name in ("npmrc", "env", "env.production"):
            self.assertTrue(gate.sensitive("nested/." + name.upper()))
            self.assertFalse(gate.sensitive("nested/doc." + name))

    def test_sensitive_removal_and_permission_only_change(self):
        for path in ("nested/.GIT/hooks/post-commit", ".agent-guard/config-edit-policy.json", ".secrets/key"):
            self.add(path)
            item = self.extra[-1]
            item["before"] = item["after"]
            for after in (None, {**item["before"], "mode": "0644"}):
                item["after"] = after
                self.assertIn(path, self.review()["sensitive"])

    def test_package_only_mode_mismatch(self):
        self.pack = package(gate.VERSION, [("docs/note.md", b"one", 0o755), self.rows[1]])
        self.assertEqual(self.review()["source_mismatches"], ["docs/note.md"])
        self.sign(self.review(), "release")
        with self.assertRaisesRegex(ValueError, "reconciliation"):
            self.verify()

    def test_release_only_authority_cannot_approve_sensitive(self):
        self.add(".secrets/key")
        for scope in ("release", "sensitive"):
            self.sign(self.review(), scope)
        self.signers.write_text(self.signers.read_text().replace("agent-guard-sensitive", "agent-guard-release"))
        with self.assertRaises(subprocess.CalledProcessError):
            self.verify()

    def test_sensitive_rejection_blocks_valid_release(self):
        self.add(".git/hooks/pre-commit")
        self.sign(self.review(), "release")
        self.sign(self.review(), "sensitive", "reject")
        with self.assertRaisesRegex(ValueError, "sensitive approval"):
            self.verify()

    def test_same_package_different_source_invalidates_decision(self):
        self.sign(self.review(), "release")
        self.source["a" * 40] = self.source[self.tree]
        self.tree = "a" * 40
        with self.assertRaisesRegex(ValueError, "release approval"):
            self.verify()

    def test_rejected_even_with_valid_signature(self):
        self.sign(self.review(), "release", "reject")
        with self.assertRaises(ValueError):
            self.verify()

    def test_ambiguous_decision(self):
        self.sign(self.review(), "release")
        path = self.root / "release.json"
        path.write_bytes(b'{"decision":"reject",' + path.read_bytes()[1:])
        with self.assertRaisesRegex(ValueError, "approval"):
            self.verify()

    def test_wrong_signature_namespace(self):
        self.sign(self.review(), "release", namespace="sensitive")
        with self.assertRaises(subprocess.CalledProcessError):
            self.verify()

    def test_untrusted_signer(self):
        self.sign(self.review(), "release")
        self.signers.write_bytes(b"")
        with self.assertRaises(subprocess.CalledProcessError):
            self.verify()

    def test_tampered_reviewer_time(self):
        self.sign(self.review(), "release")
        path = self.root / "release.json"
        path.write_bytes(path.read_bytes().replace(b"2020-", b"2021-"))
        with self.assertRaises(subprocess.CalledProcessError):
            self.verify()

    def test_repacked_bytes_invalidate_approval(self):
        self.sign(self.review(), "release")
        original = self.review()
        changed = bytearray(self.pack)
        changed[4] ^= 1  # gzip timestamp only
        self.pack = bytes(changed)
        self.assertEqual(self.review()["comparisons"], original["comparisons"])
        with self.assertRaises(ValueError):
            self.verify()

    def test_missing_or_swapped_baseline(self):
        del self.bases["0.4.0-hotfix.1"]
        with self.assertRaises(ValueError):
            self.review()
        self.bases["0.4.0-hotfix.1"] = self.bases["0.4.0"]
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.review()

    def test_omission_and_mode_change(self):
        self.pack = package(gate.VERSION, [("docs/note.md", b"one", 0o755)])
        for comparison in self.review()["comparisons"].values():
            self.assertEqual(comparison["omitted_but_in_source"], ["docs/kept.md"])
            changed = {item["path"]: item for item in comparison["package"]}
            self.assertEqual(changed["docs/note.md"]["after"]["mode"], "0755")
            self.assertEqual(changed["docs/kept.md"]["change"], "remove")
        with self.assertRaisesRegex(ValueError, "reconciliation"):
            self.verify()

    def test_extra_packaged_content(self):
        self.pack = package(gate.VERSION, [*self.rows, ("other", b"PRIVATE", 0o644)])
        self.assertEqual(self.review()["source_mismatches"], ["other"])
        self.assertNotIn(b"PRIVATE", gate.encode(self.review()))
        with self.assertRaisesRegex(ValueError, "reconciliation"):
            self.verify()

    def test_duplicate_or_unsafe_path(self):
        for path in ("docs/note.md", "../outside", "docs//bad", "docs/./bad", "docs\\bad"):
            self.pack = package(gate.VERSION, [*self.rows, (path, b"bad", 0o644)])
            with self.assertRaises(ValueError):
                self.review()
