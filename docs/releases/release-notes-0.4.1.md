# 0.4.1 — Checking Claude Code hooks and guard changes / Claude Code 守卫诊断与变更追踪

If a Bash hook stops running, start with `doctor.py claude --layers`. Supply the
settings you know and the exact Claude Code version. The report traces which
layer disabled the hook and flags missing evidence. A configured snapshot
alone cannot establish that a running session loaded the hook.

如果 Bash Hook 没有触发，可先用 `doctor.py claude --layers` 检查已知配置。提供准确的
Claude Code 版本后，报告会列出关闭 Hook 的配置层和缺失的证据。要确认当前会话是否
实际加载了 Hook，还需单独验证。

## Upgrade / 升级

Follow the [installation guide](../guides/getting-started.md) and keep the
entire adapter directory together. The Bash bridge now validates the complete
response before forwarding it. Review the [Bash example](../../adapters/claude/settings.example.json)
and the host's support for `onFailure: block`. Upgrading leaves your existing
settings in place. The optional features below require separate setup.

请按[安装指南](../guides/getting-started.md)升级，保留完整适配器目录。Bash 桥接脚本
现在会检查响应是否完整，再交给宿主。请对照 [Bash 示例](../../adapters/claude/settings.example.json)
核实宿主是否支持失败时阻断。升级不会改写现有设置，以下功能均需单独启用。

| Optional feature / 可选功能 | What to check / 使用边界 |
|---|---|
| [Startup checks / 启动检查](../../adapters/claude/README.md#optional-integrity-launcher) | Review a baseline, store its digest independently and launch through `agent-guard-claude`. Direct launches skip the check. 核准基线并独立保管摘要。直接启动 Claude 会跳过检查，两次检查之间已还原的变更也可能漏检。 |
| [Evidence delivery / 证据外送](../../adapters/claude/README.md#optional-evidence-delivery) | Initialize an SSH receiver with `agent-guard-evidence`. Check pending events and read receipts back by ID. 先初始化接收端，再开启投递。下次检查会补送待送记录。同一账号可改写的副本不能保证防篡改。 |
| [MCP configuration review / MCP 配置审查](../../adapters/claude/README.md#optional-mcp-configuration-review) | Add the Write/Edit hook alongside Bash to request confirmation for MCP changes in `.mcp.json` and `.claude.json`. 保留 Bash 规则，另加写入前询问。其他工具或外部程序写入不在覆盖范围。 |

The optional review also matches mixed-case filenames and checks simple
`npx` and `uvx` version requests separately. See the
[upgrade guide](../guides/getting-started.md) for differences in how Claude Code
versions deliver the review reason.

可选审查覆盖大小写混合的配置文件名，分别识别 `npx` 与 `uvx` 的简单版本请求。
各版 Claude Code 传递审批理由的差异见升级指南。

## Other changes / 其他变更

This version retains the Kimi Stop cursor and workspace path fixes from
`0.4.0-hotfix.1`. The Kimi compatibility profile now includes `2.9.1`.
The deletion prefilter and redaction matchers also reduce work on long inputs.
No new Core runtime dependency is required.

本版保留 `0.4.0-hotfix.1` 的 Kimi Stop 游标校验与工作区路径修复，Kimi 兼容性档案
新增 `2.9.1`。删除命令预检和脱敏匹配减少了长输入上的重复扫描，Core 无新增运行依赖。

## Verification / 验证范围

Scripted loopback checks covered Claude Code `2.1.332`, `2.1.353` and
`2.1.354`. In the latter two versions, either a user or shared project
setting of `disableAllHooks: true` disabled hooks unless a higher layer
overrode it. These observations do not extend the shipped compatibility
profile. See the [coverage matrix](../guides/harness-capabilities.md).

三个版本各验证了 13 组配置。后两个版本中，用户层或共享项目层任一关闭 Hook，
另一层的开启设置都无法抵消，项目本地层和命令行仍可覆盖。测试使用合成请求，
未验证真实组织策略、真人审批界面或在线模型。随包兼容性档案保持不变。

The source workflow for this tag builds a candidate for independent review.
Before installing from npm, confirm the exact version is available.

此版本的标签工作流只构建候选包，发布需独立审批。从 npm 安装前，请先确认精确版本已可用。
