// Use the selected host's own compatibility helper, including its peer fallback.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";
import { pathToFileURL } from "node:url";

const host = createRequire(join(process.env.GUARD_TEST_HOST, "package.json"));
const { evaluatePluginCompatibility: check } =
  await import(pathToFileURL(host.resolve("@deepseek-ai/dsh-app-boot")));
const file = process.argv[2];
const manifest = JSON.parse(await readFile(file, "utf8"));
const profile = join(dirname(file), "adapters/dsh/compatibility.json");
const { tested_versions: versions } = JSON.parse(await readFile(profile, "utf8"));
assert.ok(versions.includes(process.env.GUARD_TEST_VERSION));
assert.equal(check(manifest), undefined);

const { engines, ...peerOnly } = manifest;
for (const declaration of [engines.dsh, manifest.dsh.engines.dsh, manifest.peerDependencies["@deepseek-ai/dsh"]]) {
  assert.equal(declaration, versions.join(" || "));
}
for (const plugin of [manifest, peerOnly]) {
  for (const version of versions) {
    assert.equal(check(plugin, {}, version), undefined, version);
  }
  for (const version of ["0.2.1-alpha.3", "0.2.2-rc.4", "0.2.2", "0.3.0-alpha.2", "0.3.0"]) {
    assert.equal(check(plugin, {}, version)?.exempted, false, version);
  }
}
console.log("DSH engine and peer admission passed for", versions.join(", "));
