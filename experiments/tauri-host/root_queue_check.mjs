// Run with the node.exe in an extracted installer's backend and a new private directory.
import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { mkdir } from "node:fs/promises";
import path from "node:path";
import { pathToFileURL } from "node:url";

const [output, ...sizes] = process.argv.slice(2);
if (!output || !path.isAbsolute(output) || !sizes.length) throw Error("Supply a new absolute directory and root counts");
await mkdir(output);
for (const key of Object.keys(process.env)) {
  if (key.toUpperCase().startsWith("IMAGE_FINDER_")) delete process.env[key];
}
for (const key of ["APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "IMAGE_FINDER_AI_HOME"]) {
  process.env[key] = path.join(output, key);
  await mkdir(process.env[key]);
}
process.env.IMAGE_FINDER_AI_BOOTSTRAP_DISABLED = "1";
const serviceModule = path.join(path.dirname(process.execPath), "dist/src/core/service.js");
const { ImageFinderService } = await import(pathToFileURL(serviceModule));

for (const size of sizes.map(Number)) {
  assert(Number.isSafeInteger(size) && size >= 1 && size <= 2000);
  const data = path.join(output, String(size));
  await mkdir(data);
  const service = new ImageFinderService(data, {startPaused: true});
  try {
    const catalog = service.catalog;
    const insert = catalog.db.prepare("INSERT INTO roots(id,path,created_at) VALUES (?,?,?)");
    catalog.db.transaction(() => {
      for (let i = 0; i < size; i++) insert.run(randomUUID(), path.join(output, "images", String(i)), i);
    })();
    const ids = catalog.roots().map(root => root.id);
    // For larger queues keep one cancelled root out of both passes.
    if (size > 1) catalog.db.prepare("INSERT INTO local_cancelled_roots VALUES (?)").run(ids.pop());
    const revisions = catalog.db.prepare("SELECT total_changes() AS n");
    for (const state of ["empty", "already-queued"]) {
      const changes = revisions.get().n;
      const start = performance.now();
      await service.local.start({watch: false});
      const elapsed = performance.now() - start;
      const writes = revisions.get().n - changes;
      const durable = JSON.parse(catalog.db.prepare("SELECT value FROM local_state WHERE key='tasks'").get().value);
      assert.deepEqual(durable.pendingRoots, ids);
      assert.deepEqual(service.local.status().pendingRoots, ids);
      assert(durable.scanPaused && durable.imagesPaused);
      console.log(JSON.stringify({roots: size, state, queued: ids.length, writes, ms: +elapsed.toFixed(3)}));
    }
  } finally {
    await service.close();
  }
}
