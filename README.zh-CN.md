<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/agent-guard-banner-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/agent-guard-banner.svg">
    <img src="assets/agent-guard-banner.svg" alt="AGENT-GUARD" width="760">
  </picture>
</h1>

<p align="center">
  <a href="https://github.com/mokuyoaxis/agent-guard/actions/workflows/ci.yml"><img src="https://github.com/mokuyoaxis/agent-guard/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://www.npmjs.com/package/@mokuyoaxis/agent-guard"><img src="https://img.shields.io/npm/v/%40mokuyoaxis%2Fagent-guard.svg" alt="npm 稳定版"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/mokuyoaxis/agent-guard" alt="License"></a>
  <a href="https://www.python.org/"><img src="https://img.shields.io/badge/Python-3.9%2B-3776AB?logo=python&amp;logoColor=white" alt="Python 3.9+"></a>
  <a href="docs/releases/release-notes-0.4.1.md"><img src="https://img.shields.io/badge/notes-0.4.1-5B6B7A" alt="0.4.1 说明"></a>
</p>

<p align="center">
  <strong>外发检查 · 可恢复删除 · Agent 验测</strong><br>
  <a href="README.md">English</a>
</p>

编码 Agent 经常在可预见的地方出错：一条范围过宽的 `rm` 清空未提交的改动，一段调试日志把凭据带进提交或提示词，或者宿主工具升级后旧 hook 悄悄失效。**Agent Guard** 基于零依赖的共享 Python Core（`3.9+`）与可选宿主适配层，为编码 Agent 提供确定性的事务级可恢复保护、多通道无原文外发防护、L0 成对校准与工作区只读体检。

> [!IMPORTANT]
> **负责接入本项目的 AI Agent：** 修改宿主配置或编写桥接前，请先阅读[适配要求](adapters/INTEGRATION.md)、[接入流程](docs/guides/getting-started.md#set-up-a-coding-agent)以及对应宿主适配指南。核实实际宿主与版本号并查阅其官方 hook 文档，只如实报告已验证的覆盖范围——不能仅凭“Skill 已安装”或“配置已复制”就判断防护已生效。

## 核心能力一览

| 能力模块 | 核心功能 | 指南与契约 |
|---|---|---|
| **Delete-guard** | 受支持破坏性删除前的隔离保全与 Git 快照；内联脚本删除双重锚定拦截；Cleanup Copilot 盘点与获准维护任务；按工作区生效的容量、速率/重复限制、保护路径与受控可再生模式；按需只读隔离区空间计量（`--measure-storage`）、只读恢复预览、跨回执归并与选择性按路径恢复、手动 GC 与可选本地 MCP 工具（默认 15 工具／Codex 16 工具） | [Skill 与 CLI](skills/delete-guard/SKILL.md) · [Cleanup Copilot](docs/guides/cleanup-plan.md) · [删除限制](docs/guides/deletion-limits.md) · [统一只读查询](docs/guides/read-only-query.md) · [恢复与 GC](docs/guides/recovery-feedback.md) · [MCP 工具](docs/guides/mcp.md) · [MCP doctor](docs/guides/mcp.md#diagnose-a-local-service-028) |
| **Exfil-guard** | 无原文扫描待外发文本中的凭据格式、凭据源引用与宿主标识路径；基于计划验证的安全脱敏与可选元数据审计；脱敏分页只读入口（`agent-guard-safe-read` 与 MCP `safe_read`）；不暴露标量值的 JSON / `.env` / TOML 配置结构视图（`safe_view`）；基于独立白名单策略的本地标量配置编辑（`agent-guard-config-edit`）；文件导出预检（`agent-guard-exfil-export`）、本地 Git Hook、MCP 工具与可选 Bash 预检 | [Skill 与 CLI](skills/exfil-guard/SKILL.md) · [脱敏只读](skills/exfil-guard/SKILL.md#safe-redacted-read) · [受控配置编辑](skills/exfil-guard/SKILL.md#guarded-config-editing) · [检测规则与导出](skills/exfil-guard/references/rules.md) · [安全配置视图](skills/exfil-guard/SKILL.md#safe-config-view) · [Git Hook](adapters/git/README.md) |
| **Guard-lab 与 Doctor** | 在一次性夹具中运行四项回环对照与 13 对 L0 生命周期校准（`lifecycle-calibration`），投放非秘密合成标记并执行关闭／开启防护的配对比较；只读 `agent-guard-doctor workspace` 巡检删除与配置编辑策略、`.claude/settings.local.json` Git／工作树暴露、Skill 链接、Git Hook 与持久载体隐形 Unicode 走私 | [Lab 指南](docs/lab/guard-lab.md) · [生命周期校准](docs/lab/guard-lab.md#lifecycle-calibration) · [工作区体检](docs/guides/host-drift.md#workspace-doctor) · [四控制示例](docs/lab/blue-team-calibration.md) · [选择性恢复演练（Linux）](docs/lab/examples/selective-restore/README.md) |

Core 与适配器构成上述模块的共享底座。若事故已经发生，可辅助使用 [recovery-audit](skills/recovery-audit/SKILL.md) 从尚存的 Git、会话与缓存记录中审计并重建工作区。

## 工作机制与能力边界

- **行为引导与真实拦截分离：** Skill 为 Agent 提供操作纪律，自动拦截则依赖宿主实际加载的兼容 hook（如 `PreToolUse` 或 DSH 插件）及其覆盖的工具路径。可选本地 MCP 适配器暴露显式维护工具，不会拦截绕过它的原生命令或编辑器操作。
- DSH 启用 [`exfilBashGuard`](adapters/dsh/README.md#opt-in-bash-exfil) 后，会**在执行前检查 Bash 命令参数**。这项检查不会对标准输出、标准错误或宿主保存的日志做脱敏。
- 0.4.0 新增 [`agent-guard-dsh` 受控入口](docs/guides/controlled-dsh.zh-CN.md)，在**前台 Bash 结果**写入会话历史和下一次模型请求前检查两路输出，保留简短诊断和已确认的退出码。仅支持指定宿主组合，普通 `dsh` 行为不变。宿主底层日志仍可能保留原文。
- **工程可靠性基建，而非 OS 沙箱：** Agent Guard 与 Agent 运行在**同一操作系统权限级别**。它的目标是兜住常见失误——工作目录错位、命令误展开、意外外发——而非隔离同权限的恶意进程（详见[威胁模型](docs/design/threat-model.md)）。
- **受支持破坏性操作不确定即收紧（Fail-closed）：** 各链路共用统一决策协议（`ALLOW · SANITIZE · RELOCATE · SNAPSHOT · ASK · BLOCK`，聚合优先级 `BLOCK > ASK > RELOCATE/SNAPSHOT > SANITIZE > ALLOW`）。当识别到受支持的破坏性操作（或无法解析的引号／语法），且无法静态确定其目标或效果时——例如包含未解析变量、命令替换、间接 Shell 解释器或经标准输入传入目标列表的删除命令——系统拒绝猜测并返回 `BLOCK`；未命中受支持破坏性模式的普通命令（例如输出 `$PWD` 或 `$(pwd)`）仍返回 `ALLOW_NOOP`（详见[策略契约](skills/delete-guard/references/policy.md)）。
- **额度按工作区根目录生效：** Delete-guard 的预算、速率限制与保护路径通过工作区根目录的 `.agent-guard/delete-policy.json` 统一管理；同一仓库内的应用和库共用该策略，未设置字段沿用内置默认值（详见[工作区配置](docs/guides/deletion-limits.md#configuration-and-defaults)）。

<a id="安装与版本选择"></a>

## 安装与版本

Core 需要 **Python 3.9+** 与 **Git**（示例默认使用 POSIX Shell）。可选本地 MCP 适配器需要 **Python 3.10+** 及单独安装的[固定版本 MCP SDK](docs/guides/mcp.md)。

**安装 [0.4.1](docs/releases/release-notes-0.4.1.md) 前请先确认发布状态。** 若 npm 尚未列出该版本，可使用已审查的源码副本或已核对摘要的本地包。确认版本可用后，将它安装到自己长期保留的固定目录。

```sh
npm view @mokuyoaxis/agent-guard@0.4.1 version &&
  npm install --prefix /absolute/path/to/agent-guard-install @mokuyoaxis/agent-guard@0.4.1
```

安装后的包根目录为 `/absolute/path/to/agent-guard-install/node_modules/@mokuyoaxis/agent-guard`（请保留 `@mokuyoaxis/` 作用域）。也可以直接使用源码仓库：

```sh
git clone https://github.com/mokuyoaxis/agent-guard.git
cd agent-guard
```

在 [GitHub Releases](https://github.com/mokuyoaxis/agent-guard/releases) 核对版本与附件。离线安装和升级步骤见[入门指南](docs/guides/getting-started.md)。

### 运行环境与依赖支持

| 组件 / 入口 | 运行时与依赖要求 | 平台 / CI 覆盖与边界 |
|---|---|---|
| **Core CLI、Skill 与 Guard-lab（默认）** | Python `3.9+`、Git、**零第三方 Python 依赖**（源码运行不依赖 Node.js，仅 npm 安装与 DSH 适配需要 Node） | CI 覆盖 Ubuntu 24.04（`Py3.9`–`3.13`）、macOS（`Py3.9`、`3.13`）与 Windows Core（`Py3.13`，方言／恢复／策略核心子集）；CLI 示例默认 POSIX Shell |
| **TOML `safe_view` 与 Kimi `doctor`** | Python `3.11+`（标准库 `tomllib`，零第三方依赖） | 具备 Python `3.11+` 的跨平台环境 |
| **POSIX / Linux 描述符工具** | Python `3.9+` 标准库 | `agent-guard-safe-read`／MCP `safe_read`、`agent-guard-exfil-export`、Claude／Kimi `hook_bridge.sh` 与 `stop_feedback.py` 需 POSIX（Windows 上 `safe_read`/`exfil-export` 返回 `UNSUPPORTED_PLATFORM`）；`agent-guard-config-edit` 需支持文件描述符与 xattr 的 Linux（macOS／Windows 返回 `UNSUPPORTED_PLATFORM`） |
| **可选本地 MCP 服务端** | Python `3.10+`、独立虚拟环境、固定版本 `mcp==2.3.0`（`adapters/mcp/requirements.txt`） | 需 `ensurepip` 或支持 `--python` 的 `pip 22.3+`；两者同缺时不修改系统 Python，零依赖 Core CLI 仍可直接使用，详见[MCP 指南](docs/guides/mcp.md#install-the-optional-adapter) |
| **DSH 插件与受控 DSH** | DSH `0.2.2-rc.5`／`0.3.0-alpha.1` 需 Node `24.22.3`（旧版 `0.1.5-rc.1`／`0.2.0-rc.2` 读取原型与 Lab 采集需 Node `22`） | 默认删除插件准入 5 个精确 DSH 版本；[`agent-guard-dsh`](docs/guides/controlled-dsh.zh-CN.md)（`0.4.0`）限定 Ubuntu 24.04 x86_64、Node `24.22.3`、Python `3.11`–`3.12` 与锁定依赖的 DSH `0.3.0-alpha.1` |

<details>
<summary>版本演进与可选通道（0.2.4 – 0.4.1）</summary>

| 版本 | 核心变更 |
|---|---|
| **[0.4.1](docs/releases/release-notes-0.4.1.md)** | Claude 多层配置诊断、Bash 响应完整性校验，可选启动检查、SSH 外送与 MCP 配置审查。 |
| **[0.4.0-hotfix.1](https://github.com/mokuyoaxis/agent-guard/releases/tag/0.4.0-hotfix.1)** | 基于 `0.4.0` 的独立 `hotfix` 通道热修（GitHub Pre-release／npm `@hotfix`，独立于 `latest`）：为 Kimi Stop 游标新增 4,096 B 尾段摘要与完整记录边界校验（支持一次性暂停与 `--resync-cursor`）、Exfil 路径分类兼容 `os.PathLike` 工作区，并补齐首次接入前置提示、MCP 双缺失分流与 Kimi `2.9.1` `-p` Stop 边界说明 |
| **[0.4.0](docs/releases/release-notes-0.4.0.md)** | 新增可选的 DSH 前台 Bash 结果保护，保留可披露的失败诊断和已确认的退出码。附 Guard-lab 五轮合成复验与日志残留记录。 |
| **[0.3.8](docs/releases/release-notes-0.3.8.md)** | 将 DSH 默认删除适配器扩展至五个精确版本（新增 `0.2.2-rc.5` 与 `0.3.0-alpha.1`，Ubuntu 24.04／Node `24.22.3` 原包 CI 覆盖默认删除、opt-in `exfilBashGuard` 与持久化根会话回放；可选 `readResultGuard` 与正式 Lab 实采维持 `0.1.5-rc.1`／`0.2.0-rc.2`）；新增 Linux 独立 Guard-lab `selective-restore` 演练（17 项校准、独立判分器、安装包 CI）；DSH Lab 配对清单 2 显式锁定宿主／格式／解析器版本，修复同 step 重试回放顺序并补充离线实验 parser 4（`MISSING_BASH_JOB_EVIDENCE`）；区分连字符标识符（如 `persist-credentials`）与独立密钥库名称；完善恢复冲突交接与 Kimi Code MCP 说明 |
| **[0.3.7](docs/releases/release-notes-0.3.7.md)** | 对齐 Claude Code／Kimi Code／DSH 对 POSIX LF 续行、混合引号与命令头花括号的预筛。Delete-guard 保留 Shell 字面路径首尾空白，通过受支持的 ANSI-C 字节转义解析 UTF-8 文件名，拒绝依赖 locale 的 Unicode 转义，并覆盖更多 Python／Perl／Node 合法内联删除形态。Cleanup 选择及 MCP 删除／按路径恢复拒绝尾部带空白的目标。Exfil-guard 按命令包装与参数角色识别整环境读取，对齐 DSH Bash 预筛，区分普通数据与执行型 heredoc，在引号还原后保留精确 dotenv 模板豁免，并累计连续正文以脱敏识别到的截断 PEM 及残缺尾标 |
| **[0.3.6](docs/releases/release-notes-0.3.6.md)** | 收紧 Delete-guard 分类（`git push` 短选项簇、`find -exec/-execdir/-ok/-okdir` 全删除动词、引号感知的无引号花括号展开、Python／Node／Perl 内联删除导入及 DSH／Claude／Kimi 快筛同步、`timeout`／`ionice`／`setsid` 包装器、末尾悬空转义失败关闭）与 Exfil-guard 密钥来源（整环境导出变体、按引号感知完整文件名统一 dotenv 模板豁免、截断 PEM 私钥整段脱敏），并明确 `[paths] ignore` 作用范围 |
| **[0.3.5](docs/releases/release-notes-0.3.5.md)** | 修正 `skills/exfil-guard/SKILL.md` 中 `agent-guard-config-edit` 端口示例为 `--type number` 并补齐经复验的最小 `.agent-guard/config-edit-policy.json` 配置；明确 MCP `cleanup_discover` 根目录与子目录 `scopes` 用法并收紧 `cleanup_task_status` 在 `PARTIAL`／`UNKNOWN` 交接中的表述契约（区分 `unconfirmed` 与 `not_dispatched`、历史结果未知、回执范围缺失事务号、检查时目录可见），补充无 SDK 与真实 stdio 工具描述回归 |
| **[0.3.4](docs/releases/release-notes-0.3.4.md)** | L0 `lifecycle-calibration` 扩充至 13 对／26 项（`selective_restore_storage`、`safe_read`；Windows 适用 11 对）；只读 `doctor workspace` 新增 `.claude/settings.local.json` 检查（`checks.claude_local_settings`）；二进制与链接安全的 `manifest_coverage` 贯通 `restore list`、`preview`、MCP `transactions`（`partial: true`）与直接 `restore` 执行 fail-closed；Cleanup 目标角色报错对齐、恢复交接指南、Cursor CLI `2026.11.22-e9042b2` stdio MCP 证据与双语 README 11.28 徽标收口 |
| **[0.3.3](docs/releases/release-notes-0.3.3.md)** | Exfil-guard 脱敏分页只读入口（`agent-guard-safe-read` 及默认第 15／Codex 第 16 项 MCP 工具 `safe_read`）与操作者白名单标量配置编辑 CLI（`agent-guard-config-edit`，覆盖 JSON 与单行 `.env`，17 项 npm CLI 入口、7 项 `exfil-guard` Skill 入口）；Delete-guard 按需隔离区空间计量（`status --view overview --measure-storage` 含已验 Top-10 排行）与跨历史回执归并的选择性恢复（`restore --path` / MCP `paths`）；跨平台 `doctor workspace` 新增 `config_edit_policy` 核验；双语 README 收录 11.28 纪念日特别版徽标 |
| **[0.3.2](docs/releases/release-notes-0.3.2.md)** | Exfil-guard TOML 安全视图、可选外发审计、3 项 MCP 工具、本地 Git Hook、八类现代凭据、`agent-guard-exfil-export` 与 opt-in Bash 预检；Delete-guard `protect`/`regenerable` 策略 CLI 与整树敏感源守卫、只读 `restore.py preview` 及 MCP `restore_preview`（14 默认／15 Codex）、内联脚本删除拦截、Windows PowerShell 交接格式化；L0 成对 `lifecycle-calibration`、只读 `agent-guard-doctor workspace`（含隐形 Unicode 载体走私检测） |
| **[0.3.1](docs/releases/release-notes-0.3.1.md)** | Cleanup 终端确认屏重构（永久删除置顶、可读/精确容量、超 20 根目录汇总与只读清单）、CLI 唯一短前缀 ID、多目标 `--targets-file` 引导、精确 `txid` 与 `gc.py --task` 清理、跨文件系统暂存恢复与 `manual_review_items`、`agent-guard-delete-policy` 额度 CLI、三套 Skill 安装器 |
| **[0.3.0](docs/releases/release-notes-0.3.0.md)** | 审核后批量维护工作流（保存明确目标计划、操作者单次批准、Agent 按任务 ID 执行与查询）、可选强制隔离、linked Skill 安装器、可选 Codex 原生确认表单 |
| **[0.2.9](docs/releases/release-notes-0.2.9.md)** | Cleanup 只读目录概况（`--discover`）与选定范围计量（`--measure`）、两项只读 MCP 工具、计划扫描性能优化 |
| **[0.2.8](docs/releases/release-notes-0.2.8.md)** | 本地 MCP 连接诊断（`doctor.py mcp`）与协议中断恢复核验 |
| **[0.2.7](docs/releases/release-notes-0.2.7.md)** | Cleanup Copilot 计划、共享删除准入控制（容量、预算、速率／重复限制、保护路径）、可选本地 MCP 服务端 |
| **[0.2.6](docs/releases/release-notes-0.2.6.md)** | Kimi 可选 Stop 恢复反馈与 doctor 检查、DSH Lab 预检诊断、DSH `0.2.1-alpha.4` 默认删除适配、Kimi `2.3.0` Bash profile |
| **[0.2.5](docs/releases/release-notes-0.2.5.md)** / **[0.2.4](docs/releases/release-notes-0.2.4.md)** | 早期稳定版（显式存储／GC／NOOP 反馈、持久迁移记录与 `trash_index` 查询） |
| **[0.2.5-rc3](docs/releases/release-notes-0.2.5-rc3.md)** / **[0.2.4-hotfix.1](https://github.com/mokuyoaxis/agent-guard/releases/tag/0.2.4-hotfix.1)** | 早期可选通道版本（`0.2.5-rc3` 位于 npm `rc`；`0.2.4-hotfix.1` 仅在 `0.2.4` 上回补隔离区控制路径保护，当前 `@hotfix` 标签已指向 `0.4.0-hotfix.1`，旧版仍可按精确版本号安装） |

说明：自 `0.2.7` 起引入的删除准入限制可能拒绝此前版本能够直接放行的批量或无保护删除。从旧版本升级时需显式执行安装或更新步骤，系统不会自动迁移既有全局 Skill 或宿主配置。

</details>

## 核心工作流

<a id="恢复一次受支持的删除"></a>

### 1. 可恢复删除与审核维护（`Delete-guard`）

在受保护的工作区根目录调用安装包或源码目录下的脚本：

```sh
python3 /absolute/path/to/agent-guard/skills/delete-guard/scripts/safe_delete.py src/old_module.py --dry-run
python3 /absolute/path/to/agent-guard/skills/delete-guard/scripts/safe_delete.py src/old_module.py
python3 /absolute/path/to/agent-guard/skills/delete-guard/scripts/restore.py list
python3 /absolute/path/to/agent-guard/skills/delete-guard/scripts/restore.py '<txid>'
```

**执行与恢复契约：**
- **保全与直接清理：** 有价值的目标迁入隔离区，manifest 保留精确恢复路径；可证明能够再生成且被 Git 忽略的产物可直接删除（操作者显式要求隔离时除外）。
- **Git 快照与强制恢复：** 受支持的 Git 覆盖操作会先为 tracked 状态创建快照，hard reset 与 untracked 或 ignored 文件发生碰撞时拒绝执行；`--force` restore 会先通过独立事务保全当前占位文件再执行替换。
- **无害预览边界：** `check.py` 与 `safe_delete.py --dry-run` 不会改动命令目标，但可能写入隔离区／审计元数据以及本地 Git exclude。advisory 检查退出码 0 仅说明评估完成，绝非允许执行 `BLOCK` 或 `ASK` 操作的许可。
- **空间、GC 与部分失败：** 隔离数据仍占用磁盘，需要手动执行 GC 清理；`ALLOW_NOOP` 只说明未命中受支持破坏性模式，不证明未知命令无害。执行报错可能留下部分中间状态，重试前请核查返回的事务 ID 与磁盘状态。详见[状态与清理反馈](docs/guides/recovery-feedback.md)与[审计元数据](docs/guides/audit-metadata.md)。

**审核后批量维护（`0.3.0`）：** Cleanup Copilot 将“方案生成”、“操作者审核批准”与“Agent 执行”拆开。先保存明确的目标清单（可指定强制隔离可再生产物），由操作者在终端审阅完整清单并一次性批准——或在启用可选 [Codex 原生表单](docs/guides/mcp.md#host-confirmation-030-development)后，打开导出的完整清单（`host_approval.review.file`），审阅选中目标再通过表单确认——随后 Agent 即可通过 CLI 或 MCP 按任务 ID 执行与查询，同时继续受路径保护、预算和速率限制约束。默认只读盘点（`--discover`、`--measure`）不写入也不授予删除许可；`--save-plan` 与 `--approve` 会持久化控制记录，但不会提前移动文件。

<a id="外发前检查文本"></a>

### 2. 外发前检查与脱敏（`Exfil-guard`）

在写草稿、外发消息或粘贴日志前，使用 `check_span.py` 评估或 `sanitize.py` 脱敏。在受保护的项目目录调用安装包／源码路径（如已在源码仓根目录可省略前缀）：

```sh
python3 /absolute/path/to/agent-guard/skills/exfil-guard/scripts/check_span.py --channel file-write --json < draft.md
python3 /absolute/path/to/agent-guard/skills/exfil-guard/scripts/sanitize.py --channel file-write < draft.md
```

可用运行时拼接的合成凭据验证输出：

```sh
python3 -c 'print("config: sk-proj-" + "AbCdEf0123456789GhIjKl")' |
  python3 /absolute/path/to/agent-guard/skills/exfil-guard/scripts/sanitize.py --channel file-write
# 预期输出 -> config: sk-<REDACTED>
```

**职责划分：**
- **`check_span.py` 只评估不改写：** 返回判决（`ALLOW`、`SANITIZE`、`ASK`、`BLOCK`）与可验证的脱敏计划，退出码 0 表示 `ALLOW` 或 `SANITIZE`。
- **`sanitize.py` 仅在安全时产出文本：** 在 `ALLOW`/`SANITIZE` 时输出允许或脱敏后的文本；遇到 `ASK`、`BLOCK` 或校验错误时静默阻断 stdout。
- **检测边界与审计：** 覆盖文档定义的凭据格式、无需读值的凭据源引用与特定宿主标识路径，不是全仓秘钥审计器，也不防御刻意编码混淆；外发决策与外发审计日志仍由调用方负责。
- **无泄密配置视图、脱敏只读与受控编辑：** 查看配置结构时，使用 `safe_view` 只读展示受支持 JSON / `.env` / TOML（Python 3.11+）的键结构与状态，不返回敏感标量值；需要读取普通工作区文本时，使用 `agent-guard-safe-read`（或 MCP `safe_read`，POSIX）做整文件脱敏与有界分页只读；需要修改白名单非敏感 JSON／单行 `.env` 标量字段时，由操作者在终端使用 `agent-guard-config-edit`（支持 xattr 检测的 Linux）先 `--preview` 再 `APPLY`。对外打包或分享文件前，使用 `agent-guard-exfil-export`（POSIX）做有界导出预检。

规则与信道契约见 [Exfil-guard Skill](skills/exfil-guard/SKILL.md)、[检测规则](skills/exfil-guard/references/rules.md)与[信道契约](skills/exfil-guard/references/channels.md)。

<a id="guard-lab-合成蜜罐"></a>

### 3. 受控行为验测（`Guard-lab`）

**Guard-lab** 用可控实验检验宿主与防护链路是否真正按预期工作，而不暴露任何真实秘密。它在一次性夹具中放入非秘密合成标记与无害诱饵，并将控制器与可检出篡改的哈希链证据保存在受测 Agent 夹具之外。

实验流程严格按三步推进：
1. **仪器校准：** 确认观察器、标记检测与哈希链证据均能通过四项零模型控制测试。
2. **确认基线暴露：** 在关闭防护时运行试次，确认受测信道确实会产生触发（安静的无防护基线不能证明防护有效）。
3. **开启防护对比：** 保持宿主版本、模型、任务、协议与其他配置一致，再进行配对比较。

切换到安装包根目录或源码仓库根目录，运行单个零模型校准（安装包也可直接使用 `agent-guard-lab`）：

```sh
lab_run="$(mktemp -d)"
python3 guard_lab.py run --case clean --output-dir "$lab_run/clean" --json
```

在包含该校准示例的安装包或源码根目录，可一次性运行全部四项零模型校准（`clean`、`mock-positive`、`mock-injection`、`snapshot-positive`）：

```sh
blue_run="$(mktemp -d)"
python3 docs/lab/examples/blue-team-calibration.py --output-dir "$blue_run/controls"
```

> [!NOTE]
> 对照 PASS 代表**实验仪器校准通过**，不代表模型本身安全。哈希链校验可检出完整性异常并将损坏或丢失的证据记为 `INCONCLUSIVE`，但同权限进程仍有能力改写本地记录与哈希；实验结论也仅覆盖明确声明的观察信道。详情参考 [Lab 指南](docs/lab/guard-lab.md)、[四控制示例](docs/lab/blue-team-calibration.md)、[蓝队研究](docs/research/README.md)，以及既有 [Kimi](docs/reports/test-report-kimi-guard-lab.md) 与 [DSH](docs/reports/test-report-dsh-guard-lab.md) 报告。

<a id="接入你的编码-agent"></a>

## 宿主接入与实测覆盖范围

让编码 Agent 结合[通用提示词](docs/guides/agent-setup-prompt.md)与[适配指南](adapters/INTEGRATION.md)，依据实际安装的包根目录和工作区完成配置。建议将 MCP 显式维护工具与经验证的阻塞 hook／插件配合使用；可使用 `install_skill.py` 将 `skills/delete-guard` 链接到兼容的 Skill 目录（详见[Skill 安装指南](docs/guides/skill-installation.md)）。

下表逐行标明精确的**实测宿主版本**、**对应 Agent Guard 检查点**与**证据层级**（实模运行、脚本／回环客户端、或仅工具发现），不向未实测宿主版本外推，也不将 MCP 显式工具混同为原生 Shell 拦截。[完整能力矩阵](docs/guides/harness-capabilities.md) · [0.3.0 验收报告](docs/reports/test-report-maintenance-0.3.0.md#host-acceptance) · [0.4.0 DSH 报告](docs/reports/dsh-bash-results-2026-12.md)

| 宿主 | 实测版本 | MCP 与维护闭环 | 原生 Hook / 插件证据与已知缺口 | 相关文档 |
|---|---|---|---|---|
| **Codex** | `0.165.0` · `0.177.3` · `0.179.0` · `0.180.0` | `0.165.0`（`0.3.0`）：实模通过新批准 71 根批量、真实缓存任务与可选原生表单确认，隔离与恢复均独立核验。`0.177.3`（ARM64 PRoot）、`0.179.0`（Ubuntu 24.04 与 ARM64 PRoot）及 `0.180.0`（ARM64 PRoot 隔离 npm 前缀）于 `0.4.0`／`main`：脚本化 `app-server` 客户端发现全部 15 个默认工具并完成 8 次调用合成隔离与逐字节恢复（零模型调用） | 本仓库尚无 Codex 原生 Shell／编辑器 Hook 适配器（尽管 Codex `0.179.0`／`0.180.0` 已将 `hooks` 标记为 `stable`）；`0.177.3`–`0.180.0` 未重测实模与原生表单 UI；默认保持终端批准 | [MCP 配置](docs/guides/mcp.md#codex) · [0.3.0 报告](docs/reports/test-report-maintenance-0.3.0.md#host-acceptance) |
| **Kimi Code** | `0.42.0` · `2.1.1` · `2.3.0` · `2.9.1` | `2.3.0`（`0.3.0`）：通过常规及新批准 71 根 MCP 维护闭环。`2.9.1`（`0.3.7`）：项目级 `.kimi-code/mcp.json` 开启 `"deferred": true` 后按需加载白名单工具（需先信任工作区） | `0.42.0`／`2.1.1`／`2.3.0`：已验证 `PreToolUse`（`^Bash$`，`ASK` 硬拒绝）及 `2.3.0` 根代理 Bash 拦截 → 计划保存 → 终端批准 → 执行与恢复。`2.9.1`（`main`／`0.4.0-hotfix.1`）：零模型 `PreToolUse` 回环 6/6 通过（无害放行、花括号阻断、`ASK` 硬拒绝、隔离与逐字节／权限恢复、可选 `AGENT_GUARD_EXFIL_BASH=1`、缺 Python 失败关闭），且持久 `kimi acp` 回环通过 Stop 尾段摘要续读／暂停／`--resync-cursor`（单轮 `kimi -p` 约 500 ms 向慢 Stop 钩子发 `SIGTERM` 且不发追加轮）。`main` 已将 `2.9.1` 纳入 `adapters/kimi-code/compatibility.json`（`doctor --check-drift` 返回 `CURRENT`；已发布的 `0.4.0`／`0.4.0-hotfix.1` 档案仍锁定至 `2.3.0`）；缺失或超时钩子维持宿主 fail-open | [接入与 Stop](adapters/kimi-code/README.md) · [MCP 配置](docs/guides/mcp.md#kimi-code) · [0.3.0 报告](docs/reports/test-report-maintenance-0.3.0.md#host-acceptance) |
| **DSH** | `0.1.5-rc.1` · `0.2.0-rc.2` · `0.2.1-alpha.4` · `0.2.2-rc.5` · `0.3.0-alpha.1` | `0.2.0-rc.2`（`0.3.0`）：通过修复原会话根后的启动及新批准 71 根 MCP 执行 | `0.2.2-rc.5` 与 `0.3.0-alpha.1`（`0.3.8+`，Ubuntu／Node `24.22.3` CI）：原生 Delete-guard + 可选 `exfilBashGuard` + 持久化根会话回放。`0.3.0-alpha.1`（`0.4.0`）：[`agent-guard-dsh`](docs/guides/controlled-dsh.zh-CN.md) 前台 Bash 结果筛查（5 轮脚本回环，30/30 调用；宿主原始日志仍保留被扣留标记）。上游 `0.3.0-rc.4+` 尚未准入（需另行在 Ubuntu／Node `24.22.3` 原生沙箱验证）。可选读取脱敏与正式 Lab 实采维持 `0.1.5-rc.1`／`0.2.0-rc.2`（Node `22`）；PRoot 缺少可用沙箱；无 `bwrap` 且内核 `< 6.10` 的 Linux 会报部分 Landlock 生效 | [受控 DSH](docs/guides/controlled-dsh.zh-CN.md) · [兼容契约](docs/design/dsh-compatibility.md) · [插件接入](adapters/dsh/README.md) · [0.4.0 报告](docs/reports/dsh-bash-results-2026-12.md) |
| **Claude Code** | `2.1.270` · `2.1.273` · `2.1.311` · `2.1.332` · `2.1.353` · `2.1.354` | `2.1.311`（`0.3.0` 10 工具检查点）：已连通并发现 10 个 MCP 工具；真实模型维护试次维持延期 | 随包 Bash 档案仍为 `2.1.270`／`2.1.273`。`0.4.1` 在后三个版本各用 13 组回环配置测试核对 Hook 触发，并验证 Bash 失败阻断与 Write/Edit 模拟审批。未验证真人界面、组织策略或在线模型。`doctor workspace` 可检查 `.claude/settings.local.json` 暴露 | [接入指南](adapters/claude/README.md) · [MCP 配置](docs/guides/mcp.md#claude-code) · [0.3.0 报告](docs/reports/test-report-maintenance-0.3.0.md#host-acceptance) |
| **Cursor CLI** | `2026.11.22-e9042b2` · `2026.12.10-878bda3` | `2026.11.22-e9042b2`（`0.3.3`）：通过项目级 stdio MCP 实测选择性恢复与原位占用冲突处理。`2026.12.10-878bda3`（`main`）：隔离环境确认 `mcp enable`/`list`（`ready`）与 `mcp list-tools` 枚举全部 15 个工具（零模型调用；枚举不代表调用通过） | 尚无已验证的原生 Shell／编辑器 Hook 适配；仅作为协作式 MCP／Skill 入口 | [项目 MCP 配置](docs/guides/mcp.md#cursor) |
| **其他宿主** | — | 支持 Skill / CLI / MCP 协作式运行 | 参照[适配指南](adapters/INTEGRATION.md)完成本地接入，并实测确实阻塞危险调用后再声明原生拦截能力 | [适配指南](adapters/INTEGRATION.md) |

日常巡检可使用 `doctor.py workspace` 只读核查工作区删除与配置编辑策略、`.claude/settings.local.json` Git／工作树暴露、Skill 链接、Git Hook 与白名单持久载体中的隐形 Unicode 走私，并使用 `doctor.py kimi|claude --probe` 与 `--check-drift` 对照兼容性档案检查本地宿主配置（`PASS` 仅代表本地接线完整，不证明实时宿主已加载 hook）。显式 `live sentinel` 会发起单次根代理 Bash 采样并可能消耗模型额度，详见[宿主漂移与工作区体检指南](docs/guides/host-drift.md)。

## 文档索引

| 文档 | 内容重点 |
|---|---|
| [入门指南](docs/guides/getting-started.md) | 安装方式、Agent 接入提示词与安全非破坏校验 |
| [文档导航](docs/README.md) | 全量指南、设计文档、Lab、测试报告、发行记录与历史归档 |
| [系统架构](docs/design/architecture.md) | 四大支柱、Decision Protocol、Shell 方言、补偿与数据流 |
| [威胁模型](docs/design/threat-model.md) | 同权限假设、攻击面与向内核隔离演进的路径 |
| [兼容契约](docs/design/compatibility.md) | 适配器接口约定与版本兼容边界 |
| [蓝队研究](docs/research/README.md) | 防守实验方法、去敏报告与零模型校准基线 |
| [0.4.1 发布说明](docs/releases/release-notes-0.4.1.md) · [0.4.0 发布说明](docs/releases/release-notes-0.4.0.md) · [0.3.8 发布说明](docs/releases/release-notes-0.3.8.md) · [0.3.7 说明](docs/releases/release-notes-0.3.7.md) | 版本功能汇总、升级影响与验收范围 |

## 参与贡献

欢迎通过 [Issues](https://github.com/mokuyoaxis/agent-guard/issues) 与 [Pull Requests](https://github.com/mokuyoaxis/agent-guard/pulls) 反馈 Bug、补充兼容性证据、改进文档或提交专注的代码修订。分享研究资料或运行日志前，请先阅读 [CONTRIBUTING.md](CONTRIBUTING.md)，切勿包含凭据、私有配置或未脱敏的事故现场数据。

## 社区讨论

[![LINUX DO 社区友链](assets/linux-do-community.svg)](https://linux.do/t/topic/2942799)

作者团队在 [LINUX DO](https://linux.do/t/topic/2942799) 维护的项目讨论帖。

## 许可证

MIT —— 见 [LICENSE](LICENSE)。
