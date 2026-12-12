/** Run with backend/node.exe viewer_guards_check.mjs NEW_DIR [media-server.mjs]. */
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { mkdir, open, readFile, rename, utimes, writeFile } from "node:fs/promises";
import { get } from "node:http";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { runInNewContext } from "node:vm";

const folder = path.resolve(process.argv[2]);
await mkdir(folder);
const moduleUrl = process.argv[3] ? pathToFileURL(path.resolve(process.argv[3])) :
  new URL("../windows-shared-runtime/media-server.mjs", import.meta.url);
const { listenForImages } = await import(moduleUrl);
const hash = data => createHash("sha256").update(data).digest("hex");
const file = path.join(folder, "sample.png");
const bytes = Buffer.alloc(10000, 27);
const changed = Buffer.alloc(bytes.length, 61);
const resetTime = () => utimes(file, new Date(0), new Date(0));
await writeFile(file, bytes, {flag:"wx"});
await resetTime();
let allowed = true;
const handles = [];
const service = await listenForImages(async id => {
  if (!allowed || !["a","b"].includes(id)) throw Error("Not in catalog");
  const handle = await open(file, "r");
  handles.push(handle);
  return {handle, extension:".png", info:await handle.stat({bigint:true})};
});

async function request(id, stamp, status, expected, extra={}, variant="original") {
  const url = new URL(service.base + id);
  assert.equal(url.hostname, "127.0.0.1");
  url.searchParams.set("variant", variant);
  if (stamp !== undefined) url.searchParams.set("stamp", stamp);
  const headers = {Referer:"http://tauri.localhost/", "Sec-Fetch-Dest":"image", ...extra};
  const res = await new Promise((resolve, reject) =>
    get(url, {headers}, resolve).once("error", reject));
  const chunks = [];
  for await (const body of res) chunks.push(body);
  assert.equal(res.statusCode, status);
  assert.deepEqual(Buffer.concat(chunks), expected ?? Buffer.alloc(0));
  return res.headers;
}

try {
  const initial = await service.originalVersion("a");
  assert.match(initial, /^[0-9a-f]{64}$/);
  assert.equal(initial, await service.originalVersion("a"));
  assert.notEqual(initial, await service.originalVersion("b"));
  const headers = await request("a", initial, 200, bytes);
  assert.equal(headers["cache-control"], "private, no-cache");
  const condition = {"If-None-Match":headers.etag};
  await request("a", initial, 304, null, condition);
  await request("a", initial, 206, bytes.subarray(3,7), {Range:"bytes=3-6"});
  await request("b", initial, 404);
  await request("a", initial, 404, null, {}, "thumbnail");
  await request("a", initial, 404, null, {Referer:"http://example.invalid/"});
  await request("a", "", 404);
  await request("a", undefined, 200, bytes);
  // In-place same-length rewrite, same ID, same last-write time. A response
  // under the old stamp must not validate even with a conditional header.
  const before = await open(file, "r");
  const oldInfo = await before.stat({bigint:true});
  await before.close();
  await writeFile(file, changed, {flag:"r+"});
  await resetTime();
  const after = await open(file, "r");
  const newInfo = await after.stat({bigint:true});
  await after.close();
  for (const key of ["dev","ino","size","mtimeNs"]) assert.equal(newInfo[key], oldInfo[key]);
  const updated = await service.originalVersion("a");
  assert.notEqual(updated, initial);
  const stale = await request("a", initial, 404, null, condition);
  assert.equal(stale["cache-control"],"no-store");
  await request("a", updated, 200, changed);
  allowed = false;
  await assert.rejects(service.originalVersion("a"));
  await request("a", updated, 404);
  allowed = true;
  await rename(file, path.join(folder, "moved.png"));
  await assert.rejects(service.originalVersion("a"));
  await request("a", updated, 404);
  await writeFile(file, changed, {flag:"wx"});
  await resetTime();
  assert.notEqual(await service.originalVersion("a"), updated);
  await request("a", updated, 404);
} finally {
  await service.close();
}
assert.ok(handles.every(handle => handle.fd === -1));

const bridge = await readFile(new URL("./src/bridge.js", import.meta.url), "utf8");
let copies = 0, timer = 0;
const timers = new Map();
const prefix = "http://127.0.0.1/image/";
const window = {imageFinderMediaBase:prefix};
window.top = window;
runInNewContext(bridge, {
  window, location:{origin:"http://tauri.localhost"},
  Image: class { constructor() { copies++; } },
  setTimeout(callback, ms) {
    assert.equal(ms, 5000);
    timers.set(++timer,callback);
    return timer;
  },
  clearTimeout(id) { timers.delete(id); },
});
const recent = window.imageFinder.originals;
const mib = 1024*1024;
function touch(id, size=10, width=1024, extra={}) {
  const previous = copies;
  recent.remember({currentSrc:prefix+id, isConnected:true, complete:true,
    naturalWidth:width, naturalHeight:1024, ...extra}, size*mib);
  return copies-previous;
}
for (const id of "abcd") assert.equal(touch(id),1);
assert.equal(touch("a"),0);
assert.equal(touch("e"),1);
assert.equal(touch("b"),1);
assert.equal(timers.size,1);
timers.get(timer)();
assert.equal(touch("b"),1);
recent.clear();
for (const id of "abcd") assert.equal(touch(id),1);
for (const id of "efghgh") assert.equal(touch(id),0);
assert.equal(touch("g"),1);
assert.equal(touch("h"),1);
assert.equal(touch("g"),0);
recent.clear();
for (const id of "abcd") assert.equal(touch(id),1);
for (const id of "efghijklkjihgfedcba") assert.equal(touch(id),0);
// One reversal is still a scan. A second short loop resumes retention.
for (const id of "ba") assert.equal(touch(id),0);
assert.equal(touch("b"),1);
assert.equal(touch("a"),1);
assert.equal(touch("b"),0);
recent.clear();
for (const id of "abcd") assert.equal(touch(id),1);
assert.equal(touch("e"),0);
timers.get(timer)();
assert.equal(touch("e"),1);
recent.clear();
assert.equal(timers.size,0);
for (const id of "xyz") assert.equal(touch(id,60),1);
assert.equal(touch("x",60),1);
recent.clear();
for (const id of "ijk") assert.equal(touch(id,10,30*1024),1);
assert.equal(touch("i",10,30*1024),1);
recent.clear();
assert.equal(touch("a",65),0);
assert.equal(touch("b",10,33*1024),0);
assert.equal(touch("c",10,1024,{isConnected:false}),0);
assert.equal(touch("d",10,1024,{complete:false}),0);
assert.equal(touch("e",10,1024,{currentSrc:"about:blank"}),0);
assert.equal(timers.size,0);
console.log(JSON.stringify({
  mediaSha256:hash(await readFile(moduleUrl)), bridgeSha256:hash(bridge),
  handlesClosed:handles.length, sameIdentitySizeAndMtimeRewriteInvalidated:true,
  changedIdentityRejected:true, conditionalAndRange:true, accessLossRejected:true,
  countByteAndPixelLimits:true, suspendOnSequentialWalk:true, reverseWalkUnpinned:true,
  resumeInShortLoop:true, expiryResetsScan:true,
  expiryAndClear:true, invalidInputsIgnored:true,
}));
