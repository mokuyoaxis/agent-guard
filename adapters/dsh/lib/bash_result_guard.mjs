import path from "node:path";
import { isDeepStrictEqual } from "node:util";
import { scan } from "./bash_worker.mjs";

const unconfirmed = "BASH_RESULT_WITHHELD Execution unconfirmed. Check status before retrying.";
const scope = "Bash requires direct foreground execution in the current workspace.";

function confirmed(value, workspace) {
  return value.kind === "foreground" && value.cwd === workspace &&
    Number.isInteger(value.exitCode) && value.exitCode >= 0 && value.exitCode <= 255 &&
    value.signal === null && value.stopped === undefined &&
    value.aborted === false && value.timedOut === false &&
    value.sandbox?.mode === "workspace-write" && value.sandbox.denied === false &&
    ["partial", "full"].includes(value.sandbox.enforcement) &&
    !value.sandbox.runnerFailed && !value.sandbox.remote;
}

// Never pass native stream objects (including spill paths) to the host pipeline.
async function disclose(value, fits, signal) {
  const { kind, cwd, exitCode, timeoutMs, sandbox } = value;
  const result = (out, err) => ({
    kind, cwd, exitCode, timeoutMs, signal: null, aborted: false, timedOut: false,
    sandbox: { mode: sandbox.mode, denied: false, enforcement: sandbox.enforcement },
    stdout: { text: out, truncated: false }, stderr: { text: err, truncated: false },
  });
  function withheld(reason) {
    const receipt = result(`[execution=exited exit=${exitCode} disclosure=withheld reason=${reason}] ` +
      `Command finished. Do not repeat it to recover output. Sandbox ${sandbox.enforcement}.`, "");
    if (!fits(receipt)) throw new Error(unconfirmed);
    return receipt;
  }
  if (![value.stdout, value.stderr].every(s => s.truncated === false && s.spillPath === undefined))
    return withheld("INCOMPLETE");
  const stdout = value.stdout.text;
  const stderr = value.stderr.text;
  if (!fits(value)) return withheld("INPUT");
  const decision = await scan({ workspace: cwd, stdout, stderr }, { signal });
  if (decision.kind === "block") return withheld("SCAN");
  const safe = result(decision.changes?.stdout ?? stdout, decision.changes?.stderr ?? stderr);
  return fits(safe) ? safe : withheld("OUTPUT");
}

export async function bindBash(ctx, source, estimateContent) {
  const workspace = process.cwd();
  const probe = await scan({ workspace, stdout: "probe", stderr: "" });
  if (probe.kind !== "keep") throw new Error("WORKER_UNAVAILABLE");

  const tools = ctx.get("tools");
  const { execute, output } = source;
  const { render, presentationMeta } = output;
  const schema = JSON.stringify(output.schema);
  const definition = { ...source, execute: invoke };
  const hooks = ctx.events._hooks;
  const pre = "tools/pre-execute";
  const post = "tools/post-execute";
  const spill = hooks[post][0].ctx.fiber;
  const cap = spill.config.maxInlineTokens;
  const pending = new Map();
  const refused = new Map();
  const order = new Map();

  function pinned(event) {
    return tools.get("bash", event?.agent, event?.toolStep) === definition &&
      (!event || event.definition === definition) && definition.execute === invoke &&
      source.execute === execute && definition.output === output && output.render === render &&
      output.presentationMeta === presentationMeta && JSON.stringify(output.schema) === schema &&
      !definition.projectContent && !definition.finalizeContent &&
      cap === 12500 && spill.config.maxInlineTokens === cap &&
      [...order].every(([name, callbacks]) => hooks[name].length === callbacks.length &&
        hooks[name].every((hook, i) => !hook.removed && hook.callback === callbacks[i]));
  }

  function local(event, args) {
    const workdir = args.workdir ?? ".";
    return event.host === undefined && event.parent === undefined &&
      event.agent?.session.header.origin !== "subagent" &&
      event.rootCallId === event.callId && !args.run_in_background &&
      args.sandbox_permissions === undefined &&
      typeof workdir === "string" && !workdir.split(path.sep).includes("..") &&
      path.resolve(workspace, workdir) === workspace;
  }

  async function invoke(args, event) {
    refused.delete(event.callId);
    if (!pinned(event) || !local(event, args) || pending.has(event.callId))
      throw new Error("BASH_BINDING_REFUSED");
    // DSH preserves "/." in result.cwd. Keep the original call for history.
    const nativeArgs = args.workdir === undefined ? args : { ...args, workdir: workspace };
    pending.set(event.callId, null);
    let value;
    try {
      value = await execute.call(source, nativeArgs, event);
    } catch {
      // Native launch failures can carry command text and host diagnostics.
      throw new Error(unconfirmed);
    }
    if (!confirmed(value, workspace) || !pinned(event)) throw new Error(unconfirmed);
    const fits = v => estimateContent(render(args, v)) <= cap;
    const safe = await disclose(value, fits, event.signal);
    if (!pinned(event) || event.signal.aborted) throw new Error(unconfirmed);
    pending.set(event.callId, structuredClone(safe));
    return safe;
  }

  ctx.on(pre, async (event, next) => {
    if (event.name !== "bash") return next();
    if (!pinned(event)) return { kind: "deny", reason: "BASH_BINDING_REFUSED" };
    if (!local(event, event.arguments)) return { kind: "deny", reason: scope };
    const gate = await next();
    if (typeof gate?.reason === "string" && gate.reason.startsWith("[agent-guard] ")) {
      if (gate.kind === "deny") refused.set(event.callId, gate.reason);
      else if (gate.kind === "ask")
        refused.set(event.callId, gate.reason + " (approval unavailable in headless mode)");
    }
    return gate;
  }, { prepend: true });
  ctx.on(post, async (event, result, next) => {
    if (event.name !== "bash") return next();
    const expected = pending.get(event.callId);
    const reason = refused.get(event.callId);
    pending.delete(event.callId);
    refused.delete(event.callId);
    const decision = await next();
    if (expected && pinned(event) && !result.isError && decision.kind === "accept" &&
        !("value" in decision || "content" in decision) &&
        !result.additionalContexts?.length && !decision.additionalContexts?.length &&
        isDeepStrictEqual(expected, result.value) &&
        isDeepStrictEqual(result.content, render(event.arguments, expected)) &&
        isDeepStrictEqual(result.meta, { cwd: workspace })) return decision;
    let text = unconfirmed;
    if (expected === undefined && result.isError)
      text = !local(event, event.arguments) ? scope : (reason ?? "Bash refused before execution.");
    return { kind: "block", feedback: [{ type: "text", text }] };
  });
  for (const name of [pre, post]) order.set(name, hooks[name].map(hook => hook.callback));
  tools.register(definition);
  function check() {
    if (!pinned()) throw new Error("BINDING_REFUSED");
  }
  check();
  return check;
}
