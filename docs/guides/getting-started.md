# Getting started / 入门指南

Agent Guard provides three independent paths: **Delete-guard** (recoverable deletion, Git snapshots, and reviewed workspace cleanup), **Exfil-guard** (pre-emission credential/path checks and safe config views), and **Guard-lab** (controlled behavioral experiments). CLI, Skill, and local MCP workflows work right out of the box without modifying host internals; add a compatible native blocking hook (`PreToolUse` or the DSH plugin) when you also want automatic interception of native shell calls.

Agent Guard 提供三条彼此独立的能力路径：**Delete-guard**（可恢复删除、Git 快照与审核后清理）、**Exfil-guard**（外发前凭据与本机路径检查、无标量配置视图）以及 **Guard-lab**（可控行为验测）。CLI、Skill 与本地 MCP 接入开箱即用；如果需要宿主自动拦截原生命令行调用，则另需启用并验证对应宿主的执行前阻塞 hook 或插件。

## Install Agent Guard

### Requirements

- **Core CLI & Skills:** Python `3.9+` and Git (examples assume a POSIX shell). No third-party Python packages required.
- **Optional local MCP server:** Python `3.10+` and a separately installed [pinned MCP SDK](mcp.md) (`npm` does not install Python dependencies). MCP exposes explicit tools and does not intercept shell or editor calls that bypass them.
- **Host-specific extras:** DSH `0.2.2-rc.5` and `0.3.0-alpha.1` default deletion are tested on Node `24.22.3` (see [DSH compatibility](../design/dsh-compatibility.md)); optional DSH native read prototype requires Node 22; TOML `safe_view` and Kimi TOML configuration helpers require Python `3.11+`; `agent-guard-exfil-export` and `agent-guard-safe-read` / MCP `safe_read` require POSIX file-descriptor operations (`UNSUPPORTED_PLATFORM` on Windows); `agent-guard-config-edit` preview and apply require Linux with descriptor operations and `os.listxattr`/`os.getxattr` (`UNSUPPORTED_PLATFORM` on macOS and Windows). Windows Core unit coverage does not establish native Windows hook-bridge support.

### Install 0.4.1 / 安装 0.4.1

Read the [0.4.1 upgrade notes](../releases/release-notes-0.4.1.md). The source version can precede npm publication. Use a reviewed checkout or verified local tarball until the exact version is listed. Choose a fixed, user-owned prefix to keep hook paths stable.

源码版本可能早于 npm 发布。请先阅读[升级说明](../releases/release-notes-0.4.1.md)。npm 尚未提供精确版本时，可从已审查的源码目录运行，或使用下方离线安装步骤。请将安装目录固定在自己有写权限的位置，避免 Hook 路径随会话改变。

```sh
npm view @mokuyoaxis/agent-guard@0.4.1 version &&
  npm install --prefix /absolute/path/to/agent-guard-install @mokuyoaxis/agent-guard@0.4.1
```

Your package root is `/absolute/path/to/agent-guard-install/node_modules/@mokuyoaxis/agent-guard`. Keep the `@mokuyoaxis/` scope. You can also run directly from a source clone (keep in mind that `main` may include post-release changes described in [unreleased notes](../releases/unreleased.md)):

```sh
git clone https://github.com/mokuyoaxis/agent-guard.git
cd agent-guard
```

For a published tarball, compare its SHA-256 with the checksum from the approved [GitHub Release](https://github.com/mokuyoaxis/agent-guard/releases). For a private build, confirm the digest with its reviewer before installing.

使用发布包前请核对 GitHub Release 中的 SHA-256。使用内部候选包时，先向独立审核人核实摘要。

### Upgrading Claude Code / 升级 Claude Code 接入

Keep the whole [Claude adapter](../../adapters/claude/README.md) together. Check the Bash bridge path and review the host failure policy. Add the optional Write/Edit matcher to the existing hook list only if you want MCP configuration review. If you use startup checks, review the changed files before creating a fresh baseline in a new directory. Keep the old state for recovery.

升级时请保留完整的 Claude 适配器目录，核对 Bash 桥接路径与失败策略。需要 MCP 配置审查时，将 Write/Edit 规则追加到现有列表，保留 Bash 规则。已启用启动检查的用户应先审查差异，再用新目录建立基线，保留旧记录。升级不会自动开启 SSH 外送。

The optional hook matches `.mcp.json` and `.claude.json` regardless of case.
It stops skipping `npx` options at the first `--`. A RED version warning and
an exact version request both require review when an MCP entry changes.
Scripted Claude Code 2.1.353 and 2.1.354 permission requests included the
reason. On 2.1.332 it appeared only in the event stream. Human approval
screens remain unverified. Inspect the original diff before approving.

可选 Hook 对 `.mcp.json` 和 `.claude.json` 的文件名忽略大小写，读取时保留原路径。
解析 `npx` 时只跳过首个 `--` 之前的已知选项。MCP 条目变更时，无论显示红色警告还是精确版本提示，都需要复核。
在模拟审批测试中，Claude Code 2.1.353 和 2.1.354 的审批请求包含审查理由，2.1.332 仅在事件流中提供理由。
尚未验证真人界面，批准前请核对原始差异。

<details>
<summary>Offline tarballs, alternate channels & upgrade impacts</summary>

- **Local tarball installation:**
  ```sh
  npm install --offline --ignore-scripts --legacy-peer-deps --no-audit --no-fund \
    --prefix /absolute/path/to/agent-guard-review \
    /absolute/path/to/mokuyoaxis-agent-guard-0.4.1.tgz
  ```
  The package root is `/absolute/path/to/agent-guard-review/node_modules/@mokuyoaxis/agent-guard`.
  From that directory, run `node -p "require('./package.json').version"` and check for `0.4.1`.
  安装完成后，进入上述包根目录，执行这条命令核实版本为 `0.4.1`。
- **Opt-in channels:** Maintenance hotfix `@mokuyoaxis/agent-guard@0.4.0-hotfix.1` ([GitHub](https://github.com/mokuyoaxis/agent-guard/releases/tag/0.4.0-hotfix.1) · [npm `@hotfix`](https://www.npmjs.com/package/@mokuyoaxis/agent-guard/v/0.4.0-hotfix.1)), prerelease `@mokuyoaxis/agent-guard@0.2.5-rc3` ([GitHub](https://github.com/mokuyoaxis/agent-guard/releases/tag/0.2.5-rc3) · [npm `@rc`](https://www.npmjs.com/package/@mokuyoaxis/agent-guard/v/0.2.5-rc3)), and pinned legacy backport `@mokuyoaxis/agent-guard@0.2.4-hotfix.1` remain explicitly selectable independently of `latest`.
- **Upgrading from `0.3.8` or earlier:**
  - `0.4.0` adds [an optional DSH launcher](controlled-dsh.md). Existing installations need no policy or recovery migration.
  - `0.3.8` expands the default DSH deletion adapter to five exact versions by adding `0.2.2-rc.5` and `0.3.0-alpha.1` (Ubuntu 24.04 / Node `24.22.3` native CI covering default deletion, opt-in `exfilBashGuard`, and persisted root-session replay; optional `readResultGuard` and formal Lab live capture stay on `0.1.5-rc.1` / `0.2.0-rc.2`), adds the standalone Linux Guard-lab `selective-restore` example, hardens DSH Lab pair schema v2 pinning and offline parser 4 (`MISSING_BASH_JOB_EVIDENCE`), refines Exfil-guard's hyphenated-identifier boundary (`persist-credentials`), and clarifies recovery conflict handoff and Kimi Code MCP setup. The release retains the existing CLI/MCP interfaces, dependencies, and storage/policy formats. Local doctor runtime fingerprints include `package.json`, so review a `DRIFTED` result before recording a new baseline.
  - `0.3.7` improves POSIX LF continuation handling and aligns Claude/Kimi/DSH prefilters for continuations, mixed quotes, and command-head braces. Shell classification preserves literal target whitespace, supports ANSI-C byte escapes for UTF-8 file names, rejects locale-dependent `\u`/`\U` escapes, and covers more valid Python/Perl/Node inline deletion forms. Cleanup selection, MCP deletion, and MCP selective restore reject targets ending in whitespace. Exfil-guard recognizes whole-environment reads by wrapper and argument role, aligns DSH Bash screening, distinguishes heredoc data from executed stdin, preserves exact dotenv template exemptions after quote reconstruction, and accumulates contiguous body lines to redact recognized truncated PEM blocks and partial closing markers. The release retains the existing CLI/MCP interfaces, dependencies, and storage/policy formats. Local doctor runtime fingerprints include `package.json`, so review a `DRIFTED` result before recording a new baseline.
  - `0.3.6` hardens Delete-guard classification (`git push` short-option clusters, all `find` delete actions, unquoted brace expansion, inline interpreter deletion imports, `timeout`/`ionice`/`setsid` wrappers, fail-closed trailing escapes) and Exfil-guard secret sources (whole-environment dump variants, complete-filename dotenv template exemption, full-body truncated PEM redaction). Some previously allowed adjacent spellings are now refused or contained. Mentioning an exact dotenv template name is allowed and regular content scanning still applies. No new dependencies, CLI/MCP surface changes, or storage/policy migration.
  - `0.3.5` fixes the `agent-guard-config-edit` port examples in `skills/exfil-guard/SKILL.md` (`--type number`) with a verified minimal `.agent-guard/config-edit-policy.json` snippet, clarifies MCP `cleanup_discover` root vs. subdirectory scopes, tightens `cleanup_task_status` `PARTIAL`/`UNKNOWN` handoff wording (`unconfirmed` vs. `not_dispatched`, unknown historical outcomes, receipt-scoped missing transaction IDs, present-at-inspection visibility), and adds SDK-free and real-stdio description regressions—with no new dependencies, CLI/MCP surface changes, or storage/policy migration.
  - `0.3.4` expands L0 `lifecycle-calibration` from 11 to 13 pairs (26 checks; 11 supported pairs on Windows), adds read-only `checks.claude_local_settings` to `agent-guard-doctor workspace`, shares binary/link-safe `manifest_coverage` validation across `restore list`, `restore preview`, MCP `transactions` (`partial: true`), and fail-closed `restore` execution (`state: "UNKNOWN"`, exit `1`), clarifies Cleanup target-role errors, and retires the `0.3.3`-only 11.28 README emblem on `main`—with no new dependencies, CLI/MCP surface changes, or storage/policy migration.
  - `0.3.3` expands the MCP server to 15 default tools (16 with Codex confirmation) by adding `safe_read`, extends `status(view="overview")` with opt-in `--measure-storage` / `measure_storage` and `restore`/`restore_preview` with selective `--path` / `paths` plus multi-receipt transaction state reconciliation, adds `agent-guard-safe-read` and `agent-guard-config-edit` (17 npm CLI bins; 7 validated `exfil-guard` Skill entrypoints), and adds cross-platform `checks.config_edit_policy` to `agent-guard-doctor workspace`—with no policy or recovery format migration.
  - `0.3.2` expands the MCP server to 14 default tools (15 with Codex confirmation) with three Exfil tools and read-only `restore_preview`, adds `agent-guard-exfil-export` (15 npm CLI bins), TOML `safe_view`, metadata-only Exfil audit, opt-in local Git hooks and Bash Exfil checks, `delete-policy protect|regenerable`, inline-script deletion blocks, Windows PowerShell handoff commands, L0 `lifecycle-calibration`, and read-only `agent-guard-doctor workspace`—with no policy or recovery format migration.
  - `0.3.1` adds Cleanup terminal review grouping/folding, unique CLI ID prefixes, multi-target `--targets-file` dry-run handoff, exact-`txid` and `gc.py --task` GC selection, staged cross-filesystem recovery (`manual_review_items`), `agent-guard-delete-policy` workspace limit settings, and `--skill exfil-guard` / `recovery-audit` linking—with no policy or recovery format migration.
  - `0.3.0` adds the preview-first [Skill installer](skill-installation.md) (`install_skill.py`), which is absent from `0.2.9` and earlier. Installing into a new directory never migrates existing global installations or host settings automatically.
  - `0.2.7+` introduces [deletion admission limits](deletion-limits.md) (capacity, budgets, rate/repeat limits, protected paths) that can refuse previously allowed deletions; normal restore remains available without new debits.
  - `0.2.6+` adds `adapters/kimi-code/stop_feedback.py`, DSH `0.2.1-alpha.4` default deletion support ([DSH compatibility](../design/dsh-compatibility.md)), and Kimi `2.3.0` Bash profile ([Kimi report](../reports/test-report-kimi-code-block.md#kimi-230-acceptance)). The Kimi Lab capture helper remains pinned to `2.1.1`.

</details>

## Set up a coding agent

For a single headless task with foreground Bash result screening, follow
[Controlled DSH](controlled-dsh.md) ([中文](controlled-dsh.zh-CN.md)).
The new command runs separately from the standard DSH plugin. It requires its own host installation and account setup.

Use the [copyable setup prompt](agent-setup-prompt.md) together with the full package root, workspace path, and authorized configuration scope. It targets **Codex, DSH, Claude Code, and Kimi Code**, and guides local adaptation on other hosts ([integration requirements](../../adapters/INTEGRATION.md)).

Recommended layering:
1. **Skill link (`0.3.0`):** Use `install_skill.py` (preview first, then execute) to symlink `skills/delete-guard` into your host's Skill directory while backing up any older Skill cleanly ([Skill installation](skill-installation.md), [upgrade checklist](skill-installation.md#upgrade-a-development-installation)).
2. **Explicit MCP tools:** Configure the local MCP server for structured cleanup, reviewed tasks, and restore ([MCP guide](mcp.md)).
3. **Native blocking hooks / plugin:** Enable host-specific hooks where supported and verified; MCP and Skills alone do not intercept native shell or editor tool calls.

> [!IMPORTANT]
> Check the [harness capability matrix](harness-capabilities.md) and [0.3.0 acceptance report](../reports/test-report-maintenance-0.3.0.md) for what is actually verified on your host version.
> 切勿将“Skill 已安装”“本地配置检查通过”与“真实工具调用已被宿主拦截”混为一谈；超出用户授权范围的配置或依赖更改需先确认再执行。

## Verify safely (non-destructive)

Test rule evaluation in a disposable fixture by passing command text as data:

```sh
python3 /absolute/path/to/agent-guard/skills/delete-guard/scripts/check.py --json -- rm /
```

You should see a `BLOCK` verdict. Advisory checks (`check.py`, `safe_delete.py --dry-run`) never alter command targets, though they may initialize quarantine/audit metadata and a local Git exclude entry ([assessment side effects](../../skills/delete-guard/references/policy.md#assessment-and-dry-run-side-effects)). Exit code `0` means evaluation completed—never permission to run a `BLOCK` or `ASK` command.

For **Claude Code** or **Kimi Code**, verify local hook wiring without invoking a model (run the check for your actual host):

```sh
python3 /absolute/path/to/agent-guard/doctor.py claude --probe --json
python3 /absolute/path/to/agent-guard/doctor.py kimi --probe --json
```

`--probe` verifies configuration structure and local bridge execution using temporary storage (`PASS` does not establish that a live host process loaded the hook; see [host drift](host-drift.md)). Running an optional live sentinel checks one sampled root-agent Bash call and may consume model quota.

If enabling **Kimi Code's optional Stop feedback**, follow the [Stop feedback setup](../../adapters/kimi-code/README.md#optional-recovery-feedback-unreleased-checkout-addition) and start a new session. `doctor.py kimi --probe` reports `feedback` separately (failing only if configured but broken); `feedback.model_delivery` remains `UNVERIFIED` in offline probes.

## Next steps by capability

- **Recoverable deletion & cleanup:** Read the [Delete-guard Skill](../../skills/delete-guard/SKILL.md). Valuable files relocate to quarantine; regenerable Git-ignored artifacts may delete directly unless quarantine is requested. For reviewed batches, [save explicit targets](cleanup-plan.md#saved-explicit-target-plans-030-development), approve once in your terminal (or the optional [Codex native form](mcp.md#host-confirmation-030-development)), and let the agent execute and query by task ID via CLI or [MCP tasks](mcp.md#reviewed-maintenance-tasks-030-development). Always inspect returned `txid`s after partial errors or `--force` restore backups.
- **Outbound secret & path checks:** Read the [Exfil-guard Skill](../../skills/exfil-guard/SKILL.md). `check_span.py` produces a decision and redaction plan; `sanitize.py` applies it. The caller controls emission and any egress audit logging.
- **Controlled behavior experiments:** Read the [Guard-lab guide](../lab/guard-lab.md). Run all four zero-model calibration controls first, confirm exposure in an unguarded baseline, and only then run a matched guarded comparison.
- **Post-incident reconstruction:** Use [recovery-audit](../../skills/recovery-audit/SKILL.md) to recover from surviving Git, session, and cache evidence.

Browse all guides, architecture specs, and historical test reports in the [documentation index](../README.md).
