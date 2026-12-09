import test from "node:test";
import assert from "node:assert/strict";
import Database from "better-sqlite3";
import { mkdtempSync, rmSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { DatabaseReadCache } from "../src/core/database-read-cache.js";

test("database read cache tracks local and external writes without retaining rolled back reads", () => {
  const dir = mkdtempSync(join(tmpdir(), "finder-read-cache-"));
  const db = new Database(join(dir, "fixture.sqlite"));
  const other = new Database(db.name);
  try {
    db.exec("CREATE TABLE t (value INTEGER); INSERT INTO t VALUES(1)");
    const cache = new DatabaseReadCache<string, number>(db);
    let reads = 0;
    const read = (key = "") =>
      cache.get(key, () => {
        reads++;
        return db.prepare("SELECT sum(value) FROM t").pluck().get() as number;
      });
    assert.equal(read(), 1);
    assert.equal(read(), 1);
    assert.equal(reads, 1);
    assert.equal(read("other filter"), 1);
    assert.equal(reads, 2);
    other.exec("INSERT INTO t VALUES(2)");
    assert.equal(read("other filter"), 3);
    assert.throws(
      db.transaction(() => {
        db.exec("DELETE FROM t; INSERT INTO t VALUES(20)");
        assert.equal(read("other filter"), 20);
        throw new Error("rollback fixture");
      }),
      /rollback fixture/,
    );
    assert.equal(read("other filter"), 3);
    db.exec("UPDATE t SET value=4");
    assert.equal(read("other filter"), 8);
  } finally {
    other.close();
    db.close();
    rmSync(dir, { recursive: true, force: true });
  }
});
