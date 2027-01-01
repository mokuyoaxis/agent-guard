"""Offline 0.4.1 review rehearsal. No publishing, signing, or credential access."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import subprocess
import sys
import tarfile
from datetime import datetime, timezone
from pathlib import Path

from release_channel import release_channel

BASELINES = {
    "0.4.0": ("4ce753a720944d0c995dfc11451f0c92f07b904c",
              "511f8050941f17f5fc40af125f94eca7ac45d7d484ae54e9977a85630dddaa95"),
    "0.4.0-hotfix.1": ("ce1b8b299377bf4937297570d5ee9695bcdeaec6",
                       "0b0894b73f259d53235f100c1e51c440b8650afc0baded1c4ecf31861d797d2c"),
}
VERSION = "0.4.1"
PACKAGE = "@mokuyoaxis/agent-guard"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def encode(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()


def checked_path(path):
    if (not isinstance(path, str) or "\\" in path or any(ord(c) < 32 for c in path)
            or any(part in ("", ".", "..") for part in path.split("/"))):
        raise ValueError("invalid review path")
    return path


def sensitive(path):
    path = checked_path(path).casefold()
    parts = path.split("/")
    stem, _, hidden = parts[-1].partition(".")
    return (".secrets" in parts or ".agent-guard" in parts or ".claude" in parts
            or "/.git/hooks/" in "/" + path + "/"
            or path.startswith((".github/", "core/", "adapters/", "skills/"))
            or parts[-1] in {".npmignore", ".gitattributes", ".cnb.yml",
                              "package.json", "package-lock.json", "doctor.py",
                              "guard_lab.py", "live_sentinel.py", "install_skill.py"}
            or (not stem and (hidden == "npmrc" or hidden.startswith("env"))))


def inventory(data, prefix):
    """Read metadata without extracting archive members or printing their contents."""
    files = {}
    identity = None
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as archive:
        for member in archive:
            if member.isdir():
                continue
            if not member.isfile() or not member.name.startswith(prefix):
                raise ValueError("unexpected archive member")
            path = checked_path(member.name[len(prefix):])
            if path in files:
                raise ValueError("duplicate archive member")
            content = archive.extractfile(member).read()
            files[path] = {"sha256": sha(content), "mode": f"{member.mode & 0o7777:04o}"}
            if path == "package.json":
                identity = json.loads(content)
    return manifest_inventory(identity, files)


def manifest_inventory(identity, files):
    if not isinstance(identity, dict) or identity.get("name") != PACKAGE:
        raise ValueError("unexpected package identity")
    files["package.json"]["excluding_version"] = sha(encode({k: v for k, v in identity.items() if k != "version"}))
    return identity.get("version"), files


def source(tree):
    """Read tracked blobs directly, independent of export-ignore and export-subst."""
    if not re.fullmatch("[0-9a-f]{40}", tree):
        raise ValueError("expected a full Git object ID")
    git = ["git", "--no-replace-objects"]
    listing = subprocess.check_output([*git, "ls-tree", "--full-tree", "-rz", tree])
    entries = []
    for row in listing.rstrip(b"\0").split(b"\0"):
        info, name = row.split(b"\t", 1)
        mode, kind, oid = info.split()
        if kind != b"blob" or mode not in (b"100644", b"100755"):
            raise ValueError("expected regular tracked files")
        entries.append((checked_path(name.decode()), mode[2:].decode(), oid))
    request = b"".join(oid + b"\n" for _, _, oid in entries)
    stream = io.BytesIO(subprocess.check_output([*git, "cat-file", "--batch"], input=request))
    files = {}
    identity = None
    for path, mode, oid in entries:
        actual, kind, size = stream.readline().split()
        if actual != oid or kind != b"blob":
            raise ValueError("unexpected Git object")
        content = stream.read(int(size))
        if stream.read(1) != b"\n":
            raise ValueError("incomplete Git blob")
        files[path] = {"mode": mode, "sha256": sha(content)}
        if path == "package.json":
            identity = json.loads(content)
    return manifest_inventory(identity, files)


def differences(before, after):
    return [{"path": path, "change": "add" if path not in before else "remove" if path not in after else "modify",
             "before": before.get(path), "after": after.get(path)}
            for path in sorted(before.keys() | after.keys()) if before.get(path) != after.get(path)]


def review(candidate, tree, baselines, extra):
    version, packed = inventory(candidate, "package/")
    source_version, tracked = source(tree)
    if version != VERSION or source_version != VERSION:
        raise ValueError("unexpected candidate version")
    if set(baselines) != set(BASELINES):
        raise ValueError("both baseline artifacts required")
    if not isinstance(extra, list):
        raise TypeError("expected supplemental path changes")
    changed = set()
    for item in extra:
        if (not isinstance(item, dict) or set(item) != {"path", "before", "after"}
                or item["before"] == item["after"]):
            raise ValueError("invalid supplemental change")
        path = checked_path(item["path"])
        if path in changed:
            raise ValueError("duplicate supplemental path")
        changed.add(path)
        for value in (item["before"], item["after"]):
            if value is not None and not (
                    isinstance(value, dict) and set(value) == {"mode", "sha256"}
                    and isinstance(value["mode"], str) and re.fullmatch("[0-7]{4}", value["mode"])
                    and isinstance(value["sha256"], str) and re.fullmatch("[0-9a-f]{64}", value["sha256"])):
                raise ValueError("invalid supplemental metadata")
    comparisons = {}
    for label, (commit, approved) in BASELINES.items():
        data = baselines[label]
        if sha(data) != approved:
            raise ValueError(f"baseline checksum mismatch: {label}")
        old_version, old_package = inventory(data, "package/")
        tag_version, old_source = source(commit)
        if old_version != label or tag_version != label:
            raise ValueError("baseline version mismatch")
        code = differences(old_source, tracked)
        files = differences(old_package, packed)
        for item in code + files:
            if item["path"] == "package.json" and all(
                    item["before"][key] == item["after"][key] for key in ("excluding_version", "mode")):
                continue
            changed.add(item["path"])
        comparisons[label] = {"commit": commit, "sha256": approved, "source": code, "package": files,
                              "omitted_but_in_source": sorted((old_package.keys() - packed.keys()) & tracked.keys())}
    mismatches = sorted(path for path, record in packed.items() if record != tracked.get(path))
    return {"schema": 1, "package": PACKAGE, "version": version,
            "channel": release_channel(version)["NPM_DIST_TAG"], "source_object": tree,
            "candidate_sha256": sha(candidate), "comparisons": comparisons,
            "source_mismatches": mismatches, "supplement": extra,
            "sensitive": sorted(p for p in changed if sensitive(p))}


def verify(report, approvals, signers):
    """Trust the operator-supplied allowed_signers file, never a key from the archive."""
    if report["source_mismatches"] or any(c["omitted_but_in_source"] for c in report["comparisons"].values()):
        raise ValueError("package/source reconciliation required")
    scopes = ["release", "sensitive"] if report["sensitive"] else ["release"]
    accepted = []
    for scope in scopes:
        path = approvals / (scope + ".json")
        raw = path.read_bytes()
        decision = json.loads(raw)
        if (not isinstance(decision, dict)
                or raw != encode(decision)
                or set(decision) != {"scope", "review_sha256", "decision", "reviewer", "time_utc"}
                or decision["scope"] != scope or decision["decision"] != "approve"
                or decision["review_sha256"] != sha(encode(report))):
            raise ValueError(f"missing, rejected or stale {scope} approval")
        reviewer = decision["reviewer"]
        when = decision["time_utc"]
        if (not isinstance(reviewer, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9@._+-]*", reviewer)
                or not isinstance(when, str)):
            raise ValueError("invalid approval identity or time")
        timestamp = datetime.strptime(when, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        if timestamp > datetime.now(timezone.utc):
            raise ValueError("future approval")
        subprocess.run(["ssh-keygen", "-Y", "verify", "-f", str(signers), "-I", reviewer,
                        "-n", "agent-guard-" + scope, "-s", str(path) + ".sig"],
                       input=raw, capture_output=True, check=True)
        accepted.append({"scope": scope, "reviewer": reviewer, "time_utc": when})
    return accepted


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("review", "verify"))
    for name in ("candidate", "stable", "hotfix", "supplement"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--source", required=True, help="full candidate Git commit or tree ID")
    parser.add_argument("--approvals", type=Path)
    parser.add_argument("--signers", type=Path)
    args = parser.parse_args(argv)
    if args.action == "verify" and (not args.approvals or not args.signers):
        parser.error("verification requires --approvals and --signers")
    try:
        report = review(args.candidate.read_bytes(), args.source,
                        {"0.4.0": args.stable.read_bytes(), "0.4.0-hotfix.1": args.hotfix.read_bytes()},
                        json.loads(args.supplement.read_bytes()))
        if args.action == "review":
            sys.stdout.buffer.write(encode(report))
        else:
            approvals = verify(report, args.approvals, args.signers)
            if sha(args.candidate.read_bytes()) != report["candidate_sha256"]:
                raise ValueError("candidate changed during verification")
            print(json.dumps({"status": "OFFLINE_VERIFIED", "review_sha256": sha(encode(report)),
                              "candidate_sha256": report["candidate_sha256"], "approvals": approvals}))
    except (OSError, ValueError, TypeError, tarfile.TarError, subprocess.CalledProcessError) as exc:
        print(f"Review blocked ({type(exc).__name__})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
