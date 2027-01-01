# DSH compatibility

The default deletion adapter admits five exact DSH versions in Agent Guard `0.4.0`.

- `0.1.5-rc.1`
- `0.2.0-rc.2`
- `0.2.1-alpha.4` (Agent Guard `0.2.6` and later)
- `0.2.2-rc.5` (Agent Guard `0.3.8` and later)
- `0.3.0-alpha.1` (Agent Guard `0.3.8` and later)

Agent Guard `0.3.7` admitted the first three versions.
For the last two (`0.2.2-rc.5` declares Node `>=24.9.0`; `0.3.0-alpha.1`
declares `^24.22.3 || >=26.13.1`), use Node `24.22.3` to match Ubuntu CI.
Check the CLI version in the profile you use. Adjacent prereleases and stable
releases need their own verification.

> [!NOTE]
> Native plugin compatibility is separate from explicit MCP maintenance tasks recorded in the [0.3.0 acceptance report](../reports/test-report-maintenance-0.3.0.md). Those MCP runs verify explicit tool calls (including DSH `0.2.0-rc.2` headless startup after repairing the session root with external storage) and do not recertify native plugin coverage. When using application-managed session trees, configure [fixed external MCP storage](../guides/mcp.md#select-a-fixed-quarantine-directory-030-development) (changing storage does not migrate existing buckets).

## Separate feature boundaries

| Feature | Admitted hosts | Additional conditions |
|---|---|---|
| Default deletion interception, recovery tools and prompt guidance | The five exact versions above | Python 3.9+, Git, successful plugin activation and a working host executor |
| [Controlled foreground Bash results](../guides/controlled-dsh.md) | `0.3.0-alpha.1` | Agent Guard 0.4.0, Ubuntu 24.04 x86_64, Node 24.22.3, locked host and separate launcher |
| Optional native text-read redaction | `0.1.5-rc.1`, `0.2.0-rc.2` | Node 22, reviewed SDK file hashes, tool/provider shape and explicit opt-in |
| Lab native capture and paired review | `0.1.5-rc.1`, `0.2.0-rc.2` | Separate native-format/config contracts and operator review |

## Declarations and loading

[`adapters/dsh/compatibility.json`](../../adapters/dsh/compatibility.json)
records the default adapter's exact tested versions and scope. Manifest tests
require its list to match all three declarations in `package.json`:

- Top-level `engines.dsh`, used preferentially by alpha.4's loader.
- Optional `peerDependencies["@deepseek-ai/dsh"]`, used by the older rc.2
  compatibility checker. npm does not install this optional peer for the user.
- Nested `dsh.engines.dsh`, retained as bundle metadata.

The nested field alone did not enforce host-version admission. The
loader checks in `tests/verify_dsh_versions.mjs` exercise the engines
and peer paths with all five versions and unlisted controls. Older loaders without that
helper still require the user to check this list and successful activation.
No adapter fallback bypasses a host compatibility rejection.

Resolve SDK packages from the selected DSH package's module context: SDKs may
be hoisted, and their versions can differ from the CLI root. The reviewed
legacy installation pairs root `0.1.5-rc.1` with key SDK `0.1.5-rc.2` artifacts.

## Native read checks

The [read guard](../../adapters/dsh/lib/read_result_guard.js) checks both the
SDK versions and the entry files. For CLI `0.1.5-rc.1` with SDK `0.1.5-rc.2`,
it accepts the historical `dsh-tool-fs` entry and the npm build. The
[earlier drift report](../reports/test-report-release-readiness-0.2.3.md)
describes the original check. The npm build was tested separately with
Node 22, the native local filesystem and synthetic model responses.

The probe is available in the source checkout under `tests/probes/`.
Run it from the repository root with `DSH_PACKAGE_ROOT` pointing to the CLI
package containing its SDK modules.

```bash
node tests/probes/dsh_read_redaction.mjs "$DSH_PACKAGE_ROOT"
node tests/probes/dsh_read_redaction.mjs "$DSH_PACKAGE_ROOT" large-window
```

The npm default window stops at 50 KiB. The guard withholds the partial
read with `READ_RESULT_INCOMPLETE`. The second command increases the window
only in the test process so the same fixture reaches the worker's 1 MiB
input limit and returns `READ_RESULT_SIZE`. Both checks require the next
request and stored session to omit the synthetic secrets.

## Evidence and limits

On Ubuntu 24.04 with Node 24.22.3, [0.2.2-rc.5](https://github.com/mokuyoaxis/agent-guard/actions/runs/48941244341/job/150526479467)
and [0.3.0-alpha.1](https://github.com/mokuyoaxis/agent-guard/actions/runs/48941244341/job/150526479113)
passed native checks directly on the unmodified packed development archive (after
earlier candidate-patched verification).
The probe in `tests/dsh_candidate.mjs` ran under `workspace-write` with
scripted model output and approval responses. Root and child sessions each
allowed a benign command, blocked a force-push pattern and honored rejection.
The root also exercised a one-time grant. Separate native tool calls checked
status, quarantine contents and byte-for-byte restoration. On PRoot the
executor reported `SANDBOX_UNAVAILABLE` before Core could decide.

The [alpha.4 report](../reports/test-report-dsh-alpha4.md) records real CLI
Profile/Boot, native Bash, recovery and scripted root/child-agent checks.
The same source was checked on both previously admitted versions. These runs
made no external model requests and used isolated homes/profiles/workspaces.

The existing shell bridge already selects `execute().result()` when available
and retains the legacy `run()` path. Verdicts, compensation, rm wildcard
refusal and recovery formats are unchanged. A checker failure after the hook
registers denies the matched call. Missing/failed plugin initialization still
does not stop the host's other tools.

The earlier alpha.4 policy-forwarding checks used `danger-full-access`. Unit coverage also
checks distinct root/child policies. This does not certify OS sandbox
confinement. Interactive approval UI, arbitrary PTC calls, concurrent agents,
other tools, GUI activation and real-model behavior require separate evidence.
`agent_guard_status` continues to distinguish local registration from live
interception and does not promote itself to a host certificate.
