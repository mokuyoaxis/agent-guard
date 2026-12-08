---
name: exfil-guard
description: >-
  Disclosure discipline for AI agents. Use before text leaves the machine:
  writing files, sending model requests, posting forge comments, committing or
  pushing, reading workspace text with redaction, or when inspecting or
  operator-editing allowlisted JSON/dotenv/TOML configs without exposing values.
  Scans payloads for credentials and host-identifying paths, offers bounded
  redacted reads (safe_read), an explicit read-only value-free config view,
  and an operator-only allowlisted scalar config editor.
---

# exfil-guard

You operate where what leaves the machine cannot be recalled. This skill is
the egress side of the same promise `delete-guard` makes for destruction:
deletion asks "can we come back?", disclosure asks "was this supposed to
leave?". The four pillars, restated for egress:

- **Scope** - the egress boundary. The workspace is exempt; everything
  outside it is a host identifier until proven otherwise.
- **Recoverability** - **weak, and do not pretend otherwise.** There is no
  undo for a sent payload. The checker returns a *redaction plan* and safe
  verdict metadata; it cannot un-send anything.
- **Authorization** - `NORMAL`/`RESTRICTED` is reused. Do not weaken the
  user's rules or exemptions. Workspace configuration remains writable by
  same-UID processes; its location is not a security boundary.
- **Auditability** - `--audit` opts into metadata-only decision records in
  `0.3.2+`. The text CLIs write no audit by default.
  Matched bytes or hashes of low-entropy secrets must not be recorded.

## The one rule

**Never put a credential in an outbound payload, and never hand a raw host
path to anyone outside the workspace.**

```bash
# scan whatever you are about to emit:
python3 <repo>/skills/exfil-guard/scripts/check_span.py --channel file-write < draft.md
python3 <repo>/skills/exfil-guard/scripts/check_span.py --channel llm-request --json < prompt.txt

# apply the plan the guard returned:
python3 <repo>/skills/exfil-guard/scripts/sanitize.py --channel file-write < draft.md
```

`check_span.py` reads the payload on **stdin** and returns verdicts and plans.
It prints only match metadata. Exit codes are the
contract: `0` allow/sanitize, `2` block, `3` ask, `1` error.

`sanitize.py` uses the same exit codes and emits no payload on ASK/BLOCK or
error. Both CLIs bound stdin while reading (4 MiB by default), support UTF-8,
and resolve the same default workspace/host-side mode. The first-byte wait is
bounded; it is not a deadline for a producer that has already started writing.
In `0.3.2+`, `sanitize.py --json` returns the decision, safe
spans, plan, text and audit receipt. On `ASK` or `BLOCK`, `text` is empty and
the plan is `[]`. `--dry-run` remains a plan-only output mode. Enable auditing
with `--audit` or `AGENT_GUARD_EXFIL_AUDIT=1`. [Audit metadata](../../docs/guides/audit-metadata.md#opt-in-exfil-audit)

## Safe config view

Use the explicit read-only view to inspect JSON, dotenv or TOML structures.

```bash
python3 <repo>/skills/exfil-guard/scripts/view.py --workspace <workspace> .env
python3 <repo>/skills/exfil-guard/scripts/view.py --workspace <workspace> config.json
python3 <repo>/skills/exfil-guard/scripts/view.py --workspace <workspace> config.toml
```

The argument is a workspace-relative path. The JSON result contains field
names, types, and `set`/`empty` states, **never scalar values**. Known
secret-shaped field names are hidden too; arbitrary field names are not a
proof of secrecy. Use small, valid UTF-8 files and the supported single-line
dotenv subset. TOML support (`0.3.2+`) requires Python 3.11+.
Earlier runtimes report `UNSUPPORTED_RUNTIME` before opening a TOML input.
The view refuses symlinks, hardlinks, special files,
unsafe paths, and unsupported platforms instead of falling back to a raw
read. Exit `0` means a view was produced; `2` means refused; `1` is an
internal error. Do not write the value-free view back over the original
config: it is diagnostic output, not an editable copy. This CLI does not
intercept a harness's ordinary file-read tool.

In `0.3.2+`, the local MCP server exposes `config_safe_view`, `exfil_check`, and
`exfil_sanitize`, and `0.3.3+` adds `safe_read`. Use the config view for a file
before its values enter model context, and use `safe_read` when you need bounded
redacted text lines from ordinary workspace files. The text tools assess drafts
on an explicit channel, and do not send them. Git projects can separately enable
the local `pre-commit` and `commit-msg` checks. [MCP Exfil tools](../../docs/guides/mcp.md#exfil-guard-tools) · [Git hooks](../../adapters/git/README.md)

## Safe redacted read

In `0.3.3+`, read ordinary workspace-relative UTF-8 files with whole-file
`llm-request` redaction and bounded whole-line pagination before the text enters
model context:

```bash
agent-guard-safe-read --start-line 1 --end-line 200 --json docs/notes.md
python3 <repo>/skills/exfil-guard/scripts/safe_read.py --workspace <workspace> --strict-paths app.log
```

`safe_read.py` opens targets without following symlinks (POSIX file-descriptor
walk; reports `UNSUPPORTED_PLATFORM` on Windows), caps whole-file reads at
256 KiB, rejects binary files (8 KiB NUL probe) and invalid UTF-8, and verifies
`fstat` identity before and after reading. Known secret-store filenames
(`.env`, `*.pem`, `id_rsa*`, etc.), case-insensitive control directories
(`.git`, `.agent-guard`, `.agent-trash`), and both default and custom quarantine
roots are refused before opening—use `view.py` for secret-bearing configs.
Redaction runs whole-file with a dual re-scan including an empty-exemption final
check (`RESIDUAL_SECRET_BLOCKED` / `RESIDUAL_PATH_BLOCKED`), returns whole-line
pages up to 200 lines / 32 KiB (`LINE_TOO_LONG` for oversized lines), supports
`--strict-paths`, `--fail-on-redaction`, and `--audit` (page-scoped metadata
under `tool: "exfil_safe_read"`), and is exposed as the MCP tool `safe_read`.

## Guarded config editing

In `0.3.3+`, update explicitly allowlisted non-sensitive scalar values in
workspace JSON or single-line `.env` files through the **operator-only** local
CLI (`agent-guard-config-edit` / `skills/exfil-guard/scripts/edit_config.py`;
never exposed as an MCP write tool).

For a workspace-root `config.json` with an existing numeric `/server/port`,
the operator can allowlist that field with this minimal
`.agent-guard/config-edit-policy.json`. Add the entry to `files` when a policy
already exists. If the file is already listed, add the pointer to its
`editable_keys`.

```json
{
  "version": 1,
  "files": {
    "config.json": {
      "format": "json",
      "editable_keys": ["/server/port"]
    }
  }
}
```

Run the commands from the workspace root. After reviewing the preview, the
operator can run the apply command in a terminal and type `APPLY` at the prompt.

```bash
# Read-only preview (default)
agent-guard-config-edit set config.json --key /server/port --value 8081 --type number --preview --json

# Operator apply (requires TTY stdin and stderr)
agent-guard-config-edit set config.json --key /server/port --value 8081 --type number --apply
```

Edits are default-deny and require an operator-maintained
`.agent-guard/config-edit-policy.json` (single-link regular file ≤1 MiB,
literal `version: 1`, explicit file format `json` or `dotenv`, and allowlisted
`editable_keys`). JSON keys use RFC 6901 JSON Pointer object navigation; `.env`
uses a Node 22-aligned single-line subset. A 20-term sensitive-key ban and
two-layer new-value check (empty-exemption `file-write` scan plus placeholder
and NUL ban) block credentials and sensitive fields. Receipts never leak raw
values, `changed` booleans, byte offsets, or fingerprints. `--apply` acquires
`.agent-guard/config-edit.lock`, re-verifies policy, live quarantine boundary,
parent chain, and target identity before surgical UTF-8 byte-span replacement
and atomic `os.replace`, preserves owner/group, normal mode bits, and matching
inherited `security.selinux` labels (refusing special mode bits, ACLs, or custom
xattrs as `UNSUPPORTED_FILE_METADATA`), reports explicit `replaced` /
`durability_confirmed`, and records post-`APPLY` metadata-only audit
(`tool: "exfil_config_edit"`). Preview and apply require Linux with descriptor
operations and `os.listxattr`/`os.getxattr` (`UNSUPPORTED_PLATFORM` on macOS and
Windows); `agent-guard-doctor workspace` validates `.agent-guard/config-edit-policy.json`
cross-platform.

## Review files before export

Run the preflight against the same explicit files or directories you intend
to package or share. From the workspace root, pass literal paths or a
workspace-local UTF-8 `--paths-file` with one path per line.

```sh
agent-guard-exfil-export --json -- dist report.md
```

Use exit `0` to continue and exit `2` to withhold the export. A finding that
requires rewriting also exits `2`. Inspect the counts for skipped binary,
symlink and exempt content. The preflight checks known secret-store names
before opening files, then scans bounded UTF-8 content. It counts Git-ignored
files, refuses unsafe links and unreadable inputs, and stops at its limits.
Use `--strict-paths` to refuse generic absolute path warnings.
[Export contract](references/rules.md#export-preflight)

## Opt-in Bash interception

An operator can enable credential checks for the native Bash hook in Claude
Code, Kimi Code or DSH. The check runs before Delete-guard can compensate,
and refuses recognized credentials and secret-source references. A plain
standalone config view stays available. [Host setup and coverage](../../docs/guides/harness-capabilities.md#opt-in-bash-exfil)

## What you can receive

| Verdict | Meaning | Your move |
|---|---|---|
| `ALLOW` | nothing matched, a documented placeholder, or a workspace-relative path | proceed unchanged |
| `SANITIZE` | the guard produced a redaction plan (`SANITIZE_SECRET_REDACT` / `SANITIZE_PATH_REWRITE`) | apply the plan, then emit. Do not emit the original payload |
| `ASK` (`ASK_SECRET_EMISSION` / `ASK_PATH_EMISSION`) | the channel cannot be rewritten and cannot be taken back (a terminal transcript cannot be un-printed) | stop and ask a human; do not silently proceed |
| `BLOCK` (`BLOCK_SECRET_EMISSION` / `BLOCK_PATH_EMISSION`) | the channel is immutable or remote history (commit message, push payload) | **do not retry.** Remove the value and redo the message/commit |
| `BLOCK_SECRET_SOURCE_DUMP` | the payload reads a whole secret store (`cat .env`, `printenv`) whose content the guard never saw | stop; emit an explicit, reviewed value instead |
| `BLOCK_OUTPUT_UNSCANNABLE` | the payload was never scanned (too large, unknown channel, scanner error) | an unscanned egress is not a clean egress. Do not route around it |

A `BLOCK` is not an obstacle to work around. Re-encoding a payload, splitting
a secret across lines, or piping through a tool the guard does not scan is a
violation of this discipline and can bypass both detection and any caller's
audit. An absent record does not establish that no emission occurred.

## Applying a redaction plan

The guard deliberately does not rewrite your payload - you hold it. Apply
the plan back to front so offsets stay valid, or let `sanitize.py` do it.
Redaction **preserves format**: `sk-proj-Ab…` becomes `sk-<REDACTED>`
(so a reviewer can still see *which kind* of credential leaked), and a host
path becomes `<PATH>`.

An external `--plan` is checked against a fresh scan, including offsets,
placeholders and any supplied rule metadata. A partial, stale or arbitrary plan
is refused; the rewritten payload must pass another scan. A plan made with
checker-specific mode/path overrides still has to satisfy current sanitizer
policy. URI passwords use `<REDACTED>` while retaining scheme/account/host;
this is credential redaction, not network-topology hiding or an editable URI.

The checker does not observe whether its plan was applied or declined.
`sanitize-declined` is a proposed integration event, not an event automatically
written by either text CLI. A trusted emitter must own enforcement and any
recording; a checker SANITIZE decision alone is not completed redaction.

## Value-free detection (why `echo "$TOKEN"` is caught)

The guard detects a secret *reference* without ever reading the secret. It
classifies a variable's **name** by complete credential components (`KEY`,
`TOKEN`, `SECRET`, `PASSWORD`, `CRED`, `AUTH`, including underscores and
camelCase), and a secret-store **file name**
(`.env`, `*.pem`, `id_rsa*`, `.netrc`, `kubeconfig`, …), never a value.
This keeps this scanner from creating a second value copy; it does not
certify unrelated CLI output or existing audit records as secret-free.

Consequence you will notice: if `$OPENAI_API_KEY` actually holds `"test"`,
the guard still BLOCKs its uninspectable source reference. Do not attempt to
resolve the variable to soften that decision. `MONKEY`/`API_KEYBOARD` are
ordinary names, and terminal `COUNT`/`LENGTH`/`ENABLED` denotes metadata.
Public-key names retain conservative handling pending separate review.
Bare lower/title-case `key` is too ambiguous to classify without an explicit
environment reference; uppercase `KEY` and qualified `apiKey` remain protected.

Placeholder exemptions require a whole documented shape or an exact static
example; incidental words inside random credentials do not exempt them.
Vendor credentials adjacent to CJK prose are scanned with original offsets.
GitHub installation credentials support both classic and `ghs_APPID_JWT`
shapes, with complete redaction of long tokens. These are shape facts, not
authentication or token-validity checks. See [rules.md](references/rules.md).

PyPI token bodies follow the documented `pypi-` scanner shape and are redacted
in full, including long bodies. AWS access-key IDs use AKIA/ASIA; IAM resource
IDs have separate types and do not match that credential rule. Generic JWT
headers require a nonempty ASCII string `alg`. Public-key variable names and
the broad legacy `sk-` shape retain conservative handling where their purpose
or complete format has not been established.

## Path rules

A path is only a host identifier if it is **outside the workspace**:
`./src/main.py` says nothing about the machine, while
`/home/alice/work/agent-guard/src/main.py` does. System prefixes
(`/usr`, `/etc`, `C:\Windows`, …) are not host-identifying and are allowed.
Host paths are low severity by default - a bare absolute path with no host
correlation asks, it does not block.

## What this skill does NOT cover

State this plainly; it is the difference between a reliability tool and a
false security claim:

- **Adversarial exfiltration.** An agent that obfuscates a secret to evade
  the scanner is out of scope. This catches *accidents*.
- **Channels with no hook.** A hosted model call with no proxy, the model's
  own tool calls, content produced *inside* a program, and the human
  clipboard are unreachable by construction.
- **At-rest secrecy.** The explicit safe view does not encrypt files or
  prevent other tools from reading them. The text scanner is not a
  repository-wide file scanner or a gitleaks replacement.
- **Rewriting history.** Detecting a secret already in git history is a
  report at most; rewriting it is a human action with its own risks.

## Exemptions

`.agent-guard/exfil-allow.toml` at the workspace root declares reviewed false
positives (path globs, and literal values **by sha256 hash only**). It is a
host-side file: read from the workspace root, not settable per call. If a
scan hits something you believe is benign, report it - do not weaken the
rule, and do not route around the guard.

The four documented dotenv templates (`.env.example`, `.env.sample`,
`.env.template`, `.env.dist`) go through regular content scanning across all
channels rather than secret-store refusal. Bare `.env` mentions remain
`BLOCK_SECRET_SOURCE_DUMP` by default on `file-write`. Prefer referring to a
template filename in documentation when possible; adding a file under
`[paths] ignore` in `.agent-guard/exfil-allow.toml` is a reviewed operator
decision that skips **all** scanning for that entire file (including any real
credentials added to it, and causes the Git `pre-commit` hook to skip reading
its staged contents), while leaving read-time protection on real `.env` files
intact.

Since 0.2.5-rc1, both configuration filenames use the same limited section/key grammar;
`.agent-guardignore` is not a gitignore file. The first readable UTF-8 file
wins, including an empty or malformed preferred file. Inspect the checker's
`exemption.source`, counts and diagnostics before assuming a configuration
was applied; `exempted` counts actual removed spans. Human checker and
sanitizer warnings use stderr and contain no configuration values. A warning
can coexist with effective legacy entries and does not authorize changing
the file or weakening a rule.

See `references/rules.md` for the frozen rule table, the exemption format and
the audit record shape; `references/channels.md` for the egress taxonomy.
