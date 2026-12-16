# 0.4.0 — Foreground Bash results in DSH

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="../../assets/agent-guard-release-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="../../assets/agent-guard-release.svg">
    <img src="../../assets/agent-guard-release.svg" alt="AGENT-GUARD" width="760">
  </picture>
</p>

A compiler can exit with code 2 and still tell the agent exactly which line
to fix. The new `agent-guard-dsh` command keeps that diagnostic when it can
safely return it. It checks stdout and stderr before the tool result reaches
DSH history and the next model request.

If either stream is truncated, both bodies are withheld. A confirmed exit
code is still reported. If the launcher reports `MAY_HAVE_RUN`, check the
workspace before trying again. A missing reply does not tell you whether
the command ran.

## What the host kept

We ran [five scripted sessions](../reports/dsh-bash-results-2026-12.md).
The next request and the saved tool result agreed on all 30 calls. Both
short diagnostics survived each run. In all five sessions, the marker from
the long output was still present in a raw host log. Review those logs
separately before sharing them.

The [per-run data](../reports/dsh-bash-results-2026-12.json) covers a
development build with a loopback provider. We made no model calls.

## Upgrading

```bash
npm install --prefix /absolute/path/to/agent-guard-install @mokuyoaxis/agent-guard@0.4.0
```

Existing DSH profiles keep their current behavior. To try the new command,
follow the [installation guide](../guides/controlled-dsh.md) or
[中文指南](../guides/controlled-dsh.zh-CN.md). The launcher uses its own
locked DSH `0.3.0-alpha.1` installation on Ubuntu 24.04 x86_64 with Node
24.22.3. It supports direct local foreground Bash calls in one headless
task. Background jobs, other tools and the final answer are outside this
filter. Host sandbox enforcement may be partial.

The optional native read guard now accepts an additional verified npm
file digest for CLI `0.1.5-rc.1` with SDK `0.1.5-rc.2` on Node 22.
[DSH compatibility](../design/dsh-compatibility.md) lists the separate
host requirements. Candidate Lab checks for two newer hosts leave formal
capture on `0.1.5-rc.1` and `0.2.0-rc.2`.

The existing five deletion adapter versions, MCP tools, approvals and
recovery formats are unchanged. No policy or quarantine migration is needed.
