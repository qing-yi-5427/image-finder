// Pass a private profile with cert.pem and key.pem. Set NODE_EXTRA_CA_CERTS to cert.pem.
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { createHash, randomBytes } from "node:crypto";
import { once } from "node:events";
import { readFile, writeFile, mkdir } from "node:fs/promises";
import { createServer } from "node:https";
import { createRequire } from "node:module";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { Worker } from "node:worker_threads";

const home = path.resolve(process.argv[2]);
const out = path.join(home, "test-output");
await mkdir(out);
const root = path.dirname(process.execPath);
const require = createRequire(path.join(root, "package.json"));
const db = new (require("better-sqlite3"))(":memory:");
const sqlite = db.prepare("select sqlite_version() as version").get().version;
assert.equal(sqlite, "3.53.2");
db.close();
const sharp = require("sharp");
const image = await sharp({ create: { width: 37, height: 41, channels: 3, background: "red" } }).png().toBuffer();
const decoded = await sharp(image).webp().toBuffer({ resolveWithObject: true });
assert.deepEqual([decoded.info.width, decoded.info.height], [37, 41]);
const child = spawnSync(process.execPath, ["-e", "process.stdout.write(process.versions.icu)"],
  { windowsHide: true, encoding: "utf8" });
assert.equal(child.status, 0);
assert.equal(child.stdout, "77.1");
const worker = new Worker("const {parentPort} = require('node:worker_threads'); parentPort.postMessage(['囍'.localeCompare('鱚'), process.versions.modules]);", {eval: true});
const [reply] = await once(worker, "message");
assert.deepEqual(reply, [-1, "137"]);
await worker.terminate();

const content = randomBytes(65536);
const hash = createHash("sha256").update(content).digest("hex");
const requests = [];
const server = createServer({
  cert: await readFile(path.join(home, "cert.pem")), key: await readFile(path.join(home, "key.pem")),
  minVersion: "TLSv1.3",
}, (req, res) => {
  requests.push(req.headers.range || "");
  if (req.headers.range === "bytes=1024-") {
    res.writeHead(206, { "Content-Range": `bytes 1024-${content.length - 1}/${content.length}` });
    res.end(content.subarray(1024));
  } else {
    res.end(content);
  }
});
server.listen(0, "127.0.0.1");
await once(server, "listening");
const url = `https://127.0.0.1:${server.address().port}/model-fixture`;
try {
  const { download } = await import(pathToFileURL(path.join(root, "ai-runtime", "ai-download.mjs")));
  const destination = path.join(out, "model.bin");
  await download(url, destination, content.length, hash);
  assert.deepEqual(await readFile(destination), content);
  const resumed = path.join(out, "resumed.bin");
  await writeFile(resumed + ".part", content.subarray(0, 1024));
  await download(url, resumed, content.length, hash);
  assert.deepEqual(await readFile(resumed), content);
  await download(url, destination, content.length, hash);
  assert.deepEqual(requests, ["", "bytes=1024-"]);
} finally {
  server.closeAllConnections();
  await new Promise(resolve => server.close(resolve));
}
console.log(JSON.stringify({ sqlite, vips: sharp.versions.vips, worker: reply, icu: child.stdout,
  https: "TLSv1.3", requests, downloader: "full, resume, verified cache hit" }));
