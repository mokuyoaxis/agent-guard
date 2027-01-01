"""0.4.1 controller for a separately maintained deployment. No publishing CLI."""
import argparse
import json
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import release_review as review
import verify_release as remote

REPOSITORY = "mokuyoaxis/agent-guard"
FILENAME = f"mokuyoaxis-agent-guard-{review.VERSION}.tgz"
# Installed beside the trusted tools, never selected by the candidate.
CONTROL = Path(__file__).resolve().parent / "control"


def prepare(bundle, commit):
    if (bundle / "commit.txt").read_text().strip() != commit:
        raise ValueError("candidate provenance does not match the selected commit")
    expected = remote.expected_release(
        bundle / FILENAME, bundle / "notes.md", REPOSITORY, review.VERSION, commit
    )
    if not expected["notes"]:
        raise ValueError("missing release notes")
    bases = {v: (CONTROL / f"{v}.tgz").read_bytes() for v in review.BASELINES}
    supplement = json.loads((CONTROL / "supplement.json").read_bytes())
    report = review.review(expected["payload"], commit, bases, supplement)
    report.update(schema=2, repository=REPOSITORY, filename=FILENAME,
                  notes_sha256=review.sha(expected["notes"].encode()))
    return expected, report


def execute(bundle, commit, directory, sources, write):
    """The trusted host supplies a single-operation writer, never a bundle path."""
    expected, report = prepare(bundle, commit)
    approvals = review.verify(report, CONTROL / "decisions", CONTROL / "allowed_signers")
    digest = review.sha(review.encode(report))
    sources.deadline = time.monotonic() + 300
    previous = None
    for step in range(5):
        evidence = directory / f"step-{step}"
        evidence.mkdir()
        missing = remote.pending_actions(expected, sources, evidence, predecessor="0.4.0")
        if previous and (previous[0] in missing or not set(missing) < set(previous)):
            raise ValueError("remote state did not advance; stop and inspect evidence")
        action = missing[0] if missing else "done"
        (evidence / "action.json").write_bytes(review.encode({
            "action": action, "review_sha256": digest, "approvals": approvals,
        }))
        if action == "done" or write is None:
            return action
        # Only bytes already covered by the signed report cross this boundary.
        write(action, expected["commit"], expected["notes"], expected["payload"])
        previous = missing
    raise RuntimeError("release did not converge")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("report", "check"))
    parser.add_argument("--bundle", required=True, type=Path)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        args.output.mkdir(mode=0o700)
        kind = subprocess.check_output(["git", "--no-replace-objects", "cat-file", "-t", "--", args.commit])
        if kind != b"commit\n":
            raise ValueError("expected a commit")
        if args.action == "report":
            _, report = prepare(args.bundle, args.commit)
            (args.output / "review.json").write_bytes(review.encode(report))
        else:
            action = execute(args.bundle, args.commit, args.output, remote.Sources(REPOSITORY), None)
            print(json.dumps({"read_only": True, "next": action}))
    except remote.Observation as exc:
        print(json.dumps({"status": exc.status, "code": exc.code}), file=sys.stderr)
        return 1
    except (ValueError, TypeError, OSError, subprocess.CalledProcessError, tarfile.TarError) as exc:
        print(f"Controller blocked ({type(exc).__name__})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
