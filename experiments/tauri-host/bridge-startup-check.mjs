// Exercise document-level endpoint initialization without a WebView or a real catalog.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";

const source = readFileSync(new URL("./src/bridge.js", import.meta.url), "utf8");
const origin = "http://tauri.localhost";
function initialize(invoke, currentOrigin = origin, frame = false) {
  const window = { __TAURI_INTERNALS__: { invoke } };
  window.top = frame ? {} : window;
  runInNewContext(source, { window, location: { origin: currentOrigin } });
  return window;
}

for (const other of ["https://tauri.localhost", "http://tauri.localhost:9900", "null"]) {
  assert.equal(initialize(assert.fail, other).imageFinder, undefined);
}
assert.equal(initialize(assert.fail, origin, true).imageFinder, undefined);

const requests = [];
const attempts = [];
const window = initialize((command, args) => {
  if (command === "image_base") {
    const attempt = Promise.withResolvers();
    attempts.push(attempt);
    return attempt.promise;
  }
  assert.equal(command, "dispatch");
  requests.push(args.method);
  return Promise.resolve(args.payload);
});
const { invoke } = window.imageFinder;
const first = Promise.allSettled([invoke("files.query"), invoke("jobs.list")]);
assert.equal(attempts.length, 1);
const control = { action: "close" };
assert.equal(await invoke("window.control", control), control);
assert.deepEqual(requests, ["window.control"]);
attempts[0].reject(new Error("test startup failure"));
assert.ok((await first).every(r => r.status === "rejected" && r.reason.message === "test startup failure"));
assert.equal(window.imageFinderMediaBase, undefined);

const payload = { limit: 120 };
const retry = Promise.all([invoke("files.query", payload), invoke("system.stats")]);
assert.equal(attempts.length, 2);
assert.deepEqual(requests, ["window.control"]);
attempts[1].resolve("test-base");
assert.equal((await retry)[0], payload);
assert.equal(window.imageFinderMediaBase, "test-base");
const descriptor = Object.getOwnPropertyDescriptor(window, "imageFinderMediaBase");
assert.ok(!descriptor.writable && !descriptor.configurable && !descriptor.enumerable);
await invoke("files.detail", { fileId: "fixture" });
assert.equal(attempts.length, 2);
assert.deepEqual(requests, ["window.control", "files.query", "system.stats", "files.detail"]);
console.log("Passed origin and frame checks, single flight, control bypass, rejection, retry and reuse.");
