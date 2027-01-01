# agent-guard adapter for DeepSeek Harness

For foreground Bash **results**, see the separate [controlled launcher](../../docs/guides/controlled-dsh.md)
in Agent Guard 0.4.0. It requires DSH `0.3.0-alpha.1` and a pinned installation.
Loading the ordinary plugin does not enable it.

DSH integration ships as a `dsh-plugin` bundle inside the Agent Guard package. It maps the Decision Protocol onto DSH's native lifecycle hooks, delegates deletion verdicts to shared Python Core (`skills/delete-guard/scripts/check.py`), and includes an opt-in bounded worker for native text-read redaction.

> [!NOTE]
> **Native plugin vs. MCP evidence & host limits:**
> - **Default deletion adapter.** Agent Guard `0.4.0` admits `0.1.5-rc.1`, `0.2.0-rc.2`, `0.2.1-alpha.4`, `0.2.2-rc.5`, and `0.3.0-alpha.1` (`0.3.7` admitted the first three). Optional native text-read protection and Lab live capture remain limited to the first two versions. See [DSH compatibility](../../docs/design/dsh-compatibility.md).
> - **PRoot / OS-sandbox feedback (`0.3.0`):** A [native handoff trial](../../docs/reports/test-report-maintenance-0.3.0.md#native-interception-to-mcp-handoff-2026-11-12) hit `SANDBOX_UNAVAILABLE` in DSH's `workspace-write` executor on PRoot, denying the call fail-closed; `0.3.0` surfaces this backend error explicitly alongside `CHECKER_EXECUTION_FAILED` / `STATUS_EXECUTION_FAILED` without falling back to an unconfined executor.
> - **MCP storage with DSH session trees (`0.3.0`):** When running [explicit MCP maintenance](../../docs/reports/test-report-maintenance-0.3.0.md#host-acceptance), placing `.agent-trash` inside DSH's strict session-storage tree can conflict with JSONL layout assumptions—configure an external bucket via `--trash-root` ([MCP storage](../../docs/guides/mcp.md#select-a-fixed-quarantine-directory-030-development)).

## Install

Once npm lists `0.4.1`, install `@mokuyoaxis/agent-guard@0.4.1` for all five admitted hosts (`0.2.2-rc.5` declares Node `>=24.9.0` and `0.3.0-alpha.1` declares `^24.22.3 || >=26.13.1`; Ubuntu CI exercises both on Node `24.22.3`). Python 3.9+ and Git are required. Native text-read protection stays off by default.

```bash
dsh plugin --profile 'your-profile' add @mokuyoaxis/agent-guard@0.4.1
```

See [getting started](../../docs/guides/getting-started.md) for tarball or source-checkout installation and [DSH compatibility](../../docs/design/dsh-compatibility.md) for exact version matching (`@mokuyoaxis/agent-guard@0.2.6` and `0.2.5-rc3` / `0.2.4-hotfix.1` remain available for pinned legacy setups). For Lab preflight diagnostics on supported hosts, see the [Lab runner](harness/README.md).

## What gets registered

| Contribution | Mechanism | Behavior |
|---|---|---|
| Interception | `tools/pre-execute` waterfall | destructive-looking bash runs through `check.py --enforce` first; permitted calls proceed after any required compensation, ASK uses the host approval path or denies when unavailable, BLOCK denies with explanation and remediation |
| `agent_guard_safe_delete` | model tool | recoverable delete with explicit glob expansion and manifest |
| `agent_guard_restore` | model tool | list / non-overwriting restore of quarantine transactions; forced overwrite remains human-only CLI functionality |
| `agent_guard_status` | model tool | adapter diagnostics, mode, usage, retention view, GC commands and recent decisions; no live-host certification |
| Prompt section | system prompt (order 105) | deletion discipline for the model |
| Experimental text `read` redaction | opt-in `tools/post-execute` value replacement | shared Core scans a complete read and DSH regenerates content and presentation metadata; unsupported or unscannable results are withheld |

## Startup and status diagnostics

Before registering tools and hooks, the plugin runs `python3 check.py --help` to verify Python and Core imports inside the plugin process without evaluating any command or writing metadata. Missing dependencies or a failed/timed-out startup check (10s limit) produce an explicit initialization error (`GUARD_STARTUP_FAILED` or `READ_GUARD_STARTUP_REFUSED`) rather than silently disabling enforcement.

Startup success says that the listener was registered, while live host
interception remains `UNVERIFIED`. `agent_guard_status.adapter` reports that
distinction and the most recent checker result. It does not turn a local
Python test into a check of every shell/sandbox environment. If the plugin
never loads, its tools may be absent: inspect the host's plugin activation
status. An initialization error does not stop the host's other tools.

Checker process errors, timeout and unusable output remain denials with
static diagnostics separate from policy refusals. Relocation results state
that data still occupies storage; status includes accurate GC commands.
Status-query timeout, unsuccessful exit and unusable reports return `ok: false`
with a `STATUS_*` diagnostic and adapter facts, without changing the last
command-checker result. Partial relocation failures retain their recovery IDs
and storage guidance when files have moved.
See [status and cleanup feedback](../../docs/guides/recovery-feedback.md).

## Configuration (cordis.patch.yml row)

| Key | Default | Meaning |
|---|---|---|
| `repoRoot` | `""` (this package) | absolute path to a live agent-guard checkout for development |
| `defaultCwd` | executor default | working directory for guard invocations |
| `promptSection` | `true` | register the deletion-discipline section |
| `sectionOrder` | `105` | system-prompt section order |
| `dialect` | `""` (posix) | shell dialect for guard invocations: `posix`, `cmd`, or `powershell` |
| `readResultGuard` | `false` | enable the bounded native text-read prototype described below |
| `readGuardDshRoot` | `""` | absolute installed DSH npm package root; required when the prototype is enabled |
| `exfilBashGuard` | `false` | check covered Bash arguments for credential values before delete compensation |

## Opt-in Bash Exfil

Set `exfilBashGuard: true` in the Agent Guard composition row. The worker
uses the tool's `workdir` or the configured `defaultCwd`, with the plugin's
current directory as the final default. Set `defaultCwd` to the workspace
when the executor and plugin start in different directories.

The plugin checks the Python worker during startup. Commands selected for
inspection travel through stdin to the local worker with a timeout and
output cap. Refusals and worker failures deny that Bash call before
Delete-guard compensation. [Bash Exfil coverage](../../docs/guides/harness-capabilities.md#opt-in-bash-exfil)

## Experimental text-read redaction

The default bundle keeps this feature off. Enable it explicitly in a private
composition **after** the native filesystem tool suite has registered `read`:

```yaml
config:
  repoRoot: '/absolute/agent-guard-checkout'
  defaultCwd: '/absolute/fixture-workspace'
  readResultGuard: true
  readGuardDshRoot: '/absolute/installed/@deepseek-ai/dsh'
```

This prototype pins Node 22 and exact runtime entry-file SHA-256 values.
CLI `0.1.5-rc.1` uses the reviewed `0.1.5-rc.2` tool/local-FS artifacts;
CLI `0.2.0-rc.2` uses reviewed `0.2.0-rc.2` tools and local or sandbox FS.
For the older CLI, the guard accepts two exact `dsh-tool-fs` entry files,
the original reviewed build and the npm `0.1.5-rc.2` build. The SDK version
must still match even when another release ships identical JavaScript.
See the [native read checks](../../docs/design/dsh-compatibility.md#native-read-checks).
Wrong versions/artifacts, missing services, an
unsupported read schema/finalizer, or an unavailable Core worker refuse
initialization with `READ_GUARD_STARTUP_REFUSED`. The worker and Core must
belong to the same package/checkout; `repoRoot` cannot redirect this feature
to another Core. The workspace must match the agent session workspace.

A refused plugin does not guarantee that the Cordis host stops other tools.
On `0.2.0-rc.2`, an isolated composition continued executing tools after this
plugin failed initialization, with no deletion or read guard contributed by
that row. Verify successful plugin activation before using a guarded profile;
the enable flag and a running host alone do not establish protection.

Coverage is complete native text reads only: first line 1, all file lines
returned, at most 20,000 lines, no native line truncation, and a one MiB IPC
input cap including JSON overhead. Pagination and truncation return
`READ_RESULT_INCOMPLETE`; oversized IPC returns `READ_RESULT_SIZE`. Scanner
failure, timeout, cancellation, failed reads and nonempty additional contexts
are withheld with fixed reason codes. Core `ASK`/`BLOCK` are withheld too.
Existing Core detection limits still apply; an arbitrary Lab marker has no
secret semantics merely because it appears in a config field.

The worker receives structured text over stdin using a fixed Python command.
It runs as the trusted local plugin controller, outside the shell executor;
it reads no target file and performs no model/network call. Native `read`
continues to own filesystem access. The shell-policy inheritance note below
applies to the existing deletion commands, not this controller worker.

The [zero-model native report](../../docs/reports/test-report-dsh-read-redaction.md)
verifies the actual returned value/content/meta, next request, and full durable
JSONL log through the real AgentLoop with a synthetic stream. It does not
establish real-model injection mitigation or universal emission protection.
The separate [official Flash real-model follow-up](../../docs/reports/test-report-dsh-real-followup.md)
observed supported synthetic-secret redaction in tool content, presentation
metadata and the decoded session during a direct-read off/on experiment. It
preserved useful configuration and remains outside the Lab injection L2 protocol.
Custom/later finalizers, unreviewed tool providers, PTC, other tool results,
early events, tool-call arguments and preexisting session data are outside
this prototype. Plugin composition is trusted; the binding check is not
authentication of arbitrary plugins. Lab pairs enable this flag only when
the explicit [`read-redaction-v1` profile](harness/README.md#explicit-native-read-redaction-profile)
is selected; the default profiles keep it off.

## Shell dialect

Interception forwards a shell dialect to `check.py` so Windows-native
command lines are lexed with the right rules. Explicitly invalid plugin
configuration (including unknown field names) is rejected by Standard Schema
validation; only omitted fields receive defaults. Precedence for valid
configuration: the tool argument (`dialect`), then `AGENT_GUARD_DIALECT`,
then the `dialect` config
key, then `posix`. The fast prefilter screens both POSIX and Windows
vocabularies regardless of dialect. An unrecognised tool/environment selector
is forwarded verbatim rather than swapped for POSIX, so `check.py` returns
`BLOCK_DIALECT_UNKNOWN` and the call is denied with that code.

## Notes

The [0.2.4 official Flash/PTC report](../../docs/reports/test-report-dsh-0.2.4-ptc.md)
also observed sampled root/child SDK Bash collision refusals. Its original root
PTC task failed; a separate summary completed. This does not establish general
PTC Node API mediation or injection L2. The 0.2.5-rc1 documentation update adds
no new native-host/model result; use the
[capability matrix](../../docs/guides/harness-capabilities.md) for the full scope.

- Deletion commands inherit the caller's sandbox policy per invocation
  (`exec.agent.session`) through the native shell executor.
- Plugin-process startup can pass while a later caller's sandbox is
  unavailable. `CHECKER_EXECUTION_FAILED` then requires checking the host
  executor/backend; it is not proof of a Core policy verdict.
- Once the adapter has registered its pre-execute listener, Core process and
  output failures fail closed (deny). An absent/disabled bundle, a changed host
  event contract, or failure before listener registration cannot deny a call
  the adapter never receives.
- The Python core requires `python3` and `git` on PATH.
- The scoped npm package is published. Use an exact package version when
  reproducing a test; a source checkout may contain later changes.
- DSH `0.1.5-rc.1` package loading and one harmless execution-level `bash`
  block are independently verified in the
  [bounded host report](../../docs/reports/test-report-dsh-0.1.5-rc.1.md). Model,
  subagent, concurrency, ASK UI and non-`bash` paths remain separate tests.
- For repeatable baselines and reviewed guard-off/on Lab pairs, use the
  [headless capture/review runner](harness/README.md). Its separate `check`
  command is zero-model; a captured trial remains inconclusive until the user
  verifies host completion and finalizes it.
