import assert from "node:assert/strict";
import path from "node:path";
import { copyFile, mkdir, utimes } from "node:fs/promises";
import { pathToFileURL } from "node:url";

const [target, preset] = process.argv.slice(2);
if (!target || !path.isAbsolute(target)) throw new Error("Supply a new absolute fixture directory");
const counts = new Map([[undefined, 4], ["--large", 4], ["--large-walk", 12], ["--cards", 240], ["--scroll", 120]]);
if (!counts.has(preset)) throw new Error("Unknown fixture preset");
const large = preset === "--large" || preset === "--large-walk";
const fileCount = counts.get(preset);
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
for (let i = 0; i < fileCount; i++) {
  const dir = path.join(gallery, ["囍", "鱚"][i % 2]);
  await mkdir(dir, { recursive: true });
  const extension = large && i % 2 === 0 ? "jpg" : "png";
  const file = path.join(dir, `${10203040 + i}_p0.${extension}`);
  if (i >= 4 && preset !== "--scroll") {
    // Independent catalog IDs/files with equal input costs over a longer walk.
    await copyFile(path.join(dir, `${10203040 + i % 4}_p0.${extension}`), file);
  } else if (large || preset === "--scroll") {
    // The scroll fixture needs 120 distinct file contents and cache keys.
    const [width, height] = large
      ? [[6048, 4032], [4096, 3072], [5760, 3840], [4096, 4096]][i]
      : [224 + (i % 5) * 32, 192 + (i % 3) * 32];
    const pixels = Buffer.allocUnsafe(width * height * 3);
    // Deterministic high-entropy input keeps both compressed I/O and decode costs measurable.
    let state = 0x1234abcd + i;
    for (let offset = 0; offset < pixels.length; offset += 4) {
      state ^= state << 13;
      state ^= state >>> 17;
      state ^= state << 5;
      pixels.writeUInt32LE(state >>> 0, offset);
    }
    const image = sharp(pixels, {raw: {width, height, channels: 3}});
    if (extension === "jpg") await image.jpeg({quality: 90}).toFile(file);
    else await image.png({compressionLevel: 1}).toFile(file);
  } else {
    await sharp({ create: {
      width: 96 + i, height: 64 + i, channels: 3,
      background: { r: 20 + 40 * i, g: 55, b: 100 },
    }}).png().toFile(file);
  }
  await utimes(file, new Date(0), new Date(0));
}
const service = new ImageFinderService(catalog, { startPaused: true });
try {
  const profile = path.join(target, "profile");
  await mkdir(profile);
  const directory = path.join(profile, ".image-finder-cache");
  const cache = await service.invoke("cache.initialize", {directory});
  assert.equal(path.resolve(cache.directory).toLowerCase(), directory.toLowerCase());
  const root = await service.invoke("library.add", {directory: gallery});
  await service.invoke("library.scan", {rootId: root.id});
  await service.invoke("images.processPending", {limit: fileCount * 2});
  const rows = await service.invoke("files.query", {});
  assert.equal(rows.total, fileCount);
  assert.equal((await service.invoke("system.stats", {})).local.images.ready, fileCount);
  const directories = await service.invoke("library.directories", {rootId: root.id, relativePath: ""});
  assert.deepEqual(directories.items.map(item => item.name), ["囍", "鱚"]);
  for (const name of ["\uA7F1", "s"]) await service.invoke("tags.create", {name, category: "content"});
  await service.invoke("files.favorite", {fileIds: [rows.items[0].id], favorite: true});
  console.log(JSON.stringify({catalog, files: rows.total, directoryOrder: directories.items.map(item => item.name)}));
} finally {
  await service.close();
}
