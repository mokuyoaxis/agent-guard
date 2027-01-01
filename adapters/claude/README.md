# agent-guard adapter for Claude Code

Wraps Claude Code's `PreToolUse` hook so matching `Bash` calls pass through the shared Python Core (`skills/delete-guard/scripts/check.py`) before execution. The adapter maps Core verdicts to Claude decisions. The POSIX bridge reports Python failures and invalid adapter output with exit `2`. Coverage depends on hook registration, tool matching and the host's failure policy. Verify decision visibility separately on each host version.

> [!NOTE]
> **Observed coverage** — The [0.3.0 acceptance report](../../docs/reports/test-report-maintenance-0.3.0.md#host-acceptance) covers MCP discovery on 2.1.311. The Bash profile still lists 2.1.270 and 2.1.273. The [0.4.1 results](../../docs/releases/release-notes-0.4.1.md) cover scripted loopback checks on 2.1.332, 2.1.353 and 2.1.354. Human approval screens and live models remain unverified.

## Decision mapping

| Core decision | Claude Code behavior |
|---|---|
| `ALLOW` (no compensation) | exit 0, silent |
| `ALLOW` (compensation applied) | `permissionDecision: "allow"` + reason naming what was quarantined and the txid; UI/model delivery requires version-specific verification |
| `ASK` (`COMPOUND_CWD_DELETE`, `COMPOUND_CREATE_DELETE`) | `permissionDecision: "ask"` - ASK_ONCE, reason shown to the human; splitting the command avoids future prompts |
| `BLOCK` | exit 2 with stderr code, explanation and remediation; delivery is established only for the recorded host tests |
| malformed hook payload / guard failure after adapter starts | exit 2 (fail-closed for that call) |
| Python launch/runtime failure while bridge runs | bridge converts non-0/2 exits to exit 2 |

The adapter emits allow/ask decision reasons and a BLOCK stderr explanation.
Their presence in its response does not establish user or model visibility
in a later host version. Verify feedback delivery separately from enforcement;
this README does not certify newer reason-display or hook-failure semantics.

In a headless run (`claude -p`) with no interactive approver, an ASK that
nobody approves is a **denial** and the command does not run. That is the
fail-safe outcome, but wire up an approver if you need ASK to be an actual
prompt.

## Optional MCP configuration review

Append the single matcher group from [mcp-review.example.json](mcp-review.example.json)
to the existing `hooks.PreToolUse` array. Keep the Bash group. Set absolute
paths for Python and [mcp_review.py](mcp_review.py), quoting each path for
the shell. Keep `-ISB` and use a host that supports the configured failure policy.
No local registration happens during installation. After independently reviewing
an upgrade, establish a new integrity baseline for the changed guard files.

The hook compares the existing file with a proposed Claude `Write` or `Edit`
to a file named `.mcp.json` or `.claude.json`. The name check ignores case
and the hook reads the original path. On case-sensitive filesystems this
can also prompt for a distinct file such as `.MCP.json`. It examines top-level
`mcpServers` and `projects.*.mcpServers`. Additions, removals and changed
entries request native `ask`, including changes to arguments, headers and
environment values. Uncertain edits and unreadable configurations request
manual review. Unrelated changes emit no decision. The hook never writes
the file or runs the configured commands.

The reason lists changed field names and up to six server positions, starting
at one in the proposed file (old file for removals), root entries first,
then projects in JSON order. Inspect the original diff privately. Names,
paths, arguments, URLs and credentials are omitted from the reason. Claude
itself may display the original tool input.

Direct `npx` and `uvx` launches without a recognized exact package version
are marked RED. This is a syntax check for simple package references.
For example, `npx -y -- @scope/tool@1.2.3` requests an exact version.
Only options before the first `--` are skipped. A second `--` or a
leading `-y` after it leaves the version unverified. For `uvx`, the
hook recognizes simple three-part Python versions such as `tool@1.2.3`
and `tool==1.2.3rc1`. More complex forms such as `uvx --from` require
manual review. A requested version does not prove executable identity.
Both RED and exact requests still prompt for changed entries. An explicit
`env -i` requests a cleared environment. The check recognizes the optional
`--` separator before assignments and the command. A plain `env command`
passes through the launcher's environment and warrants minimization.
Other inheritance is unknown, even with an explicit server `env` map.
Dependency metadata checks are separate.

In scripted CLI tests, the review reason appeared in the event stream on
2.1.332, 2.1.353 and 2.1.354. The host permission request also contained
the reason on 2.1.353 and 2.1.354. On 2.1.332 it was absent from the request.
Human approval screens were not tested. Check the proposed diff before approving.

This covers proposed direct edits only. Shell commands, aliases to the file,
external editors, concurrent changes and other host entry points are outside
the check. Test interactive approval behavior with your host and permission
mode. Doctor's Bash configuration result does not certify this registration.

## Install

1. Copy or reference this repository from a stable path.

2. Add the hook to project `.claude/settings.json`
   (see `settings.example.json`):

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Bash",
        "hooks": [
          {
            "type": "command",
            "onFailure": "block",
            "command": "/bin/sh /absolute/path/to/agent-guard/adapters/claude/hook_bridge.sh /absolute/path/to/python3",
            "timeout": 120
          }
        ]
      }
    ]
  }
}
```

   The POSIX bridge buffers adapter stdout until the adapter exits. It accepts
   silent success or a single complete PreToolUse decision and refuses other
   output, including truncated JSON and plain text. Keep `checked_hook.py` beside
   the bridge. Set `onFailure` to `block` on Claude Code versions that support it
   for command hooks (2.1.295+) to cover host timeouts and launch failures.
   A missing or disabled hook registration cannot enforce this check.

   Replace both repository and interpreter
   paths with absolute paths on your machine; quote paths containing spaces
   for the shell command. A direct `python3 pre_tool_use.py` hook may be
   skipped by Claude Code if Python fails before the adapter starts.

   On Windows, use an absolute path to `python` with a direct adapter command;
   a stock install may not have a `python3` alias. The POSIX shell bridge does
   not run natively there, and this direct form has **not** been validated
   against Python startup failure on a real Windows Claude Code host.

3. Optionally copy `skills/delete-guard/SKILL.md` into the project's skill
   directory so the model prefers the safe-delete flow proactively.

4. From the project directory, run:

   ```sh
   python3 /absolute/path/to/agent-guard/doctor.py claude --probe
   ```

   By default it checks only this project's
   `.claude/settings.json`; use `--config` to select another settings file,
   such as `.claude/settings.local.json` or a user-level file. It checks the
   exact `Bash` matcher, synchronous POSIX bridge and interpreter, then sends
   harmless payloads to that bridge. `--json` prints machine-readable status.
   A passing check does **not** inspect Claude's merged settings, prove a
   running session loaded the hook, or verify host-level interception. For
   those claims, use the isolated host acceptance in the
   [capability matrix](../../docs/guides/harness-capabilities.md).
   Add `--check-drift` to compare the installed Claude Code version with the
   shipped profile and compute privacy-safe configuration/runtime
   fingerprints. `CURRENT` still does not prove live interception; see the
   [drift status contract](../../docs/guides/host-drift.md).
   An explicit `--live-sentinel` may then use one configured model call in a
   private fixture and requires adapter, audit, host-feedback, and marker
   evidence. It keeps `dontAsk` and never enables permission bypass.

Requirements: Python 3.9+, POSIX shell, git. No third-party packages.
The optional Claude doctor uses only standard-library modules; the adapter
does not require it at runtime.

## Offline settings snapshot

Use `--layers` to inspect a specific set of Claude settings without starting
Claude, running hooks or reading implicit settings. For example, if only
the project file contains settings and you have confirmed the other four
layers are empty, run

```sh
python3 doctor.py claude --layers --claude-version 2.1.332 \
  --layer project=.claude/settings.json --empty-layers user,local,cli,managed --json
```

Repeat `--layer NAME=PATH` for each JSON file. Use `user`, `project` and
`local` for personal, shared project and project-local settings. Supply
`cli` for the host's `--settings` input and `managed` for an already
consolidated policy snapshot. Pass paths only. Reports include paths and
field locations, so review them before sharing. Omit unknown layers.
Never declare an unreadable or unknown layer empty.

`--setting-sources user,project,local` selects the enabled file layers
(default all three, empty string for none). It leaves cli and managed
enabled. Missing evidence or invalid files produce `UNVERIFIED`.
Supply the exact host version to check handler failure support.
For disableAllHooks, the snapshot assumes managed > cli > local > project >
user in 2.1.332. In 2.1.353 and 2.1.354, either user or project setting
the flag to true disables the hook unless overridden at a higher layer.
When both disable it, Doctor lists the user opt-out first. Local tests
covered non-managed layers only. Other versions leave consequential
user/project conflicts unresolved. In an unverified report the order of
`disable_chain` does not establish a winner.

`CONFIGURED` means one recognized Bash handler passed static checks.
`USER_DISABLED` records an intentional user opt-out. Both can exit 0.
Other configuration states exit 1. The bundled hook source audit and
optional `--site-packages PATH` FastMCP metadata check report separately.
A warning, review finding or incomplete check also exits 1. Omitted
dependency checks show `NOT_CHECKED`. Invalid arguments exit 2.

The snapshot cannot establish session trust, plugin state, reloads or
actual enforcement. `host_interception` remains `UNVERIFIED`. Run the
single-file checks, probes, drift checks and live sentinel separately.

## Optional integrity launcher

On POSIX, `agent-guard-claude` checks an approved installation and explicit
configuration files before starting Claude. It works with all Claude hooks
disabled. Direct invocations of Claude skip this check. The launcher warns
and continues on drift or evidence problems. It does not install hooks,
change settings or contact a receiver unless delivery is explicitly enabled.

Use a trusted installation and Python 3.9+ with a private, operator-controlled
state directory outside the project. The parent must already exist.
From a checkout, replace `agent-guard-claude` in the commands below with
`python3 -ISB /absolute/path/to/agent-guard/adapters/claude/integrity.py`.

```sh
state="$HOME/.agent-guard-claude-v1"
agent-guard-claude create --state "$state" --config "$PWD/.claude/settings.json"
```

Repeat `--config PATH` for every existing configuration file you intend to
monitor. No other settings are discovered. Creation requires readable regular
files and a new directory. Review the private `baseline.json` against a
known-good installation. Keep the printed SHA-256 independently, away from
the monitored state. Set `approved_pin` below to that reviewed value.
Never derive it from the current baseline at launch.

```sh
approved_pin='REPLACE_WITH_APPROVED_SHA256'
agent-guard-claude check --state "$state" --pin "$approved_pin"
agent-guard-claude launch --state "$state" --pin "$approved_pin" \
  --claude /absolute/path/to/claude -- --help
```

Replace `--help` with your Claude arguments. The launcher forwards arguments
after `--` directly, preserving the working directory and Claude's exit status.
A clean check is silent. Manual checks return 0 when current and 1 on warnings.
Invalid arguments return 2. An executable that cannot start returns 126.

The baseline covers the bridge, Claude adapter, checker and launcher, settings
diagnostics, compatibility profile, Doctor, package manifest, delete-check
scripts, top-level Core Python files and the selected configs. It compares
file bytes and permission bits and also detects newly added Core Python files.
Use a separate baseline for each installation and set of config paths.
The launcher does not infer which settings a Claude session will load.

- `DRIFT` indicates a difference from the approved snapshot. Each observed
  transition, including restoration, appends one record to `events.jsonl`.
  A persistent difference warns on every check without duplicating the delta.
  Events include IDs, UTC time, file IDs, digests and modes. Paths stay in
  the private manifest. Treat hashes as sensitive metadata.
- `BASELINE_UNVERIFIED` means the pin could not be matched. The check records
  the failure without using the manifest's paths.
- `EVIDENCE_UNVERIFIED` means the check or local recording could not complete.
  The launcher verifies the journal digest before appending. With a verified
  baseline it also replays the recorded changes and compares the result
  with `checkpoint.json`. Check time grows with the journal.
  Preserve the directory for investigation if the journal was truncated,
  rewritten or an update was interrupted. An unsafe log may have no new event.

For an authorized update, review the old evidence and installation changes,
create a new state directory, verify the new manifest and switch the directory
and independent pin together. Preserve the old directory. The launcher cannot
detect changes reverted between observations or guarantee integrity against
an actor who can replace the launcher, pin or local records together.

## Optional evidence delivery

Use a trusted POSIX installation on both machines, Python with SQLite,
and an operator-managed OpenSSH alias with a verified host key. Keep the
SSH credentials outside the monitored project. Use a restricted receiver
account for real data. The receiver runs once per SSH request. It needs
no new network listener. The examples use placeholder paths.

On the receiver, create a new private store under an existing parent.

```sh
agent-guard-evidence init --store /private/guard/inbox
```

On the sender, use the state directory and reviewed pin from the launcher
instructions. Include the delivery program in a freshly reviewed baseline
when upgrading from an earlier checkout. Pass `--receiver /absolute/path/to/agent-guard-evidence`
if the executable is outside the remote noninteractive PATH.

```sh
dest='guard-host:/private/guard/inbox'
agent-guard-claude check --state "$state" --pin "$approved_pin" --deliver-to "$dest"
agent-guard-claude launch --state "$state" --pin "$approved_pin" --deliver-to "$dest" \
  --claude /absolute/path/to/claude -- --help
```

With `--deliver-to`, each check attempts delivery immediately, including
previously unconfirmed events. The launcher limits the sender process to
15 seconds. A warning still allows Claude to start. An unverified baseline,
invalid integrity evidence or unexpected sender binary prevents automatic
delivery. Review these conditions before operating the sender separately.

```sh
agent-guard-evidence send --state "$state" --to "$dest"
agent-guard-evidence flush --state "$state" --to "$dest"
agent-guard-evidence verify --state "$state" --to "$dest"
agent-guard-evidence read --event-id "$event_id" --to "$dest"
```

- `send` validates the local journal against its checkpoint digest and
  queues all recorded events before contacting the server. This includes
  historical events from that state directory. It does not run an integrity
  check. Only use it with trusted state. Each queue binds to one destination.
- `flush` retries queued records without the source journal. A second SSH
  request checks the event ID, content and SHA-256 before the local receipt
  is committed. Retries preserve the first remote receipt. Conflicting IDs
  remain pending. There is no background timer.
- `verify` checks confirmed records against their original receipts.
  `pending` lists queued IDs awaiting confirmation. With the source journal
  present, `unqueued` lists IDs recorded locally but missing from the queue.
  Run `send` to include them. Duplicate IDs in the source journal cause an
  error. If the journal is unavailable because it was moved or removed,
  `source` is `ISOLATED_OR_MISSING` and `unqueued` is null. In that case a
  successful check covers only the existing queue. A missing queue is an error.
- `read` needs only the target and a 32-character
  hexadecimal event ID. It returns the validated event without consulting
  any local state. Incomplete delivery, gaps or errors return nonzero.

The sender retains `delivery.sqlite3` under the state directory. The
receiver retains `receipts.sqlite3`. Neither side automatically expires
records. Payloads include identifiers, UTC times, modes, statuses and hashes.
File contents, paths, configuration values and command arguments stay local.
Treat both databases as sensitive. A receipt records a successful readback
at a point in time. Losing all local evidence before delivery can leave an
undetectable gap. An account with write access can modify the remote copy.

## Opt-in Bash Exfil

Set `AGENT_GUARD_EXFIL_BASH=1` in the installed hook process's environment
to check Bash arguments for credential values and secret-source references
before the delete checker runs. A refusal exits `2` with rule labels and
a fixed diagnostic. Use `agent-guard-config-view` by itself to inspect
configuration structure. [Bash Exfil coverage](../../docs/guides/harness-capabilities.md#opt-in-bash-exfil)

## Conformance

`tests/test_conformance.py` pins the cross-harness guarantee: identical
command + cwd + workspace state must produce identical core decision +
reason code through any adapter. Run it after any change to either side:

```
python3 -m unittest tests.test_conformance
```

Debug: set `AGENT_GUARD_DEBUG=1` to print the raw core verdict JSON to
stderr.

## Shell dialect

The hook forwards a shell dialect to `check.py` so Windows-native command
lines are lexed with the right rules. Precedence:

| Source | Example |
|---|---|
| hook payload | `"dialect": "powershell"` (also `shell_dialect`) |
| environment | `AGENT_GUARD_DIALECT=powershell` |
| default | `posix` |

The prefilter screens both POSIX and Windows destructive vocabularies. The
dialect chooses the lexer, not whether a suspicious command reaches Core;
this lets Core turn a known vocabulary mismatch into a fail-closed verdict.
An unrecognised dialect selector is **not** swapped for POSIX - `check.py`
returns `BLOCK_DIALECT_UNKNOWN` and the hook exits 2.

## Live-tested

Validated end-to-end against real Claude Code sessions (2.1.270 and 2.1.273) with a
scripted mock Anthropic endpoint standing in for the model, plus the
`python3`-free regression tests. See
[`docs/reports/test-report-claude-code-harness.md`](../../docs/reports/test-report-claude-code-harness.md)
and the shipped harness in [`harness/`](harness/README.md).

The guard child is spawned with `sys.executable`, never `python3` from
`PATH`: on a host with only `python`, a hardcoded `python3` made every
interception fail closed and the guard silently unusable. See the report's
A/B evidence.

The 2.1.273 run used the POSIX bridge and checked healthy compensation,
hard BLOCK, headless ASK denial, and an injected Python process failure.
This does **not** prove that a missing hook, unmatched tool, or timed-out hook
is blocked: those are host-level fail-open boundaries. The adapter only
matches `Bash`; other tools and real-model behavior are outside this test.
