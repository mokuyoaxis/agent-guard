import {spawn} from "node:child_process";
import {isAbsolute} from "node:path";
import {fileURLToPath} from "node:url";

export const limit = 1024 * 1024;
const worker = fileURLToPath(new URL("./bash_worker.py", import.meta.url));
const block = code => ({ kind: "block", code });
const valid = s => typeof s === "string" && s.isWellFormed();

function decode(bytes, input) {
  let pair;
  try {
    pair = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes));
  } catch (error) {
    if (error instanceof SyntaxError || error instanceof TypeError) return block("PROTOCOL");
    throw error;
  }
  if (["SIZE", "EXEMPT", "INPUT", "SCAN", "POLICY"].includes(pair)) return block(pair);
  if (!Array.isArray(pair) || pair.length !== 2) return block("PROTOCOL");
  const changes = {};
  let count = 0;
  for (const [index, key] of ["stdout", "stderr"].entries()) {
    const row = pair[index];
    if (row === null) continue;
    if (!Array.isArray(row) || row.length !== 2) return block("PROTOCOL");
    const [n, text] = row;
    if (!Number.isSafeInteger(n) || n < 1 || n > input[key].length || !valid(text) || !text ||
        text === input[key])
      return block("PROTOCOL");
    changes[key] = text;
    count += n;
  }
  return count ? { kind: "replace", count, changes } : { kind: "keep" };
}

export async function scan({workspace, stdout, stderr}, {signal, timeout = 10000, start = spawn} = {}) {
  if (signal?.aborted) return block("CANCELLED");
  if (![workspace, stdout, stderr].every(valid) || !isAbsolute(workspace) || workspace.includes("\0"))
    return block("INPUT");
  if (!stdout && !stderr) return { kind: "keep" };
  const data = Buffer.from(JSON.stringify({ workspace, stdout, stderr }));
  if (data.length > limit) return block("SIZE");
  return new Promise(resolve => {
    let child;
    try {
      child = start(
          "python3", ["-IB", worker],
          { env: { PATH: process.env.PATH, LANG: "C.UTF-8" }, stdio: ["pipe", "pipe", "ignore"] });
    } catch {
      resolve(block("START"));
      return;
    }
    let failure, size = 0;
    const chunks = [];
    function stop(code) {
      if (failure) return;
      failure = code;
      if (child.pid && child.exitCode === null && child.signalCode === null) child.kill("SIGKILL");
    }
    const abort = () => stop("CANCELLED");
    const timer = setTimeout(() => stop("TIMEOUT"), timeout);
    child.once("error", () => stop("START"));
    child.stdin.on("error", () => stop("IO"));
    child.stdout.on("error", () => stop("IO"));
    child.stdout.on("data", chunk => {
      if (failure) return;
      size += chunk.length;
      if (size > 2 * limit)
        stop("SIZE");
      else
        chunks.push(chunk);
    });
    child.once("close", code => {
      clearTimeout(timer);
      signal?.removeEventListener("abort", abort);
      if (failure)
        resolve(block(failure));
      else if (code !== 0)
        resolve(block("EXIT"));
      else
        resolve(decode(Buffer.concat(chunks), { stdout, stderr }));
    });
    signal?.addEventListener("abort", abort, { once: true });
    if (signal?.aborted)
      abort();
    else
      child.stdin.end(data);
  });
}
