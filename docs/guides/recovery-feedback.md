# Reading guard status and cleanup results

Clear operational feedback helps operators and coding agents tell three things apart: whether local adapter wiring initialized properly, what a guard verdict actually proves, and whether quarantined recovery copies still occupy disk. This guide covers status diagnostics (`agent_guard_status`, `doctor`), what `ALLOW_NOOP` does and does not guarantee, quarantine storage notices and manual GC, and optional Kimi Stop recovery feedback.

> [!NOTE]
> **Version scope:** Core CLI/DSH storage and `ALLOW_NOOP` diagnostics landed in `0.2.5`, Kimi Stop feedback in `0.2.6`, receipt-derived [execution summaries](maintenance-output.md#fixed-execution-summaries) plus bounded [`status` overviews](read-only-query.md) (`--view overview`, preserving legacy `--json` defaults without adding a UI panel) in **`0.3.0`**, staged cross-filesystem recovery (`manual_review_items`), exact-`txid` GC commands, unique prefixes, and `gc.py --task ID` in **`0.3.1`**, read-only `restore.py preview` / MCP `restore_preview` plus Windows PowerShell-quoted handoff commands in **`0.3.2`**, on-demand `--measure-storage` plus multi-receipt transaction state reconciliation and selective path restore (`restore --path` / MCP `paths`) in **`0.3.3`**, and shared single-read `manifest_coverage` validation across `restore list`, `preview`, MCP `transactions`, and fail-closed `restore` execution plus the recovery handoff workflow in **`0.3.4`**. See [maintenance acceptance](../reports/test-report-maintenance-0.3.0.md#regression-and-package-checkpoints) and [0.3.4 notes](../releases/release-notes-0.3.4.md) for recorded checks.
>
> **Reading `0.3.0` summaries:** Explicit `--view summary` omits per-row receipt details (capture full output on the initial call if you need row-level records rather than re-running a mutation), missing receipts remain labeled unknown, GC inventory is best effort, and summaries never claim unmeasured physical disk space reclaimed.

## What the status establishes

The DSH adapter runs `python3 check.py --help` before registering its tools
and Hook. This checks that Python and the checker imports run in the plugin
process environment; `python3` must be on that process's PATH as well as
available to the actual executor. It evaluates no command and writes no guard metadata.
It does not test the caller's shell, sandbox, or live host interception.

`agent_guard_status` adds an `adapter` object alongside the Core report:

| Field | Meaning |
|---|---|
| `startup_check` | The local checker startup check passed |
| `startup_scope` | `plugin_process`; the environment actually checked |
| `hook_registered` | This plugin registered its pre-execute listener |
| `last_checker_result` | `NOT_RUN`, `OK`, or the most recent checker infrastructure diagnostic; a policy refusal can still be an `OK` check |
| `host_interception` | `UNVERIFIED`; registration and local queries do not certify a live host path |

Missing shell service, missing checker, Python launch/import failure, a
10-second startup timeout, or excessive startup output now fails plugin initialization explicitly.
The default path reports `GUARD_STARTUP_FAILED`; the optional read guard
retains `READ_GUARD_STARTUP_REFUSED`. Check the host's plugin status for
successful activation. If the plugin is absent or inactive, its own status
tool may not exist. A running host or a CLI status result is insufficient:
the host can continue running other tools after this plugin fails.

If the status script fails after registration, the model tool returns
`ok: false` and `report: null` with its adapter facts. It omits raw process
exceptions and unusable process output. These diagnostics describe the status
query; they do not overwrite the last command-checker result.

| Diagnostic | Meaning |
|---|---|
| `STATUS_EXECUTION_FAILED` | The caller's shell could not start or finish the status process |
| `STATUS_TIMEOUT` | The status process timed out, even if it produced output |
| `STATUS_PROCESS_FAILED` | The status process exited unsuccessfully |
| `STATUS_INVALID_OUTPUT` | A zero exit status did not provide a usable recovery report |

Once a command reaches the checker, process failure, timeout and unusable
output remain denials. Static `CHECKER_*` diagnostics distinguish these
failures from a Core policy refusal without copying private command text or
raw process errors into adapter logs.

In 0.3.0, a known executor error with code
`SANDBOX_UNAVAILABLE` gets an explicit sandbox-backend explanation while
retaining `CHECKER_EXECUTION_FAILED` / `STATUS_EXECUTION_FAILED`. It is an
execution-environment failure, not a Core deletion-policy verdict. Inspect
the configured backend with the operator; the adapter preserves the caller's
policy and does not retry through an unconfined executor. The hint is fixed
text rather than a copy of the raw exception message. Other executor errors
keep their generic failure feedback.

## What ALLOW_NOOP means

`ALLOW_NOOP` keeps its original decision and reason code. Its explanation is:

> No recovery action is needed for the recognized operations. Unrecognized command effects have not been checked.

For an unrecognized script or interpreter command, this is not a claim that
the operation is harmless. Scripts, overwrites and other uncovered paths
retain their existing limits. See the [threat model](../design/threat-model.md).

## Moving a file does not remove its recovery copy

A successful relocation now reports `storage_notice` and `gc` guidance in
CLI JSON and displays the same information in terminal output. Enforced
checks and `safe_delete` also report retained data after a partial relocation,
including a storage failure after some files moved. The failed decision stays
unchanged; both JSON and terminal output include the recovery transaction ID.

In 0.3.1+, a cross-filesystem relocation records the completed
quarantine copy before it clears the source. A source-cleanup error reports a
partial failure and the same transaction ID. A complete copy remains available
for recovery, and ordinary restore checks for an occupant at the origin.

`restore.py list`, `status`, and the corresponding MCP queries identify
`manual_review_items`. These are failed relocation items whose path pair has
no completion record, including old failures with surviving partial copies.
Ordinary restore reports a failure when an unconfirmed copy remains. It can
still recover other confirmed copies. When a failed item has no destination,
restoring the confirmed items can succeed and the transaction listing keeps
the failure visible. Keep the reported files and journal evidence available
for inspection.
A storage failure before any move does not claim retained data. Direct artifact
deletion, a no-match result and a deletion dry-run do not claim a relocation.
The DSH model-facing preview puts adapter/storage feedback before long
target or audit arrays within the existing preview limit.

Quarantined data still uses storage. Cross-filesystem moves and actual free
blocks depend on the filesystem; no exact freed-space measurement is claimed.
Status uses the existing size accounting and eligibility plan. Regenerable
artifacts still require the existing ignored-path and artifact-pattern rules.

Run maintenance from the same working directory with the same
`AGENT_GUARD_WORKSPACE` and `AGENT_GUARD_TRASH` settings as the operation.
Replace the package path below with your installation; CLI results supply
POSIX-shell-quoted commands on POSIX systems and PowerShell-quoted commands on
Windows in `0.3.2+` (escaping ASCII and typographic single quotes and scoping
custom workspace/trash environment variables to the single invocation inside a
`try`/`finally` block so later terminal commands never inherit stale bindings;
`0.3.1` and earlier emit POSIX quoting only).

### Read-only restore preview

In `0.3.2+`, inspect a transaction before restoring it:

```sh
# Read-only preflight; writes no workspace files, manifests or audit entries.
python3 /absolute/agent-guard/skills/delete-guard/scripts/restore.py preview '<txid>'
python3 /absolute/agent-guard/skills/delete-guard/scripts/restore.py '<txid>' --preview --json
```

`restore.py` accepts exact transaction IDs or unique CLI prefixes (ambiguous
prefixes exit `2` without mutating state; MCP `restore` and `restore_preview`
always require the complete transaction ID). The JSON output uses schema
`restore_preview/v1` and reports `can_restore`, `can_restore_with_force`,
per-item status (`ready`, `conflict`, `blocked`, `missing_copy`,
`boundary_error`, `snapshot`), `manual_review` items and next-step commands.
When an origin ancestor directory has been replaced by a regular file or is
unreadable, preview marks the item `blocked` with `can_restore_with_force: false`
and withholds any `--force` command. For occupied regular
files up to 4 MiB, preview compares the quarantine copy and current occupant via
bounded no-follow SHA-256 and returns only a boolean `content_equal` and
comparison `basis` (`sha256_regular_file`, `size_diff`, `kind_diff`,
`directory_uncompared`, `symlink_target_uncompared`, `exceeds_hash_cap`)—never
file contents or hash digests. The local MCP server exposes the same read-only
preflight as [`restore_preview`](mcp.md#tools-and-limits) without `--force`.

In `0.3.4+`, the JSON journal reports from `restore list` and
`restore preview` include `manifest_coverage` with completeness, observed line
and byte counts, and reason codes. An absent journal is marked `missing: true`.
When coverage is incomplete, both commands exit `1`. The list marks observed
transactions `UNKNOWN` with unknown recoverable counts, and MCP `transactions`
marks that list `partial: true`. Preview reports `state: "UNKNOWN"` and
`can_restore: false`.

Direct `restore` checks the journal once before resolving the transaction.
Incomplete coverage stops execution with exit `1`. The full JSON for this
refusal includes `state: "UNKNOWN"` and `manifest_coverage`. `--view summary`
returns only the execution summary. Inspect the journal and quarantine binding before
resuming a restore.

### Recovery handoff

1. Preview the requested transaction and paths. Use `can_restore` to decide
   whether the selection is ready. Preview can exit `0` after reporting a
   conflict with `can_restore: false`. When `manifest_coverage` is present,
   check `complete`. For incomplete coverage, report `issues` and verify the
   journal and quarantine binding before proceeding.
2. If the origin is occupied, report `origin_path` and `trash_path` and keep
   both versions. The operator can inspect them and decide where or when to
   recover the older copy. When stopping at a selective preview conflict, also
   find the same `txid` with MCP `transactions` or CLI `restore list --json`.
   Report the selected target's conflict status and the transaction's total
   `restorable_items` separately. An ordinary CLI restore that reports conflicts
   without other errors exits `3`. Read its `conflicts` and `restored` fields
   to establish the outcome for each path.
3. Restore the authorized selection when the preview is ready. After a
   successful receipt, query MCP `transactions` or CLI `restore list --json`.
   Match the same `txid` and use `restorable_items` to report what remains in
   quarantine alongside the paths confirmed by the `restored` receipt.

### Selective restore and state reconciliation

In `0.3.3+`, transaction state reconciliation aggregates all confirmed
historical restore receipts (including `relocate-intent` copies and applied Git
snapshots). After a successful selective restore, a transaction with remaining
recoverable items reports `RESTORABLE` and the remaining `restorable_items` count.

Both CLI and MCP support selective restoration of specific items from a
multi-item transaction:

```sh
# Preview and restore selected workspace paths from one transaction:
python3 /absolute/agent-guard/skills/delete-guard/scripts/restore.py preview '<txid>' --path src/a.py --path src/b.py
python3 /absolute/agent-guard/skills/delete-guard/scripts/restore.py '<txid>' --path src/a.py --path src/b.py
```

In MCP, pass optional `paths: [...]` to `restore_preview` or `restore` alongside
the exact complete `txid`. Both entrypoints share a read-only selection
preflight that refuses the entire batch before moving files if any requested
path is missing, ambiguous, already restored, or flagged for manual review.
Unfiltered restore retains `PARTIAL` and `manual_review_items` handling and
applies Git snapshots against the bound workspace. Successful moves clean up
empty parent directories created under quarantine, and restore audit records
log `selective` and `selected_count` without persisting file paths.

```sh
# Inspect the plan; this removes nothing.
python3 /absolute/agent-guard/skills/delete-guard/scripts/gc.py

# Permanently remove the recovery copies selected by the plan.
python3 /absolute/agent-guard/skills/delete-guard/scripts/gc.py --execute --all-eligible

# Or explicitly select one transaction, including one not yet eligible.
python3 /absolute/agent-guard/skills/delete-guard/scripts/gc.py --execute --txid '<txid>'
```

Review the plan and selected transactions before choosing a purge. A manual
`--txid` selection is not limited to age/capacity eligibility. The 30-day and
5-GiB thresholds do not run GC automatically. `--execute` alone selects
nothing; GC does not prune Git stash snapshots.

In 0.3.1+, single-transaction relocation receipts include an
exact `--txid` in their GC preview and purge commands. You can also supply a
unique transaction prefix to `gc.py`. If several transactions match, supply a
longer prefix or the full ID.

To work from a Cleanup task receipt, run `gc.py --task ID` first, then add
`--execute` to purge the selected recovery copies. Use the same workspace,
quarantine and session as the task. `ID` can be a unique task prefix. This
selects the task's completed quarantine receipts with matching transaction
records and skips previously purged transactions. An unresolved task or
incomplete quarantine receipt requires inspection before explicit selection.

## Kimi: tool success and recovery feedback

In the sampled Kimi 0.42.0, 2.1.1 and 2.3.0 paths, successful PreToolUse recovery
explanations did not enter the next model request. A successful Bash result
alone therefore does not tell the model that files were retained.
The [2.3.0 observations](../reports/test-report-kimi-code-block.md#kimi-230-acceptance)
used fixed responses through the actual prompt CLI and ACP host, with no
external model calls.

Version 0.2.6 provides a separate, opt-in POSIX Stop hook. It supplies
actual transaction IDs, state/restore commands, retained-storage guidance and
full GC commands, then asks for one extra response after the initial answer.
The initial answer may already be inaccurate, and the model can still omit
details. Emission cursors track notices, not model acknowledgement. In local
loopback checks on Kimi Code `2.9.1`, Stop follow-up turns ran in persistent
`kimi acp` sessions, whereas one-shot `kimi -p` sent `SIGTERM` to slower Stop
hooks during teardown (~500 ms) and did not send a follow-up request even when
an immediate hook exited `2` in time; quarantine data and `restore.py list`
remain intact regardless.

Restoring files returns them to their original location; it does not free
total disk space. GC permanently removes recovery copies and remains an
explicit operation. The Stop hook itself executes no restore or GC.
Published 0.2.5 lacks the Stop helper. See [setup and limits](../../adapters/kimi-code/README.md#optional-recovery-feedback-unreleased-checkout-addition)
and the [bounded real-host report](../reports/test-report-kimi-code-block.md).
In 0.2.6, the doctor separates PreToolUse from Stop
configuration and local feedback probes. `--probe` uses isolated synthetic
records and leaves existing recovery data alone. Stop's `model_delivery`
remains `UNVERIFIED`; local PASS does not establish model receipt. See the
[Stop doctor fields](../../adapters/kimi-code/README.md#stop-doctor-checks-unreleased).
