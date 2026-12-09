import assert from "node:assert/strict";
import path from "node:path";
import { mkdir, utimes } from "node:fs/promises";
import { pathToFileURL } from "node:url";

const [target] = process.argv.slice(2);
if (!target || !path.isAbsolute(target)) throw new Error("Supply a new absolute fixture directory");
await mkdir(target); // Refuse to open or alter an existing catalog.
const program = path.dirname(process.execPath);
const catalog = path.join(target, "catalog");
const gallery = path.join(target, "images");
for (const name of Object.keys(process.env)) {
  if (name.toUpperCase().startsWith("IMAGE_FINDER_")) delete process.env[name];
}
for (const [key, name] of Object.entries({
  APPDATA: "roaming", LOCALAPPDATA: "local", TEMP: "tmp", TMP: "tmp", TMPDIR: "tmp", IMAGE_FINDER_AI_HOME: "ai",
})) {
  const dir = path.join(target, name);
  await mkdir(dir, { recursive: true });
  process.env[key] = dir;
}
process.env.IMAGE_FINDER_AI_BOOTSTRAP_DISABLED = "1";
process.env.IMAGE_FINDER_AI_SCRIPTS = path.join(program, "ai-runtime");
const { default: sharp } = await import(pathToFileURL(path.join(program, "node_modules/sharp/dist/index.cjs")));
const { ImageFinderService } = await import(pathToFileURL(path.join(program, "dist/src/core/service.js")));
await mkdir(catalog);
await mkdir(gallery);
for (let i = 0; i < 4; i++) {
  const dir = path.join(gallery, ["囍", "鱚"][i % 2]);
  await mkdir(dir, { recursive: true });
  const file = path.join(dir, `${10203040 + i}_p0.png`);
  await sharp({ create: {
    width: 96 + i, height: 64 + i, channels: 3,
    background: { r: 20 + 40 * i, g: 55, b: 100 },
  }}).png().toFile(file);
  await utimes(file, new Date(0), new Date(0));
}
const service = new ImageFinderService(catalog, { startPaused: true });
try {
  const root = await service.invoke("library.add", {directory: gallery});
  await service.invoke("library.scan", {rootId: root.id});
  await service.invoke("images.processPending", {limit: 8});
  const rows = await service.invoke("files.query", {});
  assert.equal(rows.total, 4);
  assert.equal((await service.invoke("system.stats", {})).local.images.ready, 4);
  const directories = await service.invoke("library.directories", {rootId: root.id, relativePath: ""});
  assert.deepEqual(directories.items.map(item => item.name), ["囍", "鱚"]);
  for (const name of ["\uA7F1", "s"]) await service.invoke("tags.create", {name, category: "content"});
  await service.invoke("files.favorite", {fileIds: [rows.items[0].id], favorite: true});
  console.log(JSON.stringify({catalog, files: rows.total, directoryOrder: directories.items.map(item => item.name)}));
} finally {
  await service.close();
}
