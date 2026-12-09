// Run with an extracted installer's backend/node.exe and a new absolute folder.
// --check-reuse asserts zero redundant writes. --selection checks offline and legacy directory selection.
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { access, copyFile, mkdir, readFile, readdir, stat, unlink, utimes, writeFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const [folder, option, stage] = process.argv.slice(2);
if (!folder || !path.isAbsolute(folder)) throw Error("Supply a new absolute fixture directory");
const program = path.dirname(process.execPath);
const bundled = path.join(program, "ai-runtime");
const profile = path.join(folder, "profile");
const catalog = path.join(folder, "catalog");
const home = path.join(profile, "ai-runtime");
const pref = path.join(profile, "ai-location.json");
const names = ["ai-worker.py", "ai-export.py", "ai-verify.py", "ai-translation.py",
  "ai-install.mjs", "ai-download.mjs", "ai-manifest.json"];
const referenceTime = 1000000000;
const asset = name => path.join(home, name);
const moduleUrl = name => pathToFileURL(path.join(program, "dist/src", name));
const clearTimes = () => Promise.all(names.map(name => utimes(asset(name), referenceTime, referenceTime)));
const changed = async () => {
  const times = await Promise.all(names.map(name => stat(asset(name))));
  return names.filter((_, i) => times[i].mtimeMs !== referenceTime * 1000);
};

if (option === "--selection") {
  // Stub files satisfy the offline package layout probe; none are executed.
  await mkdir(folder);
  for (const key of Object.keys(process.env)) {
    if (key.toUpperCase().startsWith("IMAGE_FINDER_")) delete process.env[key];
  }
  const { openAiStorage } = await import(pathToFileURL(path.join(program, "managed-ai.mjs")));
  const { isOwnedAiHome, markManagedAiHome } = await import(moduleUrl("electron/ai-environment.js"));
  const fakeProgram = path.join(folder, "offline-package");
  const offline = path.join(fakeProgram, "ai-runtime");
  await mkdir(offline, {recursive:true});
  await mkdir(profile);
  await mkdir(catalog);
  for (const name of names) await copyFile(path.join(bundled, name), path.join(offline, name));
  for (const file of ["models/wd/model.onnx", "models/wd/selected_tags.csv", "models/semantic/image.onnx",
                      "models/semantic/text.onnx", "models/semantic/vocab.txt", "models-ready.json", "python/python.exe"]) {
    const target = path.join(offline, file);
    await mkdir(path.dirname(target), {recursive:true});
    await writeFile(target, "fixture");
  }
  await openAiStorage(fakeProgram, profile, catalog, pref, moduleUrl);
  assert.equal(process.env.IMAGE_FINDER_AI_HOME, offline);
  await assert.rejects(access(home), {code:"ENOENT"});
  const external = path.join(folder, "chosen", ".image-finder-ai");
  await mkdir(path.join(external, "models/wd"), {recursive:true});
  const model = path.join(external, "models/wd/model.onnx");
  await writeFile(model, "pre-existing private model");
  await writeFile(pref, JSON.stringify({schema:1, directory:external}));
  await openAiStorage(fakeProgram, profile, catalog, pref, moduleUrl);
  assert.equal(process.env.IMAGE_FINDER_AI_BOOTSTRAP_DISABLED, "1");
  await assert.rejects(access(path.join(external, names[0])), {code:"ENOENT"});
  delete process.env.IMAGE_FINDER_AI_BOOTSTRAP_DISABLED;
  await markManagedAiHome(external, external);
  await openAiStorage(fakeProgram, profile, catalog, pref, moduleUrl);
  assert.equal(process.env.IMAGE_FINDER_AI_HOME, external);
  assert.notEqual(process.env.IMAGE_FINDER_AI_BOOTSTRAP_DISABLED, "1");
  assert.equal(await readFile(model, "utf8"), "pre-existing private model");
  assert.equal(await readFile(path.join(external, "models/semantic/image.onnx"), "utf8"), "fixture");
  // An old default home can predate the ownership marker.
  await unlink(pref);
  await mkdir(home);
  await writeFile(asset("user-note.txt"), "keep");
  await openAiStorage(program, profile, catalog, pref, moduleUrl);
  assert.equal(process.env.IMAGE_FINDER_AI_HOME, home);
  assert(await isOwnedAiHome(home));
  assert.equal(await readFile(asset("user-note.txt"), "utf8"), "keep");
  console.log(JSON.stringify({bundledOfflineSelected:true, externalUnownedDisabled:true,
                              externalOwnedFilled:true, legacyDefaultAdopted:true, userDataPreserved:true}));
} else if (option === "--stage") {
  assert(["fresh", "warm", "repair"].includes(stage));
  assert((await stat(path.join(folder, "setup-fixture"))).isFile());
  for (const key of Object.keys(process.env)) {
    if (key.toUpperCase().startsWith("IMAGE_FINDER_")) delete process.env[key];
  }
  for (const key of ["APPDATA", "LOCALAPPDATA", "TEMP", "TMP"]) process.env[key] = path.join(folder, key);
  process.env.IMAGE_FINDER_AI_SCRIPTS = bundled;
  const { openAiStorage } = await import(pathToFileURL(path.join(program, "managed-ai.mjs")));
  const { Catalog } = await import(moduleUrl("core/catalog.js"));
  const { LocalAi } = await import(moduleUrl("core/ai.js"));
  const db = new Catalog(catalog);
  let ai;
  try {
    const started = performance.now();
    await openAiStorage(program, profile, catalog, pref, moduleUrl);
    const hostMs = performance.now() - started;
    assert.equal(process.env.IMAGE_FINDER_AI_HOME, home);
    assert.notEqual(process.env.IMAGE_FINDER_AI_BOOTSTRAP_DISABLED, "1");
    const hostChanged = await changed();
    // After the host has finished, distinguish additional writes by the service constructor.
    await clearTimes();
    const serviceStart = performance.now();
    ai = new LocalAi(db);
    const serviceMs = performance.now() - serviceStart;
    const serviceChanged = await changed();
    for (const name of names) assert.deepEqual(await readFile(asset(name)), await readFile(path.join(bundled, name)));
    console.log(JSON.stringify({stage, hostMs, serviceMs, hostChanged, serviceChanged}));
  } finally {
    if (ai) await ai.close();
    db.close();
  }
} else {
  assert(!option || option === "--check-reuse");
  await mkdir(folder);
  await writeFile(path.join(folder, "setup-fixture"), "isolated managed AI setup");
  for (const dir of [profile, catalog, ...["APPDATA", "LOCALAPPDATA", "TEMP", "TMP"].map(k => path.join(folder, k))]) {
    await mkdir(dir);
  }
  const rows = [];
  for (const stage of ["fresh", "warm", "repair"]) {
    let license;
    if (stage === "warm") {
      const dictionary = '{"fixture":"custom"}';
      await writeFile(asset("wd-translations.json"), dictionary);
      await mkdir(asset("models"));
      await writeFile(asset("models/private-fixture.txt"), "preserve");
      await clearTimes();
    }
    if (stage === "repair") {
      const bytes = await readFile(asset(names[0]));
      bytes[0] ^= 1;
      await writeFile(asset(names[0]), bytes);
      await clearTimes();
      await unlink(asset(names[1]));
      license = (await readdir(path.join(bundled, "licenses"), {withFileTypes:true})).find(e => e.isFile()).name;
      await unlink(asset(path.join("licenses", license)));
    }
    const child = spawnSync(process.execPath, [fileURLToPath(import.meta.url), folder, "--stage", stage],
      {encoding:"utf8", windowsHide:true});
    if (child.status !== 0) throw Error(child.stderr || String(child.error));
    const row = JSON.parse(child.stdout);
    if (option === "--check-reuse") {
      if (stage === "warm") assert.deepEqual(row.hostChanged, []);
      if (stage === "repair") assert.deepEqual(row.hostChanged, names.slice(0, 2));
      assert.deepEqual(row.serviceChanged, []);
    }
    if (stage !== "fresh") {
      assert.equal(await readFile(asset("wd-translations.json"), "utf8"), '{"fixture":"custom"}');
      assert.equal(await readFile(asset("models/private-fixture.txt"), "utf8"), "preserve");
    }
    if (license) assert.deepEqual(await readFile(asset(path.join("licenses", license))),
                                  await readFile(path.join(bundled, "licenses", license)));
    rows.push(row);
  }
  console.log(JSON.stringify(rows));
}
