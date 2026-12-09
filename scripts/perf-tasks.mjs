import assert from "node:assert/strict";
import path from "node:path";
import { tmpdir } from "node:os";
import { mkdtemp, mkdir, rm, writeFile } from "node:fs/promises";
import { pathToFileURL } from "node:url";
import { createHash } from "node:crypto";

// Run with scripts/run-node.mjs to use the SQLite ABI shipped with Electron.
const versions = process.argv.slice(2).map((dir) => path.resolve(dir));
if (versions.length !== 2)
  throw Error("Pass baseline and candidate dist directories");
const temp = await mkdtemp(path.join(tmpdir(), "finder-queues-benchmark-"));
const originalHome = process.env.IMAGE_FINDER_AI_HOME;
const source = path.join(temp, "source"),
  home = path.join(temp, "runtime");
const samples = new Map(),
  services = [];
async function measure(name, version, operation) {
  const start = performance.now(),
    value = await operation();
  const entry = samples.get(name) || [[], []];
  entry[version].push(performance.now() - start);
  samples.set(name, entry);
  return value;
}
try {
  await mkdir(source);
  await mkdir(home);
  process.env.IMAGE_FINDER_AI_HOME = home;
  await writeFile(
    path.join(home, "wd-translations.json"),
    JSON.stringify({ tags: {} }),
  );
  for (const [version, dist] of versions.entries()) {
    const { ImageFinderService } = await import(
      pathToFileURL(path.join(dist, "src/core/service.js"))
    );
    const { LocalAi, AI_MODELS } = await import(
      pathToFileURL(path.join(dist, "src/core/ai.js"))
    );
    const service = new ImageFinderService(path.join(temp, String(version)), {
      cachePreferenceFile: path.join(temp, "cache-" + version + ".json"),
      startPaused: true,
      fetcher: async () => {
        throw Error("unexpected network access");
      },
    });
    services.push(service);
    // A deterministic encoder measures the database ranking stage independently of model hardware.
    const vector = Array(512).fill(0);
    vector[0] = 1;
    const marker = {
      format: 1,
      preprocess: "clip-rgba-white-bicubic-square224-meanstd-v2",
      files: { semantic: {} },
    };
    await mkdir(path.join(home, "models/semantic"), { recursive: true });
    await mkdir(path.join(home, "python"), { recursive: true });
    await writeFile(path.join(home, "python/python.exe"), "");
    await writeFile(path.join(home, "ai-worker.py"), "");
    for (const name of AI_MODELS.semantic.files) {
      await writeFile(path.join(home, "models/semantic", name), "");
      marker.files.semantic[name] = {
        bytes: 0,
        sha256: createHash("sha256").update("").digest("hex"),
      };
    }
    await writeFile(
      path.join(home, "models-ready.json"),
      JSON.stringify(marker),
    );
    const runtime = new LocalAi(service.catalog, {
      home,
      runtime: {
        run: async () => ({ vector, providers: [], elapsedMs: 0 }),
        close() {},
      },
    });
    await service.ai.close();
    service.ai = runtime;

    const db = service.catalog.db;
    db.prepare("INSERT INTO roots(id,path,created_at) VALUES('root',?,0)").run(
      source,
    );
    const file = db.prepare(
      "INSERT INTO files(id,root_id,relative_path,bytes,mtime_ms,added_at) VALUES(?,'root',?,42,1,?)",
    );
    const run = db.prepare(
      "INSERT INTO ai_runs VALUES(?,'semantic',?,?,ai_fingerprint(?,42,1),0,'{}',0,'[]')",
    );
    const input = db.prepare("INSERT INTO ai_inputs VALUES(?,'semantic',42,1)");
    const vec = db.prepare("INSERT INTO ai_vectors VALUES(?,?,512,?)");
    db.transaction(() => {
      for (let i = 0; i < 12000; i++) {
        const id = "f" + i,
          sub = i % 5 ? "books/" : "art/";
        file.run(id, sub + i + ".png", i);
        if (i % 3 === 0) {
          const values = new Float32Array(512);
          values[0] = i / 12000;
          values[1] = Math.sqrt(1 - values[0] ** 2);
          run.run(id, AI_MODELS.semantic.id, AI_MODELS.semantic.version, id);
          input.run(id);
          vec.run(id, AI_MODELS.semantic.version, Buffer.from(values.buffer));
        }
      }
    })();
  }
  const scope = { rootId: "root", relativePath: "", recursive: true };
  for (let round = 0; round < 5; round++) {
    const values = [];
    for (const v of round % 2 ? [1, 0] : [0, 1]) {
      const s = services[v],
        db = s.catalog.db;
      db.exec(
        "DELETE FROM danbooru_jobs; DELETE FROM sauce_jobs; DELETE FROM ai_jobs",
      );
      const bench = (name, op) => measure(name, v, op);
      const dan = await bench("enqueue Danbooru 12000", () =>
        s.invoke("danbooru.enqueue", scope),
      );
      const sauce = await bench("enqueue SauceNAO 12000", () =>
        s.invoke("sauce.enqueue", scope),
      );
      const ai = await bench("enqueue AI 12000", () =>
        s.invoke("ai.enqueue", { kind: "wd", scope: "missing" }),
      );
      assert.equal(dan.added, 12000);
      assert.equal(sauce.added, 12000);
      assert.equal(ai.enqueued, 12000);
      const overview = await bench("task overview after write", () =>
        s.invoke("tasks.overview"),
      );
      const hot = await bench("task overview repeat", () =>
        s.invoke("tasks.overview"),
      );
      assert.deepEqual(hot, overview);
      const search = { semantic: { query: "fixed" }, limit: 80 };
      const first = await bench("semantic ranking after write", () =>
        s.invoke("files.query", search),
      );
      const next = await bench("semantic ranking next page", () =>
        s.invoke("files.query", { ...search, offset: 80 }),
      );
      const queueIds = ["ai_jobs", "danbooru_jobs", "sauce_jobs"].map((table) =>
        createHash("sha256")
          .update(
            JSON.stringify(
              db
                .prepare(
                  "SELECT file_id,status FROM " + table + " ORDER BY file_id",
                )
                .all(),
            ),
          )
          .digest("hex"),
      );
      values[v] = { queueIds, overview, first, next };
      assert.equal(first.semantic.indexed, 4000);
      assert.equal(first.semantic.unindexed, 8000);
    }
    assert.deepEqual(values[0], values[1]);
  }
  // Boot both workers from byte-for-byte snapshots of the populated legacy service database.
  const hosts = [];
  const copies = versions.map((_, i) => path.join(temp, "upgrade-" + i));
  try {
    for (const [i, dist] of versions.entries()) {
      await mkdir(copies[i]);
      await services[0].catalog.db.backup(
        path.join(copies[i], "catalog.sqlite"),
      );
      const { ServiceHost } = await import(
        pathToFileURL(path.join(dist, "src/electron/service-host.js"))
      );
      hosts.push(
        new ServiceHost(copies[i], undefined, {
          startPaused: true,
          cachePreferenceFile: path.join(temp, "profile-" + i),
        }),
      );
    }
    const snapshot = async (v) => {
      if (v) return hosts[v].invoke("__taskSnapshot");
      const stats = await hosts[v].invoke("system.stats");
      const [pixiv, ai, sauce, danbooru] = await Promise.all([
        hosts[v].invoke("jobs.list", { limit: 1 }),
        hosts[v].invoke("ai.progress"),
        hosts[v].invoke("sauce.status"),
        hosts[v].invoke("danbooru.status"),
      ]);
      return {
        stats,
        pixiv: { counts: pixiv.counts, source: pixiv.source },
        ai,
        sauce,
        danbooru,
      };
    };
    await Promise.all([snapshot(0), snapshot(1)]);
    for (let i = 0; i < 5; i++) {
      const results = [];
      for (const v of i % 2 ? [1, 0] : [0, 1]) {
        const value = await measure("idle main/worker heartbeat", v, () =>
          snapshot(v),
        );
        const { at, catalogRevision, ...stats } = value.stats;
        results[v] = { ...value, stats };
      }
      assert.deepEqual(results[0], results[1]);
    }
  } finally {
    for (const host of hosts) await host.close();
  }
  const hashes = [];
  for (const [i, dist] of versions.entries()) {
    const { Catalog } = await import(
      pathToFileURL(path.join(dist, "src/core/catalog.js"))
    );
    const catalog = new Catalog(copies[i]);
    try {
      assert.equal(
        catalog.db.pragma("integrity_check", { simple: true }),
        "ok",
      );
      assert.deepEqual(catalog.db.pragma("foreign_key_check"), []);
      const hash = createHash("sha256");
      for (const row of catalog.db
        .prepare(
          "SELECT file_id,vector FROM ai_vectors ORDER BY file_id,model_version",
        )
        .iterate()) {
        hash.update(row.file_id).update(row.vector);
      }
      hashes.push(hash.digest("hex"));
    } finally {
      catalog.close();
    }
  }
  assert.equal(hashes[0], hashes[1]);
  const median = (a) => [...a].sort((x, y) => x - y)[Math.floor(a.length / 2)];
  for (const [name, pair] of samples)
    console.log(
      JSON.stringify({
        name,
        baselineMs: median(pair[0]),
        candidateMs: median(pair[1]),
        repeats: 5,
      }),
    );
} finally {
  for (const service of services) await service.close();
  if (originalHome === undefined) delete process.env.IMAGE_FINDER_AI_HOME;
  else process.env.IMAGE_FINDER_AI_HOME = originalHome;
  await rm(temp, { recursive: true, force: true });
}
