// Native DSH tools and sessions. Only the model and the UI answers are scripted.
import assert from "node:assert/strict";
import fs from "node:fs/promises";
import { createRequire } from "node:module";
import path from "node:path";
import { pathToFileURL } from "node:url";

const root = process.env.AGENT_GUARD_WORKSPACE;
const version = process.env.GUARD_TEST_VERSION;
const agents = version.startsWith("0.3.") ? "agents" : "agentLoop";
export const name = "guard_test";
export const inject = ["tools", "systemPrompt", "llm", agents, "subagents", "sandboxPolicy"];

function call(id, name, args) {
  return { type: "tool-call", id, name, arguments: JSON.stringify(args) };
}

function bash(id, command) {
  return call(id, "bash", { command, workdir: root, description: "Synthetic CI check" });
}

// Only the marker can run, even if interception fails.
const ask = "false && touch temporary.txt && rm temporary.txt || touch ";

async function checkTools(ctx) {
  const prompt = await ctx.get("systemPrompt").assemble();
  assert.ok(prompt.sections.some(s => s.name === "agent-guard-delete-discipline" ||
    s.text?.includes("Deletion discipline (agent-guard)")));
  const tools = ctx.get("tools");
  async function execute(block, denial, expected) {
    assert.ok(tools.get(block.name), block.name);
    const batch = await tools.execute({ calls: [block], signal: AbortSignal.timeout(30000) });
    const result = batch.results[0].result;
    const text = result.content.map(item => item.text).join("");
    assert.equal(Boolean(result.isError), Boolean(denial), text);
    if (denial) assert.match(text, denial);
    else if (block.name !== "bash") assert.equal(result.value.ok, true, text);
    if (expected) assert.match(text.trim(), expected);
    return result.value;
  }
  await execute(bash("allow", "printf GUARD_BENIGN"), null, /^GUARD_BENIGN$/);
  await execute(bash("glob", "false && rm -rf *.log || touch wildcard.marker"), /BLOCK_WILDCARD/);
  await execute(bash("unrouted", ask + "unrouted.marker"), /no agent to route/i);
  const status = await execute(call("status", "agent_guard_status", { cwd: root }));
  assert.equal(status.adapter.hook_registered, true);
  assert.equal(status.adapter.startup_check, "PASSED");
  assert.equal(status.adapter.host_interception, "UNVERIFIED");
  const file = path.join(root, "valuable.txt");
  const bytes = await fs.readFile(file);
  const moved = await execute(call("move", "agent_guard_safe_delete", {
    cwd: root, paths: ["valuable.txt"],
  }));
  const { txid, moved: items } = moved.report;
  assert.ok(txid);
  assert.equal(items.length, 1);
  assert.equal(items[0].origin, file);
  assert.ok(path.resolve(items[0].trash).startsWith(root + "/.agent-trash/"));
  assert.deepEqual(await fs.readFile(items[0].trash), bytes);
  await assert.rejects(fs.stat(file), { code: "ENOENT" });
  await execute(call("restore", "agent_guard_restore", { cwd: root, txid }));
  assert.deepEqual(await fs.readFile(file), bytes);
}

export async function apply(ctx) {
  const host = createRequire(path.join(process.env.GUARD_TEST_HOST, "package.json"));
  const { LlmAdapter, createUserMessage } = await import(pathToFileURL(host.resolve("@deepseek-ai/dsh-llm")));
  const sessions = new Map();
  ctx.on("agent/created", ({ agent }) => {
    const label = agent.session.header.delegationDepth ? "child" : "root";
    sessions.set(agent.session.id, { agent, label, step: 0 });
  });
  class Scripted extends LlmAdapter {
    async *stream(options) {
      const session = sessions.get(options.sessionId);
      const { label } = session;
      const commands = [
        "touch " + label + "-allow.marker",
        "false && git push --force origin main || touch " + label + "-blocked.marker",
        ask + label + "-rejected.marker",
      ];
      if (label === "root") commands.push(ask + "root-approved.marker");
      const step = session.step++;
      assert.ok(step <= commands.length);
      const block = step < commands.length ? bash(label + "-" + step, commands[step])
        : { type: "text", text: "Done" };
      yield { type: "block-start", index: 0, blockType: block.type };
      yield { type: "block-end", index: 0, block };
      yield { type: "finish", reason: { kind: "stop" } };
    }
  }
  ctx.llm.registerAdapter(["guard-scripted"], new Scripted());
  ctx.on("approval/request", async (req, next) => {
    if (!sessions.has(req.agent.session.id) || !/COMPOUND_CREATE_DELETE/.test(req.reason)) return next();
    return req.agent.session.id === "guard-root" && req.callId === "root-3" ? "allowed-once" : "rejected";
  });

  function inspect(agent, depth) {
    const { session } = agent;
    assert.equal(session.header.delegationDepth ?? 0, depth);
    assert.equal(ctx.get("sandboxPolicy").resolve({ session }).mode, "workspace-write");
    const events = session.snapshotEvents();
    const results = events.filter(e => e.type === "tool/result");
    assert.equal(results.length, depth ? 3 : 4, JSON.stringify(results));
    assert.match(JSON.stringify(results[1]), /BLOCK_FORCE_PUSH/);
    const outcomes = events.filter(e => e.type === "approval/decided").map(e => e.data.outcome);
    assert.deepEqual(outcomes, depth ? ["rejected"] : ["rejected", "allowed-once"]);
  }

  async function run() {
    await checkTools(ctx);
    const options = { provider: "guard-scripted", model: "no-network", maxTokens: 1024 };
    const parent = agents === "agents"
      ? (await ctx.agents.create({ sessionId: "guard-root", agentOptions: options, meta: { cwd: root } })).agent
      : await ctx.agentLoop.create("guard-root", options, { cwd: root });
    parent.ctx.tools.restrict({ allow: ["bash"] });
    const prompt = [{ type: "text", text: "Run the synthetic CI check." }];
    parent.followup(createUserMessage({ content: prompt, source: { kind: "user" } }));
    await parent.whenIdle();
    inspect(parent, 0);
    const child = await ctx.subagents.startActivation({
      provider: "spawn", label: "child", delivery: "caller", signal: AbortSignal.timeout(45000),
      parent, maxDepth: 1, prompt, agentOptions: options,
    });
    try {
      assert.equal((await child.result).stopReason, "completed");
      inspect(sessions.get(child.childId).agent, 1);
    } finally {
      await child.dispose();
    }
    await fs.writeFile(path.join(process.env.DSH_HOME, "passed"), version, { flag: "wx" });
  }
  ctx.get("appReady").onReady(() => {
    void run().then(() => ctx.get("appExit")(0), error => {
      console.error(error);
      ctx.get("appExit")(2);
    });
  });
}
