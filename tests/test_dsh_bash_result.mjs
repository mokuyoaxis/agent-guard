import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createHash } from "node:crypto";
import { scan, limit } from "../adapters/dsh/lib/bash_worker.mjs";
import { bindBash } from "../adapters/dsh/lib/bash_result_guard.mjs";

const workspace = process.cwd();
const marker = x => "ghp_" + createHash("sha256").update(x).digest("hex").slice(0, 36);
const input = { workspace, stdout: marker("out"), stderr: marker("err") };
const mask = "ghp_<REDACTED>";
assert.deepEqual(await scan(input), {
  kind: "replace", count: 2, changes: { stdout: mask, stderr: mask },
});
assert.equal((await scan({ ...input, stdout: "x".repeat(limit) })).code, "SIZE");
assert.equal((await scan(input, { signal: AbortSignal.abort() })).code, "CANCELLED");
for (const [code, body] of [
  ["PROTOCOL", 'process.stdout.write("[null,null]{}")'],
  ["PROTOCOL", 'process.stdout.write(\'[[1,"masked"],[0,"bad"]]\')'],
  ["SIZE", "process.stdout.write('x'.repeat(2097153))"],
  ["EXIT", "process.stderr.write('diagnostic');process.exitCode=1"],
  ["TIMEOUT", "setTimeout(()=>{},30000)"],
]) {
  const result = await scan(input, {
    timeout: code === "TIMEOUT" ? 100 : 10000,
    start(command, args, options) {
      assert.equal(command, "python3");
      assert.equal(args[0], "-IB");
      assert.equal(options.stdio[2], "ignore");
      assert.deepEqual(Object.keys(options.env).sort(), ["LANG", "PATH"]);
      return spawn(process.execPath, ["-e", "process.stdin.resume();" + body], options);
    },
  });
  assert.deepEqual(result, { kind: "block", code });
}

// Exercise both sides of the host pipeline without installing DSH.
const pre = "tools/pre-execute";
const post = "tools/post-execute";
const spill = { config: { maxInlineTokens: 12500 } };
let downstreamGate = { kind: "allow" }, downstreamCalls = 0;
const hooks = {
  [pre]: [{ callback: async () => { downstreamCalls++; return downstreamGate; } }],
  [post]: [{ ctx: { fiber: spill } }],
};
let definition, runs = 0;
const tools = {
  get() { return definition; },
  register(tool) { definition = tool; },
};
const ctx = {
  events: { _hooks: hooks },
  get: () => tools,
  on(name, callback, options) {
    hooks[name][options?.prepend ? "unshift" : "push"]({ callback });
  },
};
const render = (_, value) => [value.stdout.text, value.stderr.text];
const stream = text => ({ text, truncated: false });
const native = {
  kind: "foreground", cwd: workspace, exitCode: 1, signal: null,
  timedOut: false, aborted: false, timeoutMs: 1000,
  sandbox: { mode: "workspace-write", denied: false, enforcement: "partial" },
  stdout: stream(input.stdout), stderr: stream(input.stderr),
};
let current;
const source = {
  output: { render, schema: {} },
  async execute(args) {
    runs++;
    assert.equal(args.workdir, workspace);
    if (!current) throw new Error(input.stdout);
    return current;
  },
};
const check = await bindBash(ctx, source, content => content.join("").length);
const args = Object.freeze({ workdir: "." });
const event = {
  name: "bash", callId: "call", rootCallId: "call", definition, arguments: args,
  signal: new AbortController().signal,
};
const accept = () => ({ kind: "accept" });
const allow = () => Promise.resolve({ kind: "allow" });
const runPre = ev => hooks[pre].reduceRight((next, h) => () => h.callback(ev, next), allow)();
const finish = result => hooks[post].at(-1).callback(event, result, accept);
for (const invalid of [{ workdir: ".." }, { run_in_background: true }, { sandbox_permissions: "other" }]) {
  assert.equal((await runPre({ ...event, arguments: invalid })).kind, "deny");
}
assert.equal(downstreamCalls, 0);
for (const [gate, expectedText] of [
  [{ kind: "deny", reason: "[agent-guard] BLOCKED [TEST] use agent_guard_safe_delete" },
    "[agent-guard] BLOCKED [TEST] use agent_guard_safe_delete"],
  [{ kind: "ask", reason: "[agent-guard] ASK_DELETE: confirm" },
    "[agent-guard] ASK_DELETE: confirm (approval unavailable in headless mode)"],
  [{ kind: "deny", reason: "untrusted internal error " + input.stdout },
    "Bash refused before execution."],
]) {
  downstreamGate = gate;
  const gateDecision = await runPre(event);
  assert.equal(gateDecision.kind, gate.kind);
  const postDecision = await finish({ isError: true, content: [gate.reason] });
  assert.equal(postDecision.kind, "block");
  assert.equal(postDecision.feedback[0].text, expectedText);
}
assert.equal(downstreamCalls, 3);
downstreamGate = { kind: "allow" };
for (const [patch, expected] of [
  [{}, mask], [{ stdout: stream("diagnostic"), stderr: stream("") }, "diagnostic"],
  [{ stderr: { ...native.stderr, spillPath: "hidden" } }, "reason=INCOMPLETE"],
  [{ stdout: stream("x".repeat(12501)) }, "reason=INPUT"],
  [{ stdout: stream("\ud800") }, "reason=SCAN"],
]) {
  current = { ...native, ...patch };
  const value = await definition.execute(args, event);
  assert.equal(value.exitCode, 1);
  assert.ok(value.stdout.text.includes(expected));
  assert.equal(value.stderr.text, expected === mask ? mask : "");
  const result = { value, content: render(args, value), meta: { cwd: workspace } };
  assert.equal((await finish(result)).kind, "accept");
  assert.equal((await finish(result)).kind, "block");
}
for (current of [null, { ...native, signal: "SIGTERM" }, { ...native, timedOut: true }]) {
  await assert.rejects(definition.execute(args, event), /Execution unconfirmed/);
  const decision = await finish({ isError: true, content: [input.stdout] });
  assert.match(decision.feedback[0].text, /Execution unconfirmed/);
  assert.ok(!JSON.stringify(decision).includes(input.stdout));
}
assert.equal(runs, 8);
hooks[post].push({ callback: accept });
assert.throws(check, /BINDING_REFUSED/);
await assert.rejects(definition.execute(args, event), /BINDING_REFUSED/);
assert.equal(runs, 8);
console.log("DSH controlled Bash result checks passed");
