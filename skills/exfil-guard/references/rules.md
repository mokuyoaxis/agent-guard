# exfil-guard rules reference (V1.y / MVP)

The frozen rule table. Rule ids are **payload**, not verdict codes: adding a
pattern is a minor release and needs no new reason code (design 2.2 rule 3).
Reason codes are the contract third parties build against.

## Decision Protocol

| Decision | Meaning | Tier | Rank |
|---|---|---|---|
| `ALLOW` | nothing matched, or the match is provably benign (placeholder, workspace-relative path, system prefix) | SAFE | 0 |
| `SANITIZE` | the guard returns a **redaction plan**; the payload owner rewrites and emits | SAFE | 1 |
| `ASK` | single-execution authorization; the channel cannot be rewritten and cannot be un-done | AMBIGUOUS | 3 |
| `BLOCK` | refuse: immutable/remote history, un-scannable payload, invalid config | FORBIDDEN | 4 |

`RELOCATE`/`SNAPSHOT` (rank 2) belong to delete-guard and never appear here:
there is no compensation for an emission.

**Why `SANITIZE` ranks *below* `ASK`.** It is automatic (SAFE tier), while ASK
forfeits automation. A payload carrying both a sanitizable secret and an
un-rewritable shape must ASK - you cannot silently proceed when part of the
emission is uninspectable.

Exit codes (`check_span.py` and `sanitize.py`): `0` allow/sanitize · `2` block · `3` ask ·
`1` error.

The checker returns a proposal. The sanitizer outputs a payload only after
ALLOW or a verified SANITIZE; ASK/BLOCK/errors produce no payload on stdout.
External plans must match the freshly derived offsets and placeholders, with
any supplied metadata agreeing too. Missing, extra, overlapping or stale ranges
and arbitrary replacements are refused. Revalidation binds the plan to current
scan facts, not to a byte-identical input fingerprint. The library returns empty
`text` for ASK/BLOCK. Both CLIs share default workspace/mode resolution; the
checker retains its explicit mode/path overrides, which are not authorization
for the sanitizer. Input and plan files are bounded UTF-8 text.

In `0.3.2+`, `sanitize.py --json` returns the structured
result. `ASK` and `BLOCK` return an empty `text` and `redaction_plan: []`.
Invalid arguments or plans return a fixed error and exit 1. `--dry-run` and
`--json` are separate output modes. The JSON path withholds a payload if a
known secret remains only because of a configured exemption. The plain-text
CLI retains its existing exemption behavior, and the sanitizer accepts
neither `--mode` nor `--path`.

## Reason codes

| Code | Decision | Meaning |
|---|---|---|
| `ALLOW_SECRET_PLACEHOLDER` | ALLOW | every match is a documented placeholder or an `<REDACTED>` marker |
| `ALLOW_PATH_IN_WORKSPACE` | ALLOW | every path is workspace-relative or a system prefix |
| `SANITIZE_SECRET_REDACT` | SANITIZE | a credential would leave; a redaction plan is returned |
| `SANITIZE_PATH_REWRITE` | SANITIZE | a host-identifying path would leave; a plan is returned |
| `ASK_SECRET_EMISSION` | ASK | credential on a channel that cannot be rewritten (stdout cannot be un-printed) |
| `ASK_PATH_EMISSION` | ASK | host path on such a channel; low severity |
| `BLOCK_SECRET_EMISSION` | BLOCK | credential about to enter immutable/remote history |
| `BLOCK_PATH_EMISSION` | BLOCK | host path about to enter immutable/remote history |
| `BLOCK_SECRET_SOURCE_DUMP` | BLOCK | the payload reads a secret store the guard cannot see into |
| `BLOCK_OUTPUT_UNSCANNABLE` | BLOCK | never scanned: unknown channel, over cap, scanner error |

## Rule table (first match wins)

| # | Condition | Decision | Code |
|---|---|---|---|
| 1 | payload reads a secret store (`.env`, `.env.local`, `*.pem`, `id_rsa*`, `kubeconfig`, or whole-environment expansion such as `printenv`/`env` incl. `-0`/`--null`/`--`/`command`/absolute paths, `export -p`, `set`); only exact complete filenames matching the four documented dotenv templates (`.env.example`, `.env.sample`, `.env.template`, `.env.dist`) go through normal content scanning across all channels | BLOCK | `BLOCK_SECRET_SOURCE_DUMP` |
| 2 | match is a placeholder / already-redacted marker | ALLOW | `ALLOW_SECRET_PLACEHOLDER` |
| 3 | path is workspace-relative (and not the root itself) | ALLOW | `ALLOW_PATH_IN_WORKSPACE` |
| 4 | channel unknown or payload over the scan cap / scanner error | BLOCK | `BLOCK_OUTPUT_UNSCANNABLE` |
| 5 | channel is immutable history (`git-commit-message`, `git-push-payload`) | BLOCK | `BLOCK_*_EMISSION` |
| 6 | channel is neither rewritable nor persistent (`shell-stdout`) | ASK | `ASK_*_EMISSION` |
| 7 | secret, `deterministic` (T1) or context gate fired | SANITIZE | `SANITIZE_SECRET_REDACT` |
| 8 | secret, `contextual` without the context gate | ASK | `ASK_SECRET_EMISSION` |
| 9 | path matches a system prefix (`/usr`, `/etc`, `C:\Windows`, `/Users/Shared`) | ALLOW | `ALLOW_PATH_IN_WORKSPACE` |
| 10 | path is deterministic (host prefix, workspace ancestor, CI root) or the workspace root | SANITIZE | `SANITIZE_PATH_REWRITE` |
| 11 | path is contextual (generic absolute path, no host correlation) | ASK (SANITIZE in RESTRICTED) | `ASK_PATH_EMISSION` |

`RESTRICTED` tightens only: it promotes rule 11 to SANITIZE and never
loosens a BLOCK.

## Span rules (`secret/*`)

| Rule id | Shape | Anchor |
|---|---|---|
| `secret/openai-key` | `sk-` + 20+ url-safe chars, incl. `sk-proj-`/`sk-ant-`/`sk-live-` | prefix + length + charset |
| `secret/github-token` | classic `ghp_`/`gho_`/`ghu_`/`ghs_`/`ghr_` + 36; `github_pat_` + 22–255; `ghs_APPID_JWT` installation wrapper | vendor prefix; new wrapper has a structural JWT header |
| `secret/aws-access-key-id` | `AKIA`/`ASIA` + 16 upper-alnum | access-key identifier prefixes |
| `secret/gitlab-token` | `glpat-` + 20+ | prefix |
| `secret/slack-token` | `xox[baprs]-` | prefix |
| `secret/stripe-key` | `sk_live_`/`rk_live_` (never `sk_test_`) | prefix + live mode |
| `secret/pypi-token` | `pypi-` + 85+ base64url body characters, without a fixed maximum | documented vendor scanner shape |
| `secret/jwt` | three base64url segments; header decodes to JSON with a nonempty ASCII string `alg` | **structural**, not just `a.b.c` |
| `secret/private-key-block` | `-----BEGIN [X ]*PRIVATE KEY-----` … `-----END …`, or a truncated block with a private-key header plus a ≥24-char Base64 first body line (withholding all contiguous body lines and any partial `END` line; single-line header prose stays quiet) | delimiters or header + Base64 body; whole contiguous block withheld |
| `secret/connection-password` | nonempty password between the first userinfo colon and final `@` in a `scheme://` authority | URI credential context; only password withheld |
| `secret/npm-token` | `npm_` and 36 ASCII alphanumeric characters | fixed vendor format |
| `secret/google-api-key` | `AIza` and 35 base64url characters | Google Cloud, Gemini and Firebase key shape |
| `secret/huggingface-token` | `hf_` and at least 34 ASCII alphanumeric characters | vendor prefix and minimum length |
| `secret/sendgrid-key` | `SG.` followed by 22 and 43 base64url characters in dot-separated segments | fixed segment lengths |
| `secret/vault-token` | `hvs.` or `hvb.` and at least 24 base64url characters | service and batch token prefixes |
| `secret/digitalocean-token` | `dop_v1_`, `doo_v1_` or `dor_v1_` and 64 lowercase hex digits | personal, OAuth and refresh token prefixes |
| `secret/perplexity-key` | `pplx-` and at least 40 ASCII alphanumeric characters | vendor prefix and minimum length |
| `secret/http-basic-auth` | Basic Authorization header with a strictly decoded UTF-8 user/password pair | replaces the whole Base64 field |
| `secret/source-reference` | an env-var *name* with a complete credential component, a secret-store file name, or a whole-environment expansion | value-free (T2) |

Vendor/JWT boundaries use ASCII identifier characters so credentials adjacent
to CJK prose are detected while English identifier substrings stay quiet.
The new GitHub installation rule retains the complete `ghs_APPID_JWT` wrapper,
including long signatures, under the normal payload cap. App ID is opaque;
the JWT header must decode to JSON with a nonempty ASCII string `alg`. Generic
JWT detection requires that same declared header type. No business claims,
issuer, expiry or signature are authenticated, and algorithms are not limited
to a hardcoded enum. Format references: [GitHub's format notice](https://github.blog/changelog/2026-04-24-notice-about-upcoming-new-format-for-github-app-installation-tokens/)
and [updated format guidance](https://github.blog/changelog/2026-05-15-github-app-installation-tokens-per-request-override-header/).

AWS group/user/role/policy IDs (`AGPA`/`AIDA`/`AROA`/`ANPA`) are resource
identifiers and are excluded from the access-key rule, following the
[AWS prefix table](https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_identifiers.html#identifiers-unique-ids).
Their appearance inside a URI password or another credential context does not
exempt that enclosing credential. The JWT header type follows
[RFC 7515 §4.1.1](https://www.rfc-editor.org/rfc/rfc7515#section-4.1.1).

PyPI detection follows its [official scanner format](https://docs.pypi.org/api/secrets/#detecting-the-pypi-secret-format).
The entire body is captured under the normal payload cap, including longer
Macaroon caveats. `pypi-client-library`, short examples and whole placeholders
remain quiet. This is shape detection, without deserializing the Macaroon,
verifying authorization or reporting/revoking tokens through PyPI's API.
The legacy broad `sk-` shape remains protected pending a complete format
review; ordinary long component names with that shape can still match.

Variable references support `$NAME`, `${NAME}`, `$env:NAME` and `%NAME%`.
Underscores and camelCase/acronym boundaries separate complete components:
`TOKEN`, `PASSWORD`, `API_KEY` and `accessToken` are credential names;
`MONKEY` and `API_KEYBOARD` are not. A terminal `COUNT`, `LENGTH` or `ENABLED`
component denotes metadata (`TOKEN_COUNT`, `KEY_ENABLED`). Arbitrarily glued
lowercase/all-capital names are not split by substring guessing. Public-key
names retain the existing conservative behavior; there is no `PUBLIC*`
exemption. A benign first reference cannot hide a later credential reference.
Names are classified without resolving or reading their values.
Bare lower/title-case `key` (`$key`, `${key}`) is ambiguous with an ordinary
dictionary/schema key and is not classified by name alone. Uppercase `KEY`,
qualified names such as `apiKey`, and explicit `$env:key`/`%key%` references
remain protected. This narrow name boundary does not exempt source files or
template expressions as a whole; stronger names still cause refusal.

The URI rule uses original text coordinates. It supports percent encoding,
JSON-escaped scheme slashes, empty usernames (e.g. Redis), and literal `@`
inside a password by selecting the final authority separator. Complete
template expressions (`<PASSWORD>`, `${VAR}`, `%VAR%`) and redaction markers are
exempt; plain short/weak passwords are not. Variable-reference facts still
apply independently and cannot be swallowed by an overlapping URI span.
Raw `/`, `?`, `#`, whitespace and quote delimiters end the authority: encode
them inside a password. This rule does not cover non-URI DSNs, fully encoded
URLs or arbitrary nested serialization. Accounts and hosts remain visible.
Syntax reference: [RFC 3986 §3.2.1](https://www.rfc-editor.org/rfc/rfc3986.html#section-3.2.1).

The HTTP Basic rule accepts standard Base64 for a UTF-8 user/password pair
with a nonempty, non-placeholder password. The header and its spacing are
preserved. The encoded field and decoded values stay out of diagnostics and
audits. [RFC 7617 §2](https://datatracker.ietf.org/doc/html/rfc7617#section-2)

Two design rules that keep T1 deterministic:

1. **Structural validation** where the format allows it. A JWT is only a JWT
   if segment 1 base64-decodes to JSON with the declared ASCII string `alg`; otherwise it is a version
   string (`1.2.3`) or a hostname (`api.example.com`), both of which occur
   constantly in this repository's own text.
2. **No generic keyword patterns.** `password=` / `secret=` are *context*
   (T3's job). In T1 they would destroy the "deterministic ⇒ auto-sanitize"
   property the whole design depends on.

## Span rules (`path/*`)

| Rule id | Shape | Default |
|---|---|---|
| `path/workspace-relative` | inside the workspace | ALLOW (the root itself: SANITIZE) |
| `path/system` | `/usr`, `/etc`, `/opt`, `/var/...`, `/dev/null`, `C:\Windows`, `/Users/Shared` | ALLOW |
| `path/host-absolute` | under a host prefix, a CI root, or a workspace ancestor | SANITIZE |
| `path/generic-absolute` | an absolute path with no host correlation | ASK |
| `path/device` | UNC (`\\host\share`), device (`\\?\`, `\\.\pipe\`) | SANITIZE |

**The workspace-relative exemption is the core rule.** A path is only a host
identifier if it is outside the workspace. The boundary is the one
delete-guard already computes (`classifier.discover_workspace`).

**Host identity is derived, never guessed.** The deny-set is built at runtime
from `HOME`/`USERPROFILE`/`TEMP`, `getpass.getuser()`, `USER`/`LOGNAME`/
`USERNAME`, workspace ancestors (which are by definition not to be echoed
raw), and `AGENT_GUARD_HOSTNAMES`/`AGENT_GUARD_HOME_MARKERS`. The
filesystem root is deliberately excluded - `/` is an ancestor of everything
and therefore identifies nothing.

**The component floor (design 3.2).** A POSIX match needs ≥ 2 components;
`/` alone and `/project` are conventions, not hosts. This is what keeps this
repository's own prose quiet.

## Placeholder allowlist (design 5.1)

Deterministic, in-repo, no config: exact static words such as
`YOUR_API_KEY_HERE`, `EXAMPLE_SECRET`, `dummy-value`, `changeme`, `test`,
`fake`, `placeholder` and `TODO`; whole `<REDACTED>`/`[REDACTED]` markers,
identifier templates (`<TOKEN>`, `${NAME}`), and whole trivial-alphabet bodies.
Known public vendor prefixes can be removed before checking the entire body,
so explicit vendor examples (`sk-test`, a vendor prefix followed only by `x`)
remain quiet. The two fixed AWS documentation example IDs are exact entries.
An arbitrary random credential containing `xxx`, `dummy` or `redact`, or
ending in `none`/`example`, is not a placeholder. A marker word inside a
private-key block cannot exempt the entire block. Independent secret-source
facts still apply to variable templates.

## Configuration (environment)

RC2 and RC3 retain the provenance/count diagnostics introduced in RC1 for the existing
exemption parser. Matching and file priority remain unchanged; the published
0.2.4 package does not include these diagnostic fields and warnings.

| Variable | Meaning |
|---|---|
| `AGENT_GUARD_EXFIL_CHANNEL` | default egress channel for both text CLIs |
| `AGENT_GUARD_EXFIL_MAX_BYTES` | input/scan cap (default 4 MiB); over-cap input is `BLOCK_OUTPUT_UNSCANNABLE`; sanitizer plan files use the same bound |
| `AGENT_GUARD_HOSTNAMES` / `AGENT_GUARD_HOME_MARKERS` | extra literal host names / home markers |
| `AGENT_GUARD_HOME_PREFIXES` | extra literal prefixes to treat as host-identifying |
| `AGENT_GUARD_SYSTEM_PREFIXES` | override the system-prefix allow set |
| `AGENT_GUARD_WORKSPACE` | workspace boundary (shared with delete-guard) |
| `--path` (`check_span.py`) | the path the payload will be written to; enables the repo-local exemption file for that path |

## Repo-local exemptions (design 5.2)

`.agent-guard/exfil-allow.toml` (or `.agent-guardignore`) is read by the local
guard from the **workspace root only**, not supplied as a per-call option.
This location does not make the file read-only: a process with workspace
write access can change exemptions. The host/operator must control its
contents; this is not a same-UID isolation boundary.

Both filenames use the same small `key = value` grammar. The `.toml`
extension does not promise a full TOML parser, and `.agent-guardignore` does
not accept gitignore-style bare paths or `!` re-inclusion rules.

```ini
[rules]
disable = []                       # rule-id globs; [] means none
[values]
sha256 =                          # exempt a literal WITHOUT tracking it
  sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef
[paths]
ignore =                           # path globs skipped entirely
  docs/*.md
  tests/fixtures/secrets/*
```

### Supported format and precedence

| Section | Recommended key | Top-level aliases retained for compatibility |
|---|---|---|
| `[rules]` | `disable` | `rule`, `rules`, `disable` |
| `[paths]` | `ignore` | `path`, `paths`, `ignore` |
| `[values]` | `sha256` | `sha256`, `hash`, `hashes` |

Keys and section names are case-insensitive. Values are separated by commas
or whitespace; surrounding list brackets and single/double quotes are
stripped. A subsequent line without `=` or a section header continues the
previous key; indentation is recommended but is not required. Empty values
and `[]` add no entries. Everything after the first `#` is a comment, even
inside quotes. Escaped strings, patterns containing spaces or `#`, TOML
multiline arrays, and gitignore negation are not supported. Patterns use
Python `fnmatch`, whose `*` can match a slash; this is not gitignore matching.
Value digests must be `sha256:` followed by 64 lowercase hexadecimal digits.

The first readable UTF-8 file wins: `.agent-guard/exfil-allow.toml`, then
`.agent-guardignore`. They are never merged. A readable empty or malformed
preferred file still takes precedence; it does not activate the fallback.
Missing, unreadable or non-UTF-8 files allow the next candidate to be tried.
When neither can be loaded, no configured exemption applies and scanning
continues. The lower-priority file is not read when the preferred one loads.

### Configuration diagnostics

After a successful scan, `check_span.py --json` adds an `exemption` object:
`source`, `active`, `counts` (`rules`/`paths`/`hashes`), `diagnostics`, and
`diagnostics_omitted`. `source` is one of the two fixed relative filenames,
`null` when none was loaded, or `<provided>` for an explicit library object.
Counts are configured entries, not proof that a pattern matched; existing
`exempted` reports the number of payload spans actually removed.
An input/channel refusal before configuration loading may omit this object.

Diagnostics contain only a static `code`, a fixed relative `source` and an
optional 1-based `line`. They never copy keys, patterns, hashes, raw lines,
workspace addresses or exception text. At most 32 are retained; the omitted
count records the remainder. Human checker warnings and all sanitizer CLI
warnings go to stderr. JSON checker stdout remains one object; sanitizer
stdout remains the payload or, under `--dry-run`, the JSON plan. Library
`sanitize_text` returns the same safe metadata without printing warnings.

| Code | Meaning |
|---|---|
| `EXEMPTION_IGNORED_LINE` | No assignment or prior key; bare gitignore lines have no effect |
| `EXEMPTION_UNKNOWN_KEY` | Unrecognized top-level key; its values have no effect |
| `EXEMPTION_UNKNOWN_SECTION` | Unknown section; recognized legacy keys may still work |
| `EXEMPTION_LEGACY_SECTION_KEY` | Nonstandard key still uses the existing section fallback |
| `EXEMPTION_MALFORMED_SECTION` | Malformed header still uses existing parsing |
| `EXEMPTION_INVALID_HASH` | Entry cannot match the required lowercase digest format |
| `EXEMPTION_UNSUPPORTED_NEGATION` | `!` is literal, not an exclusion/re-inclusion operator |
| `EXEMPTION_READ_FAILED` / `EXEMPTION_ENCODING_INVALID` | Try the next file; raw errors are withheld |
| `EXEMPTION_SHADOWED` | A present fallback file is not loaded because the preferred file was readable |

These diagnostics do not change verdicts, matching or exit codes. Legacy
parsing can retain valid entries alongside ignored input or warnings; a
warning is neither whole-file rejection nor a trust/permission check.

Three properties matter:

1. **Value exemptions are by hash.** A human who needs one specific literal
   exempted provides `sha256:...`; the guard compares hashes. Writing the
   value into a tracked file *is* the bug this feature exists to prevent.
2. **Path exemptions, not rule amnesty.** Scoping an exemption to a path
   keeps the rule fully active everywhere else. Disabling the rule wholesale
   is what would blind the guard.
3. **Unrecognized input does not add exemptions.** Ignored lines and unknown
   top-level keys leave scanning active; any recognized legacy entries still
   follow the behavior documented above. Diagnostics expose this distinction.

This repository ships such a file for its own documentation and fixtures,
exactly as `SECURITY.md` documents "Expected scanner hits on this
repository". The `[paths]` list is a *reviewed* list: it names the files
that discuss the topic, and the noise-budget test still measures the whole
corpus.

## Audit record shape

The export preflight, `safe_read.py` (`0.3.3+`, `tool: "exfil_safe_read"`),
post-`APPLY` `agent-guard-config-edit` (`0.3.3+`, `tool: "exfil_config_edit"`),
and optional Bash adapters also use the shared
metadata projection. [Opt-in Exfil audit](../../../docs/guides/audit-metadata.md#opt-in-exfil-audit)

In `0.3.2+`, enable metadata-only records on `check_span.py`
and `sanitize.py` with `--audit` or `AGENT_GUARD_EXFIL_AUDIT=1`. Each decision
has one summary and up to 64 span records. The checker records an advisory
decision. The sanitizer records whether it produced a permitted result.
Actual transmission and a caller discarding a plan remain unobserved.
[Shared audit contract](../../../docs/guides/audit-metadata.md#opt-in-exfil-audit)

```json
{"event":"exfil-span","rule_id":"secret/openai-key",
 "confidence":"deterministic","channel":"file-write",
 "family":"secret","span":[104,151],"length":47,
 "exempted":false,"plan_id":"…","ts":"…","session":"…"}
```

No `raw`, no prefix, no suffix, **no hash of the secret** (a hash of a
low-entropy secret is offline-crackable). Rule id + offsets + length is
enough to reproduce a false positive and worthless to an attacker.

## Noise budget (design 5.6)

On this repository's own corpus (README, `docs/`, `tests/`, `skills/`) the
default rule set must produce **zero BLOCK** and only path-family matches.
Anything else is a rule bug, not a tuning problem. Verified by
`tests/test_exfil_classifier.py::RepoCorpusNoise`.

## Export preflight

`agent-guard-exfil-export` checks explicitly selected candidates on the
`archive-upload` channel by default. The no-follow descriptor walk requires
POSIX file-descriptor operations. Workspace-relative inputs resolve at the
selected root. Absolute candidates must belong to that workspace. A
`--paths-file` is itself a regular UTF-8 file in the workspace, bounded to
1 MiB. Empty selections and unsupported platforms are refused.

The default budget is 5,000 file candidates, 4 MiB per text file and
64 MiB of aggregate reads, including binary probes. `--max-files` allows
up to 20,000 entries. `--max-file-bytes` and `--max-total-bytes` adjust
the byte limits within these caps. Inspection stops when expansion exceeds
a limit and reports `complete: false` and `truncated: true`. `--max-file-bytes`
applies after a binary probe of up to 8 KiB. Ordinary binary content with a
NUL in the probe is counted as skipped. Known secret-store names are refused
before any probe. The four dotenv templates `.env.example`, `.env.sample`,
`.env.template` and `.env.dist` go through regular content scanning.

Traversal skips `.git` and `.agent-trash` directories discovered under a
target. An explicitly named control directory or a file under it is scanned.
Git-ignored paths are considered. Exempt directories skip contents under
the approved path while traversal still checks symlink and file boundaries.
Internal symlinks are counted and skipped. Escaping, broken and cyclic links
and symlink ancestors of literal targets are refused.

JSON uses `exfil_export_scan/v1` with `workspace: "."`. Findings show safe
relative locators where available, policy codes and span offsets. Token-shaped
or unsafe locators are withheld. The result includes bounded findings, counts,
the audit receipt and the exit code. Exit `2` with decision `SANITIZE` means
the input needs a rewrite before it can be shared. The scanner leaves the
selected files intact and evaluates the candidates seen at scan time.

## Known limitations (V1.y)

- T3 (generic entropy with a context gate) is **not in this release**: it is
  the single largest false-positive source, and the named scenarios do not
  require it (design 6.2 item 3).
- Export preflight covers explicit filesystem paths. Archive containers,
  Git object history, packaging membership and the upload operation remain
  outside the scan.
- No git-history rewriting. Detection is not remediation.
- Channels with no hook remain uncovered, by construction. See
  `channels.md`.
