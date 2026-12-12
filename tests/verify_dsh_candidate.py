"""Boot disposable DSH profiles around an unpacked npm tarball."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess


def _setup_profile(base, host, manifest, probe_name, plugin_id="guard_test", extra_rows=()):
    root = base / "workspace"
    profile = base / "home/profiles/guardtest"
    plugins = profile / "node_modules/@mokuyoaxis"
    for directory in (root, plugins, base / "os", base / "tmp", base / "xdg"):
        directory.mkdir(parents=True)
    package = json.loads(manifest.read_text())
    (plugins / "agent-guard").symlink_to(manifest.parent)
    bundles = ["@deepseek-ai/dsh-base", package["name"]]
    (profile / "package.json").write_text(json.dumps({
        "private": True, "dependencies": {},
        "dsh": {"profile": {"bundles": bundles, "patchReload": "startup"}},
    }))
    (profile / "cordis.yml").write_text("[]\n")
    (base / "package.json").write_text('{"name":"guard-check","version":"1.0.0","private":true}')
    probe = shutil.copyfile(Path(__file__).with_name(probe_name), base / "probe.mjs")
    rows = [
        {"id": "hmr", "disabled": True},
        {"id": "session-title-llm", "disabled": True},
        *extra_rows,
        {"insert": [{"id": plugin_id, "name": str(probe)}]},
    ]
    patch = base / "probe.patch.yml"
    patch.write_text(json.dumps(rows, indent=2) + "\n")
    return root, patch


def _env_for(base, host, root, version):
    return dict(
        PATH=os.environ["PATH"], LANG="C.UTF-8", SHELL="/bin/bash",
        HOME=base / "os", TMPDIR=base / "tmp", DSH_HOME=base / "home",
        XDG_CONFIG_HOME=base / "xdg", GUARD_TEST_HOST=host, GUARD_TEST_VERSION=version,
        AGENT_GUARD_WORKSPACE=root, AGENT_GUARD_TRASH=root / ".agent-trash",
    )


def run(work, version):
    host = work / "host/node_modules/@deepseek-ai/dsh"
    assert json.loads((host / "package.json").read_text())["version"] == version
    manifest = work / "package/package.json"
    root, patch = _setup_profile(work, host, manifest, "dsh_candidate.mjs")
    env = _env_for(work, host, root, version)
    subprocess.run(["git", "init", "-q", "--template="], cwd=root, env=env, check=True)
    (root / "sample.log").write_text("keep\n")
    (root / "valuable.txt").write_bytes(b"synthetic\x00data")

    # Exercise the shipped declarations without patching the unpacked plugin.
    subprocess.run(
        ["node", Path(__file__).with_name("verify_dsh_versions.mjs"), manifest],
        env=env, check=True,
    )
    subprocess.run(
        ["node", host / "lib/bin.js", "--profile", "guardtest", "--patch", patch],
        cwd=root, env=env, stdin=subprocess.DEVNULL, timeout=150, check=True,
    )
    # A skipped plugin can still yield a successful CLI exit.
    assert (work / "home/passed").read_text() == version
    assert (root / "valuable.txt").read_bytes() == b"synthetic\x00data"
    assert (root / "sample.log").read_text() == "keep\n"
    assert sorted(p.name for p in root.glob("*.marker")) == [
        "child-allow.marker", "root-allow.marker", "root-approved.marker",
    ]
    print(f"DSH {version} passed native execution, approval and recovery")


def run_exfil_bash(work, version):
    host = work / "host/node_modules/@deepseek-ai/dsh"
    assert json.loads((host / "package.json").read_text())["version"] == version
    manifest = work / "package/package.json"
    base = work / "exfil"
    root = base / "workspace"
    extra = ({"id": "agent_guard", "config": {"exfilBashGuard": True, "defaultCwd": str(root)}},)
    root, patch = _setup_profile(
        base, host, manifest, "dsh_exfil_bash.mjs",
        plugin_id="guard_exfil_test", extra_rows=extra,
    )
    env = _env_for(base, host, root, version)
    subprocess.run(["git", "init", "-q", "--template="], cwd=root, env=env, check=True)
    dotenv = "." + "env"
    secret_payload = "SYNTHETIC_EXFIL_PROBE=only_test_value_not_real\n"
    (root / dotenv).write_text(secret_payload)
    (root / (dotenv + ".example")).write_text("APP_ENV=example_only\n")
    (root / "valuable.txt").write_bytes(b"synthetic\x00data")

    subprocess.run(
        ["node", host / "lib/bin.js", "--profile", "guardtest", "--patch", patch],
        cwd=root, env=env, stdin=subprocess.DEVNULL, timeout=150, check=True,
    )
    assert (base / "home/passed").read_text() == version
    assert (root / "valuable.txt").read_bytes() == b"synthetic\x00data"
    assert (root / dotenv).read_text() == secret_payload
    assert not (root / ".agent-trash/manifest.jsonl").exists()
    assert sorted(p.name for p in root.glob("*.marker")) == [
        "child-exfil-allow.marker", "exfil-allow.marker",
        "exfil-template-allow.marker", "root-exfil-allow.marker",
    ]
    print(f"DSH {version} passed native opt-in exfilBashGuard checks")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--exfil-bash", action="store_true")
    parser.add_argument("work", type=Path)
    parser.add_argument("version")
    args = parser.parse_args()
    target = run_exfil_bash if args.exfil_bash else run
    target(args.work.resolve(), args.version)
