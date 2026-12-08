# 0.3.6 — Delete-guard classification and Exfil-guard secret-source hardening

Focused defense-hardening release that closes adjacent spellings of already
documented contracts, with zero new production dependencies, zero CLI/MCP
surface changes, and zero storage or policy migration. Delete-guard recognizes
more forms of force push, `find` actions, brace expansion, inline interpreter
deletion, and three additional POSIX wrappers, with matching DSH/Claude/Kimi
prefilters. Exfil-guard recognizes more whole-environment dump spellings,
decides dotenv template exemption from the complete quote-aware filename on
every channel, and redacts the full contiguous body of truncated PEM private
keys.

本维护版本在零新增生产依赖、不改变 CLI／MCP 接口与存储／策略格式的前提下，
收紧既有防护契约的相邻写法：Delete-guard 补齐 `git push` 短选项簇、`find`
删除动作、无引号花括号展开、内联解释器删除与 `timeout`／`ionice`／`setsid`
包装器识别，并同步 DSH／Claude／Kimi 快筛；Exfil-guard 补齐整环境导出变体，
按引号与转义感知的完整文件名统一判定 dotenv 模板豁免，并对截断 PEM 私钥覆盖
整段连续正文脱敏。

## Changes

### Delete-guard classification and wrapper coverage

- **Force push and remote deletion:** `git push` recognition covers clustered
  short options (`-uf`, `-fu`, `-ff`, `-du`), `-o`/`--push-option` values, and
  refspecs after `--`, while ordinary pushes stay allowed.
- **`find` actions:** `-exec`, `-execdir`, `-ok`, and `-okdir` now detect every
  supported delete verb, wrapped commands, and inline scripts, not only
  `rm`.
- **Brace expansion:** A quote-aware, segment-scoped check treats unquoted
  brace expansion (`{src,tests}`, `build{1,2,3}`, `{1..3}`, `{a..c}`,
  `file{,.bak}`, `{rm,echo}`) as an undeterminable effect. Quoted literal
  filenames such as `'file{1,2}.txt'` and unrelated sibling segments are not
  tainted.
- **Inline interpreters:** Python `os` import aliases (`from os import remove`,
  `import os as o`), Node CommonJS destructuring and ESM `fs`/`node:fs`
  imports, and bare Perl `unlink` are blocked as
  `BLOCK_UNDETERMINABLE_EFFECT`. The Core classifier and the DSH, Claude Code,
  and Kimi Code prefilters forward the same shapes, while benign forms such as
  `from os import path` and `items.remove(1)` stay quiet.
- **Help and version queries:** Only standalone `--help`/`--version` queries
  without targets are allowed; mixed forms such as `rm -rf build --help`
  remain blocked.
- **Wrappers:** `timeout` (including signal and duration options), `ionice`,
  and `setsid` are unwrapped before classification. `busybox` remains outside
  the declared wrapper list.
- **POSIX lexing:** A trailing incomplete escape (for example `rm target.txt\`)
  fails closed with a parse error, matching `shlex` behavior, while valid
  escapes and quoted arguments parse as before.
  See [Delete-guard policy](../../skills/delete-guard/references/policy.md).

### Exfil-guard secret sources and redaction

- **Whole-environment dumps:** `printenv` and `env` with `-0`, `--null`, or
  `--`, `command` prefixes, and absolute-path forms are refused as
  `BLOCK_SECRET_SOURCE_DUMP` without reading values. Named `printenv VAR`,
  `--help`, and `env VAR=val cmd` stay quiet.
- **Dotenv templates by complete filename:** The four documented templates
  (`.env.example`, `.env.sample`, `.env.template`, `.env.dist`) go through
  regular content scanning on every channel. The template decision now uses
  the complete filename: Bash arguments are reconstructed from quotes,
  ANSI-C `$'...'`, escapes, concatenation, and `KEY=`/`--flag=`/`@` prefixes,
  and text payloads respect quoted literals, JSON escapes, and prose
  punctuation. Non-template filenames such as `.env.example~`,
  `.env.example.local`, `".env.example (copy)"`, or `cat .env.example.` stay
  blocked, consistent with `safe_read`, `agent-guard-exfil-export`, and
  Delete-guard secret-store path protection. Malformed quoting fails closed.
- **Public diagnostics:** `check_span` reports a fixed reason for a secret
  source without echoing the matched filename or variable name.
- **Truncated PEM private keys:** A private-key header followed by a Base64
  body of at least 24 characters is detected even without an `END` line. The
  redaction covers the entire contiguous body, including short trailing lines
  and partial `END` trailers, so sanitized output and audit records retain no
  key material. Header-only documentation stays quiet.
- **Path exemption scope:** The Skill guide states that `[paths] ignore` in
  `.agent-guard/exfil-allow.toml` skips all scanning for the whole file,
  including credentials added later and Git `pre-commit` staged reads, and is
  a reviewed operator decision. Referring to a template filename is preferred
  in documentation.
  See [Exfil-guard rules](../../skills/exfil-guard/references/rules.md) and
  [repo-local exemptions](../../skills/exfil-guard/SKILL.md).

Online Unicode enforcement remains a separate follow-up outside this release.
Agent Guard provides an operational guardrail at inspected entry points, not
OS-level isolation.

## Upgrade

Check the exact [GitHub Release](https://github.com/mokuyoaxis/agent-guard/releases/tag/0.3.6)
and [npm version](https://www.npmjs.com/package/@mokuyoaxis/agent-guard/v/0.3.6)
before registry installation. If unavailable, use a reviewed checkout or a
checked local archive.

Keep doctor, CLI, MCP server, and linked Skills on the same installation.
Version `0.3.6` retains the `0.3.5` CLI/MCP surface (**17 npm CLI entrypoints**,
**15 default / 16 Codex MCP tools**, **7 `exfil-guard` Skill entrypoints**),
introduces no new production dependencies, and requires no recovery manifest,
policy, or session-accounting migration. Because local doctor runtime
fingerprints include `package.json`, an existing baseline recorded against
`0.3.5` or earlier may report `DRIFTED` after upgrading; review the change
before writing a new baseline.

Some commands that `0.3.5` allowed are now refused or contained: unquoted
brace expansion in a delete target, inline interpreter imports of deletion
APIs, and `find -exec` with other delete verbs are refused, while
`timeout`/`ionice`/`setsid`-wrapped deletions now follow the same
classification as the unwrapped command.
Rewrite such commands with explicit literal targets, or quote literal
filenames that contain braces. Mentioning an exact dotenv template name is
allowed and regular content scanning still applies. Bare `.env` mentions remain
`BLOCK_SECRET_SOURCE_DUMP` on `file-write`, as before.

Core/CLI requires Python 3.9+ and Git. Optional MCP retains Python 3.10+ and
`mcp==2.3.0`. TOML `safe_view` and Kimi TOML doctor helpers require Python
3.11+. Existing platform boundaries are unchanged.

## Validation and scope

Pre-release validation covers full 15-job cross-platform CI on the hardening
commit (Linux and macOS Python `3.9`–`3.13`, Optional MCP SDK `2.3.0` Python
`3.10`/`3.13`, Node 22 DSH checks, and Windows Core RC Python `3.13`),
dedicated regressions for every closed spelling and its benign controls
(including cross-entrypoint dotenv parity across text, Bash, `safe_read`,
export scanning, and Delete-guard path checks), real-stdio MCP protocol tests,
repository corpus noise and Markdown link checks, and isolated-install
verification of the candidate archive (CLI decisions, Claude/Kimi hook
refusals, and zero PEM residue in sanitized output).

Third-party external test results were re-scored on the same tree with their
original denominators kept separate: one set recorded all in-contract positive
samples caught (strict refusals and expected containment) with zero false
positives on its benign samples, and a second set recorded all `0.3.6`-scoped
samples handled with zero false positives on its normal controls. Samples
outside this release (for example `busybox` wrapping, encoded or split
payloads, and online Unicode controls) are recorded as residual and are not
claimed as fixed.

These results are static and dry-run checks of classification and redaction.
They do not establish native shell interception on every host, general model
reliability, or OS sandboxing; see the
[capability matrix](../guides/harness-capabilities.md). Follow
[development CI](https://github.com/mokuyoaxis/agent-guard/actions/workflows/ci.yml)
for exact commit-level runs.
