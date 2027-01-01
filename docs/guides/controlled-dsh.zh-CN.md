# DSH 受控入口

[English](controlled-dsh.md)

如果希望 Agent 能读到测试失败的原因，又想减少 Bash 输出中的凭据进入模型请求的机会，可以用 `agent-guard-dsh`。它在当前目录启动一次无界面任务。普通 `dsh`、[现有插件](../../adapters/dsh/README.md)和 MCP 的行为不变。从 0.4.0 起可使用此入口。

## 安装启动器与宿主

以下命令适用于 npm 已提供 0.4.1 时。原有 DSH 验证记录对应 0.4.0。

使用 Ubuntu 24.04 x86_64、官方 Linux x64 版 Node 24.22.3、npm 和 Python 3.11 或 3.12。请让 PATH 指向可信的绝对路径。DSH 需要独立安装。只指定 0.3.0-alpha.1 仍可能解析到不同的 Cordis 和 SDK 文件，因此要使用包内锁文件。

安装会在用户主目录下创建新目录，安装宿主时会从 npm 官方源下载依赖。请保留安装目录，记下最后输出的路径。

```bash
(
  set -eu
  npm view --registry=https://registry.npmjs.org @mokuyoaxis/agent-guard@0.4.1 version
  base=$(mktemp -d "$HOME/controlled-dsh.XXXXXXXX")
  npm install --prefix "$base/guard" --ignore-scripts --no-audit --no-fund --registry=https://registry.npmjs.org @mokuyoaxis/agent-guard@0.4.1
  mkdir "$base/host"
  cp "$base/guard/node_modules/@mokuyoaxis/agent-guard/adapters/dsh/controlled/host-package-lock.json" "$base/host/package-lock.json"
  printf '%s\n' '{"dependencies":{"@deepseek-ai/dsh":"0.3.0-alpha.1"}}' > "$base/host/package.json"
  npm ci --prefix "$base/host" --registry=https://registry.npmjs.org --ignore-scripts --no-audit --no-fund
  printf 'Installed in %s\n' "$base"
)
```

## 初始化与运行

把变量 `base` 设为上一步输出的绝对路径。请在源码目录或项目目录中执行 `init`、`check` 和 `run`，不要在 `$HOME` 根目录或两个私有配置／状态目录中执行（目录重叠会返回 `PROFILE_INVALID`）。将下面的示例地址和模型名换成你信任的 OpenAI Chat Completions 兼容服务和模型。地址以 `/v1` 结尾，明文 HTTP 仅接受 `127.0.0.1` 或 `[::1]`。入口拒绝重定向。地址中不要填写凭据。

```bash
export PATH="$base/guard/node_modules/.bin:$PATH"
agent-guard-dsh init --host-executable "$base/host/node_modules/.bin/dsh" \
  --base-url https://gateway.example/v1 --model example/model
agent-guard-dsh check --json
```

这两步都不需要模型密钥。初始化会离线核验宿主并加载工具。静态检查返回 `binding: NOT_RUN` 表示本次检查没有启动宿主，也没有探测服务是否可用。

进入要维护的项目，通过凭据管理器向启动器提供环境变量 `AGENT_GUARD_DSH_API_KEY`。任务写在 `--` 后，用引号括成一个参数。任务可能出现在进程列表中，不要在里面写密钥。

```bash
agent-guard-dsh run -- "运行一次项目测试，说明第一个失败的原因。"
```

只支持在当前工作区直接调用本地前台 Bash。[执行前检查](../../adapters/dsh/README.md#opt-in-bash-exfil)继续生效。宿主子进程仅保留最小 `PATH`（启动器 Python 所在目录加 `/usr/bin:/bin`），不继承代理或自定义 CA 环境变量；位于 `/usr/bin` 之外的项目工具可能需要显式路径。此模式不组合启用原生 read 保护，也不支持后台任务、嵌套调用、远程执行或提权。宿主沙箱可能只有部分限制生效。

## 如何理解结果

完整且未超限的简短诊断会保留或脱敏，命令非零退出时也一样。任一路输出截断或无法安全披露时，标准输出和标准错误会一起扣留。已确认的退出码仍会出现在工具结果中。不要为了取回正文而重复执行命令。

宿主底层日志可能保留原文。命令参数、其他工具、网络访问和最终回答不在此过滤范围内。

启动器向标准输出写入最终回答，向标准错误写入诊断。退出码 0 表示回答交付完成，Bash 命令本身仍可能失败。2 表示用法错误，78 表示配置或绑定遭拒，1 表示运行或交付失败，130 表示中断。看到 `MAY_HAVE_RUN` 时，先检查工作区和会话记录，再决定是否重试。

## 更换或恢复配置

每个系统账户共用一份宿主配置，各项目保留自己的保护策略。启动器从系统账户记录定位主目录，不依赖 `HOME` 或 `DSH_HOME`。工作区与以下两个私有目录应互不包含。

- `~/.config/agent-guard/dsh/active.json` 指向当前配置代。
- `~/.local/state/agent-guard/dsh/` 保存历代配置、会话和临时文件。请限制访问权限。

如果 `check` 报告安装漂移，先核对安装来源、Node 和 Python 路径。更换宿主、服务地址或模型时，审阅后在完整的 `init` 命令末尾加上 `--replace`。要切回旧配置，用先前核实过的安装路径和参数重新执行这条命令。已有会话保留在原来的配置代中。停止使用该入口即可停用此模式，无需改动普通 DSH 配置。

从开发版升级时，包版本或路径变化可能触发 `INSTALL_DRIFT`。核对安装来源和参数后，重新运行带 `--replace` 的 `init`，再执行 `check --json`。
