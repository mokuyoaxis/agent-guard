# Independent review for 0.4.1

## Source repository

The exact `0.4.1` tag selects a read-only build job. It runs the SDK gate and
tests, packs once and uploads a candidate artifact for that run and attempt.
It cannot publish through this job. Other versions retain their existing
release path. Manual dispatch on this exact tag skips the credential check.

This routing alone cannot isolate a publisher. Before enabling production,
protect tags, workflow changes and the independent executor. Restrict legacy
token access and write permissions outside this repository so a modified
workflow cannot publish 0.4.1. If a shared publishing token remains available
to arbitrary candidate code, keep the release on hold.

## Independent executor

The operator maintains an inspected, pinned copy of release_controller.py,
release_review.py, release_channel.py and verify_release.py in a separate
installation. Never load scripts, dependencies or Git configuration from the
candidate. Run in a clean environment against a trusted Git object store with
the selected commit and both baseline commits. Do not check out or execute
candidate code here. The directory beside the installed scripts named
`control/` contains the following operator-managed inputs, outside the bundle.

- `0.4.0.tgz` and `0.4.0-hotfix.1.tgz` matching the pinned baseline hashes
- `supplement.json` from an independent inspection, using the format below
- `allowed_signers` with separate namespace restrictions
- `decisions/` with detached human decisions and signatures

Verify the successful source run, repository, workflow revision, tag commit
and artifact identity through the trusted control plane. Select one run and
attempt. Retain its exact archive, rendered notes and commit record in
read-only storage for all retries. Check SHA256SUMS as a transfer check only.
Use the independently selected commit for both commands.

```bash
python3 -E -s -B "$TOOLS/release_controller.py" report --bundle "$BUNDLE" --commit "$COMMIT" --output "$REPORT"
python3 -E -s -B "$TOOLS/release_controller.py" check --bundle "$BUNDLE" --commit "$COMMIT" --output "$CHECK"
```

Use fresh private output directories for each invocation. Inspect the rendered
notes and the source diff before signing the exact schema 2 review.json from
the first command. The report binds the repository, commit, version, channel,
archive name and digest, normalized notes digest, baselines and supplement.
The second command recomputes the report and checks both signature scopes
when sensitive changes are present. It only reads remote state. The CLI has
no publishing mode. A saved plan grants no permission.

## Retry contract

Serialize all attempts for this package and version at the executor. Its
GitHub reader must see drafts. Use a protected broker for that read if the
required identity can also publish. A successful full release listing and
registry metadata for the expected previous stable version establish absence.
Failed queries, wrong tags, drafts, conflicting notes, assets or npm bytes
stop the operation. An existing npm version must match the expected channel.

The executor calls `execute` with a new evidence directory and a trusted
single-operation writer. Supply that writer with scoped authority only after
approval. It receives the action, commit, normalized notes and approved bytes.
Create the stable release for the verified tag, upload the named archive,
upload its SHA-256 file or publish the exact bytes to npm latest. Never replace
an existing asset, move a tag, execute package scripts or rebuild. Recheck both
services after every operation. If readback does not advance, stop and preserve
the evidence. Resume with the same approvals and bytes after investigating.
No cross-service transaction or rollback is implied. An unchanged complete
release produces zero writes. Retain the final independent verification.

Only a simulated writer is provided here. Deployment, independent privileges
and actual human signatures require separate operator setup.

## Offline schema 1 rehearsal

These decisions cannot approve a schema 2 report. Run from a local checkout
with the two pinned source commits available. Use the same tarball throughout,
after packing and before any release creation, upload or npm publication.

```bash
inputs=(--candidate "$TARBALL" --source "$(git rev-parse HEAD)"
        --stable "$STABLE_TGZ" --hotfix "$HOTFIX_TGZ" --supplement "$CHANGES_JSON")
python3 .github/scripts/release_review.py review "${inputs[@]}" >review.json
python3 .github/scripts/release_review.py verify "${inputs[@]}" \
  --approvals "$DECISIONS" --signers "$ALLOWED_SIGNERS"
```

Inspect both package inventories and source changes in the report. Read the
actual source diffs with `git diff <comparison commit> <source object>`.
Supply an independent JSON array of untracked changes for hooks, guard
configuration and secret paths. Each entry has a path relative to the root,
before and after. Each side is null for absence or contains a four-digit
octal mode string and lowercase sha256. An empty array adds no coverage.
Keep paths and digests private.

Source inventory reads Git blobs and their executable bits directly, including
export-ignored files. Verification blocks packaged files with a missing source,
different bytes or a different mode. It also blocks omissions of previously
shipped files still in source. Review new source files for intended inclusion
separately. Changes to packaging controls and CI configuration require the
sensitive decision alongside changes to guard code, hooks and secret paths.

The verifier recomputes the report. It expects release.json and, when
sensitive paths changed, sensitive.json, each with a detached OpenSSH
signature in the adjacent .json.sig file. Use sorted, compact ASCII JSON
with a final LF, as emitted by the script's encode function.

```json
{"decision":"approve","review_sha256":"<sha256 of review.json>","reviewer":"fixture-release","scope":"release","time_utc":"2026-01-01T00:00:00Z"}
```

Use the matching scope and signature namespace for each decision
(`agent-guard-release` or `agent-guard-sensitive`). Restrict allowed_signers
principals by namespace. Use disposable test keys only. OFFLINE_VERIFIED
is a simulation result. Real enforcement requires independently controlled
verification code, trust roots, human decisions and immutable artifact handoff.
The caller selects the trust file. Anyone who controls that input can select
their own signers. Separate scopes require separate signed decisions and do
not enforce two different people. A timestamp is a signed reviewer assertion.
