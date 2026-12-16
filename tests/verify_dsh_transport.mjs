// Run in a dedicated process with the installed guard root and DSH executable.
import assert from "node:assert/strict";
import { once } from "node:events";
import { realpathSync } from "node:fs";
import { createServer } from "node:http";
import { createRequire } from "node:module";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

const [guard, binary] = process.argv.slice(2);
const { bindTransport } = await import(pathToFileURL(join(guard, "adapters/dsh/controlled/transport.mjs")));
const undici = createRequire(realpathSync(binary))("undici");
const requests = [];
const server = createServer((req, res) => {
  requests.push(req.url);
  req.resume();
  res.writeHead(307, { Location: "/unexpected", "X-Private": "fixture" });
  res.end("private response");
});
server.listen(0, "127.0.0.1");
await once(server, "listening");
const base = `http://127.0.0.1:${server.address().port}/v1`;
const endpoint = base + "/chat/completions";
const options = { method: "POST", body: "synthetic" };
try {
  const offline = bindTransport(undici);
  await assert.rejects(fetch(endpoint, options));
  assert.equal(offline.failure, "ROUTE_REFUSED");
  const locked = bindTransport(undici, base);
  await assert.rejects(fetch(endpoint, options));
  assert.equal(locked.failure, "ROUTE_REFUSED");
  for (const [url, args] of [[base + "/unexpected", options], [endpoint, {}]]) {
    const bound = bindTransport(undici, base);
    bound.enable();
    await assert.rejects(fetch(url, args));
    assert.equal(bound.failure, "ROUTE_REFUSED");
  }
  assert.deepEqual(requests, []);
  const bound = bindTransport(undici, base);
  bound.enable();
  const response = await fetch(endpoint, options);
  assert.equal(response.status, 403);
  assert.equal(response.headers.get("location"), null);
  assert.equal(response.headers.get("x-private"), null);
  assert.equal(await response.text(), "");
  assert.equal(bound.failure, "REDIRECT_REFUSED");
  await assert.rejects(fetch(endpoint, options));
  assert.deepEqual(requests, ["/v1/chat/completions"]);
  console.log("DSH dispatcher checks passed");
} finally {
  server.close();
  server.closeAllConnections();
}
