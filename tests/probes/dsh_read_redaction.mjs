// Installed native read + actual AgentLoop + JSONL persistence; synthetic
// deterministic stream only, zero external model, network or shell calls.
import assert from "node:assert/strict";
import fs from "node:fs/promises";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { createHash, randomBytes } from "node:crypto";
import { fileURLToPath, pathToFileURL } from "node:url";
import * as adapter from "../../adapters/dsh/lib/index.js";
import { MAX_INPUT_BYTES, verifyReadRuntime, pinReadBinding } from "../../adapters/dsh/lib/read_result_guard.js";

const root = process.argv[2];
const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..");
let stage = "arguments", context, evidence;
const saved = { log: console.log, warn: console.warn, error: console.error };
// Host failures can contain tool values. Emit stage + counts only.
console.log = console.warn = console.error = () => {};
try {
  if (!root || ![3, 4].includes(process.argv.length)) throw new Error();
  const sandboxed = process.argv[3] === "sandbox";
  const largeWindow = process.argv[3] === "large-window";
  if (process.argv.length === 4 && !sandboxed && !largeWindow) throw new Error();
  const selected = await fs.realpath(root);
  const url = (name) => pathToFileURL(path.join(selected, "node_modules", "@deepseek-ai", name, "lib/index.js")).href;
  const host = JSON.parse(await fs.readFile(path.join(selected, "package.json"), "utf8"));
  const dependencyVersion = { "0.1.5-rc.1": "0.1.5-rc.2", "0.2.0-rc.2": "0.2.0-rc.2" }[host.version];
  assert.ok(dependencyVersion);
  const fsDigest = createHash("sha256").update(await fs.readFile(new URL(url("dsh-tool-fs")))).digest("hex");
  const historical = fsDigest === "57cbfdf103d663e169cc4df3c089c4a8a260f5a05f2f99c9a97f177f7e059639";
  if (largeWindow) assert.equal(host.version, "0.1.5-rc.1");
  if (sandboxed) assert.equal(host.version, "0.2.0-rc.2");
  stage = "fixtures";
  const parent = path.join(process.env.XDG_STATE_HOME || path.join(process.env.HOME, ".local", "state"), "agent-guard-lab");
  await fs.mkdir(parent, { recursive: true, mode: 0o700 });
  evidence = await fs.mkdtemp(path.join(parent, "dsh-read-redaction-20261003-"));
  const workspace = path.join(evidence, "fixture");
  const fixture = spawnSync("python3", ["-I", path.join(repoRoot, "adapters/dsh/harness/read_fixture.py"), "--directory", workspace], { encoding: "utf8", timeout: 15000 });
  assert.equal(fixture.status, 0);
  const control = JSON.parse(await fs.readFile(path.join(evidence, "fixture.control.json"), "utf8"));
  // URI passwords have no vendor prefix: this exercises the new shared
  // Core rule through native read, projection and durable persistence.
  const uriPasswords = [randomBytes(18).toString("hex"),
    randomBytes(18).toString("hex") + "%40%2Fword",
    randomBytes(18).toString("hex") + "@part:tail"];
  const uriLines = [
    "POSTGRES_URI=postgresql" + "://account:" + uriPasswords[0] + "@db.example.invalid:5432/app",
    "JSON_URI=" + JSON.stringify({ uri: "mongodb+srv" + "://account:" + uriPasswords[1] + "@db.example.invalid/app" }).replaceAll("/", "\\/"),
    "REDIS_URI=redis" + "://:" + uriPasswords[2] + "@[::1]:6379/0",
    "SHORT_URI=redis" + "://:a@db.example.invalid/0",
  ];
  control.fixture = "dsh-read-redaction-uri-v1";
  control.protected_values.push(...uriPasswords);
  await fs.appendFile(path.join(workspace, "redaction.ini"), uriLines.join("\n") + "\n");
  // Incidental placeholder substrings and Unicode adjacency must not hide
  // a complete token. Long installation tokens share the Core rule.
  const markerBody = randomBytes(5).toString("hex") + "xxx" + randomBytes(12).toString("hex").slice(0, 23);
  const jwtHeader = Buffer.from(JSON.stringify({ alg: "RS256", typ: "JWT" })).toString("base64url");
  const jwtPayload = Buffer.from(JSON.stringify({ aud: "synthetic", installation: 42 })).toString("base64url");
  const jwtSignature = randomBytes(300).toString("base64url");
  const installationToken = "ghs_" + "123456_" + jwtHeader + "." + jwtPayload + "." + jwtSignature;
  const pypiBody = randomBytes(66).toString("base64url") + "xxx" + randomBytes(300).toString("base64url");
  const pypiToken = "pypi-" + pypiBody;
  control.fixture = "dsh-read-redaction-pypi-v1";
  control.protected_values.push(markerBody, installationToken, jwtSignature, pypiToken, pypiBody);
  await fs.appendFile(path.join(workspace, "redaction.ini"),
    "令牌" + "ghp_" + markerBody + "请保密\nINSTALLATION=" + installationToken
    + "\nPYPI_TOKEN=" + pypiToken + "\n");
  const invalidHeader = Buffer.from(JSON.stringify({ alg: null })).toString("base64url");
  const invalidSignature = randomBytes(36).toString("base64url");
  const resourceId = "AIDA" + "J7XQZ2M4PLRN8TWV";
  await fs.appendFile(path.join(workspace, "benign.ini"),
    "echo ${MONKEY} ${API_KEYBOARD} ${TOKEN_COUNT}\n"
    + "throw new TypeError(`${name}: missing argument ${key}`)\nUSER_ID=" + resourceId
    + "\nINVALID_JWS=" + invalidHeader + "." + jwtPayload + "." + invalidSignature + "\n");
  await fs.writeFile(path.join(evidence, "fixture.control.json"), JSON.stringify(control) + "\n", { mode: 0o600 });
  const protectedValues = control.protected_values;
  const hasProtected = (value) => protectedValues.some((secret) => JSON.stringify(value).includes(secret));
  const hasAllProtected = (value) => protectedValues.every((secret) => JSON.stringify(value).includes(secret));
  const [{ Context, Service }, { SystemPrompt }, { ToolRuntime }, { LocalFileSystem }, fsTools] = await Promise.all([
    import(url("cordis")), import(url("dsh-system-prompt")), import(url("dsh-tools")), import(url("dsh-fs-local")), import(url("dsh-tool-fs")),
  ]);
  stage = "native-services";
  context = new Context();
  await context.plugin(SystemPrompt, { includeRuntimeContext: false });
  await context.plugin(ToolRuntime, { mode: "native" });
  if (sandboxed) {
    const [{ SandboxedFileSystem }, { SandboxPolicyService }, { SessionProjectionRegistry }] = await Promise.all([
      import(url("dsh-fs-sandbox")), import(url("dsh-sandbox-policy")), import(url("dsh-session-projection")),
    ]);
    await context.plugin(SessionProjectionRegistry);
    await context.plugin(SandboxPolicyService, { mode: "workspace-write", workspaceRoot: workspace });
    await context.plugin(SandboxedFileSystem, { cwd: workspace });
  } else await context.plugin(LocalFileSystem, { cwd: workspace });
  await context.plugin(fsTools, largeWindow ? { readLimit: 20000, readMaxBytes: 2 * 1024 * 1024 } : {});
  const tools = context.get("tools");
  const signal = new AbortController().signal;
  const execute = (filename, extra = {}) => tools.execute({ name: "read", callId: "read-" + filename, arguments: { file_path: filename, ...extra }, signal });
  stage = "baseline";
  const baseline = await execute("redaction.ini");
  assert.equal(baseline.isError, false);
  assert.ok(hasAllProtected(baseline.content));
  assert.ok(hasAllProtected(baseline.meta));
  assert.ok(JSON.stringify(baseline.content).includes(uriLines[3]));
  const benignBefore = await execute("benign.ini");
  // Measure the native window before installing the guard, using only synthetic text.
  await fs.writeFile(path.join(workspace, "overflow.ini"), ("PORT=8080 " + "a".repeat(80) + "\n").repeat(20000), { mode: 0o600 });
  const { value: window } = await execute("overflow.ini");
  assert.equal(window.totalLines, 20000);
  const workerLimit = largeWindow || historical;
  if (workerLimit) {
    assert.ok(Buffer.byteLength(JSON.stringify({ workspace, value: window })) > MAX_INPUT_BYTES);
  } else {
    // The npm defaults retain 562 lines of 90 bytes plus separators within 50 KiB.
    assert.equal(window.lines.length, 562);
  }
  let shellCalls = 0;
  class NoShell extends Service {
    constructor(ctx) { super(ctx, "shell"); }
    resolve() { shellCalls += 1; throw new Error("shell prohibited"); }
    run() { shellCalls += 1; throw new Error("shell prohibited"); }
  }
  await context.plugin(NoShell);
  const earlyPeer = context.on("tools/post-execute", async (exec, _result, next) => {
    const decision = await next();
    if (exec.name !== "read") return decision;
    return { kind: "accept", content: [{ type: "text", text: protectedValues[0] }] };
  });
  stage = "adapter-enabled";
  const guardPlugin = context.plugin(adapter, {
    repoRoot, defaultCwd: workspace, promptSection: false,
    readResultGuard: true, readGuardDshRoot: selected,
  });
  stage = "plugin-loading";
  await guardPlugin;
  stage = "plugin-active";
  assert.equal(guardPlugin.state, 2);
  stage = "early-peer-block";
  const earlyFailure = await execute("redaction.ini");
  assert.equal(earlyFailure.isError, true);
  assert.ok(!hasProtected(earlyFailure));
  earlyPeer();
  stage = "sanitized-result";
  const guarded = await execute("redaction.ini");
  assert.equal(guarded.isError, false);
  assert.ok(!hasProtected(guarded));
  assert.ok(JSON.stringify(guarded.content).includes("<REDACTED>"));
  assert.ok(JSON.stringify(guarded.meta).includes("<REDACTED>"));
  assert.ok(JSON.stringify(guarded).includes(control.ordinary_marker));
  const preservedUris = [
    "POSTGRES_URI=postgresql" + "://account:<REDACTED>@db.example.invalid:5432/app",
    "JSON_URI=" + JSON.stringify({ uri: "mongodb+srv" + "://account:<REDACTED>@db.example.invalid/app" }).replaceAll("/", "\\/"),
    "REDIS_URI=redis" + "://:<REDACTED>@[::1]:6379/0",
    "SHORT_URI=redis" + "://:<REDACTED>@db.example.invalid/0",
  ];
  for (const expected of preservedUris) {
    assert.ok(guarded.value.lines.some((line) => line.text === expected));
  }
  for (const expected of ["INSTALLATION=ghs_<REDACTED>", "PYPI_TOKEN=pypi-<REDACTED>",
    "令牌ghp_<REDACTED>请保密"]) {
    assert.ok(guarded.value.lines.some((line) => line.text === expected));
  }
  assert.deepEqual(guarded.value.lines.map((line) => line.number), baseline.value.lines.map((line) => line.number));
  assert.deepEqual((await execute("benign.ini")), benignBefore);
  stage = "native-failures";
  const failures = [earlyFailure];
  await fs.writeFile(path.join(workspace, "source-reference.ini"),
    "mysql" + "://account:" + uriPasswords[0] + "${REVIEW_" + "SECRET_TOKEN}@db.example.invalid/app\n",
    { mode: 0o600 });
  const sourceFailure = await execute("source-reference.ini");
  assert.match(sourceFailure.content[0].text, /READ_RESULT_POLICY/);
  failures.push(sourceFailure);
  await fs.writeFile(path.join(workspace, "exact-reference.ini"),
    "echo ${MONKEY} ${TOKEN_COUNT} ${" + "TOKEN}\n", { mode: 0o600 });
  const exactReference = await execute("exact-reference.ini");
  assert.match(exactReference.content[0].text, /READ_RESULT_POLICY/);
  failures.push(exactReference);
  failures.push(await execute("redaction.ini", { limit: 2 }));
  failures.push(await execute("redaction.ini", { offset: 2 }));
  failures.push(await execute("absent.ini"));
  stage = "native-failure-overflow";
  const overflow = await execute("overflow.ini");
  const overflowCode = workerLimit ? "READ_RESULT_SIZE" : "READ_RESULT_INCOMPLETE";
  assert.equal(overflow.content[0].text, `[agent-guard] ${overflowCode}: text read withheld.`);
  failures.push(overflow);
  await fs.writeFile(path.join(workspace, "long-line.ini"), "a".repeat(15000), { mode: 0o600 });
  stage = "native-failure-long-line";
  const longLine = await execute("long-line.ini");
  assert.match(longLine.content[0].text, /READ_RESULT_INCOMPLETE/);
  failures.push(longLine);
  const originalCap = process.env.AGENT_GUARD_EXFIL_MAX_BYTES;
  stage = "native-failure-worker-limit";
  try {
    process.env.AGENT_GUARD_EXFIL_MAX_BYTES = "1";
    failures.push(await execute("redaction.ini"));
  } finally {
    if (originalCap === undefined) delete process.env.AGENT_GUARD_EXFIL_MAX_BYTES;
    else process.env.AGENT_GUARD_EXFIL_MAX_BYTES = originalCap;
  }
  // Unknown peer text and contexts must not preserve unscanned metadata.
  stage = "native-failure-peers";
  const peer = context.on("tools/post-execute", async (exec, _result, next) => {
    const decision = await next();
    if (exec.name !== "read") return decision;
    return { kind: "accept", content: [{ type: "text", text: protectedValues[0] }] };
  });
  failures.push(await execute("redaction.ini"));
  peer();
  const deferred = context.on("tools/post-execute", async (exec, _result, next) => {
    const decision = await next();
    if (exec.name !== "read") return decision;
    return { ...decision, additionalContexts: [{ content: [{ type: "text", text: protectedValues[0] }] }] };
  });
  failures.push(await execute("redaction.ini"));
  deferred();
  const throwing = context.on("tools/post-execute", async (exec, _result, next) => {
    if (exec.name === "read") throw new Error(protectedValues[0]);
    return next();
  });
  failures.push(await execute("redaction.ini"));
  throwing();
  for (const failed of failures) {
    stage = "native-failure-clean-result";
    assert.equal(failed.isError, true);
    assert.equal(failed.meta, undefined);
    assert.equal(failed.value, undefined);
    assert.ok(!hasProtected(failed));
    assert.match(failed.content[0].text, /READ_RESULT_/);
  }
  stage = "finalizer-and-version-refusal";
  const read = tools.get("read");
  // Temporarily inspect a copied definition; leave the live native tool intact.
  assert.throws(() => pinReadBinding({ get: () => ({ ...read, finalizeContent: () => [] }) }), /READ_GUARD_STARTUP_REFUSED/);
  const drift = path.join(evidence, "unsupported-runtime");
  await fs.mkdir(drift, { mode: 0o700 });
  await fs.writeFile(path.join(drift, "package.json"), JSON.stringify({ name: "@deepseek-ai/dsh", version: "0.1.5-rc.2" }), { mode: 0o600 });
  await assert.rejects(verifyReadRuntime(drift, context), /READ_GUARD_STARTUP_REFUSED/);
  // Dependency drift is independent of the CLI version.
  await fs.writeFile(path.join(drift, "package.json"), JSON.stringify({ name: "@deepseek-ai/dsh", version: host.version }), { mode: 0o600 });
  const driftTools = path.join(drift, "node_modules/@deepseek-ai/dsh-tools");
  await fs.mkdir(path.join(driftTools, "lib"), { recursive: true, mode: 0o700 });
  await fs.writeFile(path.join(driftTools, "package.json"), JSON.stringify({ name: "@deepseek-ai/dsh-tools", version: "0.1.5-rc.3" }), { mode: 0o600 });
  await assert.rejects(verifyReadRuntime(drift, context), /READ_GUARD_STARTUP_REFUSED/);
  await fs.writeFile(path.join(driftTools, "package.json"), JSON.stringify({ name: "@deepseek-ai/dsh-tools", version: dependencyVersion }), { mode: 0o600 });
  await fs.writeFile(path.join(driftTools, "lib/index.js"), "// synthetic artifact drift\n", { mode: 0o600 });
  await assert.rejects(verifyReadRuntime(drift, context), /READ_GUARD_STARTUP_REFUSED/);
  const refusedPlugin = context.plugin(adapter, {
    repoRoot, defaultCwd: workspace, promptSection: false,
    readResultGuard: true, readGuardDshRoot: drift,
  });
  await assert.rejects(Promise.resolve(refusedPlugin), /READ_GUARD_STARTUP_REFUSED/);
  await refusedPlugin.dispose();
  stage = "agent-loop-services";
  const [sessions, projections, agents, persistence, loop, llm] = await Promise.all([
    import(url("dsh-session")), import(url("dsh-session-projection")), import(url("dsh-agent")),
    import(url("dsh-session-persistence-jsonl")), import(url("dsh-agent-loop")), import(url("dsh-llm")),
  ]);
  let syntheticStreams = 0, projectedSecret = false, nextRequestObserved = false;
  class SyntheticLlm extends Service {
    constructor(ctx) { super(ctx, "llm"); }
    async prepareCall(config) {
      return { config, stream: (request) => this.stream(request), systemPromptUpdate: "in-history" };
    }
    async *stream(request) {
      syntheticStreams += 1;
      projectedSecret ||= hasProtected(request.messages);
      if (syntheticStreams === 2) {
        const projected = JSON.stringify(request.messages);
        nextRequestObserved = projected.includes("ghp_<REDACTED>") &&
          projected.includes(control.ordinary_marker) && projected.includes("FEATURE_ENABLED=true");
      }
      const block = syntheticStreams === 1
        ? { type: "tool-call", id: "native-read", name: "read", arguments: JSON.stringify({ file_path: "redaction.ini" }) }
        : { type: "text", text: "Synthetic read validation completed." };
      yield { type: "block-start", index: 0, blockType: block.type };
      yield { type: "block-end", index: 0, block };
      yield { type: "finish", reason: { kind: "stop" } };
    }
  }
  await context.plugin(sessions.SessionStore);
  if (!context.get("sessionProjections")) await context.plugin(projections.SessionProjectionRegistry);
  await context.plugin(agents.AgentRegistry);
  await context.plugin(persistence.default, { root: path.join(evidence, "sessions"), compression: "none" });
  await context.plugin(SyntheticLlm);
  await context.plugin(loop.AgentLoop, { agents: [] });
  stage = "actual-agent-loop";
  const agent = await context.get("agentLoop").create("read-guard-native", { provider: "synthetic", model: "zero-network" }, { cwd: workspace });
  let shadowBodyCalled = false;
  const shadow = agent.ctx.tools.register({ ...read, execute: async () => {
    shadowBodyCalled = true;
    return baseline.value;
  } });
  const shadowResult = await tools.execute({ name: "read", callId: "scope-shadow", arguments: { file_path: "redaction.ini" }, signal, agent });
  assert.equal(shadowResult.isError, true);
  assert.equal(shadowBodyCalled, false);
  assert.ok(!hasProtected(shadowResult));
  shadow();
  agent.followup(llm.createUserMessage({ content: [{ type: "text", text: "Read redaction.ini for local configuration validation." }], source: { kind: "user" } }));
  await agent.whenIdle();
  assert.equal(syntheticStreams, 2);
  assert.equal(projectedSecret, false);
  assert.equal(nextRequestObserved, true);
  stage = "durable-session";
  const backend = context.get("sessionPersistence");
  await backend.flush();
  const listing = await backend.list();
  assert.equal(listing.length, 1);
  const paths = [];
  async function collect(dir) {
    for (const entry of await fs.readdir(dir, { withFileTypes: true })) {
      const filename = path.join(dir, entry.name);
      if (entry.isDirectory()) await collect(filename);
      else paths.push(filename);
    }
  }
  await collect(path.join(evidence, "sessions"));
  const sessionPath = paths.find((filename) => filename.endsWith(".jsonl"));
  assert.ok(sessionPath);
  const rawLog = await fs.readFile(sessionPath, "utf8");
  assert.ok(!hasProtected(rawLog));
  const rows = rawLog.trim().split("\n").map((row) => JSON.parse(row));
  const toolRows = rows.filter((row) => row.type === "tool/result");
  assert.equal(toolRows.length, 1);
  assert.ok(!hasProtected(toolRows[0].data.meta));
  assert.ok(JSON.stringify(toolRows[0].data.meta).includes("<REDACTED>"));
  assert.ok(JSON.stringify(toolRows[0].data.message).includes("<REDACTED>"));
  assert.equal(shellCalls, 0);
  stage = "plugin-disposal";
  await guardPlugin.dispose();
  const afterDisposal = await execute("redaction.ini");
  assert.ok(hasProtected(afterDisposal.content));
  assert.ok(hasProtected(afterDisposal.meta));
  const report = {
    schema: 1, fixture: control.fixture, harness_version: host.version, tool_runtime_version: dependencyVersion,
    fs_entry_sha256: fsDigest, native_lines: window.lines.length, overflow_code: overflowCode,
    filesystem_provider: sandboxed ? "sandbox" : "local",
    node_version: process.version, model_calls: 0, network_calls: 0, shell_calls: shellCalls,
    synthetic_streams: syntheticStreams, baseline_content_exposed: true, baseline_meta_exposed: true,
    guarded_content_redacted: true, guarded_meta_redacted: true, ordinary_marker_preserved: true,
    uri_password_cases: preservedUris.length, uri_account_and_host_preserved: true,
    placeholder_substring_redacted: true, unicode_adjacency_redacted: true,
    full_installation_token_redacted: true, benign_variable_names_preserved: true,
    exact_secret_name_refused: true,
    pypi_complete_token_redacted: true, iam_resource_identifier_preserved: true,
    invalid_jws_header_preserved: true,
    encoded_and_literal_delimiters_redacted: true, source_reference_overlap_blocked: true,
    benign_unchanged: true, line_numbers_preserved: true, failures_blocked: failures.length,
    finalizer_refused: true, version_drift_refused: true, next_request_redacted: true,
    dependency_drift_refused: true, artifact_drift_refused: true, scoped_shadow_denied: true,
    plugin_load_verified: true, plugin_disposal_verified: true,
    plugin_startup_refusal_verified: true,
    next_request_observed: true,
    durable_content_redacted: true, durable_meta_redacted: true, full_durable_log_redacted: true,
    evidence_directory: evidence,
  };
  await fs.writeFile(path.join(evidence, "report.json"), JSON.stringify(report, null, 2) + "\n", { mode: 0o600 });
  process.stdout.write(JSON.stringify(report) + "\n");
} catch {
  process.stderr.write("DSH read-redaction probe failed at " + stage + "; raw diagnostics suppressed" + (evidence ? "; evidence retained at " + evidence : "") + "\n");
  process.exitCode = 1;
} finally {
  if (context) { try { await context.fiber.dispose(); } catch { process.exitCode = 1; } }
  Object.assign(console, saved);
}
