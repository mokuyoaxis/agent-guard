"""Boot a disposable DSH profile around an unpacked npm tarball."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys


def run(work, version):
    host = work / "host/node_modules/@deepseek-ai/dsh"
    assert json.loads((host / "package.json").read_text())["version"] == version
    root = work / "workspace"
    profile = work / "home/profiles/guardtest"
    plugins = profile / "node_modules/@mokuyoaxis"
    for directory in (root, plugins, work / "os", work / "tmp", work / "xdg"):
        directory.mkdir(parents=True)
    env = dict(
        PATH=os.environ["PATH"], LANG="C.UTF-8", SHELL="/bin/bash",
        HOME=work / "os", TMPDIR=work / "tmp", DSH_HOME=work / "home",
        XDG_CONFIG_HOME=work / "xdg", GUARD_TEST_HOST=host, GUARD_TEST_VERSION=version,
        AGENT_GUARD_WORKSPACE=root, AGENT_GUARD_TRASH=root / ".agent-trash",
    )
    subprocess.run(["git", "init", "-q", "--template="], cwd=root, env=env, check=True)
    (root / "sample.log").write_text("keep\n")
    (root / "valuable.txt").write_bytes(b"synthetic\x00data")

    # Only the disposable copy opts into this exact candidate.
    manifest = work / "package/package.json"
    package = json.loads(manifest.read_text())
    for field, key in [(package["engines"], "dsh"), (package["dsh"]["engines"], "dsh"),
                       (package["peerDependencies"], "@deepseek-ai/dsh")]:
        if version not in field[key].split(" || "):
            field[key] += " || " + version
    manifest.write_text(json.dumps(package))
    (plugins / "agent-guard").symlink_to(manifest.parent)
    bundles = ["@deepseek-ai/dsh-base", package["name"]]
    (profile / "package.json").write_text(json.dumps({
        "private": True, "dependencies": {},
        "dsh": {"profile": {"bundles": bundles, "patchReload": "startup"}},
    }))
    (profile / "cordis.yml").write_text("[]\n")
    (work / "package.json").write_text('{"name":"guard-check","version":"1.0.0","private":true}')
    probe = shutil.copyfile(Path(__file__).with_name("dsh_candidate.mjs"), work / "probe.mjs")
    patch = work / "probe.patch.yml"
    patch.write_text(f"""- id: hmr
  disabled: true
- id: session-title-llm
  disabled: true
- insert:
    - id: guard_test
      name: {json.dumps(str(probe))}
""")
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


if __name__ == "__main__":
    run(Path(sys.argv[1]).resolve(), sys.argv[2])
