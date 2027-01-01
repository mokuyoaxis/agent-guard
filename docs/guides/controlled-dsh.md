# Controlled DSH

[中文](controlled-dsh.zh-CN.md)

Use `agent-guard-dsh` when you want the agent to see a test failure without
sending recognizable credentials from the Bash output back to the model.
It runs one headless task in the current directory. Ordinary `dsh`, the
[plugin](../../adapters/dsh/README.md) and MCP keep their existing behavior.
The launcher ships with Agent Guard 0.4.0.

## Install the launcher and host

Use these commands once npm lists 0.4.1. The original DSH verification covers 0.4.0.

Use Ubuntu 24.04 x86_64, the official Node 24.22.3 Linux x64 build, npm
and Python 3.11 or 3.12. Use a trusted absolute PATH. The separate DSH
0.3.0-alpha.1 installation needs its locked dependencies. A version number
alone does not identify the same Cordis and SDK files.

The commands download both packages from npm. Keep the new directory and
its printed path for later shells.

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

## Set up once, then run from a project

Set `base` to the printed absolute path. Run `init`, `check` and `run`
from a checkout or project directory, not from `$HOME` or either private
config/state directory (overlapping paths fail with `PROFILE_INVALID`).
Use your own trusted OpenAI Chat Completions endpoint and model ID in
place of the examples. The base URL must end in `/v1`. Plain HTTP is
limited to literal `127.0.0.1` or `[::1]`. Redirects are refused. Do not
include credentials in the URL.

```bash
export PATH="$base/guard/node_modules/.bin:$PATH"
agent-guard-dsh init --host-executable "$base/host/node_modules/.bin/dsh" \
  --base-url https://gateway.example/v1 --model example/model
agent-guard-dsh check --json
```

Neither command needs a model key. Initialization verifies the host and
loads the tool bindings offline. A successful static check reports
`binding: NOT_RUN` and says nothing about endpoint availability.

Change into the project. Supply `AGENT_GUARD_DSH_API_KEY` to the launcher
through your credential manager. The task is one quoted argument after
`--` and can appear in process listings.

```bash
agent-guard-dsh run -- "Run the project tests once and explain the first failure."
```

Only direct local foreground Bash calls in the current workspace are
supported. The [pre-execution checks](../../adapters/dsh/README.md#opt-in-bash-exfil)
remain active. The host runs with a minimal `PATH` (the launcher's Python
directory plus `/usr/bin:/bin`) and does not inherit proxy or custom CA
environment variables, so project tools outside `/usr/bin` may need
explicit paths. This mode does not combine with the optional native read
guard. Background jobs, nested or remote calls and elevation are outside
the supported path. Host enforcement can be partial.

## Interpret the result

Both streams must be complete and within budget. Short diagnostics can
be kept or redacted, including for nonzero command exits. If either
stream is incomplete or cannot be safely disclosed, both are withheld.
A confirmed exit code still appears in the tool result. Do not rerun a
command just to recover its output. Raw host logs may contain the original
text. Arguments, other tools, network access and final answers are not filtered.

The launcher writes the final answer to stdout and diagnostics to stderr.
Exit 0 means the answer was delivered. The Bash command may have failed.
Exit 2 indicates usage, 78 setup or binding refusal, 1 a runtime or delivery
failure and 130 interruption. For `MAY_HAVE_RUN`, inspect project changes
and session records before deciding whether to retry.

## Change or recover a profile

One profile belongs to the OS account. Projects keep their own guard
policies. The launcher uses the account home, independent of `HOME` and
`DSH_HOME`. Keep the workspace separate from both private locations.

- `~/.config/agent-guard/dsh/active.json` selects the current generation.
- `~/.local/state/agent-guard/dsh/` holds generations, sessions and temporary files. Restrict access to these files.

If `check` reports drift, verify the installation, Node and Python paths
and the original package source. To change the host, endpoint or model,
review the new values and repeat the full `init` command with `--replace`.
To switch back, repeat it with the earlier verified installation and values.
Existing sessions stay in their original generation. Stop invoking the
launcher to stop using this mode. No change to the ordinary DSH profile is required.

Upgrading a development build can trigger `INSTALL_DRIFT` when the package version or path changes. Verify the installation and settings, run `init` with `--replace`, then repeat `check --json`.
