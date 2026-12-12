/**
 * Run with the unpacked program's backend/node.exe media_read_check.mjs NEW_DIRECTORY.
 * Test that package's unmodified media-server.mjs with real files and an opener
 * that limits each thumbnail read to 997 bytes. No application profile is used.
 */
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { mkdir, open, readFile, writeFile } from "node:fs/promises";
import { get } from "node:http";
import path from "node:path";
import { pathToFileURL } from "node:url";

if (process.argv.length !== 3) throw new Error("Supply a new private directory");
const work = path.resolve(process.argv[2]);
await mkdir(work);
const modulePath = path.join(path.dirname(process.execPath), "media-server.mjs");
const serverSha256 = createHash("sha256").update(await readFile(modulePath)).digest("hex");
const { listenForImages } = await import(pathToFileURL(modulePath));
const cutoff = 64 * 1024;
const limit = 997;
const bytes = Buffer.alloc(cutoff + 1);
for (let i = 0; i < bytes.length; i++) bytes[i] = (i * 37 + (i >>> 8)) & 255;

const cases = new Map();
const server = await listenForImages(async (id, variant) => {
  const test = cases.get(id);
  assert.equal(variant, test.variant);
  const file = await open(test.path, "r");
  const info = await file.stat({bigint: true});
  const handle = {
    async read(buffer, offset, length, position) {
      test.reads++;
      assert.equal(position, test.filled);
      assert.equal(offset, position);
      assert.equal(length, test.size - position);
      if (test.reads === 2 && test.fault) {
        test.injected = true;
        if (test.fault === "eof") return {bytesRead: 0, buffer};
        throw new Error("Synthetic I/O error");
      }
      const result = await file.read(buffer, offset, Math.min(length, limit), position);
      test.filled += result.bytesRead;
      return result;
    },
    createReadStream(options) {
      test.streams++;
      return file.createReadStream(options);
    },
    async close() {
      await file.close();
      test.closed = true;
    },
  };
  return {handle, info, extension: ".webp"};
});

function download(id, test) {
  const url = new URL(server.base + id + "?variant=" + test.variant);
  assert.equal(url.hostname, "127.0.0.1");
  const headers = {Referer: "http://tauri.localhost/", "Sec-Fetch-Dest": "image"};
  if (test.range) headers.Range = "bytes=995-1001";
  return new Promise((resolve, reject) => {
    const chunks = [];
    const fail = error => {
      if (error.code !== "ECONNRESET") return reject(error);
      resolve({reset: true, body: Buffer.concat(chunks)});
    };
    const request = get(url, {agent: false, headers, signal: AbortSignal.timeout(5000)}, response => {
      response.on("data", chunk => chunks.push(chunk));
      response.on("error", fail);
      response.on("end", () => resolve({
        status: response.statusCode,
        length: Number(response.headers["content-length"]),
        body: Buffer.concat(chunks),
      }));
    });
    request.on("error", fail);
  });
}

async function check(id, size, options = {}) {
  const file = path.join(work, id + ".webp");
  const original = bytes.subarray(0, size);
  await writeFile(file, original, {flag: "wx"});
  const test = {size, path: file, variant: "thumbnail", reads: 0, streams: 0, filled: 0, ...options};
  cases.set(id, test);
  const reply = await download(id, test);
  if (test.fault) {
    assert.equal(test.injected, true);
    assert.equal(test.reads, 2);
    assert.equal(test.filled, limit);
    assert.equal(reply.reset, true);
    assert.equal(reply.body.length, 0);
  } else {
    const expected = test.range ? original.subarray(995, 1002) : original;
    assert.equal(reply.status, test.range ? 206 : 200);
    assert.equal(reply.length, expected.length);
    assert.ok(reply.body.equals(expected), id);
    const buffered = !test.range && test.variant === "thumbnail" && size <= cutoff;
    assert.equal(test.streams, buffered ? 0 : 1);
    assert.equal(test.reads, buffered ? Math.ceil(size / limit) : 0);
  }
}

try {
  for (const size of [0, 1, cutoff - 1, cutoff, cutoff + 1]) await check("size-" + size, size);
  await check("range", cutoff, {range: true});
  await check("original", cutoff, {variant: "original"});
  await check("early-eof", cutoff, {fault: "eof"});
  await check("read-error", cutoff, {fault: "error"});
  await check("recovered", cutoff);
} finally {
  await server.close();
}
const results = [...cases].map(([id, test]) => {
  assert.ok(test.closed, id);
  return {id, reads: test.reads, streams: test.streams};
});
console.log(JSON.stringify({serverSha256, maxReadBytes: limit, cases: results,
  failuresWithoutBody: 2, handlesClosed: cases.size}));
