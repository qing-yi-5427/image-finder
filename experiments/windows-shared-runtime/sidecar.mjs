import path from "node:path";
import { mkdir, open, readFile, realpath, stat } from "node:fs/promises";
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
    "serve-images": { type: "boolean", default: false },
  },
});
const profile = values.profile;
const catalog = values.catalog;
if (![profile, catalog].every((directory) => directory && path.isAbsolute(directory))) {
  throw new Error("The Windows host must supply absolute profile and catalog paths.");
}
// Let the window load while the service opens the catalog. Only the parent
// process receives the randomly selected endpoint over its anonymous pipe.
const ready = Promise.withResolvers();
let media;
if (values["serve-images"]) {
  const { listenForImages } = await import("./media-server.mjs");
  media = await listenForImages(async (id, variant) => {
    const opener = await ready.promise;
    if (!opener) throw new Error("Catalog unavailable");
    return opener(id, variant);
  });
  process.stdout.write(JSON.stringify({event: "media-ready", origin: media.origin, base: media.base}) + "\n");
}
const program = path.dirname(process.execPath);
const moduleUrl = (file) => pathToFileURL(path.join(program, "dist", "src", file)).href;
const { ImageFinderService } = await import(moduleUrl("core/service.js"));
const { readCachePreferences } = await import(moduleUrl("electron/cache-preferences.js"));
const { CacheOperationGate } = await import(moduleUrl("electron/cache-gate.js"));
const { TaskPowerPreference } = await import(moduleUrl("electron/task-power-preference.js"));
const { tasksNeedAwake } = await import(moduleUrl("electron/task-power.js"));
const { trayPauseActions } = await import(moduleUrl("electron/tray-actions.js"));
const { validateInvocation } = await import(moduleUrl("bridge.js"));
const { MAX_IPC_PAYLOAD_LENGTH } = await import(moduleUrl("contracts.js"));
const metadata = JSON.parse(await readFile(path.join(program, "package.json"), "utf8"));

const cachePreferenceFile = path.join(profile, "cache-location.json");
const aiHomePreferenceFile = path.join(profile, "ai-location.json");
await Promise.all([profile, catalog].map((dir) => mkdir(dir, { recursive: true })));
const { openAiStorage } = await import("./managed-ai.mjs");
const aiStorage = await openAiStorage(program, profile, catalog, aiHomePreferenceFile, moduleUrl);
// The native window already runs in another process. This child can own the
// catalog directly, just as the Electron service worker does.
let pixivSession;
let closing = false;
async function sourceSession() {
  const host = process.env.IMAGE_FINDER_PIXIV_HOST;
  if (!host) throw new Error("需要 Pixiv 浏览器宿主");
  const { PixivSession } = await import("./pixiv-session.mjs");
  if (closing) throw new Error("Service closing");
  return pixivSession ??= new PixivSession(catalog, profile, host);
}
const service = new ImageFinderService(catalog, {
  fetcher: async (url, options) => (await sourceSession()).request(url, options),
  sauceRequest: async preview => {
    const { submitPreview } = await import("./sauce-submit.mjs");
    return submitPreview(process.env.IMAGE_FINDER_PIXIV_HOST, catalog, preview);
  },
  startPaused: values["start-paused"],
  cachePreferenceFile,
  aiHomePreferenceFile,
});
const cacheGate = new CacheOperationGate();

function openIndexedImage(fileId, variant) {
  return cacheGate.read(async () => {
    validateInvocation("images.resolve", {fileId, variant}, {privileged: true});
    const item = await service.invoke("images.resolve", {fileId, variant});
    const canonical = await realpath(item.path);
    if (variant === "thumbnail") {
      const cache = await service.invoke("cache.status", {});
      const cacheRoot = await realpath(cache.directory);
      if (path.relative(cacheRoot, path.dirname(canonical)) !== "" ||
          !/^[a-f0-9]{64}\.webp$/.test(path.basename(canonical)) ||
          path.relative(canonical, item.path) !== "") throw new Error("Invalid thumbnail");
    } else if (path.relative(canonical, item.path) !== "") {
      throw new Error("Original moved");
    }
    const handle = await open(canonical, "r");
    try {
      const info = await handle.stat({bigint: true});
      const current = await stat(canonical, {bigint: true});
      if (!info.isFile() || info.dev !== current.dev || info.ino !== current.ino ||
          path.relative(canonical, await realpath(canonical)) !== "") throw new Error("Image moved");
      return {handle, info, extension: path.extname(canonical).toLowerCase()};
    } catch (error) {
      await handle.close();
      throw error;
    }
  });
}
const nativeMethods = new Set([
  "ai.environment", "ai.environmentClear", "ai.environmentSelect", "cache.select",
  "files.copy", "files.copyImage", "files.drag", "files.open", "files.openSource",
  "files.reveal", "files.trash", "power.get", "power.set", "sauce.configure",
  "sauce.openCandidate", "sauce.resume", "sauce.status", "tray.status", "window.control",
]);

// The service owns preference persistence and task policy. The Windows process
// owns the operating-system request, and reports whether it actually succeeded.
const powerDemand = {
  active: false,
  update(required) { this.active = Boolean(required); },
  close() { this.active = false; },
};
const power = new TaskPowerPreference(path.join(profile, "task-power.json"), powerDemand);
let powerRevision = 0;
let fileBridge;
function powerSnapshot() {
  const { active: requested, enabled, error } = power.status();
  return { revision: ++powerRevision, enabled, requested, error };
}

function taskTick() {
  const snapshot = service.taskSnapshot();
  const { stats, pixiv, ai, sauce, danbooru } = snapshot;
  power.update(tasksNeedAwake(stats, pixiv, ai, sauce, danbooru));
  return { power: powerSnapshot(), progress: stats, canPause: trayPauseActions(snapshot).length > 0 };
}

async function desktopRequest(method, payload) {
  if (method === "tick") return taskTick();
  if (method === "tray.pause") {
    const failures = [];
    for (const action of trayPauseActions(service.taskSnapshot())) {
      try { await service.invoke(action.method, action.payload); }
      catch { failures.push(action.method); }
    }
    const tick = taskTick();
    if (failures.length) tick.failure = "部分后台任务暂停失败，请打开后台任务检查：" + failures.join("、");
    return tick;
  }
  if (method !== "power.get" && method !== "power.set") throw new Error("Unknown desktop method");
  validateInvocation(method, payload);
  if (method === "power.set") {
    try { await power.setEnabled(payload.enabled); }
    catch (error) { return { power: powerSnapshot(), failure: error.message }; }
  }
  return { power: powerSnapshot() };
}

function selectedDirectory(value) {
  if (typeof value !== "string" || !path.isAbsolute(value)) throw new Error("Select a filesystem directory");
  return realpath(value);
}

async function invoke(message) {
  if (message.kind === "fileAction" || message.kind === "fileReply") {
    fileBridge ??= import("./native-files.mjs").then(m => m.nativeFiles(service, moduleUrl));
    const bridge = await fileBridge;
    return message.kind === "fileAction" ? bridge.start(message.method, message.payload) : bridge.reply(message);
  }
  if (message.kind === "sauce") {
    const { method, payload } = message;
    if (!["sauce.configure", "sauce.status", "sauce.resume"].includes(method)) throw new Error("Unknown SauceNAO operation");
    validateInvocation(method, payload);
    if (method === "sauce.configure" && payload.apiKey !== "") throw new Error("Unexpected SauceNAO key");
    return service.invoke(method, payload);
  }
  if (message.kind === "dialog") {
    if (message.method === "ai.environmentSelect") {
      if (message.selected === undefined && message.selectionToken === undefined) {
        validateInvocation(message.method, message.payload);
        return aiStorage.beginSelection();
      }
      return aiStorage.finishSelection(service, message.selectionToken, () => {
        validateInvocation(message.method, message.payload);
        return message.selected === null ? null : selectedDirectory(message.selected);
      });
    }
    aiStorage.check(message.method);
    if (message.method === "cache.select") {
      validateInvocation(message.method, message.payload);
      if (message.selected === undefined) return null;
      const parent = await selectedDirectory(message.selected);
      return cacheGate.change(() => service.invoke("cache.configure", {directory: path.join(parent, ".image-finder-cache")}));
    }
    const fields = {
      "library.add": "directory", "library.relocate": "directory",
      "system.backup": "destination", "system.export": "destination",
      "system.restore": "source", "sauce.importLedger": "source",
    };
    if (!Object.hasOwn(fields, message.method)) throw new Error("Unknown dialog operation");
    const field = fields[message.method];
    const { selected } = message;
    if (selected !== undefined && (typeof selected !== "string" || !path.isAbsolute(selected))) {
      throw new Error("Select a filesystem path");
    }
    // Only the main dialog's selection may become a privileged service argument.
    const payload = { ...message.payload, [field]: selected ?? "host" };
    validateInvocation(message.method, payload, { privileged: true });
    if (selected === undefined) return null;
    if (message.method === "system.restore" || message.method === "library.relocate") {
      return cacheGate.change(() => service.invoke(message.method, payload));
    }
    return service.invoke(message.method, payload);
  }
  if (message.kind === "desktop") return desktopRequest(message.method, message.payload);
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
  if (media && method === "viewer.originalVersion") {
    validateInvocation("files.detail", payload);
    aiStorage.check("images.resolve");
    return media.originalVersion(payload.fileId);
  }
  validateInvocation(method, payload);
  aiStorage.check(method);
  if (method === "ai.environment" || method === "ai.environmentClear") {
    return aiStorage.environment(service, method === "ai.environmentClear");
  }
  if (method.startsWith("network.")) {
    return (await sourceSession()).invoke(method, payload);
  }
  if (method === "app.version") return { version: metadata.version, packaged: true };
  if (nativeMethods.has(method)) {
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
  await power.initialize();
  const { directory, configurationError } = await readCachePreferences(
    cachePreferenceFile, path.join(profile, ".image-finder-cache"),
  );
  await service.invoke("cache.initialize", configurationError ? { directory, configurationError } : { directory });
  ready.resolve(openIndexedImage);
  const input = createInterface({ input: process.stdin, crlfDelay: Infinity });
  for await (const line of input) {
    const reply = respond(line);
    replies.add(reply);
    reply.then(() => replies.delete(reply), () => replies.delete(reply));
  }
} finally {
  closing = true;
  ready.resolve(null);
  // Closing the service cancels active scans and inference. Those requests
  // can settle only after cancellation, including when the host disappears.
  await Promise.all([
    service.close(),
    media?.close(),
    fileBridge?.then(bridge => bridge.close()),
    pixivSession?.close(),
    Promise.allSettled(replies),
  ]);
}
