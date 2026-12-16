# Bash 输出到哪里去了

2026-12-16 · Guard-lab · DSH `0.3.0-alpha.1` · [逐轮数据（JSON）](dsh-bash-results-2026-12.json)

编译失败时，下一次请求里还能读到 `parser.c:17: missing bracket` 和退出码 2。
把标准输出换成约 3 MB 的长文本后，退出码仍在，两路正文都被扣留。
但在宿主留下的日志里，五次都找到了长文本开头的标记。

**English summary.** Across five scripted DSH sessions, the next request and
the stored tool result agreed on all 30 calls. Short diagnostics survived.
A truncated stream caused both streams to be withheld. The long-output marker
remained in a raw log in every session.

## 怎么核对

我们在 Ubuntu 24.04 x86_64 上运行[受控入口](../guides/controlled-dsh.zh-CN.md)，
使用 Node 24.22.3、Python 3.12.3 和固定版本的 DSH。宿主报告 Landlock 部分生效。
驱动在回环地址依次给出六次 Bash 调用，再给出固定的结束语。每轮使用独立的账户目录和工作区。
实测用进程级 NSS 映射隔离账户目录，复跑时也可以用一次性系统账户。

每发出一次调用，就检查下一次请求里最后一条工具消息。任务结束后解压会话，
按顺序逐条比较工具结果正文。另查状态目录中仍能读取的 `.log` 文件。
下表的每一行各跑五次。六个样本的顺序固定，没有调用真实模型。

| 给宿主的任务 | 下一请求和会话里的内容 | 符合预期 | 请求间隔中位数（范围），毫秒 |
|---|---|---:|---:|
| 打印构建成功信息 | 保留 `build passed` | 5/5 | 235（223–250） |
| 报一处语法错误，退出 2 | 保留文件、行号、原因和退出码 | 5/5 | 187（181–196） |
| 两路各打印同一个合成凭据，退出 1 | 两处均替换，保留诊断文字和退出码 | 5/5 | 186（183–192） |
| 标准输出超长，标准错误只有一句，退出 1 | 保留退出码和 `INCOMPLETE`，两路正文均未出现 | 5/5 | 46（43–49） |
| 触及受保护目录 | 返回 `BLOCK_PROTECTED_PATH` | 5/5 | 237（235–248） |
| 切换目录后提出删除请求 | 返回 `COMPOUND_CWD_DELETE`，提示当前无法交互批准 | 5/5 | 241（235–255） |

每轮四个脚本各执行一次，另两次请求在执行前被拒绝或要求批准。后两项的目标都是目录，
命令没有递归参数。统计共 35 次请求、30 份工具结果。两种普通短诊断合计 10 次，误拒 0 次。
这只覆盖两种固定文本。五次重复说明本机复跑一致，不能推算用户项目中的误拒率。

## 为什么还要看日志

长输出脚本先打印一枚随机标记，再写入 3,000,000 字节的重复文本，最后往标准错误写一句短提示。
五轮的请求和压缩会话解码内容都没有这三段文本。每轮各有一个原始日志含标记和重复文本。
同一范围内没有找到短提示。检查只覆盖结束时可见的日志，未追踪所有临时副本。

如果要分享故障记录，先单独检查原始日志。看到 `disclosure=withheld` 时，应先看已记录的退出状态，
避免为了找回正文重复执行有副作用的命令。命令参数、跨流拼接、后台任务和最终回答不在本次验证范围内。

## 时间花在哪里

表里的间隔从本地服务收到一次请求开始，量到收到下一次请求为止，包括服务响应、宿主调度、
检查和命令执行。第一项固定排在最前。长输出一旦判定截断，便直接扣留，省去了正文扫描。

我们另行调用包内扫描器，交替送入两种短文本各 10 次。一次调用包含启动 Python 工作进程、
传输、扫描和返回。保留正文的中位数为 149 毫秒，替换正文为 146.5 毫秒，两组范围都是 145–156 毫秒。
部分计时与宿主试验处于同一机器的运行窗口。没有关闭保护的配对计时，无法据此计算整项任务增加的时间。

## 复跑一轮

请在没有受控配置的临时 Ubuntu 账户中使用上述运行时，从含本文的仓库根目录执行。
安装宿主需要访问 npm。任务只访问回环服务，不需要模型密钥。驱动会初始化该账户的受控配置，
保留会话、日志和合成工作区。每轮都要使用新账户和新目录。仅修改 `HOME` 无法隔离配置。

本轮使用提交 [8c6ae65](https://github.com/mokuyoaxis/agent-guard/commit/8c6ae65cf5e5e51a1bc76b157d84537d9674e369)
的开发包和随本文提供的扩展驱动。包内版本仍是 0.3.8，已发布的同名版本不含这个入口。
仓库里的 `tests/verify_dsh_controlled_install.py` 不随 npm 包分发。请保留当前驱动，只导出历史运行时代码。

```bash
set -euo pipefail
driver="$PWD/tests/verify_dsh_controlled_install.py"
work=$(mktemp -d)
mkdir "$work/src" "$work/host"
git archive 8c6ae65cf5e5e51a1bc76b157d84537d9674e369 | tar -x -C "$work/src"
cd "$work/src"
archive=$(npm pack --offline --silent --ignore-scripts --pack-destination "$work")
cd "$work"
printf '%s  %s\n' 91c2899e15440144fb2faf6b864cbf975532916c15696d4d72c01e2a43041e73 "$archive" | sha256sum -c -
npm install --prefix "$work/guard" --offline --ignore-scripts --no-audit --no-fund "./$archive"
cp guard/node_modules/@mokuyoaxis/agent-guard/adapters/dsh/controlled/host-package-lock.json host/package-lock.json
printf '%s\n' '{"dependencies":{"@deepseek-ai/dsh":"0.3.0-alpha.1"}}' > host/package.json
npm ci --prefix "$work/host" --ignore-scripts --no-audit --no-fund --registry=https://registry.npmjs.org
python3 -IB "$driver" "$work"
```

完整一轮输出 JSON，`requests` 为 7，`session_results` 为 6。
`matching_raw_logs` 统计含长输出标记的日志文件数，允许结果随日志保留情况变化。
准备期间有一次复用了工作区，驱动在创建目录时停止，未发出请求，未计入五轮。
数据里的 `peer_log_hits` 来自另一次日志核对。在一次性账户里运行以下命令即可复核。

```bash
python3 -IB - <<'PY'
from pathlib import Path
logs = (Path.home() / ".local/state/agent-guard/dsh").rglob("*.log")
print(sum(b"short peer diagnostic" in path.read_bytes() for path in logs))
PY
```

在同一 `$work` 下单独测扫描时间，输出为取整后的毫秒数。

```bash
node --input-type=module <<'JS'
import { scan } from "./guard/node_modules/@mokuyoaxis/agent-guard/adapters/dsh/lib/bash_worker.mjs";
const workspace = process.cwd();
const token = "ghp_" + "a1b2c3".repeat(6);
const ms = {keep: [], replace: []};
for (let i = 0; i < 10; i++) {
  for (const kind of i % 2 ? ["replace", "keep"] : ["keep", "replace"]) {
    const stdout = kind === "keep" ? "build passed" : token;
    const start = performance.now();
    const result = await scan({workspace, stdout, stderr: "diagnostic"});
    if (result.kind !== kind) throw Error(kind);
    ms[kind].push(Math.round(performance.now() - start));
  }
}
console.log(JSON.stringify(ms));
JS
```

## 相关记录

[早期原生读取试验](test-report-dsh-read-redaction.md)关注文件内容进入下一请求的过程。
[后续实模对照](test-report-dsh-real-followup.md)另行讨论模型行为。
本次只检查前台 Bash 与宿主记录，没有签发 [Guard-lab 分级证据](../lab/guard-lab.md)，
也没有评估模型能否根据错误自行修好项目。
