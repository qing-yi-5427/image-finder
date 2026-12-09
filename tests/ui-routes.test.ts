import test from "node:test";
import assert from "node:assert/strict";
import { validateInvocation, boundSourceUrl } from "../src/bridge.js";
test("UI routes accept only constrained identifiers, paging and window actions", () => {
  for (const [method, payload] of [
    ["authors.list", { offset: 0, limit: 500 }],
    ["collections.delete", { collectionId: "x" }],
    ["files.reveal", { fileId: "x" }],
    ["files.openSource", { fileId: "x" }],
    ["window.control", { action: "maximize" }],
    ["files.query", { filter: { color: { hex: "#ffffff", restrict: false } } }],
  ] as const)
    validateInvocation(method, payload);
  for (const [method, payload] of [
    ["authors.list", { limit: 501 }],
    ["authors.list", { offset: -1 }],
    ["collections.delete", {}],
    ["files.reveal", { path: "E:/images" }],
    ["files.openSource", { fileId: "x", url: "https://evil.test" }],
    ["window.control", { action: "destroy" }],
    [
      "files.query",
      { filter: { color: { hex: "#ffffff", restrict: "false" } } },
    ],
  ] as const)
    assert.throws(() => validateInvocation(method, payload));
});
test("source URL accepts bound Pixiv IDs only and never candidate or caller URLs", () => {
  assert.equal(
    boundSourceUrl("81470181"),
    "https://www.pixiv.net/artworks/81470181",
  );
  for (const value of [
    null,
    undefined,
    "",
    "https://evil.test",
    "123/../../evil",
    "012345",
    "1234",
    "1".repeat(13),
    81470181,
  ])
    assert.throws(() => boundSourceUrl(value));
});
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import { ImageFinderService } from "../src/core/service.js";
test("service dispatches UI metadata routes and keeps native host operations out of worker", async () => {
  const dir = await mkdtemp(path.join(tmpdir(), "finder-ui-routes-"));
  const service = new ImageFinderService(dir);
  try {
    assert.deepEqual(await service.invoke("authors.list", {}), []);
    const collectionId = await service.invoke("collections.create", {
      name: "test",
      kind: "normal",
    });
    await service.invoke("collections.delete", { collectionId });
    assert.deepEqual(await service.invoke("collections.list"), []);
    const tag = await service.invoke("tags.create", {
      name: "test",
      category: "content",
    });
    const { undoId } = await service.invoke("tags.classify", {
      tagIds: [tag],
      category: "style",
    });
    await service.invoke("tags.undo", { undoId });
    assert.equal(
      (await service.invoke("tags.list", {}))[0].category,
      "content",
    );
    for (const [method, payload] of [
      ["files.reveal", { fileId: "x" }],
      ["files.openSource", { fileId: "x" }],
      ["window.control", { action: "close" }],
    ] as const)
      await assert.rejects(
        service.invoke(method, payload),
        /HOST_OPERATION_REQUIRED/,
      );
  } finally {
    await service.close();
    assert.equal(path.dirname(path.resolve(dir)), path.resolve(tmpdir()));
    await rm(dir, {recursive:true, force:true});
  }
});

test("organization whitelist requires a change and validates every tag before execution", () => {
  validateInvocation("organization.apply", {
    fileIds: ["a"],
    favorite: false,
    rating: 0,
    tags: [
      { name: "new", mode: "add" },
      { tagId: "existing", mode: "inherit" },
    ],
  });
  for (const payload of [
    { fileIds: ["a"] },
    { fileIds: [], favorite: true },
    { fileIds: ["a"], rating: 6 },
    { fileIds: ["a"], tags: [] },
    { fileIds: ["a"], tags: [{ name: "x", tagId: "y", mode: "add" }] },
    { fileIds: ["a"], tags: [{ mode: "add" }] },
    { fileIds: ["a"], tags: [{ name: "x", mode: "delete" }] },
    {
      fileIds: ["a"],
      tags: Array.from({ length: 31 }, () => ({ name: "x", mode: "add" })),
    },
  ])
    assert.throws(() => validateInvocation("organization.apply", payload));
});

test("organization collection membership schema is constrained", () => {
  validateInvocation("organization.apply", {
    fileIds: ["a"],
    collection: { collectionId: "x", mode: "add" },
  });
  for (const collection of [
    { collectionId: "x", mode: "delete" },
    { collectionId: "x" },
    { mode: "add" },
    { collectionId: "x", mode: "add", sql: "x" },
  ])
    assert.throws(() =>
      validateInvocation("organization.apply", { fileIds: ["a"], collection }),
    );
});

test("priority enqueue resolves visible current bindings atomically and preserves explicit job recovery", async () => {
  const dir = await mkdtemp(path.join(tmpdir(), "finder-priority-files-"));
  const service = new ImageFinderService(dir, { startPaused: true, cachePreferenceFile: path.join(dir, "cache.json") });
  try {
    const db = service.catalog.db;
    db.prepare("INSERT INTO roots(id,path,created_at) VALUES('r','SYNTHETIC',0)").run();
    const insert = db.prepare("INSERT INTO files(id,root_id,relative_path,bytes,mtime_ms,added_at,missing,artwork_id,candidate_artwork_id) VALUES(?,'r',?,0,0,0,?,?,?)");
    insert.run("a","a.jpg",0,"12345",null);
    insert.run("p2","other-page.jpg",1,"12345",null);
    insert.run("b","b.jpg",1,"45678",null);
    insert.run("u","unbound.jpg",0,null,"67890");
    insert.run("h",".hidden/h.jpg",0,"88888",null);
    const ids = ["u","b","a","a","p2"];
    assert.deepEqual(await service.invoke("files.artworkIds", {fileIds: ids}), ["45678","12345"]);
    assert.deepEqual(await service.invoke("files.artworkIds", {fileIds: []}), []);
    for (const fileIds of [[], ["u"]])
      await assert.rejects(service.invoke("jobs.enqueueFiles", {fileIds}), /尚未绑定来源/);
    for (const id of ["gone","h"])
      await assert.rejects(service.invoke("jobs.enqueueFiles", {fileIds:["a", id]}), /FILE_NOT_FOUND/);
    assert.equal(service.queue.list().length, 0);
    assert.equal(await service.invoke("jobs.enqueueFiles", {fileIds:ids, priority:10}), 2);
    db.exec("UPDATE jobs SET status='cancelled', last_error='cancelled', priority=0 WHERE artwork_id='12345'");
    assert.equal(await service.invoke("jobs.enqueueFiles", {fileIds:["a"], priority:10}), 1);
    assert.equal(await service.invoke("jobs.enqueueFiles", {fileIds:ids, priority:10}), 0);
    assert.deepEqual(db.prepare("SELECT artwork_id,status,priority FROM jobs ORDER BY artwork_id").all(), [
      {artwork_id:"12345",status:"waiting",priority:10}, {artwork_id:"45678",status:"waiting",priority:10}
    ]);
    assert.throws(() => validateInvocation("jobs.enqueueFiles", {fileIds:Array(10001).fill("a")}));
    assert.throws(() => validateInvocation("files.artworkIds", {fileIds:[null]}));
  } finally {
    await service.close();
    assert.equal(path.dirname(path.resolve(dir)), path.resolve(tmpdir()));
    await rm(dir, {recursive:true, force:true});
  }
});
