import test from "node:test";
import assert from "node:assert/strict";
import {
  updateTagGroup,
  layoutImages,
  appendGalleryPage,
  priorityFileBatches,
  firstImageAt,
  imagesInViewport,
  composeQuery,
  cleanPayload,
  validateFilter,
} from "../src/ui-model.js";
test('editing a panel group retains appended sidebar tag groups in saved smart rules',()=>{const groups=Array.from({length:4},(_,i)=>({ids:[`panel-${i}`],mode:'any' as const}));const saved=composeQuery({tags:groups},'',{tags:[{ids:['sidebar-tag'],mode:'all'}]},'added_desc',false).filter!;const edited=updateTagGroup(saved.tags,0,{ids:['new-character']});assert.equal(edited.length,5);assert.deepEqual(edited[4],{ids:['sidebar-tag'],mode:'all'});assert.deepEqual(edited[0].ids,['new-character']);assert.deepEqual(saved.tags?.[0].ids,['panel-0']);});
import { validateInvocation } from "../src/bridge.js";
import type { FileItem } from "../src/contracts.js";
import { supportsFavoritePatch, type QueryRequest } from "../src/contracts.js";
test("only plain, unstacked gallery pages can apply a favorite patch", () => {
  const plain = composeQuery({ missing: false }, "", {}, "added_desc", false);
  assert.equal(supportsFavoritePatch(plain), true);
  assert.equal(supportsFavoritePatch({ ...plain, filter: { ...plain.filter, ratingMin: undefined } }), true);
  const unsupported: QueryRequest[] = [
    { filter: { favorite: true } }, { filter: { unorganized: true } }, { filter: { collectionId: "smart" } },
    { filter: { tags: [{ ids: ["tag"] }] } }, { filter: { missing: true } }, { filter: { text: "abc" } },
    { sort: "rating_desc" }, { stackArtworks: true }, { semantic: { query: "similar" } },
  ];
  for (const query of unsupported) assert.equal(supportsFavoritePatch({ ...plain, ...query }), false);
  validateInvocation("files.query", { ...plain, favoriteSnapshot: true });
  validateInvocation("system.stats", {});
  validateInvocation("system.stats", { favoriteSnapshot: true });
  validateInvocation("organization.apply", { fileIds: ["a"], favorite: true, favoriteSnapshot: true });
  validateInvocation("organization.undo", { undoId: "undo", favoriteSnapshot: true });
  for (const payload of [{ favoriteSnapshot: true }, { undoId: "undo", favoriteSnapshot: "yes" }])
    assert.throws(() => validateInvocation("organization.undo", payload));
});
test("optional form payloads are omitted without weakening IPC validation", () => {
  const p = cleanPayload({
    text: "",
    category: undefined,
    offset: 0,
    limit: 50,
  });
  assert.deepEqual(p, { offset: 0, limit: 50 });
  assert.doesNotThrow(() => validateInvocation("tags.list", p));
  assert.throws(() =>
    validateInvocation("tags.list", { category: undefined, text: "" }),
  );
  const f = cleanPayload({
    filter: {
      heightMin: undefined,
      tone: { warmth: undefined },
      color: { hex: "#3366cc", restrict: false, minWeight: undefined },
    },
  });
  assert.doesNotThrow(() => validateInvocation("files.query", f));
});
test("sidebar tag scope and combination groups remain separate AND groups with stable IDs", () => {
  const q = composeQuery(
    { tags: [{ ids: ["character-id"], mode: "all" }], heightMin: 2560 },
    " alias ",
    { tags: [{ ids: ["sidebar-id"], mode: "any" }], rootIds: ["root-id"] },
    "added_desc",
    true,
  );
  assert.deepEqual(q.filter?.tags, [
    { ids: ["character-id"], mode: "all" },
    { ids: ["sidebar-id"], mode: "any" },
  ]);
  assert.equal(q.filter?.text, "alias");
  assert.deepEqual(q.filter?.rootIds, ["root-id"]);
  assert.equal(q.stackArtworks, true);
});
test("three layouts produce finite bounded geometry and support viewport culling", () => {
  const files = Array.from(
    { length: 10000 },
    (_, i) =>
      ({ id: String(i), width: i % 2 ? 2000 : 800, height: 1200 }) as FileItem,
  );
  for (const mode of ["rows", "masonry", "grid"] as const) {
    const geometry = layoutImages(files, 1200, 208, mode);
    assert.equal(geometry.boxes.length, 10000);
    assert.ok(geometry.height > 100000);
    for (const b of geometry.boxes) {
      assert.ok(Number.isFinite(b.x + b.y + b.width + b.height));
      assert.ok(b.width > 0 && b.height > 0 && b.x >= 0);
      assert.ok(b.x + b.width <= 1200.01);
    }
    assert.ok(geometry.boxes.filter((b) => b.y < 1400).length < 100);
  }
});
test("invalid limits and ratios stay in the form rather than querying", () => {
  assert.match(validateFilter({ heightMin: 2000, heightMax: 1000 })!, /下限/);
  assert.match(validateFilter({ aspect: 0 })!, /比例/);
  assert.match(validateFilter({ bytesMin: -1 })!, /非负/);
  assert.equal(
    validateFilter({ heightMin: 2560, bytesMin: 2 * 1024 ** 2 }),
    null,
  );
});

test("paged layout and indexed visibility match complete layouts across appends, replacements and reflow", () => {
  const files = Array.from({length: 1600}, (_, i) =>
    ({ id: String(i), width: [12, 900, 16000, 3000][i % 4], height: 1200 }) as FileItem);
  for (const mode of ["rows", "masonry", "grid"] as const) {
    let previous = layoutImages([], 1371, 230, mode, 55);
    for (const count of [1, 5, 23, 120, 240, 1600]) {
      const loaded = files.slice(0, count);
      const next = layoutImages(loaded, 1371, 230, mode, 55, previous);
      const fresh = layoutImages(loaded, 1371, 230, mode, 55);
      assert.deepEqual(next, fresh);
      for (const top of [-500, 0, next.height / 4, next.height / 2, next.height + 99,
        ...next.boxes.slice(0, 12).flatMap(box => [box.y, box.y + box.height + 55])]) {
        const bottom = top + 900;
        assert.deepEqual(imagesInViewport(next, top, bottom),
          next.boxes.filter(box => box.y <= bottom && box.y + box.height + 55 >= top));
        const i = next.boxes.findIndex(box => box.y + box.height + 55 >= top);
        assert.equal(firstImageAt(next, top), i === -1 ? next.boxes.length : i);
      }
      previous = next;
    }
    const changed = [files[0], {...files[1], width: 701}, ...files.slice(2), files[0]];
    assert.deepEqual(layoutImages(changed, 1371, 230, mode, 55, previous), layoutImages(changed, 1371, 230, mode, 55));
    assert.deepEqual(layoutImages(changed, 761, 140, mode, 30, previous), layoutImages(changed, 761, 140, mode, 30));
  }
});

test("appending an overlapping gallery page preserves existing order and the original snapshot", () => {
  const rows = ["a","b","c","d"].map(id => ({ id }) as FileItem);
  const first = rows.slice(0, 2);
  assert.deepEqual(appendGalleryPage(first, [rows[2], rows[0], rows[3]]), rows);
  assert.deepEqual(first, rows.slice(0, 2));
  assert.strictEqual(appendGalleryPage(first, [rows[1]]), first);
});

test("large priority selections fit both IPC limits even with escaped IDs", () => {
  for (const ids of [Array(10001).fill("x"), Array(3500).fill("9".repeat(36)), Array(62).fill('"'.repeat(4000))]) {
    const batches = priorityFileBatches(ids, 10);
    assert.ok(batches.length > 1);
    assert.deepEqual(batches.flat(), ids);
    for (const fileIds of batches) {
      validateInvocation("jobs.enqueueFiles", {fileIds, priority:10});
      validateInvocation("files.artworkIds", {fileIds});
    }
  }
});
