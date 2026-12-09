import test from "node:test";
import assert from "node:assert/strict";
import path from "node:path";
import { tmpdir } from "node:os";
import { access, link, mkdtemp, mkdir, readdir, readFile, rm, stat, symlink, unlink, utimes, writeFile } from "node:fs/promises";
import { once } from "node:events";
import { Worker } from "node:worker_threads";
import { AiEnvironment, markManagedAiHome, isOwnedAiHome, syncBundledAiResources } from "../src/electron/ai-environment.js";
import { aiHelpers } from "../src/core/ai-home.js";

test("host bootstrap copies missing assets, reuses healthy files and repairs same-size helper corruption", async t => {
  const base = await mkdtemp(path.join(tmpdir(), "finder-ai-assets-"));
  t.after(() => rm(base, { recursive: true, force: true }));
  const bundled = path.join(base, "bundle"), home = path.join(base, "profile");
  await mkdir(path.join(bundled, "models", "example"), { recursive: true });
  const model = path.join("models", "example", "custom.onnx");
  await writeFile(path.join(bundled, model), "bundled model");
  for (const name of aiHelpers) await writeFile(path.join(bundled, name), name);
  await syncBundledAiResources(bundled, home);
  assert.equal(await readFile(path.join(home, model), "utf8"), "bundled model");
  const old = new Date("2005-01-02T03:04:05Z");
  for (const name of aiHelpers) {
    assert.equal(await readFile(path.join(home, name), "utf8"), name);
    await utimes(path.join(home, name), old, old);
  }
  await writeFile(path.join(home, model), "user model");
  await utimes(path.join(home, model), old, old);
  await writeFile(path.join(bundled, "models", "example", "added.txt"), "new model notes");
  await syncBundledAiResources(bundled, home);
  for (const name of aiHelpers) assert.equal((await stat(path.join(home, name))).mtimeMs, +old);
  assert.equal(await readFile(path.join(home, model), "utf8"), "user model");
  assert.equal((await stat(path.join(home, model))).mtimeMs, +old);
  assert.equal(await readFile(path.join(home, "models", "example", "added.txt"), "utf8"), "new model notes");

  const name = aiHelpers[0], helper = path.join(home, name), outside = path.join(base, "outside");
  await unlink(helper);
  await mkdir(outside);
  await symlink(outside, helper, process.platform === "win32" ? "junction" : "dir");
  await assert.rejects(syncBundledAiResources(bundled, home), /目录或链接/);
  await unlink(helper);
  const linked = path.join(outside, "original");
  const corrupt = "?".repeat(name.length);
  await writeFile(linked, corrupt);
  await link(linked, helper);
  for (const file of [path.join(bundled, name), helper]) await utimes(file, old, old);
  await syncBundledAiResources(bundled, home);
  assert.equal(await readFile(helper, "utf8"), name);
  assert.equal(await readFile(linked, "utf8"), corrupt);
});

test("two profiles populate one AI home concurrently without changing user files or leaving temporary helpers", async t => {
  const base = await mkdtemp(path.join(tmpdir(), "finder-ai-shared-"));
  t.after(() => rm(base, { recursive: true, force: true }));
  const bundled = path.join(base, "bundled"), home = path.join(base, "home");
  await mkdir(path.join(bundled, "licenses"), { recursive: true });
  await mkdir(home);
  for (const name of aiHelpers) await writeFile(path.join(bundled, name), name);
  await writeFile(path.join(home, aiHelpers[0]), "outdated");
  await writeFile(path.join(bundled, "dictionary"), "bundled");
  await writeFile(path.join(home, "dictionary"), "custom");
  for (const name of aiHelpers) await writeFile(path.join(bundled, "licenses", name), "notice");
  const module = new URL("../src/electron/ai-environment.js", import.meta.url).href;
  const code = `const { parentPort, workerData } = require("node:worker_threads");
    import(workerData.module).then(({ syncBundledAiResources }) => {
      parentPort.once("message", async () => {
        await syncBundledAiResources(workerData.bundled, workerData.home);
        parentPort.close();
      });
      parentPort.postMessage("ready");
    });`;
  const workers = [1, 2].map(() => new Worker(code, { eval: true, workerData: { bundled, home, module } }));
  try {
    await Promise.all(workers.map(worker => once(worker, "message")));
    const exits = workers.map(worker => once(worker, "exit"));
    for (const worker of workers) worker.postMessage("start");
    assert.deepEqual(await Promise.all(exits), [[0], [0]]);
  } finally {
    await Promise.all(workers.map(worker => worker.terminate()));
  }
  assert.equal(await readFile(path.join(home, "dictionary"), "utf8"), "custom");
  for (const name of aiHelpers) {
    assert.equal(await readFile(path.join(home, name), "utf8"), name);
    assert.equal(await readFile(path.join(home, "licenses", name), "utf8"), "notice");
  }
  assert.ok(!(await readdir(home, { recursive: true })).some(name => name.endsWith(".tmp")));
});

test("service construction reuses and repairs development helpers while respecting absent scripts and disabled bootstrap", async t => {
  const { Catalog } = await import("../src/core/catalog.js");
  const { LocalAi } = await import("../src/core/ai.js");
  const base = await mkdtemp(path.join(tmpdir(), "finder-ai-scripts-"));
  const scripts = path.join(base, "scripts"), home = path.join(base, "home");
  const catalog = new Catalog(path.join(base, "catalog"));
  t.after(async () => { catalog.close(); await rm(base, { recursive: true, force: true }); });
  for (const key of ["IMAGE_FINDER_AI_SCRIPTS", "IMAGE_FINDER_AI_BOOTSTRAP_DISABLED"]) {
    const previous = process.env[key];
    t.after(() => { if (previous === undefined) delete process.env[key]; else process.env[key] = previous; });
  }
  process.env.IMAGE_FINDER_AI_SCRIPTS = scripts;
  delete process.env.IMAGE_FINDER_AI_BOOTSTRAP_DISABLED;
  await mkdir(scripts);
  const name = "ai-worker.py", helper = path.join(home, name), input = path.join(scripts, name);
  await writeFile(input, "good");
  const start = async () => { const ai = new LocalAi(catalog, { home }); await ai.close(); };
  await start();
  assert.equal(await readFile(helper, "utf8"), "good");
  const old = new Date("2005-01-02T03:04:05Z");
  await utimes(helper, old, old);
  await writeFile(path.join(home, "ai-verify.py"), "external");
  await start();
  assert.equal((await stat(helper)).mtimeMs, +old);
  assert.equal(await readFile(path.join(home, "ai-verify.py"), "utf8"), "external");
  await writeFile(helper, "oops");
  for (const file of [helper, input]) await utimes(file, old, old);
  process.env.IMAGE_FINDER_AI_BOOTSTRAP_DISABLED = "1";
  await start();
  assert.equal(await readFile(helper, "utf8"), "oops");
  delete process.env.IMAGE_FINDER_AI_BOOTSTRAP_DISABLED;
  await start();
  assert.equal(await readFile(helper, "utf8"), "good");
});

async function fixture() {
  const base = await mkdtemp(path.join(tmpdir(), "image-finder-environment-"));
  const home = path.join(base, "profile", "ai-runtime");
  const catalog = path.join(base, "catalog");
  await mkdir(catalog);
  await markManagedAiHome(home, home);
  return { base, home, environment: new AiEnvironment(home, home, catalog) };
}
test("managed cleanup removes only runtime assets and leaves bootstrap, metadata, unrelated files and original images intact", async () => {
  const { base, home, environment } = await fixture();
  await mkdir(path.join(home, "models", "wd"), { recursive: true });
  await mkdir(path.join(home, "python"));
  await writeFile(path.join(home, "models", "wd", "model.onnx"), "model");
  await writeFile(path.join(home, "python", "python.exe"), "python");
  await writeFile(path.join(home, "models-ready.json"), "marker");
  await writeFile(path.join(home, "pip.whl.part"), "cache");
  await writeFile(path.join(home, "ai-install.mjs"), "bootstrap");
  await writeFile(path.join(home, "user-note.txt"), "keep");
  const original = path.join(base, "original.png");
  await writeFile(original, "original");
  const before = await environment.inspect();
  assert.equal(before.cleanupSupported, true);
  assert.equal(before.bytes, 22);
  assert.deepEqual(await environment.clear(), { clearedBytes: 22 });
  await assert.rejects(access(path.join(home, "models")));
  assert.equal(await readFile(path.join(home, "ai-install.mjs"), "utf8"), "bootstrap");
  assert.equal(await readFile(path.join(home, "user-note.txt"), "utf8"), "keep");
  assert.equal(await readFile(original, "utf8"), "original");
  assert.equal((await environment.inspect()).cleanupSupported, true);
});
test("cleanup refuses external, unowned, catalogue-overlapping and image-root-overlapping paths", async () => {
  const { base, home, environment } = await fixture();
  const external = new AiEnvironment(home, path.join(base, "other"), base);
  assert.equal((await external.inspect()).cleanupSupported, false);
  assert.equal((await external.inspect()).error, null);
  await assert.rejects(external.clear(), /随程序自带或外部配置/);
  await writeFile(path.join(home, ".image-finder-managed.json"), "invalid");
  assert.equal((await environment.inspect()).cleanupSupported, false);
  await writeFile(path.join(home, ".image-finder-managed.json"), '{"appId":"local.imagefinder.app","schema":1}\n');
  assert.equal((await new AiEnvironment(home, home, home).inspect()).cleanupSupported, false);
  assert.equal((await environment.inspect([base])).cleanupSupported, false);
  await assert.rejects(environment.clear([home]), /重叠/);
});
test("cleanup refuses junctions inside the runtime and does not touch their targets", async () => {
  const { base, home, environment } = await fixture();
  const outside = path.join(base, "originals");
  await mkdir(outside);
  await writeFile(path.join(outside, "keep.png"), "keep");
  await symlink(outside, path.join(home, "models"), process.platform === "win32" ? "junction" : "dir");
  assert.equal((await environment.inspect()).cleanupSupported, false);
  await assert.rejects(environment.clear(), /链接/);
  assert.equal(await readFile(path.join(outside, "keep.png"), "utf8"), "keep");
});
test("managed ownership cannot be established through a junction used as the runtime root", async () => {
  const { base, home } = await fixture();
  const alias = path.join(base, "linked-runtime");
  await symlink(home, alias, process.platform === "win32" ? "junction" : "dir");
  await assert.rejects(markManagedAiHome(alias, alias), /链接/);
  const environment = new AiEnvironment(alias, alias, path.join(base, "catalog"));
  assert.equal((await environment.inspect()).cleanupSupported, false);
  await assert.rejects(environment.clear(), /链接/);
});
test("configured hidden AI leaf inside an original root is owned and can clear only its own assets", async () => {
  const base = await mkdtemp(path.join(tmpdir(), "image-finder-custom-ai-"));
  const originals = path.join(base, "originals"), catalog = path.join(base, "catalog");
  await mkdir(originals); await mkdir(catalog);
  const home = path.join(originals, ".image-finder-ai");
  assert.equal(await isOwnedAiHome(home), false);
  await markManagedAiHome(home, home);
  assert.equal(await isOwnedAiHome(home), true);
  await mkdir(path.join(home, "models"));
  await writeFile(path.join(home, "models", "temporary-model"), "model");
  await writeFile(path.join(originals, "original.png"), "original");
  const environment = new AiEnvironment(home, home, catalog);
  assert.equal((await environment.inspect([originals])).cleanupSupported, true);
  await environment.clear([originals]);
  assert.equal(await readFile(path.join(originals, "original.png"), "utf8"), "original");
  await assert.rejects(access(path.join(home, "models")));
  assert.equal(await isOwnedAiHome(home), true);
});
