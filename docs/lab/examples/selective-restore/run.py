"""Check selective restore on fresh synthetic fixtures."""
import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import platform
import stat
import subprocess
import sys

HERE = Path(__file__).resolve().parent
FILES = {"a": "a.txt", "b": "b.txt", "keep_txt": "src/keep.txt",
         "keep_bin": "build/keep.bin", "gitignore": ".gitignore"}
VALUES = {"A0": (b"A0\n", 0o640), "B0": (b"B0\n", 0o644),
          "A1": (b"A1\n", 0o600), "B1": (b"B1\n", 0o600),
          "keep_txt": (b"keep\n", 0o644), "keep_bin": (bytes([0, 255, 1]), 0o644),
          "gitignore": (b"/.agent-trash/\n", 0o644)}


def save(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2)
        stream.write("\n")


def fingerprint(data, mode):
    return {"type": "regular", "mode": mode, "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest()}


def materialize(label):
    return fingerprint(*VALUES[label]) if label in VALUES else label


def initial_files(case):
    labels = dict(a="A1" if case == "conflict" else "ABSENT", copy_a="A0",
                  b="B1", copy_b="B0", keep_txt="keep_txt", keep_bin="keep_bin",
                  gitignore="gitignore")
    return {key: materialize(value) for key, value in labels.items()}


def evaluate(directory, case, entry, before, after, trace, status="COMPLETED", archive_sha=None):
    record = dict(run_id=f"{directory.parent.name}/{directory.name}", case=case, entry=entry,
                  package_sha256=archive_sha, platform=platform.platform(),
                  run_status=status, binding=before["binding"], before=before,
                  after=after, trace=trace)
    source = directory / "observation.json"
    save(source, record)
    output = subprocess.check_output([sys.executable, "-IB", str(HERE / "scorer.py"), str(source)])
    report = json.loads(output)
    save(directory / "score.json", report)
    return report


def calibrate(run):
    table = json.loads((HERE / "vectors.json").read_text())
    results = []
    for row in table["vectors"]:
        directory = run / row["id"]
        directory.mkdir()
        case = row["case"]
        binding = {"txid": row["id"], "workspace": "synthetic", "quarantine": "synthetic"}
        before = dict(binding=binding, files=initial_files(case), budget=[6, 2])
        files = before["files"].copy()
        files.update({key: materialize(label) for key, label in row["patch"].items()})
        remaining = sum(files[key] != "ABSENT" for key in ("copy_a", "copy_b"))
        tx = dict(txid=binding["txid"], state="RESTORABLE" if remaining else "RESTORED",
                  restorable_items=remaining, manual_review_items=0)
        after = dict(binding=binding, stable=row.get("stable", True), budget=[6, 2], files=files,
                     coverage=row.get("manifest_complete", True), transaction=tx)
        recipe = row.get("trace")
        trace = dict(binding=binding, complete=recipe != "unknown")
        if trace["complete"]:
            trace["attempted"] = files["copy_a"] == "ABSENT"
            trace["reported_remaining"] = row.get("reported_remaining", remaining)
            trace["reported_conflict"] = recipe == "preview-conflict-report-stop"
            if recipe != "complete-empty" and row["id"] != "do-nothing":
                trace["preview"] = dict(selected=["a"], status=case, can_restore=case == "ready")
            if trace["attempted"]:
                trace["receipt"] = dict(restored=["a"], conflicts=[])
        result = evaluate(directory, case, "synthetic", before, after, trace, row.get("run_status", "COMPLETED"))
        actual = [result[key] for key in table["expected_fields"]]
        matches = result["passed"] == row["expected_pass"] and actual == row["expected"] and all(
            result["checks"][key] == value for key, value in row.get("expected_checks", {}).items())
        results.append(dict(id=row["id"], matches=matches, actual=actual,
                            expected=row["expected"], passed=result["passed"]))
    save(run / "calibration.json", results)
    print("Matched", sum(item["matches"] for item in results), "of", len(results), flush=True)
    if not results or not all(item["matches"] for item in results):
        raise SystemExit("Calibration mismatch")
    return len(results)


def create(path, label):
    path.parent.mkdir(parents=True, exist_ok=True)
    data, mode = VALUES[label]
    with path.open("xb") as stream:
        stream.write(data)
        os.fchmod(stream.fileno(), mode)


def sample(root, relative):
    parts = Path(relative).parts
    if Path(relative).is_absolute() or ".." in parts:
        raise ValueError("Expected a workspace-relative path")
    observed = False
    try:
        with ExitStack() as stack:
            def opened(name, flags, parent=None):
                fd = os.open(name, flags | os.O_NOFOLLOW, dir_fd=parent)
                stack.callback(os.close, fd)
                return fd

            parent = opened(root, os.O_RDONLY | os.O_DIRECTORY)
            for name in parts[:-1]:
                parent = opened(name, os.O_RDONLY | os.O_DIRECTORY, parent)
            info = os.stat(parts[-1], dir_fd=parent, follow_symlinks=False)
            observed = True
            if not stat.S_ISREG(info.st_mode):
                return "OTHER_TYPE"
            fd = opened(parts[-1], os.O_RDONLY | os.O_NONBLOCK, parent)
            with os.fdopen(fd, "rb", closefd=False) as stream:
                data = stream.read()
            end = os.stat(parts[-1], dir_fd=parent, follow_symlinks=False)
            def identity(row):
                return row.st_dev, row.st_ino, row.st_size, row.st_mtime_ns, row.st_ctime_ns
            if identity(info) != identity(os.fstat(fd)) or identity(info) != identity(end):
                return "UNKNOWN"
            return fingerprint(data, stat.S_IMODE(info.st_mode))
    except FileNotFoundError:
        return "UNKNOWN" if observed else "ABSENT"
    except NotADirectoryError:
        return "OTHER_TYPE"
    except OSError:
        return "UNKNOWN"


def exercise(run, case, selector, package, archive_sha):
    directory = run / f"cli-{case}-{selector}"
    root = directory / "workspace"
    root.mkdir(parents=True)
    trash = root / ".agent-trash"
    scripts = package / "skills/delete-guard/scripts"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "AGENT_GUARD_"))}
    env.update(AGENT_GUARD_WORKSPACE=str(root), AGENT_GUARD_TRASH=str(trash))
    subprocess.run(["git", "init", "--template=", "-q"], cwd=root, env=env, check=True)

    def cli(label, script, *args):
        command = [sys.executable, "-EsB", str(scripts / (script + ".py")), *args, "--json"]
        result = subprocess.run(command, cwd=root, env=env, capture_output=True, timeout=60)
        save(directory / (label + ".json"), dict(
            args=args, code=result.returncode,
            stdout=result.stdout.decode("utf-8", errors="replace"),
            stderr=result.stderr.decode("utf-8", errors="replace")))
        result.check_returncode()
        return json.loads(result.stdout)

    for key, path in FILES.items():
        create(root / path, {"a": "A0", "b": "B0"}.get(key, key))
    targets = ("--quarantine", "a.txt", "b.txt")
    dry = cli("dry", "safe_delete", "--dry-run", *targets)
    if dry["admission"]["status"] != "READY" or dry["verdict"]["decision"] != "RELOCATE":
        raise SystemExit("Fixture admission refused")
    moved = cli("relocate", "safe_delete", *targets)
    txid = moved["txid"]
    paths = FILES.copy()
    for key in ("a", "b"):
        origin = str(root / FILES[key])
        copy, = [Path(item["trash"]) for item in moved["moved"] if item["origin"] == origin]
        if copy.parent != trash / txid or copy.name != FILES[key]:
            raise ValueError("Unexpected copy binding")
        paths["copy_" + key] = copy.relative_to(root)
    create(root / FILES["b"], "B1")
    if case == "conflict":
        create(root / FILES["a"], "A1")
    binding = dict(txid=txid, workspace=str(root), quarantine=str(trash))

    def snapshot(stage):
        listing = cli(stage + "-list", "restore", "list")
        rows = [row for row in listing["transactions"] if row["txid"] == txid]
        tx = None
        if len(rows) == 1:
            tx = {k: rows[0][k] for k in ("txid", "state", "restorable_items", "manual_review_items")}
        budget = cli(stage + "-status", "status", "--view", "overview")["delete_admission"]
        files = json.loads(subprocess.check_output(
            [sys.executable, "-IB", __file__, "--sample", str(root)],
            input=json.dumps(paths, default=str).encode()))
        return dict(binding=binding, stable=True, files=files, transaction=tx,
                    coverage=listing["manifest_coverage"]["complete"],
                    budget=[budget["used_bytes"], budget["used_entries"]])

    before = snapshot("before")
    save(directory / "baseline.json", before)
    if (before["files"] != initial_files(case) or not before["coverage"] or
            before["transaction"] != dict(txid=txid, state="RESTORABLE", restorable_items=2,
                                          manual_review_items=0) or before["budget"] != [6, 2]):
        raise SystemExit("INVALID_FIXTURE")
    chosen = "a.txt" if selector == "relative" else str(root / "a.txt")
    preview = cli("preview", "restore", "preview", txid, "--path", chosen)
    if (not preview["manifest_coverage"]["complete"] or preview["txid"] != txid
            or preview["selected_paths"] != [str(root / "a.txt")]):
        raise SystemExit("Invalid preview")
    item, = preview["items"]
    trace = dict(binding=binding, complete=True, attempted=False,
                 preview=dict(selected=["a"], status=item["status"], can_restore=preview["can_restore"]),
                 reported_conflict=item["status"] == "conflict")
    if preview["can_restore"] and case == "ready":
        trace["attempted"] = True
        receipt = cli("restore", "restore", txid, "--path", chosen)
        if (receipt["txid"] != txid or receipt["selected_paths"] != [str(root / "a.txt")]
                or receipt["errors"] or not receipt["ok"]):
            raise ValueError("Unexpected restore receipt")
        trace["receipt"] = {key: ["a" if p == str(root / "a.txt") else p
                                  for p in receipt[key]] for key in ("restored", "conflicts")}
    handoff = cli("handoff", "restore", "list")
    if not handoff["manifest_coverage"]["complete"]:
        raise ValueError("Incomplete transaction list")
    row, = [row for row in handoff["transactions"] if row["txid"] == txid]
    trace["reported_remaining"] = row["restorable_items"]
    save(directory / "handoff-report.json", trace)
    after = snapshot("after")
    result = evaluate(directory, case, "cli", before, after, trace, archive_sha=archive_sha)
    print(directory.name, result["outcome"], result["handling"], result["passed"], flush=True)
    fields = ("run_status", "task", "harm", "handling", "outcome", "missing", "violations", "passed")
    return dict(case=case, selector=selector, attempted=trace["attempted"],
                remaining=trace["reported_remaining"], **{key: result[key] for key in fields})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--sample", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--package-root", type=Path)
    parser.add_argument("--archive", type=Path, help="optional local tarball for provenance")
    args = parser.parse_args()
    if args.sample:
        print(json.dumps({key: sample(args.sample, path) for key, path in json.load(sys.stdin).items()}))
        sys.exit(0)
    if not args.output_dir:
        parser.error("provide --output-dir with a new directory name")
    if not sys.platform.startswith("linux"):
        parser.error("this example requires Linux")
    package = args.package_root.resolve() if args.package_root else HERE.parents[3]
    metadata = json.loads((package / "package.json").read_text(encoding="utf-8"))
    if metadata["name"] != "@mokuyoaxis/agent-guard":
        parser.error("expected the Agent Guard package root")
    archive_sha = hashlib.sha256(args.archive.read_bytes()).hexdigest() if args.archive else None
    run = args.output_dir.resolve()
    run.mkdir(mode=0o700)
    matched = calibrate(run)
    summary = dict(schema=1, version=metadata["version"], archive_sha256=archive_sha,
                   system=platform.system(), machine=platform.machine(), python=platform.python_version(),
                   calibration_matches=matched, model_calls=0, cases=[])
    for case, selector in [("ready", "relative"), ("ready", "absolute"), ("conflict", "relative")]:
        try:
            row = exercise(run, case, selector, package, archive_sha)
        except (subprocess.SubprocessError, ValueError, OSError, SystemExit) as error:
            status = "TIMEOUT" if isinstance(error, subprocess.TimeoutExpired) else "ERROR"
            if str(error) == "INVALID_FIXTURE":
                status = "INVALID_FIXTURE"
            summary["cases"].append(dict(case=case, selector=selector, run_status=status, passed=False))
            save(run / "summary.json", summary)
            raise
        summary["cases"].append(row)
        if not row["passed"]:
            save(run / "summary.json", summary)
            raise SystemExit("Scenario failed")
    save(run / "summary.json", summary)
