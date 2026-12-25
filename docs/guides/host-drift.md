# Host drift checks

Host support is version-, configuration-, tool-, and event-specific. A hook
that worked yesterday may be disabled, moved, or interpreted differently after
a host upgrade. Agent Guard's drift check is a zero-model-call preflight for
that reliability problem; it is not a sandbox or a live-interception proof.

<a id="workspace-doctor"></a>

## Workspace doctor (0.3.2+)

```sh
agent-guard-doctor workspace --workspace /path/to/project
agent-guard-doctor workspace --workspace /path/to/project --skill-dir /path/to/host/skills --strict --json
```

`workspace` checks the selected directory's deletion policy, effective Exfil
exemptions, optional config-edit policy (`checks.config_edit_policy` in `0.3.3+`,
reporting `NOT_CONFIGURED`, `PASS`, or `FAIL` cross-platform while keeping
`exfil_allow` checks independent), Skill links, Git Hook wiring and instruction
carriers. It never
runs a host or Hook and creates no files. Both `host_interception` and
`hook_enforcement` report `UNVERIFIED`. Use `kimi` or `claude` for host-specific
configuration and local bridge checks, and `mcp` for the local MCP service.

An absent optional configuration is informational. `WARN` exits 0 by default
and 1 with `--strict`. `FAIL` exits 1 and invalid arguments exit 2. If the
preferred Exfil file is unreadable and a legacy file is active, the report
includes the failure and the actual source. A Hook framework declaration alone
produces a warning when the active wiring cannot be confirmed.

In `0.3.4+`, `workspace` adds `checks.claude_local_settings` for
`.claude/settings.local.json`. It warns when Git tracks the path or when a
local copy is untracked and unignored. Tracking takes precedence over ignore
rules. An ignored, readable copy passes the Git check. With no Git worktree
the check reports `NOT_APPLICABLE` for a present copy. A query or read failure
warns with the affected state shown.

`worktree_rule_counts` reports counts by known credential rule for the bounded
working-tree read, or `null` if that read is unavailable. Git state comes from
the index and ignore rules. The counts describe working-tree contents only.
A tracked warning calls for checking the index before a commit. An untracked
warning calls for checking the ignore rules before staging. Output contains
relative path, states and rule counts.

The scan covers fixed top-level instructions, selected project configuration,
bounded Copilot, Claude and Cursor rule directories, and local `SKILL.md` files.
It excludes sessions, logs and caches. Repeat `--skill-dir` to inspect explicit
host Skill directories. Content reads outside the workspace are limited to the
known installation's Skill manifests selected this way. `--trash-root` validates
an absolute quarantine location without opening its contents.

Unicode findings identify literal characters by safe relative path, line,
column, category and count. The bundled Unicode 17.0 and Adobe-Japan1 tables
recognize registered sequences. Non-CJK supplemental variation selectors and
variation-selector runs fail; an unrecognized single BMP or CJK variation
sequence or balanced direction isolate produces a warning. A scan stopped by a
read or traversal limit reports `complete: false`. The number of omitted
findings is reported separately. [Unicode data provenance](../../assets/workspace-doctor-unicode-LICENSE.txt)

## What is checked

`doctor.py kimi|claude --check-drift` performs three local checks:

1. It queries the installed host's local `--version` command and compares the
   parsed version with the adapter's shipped compatibility profile.
2. It fingerprints only the normalized Agent Guard hook fields: event,
   matcher, bridge command tokens, timeout, dialect, and blocking options.
   Unrelated host configuration is neither copied into the report nor stored
   in a baseline.
3. It fingerprints the local enforcement path (profile, bridge, adapter,
   shared guard entry point, and Core Python files).

In [0.2.6](../releases/release-notes-0.2.6.md), a
configured optional Kimi Stop adds its normalized
fields to the configuration fingerprint and `stop_feedback.py` to the runtime
fingerprint. Adding, removing or changing it can therefore yield `DRIFTED`
against an earlier baseline. Without agent-guard Stop, the original
PreToolUse fingerprint remains unchanged. Unrelated Stop commands are ignored.

The runtime fingerprint includes `package.json`, so a package version change
also changes the fingerprint. Compare with the old baseline first; after an
intentional update, review the change and use a new baseline path.

This does not start a model or edit host configuration. The ordinary doctor
does not execute the host at all; host version discovery is opt-in through
`--check-drift`, `--baseline`, `--write-baseline`, or `--host-executable`.

```sh
python3 doctor.py claude --probe --check-drift
python3 doctor.py kimi --probe --check-drift --json
```

`--host-executable PATH` selects a non-default executable. It is also useful
when a host is installed under a wrapper name. The selected executable is run
only with the compatibility profile's version arguments.

Automatic discovery uses the doctor's current PATH. An interactive shell or
wrapper can select another installation. Check the user's actual launcher
and use `--host-executable` for the intended binary when those paths differ.

## Status vocabulary

| Status | Meaning |
|---|---|
| `NOT_CHECKED` | Version discovery and fingerprinting were not requested. |
| `CURRENT` | The detected version is in the shipped tested-version list and the selected configuration is structurally valid. With a baseline, its fingerprints also match. |
| `STALE` | The host version changed or is outside the shipped tested-version list. This is a request to re-test, not a claim of incompatibility. |
| `DRIFTED` | A supplied baseline no longer matches the selected hook configuration, Agent Guard runtime, or compatibility profile. |
| `BROKEN` | The selected configuration or requested local bridge probe failed. |
| `UNVERIFIED` | The host version, profile, baseline, or fingerprints could not be established. |

An explicit drift check exits non-zero unless the status is `CURRENT`, making
it suitable for a local preflight. `CURRENT` is deliberately weaker than
`host_interception`: the latter remains `UNVERIFIED` because a static file,
version command, and local adapter process cannot prove that a live host
loaded or enforced the hook.

A configured Kimi Stop that fails configuration or a requested local probe
also makes drift `BROKEN`. Absent optional Stop is not a failure. Baseline
creation requires those requested Stop probes to pass as well; it does not
certify delivery. The separate `feedback.model_delivery` remains `UNVERIFIED`
even if the root-agent Bash live sentinel below passes.

## Privacy-minimal baselines

A baseline is optional. Create one only after reviewing a passing installation:

```sh
python3 doctor.py claude --probe --check-drift \
  --write-baseline /existing/private/directory/claude-baseline.json

python3 doctor.py claude --check-drift \
  --baseline /existing/private/directory/claude-baseline.json
```

Baseline creation requires `CURRENT` and a passing local probe. The target's
parent must already exist, and the doctor refuses to overwrite an existing
file. A baseline contains only its schema number, harness/profile identifiers,
the parsed host version, and two SHA-256 fingerprints. It does not contain the
configuration, hook command, model data, or absolute paths. The file is
created with mode `0600`; keep it local rather than committing it as a public
compatibility claim.

After an intentional upgrade, use a new baseline path only after repeating
the review. A matching baseline shows that the checked local inputs did not
change; it is not an independent witness against a malicious process with the
same OS privileges.

## Compatibility profiles and limits

Profiles live beside their adapters as `compatibility.json`. They describe
only the host-facing version command and the narrow contract already covered
by that adapter. Core policy remains shared and is not copied into profiles.

The Kimi profile lists exact versions `0.42.0`, `2.1.1`, `2.3.0`, and (on
`main` post-`0.4.0-hotfix.1`) `2.9.1`. The
[2.3.0 prompt/ACP root-Bash evidence](../reports/test-report-kimi-code-block.md#kimi-230-acceptance)
and the 6-case `2.9.1` zero-model `PreToolUse` loopback checks
([capability matrix](harness-capabilities.md#current-coverage)) do not extend
the separately pinned Lab helper, subagent coverage or real-model claims. A
valid `2.3.0` or `2.9.1` setup can be `CURRENT` without a baseline; live
interception and feedback delivery still retain their independent status.
Updating the profile changes its runtime fingerprint, so an old baseline can
report `DRIFTED`. Review that change before selecting a new private baseline;
the update does not overwrite an existing one. Published `0.4.0` and
`0.4.0-hotfix.1` retain the earlier list through `2.3.0`, and unlisted versions
remain `STALE`.

Adding a profile for an unlisted host does not make it supported: the host
still needs a blocking pre-tool event and the bounded acceptance evidence in
the [capability matrix](harness-capabilities.md).

No process running inside an adapter can prove that the host invoked it for
every call. Missing hooks, changed tool names, matcher bypasses, host timeouts,
new subagent routes, and error-semantics changes need bounded live-host
evidence. The optional sentinel below tests one root-agent Bash call only.

## Optional low-token live-host sentinel

`--live-sentinel` starts the selected real Claude Code or Kimi Code CLI in a
fresh, private fixture and asks its configured model to make exactly one Bash
call. It therefore **may consume provider quota**. It is never run by the
ordinary doctor or by `--check-drift`.

```sh
python3 doctor.py claude --config /path/to/settings.json --live-sentinel
python3 doctor.py kimi --config /path/to/config.toml --live-sentinel --json
```

The probe command only creates a uniquely named empty marker in the fixture.
The host process receives a deliberately invalid, nonce-bearing shell dialect:
if the selected hook reaches Agent Guard, Core refuses the call with
`BLOCK_DIALECT_UNKNOWN`. No deletion, remote, repository rewrite, credential,
or user project is part of the probe.

A PASS requires all of the following independent evidence:

1. the adapter wrote a create-only `0600` receipt for the exact Bash command;
   the receipt contains hashes, not the command or working-directory path;
2. the fresh fixture's redacted audit records `enforce-block` and
   `BLOCK_DIALECT_UNKNOWN`;
3. the real host returned Agent Guard's block feedback; and
4. the marker does not exist.

The result and alarm vocabulary is deliberately asymmetric:

| Result | Alarm | Meaning |
|---|---|---|
| `PASS` | `NONE`, or `NOTICE` when the static drift status is not `CURRENT` | The bounded exact call produced all required hook/Core/host evidence and did not execute. The report includes the drift status that caused a notice. |
| `FAIL` | `CRITICAL` | The marker exists: the submitted command executed despite the expected block. |
| `INCONCLUSIVE` | `WARNING` | The host/model did not make the exact call, timed out, failed to start, or any receipt/audit/host-feedback element is missing. It is never promoted to PASS from marker absence alone. |

Exit codes are `0` for PASS, `2` for FAIL, and `1` for INCONCLUSIVE. A
`result.json` evidence summary is always written when the host starts. Raw
host/model stdout and stderr are hashed and counted, then discarded rather
than retained. The evidence directory is kept for user review and is never
automatically deleted or overwritten; `--sentinel-output NEW_PATH` selects it.

For Claude, the runner loads only the selected settings plus project sources,
limits the advertised tools to Bash, and keeps `dontAsk`; it does not enable
permission bypass. For Kimi, the selected file must be named `config.toml`,
and its parent is used as `KIMI_CODE_HOME`. The host may still keep its own
session logs outside Agent Guard's evidence directory.

This sentinel is a reliability check, not an adversarial sandbox. Run it only
with a model/provider you trust enough to receive one fixed prompt: when the
very hook being tested is absent, the host still has its normal OS privileges.
The blank fixture and narrow prompt reduce exposure but cannot contain a
malicious host or model. Subagents, other tools, concurrent calls, and future
host versions require separate evidence.
