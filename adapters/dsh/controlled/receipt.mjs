import { readFileSync, readSync, writeFileSync } from "node:fs";

// The descriptor is a private blocking socket. Neither host log stream
// participates in the protocol. stdin is closed after sending the credential.
export function credential(channel, transport) {
  transport.check();
  writeFileSync(channel, "BOUND\n");
  const key = readFileSync(0, "utf8");
  if (!key) throw new Error("CREDENTIAL_MISSING");
  return key;
}

export function authorize(channel, transport, checkBash) {
  transport.check();
  checkBash();
  writeFileSync(channel, "READY\n");
  const ack = Buffer.alloc(1);
  if (readSync(channel, ack) !== 1 || ack[0] !== 1) throw new Error("NOT_AUTHORIZED");
  checkBash();
  transport.enable();
}

export function observeAnswer(ctx, extractTextContent, transport, channel) {
  let root;
  let ambiguous = false;
  let started = false;
  let answer = "";
  let reason;
  ctx.on("agent/created", ({ agent }) => {
    if (agent.session.header.origin === "subagent") return;
    if (root) {
      ambiguous = true;
      return;
    }
    root = agent.session;
    agent.ctx.on("session/event", (session, event) => {
      if (session !== root) return;
      if (event.type === "turn/start") {
        started = true;
        answer = "";
        reason = undefined;
      }
      if (!started) return;
      if (event.type === "assistant/message") {
        const text = extractTextContent(event.data.message.content);
        if (text !== "") answer = text;
      }
      if (event.type === "turn/end") reason = event.data.reason.kind;
    });
  });
  process.once("beforeExit", code => {
    let frame;
    if (transport.failure) frame = ["error", transport.failure];
    else if (code !== 0 || reason !== "completed" || ambiguous) frame = ["error", "RUNTIME_FAILED"];
    else {
      transport.check();
      frame = ["answer", answer];
    }
    writeFileSync(channel, JSON.stringify(frame) + "\n");
  });
}
