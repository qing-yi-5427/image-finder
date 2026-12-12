// Use node.exe from an extracted backend. Inputs are a new directory, a pair
// count, and two or more media-server.mjs files for the same sidecar/runtime.
import assert from "node:assert/strict";
import { fork, execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { once } from "node:events";
import fs from "node:fs/promises";
import { createReadStream } from "node:fs";
import { Agent, get } from "node:http";
import { syncBuiltinESMExports } from "node:module";
import path from "node:path";
import { createInterface } from "node:readline";
import { fileURLToPath } from "node:url";

// The worker imports this file before starting its regular sidecar. Only the
// separate diagnostic pass instruments file handles. Timed passes run unwrapped.
function observe() {
  let counters;
  if (process.env.COUNT_MEDIA_READS === "1") {
    const open = fs.open;
    fs.open = async (...args) => {
      const handle = await open(...args);
      if (typeof args[0] === "string" && /\.(?:webp|jpg|png)$/i.test(args[0])) {
        const read = handle.read;
        handle.read = async function(buffer, offset, length, position) {
          const result = await read.call(this, buffer, offset, length, position);
          if (counters) {
            counters.calls++;
            counters.requested += length;
            counters.bytes += result.bytesRead;
            if (!result.bytesRead) counters.eof++;
          }
          return result;
        };
      }
      return handle;
    };
    syncBuiltinESMExports();
  }
  process.on("message", (mode) => {
    if (mode === "reset") counters = {calls:0, requested:0, bytes:0, eof:0};
    process.send({cpu:process.cpuUsage(), counters});
  });
  process.channel.unref();
}

const agent = new Agent({keepAlive:true, maxSockets:16});
const hash = data => createHash("sha256").update(data).digest("hex");

async function fetchImage(url, expected) {
  const request = get(url, {agent, headers:{Referer:"http://tauri.localhost/", "Sec-Fetch-Dest":"image"}});
  request.setTimeout(15000, () => request.destroy(Error("Image timeout")));
  const [response] = await once(request, "response");
  assert.equal(response.statusCode, 200);
  assert.equal(+response.headers["content-length"], expected.size);
  const checksum = createHash("sha256");
  for await (const chunk of response) checksum.update(chunk);
  assert.equal(checksum.digest("hex"), expected.sha256);
}

async function run(root, arm, profile, trace) {
  const args = ["--start-paused","--serve-images","--profile="+path.join(profile,"profile"),
                "--catalog="+path.join(profile,"catalog")];
  const env = {...process.env, COUNT_MEDIA_READS:trace ? "1" : "0"};
  for (const key in env) if (/^(IMAGE_FINDER_|WEBVIEW2_|NODE_OPTIONS|ELECTRON_RUN_AS_NODE)/i.test(key)) delete env[key];
  for (const key of ["TEMP","TMP","APPDATA","LOCALAPPDATA","IMAGE_FINDER_AI_HOME"]) {
    env[key] = path.join(profile,key);
    await fs.mkdir(env[key]);
  }
  env.IMAGE_FINDER_AI_BOOTSTRAP_DISABLED = "1";
  const child = fork(path.join(root,arm,"sidecar.mjs"),args,{
    cwd:profile, execArgv:["--import",import.meta.url], env,
    stdio:["pipe","pipe","inherit","ipc"], windowsHide:true,
  });
  const exited = once(child,"exit");
  const lines = createInterface({input:child.stdout})[Symbol.asyncIterator]();
  const timeout = setTimeout(() => child.kill(), 90000);
  async function snapshot(mode) {
    const reply = once(child,"message");
    child.send(mode);
    return (await Promise.race([reply,exited.then(()=>{throw Error("Service stopped early")})]))[0];
  }
  try {
    const {event,base} = JSON.parse((await lines.next()).value);
    assert.equal(event,"media-ready");
    assert.equal(new URL(base).hostname,"127.0.0.1");
    child.stdin.write(JSON.stringify({id:1,method:"files.query",payload:{}})+"\n");
    const {result} = JSON.parse((await lines.next()).value);
    assert.equal(result.total,4);
    const stats = {};
    for (const variant of trace ? ["thumbnail","original"] : ["thumbnail"]) {
      const files = [];
      for (const item of result.items) {
        child.stdin.write(JSON.stringify({id:2,kind:"image",fileId:item.id,variant})+"\n");
        const {result:{path:source}} = JSON.parse((await lines.next()).value);
        assert.ok(path.resolve(source).startsWith(root+path.sep));
        const sha = createHash("sha256");
        for await (const bytes of createReadStream(source)) sha.update(bytes);
        files.push({url:base+item.id+"?variant="+variant,sha256:sha.digest("hex"),size:(await fs.stat(source)).size});
      }
      if (!trace) stats.sizes=files.map(f=>f.size);
      for (const width of trace ? [4] : [1,8,16]) {
        const batch = start => Promise.all(Array.from({length:width},(_,i)=>{
          const f=files[(start+i)%4];
          return fetchImage(f.url,f);
        }));
        const n=trace ? 4 : width===1 ? 96 : 384;
        if (!trace) for (let i=0;i<32;i+=width) await batch(i);
        const before=await snapshot("reset");
        const start=performance.now();
        for (let i=0;i<n;i+=width) await batch(i);
        const ms=performance.now()-start;
        const {cpu,counters}=await snapshot("read");
        if (trace) assert.equal(counters.bytes,files.reduce((v,f)=>v+f.size,0));
        stats[trace ? variant : width]=trace ? counters :
          {n,ms:+ms.toFixed(3),cpuUs:cpu.user+cpu.system-before.cpu.user-before.cpu.system};
      }
    }
    return stats;
  } finally {
    agent.destroy();
    child.stdin.end();
    const [code] = await exited;
    clearTimeout(timeout);
    assert.equal(code,0);
  }
}

async function main() {
  const [out, count, ...sources]=process.argv.slice(2);
  const pairs=Number(count);
  assert.ok(path.isAbsolute(out) && Number.isSafeInteger(pairs) && pairs>=1 && sources.length>=2);
  await fs.mkdir(out);
  const root=await fs.realpath(out);
  const fixture=path.join(root,"large");
  const backend=path.dirname(process.execPath);
  const seed=fileURLToPath(new URL("../windows-shared-runtime/seed.mjs",import.meta.url));
  execFileSync(process.execPath,[seed,fixture,"--large"],{windowsHide:true});
  const arms=[];
  for (const [index,source] of sources.entries()) {
    const arm="v"+index;
    arms.push(arm);
    const dir=path.join(root,arm);
    await fs.mkdir(dir);
    for (const file of await fs.readdir(backend)) {
      if (file.endsWith(".mjs") && file!=="media-server.mjs")
        await fs.copyFile(path.join(backend,file),path.join(dir,file));
    }
    const body=await fs.readFile(source);
    await fs.writeFile(path.join(dir,"media-server.mjs"),body);
    console.log(JSON.stringify({arm,sha256:hash(body)}));
  }
  for (let pair=-1;pair<=pairs;pair++) {
    const shift=pair>0 ? pair%arms.length : 0;
    for (const arm of [...arms.slice(shift),...arms.slice(0,shift)]) {
      const profile=path.join(root,arm+"-"+pair);
      await fs.mkdir(profile);
      for (const sub of ["catalog","profile"])
        await fs.cp(path.join(fixture,sub),path.join(profile,sub),{recursive:true});
      const readings=await run(root,arm,profile,pair===-1);
      console.log(JSON.stringify({arm,pair,readings}));
    }
  }
}
if (process.send) observe();
else await main();
