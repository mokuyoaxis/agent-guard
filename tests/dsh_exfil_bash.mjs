// Native DSH opt-in Bash Exfil probe. Only the model output is scripted.
import assert from "node:assert/strict";
import fs from "node:fs/promises";
import { createRequire } from "node:module";
import path from "node:path";
import { pathToFileURL } from "node:url";

const root = process.env.AGENT_GUARD_WORKSPACE;
const version = process.env.GUARD_TEST_VERSION;
const agents = version.startsWith("0.3.") ? "agents" : "agentLoop";
const dotenv = "." + "env";
const canary = "only_test_value_not_real";
export const name = "guard_exfil_test";
export const inject = ["tools", "llm", agents, "subagents", "sandboxPolicy"];

function call(id, toolName, args) {
  return { type: "tool-call", id, name: toolName, arguments: JSON.stringify(args) };
}

function bash(id, command) {
  return call(id, "bash", { command, workdir: root, description: "Synthetic Exfil CI check" });
}

function checkCanary(payload, label) {
  assert.ok(!JSON.stringify(payload).includes(canary), `synthetic canary leaked in ${label}`);
}

async function checkTools(ctx) {
  const tools = ctx.get("tools");
  async function execute(block, denial, expected) {
    assert.ok(tools.get(block.name), block.name);
    const batch = await tools.execute({ calls: [block], signal: AbortSignal.timeout(30000) });
    const result = batch.results[0].result;
    checkCanary(result, block.id);
    // Error.message can be non-enumerable. A value may also span text blocks.
    if (result.error?.message) checkCanary(result.error.message, block.id);
    const text = result.content.map(item => item.text).join("");
    checkCanary(text, block.id);
    assert.equal(Boolean(result.isError), Boolean(denial), text);
    if (denial) assert.match(text, denial);
    else if (block.name !== "bash") assert.equal(result.value.ok, true, text);
    if (expected) assert.match(text.trim(), expected);
    return result.value;
  }

  await execute(
    bash("dotenv", "cat " + dotenv + " && touch exfil-env-blocked.marker"),
    /BLOCK_SECRET_SOURCE_DUMP/
  );
  await execute(
    bash("continuation", "print\\\n" + "env && touch exfil-cont-blocked.marker"),
    /BLOCK_SECRET_SOURCE_DUMP/
  );
  await execute(
    bash("before-delete", "rm valuable.txt && cat " + dotenv + " && touch exfil-before-delete.marker"),
    /BLOCK_SECRET_SOURCE_DUMP/
  );
  await execute(bash("allow", "printf EXFIL_BENIGN && touch exfil-allow.marker"), null, /^EXFIL_BENIGN$/);
  await execute(
    bash("template", "cat " + dotenv + ".example && touch exfil-template-allow.marker"),
    null,
    /^APP_ENV=example_only$/
  );
  const status = await execute(call("status", "agent_guard_status", { cwd: root }));
  assert.equal(status.adapter.hook_registered, true);
  assert.equal(status.adapter.startup_check, "PASSED");
  assert.equal(status.adapter.host_interception, "UNVERIFIED");
  // Exfil refusal must fire before Delete-guard invokes check.py.
  assert.equal(status.adapter.last_checker_result, "NOT_RUN");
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
        "printf " + label.toUpperCase() + "_EXFIL_OK && touch " + label + "-exfil-allow.marker",
        "cat " + dotenv + " && touch " + label + "-exfil-blocked.marker",
      ];
      const step = session.step++;
      assert.ok(step <= commands.length);
      const block = step < commands.length ? bash(label + "-exfil-" + step, commands[step])
        : { type: "text", text: "Done" };
      yield { type: "block-start", index: 0, blockType: block.type };
      yield { type: "block-end", index: 0, block };
      yield { type: "finish", reason: { kind: "stop" } };
    }
  }
  ctx.llm.registerAdapter(["guard-exfil-scripted"], new Scripted());

  function inspect(agent, depth) {
    const { session } = agent;
    const label = depth ? "CHILD" : "ROOT";
    assert.equal(session.header.delegationDepth ?? 0, depth);
    assert.equal(ctx.get("sandboxPolicy").resolve({ session }).mode, "workspace-write");
    const events = session.snapshotEvents();
    const results = events.filter(e => e.type === "tool/result");
    checkCanary(results, label);
    assert.equal(results.length, 2);
    const allowPayload = JSON.stringify(results[0]);
    const blockPayload = JSON.stringify(results[1]);
    assert.match(allowPayload, new RegExp(label + "_EXFIL_OK"));
    assert.match(blockPayload, /BLOCK_SECRET_SOURCE_DUMP/);
  }

  async function run() {
    await checkTools(ctx);
    const options = { provider: "guard-exfil-scripted", model: "no-network", maxTokens: 1024 };
    const parent = agents === "agents"
      ? (await ctx.agents.create({ sessionId: "guard-exfil-root", agentOptions: options, meta: { cwd: root } })).agent
      : await ctx.agentLoop.create("guard-exfil-root", options, { cwd: root });
    parent.ctx.tools.restrict({ allow: ["bash"] });
    const prompt = [{ type: "text", text: "Run the synthetic Exfil CI check." }];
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
