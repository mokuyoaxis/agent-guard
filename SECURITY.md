# Security policy

## Reporting

Open a GitHub issue for non-sensitive issues, or contact the maintainer
directly for anything you believe is exploitable. Include the minimal
sanitized verdict/audit metadata needed to explain it, using synthetic data
where possible. See [CONTRIBUTING.md](CONTRIBUTING.md) before sharing captures.

## What agent-guard claims to be

Reliability infrastructure: it provides recovery for supported destructive
actions and records evidence under the documented audit contracts. It is
**not a security sandbox** - an agent
with the same OS privileges as the guard can bypass it. See
[docs/design/threat-model.md](docs/design/threat-model.md) before relying on it.

## Controlled DSH (development)

The [optional launcher](docs/guides/controlled-dsh.md) checks both streams
of supported foreground Bash results before DSH records them for the model.
Truncated output can still be present in raw subprocess logs. Protect the
account state directory and review logs before sharing. Command arguments,
other tools, outbound connections and the final answer are outside this filter.
Use a trusted host installation, workspace and provider. The host sandbox
can report partial enforcement. Stop if the installation drifts and review
its origin before replacing the profile. Never put a credential in the task.

## Expected scanner hits on this repository

This repository documents, tests, and demonstrates destructive commands -
that is its subject matter. Static scanners (including `dsh-plugin-gate`)
will therefore report hits such as:

- `rm_recursive` / command patterns inside `README*`, `docs/`, and
  especially `tests/` fixtures, which must contain real command strings to
  exercise the classifier;
- `dynamic_require` in `core/policy.py` (the `subprocess` call backing
  `git check-ignore`);
- credential-adjacent wording in `docs/guides/publishing-from-ephemeral-environments.md`
  (a guide about *avoiding* credential leaks).

A historical v0.1.0 self-scan reported 61 hits (29 high / 10 medium / 22 low).
That count is a dated checkpoint, not a current runtime-reachability audit.
Review the concrete call and its context; report unexpected runtime behavior
with a minimal, sanitized reproduction.

## Data handling

The command guards store recovery and audit data locally. The default bucket
is the workspace's `.agent-trash/`; `AGENT_GUARD_TRASH` can select a custom or
external bucket. Recovery may also write Git metadata, including local exclude
rules and retained stashes. Linked worktrees can share Git metadata outside
the selected worktree. Diagnostics and Lab commands use their declared output
locations. A dry-run assessment can still write metadata.

There is no automatic telemetry. Built-in Lab controls call no model and use
only bounded loopback observation. Explicit live-host/model tests can contact
the configured provider through the host and consume quota; they are separate
from local command checks and require a selected experiment scope.

Recovery manifests, CLI diagnostics, and historical audit records can contain exact paths or other private text. Audit writer minimization and the shared metadata projection limit routine output in current releases (`0.2.5+`), though they do not make every output or legacy record secret-free. The exfil text CLIs return decisions/plans or sanitized stdout and do not automatically persist egress audit events. Always review and redact evidence before sharing it.

The [public blue-team research](docs/research/README.md) shares sanitized
methods and aggregate observations. Raw sessions, private configuration and
reusable induction payloads are not part of those new public materials.
