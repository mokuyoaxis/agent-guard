# 0.3.7 — Shell classification and secret-source hardening

This maintenance release improves how Delete-guard and Exfil-guard interpret
shell input at supported entry points. The CLI and MCP interfaces, production
dependencies, and on-disk recovery and policy formats remain compatible with
`0.3.6`.

本维护版补强 POSIX 续行、字面路径、命令头与宿主预筛的一致性，也完善整环境读取、
heredoc、dotenv 模板和截断 PEM 的判定。升级沿用 `0.3.6` 的 CLI／MCP 接口、
依赖、恢复清单与配置格式。

## Delete-guard

- POSIX LF continuations preserve command and target boundaries. Claude Code,
  Kimi Code, and the DSH adapter forward supported continuation, mixed-quote,
  and command-head brace forms to Core.
- POSIX shell classification preserves leading and trailing whitespace in
  literal target paths. Supported ANSI-C byte escapes preserve UTF-8 file
  names. Locale-dependent Unicode escapes and ambiguous target paths fail
  closed. Cleanup selection, MCP deletion, and MCP selective restore reject
  targets ending in whitespace.
  [Cleanup Copilot](../guides/cleanup-plan.md) · [MCP path rules](../guides/mcp.md#tools-and-limits)
- Inline deletion classification covers more valid Python, Perl, and Node
  forms. Normal imports, collection operations, and standalone help queries
  remain usable. [Delete-guard policy](../../skills/delete-guard/references/policy.md)

## Exfil-guard

- Whole-environment read detection recognizes supported wrapper and argument
  roles. Ordinary named lookups and environment setup for a normal child
  command retain their existing behavior.
- Bash scanning distinguishes literal heredoc data from stdin shell scripts at
  the supported entry points. Credential scanning still covers the original
  text.
- Exact dotenv template file names remain exempt from the source-reference rule
  after supported shell quote reconstruction. Regular credential scanning still
  applies. Exfil-guard accumulates contiguous body lines to redact recognized
  truncated PEM blocks, including short final lines and partial closing markers.
  [Exfil-guard rules](../../skills/exfil-guard/references/rules.md)

## Upgrade and verification

Keep the CLI, optional MCP server, doctor, and linked Skills on the same
installation. Review a doctor `DRIFTED` result after changing the package
version before recording a new baseline. Verify the exact version on the
registry or use a checked archive. [Installation guide](../guides/getting-started.md)
· [GitHub Release](https://github.com/mokuyoaxis/agent-guard/releases/tag/0.3.7)
· [npm version](https://www.npmjs.com/package/@mokuyoaxis/agent-guard/v/0.3.7)

Release pre-flight validation covers the 15-job cross-platform CI matrix on
the candidate commits (Linux and macOS Python `3.9`–`3.13`, Optional MCP Python
`3.10`/`3.13`, Node 22 DSH checks, and Windows Core RC Python `3.13`),
deterministic parser and redaction regressions, simulated adapter checks, an
isolated archive install, and selective restore with both vacant and occupied
original paths. Native host evidence remains scoped to each recorded host and
entry point. Online Unicode enforcement and non-delete overwrite checkpoints
remain outside this release. Protection applies at inspected entry points;
operating-system isolation is a separate deployment boundary.
[Harness capabilities](../guides/harness-capabilities.md)
· [Development CI](https://github.com/mokuyoaxis/agent-guard/actions/workflows/ci.yml)
