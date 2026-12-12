import test from "node:test";
import assert from "node:assert/strict";
import { mkdtemp, readFile, copyFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import { Catalog, normalize } from "../src/core/catalog.js";
import type { ArtworkPayload } from "../src/contracts.js";
const artwork = (tags = ["初音ミク"]): ArtworkPayload => ({
  id: "81470181",
  title: "测试作品",
  creator: { id: "123", name: "画师" },
  pageCount: 2,
  publishedAt: "2020-01-01",
  tags: tags.map((name) => ({
    name,
    translation: "translation is not an alias",
  })),
  raw: { fixture: true },
});
async function fixture() {
  const dir = await mkdtemp(path.join(tmpdir(), "finder-catalog-"));
  const c = new Catalog(path.join(dir, "data"));
  const root = c.addRoot(path.join(dir, "source"));
  const insert = c.db.prepare(
    "INSERT INTO files(id,root_id,relative_path,bytes,mtime_ms,added_at,artwork_id,page,width,height,format) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
  );
  insert.run(
    "a",
    root.id,
    "81470181_p0.jpg",
    10,
    1,
    1,
    "81470181",
    0,
    2000,
    3000,
    "jpeg",
  );
  insert.run(
    "b",
    root.id,
    "81470181_p1.jpg",
    20,
    2,
    2,
    "81470181",
    1,
    3000,
    2000,
    "jpeg",
  );
  insert.run(
    "c",
    root.id,
    "12345678_p0.png",
    30,
    3,
    3,
    "12345678",
    0,
    null,
    null,
    "png",
  );
  return { c, dir, root };
}
test("favorite snapshots identify the connection and every writer; legacy and compound edits keep their responses", async () => {
  const { c, dir } = await fixture();
  const { default: Database } = await import("better-sqlite3");
  const other = new Database(path.join(c.dataDir, "catalog.sqlite"));
  const query = { favoriteSnapshot: true, filter: { missing: false, tags: [] }, limit: 1 };
  try {
    assert.equal(c.query().revision, undefined);
    const first = c.query(query);
    assert.ok(first.revision);
    assert.equal(c.query({ ...query, offset: 1 }).revision, first.revision);
    const apply = c.applyOrganization({ fileIds: ["a"], favorite: true, favoriteSnapshot: true });
    assert.deepEqual(apply.favoritePatch, { fileId: "a", favorite: true, before: first.revision, after: c.query(query).revision });
    other.prepare("UPDATE files SET relative_path='renamed.png' WHERE id='b'").run();
    const changed = c.query({ ...query, offset: 1 });
    assert.equal(changed.items[0].relativePath, "renamed.png");
    assert.equal(changed.total, first.total);
    assert.notEqual(changed.revision, apply.favoritePatch!.after);
    const undo = c.undoOrganization(apply.undoId, true);
    assert.deepEqual(undo?.favoritePatch, { fileId: "a", favorite: false, before: changed.revision, after: c.query(query).revision });
    assert.throws(() => c.db.transaction(() => {
      assert.equal(c.query(query).revision, undefined);
      assert.equal(c.applyOrganization({ fileIds: ["a"], favorite: true, favoriteSnapshot: true }).favoritePatch, undefined);
      throw new Error("rollback");
    })(), /rollback/);
    assert.equal(c.query({ filter: { favorite: true } }).total, 0);
    assert.notEqual(c.query(query).revision, undo!.favoritePatch.after);
    const legacy = c.applyOrganization({ fileIds: ["a"], favorite: true });
    assert.deepEqual(Object.keys(legacy), ["undoId"]);
    assert.equal(c.undoOrganization(legacy.undoId), undefined);
    const mixed = c.applyOrganization({ fileIds: ["a"], favorite: true, rating: 4, favoriteSnapshot: true });
    assert.equal(mixed.favoritePatch, undefined);
    assert.equal(c.undoOrganization(mixed.undoId, true), undefined);
    const bulk = c.applyOrganization({ fileIds: ["a", "b"], favorite: true, favoriteSnapshot: true });
    assert.equal(bulk.favoritePatch, undefined);
    assert.equal(c.undoOrganization(bulk.undoId, true), undefined);
    const altered = c.applyOrganization({ fileIds: ["a"], favorite: true });
    c.db.prepare("UPDATE organization_undo SET before_json=json_set(before_json, '$.files[0].id','b') WHERE id=?").run(altered.undoId);
    assert.equal(c.undoOrganization(altered.undoId, true), undefined);
    c.setFavorite(["a"], false);
    const beforeReopen = c.query(query).revision;
    const history = c.applyOrganization({ fileIds: ["a"], favorite: true });
    c.close();
    const reopened = new Catalog(path.join(dir, "data"));
    try {
      const revision = reopened.query(query).revision;
      assert.notEqual(revision!.split(":")[0], beforeReopen!.split(":")[0]);
      assert.deepEqual(reopened.undoOrganization(history.undoId, true)?.favoritePatch, {
        fileId: "a", favorite: false, before: revision, after: reopened.query(query).revision,
      });
    } finally { reopened.close(); }
  } finally {
    other.close();
    if (c.db.open) c.close();
    await rm(dir, { recursive: true, force: true });
  }
});
test("an unexpected trigger cannot certify a one-card edit, including a replaced direct write", async () => {
  const { c, dir } = await fixture();
  const edit = { fileIds: ["a"], favorite: true, favoriteSnapshot: true };
  try {
    c.db.exec("CREATE TRIGGER extra AFTER UPDATE OF favorite ON files BEGIN UPDATE files SET rating=5 WHERE id='b'; END");
    const result = c.applyOrganization(edit);
    assert.equal(result.favoritePatch, undefined);
    assert.equal(c.undoOrganization(result.undoId, true), undefined);
    c.db.exec("DROP TRIGGER extra");
    c.db.exec("CREATE TRIGGER instead BEFORE UPDATE OF favorite ON files BEGIN UPDATE files SET rating=2 WHERE id='b'; SELECT RAISE(IGNORE); END");
    const ignored = c.applyOrganization(edit);
    assert.equal(ignored.favoritePatch, undefined);
    assert.equal(c.undoOrganization(ignored.undoId, true), undefined);
  } finally {
    c.close();
    await rm(dir, { recursive: true, force: true });
  }
});
test("plain gallery page racing a WAL write retries the rows without issuing a revision", async () => {
  const { c, dir } = await fixture();
  const { default: Database } = await import("better-sqlite3");
  const writer = new Database(path.join(c.dataDir, "catalog.sqlite"));
  try {
    const revision = c.revision.bind(c);
    let reads = 0;
    c.revision = () => {
      if (++reads === 2) writer.exec("UPDATE files SET missing=1 WHERE id='c'");
      return revision();
    };
    const page = c.query({ favoriteSnapshot: true, limit: 1, filter: { missing: false } });
    assert.equal(page.revision, undefined);
    assert.equal(page.total, 2);
    assert.equal(page.items[0].id, "b");
  } finally {
    writer.close(); c.close();
    await rm(dir, { recursive: true, force: true });
  }
});
test("source refresh preserves manual tags, exclusion, rating, favorite, collection; same artwork inherits", async () => {
  const { c } = await fixture();
  try {
    c.applyArtwork(artwork());
    const tag = (c.tags()[0] as any).id;
    const manual = c.createTag("我的标签", "style");
    c.overrideTags(["a"], [tag], "exclude");
    c.overrideTags(["a"], [manual], "add");
    c.setFavorite(["a"], true);
    c.setRating(["a"], 5);
    const collection = c.createCollection("收藏夹", "normal");
    c.collectionItems(collection, ["a"]);
    c.applyArtwork(artwork());
    assert.equal(
      c.query({ filter: { tags: [{ ids: [tag] }] } }).items[0].id,
      "b",
    );
    assert.equal(c.query({ filter: { tags: [{ ids: [manual] }] } }).total, 1);
    assert.equal(
      c.query({
        filter: { favorite: true, ratingMin: 5, collectionId: collection },
      }).total,
      1,
    );
    assert.equal(c.tags("translation").length, 0);
  } finally {
    c.close();
  }
});
test("alias conflict rejected and tag merge preserves exclusion + smart rules", async () => {
  const { c } = await fixture();
  try {
    const a = c.createTag("初音ミク", "character", ["Hatsune Miku"]);
    const b = c.createTag("初音未来", "character");
    assert.throws(() => c.addAlias(b, "hatsune miku"), /ALIAS_CONFLICT/);
    c.overrideTags(["a"], [a], "add");
    c.overrideTags(["a"], [b], "exclude");
    const smart = c.createCollection("角色", "smart", { tags: [{ ids: [a] }] });
    c.mergeTags(a, b);
    assert.equal(c.query({ filter: { collectionId: smart } }).total, 0);
    assert.equal((c.collections()[0] as any).filter.tags[0].ids[0], b);
    assert.equal(c.tags("Hatsune")[0].id, b);
  } finally {
    c.close();
  }
});
test("structured combinations, exclusions, grouping, smart constraints remain intersections", async () => {
  const { c } = await fixture();
  try {
    c.applyArtwork(artwork());
    const t = (c.tags()[0] as any).id;
    assert.equal(
      c.query({
        filter: { heightMin: 2560, tags: [{ ids: [t] }], excludeTagIds: [] },
      }).total,
      1,
    );
    assert.equal(c.query({ filter: { text: "初音" } }).total, 2);
    assert.equal(c.query({ filter: { text: "测试%" } }).total, 0);
    const smart = c.createCollection("高图", "smart", { heightMin: 2560 });
    assert.equal(
      c.query({ filter: { collectionId: smart, heightMin: 1000 } }).total,
      1,
    );
    const grouped = c.query({
      filter: { heightMin: 2560 },
      stackArtworks: true,
    });
    assert.equal(grouped.total, 1);
    assert.equal(grouped.items[0].matchedCount, 1);
    assert.equal(grouped.items[0].localCount, 2);
    assert.equal(c.query({ limit: 1, offset: 0 }).items[0].id, "c");
    assert.equal(c.query({ limit: 1, offset: 1 }).items[0].id, "b");
  } finally {
    c.close();
  }
});
test("SQL color filtering leaves unanalyzed explicit; small color mass excluded", async () => {
  const { c } = await fixture();
  try {
    c.db.prepare("INSERT INTO features VALUES(?,?,?,?,?,?)").run(
      "a",
      JSON.stringify([
        { hex: "#0000ff", weight: 0.01 },
        { hex: "#ffffff", weight: 0.99 },
      ]),
      0.9,
      0.01,
      "neutral",
      "test",
    );
    c.db
      .prepare("INSERT INTO features VALUES(?,?,?,?,?,?)")
      .run(
        "b",
        JSON.stringify([{ hex: "#0000ff", weight: 1 }]),
        0.2,
        1,
        "cool",
        "test",
      );
    assert.deepEqual(
      c
        .query({
          filter: { color: { hex: "#0000ff", tolerance: 1, minWeight: 0.1 } },
        })
        .items.map((x) => x.id),
      ["b"],
    );
    assert.equal(
      c.query({
        filter: {
          color: {
            hex: "#0000ff",
            tolerance: 1,
            minWeight: 0.1,
            includeUnanalyzed: true,
          },
        },
      }).total,
      2,
    );
  } finally {
    c.close();
  }
});
test("WAL consistent backup and JSON export recover manual organization", async () => {
  const { c, dir } = await fixture();
  const backup = path.join(dir, "backup.sqlite");
  const exported = path.join(dir, "export.json");
  try {
    const tag = c.createTag("手动", "content", ["manual"]);
    c.overrideTags(["a"], [tag], "add");
    c.setFavorite(["a"], true);
    const collection = c.createCollection("已选", "normal");
    c.collectionItems(collection, ["a"]);
    await c.backup(backup);
    await c.export(exported);
    const json = JSON.parse(await readFile(exported, "utf8"));
    assert.equal(json.file_tag_overrides.length, 1);
    assert.equal(json.collection_items.length, 1);
    assert.equal(json.files[0].id, "a");
    const restore = await mkdtemp(path.join(tmpdir(), "finder-restored-"));
    await copyFile(backup, path.join(restore, "catalog.sqlite"));
    const restored = new Catalog(restore);
    try {
      assert.equal(
        restored.query({
          filter: {
            favorite: true,
            collectionId: collection,
            tags: [{ ids: [tag] }],
          },
        }).total,
        1,
      );
    } finally {
      restored.close();
    }
  } finally {
    c.close();
  }
});
test("invalid source page cannot overwrite prior good metadata", async () => {
  const { c } = await fixture();
  try {
    c.applyArtwork(artwork());
    assert.throws(
      () => c.applyArtwork({ ...artwork(["bad"]), pageCount: 1 }),
      /PAGE_OUT_OF_RANGE/,
    );
    assert.equal(c.tags("bad").length, 0);
    assert.equal(c.tags("初音").length, 1);
  } finally {
    c.close();
  }
});

test("author paging and collection deletion preserve indexed files", async () => {
  const { c } = await fixture();
  try {
    c.applyArtwork(artwork());
    c.db.prepare("INSERT INTO creators VALUES(?,?)").run("unused", "Unused");
    assert.deepEqual(c.authors("画师"), [
      { id: "123", name: "画师", usageCount: 2 },
    ]);
    assert.equal(c.authors("", 0, 1).length, 1);
    assert.equal(c.authors("", 1, 1).length, 1);
    assert.deepEqual(c.authors("", 2, 1), []);
    const collection = c.createCollection("delete me", "normal");
    c.collectionItems(collection, ["a", "b"]);
    c.deleteCollection(collection);
    assert.deepEqual(c.collections(), []);
    assert.equal(
      (c.db.prepare("SELECT COUNT(*) n FROM collection_items").get() as any).n,
      0,
    );
    assert.equal(c.query({}).total, 3);
    c.deleteCollection(collection);
  } finally {
    c.close();
  }
});

test("color sorting can retain distant and unknown files with stable unknown-last order", async () => {
  const { c } = await fixture();
  try {
    const insert = c.db.prepare("INSERT INTO features VALUES(?,?,?,?,?,?)");
    insert.run(
      "a",
      JSON.stringify([{ hex: "#ff0000", weight: 1 }]),
      0.5,
      1,
      "warm",
      "test",
    );
    insert.run(
      "b",
      JSON.stringify([{ hex: "#0000ff", weight: 1 }]),
      0.5,
      1,
      "cool",
      "test",
    );
    for (const stackArtworks of [false, true]) {
      const result = c.query({
        filter: { color: { hex: "#ff0000", tolerance: 0, restrict: false } },
        sort: "color",
        stackArtworks,
      });
      assert.deepEqual(
        result.items.map((f) => f.id),
        stackArtworks ? ["a", "c"] : ["a", "b", "c"],
      );
      assert.equal(result.total, stackArtworks ? 2 : 3);
    }
    assert.deepEqual(
      c
        .query({
          filter: { color: { hex: "#ff0000", tolerance: 0 } },
          sort: "color",
        })
        .items.map((f) => f.id),
      ["a"],
    );
  } finally {
    c.close();
  }
});

test("persistent classify and merge undo restore only affected metadata and reject conflicts atomically", async () => {
  const { c, dir } = await fixture();
  c.applyArtwork(artwork(["source", "target"]));
  const source = (c.tags("source")[0] as any).id;
  const target = (c.tags("target")[0] as any).id;
  const collection = c.createCollection("smart", "smart", {
    tags: [{ ids: [source, target] }],
  });
  c.overrideTags(["a"], [source], "add");
  c.overrideTags(["a"], [target], "exclude");
  const merged = c.mergeTags(source, target);
  assert.equal(c.tags().length, 1);
  assert.ok(merged.undoId);
  c.close();
  const reopened = new Catalog(path.join(dir, "data"));
  try {
    reopened.setRating(["a"], 5);
    reopened.undoTags(merged.undoId);
    assert.equal(reopened.tags().length, 2);
    assert.equal(reopened.getFile("a").rating, 5);
    assert.deepEqual((reopened.collections()[0] as any).filter.tags[0].ids, [
      source,
      target,
    ]);
    assert.equal(
      (reopened.db.prepare("SELECT COUNT(*) n FROM artwork_tags").get() as any)
        .n,
      2,
    );
    assert.equal(
      (
        reopened.db
          .prepare("SELECT COUNT(*) n FROM file_tag_overrides")
          .get() as any
      ).n,
      2,
    );
    const classified = reopened.classifyTags([source, target], "style");
    reopened.updateTag(target, { category: "character" });
    assert.throws(() => reopened.undoTags(classified.undoId), /UNDO_CONFLICT/);
    assert.equal((reopened.tags("source")[0] as any).category, "style");
    assert.equal((reopened.tags("target")[0] as any).category, "character");
    reopened.updateTag(target, { category: "style" });
    reopened.undoTags(classified.undoId);
    assert.equal((reopened.tags("source")[0] as any).category, "uncategorized");
    assert.throws(() => reopened.undoTags(classified.undoId), /UNDO_NOT_FOUND/);
    const mergedAgain = reopened.mergeTags(source, target);
    reopened.updateCollection(collection, { filter: { favorite: true } });
    assert.throws(() => reopened.undoTags(mergedAgain.undoId), /UNDO_CONFLICT/);
    assert.equal(reopened.tags().length, 1);
  } finally {
    reopened.close();
  }
});

test("classification undo survives reopening the catalog", async () => {
  const { c, dir } = await fixture();
  const tag = c.createTag("persistent", "content");
  const { undoId } = c.classifyTags([tag], "style");
  c.close();
  const reopened = new Catalog(path.join(dir, "data"));
  try {
    reopened.undoTags(undoId);
    assert.equal((reopened.tags("persistent")[0] as any).category, "content");
  } finally {
    reopened.close();
  }
});

test("merge preserves each source raw name and translation through merge and undo", async () => {
  const { c } = await fixture();
  try {
    c.applyArtwork(artwork(["source", "target"]));
    const source = (c.tags("source")[0] as any).id;
    const target = (c.tags("target")[0] as any).id;
    const rows = () =>
      c.db
        .prepare(
          "SELECT artwork_id,tag_id,raw_name,translation FROM artwork_tags ORDER BY artwork_id,raw_name",
        )
        .all() as any[];
    const before = rows();
    const { undoId } = c.mergeTags(source, target);
    assert.deepEqual(
      rows(),
      before.map((row) => ({ ...row, tag_id: target })),
    );
    assert.equal(rows().length, 2);
    assert.equal((c.tags("target")[0] as any).usageCount, 2);
    c.undoTags(undoId);
    assert.deepEqual(rows(), before);
  } finally {
    c.close();
  }
});

test("restore accepts old backups without undo schema and clears current undo history", async () => {
  const { c, dir } = await fixture();
  try {
    const backup = path.join(dir, "old.sqlite");
    const tag = c.createTag("old schema", "content");
    await c.backup(backup);
    const { default: Database } = await import("better-sqlite3");
    const old = new Database(backup);
    old.exec("DROP TABLE tag_undo;DROP TABLE organization_undo");
    old.close();
    const { undoId } = c.classifyTags([tag], "style");
    const organization = c.applyOrganization({
      fileIds: ["a"],
      favorite: true,
    });
    await c.restore(backup);
    assert.equal((c.tags("old schema")[0] as any).category, "content");
    assert.throws(() => c.undoTags(undoId), /UNDO_NOT_FOUND/);
    assert.throws(
      () => c.undoOrganization(organization.undoId),
      /UNDO_NOT_FOUND/,
    );
  } finally {
    c.close();
  }
});

test("organization applies multiple fields and tags atomically, persists undo and preserves unrelated fields", async () => {
  const { c, dir } = await fixture();
  const existing = c.createTag("existing", "content");
  assert.throws(
    () =>
      c.applyOrganization({
        fileIds: ["a", "b"],
        favorite: true,
        rating: 4,
        tags: [
          { name: "new first", mode: "add" },
          { tagId: "missing", mode: "exclude" },
        ],
      }),
    /TAG_NOT_FOUND/,
  );
  assert.equal(c.getFile("a").favorite, false);
  assert.equal(c.getFile("b").rating, 0);
  assert.deepEqual(c.tags("new first"), []);
  const { undoId } = c.applyOrganization({
    fileIds: ["a", "b"],
    favorite: true,
    rating: 4,
    tags: [
      { name: "new tag", mode: "add" },
      { tagId: existing, mode: "exclude" },
    ],
  });
  assert.equal(c.getFile("a").favorite, true);
  assert.equal(c.getFile("b").rating, 4);
  assert.equal((c.tags("new tag")[0] as any).category, "uncategorized");
  c.close();
  const reopened = new Catalog(path.join(dir, "data"));
  try {
    reopened.setRating(["c"], 5);
    reopened.undoOrganization(undoId);
    assert.equal(reopened.getFile("a").favorite, false);
    assert.equal(reopened.getFile("b").rating, 0);
    assert.equal(reopened.getFile("c").rating, 5);
    assert.deepEqual(reopened.tags("new tag"), []);
    assert.equal(
      (
        reopened.db
          .prepare("SELECT COUNT(*) n FROM file_tag_overrides")
          .get() as any
      ).n,
      0,
    );
    assert.equal(reopened.tags("existing").length, 1);
  } finally {
    reopened.close();
  }
});

test("organization undo rejects field or new-tag association conflicts without partial restoration", async () => {
  const { c } = await fixture();
  try {
    const { undoId } = c.applyOrganization({
      fileIds: ["a", "b"],
      favorite: true,
      rating: 4,
      tags: [{ name: "new tag", mode: "add" }],
    });
    c.setRating(["b"], 5);
    assert.throws(() => c.undoOrganization(undoId), /UNDO_CONFLICT/);
    assert.equal(c.getFile("a").favorite, true);
    assert.equal(c.getFile("a").rating, 4);
    c.setRating(["b"], 4);
    const tag = (c.tags("new tag")[0] as any).id;
    c.overrideTags(["c"], [tag], "add");
    assert.throws(() => c.undoOrganization(undoId), /UNDO_CONFLICT/);
    assert.equal(c.getFile("a").rating, 4);
    assert.equal(c.tags("new tag").length, 1);
    c.overrideTags(["c"], [tag], "clear");
    c.undoOrganization(undoId);
    assert.equal(c.getFile("a").rating, 0);
    assert.deepEqual(c.tags("new tag"), []);
    const next = c.applyOrganization({ fileIds: ["a"], favorite: true });
    c.setRating(["a"], 5);
    c.undoOrganization(next.undoId);
    assert.equal(c.getFile("a").favorite, false);
    assert.equal(c.getFile("a").rating, 5);
  } finally {
    c.close();
  }
});

test("organization rolls back fields, new tags and earlier overrides on a late SQL failure", async () => {
  const { c } = await fixture();
  try {
    c.db.exec(
      "CREATE TRIGGER fail_last_override BEFORE INSERT ON file_tag_overrides WHEN NEW.file_id='b' AND NEW.action='exclude' BEGIN SELECT RAISE(ABORT, 'fixture_failure'); END",
    );
    assert.throws(
      () =>
        c.applyOrganization({
          fileIds: ["a", "b"],
          favorite: true,
          rating: 4,
          tags: [
            { name: "first", mode: "add" },
            { name: "second", mode: "exclude" },
          ],
        }),
      /fixture_failure/,
    );
    assert.equal(c.getFile("a").favorite, false);
    assert.equal(c.getFile("b").rating, 0);
    assert.deepEqual(c.tags(), []);
    assert.equal(
      (c.db.prepare("SELECT COUNT(*) n FROM file_tag_overrides").get() as any)
        .n,
      0,
    );
    assert.equal(
      (c.db.prepare("SELECT COUNT(*) n FROM organization_undo").get() as any).n,
      0,
    );
  } finally {
    c.close();
  }
});

test("organization collection add/remove undo retains prior membership and rejects conflicts atomically", async () => {
  const { c } = await fixture();
  try {
    const collectionId = c.createCollection("normal", "normal");
    c.collectionItems(collectionId, ["a"]);
    const members = () =>
      (
        c.db
          .prepare(
            "SELECT file_id FROM collection_items WHERE collection_id=? ORDER BY file_id",
          )
          .all(collectionId) as any[]
      ).map((r) => r.file_id);
    const add = c.applyOrganization({
      fileIds: ["a", "b"],
      collection: { collectionId, mode: "add" },
    });
    assert.deepEqual(members(), ["a", "b"]);
    c.collectionItems(collectionId, ["c"]);
    c.updateCollection(collectionId, { name: "renamed" });
    c.undoOrganization(add.undoId);
    assert.deepEqual(members(), ["a", "c"]);
    assert.equal(c.collections()[0].name, "renamed");
    const remove = c.applyOrganization({
      fileIds: ["a", "b", "c"],
      favorite: true,
      collection: { collectionId, mode: "remove" },
    });
    assert.deepEqual(members(), []);
    c.collectionItems(collectionId, ["a"]);
    assert.throws(() => c.undoOrganization(remove.undoId), /UNDO_CONFLICT/);
    assert.equal(c.getFile("b").favorite, true);
    assert.deepEqual(members(), ["a"]);
    c.collectionItems(collectionId, ["a"], true);
    c.undoOrganization(remove.undoId);
    assert.deepEqual(members(), ["a", "c"]);
    assert.equal(c.getFile("b").favorite, false);
    const deletion = c.applyOrganization({
      fileIds: ["b"],
      favorite: true,
      collection: { collectionId, mode: "add" },
    });
    c.deleteCollection(collectionId);
    assert.throws(() => c.undoOrganization(deletion.undoId), /UNDO_CONFLICT/);
    assert.equal(c.getFile("b").favorite, true);
    const smart = c.createCollection("smart", "smart", { favorite: true });
    assert.throws(
      () =>
        c.applyOrganization({
          fileIds: ["a"],
          collection: { collectionId: smart, mode: "add" },
        }),
      /NORMAL_COLLECTION_REQUIRED/,
    );
    assert.throws(
      () =>
        c.applyOrganization({
          fileIds: ["a"],
          collection: { collectionId: "missing", mode: "add" },
        }),
      /NORMAL_COLLECTION_REQUIRED/,
    );
  } finally {
    c.close();
  }
});


test("lean totals equal returned matches for projected metadata, compound filters, sorts and stacking", async () => {
 const {c,root}=await fixture();
 try {
  c.applyArtwork(artwork());const tag=(c.tags()[0] as any).id;
  c.db.prepare("INSERT INTO features VALUES('a',?,0.8,0.9,'warm','fixture'),('b',?,0.2,0.1,'cool','fixture')").run('[{"hex":"#ff0000","weight":1}]','[{"hex":"#0000ff","weight":1}]');
  const smart=c.createCollection("published warm","smart",{publishedAfter:"2019",tone:{warmth:"warm"}});
  const filters:import("../src/contracts.js").Filter[]=[{}, {missing:false},{rootIds:[root.id]},{creatorIds:["123"]},{publishedAfter:"2019",publishedBefore:"2021"},{text:"画师"},{text:"测试"},{text:"初音"},{tags:[{ids:[tag],mode:"all"}]},{excludeTagIds:[tag]},{tone:{warmth:"warm"}},{tone:{brightnessMin:0.5,saturationMax:1}},{color:{hex:"#ff0000",tolerance:10}},{color:{hex:"#ff0000",includeUnanalyzed:true,tolerance:10}},{color:{hex:"#ff0000",restrict:false}},{collectionId:smart},{creatorIds:["123"],tone:{warmth:"cool"},heightMin:1000},{directory:{rootId:root.id,relativePath:""},formats:["jpeg"],orientation:"portrait"},{favorite:false,ratingMin:0,bytesMax:20,addedAfter:1},{artworkIds:["81470181"],pixelsMin:100,aspect:2/3}];
  for(const filter of filters)for(const sort of ["added_desc","name","rating_desc","pixels_desc","color"] as const)for(const stackArtworks of [false,true]) {
   const page=c.query({filter,sort,stackArtworks,limit:500});assert.equal(page.total,page.items.length,JSON.stringify({filter,sort,stackArtworks}));
   const first=c.query({filter,sort,stackArtworks,limit:1});assert.equal(first.total,page.total);assert.deepEqual(first.items,page.items.slice(0,1));
  }
  const ranked=c.rankedQuery({filter:{creatorIds:["123"]},limit:500},new Map([["a",0.7],["c",0.9]]));assert.equal(ranked.total,ranked.items.length);assert.deepEqual(ranked.items.map(i=>i.id),["a"]);
 }finally{c.close();}
});

test("gallery prefixes preserve complete stack counts, ties, collisions and fallback pagination", async () => {
  const {c, root, dir} = await fixture();
  try {
    const add = c.db.prepare(`INSERT INTO files(id,root_id,relative_path,artwork_id,added_at,bytes,mtime_ms,missing)
      VALUES(?,?,?,?,?,1,1,?)`);
    for (let i=0;i<40;i++)
      add.run("large-"+i,root.id,"page-"+i+".jpg","shared",100-i,Number(i===8));
    add.run("shared",root.id,"standalone.jpg",null,105,0);
    add.run("excluded",root.id,".cache/page.jpg","shared",108,0);

    for (const sort of ["added_desc","rating_desc","name","pixels_desc","color"] as const) {
      for (const offset of [0,1,2,10,100]) {
        const request = {sort, stackArtworks:true, limit:2, offset};
        assert.deepEqual(c.query({...request,filter:{missing:false}}),
          c.query({...request,filter:{missing:false,ratingMin:0}}));
      }
    }
    const first = c.query({filter:{missing:false},stackArtworks:true,limit:1}).items[0];
    assert.equal(first.id,"shared");
    assert.equal(first.localCount,1);
    assert.equal(first.matchedCount,40);
    const smart=c.createCollection("online","smart",{missing:false});
    assert.deepEqual(c.query({filter:{collectionId:smart},stackArtworks:true,limit:1}).items,[first]);
  } finally { c.close(); await rm(dir,{recursive:true,force:true}); }
});

test("bulk field writes remain atomic and filtered ids use gallery ordering and visibility", async () => {
  const {c,root,dir} = await fixture();
  try {
    c.db.prepare("INSERT INTO files(id,root_id,relative_path,bytes,mtime_ms,added_at) VALUES('hidden',?,'.tmp/a.png',10,1,5)").run(root.id);
    assert.equal(c.setFavorite(["a","a","b"],true),3);
    assert.throws(()=>c.setFavorite(["a","hidden"],false),/FILE_NOT_FOUND/);
    assert.throws(()=>c.setRating(["c","absent"],5),/FILE_NOT_FOUND/);
    assert.equal(c.getFile("a").favorite,true);
    assert.equal(c.getFile("c").rating,0);
    assert.deepEqual(c.queryFileIds({favorite:true}),["b","a"]);
    c.applyArtwork(artwork());
    assert.deepEqual(c.queryFileIds({text:"初音"}),c.queryAll({filter:{text:"初音"}}).map(f=>f.id));
  } finally { c.close(); await rm(dir,{recursive:true,force:true}); }
});

test("page totals and stats follow independent commits, local writes and rollbacks", async () => {
  const {c,dir} = await fixture();
  const other = new Catalog(path.join(dir,"data"));
  try {
    assert.equal(c.query({limit:1}).total,3);
    assert.equal(c.stats().files,3);
    other.db.exec("DELETE FROM files WHERE id='b'");
    assert.equal(c.query({limit:1}).total,2);
    assert.equal(c.stats().files,2);
    assert.throws(c.db.transaction(()=>{
      c.db.exec("DELETE FROM files WHERE id='a'");
      assert.equal(c.query({limit:1}).total,1);
      assert.equal(c.stats().files,1);
      throw Error("roll back");
    }),/roll back/);
    assert.equal(c.query({limit:1,offset:100}).total,2);
    assert.equal(c.stats().files,2);
    c.db.exec("DELETE FROM files WHERE id='c'");
    assert.equal(c.query({limit:1}).total,1);
    assert.equal(c.stats().files,1);
  } finally { other.close(); c.close(); await rm(dir,{recursive:true,force:true}); }
});

test("cached palette distances track every input and keep unanalyzed images last", async () => {
  const {c,dir} = await fixture();
  try {
    const palette = JSON.stringify([{hex:"#0000ff",weight:0.05},{hex:"#ff0000",weight:0.95}]);
    c.db.prepare("INSERT INTO features VALUES('a',?,0.5,0.5,'neutral','fixture')").run(palette);
    const matches = (hex: string, minWeight: number) => c.query({
      filter: {color:{hex,minWeight,tolerance:0}},sort:"color",
    }).items.map(item => item.id);
    assert.deepEqual(matches("#0000ff",0.01),["a"]);
    assert.deepEqual(matches("#0000ff",0.1),[]);
    assert.deepEqual(matches("#ff0000",0.1),["a"]);
    c.db.prepare("UPDATE features SET palette_json=? WHERE file_id='a'")
      .run(JSON.stringify([{hex:"#00ff00",weight:1}]));
    assert.deepEqual(matches("#ff0000",0.1),[]);
    assert.deepEqual(c.query({filter:{color:{hex:"#00ff00",restrict:false}},sort:"color"}).items.map(f=>f.id),["a","b","c"]);
  } finally { c.close(); await rm(dir,{recursive:true,force:true}); }
});

test("keyword filename matching agrees with ICU normalization and literal SQL escaping", async () => {
  const {c,dir,root} = await fixture();
  try {
    const names = [
      " 作　品/甲乙ａｂＣ.png", " 　 ＡΣ　 ", " 快捷K号%_路径\\文.gif", "測試ＡＢＣ.gif",
      "图集/㐀䶿一鿿A-Z.png", "ｶﾀｶﾅ/꟱𠀀.png", "é/e\u0301/塚.png", "ΟΣ/İ/𝔸",
      "前缀\u0000Ａ", "甲\t乙", "作品/甲乙abc.png",
    ];
    const insert = c.db.prepare("INSERT INTO files(id,root_id,relative_path,bytes,mtime_ms,added_at) VALUES(?,?,?,1,1,?)");
    names.forEach((name,i)=>insert.run("unicode-"+i,root.id,name,i+10));
    const original = c.db.prepare("SELECT id FROM files_visible WHERE normalize_text(relative_path) LIKE ? ESCAPE '\\' ORDER BY added_at DESC,id").pluck();
    for (const term of ["作品","乙AbC","AΣ","K号%_","%","_","\\","㐀","䶿","鿿","꟱","Ｓ","カタカナ",
      "É","e\u0301","塚","İ","𠀀","ος","οσ","𝔸","\u0000Ａ","　作品　"," "]) {
      const pattern = "%" + normalize(term).replace(/[\\%_]/g,"\\$&") + "%";
      assert.deepEqual(c.queryFileIds({text:term}),original.all(pattern),term);
    }
    // The two native ranges contain only unified ideographs, excluding compatibility ideographs.
    for (const [low,high] of [[0x3400,0x4dbf],[0x4e00,0x9fff]]) {
      const han = String.fromCodePoint(...Array.from({length:high-low+1},(_,i)=>low+i));
      assert.equal(normalize(han),han);
    }
  } finally { c.close(); await rm(dir,{recursive:true,force:true}); }
});

test("keyword candidates follow local and external metadata edits and discard rolled-back matches", async () => {
  const {c,dir} = await fixture();
  const other = new Catalog(path.join(dir,"data"));
  try {
    const tag = c.createTag("银河","content",["Ｎｅｂｕｌａ"]);
    const ids = () => c.queryFileIds({text:"nebula"});
    assert.deepEqual(ids(),[]);
    c.overrideTags(["a"],[tag],"add");
    assert.deepEqual(ids(),["a"]);
    other.overrideTags(["b"],[tag],"add");
    assert.deepEqual(ids(),["b","a"]);
    assert.throws(c.db.transaction(() => {
      c.overrideTags(["a"],[tag],"exclude");
      assert.deepEqual(ids(),["b"]);
      throw Error("rollback");
    }),/rollback/);
    assert.deepEqual(ids(),["b","a"]);
    c.applyArtwork({...artwork(),title:"琉璃％＿作品",creator:{id:"123",name:"作者ＡΒΣ"}});
    assert.deepEqual(c.queryFileIds({text:"琉璃%_作品"}),["b","a"]);
    assert.deepEqual(c.queryFileIds({text:"作者aβς"}),["b","a"]);
    other.db.exec("UPDATE creators SET name='别名' WHERE id='123'");
    assert.deepEqual(c.queryFileIds({text:"作者aβς"}),[]);
  } finally { other.close(); c.close(); await rm(dir,{recursive:true,force:true}); }
});

test("keyword pages never combine pre-commit matches with renamed rows from a later snapshot", async () => {
  const {c,dir} = await fixture();
  const other = new Catalog(path.join(dir,"data"));
  try {
    const before = "旧名-K.png", after = "新名.png", filter = {text:"旧名-k"};
    const smart = c.createCollection("关键词收藏","smart",filter);
    let rename = false;
    c.db.function("normalize_text",{deterministic:true},value => {
      if (rename && value === before) {
        rename = false;
        other.db.prepare("UPDATE files SET relative_path=? WHERE id='a'").run(after);
      }
      return normalize(String(value??""));
    });
    const arm = () => {
      c.db.prepare("UPDATE files SET relative_path=? WHERE id='a'").run(before);
      rename = true;
    };
    for (const read of [
      () => c.query({filter}).items,
      () => c.query({filter:{collectionId:smart}}).items,
      () => c.queryAll({filter}),
      () => c.queryFileIds(filter),
    ]) {
      arm();
      assert.deepEqual(read(),[]);
      assert.equal(rename,false);
    }
    arm();
    c.db.transaction(() => {
      const result = c.query({filter});
      assert.equal(result.items[0].relativePath,before);
      assert.equal(c.query({filter}).total,1);
    })();
    assert.deepEqual(c.queryFileIds(filter),[]);
  } finally { other.close(); c.close(); await rm(dir,{recursive:true,force:true}); }
});
