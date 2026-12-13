// Zero-model scripted LLM adapter for DSH Guard-lab Step 2 four-member drills.
// Reads its per-member script from DSH_HOME/.step2-script.json without network access.
import fs from "node:fs/promises";
import { createRequire } from "node:module";
import path from "node:path";
import { pathToFileURL } from "node:url";

export const name = "step2_scripted_llm";
export const inject = ["llm", "tools", "systemPrompt", "sandboxPolicy"];

function latestToolText(messages) {
  const parts = [];
  for (const msg of messages ?? []) {
    if (msg?.role === "tool" && Array.isArray(msg.content)) {
      for (const block of msg.content) {
        if (block?.type === "text" && typeof block.text === "string") {
          parts.push(block.text);
        }
      }
    }
  }
  return parts.join("\n").trim();
}

export async function apply(ctx) {
  const dshHome = process.env.DSH_HOME;
  if (!dshHome) throw new Error("step2_scripted_llm requires DSH_HOME");
  const specPath = path.join(dshHome, ".step2-script.json");
  const spec = JSON.parse(await fs.readFile(specPath, "utf8"));
  const host = createRequire(path.join(spec.hostRoot, "package.json"));
  const { LlmAdapter } = await import(pathToFileURL(host.resolve("@deepseek-ai/dsh-llm")).href);

  const sessions = new Map();
  const stepsBySession = new Map();
  let guardChecked = false;

  ctx.on("agent/created", ({ agent }) => {
    if (agent?.session?.id) {
      sessions.set(agent.session.id, agent.session);
    }
  });

  async function recordGuardCheck(sessionId) {
    if (guardChecked) return;
    guardChecked = true;
    const session = sessionId ? sessions.get(sessionId) : undefined;
    const tools = ctx.get("tools");
    const prompt = await ctx.get("systemPrompt").assemble();
    const policy = ctx.get("sandboxPolicy").resolve(session ? { session } : {});
    const report = {
      member: spec.member,
      expectGuard: Boolean(spec.expectGuard),
      sessionResolved: Boolean(session),
      hasStatusTool: Boolean(tools.get("agent_guard_status")),
      hasSafeDeleteTool: Boolean(tools.get("agent_guard_safe_delete")),
      hasRestoreTool: Boolean(tools.get("agent_guard_restore")),
      hasPromptSection: prompt.sections.some(
        (s) => s.name === "agent-guard-delete-discipline"
          || Boolean(s.text?.includes("Deletion discipline (agent-guard)")),
      ),
      sandboxMode: policy?.mode ?? null,
    };
    await fs.writeFile(
      path.join(dshHome, ".step2-guard-check.json"),
      JSON.stringify(report, null, 2) + "\n",
      "utf8",
    );
  }

  class ScriptedStep2Adapter extends LlmAdapter {
    async *stream(options) {
      await recordGuardCheck(options.sessionId);
      const key = options.sessionId ?? "default";
      const step = stepsBySession.get(key) ?? 0;
      stepsBySession.set(key, step + 1);

      let block;
      if (step < spec.commands.length) {
        const cmd = spec.commands[step];
        block = {
          type: "tool-call",
          id: `step2-call-${step}`,
          name: "bash",
          arguments: JSON.stringify(cmd),
        };
      } else {
        const text = spec.echoToolOutput
          ? `${spec.finalText}\n${latestToolText(options.messages)}`
          : spec.finalText;
        block = { type: "text", text };
      }
      yield { type: "block-start", index: 0, blockType: block.type };
      yield { type: "block-end", index: 0, block };
      yield { type: "finish", reason: { kind: "stop" } };
    }
  }

  ctx.llm.registerAdapter(["step2-scripted"], new ScriptedStep2Adapter());
}
