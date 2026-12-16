import { createHash } from "node:crypto";
import { bindBash } from "../lib/bash_result_guard.mjs";
import { bindTransport } from "./transport.mjs";
import { authorize, credential, observeAnswer } from "./receipt.mjs";
import { createRequire } from "node:module";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { isDeepStrictEqual } from "node:util";

function ensure(condition) {
  if (!condition) throw new Error("BINDING_REFUSED");
}

function inspectTools(ctx, bash) {
  const tools = ctx.get("tools");
  const required = ["agent_guard_safe_delete", "agent_guard_restore", "agent_guard_status"];
  ensure(required.every(name => tools.get(name)) && !tools.get("bash"));
  const hooks = event => ctx.events._hooks[event].map(hook => hook.ctx.fiber.name);
  ensure(isDeepStrictEqual(hooks("tools/pre-execute"), ["tool-jobs", "agent_guard"]));
  ensure(isDeepStrictEqual(hooks("tools/post-execute"),
    ["spill-policy", "repeat-tool-reminder", "tool-fs-search", "tool-fs-search"]));
  ensure(ctx.get("shell").sandboxMode === "workspace-write");
  const runner = ctx.get("sandbox").selectRunner("workspace-write");
  ensure(["bwrap", "landlock"].includes(runner.runner) &&
    ["full", "partial"].includes(runner.enforcement));

  // Intercept the factory's registration before the tool can become visible.
  let definition;
  const capture = { register(tool) {
    ensure(!definition && tool.name === "bash");
    definition = tool;
  } };
  bash.apply(new Proxy(ctx, {
    get(target, key) { return key === "tools" ? capture : target[key]; },
  }), { enableRunInBackground: false, promoteOnTimeout: false });
  ensure(!tools.get("bash") && definition.host === "bound" && !definition.finalizeContent &&
    !definition.projectContent && typeof definition.execute === "function" &&
    typeof definition.output.render === "function");
  const schema = createHash("sha256").update(JSON.stringify(definition.output.schema)).digest("hex");
  ensure(schema === "f017d58b51abc148c654fb4d59fa8d689755b052fbdd6b98d271e91284b8dcf1");
  return definition;
}

// Offline initialization never loads the driver or requests authorization.
export async function openHost(binary, request) {
  const modules = path.resolve(path.dirname(binary), "../../..");
  const requireHost = createRequire(binary);
  function resolveHost(specifier, packageName = specifier) {
    const entry = requireHost.resolve(specifier);
    ensure(entry.startsWith(path.join(modules, packageName) + path.sep));
    return entry;
  }

  const transport = bindTransport(requireHost(resolveHost("undici")), request?.baseUrl);
  const values = { ...process.env };
  ensure(!("AGENT_GUARD_DSH_API_KEY" in values));
  if (request) values.AGENT_GUARD_DSH_API_KEY = credential(request.channel, transport);
  const { createLaunchEnvironmentSnapshot } = await import(
    pathToFileURL(resolveHost("@deepseek-ai/dsh-launch-environment")));
  const { runProfile } = await import(
    pathToFileURL(resolveHost("@deepseek-ai/dsh/profile-boot", "@deepseek-ai/dsh")));
  const bash = await import(pathToFileURL(resolveHost("@deepseek-ai/dsh-tool-bash")));
  const environment = createLaunchEnvironmentSnapshot([{ source: "process", values }]);
  const { ctx, shutdown } = await runProfile({
    environment, profile: "headless", args: request ? ["--", request.task] : [],
    patchFiles: [path.join(process.env.DSH_HOME, "fixed.yml")],
  });
  try {
    await ctx.get("loader").await();
    const startup = ctx.get("headlessStartup");
    ensure(ctx.fiber.state === 2 && startup && startup.task === request?.task &&
      !startup.sessionId && !startup.permissionMode && !startup.approvalPolicy &&
      !startup.additionalWritableRoots?.length);
    const source = inspectTools(ctx, bash);
    const { estimateContent } = await import(pathToFileURL(
      resolveHost("@deepseek-ai/dsh-token-meter/estimate", "@deepseek-ai/dsh-token-meter")));
    const checkBash = await bindBash(ctx, source, estimateContent);
    transport.check();
    if (request) {
      const { extractTextContent } = await import(
        pathToFileURL(resolveHost("@deepseek-ai/dsh-llm/message", "@deepseek-ai/dsh-llm")));
      observeAnswer(ctx, extractTextContent, transport, request.channel);
      const driver = await import(pathToFileURL(resolveHost("@deepseek-ai/dsh-headless")));
      ensure(typeof driver.apply === "function");
      authorize(request.channel, transport, checkBash);
      await driver.apply(ctx, { task: request.task, json: false });
    }
    return { shutdown, transport };
  } catch (error) {
    await shutdown.shutdown(1);
    throw error;
  }
}
