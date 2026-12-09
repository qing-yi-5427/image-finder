// Run via scripts/run-node.mjs to use the Electron ABI of better-sqlite3.
// Usage: node scripts/run-node.mjs scripts/perf-enqueue.mjs <baseline dist> <candidate dist>
import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { performance } from "node:perf_hooks";

const versions = process.argv.slice(2);
assert.equal(versions.length, 2);
const count = 2000;
const ids = Array.from(
  { length: count },
  (_, i) => "00000000-0000-0000-0000-" + String(i).padStart(12, "0"),
);
const times = [[], []];
for (let round = 0; round < 4; round++) {
  for (const version of round % 2 ? [1, 0] : [0, 1]) {
    const dir = await mkdtemp(
      path.join(tmpdir(), "image-finder-perf-enqueue-"),
    );
    const priorAiHome = process.env.IMAGE_FINDER_AI_HOME;
    let service;
    try {
      process.env.IMAGE_FINDER_AI_HOME = path.join(dir, "ai-runtime");
      const { ImageFinderService } = await import(
        pathToFileURL(path.resolve(versions[version], "src/core/service.js"))
      );
      service = new ImageFinderService(dir, {
        startPaused: true,
        cachePreferenceFile: path.join(dir, "cache.json"),
      });
      const db = service.catalog.db;
      db.prepare(
        "INSERT INTO roots(id,path,created_at) VALUES('root','SYNTHETIC',0)",
      ).run();
      const insert = db.prepare(
        "INSERT INTO files(id,root_id,relative_path,bytes,mtime_ms,added_at,artwork_id) VALUES(?,'root',?,0,0,0,?)",
      );
      db.transaction(() =>
        ids.forEach((id, i) =>
          insert.run(id, i + ".jpg", String(10000 + (i % 400))),
        ),
      )();
      const start = performance.now();
      let result;
      if (version === 0) {
        const rows = await Promise.all(
          ids.map((fileId) => service.invoke("files.detail", { fileId })),
        );
        result = await service.invoke("jobs.enqueue", {
          artworkIds: [...new Set(rows.map((row) => row.artworkId))],
          priority: 10,
        });
      } else
        result = await service.invoke("jobs.enqueueFiles", {
          fileIds: ids,
          priority: 10,
        });
      const elapsed = performance.now() - start;
      assert.equal(result, 400);
      assert.deepEqual(
        db
          .prepare(
            "SELECT artwork_id FROM jobs WHERE priority=10 AND status='waiting' ORDER BY artwork_id",
          )
          .pluck()
          .all(),
        Array.from({ length: 400 }, (_, i) => String(10000 + i)),
      );
      if (round) times[version].push(elapsed);
    } finally {
      try {
        await service?.close();
      } finally {
        if (priorAiHome === undefined) delete process.env.IMAGE_FINDER_AI_HOME;
        else process.env.IMAGE_FINDER_AI_HOME = priorAiHome;
        assert.equal(path.dirname(path.resolve(dir)), path.resolve(tmpdir()));
        await rm(dir, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 });
      }
    }
  }
}
const medians = times.map((samples) => samples.sort((a, b) => a - b)[1]);
console.log(
  JSON.stringify({
    workload: "priority-enqueue-service",
    files: count,
    artworks: 400,
    baselineMs: medians[0],
    candidateMs: medians[1],
    baselineInvocations: count + 1,
    candidateInvocations: 1,
  }),
);
