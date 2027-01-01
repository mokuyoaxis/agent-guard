import json
import os
from pathlib import Path
import subprocess
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]


class PackageManifestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest = json.loads(
            (ROOT / "package.json").read_text(encoding="utf-8"))

    def test_scoped_public_candidate_identity(self):
        self.assertEqual(self.manifest["name"], "@mokuyoaxis/agent-guard")
        self.assertEqual(self.manifest["version"], "0.4.1")
        self.assertNotIn("private", self.manifest)
        self.assertEqual(
            self.manifest.get("publishConfig"), {"access": "public"})

    def test_universal_assets_are_in_package_allowlist(self):
        files = set(self.manifest["files"])
        self.assertTrue({
            "adapters", "core", "skills", "docs", "doctor.py",
            "live_sentinel.py", "guard_lab.py", "README.md",
            "README.zh-CN.md", "LICENSE", "CONTRIBUTING.md",
        }.issubset(files))
        self.assertNotIn(".internal", files)

    def test_every_bin_target_is_present_and_executable(self):
        self.assertEqual(len(self.manifest["bin"]), 20)
        self.assertEqual(self.manifest["bin"]["agent-guard-evidence"], "./adapters/claude/delivery.py")
        self.assertEqual(self.manifest["bin"]["agent-guard-claude"], "./adapters/claude/integrity.py")
        for command, relative in self.manifest["bin"].items():
            with self.subTest(command=command):
                target = ROOT / relative
                self.assertTrue(target.is_file())
                self.assertTrue(os.access(target, os.X_OK))
                self.assertEqual(
                    target.read_text(encoding="utf-8").splitlines()[0],
                    {"agent-guard-dsh": "#!/usr/bin/env -S python3 -IB",
                     "agent-guard-evidence": "#!/usr/bin/env -S python3 -ISB",
                     "agent-guard-claude": "#!/usr/bin/env -S python3 -ISB"}.get(command, "#!/usr/bin/env python3"),
                )

    def test_live_sentinel_bin_is_not_a_silent_noop(self):
        completed = subprocess.run(
            [sys.executable, str(ROOT / "live_sentinel.py"), "--help"],
            cwd=ROOT, text=True, capture_output=True, check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("{kimi,claude}", completed.stdout)
        self.assertIn("Local agent-guard installation checks", completed.stdout)

    def test_live_sentinel_does_not_expose_the_read_only_mcp_doctor(self):
        completed = subprocess.run(
            [sys.executable, "-B", str(ROOT / "live_sentinel.py"), "mcp"],
            cwd=ROOT, capture_output=True, text=True, timeout=15)
        self.assertEqual(completed.returncode, 2)
        self.assertIn("invalid choice", completed.stderr)

    def test_cleanup_bin_exposes_plan_and_explicit_execution(self):
        self.assertEqual(self.manifest["bin"]["agent-guard-cleanup"],
                         "./skills/delete-guard/scripts/cleanup.py")
        completed = subprocess.run(
            [sys.executable, str(ROOT / self.manifest["bin"]["agent-guard-cleanup"]), "--help"],
            cwd=ROOT, text=True, capture_output=True, check=False)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("--plan-id", completed.stdout)
        self.assertIn("--execute", completed.stdout)
        self.assertIn("--select", completed.stdout)

    def test_safe_read_bin_is_declared_and_exposes_redaction_and_pagination_flags(self):
        self.assertEqual(self.manifest["bin"]["agent-guard-safe-read"],
                         "./skills/exfil-guard/scripts/safe_read.py")
        self.assertEqual(self.manifest["bin"]["agent-guard-config-edit"],
                         "./skills/exfil-guard/scripts/edit_config.py")
        completed = subprocess.run(
            [sys.executable, str(ROOT / self.manifest["bin"]["agent-guard-safe-read"]), "--help"],
            cwd=ROOT, text=True, capture_output=True, check=False)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("--start-line", completed.stdout)
        self.assertIn("--end-line", completed.stdout)
        self.assertIn("--strict-paths", completed.stdout)
        self.assertIn("--fail-on-redaction", completed.stdout)
        edit_help = subprocess.run(
            [sys.executable, str(ROOT / self.manifest["bin"]["agent-guard-config-edit"]), "set", "--help"],
            cwd=ROOT, text=True, capture_output=True, check=False)
        self.assertEqual(edit_help.returncode, 0, edit_help.stderr)
        self.assertIn("--preview", edit_help.stdout)
        self.assertIn("--apply", edit_help.stdout)
        self.assertIn("--key", edit_help.stdout)
        self.assertIn("--type", edit_help.stdout)

    def test_controlled_dsh_launcher_and_install_lock(self):
        self.assertEqual(self.manifest["bin"]["agent-guard-dsh"], "./adapters/dsh/controlled/cli.py")
        directory = ROOT / "adapters/dsh/controlled"
        if os.name == "posix" and ((ROOT / "package.json").stat().st_mode & 0o444) == 0o444:
            for name in ("host-lock.json", "host-package-lock.json"):
                self.assertEqual((directory / name).stat().st_mode & 0o444, 0o444, name)
        packages = json.loads((directory / "host-package-lock.json").read_bytes())["packages"]
        runtime = json.loads((directory / "host-lock.json").read_bytes())["packages"]
        host = "@deepseek-ai/dsh"
        self.assertEqual(packages[""]["dependencies"], {host: runtime[host]["version"]})
        for name, entry in runtime.items():
            self.assertEqual(packages["node_modules/" + name]["version"], entry["version"], name)
        for name, entry in packages.items():
            if name:
                self.assertTrue(entry["resolved"].startswith("https://registry.npmjs.org/"), name)
                self.assertTrue(entry["integrity"].startswith("sha512-"), name)

    def test_guard_lab_bin_exposes_only_the_user_controller(self):
        self.assertEqual(
            self.manifest["bin"]["agent-guard-lab"], "./guard_lab.py")
        completed = subprocess.run(
            [sys.executable, str(ROOT / "guard_lab.py"), "--help"],
            cwd=ROOT, text=True, capture_output=True, check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn(
            "prepare,arm,stop,record-host,scan,report,run,compare",
            completed.stdout,
        )
        self.assertNotIn("_observe", completed.stdout)

    def test_optional_mcp_bin_help_does_not_require_sdk(self):
        self.assertEqual(self.manifest["bin"]["agent-guard-mcp"], "./adapters/mcp/server.py")
        completed = subprocess.run(
            [sys.executable, "-B", "-S", str(ROOT / "adapters/mcp/server.py"), "--help"],
            capture_output=True, text=True, timeout=15)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("--workspace", completed.stdout)
        self.assertNotIn("--transport", completed.stdout)
        self.assertEqual((ROOT / "adapters/mcp/requirements.txt").read_text().splitlines()[-1], "mcp==2.3.0")

    def test_dsh_bundle_uses_the_scoped_package_name(self):
        dsh = self.manifest["dsh"]
        profile = json.loads((ROOT / "adapters/dsh/compatibility.json").read_text(
            encoding="utf-8"))
        self.assertEqual(profile["tested_versions"], [
            "0.1.5-rc.1", "0.2.0-rc.2", "0.2.1-alpha.4", "0.2.2-rc.5", "0.3.0-alpha.1"])
        self.assertEqual(profile["contract"]["scope"], "default-deletion-adapter")
        support = " || ".join(profile["tested_versions"])
        self.assertEqual(dsh["engines"]["dsh"], support)
        self.assertEqual(self.manifest["engines"]["dsh"], support)
        self.assertEqual(self.manifest["peerDependencies"], {
            "@deepseek-ai/dsh": support})
        self.assertEqual(self.manifest["peerDependenciesMeta"], {
            "@deepseek-ai/dsh": {"optional": True}})
        self.assertNotIn("dependencies", self.manifest)
        patch_path = ROOT / dsh["bundle"]["patch"]
        patch = patch_path.read_text(encoding="utf-8")
        self.assertIn("name: '@mokuyoaxis/agent-guard'", patch)
        adapter = (ROOT / "adapters/dsh/lib/index.js").read_text(
            encoding="utf-8")
        self.assertNotIn('from "@deepseek-ai/dsh-tools"', adapter)

    def test_release_workflow_is_tag_gated_and_scoped(self):
        workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(
            encoding="utf-8")
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("tags:", workflow)
        self.assertIn("-rc[0-9]+", workflow)
        self.assertIn("-hotfix.[0-9]+", workflow)
        self.assertIn("@mokuyoaxis/agent-guard", workflow)
        self.assertIn("secrets.NPM_TOKEN", workflow)
        self.assertIn("npm whoami", workflow)
        self.assertIn('npm publish "$TARBALL"', workflow)
        self.assertIn("--access public", workflow)
        self.assertIn('--tag "$NPM_DIST_TAG"', workflow)
        self.assertIn("--provenance", workflow)
        self.assertIn("--prerelease", workflow)
        self.assertIn("release_channel.py", workflow)
        self.assertNotIn("pull_request:", workflow)

    def test_windows_core_rc_job_is_a_real_windows_gate(self):
        workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(
            encoding="utf-8")
        self.assertIn("windows-core-rc:", workflow)
        self.assertIn("runs-on: windows-latest", workflow)
        self.assertIn("test_relocate_then_restore_roundtrip", workflow)
        self.assertIn("test_cmd_dialect_cannot_turn_rm_root_delete_into_noop",
                      workflow)
        self.assertNotIn("printf 'home=C:", workflow)


if __name__ == "__main__":
    unittest.main()
