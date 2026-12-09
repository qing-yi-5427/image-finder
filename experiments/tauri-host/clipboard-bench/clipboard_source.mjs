// Run with the packaged node.exe next to native-files.mjs and the real Sharp.
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { connect } from "node:net";
import path from "node:path";
import { createInterface } from "node:readline/promises";
import { pathToFileURL } from "node:url";

const [original, mode] = process.argv.slice(2);
const program = path.dirname(process.execPath);
const { nativeFiles } = await import(pathToFileURL(path.join(program, "native-files.mjs")));
const moduleUrl = name => pathToFileURL(path.join(program, "dist", "src", name)).href;
const bridge = await nativeFiles({
  async invoke(method, args) {
    assert.equal(method, "images.resolve");
    assert.deepEqual(args, {fileId: "fixture", variant: "original"});
    return {path: original};
  }
}, moduleUrl);
const input = createInterface({input: process.stdin});
const start = performance.now();
const cpuStart = process.cpuUsage();
try {
  const step = await bridge.start("files.copyImage", {fileId: "fixture"});
  assert.equal(step.action, "image");
  const sharpMs = performance.now() - start;
  const {user, system} = process.cpuUsage(cpuStart);
  if (mode === "reference") {
    const {port, token, size} = step.argument;
    const digest = createHash("sha256");
    const socket = connect(port, "127.0.0.1", () => socket.write(token));
    let received = 0;
    for await (const chunk of socket) {
      digest.update(chunk);
      received += chunk.length;
    }
    assert.equal(received, size);
    await bridge.reply({token: step.token, value: null});
    console.log(JSON.stringify({png_sha256: digest.digest("hex"), png_bytes: received}));
  } else {
    // The driver owns both OS process handles, including after child exit.
    // Only the driver receives the temporary port and token on the private pipe.
    const done = input.question("");
    console.log(JSON.stringify({argument: step.argument, sharp_ms: sharpMs, sharp_cpu_ms: (user + system) / 1000}));
    assert.equal(await done, "ok");
    const finishStart = performance.now();
    await bridge.reply({token: step.token, value: null});
    console.log(JSON.stringify({reply_ms: performance.now() - finishStart, full_action_ms: performance.now() - start}));
  }
} finally {
  input.close();
  bridge.close();
}
