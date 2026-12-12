# 0.3.8 — DSH host admission, selective restore example, and Lab hardening

This maintenance release expands the default DSH deletion adapter to five exact
host versions (`0.2.2-rc.5` and `0.3.0-alpha.1` added alongside `0.1.5-rc.1`,
`0.2.0-rc.2`, and `0.2.1-alpha.4`), adds a standalone Linux Guard-lab selective
restore exercise, hardens DSH Lab pair pinning and offline replay, refines
Exfil-guard's hyphenated identifier boundary, and updates recovery handoff and
Kimi Code MCP guidance. The CLI and MCP interfaces, production dependencies,
and on-disk recovery and policy formats remain compatible with `0.3.7`.

本维护版将 DSH 默认删除适配器扩展至五个精确版本（在 `0.1.5-rc.1`、`0.2.0-rc.2`、
`0.2.1-alpha.4` 基础上新增 `0.2.2-rc.5` 与 `0.3.0-alpha.1`），新增独立可运行的
Linux Guard-lab 选择性恢复演练，加固 DSH Lab 配对锁定与离线回放规则，修正
Exfil-guard 连字符标识符边界，并完善恢复冲突交接与 Kimi Code MCP 接入说明。
升级沿用 `0.3.7` 的 CLI／MCP 接口、依赖、恢复清单与配置格式。

## DSH adapter

- Default deletion admission in `package.json` and
  `adapters/dsh/compatibility.json` now covers five exact DSH versions:
  `0.1.5-rc.1`, `0.2.0-rc.2`, `0.2.1-alpha.4`, `0.2.2-rc.5`, and
  `0.3.0-alpha.1`. For the two new versions (`0.2.2-rc.5` declares Node
  `>=24.9.0`; `0.3.0-alpha.1` declares `^24.22.3 || >=26.13.1`), Ubuntu 24.04 /
  Node `24.22.3` native CI checks exercise the unmodified packed archive across
  engines/peer fallback admission, unlisted-version refusal, scripted root and
  child sessions under `workspace-write`, one-time approval, quarantine, and
  byte-for-byte restore.
- Opt-in Bash Exfil (`exfilBashGuard`, off by default) is exercised on both
  `0.2.2-rc.5` and `0.3.0-alpha.1` in Ubuntu CI across ordinary commands,
  template reads, pre-deletion refusal, and root/child sessions with complete
  tool-result canary checks.
- Optional native text-read redaction (`readResultGuard`, Node 22) and formal
  Lab live capture remain limited to `0.1.5-rc.1` and `0.2.0-rc.2`.
  [DSH compatibility](../design/dsh-compatibility.md)
  · [DSH adapter](../../adapters/dsh/README.md)
  · [Opt-in Bash Exfil](../guides/harness-capabilities.md#opt-in-bash-exfil)

## Guard-lab

- Adds a zero-model, standard-library Linux selective restore exercise under
  `docs/lab/examples/selective-restore/` covering three fresh synthetic Git
  workspaces (free relative path, free absolute path, and occupied-destination
  conflict), a 17-vector offline calibration, an independent scorer, caller
  `AGENT_GUARD_*` environment isolation, and Linux installed-package CI
  verification.
  [Selective restore example](../lab/examples/selective-restore/README.md)
  · [Lab guide](../lab/guard-lab.md#selective-restore-on-linux)
- Hardens the DSH Lab harness: pair schema v2 plans now require explicit DSH
  host, native session format, and parser versions and refuse drift across
  setup, capture, and comparison. Native session replay rejects an
  `assistant/attempt` retry after a `tool/call` in the same step. Experimental
  offline parser 4 (`parser_version=4, native_format_version=4`) replays
  foreground Bash jobs, flags `MISSING_BASH_JOB_EVIDENCE` when a non-error
  local Bash result lacks its own settled job, and is checked against persisted
  Ubuntu root sessions. Live Lab capture continues to use parser 3 and receipt
  v6. [DSH Lab runner](../../adapters/dsh/harness/README.md)

## Exfil-guard and guidance

- Exfil-guard distinguishes hyphenated identifiers (such as
  `persist-credentials`) from standalone secret-store names while preserving
  standalone and path-qualified secret-store detections.
  [Exfil-guard rules](../../skills/exfil-guard/references/rules.md)
- Recovery handoff guidance clarifies checking `transactions` /
  `restore list --json` when stopping on a selective preview conflict so
  selected conflicts stay distinct from total remaining transaction items. MCP
  documentation adds Kimi Code setup notes covering project/home configuration,
  workspace trust, and `"deferred": true` on-demand tool loading.
  [Recovery handoff](../guides/recovery-feedback.md#recovery-handoff)
  · [Kimi Code MCP](../guides/mcp.md#kimi-code)

## Upgrade and verification

Keep the CLI, optional MCP server, doctor, and linked Skills on the same
installation. Review a doctor `DRIFTED` result after changing the package
version before recording a new baseline. Verify the exact version on the
registry or use a checked archive.
[Installation guide](../guides/getting-started.md)
· [GitHub Release](https://github.com/mokuyoaxis/agent-guard/releases/tag/0.3.8)
· [npm version](https://www.npmjs.com/package/@mokuyoaxis/agent-guard/v/0.3.8)

Release pre-flight validation covers the 18-job cross-platform CI matrix
(Linux and macOS Python `3.9`–`3.13`, Optional MCP Python `3.10`/`3.13`, Node
22 DSH adapter smoke and Lab regressions, Windows Core RC Python `3.13`, Linux
installed-package selective restore, and Ubuntu 24.04 / Node `24.22.3` native
DSH `0.2.2-rc.5` and `0.3.0-alpha.1` Delete, opt-in Exfil Bash, and persisted
root-session replay), an isolated `0.3.8` archive install with CLI/Lab checks,
and release-notes link rendering.

DSH `0.2.2-rc.5` and `0.3.0-alpha.1` formal Lab live capture (receipt v7 / pair
schema v3), DSH optional native text-read redaction (`readResultGuard`), Kimi
Code `2.9.1` compatibility profile updates, online Unicode enforcement, and
non-delete overwrite checkpoints remain outside this release. Protection applies
at inspected entry points; operating-system isolation is a separate deployment
boundary.
[Harness capabilities](../guides/harness-capabilities.md)
· [Development CI](https://github.com/mokuyoaxis/agent-guard/actions/workflows/ci.yml)
