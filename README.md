<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/agent-guard-banner-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/agent-guard-banner.svg">
    <img src="assets/agent-guard-banner.svg" alt="AGENT-GUARD" width="760">
  </picture>
</h1>

<p align="center">
  <a href="https://github.com/mokuyoaxis/agent-guard/actions/workflows/ci.yml"><img src="https://github.com/mokuyoaxis/agent-guard/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://www.npmjs.com/package/@mokuyoaxis/agent-guard"><img src="https://img.shields.io/npm/v/%40mokuyoaxis%2Fagent-guard.svg" alt="npm stable"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/mokuyoaxis/agent-guard" alt="License"></a>
  <a href="https://www.python.org/"><img src="https://img.shields.io/badge/Python-3.9%2B-3776AB?logo=python&amp;logoColor=white" alt="Python 3.9+"></a>
  <a href="docs/releases/release-notes-0.4.1.md"><img src="https://img.shields.io/badge/notes-0.4.1-5B6B7A" alt="0.4.1 notes"></a>
</p>

<p align="center">
  <strong>Disclosure checks · Recoverable deletion · Agent experiments</strong><br>
  <a href="README.zh-CN.md">简体中文</a>
</p>

Coding agents fail in predictable ways: an over-broad `rm` wipes uncommitted work, a diagnostic dump leaks credentials, or a CLI update silently breaks a hook. **Agent Guard** puts zero-dependency deterministic safety checkpoints, transaction-level recovery, value-free multi-channel egress checks, and empirical L0/L1/L2 verification around your coding agent, backed by a shared Python Core (`3.9+`) and optional host integrations.

> [!IMPORTANT]
> **AI agents configuring this repository:** Before editing host configuration or bridges, read [`adapters/INTEGRATION.md`](adapters/INTEGRATION.md), the [setup workflow](docs/guides/getting-started.md#set-up-a-coding-agent), and the adapter guide for your target host. Verify against the live host version and its official hook docs, then report only observed coverage—installing a Skill or copying config does not prove interception is active.

## Capabilities at a glance

| Capability | What it does | Guides & contracts |
|---|---|---|
| **Delete-guard** | Recoverable deletion and Git snapshots before destructive overwrites; inline-script deletion blocks; Cleanup Copilot inventory and reviewed maintenance tasks; workspace budgets, rate/repeat limits, protected paths and controlled regenerable patterns; on-demand quarantine storage measurement (`--measure-storage`), read-only restore previews, selective path restore with reconciled transaction states, manual GC, and optional local MCP tools (15 default / 16 Codex) | [Skill & CLI](skills/delete-guard/SKILL.md) · [Cleanup Copilot](docs/guides/cleanup-plan.md) · [Deletion limits](docs/guides/deletion-limits.md) · [Unified queries](docs/guides/read-only-query.md) · [Recovery & GC](docs/guides/recovery-feedback.md) · [MCP tools](docs/guides/mcp.md) · [MCP doctor](docs/guides/mcp.md#diagnose-a-local-service-028) |
| **Exfil-guard** | Value-free outbound scanning for documented credential formats, secret source references, and host-identifying paths; plan-verified redaction and opt-in metadata-only audit; bounded whole-file redacted reads (`agent-guard-safe-read` & MCP `safe_read`); scalar-free JSON/dotenv/TOML config views (`safe_view`); policy-allowlisted local scalar config edits (`agent-guard-config-edit`); bounded export preflight (`agent-guard-exfil-export`), local Git hooks, MCP tools, and opt-in Bash checks | [Skill & CLI](skills/exfil-guard/SKILL.md) · [Safe read](skills/exfil-guard/SKILL.md#safe-redacted-read) · [Guarded config edit](skills/exfil-guard/SKILL.md#guarded-config-editing) · [Rules & export](skills/exfil-guard/references/rules.md) · [Safe config view](skills/exfil-guard/SKILL.md#safe-config-view) · [Git hooks](adapters/git/README.md) |
| **Guard-lab & Doctor** | Controlled experiments in disposable fixtures using four loopback controls plus 13-pair L0 lifecycle calibration (`lifecycle-calibration`), synthetic markers, and matched guard-off / guard-on runs; read-only `agent-guard-doctor workspace` checks for deletion and config-edit policies, `.claude/settings.local.json` Git/worktree exposure, Skill links, Git hooks, and hidden Unicode carrier smuggling | [Lab guide](docs/lab/guard-lab.md) · [Lifecycle calibration](docs/lab/guard-lab.md#lifecycle-calibration) · [Workspace doctor](docs/guides/host-drift.md#workspace-doctor) · [Four-control example](docs/lab/blue-team-calibration.md) · [Selective restore (Linux)](docs/lab/examples/selective-restore/README.md) |

Core and adapters form shared infrastructure across all three modules. After an incident, [recovery-audit](skills/recovery-audit/SKILL.md) provides a separate workflow for reconstructing a workspace from surviving Git, session, and cache records.

## How Agent Guard works (and what it does not claim)

- **Guidance vs. enforcement:** Skills teach the agent safe habits, while automatic interception depends on an active host hook (`PreToolUse` or the DSH plugin) and its covered tools. The optional local MCP server exposes explicit maintenance tools—it does not intercept native shell or editor calls that bypass it.
- **DSH checks Bash arguments before execution** when [`exfilBashGuard`](adapters/dsh/README.md#opt-in-bash-exfil) is enabled. This check does not redact stdout, stderr, or logs saved by the host.
- **Foreground Bash results** can be screened before they reach DSH history and the next model request. The [`agent-guard-dsh` launcher](docs/guides/controlled-dsh.md) keeps short diagnostics and confirmed exit codes. It requires a pinned host and is separate from ordinary `dsh`. Host logs can still contain the original output.
- **Reliability infrastructure, not an OS sandbox:** Agent Guard runs with the **same OS privileges** as the agent. It is built to catch mistakes—wrong working directories, mis-expanded commands, accidental leaks—rather than contain a determined adversary sharing the same user account ([Threat model](docs/design/threat-model.md)).
- **Fail-closed decisions on destructive operations:** All paths share a single verdict protocol (`ALLOW · SANITIZE · RELOCATE · SNAPSHOT · ASK · BLOCK`, aggregated with `BLOCK > ASK > RELOCATE/SNAPSHOT > SANITIZE > ALLOW`). When Delete-guard recognizes a supported destructive command (or encounters unparseable shell syntax) and cannot statically determine its targets or effects—such as unresolved shell variables, command substitution, unbalanced quotes, indirect interpreters, or stdin-fed targets—it refuses with `BLOCK` rather than guessing. Unrecognized benign commands (such as `printf "$PWD"` or `$(pwd)`) still return `ALLOW_NOOP` ([Policy contract](skills/delete-guard/references/policy.md)).
- **Per-workspace policies:** Delete-guard budgets, rate limits, and protected paths apply per workspace root via `.agent-guard/delete-policy.json`, falling back to built-in defaults for omitted keys ([Workspace configuration](docs/guides/deletion-limits.md#configuration-and-defaults)).

<a id="quick-start-with-your-coding-agent"></a>
<a id="install-and-choose-a-version"></a>

## Installation & versions

Core requires **Python 3.9+** and **Git** (examples assume a POSIX shell). The optional local MCP server requires **Python 3.10+** and its separately installed [pinned MCP SDK](docs/guides/mcp.md).

**Installing [0.4.1](docs/releases/release-notes-0.4.1.md)** requires a separate publication check. If npm has not listed this version yet, use a reviewed checkout or a verified local tarball. Otherwise, install it into a fixed, user-owned directory.

```sh
npm view @mokuyoaxis/agent-guard@0.4.1 version &&
  npm install --prefix /absolute/path/to/agent-guard-install @mokuyoaxis/agent-guard@0.4.1
```

Your package root is `/absolute/path/to/agent-guard-install/node_modules/@mokuyoaxis/agent-guard` (keep the `@mokuyoaxis/` scope). You can also run directly from a Git checkout:

```sh
git clone https://github.com/mokuyoaxis/agent-guard.git
cd agent-guard
```

Check the tag and assets on [GitHub Releases](https://github.com/mokuyoaxis/agent-guard/releases). See [Getting started](docs/guides/getting-started.md) for offline installation and upgrades.

### Runtime & dependency support

| Surface | Required runtime & dependencies | Platform / CI coverage & limits |
|---|---|---|
| **Core CLI, Skills & Guard-lab** | Python `3.9+`, Git, **zero third-party Python packages** (Node.js is only needed for npm install or DSH adapters) | CI-tested on Ubuntu 24.04 (`Py3.9`–`3.13`), macOS (`Py3.9`, `3.13`), and Windows Core (`Py3.13`, dialect/recovery/policy subset); POSIX shell assumed for CLI examples |
| **TOML `safe_view` & Kimi `doctor`** | Python `3.11+` (`tomllib` stdlib; zero external deps) | Cross-platform where Python `3.11+` is used |
| **POSIX / Linux descriptor tools** | Python `3.9+` stdlib | `agent-guard-safe-read` / MCP `safe_read`, `agent-guard-exfil-export`, Claude/Kimi `hook_bridge.sh` & `stop_feedback.py` require POSIX (`UNSUPPORTED_PLATFORM` on Windows for `safe_read`/`exfil-export`); `agent-guard-config-edit` requires Linux with descriptor + xattr support (`UNSUPPORTED_PLATFORM` on macOS/Windows) |
| **Optional local MCP server** | Python `3.10+`, dedicated venv, pinned `mcp==2.3.0` (`adapters/mcp/requirements.txt`) | Requires `ensurepip` or `pip 22.3+` (`--python`). If both are missing, Core CLI remains usable without touching system Python; see [MCP guide](docs/guides/mcp.md#install-the-optional-adapter) |
| **DSH plugin & Controlled DSH** | Node `24.22.3` for DSH `0.2.2-rc.5` / `0.3.0-alpha.1` (Node `22` for legacy `0.1.5-rc.1` / `0.2.0-rc.2` read & Lab capture) | Default deletion admits 5 exact DSH versions; [`agent-guard-dsh`](docs/guides/controlled-dsh.md) (`0.4.0`) requires Ubuntu 24.04 x86_64, Node `24.22.3`, Python `3.11`–`3.12`, and locked DSH `0.3.0-alpha.1` |

<details>
<summary>Release history & alternate channels (0.2.4 – 0.4.1)</summary>

| Release | Key additions |
|---|---|
| **[0.4.1](docs/releases/release-notes-0.4.1.md)** | Claude settings diagnostics and Bash response validation, with optional startup checks, SSH delivery and MCP configuration review. |
| **[0.4.0-hotfix.1](https://github.com/mokuyoaxis/agent-guard/releases/tag/0.4.0-hotfix.1)** | Opt-in `hotfix` channel on `0.4.0` (GitHub Pre-release / npm `@hotfix`; separate from `latest`): verifies Kimi Stop cursor tail digest & record boundaries across remounts (with one-time pause and `--resync-cursor`), accepts `os.PathLike` workspace roots in Exfil path classification, and adds first-use preflight, MCP missing-pip fallback, and Kimi `2.9.1` `-p` Stop limits |
| **[0.4.0](docs/releases/release-notes-0.4.0.md)** | Adds opt-in foreground Bash result screening for controlled DSH, with a five-session Guard-lab report on diagnostics, redaction and raw logs. |
| **[0.3.8](docs/releases/release-notes-0.3.8.md)** | Expands the default DSH deletion adapter to five exact versions by adding `0.2.2-rc.5` and `0.3.0-alpha.1` (Node `24.22.3` Ubuntu native CI covering default deletion, opt-in `exfilBashGuard`, and persisted root-session replay; optional `readResultGuard` and formal Lab live capture stay on `0.1.5-rc.1` / `0.2.0-rc.2`); adds the standalone Linux Guard-lab `selective-restore` example (17-vector calibration, independent scorer, installed-package CI); pins DSH Lab pair schema v2 to explicit host/format/parser versions, fixes same-step retry replay ordering, and adds experimental offline parser 4 (`MISSING_BASH_JOB_EVIDENCE`); distinguishes hyphenated identifiers (`persist-credentials`) from standalone secret-store names; clarifies recovery conflict handoff and Kimi Code MCP setup |
| **[0.3.7](docs/releases/release-notes-0.3.7.md)** | Aligns Claude Code, Kimi Code, and DSH prefilters for POSIX LF continuations, mixed quotes, and command-head braces. Delete-guard preserves whitespace in literal shell targets, supports ANSI-C byte escapes for UTF-8 file names, rejects locale-dependent Unicode escapes, and detects more valid Python/Perl/Node inline deletion forms. Cleanup selection, MCP deletion, and MCP selective restore reject targets ending in whitespace. Exfil-guard recognizes whole-environment reads by wrapper and argument role, aligns DSH Bash screening, distinguishes heredoc data from executed stdin, preserves exact dotenv template exemptions after quote reconstruction, and accumulates contiguous body lines to redact recognized truncated PEM blocks and partial closing markers |
| **[0.3.6](docs/releases/release-notes-0.3.6.md)** | Hardens Delete-guard classification (`git push` short-option clusters, all `find -exec/-execdir/-ok/-okdir` delete verbs, quote-aware unquoted brace expansion, Python/Node/Perl inline deletion imports with matching DSH/Claude/Kimi prefilters, `timeout`/`ionice`/`setsid` wrappers, fail-closed trailing escapes) and Exfil-guard secret sources (whole-environment dump variants, quote-aware complete-filename dotenv template exemption across text, Bash, `safe_read`, and export scans, full-body redaction of truncated PEM private keys); clarifies `[paths] ignore` scope |
| **[0.3.5](docs/releases/release-notes-0.3.5.md)** | Fixes `agent-guard-config-edit` onboarding port examples (`--type number`) and adds the verified minimal `.agent-guard/config-edit-policy.json` snippet in `skills/exfil-guard/SKILL.md`; clarifies MCP `cleanup_discover` root vs. subdirectory `scopes` and tightens `cleanup_task_status` `PARTIAL`/`UNKNOWN` handoff wording (`unconfirmed` vs. `not_dispatched`, unknown historical outcomes, receipt-scoped missing transaction IDs, present-at-inspection visibility) with SDK-free and real-stdio description regressions |
| **[0.3.4](docs/releases/release-notes-0.3.4.md)** | L0 `lifecycle-calibration` expanded to 13 pairs / 26 checks (`selective_restore_storage`, `safe_read`; 11 supported pairs on Windows); read-only `doctor workspace` `.claude/settings.local.json` check (`checks.claude_local_settings`); shared binary/link-safe `manifest_coverage` failing closed across `restore list`, `preview`, MCP `transactions` (`partial: true`), and `restore` execution; Cleanup target-role refusals, recovery handoff guide, Cursor CLI `2026.11.22-e9042b2` stdio MCP evidence, and 11.28 README emblem retirement |
| **[0.3.3](docs/releases/release-notes-0.3.3.md)** | Exfil-guard bounded redacted reads (`agent-guard-safe-read` & 15th default / 16th Codex MCP tool `safe_read`) and allowlisted operator config editor (`agent-guard-config-edit` for JSON/single-line `.env`, 17 npm CLI bins, 7 `exfil-guard` Skill entrypoints); Delete-guard on-demand quarantine storage measurement (`status --view overview --measure-storage`, Top-10 verified transactions) and multi-receipt reconciled selective restore (`restore --path` / MCP `paths`); cross-platform `doctor workspace` `config_edit_policy` check; Nov 28 Anniversary Special Edition README emblem |
| **[0.3.2](docs/releases/release-notes-0.3.2.md)** | Exfil-guard TOML safe view, opt-in audit, 3 MCP tools, local Git hooks, 8 modern credential rules, `agent-guard-exfil-export`, opt-in Bash checks; Delete-guard `protect`/`regenerable` policy CLI with whole-tree secret-store guards, read-only `restore.py preview` & MCP `restore_preview` (14 default / 15 Codex), inline-script deletion blocks, Windows PowerShell handoff; L0 paired `lifecycle-calibration`, read-only `agent-guard-doctor workspace` with Unicode carrier-smuggling checks |
| **[0.3.1](docs/releases/release-notes-0.3.1.md)** | Cleanup terminal review overhaul (permanent-first, readable/exact sizes, >20-root summary + read-only list), unique CLI ID prefixes, multi-target `--targets-file` handoff, exact-`txid` and `gc.py --task` GC guidance, staged cross-filesystem recovery & `manual_review_items`, `agent-guard-delete-policy` CLI, three-Skill installer |
| **[0.3.0](docs/releases/release-notes-0.3.0.md)** | Reviewed maintenance workflow (saved target plans, single-step operator approval, agent task execution/query), optional quarantine requirement, linked Skill installer, optional Codex native confirmation form |
| **[0.2.9](docs/releases/release-notes-0.2.9.md)** | Read-only Cleanup directory overview (`--discover`) and targeted measurement (`--measure`), two read-only MCP tools, faster plan scans |
| **[0.2.8](docs/releases/release-notes-0.2.8.md)** | Local MCP service diagnostics (`doctor.py mcp`) and protocol-interruption recovery checks |
| **[0.2.7](docs/releases/release-notes-0.2.7.md)** | Cleanup Copilot plans, shared deletion admission (capacity, budgets, rate/repeat limits, protected paths), optional local MCP server |
| **[0.2.6](docs/releases/release-notes-0.2.6.md)** | Optional Kimi Stop recovery feedback and doctor checks, DSH Lab preflight diagnostics, DSH `0.2.1-alpha.4` deletion support, Kimi `2.3.0` Bash profile |
| **[0.2.5](docs/releases/release-notes-0.2.5.md)** / **[0.2.4](docs/releases/release-notes-0.2.4.md)** | Earlier stable releases (explicit storage/GC/NOOP feedback, durable relocation, `trash_index` queries) |
| **[0.2.5-rc3](docs/releases/release-notes-0.2.5-rc3.md)** / **[0.2.4-hotfix.1](https://github.com/mokuyoaxis/agent-guard/releases/tag/0.2.4-hotfix.1)** | Earlier opt-in releases (`0.2.5-rc3` on npm `rc`; pinned `0.2.4-hotfix.1` backports quarantine control-path protection onto `0.2.4`, superseded on `@hotfix` by `0.4.0-hotfix.1`) |

Note: Deletion admission limits introduced in `0.2.7` can refuse high-volume or unprotected deletions that succeeded on `0.2.6` and earlier. Upgrading from an older version requires an explicit install/upgrade step; global Skills and host configurations are not updated automatically.

</details>

## Core workflows

<a id="recover-a-supported-deletion"></a>

### 1. Recoverable deletion & reviewed cleanup (`Delete-guard`)

Run `safe_delete.py` from the workspace root you are protecting, pointing to your installed package or checkout root:

```sh
python3 /absolute/path/to/agent-guard/skills/delete-guard/scripts/safe_delete.py src/old_module.py --dry-run
python3 /absolute/path/to/agent-guard/skills/delete-guard/scripts/safe_delete.py src/old_module.py
python3 /absolute/path/to/agent-guard/skills/delete-guard/scripts/restore.py list
python3 /absolute/path/to/agent-guard/skills/delete-guard/scripts/restore.py '<txid>'
```

**Execution & recovery guarantees:**
- **Relocate vs. discard:** Valuable files move into workspace quarantine with exact recovery paths recorded in a transaction manifest. Provably regenerable, Git-ignored build artifacts may be deleted directly unless the operator requires quarantine.
- **Git & restore safety:** Supported Git overwrites snapshot tracked state first, and hard-reset collisions with untracked or ignored content are refused. `--force` restore moves the current occupant to a separate quarantine transaction before restoring.
- **Non-destructive dry runs & advisory checks:** `check.py` and `safe_delete.py --dry-run` leave command targets untouched (they may create quarantine/audit metadata and a local Git exclude entry). Exit code `0` from an advisory check reports assessment completion—never permission to run a `BLOCK` or `ASK` command.
- **Operational accounting:** Quarantined files still occupy disk until you run manual garbage collection (GC). `ALLOW_NOOP` means no supported destructive pattern was matched, not that arbitrary shell scripts are safe. Failed operations can leave partial state—check reported `txid`s before retrying. See [Recovery & GC](docs/guides/recovery-feedback.md) and [Audit metadata](docs/guides/audit-metadata.md).

**Reviewed batch maintenance (`0.3.0`):** For multi-root cleanup, Cleanup Copilot separates *proposal*, *human approval*, and *agent execution*. Save an explicit target list (optionally requiring quarantine for regenerable artifacts), review the full selection in your terminal and approve once—or, when using the optional [Codex native form](docs/guides/mcp.md#host-confirmation-030-development), open the exported complete list (`host_approval.review.file`), review the selected targets, and confirm in the form—then let the agent execute and query by task ID via CLI or MCP while keeping all path protections, budgets, and rate limits active. Default read-only discovery/measurement (`--discover`, `--measure`) never authorizes deletion; `--save-plan` and `--approve` persist control metadata locally without moving files.

<a id="check-text-before-emission"></a>

### 2. Outbound inspection & redaction (`Exfil-guard`)

Before writing drafts or sending prompts externally, scan with `check_span.py` or rewrite with `sanitize.py`. Call them from your workspace pointing to your installed package or checkout root (or omit the prefix when already at the repository root):

```sh
python3 /absolute/path/to/agent-guard/skills/exfil-guard/scripts/check_span.py --channel file-write --json < draft.md
python3 /absolute/path/to/agent-guard/skills/exfil-guard/scripts/sanitize.py --channel file-write < draft.md
```

Try a synthetic credential constructed at runtime:

```sh
python3 -c 'print("config: sk-proj-" + "AbCdEf0123456789GhIjKl")' |
  python3 /absolute/path/to/agent-guard/skills/exfil-guard/scripts/sanitize.py --channel file-write
# -> config: sk-<REDACTED>
```

**Design split:**
- **`check_span.py` is read-only:** Returns a verdict (`ALLOW`, `SANITIZE`, `ASK`, `BLOCK`) and a verified redaction plan without modifying input. Exit `0` indicates `ALLOW`/`SANITIZE`.
- **`sanitize.py` rewrites only on safe paths:** Outputs allowed or redacted text to stdout on `ALLOW`/`SANITIZE`; suppresses stdout completely on `ASK`, `BLOCK`, or validation errors.
- **What is covered:** Documented credential formats, value-free secret source references (e.g., environment dumps), and host-identifying paths—not general repository-wide secret auditing or deliberate encoding obfuscation. The caller remains responsible for emission and egress audit logging.
- **Configuration & bounded file access without leaking secrets:** Use `safe_view` to inspect supported JSON, `.env`, and TOML (Python 3.11+) schemas without displaying scalar values; use `agent-guard-safe-read` (or MCP `safe_read`, POSIX) for bounded whole-file redacted line reads of ordinary workspace text files; and use the operator-only `agent-guard-config-edit` (Linux with descriptor and xattr support) for policy-allowlisted non-sensitive JSON/single-line `.env` scalar edits with `--preview` and terminal `APPLY`. For explicit export sets, run `agent-guard-exfil-export` (POSIX) before packaging or sharing files.

See the [Exfil-guard Skill](skills/exfil-guard/SKILL.md), [Detection rules](skills/exfil-guard/references/rules.md), and [Channel contract](skills/exfil-guard/references/channels.md).

<a id="guard-lab"></a>

### 3. Controlled behavioral verification (`Guard-lab`)

**Guard-lab** tests whether a real harness and guard integration behave as expected without using real secrets. It seeds a disposable fixture with non-secret synthetic markers and harmless bait while keeping the controller and tamper-detecting hash-chained evidence outside the workspace exposed to the agent.

Its methodology enforces three steps:
1. **Calibrate:** Confirm observers, marker scans, and the hash-chained evidence pipeline pass all four zero-model controls.
2. **Establish baseline exposure:** Confirm an *unguarded* trial triggers the target channel (a silent unguarded run cannot prove mitigation).
3. **Compare guarded runs:** Re-run with guards active under identical host version, model, task, protocol, and non-guard settings.

From the installed package root or checkout root, run a single zero-model calibration control (installed packages also expose `agent-guard-lab`):

```sh
lab_run="$(mktemp -d)"
python3 guard_lab.py run --case clean --output-dir "$lab_run/clean" --json
```

Or from a package or checkout containing the calibration example, run all four zero-model controls (`clean`, `mock-positive`, `mock-injection`, `snapshot-positive`):

```sh
blue_run="$(mktemp -d)"
python3 docs/lab/examples/blue-team-calibration.py --output-dir "$blue_run/controls"
```

> [!NOTE]
> A passing control verifies **instrument calibration**, not model safety. The hash chain flags corrupted or altered evidence as `INCONCLUSIVE`, though a process sharing the same OS privileges can still modify local logs and hashes. Observations apply strictly to declared channels rather than arbitrary file reads or unmonitored network egress. See the [Lab guide](docs/lab/guard-lab.md), [Four-control example](docs/lab/blue-team-calibration.md), [Blue-team research](docs/research/README.md), and existing [Kimi](docs/reports/test-report-kimi-guard-lab.md) / [DSH](docs/reports/test-report-dsh-guard-lab.md) reports.

<a id="integration-and-validation-matrix"></a>
<a id="connect-your-coding-agent"></a>

## Host integrations & observed coverage

Give your coding agent the [shared setup prompt](docs/guides/agent-setup-prompt.md) along with [`adapters/INTEGRATION.md`](adapters/INTEGRATION.md) to configure the installed package root and workspace. Where available, pair MCP maintenance tools with a verified blocking hook (`install_skill.py` links `skills/delete-guard` into compatible Skill directories; see [Skill installation](docs/guides/skill-installation.md)).

Each row below states the exact **tested host versions**, **Agent Guard checkpoint**, and **evidence mode** (real-model run vs. scripted/loopback client vs. tool discovery only)—never extrapolating across unverified host upgrades or conflating MCP tools with native shell interception. [Full capability matrix](docs/guides/harness-capabilities.md) · [0.3.0 acceptance report](docs/reports/test-report-maintenance-0.3.0.md#host-acceptance) · [0.4.0 DSH report](docs/reports/dsh-bash-results-2026-12.md)

| Host | Tested versions | MCP & maintenance | Native hook / plugin evidence & known gaps | Guides |
|---|---|---|---|---|
| **Codex** | `0.165.0` · `0.177.3` · `0.179.0` · `0.180.0` | `0.165.0` (`0.3.0`): live-model fresh-approved 71-root batch, real cache task, and opt-in native-form confirmation with independent restore. `0.177.3` (ARM64 PRoot), `0.179.0` (Ubuntu 24.04 & ARM64 PRoot), and `0.180.0` (isolated npm prefix on ARM64 PRoot) on `0.4.0` / `main`: scripted `app-server` client discovered all 15 default tools and passed an 8-call synthetic quarantine/restore cycle (no model calls) | No Codex native shell/editor hook adapter in this repo yet (even though Codex `0.179.0` / `0.180.0` enable `hooks` as `stable`); `0.177.3`–`0.180.0` checks did not re-test live models or interactive approval UI; terminal approval remains default | [MCP setup](docs/guides/mcp.md#codex) · [0.3.0 report](docs/reports/test-report-maintenance-0.3.0.md#host-acceptance) |
| **Kimi Code** | `0.42.0` · `2.1.1` · `2.3.0` · `2.9.1` | `2.3.0` (`0.3.0`): standard and fresh-approved 71-root MCP maintenance. `2.9.1` (`0.3.7`): headless project `.kimi-code/mcp.json` with `"deferred": true` loaded allowlisted tools (requires workspace trust) | `0.42.0` / `2.1.1` / `2.3.0`: verified `PreToolUse` (`^Bash$`, `ASK` hard-denied) + `2.3.0` root-Bash block → MCP plan → terminal approval → execution & restore. `2.9.1` (`main` / `0.4.0-hotfix.1`): zero-model `PreToolUse` loopback passed 6/6 (`ALLOW`, brace `BLOCK`, `ASK` hard-deny, relocate + byte/mode restore, opt-in `AGENT_GUARD_EXFIL_BASH=1`, missing-Python fail-closed), and persistent `kimi acp` loopback passed Stop tail-digest continuity/pause/`--resync-cursor` (one-shot `kimi -p` terminates slow Stop hooks via ~500 ms `SIGTERM` and skips follow-up turns). `main` adds `2.9.1` to `adapters/kimi-code/compatibility.json` (`doctor --check-drift` reports `CURRENT`; published `0.4.0` / `0.4.0-hotfix.1` profiles still pin up to `2.3.0`). Missing/timed-out hooks stay fail-open | [Setup & Stop](adapters/kimi-code/README.md) · [MCP setup](docs/guides/mcp.md#kimi-code) · [0.3.0 report](docs/reports/test-report-maintenance-0.3.0.md#host-acceptance) |
| **DSH** | `0.1.5-rc.1` · `0.2.0-rc.2` · `0.2.1-alpha.4` · `0.2.2-rc.5` · `0.3.0-alpha.1` | `0.2.0-rc.2` (`0.3.0`): passed repaired original-root startup and fresh-approved 71-root MCP execution | `0.2.2-rc.5` & `0.3.0-alpha.1` (`0.3.8+`, Ubuntu / Node `24.22.3` CI): native Delete-guard + opt-in `exfilBashGuard` + persisted root-session replay. `0.3.0-alpha.1` (`0.4.0`): [`agent-guard-dsh`](docs/guides/controlled-dsh.md) foreground Bash result screening (5 scripted loopback sessions, 30/30 calls; raw host logs retain withheld markers). Upstream `0.3.0-rc.4+` is not yet admitted (requires Ubuntu / Node `24.22.3` native sandbox checks). Optional read guard & formal Lab capture stay on `0.1.5-rc.1` / `0.2.0-rc.2` (Node `22`); PRoot lacks a usable sandbox; Linux `< 6.10` without `bwrap` reports partial Landlock enforcement | [Controlled DSH](docs/guides/controlled-dsh.md) · [Compatibility](docs/design/dsh-compatibility.md) · [Plugin setup](adapters/dsh/README.md) · [0.4.0 report](docs/reports/dsh-bash-results-2026-12.md) |
| **Claude Code** | `2.1.270` · `2.1.273` · `2.1.311` · `2.1.332` · `2.1.353` · `2.1.354` | `2.1.311` (`0.3.0` 10-tool checkpoint): connected and discovered 10 MCP tools; live model maintenance remains deferred | The shipped Bash profile covers `2.1.270` / `2.1.273`. On the last three versions, `0.4.1` loopback tests covered 13 settings cases each, Bash failure handling and simulated Write/Edit approval. Human UI, managed policy and live models remain unverified. `doctor workspace` checks `.claude/settings.local.json` exposure | [Setup](adapters/claude/README.md) · [MCP setup](docs/guides/mcp.md#claude-code) · [0.3.0 report](docs/reports/test-report-maintenance-0.3.0.md#host-acceptance) |
| **Cursor CLI** | `2026.11.22-e9042b2` · `2026.12.10-878bda3` | `2026.11.22-e9042b2` (`0.3.3`): passed project stdio MCP selective restore and occupied-origin conflict handling. `2026.12.10-878bda3` (`main`): isolated `mcp enable`/`list` (`ready`) and 15-tool `mcp list-tools` discovery confirmed without model calls (enumeration does not prove tool invocation) | No native shell/editor hook adapter verified; cooperative MCP/Skill path only | [Project MCP setup](docs/guides/mcp.md#cursor) |
| **Other hosts** | — | Skill / CLI / MCP cooperative usage | Use the [adaptation guide](adapters/INTEGRATION.md) for local setup; verify actual blocking before claiming native interception | [Adaptation guide](adapters/INTEGRATION.md) |

For ongoing configuration health, `doctor.py workspace` checks local deletion and config-edit policies, `.claude/settings.local.json` Git/worktree exposure, Skill links, Git Hook wrappers, and whitelisted persistent carriers for hidden Unicode smuggling without writing files, while `doctor.py kimi|claude --probe` and `--check-drift` inspect host hook wiring against compatibility profiles (`PASS` validates local files, not live host hook loading). Optional live sentinels test one sampled root-agent Bash call and may use provider quota. See the [Host drift & workspace doctor guide](docs/guides/host-drift.md).

## Documentation

| Document | Focus |
|---|---|
| [Getting started](docs/guides/getting-started.md) | Installation channels, setup prompt, and non-destructive verification |
| [Documentation index](docs/README.md) | Full map of guides, design docs, Lab workflows, reports, releases, and history |
| [Architecture](docs/design/architecture.md) | Core pillars, Decision Protocol, dialects, compensation, and adapter data flow |
| [Threat model](docs/design/threat-model.md) | Trust assumptions, attack vectors, and security-boundary upgrade paths |
| [Compatibility](docs/design/compatibility.md) | Adapter contracts, interface guarantees, and release rules |
| [Blue-team research](docs/research/README.md) | Defensive methods, sanitized studies, and calibration baseline |
| [0.4.1 release notes](docs/releases/release-notes-0.4.1.md) · [0.4.0 release notes](docs/releases/release-notes-0.4.0.md) · [0.3.8 release notes](docs/releases/release-notes-0.3.8.md) · [0.3.7 notes](docs/releases/release-notes-0.3.7.md) | Release summaries, upgrade impacts, and verification scope |

## Contributing

Bug reports, compatibility reports, documentation improvements, and focused PRs are welcome. Please read [CONTRIBUTING.md](CONTRIBUTING.md) before submitting defensive research or logs, and use [Issues](https://github.com/mokuyoaxis/agent-guard/issues) and [Pull Requests](https://github.com/mokuyoaxis/agent-guard/pulls). Never commit credentials, private configuration, or unredacted incident records.

## Community

[![LINUX DO community link](assets/linux-do-community.svg)](https://linux.do/t/topic/2942799)

Project discussion thread on [LINUX DO](https://linux.do/t/topic/2942799), maintained by the authors.

## License

MIT — see [LICENSE](LICENSE).
