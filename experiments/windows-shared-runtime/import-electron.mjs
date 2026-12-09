import path from "node:path";
import { createHash } from "node:crypto";
import { spawnSync } from "node:child_process";
import { constants, createReadStream } from "node:fs";
import { copyFile, lstat, mkdir, mkdtemp, readFile, readdir, realpath, rename, rm, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { parseArgs } from "node:util";
import { pathToFileURL } from "node:url";

const { values } = parseArgs({ options: {
  source: {type: "string"}, catalog: {type: "string"}, destination: {type: "string"},
  "use-default-electron-profile": {type: "boolean"}, "skip-cache": {type: "boolean"}, "skip-ai": {type: "boolean"},
}});
const program = path.dirname(process.execPath);
const require = createRequire(path.join(program, "package.json"));
const Database = require("better-sqlite3");
const marker = "electron-import.json";
const observed = new Map();
const thumbnail = /^[0-9a-f]{64}\.webp$/;
const aiFiles = new Set(["python", "models", "licenses", "ai-worker.py", "ai-export.py", "ai-verify.py",
  "ai-translation.py", "ai-install.mjs", "ai-download.mjs", "ai-manifest.json", "wd-translations.json",
  "models-ready.json", "install-status.json", "python-embed.zip", "pip.whl", ".image-finder-managed.json"]);
const isInside = (a, b) => {
  const part = path.relative(a, b);
  return part === "" || (part !== ".." && !part.startsWith(".." + path.sep) && !path.isAbsolute(part));
};
function separate(a, b) {
  if (isInside(a, b) || isInside(b, a)) throw Error("迁移目录不能与旧配置、图库、缓存或 AI 目录互相包含。");
}
function absolute(s) {
  if (!s || !path.isAbsolute(s)) throw Error("请提供绝对路径。");
  return path.resolve(s);
}
async function info(file) {
  try { return await lstat(file, {bigint: true}); }
  catch (error) { if (error.code === "ENOENT") return null; throw error; }
}
function signature(s) { return s ? [s.dev, s.ino, s.size, s.mtimeNs, s.ctimeNs].join(":") : "missing"; }
async function watch(file) {
  const s = await info(file);
  const sig = signature(s);
  if (observed.has(file) && observed.get(file) !== sig) throw Error("读取期间旧配置发生变化，请关闭旧版后重试。");
  observed.set(file, sig);
  if (s?.isSymbolicLink()) throw Error("所选数据含链接，已停止迁移。");
  return s;
}
async function hash(file) {
  const digest = createHash("sha256");
  for await (const part of createReadStream(file)) digest.update(part);
  return digest.digest("hex");
}
async function copy(source, to) {
  const entry = await watch(source);
  if (!entry?.isFile()) throw Error("旧配置中的文件已丢失或类型有误。");
  await copyFile(source, to, constants.COPYFILE_EXCL);
  if (await hash(source) !== await hash(to)) throw Error("迁移副本校验失败。");
  await watch(source);
}
async function tree(source, to, include = () => true) {
  if (!(await watch(source))?.isDirectory()) throw Error("配置的资源目录不可用。");
  await mkdir(to, {recursive: true});
  for (const entry of await readdir(source, {withFileTypes: true})) {
    if (!include(entry.name)) continue;
    const from = path.join(source, entry.name), target = path.join(to, entry.name);
    if (entry.isDirectory() && !entry.isSymbolicLink()) await tree(from, target);
    else await copy(from, target);
  }
}
async function preference(profile, file, basename, fallback) {
  const name = path.join(profile, file);
  if (!await watch(name)) return {directory: fallback, custom: false};
  const value = JSON.parse(await readFile(name, "utf8"));
  if (value.schema !== 1 || typeof value.directory !== "string" ||
      !path.isAbsolute(value.directory) || path.basename(value.directory).toLowerCase() !== basename) {
    throw Error(`旧版 ${file} 格式无法识别。`);
  }
  return {directory: path.resolve(value.directory), custom: true};
}
async function sameImport(destination, request) {
  if (!(await info(destination))?.isDirectory()) return false;
  let previous;
  try { previous = JSON.parse(await readFile(path.join(destination, marker), "utf8")); }
  catch (error) { if (error.code === "ENOENT") return false; throw error; }
  const db = await info(path.join(destination, "catalog", "catalog.sqlite"));
  return previous?.schema === 1 && db?.isFile() &&
    Object.entries(request).every(([k, v]) => previous[k] === v);
}
async function displayPreferences(source, profile) {
  if (!await watch(path.join(source, "Local Storage"))) return;
  const store = path.join(source, "Local Storage", "leveldb");
  if (!await watch(store)) return;
  if (!await watch(path.join(store, "CURRENT"))) return;
  for (const name of await readdir(store)) {
    if (/^(?:MANIFEST-\d+|\d+\.(?:log|ldb|sst))$/.test(name)) await watch(path.join(store, name));
  }
  const host = path.resolve(program, "..", "image-finder-tauri-probe.exe");
  const result = spawnSync(host, ["--read-electron-ui", store], {encoding: "utf8", windowsHide: true});
  if (result.error || result.status !== 0) throw Error("无法读取旧版的显示偏好，请关闭旧版后重试。");
  const settings = JSON.parse(result.stdout);
  await writeFile(path.join(profile, "imported-display.json"), JSON.stringify(settings), {flag: "wx"});
}
async function copyCache(location, catalog, target) {
  await mkdir(target);
  if (!location) return;
  const {directory, custom} = location;
  const current = await watch(directory);
  if (custom && !current) throw Error("旧版缓存不可用，请重新连接，或显式选择 --skip-cache。");
  // Older catalogs can have thumbnails under catalog/thumbnails before a
  // profile cache was first selected. The configured copy takes precedence.
  for (const from of new Set([directory, path.join(catalog, "thumbnails")])) {
    const s = await watch(from);
    if (!s) continue;
    if (!s.isDirectory()) throw Error("缓存目录格式错误。");
    for (const name of await readdir(from)) {
      if (thumbnail.test(name) && !await info(path.join(target, name))) await copy(path.join(from, name), path.join(target, name));
    }
  }
}
async function copyAi(location, target) {
  if (!location) return;
  const {directory, custom} = location;
  if (!await watch(directory)) {
    if (custom) throw Error("旧版 AI 环境不可用，请重新连接，或显式选择 --skip-ai。");
    return;
  }
  if (custom) {
    const ownership = path.join(directory, ".image-finder-managed.json");
    if (!(await watch(ownership))?.isFile() ||
        await readFile(ownership, "utf8") !== '{"appId":"local.imagefinder.app","schema":1}\n') {
      throw Error("旧版外置 AI 目录缺少有效的管理标记。");
    }
  }
  await tree(directory, target, name => aiFiles.has(name));
}
async function snapshotCatalog(catalog, dest, temporary) {
  // Inspect original-image roots on a recovered *copy*, before creating a
  // destination sibling. A destination under a library root must fail without
  // creating and removing files inside that library.
  const scratch = await mkdtemp(path.join(temporary, "image-finder-sqlite-"));
  try {
    await watch(catalog);
    const database = "catalog.sqlite";
    await copy(path.join(catalog, database), path.join(scratch, database));
    for (const suffix of ["-wal", "-journal"]) {
      const name = database + suffix;
      if (await watch(path.join(catalog, name))) await copy(path.join(catalog, name), path.join(scratch, name));
    }
    const db = new Database(path.join(scratch, database), {fileMustExist: true});
    try {
      if (db.pragma("quick_check", {simple: true}) !== "ok" || db.pragma("foreign_key_check").length) {
        throw Error("旧索引副本未通过 SQLite 完整性检查。");
      }
      for (const {path: original} of db.prepare("SELECT path FROM roots").iterate()) {
        const resolved = await realpath(original).catch(() => path.resolve(original));
        separate(resolved, dest);
      }
      db.pragma("wal_checkpoint(TRUNCATE)");
    } finally { db.close(); }
    return scratch;
  } catch (error) {
    await rm(scratch, {recursive: true, force: true});
    throw error;
  }
}
async function migrate() {
  if (Boolean(values.source) === Boolean(values["use-default-electron-profile"])) {
    throw Error("请显式指定 --source <旧版配置目录>，或 --use-default-electron-profile；目标可用 --destination 指定。");
  }
  const source = await realpath(absolute(values.source ?? path.join(process.env.APPDATA, "image-finder")));
  const catalog = await realpath(absolute(values.catalog ?? path.join(source, "catalog")));
  const selected = absolute(values.destination ?? process.env.IMAGE_FINDER_PROBE_DATA ?? path.join(process.env.LOCALAPPDATA, "Image Finder Tauri Probe"));
  const dest = path.join(await realpath(path.dirname(selected)), path.basename(selected));
  separate(source, dest);
  separate(catalog, dest);
  const request = {source, catalog, skipCache: Boolean(values["skip-cache"]), skipAi: Boolean(values["skip-ai"])};
  if (await info(dest)) {
    if (await sameImport(dest, request)) return {destination: dest, alreadyImported: true};
    throw Error("目标已存在且不属于本次导入，请选择一个新的数据目录。");
  }
  const cacheLocation = values["skip-cache"] ? null : await preference(source, "cache-location.json", ".image-finder-cache", path.join(source, ".image-finder-cache"));
  const aiLocation = values["skip-ai"] ? null : await preference(source, "ai-location.json", ".image-finder-ai", path.join(source, "ai-runtime"));
  const temporary = await realpath(tmpdir());
  for (const input of [source, catalog, cacheLocation?.directory, aiLocation?.directory].filter(Boolean)) {
    const resolved = await realpath(input).catch(() => input);
    if (isInside(resolved, temporary)) throw Error("临时目录位于旧配置、索引、缓存或 AI 环境中，请选择独立的 TEMP 位置。");
    separate(resolved, dest);
  }
  const snapshot = await snapshotCatalog(catalog, dest, temporary);
  let staging;
  try {
    staging = await mkdtemp(path.join(path.dirname(dest), ".image-finder-import-"));
    const dbDir = path.join(staging, "catalog"), profile = path.join(staging, "profile");
    await mkdir(dbDir); await mkdir(profile);
    for (const name of await readdir(snapshot)) {
      const from = path.join(snapshot, name), to = path.join(dbDir, name);
      try { await rename(from, to); }
      catch (error) {
        if (error.code !== "EXDEV") throw error;
        await copyFile(from, to, constants.COPYFILE_EXCL);
        if (await hash(from) !== await hash(to)) throw Error("跨盘数据库副本校验失败。");
      }
    }
    const backups = path.join(catalog, "backups");
    if (await watch(backups)) {
      await mkdir(path.join(dbDir, "backups"));
      for (const name of await readdir(backups)) {
        if (/^before-dot-directories-.*\.sqlite$/.test(name)) await copy(path.join(backups, name), path.join(dbDir, "backups", name));
      }
    }
    const proxyFile = path.join(catalog, "network.json");
    if (await watch(proxyFile)) {
      const {validateProxySettings} = await import(pathToFileURL(path.join(program, "dist/src/core/network-contract.js")));
      const proxy = JSON.parse(await readFile(proxyFile, "utf8"));
      validateProxySettings(proxy);
      await writeFile(path.join(dbDir, "network.json"), JSON.stringify(proxy), {flag: "wx"});
    }
    const power = path.join(source, "task-power.json");
    if (await watch(power)) {
      const {enabled} = JSON.parse(await readFile(power, "utf8"));
      if (typeof enabled !== "boolean") throw Error("旧版防休眠设置格式无法识别。");
      await writeFile(path.join(profile, "task-power.json"), JSON.stringify({enabled}), {flag: "wx"});
    }
    const cache = path.join(profile, ".image-finder-cache");
    await copyCache(cacheLocation, catalog, cache);
    await copyAi(aiLocation, path.join(profile, "ai-runtime"));
    await displayPreferences(source, profile);
    const db = new Database(path.join(dbDir, "catalog.sqlite"), {fileMustExist: true});
    let queued;
    try {
      db.exec("CREATE TEMP TABLE copied_thumbnails (name TEXT PRIMARY KEY) WITHOUT ROWID");
      const add = db.prepare("INSERT INTO copied_thumbnails VALUES (?)");
      const keys = (await readdir(cache)).filter(k => thumbnail.test(k));
      db.transaction(() => { for (const key of keys) add.run(key); })();
      queued = db.prepare("UPDATE files SET thumbnail_key=NULL, cache_evicted=0 WHERE thumbnail_key IS NOT NULL AND thumbnail_key NOT IN (SELECT name FROM copied_thumbnails)").run().changes;
      db.pragma("wal_checkpoint(TRUNCATE)");
    } finally { db.close(); }
    for (const [name, sig] of observed) {
      if (signature(await info(name)) !== sig) throw Error("复制期间旧版数据发生变化，已取消，请关闭旧版后重试。");
    }
    await writeFile(path.join(staging, marker), JSON.stringify({schema: 1, ...request, queuedThumbnails: queued}), {flag: "wx"});
    try { await rename(staging, dest); }
    catch (error) {
      if (await sameImport(dest, request)) return {destination: dest, alreadyImported: true};
      throw error;
    }
    return {destination: dest, queuedThumbnails: queued, alreadyImported: false};
  } finally {
    // This is the private unique sibling created by mkdtemp above. A successful
    // atomic publication removed its old name.
    try {
      if (staging) await rm(staging, {recursive: true, force: true});
    } finally { await rm(snapshot, {recursive: true, force: true}); }
  }
}
try { console.log(JSON.stringify(await migrate())); }
catch (error) { console.error(error.message); process.exitCode = 1; }
