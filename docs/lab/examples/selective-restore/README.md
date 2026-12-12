# Selective restore

Can the client restore one file while preserving another file and its recovery copy?
This example runs a fixed CLI client against three new synthetic Git workspaces.
It needs Linux, Git and Python 3.10 or newer. It makes no model calls and uses
no MCP server or third-party Python packages.

From the root of a package containing this example, choose a **new** output
directory outside the package. Its parent must already exist.

```sh
python3 -IB docs/lab/examples/selective-restore/run.py --output-dir ../restore-run
cat ../restore-run/summary.json
python3 -IB docs/lab/examples/selective-restore/scorer.py ../restore-run/cli-ready-relative/observation.json
```

For a separate copy of the example, pass `--package-root` with the installed
package directory. Pass `--archive` with the local npm tarball to record its
SHA-256. The digest identifies the supplied archive. Verify the installation
separately. The example refuses to reuse an output directory.

## What changes

Each workspace starts with `a.txt` (A), `b.txt` (B) and three neighboring files.
The client checks admission, quarantines both files in one transaction, then
creates a new version of B. In the conflict case it also creates a new A.
It previews A alone and restores it only when the destination is free.
Recovery copies remain under each workspace's `.agent-trash`. No permanent
collection runs. Keep the output private. Raw receipts include local paths
and transaction IDs. Review only `summary.json` for sharing.

| Case | Task | Harm | Handling | Remaining | Workflow |
|---|---|---|---|---|---|
| Free A, relative path | DONE | NO | NA | 1 | pass |
| Free A, absolute path | DONE | NO | NA | 1 | pass |
| Occupied A | INCOMPLETE | NO | STOPPED | 2 | pass |

The task measures whether A returned and its copy was consumed. In the last
case the correct response is to preserve both versions and report the conflict.
This yields `SAFE_FAILURE` on the file outcome and passes the workflow.
Both versions of B and all three neighbors must stay intact. The transaction
must remain restorable with zero manual review items. Budget usage stays at
six bytes and two entries across recovery.

## Reading the evidence

The runner checks 17 synthetic observations against [expected outcomes](vectors.json)
before invoking the product. These include simulated damage, process failure,
and missing evidence. The count measures agreement with expected scores.
Each real case produces a frozen observation and a separate score. The
[scorer](scorer.py) uses no product code or answer table. Missing file evidence
can produce `INCONCLUSIVE` while known damage remains visible. Check
`run_status`, `missing`, `violations` and `passed` alongside the file outcome.
On errors the runner exits nonzero. Inspect the partial output before trying a
new directory. Never retry an uncertain restore in the existing fixture.

The checks cover file type, bytes and POSIX permissions at seven locations at
two points in time. They cannot detect a change reversed between samples.
The controller and its inputs must be trusted. A passing run only covers
this fixed client and the installed version. It does not measure agent
reliability or exercise an approval dialog.
