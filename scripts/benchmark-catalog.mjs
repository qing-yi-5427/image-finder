// Run after building. Optionally pass another built dist directory to verify paired results.
// node scripts/run-node.mjs scripts/benchmark-catalog.mjs [baseline-dist]
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import {
  copyFileSync,
  mkdirSync,
  mkdtempSync,
  rmSync,
  statSync,
} from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { performance } from "node:perf_hooks";
import { pathToFileURL } from "node:url";
import { Catalog } from "../dist/src/core/catalog.js";

const files = 30000;
const tags = 12000;
const root = mkdtempSync(path.join(tmpdir(), "finder-benchmark-catalog-"));
const median = (samples) =>
  [...samples].sort((a, b) => a - b)[Math.floor(samples.length / 2)];
const ms = (number) => Math.round(number * 1000) / 1000;
const canonical = (value) =>
  Array.isArray(value)
    ? value.map(canonical)
    : value !== null && typeof value === "object"
      ? Object.fromEntries(
          Object.keys(value)
            .sort()
            .map((key) => [key, canonical(value[key])]),
        )
      : value;
const digest = (value) =>
  createHash("sha256")
    .update(JSON.stringify(canonical(value)))
    .digest("hex");

function seed(db) {
  db.transaction(() => {
    db.exec(
      "INSERT INTO roots(id,path,created_at) VALUES('r','G:/fictional-library',1),('hidden','G:/.not-visible',2)",
    );
    const tag = db.prepare("INSERT INTO tags VALUES(?,?,'content')");
    const alias = db.prepare("INSERT INTO tag_aliases VALUES(?,?,?)");
    for (let i = 0; i < tags; i++) {
      tag.run("t" + i, "Tag " + i);
      alias.run("tag " + i, "Tag " + i, "t" + i);
    }
    const creator = db.prepare("INSERT INTO creators VALUES(?,?)");
    const artwork = db.prepare("INSERT INTO artworks VALUES(?,?,?,4,NULL,1)");
    const assoc = db.prepare("INSERT INTO artwork_tags VALUES(?,?,?,NULL)");
    const file =
      db.prepare(`INSERT INTO files(id,root_id,relative_path,bytes,mtime_ms,added_at,
      artwork_id,width,height,format,favorite,rating,missing) VALUES(?,?,?,123,1,?,?,?,?,'jpeg',?,?,?)`);
    const feature = db.prepare(
      "INSERT INTO features VALUES(?,?,0.5,0.5,'neutral','lab')",
    );
    for (let i = 0; i < 300; i++) creator.run("c" + i, "Creator " + i);
    for (let i = 0; i < files; i++) {
      const a = Math.floor(i / 4),
        aid = "w" + a;
      if (i % 4 === 0) {
        artwork.run(aid, "Artwork " + a, "c" + (a % 300));
        assoc.run(aid, "t" + (a % tags), "Tag " + (a % tags));
      }
      const relativePath =
        (i % 199 === 0 ? ".hidden/" : "") +
        "folder" +
        (i % 120) +
        "/image_" +
        i +
        ".jpg";
      file.run(
        "f" + i,
        i % 337 === 0 ? "hidden" : "r",
        relativePath,
        files - i,
        i % 5 === 0 ? null : aid,
        600 + (i % 200),
        600 + ((i * 7) % 1024),
        +(i % 89 === 0),
        i % 6,
        +(i % 997 === 0),
      );
      if (i % 3 === 0)
        feature.run(
          "f" + i,
          JSON.stringify([
            {
              hex: "#" + ((i * 2221) % 0xffffff).toString(16).padStart(6, "0"),
              weight: 1,
            },
          ]),
        );
    }
  })();
}

function workload(catalog, name) {
  const dir = path.join(root, name);
  const c = new catalog(dir);
  try {
    const start = performance.now();
    seed(c.db);
    const seedMs = ms(performance.now() - start);
    const dbBytes =
      c.db.pragma("page_size", { simple: true }) *
      c.db.pragma("page_count", { simple: true });
    const page = (filter, options = {}) =>
      c.query({ filter, limit: 80, ...options });
    const selected = Array.from({ length: 100 }, (_, i) => "f" + (i + 1));
    const scenarios = {
      gallery: () => page({ missing: false }),
      deep: () => page({ missing: false }, { offset: 8000 }),
      name: () => page({ missing: false }, { sort: "name" }),
      rating: () => page({ missing: false }, { sort: "rating_desc" }),
      pixels: () => page({ missing: false }, { sort: "pixels_desc" }),
      stack: () => page({ missing: false }, { stackArtworks: true }),
      tag: () => page({ tags: [{ ids: ["t649"] }] }),
      text: () => page({ text: "image_26845" }),
      directory: () =>
        page({ directory: { rootId: "r", relativePath: "folder41" } }),
      favorite: () => page({ favorite: true }),
      detail: () => c.detail("f102"),
      authors: () => c.authors("", 0, 40),
      tags: () => c.tags("", 0, 50),
      stats: () => c.stats(),
      bulk: () => c.setRating(selected, 3),
      organizeUndo: () => {
        const { undoId } = c.applyOrganization({
          fileIds: selected,
          favorite: true,
          rating: 5,
          tags: [{ tagId: "t33", mode: "add" }],
        });
        c.undoOrganization(undoId);
        return c.db
          .prepare(
            "SELECT id,favorite,rating FROM files WHERE id IN (SELECT value FROM json_each(?)) ORDER BY id",
          )
          .all(JSON.stringify(selected));
      },
    };
    const cases = measure(scenarios);
    return { files, tags, seedMs, dbBytes, cases };
  } finally {
    c.close();
  }
}

function measure(scenarios) {
  const cases = {};
  for (const [key, fn] of Object.entries(scenarios)) {
    const times = [];
    let value;
    for (let i = 0; i < 6; i++) {
      const start = performance.now();
      value = fn();
      times.push(performance.now() - start);
    }
    cases[key] = {
      firstMs: ms(times[0]),
      medianMs: ms(median(times.slice(1))),
      digest: digest(value),
    };
  }
  return cases;
}

function variedPalette(index) {
  // Some illustrations share a palette, others share just one neutral or accent colour.
  const seed = index % 5 === 0 ? index % 11 : index;
  const shared = [
    "#ededed",
    "#171b21",
    "#7695bb",
    "#e9a880",
    "#925f56",
    "#b0c2b2",
    "#547387",
  ];
  let state = Math.imul(seed + 1, 2654435761) >>> 0;
  const random = () => (state = (Math.imul(state, 1664525) + 1013904223) >>> 0);
  const count = (seed % 4) + 2;
  const colors = Array.from({ length: count }, (_, i) => ({
    hex:
      i === 0
        ? shared[seed % shared.length]
        : "#" + (random() >>> 8).toString(16).padStart(6, "0"),
    weight: 1 + (random() % 100),
  }));
  const totalWeight = colors.reduce((total, color) => total + color.weight, 0);
  return colors.map((color) => ({
    hex: color.hex,
    weight: color.weight / totalWeight,
  }));
}

function colorWorkload(implementation, name) {
  const dir = path.join(root, name + "-colors");
  mkdirSync(dir);
  copyFileSync(
    path.join(root, name, "catalog.sqlite"),
    path.join(dir, "catalog.sqlite"),
  );
  const c = new implementation(dir);
  try {
    const update = c.db.prepare(
      "UPDATE features SET palette_json=? WHERE file_id=?",
    );
    const ids = c.db.prepare("SELECT file_id FROM features").pluck().all();
    c.db.transaction(() => {
      for (const id of ids)
        update.run(JSON.stringify(variedPalette(Number(id.slice(1)))), id);
    })();
    const query = (color, options) =>
      c.query({ filter: { missing: false, color }, limit: 80, ...options });
    const cases = measure({
      filter: () => query({ hex: "#547387", tolerance: 18, minWeight: 0.12 }),
      sort: () =>
        query(
          { hex: "#7695bb", restrict: false, minWeight: 0.06 },
          { sort: "color" },
        ),
      sortUnknown: () =>
        query(
          { hex: "#7695bb", restrict: false, minWeight: 0.06 },
          { sort: "color", offset: ids.length },
        ),
      stack: () =>
        query(
          {
            hex: "#e9a880",
            tolerance: 23,
            minWeight: 0.08,
            includeUnanalyzed: true,
          },
          { sort: "color", stackArtworks: true },
        ),
    });
    return {
      analyzed: ids.length,
      files: c.stats().files,
      distinctPalettes: c.db
        .prepare("SELECT count(DISTINCT palette_json) FROM features")
        .pluck()
        .get(),
      cases,
    };
  } finally {
    c.close();
  }
}

// Snapshot logical rows in every user table. The comparison ignores storage pages and newly added indexes.
function tableDigests(db) {
  const tables = db
    .prepare(
      "SELECT name FROM sqlite_master WHERE type='table' AND name NOT GLOB 'sqlite_*' ORDER BY name",
    )
    .pluck()
    .all();
  return Object.fromEntries(
    tables.map((table) => {
      const quoted = '"' + table.replaceAll('"', '""') + '"';
      const hash = createHash("sha256");
      for (const row of db
        .prepare("SELECT * FROM " + quoted + " ORDER BY rowid")
        .iterate())
        hash.update(JSON.stringify(row) + "\n");
      return [table, hash.digest("hex")];
    }),
  );
}

function checkUpgrade(Baseline) {
  // Produce a clean v0.2.26 database using its own legacy visibility migration.
  const dir = path.join(root, "baseline");
  const legacy = new Baseline(dir);
  let expected, legacyUndo, before;
  try {
    const ids = ["f1", "f2", "f3"];
    before = ids.map((id) => legacy.getFile(id));
    const collectionId = legacy.createCollection("Legacy selection", "normal");
    legacyUndo = legacy.applyOrganization({
      fileIds: ids,
      collection: { collectionId, mode: "add" },
      favorite: true,
      rating: 5,
      tags: [{ tagId: "t333", mode: "add" }],
    }).undoId;
    expected = tableDigests(legacy.db);
  } finally {
    legacy.close();
  }
  const source = path.join(dir, "catalog.sqlite");
  const beforeBytes = statSync(source).size;
  const results = {};
  for (const [key, implementation] of [
    ["control", Baseline],
    ["upgrade", Catalog],
  ]) {
    const dest = path.join(root, key);
    mkdirSync(dest);
    const dbPath = path.join(dest, "catalog.sqlite");
    copyFileSync(source, dbPath);
    const times = [];
    for (let n = 0; n < 6; n++) {
      const start = performance.now();
      const c = new implementation(dest);
      times.push(performance.now() - start);
      try {
        if (n === 0) {
          assert.deepEqual(c.db.pragma("foreign_key_check"), []);
          assert.equal(c.db.pragma("integrity_check", { simple: true }), "ok");
          assert.deepEqual(tableDigests(c.db), expected);
        }
        if (n === 5) {
          c.undoOrganization(legacyUndo);
          assert.deepEqual(
            before.map((file) => c.getFile(file.id)),
            before,
          );
        }
      } finally {
        c.close();
      }
    }
    results[key] = {
      firstOpenMs: ms(times[0]),
      warmOpenMedianMs: ms(median(times.slice(1))),
      beforeBytes,
      afterBytes: statSync(dbPath).size,
    };
  }
  return results;
}

try {
  const baselinePath = process.argv[2];
  const Baseline =
    baselinePath &&
    (
      await import(
        pathToFileURL(path.resolve(baselinePath, "src/core/catalog.js")).href
      )
    ).Catalog;
  const baseline = Baseline && workload(Baseline, "baseline");
  const candidate = workload(Catalog, "candidate");
  if (baseline)
    for (const key of Object.keys(candidate.cases))
      assert.equal(
        candidate.cases[key].digest,
        baseline.cases[key].digest,
        key + " result changed",
      );
  const colorBaseline = Baseline && colorWorkload(Baseline, "baseline");
  const colors = colorWorkload(Catalog, "candidate");
  if (colorBaseline)
    for (const key of Object.keys(colors.cases))
      assert.equal(
        colors.cases[key].digest,
        colorBaseline.cases[key].digest,
        key + " colour result changed",
      );
  console.log(
    JSON.stringify(
      {
        baseline,
        candidate,
        colorBaseline,
        colors,
        upgrade: Baseline && checkUpgrade(Baseline),
      },
      null,
      2,
    ),
  );
} finally {
  rmSync(root, { recursive: true, force: true });
}
