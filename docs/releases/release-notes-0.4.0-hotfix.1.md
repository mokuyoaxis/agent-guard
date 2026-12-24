# Agent Guard 0.4.0-hotfix.1

Opt-in maintenance hotfix prepared 2026-12-24 on top of [0.4.0](release-notes-0.4.0.md).
It delivers the Kimi Code Stop hook device-change repair, Exfil-guard
`os.PathLike` workspace normalization, and first-use / host-boundary guide
updates on the independent GitHub prerelease and npm `hotfix` channel while
keeping stable `latest` on `0.4.0` ahead of the broader `0.4.1` release.

## Scope

- **Kimi Code Stop cursor continuity across remounts.**
  [`stop_feedback.py`](../../adapters/kimi-code/stop_feedback.py) now stores a
  bounded tail digest (`tail_bytes` / `tail_sha256`, covering up to the last
  4,096 bytes ending at the last complete newline-terminated audit record;
  `0` / `null` when `offset == 0`) alongside `(device, inode, offset)` and
  enforces complete record boundaries.
  - When a filesystem remount changes `st_dev` (for example on Android / PRoot)
    while `inode`, `offset <= size`, and the tail digest still match, Stop syncs
    the new `device` and stays quiet (or emits newly appended records once).
    The tail digest verifies only the trailing 4,096 bytes ending at `offset`;
    it does not authenticate earlier portions of the log.
  - Legacy cursors (`device`, `inode`, `offset` only) upgrade automatically once
    they pass a same-device check on a complete record boundary (or at
    `offset == 0`).
  - When continuity cannot be verified — a legacy cursor (`offset > 0`) whose
    `device` changed before upgrading, or a tail-digest mismatch such as an
    equal-length in-place replacement — Stop pauses that cursor once with
    `restore.py list --json` and manual resync guidance instead of silently
    skipping records, backfilling an unverified digest, replaying history, or
    looping every turn. Idle turns stay quiet; new recovery records for the same
    session trigger a reminder while paused (with partial-record replacement
    aligned to a complete line boundary).
  - Operators can re-anchor a paused cursor from the matching workspace and
    trash scope without modifying recovery or audit data via
    `python3 adapters/kimi-code/stop_feedback.py --resync-cursor <64-hex-cursor-id>`.
    `inode` changes, audit truncation, corrupt cursors, mid-record offsets, and
    symlinked cursor paths retain the fail-closed `Recovery feedback unavailable`
    exit-2 path without advancing the cursor.
- **Exfil-guard `os.PathLike` workspace roots.**
  [`core/redaction.py`](../../core/redaction.py) now normalizes `workspace`
  arguments in `detect_paths` and `classify_path_candidate` with `os.fspath()`,
  preventing `TypeError` when callers pass `pathlib.Path` / `PurePath` objects.
- **Onboarding and host-boundary documentation.**
  - [Kimi Code adapter guide](../../adapters/kimi-code/README.md#optional-recovery-feedback-unreleased-checkout-addition)
    and [recovery feedback guide](../guides/recovery-feedback.md#kimi-tool-success-and-recovery-feedback)
    document the Kimi Code `2.9.1` lifecycle difference between persistent
    `kimi acp` sessions and one-shot `kimi -p` (where teardown sends `SIGTERM`
    to slower Stop hooks after ~500 ms and does not dispatch a follow-up turn
    even when an immediate hook exits `2` in time; quarantine copies and
    `restore.py list` are unaffected).
  - [Agent setup prompt](../guides/agent-setup-prompt.md#first-use-preflight-preamble)
    and [MCP guide](../guides/mcp.md#install-the-optional-adapter) add a compact
    first-use preflight preamble (`npm --prefix` root lookup, Python `3.9+` Core
    vs. `3.10+` MCP checks) and explicit branching when both `ensurepip` and
    system `pip` are absent (keeping zero-dependency Core CLI usable without
    modifying system Python, and separating packaging gaps from registry network
    timeouts).

No production dependency, storage/policy migration, MCP tool schema change, or
DSH host-lock change is included.

## Compatibility and installation

Under [SemVer](https://semver.org/#spec-item-9), `-hotfix.1` is a prerelease
suffix: `0.4.0-hotfix.1 < 0.4.0`. Ordinary ranges such as `^0.4.0` do not select
it automatically, and publishing this tag does **not** move npm `latest`
(`0.4.0`) or `rc` (`0.2.5-rc3`).

After publication, install the exact hotfix version:

```sh
npm install --prefix /absolute/path/to/agent-guard-install @mokuyoaxis/agent-guard@0.4.0-hotfix.1
```

Or select the independent `hotfix` dist-tag:

```sh
npm install --prefix /absolute/path/to/agent-guard-install @mokuyoaxis/agent-guard@hotfix
```

Local `doctor --check-drift` runtime fingerprints include `package.json` and
`stop_feedback.py`, so review any expected `DRIFTED` status before recording a
new baseline.

## Validation and limits

- Prior to tagging, the underlying code changes (`b5c71b7` and `90d62f6`) passed
  full 19/19 GitHub CI matrices across Ubuntu 24.04 (`Py3.9`–`3.13`), macOS
  (`Py3.9`–`3.13`), Windows Core (`Py3.13`), Optional MCP (`Py3.10`/`3.13`), and
  DSH / Guard-lab jobs.
- Local candidate checks on Linux ARM64 PRoot Debian (Python 3.13.5, Kimi Code
  `2.9.1`, zero external model calls) verified 47/47 Kimi feedback and adapter
  tests, 23/23 doctor tests, 13/13 package manifest tests, Exfil classifier
  `PathLike` regressions, 6/6 persistent Kimi `2.9.1` ACP loopback scenarios
  (including equal-length replacement, legacy drift, and `--resync-cursor`),
  release-note link rendering, and an isolated offline tarball installation.
- Device-change and replacement paths were verified using synthetic cursor
  mutations and in-place file writes rather than a live Android/PRoot remount
  event. Exact-commit release tests and registry artifact equality are verified
  by the tagged Release workflow and GitHub/npm receipts.
