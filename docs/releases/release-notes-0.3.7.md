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
- Literal target paths retain leading and trailing whitespace. Supported ANSI-C
  byte escapes preserve UTF-8 file names. Locale-dependent Unicode escapes and
  ambiguous target paths fail closed.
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
  applies. Truncated PEM detection counts contiguous body lines together and
  sanitizes short trailing lines and partial footer text.
  [Exfil-guard rules](../../skills/exfil-guard/references/rules.md)

## Upgrade and verification

Keep the CLI, optional MCP server, doctor, and linked Skills on the same
installation. Review a doctor `DRIFTED` result after changing the package
version before recording a new baseline. Verify the exact version on the
registry or use a checked archive. [Installation guide](../guides/getting-started.md)
· [GitHub Release](https://github.com/mokuyoaxis/agent-guard/releases/tag/0.3.7)
· [npm version](https://www.npmjs.com/package/@mokuyoaxis/agent-guard/v/0.3.7)

Candidate validation covers deterministic parser and redaction tests, simulated
adapter checks, an isolated archive install, and selective restore with both
vacant and occupied original paths. Native host evidence remains scoped to
each recorded host and entry point. Protection applies at inspected entry
points. Operating-system isolation is a separate deployment boundary.
[Harness capabilities](../guides/harness-capabilities.md)
