// node scripts/run-node.mjs scripts/perf-ingestion.mjs <baseline-dist> [candidate-dist]
// Generates its own originals and databases, runs three interleaved pairs, and removes them.
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import {
  mkdir,
  mkdtemp,
  readFile,
  readdir,
  rm,
  utimes,
  writeFile,
} from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import { pathToFileURL } from "node:url";
import sharp from "sharp";

const [baseline, candidate = "dist"] = process.argv.slice(2);
if (!baseline) throw Error("Pass a built baseline dist directory");
const parent = path.resolve(tmpdir());
const fixture = await mkdtemp(path.join(parent, "finder-ingestion-bench-"));
const source = path.join(fixture, "source"),
  photos = path.join(fixture, "photos");
const folderCount = 48,
  perFolder = 64,
  extraRows = 36000,
  photoCount = 24;
const cacheRows = 32000,
  diskKeys = 384,
  keepKeys = 64;
const records = new Map();
let expectedPhotos;

async function load(build) {
  const core = path.resolve(build, "src/core");
  const result = {};
  for (const name of [
    "auto-new-images",
    "catalog",
    "directories",
    "filesystem",
    "images",
    "local-tasks",
  ]) {
    Object.assign(
      result,
      await import(pathToFileURL(path.join(core, name + ".js")).href),
    );
  }
  return result;
}

async function measure(version, name, operation, repeats = 1) {
  const start = performance.now();
  let result;
  for (let i = 0; i < repeats; i++) result = await operation(i);
  const samples = records.get(name) ?? [[], []];
  samples[version].push((performance.now() - start) / repeats);
  records.set(name, samples);
  return result;
}

async function generateOriginals() {
  await mkdir(source);
  for (let d = 0; d < folderCount; d++) {
    const folder = path.join(source, "album-" + d);
    await mkdir(folder);
    await Promise.all(
      Array.from({ length: perFolder }, (_, i) =>
        writeFile(
          path.join(folder, 123456789 + d * perFolder + i + "_p0.jpg"),
          "scan fixture",
        ),
      ),
    );
  }
  await mkdir(photos);
  const epoch = new Date("2026-01-01T00:00:00Z");
  for (let i = 0; i < photoCount; i++) {
    const width = [800, 1600, 320, 720][i % 4],
      height = (width * 3) / 4;
    const pixels = Buffer.alloc(width * height * 3);
    for (let y = 0; y < height; y++) {
      for (let x = 0; x < width; x++) {
        const offset = (y * width + x) * 3;
        pixels[offset] = (x ^ y) % 256;
        pixels[offset + 1] = (y + (x >> 3)) % 256;
        pixels[offset + 2] = (x + y * 3 + i) % 256;
      }
    }
    const file = path.join(photos, String(i).padStart(3, "0") + ".jpg");
    await sharp(pixels, { raw: { width, height, channels: 3 } })
      .jpeg({ quality: 87 })
      .toFile(file);
    await utimes(file, epoch, epoch);
  }
}

async function scanAndBrowse(m, version, directory) {
  const c = new m.Catalog(directory);
  const auto = new m.AutoNewImages(c, {
    startTimer: false,
    canProcess: () => false,
  });
  const scanner = new m.Scanner(c, {
    observed: (...args) => auto.observed(...args),
    scanned: (...args) => auto.scanned(...args),
  });
  try {
    const root = c.addRoot(source);
    const count = folderCount * perFolder;
    for (const name of ["first scan", "unchanged scan"]) {
      const result = await measure(version, name, () => scanner.scan(root.id));
      assert.equal(result.added, name === "first scan" ? count : 0);
      assert.equal(result.discovered, count);
      assert.equal(result.changed, 0);
      assert.equal(result.missing, 0);
      assert.deepEqual(result.errors, []);
    }
    const insert = c.db.prepare(
      "INSERT INTO files(id,root_id,relative_path,bytes,mtime_ms,added_at) VALUES(?,?,?,1,1,1)",
    );
    c.db.transaction(() => {
      for (let i = 0; i < extraRows; i++)
        insert.run(
          "extra-" + i,
          root.id,
          path.join("album-" + (i % folderCount), "nested", i + ".png"),
        );
    })();
    const tasks = new m.LocalTasks(
      c,
      scanner,
      new m.ImageProcessor(c, directory),
    );
    try {
      const expected = { pending: count + extraRows, ready: 0, failed: 0 };
      assert.deepEqual(tasks.status().images, expected);
      await measure(
        version,
        "status poll",
        () => assert.deepEqual(tasks.status().images, expected),
        15,
      );
      const page = (offset) => m.directories(c, root.id, "", offset, 5);
      const cold = await measure(version, "first directory page", () =>
        page(0),
      );
      assert.equal(cold.total, folderCount);
      await measure(
        version,
        "subsequent directory page",
        async (offset) => {
          const result = await page(offset);
          assert.equal(result.total, folderCount);
          assert.deepEqual(
            result.items.map((row) => [
              row.name,
              row.imageCount,
              row.hasChildren,
            ]),
            Array.from({ length: 5 }, (_, i) => [
              "album-" + (offset + i),
              perFolder + extraRows / folderCount,
              true,
            ]),
          );
        },
        12,
      );
    } finally {
      await tasks.close();
    }
  } finally {
    await auto.close();
    c.close();
  }
}

async function thumbnailBatch(m, version, directory, bulk) {
  const c = new m.Catalog(directory);
  try {
    const root = c.addRoot(photos),
      processor = new m.ImageProcessor(c, directory);
    assert.equal((await new m.Scanner(c).scan(root.id)).added, photoCount);
    if (bulk) {
      const result = await measure(version, "queued thumbnails", () =>
        processor.processPending({ limit: 25 }),
      );
      assert.deepEqual(result, { processed: photoCount, failed: 0 });
    } else {
      const ids = c.db
        .prepare("SELECT id FROM files ORDER BY relative_path")
        .pluck()
        .all();
      await measure(version, "serial thumbnails", async () => {
        for (const id of ids) await processor.process(id);
      });
    }
    const rows = c.db
      .prepare(
        "SELECT f.relative_path,f.width,f.height,f.format,f.thumbnail_key,z.palette_json,z.brightness,z.saturation,z.warmth FROM files f JOIN features z ON z.file_id=f.id ORDER BY f.relative_path",
      )
      .all();
    assert.equal(rows.length, photoCount);
    for (const row of rows) {
      const data = await readFile(
        path.join(c.cacheDirectory, row.thumbnail_key),
      );
      row.thumbnail_key = createHash("sha256").update(data).digest("hex");
    }
    if (!expectedPhotos) expectedPhotos = rows;
    else assert.deepEqual(rows, expectedPhotos);
  } finally {
    c.close();
    sharp.cache(false);
  }
}

async function trimAndIdle(m, version, directory) {
  const c = new m.Catalog(directory);
  try {
    const processor = new m.ImageProcessor(c, directory),
      root = c.addRoot(photos);
    const key = (i) => i.toString(16).padStart(64, "0") + ".webp";
    const insert = c.db.prepare(
      "INSERT INTO files(id,root_id,relative_path,bytes,mtime_ms,added_at,thumbnail_key,cache_evicted,feature_version) VALUES(?,?,?,1,1,1,?,?,?)",
    );
    c.db.transaction(() => {
      for (let i = 0; i < cacheRows; i++)
        insert.run(
          "id" + i,
          root.id,
          i + ".jpg",
          i < diskKeys ? key(i) : null,
          i < diskKeys ? 0 : 1,
          m.ALGORITHM_VERSION,
        );
    })();
    await mkdir(c.cacheDirectory, { recursive: true });
    for (let i = 0; i < diskKeys; i += 32) {
      await Promise.all(
        Array.from({ length: 32 }, async (_, j) => {
          const file = path.join(c.cacheDirectory, key(i + j)),
            age = new Date(1700000000000 + (i + j) * 1000);
          await writeFile(file, Buffer.alloc(128));
          await utimes(file, age, age);
        }),
      );
    }
    await measure(
      version,
      "empty image queue",
      async () => {
        assert.deepEqual(await processor.processPending({ limit: 25 }), {
          processed: 0,
          failed: 0,
        });
      },
      6,
    );
    const trim = await measure(version, "cache eviction", () =>
      processor.trimCache(keepKeys * 128),
    );
    assert.deepEqual(trim, {
      removed: diskKeys - keepKeys,
      bytes: (diskKeys - keepKeys) * 128,
      remainingBytes: keepKeys * 128,
    });
    const retained = Array.from({ length: keepKeys }, (_, i) =>
      key(diskKeys - keepKeys + i),
    );
    assert.deepEqual((await readdir(c.cacheDirectory)).sort(), retained);
    assert.deepEqual(
      c.db
        .prepare(
          "SELECT thumbnail_key FROM files WHERE thumbnail_key IS NOT NULL ORDER BY thumbnail_key",
        )
        .pluck()
        .all(),
      retained,
    );
  } finally {
    c.close();
  }
}

try {
  const modules = [await load(baseline), await load(candidate)];
  for (const side of [1, 2, 3, 4, 127, 128]) {
    const data = Buffer.alloc(side * side * 4);
    for (let i = 0; i < data.length; i++)
      data[i] = (i * 49157 + (i >> 4) * 67) % 256;
    assert.deepEqual(
      modules[0].analyzePixels(data, 4),
      modules[1].analyzePixels(data, 4),
    );
  }
  for (let i = 0; i < 0xffffff; i += 9973) {
    const color = "#" + i.toString(16).padStart(6, "0");
    assert.deepEqual(modules[0].hexToLab(color), modules[1].hexToLab(color));
  }
  await generateOriginals();
  const order = [0, 1, 1, 0, 0, 1];
  for (const [i, version] of order.entries()) {
    const m = modules[version],
      target = (name) => path.join(fixture, name + "-" + i);
    await scanAndBrowse(m, version, target("scan"));
    await thumbnailBatch(m, version, target("serial"), false);
    await thumbnailBatch(m, version, target("batch"), true);
    await trimAndIdle(m, version, target("cache"));
  }
  const median = (list) =>
    [...list].sort((a, b) => a - b)[Math.floor(list.length / 2)];
  const result = Object.fromEntries(
    [...records].map(([name, pair]) => {
      const [before, after] = pair.map(median);
      return [
        name,
        { baselineMs: before, candidateMs: after, speedup: before / after },
      ];
    }),
  );
  console.log(
    JSON.stringify(
      {
        originals: folderCount * perFolder,
        directoryRows: folderCount * perFolder + extraRows,
        photoCount,
        cacheRows,
        diskKeys,
        keepKeys,
        medians: result,
      },
      null,
      2,
    ),
  );
} finally {
  sharp.cache(false);
  if (
    path.dirname(fixture) !== parent ||
    !path.basename(fixture).startsWith("finder-ingestion-bench-")
  )
    throw Error("Unexpected benchmark directory");
  await rm(fixture, {
    recursive: true,
    force: true,
    maxRetries: 10,
    retryDelay: 100,
  });
}
