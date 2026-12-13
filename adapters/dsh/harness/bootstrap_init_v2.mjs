// Complete a candidate modern DSH host's native legacy import without a model driver.
import fs from "node:fs/promises";
import { createRequire } from "node:module";
import path from "node:path";
import { pathToFileURL } from "node:url";

const SUPPORTED_VERSIONS = new Set(["0.2.2-rc.5", "0.3.0-alpha.1"]);

class Refusal extends Error {
  constructor(code) {
    super(code);
    this.code = code;
  }
}

let shutdown;
let stage = "arguments";
let code = "INVALID_ARGUMENTS";

try {
  const [root, ...patchFiles] = process.argv.slice(2);
  if (
    !root || !path.isAbsolute(root) || patchFiles.length < 2
    || patchFiles.some((item) => !item || !path.isAbsolute(item))
  ) {
    throw new Refusal("INVALID_ARGUMENTS");
  }
  let manifest;
  try {
    manifest = JSON.parse(await fs.readFile(path.join(root, "package.json"), "utf8"));
  } catch {
    throw new Refusal("MANIFEST_UNREADABLE");
  }
  if (manifest?.name !== "@deepseek-ai/dsh" || !SUPPORTED_VERSIONS.has(manifest.version)) {
    throw new Refusal("UNSUPPORTED_VERSION");
  }

  stage = "resolve";
  code = "MODULE_RESOLVE_FAILED";
  const host = createRequire(path.join(root, "package.json"));
  const settingsUrl = pathToFileURL(host.resolve("@deepseek-ai/dsh-settings"));
  const appBootUrl = pathToFileURL(host.resolve("@deepseek-ai/dsh-app-boot"));
  const profileBootUrl = pathToFileURL(path.join(root, "lib/profile-boot.js"));
  const cordisUrl = manifest.version === "0.3.0-alpha.1"
    ? pathToFileURL(host.resolve("@deepseek-ai/cordis"))
    : null;

  stage = "settings-contract";
  code = "CONTRACT_MISMATCH";
  const { SettingsForms } = await import(settingsUrl.href);
  const original = SettingsForms?.prototype?.importLegacyDocument;
  const originalUpdate = SettingsForms?.prototype?.update;
  if (typeof original !== "function" || typeof originalUpdate !== "function") {
    throw new Refusal("CONTRACT_MISMATCH");
  }

  let importPromise;
  let calls = 0;
  let importFailures = 0;
  // The host catches errors per section. Observe rejected updates as well,
  // so quiet logging cannot turn a partial import into successful bootstrap.
  SettingsForms.prototype.update = async function (...args) {
    try {
      return await originalUpdate.apply(this, args);
    } catch (error) {
      importFailures += 1;
      throw error;
    }
  };
  // Observe completion of the host's own import. Do not duplicate the import
  // or infer completion from its early rename/settings.yaml disappearance.
  SettingsForms.prototype.importLegacyDocument = function (...args) {
    calls += 1;
    importPromise = original.apply(this, args);
    return importPromise;
  };

  stage = "boot";
  code = "BOOT_FAILED";
  const { runProfile } = await import(profileBootUrl.href);
  const { loadLayeredEnv } = await import(appBootUrl.href);
  if (typeof runProfile !== "function" || typeof loadLayeredEnv !== "function") {
    throw new Refusal("BOOT_CONTRACT_MISMATCH");
  }
  const runtime = await runProfile({
    environment: loadLayeredEnv("dsh"),
    profile: "headless",
    patchFiles,
    args: [],
  });
  shutdown = runtime?.shutdown;
  if (!shutdown || typeof shutdown.shutdown !== "function") {
    throw new Refusal("SHUTDOWN_CONTRACT_MISMATCH");
  }

  stage = "loader";
  code = "LOADER_FAILED";
  let rootContext;
  if (manifest.version === "0.3.0-alpha.1") {
    const { Context } = await import(cordisUrl.href);
    rootContext = Context?.root ? runtime?.ctx?.[Context.root] : undefined;
  } else {
    rootContext = runtime?.ctx?.root;
  }
  if (!rootContext?.loader || typeof rootContext.loader.await !== "function") {
    throw new Refusal("LOADER_CONTRACT_MISMATCH");
  }
  await rootContext.loader.await();

  stage = "import";
  code = "IMPORT_FAILED";
  if (calls !== 1 || !importPromise) {
    throw new Refusal("IMPORT_NOT_INVOKED");
  }
  await importPromise;
  if (importFailures !== 0) {
    throw new Refusal("IMPORT_SECTION_REJECTED");
  }

  stage = "shutdown";
  code = "SHUTDOWN_FAILED";
  await shutdown.shutdown(0);
} catch (error) {
  const finalCode = error instanceof Refusal ? error.code : code;
  process.stderr.write(`DSH Lab bootstrap v2 refused: stage=${stage} code=${finalCode}.\n`);
  if (shutdown && typeof shutdown.shutdown === "function") {
    try {
      await shutdown.shutdown(1);
    } catch {
      // Never leak raw shutdown diagnostics or stack traces to stderr.
    }
  }
  process.exitCode = 1;
}
