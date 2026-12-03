# 0.3.5 — Guarded config-edit onboarding fix and MCP Cleanup handoff guidance

Focused maintenance release fixing a broken onboarding example in the shipped
`exfil-guard` Skill and tightening MCP Cleanup discovery and task-status handoff
guidance with zero new production dependencies, zero runtime schema changes, and
zero storage or policy migration: `skills/exfil-guard/SKILL.md` corrects the
`agent-guard-config-edit` port commands from invalid `--type integer` to
`--type number` and adds a verified minimal `.agent-guard/config-edit-policy.json`
example; `adapters/mcp/server.py` and `docs/guides/mcp.md` clarify root vs.
subdirectory `cleanup_discover` `scopes` usage and sharpen `PARTIAL`/`UNKNOWN`
`cleanup_task_status` handoff wording (`unconfirmed` vs. `not_dispatched`,
unknown historical outcomes, receipt-scoped missing transaction IDs, and
present-at-inspection visibility), backed by SDK-free and real-stdio description
regression checks.

本维护版本在零新增生产依赖、不改变运行时接口与存储／策略格式的前提下，聚焦修补
`0.3.4` 随包上手示例并收紧 MCP Cleanup 交接契约：`skills/exfil-guard/SKILL.md`
将 `agent-guard-config-edit` 端口示例由报错的 `--type integer` 修正为
`--type number`，并补齐经正式包复验的最小 `.agent-guard/config-edit-policy.json`
配置与既有策略合并提示；`adapters/mcp/server.py` 与 `docs/guides/mcp.md`
明确 `cleanup_discover` 根目录省略 `scopes`、子目录传相对路径的用法，并在
`PARTIAL` 与 `UNKNOWN` 任务交接中严格区分 `unconfirmed` 与 `not_dispatched`、
保持未确认项的历史结果未知、将缺失事务号限定于任务回执且与检查时目录可见性分开表述，
同步补充无 SDK 与真实 stdio 工具描述回归断言。

## Changes

### Exfil-guard Skill & onboarding documentation

- **Fix `agent-guard-config-edit` port examples and add minimal policy snippet:**
  Replaces invalid `--type integer` (which exits `2` with `INVALID_ARGUMENT`)
  with the supported `--type number` in both the preview and operator `--apply`
  examples, and documents a minimal workspace-root `.agent-guard/config-edit-policy.json`
  snippet together with non-destructive merge instructions when a policy or file
  entry already exists. Verified end-to-end against the shipped `0.3.4` CLI
  (`PREVIEW_OK`, `POLICY_MISSING`, `KEY_NOT_ALLOWED`, `TTY_REQUIRED`, and
  interactive terminal `APPLY`).
  See [Guarded config editing](../../skills/exfil-guard/SKILL.md#guarded-config-editing).

### Delete-guard MCP handoff & regressions

- **Clarify `cleanup_discover` root vs. subdirectory scopes:** Updates the MCP
  `cleanup_discover` tool description to state explicitly that omitting `scopes`
  queries the workspace root while a known subdirectory takes its literal
  workspace-relative path (for example `scopes=["build"]`), and instructs
  handoffs to report both the recorded receipt state and current path
  visibility.
  See [Cleanup observations](../guides/mcp.md#cleanup-observations-unreleased).
- **Tighten `cleanup_task_status` `PARTIAL` / `UNKNOWN` handoff wording:**
  Updates `cleanup_task_status.description` and aligns the MCP guide so
  handoffs keep `unconfirmed` roots distinct from `not_dispatched` roots, leave
  historical outcomes for `unconfirmed` roots unknown, describe a missing
  transaction ID strictly as absent from the task receipt rather than claiming
  no transaction occurred, and report visible paths as present at inspection
  time.
  See [MCP task handoff](../guides/mcp.md#reviewed-maintenance-tasks-030-development).
- **Lock handoff tool descriptions in Core and MCP tests:** Adds SDK-free
  `McpBootstrapTests` assertions covering key `cleanup_discover` and
  `cleanup_task_status` contract phrases (executed across all Python `3.9`–`3.13`
  Core CI jobs) plus real-stdio `tools/list` parity assertions in
  `McpProtocolTests`.

## Upgrade

Check the exact [GitHub Release](https://github.com/mokuyoaxis/agent-guard/releases/tag/0.3.5)
and [npm version](https://www.npmjs.com/package/@mokuyoaxis/agent-guard/v/0.3.5)
before registry installation. If unavailable, use a reviewed checkout or a
checked local archive.

Keep doctor, CLI, MCP server, and linked Skills on the same installation.
Version `0.3.5` retains the `0.3.4` CLI/MCP surface (**17 npm CLI entrypoints**,
**15 default / 16 Codex MCP tools**, **7 `exfil-guard` Skill entrypoints**),
introduces no new production dependencies, and requires no recovery manifest,
policy, or session-accounting migration. Because local doctor runtime
fingerprints include `package.json`, an existing baseline recorded against
`0.3.4` or earlier may report `DRIFTED` after upgrading; review the change
before writing a new baseline.

Core/CLI requires Python 3.9+ and Git. Optional MCP retains Python 3.10+ and
`mcp==2.3.0`. TOML `safe_view` and Kimi TOML doctor helpers require Python
3.11+. Existing platform boundaries are unchanged (`agent-guard-exfil-export`
and `safe_read` require POSIX descriptors; `agent-guard-config-edit` requires
Linux with descriptor and xattr inspection; `doctor workspace` and recovery
manifest coverage run cross-platform).

## Validation and scope

This release builds on the `0.3.0` host acceptance baseline recorded in
[maintenance acceptance](../reports/test-report-maintenance-0.3.0.md) and the
`0.3.4` Cursor CLI opt-in stdio MCP validation. Pre-release validation covers
full 15-job cross-platform CI across the `0.3.5` maintenance commits (Linux and
macOS Python `3.9`–`3.13`, Optional MCP SDK `2.3.0` Python `3.10`/`3.13`, Node
22 DSH/dotenv checks, and Windows Core RC Python `3.13`), SDK-free and
real-stdio MCP tool-description regressions, isolated-install verification of
the candidate archive (installed `agent-guard-mcp` 15-tool stdio description
readback and root discovery plus installed `exfil-guard` Skill config-edit
preview/refusal checks), repository corpus noise and Markdown link checks,
synthetic paired read-only `PARTIAL`/`UNKNOWN` handoff observations and a
real-operator `agent-guard-config-edit` terminal `APPLY` walkthrough, plus
tag-pinned M01/M02 release rendering and dual-channel artifact verification.
Follow
[development CI](https://github.com/mokuyoaxis/agent-guard/actions/workflows/ci.yml)
for exact commit-level runs.

Synthetic handoff observations cover bounded single-host read-only replay and do
not claim general multi-model reliability. Explicit MCP tools remain separate
from native shell/editor interception and OS sandboxing, Claude Code
model-backed maintenance remains deferred, Kimi's standalone Lab capture helper
remains pinned to `2.1.1`, and manual GC remains explicit with no automatic
purge; see the [capability matrix](../guides/harness-capabilities.md).
