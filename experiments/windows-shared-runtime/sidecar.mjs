import path from "node:path";
import { mkdir, readFile, realpath } from "node:fs/promises";
import { createInterface } from "node:readline";
import { pathToFileURL } from "node:url";
import { parseArgs } from "node:util";

// This program is launched by the Windows host. Its anonymous pipes and the
// profile paths belong to the host, outside the renderer's web message channel.
const { values } = parseArgs({
  options: {
    profile: { type: "string" },
    catalog: { type: "string" },
    "start-paused": { type: "boolean", default: false },
  },
});
const profile = values.profile;
const catalog = values.catalog;
if (![profile, catalog].every((directory) => directory && path.isAbsolute(directory))) {
  throw new Error("The Windows host must supply absolute profile and catalog paths.");
}
const program = path.dirname(process.execPath);
const moduleUrl = (file) => pathToFileURL(path.join(program, "dist", "src", file)).href;
const { ImageFinderService } = await import(moduleUrl("core/service.js"));
const { readCachePreferences } = await import(moduleUrl("electron/cache-preferences.js"));
const { validateInvocation } = await import(moduleUrl("bridge.js"));
const { MAX_IPC_PAYLOAD_LENGTH } = await import(moduleUrl("contracts.js"));
const metadata = JSON.parse(await readFile(path.join(program, "package.json"), "utf8"));

const cachePreferenceFile = path.join(profile, "cache-location.json");
const aiHomePreferenceFile = path.join(profile, "ai-location.json");
await Promise.all([profile, catalog].map((dir) => mkdir(dir, { recursive: true })));
// The native window already runs in another process. This child can own the
// catalog directly, just as the Electron service worker does.
async function desktopTransportRequired() {
  throw new Error("This source requires the Windows desktop transport");
}
const service = new ImageFinderService(catalog, {
  fetcher: desktopTransportRequired,
  sauceRequest: desktopTransportRequired,
  startPaused: values["start-paused"],
  cachePreferenceFile,
  aiHomePreferenceFile,
});
const nativeMethods = new Set([
  "ai.environment", "ai.environmentClear", "ai.environmentSelect", "cache.select",
  "files.copy", "files.copyImage", "files.drag", "files.open", "files.openSource",
  "files.reveal", "files.trash", "power.get", "power.set", "sauce.configure",
  "sauce.openCandidate", "sauce.resume", "sauce.status", "tray.status", "window.control",
]);

async function invoke(message) {
  if (message.kind === "image") {
    // This channel is reserved for the native image-scheme handler. The native
    // host constructs its own envelope for public JavaScript invocations.
    const payload = { fileId: message.fileId, variant: message.variant };
    validateInvocation("images.resolve", payload, { privileged: true });
    const item = await service.invoke("images.resolve", payload);
    return { path: await realpath(item.path) };
  }
  if (message.kind !== undefined) throw new Error("Unknown native request");
  const { method, payload = {} } = message;
  validateInvocation(method, payload);
  if (method === "app.version") return { version: metadata.version, packaged: true };
  if (nativeMethods.has(method) || method.startsWith("network.")) {
    throw new Error("This operation requires the Windows desktop host");
  }
  return service.invoke(method, payload);
}

const replies = new Set();
function send(message) {
  return new Promise((resolve, reject) => {
    process.stdout.write(JSON.stringify(message) + "\n", (error) => error ? reject(error) : resolve());
  });
}
async function respond(line) {
  let id = null;
  try {
    if (line.length > MAX_IPC_PAYLOAD_LENGTH + 256) throw new Error("Request too large");
    const message = JSON.parse(line);
    if (!Number.isSafeInteger(message?.id)) throw new Error("Missing request ID");
    id = message.id;
    const result = await invoke(message);
    await send({ id, result: result ?? null });
  } catch (error) {
    await send({ id, error: error instanceof Error ? error.message : "Request failed" });
  }
}

try {
  const { directory, configurationError } = await readCachePreferences(
    cachePreferenceFile, path.join(profile, ".image-finder-cache"),
  );
  await service.invoke("cache.initialize", configurationError ? { directory, configurationError } : { directory });
  const input = createInterface({ input: process.stdin, crlfDelay: Infinity });
  for await (const line of input) {
    const reply = respond(line);
    replies.add(reply);
    reply.then(() => replies.delete(reply), () => replies.delete(reply));
  }
} finally {
  await Promise.allSettled(replies);
  await service.close();
}
