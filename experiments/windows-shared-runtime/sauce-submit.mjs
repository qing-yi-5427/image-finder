import { spawn } from "node:child_process";
import path from "node:path";
import { pathToFileURL } from "node:url";

const maxPreview = 1024 * 1024;

export async function submitPreview(host, catalog, preview) {
  if (!host) throw new Error("SAUCE_TRANSPORT_UNAVAILABLE");
  if (!(preview instanceof Uint8Array) || preview.length < 10 || preview.length > maxPreview) {
    throw new Error("SAUCE_INVALID_PREVIEW");
  }
  const child = spawn(host, ["--sauce-submit", catalog], {
    windowsHide: true, stdio: ["pipe", "pipe", "ignore"],
  });
  const done = new Promise((resolve, reject) => {
    child.once("error", reject);
    child.once("close", code => code === 0 ? resolve() : reject(Error("SAUCE_TRANSPORT_UNAVAILABLE")));
  });
  child.stdin.on("error", () => {});
  child.stdin.end(preview);
  async function readReply() {
    const chunks = [];
    let bytes = 0;
    for await (const chunk of child.stdout) {
      bytes += chunk.length;
      // A 2 MiB source response may expand during JSON escaping.
      if (bytes > 13 * 1024 * 1024) throw Error("SAUCE_RESPONSE_TOO_LARGE");
      chunks.push(chunk);
    }
    const reply = JSON.parse(Buffer.concat(chunks).toString("utf8"));
    if (typeof reply.error === "string") throw Error(reply.error);
    if (!Number.isInteger(reply.status) || typeof reply.body !== "string") throw Error("SAUCE_INVALID_RESPONSE");
    return reply;
  }
  const timer = setTimeout(() => child.kill(), 40_000);
  try {
    const [reply] = await Promise.all([readReply(), done]);
    return reply;
  } finally {
    clearTimeout(timer);
    if (child.exitCode === null) child.kill();
  }
}

// Only the native key store launches this entry. Neither the submitter nor
// the catalog can choose the URL used by the production request function.
export async function runSubmission(input, request) {
  const chunks = [];
  let bytes = 0;
  for await (const chunk of input) {
    bytes += chunk.length;
    if (bytes > maxPreview + 129) throw Error("SAUCE_INVALID_PREVIEW");
    chunks.push(chunk);
  }
  const data = Buffer.concat(chunks);
  const split = data.indexOf(10);
  if (split < 16 || split > 128) throw Error("SAUCE_INVALID_KEY");
  const apiKey = data.toString("utf8", 0, split);
  const preview = data.subarray(split + 1);
  if (!/^[a-zA-Z0-9_-]{16,128}$/.test(apiKey)) throw Error("SAUCE_INVALID_KEY");
  if (preview.length < 10 || preview.length > maxPreview) throw Error("SAUCE_INVALID_PREVIEW");
  return request(apiKey, preview);
}

if (import.meta.main && process.argv[2] === "--submit") {
  try {
    const {requestSauce} = await import(pathToFileURL(path.join(path.dirname(process.execPath), "dist/src/core/sauce-request.js")));
    const reply = await runSubmission(process.stdin, requestSauce);
    process.stdout.write(JSON.stringify(reply));
  } catch (e) {
    // Never return exception details that might contain multipart input.
    const code = ["SAUCE_INVALID_KEY", "SAUCE_INVALID_PREVIEW", "SAUCE_EMPTY_RESPONSE", "SAUCE_RESPONSE_TOO_LARGE"].includes(e?.message)
      ? e.message : "SAUCE_REQUEST_FAILED";
    process.stdout.write(JSON.stringify({error: code}));
  }
}
