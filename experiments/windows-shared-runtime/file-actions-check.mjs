// Run with the packaged node.exe and one generated test image.
import assert from "node:assert/strict";
import { connect } from "node:net";
import { execFile } from "node:child_process";
import { promisify } from "node:util";
import path from "node:path";
import { pathToFileURL } from "node:url";

const original = process.argv[2];
assert(path.isAbsolute(original));
const program = path.dirname(process.execPath);
const { nativeFiles } = await import(pathToFileURL(path.join(program,"native-files.mjs")));
const moduleUrl = p => pathToFileURL(path.join(program, "dist", "src", p)).href;
const bridge = await nativeFiles({
  async invoke(method, args) {
    if (method === "images.resolve" && args.fileId === "a") return {path:original};
    if (method === "images.resolve") throw new Error("FILE_NOT_FOUND");
    if (method === "files.detail") return {artworkId: args.fileId === "bound" ? "123456" : null};
    if (method === "sauce.list") return [{fileId:"a",candidates:[{artworkId:"789012"}]}];
    throw new Error("Unexpected test request");
  },
},moduleUrl);

function consume(port, token) {
  return new Promise((resolve,reject) => {
    const parts = [];
    const client = connect(port,"127.0.0.1",()=>client.write(token));
    client.setTimeout(2000,()=>client.destroy(new Error("PNG test timed out")));
    client.on("error",reject);
    client.on("data",part=>parts.push(part));
    client.on("end",()=>resolve(Buffer.concat(parts)));
  });
}
try {
  for (const format of ["paths","files"]) {
    const step = await bridge.start("files.copy",{fileIds:["a","missing","a"],format});
    assert.equal(step.action,format);
    assert.deepEqual(step.argument,[original]);
    const result = (await bridge.reply({token:step.token,value:null})).value;
    assert.deepEqual(result.successIds,["a"]);
    assert.deepEqual(result.failures.map(v=>v.fileId),["missing"]);
    const fail = await bridge.start("files.copy",{fileIds:["a"],format});
    assert.deepEqual((await bridge.reply({token:fail.token,error:"busy"})).value.failures,[{fileId:"a",message:"busy"}]);
  }
  const drag = await bridge.start("files.drag",{fileIds:["a","a"]});
  await assert.rejects(bridge.start("files.drag",{fileIds:["a"]}), /正在拖出/);
  assert.deepEqual((await bridge.reply({token:drag.token,value:null})).value,{started:true,count:1});
  for (const [method,args,url] of [
    ["files.open",{fileId:"a"},original],["files.reveal",{fileId:"a"},original],
    ["files.openSource",{fileId:"bound"},"https://www.pixiv.net/artworks/123456"],
    ["sauce.openCandidate",{fileId:"a",artworkId:"789012"},"https://www.pixiv.net/artworks/789012"],
  ]) {
    const step = await bridge.start(method,args);
    assert.equal(step.argument,url);
    await bridge.reply({token:step.token,value:null});
  }
  await assert.rejects(bridge.start("files.openSource",{fileId:"unbound"}),/SOURCE_NOT_BOUND/);
  await assert.rejects(bridge.start("sauce.openCandidate",{fileId:"a",artworkId:"666666"}),/候选不存在/);
  const image = await bridge.start("files.copyImage",{fileId:"a"});
  const {port,token,size} = image.argument;
  assert.equal((await consume(port,"x".repeat(64))).length,0);
  const png = await consume(port,token);
  assert.equal(size,png.length);
  assert.equal(png.subarray(0,8).toString("hex"),"89504e470d0a1a0a");
  const {default:sharp} = await import(pathToFileURL(path.join(program,"node_modules/sharp/dist/index.cjs")));
  const metadata = await sharp(png).metadata();
  const input = await sharp(original).metadata();
  assert.equal(metadata.width,input.width); assert.equal(metadata.height,input.height);
  if (process.argv[3]) {
    const {stdout} = await promisify(execFile)(process.argv[3], ["--ignored","--exact","native_files::clipboard::tests::received_image"],
      {windowsHide:true,env:{...process.env,IF_TEST_NATIVE_PNG:JSON.stringify({...image.argument,width:input.width,height:input.height})}});
    assert.match(stdout,/1 passed/);
  }
  await bridge.reply({token:image.token,value:null});
  await assert.rejects(consume(port,token));
  console.log(JSON.stringify({unicodeOriginal:true,partialCopy:true,clipboardWriteError:true,exclusiveDrag:true,
    closedImageStream:true,imageDimensions:[input.width,input.height],catalogAndCandidateURLs:true}));
} finally { bridge.close(); }
